"""Exercise the public-evidence decision without credentials or a live pipeline."""

import hashlib
import io
import json
import tarfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import verify
from observe import BEGIN, END, REPOSITORY_URL, ROLE_TREE, VARS

ORB_SHA, ROLE_SHA = "1" * 40, "2" * 40
ORB_ID, ROLE_ID = "producer-id", "consumer-id"
RAW = b"version: 2.1\n\n"
CONFIG = b"orbs:\n  candidate:\n" + BEGIN + b"    version: 2.1\n\n" + END


def digest(value):
    return hashlib.sha256(value).hexdigest()


def fixture_pipeline(number, id_, project, revision):
    return {
        "number": number,
        "id": id_,
        "project_slug": "gh/" + project,
        "vcs": {"branch": "5585", "revision": revision},
    }


class EvidenceDecision(unittest.TestCase):
    def setUp(self):
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode="w:gz") as tar:
            member = tarfile.TarInfo("./orb.yml")
            member.size = len(RAW)
            tar.addfile(member, io.BytesIO(RAW))
        self.archive = blob.getvalue()
        self.observer = b"local fixture"
        self.manifest = dict(
            orb_commit=ORB_SHA,
            orb_pipeline=ORB_ID,
            orb_job=30,
            yaml_sha256=digest(RAW),
            config_sha256=digest(CONFIG),
            archive_sha256=digest(self.archive),
            observer_sha256=digest(self.observer),
        )
        self.producer = fixture_pipeline(1, ORB_ID, verify.ORB, ORB_SHA)
        self.consumer = fixture_pipeline(2, ROLE_ID, verify.ROLE, ROLE_SHA)
        self.jobs = [
            {"name": "handoff-default", "job_number": 31, "status": "success"},
            {"name": "handoff-python", "job_number": 32, "status": "success"},
        ]
        checks = (
            "role_repository_and_short_name",
            "role_revision",
            "root",
            "four_variables_unset",
            "standard_role_search",
            "online_dependencies",
            "candidate_identity",
            "observer",
            "embedded_yaml",
            "committed_config",
        )
        self.observations = {
            j["job_number"]: {
                **self.manifest,
                "role_commit": ROLE_SHA,
                "ci_role_commit": ROLE_SHA,
                "role_pipeline": ROLE_ID,
                "role_workflow": "rw",
                "role_job": j["job_number"],
                "route": j["name"],
                "result": "passed",
                "checks": dict.fromkeys(checks, True),
                "repository_url": REPOSITORY_URL,
                "checkout_remote": REPOSITORY_URL,
                "role_name": "epel",
                "scenario_uses_short_name": True,
                "role_input_sha256": ROLE_TREE,
                "environment": dict.fromkeys(VARS, "unset"),
                "dependency_git_reachable": True,
                "lint_offline": False,
                "lint_nodeps": False,
                "custom_role_search": False,
                "git_root": "/checkout",
                "cwd": "/checkout",
                "lint_project_root": "/checkout",
                "ansible_cfg": None,
                "ansible_cfg_origin": "none",
                "roles_paths": ["/roles"],
                "roles_paths_origin": "default",
            }
            for j in self.jobs
        }
        self.config = CONFIG
        self.report = {"routes": {}}

    def read_api(self, path):
        return {
            f"project/gh/{verify.ORB}/pipeline/1": self.producer,
            f"project/gh/{verify.ROLE}/pipeline/2": self.consumer,
            "pipeline/producer-id/workflow": {"items": [{"id": "ow", "name": "lint-pack"}]},
            "pipeline/consumer-id/workflow": {"items": [{"id": "rw", "name": "handoff-5585"}]},
            "workflow/ow/job": {
                "items": [{"name": "pack-role-handoff", "job_number": 30, "status": "success"}]
            },
            "workflow/rw/job": {"items": self.jobs},
            "pipeline/consumer-id/config": {"source": self.config.decode()},
        }[path]

    def read_artifact(self, project, job, filename):
        if project == verify.ORB and job == 30:
            return {
                "producer.json": json.dumps(self.manifest).encode(),
                "test-pack.tar.gz": self.archive,
            }[filename]
        if job not in self.observations:
            raise verify.Finding("missing", "observation unavailable")
        return json.dumps(self.observations[job]).encode()

    def decide(self):
        args = SimpleNamespace(
            orb_pipeline=1,
            role_pipeline=2,
            orb_commit=ORB_SHA,
            role_commit=ROLE_SHA,
            orb_workflow=None,
            role_workflow=None,
        )

        def raw_source(url):
            return self.observer if url.endswith(".py") else json.dumps(self.manifest).encode()

        with patch.object(verify, "api", self.read_api), patch.object(
            verify, "artifact", self.read_artifact
        ), patch.object(verify, "download", raw_source):
            try:
                verify.run(args, self.report)
            except verify.Finding as error:
                return error.status
        return "passed"

    def test_both_paths(self):
        self.assertEqual(self.decide(), "passed")
        self.assertEqual(len(self.report["routes"]), 2)

    def test_missing_job(self):
        self.jobs.pop()
        self.assertEqual(self.decide(), "missing")

    def test_missing_record(self):
        del self.observations[32]
        self.assertEqual(self.decide(), "missing")

    def test_lint_failed_after_successful_probe(self):
        self.jobs[1]["status"] = "failed"
        self.assertEqual(self.decide(), "failed")

    def test_failed_before_probe(self):
        self.jobs[1]["status"] = "failed"
        del self.observations[32]
        self.assertEqual(self.decide(), "failed")

    def test_old_candidate_with_same_sha256(self):
        self.observations[32]["orb_pipeline"] = "different-pipeline"
        self.assertEqual(self.decide(), "wrong-candidate")

    def test_different_yaml_in_one_job(self):
        self.observations[31]["yaml_sha256"] = "0" * 64
        self.assertEqual(self.decide(), "wrong-candidate")

    def test_different_role_revision(self):
        self.consumer["vcs"]["revision"] = "3" * 40
        self.assertEqual(self.decide(), "wrong-candidate")

    def test_changed_actual_circleci_source(self):
        self.config = self.config.replace(b"2.1\n\n", b"2.1\n")
        self.assertEqual(self.decide(), "wrong-candidate")

    def test_empty_variable_is_set(self):
        self.observations[31]["environment"]["ANSIBLE_HOME"] = "empty"
        self.assertEqual(self.decide(), "failed")

    def test_job_cannot_satisfy_both_routes(self):
        self.observations[32]["role_job"] = 31
        self.assertEqual(self.decide(), "wrong-candidate")


if __name__ == "__main__":
    unittest.main()
