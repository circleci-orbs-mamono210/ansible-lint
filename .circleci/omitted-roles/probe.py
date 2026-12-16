"""Observe the installed command-line tools in one disposable CI job."""

import json
import os
from pathlib import Path
import re
import sys
import time

VARIABLES = ("ANSIBLE_HOME", "ANSIBLE_LIBRARY", "ANSIBLE_ROLES_PATH", "ANSIBLE_COLLECTIONS_PATH")


def variable_states():
    return {
        k: "unset" if k not in os.environ else "empty" if os.environ[k] == "" else "set"
        for k in VARIABLES
    }


def start(events, *, short_name=False, standard=False):
    # site can process a venv's .pth twice. Record a process exactly once.
    if getattr(sys, "_orb_omitted_probe", False):
        return
    sys._orb_omitted_probe = True
    tool = Path(sys.argv[0]).name

    def emit(kind, **fields):
        row = dict(event=kind, tool=tool, pid=os.getpid(), time_ns=time.monotonic_ns(), **fields)
        with open(events, "ab", buffering=0) as stream:
            stream.write((json.dumps(row) + "\n").encode())

    argv = list(sys.argv[1:])
    identity = {}
    if tool == "ansible-galaxy":
        for index, arg in enumerate(argv):
            if arg.startswith("git+"):
                if not short_name:
                    argv[index] = "<unexpected Git argument>"
                    continue
                revision = os.environ.get("CIRCLE_SHA1", "")
                repo = os.environ.get("CIRCLE_REPOSITORY_URL", "")
                exact = arg == f"git+{repo},{revision}"
                identity["exact_self_install_arg"] = exact
                # The raw Git URL may include credentials. Compare it in the process;
                # store only the public equivalent of an exact match.
                argv[index] = (
                    "git+https://github.com/ansible-roles-mamono210/epel.git," + revision
                    if exact
                    else "<unexpected Git argument>"
                )
    emit("start", argv=argv, cwd=os.getcwd(), ppid=os.getppid(), environment=variable_states(), **identity)
    if tool == "ansible-galaxy" and not (standard and "install" in argv):
        return
    if tool == "ansible-lint" and sys.argv[1:]:
        return

    # These return values belong to the actual lint and syntax-check processes.
    # No options, role path, Python path or subprocess environment is injected.
    def returned(frame, event, value):
        if event != "return":
            return
        name = frame.f_code.co_name
        if name not in (
            "find_project_root",
            "get_config",
            "_prepare_ansible_paths",
            "get_matches",
            "_load_role_path",
            "_resolve_role_fqrn_with_check",
            "install",
            "render_matches",
        ):
            return
        module = frame.f_globals.get("__name__")
        if value is None and name not in ("_prepare_ansible_paths", "render_matches"):
            if (
                short_name
                and module == "ansible.playbook.role.definition"
                and name == "_load_role_path"
            ):
                local = frame.f_locals
                if local.get("role_name") == "epel" and "searches" in local:
                    emit(
                        "missing-role",
                        name="epel",
                        searches=list(map(str, local["role_search_paths"])),
                    )
            return
        try:
            if standard and module == "ansible.galaxy.role" and name == "install" and value is True:
                # Observe a successful install, not just a request or a cache hit.
                role = frame.f_locals["self"]
                src = str(role.src)
                emit(
                    "installed",
                    name=str(role.name),
                    src=src if re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", src) else None,
                    revision=str(role.version),
                    path=str(role.path),
                    realpath=os.path.realpath(role.path),
                )
            elif standard and module == "ansiblelint.app" and name == "render_matches":
                # Use the final list after lint's own skip/ignore processing.
                matches = [
                    {"file": os.path.abspath(m.filename), "line": m.lineno, "rule": m.tag}
                    for m in frame.f_locals["matches"]
                ]
                emit("diagnostics", findings=matches, count=len(matches))
            elif (
                short_name
                and module == "ansible_compat.runtime"
                and name == "_resolve_role_fqrn_with_check"
            ):
                emit(
                    "role-name",
                    project=str(frame.f_locals["project_dir"]),
                    name=str(value),
                    check=frame.f_locals["role_name_check"],
                )
            elif module == "ansiblelint.file_utils" and name == "find_project_root":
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
                extra = {}
                if short_name:
                    extra["matches"] = [
                        {
                            "tag": m.tag,
                            "file": os.path.abspath(m.filename),
                            "line": m.lineno,
                            "message": str(m.message),
                        }
                        for m in value.matches
                    ]
                emit("checked", files=sorted(str(f.path.resolve()) for f in value.files), **extra)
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
