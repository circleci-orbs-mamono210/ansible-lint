"""Replay the four v2.1.0 epel controls. Cannot establish v3 readiness."""

import argparse
import json
from pathlib import Path
import sys

import yaml

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "role-handoff"))
sys.path.insert(0, str(HERE.parent / "omitted-roles"))
from verify import Finding, api, download, items, match, passed, select, sha, workflow
from evidence import get_artifact, identify_member
from bundle import ORB, base_config, files
from role import BEGIN, CASES, REPO, ROUTES, TOOLS, URL, digest, job_name, member, validate


def fetch_pipeline(project, number, revision):
    p = api(f"project/gh/{project}/pipeline/{number}")
    match(
        p["number"] == number
        and p["project_slug"] == "gh/" + project
        and p["vcs"]["revision"] == revision,
        "pipeline, project or revision mismatch",
    )
    return p


def producer(p, selected_workflow):
    wf = workflow(p, "lint-pack", selected_workflow)
    job = select(items(f"workflow/{wf['id']}/job"), "name", "orb-tools/pack")
    passed(job)
    num = job["job_number"]
    records = items(f"project/gh/{ORB}/{num}/artifacts")

    def fetch(name):
        return get_artifact(records, name)

    raw = fetch("orb-injection.yml")
    injection = json.loads(fetch("injection.json"))
    baseline = json.loads(fetch("baseline-injection.json"))
    rev = p["vcs"]["revision"]
    tree = json.loads(download(f"https://api.github.com/repos/{ORB}/git/trees/{rev}"))
    src = select(tree["tree"], "path", "src")
    match(src["type"] == "tree", "missing Git src tree")
    member_sha, archive_sha = identify_member(
        rev, src["sha"], p["id"], num, raw, injection, baseline
    )
    record = dict(
        orb_commit=rev,
        src_tree=src["sha"],
        yaml_sha256=member_sha,
        archive_sha256=archive_sha,
        pack_workflow=wf["id"],
        pack_job=num,
        pack_job_url=injection["job_url"],
        pipeline_id=p["id"],
        pipeline_number=p["number"],
    )
    return record, raw


def check_member(caller, raw):
    match(member(caller) == raw, "the epel pipeline executed a different inline Orb YAML")


def test_changed_caller(caller, raw):
    # Change the bytes inside the inline Orb while keeping the YAML semantics.
    altered = caller.replace(BEGIN, BEGIN + b"    # simulated different member\n", 1)
    check_member(caller, raw)
    try:
        check_member(altered, raw)
    except Finding as error:
        if error.status != "wrong-candidate":
            raise
        return {"input": "changed executed member", "decision": "withheld", "reason": str(error),
                "observed_sha256": digest(raw), "changed_sha256": digest(member(altered))}
    raise ValueError("accepted a different member in the consumer configuration")


def deployed(p, raw, expected):
    revision = p["vcs"]["revision"]
    for name, data in expected.items():
        actual = download(f"https://raw.githubusercontent.com/{REPO}/{revision}/{name}")
        match(actual == data, "deployed caller or observation code differs: " + name)
    cfg = api(f"pipeline/{p['id']}/config")
    caller = cfg["source"].encode()
    match(
        caller == expected[".circleci/config.yml"],
        "the epel pipeline did not receive the indicated caller",
    )
    check_member(caller, raw)
    source = json.loads(expected[".circleci/short-name/source.json"])
    compiled = yaml.safe_load(cfg["compiled"])
    actual_jobs = compiled["jobs"]
    tracking = yaml.safe_load(caller)["jobs"]
    for route in ROUTES:
        for case in CASES:
            name = job_name(route, case)
            explicit = case == "explicit"
            steps = tracking[name]["steps"]
            execute = (
                {"candidate/execute": {"molecule_role_test": True}}
                if explicit
                else "candidate/execute"
            )
            match(
                steps.count(execute) == 1
                and steps.count("candidate/install") == int(route == "python")
                and (route != "python" or steps.index("candidate/install") < steps.index(execute)),
                name + ": wrong source call",
            )
            job = actual_jobs[name]
            match(
                job["docker"][0]["image"] == source["images"][route],
                name + ": wrong compiled image",
            )
            runs = [
                s["run"]
                for s in job["steps"]
                if isinstance(s, dict) and isinstance(s.get("run"), dict)
            ]
            lint = select(runs, "name", "Execute Ansible lint")
            prep = select(runs, "name", "Install the role and dependent roles for Molecule tests")
            match(
                lint["command"].strip() == "ansible-lint"
                and not lint.get("environment")
                and prep["environment"]
                == {"PARAM_MOLECULE_ROLE_TEST": explicit, "PARAM_MOLECULE_PLAYBOOK_TEST": False},
                name + ": unexpected command or compiled flags",
            )
    return source, caller


