"""Run one v3 epel control. This file is deployed as .circleci/short-name/role.py."""

import sys

sys.dont_write_bytecode = True
import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import time
from uuid import UUID

HERE = Path(__file__).resolve().parent
if not (HERE / "observer.py").exists():
    sys.path.insert(0, str(HERE.parent / "omitted-roles"))
from inputs import (
    CASES,
    FQRN,
    INPUT_BASE,
    SCENARIO,
    SHORT,
    expected_input,
    inspect_input,
    prepare_input,
)
from observer import cleanup, install_observer, interpreter, need, read, save, snapshot
from probe import VARIABLES

ROUTES = ("default", "python")
REPO = "ansible-roles-mamono210/epel"
URL = "https://github.com/" + REPO
ORB = "circleci-orbs-mamono210/ansible-lint"
BEGIN = b"    # BEGIN v3 injection\n"
END = b"# END v3 injection\n"
WORK = Path("/tmp/short-name-evidence")
SCRIPTS = {"role.py", "inputs.py", "observer.py", "probe.py"}
TOOLS = ("ansible", "ansible-core", "ansible-lint", "ansible-compat")
UNSET = dict.fromkeys(VARIABLES, "unset")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def member(config):
    need(
        config.count(BEGIN) == config.count(END) == config.count(b"\n  candidate:\n") == 1,
        "missing or duplicate candidate",
    )
    body, end, _ = config.split(BEGIN)[1].partition(END)
    lines = body.splitlines(keepends=True)
    need(end and lines and all(x == b"\n" or x.startswith(b"    ") for x in lines), "bad member")
    return b"".join(x if x == b"\n" else x[4:] for x in lines)


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def repository(url):
    need(
        url.removesuffix(".git") in (URL, "git@github.com:" + REPO, "ssh://git@github.com/" + REPO),
        "unexpected role repository",
    )
    return URL


def job_name(route, case):
    return f"short-{route}-{case}"


def source_check(source):
    need(
        source["target_release"] == "3.0.0"
        and source["purpose"] == "injection"
        and source["epel_base"] == INPUT_BASE
        and source["orb_repository"] == ORB
        and source["config_base"] == "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
        and set(source["scripts"]) == SCRIPTS
        and set(source["versions"]) == set(TOOLS)
        and all(source["versions"].values())
        and source["python"],
        "wrong pack, role, tools or script set",
    )
    need(
        all(
            re.fullmatch("[0-9a-f]{40}", source[k])
            for k in ("orb_commit", "src_tree", "observer_commit")
        )
        and all(
            re.fullmatch("[0-9a-f]{64}", s)
            for s in [
                source["yaml_sha256"],
                source["archive_sha256"],
                source["config_sha256"],
                source["config_base_sha256"],
                *source["scripts"].values(),
            ]
        )
        and all(str(UUID(source[k])) == source[k] for k in ("pipeline_id", "pack_workflow"))
        and all(type(source[k]) is int and source[k] > 0 for k in ("pipeline_number", "pack_job"))
        and source["pack_job_url"] == f"https://circleci.com/gh/{ORB}/{source['pack_job']}",
        "wrong injection identity",
    )


def deployment(root, revision):
    """Verify tracked bytes before rewriting the scenario, at lint start and afterwards."""
    source = read(HERE / "source.json")
    source_check(source)
    config = (root / ".circleci/config.yml").read_bytes()
    candidate = member(config)
    need(
        digest(config) == source["config_sha256"] and digest(candidate) == source["yaml_sha256"],
        "wrong caller or inline member",
    )
    names = {
        ".circleci/config.yml",
        *(".circleci/short-name/" + n for n in SCRIPTS | {"source.json"}),
    }
    tracked = git("ls-tree", "-r", "--name-only", revision, "--", ".circleci").decode().splitlines()
    need(
        set(tracked) == names and not git("diff", revision, "--", ".circleci"),
        "unexpected CI files or local changes",
    )
    for name, value in source["scripts"].items():
        need(digest((HERE / name).read_bytes()) == value, "wrong script " + name)
    need(
        git("rev-parse", "HEAD").decode().strip() == revision == os.environ["CIRCLE_SHA1"]
        and Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() == root,
        "wrong role checkout",
    )
    return source


