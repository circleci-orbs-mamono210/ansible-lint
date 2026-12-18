"""Replay an Orb v3 branch gate and the six epel jobs. Never publish or approve."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
import json
import subprocess
import sys
from zipfile import BadZipFile, ZipFile

import yaml

sys.dont_write_bytecode = True
import release_gate as gate
from release_graph import GATE, REQUIRED, SETUP, TEST, V3, check
import bundle
import evidence
import verify
import verify_short as short
from ci_records import Artifacts, job_url, pipeline, successful_jobs, unique_jobs, workflow
from evidence import ORB, SOURCE, digest

PACK = "orb-tools/pack"
ELIGIBLE = "eligible-for-human-approval"


def orb_jobs(p, args):
    """Select the continuation first. Its gate identifies the setup on a rerun."""
    test = workflow(p, TEST, args.orb_workflow)
    current = successful_jobs(test, REQUIRED[TEST] - {"orb-tools/publish"})
    last = current["release-gate"]
    receipt = Artifacts(ORB, last).json("release-gate/release-gate.json")
    check(receipt["result"] == "passed" and receipt["target_tag"] == "v" + V3
          and receipt["event_tag"] == "" and receipt["commit"] == args.orb_commit
          and receipt["pipeline_id"] == p["id"] and receipt["pipeline_number"] == p["number"]
          and receipt["workflow"] == test["id"] and receipt["job_url"].rstrip("/") == job_url(last),
          "release-gate did not pass for the selected v3 branch run")
    setup = workflow(p, SETUP, args.pack_workflow or receipt["workflows"][SETUP])
    check(receipt["workflows"] == {SETUP: setup["id"], TEST: test["id"]},
          "different setup or continuation workflow")
    # Validate the branch-only job when present. Only tag prerequisites belong in the receipt.
    setup_jobs = successful_jobs(setup, REQUIRED[SETUP], optional={"orb-lint"})
    unique_jobs([*current.values(), *setup_jobs.values()])
    jobs = {TEST + "/" + name: job for name, job in current.items()}
    jobs.update({SETUP + "/" + name: setup_jobs[name] for name in REQUIRED[SETUP]})
    observed = {key: dict(number=j["job_number"], status=j["status"], url=job_url(j))
                for key, j in jobs.items() if key != GATE}
    check(observed == receipt["jobs"], "release-gate prerequisites differ from actual jobs")
    check(receipt["tag_test_count"] == 1 + 5 * len(jobs), "incomplete tag rehearsal")
    return receipt, jobs


def read_evidence(receipt, jobs):
    """Retrieve originals from the jobs, without following paths supplied by the receipt."""
    paths = gate.evidence_paths(receipt["jobs"])
    refs = receipt["source_artifacts"]
    check(refs.keys() == paths.keys()
          and all((refs[k]["job"], refs[k]["path"]) == pair for k, pair in paths.items()),
          "wrong source artifact, pack job or ZIP producer")
    paths["confirmation"] = (jobs[TEST + "/verify-execute-config-evidence"]["job_number"],
                             "execute-config-evidence/confirmed-execute-config.json")
    for scope, purpose in ((SETUP, "injection"), (TEST, "publication")):
        num = jobs[scope + "/" + PACK]["job_number"]
        paths[purpose + "-yaml"] = num, f"packed-orb-structure/orb-{purpose}.yml"
        paths[purpose + "-identity"] = num, f"packed-orb-structure/{purpose}.json"
    for key in ("omitted", "runtime"):
        paths[key + "-copy"] = jobs[GATE]["job_number"], f"release-gate/{key}.json"
    by_number = {j["job_number"]: j for j in jobs.values()}
    with ThreadPoolExecutor(max_workers=6) as pool:
        sources = {n: pool.submit(Artifacts, ORB, by_number[n]) for n in {n for n, _ in paths.values()}}
        files = {k: pool.submit(sources[n].result().read, path) for k, (n, path) in paths.items()}
        records = {k: f.result() for k, f in files.items()}
    for key in ("omitted", "runtime"):
        check(records.pop(key + "-copy") == records[key], key + ": gate and producer reports differ")
    return records


def verify_packs(receipt, files):
    pack = receipt["producer"]
    raw = files.pop("injection-yaml")
    check(raw == files.pop("publication-yaml") and digest(raw) == receipt["yaml_sha256"]
          == pack["yaml_sha256"], "injection and publication YAML differ")
    for scope, purpose in ((SETUP, "injection"), (TEST, "publication")):
        job = receipt["jobs"][scope + "/" + PACK]
        identity = json.loads(files.pop(purpose + "-identity"))
        comparison = json.loads(files[purpose])
        archive = pack["archive_sha256"] if scope == SETUP else receipt["archive_sha256"]
        check(identity["result"] == "passed" and identity["purpose"] == purpose
              and identity["input_source"] == comparison["input_source"] == "src"
              and identity["source_tree"] == pack["src_tree"]
              and identity["job_url"] == job["url"] and identity["commit"] == receipt["commit"]
              and identity["packed_sha256"] == digest(raw)
              and comparison["candidate"]["size_bytes"] == len(raw)
              and identity["archive_sha256"] == archive, purpose + ": different pack origin or YAML")
    confirmed = files.pop("confirmation")
    report = json.loads(confirmed)
    pub = report["pack"]
    check(digest(confirmed) == receipt["confirmed_sha256"] and report["result"] == "passed"
          and report["commit"] == receipt["commit"] and report["pipeline_id"] == receipt["pipeline_id"]
          and report["job_url"] == receipt["jobs"][TEST + "/validate-execute-config"]["url"]
          and report["confirmation"]["job_url"] ==
          receipt["jobs"][TEST + "/verify-execute-config-evidence"]["url"]
          and pub["job_url"] == receipt["jobs"][TEST + "/" + PACK]["url"]
          and pub["comparison_sha256"] == digest(files["publication"])
          and pub["archive_sha256"] == receipt["archive_sha256"]
          and pub["member_sha256"] == digest(raw) and gate.compiler.passed(report["cases"]),
          "different publication pack or incomplete configuration checks")
    return raw, report


def verify_producer(receipt, raw):
    """Independently reconstruct the ordinary injection's identity and effective caller."""
    commit, pid = receipt["commit"], receipt["pipeline_id"]
    job = receipt["jobs"][SETUP + "/" + PACK]
    cfg = verify.api(f"pipeline/{pid}/config")
    caller = gate.git_bytes(commit, evidence.CALLER)
    check(yaml.safe_load(cfg["setup_config"]) == yaml.safe_load(gate.git_bytes(commit, ".circleci/config.yml")),
          "wrong Orb setup config")
    runs = evidence.check_config(caller, cfg["source"], cfg["compiled"], raw)
    pack = receipt["producer"]
    check(pack == dict(
        orb_commit=commit, src_tree=evidence.git(SOURCE, "rev-parse", commit + ":src"),
        yaml_sha256=digest(raw), archive_sha256=pack["archive_sha256"],
        pack_workflow=receipt["workflows"][SETUP], pack_job=job["number"], pack_job_url=job["url"],
        pipeline_id=pid, pipeline_number=receipt["pipeline_number"], target_release=V3,
        caller=evidence.CALLER, caller_url=f"https://github.com/{ORB}/blob/{commit}/{evidence.CALLER}",
        caller_sha256=digest(caller), continued_source_sha256=digest(cfg["source"].encode()), jobs=runs,
    ), "wrong injection job, source tree, continuation, commit or pipeline")


