"""Record and verify one real epel short-name control in a disposable checkout."""

import sys

sys.dont_write_bytecode = True
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
from importlib import metadata
from urllib.parse import urlsplit
from uuid import UUID

HERE = Path(__file__).resolve().parent
if not (HERE / "observer.py").is_file():
    sys.path.insert(0, str(HERE.parent / "omitted-roles"))
from observer import cleanup, install_observer, interpreter, need, read, save, snapshot
from probe import VARIABLES

REPO = "ansible-roles-mamono210/epel"
URL = "https://github.com/" + REPO
INPUT_TREE = "87e268a81d11ec3a93d712ecab0a6ba65912b3d8b8024b1ff50bf36de98b6f94"
SCENARIO = "molecule/default/converge.yml"
SHORT = "epel"
FQRN = "mamono210.epel"
ROUTES = ("default", "python")
CASES = ("omitted", "explicit")
TOOLS = ("ansible", "ansible-core", "ansible-lint", "ansible-compat")
BEGIN = b"    # BEGIN packed candidate 5587\n"
END = b"  # END packed candidate 5587\n"
WORK = Path("/tmp/short-name-evidence")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def member(config):
    need(config.count(BEGIN) == config.count(END) == 1, "ambiguous inline candidate")
    body, end, _ = config.split(BEGIN)[1].partition(END)
    lines = body.splitlines(keepends=True)
    need(
        end and lines and all(x == b"\n" or x.startswith(b"    ") for x in lines), "invalid member"
    )
    return b"".join(x if x == b"\n" else x[4:] for x in lines)


def job_name(route, case):
    return f"short-{route}-{case}"


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def repository(value):
    if value.startswith("git@github.com:"):
        value = "ssh://git@github.com/" + value.split(":", 1)[1]
    p = urlsplit(value)
    need(
        p.scheme in ("https", "ssh")
        and p.hostname == "github.com"
        and p.path.strip("/").removesuffix(".git") == REPO,
        "unexpected role repository",
    )
    return URL


def input_record(root):
    import yaml

    names = git("ls-tree", "-rz", "--name-only", "HEAD").decode().rstrip("\0").split("\0")
    tree = git("ls-tree", "-z", "HEAD").split(b"\0")
    tree_hash = digest(
        b"".join(x + b"\0" for x in tree if x and x.split(b"\t", 1)[1] != b".circleci")
    )
    need(tree_hash == INPUT_TREE, "role input differs from the pinned epel tree")
    need(
        not any(Path(n).name in ("requirements.yml", "requirements.yaml") for n in names),
        "unexpected role requirements",
    )
    meta = yaml.safe_load((root / "meta/main.yml").read_bytes())
    info = meta["galaxy_info"]
    source = "namespace" if info.get("namespace") else "author"
    namespace, short = info[source], info["role_name"]
    play = yaml.safe_load((root / SCENARIO).read_bytes())
    need(
        REPO.split("/")[-1] == short == SHORT
        and f"{namespace}.{short}" == FQRN
        and not meta["dependencies"]
        and play[0]["roles"] == [short],
        "unexpected role input",
    )
    return dict(
        playbook=SCENARIO,
        tree=tree_hash,
        name=short,
        namespace=namespace,
        namespace_source=source,
        fqrn=FQRN,
        requirements=[],
        dependencies=[],
    )


def content_record(directory, revision):
    # Compare installed bytes backwards to every blob of the consumer commit, including CI files.
    tree = git("ls-tree", "-rz", revision)
    files = {}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        attrs, name = entry.split(b"\t", 1)
        mode, kind, expected = attrs.split()
        relative = os.fsdecode(name)
        target = directory / relative
        need(
            kind == b"blob"
            and mode in (b"100644", b"100755")
            and target.is_file()
            and not target.is_symlink(),
            "missing or nonregular installed file: " + relative,
        )
        data = target.read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        need(actual == expected.decode(), "installed file differs from role revision: " + relative)
        files[relative] = actual
    marker = ".circleci/short-name/source.json"
    need(marker in files, "candidate-specific file absent from installed role")
    return {"git_tree_sha256": digest(tree), "files": len(files), "marker_blob": files[marker]}


