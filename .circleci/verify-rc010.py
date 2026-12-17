"""Read the actual review JUnit and check both versioned public examples."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


EXAMPLES = ("src/examples/example.yml", "src/examples/lint-with-install.yml")
BASELINE = "tests/baseline/orbss-ansible-lint-2.1.0.json"
RULE = ("https://github.com/CircleCI-Public/orb-tools-orb/blob/"
        "78fe512bb2b1355667ef0f53bb8e7518f519332c/src/scripts/review.bats")


def junit(directory, code):
    matches = [(report, case) for report in sorted(directory.glob("*.xml"))
               for case in ET.parse(report).iter("testcase")
               if case.get("name", "").startswith(code + ":")]
    if len(matches) != 1:
        raise ValueError(f"expected one {code} JUnit case, found {len(matches)}")
    report, case = matches[0]
    result = next((tag for tag in ("failure", "error", "skipped") if case.find(tag) is not None), "passed")
    return {"junit": report.name, "test": case.get("name"), "result": result}


def save(path, record):
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def accepted(tag, target, rc010, rc011, refs):
    release = bool(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag))
    return (
        (not release or tag == "v" + target)
        and rc010 == "passed"
        and rc011 == ("passed" if release else "skipped")
        and refs == dict.fromkeys(EXAMPLES, "orbss/ansible-lint@" + target)
    )


def main(directory):
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if commit != os.environ["CIRCLE_SHA1"]:
        raise ValueError("review checkout differs from the candidate")
    common = {"commit": commit, "pipeline_id": os.environ["REVIEW_PIPELINE_ID"],
              "job_url": os.environ["CIRCLE_BUILD_URL"]}
    rc010 = junit(directory, "RC010")
    save(directory / "rc010.json", {**common, **rc010, "rule_source": RULE + "#L198-L229"})
    tag = os.environ.get("CIRCLE_TAG") or ""
    version = json.loads(Path(BASELINE).read_bytes())["target_release"]
    refs = {name: subprocess.check_output(
        ["yq", "-r", '.usage.orbs."ansible-lint"', name], text=True).strip() for name in EXAMPLES}
    rc011 = junit(directory, "RC011")
    ok = accepted(tag, version, rc010["result"], rc011["result"], refs)
    record = {**common, "event_tag": tag, "rc010": rc010["result"], "rc011": rc011["result"],
              "rc011_junit": rc011, "rule_source": RULE + "#L231-L272",
              "example_refs": refs, "version": version, "result": "passed" if ok else "failed"}
    save(directory / "release-review.json", record)
    print(json.dumps(record))
    if not ok:
        raise ValueError("release review or exact public example reference failed")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
