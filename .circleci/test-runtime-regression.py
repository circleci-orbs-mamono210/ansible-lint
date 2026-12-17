"""Offline checks for v3 regression reports and the two role installation stages."""

import importlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import runtime_roles

sys.dont_write_bytecode = True
runtime = importlib.import_module("runtime-regression")
SHA = "a" * 40
JOB = {"job_number": 41}
SCENARIO = ["install", "-r", "molecule/default/requirements.yml"]
PLAYBOOK = ["install", "-r", "roles/requirements.yml"]
PIN = "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
ROLE = {"name": "fixture_molecule_epel", "version": PIN}
EXTERNAL = {"name": "fixture_playbook_epel", "version": PIN}
BEFORE = {ROLE["name"]: PIN}
AFTER = {**BEFORE, EXTERNAL["name"]: PIN}
STAGES = {"before": BEFORE, "after": AFTER}


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.v3 = runtime.expectations()

    def test_separate_regression_inventory(self):
        current = runtime.execute_jobs("3.0.0")
        self.assertEqual(current, {**runtime.DEFAULT, **runtime.PYTHON})
        self.assertEqual(set(current), {
            "normal-test", "negative-test", "resource-class-test", "custom-image-test",
            "python-install-test", "python-negative-test", "python-molecule-test", "python-resource-class-test",
            "python-direct-docker-test", "python-install-first-test", "python-reinstall-test", "python-pip-settings-test",
        })
        self.assertEqual(set(runtime.INSTALL_JOBS), {
            "python-executor-test", "python-failure-test", "python-explicit-image-test", "default-install-test",
        })
        self.assertEqual(set(current.values()), set(self.v3))
        with self.assertRaises(ValueError):
            runtime.execute_jobs("2.1.0")

    def test_wrong_scenario_release(self):
        runtime.require_release({"target_release": "3.0.0"}, "3.0.0")
        for data in ({}, {"target_release": "2.1.0"}):
            with self.assertRaisesRegex(ValueError, "wrong scenario evidence release"):
                runtime.require_release(data, "3.0.0")

    def check_report(self, name, calls, roles, code=0, violations=None, checks_ok=True, stages=None):
        case = runtime.execute_jobs("3.0.0")[name]
        report = {"case": case, "commit": SHA, "result": "passed", "job_url": runtime.job_url(JOB)}
        stages = stages if stages is not None else {}
        if name.startswith("python-"):
            commands = [{"name": cli, "arguments": ["--version"], "exit_code": 0}
                        for cli in ("ansible-lint", "ansible", "ansible-community")]
            commands.extend({"name": "ansible-galaxy", "arguments": args, "exit_code": 0} for args in calls)
            commands.append({"name": "ansible-lint", "arguments": [], "exit_code": code})
            observed = [
                {"id": "T12", "observed": {"calls": commands}},
                {"id": "T13", "observed": {"violations": violations or []}},
                {"id": "T17", "observed": {
                    "roles": [{"name": r["name"], "installed": r["version"]} for r in roles],
                    "role_snapshots": stages,
                }},
            ]
            checks = {"T12": True, "T13": True, "T14": checks_ok, "T17": True, "T18": True}
            report.update(job=name, checks=checks, phases={"after-execute": {"checks": observed}})
        else:
            report.update(pre_lint_galaxy=calls, installed_roles=roles, role_snapshots=stages,
                          lint={"argv": [], "exit_code": code, "violations": violations or []})
        return runtime.runtime_result(name, case, report, JOB, SHA, self.v3)

    def test_resource_class_and_custom_image(self):
        for name in ("resource-class-test", "python-resource-class-test", "custom-image-test"):
            with self.subTest(job=name):
                result = self.check_report(name, [SCENARIO], [ROLE], stages=STAGES)
                self.assertEqual(result["lint_installed_roles"], [EXTERNAL])
                for calls, roles in (([PLAYBOOK, SCENARIO], [EXTERNAL, ROLE]), ([], []),
                                     ([SCENARIO], [EXTERNAL]), ([SCENARIO], [dict(ROLE, version=SHA)])):
                    with self.assertRaisesRegex(ValueError, "Galaxy"):
                        self.check_report(name, calls, roles, stages=STAGES)
                for bad in ({}, dict(STAGES, before=AFTER), dict(STAGES, after=BEFORE),
                            dict(STAGES, after={**BEFORE, EXTERNAL["name"]: SHA})):
                    with self.assertRaisesRegex(ValueError, "lint entry or exit"):
                        self.check_report(name, [SCENARIO], [ROLE], stages=bad)

    def test_local_playbook_installation_stages(self):
        with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
            home = Path(temporary).resolve()
            root = home / "project"
            os.environ["HOME"] = str(home)
            scenario = home / ".ansible/roles" / ROLE["name"]
            external = root / ".ansible/roles" / EXTERNAL["name"]
            with patch("pathlib.Path.cwd", return_value=root):
                self.assertEqual(runtime_roles.snapshot("clean"), {})
                with self.assertRaisesRegex(ValueError, "inventory"):
                    runtime_roles.snapshot("before")
                for path, phase, expected in ((scenario, "before", BEFORE), (external, "after", AFTER)):
                    info = path / "meta/.galaxy_install_info"
                    info.parent.mkdir(parents=True)
                    info.write_text("version: " + SHA)
                    with self.assertRaisesRegex(ValueError, "revision"):
                        runtime_roles.snapshot(phase)
                    info.write_text("version: " + PIN)
                    self.assertEqual(runtime_roles.snapshot(phase), expected)
                with self.assertRaisesRegex(ValueError, "inventory"):
                    runtime_roles.snapshot("before")
                os.environ["ANSIBLE_ROLES_PATH"] = ""
                with self.assertRaisesRegex(ValueError, "default role"):
                    runtime_roles.snapshot("after")

    def test_unchanged_python_checks_and_scenario(self):
        role = dict(ROLE, name="mamono210.epel")
        self.check_report("python-molecule-test", [SCENARIO], [role])
        with self.assertRaisesRegex(ValueError, "Python checks"):
            self.check_report("python-install-test", [], [], checks_ok=False)

    def test_normal_and_violation_still_require_the_real_lint_result(self):
        violation = [{"rule": "name[missing]", "file": "playbook.yml", "line": 6, "count": 1}]
        for name in ("normal-test", "python-install-test"):
            self.check_report(name, [], [])
            with self.assertRaisesRegex(ValueError, "final lint"):
                self.check_report(name, [], [], 2, violation)
        for name in ("negative-test", "python-negative-test"):
            self.check_report(name, [], [], 2, violation)
            for code, findings in ((0, violation), (2, []), (2, violation * 2)):
                with self.assertRaisesRegex(ValueError, "final lint"):
                    self.check_report(name, [], [], code, findings)


if __name__ == "__main__":
    unittest.main()