def verify_evidence(receipt, jobs):
    check(receipt["adopted_commit"] == gate.ADOPTED
          and receipt["documents"] == gate.documents(receipt["commit"]),
          "different adoption or candidate documents")
    files = read_evidence(receipt, jobs)
    raw, confirmed = verify_packs(receipt, files)
    verify_producer(receipt, raw)
    gate.public_examples(raw, receipt["target_tag"])
    caller = files.pop("epel")
    review = gate.validate_reports(
        receipt["jobs"], receipt["commit"], receipt["pipeline_id"], receipt["workflow"], "",
        receipt["target_tag"], receipt["producer"], confirmed, files,
    )
    check(review == receipt["review"], "different review evidence")
    check(digest(caller) == receipt["source_artifacts"]["epel"]["sha256"], "different epel ZIP")
    bundle.check_v3_zip(BytesIO(caller), receipt["producer"], raw, bundle.base_config())
    with ZipFile(BytesIO(caller)) as z:
        expected = {name: z.read(name) for name in z.namelist()}
    return expected, raw


def run(args):
    orb = pipeline(ORB, args.orb_pipeline, args.orb_commit)
    gate_record, orb_jobs_by_name = orb_jobs(orb, args)
    p = pipeline(short.REPO, args.role_pipeline, args.role_commit, branch="5587")
    wf = workflow(p, short.WORKFLOW, args.role_workflow)
    jobs = successful_jobs(wf, short.PAIRS)
    # Reject missing or legacy workflows before fetching either side's full artifacts.
    expected, raw = verify_evidence(gate_record, orb_jobs_by_name)
    results = short.verify_consumer(p, wf, list(jobs.values()), expected, raw)
    groups = {"control": [], "independent": []}
    for result in results:
        route, case = result["route"], result["case"]
        job = jobs[short.job_name(route, case)]
        group = "independent" if case == "preinstall" else "control"
        check(result["group"] == group and result["result"] == "passed"
              and result["job"] == job["job_number"] and result["pipeline_id"] == p["id"]
              and result["workflow"] == wf["id"] and result["role_commit"] == args.role_commit
              and result["source"]["orb_commit"] == args.orb_commit
              and result["yaml_sha256"] == gate_record["yaml_sha256"],
              f"{route}/{case}: mismatched consumer result")
        groups[group].append(result["job"])
    check(len(groups["control"]) == 4 and len(groups["independent"]) == 2
          and len({row["job"] for row in results}) == 6,
          "four controls and two independent placements required")
    return dict(
        decision=ELIGIBLE, yaml_sha256=digest(raw), orb_gate=gate_record,
        role_evidence=dict(repository=short.REPO, role_pipeline_id=p["id"], role_workflow=wf["id"],
                           groups=groups, jobs=results),
    )


def decide(args):
    try:
        result = run(args)
    except (verify.Finding, ValueError, KeyError, TypeError, AttributeError, IndexError, OSError,
            subprocess.CalledProcessError, BadZipFile, yaml.YAMLError) as exc:
        result = {"decision": "withheld", "reason": f"{type(exc).__name__}: {exc}"}
    return dict(orb_commit=args.orb_commit, orb_pipeline=args.orb_pipeline,
                role_commit=args.role_commit, role_pipeline=args.role_pipeline,
                checked_at_utc=datetime.now(timezone.utc).isoformat(), **result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for project in ("orb", "role"):
        parser.add_argument("--" + project + "-pipeline", type=int, required=True)
        parser.add_argument("--" + project + "-commit", type=verify.sha, required=True)
    parser.add_argument("--orb-workflow", help="test-deploy workflow UUID on rerun")
    parser.add_argument("--pack-workflow", help="lint-pack workflow UUID on rerun")
    parser.add_argument("--role-workflow", help="short-name-v3 workflow UUID on rerun")
    report = decide(parser.parse_args())
    print(json.dumps(report, indent=2))
    sys.exit(report["decision"] != ELIGIBLE)
