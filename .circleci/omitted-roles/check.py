"""Prepare one immutable Git input, then verify evidence from the public execute step."""

import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from importlib import metadata
from urllib.parse import urlsplit

from observer import cleanup, install_observer, interpreter, need, read, save, snapshot
import standard

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1]
REPO = "https://github.com/circleci-orbs-mamono210/ansible-lint"
LOCK = Path("tests/fixtures/omitted/inputs.json")


def git(repo, *args, env=None):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, env=env).strip()


def checkout(case, spec, root):
    sha = os.environ["CIRCLE_SHA1"]
    need(git(SOURCE, "rev-parse", "HEAD") == sha, "Orb checkout revision mismatch")
    remote = git(SOURCE, "remote", "get-url", "origin")
    if remote.startswith("git@github.com:"):
        remote = "ssh://git@github.com/" + remote.split(":", 1)[1]
    parsed = urlsplit(remote)
    need(
        parsed.scheme in ("https", "ssh")
        and parsed.hostname == "github.com"
        and REPO == "https://github.com/" + parsed.path.strip("/").removesuffix(".git"),
        "unexpected fixture source",
    )
    need(not any(root.iterdir()), "fixture working directory must start empty")
    tree = git(SOURCE, "rev-parse", sha + ":" + spec["path"])
    need(tree == spec["tree"], "fixture source tree differs from its lock")
    if case == "mixed":
        # The legacy regression's project_dir setting would mask Git discovery.
        records = git(SOURCE, "ls-tree", tree).splitlines()
        keep = [r for r in records if not r.endswith("\t.ansible-lint")]
        tree = subprocess.check_output(
            ["git", "-C", str(SOURCE), "mktree"], input="\n".join(keep) + "\n", text=True
        ).strip()
        need(tree == spec["standalone_tree"], "unexpected mixed input tree")
    # A stable root commit makes the subtree a genuine standalone checkout.
    # Only this Git subprocess receives the fixed authorship/date.
    env = os.environ.copy()
    for who in ("AUTHOR", "COMMITTER"):
        env.update(
            {
                f"GIT_{who}_NAME": "Orb test fixtures",
                f"GIT_{who}_EMAIL": "fixtures@example.invalid",
                f"GIT_{who}_DATE": "2000-01-01T00:00:00Z",
            }
        )
    commit = git(
        SOURCE,
        "-c",
        "commit.gpgSign=false",
        "commit-tree",
        tree,
        "-m",
        "Omitted role input: " + case,
        env=env,
    )
    need(commit == spec["commit"], "standalone input revision mismatch")
    git(SOURCE, "worktree", "add", "--quiet", "--detach", str(root), commit)
    need(
        git(root, "rev-parse", "HEAD") == commit
        and Path(git(root, "rev-parse", "--show-toplevel")).resolve() == root
        and not git(root, "status", "--porcelain"),
        "fixture must be the clean Git root",
    )


def requirements(root, case):
    import yaml

    files = list(root.rglob("requirements.yml"))
    expected = {
        "external": "roles/requirements.yml",
        "scenario": "molecule/default/requirements.yml",
    }.get(case)
    need(
        sorted(p.relative_to(root).as_posix() for p in files) == ([expected] if expected else []),
        "unexpected dependency source in fixture",
    )
    if not expected:
        return None
    roles = yaml.safe_load((root / expected).read_bytes())["roles"]
    need(
        len(roles) == 1
        and re.fullmatch(r"[0-9a-f]{40}", roles[0]["version"])
        and roles[0]["src"].startswith("https://github.com/"),
        "expected one immutable public role",
    )
    return dict(path=expected, **roles[0])


