"""Identify the ordinary inline Orb, then collect the eight independent CI results."""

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

from check import LOCK, REPO, SOURCE, git, need, read, save

# Public API access, pagination and status checks shared with the role-side handoff.
sys.path.insert(0, str(SOURCE / ".circleci/role-handoff"))
from verify import ORB, api, download, items, passed, select

CASES = ("external", "self", "scenario", "none")
ROUTES = ("default", "python")
CALLER = ".circleci/test-deploy.yml"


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


def check_config(caller, processed, compiled, raw):
    tracked = yaml.safe_load(caller)
    src = yaml.safe_load(processed)
    pack = yaml.safe_load(raw)
    need(
        src["orbs"].pop("ansible-lint") == pack and src == tracked,
        "the continued config differs from the tracked caller or the ordinary injection pack",
    )
    jobs = {}
    compiled_jobs = yaml.safe_load(compiled)["jobs"]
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
        for case in CASES:
            name = f"omitted-{route}-{case}"
            job = compiled_jobs[name]
            need(job["docker"][0]["image"] == image, name + ": effective image mismatch")
            runs = [s["run"] for s in job["steps"] if "run" in s and isinstance(s["run"], dict)]
            lint = select(runs, "name", "Execute Ansible lint")
            need(
                lint["command"].strip() == "ansible-lint" and not lint.get("environment"),
                name + ": final command or its environment changed",
            )
            jobs[name] = {"route": route, "case": case, "image": image}
    return jobs


def capture(dest):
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
    baseline = json.loads(get_artifact(listing, "baseline-injection.json"))
    tree = git(SOURCE, "rev-parse", sha + ":src")
    member_hash, archive_hash = identify_member(sha, tree, pipeline, n, raw, injection, baseline)
    caller = (SOURCE / CALLER).read_bytes()
    cfg = api("pipeline/" + pipeline + "/config")
    jobs = check_config(caller, cfg["source"], cfg["compiled"], raw)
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
        },
    )


def aggregate(workspace, dest):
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
    specs = read(SOURCE / LOCK)
    expected = {f"omitted-{route}-{case}" for route in ROUTES for case in CASES}
    need(
        set(pack["jobs"]) == expected
        and {p.stem for p in workspace.glob("omitted-*.json")} == expected,
        "expected exactly eight case receipts",
    )
    actual = items("workflow/" + workflow + "/job")
    summary = []
    for route in ROUTES:
        for case in CASES:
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
                "lint_exit": 0,
                "yaml_sha256": pack["yaml_sha256"],
                "caller_sha256": pack["caller_sha256"],
                "job": job["job_number"],
                "lint_argv": [],
                "orb_install_count": int(case == "scenario"),
            }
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
    need(len({r["job"] for r in summary}) == 8, "duplicate job receipts")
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
    save(dest / "summary.json", {**common, "result": "passed", "runs": summary})
    save(
        dest / "scenario-controls.json",
        {**common, "result": "passed", "runs": [r for r in summary if r["case"] == "scenario"]},
    )
    print("Verified eight jobs and both scenario controls.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pack").add_argument("dest", type=Path)
    agg = sub.add_parser("aggregate")
    agg.add_argument("workspace", type=Path)
    agg.add_argument("dest", type=Path)
    args = parser.parse_args()
    if args.command == "pack":
        capture(args.dest)
    else:
        aggregate(args.workspace, args.dest)
