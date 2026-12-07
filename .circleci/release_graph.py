"""Evaluate the two compiled workflows for a production tag, without running a job."""

import importlib
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / "omitted-roles"))
from evidence import CASES, ROUTES

regression = importlib.import_module("runtime-regression")
SETUP = "lint-pack"
TEST = "test-deploy"
CONTINUE = SETUP + "/orb-tools/continue"
GATE = TEST + "/release-gate"
PUBLISH = TEST + "/orb-tools/publish"
FIXTURES = {f"omitted-{route}-{case}" for route in ROUTES for case in CASES}
REQUIRED = {
    SETUP: {"orb-tools/lint", "orb-tools/pack", "orb-tools/review", "shellcheck/check", "orb-tools/continue"},
    TEST: {"omitted-pack", "omitted-results", "orb-tools/pack", "validate-execute-config",
           "verify-execute-config-evidence", "runtime-regression", "release-gate", "orb-tools/publish",
           *FIXTURES, *regression.DEFAULT, *regression.PYTHON, *regression.INSTALL_JOBS},
}
ALL = {scope + "/" + name for scope, names in REQUIRED.items() for name in names}


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def tag_included(filters, tag):
    """A tag event uses the job's tag filters. Reject unrecognised filter forms."""
    if not isinstance(filters, dict) or not set(filters) <= {"tags", "branches"}:
        raise ValueError(f"unsupported workflow filter: {filters!r}")
    spec = filters.get("tags")
    if not spec:
        return False
    check(isinstance(spec, dict) and len(spec) == 1, f"unsupported tag filter: {spec!r}")
    kind, values = next(iter(spec.items()))
    check(kind in ("only", "ignore"), f"unsupported tag filter: {kind}")
    values = values if isinstance(values, list) else [values]
    check(all(isinstance(v, str) for v in values), "tag patterns must be strings")
    hit = any(bool(re.fullmatch(v[1:-1], tag)) if v.startswith("/") and v.endswith("/")
              else tag == v for v in values)
    return hit if kind == "only" else not hit


def inventory(configs):
    graph = {}
    for scope, d in configs.items():
        for entry in d["workflows"][scope]["jobs"]:
            name, params = (entry, {}) if isinstance(entry, str) else next(iter(entry.items()))
            params = params or {}
            node = scope + "/" + name
            check(node not in graph, "duplicate job: " + node)
            local = params.get("requires", [])
            check(all(isinstance(n, str) for n in local), "non-success dependency at " + node)
            if "upstream" in params:
                check(params["upstream"] == {n: ["success"] for n in local}, "flexible dependency at " + node)
            deps = [scope + "/" + n for n in local]
            if scope == TEST and not local:
                deps.append(CONTINUE)
            runs = [step["run"] for step in d["jobs"][name]["steps"]
                    if isinstance(step, dict) and isinstance(step.get("run"), dict)]
            graph[node] = {"requires": deps, "filters": params.get("filters", {}),
                           "steps": [r.get("name") or r["command"].partition("\n")[0] for r in runs]}
    return graph


def ancestors(nodes, root):
    found = set()
    def visit(node, trail):
        check(node in nodes, "missing tag job: " + node)
        check(node not in trail, "dependency cycle at " + node)
        if node not in found:
            for dep in nodes[node]["requires"]:
                visit(dep, trail | {node})
            found.add(node)
    visit(root, set())
    return found