def job_files(number):
    from urllib.parse import urlsplit

    listing = items(f"project/gh/{REPO}/{number}/artifacts")
    result = {}
    for name in (
        "context.json",
        "before.json",
        "after.json",
        "lint-exit",
        "events.jsonl",
        "result.json",
    ):
        url = select(listing, "path", "short-name/" + name)["url"]
        u = urlsplit(url)
        match(
            u.scheme == "https"
            and (
                u.hostname == "circleci.com"
                or (u.hostname or "").endswith((".circleci.com", ".circle-artifacts.com"))
            ),
            "unexpected artifact host",
        )
        raw = download(url)
        if name.endswith(".jsonl"):
            result[name] = [json.loads(x) for x in raw.splitlines()]
        elif name.endswith(".json"):
            result[name] = json.loads(raw)
        else:
            result[name] = int(raw)
    return result


def assess(job, route, case, p, wf, source, data):
    ctx, result = data["context.json"], data["result.json"]
    num = job["job_number"]
    match(
        ctx["source"] == source
        and ctx["repository"] == URL
        and ctx["role_commit"] == p["vcs"]["revision"]
        and ctx["route"] == route
        and ctx["case"] == case
        and ctx["job_name"] == job["name"] == job_name(route, case)
        and ctx["image"] == source["images"][route]
        and ctx["workflow"] == wf["id"]
        and ctx["pipeline_id"] == p["id"]
        and ctx["job"] == num
        and set(ctx["versions"]) == set(TOOLS)
        and all(ctx["versions"].values()),
        f"job {num}: evidence belongs to a different run",
    )
    match(
        ctx["job_url"]
        in (f"https://circleci.com/gh/{REPO}/{num}", f"https://circleci.com/gh/{REPO}/{num}/"),
        "wrong role job URL",
    )
    actual = validate(
        ctx, data["before.json"], data["events.jsonl"], data["lint-exit"], data["after.json"]
    )
    match(actual == result, f"job {num}: reported result differs from raw records")
    return actual


def role_tree(revision):
    """Reconstruct git ls-tree -rz from GitHub for an independent installed-content check."""
    listing = json.loads(
        download(f"https://api.github.com/repos/{REPO}/git/trees/{revision}?recursive=1")
    )
    match(not listing["truncated"], "incomplete remote role Git tree")
    blobs = sorted(
        (b for b in listing["tree"] if b["type"] == "blob"), key=lambda b: b["path"].encode()
    )
    tree = b"".join(f"{b['mode']} blob {b['sha']}\t{b['path']}\0".encode() for b in blobs)
    marker = select(blobs, "path", ".circleci/short-name/source.json")
    return {"git_tree_sha256": digest(tree), "files": len(blobs), "marker_blob": marker["sha"]}


def run(args, *, exercise_caller=False):
    orb = fetch_pipeline(ORB, args.orb_pipeline, args.orb_commit)
    role = fetch_pipeline(REPO, args.role_pipeline, args.role_commit)
    match(role["vcs"].get("branch") == "5587", "epel run must use its 5587 branch")
    record, raw = producer(orb, args.pack_workflow)
    expected = files(record, raw, base_config(), replay_v2=True)
    source, caller = deployed(role, raw, expected)
    wf = workflow(role, "short-name-5587", args.role_workflow)
    passed(wf)
    jobs = items(f"workflow/{wf['id']}/job")
    installed_tree = role_tree(args.role_commit)
    results = []
    for route in ROUTES:
        controls = []
        for case in CASES:
            j = select(jobs, "name", job_name(route, case))
            passed(j)
            data = job_files(j["job_number"])
            result = assess(j, route, case, role, wf, source, data)
            if case == "explicit":
                match(
                    all(result["role_origin"][k] == v for k, v in installed_tree.items()),
                    "installed contents do not match the independent consumer Git tree",
                )
            results.append(result)
            ctx = data["context.json"]
            controls.append(
                (
                    ctx["input"],
                    ctx["versions"],
                    ctx["python"],
                    ctx["platform"],
                    ctx["image"],
                    data["before.json"]["cfg_origin"],
                    data["before.json"]["roles_paths_origin"],
                )
            )
        match(
            controls[0] == controls[1],
            f"{route}: the two controls used different inputs or settings",
        )
    match(len({r["job"] for r in results}) == 4, "four independent job numbers required")
    return dict(
        result="passed",
        producer=record,
        role_commit=args.role_commit,
        role_pipeline=args.role_pipeline,
        role_pipeline_id=role["id"],
        role_workflow=wf["id"],
        jobs=results,
        **({"caller_test": test_changed_caller(caller, raw)} if exercise_caller else {}),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for project in ("orb", "role"):
        parser.add_argument("--" + project + "-pipeline", type=int, required=True)
        parser.add_argument("--" + project + "-commit", type=sha, required=True)
    parser.add_argument(
        "--pack-workflow", help="select the exact source lint-pack workflow on reruns"
    )
    parser.add_argument("--role-workflow", help="select the exact epel workflow on reruns")
    try:
        report = run(parser.parse_args())
    except Finding as exc:
        report = dict(result=exc.status, detail=str(exc))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        report = dict(result="invalid-evidence", detail=str(exc))
    print(json.dumps(report, indent=2))
    raise SystemExit(report["result"] != "passed")
