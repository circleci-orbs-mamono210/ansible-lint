"""Prepare a private working copy for orb-tools/pack and export its actual output."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from urllib.request import urlopen
from uuid import UUID
from zipfile import ZipFile, ZIP_DEFLATED

from observe import BEGIN, END, ROLE, embedded_yaml

HERE = Path(__file__).resolve().parent
BASE = "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
BASE_CONFIG_SHA256 = "840d1d6047e0bdc1db052443be8c23fc91ff8a34077903b5d0d3dc15e3cfcebf"
STAGE = Path("/tmp/role-handoff-src")
PACK = Path("/tmp/role-handoff-pack/orb.yml")
OUTPUT = Path("/tmp/role-handoff-output")
PROBE = ".circleci/role-handoff-observe.py"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args])


def producer():
    commit = os.environ["CIRCLE_SHA1"]
    pipeline = str(UUID(os.environ["HANDOFF_PIPELINE_ID"]))
    job = int(os.environ["CIRCLE_BUILD_NUM"])
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or job <= 0:
        raise ValueError("invalid producer identity")
    if git("rev-parse", "HEAD").decode().strip() != commit:
        raise ValueError("producer checkout does not match the CI revision")
    return {"orb_commit": commit, "orb_pipeline": pipeline, "orb_job": job}


def prepare(candidate, stage):
    # Read tracked bytes from the exact Git tree. The ordinary pack uses src/ unchanged.
    stage.mkdir(parents=True)
    files = git("ls-tree", "-r", "-z", "--name-only", candidate["orb_commit"], "src")
    for entry in files.rstrip(b"\0").split(b"\0"):
        name = entry.decode()
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git("show", candidate["orb_commit"] + ":" + name))
    execute = stage / "src/commands/execute.yml"
    original = execute.read_bytes()
    last = b"      command: ansible-lint\n"
    if original.count(last) != 1 or not original.endswith(last):
        raise ValueError("expected one final no-argument lint invocation")
    command = (
        "      command: |\n"
        f"        python3 {PROBE} {candidate['orb_commit']} "
        f"{candidate['orb_pipeline']} {candidate['orb_job']} || exit $?\n"
        "        ansible-lint\n"
    )
    execute.write_bytes(original[: -len(last)] + command.encode())


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"expected one insertion point: {old!r}")
    return source.replace(old, new)


def role_config(base, packed):
    if digest(base) != BASE_CONFIG_SHA256:
        raise ValueError("unexpected epel base configuration")
    if not packed.endswith(b"\n") or b"\r" in packed:
        raise ValueError("expected LF-terminated packed YAML")
    # Preserve even terminal blank lines. Never reserialize the source for hashing.
    indented = b"".join(
        b"    " + line if line != b"\n" else line for line in packed.splitlines(keepends=True)
    )
    # The pack's own four-space layout is preserved within epel's two-space file.
    start = b"\norbs:\n  candidate:\n    # yamllint disable rule:indentation\n"
    finish = b"    # yamllint enable rule:indentation\n"
    config = replace_once(base, b"\norbs:\n", start + BEGIN + indented + END + finish)
    jobs = []
    for route in ("default", "python"):
        lines = [
            f"  handoff-{route}:",
            f"    executor: candidate/{route}",
            "    environment:",
            "      HANDOFF_ROLE_PIPELINE: << pipeline.id >>",
            "    steps:",
            "      - checkout",
        ]
        if route == "python":
            lines.append("      - candidate/install")
        lines += [
            "      - candidate/execute:",
            "          molecule_role_test: true",
            "      - store_artifacts:",
            "          path: /tmp/role-handoff",
            "          destination: role-handoff",
        ]
        jobs.extend(lines)
    config = replace_once(config, b"\njobs:\n", b"\njobs:\n" + ("\n".join(jobs) + "\n").encode())
    config = replace_once(
        config,
        b"  build:\n    jobs:\n",
        b"""  handoff-5585:
    when:
      equal: ["5585", << pipeline.git.branch >>]
    jobs:
      - handoff-default
      - handoff-python
  build:
    unless:
      equal: ["5585", << pipeline.git.branch >>]
    jobs:
""",
    )
    if embedded_yaml(config) != packed:
        raise ValueError("rendered member differs from packed bytes")
    return config


def export(candidate, packed, base, output):
    output.mkdir(parents=True)
    archive = output / "test-pack.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        member = tarfile.TarInfo("./orb.yml")
        member.size = len(packed)
        tar.addfile(member, io.BytesIO(packed))
    with tarfile.open(archive, "r:gz") as tar:
        member_bytes = tar.extractfile("./orb.yml").read()
    config = role_config(base, member_bytes)
    observer = (HERE / "observe.py").read_bytes()
    record = {
        **candidate,
        "orb_source_tree": git("rev-parse", candidate["orb_commit"] + ":src").decode().strip(),
        "role_repository": ROLE,
        "role_base": BASE,
        "yaml_sha256": digest(member_bytes),
        "config_sha256": digest(config),
        "archive_sha256": digest(archive.read_bytes()),
        "observer_sha256": digest(observer),
    }
    record_bytes = (json.dumps(record, indent=2) + "\n").encode()
    (output / "producer.json").write_bytes(record_bytes)
    with ZipFile(output / "epel-5585.zip", "w", ZIP_DEFLATED) as bundle:
        bundle.writestr(".circleci/config.yml", config)
        bundle.writestr(".circleci/role-handoff-source.json", record_bytes)
        bundle.writestr(PROBE, observer)
    print(f"epel-5585.zip: {candidate['orb_commit']} / ./orb.yml {record['yaml_sha256']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "export"))
    args = parser.parse_args()
    candidate = producer()
    if args.action == "prepare":
        prepare(candidate, STAGE)
    else:
        with urlopen(
            f"https://raw.githubusercontent.com/{ROLE}/{BASE}/.circleci/config.yml", timeout=30
        ) as response:
            base = response.read()
        export(candidate, PACK.read_bytes(), base, OUTPUT)


if __name__ == "__main__":
    main()
