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
from copy import deepcopy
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
# Compile the two supported paths separately. Every other call is invalid
# before execution, so one route is enough for each rejected argument set.
CASES = {
    "default": ("default", {}),
    "python": ("python", {}),
    "role": ("default", {ROLE: True}),
    "role-false": ("default", {ROLE: False}),
    "playbook": ("default", {PLAYBOOK: True}),
    "playbook-false": ("default", {PLAYBOOK: False}),
    "both": ("default", {ROLE: True, PLAYBOOK: True}),
    "both-false": ("default", {ROLE: False, PLAYBOOK: False}),
    "role-true-playbook-false": ("default", {ROLE: True, PLAYBOOK: False}),
    "role-false-playbook-true": ("default", {ROLE: False, PLAYBOOK: True}),
    "legacy-role": ("default", {OLD_ROLE: True}),
    "legacy-role-false": ("default", {OLD_ROLE: False}),
    "legacy-playbook": ("default", {OLD_PLAYBOOK: True}),
    "legacy-playbook-false": ("default", {OLD_PLAYBOOK: False}),
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    # Preserve scalar types, complete strings and sequence order, including run commands.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def archive_member(archive_bytes):
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
        members = [member for member in tar if member.name == "./orb.yml"]
        if len(members) != 1 or not members[0].isfile():
            raise ValueError("expected exactly one regular ./orb.yml in orb_source.tar.gz")
        return tar.extractfile(members[0]).read()


def publication_bytes(workspace):
    return archive_member((workspace / "orb_source.tar.gz").read_bytes())


def candidate_pack(workspace, commit, pipeline):
    record_path = workspace / "baseline-3.0.0-publication.json"
    record_bytes = record_path.read_bytes()
    record = json.loads(record_bytes)
    if (record["commit"], record["pipeline_id"], record["purpose"], record["result"]) != (
        commit, pipeline, "publication", "passed"
    ):
        raise ValueError("pack comparison did not pass for this commit and pipeline")
    if (record["baseline"]["version"], record["baseline_version"], record["target_release"],
            record["comparison_status"], record["category"], record["input_source"], record["archive"]) != (
        "2.1.0", "2.1.0", "3.0.0", "run", "adopted-differences", "src", "dist/orb_source.tar.gz"
    ):
        raise ValueError("expected the 3.0.0 publication pack with the adopted differences from 2.1.0")

    archive_bytes = (workspace / "orb_source.tar.gz").read_bytes()
    archive_hash = sha256(archive_bytes)
    packed_yaml = archive_member(archive_bytes)
    member_hash = sha256(packed_yaml)
    candidate = record["candidate"]
    if (archive_hash, "./orb.yml", member_hash, len(packed_yaml)) != (
        record["archive_sha256"], candidate["member"], candidate["sha256"], candidate["size_bytes"]
    ):
        raise ValueError("archive or member does not match the pack comparison")
    provenance = {
        "job_url": record["job_url"], "archive": record["archive"],
        "archive_sha256": archive_hash, "member": "./orb.yml", "member_sha256": member_hash,
        "baseline_version": record["baseline_version"], "target_release": record["target_release"],
        "source": "test-deploy / orb-tools/pack, attached workflow workspace",
        "insertion": "parse the verified member once and inline it as orbs.ansible-lint",
        "comparison_file": record_path.name, "comparison_sha256": sha256(record_bytes),
    }
    return yaml.safe_load(packed_yaml), provenance


def consumer_config(orb, route, arguments):
    command = "ansible-lint/execute"
    steps = ["checkout"]
    if route == "python":
        steps.append("ansible-lint/install")
    steps.append({command: arguments} if arguments else command)
    return {
        "version": 2.1, "orbs": {"ansible-lint": orb},
        "jobs": {"consumer": {"executor": "ansible-lint/" + route, "steps": steps}},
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
        if isinstance(compiled, str) and compiled:
            compiled_file.write_bytes(compiled.encode())


def undefined_arguments(messages, arguments):
    """Check the one diagnostic seen for single and paired arguments in #5624."""
    if not arguments or not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], str):
        return False
    lines = messages[0].splitlines()
    if len(lines) != 4 or lines[:3] != [
        "Error calling workflow: 'verify'", "Error calling job: 'consumer'",
        "Error calling command: 'ansible-lint/execute'",
    ]:
        return False
    prefix = "Unexpected argument(s): "
    return lines[3].startswith(prefix) and sorted(lines[3][len(prefix):].split(", ")) == sorted(arguments)


