"""Offline tests for the 3.0.0 observations and their replay in the collector."""

from copy import deepcopy
from itertools import product
import json
import sys
import unittest

sys.dont_write_bytecode = True
import standard

ROUTES = ("default", "python")
CASES = ("external", "self", "scenario", "none", "mixed", "preinstall", "normal", "negative")
VARIABLES = ("ANSIBLE_HOME", "ANSIBLE_LIBRARY", "ANSIBLE_ROLES_PATH", "ANSIBLE_COLLECTIONS_PATH")
ROOT, HOME = "/project", "/home/test"
CACHE, USER = ROOT + "/.ansible/roles", HOME + "/.ansible/roles"
REPO = "https://github.com/circleci-orbs-mamono210/ansible-lint"
URL = "https://github.com/ansible-roles-mamono210/epel.git"
PIN = "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
EXTERNAL, SCENARIO = "roles/requirements.yml", "molecule/default/requirements.yml"
SELF, ROLE, LOCAL = "mamono210.omitted_self", "mamono210.epel", "mamono210.scenario_epel"
MIXED = ("fixture_playbook_epel", "fixture_molecule_epel")
MISSING = object()


def observations(case, route):
    """Model the consumer, Orb and lint as distinct processes on one timeline."""
    spec = standard.inputs()[case]
    git = dict(root=ROOT, commit=spec["commit"], tree=spec.get("standalone_tree", spec["tree"]))
    target = ROOT + "/" + spec["playbook"]
    parent = target.rsplit("/", 1)[0]
    external = {"external": ROLE, "preinstall": ROLE, "mixed": MIXED[0]}.get(case)
    scenario = {"scenario": LOCAL, "mixed": MIXED[1]}.get(case)
    deps = [dict(path=path, name=name, src=URL, version=PIN)
            for path, name in ((EXTERNAL, external), (SCENARIO, scenario)) if name]
    paths = [USER, "/usr/share/ansible/roles", "/etc/ansible/roles"]
    search = [CACHE] + ([ROOT + "/roles"] if external else []) + paths
    entries = {d: {} for d in [*paths, CACHE, ROOT, ROOT + "/roles", parent, parent + "/roles"]}
    trace = []

    def snapshot(t):
        return dict(time_ns=t, home=HOME, cache=ROOT + "/.ansible", cache_exists=t == 23,
                    environment=dict.fromkeys(VARIABLES, "unset"), ansible_cfg=None, cfg_origin="none",
                    roles_paths=paths.copy(), roles_paths_origin="default", entries=deepcopy(entries))

    def start(t, tool, args, ppid=1):
        trace.append(dict(event="start", tool=tool, pid=t, time_ns=t, ppid=ppid, argv=args,
                          cwd=ROOT, environment=dict.fromkeys(VARIABLES, "unset")))

    def install(t, name, dest, args, ppid):
        start(t, "ansible-galaxy", args, ppid)
        path = dest + "/" + name
        entries[dest][name] = dict(path=path, realpath=path, link=False, version=PIN)
        trace.append(dict(event="installed", tool="ansible-galaxy", pid=t, time_ns=t + 1,
                          name=name, path=path, realpath=path, src=URL, revision=PIN))

    def lint(t, event, **data):
        trace.append(dict(event=event, tool="ansible-lint", pid=11, time_ns=t, **data))

    ctx = dict(case=case, route=route, target_release="3.0.0", input=spec, root=ROOT, git=git,
               python="3.14.10", versions={"ansible": "14.5.0", "ansible-core": "2.21.5",
                                         "ansible-lint": "26.10.1", "ansible-compat": "26.10.0"},
               dependencies=deps, named_inputs=sorted([SELF, ROLE, LOCAL, *MIXED]), initial=snapshot(1),
               source_repository=REPO, observer_sha256=standard.observer_hashes(),
               online=dict(url=URL if deps else REPO + ".git", reachable_head=PIN))
    start(2, "ansible-galaxy", ["--version"])
    consumer = None
    if case == "preinstall":
        consumer = dict(start_ns=3, end_ns=6, pid=30)
        install(4, ROLE, USER, ["install", "-r", EXTERNAL], 30)
    start(7, "ansible-lint", ["--version"])
    if scenario:
        install(8, scenario, USER, ["install", "-r", SCENARIO], 80)
    before = snapshot(10)
    start(11, "ansible-lint", [])
    lint(12, "root", project=ROOT, reason=".git directory")
    lint(13, "options", project=ROOT, offline=False, nodeps=False, mocks=[], lint_config=None, skip_list=[])
    lint(14, "runtime", project=ROOT, cache=ROOT + "/.ansible", isolated=True, roles=search)
    if external:
        install(15, external, CACHE, ["role", "install", "-r", ROOT + "/" + EXTERNAL,
                                      "--roles-path", CACHE], 11)
    files = [target]
    if case == "self":
        entries[CACHE][SELF] = dict(path=CACHE + "/" + SELF, realpath=ROOT, link=True, version=None)
        files += [ROOT + "/meta/main.yml", ROOT + "/tasks/main.yml"]
    start(18, "ansible-playbook", ["--syntax-check", "-vv", spec["playbook"]], 11)
    for name in [d["name"] for d in deps] + ([SELF] if case == "self" else []):
        resolved = (entries[CACHE].get(name) or entries[USER][name])["realpath"]
        trace.append(dict(event="role", pid=18, tool="ansible-playbook", time_ns=19, name=name,
                          path=resolved, realpath=resolved, searches=[parent + "/roles", *search, parent]))
    lint(21, "checked", files=files)
    findings = [dict(file=target, line=6, rule="name[missing]")] if case == "negative" else []
    lint(22, "diagnostics", findings=findings, count=len(findings))
    return dict(ctx=ctx, before=before, after=snapshot(23), trace=trace,
                rc=2 if case == "negative" else 0, consumer=consumer)


