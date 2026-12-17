"""Build the same-pipeline Orb evidence and rehearse the tag configuration without publishing."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

import yaml

sys.dont_write_bytecode = True
from release_graph import (
    ALL, FIXTURES, GATE, PUBLISH, REGRESSIONS, SETUP, TEST, V3, blockers, check, check_execute, exercise, regression
)
from evidence import ORB, SOURCE, api, digest, download, items, read, save, select, standard

sys.path.insert(0, str(Path(__file__).resolve().parent / "short-name"))
import bundle

compiler = importlib.import_module("validate-execute-config")
review_rules = importlib.import_module("verify-rc010")
# Redmine #5620 journal 11700 records separate adoptions at this same commit.
ADOPTED = "c2f8624f7d93be8715f62e666bd068892af2de6c"
BASELINE = review_rules.BASELINE
PREVIOUS = "2.1.0"
COPY = "tests/baseline/orbss-ansible-lint-2.1.0.yml"
DIFFERENCES = "tests/baseline/expected-differences-2.1.0-to-3.0.0.json"
CONTRACT = {
    "docs/python-install-contract.md": "a4ad19f5dd2cc91b5414044e0e5269a37dce4cda22b15d6d90bc68ed794ca061",
    BASELINE: "69bee23a37594c552a222f4e06605a111dc1e0b63a44afe2c5b2dd94c8f3cf9c",
    COPY: "1a53e9c87ab2143900a53134d1d11e5ea62b8c78fe9b43865c4b71e2c10a07ab",
    DIFFERENCES: "c3b0242228c6ffc2b036be995896f9c7d1b0169c6eafa74ba88ef44c7b7ee12c",
}


def git_bytes(commit, path):
    return subprocess.check_output(["git", "-C", str(SOURCE), "show", f"{commit}:{path}"])


def documents(commit):
    status = subprocess.run(["git", "-C", str(SOURCE), "merge-base", "--is-ancestor", ADOPTED, commit])
    check(status.returncode == 0, "candidate history must include the #5620 adoption commit")
    records = {}
    for path in (*CONTRACT, "src/@orb.yml", "README.md", *review_rules.EXAMPLES, "CHANGELOG.md"):
        raw = git_bytes(commit, path)
        check(raw and raw == (SOURCE / path).read_bytes(), "unchecked working copy: " + path)
        sha = digest(raw)
        if path in CONTRACT:
            check(sha == CONTRACT[path] and raw == git_bytes(ADOPTED, path),
                  "differs from the #5620 adoption: " + path)
        records[path] = {"sha256": sha, "url": f"https://github.com/{ORB}/blob/{commit}/{path}"}
    return records


def public_examples(raw, target):
    orb = yaml.safe_load(raw)
    metadata = {k: v for k, v in orb.items() if k not in ("commands", "executors", "jobs", "examples")}
    check(metadata == yaml.safe_load((SOURCE / "src/@orb.yml").read_bytes()), "wrong packed Orb metadata")
    expected = {}
    for path in review_rules.EXAMPLES:
        example = yaml.safe_load((SOURCE / path).read_bytes())
        check(example["usage"]["orbs"]["ansible-lint"] == "orbss/ansible-lint@" + target[1:],
              "wrong public example version: " + path)
        # The CLI and orb-tools may spell usage.version as 2.1 or "2.1".
        example["usage"]["version"] = str(example["usage"]["version"])
        usage = orb["examples"][Path(path).stem]["usage"]
        usage["version"] = str(usage["version"])
        expected[Path(path).stem] = example
    check(compiler.canonical(orb["examples"]) == compiler.canonical(expected),
          "packed examples differ from the current source")


def artifact_bytes(job, path):
    listing = items(f"project/gh/{ORB}/{job}/artifacts")
    url = select(listing, "path", path)["url"]
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    check(parsed.scheme == "https" and (host == "circleci.com" or host.endswith((".circleci.com", ".circle-artifacts.com"))),
          "unexpected artifact host")
    return download(url)


def artifact(job, path):
    return json.loads(artifact_bytes(job, path))


def statuses(pipeline, workflows):
    runs = items(f"pipeline/{pipeline}/workflow")
    states, jobs = {}, {}
    for scope, wfid in workflows.items():
        row = select(runs, "id", wfid)
        check(row["name"] == scope and row["pipeline_id"] == pipeline, "workflow identity mismatch")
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
    check(len({jobs[key]["number"] for key in required}) == len(required), "duplicate required job number")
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
    check_execute(yaml.safe_load(actual_config["compiled"])["jobs"])
    values = {"git.tag": target, "git.branch": "", "git.revision": commit, "id": pipeline,
              "number": number, "project.type": "github", "project.git_url": "https://github.com/" + ORB}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {scope: pool.submit(tag_config, source, values, destination, scope)
                   for scope, source in ((SETUP, setup_source), (TEST, continued_source))}
        compiled = {scope: f.result() for scope, f in futures.items()}
    graph = exercise(compiled, target)
    save(destination / "tag-checks.json", graph)
    return len(graph["tests"])


def adopted_differences(row):
    baseline, expected = row["baseline"], row["expected_differences"]
    check(baseline["version"] == PREVIOUS and baseline["record"] == BASELINE
          and baseline["record_sha256"] == CONTRACT[BASELINE]
          and baseline["stored_copy"] == COPY and baseline["sha256"] == CONTRACT[COPY]
          and baseline["size_bytes"] == (SOURCE / COPY).stat().st_size
          and expected["path"] == DIFFERENCES and expected["sha256"] == CONTRACT[DIFFERENCES],
          "comparison used a different baseline or adoption list")
    policy = read(SOURCE / BASELINE)["ci_reference"]
    names = row["public_names"]
    check(len(names) == len(policy["public_names"]) and all(n["matches"] is True for n in names)
          and {n["kind"]: n["candidate"] for n in names} == policy["public_names"],
          "wrong set of public names")
    targets = row["targets"]
    check([t["path"] for t in targets] == policy["comparison_targets"]
          and all(t["mismatches"] == [] and t["expected_json_equal"] is True
                  and t["listed_differences_match"] is True for t in targets),
          "incomplete definition comparison")
    listed = read(SOURCE / DIFFERENCES)["differences"]
    wanted = [{"path": d["element"] + "." + d["path"], **{k: d[k] for k in ("change", "before", "after")}}
              for d in listed]
    found = [{k: d[k] for k in ("path", "change", "before", "after")}
             for t in targets for d in t["differences"]]
    # Retain JSON scalar types (False and 0 compare equal in Python).
    check(expected["count"] == len(wanted)
          and compiler.canonical(sorted(found, key=lambda d: d["path"])) ==
          compiler.canonical(sorted(wanted, key=lambda d: d["path"])),
          "observed changes differ from the #5620 adoption")


def check_pack(purpose, job_url, pack, archive, row, suite, suite_hash):
    for item in (row, suite):
        check(item["result"] == "passed" and item["purpose"] == purpose and item["job_url"] == job_url
              and item["commit"] == pack["orb_commit"] and item["pipeline_id"] == pack["pipeline_id"]
              and item["baseline_version"] == PREVIOUS and item["target_release"] == V3,
              purpose + ": wrong producer, pipeline or release")
    report = row["self_test"]
    cases = suite["results"]
    check(report["file"] == f"baseline-self-test-{V3}-{purpose}.json" and report["report_sha256"] == suite_hash
          and report["result"] == "passed" and report["cases"] == suite["cases"] == len(cases) == 39
          and report["failed_cases"] == report["skipped_cases"] == suite["failed_cases"] == suite["skipped_cases"] == 0
          and [c["id"] for c in cases] == suite["planned_cases"] and len(set(suite["planned_cases"])) == len(cases)
          and all(c["result"] == "passed" and c["actual"] == c["expected"] for c in cases),
          purpose + ": incomplete or different self-test report")
    check(row["category"] == "adopted-differences" and row["comparison_status"] == "run"
          and row["source_tree"] == pack["src_tree"] and row["archive_sha256"] == archive
          and row["candidate"]["member"] == "./orb.yml" and row["candidate"]["sha256"] == pack["yaml_sha256"],
          purpose + ": pack or comparison mismatch")
    adopted_differences(row)


def check_runs(omitted, runtime, pack, jobs, workflow):
    check(omitted["target_release"] == runtime["target_release"] == V3
          and omitted["yaml_sha256"] == runtime["orb_yaml_sha256"] == pack["yaml_sha256"]
          and omitted["workflow"] == runtime["workflow"] == workflow
          and omitted["pipeline_number"] == runtime["pipeline_number"] == pack["pipeline_number"]
          and omitted["pack_job_url"] == runtime["pack_job_url"] == pack["pack_job_url"],
          "standard or regression report belongs to a different member or workflow")
    specs = standard.inputs()
    runs = omitted["runs"]
    check(len(runs) == len(FIXTURES)
          and {f"omitted-{r['route']}-{r['case']}" for r in runs} == FIXTURES,
          "missing or duplicate standard runs")
    for row in runs:
        case = row["case"]
        name = f"omitted-{row['route']}-{case}"
        job = jobs[TEST + "/" + name]
        diagnoses = ([{"file": str(Path(row["root"]) / specs[case]["playbook"]),
                       "line": 6, "rule": "name[missing]"}] if case == "negative" else [])
        check(row["input"] == specs[case] and row["image"] == pack["jobs"][name]["image"]
              and row["job"] == job["number"] and row["job_url"] == job["url"]
              and row["orb_install_count"] == int(case in ("mixed", "scenario"))
              and row["lint_exit"] == (2 if diagnoses else 0)
              and row["diagnostics"] == diagnoses and row["diagnostic_count"] == len(diagnoses),
              name + ": wrong input, job, installation, lint exit or diagnostic")

    check(runtime["job_url"] == jobs[TEST + "/runtime-regression"]["url"]
          and runtime["scenario_input"] == specs["scenario"]
          and runtime["scenario_controls_job"] == jobs[TEST + "/omitted-results"]["url"]
          and runtime["execute_jobs"].keys() == REGRESSIONS.keys()
          and runtime["install_jobs"].keys() == set(regression.INSTALL_JOBS),
          "missing or foreign runtime regressions")
    expected = read(SOURCE / "tests/negative-expected.json")["violations"]
    for name, case in REGRESSIONS.items():
        job = jobs[TEST + "/" + name]
        run = runtime["execute_jobs"][name]
        negative = case == "negative"
        lint = dict(argv=[], exit_code=2 if negative else 0, violations=expected if negative else [])
        check(run["case"] == case and run["job"] == job["number"] and run["job_url"] == job["url"]
              and compiler.canonical(run["lint"]) == compiler.canonical(lint),
              name + ": unexpected regression job or lint result")
    for name, run in runtime["install_jobs"].items():
        check(run["status"] == "success" and run["job_url"] == jobs[TEST + "/" + name]["url"],
              name + ": wrong install job or status")
    attempts = [r for r in runtime["negative_attempts"] if r["workflow"] == workflow]
    check(sorted(r["job"] for r in attempts) == ["negative-test", "python-negative-test"]
          and all(r["status"] == "success" and r["job_url"] == jobs[TEST + "/" + r["job"]]["url"]
                  for r in attempts), "missing or unsuccessful negative controls in this workflow")


def evidence_paths(jobs):
    def job(scope, name):
        return jobs[scope + "/" + name]["number"]

    files = {
        "review": (job(SETUP, "orb-tools/review"), "naming-review/release-review.json"),
        "omitted": (job(TEST, "omitted-results"), "omitted-results/summary.json"),
        "runtime": (job(TEST, "runtime-regression"), "runtime-regression/runtime-regression.json"),
        "epel": (job(TEST, "omitted-pack"), "short-name/epel-5587.zip"),
    }
    for scope, purpose in ((SETUP, "injection"), (TEST, "publication")):
        n = job(scope, "orb-tools/pack")
        files[purpose] = (n, f"packed-orb-structure/baseline-{V3}-{purpose}.json")
        files[purpose + "-self-test"] = (n, f"packed-orb-structure/baseline-self-test-{V3}-{purpose}.json")
    return files


def validate_reports(jobs, commit, pipeline, workflow, event_tag, target, pack, confirmed, raw):
    """Shared by the Orb gate and the subsequent cross-repository replay."""
    results = {k: json.loads(data) for k, data in raw.items()}
    for key, row in results.items():
        check(row["result"] == "passed" and row.get("commit", row.get("orb_commit")) == commit
              and row["pipeline_id"] == pipeline, key + ": result belongs to another commit or pipeline")
    review = results["review"]
    check(review["event_tag"] == event_tag and review["version"] == target[1:]
          and review["job_url"] == jobs[SETUP + "/orb-tools/review"]["url"]
          and review_rules.accepted(event_tag, target[1:], review["rc010"], review["rc011"], review["example_refs"]),
          "incomplete review evidence")
    for scope, key in ((SETUP, "injection"), (TEST, "publication")):
        name = key + "-self-test"
        producer = pack if key == "injection" else confirmed["pack"]
        check_pack(key, jobs[scope + "/orb-tools/pack"]["url"], pack, producer["archive_sha256"],
                   results[key], results[name], digest(raw[name]))
    check_runs(results["omitted"], results["runtime"], pack, jobs, workflow)
    check(results["omitted"]["observer_sha256"] == bundle.OBSERVER_HASHES, "observer or probe mismatch")
    return review


def job_evidence(jobs, commit, pipeline, event_tag, target, workspace, pack, confirmed, destination):
    files = evidence_paths(jobs)
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {key: pool.submit(artifact_bytes, *entry) for key, entry in files.items()}
        raw = {key: f.result() for key, f in futures.items()}
    caller = raw.pop("epel")
    review = validate_reports(jobs, commit, pipeline, os.environ["CIRCLE_WORKFLOW_ID"], event_tag,
                              target, pack, confirmed, raw)
    for key, data in raw.items():
        (destination / (key + ".json")).write_bytes(data)
    check(raw["publication"] == (workspace / f"baseline-{V3}-publication.json").read_bytes(),
          "publication comparison differs from the attached workspace")
    source = bundle.check_v3_zip(io.BytesIO(caller), pack, (workspace / "omitted-pack/orb.yml").read_bytes(),
                                 bundle.base_config())
    save(destination / "epel-source.json", source)
    receipt = "confirmed-execute-config.json"
    (destination / receipt).write_bytes((workspace / receipt).read_bytes())
    records = {key: {"job": n, "path": path} for key, (n, path) in files.items()}
    records["epel"]["sha256"] = digest(caller)
    return review, records


def confirmation(workspace, commit, pipeline, raw):
    report = read(workspace / "confirmed-execute-config.json")
    summary = (workspace / compiler.SUMMARY).read_bytes()
    check(report["confirmation"]["summary_sha256"] == digest(summary)
          and compiler.canonical({k: v for k, v in report.items() if k != "confirmation"}) ==
          compiler.canonical(json.loads(summary)), "validation summary differs from the confirmation")
    _, publication = compiler.candidate_pack(workspace, commit, pipeline)
    check(raw == compiler.publication_bytes(workspace), "publication and injection YAML bytes differ")
    check(compiler.passed(report["cases"]) and report["result"] == "passed"
          and report["commit"] == commit and report["pipeline_id"] == pipeline
          and report["pack"] == publication and publication["member_sha256"] == digest(raw),
          "unconfirmed publication member or archive")
    return report


def collect(workspace, dest):
    commit, pipeline = os.environ["CIRCLE_SHA1"], os.environ["RELEASE_PIPELINE_ID"]
    workflow = os.environ["CIRCLE_WORKFLOW_ID"]
    p = api("pipeline/" + pipeline)
    tag = os.environ.get("CIRCLE_TAG") or ""
    check(p["id"] == pipeline and p["project_slug"] == "gh/" + ORB and p["vcs"]["revision"] == commit
          and (p["vcs"].get("tag") or "") == tag, "wrong pipeline identity")
    docs = documents(commit)
    target = "v" + read(SOURCE / BASELINE)["target_release"]
    check(target == "v" + V3, "adopted target differs from CI")
    pack = read(workspace / "omitted-pack/pack.json")
    raw = (workspace / "omitted-pack/orb.yml").read_bytes()
    check(pack["orb_commit"] == commit and pack["pipeline_id"] == pipeline
          and pack["pipeline_number"] == p["number"] and pack["target_release"] == V3
          and set(pack["jobs"]) == FIXTURES and digest(raw) == pack["yaml_sha256"],
          "different ordinary injection member")
    bundle.check_producer(pack, workspace / "omitted-pack")
    public_examples(raw, target)
    confirmed = confirmation(workspace, commit, pipeline, raw)
    workflows = {SETUP: pack["pack_workflow"], TEST: workflow}
    jobs = statuses(pipeline, workflows)
    check(jobs[SETUP + "/orb-tools/pack"]["number"] == pack["pack_job"], "different setup pack job")
    check(confirmed["job_url"] == jobs[TEST + "/validate-execute-config"]["url"]
          and confirmed["confirmation"]["job_url"] == jobs[TEST + "/verify-execute-config-evidence"]["url"],
          "different validation or confirmation job")
    config = api(f"pipeline/{pipeline}/config")
    check(digest(config["source"].encode()) == pack["continued_source_sha256"], "different continuation source")
    count = tag_graph(config, raw, commit, pipeline, p["number"], target, dest)
    review, records = job_evidence(jobs, commit, pipeline, tag, target, workspace, pack, confirmed, dest)
    return {"result": "passed", "commit": commit, "pipeline_id": pipeline, "pipeline_number": p["number"],
            "workflow": workflow, "workflows": workflows, "event_tag": tag, "target_tag": target,
            "yaml_sha256": pack["yaml_sha256"], "archive_sha256": confirmed["pack"]["archive_sha256"],
            "confirmed_sha256": digest((workspace / "confirmed-execute-config.json").read_bytes()),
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