def prepare(route, case, work):
    root = Path.cwd().resolve()
    revision = os.environ["CIRCLE_SHA1"]
    name = job_name(route, case)
    need(
        re.fullmatch("[0-9a-f]{40}", revision)
        and os.environ["CIRCLE_BRANCH"] == "5587"
        and os.environ["CIRCLE_JOB"] == name
        and not git("status", "--porcelain"),
        "expected a clean epel/5587 checkout and matching job",
    )
    repository(git("config", "--get", "remote.origin.url").decode().strip())
    repository(os.environ["CIRCLE_REPOSITORY_URL"])
    source = deployment(root, revision)
    head, ref = git("ls-remote", "--exit-code", URL + ".git", "HEAD").decode().split()
    need(ref == "HEAD" and re.fullmatch("[0-9a-f]{40}", head), "epel source unavailable")
    work.mkdir(parents=True, exist_ok=False)
    ctx = dict(
        root=str(root),
        home=str(Path.home()),
        input=prepare_input(root, case),
        named_inputs=[SHORT, FQRN],
        repository=URL,
        role_commit=revision,
        role_tree_sha256=digest(git("ls-tree", "-rz", revision)),
        source=source,
        route=route,
        case=case,
        job_name=name,
        job=int(os.environ["CIRCLE_BUILD_NUM"]),
        source_sha256=digest((HERE / "source.json").read_bytes()),
        job_url=os.environ["CIRCLE_BUILD_URL"],
        pipeline_id=str(UUID(os.environ["SHORT_PIPELINE_ID"])),
        workflow=str(UUID(os.environ["CIRCLE_WORKFLOW_ID"])),
        online_head=head,
        image=source["images"][route],
        python=platform.python_version(),
        platform=[platform.system(), platform.machine()],
        versions={tool: metadata.version(tool) for tool in TOOLS},
        interpreter=sys.executable,
    )
    ctx["initial"] = snapshot(ctx)
    need(
        not any(ctx["initial"]["entries"].values()) and ctx["initial"]["environment"] == UNSET,
        "pre-existing role or nonstandard environment",
    )
    save(work / "context.json", ctx)
    # Observe both the short-name resolver and final diagnostics using the exact #5622 files.
    install_observer(work, Path(__file__), verify_short_name=True, standard=True)


def checked_input(ctx):
    root = Path(ctx["root"])
    need(
        Path.cwd().resolve() == root and deployment(root, ctx["role_commit"]) == ctx["source"],
        "changed job checkout or source",
    )
    current = inspect_input(root, ctx["case"])
    need(current == ctx["input"], "input changed while testing")
    return current


def installed_copy(ctx):
    """The separate copy must match the commit (A), not the modified worktree (B)."""
    import yaml

    path = Path(ctx["home"]) / ".ansible/roles" / SHORT
    need(path.resolve() == path, "unexpected placement symlink")
    info = yaml.safe_load((path / "meta/.galaxy_install_info").read_bytes())
    revision = ctx["role_commit"]
    need(info["version"] == revision, "installed revision is not the consumer SHA")
    tree = git("ls-tree", "-rz", revision)
    need(digest(tree) == ctx["role_tree_sha256"], "unexpected consumer tree")
    blobs = {}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        attrs, name = entry.split(b"\t", 1)
        mode, kind, expected = attrs.split()
        name = os.fsdecode(name)
        target = path / name
        need(
            kind == b"blob"
            and mode == b"100644"
            and target.is_file()
            and target.resolve() == target,
            "wrong installed file " + name,
        )
        data = target.read_bytes()
        need(
            hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == expected.decode(),
            "installed bytes differ from consumer commit: " + name,
        )
        blobs[name] = digest(data)
    need(
        {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file() or p.is_symlink()}
        == set(blobs) | {"meta/.galaxy_install_info"},
        "unexpected files in installed copy",
    )
    return dict(repository=URL, revision=revision, path=str(path), files=blobs, tree=digest(tree))


def events(work):
    return [json.loads(line) for line in (work / "events.jsonl").read_text().splitlines()]


def one(rows, label):
    need(len(rows) == 1, f"expected one {label}, got {len(rows)}")
    return rows[0]


