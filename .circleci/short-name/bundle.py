"""Generate the epel caller ZIP from one verified ordinary injection pack."""

import argparse
import json
from pathlib import Path
import re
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


def base_config():
    with urlopen(
        f"https://raw.githubusercontent.com/{REPO}/{BASE}/.circleci/config.yml", timeout=45
    ) as r:
        return r.read()


def render(base, raw, source):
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


def files(record, raw, base):
    import yaml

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
    source = {k: record[k] for k in keys}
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
    executors = yaml.safe_load(raw)["executors"]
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
    scripts = {name: path.read_bytes() for name, path in paths.items()}
    source.update(
        orb_repository=ORB, epel_base=BASE, scripts={n: digest(data) for n, data in scripts.items()}
    )
    config = render(base, raw, source)
    source["config_sha256"] = digest(config)
    prefix = ".circleci/short-name/"
    return {
        ".circleci/config.yml": config,
        prefix + "source.json": (json.dumps(source, indent=2) + "\n").encode(),
        **{prefix + n: data for n, data in scripts.items()},
    }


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
    args = p.parse_args()
    write_zip(
        args.output,
        files(
            json.loads((args.pack / "pack.json").read_bytes()),
            (args.pack / "orb.yml").read_bytes(),
            base_config(),
        ),
    )