def prepare(route, case, work):
    root = Path.cwd().resolve()
    work.mkdir(parents=True, exist_ok=False)
    revision = os.environ["CIRCLE_SHA1"]
    need(
        re.fullmatch("[0-9a-f]{40}", revision)
        and git("rev-parse", "HEAD").decode().strip() == revision
        and Path(os.fsdecode(git("rev-parse", "--show-toplevel")).strip()).resolve() == root
        and os.environ["CIRCLE_BRANCH"] == "5587"
        and not git("status", "--porcelain")
        and not os.path.lexists(root / ".ansible"),
        "expected a clean epel/5587 Git checkout",
    )
    repository(os.environ["CIRCLE_REPOSITORY_URL"])
    repository(git("config", "--get", "remote.origin.url").decode().strip())
    source = read(HERE / "source.json")
    config = (root / ".circleci/config.yml").read_bytes()
    need(
        config == git("show", "HEAD:.circleci/config.yml")
        and digest(config) == source["config_sha256"]
        and digest(member(config)) == source["yaml_sha256"],
        "deployed caller or inline candidate changed",
    )
    need(
        all(
            digest((HERE / name).read_bytes()) == value for name, value in source["scripts"].items()
        ),
        "deployed observer differs from bundle",
    )
    online = git("ls-remote", "--exit-code", URL + ".git", "HEAD").decode().split()
    need(
        len(online) == 2 and re.fullmatch("[0-9a-f]{40}", online[0]) and online[1] == "HEAD",
        "online epel source unavailable",
    )
    job = int(os.environ["CIRCLE_BUILD_NUM"])
    job_url = os.environ["CIRCLE_BUILD_URL"]
    pipeline = str(UUID(os.environ["SHORT_PIPELINE_ID"]))
    workflow = str(UUID(os.environ["CIRCLE_WORKFLOW_ID"]))
    ctx = dict(
        root=str(root),
        home=str(Path.home().resolve()),
        input=input_record(root),
        named_inputs=[SHORT, FQRN],
        repository=URL,
        role_commit=revision,
        case=case,
        route=route,
        job=job,
        job_url=job_url,
        job_name=job_name(route, case),
        workflow=workflow,
        pipeline_id=pipeline,
        source=source,
        online={"url": URL + ".git", "HEAD": online[0]},
        versions={p: metadata.version(p) for p in TOOLS},
        python=platform.python_version(),
        interpreter=sys.executable,
        platform=[platform.system(), platform.machine()],
        entrypoints={
            p: shutil.which(p) for p in ("ansible-lint", "ansible-galaxy", "ansible-playbook")
        },
        image=source["images"][route],
    )
    ctx["initial"] = snapshot(ctx)
    need(
        not any(ctx["initial"]["entries"].values()), "old short or namespace-qualified role present"
    )
    save(work / "context.json", ctx)
    install_observer(work, Path(__file__).resolve(), verify_short_name=True)


def before_lint(work):
    ctx = read(work / "context.json")
    state = snapshot(ctx)
    state["installed"] = {}
    for names in state["entries"].values():
        if SHORT in names:
            item = names[SHORT]
            need(
                not item["link"] and item["version"] == ctx["role_commit"],
                "unexpected short role before lint",
            )
            state["installed"][item["path"]] = content_record(
                Path(item["path"]), ctx["role_commit"]
            )
    save(work / "before.json", state)


def once(rows, label):
    need(len(rows) == 1, f"expected one {label}, got {len(rows)}")
    return rows[0]


