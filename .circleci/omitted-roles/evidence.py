"""Identify the injected Orb and verify every independent job for the selected release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit

import yaml

import standard
from check import LOCK, REPO, SOURCE, git, need, read, save

# Public API access, pagination and status checks shared with the role-side handoff.
sys.path.insert(0, str(SOURCE / ".circleci/role-handoff"))
from verify import ORB, api, download, items, passed, select

CASES = standard.LEGACY  # Imported by the 2.1.0 release graph until #5624.
ROUTES = ("default", "python")
CALLER = ".circleci/test-deploy.yml"
V3 = "3.0.0"


def plan():
    """Build a preview of the standard jobs. Do not submit or edit the caller."""
    caller = yaml.safe_load((SOURCE / CALLER).read_bytes())
    prepare = caller["commands"]["prepare-omitted"]
    setup = next(s["run"] for s in prepare["steps"] if "run" in s)
    if "--target-release" not in setup["command"]:
        setup["command"] += " --target-release 3.0.0"
    definitions = {}
    jobs = []
    names = []
    for route in ROUTES:
        key = f"omitted-{route}"
        definition = caller["jobs"][key]
        definitions[key] = definition
        definition["parameters"]["case"]["enum"] = list(standard.CASES)
        steps = definition["steps"]
        if not any(isinstance(s, dict) and "when" in s for s in steps):
            steps.insert(steps.index("ansible-lint/execute"), {"when": {
                "condition": {"equal": ["preinstall", "<< parameters.case >>"]},
                "steps": [{"run": {
                    "name": "Install the external role in a consumer step",
                    "command": "python3 /tmp/omitted-orb/.circleci/omitted-roles/check.py preinstall /tmp/omitted-evidence",
                }}],
            }})
        for case in standard.CASES:
            name = f"omitted-{route}-{case}"
            names.append(name)
            jobs.append({key: {
                "case": case, "name": name, "requires": ["omitted-pack"],
                "filters": {"tags": {"only": "/.*/"}},
            }})
    jobs.append({"omitted-results": {"requires": names, "filters": {"tags": {"only": "/.*/"}}}})
    return {"commands": {"prepare-omitted": prepare}, "jobs": definitions,
            "workflows": {"test-deploy": {"jobs": jobs}}}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def get_artifact(listing, name):
    url = select(listing, "path", "packed-orb-structure/" + name)["url"]
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    need(
        parsed.scheme == "https"
        and (host == "circleci.com" or host.endswith((".circle-artifacts.com", ".circleci.com"))),
        "unexpected artifact host",
    )
    return download(url)


def identify_member(sha, tree, pipeline, job_number, raw, injection, baseline):
    common = {
        "commit": sha,
        "purpose": "injection",
        "input_source": "src",
        "source_tree": tree,
        "result": "passed",
    }
    for record in [injection, baseline]:
        need(all(record.get(k) == v for k, v in common.items()), "wrong pack source or result")
        url = urlsplit(record["job_url"])
        need(
            url.scheme == "https"
            and url.hostname == "circleci.com"
            and url.path == f"/gh/{ORB}/{job_number}",
            "wrong pack job URL",
        )
    member_hash = digest(raw)
    need(
        injection["packed_sha256"] == baseline["candidate"]["sha256"] == member_hash
        and baseline["candidate"]["member"] == "./orb.yml"
        and baseline["candidate"]["size_bytes"] == len(raw),
        "actual injection member differs from the producer records",
    )
    archive_hash = injection["archive_sha256"]
    need(
        re.fullmatch("[0-9a-f]{64}", archive_hash)
        and baseline["archive_sha256"] == archive_hash
        and baseline["pipeline_id"] == pipeline,
        "wrong archive or producer pipeline",
    )
    return member_hash, archive_hash


def check_standard_steps(runs, route, case):
    name = f"omitted-{route}-{case}"
    commands = [" ".join(step["command"].split()) for step in runs]
    prepare = [i for i, c in enumerate(commands) if "check.py prepare " in c]
    need(len(prepare) == 1 and f"check.py prepare {case} {route} " in commands[prepare[0]]
         and "--target-release 3.0.0" in commands[prepare[0]], name + ": wrong input or version")
    version = runs.index(select(runs, "name", "Show Ansible lint version"))
    scenario = runs.index(select(runs, "name", "Install Molecule scenario requirements"))
    lint = runs.index(select(runs, "name", "Execute Ansible lint"))
    need(prepare[0] < version < scenario < lint, name + ": wrong public step order")
    steps = [i for i, c in enumerate(commands) if "check.py preinstall " in c]
    need((len(steps) == 1 and prepare[0] < steps[0] < version) if case == "preinstall"
         else not steps, name + ": wrong consumer step")


def check_config(caller, processed, compiled, raw, release="2.1.0"):
    tracked = yaml.safe_load(caller)
    src = yaml.safe_load(processed)
    pack = yaml.safe_load(raw)
    need(
        src["orbs"].pop("ansible-lint") == pack and src == tracked,
        "the continued config differs from the tracked caller or the ordinary injection pack",
    )
    jobs = {}
    compiled_jobs = yaml.safe_load(compiled)["jobs"]
    cases = standard.CASES if release == V3 else CASES
    for route in ROUTES:
        definition = tracked["jobs"]["omitted-" + route]
        steps = definition["steps"]
        need(
            definition["executor"] == f"ansible-lint/{route}"
            and steps.count("ansible-lint/execute") == 1
            and all(not isinstance(s, dict) or "ansible-lint/execute" not in s for s in steps),
            f"{route}: expected the scalar execute call with both keys absent",
        )
        install = "ansible-lint/install"
        need(
            steps.count(install) == int(route == "python")
            and (route != "python" or steps.index(install) < steps.index("ansible-lint/execute")),
            f"{route}: incorrect install sequence",
        )
        image = pack["executors"][route]["parameters"]["image"]["default"]
        need(re.search(r"@sha256:[0-9a-f]{64}$", image), "expected a digest-pinned executor")
        if release == V3:
            prepare = [i for i, s in enumerate(steps) if isinstance(s, dict) and "prepare-omitted" in s]
            need(len(prepare) == 1 and prepare[0] < steps.index("ansible-lint/execute")
                 and (route != "python" or steps.index(install) < prepare[0]),
                 f"{route}: prepare after tools and before execute")
        for case in cases:
            name = f"omitted-{route}-{case}"
            job = compiled_jobs[name]
            need(job["docker"][0]["image"] == image, name + ": effective image mismatch")
            runs = [s["run"] for s in job["steps"] if "run" in s and isinstance(s["run"], dict)]
            lint = select(runs, "name", "Execute Ansible lint")
            need(
                lint["command"].strip() == "ansible-lint" and not lint.get("environment"),
                name + ": final command or its environment changed",
            )
            if release == V3:
                check_standard_steps(runs, route, case)
            jobs[name] = {"route": route, "case": case, "image": image}
    if release == V3:
        need({n for n in compiled_jobs if n.startswith(("omitted-default-", "omitted-python-"))}
             == set(jobs), "wrong standard job set")
    return jobs


def capture(dest, release="2.1.0"):
    sha, pipeline = os.environ["CIRCLE_SHA1"], os.environ["OMITTED_PIPELINE_ID"]
    need(git(SOURCE, "rev-parse", "HEAD") == sha, "foreign checkout")
    p = api("pipeline/" + pipeline)
    need(
        p["id"] == pipeline and p["project_slug"] == "gh/" + ORB and p["vcs"]["revision"] == sha,
        "pipeline, project or commit mismatch",
    )
    wf = select(items("pipeline/" + pipeline + "/workflow"), "name", "lint-pack")
    job = select(items("workflow/" + wf["id"] + "/job"), "name", "orb-tools/pack")
    passed(job)
    n = job["job_number"]
    listing = items(f"project/gh/{ORB}/{n}/artifacts")
    raw = get_artifact(listing, "orb-injection.yml")
    injection = json.loads(get_artifact(listing, "injection.json"))
    filename = "baseline-3.0.0-injection.json" if release == V3 else "baseline-injection.json"
    baseline = json.loads(get_artifact(listing, filename))
    if release == V3:
        need(baseline["target_release"] == V3 and baseline["baseline_version"] == "2.1.0"
             and baseline["category"] == "adopted-differences", "wrong v3 comparison")
    tree = git(SOURCE, "rev-parse", sha + ":src")
    member_hash, archive_hash = identify_member(sha, tree, pipeline, n, raw, injection, baseline)
    caller = (SOURCE / CALLER).read_bytes()
    cfg = api("pipeline/" + pipeline + "/config")
    jobs = check_config(caller, cfg["source"], cfg["compiled"], raw, release)
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "caller.yml").write_bytes(caller)
    (dest / "orb.yml").write_bytes(raw)
    save(
        dest / "pack.json",
        {
            "orb_commit": sha,
            "src_tree": tree,
            "yaml_sha256": member_hash,
            "archive_sha256": archive_hash,
            "pack_workflow": wf["id"],
            "pack_job": n,
            "pack_job_url": injection["job_url"],
            "pipeline_id": pipeline,
            "pipeline_number": p["number"],
            "caller": CALLER,
            "caller_url": f"{REPO}/blob/{sha}/{CALLER}",
            "caller_sha256": digest(caller),
            "continued_source_sha256": digest(cfg["source"].encode()),
            "jobs": jobs,
            **({"target_release": V3} if release == V3 else {}),
        },
    )


def aggregate(workspace, dest, release="2.1.0"):
    source = workspace / "omitted-pack"
    pack = read(source / "pack.json")
    sha, pipeline, workflow = (
        os.environ["CIRCLE_SHA1"],
        os.environ["OMITTED_PIPELINE_ID"],
        os.environ["CIRCLE_WORKFLOW_ID"],
    )
    need(
        git(SOURCE, "rev-parse", "HEAD") == sha == pack["orb_commit"]
        and pack["pipeline_id"] == pipeline
        and digest((source / "orb.yml").read_bytes()) == pack["yaml_sha256"]
        and digest((source / "caller.yml").read_bytes()) == pack["caller_sha256"]
        and (SOURCE / CALLER).read_bytes() == (source / "caller.yml").read_bytes(),
        "aggregate input mismatch",
    )
    need(pack.get("target_release", "2.1.0") == release, "unexpected pack target")
    v3 = release == V3
    specs = standard.inputs() if v3 else read(SOURCE / LOCK)
    cases = standard.CASES if v3 else CASES
    expected = {f"omitted-{route}-{case}" for route in ROUTES for case in cases}
    need(
        set(pack["jobs"]) == expected
        and {p.stem for p in workspace.glob("omitted-*.json")} == expected,
        f"expected exactly {len(expected)} case receipts",
    )
    actual = items("workflow/" + workflow + "/job")
    if v3:
        wf = api("workflow/" + workflow)
        need(wf["id"] == workflow and wf["pipeline_id"] == pipeline and wf["name"] == "test-deploy"
             and wf["project_slug"] == "gh/" + ORB, "wrong standard workflow")
        pack_yaml = yaml.safe_load((source / "orb.yml").read_bytes())
        names = [j["name"] for j in actual if j["name"].startswith(("omitted-default-", "omitted-python-"))]
        need(sorted(names) == sorted(expected), "missing, extra or duplicate standard jobs")
    summary = []
    for route in ROUTES:
        for case in cases:
            name = f"omitted-{route}-{case}"
            r = read(workspace / (name + ".json"))
            job = select(actual, "name", name)
            passed(job)
            expected_fields = {
                "case": case,
                "route": route,
                "source_commit": sha,
                "pipeline_id": pipeline,
                "workflow": workflow,
                "source_repository": REPO,
                "input": specs[case],
                "result": "passed",
                "image": pack["jobs"][name]["image"],
                "pack_job": pack["pack_job"],
                "lint_exit": 2 if case == "negative" else 0,
                "yaml_sha256": pack["yaml_sha256"],
                "caller_sha256": pack["caller_sha256"],
                "job": job["job_number"],
                "lint_argv": [],
                "orb_install_count": int(case in ("scenario", "mixed")),
            }
            if v3:
                spec = specs[case]
                expected_fields.update(
                    target_release=V3,
                    job_url=f"https://circleci.com/gh/{ORB}/{job['job_number']}",
                    fixture_source_url=f"{REPO}/tree/{sha}/{spec['path']}",
                )
                need(git(SOURCE, "rev-parse", sha + ":" + spec["path"]) == spec["tree"],
                     name + ": changed fixture tree")
                image = pack_yaml["executors"][route]["parameters"]["image"]["default"]
                need(pack["jobs"][name] == {"case": case, "route": route, "image": image},
                     name + ": wrong pack job")
                standard.replay(r)
            need(
                all(r.get(k) == v for k, v in expected_fields.items()),
                name + ": wrong source, job or result",
            )
            summary.append(
                {
                    k: r[k]
                    for k in (
                        "case",
                        "route",
                        "job",
                        "job_url",
                        "image",
                        "input",
                        "root",
                        "fixture_source_url",
                        "versions",
                        "lint_exit",
                        "checked_files",
                        "orb_install_count",
                        "orb_install_argv",
                        "lint_install_argv",
                        "role_origin",
                    )
                }
            )
            if v3:
                for key in ("installs", "consumer_install_argv", "role_origins", "diagnostics", "diagnostic_count"):
                    summary[-1][key] = r[key]
    need(len({r["job"] for r in summary}) == len(expected), "duplicate job receipts")
    dest.mkdir(parents=True, exist_ok=False)
    for name in expected:
        shutil.copyfile(workspace / (name + ".json"), dest / (name + ".json"))
    for name in ["pack.json", "caller.yml", "orb.yml"]:
        shutil.copyfile(source / name, dest / name)
    common = {
        "orb_commit": sha,
        "yaml_sha256": pack["yaml_sha256"],
        "caller": pack["caller"],
        "caller_sha256": pack["caller_sha256"],
        "caller_url": pack["caller_url"],
        "source_repository": REPO,
        "pack_job_url": pack["pack_job_url"],
        "pipeline_id": pipeline,
        "pipeline_number": pack["pipeline_number"],
        "workflow": workflow,
    }
    if v3:
        common.update(target_release=V3, observer_sha256=standard.observer_hashes())
    save(dest / "summary.json", {**common, "result": "passed", "runs": summary})
    save(
        dest / "scenario-controls.json",
        {**common, "result": "passed", "runs": [r for r in summary if r["case"] == "scenario"]},
    )
    print(f"Verified {len(expected)} jobs and both scenario controls.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    capture_parser = sub.add_parser("pack")
    capture_parser.add_argument("dest", type=Path)
    agg = sub.add_parser("aggregate")
    agg.add_argument("workspace", type=Path)
    agg.add_argument("dest", type=Path)
    for command in (capture_parser, agg):
        command.add_argument("--target-release", choices=("2.1.0", V3), default="2.1.0")
    args = parser.parse_args()
    if args.command == "plan":
        print(yaml.safe_dump(plan(), sort_keys=False), end="")
    elif args.command == "pack":
        capture(args.dest, args.target_release)
    else:
        aggregate(args.workspace, args.dest, args.target_release)
