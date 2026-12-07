"""Compile execute calls and verify the expanded steps against one publication pack."""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import yaml


ENDPOINT = "https://circleci.com/api/v3/configs/compile"
SUMMARY = "execute-config-summary.json"
ROLE = "molecule_role_test"
PLAYBOOK = "molecule_playbook_test"
OLD_ROLE = "molecule-role-test"
OLD_PLAYBOOK = "molecule-playbook-test"
# Arguments actually supplied to execute, and the key CircleCI must reject, if any.
CASES = {
    "omitted": ({}, None),
    "role": ({ROLE: True}, None),
    "playbook": ({PLAYBOOK: True}, None),
    "both": ({ROLE: True, PLAYBOOK: True}, None),
    "role-false": ({ROLE: False}, None),
    "playbook-false": ({PLAYBOOK: False}, None),
    "both-false": ({ROLE: False, PLAYBOOK: False}, None),
    "role-true-playbook-false": ({ROLE: True, PLAYBOOK: False}, None),
    "role-false-playbook-true": ({ROLE: False, PLAYBOOK: True}, None),
    "legacy-role": ({OLD_ROLE: True}, OLD_ROLE),
    "legacy-role-false": ({OLD_ROLE: False}, OLD_ROLE),
    "legacy-role-with-new": ({OLD_ROLE: False, ROLE: True}, OLD_ROLE),
    "legacy-playbook": ({OLD_PLAYBOOK: True}, OLD_PLAYBOOK),
    "legacy-playbook-false": ({OLD_PLAYBOOK: False}, OLD_PLAYBOOK),
    "legacy-playbook-with-new": ({OLD_PLAYBOOK: False, PLAYBOOK: True}, OLD_PLAYBOOK),
}
# Replace one explicit false at a time while holding the other key fixed.
# The last pair also compares the two endpoints directly.
EQUIVALENT = (
    ("role-false", "omitted"),
    ("both-false", "playbook-false"),
    ("role-false-playbook-true", "playbook"),
    ("playbook-false", "omitted"),
    ("both-false", "role-false"),
    ("role-true-playbook-false", "role"),
    ("both-false", "omitted"),
)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    # Preserve scalar types, complete strings and sequence order, including run commands.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def candidate_pack(workspace, commit, pipeline):
    record_path = workspace / "baseline-publication.json"
    record_bytes = record_path.read_bytes()
    record = json.loads(record_bytes)
    if (record["commit"], record["pipeline_id"], record["purpose"], record["result"]) != (
        commit, pipeline, "publication", "passed"
    ):
        raise ValueError("pack comparison did not pass for this commit and pipeline")
    if (record["baseline"]["version"], record["target_release"], record["comparison_status"], record["category"]) != (
        "2.0.0", "2.1.0", "run", "equal"
    ):
        raise ValueError("expected the 2.1.0 publication pack compared with the 2.0.0 baseline")

    archive = workspace / "orb_source.tar.gz"
    archive_bytes = archive.read_bytes()
    archive_hash = sha256(archive_bytes)
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        members = [member for member in tar if member.name == "./orb.yml"]
        if len(members) != 1 or not members[0].isfile():
            raise ValueError("expected exactly one regular ./orb.yml in orb_source.tar.gz")
        packed_yaml = tar.extractfile(members[0]).read()
    member_hash = sha256(packed_yaml)
    if (archive_hash, "./orb.yml", member_hash) != (
        record["archive_sha256"], record["candidate"]["member"], record["candidate"]["sha256"]
    ):
        raise ValueError("archive or member does not match the pack comparison")
    provenance = {
        "job_url": record["job_url"], "archive": record["archive"],
        "archive_sha256": archive_hash, "member": "./orb.yml", "member_sha256": member_hash,
        "source": "test-deploy / orb-tools/pack, attached workflow workspace",
        "insertion": "parse the verified member once and inline it as orbs.ansible-lint",
        "comparison_file": record_path.name, "comparison_sha256": sha256(record_bytes),
    }
    return yaml.safe_load(packed_yaml), provenance


def consumer_config(orb, arguments):
    command = "ansible-lint/execute"
    step = {command: arguments} if arguments else command
    return {
        "version": 2.1, "orbs": {"ansible-lint": orb},
        "jobs": {"consumer": {"executor": "ansible-lint/default", "steps": ["checkout", step]}},
        "workflows": {"verify": {"jobs": ["consumer"]}},
    }


def workflow_calls_consumer(config):
    return config.get("workflows", {}).get("verify", {}).get("jobs") == ["consumer"]


def compile_config(config, *, pipeline_values=None):
    # Only the fixture is sent. urllib does not load CircleCI CLI credentials.
    payload = {"data": {"attributes": {"config": config}}}
    if pipeline_values is not None:
        payload["data"]["attributes"]["pipeline_values"] = pipeline_values
    request = Request(ENDPOINT, data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=45) as response:
            return {"http_status": response.status, "body": json.load(response)}
    except HTTPError as error:
        reason = "authentication-error" if error.code in (401, 403) else "http-error"
        return {"http_status": error.code, "error": reason}
    except (URLError, OSError, HTTPException) as error:
        return {"error": "transport-error", "error_type": type(error).__name__}
    except ValueError:
        return {"error": "invalid-compiler-response"}


