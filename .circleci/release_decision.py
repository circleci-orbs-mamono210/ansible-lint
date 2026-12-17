"""Replay v2.1.0 only. The four legacy controls cannot authorize v3."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from release_gate import SETUP, TEST, artifact, check
sys.path.insert(0, str(Path(__file__).resolve().parent / "short-name"))
import verify_short as short

ROUTES = ("default", "python")
CASES = ("omitted", "explicit")


def eligible(gate, result, orb_sha, role_sha):
    check(gate.get("target_tag") == "v2.1.0", "the four-job decision applies only to v2.1.0")
    producer = result["producer"]
    check(gate["result"] == result["result"] == "passed", "missing successful Orb or role verification")
    check(gate["commit"] == producer["orb_commit"] == orb_sha and result["role_commit"] == role_sha,
          "Orb candidate or consumer commit mismatch")
    for key in ("orb_commit", "yaml_sha256", "archive_sha256", "pack_workflow", "pack_job",
                "pipeline_id", "pipeline_number", "src_tree"):
        check(gate["producer"][key] == producer[key], "ordinary injection mismatch: " + key)
    check(producer["yaml_sha256"] == gate["yaml_sha256"] and producer["pipeline_id"] == gate["pipeline_id"]
          and producer["pipeline_number"] == gate["pipeline_number"], "different Orb CI run")
    jobs = result["jobs"]
    check(len(jobs) == 4 and len({j["job"] for j in jobs}) == 4, "four independent epel controls required")
    check({(r["route"], r["case"]) for r in jobs} == {(a, b) for a in ROUTES for b in CASES},
          "missing epel route or control")
    for r in jobs:
        label = r["route"] + "/" + r["case"]
        explicit = r["case"] == "explicit"
        check(r["result"] == "passed" and r["orb_commit"] == orb_sha and r["role_commit"] == role_sha
              and r["workflow"] == result["role_workflow"] and r["pipeline_id"] == result["role_pipeline_id"]
              and r["yaml_sha256"] == gate["yaml_sha256"], label + ": different candidate, role run or YAML")
        check(r["lint_exit"] == (0 if explicit else 2) and r["orb_install_count"] == int(explicit),
              label + ": wrong lint exit or installation count")
        if explicit:
            check(r["role_origin"]["version"] == role_sha, label + ": installed role differs from the consumer commit")


def negative_controls(gate, verified, orb_sha, role_sha):
    eligible(gate, verified, orb_sha, role_sha)
    results = [{"input": "all four successful", "decision": "eligible-for-human-approval"}]
    for index, row in enumerate(verified["jobs"]):
        for change in ("missing", "failed", "skipped", "wrong-role-commit", "wrong-yaml", "wrong-orb-commit"):
            data = deepcopy(verified)
            r = data["jobs"][index]
            if change == "missing":
                del data["jobs"][index]
            elif change in ("failed", "skipped"):
                r["result"] = change
            else:
                key = {"wrong-role-commit": "role_commit", "wrong-yaml": "yaml_sha256",
                       "wrong-orb-commit": "orb_commit"}[change]
                r[key] = ("0" if r[key][0] != "0" else "1") + r[key][1:]
            try:
                eligible(gate, data, orb_sha, role_sha)
            except ValueError as exc:
                results.append({"route": row["route"], "case": row["case"], "job": row["job"], "input": change,
                                "decision": "withheld", "reason": str(exc)})
            else:
                raise ValueError(f"accepted {row['route']}/{row['case']} with {change}")
    return results


def run(args):
    p = short.fetch_pipeline(short.ORB, args.orb_pipeline, args.orb_commit)
    wf = short.workflow(p, TEST, args.orb_workflow)
    short.passed(wf)
    j = short.select(short.items(f"workflow/{wf['id']}/job"), "name", "release-gate")
    short.passed(j)
    receipt = artifact(j["job_number"], "release-gate/release-gate.json")
    gate_url = f"https://circleci.com/gh/{short.ORB}/{j['job_number']}"
    check(receipt["commit"] == args.orb_commit and receipt["pipeline_id"] == p["id"]
          and receipt["pipeline_number"] == args.orb_pipeline and receipt["workflow"] == wf["id"]
          and receipt["job_url"].rstrip("/") == gate_url, "release-gate artifact belongs to another job")
    setup = short.workflow(p, SETUP, args.pack_workflow or receipt["workflows"][SETUP])
    short.passed(setup)
    args.pack_workflow = setup["id"]
    verified = short.run(args, exercise_caller=True)
    cases = negative_controls(receipt, verified, args.orb_commit, args.role_commit)
    cases.append(verified["caller_test"])
    return {"decision": "eligible-for-human-approval", "orb_commit": args.orb_commit,
            "role_commit": args.role_commit, "yaml_sha256": receipt["yaml_sha256"],
            "orb_job_url": gate_url, "orb_gate": receipt, "role_evidence": verified, "control_tests": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for project in ("orb", "role"):
        parser.add_argument("--" + project + "-pipeline", type=int, required=True)
        parser.add_argument("--" + project + "-commit", type=short.sha, required=True)
    parser.add_argument("--orb-workflow", help="select one continuation run when rerun")
    parser.add_argument("--pack-workflow", help="select one setup run when rerun")
    parser.add_argument("--role-workflow", help="select one epel run when rerun")
    args = parser.parse_args()
    try:
        report = run(args)
    except (short.Finding, ValueError, KeyError, TypeError, OSError) as error:
        report = {"decision": "withheld", "orb_commit": args.orb_commit, "orb_pipeline": args.orb_pipeline,
                  "role_commit": args.role_commit, "role_pipeline": args.role_pipeline, "reason": str(error)}
    report["checked_at_utc"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(report, indent=2))
    sys.exit(report["decision"] != "eligible-for-human-approval")
