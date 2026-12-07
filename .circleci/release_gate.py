"""Build the same-pipeline Orb evidence and rehearse the tag configuration without publishing."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

import yaml

sys.dont_write_bytecode = True
from release_graph import ALL, GATE, PUBLISH, SETUP, TEST, blockers, check, exercise
from evidence import ORB, SOURCE, api, digest, download, items, read, save, select

compiler = importlib.import_module("validate-execute-config")
review_rules = importlib.import_module("verify-rc010")
ADOPTED = "80259f24c43af7ad48ccd455068c875913d5e52f"
BASELINE = "tests/baseline/orbss-ansible-lint-2.0.0.json"
CONTRACT = {
    "docs/python-install-contract.md": "526282b4ed35de67e75f5b70582528d6d21c1238ab375de688cf18ae97b0a960",
    BASELINE: "bc899ae040b9752d0414f145c7dafd47dc45dbe4a3f14fb8f8862352d687a550",
    "tests/baseline/orbss-ansible-lint-2.0.0.yml": "c594b42603c84af25e0784ddd7498d48c4d1408b50b35ae44b81daafd7eab15d",
    "tests/baseline/expected-differences-2.0.0-to-2.1.0.json": "37517e5f3dc66819f61f5a7bb8ace1921282415f10551d2defa5c3eb0985b570",
}


def git_bytes(commit, path):
    return subprocess.check_output(["git", "-C", str(SOURCE), "show", f"{commit}:{path}"])


def documents(commit):
    records = {}
    for path in (*CONTRACT, "README.md", *review_rules.EXAMPLES, "CHANGELOG.md"):
        raw = git_bytes(commit, path)
        check(raw and raw == (SOURCE / path).read_bytes(), "unchecked working copy: " + path)
        sha = digest(raw)
        if path in CONTRACT:
            check(sha == CONTRACT[path], "differs from the #5584 adoption: " + path)
        records[path] = {"sha256": sha, "url": f"https://github.com/{ORB}/blob/{commit}/{path}"}
    return records


def artifact(job, path):
    listing = items(f"project/gh/{ORB}/{job}/artifacts")
    url = select(listing, "path", path)["url"]
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    check(parsed.scheme == "https" and (host == "circleci.com" or host.endswith((".circleci.com", ".circle-artifacts.com"))),
          "unexpected artifact host")
    return json.loads(download(url))


def statuses(pipeline, workflows):
    runs = items(f"pipeline/{pipeline}/workflow")
    states, jobs = {}, {}
    for scope, wfid in workflows.items():
        row = select(runs, "id", wfid)
        check(row["name"] == scope, "workflow identity mismatch")
        for job in items(f"workflow/{wfid}/job"):
            key = scope + "/" + job["name"]
            check(key not in states, "ambiguous job: " + key)
            states[key] = job["status"]
            if job.get("job_number"):
                jobs[key] = {"number": job["job_number"], "status": job["status"],
                             "url": f"https://circleci.com/gh/{ORB}/{job['job_number']}"}
    required = ALL - {GATE, PUBLISH}
    bad = blockers(states, required)
    check(not bad, "missing or unsuccessful CircleCI jobs: " + str(bad))
    check(required <= jobs.keys(), "missing CircleCI job number for a required job")
    return {key: jobs[key] for key in sorted(required)}


def tag_config(source, values, destination, label):
    reply = compiler.compile_config(source, pipeline_values=values)
    body = reply.get("body", {})
    attrs = body.get("data", {}).get("attributes", {})
    check(reply.get("http_status") == 200 and attrs.get("phase") == "ended" and attrs.get("outcome") == "succeeded",
          f"{label}: tag config compile failed: {reply.get('error') or body.get('meta')}")
    compiled = attrs["compiled_config"]
    (destination / (label + ".source.yml")).write_text(source, encoding="utf-8")
    (destination / (label + ".compiled.yml")).write_text(compiled, encoding="utf-8")
    return yaml.safe_load(compiled)


def tag_graph(actual_config, raw_orb, commit, pipeline, number, target, destination):
    setup_source = actual_config["setup_config"]
    continued_source = actual_config["source"]
    check(yaml.safe_load(setup_source) == yaml.safe_load(git_bytes(commit, ".circleci/config.yml")),
          "the pipeline used a different setup config")
    caller = yaml.safe_load(continued_source)
    check(caller["orbs"].pop("ansible-lint") == yaml.safe_load(raw_orb)
          and caller == yaml.safe_load(git_bytes(commit, ".circleci/test-deploy.yml")),
          "the pipeline used a different continuation or injection member")
    values = {"git.tag": target, "git.branch": "", "git.revision": commit, "id": pipeline,
              "number": number, "project.type": "github", "project.git_url": "https://github.com/" + ORB}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {scope: pool.submit(tag_config, source, values, destination, scope)
                   for scope, source in ((SETUP, setup_source), (TEST, continued_source))}
        compiled = {scope: f.result() for scope, f in futures.items()}
    graph = exercise(compiled, target)
    save(destination / "tag-checks.json", graph)
    return len(graph["tests"])


def job_evidence(jobs, commit, pipeline, event_tag, target, workspace, pack, confirmed, destination):
    def job(scope, name):
        return jobs[scope + "/" + name]["number"]

    files = {
        "review": (job(SETUP, "orb-tools/review"), "naming-review/release-review.json"),
        "omitted": (job(TEST, "omitted-results"), "omitted-results/summary.json"),
        "runtime": (job(TEST, "runtime-regression"), "runtime-regression/runtime-regression.json"),
    }
    for scope, purpose in ((SETUP, "injection"), (TEST, "publication")):
        n = job(scope, "orb-tools/pack")
        files[purpose] = (n, f"packed-orb-structure/baseline-{purpose}.json")
        files[purpose + "-self-test"] = (n, f"packed-orb-structure/baseline-self-test-2.1.0-{purpose}.json")
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {key: pool.submit(artifact, *entry) for key, entry in files.items()}
        results = {key: f.result() for key, f in futures.items()}
    for key, row in results.items():
        check(row["result"] == "passed" and row.get("commit", row.get("orb_commit")) == commit
              and row["pipeline_id"] == pipeline, key + ": result belongs to another commit or pipeline")
        save(destination / (key + ".json"), row)
    ref = "orbss/ansible-lint@" + target[1:]
    review = results["review"]
    required_rc011 = "passed" if event_tag == target else "skipped"
    check(review["event_tag"] == event_tag and review["rc010"] == "passed" and review["rc011"] == required_rc011
          and review["example_refs"] == dict.fromkeys(review_rules.EXAMPLES, ref), "incomplete review evidence")
    for key in ("injection", "publication"):
        row = results[key]
        self_test = results[key + "-self-test"]
        check(self_test["purpose"] == row["purpose"] == key and self_test["cases"] == 16
              and self_test["failed_cases"] == self_test["skipped_cases"] == 0
              and row["category"] == "equal" and row["comparison_status"] == "run"
              and row["expected_differences"]["count"] == 0
              and row["candidate"]["sha256"] == pack["yaml_sha256"], key + ": pack or comparison mismatch")
    check(results["injection"]["archive_sha256"] == pack["archive_sha256"]
          and results["publication"] == read(workspace / "baseline-publication.json")
          and confirmed["pack"]["member_sha256"] == pack["yaml_sha256"], "pack evidence mismatch")
    omitted, runtime = results["omitted"], results["runtime"]
    check(omitted["yaml_sha256"] == runtime["orb_yaml_sha256"] == pack["yaml_sha256"] and
          omitted["workflow"] == runtime["workflow"] == os.environ["CIRCLE_WORKFLOW_ID"],
          "omitted or runtime report belongs to a different member or workflow")
    save(destination / "confirmed-execute-config.json", confirmed)
    return review, {key: {"job": n, "path": path} for key, (n, path) in files.items()}


def collect(workspace, dest):
    commit, pipeline = os.environ["CIRCLE_SHA1"], os.environ["RELEASE_PIPELINE_ID"]
    workflow = os.environ["CIRCLE_WORKFLOW_ID"]
    p = api("pipeline/" + pipeline)
    tag = os.environ.get("CIRCLE_TAG") or ""
    check(p["id"] == pipeline and p["project_slug"] == "gh/" + ORB and p["vcs"]["revision"] == commit
          and (p["vcs"].get("tag") or "") == tag, "wrong pipeline identity")
    target = "v" + read(SOURCE / BASELINE)["target_release"]
    docs = documents(commit)
    pack = read(workspace / "omitted-pack/pack.json")
    raw = (workspace / "omitted-pack/orb.yml").read_bytes()
    check(pack["orb_commit"] == commit and pack["pipeline_id"] == pipeline
          and digest(raw) == pack["yaml_sha256"], "different ordinary injection member")
    examples = yaml.safe_load(raw)["examples"]
    for path in review_rules.EXAMPLES:
        ref = examples[Path(path).stem]["usage"]["orbs"]["ansible-lint"]
        check(ref == "orbss/ansible-lint@" + target[1:], "wrong reference in the actual pack: " + path)
    confirmed = read(workspace / "confirmed-execute-config.json")
    _, publication = compiler.candidate_pack(workspace, commit, pipeline)
    check(confirmed["result"] == "passed" and confirmed["commit"] == commit and confirmed["pipeline_id"] == pipeline
          and confirmed["pack"] == publication and publication["member_sha256"] == pack["yaml_sha256"],
          "unconfirmed publication member or archive")
    workflows = {SETUP: pack["pack_workflow"], TEST: workflow}
    jobs = statuses(pipeline, workflows)
    check(jobs[SETUP + "/orb-tools/pack"]["number"] == pack["pack_job"], "different setup pack job")
    count = tag_graph(api(f"pipeline/{pipeline}/config"), raw, commit, pipeline, p["number"], target, dest)
    review, records = job_evidence(jobs, commit, pipeline, tag, target, workspace, pack, confirmed, dest)
    return {"result": "passed", "commit": commit, "pipeline_id": pipeline, "pipeline_number": p["number"],
            "workflow": workflow, "workflows": workflows, "event_tag": tag, "target_tag": target,
            "yaml_sha256": pack["yaml_sha256"], "archive_sha256": publication["archive_sha256"],
            "producer": pack, "adopted_commit": ADOPTED, "documents": docs, "review": review,
            "jobs": jobs, "source_artifacts": records, "tag_test_count": count,
            "job_url": os.environ["CIRCLE_BUILD_URL"], "checked_at_utc": datetime.now(timezone.utc).isoformat()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=True)
    try:
        receipt = collect(args.workspace, args.destination)
    except Exception as exc:
        save(args.destination / "release-gate.json", {"result": "failed", "reason": str(exc)})
        raise
    save(args.destination / "release-gate.json", receipt)
    print(f"{receipt['tag_test_count']} non-publishing tag checks passed for {receipt['commit']}")
