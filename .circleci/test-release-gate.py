"""Offline failure controls for the v3 release gate. No tag or CI API access."""

from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

sys.dont_write_bytecode = True
import release_gate as gate
import release_graph as graph


TAG = "v" + gate.V3
REVIEW = gate.review_rules


class AdoptionTests(unittest.TestCase):
    def test_each_adoption_file(self):
        # Simulate a candidate commit and checkout with exactly one changed
        # file, so the checkout check cannot mask the adoption check.
        original = gate.SOURCE
        with TemporaryDirectory() as directory, patch.object(gate, "SOURCE", Path(directory)):
            root = Path(directory)
            for name in (*gate.CONTRACT, "src/@orb.yml", *REVIEW.EXAMPLES, "README.md", "CHANGELOG.md"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes((original / name).read_bytes())

            def revision(sha, name):
                return ((original if sha == gate.ADOPTED else root) / name).read_bytes()

            with patch.object(gate, "git_bytes", revision), patch.object(gate.subprocess, "run") as history:
                history.return_value.returncode = 0
                gate.documents("candidate")
                for name in gate.CONTRACT:
                    with self.subTest(name=name):
                        path = root / name
                        data = path.read_bytes()
                        path.write_bytes(data + b" ")
                        with self.assertRaisesRegex(ValueError, "#5620 adoption: " + name):
                            gate.documents("candidate")
                        path.write_bytes(data)
                history.return_value.returncode = 1
                with self.assertRaisesRegex(ValueError, "history"):
                    gate.documents("candidate")

    def test_review(self):
        refs = dict.fromkeys(REVIEW.EXAMPLES, "orbss/ansible-lint@" + gate.V3)
        for tag, rc011 in (("", "skipped"), (TAG, "passed")):
            self.assertTrue(REVIEW.accepted(tag, gate.V3, "passed", rc011, refs))
            self.assertFalse(REVIEW.accepted(tag, gate.V3, "skipped", rc011, refs))
            for other in {"passed", "skipped", "failure"} - {rc011}:
                self.assertFalse(REVIEW.accepted(tag, gate.V3, "passed", other, refs))
            for name in REVIEW.EXAMPLES:
                changed = {**refs, name: "orbss/ansible-lint@" + gate.PREVIOUS}
                self.assertFalse(REVIEW.accepted(tag, gate.V3, "passed", rc011, changed))
        self.assertFalse(REVIEW.accepted("v2.1.0", gate.V3, "passed", "passed", refs))

    def test_each_packed_example_and_metadata(self):
        data = yaml.safe_load((gate.SOURCE / "src/@orb.yml").read_bytes())
        data["examples"] = {Path(name).stem: yaml.safe_load((gate.SOURCE / name).read_bytes())
                            for name in REVIEW.EXAMPLES}
        gate.public_examples(yaml.safe_dump(data), TAG)
        for name in data["examples"]:
            with self.subTest(example=name):
                changed = deepcopy(data)
                changed["examples"][name]["usage"]["orbs"]["ansible-lint"] = "orbss/ansible-lint@2.1.0"
                with self.assertRaisesRegex(ValueError, "examples"):
                    gate.public_examples(yaml.safe_dump(changed), TAG)
        data["description"] += "changed"
        with self.assertRaisesRegex(ValueError, "metadata"):
            gate.public_examples(yaml.safe_dump(data), TAG)


class PackTests(unittest.TestCase):
    def test_changed_confirmation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            summary = root / gate.compiler.SUMMARY
            gate.save(summary, {"result": "passed"})
            report = {"result": "failed", "confirmation": {"summary_sha256": gate.digest(summary.read_bytes())}}
            gate.save(root / "confirmed-execute-config.json", report)
            with self.assertRaisesRegex(ValueError, "validation summary"):
                gate.confirmation(root, "commit", "pipeline", b"member")
            gate.save(summary, {"result": "failed"})
            with self.assertRaisesRegex(ValueError, "validation summary"):
                gate.confirmation(root, "commit", "pipeline", b"member")

    def test_independent_producers(self):
        # The comparator tests its own parsing. Here isolate job, pipeline,
        # report and archive binding before inspecting the difference list.
        pack = dict(orb_commit="candidate", pipeline_id="pipeline", src_tree="tree", yaml_sha256="yaml")
        for purpose in ("injection", "publication"):
            common = dict(result="passed", purpose=purpose, job_url=purpose, commit="candidate",
                          pipeline_id="pipeline", baseline_version=gate.PREVIOUS, target_release=gate.V3)
            counts = dict(cases=39, failed_cases=0, skipped_cases=0)
            report = dict(**counts, result="passed", file=f"baseline-self-test-{gate.V3}-{purpose}.json",
                          report_sha256="report")
            row = dict(**common, archive_sha256="archive", source_tree="tree",
                       candidate={"member": "./orb.yml", "sha256": "yaml"}, self_test=report,
                       comparison_status="run", category="adopted-differences")
            suite = dict(**common, **counts, planned_cases=list(range(39)),
                         results=[dict(id=n, result="passed", actual={}, expected={}) for n in range(39)])
            args = (purpose, purpose, pack, "archive")
            with patch.object(gate, "adopted_differences") as compare:
                gate.check_pack(*args, row, suite, "report")
                for field in ("purpose", "pipeline_id", "job_url", "archive_sha256", "category"):
                    with self.subTest(purpose=purpose, field=field), self.assertRaises(ValueError):
                        gate.check_pack(*args, {**row, field: "other"}, suite, "report")
                for field in ("purpose", "commit", "pipeline_id", "cases", "skipped_cases"):
                    with self.subTest(purpose=purpose, suite=field), self.assertRaises(ValueError):
                        gate.check_pack(*args, row, {**suite, field: "other"}, "report")
                with self.assertRaisesRegex(ValueError, "self-test"):
                    gate.check_pack(*args, row, suite, "foreign report")
                compare.assert_called_once_with(row)


class WorkflowTests(unittest.TestCase):
    @staticmethod
    def dependencies():
        # Resolve workflow aliases in the checked-in files. This only models
        # local dependencies. The live gate separately checks compiled jobs.
        configs = {}
        for scope, name in ((graph.SETUP, "config.yml"), (graph.TEST, "test-deploy.yml")):
            config = yaml.safe_load(Path(__file__).with_name(name).read_bytes())
            jobs = config["workflows"][scope]["jobs"]
            resolved = []
            for entry in jobs:
                kind, params = next(iter(entry.items()))
                resolved.append({params.get("name", kind): params})
            config["workflows"][scope]["jobs"] = resolved
            config["jobs"] = {n: {"steps": []} for row in resolved for n in row}
            configs[scope] = config
        return configs

    def test_tag_dependencies(self):
        configs = self.dependencies()
        self.assertEqual((len(graph.FIXTURES), len(graph.REGRESSIONS), len(graph.regression.INSTALL_JOBS)),
                         (16, 12, 4))
        lint = graph.SETUP + "/orb-lint"
        inventory = graph.inventory(configs)
        self.assertEqual(inventory.keys(), graph.ALL | {lint})
        self.assertEqual(inventory[lint]["requires"], [])
        self.assertFalse(any(lint in job["requires"] for job in inventory.values()))
        with patch.object(graph, "check_commands"):
            report = graph.exercise(configs, TAG)
        self.assertEqual(len(report["tests"]), 1 + 5 * (len(graph.ALL) - 1))
        nodes = report["jobs"]
        self.assertEqual({name for name, job in nodes.items() if job["active_on_tag"]}, graph.ALL)
        healthy = dict.fromkeys(graph.ALL - {graph.PUBLISH}, "success")
        for key in (graph.GATE, graph.PUBLISH):
            changed = {**nodes, key: {**nodes[key], "requires": []}}
            with self.assertRaises(ValueError):
                graph.evaluate(changed, TAG, healthy)

    def test_no_removed_environment(self):
        steps = [{"run": {"name": "Install Molecule scenario requirements", "command": "scenario"}},
                 {"run": {"command": "ansible-lint"}}]
        jobs = {name: {"steps": deepcopy(steps)} for name in graph.FIXTURES | graph.REGRESSIONS.keys()}
        job = jobs["python-pip-settings-test"]
        job["environment"] = [{"PIP_NO_INDEX": "1"}, {"PIP_TARGET": "/tmp/sample"}]
        graph.check_execute(jobs)
        for key in ("PARAM_MOLECULE_ROLE_TEST", "PARAM_MOLECULE_PLAYBOOK_TEST"):
            job["environment"].append({key: False})
            with self.assertRaisesRegex(ValueError, "obsolete execute environment"):
                graph.check_execute(jobs)
            job["environment"].pop()
            run = job["steps"][0]["run"]
            run["environment"] = {key: False}
            with self.assertRaisesRegex(ValueError, "obsolete execute environment"):
                graph.check_execute(jobs)
            del run["environment"]
        job["environment"] = ["not a map"]
        with self.assertRaisesRegex(ValueError, "malformed environment"):
            graph.check_execute(jobs)


if __name__ == "__main__":
    unittest.main()
