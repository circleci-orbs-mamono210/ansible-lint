"""Generate the epel caller ZIP from one verified ordinary injection pack."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "role-handoff"))
from pack import BASE, BASE_CONFIG_SHA256, replace_once
from role import BEGIN, END, CASES, ROUTES, REPO, digest, job_name, member, need

ORB = "circleci-orbs-mamono210/ansible-lint"
DRIVER = "python3 .circleci/short-name/role.py"
V3 = "3.0.0"
PREFIX = ".circleci/short-name/"
OBSERVER_COMMIT = "35a3025243b03c2e90c92403557104c7f2b60da1"
OBSERVER_HASHES = {
    "observer.py": "9207c5c6cff711c3b65307aa86427165d64deb69f4fe620cfcb90621080ba6a9",
    "probe.py": "dd192ec32d92c037fd474aa5f823d4f89832c11a5c703c850edcb55a5148ae85",
}


def base_config():
    with urlopen(
        f"https://raw.githubusercontent.com/{REPO}/{BASE}/.circleci/config.yml", timeout=45
    ) as r:
        return r.read()


def _render_legacy(base, raw, source):
    """Reconstruct v2.1.0 only when verifying archived #5587 results."""
    need(digest(base) == BASE_CONFIG_SHA256, "unexpected epel base configuration")
    need(
        raw.endswith(b"\n") and b"\r" not in raw and digest(raw) == source["yaml_sha256"],
        "wrong packed bytes",
    )
    origin = f"    # {source['orb_commit']} / pipeline {source['pipeline_number']} / pack {source['pack_job']}\n"
    body = b"".join(
        b"    " + line if line != b"\n" else line for line in raw.splitlines(keepends=True)
    )
    config = replace_once(
        base,
        b"\norbs:\n",
        b"\norbs:\n  candidate:\n"
        + origin.encode()
        + b"    # yamllint disable rule:indentation\n"
        + BEGIN
        + body
        + END
        + b"  # yamllint enable rule:indentation\n",
    )
    jobs, names = [], []
    for route in ROUTES:
        for case in CASES:
            name = job_name(route, case)
            names.append(name)
            jobs.extend(
                [
                    f"  {name}:",
                    f"    executor: candidate/{route}",
                    "    environment:",
                    "      SHORT_PIPELINE_ID: << pipeline.id >>",
                    "    steps:",
                    "      - checkout",
                ]
            )
            if route == "python":
                jobs.append("      - candidate/install")
            jobs.extend(
                [
                    "      - run:",
                    "          name: Record the clean input and attach observers",
                    f"          command: {DRIVER} prepare {route} {case}",
                ]
            )
            if case == "omitted":
                jobs.append("      - candidate/execute")
            else:
                jobs.extend(["      - candidate/execute:", "          molecule_role_test: true"])
            jobs.extend(
                [
                    "      - run:",
                    "          name: Remove job-local observers",
                    "          when: always",
                    f"          command: {DRIVER} cleanup",
                    "      - run:",
                    "          name: Require evidence of the real lint exit",
                    "          when: always",
                    f"          command: {DRIVER} require-result",
                    "      - store_artifacts:",
                    "          path: /tmp/short-name-evidence",
                    "          destination: short-name",
                ]
            )
    config = replace_once(config, b"\njobs:\n", ("\njobs:\n" + "\n".join(jobs) + "\n").encode())
    branch = '      equal: ["5587", << pipeline.git.branch >>]\n'
    workflow = "  short-name-5587:\n    when:\n" + branch + "    jobs:\n"
    workflow += "".join(f"      - {name}\n" for name in names)
    workflow += "  build:\n    unless:\n" + branch + "    jobs:\n"
    config = replace_once(config, b"  build:\n    jobs:\n", workflow.encode())
    need(member(config) == raw, "packed YAML changed during embedding")
    return config