class StandardTests(unittest.TestCase):
    def reject(self, data, path, *values, replay=False):
        """Change one observation before validation, or one field of a serialized receipt."""
        for value in values:
            with self.subTest(path=path, value="missing" if value is MISSING else value):
                changed = deepcopy(data)
                node = changed
                for key in path[:-1]:
                    node = node[key]
                if value is MISSING:
                    del node[path[-1]]
                else:
                    node[path[-1]] = value
                with self.assertRaises((ValueError, KeyError)):
                    if replay:
                        standard.replay(changed)
                    else:
                        standard.receipt(**changed)

    def test_complete_receipts_and_replay(self):
        actors = {"external": ["lint"], "scenario": ["orb"], "mixed": ["orb", "lint"],
                  "preinstall": ["consumer", "lint"]}
        for route, case in product(ROUTES, CASES):
            with self.subTest(route=route, case=case):
                raw = observations(case, route)
                report = json.loads(json.dumps(standard.receipt(**raw)))
                self.assertEqual(report["result"], "passed")
                self.assertEqual([i["actor"] for i in report["installs"]], actors.get(case, []))
                standard.replay(report)
                for i in range(len(report["installs"])):
                    self.reject(report, ("installs", i, "actor"), "other", replay=True)
                self.reject(raw, ("ctx", "git", "commit"), "0" * 40)
                self.reject(raw, ("ctx", "versions"), {}, MISSING)
                self.reject(raw, ("ctx", "python"), "9.99", MISSING)
                self.reject(raw, ("before", "cache_exists"), True, MISSING)
                self.reject(raw, ("ctx", "observer_sha256"), {}, MISSING)
                for i in range(len(raw["trace"])):
                    self.reject(raw, ("trace", i), MISSING)
                for key in ("lint_exit", "installs", "diagnostics", "diagnostic_count", "role_origins",
                            "checked_files", "orb_install_argv", "lint_install_argv", "resolved_roles",
                            "consumer_install_argv", "orb_install_count", "playbook_syntax_checks"):
                    self.reject(report, (key,), MISSING, "corrupt", replay=True)

    def test_lint_environment_and_diagnostics(self):
        for route, case in product(ROUTES, ("normal", "negative")):
            with self.subTest(route=route, case=case):
                raw = observations(case, route)
                i = next(i for i, event in enumerate(raw["trace"]) if event.get("argv") == [])
                for source in (("ctx", "initial"), ("before",), ("trace", i), ("after",)):
                    for variable in VARIABLES:
                        self.reject(raw, (*source, "environment", variable), "set", "empty", MISSING)
                self.reject(raw, ("rc",), 2 if case == "normal" else 0, None, False)
                diag = ("trace", -1)
                self.reject(raw, (*diag, "count"), 9, MISSING, False)
                self.reject(raw, (*diag, "findings"), MISSING)
                finding = dict(rule="name[missing]", file=ROOT + "/playbook.yml", line=6)
                self.reject(raw, diag, dict(raw["trace"][-1], findings=[finding] * 2, count=2))
                if case == "negative":
                    self.reject(raw, diag, dict(raw["trace"][-1], findings=[], count=0))
                    for key, wrong in (("file", "/other.yml"), ("line", 7), ("rule", "name[casing]")):
                        self.reject(raw, (*diag, "findings", 0, key), wrong, MISSING)

    def test_installs_and_resolution(self):
        for route, case in product(ROUTES, CASES):
            with self.subTest(route=route, case=case):
                raw = observations(case, route)
                trace = raw["trace"]
                self.reject(raw, ("ctx", "initial", "cache_exists"), True)
                self.reject(raw, ("before", "entries", USER), MISSING)
                self.reject(raw, ("after", "entries", CACHE), MISSING)
                self.reject(raw, ("trace",), trace + [{"event": "probe-error"}])
                extra = [dict(event="start", tool="ansible-galaxy", argv=["install", "-r", EXTERNAL]),
                         dict(event="installed", tool="ansible-galaxy")]
                self.reject(raw, ("trace",), trace + extra)
                if case == "preinstall":
                    self.reject(raw, ("consumer",), None)
                    self.reject(raw, ("before", "entries", USER), {})
                if case == "self":
                    self.reject(raw, ("after", "entries", CACHE, SELF, "realpath"), CACHE)
                if raw["ctx"]["dependencies"]:
                    self.reject(raw, ("ctx", "dependencies", 0, "version"), "0" * 40)
                    self.reject(raw, ("ctx", "dependencies", 0, "src"), REPO)
                    # Keep all cache and role records but remove Galaxy processes and completions.
                    self.reject(raw, ("trace",), [e for e in trace if e["event"] != "installed"
                                                 and "install" not in e.get("argv", [])])
                for i, event in enumerate(trace):
                    path = ("trace", i)
                    if event["event"] == "installed":
                        for key in ("src", "revision", "path", "realpath", "name"):
                            self.reject(raw, (*path, key), "other", MISSING)
                        self.reject(raw, (*path, "pid"), 99)
                        self.reject(raw, (*path, "time_ns"), 24)
                    elif "install" in event.get("argv", []):
                        self.reject(raw, (*path, "argv"), ["install", "-r", "other.yml"])
                        self.reject(raw, (*path, "time_ns"), 1)
                        if event["ppid"] in (11, 30):
                            self.reject(raw, (*path, "ppid"), 99)
                    elif event["event"] == "role":
                        self.reject(raw, (*path, "searches"), [CACHE])
                        self.reject(raw, (*path, "realpath"), "/other")
                        self.reject(raw, (*path, "pid"), 99)
                    elif event["event"] == "runtime":
                        self.reject(raw, (*path, "roles"), [CACHE])


if __name__ == "__main__":
    unittest.main()