def placement(ctx, trace, step):
    calls = [
        e
        for e in trace
        if e["event"] == "start" and e["tool"] == "ansible-galaxy" and "install" in e["argv"]
    ]
    installs = [e for e in trace if e["event"] == "installed"]
    if ctx["case"] != "preinstall":
        need(step is None and not calls and not installs, "unexpected role installation")
        return None
    call = one(calls, "consumer invocation")
    done = one(installs, "successful installation")
    rev = ctx["role_commit"]
    path = str(Path(ctx["home"]) / ".ansible/roles" / SHORT)
    # probe.py compares the exact raw argument in-process. For SSH, src is redacted.
    need(
        step
        and call.get("exact_self_install_arg") is True
        and call["cwd"] == ctx["root"]
        and call["argv"] == ["install", f"git+{URL}.git,{rev}"]
        and call["ppid"] == step["pid"]
        and ctx["initial"]["time_ns"]
        < step["start_ns"]
        < call["time_ns"]
        < done["time_ns"]
        < step["end_ns"]
        and call["pid"] == done["pid"]
        and done["tool"] == "ansible-galaxy"
        and done["revision"] == rev
        and step["transport"] in ("ssh", "https")
        and (
            done["src"] is None
            if step["transport"] == "ssh"
            else done["src"] in (URL, URL + ".git")
        )
        and done["name"] == SHORT
        and done["path"] == done["realpath"] == path,
        "wrong install process, revision or path",
    )
    copy = step["copy"]
    need(
        copy["revision"] == rev
        and copy["repository"] == URL
        and copy["path"] == path
        and copy["tree"] == ctx["role_tree_sha256"],
        "wrong placement source",
    )
    expected = {k: v["sha256"] for k, v in expected_input("a")["files"].items()}
    expected[".circleci/config.yml"] = ctx["source"]["config_sha256"]
    expected.update({".circleci/short-name/" + k: v for k, v in ctx["source"]["scripts"].items()})
    expected[".circleci/short-name/source.json"] = ctx["source_sha256"]
    need(copy["files"] == expected, "copy differs from committed input A or CI files")
    return copy


def preinstall(work):
    ctx = read(work / "context.json")
    need(
        ctx["case"] == "preinstall"
        and not (work / "consumer.json").exists()
        and not (work / "before.json").exists(),
        "unexpected consumer step",
    )
    checked_input(ctx)
    remote = os.environ["CIRCLE_REPOSITORY_URL"]
    repository(remote)
    step = dict(
        pid=os.getpid(),
        start_ns=time.monotonic_ns(),
        transport="https" if remote.startswith("https://") else "ssh",
    )
    subprocess.run(["ansible-galaxy", "install", f"git+{remote},{ctx['role_commit']}"], check=True)
    step.update(copy=installed_copy(ctx), end_ns=time.monotonic_ns())
    placement(ctx, events(work), step)
    save(work / "consumer.json", step)


def observe(work, ctx):
    state = snapshot(ctx)
    state["input"] = checked_input(ctx)
    state["yaml_sha256"] = digest(member(Path(".circleci/config.yml").read_bytes()))
    consumer = work / "consumer.json"
    state["consumer"] = read(consumer) if consumer.exists() else None
    state["copy"] = installed_copy(ctx) if ctx["case"] == "preinstall" else None
    need(state["copy"] == placement(ctx, events(work), state["consumer"]), "changed installation")
    return state


def inventory(ctx, before, after, copy):
    root, home = Path(ctx["root"]), Path(ctx["home"])
    cache = root / ".ansible/roles"
    parent = (root / SCENARIO).parent
    paths = [str(home / ".ansible/roles"), "/usr/share/ansible/roles", "/etc/ansible/roles"]
    dirs = {*paths, str(root), str(root / "roles"), str(parent), str(parent / "roles"), str(cache)}
    for label, state in (("initial", ctx["initial"]), ("before", before), ("after", after)):
        need(
            state["environment"] == UNSET
            and state["roles_paths"] == paths
            and state["roles_paths_origin"] == "default"
            and state["home"] == str(home)
            and state["cache"] == str(cache.parent)
            and state["cache_exists"] is (label == "after"),
            "nonstandard configuration or cache",
        )
        entries = {d: {} for d in dirs}
        if copy and label != "initial":
            entries[paths[0]][SHORT] = dict(
                path=copy["path"], realpath=copy["path"], link=False, version=ctx["role_commit"]
            )
        if label == "after":
            entries[str(cache)][FQRN] = dict(
                path=str(cache / FQRN), realpath=str(root), link=True, version=None
            )
        need(state["entries"] == entries, "unexpected short role, placement or checkout link")
    return [str(cache), *paths]