def validate(ctx, before, trace, rc, after):
    """Pure decision logic used by the consumer and independently on the Orb side."""
    explicit = ctx["case"] == "explicit"
    root = Path(ctx["root"])
    target = str(root / SCENARIO)
    standard = [
        str(Path(ctx["home"]) / ".ansible/roles"),
        "/usr/share/ansible/roles",
        "/etc/ansible/roles",
    ]
    unset = dict.fromkeys(VARIABLES, "unset")
    need(
        ctx["input"]["tree"] == INPUT_TREE
        and ctx["input"]["playbook"] == SCENARIO
        and ctx["input"]["fqrn"] == FQRN
        and ctx["input"]["name"] == SHORT
        and not ctx["input"]["requirements"]
        and not ctx["input"]["dependencies"]
        and not any(ctx["initial"]["entries"].values()),
        "uncontrolled input",
    )
    need(not any(e["event"] == "probe-error" for e in trace), "incomplete process observation")
    starts = [e for e in trace if e["event"] == "start"]
    lint = once(
        [e for e in starts if e["tool"] == "ansible-lint" and e["argv"] != ["--version"]], "lint"
    )
    need(
        lint["argv"] == [] and lint["cwd"] == str(root) and lint["environment"] == unset,
        "unexpected lint invocation",
    )
    for state in [ctx["initial"], before]:
        need(
            state["roles_paths"] == standard and state["environment"] == unset,
            "nonstandard role environment",
        )

    def events(name):
        return [e for e in trace if e["pid"] == lint["pid"] and e["event"] == name]

    need(
        any(e["project"] == str(root) and e["reason"] == ".git directory" for e in events("root")),
        "missing Git root selection",
    )
    opts = once(events("options"), "effective options")
    need(
        opts["project"] == str(root)
        and not (opts["offline"] or opts["nodeps"] or opts["mocks"])
        and "role-name" not in opts["skip_list"],
        "nonstandard lint options",
    )
    need(
        any(
            e["project"] == str(root) and e["name"] == FQRN and e["check"] == 0
            for e in events("role-name")
        ),
        "default check did not accept the qualified role name",
    )
    runtime = events("runtime")
    need(runtime, "no live runtime event")
    live = runtime[-1]
    cache = root / ".ansible"
    inventory = before["entries"]
    need(
        live["isolated"]
        and live["project"] == str(root)
        and live["cache"] == str(cache)
        and str(cache / "roles") in live["roles"]
        and set(map(os.path.normpath, live["roles"])) <= inventory.keys(),
        "unobserved role search location or cache",
    )
    result = once(events("checked"), "lint result")
    need(
        {target, str(root / "meta/main.yml"), str(root / "tasks/main.yml")} <= set(result["files"]),
        "expected role and scenario were not linted",
    )
    pids = {
        e["pid"]
        for e in starts
        if e["tool"] == "ansible-playbook"
        and "--syntax-check" in e["argv"]
        and any(os.path.normpath(os.path.join(e["cwd"], a)) == target for a in e["argv"])
    }
    need(pids, "missing actual scenario syntax check")
    roles = [
        e
        for e in trace
        if e["pid"] in pids and e["event"] in ("role", "missing-role") and e["name"] == SHORT
    ]
    need(
        roles
        and all(
            e["searches"] and set(map(os.path.normpath, e["searches"])) <= inventory.keys()
            for e in roles
        ),
        "role resolver did not search the inventoried locations",
    )
    installs = [e for e in starts if e["tool"] == "ansible-galaxy" and "install" in e["argv"]]
    old = [names[SHORT] for names in inventory.values() if SHORT in names]
    q = after["entries"].get(str(cache / "roles"), {}).get(FQRN)
    need(q and q["link"] and q["realpath"] == str(root), "wrong qualified project symlink")
    origin = None
    if explicit:
        install = once(installs, "Galaxy install")
        need(
            install["time_ns"] < lint["time_ns"]
            and install.get("exact_self_install_arg")
            and install["argv"] == ["install", f"git+{URL}.git,{ctx['role_commit']}"],
            "expected exact self install before lint",
        )
        placed = once(old, "installed short role")
        path = placed["path"]
        actual = after["entries"].get(str(Path(path).parent), {}).get(SHORT)
        content = before["installed"].get(path)
        need(
            content
            and content["files"] > 0
            and content["marker_blob"]
            and content["git_tree_sha256"]
            and content == after["installed"].get(path),
            "installed contents were not verified",
        )
        need(
            actual == placed
            and placed["version"] == ctx["role_commit"]
            and not placed["link"]
            and placed["realpath"] == path
            and path != str(root)
            and str(Path(path).parent) in standard
            and Path(path).name == SHORT
            and all(e["event"] == "role" and e["realpath"] == path for e in roles),
            "syntax check did not resolve the installed revision",
        )
        need(rc == 0 and not result["matches"], "unexpected explicit lint result")
        origin = dict(repository=URL, **placed, **content)
    else:
        need(
            not installs
            and not old
            and not before["installed"]
            and all(SHORT not in x for x in after["entries"].values())
            and all(e["event"] == "missing-role" for e in roles),
            "short role unexpectedly supplied",
        )
        finding = once(result["matches"], "lint failure")
        need(
            rc == 2
            and finding["file"] == target
            and finding["tag"] == "syntax-check[specific]"
            and re.search(
                r"\bthe role ['\"]epel['\"] was not found in\b", finding["message"], re.I
            ),
            "expected only epel not found in the target scenario with lint exit 2",
        )
    return dict(
        result="passed",
        route=ctx["route"],
        case=ctx["case"],
        role_commit=ctx["role_commit"],
        orb_commit=ctx["source"]["orb_commit"],
        yaml_sha256=ctx["source"]["yaml_sha256"],
        image=ctx["image"],
        versions=ctx["versions"],
        job=ctx["job"],
        job_url=ctx["job_url"],
        pipeline_id=ctx["pipeline_id"],
        workflow=ctx["workflow"],
        scenario=target,
        project_dir=live["project"],
        project_reason=".git directory",
        cache_dir=live["cache"],
        lint_exit=rc,
        diagnostics=result["matches"],
        orb_install_count=len(installs),
        orb_install_argv=[e["argv"] for e in installs],
        role_origin=origin,
    )