def prepare(case, route, work, provenance, release):
    import yaml

    root = Path.cwd().resolve()
    v3 = release == "3.0.0"
    specs = standard.inputs() if v3 else read(SOURCE / LOCK)
    spec = specs[case]
    work.mkdir(parents=True, exist_ok=False)
    checkout(case, spec, root)
    need(not os.path.lexists(root / ".ansible"), "initial checkout already has a cache")
    if v3:
        deps = standard.check_input(root, case, spec)
    else:
        dep = requirements(root, case)
        if dep:
            need(dep["name"] == spec["role"], "declared role name mismatch")
        deps = [dep] if dep else []
    if case == "self":
        metadata_ = yaml.safe_load((root / "meta/main.yml").read_bytes())["galaxy_info"]
        namespace = metadata_.get("namespace") or metadata_["author"]
        need(namespace + "." + metadata_["role_name"] == spec["role"], "metadata name mismatch")
    if spec["role"] and not v3:
        play = yaml.safe_load((root / spec["playbook"]).read_bytes())
        need(play[0]["roles"] == [spec["role"]], "fixture must reference the intended role")
    pack = read(provenance / "pack.json")
    need(
        pack["orb_commit"] == os.environ["CIRCLE_SHA1"]
        and pack["pipeline_id"] == os.environ["OMITTED_PIPELINE_ID"],
        "foreign candidate pack or pipeline",
    )
    need(
        hashlib.sha256((provenance / "orb.yml").read_bytes()).hexdigest() == pack["yaml_sha256"]
        and hashlib.sha256((provenance / "caller.yml").read_bytes()).hexdigest()
        == pack["caller_sha256"],
        "workspace member or caller differs from its provenance",
    )
    name = f"omitted-{route}-{case}"
    ctx = {
        "case": case,
        "route": route,
        "root": str(root),
        "source_repository": REPO,
        "source_commit": pack["orb_commit"],
        "input": spec,
        "job": int(os.environ["CIRCLE_BUILD_NUM"]),
        "job_url": os.environ["CIRCLE_BUILD_URL"],
        "workflow": os.environ["CIRCLE_WORKFLOW_ID"],
        "image": pack["jobs"][name]["image"],
        "pipeline_id": pack["pipeline_id"],
        "yaml_sha256": pack["yaml_sha256"],
        "caller_sha256": pack["caller_sha256"],
        "pack_job": pack["pack_job"],
        "fixture_source_url": f"{REPO}/tree/{pack['orb_commit']}/{spec['path']}",
        "versions": {
            d: metadata.version(d)
            for d in ("ansible", "ansible-core", "ansible-lint", "ansible-compat")
        },
        "python": sys.version.split()[0],
        "interpreter": sys.executable,
        "platform": {"system": platform.system(), "architecture": platform.machine()},
        "entrypoints": {
            tool: shutil.which(tool)
            for tool in ("ansible-lint", "ansible", "ansible-galaxy", "ansible-playbook")
        },
    }
    need(pack.get("target_release", "2.1.0") == release, "pack target mismatch")
    if v3:
        ctx.update(
            target_release=release,
            dependencies=deps,
            named_inputs=standard.names(),
            observer_sha256=standard.observer_hashes(),
            git={
                "root": str(Path(git(root, "rev-parse", "--show-toplevel")).resolve()),
                "commit": git(root, "rev-parse", "HEAD"),
                "tree": git(root, "rev-parse", "HEAD^{tree}"),
            },
        )
    else:
        ctx.update(dependency=dep, named_inputs=sorted(v["role"] for v in specs.values() if v["role"]))
    online_url = deps[0]["src"] if deps else REPO + ".git"
    remote_head = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", online_url, "HEAD"], text=True, timeout=60
    )
    head, ref = remote_head.split()
    need(ref == "HEAD" and re.fullmatch(r"[0-9a-f]{40}", head), "online repository check failed")
    ctx["online"] = {"url": online_url, "reachable_head": head}
    ctx["initial"] = snapshot(ctx)
    save(work / "context.json", ctx)
    need(
        not any(ctx["initial"]["entries"].values()),
        "a target role was present before the public step",
    )
    install_observer(work, Path(__file__), standard=v3, negative=case == "negative")


def preinstall(work):
    """An independent consumer step, after prepare and before public execute."""
    ctx = read(work / "context.json")
    path = work / "consumer.json"
    need(
        ctx["case"] == "preinstall" and ctx["target_release"] == "3.0.0"
        and Path.cwd().resolve() == Path(ctx["root"])
        and not path.exists() and not (work / "before.json").exists(),
        "unexpected consumer step",
    )
    start = time.monotonic_ns()
    subprocess.run(["ansible-galaxy", "install", "-r", standard.EXTERNAL], check=True)
    save(path, {"start_ns": start, "end_ns": time.monotonic_ns(), "pid": os.getpid()})


def one(events, label):
    need(len(events) == 1, f"expected one {label}, found {len(events)}")
    return events[0]