def verify_expansion(expanded, orb, route):
    if not workflow_calls_consumer(expanded):
        raise ValueError("expected the consumer job in the verify workflow")
    job = expanded["jobs"]["consumer"]
    executor = orb["executors"][route]["parameters"]
    if (job["docker"][0]["image"], job["resource_class"]) != (
        executor["image"]["default"], executor["resource_class"]["default"]
    ):
        raise ValueError("unexpected executor image or resource class")
    if any(("PARAM_" + key.upper()).encode() in canonical(job) for key in (ROLE, PLAYBOOK)):
        raise ValueError("compiled consumer references a removed flag variable")

    steps = job["steps"]
    expected = ["checkout"]
    if route == "python":
        install = deepcopy(orb["commands"]["install"]["steps"])
        # CircleCI unescapes the here-document in the packed install step.
        for step in install:
            step["run"]["command"] = step["run"]["command"].replace(r"\<<", "<<")
        expected.extend(install)
    expected.extend(orb["commands"]["execute"]["steps"])
    if canonical(steps) != canonical(expected) or steps[-1]["run"]["command"] != "ansible-lint":
        raise ValueError("expected checkout, install only on python, and the complete execute expansion")
    return {"image": job["docker"][0]["image"], "steps_sha256": sha256(canonical(steps)),
            "run_steps": [s["run"]["name"] for s in steps[1:]]}


def inspect_response(reply, orb, route, arguments, compiled_file):
    status = reply.get("http_status")
    if "error" in reply:
        if reply["error"] not in ("authentication-error", "http-error", "transport-error", "invalid-compiler-response"):
            raise ValueError("invalid request error in the saved response")
        return {"outcome": reply["error"], "http_status": status}
    if type(status) is not int or status != 200:
        reason = "authentication-error" if status in (401, 403) else "http-error"
        return {"outcome": reason, "http_status": status}

    body = reply["body"]
    attributes = body["data"]["attributes"]
    messages = [m["title"] for m in body.get("meta", {}).get("messages", [])]
    if attributes["phase"] != "ended" or body.get("errors") or not all(isinstance(m, str) for m in messages):
        raise ValueError("incomplete compiler response")

    if attributes["outcome"] == "failed" and messages:
        if compiled_file.exists() or attributes.get("compiled_config"):
            raise ValueError("failed call also has a compiled config")
        if any(re.search(r"\b(unauthorized|unauthenticated|forbidden|authentication required|not authorized)\b",
                         m, re.IGNORECASE) for m in messages):
            outcome = "authentication-error"
        elif undefined_arguments(messages, arguments):
            outcome = "undefined-key"
        else:
            outcome = "other-config-error"
        return {"http_status": status, "outcome": outcome, "diagnostics": messages,
                "rejected_keys": sorted(arguments) if outcome == "undefined-key" else []}

    if attributes["outcome"] != "succeeded" or messages:
        raise ValueError("unexpected compiler outcome or diagnostics")
    compiled = compiled_file.read_bytes()
    if compiled != attributes["compiled_config"].encode():
        raise ValueError("compiled artifact differs from the compiler response")
    return {"http_status": status, "outcome": "accepted", "compiled": compiled_file.name,
            "compiled_sha256": sha256(compiled), **verify_expansion(yaml.safe_load(compiled), orb, route)}


