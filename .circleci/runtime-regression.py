"""Check the execute regression reports and #5586 scenario controls from one workflow."""

import argparse
import os
from pathlib import Path
import shutil
import sys

import yaml

import runtime_roles

sys.path.insert(0, str(Path(__file__).resolve().parent / "omitted-roles"))
from evidence import LOCK, ORB, ROUTES, SOURCE, api, digest, git, items, need, passed, read, save, select

V3 = "3.0.0"
DEFAULT = {
    "normal-test": "normal", "negative-test": "negative",
    "resource-class-test": "resource-class", "custom-image-test": "custom-image",
}
PYTHON = {
    "python-install-test": "normal", "python-molecule-test": "molecule",
    "python-negative-test": "negative", "python-resource-class-test": "resource-class",
    "python-direct-docker-test": "normal", "python-install-first-test": "plain",
    "python-reinstall-test": "plain", "python-pip-settings-test": "plain",
}
# These jobs validate the executor or exercise install without calling execute.
INSTALL_JOBS = ("python-executor-test", "python-failure-test", "python-explicit-image-test", "default-install-test")
SCENARIO = ["install", "-r", "molecule/default/requirements.yml"]


def execute_jobs(target_release):
    """The standard Git-root matrix has its own receipts."""
    need(target_release == V3, "unsupported regression target")
    return {**DEFAULT, **PYTHON}


def job_url(job):
    return f"https://circleci.com/gh/{ORB}/{job['job_number']}"


def python_result(report):
    checks = report["checks"]
    required = {"T12", "T13", "T14"}
    if report["case"] != "normal":
        required.add("T17")
    if report["case"] == "negative":
        required.add("T18")
    need(required <= checks.keys() and all(v is True for v in checks.values()), "missing or failed Python checks")
    observed = {c["id"]: c["observed"] for c in report["phases"]["after-execute"]["checks"]}
    calls = observed["T12"]["calls"]
    lint = calls[-1]
    need(lint["name"] == "ansible-lint" and all(c["exit_code"] == 0 for c in calls[:-1]),
         "unexpected final command or failed setup")
    galaxy = [c["arguments"] for c in calls[:-1] if c["name"] == "ansible-galaxy"]
    roles = [{"name": r["name"], "version": r["installed"]} for r in observed.get("T17", {}).get("roles", [])]
    snapshots = observed.get("T17", {}).get("role_snapshots", {})
    return galaxy, roles, snapshots, {"argv": lint["arguments"], "exit_code": lint["exit_code"],
                                     "violations": observed["T13"].get("violations", [])}


def runtime_result(name, case, report, job, sha, expectations):
    need((report["result"], report["commit"], report["case"], report["job_url"]) ==
         ("passed", sha, case, job_url(job)), f"{name}: foreign or unsuccessful job report")
    if name in DEFAULT:
        galaxy, roles, lint = report["pre_lint_galaxy"], report["installed_roles"], report["lint"]
        snapshots = report.get("role_snapshots", {})
    else:
        need(report["job"] == name, f"{name}: Python job name mismatch")
        galaxy, roles, snapshots, lint = python_result(report)
    need(case in expectations, f"{name}: unsupported regression case {case}")
    calls, target_roles, lint_roles = expectations[case]
    need(galaxy == calls and roles == target_roles, f"{name}: wrong pre-lint Galaxy sequence or role revisions")
    before = {role["name"]: role["version"] for role in target_roles}
    after = {**before, **{role["name"]: role["version"] for role in lint_roles}}
    need(snapshots == ({"before": before, "after": after} if lint_roles else {}),
         f"{name}: wrong role revisions at lint entry or exit")
    violations = read(SOURCE / "tests/negative-expected.json")["violations"] if case == "negative" else []
    expected_exit = 2 if case == "negative" else 0
    need(lint == {"argv": [], "exit_code": expected_exit, "violations": violations},
         f"{name}: unexpected final lint invocation, exit or finding")
    return {"case": case, "job": job["job_number"], "job_url": job_url(job), "pre_lint_galaxy": galaxy,
            "installed_roles": roles, "lint_installed_roles": lint_roles, "role_snapshots": snapshots, "lint": lint}


def expectations():
    def pinned(path):
        role, = yaml.safe_load((SOURCE / path).read_bytes())["roles"]
        need(role["version"] == runtime_roles.PIN, "unexpected regression fixture revision")
        return {"name": role["name"], "version": role["version"]}

    role_scenario = pinned("test_resources/molecule/default/requirements.yml")
    play_scenario = pinned("tests/fixtures/playbook/molecule/default/requirements.yml")
    external = pinned("tests/fixtures/playbook/roles/requirements.yml")
    # Each tuple records pre-lint requests, scenario roles and roles installed by lint.
    play = ([SCENARIO], [play_scenario], [external])
    return {"normal": ([], [], []), "negative": ([], [], []), "plain": ([], [], []),
            "molecule": ([SCENARIO], [role_scenario], []), "resource-class": play, "custom-image": play}


def require_release(record, target_release):
    need(record.get("target_release") == target_release == V3, "wrong scenario evidence release")


