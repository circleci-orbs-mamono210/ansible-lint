"""Offline checks of the dormant workflow fragment. No request to CircleCI."""

from copy import deepcopy
import hashlib
import tarfile
import unittest

import yaml

import evidence
import standard
from observer import read


class MatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = standard.SOURCE / "tests/fixtures/v3-prototype"
        build = read(fixture / "build.json")
        archive = fixture / "orb_source.tar.gz"
        with tarfile.open(archive) as stream:
            cls.raw = stream.extractfile("./orb.yml").read()
        for name, data in [("archive", archive.read_bytes()), ("member", cls.raw)]:
            if (len(data) != build[name]["size_bytes"]
                    or hashlib.sha256(data).hexdigest() != build[name]["sha256"]):
                raise ValueError("wrong prototype " + name)
        cls.pack = yaml.safe_load(cls.raw)

    def setUp(self):
        fragment = evidence.plan()
        self.jobs = {}
        self.caller = {"orbs": {}, **fragment}
        self.plan = fragment["workflows"]["test-deploy"]["jobs"]
        command = fragment["commands"]["prepare-omitted"]["steps"][1]["run"]
        for entry in self.plan[:-1]:
            template, args = next(iter(entry.items()))
            route, case = template.removeprefix("omitted-"), args["case"]
            prepare = deepcopy(command)
            prepare["command"] = (prepare["command"].replace("<< parameters.case >>", case)
                                  .replace("<< parameters.route >>", route))
            job = fragment["jobs"][template]
            condition = next(s["when"] for s in job["steps"] if isinstance(s, dict) and "when" in s)
            self.assertEqual(condition["condition"], {"equal": ["preinstall", "<< parameters.case >>"]})
            steps = [{"run": prepare}]
            if case == "preinstall":
                steps.extend(deepcopy(condition["steps"]))
            steps.extend(deepcopy(self.pack["commands"]["execute"]["steps"]))
            image = self.pack["executors"][route]["parameters"]["image"]["default"]
            self.jobs[args["name"]] = {"docker": [{"image": image}], "steps": steps}

    def check(self):
        processed = deepcopy(self.caller)
        processed["orbs"]["ansible-lint"] = self.pack
        return evidence.check_config(yaml.safe_dump(self.caller), yaml.safe_dump(processed),
                                     yaml.safe_dump({"jobs": self.jobs}), self.raw, "3.0.0")

    def test_plan(self):
        expected = {f"omitted-{route}-{case}" for route in ("default", "python")
                    for case in ("external", "self", "scenario", "none", "mixed",
                                 "preinstall", "normal", "negative")}
        self.assertEqual(len(self.plan), 17)
        self.assertCountEqual(self.plan[-1]["omitted-results"]["requires"], expected)
        self.assertEqual(set(self.check()), expected)
        self.assertEqual(evidence.CASES, ("external", "self", "scenario", "none"))
        for entry in self.plan[:-1]:
            key, job = next(iter(entry.items()))
            self.assertEqual(job["requires"], ["omitted-pack"])
            self.assertIn(job["case"], self.caller["jobs"][key]["parameters"]["case"]["enum"])

    def test_consumer_step(self):
        for route in ("default", "python"):
            steps = self.jobs[f"omitted-{route}-preinstall"]["steps"]
            consumer = steps.pop(1)
            with self.assertRaisesRegex(ValueError, "consumer step"):
                self.check()
            steps.insert(0, consumer)
            with self.assertRaisesRegex(ValueError, "consumer step"):
                self.check()
            steps.insert(1, steps.pop(0))
            external = self.jobs[f"omitted-{route}-external"]["steps"]
            external.insert(1, consumer)
            with self.assertRaisesRegex(ValueError, "consumer step"):
                self.check()
            external.pop(1)

    def test_install_must_precede_prepare(self):
        steps = self.caller["jobs"]["omitted-python"]["steps"]
        steps.insert(2, steps.pop(1))
        with self.assertRaisesRegex(ValueError, "prepare after tools"):
            self.check()


if __name__ == "__main__":
    unittest.main()
