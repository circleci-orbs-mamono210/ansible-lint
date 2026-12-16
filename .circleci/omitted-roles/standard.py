"""Replay the standard 3.0.0 observations, both locally and in the collector."""

import hashlib
import json
from pathlib import Path
import re

from observer import need, read
from probe import VARIABLES

SOURCE = Path(__file__).resolve().parents[2]
FIXTURES = SOURCE / "tests/fixtures/omitted"
LEGACY = ("external", "self", "scenario", "none")
CASES = (*LEGACY, "mixed", "preinstall", "normal", "negative")
EXTERNAL = "roles/requirements.yml"
SCENARIO = "molecule/default/requirements.yml"
URL = "https://github.com/ansible-roles-mamono210/epel.git"
REVISION = "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
REQUIREMENTS = {
    "external": {EXTERNAL: "mamono210.epel"},
    "scenario": {SCENARIO: "mamono210.scenario_epel"},
    "mixed": {EXTERNAL: "fixture_playbook_epel", SCENARIO: "fixture_molecule_epel"},
    "preinstall": {EXTERNAL: "mamono210.epel"},
}


def observer_hashes():
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in ("observer.py", "probe.py")}


def inputs():
    original = read(FIXTURES / "inputs.json")
    extra = read(FIXTURES / "standard-inputs.json")
    need(set(original) == set(LEGACY) and set(extra) == set(CASES) - set(LEGACY), "input inventory")
    return {**original, **extra}


def names():
    return sorted({name for roles in REQUIREMENTS.values() for name in roles.values()}
                  | {inputs()["self"]["role"]})


def dependencies(case):
    return [
        {"path": path, "name": name, "src": URL, "version": REVISION}
        for path, name in REQUIREMENTS.get(case, {}).items()
    ]


def check_input(root, case, spec):
    import yaml

    deps = dependencies(case)
    paths = {p.relative_to(root).as_posix() for p in root.rglob("requirements.yml")}
    need(paths == {d["path"] for d in deps}, "wrong requirements inventory")
    for dep in deps:
        content = yaml.safe_load((root / dep["path"]).read_bytes())
        need(content == {"roles": [{k: dep[k] for k in ("name", "src", "version")}]},
             "role name, source or revision differs from the pin")
    play = yaml.safe_load((root / spec["playbook"]).read_bytes())
    expected = [spec["role"]] if case == "self" else [d["name"] for d in deps]
    need(play[0].get("roles", []) == expected, "wrong playbook references")
    need(not (root / ".ansible-lint").exists(), "project root override")
    if case in ("none", "normal", "negative"):
        need(not (root / "molecule").exists(), "unexpected scenario")
    return deps


def one(rows, label):
    need(len(rows) == 1, f"expected one {label}, found {len(rows)}")
    return rows[0]


def check_lint(case, root, trace, rc, target):
    starts = [e for e in trace if e["event"] == "start" and e["tool"] == "ansible-lint"]
    need([e["argv"] for e in starts] == [["--version"], []], "version and bare lint required")
    version, lint = starts
    need(lint["cwd"] == str(root) and lint["environment"] == dict.fromkeys(VARIABLES, "unset"),
         "unexpected lint cwd or environment")

    def events(kind):
        return [e for e in trace if e["event"] == kind and e["pid"] == lint["pid"]
                and e["tool"] == "ansible-lint"]

    need(any(e["project"] == str(root) and e["reason"] == ".git directory"
             for e in events("root")), "missing Git project marker")
    opts = one(events("options"), "lint options")
    need(opts["project"] == str(root) and not opts["offline"] and not opts["nodeps"]
         and not opts["mocks"] and not opts["lint_config"] and not opts["skip_list"],
         "nonstandard lint options")
    runtime = one(events("runtime"), "lint runtime")
    checked = one(events("checked"), "checked files")
    need(target in checked["files"], "playbook not checked")
    if case == "self":
        need({str(root/"meta/main.yml"), str(root/"tasks/main.yml")} <= set(checked["files"]),
             "self metadata or tasks not checked")
    syntax = one([
        e for e in trace if e["event"] == "start" and e["tool"] == "ansible-playbook"
        and "--syntax-check" in e["argv"]
        and any(str(root / a) == target for a in e["argv"] if not a.startswith("-"))
    ], "target syntax check")
    diagnostics = one(events("diagnostics"), "final diagnostics")
    need(syntax["cwd"] == str(root) and syntax["ppid"] == lint["pid"]
         and lint["time_ns"] < runtime["time_ns"] < syntax["time_ns"]
         < checked["time_ns"] < diagnostics["time_ns"], "wrong syntax check or event order")
    expected = read(SOURCE / "tests/negative-expected.json")
    violations = [{"rule": "name[missing]", "file": "playbook.yml", "line": 6, "count": 1}]
    need(expected["exit_code"] == 2 and expected["violations"] == violations, "negative fixture drift")
    expected_rc = expected["exit_code"] if case == "negative" else 0
    findings = [{"rule": v["rule"], "file": str(root / v["file"]), "line": v["line"]}
                for v in expected["violations"]] if case == "negative" else []
    need(type(rc) is int and rc == expected_rc, f"unexpected real lint exit {rc}")
    need(diagnostics["findings"] == findings and type(diagnostics["count"]) is int
         and diagnostics["count"] == len(findings), "unexpected lint diagnostics")
    return version, lint, runtime, opts, syntax, checked, diagnostics


