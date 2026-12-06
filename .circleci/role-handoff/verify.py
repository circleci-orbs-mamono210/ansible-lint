"""Tie both consumers to one immutable producer pack using public CircleCI evidence."""

import argparse
import hashlib
import io
import json
import re
import sys
import tarfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

from observe import embedded_yaml, ROLE, REPOSITORY_URL, ROLE_TREE, VARS

ORB = "circleci-orbs-mamono210/ansible-lint"
API = "https://circleci.com/api/v2/"
FAILED = {
    "failed",
    "failing",
    "canceled",
    "error",
    "infrastructure_fail",
    "terminated-unknown",
    "timedout",
}
PENDING = {"running", "queued", "on_hold", "blocked", "not_running", "not_run", "unauthorized"}


class Finding(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def download(url):
    try:
        with urlopen(url, timeout=45) as response:
            return response.read()
    except HTTPError as error:
        raise Finding(
            "missing" if error.code == 404 else "unavailable", f"HTTP {error.code}"
        ) from error
    except (OSError, URLError) as error:
        raise Finding("unavailable", type(error).__name__) from error


def api(path):
    return json.loads(download(API + path))


def items(path):
    result = []
    page = path
    while page:
        data = api(page)
        result.extend(data["items"])
        token = data.get("next_page_token")
        page = path + "?" + urlencode({"page-token": token}) if token else None
    return result


def select(records, field, value):
    matches = [x for x in records if x.get(field) == value]
    if not matches:
        raise Finding("missing", f"{field}={value} was not found")
    if len(matches) != 1:
        raise Finding("ambiguous", f"multiple results for {field}={value}")
    return matches[0]


def match(ok, detail):
    if not ok:
        raise Finding("wrong-candidate", detail)


def pipeline(project, number, expected_sha):
    p = api(f"project/gh/{project}/pipeline/{number}")
    match(
        p["number"] == number
        and p["project_slug"] == "gh/" + project
        and p["vcs"]["revision"] == expected_sha
        and p["vcs"].get("branch") == "5585",
        f"{project} pipeline {number} does not match the requested branch, commit or project",
    )
    return p


def workflow(p, name, selected_id):
    wfs = items("pipeline/" + p["id"] + "/workflow")
    if selected_id:
        wfs = [w for w in wfs if w["id"] == selected_id]
    return select(wfs, "name", name)


def artifact(project, job, path):
    matches = items(f"project/gh/{project}/{job}/artifacts")
    url = select(matches, "path", "role-handoff/" + path)["url"]
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (
        host.endswith(".circle-artifacts.com")
        or host.endswith(".circleci.com")
        or host == "circleci.com"
    ):
        raise Finding("unavailable", "unexpected artifact host")
    return download(url)


def passed(job):
    state = job["status"]
    if state == "success":
        return
    if state in FAILED:
        raise Finding("failed", f"{job['name']} status is {state}")
    raise Finding(
        "missing" if state in PENDING else "unavailable", f"{job['name']} status is {state}"
    )


def packed_yaml(archive):
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        members = tar.getmembers()
        if len(members) != 1 or members[0].name != "./orb.yml" or not members[0].isfile():
            raise Finding("wrong-candidate", "unexpected test pack contents")
        return tar.extractfile(members[0]).read()


def producer_record(p, job):
    passed(job)
    n = job["job_number"]
    manifest = json.loads(artifact(ORB, n, "producer.json"))
    match(
        (manifest["orb_commit"], manifest["orb_pipeline"], manifest["orb_job"])
        == (p["vcs"]["revision"], p["id"], n),
        "producer identity differs from the pipeline or job",
    )
    archive = artifact(ORB, n, "test-pack.tar.gz")
    match(
        hashlib.sha256(archive).hexdigest() == manifest["archive_sha256"],
        "producer archive hash differs",
    )
    raw = packed_yaml(archive)
    match(
        hashlib.sha256(raw).hexdigest() == manifest["yaml_sha256"],
        "producer ./orb.yml hash differs",
    )
    return manifest, raw


def compare_evidence(producer, role, wf, job, observation):
    expected = {
        k: producer[k]
        for k in (
            "orb_commit",
            "orb_pipeline",
            "orb_job",
            "yaml_sha256",
            "config_sha256",
            "observer_sha256",
        )
    }
    expected.update(
        role_commit=role["vcs"]["revision"],
        ci_role_commit=role["vcs"]["revision"],
        role_pipeline=role["id"],
        role_workflow=wf["id"],
        role_job=job["job_number"],
        route=job["name"],
    )
    # A partial failure record can legitimately lack fields; it cannot pass.
    for name, value in expected.items():
        if name in observation:
            match(observation[name] == value, job["name"] + " differs in " + name)
    passed(job)
    if observation.get("result") != "passed":
        raise Finding("failed", job["name"] + " did not observe standard conditions")
    match(
        all(observation.get(k) == v for k, v in expected.items()),
        job["name"] + " has incomplete identity",
    )
    checks = (
        "role_repository_and_short_name",
        "role_revision",
        "root",
        "four_variables_unset",
        "standard_role_search",
        "online_dependencies",
        "candidate_identity",
        "observer",
        "embedded_yaml",
        "committed_config",
    )
    good = (
        all(observation.get("checks", {}).get(k) is True for k in checks)
        and observation.get("repository_url")
        == observation.get("checkout_remote")
        == REPOSITORY_URL
        and observation.get("role_name") == ROLE.rsplit("/", 1)[-1]
        and observation.get("scenario_uses_short_name") is True
        and observation.get("role_input_sha256") == ROLE_TREE
        and observation.get("environment") == dict.fromkeys(VARS, "unset")
        and observation.get("dependency_git_reachable") is True
        and observation.get("lint_offline") is False
        and observation.get("lint_nodeps") is False
        and observation.get("custom_role_search") is False
        and bool(observation.get("git_root"))
        and observation["git_root"]
        == observation.get("cwd")
        == observation.get("lint_project_root")
        and "ansible_cfg" in observation
        and bool(observation.get("ansible_cfg_origin"))
        and bool(observation.get("roles_paths"))
        and bool(observation.get("roles_paths_origin"))
    )
    if not good:
        raise Finding("failed", job["name"] + " has incomplete or nonstandard measurements")


def run(args, report):
    p = pipeline(ORB, args.orb_pipeline, args.orb_commit)
    op = workflow(p, "lint-pack", args.orb_workflow)
    job = select(items("workflow/" + op["id"] + "/job"), "name", "pack-role-handoff")
    report["producer"] = {
        "commit": p["vcs"]["revision"],
        "pipeline_id": p["id"],
        "workflow_id": op["id"],
        "job": job.get("job_number"),
        "status": job["status"],
    }
    manifest, raw = producer_record(p, job)
    report["producer"].update(
        yaml_sha256=manifest["yaml_sha256"], archive_sha256=manifest["archive_sha256"]
    )
    role = pipeline(ROLE, args.role_pipeline, args.role_commit)
    wf = workflow(role, "handoff-5585", args.role_workflow)
    report["consumer"] = {
        "commit": role["vcs"]["revision"],
        "pipeline_id": role["id"],
        "workflow_id": wf["id"],
    }
    actual_config = api("pipeline/" + role["id"] + "/config")["source"].encode()
    report["consumer"]["pipeline_config_sha256"] = hashlib.sha256(actual_config).hexdigest()
    match(
        report["consumer"]["pipeline_config_sha256"] == manifest["config_sha256"]
        and embedded_yaml(actual_config) == raw,
        "actual CircleCI source differs from the producer's consumer config or pack",
    )
    raw_base = f"https://raw.githubusercontent.com/{ROLE}/{args.role_commit}/.circleci/"
    observer = download(raw_base + "role-handoff-observe.py")
    match(
        hashlib.sha256(observer).hexdigest() == manifest["observer_sha256"],
        "observer in the consumer commit differs from the producer",
    )
    match(
        json.loads(download(raw_base + "role-handoff-source.json")) == manifest,
        "consumer commit refers to a different producer manifest",
    )
    jobs = items("workflow/" + wf["id"] + "/job")
    for route in ("handoff-default", "handoff-python"):
        row = {}
        report["routes"][route] = row
        try:
            j = select(jobs, "name", route)
            row.update(job=j.get("job_number"), status=j["status"])
            if not j.get("job_number"):
                passed(j)
                raise Finding("missing", route + " has no job number")
            try:
                obs = json.loads(artifact(ROLE, j["job_number"], "observation.json"))
            except Finding as error:
                if error.status == "missing":
                    passed(j)
                raise
            row["observation"] = obs
            compare_evidence(manifest, role, wf, j, obs)
            row["result"] = "passed"
        except Finding as error:
            row.update(result=error.status, detail=str(error))
    for status in ("wrong-candidate", "failed", "missing", "ambiguous", "unavailable"):
        if any(row["result"] == status for row in report["routes"].values()):
            raise Finding(status, "see both consumer job results")


def sha(value):
    if not re.fullmatch(r"[a-f0-9]{40}", value):
        raise argparse.ArgumentTypeError("expected a full Git commit SHA")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for side in ("orb", "role"):
        parser.add_argument(
            "--" + side + "-pipeline", type=int, required=True, help="CircleCI pipeline number"
        )
        parser.add_argument("--" + side + "-commit", type=sha, required=True)
        parser.add_argument(
            "--" + side + "-workflow", help="specific workflow UUID when the pipeline was rerun"
        )
    args = parser.parse_args()
    report = {
        "orb_pipeline_number": args.orb_pipeline,
        "orb_commit": args.orb_commit,
        "role_pipeline_number": args.role_pipeline,
        "role_commit": args.role_commit,
        "routes": {},
    }
    try:
        run(args, report)
        report["result"] = "passed"
    except Finding as error:
        report.update(result=error.status, detail=str(error))
    except (KeyError, TypeError, ValueError, tarfile.TarError) as error:
        report.update(result="invalid-evidence", detail=type(error).__name__)
    print(json.dumps(report, indent=2))
    return 0 if report["result"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