def validate(ctx, before, trace, rc, after):
    """Replay one job from raw observations. The later cross-repository check binds all six."""
    route, case, source = ctx["route"], ctx["case"], ctx["source"]
    source_check(source)
    root = Path(ctx["root"])
    target = str(root / SCENARIO)
    need(
        digest((json.dumps(source, indent=2) + "\n").encode()) == ctx["source_sha256"],
        "source metadata differs from the generated manifest",
    )
    need(
        ctx["versions"] == source["versions"]
        and ctx["python"] == source["python"]
        and ctx["platform"] == ["Linux", "x86_64"],
        "unexpected tool environment",
    )
    need(
        route in ROUTES
        and case in CASES
        and ctx["repository"] == URL
        and re.fullmatch("[0-9a-f]{40}", ctx["role_commit"])
        and root.is_absolute()
        and ctx["image"] == source["images"][route]
        and ctx["job_name"] == job_name(route, case)
        and type(ctx["job"]) is int
        and ctx["job"] > 0
        and ctx["job_url"].removesuffix("/") == f"https://circleci.com/gh/{REPO}/{ctx['job']}"
        and all(str(UUID(ctx[k])) == ctx[k] for k in ("pipeline_id", "workflow")),
        "wrong consumer identity",
    )
    need(
        ctx["input"] == before["input"] == after["input"] == expected_input(case)
        and before["yaml_sha256"] == after["yaml_sha256"] == source["yaml_sha256"],
        "changed scenario, other input or executed YAML",
    )
    need(not any(e["event"] == "probe-error" for e in trace), "incomplete probe")
    starts = [e for e in trace if e["event"] == "start"]
    runs = [e for e in starts if e["tool"] == "ansible-lint"]
    need([e["argv"] for e in runs] == [["--version"], []], "expected one bare lint")
    version, lint = runs
    need(lint["cwd"] == str(root) and lint["environment"] == UNSET, "nonstandard lint invocation")
    step = before["consumer"]
    copy = placement(ctx, trace, step)
    need(
        copy == before["copy"] == after["copy"]
        and step == after["consumer"]
        and (not step or step["end_ns"] < version["time_ns"]),
        "placement changed or out of order",
    )
    search = inventory(ctx, before, after, copy)

    def observed(event):
        return [
            e
            for e in trace
            if e["event"] == event and e["pid"] == lint["pid"] and e["tool"] == "ansible-lint"
        ]

    need(
        any(
            e["project"] == str(root) and e["reason"] == ".git directory" for e in observed("root")
        ),
        "missing project root",
    )
    opts = one(observed("options"), "lint options")
    need(
        opts["project"] == str(root)
        and not (
            opts["offline"]
            or opts["nodeps"]
            or opts["mocks"]
            or opts["skip_list"]
            or opts["lint_config"]
        ),
        "nonstandard lint options",
    )
    qualified = one(observed("role-name"), "metadata name")
    need(
        qualified["project"] == str(root) and qualified["name"] == FQRN and qualified["check"] == 0,
        "wrong role name or check",
    )
    runtime = one(observed("runtime"), "runtime")
    need(
        runtime["isolated"]
        and runtime["project"] == str(root)
        and runtime["roles"] == search
        and runtime["cache"] == str(root / ".ansible"),
        "unexpected runtime or search order",
    )
    checked = one(observed("checked"), "checked files")
    files = set(ctx["input"]["files"]) | {".circleci/config.yml"}
    files.update(".circleci/short-name/" + n for n in SCRIPTS | {"source.json"})
    need(checked["files"] == sorted(str(root / n) for n in files), "wrong checked files")
    syntax = one(
        [
            e
            for e in starts
            if e["tool"] == "ansible-playbook"
            and "--syntax-check" in e["argv"]
            and any(str(root / arg) == target for arg in e["argv"])
        ],
        "scenario syntax check",
    )
    role = one(
        [e for e in trace if e["pid"] == syntax["pid"] and e["event"] in ("role", "missing-role")],
        "target resolution",
    )
    parent = Path(target).parent
    need(
        syntax["cwd"] == str(root)
        and syntax["ppid"] == lint["pid"]
        and role["tool"] == "ansible-playbook"
        and role["name"] == ctx["input"]["reference"]
        and role["searches"] == [str(parent / "roles"), *search, str(parent)],
        "wrong search or role",
    )
    diag = one(observed("diagnostics"), "final diagnostics")
    need(
        ctx["initial"]["time_ns"]
        < version["time_ns"]
        < before["time_ns"]
        < lint["time_ns"]
        < syntax["time_ns"]
        < role["time_ns"]
        < checked["time_ns"]
        < diag["time_ns"]
        < after["time_ns"],
        "unexpected execution order",
    )
    findings = checked["matches"]
    need(
        type(rc) is int and type(diag["count"]) is int and diag["count"] == len(findings),
        "missing exit or diagnostic count",
    )
    if case == "a":
        finding = one(findings, "short name diagnostic")
        tag = "syntax-check[specific]"
        need(
            rc == 2
            and role["event"] == "missing-role"
            and diag["findings"] == [dict(file=target, line=8, rule=tag)]
            and finding["file"] == target
            and finding["line"] == 8
            and finding["tag"] == tag
            and re.fullmatch(
                r"The role ['\"]epel['\"] was not found in: "
                + re.escape(":".join(role["searches"])),
                finding["message"],
                re.I,
            ),
            "expected only the missing epel reference at line 8 and real exit 2",
        )
    else:
        need(
            rc == 0
            and findings == diag["findings"] == []
            and role["event"] == "role"
            and role["path"] == role["realpath"] == str(root),
            "expected checkout resolution and exit 0",
        )
    return dict(
        result="passed",
        route=route,
        case=case,
        group="independent" if copy else "control",
        job=ctx["job"],
        job_url=ctx["job_url"],
        pipeline_id=ctx["pipeline_id"],
        workflow=ctx["workflow"],
        role_commit=ctx["role_commit"],
        input=ctx["input"],
        source=source,
        yaml_sha256=after["yaml_sha256"],
        image=ctx["image"],
        versions=ctx["versions"],
        checked_files=checked["files"],
        resolution=role,
        consumer_install=copy,
        orb_install_count=0,
        lint_exit=rc,
        diagnostics=findings,
    )