def check_inventory(state, root, target, home, standard, expected):
    """Require a snapshot of every search directory, including the empty ones."""
    playdir = Path(target).parent
    dirs = {*standard, str(root), str(root / "roles"), str(root / ".ansible/roles"),
            str(playdir), str(playdir / "roles")}
    need(state["home"] == str(home) and state["roles_paths"] == standard
         and state["roles_paths_origin"] == "default"
         and state["environment"] == dict.fromkeys(VARIABLES, "unset")
         and state["cache"] == str(root / ".ansible") and type(state["cache_exists"]) is bool,
         "nonstandard environment or search paths")
    need("ansible_cfg" in state and "cfg_origin" in state, "missing effective configuration")
    inventory = {d: {} for d in dirs}
    for path, link in expected:
        inventory[str(path.parent)][path.name] = {
            "path": str(path), "realpath": str(root if link else path),
            "link": link, "version": None if link else REVISION,
        }
    need(state["entries"] == inventory, "unexpected role inventory, revision or real path")


def check_installs(case, trace, version, lint, before, syntax, consumer, root, cache, user_roles):
    # The consumer and lint can install the *same name* in different locations.
    # Match every Galaxy process to its own successful installation.
    plan = []
    roles = REQUIREMENTS.get(case, {})
    if case == "preinstall":
        plan.append(("consumer", EXTERNAL, user_roles))
    else:
        need(consumer is None, "unexpected consumer step")
    if SCENARIO in roles:
        plan.append(("orb", SCENARIO, user_roles))
    if EXTERNAL in roles:
        plan.append(("lint", EXTERNAL, cache))
    calls = [e for e in trace if e["event"] == "start" and e["tool"] == "ansible-galaxy"
             and "install" in e["argv"]]
    installed = [e for e in trace if e["event"] == "installed"]
    need(len(calls) == len(installed) == len(plan), "missing or extra install")
    result = []
    for call, done, (actor, source, dest) in zip(calls, installed, plan):
        start, end = call["time_ns"], done["time_ns"]
        name = roles[source]
        path = str(dest / name)
        args = ["install", "-r", source]
        if actor == "lint":
            args = ["role", "install", "-r", str(root/source), "--roles-path", str(cache)]
            need(call["ppid"] == lint["pid"] and lint["time_ns"] < start < end < syntax["time_ns"],
                 "not installed by lint before syntax check")
        elif actor == "consumer":
            need(consumer and call["ppid"] == consumer["pid"]
                 and consumer["start_ns"] < start < end < consumer["end_ns"] < version["time_ns"],
                 "missing independent consumer installation")
        else:
            need(version["time_ns"] < start < end < before["time_ns"], "wrong Orb install time")
        need(call["cwd"] == str(root) and call["argv"] == args and call["pid"] == done["pid"]
             and done["tool"] == "ansible-galaxy" and done["name"] == name
             and done["path"] == done["realpath"] == path and done["src"] == URL
             and done["revision"] == REVISION, f"{actor}: wrong source, revision or installation")
        result.append(dict(actor=actor, requirements=source, argv=args, start_ns=start, **done))
    return result


