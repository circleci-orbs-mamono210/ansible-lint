"""Observe the installed command-line tools in one disposable CI job."""

import json
import os
from pathlib import Path
import sys
import time

VARIABLES = ("ANSIBLE_HOME", "ANSIBLE_LIBRARY", "ANSIBLE_ROLES_PATH", "ANSIBLE_COLLECTIONS_PATH")


def variable_states():
    return {
        k: "unset" if k not in os.environ else "empty" if os.environ[k] == "" else "set"
        for k in VARIABLES
    }


def start(events):
    # site can process a venv's .pth twice. Record a process exactly once.
    if getattr(sys, "_orb_omitted_probe", False):
        return
    sys._orb_omitted_probe = True
    tool = Path(sys.argv[0]).name

    def emit(kind, **fields):
        row = dict(event=kind, tool=tool, pid=os.getpid(), time_ns=time.monotonic_ns(), **fields)
        with open(events, "ab", buffering=0) as stream:
            stream.write((json.dumps(row) + "\n").encode())

    emit("start", argv=sys.argv[1:], cwd=os.getcwd(), environment=variable_states())
    if tool == "ansible-galaxy" or (tool == "ansible-lint" and sys.argv[1:]):
        return

    # These return values belong to the actual lint and syntax-check processes.
    # No options, role path, Python path or subprocess environment is injected.
    def returned(frame, event, value):
        if event != "return" or value is None and frame.f_code.co_name != "_prepare_ansible_paths":
            return
        name = frame.f_code.co_name
        if name not in (
            "find_project_root",
            "get_config",
            "_prepare_ansible_paths",
            "get_matches",
            "_load_role_path",
        ):
            return
        module = frame.f_globals.get("__name__")
        try:
            if module == "ansiblelint.file_utils" and name == "find_project_root":
                emit("root", project=str(value[0]), reason=value[1])
            elif module == "ansiblelint.cli" and name == "get_config":
                emit(
                    "options",
                    project=str(Path(value.project_dir).resolve()),
                    configured_project=str(value.project_dir),
                    offline=bool(value.offline),
                    nodeps=bool(value.nodeps),
                    mocks=list(value.mock_roles or []),
                    lint_config=str(value.config_file) if value.config_file else None,
                    skip_list=list(value.skip_list or []),
                )
            elif module == "ansible_compat.runtime" and name == "_prepare_ansible_paths":
                runtime = frame.f_locals["self"]
                paths = runtime.environ.get("ANSIBLE_ROLES_PATH")
                paths = (
                    paths.split(os.pathsep) if paths else list(runtime.config.default_roles_path)
                )
                emit(
                    "runtime",
                    project=str(runtime.project_dir),
                    cache=str(runtime.cache_dir),
                    isolated=runtime.isolated,
                    roles=paths,
                )
            elif module == "ansiblelint.runner" and name == "get_matches":
                emit("checked", files=sorted(str(f.path.resolve()) for f in value.files))
            elif module == "ansible.playbook.role.definition" and name == "_load_role_path":
                emit(
                    "role",
                    name=str(value[0]),
                    path=str(value[1]),
                    realpath=os.path.realpath(value[1]),
                    searches=list(map(str, frame.f_locals.get("role_search_paths", []))),
                )
        except Exception as error:
            emit("probe-error", function=f"{module}.{name}", error=type(error).__name__)

    sys.setprofile(returned)