def check_commands(configs):
    def runs(scope, job):
        return [step["run"] for step in configs[scope]["jobs"][job]["steps"]
                if isinstance(step, dict) and isinstance(step.get("run"), dict)]

    def require_script(scope, job, text):
        check(any(text in r["command"] for r in runs(scope, job)), f"{scope}/{job}: missing {text}")

    for scope, purpose in ((SETUP, "injection"), (TEST, "publication")):
        for script in ("verify-packed-orb.sh", "test-compare-baseline.sh", "verify-packed-baseline.sh",
                       "verify-packed-install.sh"):
            check(any(script in r["command"] and purpose in r["command"] for r in runs(scope, "orb-tools/pack")),
                  f"{scope}/orb-tools/pack: missing {script} {purpose}")
    def environment(scope, job, name):
        matches = [r["environment"] for r in runs(scope, job) if r.get("name") == name]
        check(len(matches) == 1, f"{scope}/{job}: missing compiled step {name}")
        return matches[0]

    continuation = environment(SETUP, "orb-tools/continue", "Continuing To Orb Testing And Deployment")
    check(continuation["ORB_VAL_CONTINUE_CONFIG_PATH"] == ".circleci/test-deploy.yml"
          and continuation["ORB_VAL_INJECT_ORB"] is True and continuation["ORB_VAL_ORB_NAME"] == "ansible-lint",
          "setup does not continue with the candidate injected as ansible-lint")
    review = environment(SETUP, "orb-tools/review", "Review Best Practices")
    exclusions = review["ORB_VAL_RC_EXCLUDE"].split(",")
    check(review["ORB_VAL_ORB_NAME"] == "ansible-lint" and not {"RC010", "RC011"}.intersection(exclusions),
          "tag review excludes a mandatory rule")
    require_script(SETUP, "orb-tools/review", "verify-rc010.py")
    require_script(TEST, "validate-execute-config", "validate-execute-config.py check")
    require_script(TEST, "verify-execute-config-evidence", "validate-execute-config.py confirm")
    require_script(TEST, "omitted-results", "evidence.py aggregate")
    require_script(TEST, "runtime-regression", "runtime-regression.py")
    require_script(TEST, "release-gate", "release_gate.py")
    for job in FIXTURES | set(regression.DEFAULT) | set(regression.PYTHON):
        check(any(r["command"].strip() == "ansible-lint" for r in runs(TEST, job)), job + ": missing execute")
    both = [r for r in runs(TEST, "both-flags-test") if "PARAM_MOLECULE_ROLE_TEST" in r.get("environment", {})]
    check(len(both) == 1 and all(both[0]["environment"].get(k) is True for k in
          ("PARAM_MOLECULE_ROLE_TEST", "PARAM_MOLECULE_PLAYBOOK_TEST")), "default both flags did not compile to true")
    publish = runs(TEST, "orb-tools/publish")
    guard, = [i for i, r in enumerate(publish) if "release-gate.json" in r["command"]
              and "confirmed-execute-config.json" in r["command"]]
    action, = [i for i, r in enumerate(publish) if r.get("environment", {}).get("ORB_VAL_PUB_TYPE") == "production"]
    check(guard < action, "production runs before the evidence check")


def blockers(statuses, expected):
    return {name: statuses.get(name, "missing") for name in sorted(expected) if statuses.get(name) != "success"}


def evaluate(graph, tag, statuses):
    active = {n: row for n, row in graph.items() if tag_included(row["filters"], tag)}
    check(ALL <= active.keys(), "tag filters exclude: " + ", ".join(sorted(ALL - active.keys())))
    check(ALL <= ancestors(active, PUBLISH), "production does not wait for all mandatory jobs")
    check(ALL - {PUBLISH} <= ancestors(active, GATE), "release-gate does not wait for all validation jobs")
    bad = blockers(statuses, ALL - {PUBLISH})
    check(not bad, "required job status: " + str(bad))


def exercise(configs, tag):
    check_commands(configs)
    graph = inventory(configs)
    normal = dict.fromkeys(ALL - {PUBLISH}, "success")
    evaluate(graph, tag, normal)
    cases = [{"job": PUBLISH, "input": "all successful", "publish_prerequisites": "met"}]
    for node in sorted(ALL - {PUBLISH}):
        for mutation in ("failed", "not_run", "missing", "skipped", "filtered"):
            changed = dict(normal)
            model = graph
            if mutation == "filtered":
                model = dict(graph)
                model[node] = {**graph[node], "filters": {"tags": {"ignore": "/.*/"}}}
            elif mutation == "missing":
                del changed[node]
            else:
                changed[node] = mutation
            try:
                evaluate(model, tag, changed)
            except ValueError as error:
                check(node in str(error), "unrelated rejection: " + str(error))
                cases.append({"job": node, "input": mutation, "publish_prerequisites": "unmet", "reason": str(error)})
            else:
                raise ValueError(f"accepted {mutation} for {node}")
    for row in graph.values():
        row["active_on_tag"] = tag_included(row["filters"], tag)
    return {"tag": tag, "setup_to_continuation": {"job": CONTINUE, "config": ".circleci/test-deploy.yml",
            "injected_orb": "ansible-lint"}, "jobs": graph, "tests": cases}