def collect_case(directory, name, document):
    fixture = directory / f"{name}.yml"
    fixture.write_bytes(yaml.safe_dump(document, sort_keys=False).encode())
    reply = compile_config(fixture.read_bytes().decode())
    (directory / f"{name}.response.json").write_text(json.dumps(reply, indent=2) + "\n", encoding="utf-8")
    compiled_file = directory / f"{name}.compiled.yml"
    compiled_file.unlink(missing_ok=True)
    if "body" in reply:
        compiled = reply["body"]["data"]["attributes"].get("compiled_config")
        if isinstance(compiled, str):
            compiled_file.write_bytes(compiled.encode())


def inspect_response(reply, arguments, rejected, compiled_file):
    status = reply.get("http_status")
    if "error" in reply:
        if reply["error"] not in ("authentication-error", "http-error", "transport-error", "invalid-compiler-response"):
            raise ValueError("invalid request error in the saved response")
        return {"outcome": reply["error"], "http_status": status}, None
    if not isinstance(status, int) or not 200 <= status < 300:
        reason = "authentication-error" if status in (401, 403) else "http-error"
        return {"outcome": reason, "http_status": status}, None

    body = reply["body"]
    attributes = body["data"]["attributes"]
    messages = [m["title"] for m in body.get("meta", {}).get("messages", [])]
    if attributes["phase"] != "ended" or not all(isinstance(m, str) for m in messages):
        raise ValueError("incomplete compiler response")

    if attributes["outcome"] == "failed" and messages:
        diagnostic = ["Error calling workflow: 'verify'", "Error calling job: 'consumer'",
                      "Error calling command: 'ansible-lint/execute'", f"Unexpected argument(s): {rejected}"]
        if any(re.search(r"\b(unauthorized|unauthenticated|forbidden|authentication required|not authorized)\b",
                         m, re.IGNORECASE) for m in messages):
            outcome = "authentication-error"
        elif rejected and len(messages) == 1 and messages[0].splitlines() == diagnostic:
            outcome = "undefined-key"
        else:
            outcome = "other-config-error"
        return {"http_status": status, "outcome": outcome, "diagnostics": messages}, None

    if attributes["outcome"] != "succeeded" or messages:
        raise ValueError("unexpected compiler outcome or diagnostics")
    compiled = compiled_file.read_bytes()
    if compiled != attributes["compiled_config"].encode():
        raise ValueError("compiled artifact differs from the compiler response")
    expanded = yaml.safe_load(compiled)
    if not workflow_calls_consumer(expanded):
        return {"http_status": status, "outcome": "unreferenced-job"}, None
    steps = expanded["jobs"]["consumer"]["steps"]
    command = "ansible-lint/execute"
    if not isinstance(steps, list) or any(s == command or (isinstance(s, dict) and command in s) for s in steps):
        return {"http_status": status, "outcome": "command-not-expanded"}, None

    expected = {f"PARAM_{key.upper()}": arguments.get(key, False) for key in (ROLE, PLAYBOOK)}
    runs = [s["run"] for s in steps if isinstance(s, dict) and isinstance(s.get("run"), dict)]
    flag_runs = [run for run in runs if expected.keys() & run.get("environment", {}).keys()]
    if len(flag_runs) != 1:
        return {"http_status": status, "outcome": "unexpected-compiled-flags"}, None
    env = flag_runs[0]["environment"]
    if not all(env.get(k) is v for k, v in expected.items()):
        return {"http_status": status, "outcome": "unexpected-compiled-flags"}, None

    normalized = canonical(steps)
    return {"http_status": status, "outcome": "accepted", "compiled": compiled_file.name,
            "compiled_sha256": sha256(compiled), "steps_sha256": sha256(normalized),
            "flag_step": flag_runs[0].get("name"), "resolved_flags": {k: env[k] for k in expected}}, normalized


def evaluate(orb, evidence, *, run_compiler):
    results = {}
    expanded = {}
    for name, (arguments, rejected) in CASES.items():
        result = {"arguments": arguments, "expected_rejected_key": rejected}
        try:
            document = consumer_config(orb, arguments)
            if run_compiler:
                collect_case(evidence, name, document)
            fixture = evidence / f"{name}.yml"
            source = fixture.read_bytes()
            if canonical(yaml.safe_load(source)) != canonical(document):
                raise ValueError("submitted fixture differs from this pack or these arguments")
            reply_file = evidence / f"{name}.response.json"
            reply = reply_file.read_bytes()
            result.update(input=fixture.name, input_sha256=sha256(source),
                          response=reply_file.name, response_sha256=sha256(reply))
            observed, steps = inspect_response(json.loads(reply), arguments, rejected, evidence / f"{name}.compiled.yml")
            result.update(observed)
            if steps is not None:
                expanded[name] = steps
        except (OSError, KeyError, TypeError, AttributeError, ValueError, yaml.YAMLError) as error:
            result.update(outcome="invalid-evidence", message=str(error))
        results[name] = result
        print(f"{name}: {result['outcome']}", flush=True)

    comparisons = []
    for explicit, omitted in EQUIVALENT:
        equal = explicit in expanded and omitted in expanded and expanded[explicit] == expanded[omitted]
        comparisons.append({"explicit": explicit, "omitted": omitted, "equal": equal,
                            "explicit_steps_sha256": results[explicit].get("steps_sha256"),
                            "omitted_steps_sha256": results[omitted].get("steps_sha256")})
        print(f"{explicit} vs {omitted}: {'equal' if equal else 'not verified'}", flush=True)
    return results, comparisons


