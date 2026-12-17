"""Offline ZIP checks using the saved v3 prototype and synthetic CI identities."""

import hashlib
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import yaml

import bundle

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ".circleci/config.yml"
PREFIX = ".circleci/short-name/"
SOURCE = PREFIX + "source.json"
SCRIPTS = ("role.py", "inputs.py", "observer.py", "probe.py")
ROUTES = ("default", "python")
CASES = ("a", "b", "preinstall")
BASE = (
    b"---\nversion: 2.1\n\norbs:\n  ansible-lint: orbss/ansible-lint@0.0.3\n"
    b"\njobs:\n  old: {}\nworkflows:\n  build: {}\n"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class BundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = ROOT / "tests/fixtures/v3-prototype"
        build = json.loads((fixture / "build.json").read_bytes())
        archive = fixture / "orb_source.tar.gz"
        with tarfile.open(archive) as pack:
            cls.raw = pack.extractfile("./orb.yml").read()
        for key, data in (("archive", archive.read_bytes()), ("member", cls.raw)):
            if (len(data), sha(data)) != (build[key]["size_bytes"], build[key]["sha256"]):
                raise ValueError("changed prototype " + key)
        cls.record = dict(
            target_release="3.0.0",
            orb_commit="a" * 40,
            src_tree="b" * 40,
            yaml_sha256=sha(cls.raw),
            archive_sha256=build["archive"]["sha256"],
            pack_workflow="00000000-0000-4000-8000-000000000001",
            pack_job=23,
            pack_job_url="https://circleci.com/gh/circleci-orbs-mamono210/ansible-lint/23",
            pipeline_id="00000000-0000-4000-8000-000000000002",
            pipeline_number=12,
        )
        # Exercise the real rendering path without fetching epel or shipping its old jobs.
        pin = patch.object(bundle, "BASE_CONFIG_SHA256", sha(BASE))
        pin.start()
        cls.addClassCleanup(pin.stop)
        cls.members = bundle.files(dict(cls.record), cls.raw, BASE)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "candidate.zip"

    def check(self, **overrides):
        return bundle.check_v3_zip(self.path, dict(self.record, **overrides), self.raw, BASE)

    def test_exact_contents_and_provenance(self):
        bundle.write_zip(self.path, self.members)
        source = self.check()
        with ZipFile(self.path) as z:
            self.assertCountEqual(z.namelist(), [CONFIG, SOURCE, *(PREFIX + s for s in SCRIPTS)])
            self.assertEqual(json.loads(z.read(SOURCE)), source)
            config = z.read(CONFIG)
            self.assertEqual(source["config_sha256"], sha(config))
            self.assertEqual(source["scripts"], {s: sha(z.read(PREFIX + s)) for s in SCRIPTS})
            for name in ("observer.py", "probe.py"):
                original = ROOT / ".circleci/omitted-roles" / name
                self.assertEqual(z.read(PREFIX + name), original.read_bytes())
        self.assertEqual(source["orb_repository"], "circleci-orbs-mamono210/ansible-lint")
        executors = yaml.safe_load(self.raw)["executors"]
        self.assertEqual(
            source["images"], {r: executors[r]["parameters"]["image"]["default"] for r in ROUTES}
        )
        for key, expected in self.record.items():
            self.assertEqual(source[key], expected, key)
        self.assertEqual(source["config_base"], "747af654d2a2e05c1cfabce9c0b79b2a1eae3650")
        self.assertEqual(source["config_base_sha256"], sha(BASE))
        self.assertEqual(source["epel_base"], "f8a2fbeb5843df6532f6d9eed2c45b2c94854c3d")
        self.assertEqual(source["observer_commit"], "35a3025243b03c2e90c92403557104c7f2b60da1")
        self.assertEqual(source["purpose"], "injection")
        # A YAML parser alone cannot detect changed comments, whitespace or terminal newlines.
        body = b"".join(
            line if line == b"\n" else b"    " + line for line in self.raw.splitlines(keepends=True)
        )
        self.assertEqual(config.count(body), 1)
        self.assertEqual(config.count(b"\n  candidate:\n"), 1)
        self.assertEqual(yaml.safe_load(config)["orbs"], {"candidate": yaml.safe_load(self.raw)})
        self.assertNotRegex(config, rb"molecule[-_](role|playbook)[-_]test")

    def test_six_independent_calls(self):
        caller = yaml.safe_load(self.members[CONFIG])
        names = [f"short-{route}-{case}" for route in ROUTES for case in CASES]
        self.assertCountEqual(caller["jobs"], names)
        self.assertCountEqual(caller["workflows"], ["short-name-v3"])
        workflow = caller["workflows"]["short-name-v3"]
        self.assertEqual(workflow["when"], {"equal": ["5587", "<< pipeline.git.branch >>"]})
        self.assertCountEqual(workflow["jobs"], names)
        driver = "python3 .circleci/short-name/role.py"
        for route in ROUTES:
            for case in CASES:
                name = f"short-{route}-{case}"
                with self.subTest(job=name):
                    self.assertEqual(self.members[CONFIG].count(f"\n  {name}:\n".encode()), 1)
                    job = caller["jobs"][name]
                    self.assertEqual(job["executor"], "candidate/" + route)
                    self.assertEqual(job["environment"]["SHORT_PIPELINE_ID"], "<< pipeline.id >>")
                    steps = job["steps"]
                    commands = [
                        s["run"]["command"] if isinstance(s, dict) and "run" in s else s
                        for s in steps[:-1]
                    ]
                    expected = ["checkout"]
                    if route == "python":
                        expected.append("candidate/install")
                    expected.append(f"{driver} prepare {route} {case}")
                    if case == "preinstall":
                        expected.append(driver + " preinstall")
                    expected += [
                        "candidate/execute",
                        driver + " cleanup",
                        driver + " require-result",
                    ]
                    self.assertEqual(commands, expected)
                    for step in steps[-3:-1]:
                        self.assertEqual(step["run"]["when"], "always")
                    self.assertIn("store_artifacts", steps[-1])

    def test_missing_changed_extra_and_duplicate_members(self):
        for name in self.members:
            bundle.write_zip(self.path, {k: v for k, v in self.members.items() if k != name})
            with self.subTest(missing=name), self.assertRaises(ValueError):
                self.check()
            bundle.write_zip(self.path, {**self.members, name: self.members[name] + b"\n"})
            with self.subTest(changed=name), self.assertRaises(ValueError):
                self.check()
        bundle.write_zip(self.path, {**self.members, PREFIX + "old.py": b""})
        with self.assertRaises(ValueError):
            self.check()
        for name in (CONFIG, PREFIX + "observer.py"):
            bundle.write_zip(self.path, self.members)
            with ZipFile(self.path, "a") as z, self.assertWarns(UserWarning):
                z.writestr(name, self.members[name])
            with self.subTest(duplicate=name), self.assertRaises(ValueError):
                self.check()

    def test_swapped_candidate_or_driver_with_rewritten_manifest(self):
        for name in (CONFIG, PREFIX + "role.py"):
            changed = dict(self.members)
            source = json.loads(changed[SOURCE])
            if name == CONFIG:
                changed[name] = changed[name].replace(
                    b"    version: 2.1\n", b"    version: 2.1  # changed\n", 1
                )
                self.assertNotEqual(changed[name], self.members[name])
                self.assertEqual(yaml.safe_load(changed[name]), yaml.safe_load(self.members[name]))
                source["config_sha256"] = sha(changed[name])
            else:
                changed[name] += b"# changed\n"
                source["scripts"]["role.py"] = sha(changed[name])
            changed[SOURCE] = (json.dumps(source, indent=2) + "\n").encode()
            bundle.write_zip(self.path, changed)
            with self.subTest(changed=name), self.assertRaises(ValueError):
                self.check()

    def test_wrong_producer(self):
        bundle.write_zip(self.path, self.members)
        with self.assertRaises(ValueError):
            self.check(pack_job=24, pack_job_url=self.record["pack_job_url"][:-2] + "24")
        for key, different in (
            ("orb_commit", "f" * 40),
            ("src_tree", "e" * 40),
            ("archive_sha256", "c" * 64),
            ("pipeline_id", "00000000-0000-4000-8000-000000000003"),
            ("pack_workflow", "00000000-0000-4000-8000-000000000004"),
            ("pipeline_number", 13),
        ):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.check(**{key: different})

    def test_bad_pack_identity(self):
        for key in self.record.keys() - {"target_release"}:
            with self.subTest(missing=key), self.assertRaises(ValueError):
                bundle.files({k: v for k, v in self.record.items() if k != key}, self.raw, BASE)
        for key, invalid in (
            ("orb_commit", "a" * 7),
            ("src_tree", "x" * 40),
            ("yaml_sha256", "d" * 64),
            ("archive_sha256", "bad"),
            ("pipeline_id", "bad"),
            ("pack_workflow", "bad"),
            ("pipeline_number", 0),
            ("pack_job", 0),
            ("pipeline_number", True),
            ("purpose", "publication"),
            ("caller_sha256", "bad"),
            ("continued_source_sha256", "bad"),
            ("pack_job_url", self.record["pack_job_url"] + "1"),
        ):
            with self.subTest(field=key), self.assertRaises(ValueError):
                bundle.files({**self.record, key: invalid}, self.raw, BASE)

    def test_changed_observer_or_probe_requires_recheck(self):
        for name in ("observer.py", "probe.py"):
            with self.subTest(name=name), patch.dict(bundle.OBSERVER_HASHES, {name: "0" * 64}):
                with self.assertRaisesRegex(ValueError, name):
                    bundle.files(self.record, self.raw, BASE)

    def test_no_legacy_fallback(self):
        for release in (None, "2.1.0", "3.1.0"):
            record = dict(self.record)
            if release is None:
                del record["target_release"]
            else:
                record["target_release"] = release
            with self.subTest(release=release), self.assertRaisesRegex(ValueError, "v3 injection"):
                bundle.files(record, self.raw, BASE)
        with self.assertRaisesRegex(ValueError, "v2 replay"):
            bundle.files(self.record, self.raw, BASE, replay_v2=True)

    def test_wrong_base_or_old_pack(self):
        with self.assertRaises(ValueError):
            bundle.files(self.record, self.raw, self.members[CONFIG])
        old = (ROOT / "tests/baseline/orbss-ansible-lint-2.1.0.yml").read_bytes()
        with self.assertRaises(ValueError):
            bundle.files(dict(self.record, yaml_sha256=sha(old)), old, BASE)


if __name__ == "__main__":
    unittest.main()
