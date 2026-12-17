"""Offline replay through the API boundary. All six epel jobs are synthetic."""

from hashlib import sha1
import json
import tarfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

import yaml

from ci_records import verify
from inputs import expected_input
from observation_fixture import observation
from role_v3 import BEGIN, REPO, digest
from test_bundle_v3 import BASE, CONFIG, ROOT, SOURCE, bundle
import verify_short


def consumer_run(expected, raw):
    """Serve in-memory GitHub and CircleCI replies for an arbitrary candidate ZIP."""
    revision, slug = "b" * 40, "gh/" + REPO
    pipeline = dict(
        project_slug=slug, id=str(UUID(int=345)), number=345, errors=[],
        vcs=dict(branch="5587", revision=revision),
    )
    workflow = dict(
        project_slug=slug, id=str(UUID(int=346)), name="short-name-v3", status="success",
        pipeline_id=pipeline["id"], pipeline_number=pipeline["number"],
    )
    blobs = {k: v["blob"] for k, v in expected_input("a")["files"].items()}
    for path, data in expected.items():
        blobs[path] = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    tree = {
        "truncated": False,
        "tree": [
            dict(type="blob", path=path, mode="100644", sha=value) for path, value in blobs.items()
        ],
    }
    tree_url = f"https://api.github.com/repos/{REPO}/git/trees/{revision}?recursive=1"
    files = {tree_url: json.dumps(tree).encode()}
    jobs = []
    listings = {
        f"pipeline/{pipeline['id']}/workflow": [workflow],
        f"workflow/{workflow['id']}/job": jobs,
    }
    caller = yaml.safe_load(expected[CONFIG])
    commands = yaml.safe_load(raw)["commands"]
    for step in commands["install"]["steps"]:
        step["run"]["command"] = step["run"]["command"].replace(r"\<<", "<<")
    images = json.loads(expected[SOURCE])["images"]
    compiled = {
        "workflows": {"version": 2, workflow["name"]: {"jobs": list(caller["jobs"])}},
        "jobs": {},
    }
    for number, (name, spec) in enumerate(caller["jobs"].items(), 4401):
        _, route, case = name.split("-")
        job = dict(
            project_slug=slug, id=str(UUID(int=number)), job_number=number,
            type="build", name=name, status="success",
        )
        jobs.append(job)
        steps = []
        for step in spec["steps"]:
            if isinstance(step, str) and step.startswith("candidate/"):
                steps.extend(commands[step.split("/")[1]]["steps"])
            else:
                steps.append(step)
        compiled["jobs"][name] = dict(
            docker=[{"image": images[route]}], resource_class="small", steps=steps,
            environment=[{"SHORT_PIPELINE_ID": pipeline["id"]}],
        )
        artifacts = observation(expected[SOURCE], pipeline, workflow, job, route, case, tree)
        rows = []
        for filename, data in artifacts.items():
            path = "short-name/" + filename
            url = f"https://output.circle-artifacts.com/output/job/{job['id']}/artifacts/0/{path}"
            files[url] = data
            rows.append(dict(path=path, url=url, node_index=0))
        listings[f"project/{slug}/{number}/artifacts"] = rows
    config = dict(source=expected[CONFIG].decode(), compiled=json.dumps(compiled))
    api = {
        f"project/{slug}/pipeline/{pipeline['number']}": pipeline,
        f"pipeline/{pipeline['id']}/config": config,
    }
    return SimpleNamespace(
        pipeline=pipeline, workflow=workflow, jobs=jobs,
        config=config, listings=listings, files=files,
        api=api.__getitem__, items=listings.__getitem__, download=files.__getitem__,
    )


def prototype():
    archive = ROOT / "tests/fixtures/v3-prototype/orb_source.tar.gz"
    with tarfile.open(archive) as tar:
        raw = tar.extractfile("./orb.yml").read()
    record = dict(
        target_release="3.0.0", orb_commit="a" * 40, src_tree="c" * 40,
        yaml_sha256=digest(raw), archive_sha256=digest(archive.read_bytes()),
        pack_workflow=str(UUID(int=1)), pack_job=23,
        pack_job_url=f"https://circleci.com/gh/{bundle.ORB}/23",
        pipeline_id=str(UUID(int=2)), pipeline_number=12,
    )
    with patch.object(bundle, "BASE_CONFIG_SHA256", digest(BASE)):
        expected = bundle.files(record, raw, BASE)
    return expected, raw


class ConsumerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.expected, cls.raw = prototype()
        cls.run_data = consumer_run(cls.expected, cls.raw)

    def replay(self):
        data = self.run_data
        with (
            patch.object(verify, "api", data.api),
            patch.object(verify, "items", data.items),
            patch.object(verify, "download", data.download),
        ):
            return verify_short.verify_consumer(
                data.pipeline, data.workflow, data.jobs, self.expected, self.raw
            )

    def test_six_observations(self):
        rows = self.replay()
        self.assertEqual(len(rows), 6)
        for row in rows:
            case = row["case"]
            self.assertEqual(row["lint_exit"], 2 if case == "a" else 0)
            self.assertEqual(row["group"], "independent" if case == "preinstall" else "control")
            self.assertEqual(row["input"], expected_input(case))

    def test_raw_mutations(self):
        data = self.run_data
        revision = b"b" * 40
        for suffix, name, old, bad in (
            ("default-a", "events.jsonl", b"syntax-check[specific]", b"name[missing]"),
            ("python-b", "events.jsonl", b'"realpath": "/home', b'"realpath": "/other'),
            ("default-preinstall", "events.jsonl", revision, b"a" * 40),
            ("python-preinstall", "consumer.json", revision, b"f" * 40),
            ("default-a", "context.json", revision, b"d" * 40),
            ("default-b", "before.json", b'"cfg_origin": "none"', b'"cfg_origin": "user"'),
            ("default-b", "context.json", b"/usr/local/bin/python3", b"/other/bin/python3"),
            ("python-a", "lint-exit", b"2", b"0"),
            ("default-b", "context.json", b'"scenario_sha256": "', b'"scenario_sha256": "x'),
            ("python-preinstall", "after.json", b'"yaml_sha256": "', b'"yaml_sha256": "x'),
            ("python-b", "result.json", b'"lint_exit": 0', b'"lint_exit": 2'),
        ):
            with self.subTest(job=suffix, record=name):
                job = next(j for j in data.jobs if j["name"] == "short-" + suffix)
                url = next(k for k in data.files if job["id"] in k and k.endswith("/" + name))
                self.assertIn(old, data.files[url])
                with patch.dict(data.files, {url: data.files[url].replace(old, bad, 1)}):
                    with self.assertRaisesRegex(ValueError, suffix.split("-")[0]):
                        self.replay()

    def test_artifact_ownership(self):
        data = self.run_data
        job = data.jobs[0]
        path = f"project/{job['project_slug']}/{job['job_number']}/artifacts"
        rows = data.listings[path]
        other = rows[0]["url"].replace(job["id"], data.jobs[1]["id"])
        for changed in (rows[1:], rows + [rows[0]], [{**rows[0], "url": other}, *rows[1:]]):
            with patch.dict(data.listings, {path: changed}):
                with self.assertRaisesRegex(ValueError, job["name"]):
                    self.replay()

    def test_foreign_git_tree(self):
        files = self.run_data.files
        url = next(u for u in files if u.startswith("https://api.github.com/"))
        tree = json.loads(files[url])
        tree["tree"][0]["sha"] = "e" * 40
        with patch.dict(files, {url: json.dumps(tree).encode()}):
            with self.assertRaisesRegex(ValueError, "epel commit"):
                self.replay()

    def test_caller_and_compilation(self):
        cfg = self.run_data.config
        for key, old, bad in (
            ("source", BEGIN.decode(), BEGIN.decode() + "    # same YAML, different bytes\n"),
            ("compiled", '"command": "ansible-lint"', '"command": "ansible-lint --offline"'),
            ("compiled", "prepare default a", "prepare default b"),
        ):
            with self.subTest(change=bad):
                self.assertIn(old, cfg[key])
                with patch.dict(cfg, {key: cfg[key].replace(old, bad, 1)}):
                    with self.assertRaises((ValueError, verify.Finding)):
                        self.replay()


if __name__ == "__main__":
    unittest.main()
