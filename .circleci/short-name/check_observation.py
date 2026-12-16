"""Exercise one saved v3 observation and fail if a corrupted record is accepted.

This is an offline regression check of the per-job driver, not the release decision.
"""

import argparse
from copy import deepcopy
import json
from pathlib import Path
from zipfile import ZipFile

from role_v3 import digest, events, one, read, validate


def exercise(work, source):
    ctx = read(work / "context.json")
    args = dict(
        ctx=ctx,
        before=read(work / "before.json"),
        trace=events(work),
        rc=int((work / "lint-exit").read_text()),
        after=read(work / "after.json"),
    )
    if ctx["source"] != json.loads(source) or ctx["source_sha256"] != digest(source):
        raise ValueError("different consumer bundle")
    if validate(**args) != read(work / "result.json"):
        raise ValueError("result differs from replay")
    rejected = {}

    def change(label, path, value):
        data = deepcopy(args)
        item = data
        for key in path[:-1]:
            item = item[key]
        if item[path[-1]] == value:
            raise AssertionError("ineffective control: " + label)
        item[path[-1]] = value
        try:
            validate(**data)
        except ValueError as exc:
            rejected[label] = str(exc)
        else:
            raise AssertionError("accepted " + label)

    def index(kind):
        return one([i for i, event in enumerate(args["trace"]) if event["event"] == kind], kind)

    def flip(s):
        return ("1" if s[0] == "0" else "0") + s[1:]

    change("real exit", ["rc"], 0 if ctx["case"] == "a" else 2)
    change("missing exit", ["rc"], None)
    change("tool versions", ["ctx", "versions"], {})
    for key in (
        "orb_commit",
        "archive_sha256",
        "observer_commit",
        "config_sha256",
        "pack_workflow",
    ):
        change(key, ["ctx", "source", key], flip(ctx["source"][key]))
    for phase in ("before", "after"):
        change(phase + " YAML", [phase, "yaml_sha256"], flip(ctx["source"]["yaml_sha256"]))
        change(
            phase + " scenario",
            [phase, "input", "scenario_sha256"],
            flip(ctx["input"]["scenario_sha256"]),
        )
    change("wrong checked files", ["trace", index("checked"), "files"], [])
    change(
        "no diagnostic event", ["trace"], [e for e in args["trace"] if e["event"] != "diagnostics"]
    )
    if ctx["case"] == "a":
        for key, bad in (
            ("file", "other.yml"),
            ("tag", "yaml[indentation]"),
            ("line", 7),
            ("message", "The role 'other' was not found in: /tmp"),
        ):
            change("wrong diagnostic " + key, ["trace", index("checked"), "matches", 0, key], bad)
        change("missing lookup", ["trace", index("missing-role"), "searches"], [])
    else:
        change("other resolution", ["trace", index("role"), "realpath"], "/other")
    if ctx["case"] == "preinstall":
        install = index("installed")
        change(
            "different Git origin", ["trace", install, "src"], "https://example.invalid/other.git"
        )
        change(
            "Orb SHA instead of consumer",
            ["trace", install, "revision"],
            ctx["source"]["orb_commit"],
        )
        change("wrong installation time", ["trace", install, "time_ns"], args["after"]["time_ns"])
        change("wrong installation actor", ["trace", install, "pid"], -1)
        change("different copy", ["before", "consumer", "copy", "files"], {})
        change(
            "no installation", ["trace"], [e for e in args["trace"] if e["event"] != "installed"]
        )
    return dict(job=ctx["job_name"], result="passed", replay_identical=True, rejected=rejected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("work", type=Path, help="one job's short-name artifact directory")
    options = parser.parse_args()
    with ZipFile(options.bundle) as z:
        raw = z.read(".circleci/short-name/source.json")
    print(json.dumps(exercise(options.work, raw), indent=2))