def files(record, raw, base, *, replay_v2=False):
    import yaml

    release = record.get("target_release")
    if replay_v2:
        need(release in (None, "2.1.0"), "wrong v2 replay target")
    else:
        need(release == V3, "expected a v3 injection pack")
    keys = (
        "orb_commit",
        "src_tree",
        "yaml_sha256",
        "archive_sha256",
        "pack_workflow",
        "pack_job",
        "pack_job_url",
        "pipeline_id",
        "pipeline_number",
    )
    need(all(k in record for k in keys), "incomplete pack identity")
    source = {k: record[k] for k in keys}
    need(
        all(
            type(value) is (int if k in ("pipeline_number", "pack_job") else str)
            for k, value in source.items()
        ),
        "wrong pack metadata type",
    )
    need(
        all(re.fullmatch("[0-9a-f]{40}", source[k]) for k in ("orb_commit", "src_tree"))
        and all(re.fullmatch("[0-9a-f]{64}", source[k]) for k in ("yaml_sha256", "archive_sha256"))
        and source["pipeline_number"] > 0
        and source["pack_job"] > 0
        and source["pack_job_url"] == f"https://circleci.com/gh/{ORB}/{source['pack_job']}",
        "invalid ordinary pack identity",
    )
    for key in ("pipeline_id", "pack_workflow"):
        need(str(UUID(source[key])) == source[key], "invalid source UUID")
    need(digest(raw) == source["yaml_sha256"], "wrong injection member")
    pack = yaml.safe_load(raw)
    executors = pack["executors"]
    source["images"] = {r: executors[r]["parameters"]["image"]["default"] for r in ROUTES}
    need(
        all(re.fullmatch(r".+@sha256:[0-9a-f]{64}", i) for i in source["images"].values()),
        "expected digest-pinned executor images",
    )
    paths = {
        "role.py": HERE / "role.py",
        "observer.py": HERE.parent / "omitted-roles/observer.py",
        "probe.py": HERE.parent / "omitted-roles/probe.py",
    }
    if release == V3:
        from inputs import INPUT_BASE
        from role_v3 import TOOLS

        need(record.get("purpose", "injection") == "injection", "not an injection pack")
        root = HERE.parents[1]
        lock = json.loads((root / "python-install-lock.json").read_bytes())
        image = json.loads((root / "image-lock.json").read_bytes())
        need(
            source["images"]
            == {
                "default": image["selected_image"]["reference"],
                "python": lock["base_environment"]["image_reference"],
            },
            "wrong default image",
        )
        source["python"] = lock["base_environment"]["interpreter_version"]
        source["versions"] = {
            d["name"]: d["version"]
            for d in lock["fixed_set"]["distributions"]
            if d["name"] in TOOLS
        }
        paths.update({"role.py": HERE / "role_v3.py", "inputs.py": HERE / "inputs.py"})
        source.update(
            target_release=V3,
            orb_repository=ORB,
            config_base=BASE,
            config_base_sha256=BASE_CONFIG_SHA256,
            epel_base=INPUT_BASE,
            observer_commit=OBSERVER_COMMIT,
            purpose="injection",
        )
        if record.get("local_only"):
            source["local_only"] = True
        for key in ("caller_sha256", "continued_source_sha256"):
            if key in record:
                need(re.fullmatch("[0-9a-f]{64}", record[key]), "wrong caller hash")
                source[key] = record[key]
    scripts = {name: path.read_bytes() for name, path in paths.items()}
    if release == V3:
        source["scripts"] = {n: digest(data) for n, data in scripts.items()}
        for name, pin in OBSERVER_HASHES.items():
            need(source["scripts"][name] == pin, "recheck #5623 C2 and C4 after changing " + name)
        config = render_v3(base, raw, source, pack)
    else:
        source.update(
            orb_repository=ORB,
            epel_base=BASE,
            scripts={n: digest(data) for n, data in scripts.items()},
        )
        config = _render_legacy(base, raw, source)
    source["config_sha256"] = digest(config)
    return {
        ".circleci/config.yml": config,
        PREFIX + "source.json": (json.dumps(source, indent=2) + "\n").encode(),
        **{PREFIX + n: data for n, data in scripts.items()},
    }