def scenario_controls(work, pack, jobs, sha, pipeline, workflow, target_release=V3):
    controls = read(work / "scenario-controls.json")
    require_release(pack, target_release)
    require_release(controls, target_release)
    source = work / "omitted-pack"
    raw = (source / "orb.yml").read_bytes()
    caller = (SOURCE / ".circleci/test-deploy.yml").read_bytes()
    need(pack["orb_commit"] == sha and pack["pipeline_id"] == pipeline
         and digest(raw) == pack["yaml_sha256"] and (source / "caller.yml").read_bytes() == caller
         and digest(caller) == pack["caller_sha256"], "foreign injection pack or caller")
    common = {"result": "passed", "orb_commit": sha, "workflow": workflow, "pipeline_id": pipeline,
              "yaml_sha256": pack["yaml_sha256"], "caller_sha256": pack["caller_sha256"],
              "pack_job_url": pack["pack_job_url"], "pipeline_number": pack["pipeline_number"]}
    need(all(controls[k] == v for k, v in common.items()), "scenario controls differ from the candidate or pack")
    spec = read(SOURCE / LOCK)["scenario"]
    need(git(SOURCE, "rev-parse", sha + ":" + spec["path"]) == spec["tree"], "scenario input tree mismatch")
    need(len(controls["runs"]) == len(ROUTES), "expected the two #5586 C5 scenario runs")
    for route in ROUTES:
        run = select(controls["runs"], "route", route)
        name = f"omitted-{route}-scenario"
        job = select(jobs, "name", name)
        passed(job)
        r = read(work / (name + ".json"))
        require_release(r, target_release)
        need(all(run[k] == r[k] for k in run), name + ": summary differs from the original run")
        expected = {"result": "passed", "case": "scenario", "route": route, "workflow": workflow,
                    "source_commit": sha, "pipeline_id": pipeline, "input": spec, "pack_job": pack["pack_job"],
                    "caller_sha256": pack["caller_sha256"], "yaml_sha256": pack["yaml_sha256"],
                    "job": job["job_number"], "job_url": job_url(job), "orb_install_count": 1,
                    "orb_install_argv": [SCENARIO], "lint_argv": [], "lint_exit": 0, "lint_install_argv": []}
        need(all(r[k] == v for k, v in expected.items()), name + ": missing or mismatched C5 evidence")
    return controls


def verify(work, dest, target_release=V3):
    case_jobs = execute_jobs(target_release)
    need({p.name for p in work.glob("*.runtime.json")} == {name + ".runtime.json" for name in case_jobs},
         "missing or unexpected v3 regression reports")
    sha, pipeline, workflow = (os.environ[k] for k in ("CIRCLE_SHA1", "RUNTIME_PIPELINE_ID", "CIRCLE_WORKFLOW_ID"))
    need(git(SOURCE, "rev-parse", "HEAD") == sha, "foreign Orb checkout")
    p = api("pipeline/" + pipeline)
    need((p["project_slug"], p["id"], p["vcs"]["revision"]) == ("gh/" + ORB, pipeline, sha),
         "pipeline does not identify this candidate")
    workflows = items(f"pipeline/{pipeline}/workflow")
    need(select(workflows, "id", workflow)["name"] == "test-deploy", "wrong regression workflow")
    jobs = items(f"workflow/{workflow}/job")
    required = [*case_jobs, *INSTALL_JOBS, "omitted-results"]
    actual = {name: select(jobs, "name", name) for name in required}
    for job in actual.values():
        passed(job)
    pack = read(work / "omitted-pack/pack.json")
    need(pack["pipeline_number"] == p["number"], "pack pipeline number mismatch")
    controls = scenario_controls(work, pack, jobs, sha, pipeline, workflow, target_release)
    want = expectations()
    runs = {}
    for name, case in case_jobs.items():
        source = work / (name + ".runtime.json")
        runs[name] = runtime_result(name, case, read(source), actual[name], sha, want)
        runs[name]["report_sha256"] = digest(source.read_bytes())
    attempts = []
    for wf in workflows:
        if wf["name"] == "test-deploy":
            attempt_jobs = jobs if wf["id"] == workflow else items(f"workflow/{wf['id']}/job")
            for job in attempt_jobs:
                if job["name"] in ("negative-test", "python-negative-test") and job.get("job_number"):
                    attempts.append({"workflow": wf["id"], "job": job["name"], "status": job["status"],
                                     "job_url": job_url(job)})
    shutil.copyfile(work / "scenario-controls.json", dest / "scenario-controls.json")
    result = {
        "result": "passed", "commit": sha, "pipeline_id": pipeline, "pipeline_number": p["number"],
        "workflow": workflow, "job_url": os.environ["CIRCLE_BUILD_URL"],
        "orb_yaml_sha256": pack["yaml_sha256"], "pack_job_url": pack["pack_job_url"],
        "scenario_controls_job": job_url(actual["omitted-results"]),
        "scenario_input": controls["runs"][0]["input"], "execute_jobs": runs,
        "install_jobs": {n: {"status": actual[n]["status"], "job_url": job_url(actual[n])} for n in INSTALL_JOBS},
        "negative_attempts": attempts, "target_release": target_release,
    }
    save(dest / "runtime-regression.json", result)
    print(f"Verified {len(runs)} execute jobs, {len(INSTALL_JOBS)} executor/install jobs and both #5586 C5 runs.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--target-release", choices=(V3,), default=V3)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)
    try:
        verify(args.workspace, args.destination, args.target_release)
    except Exception as error:
        save(args.destination / "runtime-regression.json", {
            "result": "failed", "reason": str(error), "commit": os.environ.get("CIRCLE_SHA1"),
            "pipeline_id": os.environ.get("RUNTIME_PIPELINE_ID"), "workflow": os.environ.get("CIRCLE_WORKFLOW_ID"),
            "job_url": os.environ.get("CIRCLE_BUILD_URL"),
        })
        raise