def verify(work):
    ctx = read(work / "context.json")
    before = read(work / "before.json")
    root = Path(ctx["root"])
    case, spec = ctx["case"], ctx["input"]
    if ctx.get("target_release") == "3.0.0":
        need(
            Path.cwd().resolve() == root
            and Path(git(root, "rev-parse", "--show-toplevel")).resolve() == root
            and git(root, "rev-parse", "HEAD") == spec["commit"]
            and not git(root, "diff", "HEAD", "--"),
            "input Git root, revision or tracked files changed",
        )
        after = snapshot(ctx)
        save(work / "after.json", after)
        consumer = work / "consumer.json"
        report = standard.receipt(
            ctx, before, after,
            [json.loads(row) for row in (work / "events.jsonl").read_text().splitlines()],
            int((work / "lint-exit").read_text()),
            read(consumer) if consumer.exists() else None,
        )
        save(work / f"omitted-{ctx['route']}-{case}.json", report)
        print(f"{ctx['route']}/{case}: verified real lint exit {report['lint_exit']}")
        return
    role = spec["role"]
    dep = ctx["dependency"]

    def status(ok, reason):
        need(ok, f"{case}/{ctx['route']}: {reason}")

    trace = [json.loads(line) for line in (work / "events.jsonl").read_text().splitlines()]
    status(not any(e["event"] == "probe-error" for e in trace), "incomplete probe data")
    starts = [e for e in trace if e["event"] == "start"]
    lint = one(
        [e for e in starts if e["tool"] == "ansible-lint" and not e["argv"]],
        "no-argument lint start",
    )
    status(
        lint["cwd"] == str(root)
        and lint["environment"] == before["environment"]
        and set(lint["environment"].values()) == {"unset"},
        "nonstandard lint startup",
    )
    standard_paths = [
        str(Path.home() / ".ansible/roles"),
        "/usr/share/ansible/roles",
        "/etc/ansible/roles",
    ]
    status(before["roles_paths"] == standard_paths, "custom effective role search paths")
    runtime_events = [e for e in trace if e["event"] == "runtime" and e["pid"] == lint["pid"]]
    status(bool(runtime_events), "missing live runtime")
    runtime = runtime_events[-1]
    cache = Path(runtime["cache"]).resolve()
    search = [str(Path(p).resolve()) for p in runtime["roles"]]
    directories = before["entries"]
    status(
        runtime["project"] == str(root) and runtime["isolated"] and str(cache / "roles") in search,
        "isolated cache not present in the runtime search order",
    )
    status(
        set(search) <= set(directories), "runtime search location was not inventoried before lint"
    )
    roots = [
        e
        for e in trace
        if e["event"] == "root" and e["pid"] == lint["pid"] and e["project"] == str(root)
    ]
    status(
        any(e["reason"] == ".git directory" for e in roots),
        "actual project selection lacks its Git root",
    )
    opts = one(
        [e for e in trace if e["event"] == "options" and e["pid"] == lint["pid"]], "lint options"
    )
    status(
        opts["project"] == str(root) and not (opts["offline"] or opts["nodeps"] or opts["mocks"]),
        "nonstandard project, offline mode, disabled dependencies or mock roles",
    )
    checked = one(
        [e for e in trace if e["event"] == "checked" and e["pid"] == lint["pid"]], "lint result"
    )
    target = str(root / spec["playbook"])
    status(target in checked["files"], "expected playbook was not linted")
    if case == "self":
        status(
            {str(root / "meta/main.yml"), str(root / "tasks/main.yml")} <= set(checked["files"])
            and "role-name" not in opts["skip_list"],
            "self role metadata or tasks were skipped",
        )
    play = [
        e
        for e in starts
        if e["tool"] == "ansible-playbook"
        and "--syntax-check" in e["argv"]
        and any(
            str((Path(e["cwd"]) / a).resolve()) == target
            for a in e["argv"]
            if not a.startswith("-")
        )
    ]
    status(play, "no real syntax check of the expected playbook")
    rc = int((work / "lint-exit").read_text())
    status(rc == 0, f"real lint exit {rc}")
    installs = [e for e in starts if e["tool"] == "ansible-galaxy" and "install" in e["argv"]]
    pre = [e["argv"] for e in installs if e["time_ns"] < lint["time_ns"]]
    post = [e["argv"] for e in installs if e["time_ns"] >= lint["time_ns"]]
    expected_pre = [["install", "-r", dep["path"]]] if case == "scenario" else []
    expected_post = (
        [["role", "install", "-r", str(root / dep["path"]), "--roles-path", str(cache / "roles")]]
        if case == "external"
        else []
    )
    status(
        pre == expected_pre and post == expected_post,
        f"unexpected Galaxy install argv: {pre!r}, {post!r}",
    )
    old = [
        (d, role_entry)
        for d, entries in directories.items()
        for n, role_entry in entries.items()
        if n == role
    ]
    resolved = [
        e
        for e in trace
        if e["event"] == "role" and e["name"] == role and any(e["pid"] == p["pid"] for p in play)
    ]
    origin = None
    if role:
        status(resolved, "role was not resolved in the target syntax check")
        for event in resolved:
            status(
                set(str(Path(p).resolve()) for p in event["searches"]) <= set(directories),
                "Ansible searched a location that lacked a pre-lint inventory",
            )
        if case == "scenario":
            status(
                len(old) == 1
                and old[0][1]["version"] == dep["version"]
                and old[0][0] in before["roles_paths"],
                "scenario role was not installed before lint",
            )
            placed = Path(old[0][1]["path"])
        else:
            status(not old, "same-name role existed at lint startup")
            placed = cache / "roles" / role
        status(
            all(Path(e["realpath"]) == placed.resolve() for e in resolved), "wrong role resolution"
        )
        origin = {
            "name": role,
            "path": str(placed),
            "is_symlink": placed.is_symlink(),
            "realpath": str(placed.resolve()),
        }
        if case == "self":
            status(
                placed.is_symlink() and placed.resolve() == root,
                "self role is not linked to the checkout",
            )
            origin["revision"] = spec["commit"]
        else:
            import yaml

            revision = yaml.safe_load((placed / "meta/.galaxy_install_info").read_bytes())[
                "version"
            ]
            status(
                placed.is_dir() and not placed.is_symlink() and revision == dep["version"],
                "wrong installed revision",
            )
            origin.update(source=dep["src"], revision=revision)
    status(
        git(root, "rev-parse", "HEAD") == spec["commit"] and not git(root, "diff", "HEAD", "--"),
        "tracked input changed",
    )
    report = {
        **ctx,
        "result": "passed",
        "before_lint": before,
        "project_reason": roots[0]["reason"],
        "runtime": runtime,
        "lint_options": opts,
        "lint_argv": lint["argv"],
        "lint_exit": rc,
        "checked_files": checked["files"],
        "playbook_syntax_checks": play,
        "resolved_roles": resolved,
        "role_origin": origin,
        "orb_install_count": len(pre),
        "orb_install_argv": pre,
        "lint_install_argv": post,
    }
    save(work / f"omitted-{ctx['route']}-{case}.json", report)
    print(
        f"{ctx['route']}/{case}: {target}, lint {rc}, Orb installs {len(pre)}, lint installs {len(post)}"
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "setup"):
        a = sub.add_parser(name)
        a.add_argument("case", choices=standard.CASES)
        a.add_argument("route", choices=("default", "python"))
        a.add_argument("work", type=Path)
        a.add_argument("provenance", type=Path)
        a.add_argument("--target-release", choices=("2.1.0", "3.0.0"), default="2.1.0")
    for name in ("preinstall", "before", "verify", "check", "cleanup"):
        sub.add_parser(name).add_argument("work", type=Path)
    a = p.parse_args()
    if a.cmd == "prepare":
        python = interpreter()
        os.execv(python, [python, __file__, "setup", *sys.argv[2:]])
    elif a.cmd == "setup":
        prepare(a.case, a.route, a.work.resolve(), a.provenance.resolve(), a.target_release)
    elif a.cmd == "preinstall":
        preinstall(a.work)
    elif a.cmd == "before":
        save(a.work / "before.json", snapshot(read(a.work / "context.json")))
    elif a.cmd == "cleanup":
        cleanup(a.work)
    elif a.cmd == "verify":
        python = read(a.work / "context.json")["interpreter"]
        os.execv(python, [python, __file__, "check", str(a.work)])
    else:
        verify(a.work)


if __name__ == "__main__":
    main()