def finish(work):
    ctx = read(work / "context.json")
    after = snapshot(ctx)
    after["installed"] = {
        p: content_record(Path(p), ctx["role_commit"])
        for p in read(work / "before.json")["installed"]
    }
    save(work / "after.json", after)
    need(
        git("rev-parse", "HEAD").decode().strip() == ctx["role_commit"]
        and not git("diff", "HEAD", "--"),
        "tracked input changed during lint",
    )
    events = [json.loads(x) for x in (work / "events.jsonl").read_text().splitlines()]
    rc = int((work / "lint-exit").read_text())
    verdict = validate(ctx, read(work / "before.json"), events, rc, after)
    save(work / "result.json", verdict)
    print(f"{ctx['job_name']}: lint exit {rc}, Orb installs {verdict['orb_install_count']}, passed")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="cmd", required=True)
    for name in ("prepare", "setup"):
        p = sub.add_parser(name)
        p.add_argument("route", choices=ROUTES)
        p.add_argument("case", choices=CASES)
    for name in ("before", "verify", "cleanup", "require-result"):
        sub.add_parser(name)
    for p in sub.choices.values():
        p.add_argument("work", type=Path, nargs="?", default=WORK)
    a = cli.parse_args()
    if a.cmd == "prepare":
        active = interpreter()
        os.execv(active, [active, __file__, "setup", *sys.argv[2:]])
    elif a.cmd == "setup":
        prepare(a.route, a.case, a.work)
    elif a.cmd == "before":
        before_lint(a.work)
    elif a.cmd == "verify":
        finish(a.work)
    elif a.cmd == "cleanup":
        cleanup(a.work)
    else:
        need(
            read(a.work / "result.json").get("result") == "passed", "missing successful observation"
        )


if __name__ == "__main__":
    main()
