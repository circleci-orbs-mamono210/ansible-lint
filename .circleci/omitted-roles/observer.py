"""Observe the real public commands in one disposable CircleCI job."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

from probe import variable_states

HERE = Path(__file__).resolve().parent


def need(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def interpreter():
    version = subprocess.check_output(["ansible", "--version"], text=True)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", version)
    match = re.search(r"^\s*python version = .*\((/[^\n()]+)\)\s*$", plain, re.M)
    need(match, "cannot identify Ansible's interpreter")
    return match[1]


def snapshot(ctx):
    from ansible import constants as c

    root = Path(ctx["root"])
    playdir = (root / ctx["input"]["playbook"]).parent
    paths = list(map(str, c.DEFAULT_ROLES_PATH))
    _, origin = c.config.get_config_value_and_origin("DEFAULT_ROLES_PATH")
    # Include Ansible's implicit playbook-relative locations as well as the
    # writable checkout's isolated cache. Verify actual runtime paths against this inventory.
    dirs = {Path(p).resolve() for p in paths}
    dirs.update([root, root / "roles", root / ".ansible/roles", playdir, playdir / "roles"])
    entries = {}
    for directory in sorted(dirs):
        found = {}
        for role in ctx["named_inputs"]:
            p = directory / role
            if os.path.lexists(p):
                info = p / "meta/.galaxy_install_info"
                import yaml

                found[role] = {
                    "path": str(p),
                    "realpath": str(p.resolve()),
                    "link": p.is_symlink(),
                    "version": (
                        yaml.safe_load(info.read_bytes()).get("version") if info.is_file() else None
                    ),
                }
        entries[str(directory)] = found
    cfg = Path(c.CONFIG_FILE).resolve() if c.CONFIG_FILE else None
    where = "none"
    if cfg:
        selected = os.environ.get("ANSIBLE_CONFIG")
        origin_path = Path(selected).expanduser().resolve() if selected else None
        if origin_path and origin_path.is_dir():
            origin_path = origin_path / "ansible.cfg"
        where = next(
            (
                label
                for candidate, label in [
                    (origin_path, "ANSIBLE_CONFIG"),
                    (root / "ansible.cfg", "checkout"),
                    (Path.home() / ".ansible.cfg", "user"),
                    (Path("/etc/ansible/ansible.cfg"), "system"),
                ]
                if candidate == cfg
            ),
            "other",
        )
    return {
        "time_ns": time.monotonic_ns(),
        "home": str(Path.home()),
        "cache": str(root / ".ansible"),
        "cache_exists": os.path.lexists(root / ".ansible"),
        "environment": variable_states(),
        "ansible_cfg": str(cfg) if cfg else None,
        "cfg_origin": where,
        "roles_paths": paths,
        "roles_paths_origin": str(origin),
        "entries": entries,
    }


def install_observer(work, driver, *, verify_short_name=False, standard=False, negative=False):
    import ansiblelint

    # Use a short-lived hook in the disposable job's *active* tool set. Each CLI
    # runs with its real entry point, argv, cwd and environment (including the managed wrapper).
    site = Path(ansiblelint.__file__).resolve().parent.parent
    hook = site / ("orb_short_name_5587.pth" if verify_short_name else "orb_omitted_5586.pth")
    code = (
        "import sys; sys.argv[0].rsplit('/',1)[-1] in "
        "('ansible-lint','ansible-playbook','ansible-galaxy') and "
        f"__import__('runpy').run_path({str(HERE/'probe.py')!r})['start']("
        f"{str(work/'events.jsonl')!r}, short_name={verify_short_name!r}, standard={standard!r})\n"
    )
    with hook.open("x", encoding="utf-8") as f:
        f.write(code)
    marker = {"path": str(hook), "code_sha256": hashlib.sha256(code.encode()).hexdigest()}
    save(work / "hook.json", marker)
    # A shell-local observer captures the real process status. It does not export
    # a function or modify PATH. Version calls remain ordinary version calls.
    before = shlex.join([sys.executable, str(driver), "before", str(work)])
    exitfile = shlex.quote(str(work / "lint-exit"))
    verdict = (
        shlex.join([sys.executable, str(driver), "verify", str(work)])
        if verify_short_name or negative
        else 'return "$rc"'
    )
    fn = f"""
function ansible-lint {{
    if (( $# )); then command ansible-lint "$@"; return; fi
    {before} || return $?
    local rc=0
    command ansible-lint "$@" || rc=$?
    printf '%s\\n' "$rc" > {exitfile}
    {verdict}
}}
"""
    shell_env = Path(os.environ["BASH_ENV"])
    with shell_env.open("ab") as f:
        marker["shell_offset"] = f.tell()
        fragment = fn.encode()
        f.write(fragment)
    marker.update(
        shell_file=str(shell_env),
        shell_length=len(fragment),
        shell_sha256=hashlib.sha256(fragment).hexdigest(),
    )
    save(work / "hook.json", marker)
    # Prove that the real Galaxy entry point loads the observer, even in zero-install cases.
    subprocess.run(["ansible-galaxy", "--version"], check=True, stdout=subprocess.DEVNULL)
    starts = [json.loads(line) for line in (work / "events.jsonl").read_text().splitlines()]
    need(
        any(e["tool"] == "ansible-galaxy" and e.get("argv") == ["--version"] for e in starts),
        "Galaxy observer did not start",
    )


def cleanup(work):
    marker = work / "hook.json"
    if marker.is_file():
        h = read(marker)
        path = Path(h["path"])
        if path.exists():
            need(
                hashlib.sha256(path.read_bytes()).hexdigest() == h["code_sha256"],
                "observer file changed",
            )
            path.unlink()
        if "shell_file" in h and not h.get("cleaned"):
            with Path(h["shell_file"]).open("r+b") as f:
                f.seek(h["shell_offset"])
                fragment = f.read(h["shell_length"])
                need(
                    hashlib.sha256(fragment).hexdigest() == h["shell_sha256"],
                    "shell observer changed",
                )
                tail = f.read()
                f.seek(h["shell_offset"])
                f.write(tail)
                f.truncate()
            h["cleaned"] = True
            save(marker, h)