def replay(work):
    return validate(
        read(work / "context.json"),
        read(work / "before.json"),
        events(work),
        int((work / "lint-exit").read_text()),
        read(work / "after.json"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("prepare", "setup"):
        cmd = sub.add_parser(name)
        cmd.add_argument("route", choices=ROUTES)
        cmd.add_argument("case", choices=CASES)
    for name in ("preinstall", "place", "before", "verify", "cleanup", "require-result"):
        sub.add_parser(name)
    for cmd in sub.choices.values():
        cmd.add_argument("work", nargs="?", type=Path, default=WORK)
    args = parser.parse_args()
    work = args.work.resolve()
    if args.action == "prepare":
        python = interpreter()
        os.execv(python, [python, __file__, "setup", args.route, args.case, str(work)])
    elif args.action == "setup":
        prepare(args.route, args.case, work)
    elif args.action == "preinstall":
        python = read(work / "context.json")["interpreter"]
        os.execv(python, [python, __file__, "place", str(work)])
    elif args.action == "place":
        preinstall(work)
    elif args.action == "cleanup":
        cleanup(work)
    elif args.action == "require-result":
        need(
            read(work / "hook.json").get("cleaned") and replay(work) == read(work / "result.json"),
            "missing cleanup, observations or verified result",
        )
    else:
        ctx = read(work / "context.json")
        save(
            work / ("before.json" if args.action == "before" else "after.json"), observe(work, ctx)
        )
        if args.action == "verify":
            result = replay(work)
            save(work / "result.json", result)
            print(f"{ctx['job_name']}: verified real lint exit {result['lint_exit']}")


if __name__ == "__main__":
    main()