def passed(results, comparisons):
    return (results.keys() == CASES.keys() and
            all(results[name]["outcome"] == ("undefined-key" if rejected else "accepted")
                for name, (_, rejected) in CASES.items()) and
            len(comparisons) == len(EQUIVALENT) and all(pair["equal"] for pair in comparisons))


def check(workspace, evidence, commit, pipeline, job_url):
    evidence.mkdir(parents=True, exist_ok=True)
    pending = {name: {"arguments": args, "expected_rejected_key": key, "outcome": "not-run"}
               for name, (args, key) in CASES.items()}
    summary = {"commit": commit, "pipeline_id": pipeline, "job_url": job_url,
               "processor": ENDPOINT, "authentication": "anonymous HTTPS",
               "operation": "configuration compilation", "cases": pending, "equivalence": []}
    try:
        config = yaml.safe_load(Path(".circleci/test-deploy.yml").read_text())
        jobs = config["workflows"]["test-deploy"]["jobs"]
        for name in ("validate-execute-config", "verify-execute-config-evidence"):
            invocations = [j[name] for j in jobs if isinstance(j, dict) and name in j]
            if len(invocations) != 1 or "context" in invocations[0]:
                raise ValueError(f"expected one invocation of {name} without a context")
        summary["context"] = None
        orb, summary["pack"] = candidate_pack(workspace, commit, pipeline)
        summary["cases"], summary["equivalence"] = evaluate(orb, evidence, run_compiler=True)
    except (OSError, ValueError, KeyError, tarfile.TarError, yaml.YAMLError) as error:
        summary["setup_error"] = str(error)
    finally:
        summary["result"] = "passed" if passed(summary["cases"], summary["equivalence"]) else "failed"
        (evidence / SUMMARY).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if summary["result"] != "passed":
        raise SystemExit(summary.get("setup_error", f"see {SUMMARY} for case and equivalence results"))


def confirm(workspace, commit, pipeline, job_url):
    raw_summary = (workspace / SUMMARY).read_bytes()
    summary = json.loads(raw_summary)
    if (summary["commit"], summary["pipeline_id"], summary["result"]) != (commit, pipeline, "passed"):
        raise ValueError("expected a successful validation summary for this commit and pipeline")
    if not summary["job_url"] or (summary["processor"], summary["authentication"], summary["context"]) != (
        ENDPOINT, "anonymous HTTPS", None
    ):
        raise ValueError("unexpected validation job or compiler provenance")
    orb, provenance = candidate_pack(workspace, commit, pipeline)
    if summary["pack"] != provenance:
        raise ValueError("upstream results do not identify the attached publication pack")
    results, comparisons = evaluate(orb, workspace, run_compiler=False)
    if (not passed(results, comparisons) or canonical(results) != canonical(summary["cases"])
            or canonical(comparisons) != canonical(summary["equivalence"])):
        raise ValueError("saved inputs, compiler responses or step comparisons do not confirm the upstream summary")

    summary["confirmation"] = {"job_url": job_url, "summary_sha256": sha256(raw_summary)}
    receipt = workspace / "confirmed-execute-config.json"
    temporary = receipt.with_suffix(".tmp")
    temporary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    temporary.replace(receipt)
    print(f"Confirmed {len(results)} cases and {len(comparisons)} comparisons from {summary['job_url']}.")
    print(f"Downstream job {job_url} confirmed pack {provenance['member_sha256']} in pipeline {pipeline}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    run = modes.add_parser("check")
    run.add_argument("workspace", type=Path)
    run.add_argument("evidence", type=Path)
    modes.add_parser("confirm").add_argument("workspace", type=Path)
    args = parser.parse_args()
    commit = os.environ["CIRCLE_SHA1"]
    pipeline = os.environ["CONFIG_PIPELINE_ID"]
    job_url = os.environ["CIRCLE_BUILD_URL"]
    if not all((commit, pipeline, job_url)) or subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip() != commit:
        sys.exit("expected the candidate checkout and its CircleCI job and pipeline identity")
    if args.mode == "check":
        check(args.workspace, args.evidence, commit, pipeline, job_url)
    else:
        confirm(args.workspace, commit, pipeline, job_url)


if __name__ == "__main__":
    main()