def render_v3(base, raw, source, pack):
    """Use only the pinned header. Never nest a previous caller or run its production jobs."""
    import yaml
    from role_v3 import BEGIN, END, CASES, member

    need(digest(base) == BASE_CONFIG_SHA256, "unexpected epel base configuration")
    header, marker, _ = base.partition(b"\norbs:\n")
    need(marker and yaml.safe_load(header) == {"version": 2.1}, "wrong config template")
    need(
        raw.endswith(b"\n")
        and b"\r" not in raw
        and not re.search(rb"molecule[-_](role|playbook)[-_]test", raw, re.I),
        "old or invalid v3 member",
    )
    execute = pack["commands"]["execute"]
    need(
        "parameters" not in execute
        and "install" in pack["commands"]
        and execute["steps"][-1]["run"]["command"] == "ansible-lint",
        "expected v3 execute",
    )
    body = b"".join(b"    " + x if x != b"\n" else x for x in raw.splitlines(keepends=True))
    # Keep even terminal blank lines. The producer IDs also bind the caller to a single pack.
    origin = f"    # {source['orb_commit']} / pipeline {source['pipeline_number']} / pack {source['pack_job']}\n"
    # The packed YAML uses four-space steps inside a two-space epel file.
    # As in the pinned caller, exempt only that immutable member's indentation.
    config = (
        header
        + marker
        + b"  candidate:\n"
        + origin.encode()
        + b"    # yamllint disable rule:indentation\n"
        + BEGIN
        + body
        + END
        + b"# yamllint enable rule:indentation\n\n"
    )
    jobs = {}
    for route in ROUTES:
        for case in CASES:
            steps = ["checkout"]
            if route == "python":
                steps.append("candidate/install")
            steps.append(
                {
                    "run": {
                        "name": "Prepare the pinned epel input",
                        "command": f"{DRIVER} prepare {route} {case}",
                    }
                }
            )
            if case == "preinstall":
                steps.append(
                    {
                        "run": {
                            "name": "Install the consumer commit separately",
                            "command": DRIVER + " preinstall",
                        }
                    }
                )
            steps.append("candidate/execute")
            for cmd in ("cleanup", "require-result"):
                steps.append({"run": {"command": f"{DRIVER} {cmd}", "when": "always"}})
            steps.append(
                {
                    "store_artifacts": {
                        "path": "/tmp/short-name-evidence",
                        "destination": "short-name",
                    }
                }
            )
            jobs[job_name(route, case)] = {
                "executor": "candidate/" + route,
                "environment": {"SHORT_PIPELINE_ID": "<< pipeline.id >>"},
                "steps": steps,
            }
    workflow = {"when": {"equal": ["5587", "<< pipeline.git.branch >>"]}, "jobs": list(jobs)}

    class CallerDumper(yaml.SafeDumper):
        def increase_indent(self, flow=False, indentless=False):
            return super().increase_indent(flow, False)

    config += yaml.dump(
        {"jobs": jobs, "workflows": {"short-name-v3": workflow}},
        Dumper=CallerDumper,
        width=160,
        sort_keys=False,
    ).encode()
    need(
        member(config) == raw and yaml.safe_load(config)["orbs"] == {"candidate": pack},
        "packed YAML changed during embedding",
    )
    return config


def check_v3_zip(path, record, raw, base):
    """Compare each ZIP entry to the original pack and sources, not the enclosed manifest alone."""
    need(record.get("target_release") == V3, "expected v3 source")
    expected = files(record, raw, base)
    with ZipFile(path) as archive:
        need(sorted(archive.namelist()) == sorted(expected), "wrong or duplicate ZIP entries")
        for info in archive.infolist():
            data = expected[info.filename]
            need(
                info.file_size == len(data)
                and info.external_attr >> 16 == 0o100644
                and archive.read(info) == data,
                "changed ZIP member " + info.filename,
            )
    return json.loads(expected[PREFIX + "source.json"])


def check_producer(record, directory):
    """Use the ordinary pack already authenticated by omitted-roles/evidence.py."""

    def git(*args):
        return subprocess.check_output(["git", "-C", HERE, *args], text=True).strip()

    sha = git("rev-parse", "HEAD")
    caller = (directory / "caller.yml").read_bytes()
    need(
        not record.get("local_only")
        and record["orb_commit"] == sha
        and os.environ.get("CIRCLE_SHA1", sha) == sha
        and git("rev-parse", "HEAD:src") == record["src_tree"]
        and record["caller"] == ".circleci/test-deploy.yml"
        and caller == (HERE.parent / "test-deploy.yml").read_bytes()
        and digest(caller) == record["caller_sha256"]
        and re.fullmatch("[0-9a-f]{64}", record["continued_source_sha256"])
        and not git(
            "status",
            "--porcelain",
            "--untracked-files=no",
            "--",
            "..",
            "../../src",
            "../../image-lock.json",
            "../../python-install-lock.json",
        ),
        "foreign pack, modified Orb checkout or mismatched caller",
    )


def write_zip(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as z:
        for name, data in sorted(members.items()):
            info = ZipInfo(name)
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            z.writestr(info, data)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pack", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--target-release", choices=(V3,), required=True)
    p.add_argument("--base-config", type=Path, help="offline copy of the pinned epel config")
    p.add_argument("--check", action="store_true", help="verify an existing v3 ZIP")
    args = p.parse_args()
    record = json.loads((args.pack / "pack.json").read_bytes())
    need(record.get("target_release") == args.target_release, "wrong target release")
    check_producer(record, args.pack)
    raw = (args.pack / "orb.yml").read_bytes()
    base = args.base_config.read_bytes() if args.base_config else base_config()
    if not args.check:
        write_zip(args.output, files(record, raw, base))
    print(json.dumps(check_v3_zip(args.output, record, raw, base), indent=2))
