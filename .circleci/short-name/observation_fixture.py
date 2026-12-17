"""Synthetic epel artifacts for offline decision tests. No checkout or tools are run."""

import json
from pathlib import PurePosixPath

from inputs import FQRN, SCENARIO, SHORT, expected_input
from role_v3 import REPO, UNSET, URL, digest, validate


def _tree_digest(role_tree):
    blobs = (row for row in role_tree["tree"] if row["type"] == "blob")
    listing = b"".join(
        f"{row['mode']} blob {row['sha']}\t{row['path']}\0".encode()
        for row in sorted(blobs, key=lambda row: row["path"].encode())
    )
    return digest(listing)


def _snapshot(ctx, time_ns, *, step=None, after=False):
    root, home = ctx["root"], ctx["home"]
    parent = str(PurePosixPath(root, SCENARIO).parent)
    cache = root + "/.ansible"
    paths = [home + "/.ansible/roles", "/usr/share/ansible/roles", "/etc/ansible/roles"]
    dirs = (*paths, root, root + "/roles", parent, parent + "/roles", cache + "/roles")
    entries = {d: {} for d in dirs}
    if step:
        path = step["copy"]["path"]
        entries[paths[0]][SHORT] = dict(
            path=path, realpath=path, link=False, version=ctx["role_commit"]
        )
    if after:
        entries[cache + "/roles"][FQRN] = dict(
            path=cache + "/roles/" + FQRN, realpath=root, link=True, version=None
        )
    return dict(
        time_ns=time_ns, home=home, cache=cache, cache_exists=after, environment=UNSET,
        ansible_cfg=None, cfg_origin="none", roles_paths=paths, roles_paths_origin="default",
        entries=entries,
    )


def _committed_files(ctx):
    # Galaxy installs the unmodified commit (A) even when lint checks the edited file (B).
    files = {k: v["sha256"] for k, v in expected_input("a")["files"].items()}
    files[".circleci/config.yml"] = ctx["source"]["config_sha256"]
    files[".circleci/short-name/source.json"] = ctx["source_sha256"]
    files.update({".circleci/short-name/" + k: v for k, v in ctx["source"]["scripts"].items()})
    return files


def observation(source_bytes, pipeline, workflow, job, route, case, role_tree):
    """Return the per-job artifact names and bytes, using the real per-job verdict format."""
    source = json.loads(source_bytes)
    home = "/home/circleci" if route == "python" else "/root"
    root = home + "/project"
    rev, number = pipeline["vcs"]["revision"], job["job_number"]
    ctx = dict(
        root=root, home=home, input=expected_input(case), named_inputs=[SHORT, FQRN],
        repository=URL, role_commit=rev, role_tree_sha256=_tree_digest(role_tree),
        source=source, source_sha256=digest(source_bytes), route=route, case=case,
        job_name=job["name"], job=number, job_url=f"https://circleci.com/gh/{REPO}/{number}",
        pipeline_id=pipeline["id"], workflow=workflow["id"], online_head=rev,
        image=source["images"][route], python=source["python"], platform=["Linux", "x86_64"],
        versions=source["versions"], interpreter="/usr/local/bin/python3",
    )
    ctx["initial"] = _snapshot(ctx, 1)
    files = _committed_files(ctx)
    trace = []
    tools = {
        11: "ansible-galaxy", 13: "ansible-galaxy", 14: "ansible-lint",
        15: "ansible-lint", 16: "ansible-playbook",
    }

    def emit(time_ns, pid, event, **fields):
        if event == "start":
            fields.update(cwd=root, environment=UNSET)
        trace.append(dict(event=event, time_ns=time_ns, pid=pid, tool=tools[pid], **fields))

    # Sequence numbers stand in for monotonic timestamps. PID 12 runs the consumer step.
    step = None
    emit(2, 11, "start", ppid=10, argv=["--version"])
    if case == "preinstall":
        path = home + "/.ansible/roles/" + SHORT
        copy = dict(
            repository=URL, revision=rev, path=path, files=files, tree=ctx["role_tree_sha256"]
        )
        step = dict(pid=12, start_ns=3, end_ns=6, transport="https", copy=copy)
        emit(
            4, 13, "start", ppid=12, argv=["install", f"git+{URL}.git,{rev}"],
            exact_self_install_arg=True,
        )
        emit(5, 13, "installed", name=SHORT, src=URL, revision=rev, path=path, realpath=path)
    emit(7, 14, "start", ppid=1, argv=["--version"])
    boundary = dict(
        input=ctx["input"], consumer=step, copy=step and step["copy"],
        yaml_sha256=source["yaml_sha256"],
    )
    before = dict(**_snapshot(ctx, 8, step=step), **boundary)
    after = dict(**_snapshot(ctx, 18, step=step, after=True), **boundary)
    paths = [before["cache"] + "/roles", *before["roles_paths"]]
    target = root + "/" + SCENARIO
    parent = str(PurePosixPath(target).parent)
    searches = [parent + "/roles", *paths, parent]
    emit(9, 15, "start", ppid=1, argv=[])
    emit(10, 15, "root", project=root, reason=".git directory")
    emit(
        11, 15, "options", project=root, configured_project=root, offline=False, nodeps=False,
        mocks=[], skip_list=[], lint_config=None,
    )
    emit(12, 15, "runtime", project=root, cache=before["cache"], isolated=True, roles=paths)
    emit(13, 15, "role-name", name=FQRN, project=root, check=0)
    emit(14, 16, "start", ppid=15, argv=["--syntax-check", target])
    rc, matches, findings = 0, [], []
    if case == "a":
        emit(15, 16, "missing-role", name=SHORT, searches=searches)
        rc, tag = 2, "syntax-check[specific]"
        message = "The role 'epel' was not found in: " + ":".join(searches)
        matches.append(dict(file=target, line=8, tag=tag, message=message))
        findings.append(dict(file=target, line=8, rule=tag))
    else:
        emit(15, 16, "role", name=FQRN, searches=searches, path=root, realpath=root)
    emit(16, 15, "checked", files=sorted(root + "/" + n for n in files), matches=matches)
    emit(17, 15, "diagnostics", count=len(findings), findings=findings)
    records = {
        "context.json": ctx,
        "before.json": before,
        "after.json": after,
        "hook.json": {"cleaned": True},
        "result.json": validate(ctx, before, trace, rc, after),
    }
    if step:
        records["consumer.json"] = step
    return {
        **{name: (json.dumps(value, indent=2) + "\n").encode() for name, value in records.items()},
        "events.jsonl": b"".join((json.dumps(row) + "\n").encode() for row in trace),
        "lint-exit": f"{rc}\n".encode(),
    }
