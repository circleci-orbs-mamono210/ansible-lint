"""Replay the six epel jobs against the caller generated from one v3 injection pack."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re

import yaml

from ci_records import Artifacts, verify
from inputs import CASES, FQRN, SHORT, expected_input
from role_v3 import REPO, ROUTES, digest, job_name, member, need, validate

WORKFLOW = "short-name-v3"
PAIRS = {job_name(route, case): (route, case) for route in ROUTES for case in CASES}


def role_tree(revision, expected):
    """Bind the installed copy and every checkout to the *committed* A input plus ZIP files."""
    listing = json.loads(
        verify.download(f"https://api.github.com/repos/{REPO}/git/trees/{revision}?recursive=1")
    )
    need(listing["truncated"] is False, "incomplete epel Git tree")
    blobs = {path: row["blob"] for path, row in expected_input("a")["files"].items()}
    for path, data in expected.items():
        blobs[path] = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    entries = [row for row in listing["tree"] if row["type"] != "tree"]
    need(
        len(entries) == len(blobs)
        and {row["path"]: (row["mode"], row["type"], row["sha"]) for row in entries}
        == {path: ("100644", "blob", sha) for path, sha in blobs.items()},
        "epel commit differs from input A or the verified caller ZIP",
    )
    # Same byte order and framing as git ls-tree -rz in role_v3.prepare.
    tree = b"".join(f"100644 blob {blobs[path]}\t{path}\0".encode() for path in sorted(blobs))
    return digest(tree)


def check_compiled(compiled, caller, pipeline_id):
    """Compare the actual expansion, including the independent install's position."""
    pack = caller["orbs"]["candidate"]
    names = compiled["workflows"][WORKFLOW]["jobs"]
    need(sorted(names) == sorted(PAIRS), "wrong compiled epel workflow jobs")
    for name, (route, _) in PAIRS.items():
        params = pack["executors"][route]["parameters"]
        job = compiled["jobs"][name]
        need(
            set(job) == {"docker", "resource_class", "environment", "steps"}
            and job["docker"] == [{"image": params["image"]["default"]}]
            and job["resource_class"] == params["resource_class"]["default"]
            and job["environment"] == [{"SHORT_PIPELINE_ID": pipeline_id}],
            name + ": different executor, pipeline environment or job settings",
        )
        steps = []
        for step in caller["jobs"][name]["steps"]:
            if step == "candidate/install":
                # CircleCI unescapes the here-document when expanding the install script.
                for item in pack["commands"]["install"]["steps"]:
                    run = item["run"]
                    steps.append({"run": {**run, "command": run["command"].replace(r"\<<", "<<")}})
            elif step == "candidate/execute":
                steps.extend(pack["commands"]["execute"]["steps"])
            else:
                steps.append(step)
        need(job["steps"] == steps, name + ": different compiled commands or step order")


def deployed(p, expected, raw):
    config = verify.api(f"pipeline/{p['id']}/config")
    caller = config["source"].encode()
    need(member(caller) == raw, "epel pipeline embedded a different Orb YAML")
    need(caller == expected[".circleci/config.yml"], "epel pipeline used a different caller")
    check_compiled(yaml.safe_load(config["compiled"]), yaml.safe_load(caller), p["id"])
    return role_tree(p["vcs"]["revision"], expected)


def assess(job, p, wf, manifest, tree):
    name = job["name"]
    route, case = PAIRS[name]
    files = Artifacts(REPO, job)
    ctx = files.json("short-name/context.json")
    expected = dict(
        source=json.loads(manifest),
        source_sha256=digest(manifest),
        role_tree_sha256=tree,
        role_commit=p["vcs"]["revision"],
        pipeline_id=p["id"],
        workflow=wf["id"],
        job=job["job_number"],
        job_name=name,
        route=route,
        case=case,
        named_inputs=[SHORT, FQRN],
    )
    for key, value in expected.items():
        need(ctx[key] == value, f"context.json: mismatched {key}")
    need(re.fullmatch("[0-9a-f]{40}", ctx["online_head"]), "incomplete source reachability check")
    before = files.json("short-name/before.json")
    after = files.json("short-name/after.json")
    install = "short-name/consumer.json"
    need((install in files.paths) == (case == "preinstall"), "wrong consumer install evidence")
    if case == "preinstall":
        need(files.json(install) == before["consumer"], "consumer installation record changed")
    need(files.json("short-name/hook.json")["cleaned"] is True, "observer cleanup not confirmed")
    trace = [json.loads(line) for line in files.read("short-name/events.jsonl").splitlines()]
    rc = files.read("short-name/lint-exit")
    need(rc in (b"0\n", b"2\n"), "missing or unexpected real lint exit")
    # validate checks each boundary against the pinned input for this case. The
    # independent installation is A from Git, while its checked worktree must be B.
    actual = validate(ctx, before, trace, int(rc), after)
    reported = files.json("short-name/result.json")
    need(
        json.dumps(actual, sort_keys=True) == json.dumps(reported, sort_keys=True),
        "result differs from raw observations",
    )
    settings = [
        (s["ansible_cfg"], s["cfg_origin"], s["roles_paths"], s["roles_paths_origin"])
        for s in (ctx["initial"], before, after)
    ]
    need(settings[0] == settings[1] == settings[2], "Ansible settings changed during job")
    return actual, (ctx["root"], ctx["home"], ctx["interpreter"], settings[0])


def verify_consumer(p, wf, jobs, expected, raw):
    """Require both controls and one independent placement on *each* route."""
    need(wf["name"] == WORKFLOW and wf["pipeline_id"] == p["id"], "wrong epel workflow")
    need(sorted(j["name"] for j in jobs) == sorted(PAIRS), "expected six distinct epel jobs")
    tree = deployed(p, expected, raw)
    manifest = expected[".circleci/short-name/source.json"]

    def replay(job):
        try:
            return assess(job, p, wf, manifest, tree)
        except (verify.Finding, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"{job['name']} ({job['job_number']}): {exc}") from exc

    results, settings = [], {}
    with ThreadPoolExecutor(max_workers=len(PAIRS)) as pool:
        for result, config in pool.map(replay, jobs):
            route = result["route"]
            need(
                settings.setdefault(route, config) == config,
                f"{route}: different checkout, interpreter or effective Ansible settings",
            )
            results.append(result)
    return results