def evaluate(orb, evidence, *, run_compiler):
    results = {}
    for name, (route, arguments) in CASES.items():
        result = {"route": route, "arguments": arguments}
        try:
            document = consumer_config(orb, route, arguments)
            if run_compiler:
                collect_case(evidence, name, document)
            fixture = evidence / f"{name}.yml"
            source = fixture.read_bytes()
            if source != yaml.safe_dump(document, sort_keys=False).encode():
                raise ValueError("submitted fixture differs from this pack, route or arguments")
            reply_file = evidence / f"{name}.response.json"
            reply = reply_file.read_bytes()
            result.update(input=fixture.name, input_sha256=sha256(source),
                          response=reply_file.name, response_sha256=sha256(reply))
            result.update(inspect_response(json.loads(reply), orb, route, arguments, evidence / f"{name}.compiled.yml"))
        except (OSError, KeyError, IndexError, TypeError, AttributeError, ValueError, yaml.YAMLError) as error:
            result.update(outcome="invalid-evidence", message=str(error))
        results[name] = result
        print(f"{name}: {result['outcome']}", flush=True)
    return results


def passed(results):
    if results.keys() != CASES.keys():
        return False
    for name, (route, arguments) in CASES.items():
        row = results[name]
        if (row.get("http_status") != 200 or row.get("route") != route
                or canonical(row.get("arguments")) != canonical(arguments)):
            return False
        if arguments:
            if (row.get("outcome") != "undefined-key" or row.get("rejected_keys") != sorted(arguments)
                    or not undefined_arguments(row.get("diagnostics", []), arguments)):
                return False
        elif row.get("outcome") != "accepted":
            return False
    return True


def check(workspace, evidence, commit, pipeline, job_url):
    evidence.mkdir(parents=True, exist_ok=True)
    pending = {name: {"route": route, "arguments": args, "outcome": "not-run"}
               for name, (route, args) in CASES.items()}
    summary = {"commit": commit, "pipeline_id": pipeline, "job_url": job_url,
               "processor": ENDPOINT, "authentication": "anonymous HTTPS",
               "operation": "configuration compilation", "cases": pending}
    try:
        config = yaml.safe_load(Path(__file__).with_name("test-deploy.yml").read_bytes())
        jobs = config["workflows"]["test-deploy"]["jobs"]
        for name in ("validate-execute-config", "verify-execute-config-evidence"):
            invocations = [j[name] for j in jobs if isinstance(j, dict) and name in j]
            if len(invocations) != 1 or "context" in invocations[0]:
                raise ValueError(f"expected one invocation of {name} without a context")
        summary["context"] = None
        orb, summary["pack"] = candidate_pack(workspace, commit, pipeline)
        summary["cases"] = evaluate(orb, evidence, run_compiler=True)
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, yaml.YAMLError) as error:
        summary["setup_error"] = str(error)
    finally:
        summary["result"] = "passed" if passed(summary["cases"]) else "failed"
        (evidence / SUMMARY).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if summary["result"] != "passed":
        raise SystemExit(summary.get("setup_error", f"see {SUMMARY} for compilation results"))


def confirm(workspace, commit, pipeline, job_url):
    raw_summary = (workspace / SUMMARY).read_bytes()
    summary = json.loads(raw_summary)
    if (summary["commit"], summary["pipeline_id"], summary["result"]) != (commit, pipeline, "passed"):
        raise ValueError("expected a successful validation summary for this commit and pipeline")
    if not summary["job_url"] or (
        summary["processor"], summary["authentication"], summary["context"], summary["operation"]
    ) != (ENDPOINT, "anonymous HTTPS", None, "configuration compilation"):
        raise ValueError("unexpected validation job or compiler provenance")
    orb, provenance = candidate_pack(workspace, commit, pipeline)
    if summary["pack"] != provenance:
        raise ValueError("upstream results do not identify the attached publication pack")
    results = evaluate(orb, workspace, run_compiler=False)
    if not passed(results) or canonical(results) != canonical(summary["cases"]):
        raise ValueError("saved inputs and compiler results do not confirm the upstream summary")

    summary["confirmation"] = {"job_url": job_url, "summary_sha256": sha256(raw_summary)}
    receipt = workspace / "confirmed-execute-config.json"
    temporary = receipt.with_suffix(".tmp")
    temporary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    temporary.replace(receipt)
    print(f"Confirmed {len(results)} cases from {summary['job_url']}.")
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
