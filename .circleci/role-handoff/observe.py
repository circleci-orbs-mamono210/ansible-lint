"""Read the consumer's environment immediately before the candidate runs ansible-lint."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

ROLE = "ansible-roles-mamono210/epel"
REPOSITORY_URL = f"https://github.com/{ROLE}"
ROLE_TREE = "87e268a81d11ec3a93d712ecab0a6ba65912b3d8b8024b1ff50bf36de98b6f94"
VARS = ("ANSIBLE_HOME", "ANSIBLE_LIBRARY", "ANSIBLE_ROLES_PATH", "ANSIBLE_COLLECTIONS_PATH")
BEGIN = b"    # BEGIN packed candidate 5585\n"
END = b"    # END packed candidate 5585\n"
EVIDENCE = Path("/tmp/role-handoff/observation.json")


def embedded_yaml(config):
    if config.count(BEGIN) != 1 or config.count(END) != 1:
        raise ValueError("missing or duplicate candidate delimiters")
    body, end, _ = config.split(BEGIN)[1].partition(END)
    lines = body.splitlines(keepends=True)
    if (
        not end
        or not lines
        or any(line != b"\n" and not line.startswith(b"    ") for line in lines)
    ):
        raise ValueError("invalid inline candidate indentation")
    return b"".join(line if line == b"\n" else line[4:] for line in lines)


def repository(value):
    # Return only a public canonical URL, never userinfo or URL query parameters.
    if value.startswith("git@github.com:"):
        value = "ssh://git@github.com/" + value.split(":", 1)[1]
    parsed = urlsplit(value)
    if parsed.scheme in ("https", "ssh", "git") and parsed.hostname == "github.com":
        if parsed.path.strip("/").removesuffix(".git") == ROLE:
            return REPOSITORY_URL
    return None


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def runtime():
    from ansible import constants
    from ansiblelint.cli import get_config
    from yaml import safe_load

    options = get_config([])
    role_name = safe_load(Path("meta/main.yml").read_bytes())["galaxy_info"]["role_name"]
    scenario = safe_load(Path("molecule/default/converge.yml").read_bytes())
    short_name_used = any(role_name in play.get("roles", []) for play in scenario)
    cfg = Path(constants.CONFIG_FILE).resolve() if constants.CONFIG_FILE else None
    selected = os.environ.get("ANSIBLE_CONFIG")
    selected = Path(selected).expanduser().resolve() if selected else None
    if selected and selected.is_dir():
        selected = selected / "ansible.cfg"
    locations = [
        (selected, "ANSIBLE_CONFIG"),
        (Path.cwd() / "ansible.cfg", "checkout"),
        (Path.home() / ".ansible.cfg", "user"),
        (Path("/etc/ansible/ansible.cfg"), "system"),
    ]
    cfg_origin = (
        next((label for path, label in locations if path == cfg), "other") if cfg else "none"
    )
    # The raw manager value can be an unevaluated Jinja expression in core 2.21.
    # The constants expose the effective paths, the manager supplies their origin.
    _, roles_origin = constants.config.get_config_value_and_origin("DEFAULT_ROLES_PATH")
    paths = [str(path) for path in constants.DEFAULT_ROLES_PATH]
    standard = [
        str(Path.home() / ".ansible/roles"),
        "/usr/share/ansible/roles",
        "/etc/ansible/roles",
    ]
    return {
        "role_name": role_name,
        "scenario_uses_short_name": short_name_used,
        "ansible_cfg": str(cfg) if cfg else None,
        "ansible_cfg_origin": cfg_origin,
        "roles_paths": paths,
        "roles_paths_origin": str(roles_origin),
        "custom_role_search": paths != standard,
        "lint_project_root": str(Path(options.project_dir).resolve()),
        "lint_config": str(options.config_file) if options.config_file else None,
        "lint_offline": bool(options.offline),
        "lint_nodeps": bool(options.nodeps),
    }


def observe(candidate, report):
    report["stage"] = "checkout and embedded candidate"
    env = os.environ
    root = Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve()
    cwd = Path.cwd().resolve()
    commit = git("rev-parse", "HEAD").decode().strip()
    source = json.loads(Path(".circleci/role-handoff-source.json").read_bytes())
    config = Path(".circleci/config.yml").read_bytes()
    packed = embedded_yaml(config)
    others = [
        item
        for item in git("ls-tree", "-z", "HEAD").split(b"\0")
        if item and item.split(b"\t", 1)[1] != b".circleci"
    ]
    fingerprint = hashlib.sha256(b"\0".join(others) + b"\0").hexdigest()
    url = repository(env.get("CIRCLE_REPOSITORY_URL", ""))
    report.update(
        candidate,
        role_commit=commit,
        ci_role_commit=env.get("CIRCLE_SHA1"),
        role_pipeline=env.get("HANDOFF_ROLE_PIPELINE"),
        role_job=int(env["CIRCLE_BUILD_NUM"]),
        role_workflow=env.get("CIRCLE_WORKFLOW_ID"),
        route=env.get("CIRCLE_JOB"),
        repository_url=url,
        checkout_remote=repository(git("remote", "get-url", "origin").decode().strip()),
        cwd=str(cwd),
        git_root=str(root),
        role_input_sha256=fingerprint,
        yaml_sha256=hashlib.sha256(packed).hexdigest(),
        config_sha256=hashlib.sha256(config).hexdigest(),
        observer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        environment={
            key: ("unset" if key not in env else "empty" if env[key] == "" else "set")
            for key in VARS
        },
    )
    # ansible and the no-argument linter share the selected tool set on both standard paths,
    # including the managed virtualenv reached through the public install command.
    report["stage"] = "Ansible and lint configuration"
    version = subprocess.check_output(["ansible", "--version"], text=True)
    version = re.sub(r"\x1b\[[0-9;]*m", "", version)
    match = re.search(r"^\s*python version = .*\((/[^\n()]+)\)\s*$", version, re.MULTILINE)
    if not match:
        raise ValueError("cannot identify the Ansible tool set interpreter")
    data = subprocess.check_output([match[1], __file__, "--runtime"], text=True)
    report.update(json.loads(data))
    # The selected input has no external roles/requirements; its Git role is the
    # network dependency. Use the safe, public equivalent of the consumer remote.
    report["stage"] = "dependency source"
    public_git = subprocess.run(
        ["git", "ls-remote", "--exit-code", REPOSITORY_URL + ".git", "HEAD"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    report["dependency_git_reachable"] = public_git.returncode == 0
    report["stage"] = "complete"
    report["checks"] = {
        "role_repository_and_short_name": url == report["checkout_remote"] == REPOSITORY_URL
        and report["role_name"] == ROLE.rsplit("/", 1)[-1]
        and report["scenario_uses_short_name"]
        and fingerprint == ROLE_TREE,
        "role_revision": report["ci_role_commit"] == commit,
        "root": str(root) == str(cwd) == report["lint_project_root"],
        "four_variables_unset": all(state == "unset" for state in report["environment"].values()),
        "standard_role_search": not report["custom_role_search"],
        "online_dependencies": not report["lint_offline"]
        and not report["lint_nodeps"]
        and report["dependency_git_reachable"],
        "candidate_identity": all(source.get(k) == v for k, v in candidate.items()),
        "observer": source["observer_sha256"] == report["observer_sha256"],
        "embedded_yaml": source["yaml_sha256"] == report["yaml_sha256"],
        "committed_config": source["config_sha256"] == report["config_sha256"]
        and git("show", "HEAD:.circleci/config.yml") == config,
    }


def main():
    if sys.argv[1:] == ["--runtime"]:
        print(json.dumps(runtime()))
        return 0
    commit, pipeline, job = sys.argv[1:]
    report = {"checks": {}}
    try:
        observe({"orb_commit": commit, "orb_pipeline": pipeline, "orb_job": int(job)}, report)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        # Subprocess command lines and remote URLs can contain credentials.
        report["observation_error"] = type(error).__name__
        if isinstance(error, subprocess.CalledProcessError):
            report["exit_code"] = error.returncode
    passed = (
        bool(report["checks"])
        and all(report["checks"].values())
        and "observation_error" not in report
    )
    report["result"] = "passed" if passed else "failed"
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(EVIDENCE.read_text(), end="")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