def receipt(ctx, before, after, trace, rc, consumer):
    case, root, initial = ctx["case"], Path(ctx["root"]), ctx["initial"]
    spec = inputs()[case]
    need(ctx["git"] == {"root": str(root), "commit": spec["commit"],
                        "tree": spec.get("standalone_tree", spec["tree"])}, "wrong standalone Git input")
    need(ctx["observer_sha256"] == observer_hashes(), "different observer or probe")
    lock = read(SOURCE / "python-install-lock.json")
    tools = {d["name"]: d["version"] for d in lock["fixed_set"]["distributions"]
             if d["name"] in ("ansible", "ansible-core", "ansible-lint", "ansible-compat")}
    need(len(tools) == 4 and ctx["versions"] == tools
         and ctx["python"] == lock["base_environment"]["interpreter_version"],
         "unexpected Python or Ansible versions")
    need(ctx["input"] == spec and ctx["dependencies"] == dependencies(case)
         and ctx["named_inputs"] == names(), "wrong input or dependency pins")
    need(ctx["target_release"] == "3.0.0" and root.is_absolute() and root != Path("/")
         and ctx["online"]["url"] == (URL if ctx["dependencies"] else ctx["source_repository"] + ".git")
         and re.fullmatch("[0-9a-f]{40}", ctx["online"]["reachable_head"]), "wrong source or project")
    need(not any(e["event"] == "probe-error" for e in trace), "incomplete probe")
    target = str(root / spec["playbook"])
    version, lint, runtime, opts, syntax, checked, diag = check_lint(case, root, trace, rc, target)
    tool = one([e for e in trace if e["event"] == "start" and e["tool"] == "ansible-galaxy"
                and e["argv"] == ["--version"]], "Galaxy observer startup")
    need(initial["time_ns"] < tool["time_ns"] < version["time_ns"] < before["time_ns"]
         < lint["time_ns"] < diag["time_ns"] < after["time_ns"], "wrong snapshot order")
    if case == "preinstall":
        need(consumer and tool["time_ns"] < consumer["start_ns"], "consumer ran before setup")
    home = Path(initial["home"])
    user_roles, cache = home / ".ansible/roles", root / ".ansible/roles"
    paths = [str(user_roles), "/usr/share/ansible/roles", "/etc/ansible/roles"]
    search = [str(cache)] + ([str(root / "roles")] if EXTERNAL in REQUIREMENTS.get(case, {}) else []) + paths
    need(runtime["project"] == str(root) and runtime["isolated"] is True
         and runtime["cache"] == str(cache.parent) and runtime["roles"] == search,
         "wrong runtime project, cache or search order")
    installs = check_installs(case, trace, version, lint, before, syntax, consumer, root, cache, user_roles)
    placed = [(Path(i["path"]), False) for i in installs]
    if case == "self":
        placed.append((cache / spec["role"], True))
    need(initial["cache_exists"] is False and before["cache_exists"] is False
         and after["cache_exists"] is True, "cache not isolated")
    for state, expected in ((initial, []), (before, [p for p in placed if p[0].parent == user_roles]),
                            (after, placed)):
        check_inventory(state, root, target, home, paths, expected)
    need(all((s["ansible_cfg"], s["cfg_origin"]) == (initial["ansible_cfg"], initial["cfg_origin"])
             for s in (before, after)), "effective configuration changed")

    resolved = [e for e in trace if e["event"] == "role" and e["pid"] == syntax["pid"]]
    # The isolated path precedes global roles. In the preinstall control the
    # consumer copy must exist before lint, but is not the copy lint selects.
    origins = {}
    for path, link in placed:
        origins[path.name] = dict(name=path.name, path=str(path), is_symlink=link,
                                  realpath=str(root if link else path),
                                  source=ctx["source_repository"] if link else URL,
                                  revision=spec["commit"] if link else REVISION)
    need(sorted(r["name"] for r in resolved) == sorted(origins), "unexpected or missing role resolution")
    parent = Path(target).parent
    for r in resolved:
        need(r["tool"] == "ansible-playbook" and syntax["time_ns"] < r["time_ns"] < checked["time_ns"]
             and r["searches"] == [str(parent / "roles"), *search, str(parent)]
             and r["path"] == r["realpath"] == origins[r["name"]]["realpath"],
             "wrong search order or role resolution")

    def argv(actor):
        return [i["argv"] for i in installs if i["actor"] == actor]

    return {
        **ctx, "result": "passed", "before_lint": before, "after_lint": after, "trace": trace,
        "consumer": consumer, "installs": installs, "project_reason": ".git directory",
        "runtime": runtime, "lint_options": opts, "lint_argv": lint["argv"], "lint_exit": rc,
        "diagnostics": diag["findings"], "diagnostic_count": diag["count"],
        "checked_files": checked["files"], "playbook_syntax_checks": [syntax],
        "resolved_roles": resolved, "role_origins": origins,
        "role_origin": next(iter(origins.values())) if len(origins) == 1 else None,
        "orb_install_count": len(argv("orb")), "orb_install_argv": argv("orb"),
        "lint_install_argv": argv("lint"), "consumer_install_argv": argv("consumer"),
    }


def replay(report):
    """Recompute every derived field from the raw inputs without a job filesystem."""
    rebuilt = receipt(report, report["before_lint"], report["after_lint"], report["trace"],
                      report["lint_exit"], report["consumer"])
    need(json.dumps(rebuilt, sort_keys=True) == json.dumps(report, sort_keys=True),
         "reported result differs from the observed events")
