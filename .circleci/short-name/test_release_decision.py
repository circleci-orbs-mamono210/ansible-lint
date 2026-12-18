"""Offline tests for the v3 cross-repository decision. No public CI calls."""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_decision as decision
from ci_records import job_url, verify
from release_graph import GATE, PUBLISH, REQUIRED, SETUP, TEST
from test_consumer_v3 import consumer_run, prototype


class DecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.expected, cls.raw = prototype()

    def setUp(self):
        role = consumer_run(self.expected, self.raw)
        self.role = role
        self.args = SimpleNamespace(
            orb_commit="a" * 40, orb_pipeline=12, orb_workflow=None, pack_workflow=None,
            role_commit=role.pipeline["vcs"]["revision"], role_pipeline=role.pipeline["number"],
            role_workflow=None,
        )
        slug = "gh/" + decision.ORB
        orb = dict(project_slug=slug, number=12, id=str(UUID(int=2)), vcs={"revision": "a" * 40})
        self.pipelines = {f"project/{slug}/pipeline/12": orb}
        runs, jobs, job_map = [], {}, {}
        self.lists = {"pipeline/" + orb["id"] + "/workflow": runs}
        for scope, value in ((SETUP, 1), (TEST, 3)):
            wf = str(UUID(int=value))
            runs.append(dict(project_slug=slug, name=scope, id=wf, pipeline_number=12,
                             pipeline_id=orb["id"], status="success"))
            rows = self.lists["workflow/" + wf + "/job"] = []
            for name in sorted(REQUIRED[scope]):
                key = scope + "/" + name
                if key == PUBLISH:
                    continue
                number = 101 + len(jobs)
                job = dict(project_slug=slug, job_number=number, id=str(UUID(int=number)),
                           type="build", name=name, status="success")
                rows.append(job)
                jobs[key] = job
                if key != GATE:
                    job_map[key] = dict(number=number, url=job_url(job), status="success")
        self.receipt = dict(
            result="passed", tag_test_count=221, target_tag="v3.0.0", event_tag="", commit="a" * 40,
            pipeline_id=orb["id"], pipeline_number=12, workflow=runs[1]["id"],
            job_url=job_url(jobs[GATE]), jobs=job_map, workflows={w["name"]: w["id"] for w in runs},
            yaml_sha256=decision.digest(self.raw),
        )

    def decide(self):
        # Exercise workflow selection, gate ownership and the real consumer replay.
        # Orb artifact contents are covered separately by the pack and gate tests.
        def api(path):
            return self.pipelines[path] if path in self.pipelines else self.role.api(path)

        def items(path):
            return self.lists[path] if path in self.lists else self.role.items(path)

        with (
            patch.object(verify, "api", api),
            patch.object(verify, "items", items),
            patch.object(verify, "download", self.role.download),
            patch.object(decision, "Artifacts") as store,
            patch.object(decision, "verify_evidence", return_value=(self.expected, self.raw)),
        ):
            store.return_value.json.return_value = self.receipt
            return decision.decide(self.args)

    def withheld(self):
        result = self.decide()
        self.assertEqual(result["decision"], "withheld")
        self.assertTrue(result["reason"])
        self.assertNotIn("role_evidence", result)

    def test_both_required_and_molecule_is_independent(self):
        key = f"pipeline/{self.role.pipeline['id']}/workflow"
        for status in (None, "failed", "success"):
            if status:
                self.role.listings[key] = [self.role.workflow, {"name": "molecule", "status": status}]
            result = self.decide()
            self.assertEqual(result["decision"], decision.ELIGIBLE)
            groups = result["role_evidence"]["groups"]
            self.assertEqual(len(groups["control"]), 4)
            self.assertEqual(len(groups["independent"]), 2)
            self.assertTrue(set(groups["control"]).isdisjoint(groups["independent"]))
        self.role.listings[key] = []
        self.withheld()  # Orb alone
        self.role.listings[key] = [self.role.workflow]
        self.receipt["result"] = "failed"
        self.withheld()  # epel alone

    def test_branch_lint_is_not_a_tag_prerequisite(self):
        setup = self.lists["workflow/" + self.receipt["workflows"][SETUP] + "/job"]
        tests = self.lists["workflow/" + self.receipt["workflows"][TEST] + "/job"]
        lint = dict(setup[0], name="orb-lint", job_number=901, id=str(UUID(int=901)))
        setup.append(lint)
        self.assertEqual(self.decide()["decision"], decision.ELIGIBLE)
        for change in ({"name": "unexpected"}, {"status": "failed"}, {"status": "skipped"},
                       {"id": tests[0]["id"]}, {"job_number": tests[0]["job_number"]}):
            with self.subTest(change=change), patch.dict(lint, change):
                self.withheld()
        setup.append(dict(lint, job_number=902, id=str(UUID(int=902))))
        self.withheld()
        setup.pop()
        tests.append(setup.pop())
        self.withheld()

    def test_each_required_job(self):
        for path, jobs in {**self.lists, **self.role.listings}.items():
            if not path.endswith("/job"):
                continue
            store = self.lists if path in self.lists else self.role.listings
            for i, job in enumerate(jobs):
                for problem in ("missing", "duplicate", "failed", "skipped"):
                    changed = deepcopy(jobs)
                    if problem == "missing":
                        del changed[i]
                    elif problem == "duplicate":
                        changed.append(job)
                    else:
                        changed[i]["status"] = problem
                    with self.subTest(name=job["name"], problem=problem), patch.dict(store, {path: changed}):
                        self.withheld()

    def test_no_substitute_for_a_control(self):
        jobs = self.role.jobs
        with patch.dict(jobs[1], jobs[2]):
            self.withheld()
        self.role.workflow["name"] = "short-name-5587"
        self.role.jobs[:] = self.role.jobs[:4]
        self.withheld()

    def test_job_and_receipt_ownership(self):
        for key in ("id", "job_number"):
            with patch.dict(self.role.jobs[0], {key: self.role.jobs[1][key]}):
                self.withheld()
        for key in ("pipeline_id", "project_slug", "pipeline_number"):
            with patch.dict(self.role.workflow, {key: "other"}):
                self.withheld()
        for key in ("workflow", "pipeline_id", "commit", "job_url", "target_tag", "yaml_sha256", "tag_test_count"):
            with self.subTest(key=key), patch.dict(self.receipt, {key: "other"}):
                self.withheld()
        with patch.dict(self.receipt["jobs"][SETUP + "/orb-tools/pack"], {"number": 9999}):
            self.withheld()

    def test_failed_or_swapped_orb_results(self):
        gate = decision.gate
        jobs, wf = self.receipt["jobs"], self.receipt["workflow"]
        common = dict(target_release="3.0.0", workflow=wf, pipeline_number=12, pack_job_url="pack")
        specs = gate.standard.inputs()
        pack = dict(**common, yaml_sha256="yaml", jobs={})
        omitted = dict(**common, yaml_sha256="yaml", runs=[])
        for name in sorted(gate.FIXTURES):
            _, route, case = name.split("-")
            job = jobs[TEST + "/" + name]
            pack["jobs"][name] = {"image": route}
            negative = case == "negative"
            findings = [dict(file="/work/playbook.yml", line=6, rule="name[missing]")] if negative else []
            omitted["runs"].append(dict(
                route=route, case=case, input=specs[case], image=route, root="/work",
                job=job["number"], job_url=job["url"], orb_install_count=int(case in ("mixed", "scenario")),
                lint_exit=2 if negative else 0, diagnostics=findings, diagnostic_count=len(findings),
            ))
        runtime = dict(
            **common, orb_yaml_sha256="yaml", job_url=jobs[TEST + "/runtime-regression"]["url"],
            scenario_input=specs["scenario"], scenario_controls_job=jobs[TEST + "/omitted-results"]["url"],
            execute_jobs={}, install_jobs={}, negative_attempts=[],
        )
        for name, case in gate.REGRESSIONS.items():
            job = jobs[TEST + "/" + name]
            lint = dict(argv=[], exit_code=0, violations=[])
            if case == "negative":
                lint.update(exit_code=2, violations=[dict(file="playbook.yml", rule="name[missing]", line=6, count=1)])
                runtime["negative_attempts"].append(dict(
                    workflow=wf, job=name, status="success", job_url=job["url"],
                ))
            runtime["execute_jobs"][name] = dict(case=case, job=job["number"], job_url=job["url"], lint=lint)
        for name in gate.regression.INSTALL_JOBS:
            runtime["install_jobs"][name] = dict(status="success", job_url=jobs[TEST + "/" + name]["url"])

        gate.check_runs(omitted, runtime, pack, jobs, wf)
        row = omitted["runs"][0]
        normal = runtime["execute_jobs"]["normal-test"]
        for target, field, value in (
            (row, "lint_exit", 2), (row, "job_url", "other"), (row["input"], "tree", "0" * 40),
            (normal, "job", 9999), (normal["lint"], "exit_code", 999),
            (runtime["install_jobs"]["default-install-test"], "status", "skipped"),
            (runtime, "negative_attempts", []),
        ):
            with self.subTest(field=field), patch.dict(target, {field: value}):
                with self.assertRaises(ValueError):
                    gate.check_runs(omitted, runtime, pack, jobs, wf)

    def test_missing_identity_or_caller(self):
        for key in ("orb_commit", "role_commit", "role_workflow", "pack_workflow", "orb_workflow"):
            with self.subTest(key=key), patch.object(self.args, key, "d" * 40):
                self.withheld()
        for key in ("source", "compiled"):
            with patch.dict(self.role.config, {key: ""}):
                self.withheld()


if __name__ == "__main__":
    unittest.main()
