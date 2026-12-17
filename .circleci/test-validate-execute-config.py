"""Offline v3 compilation tests. No compiler request or CircleCI execution."""

from contextlib import redirect_stdout
from copy import deepcopy
import importlib
import io
import itertools
import json
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

sys.dont_write_bytecode = True
compiler = importlib.import_module("validate-execute-config")
ROLE, PLAY = "molecule_role_test", "molecule_playbook_test"
BASELINE = "baseline-3.0.0-publication.json"
PAIR = ("Error calling workflow: 'verify'\nError calling job: 'consumer'\n"
        "Error calling command: 'ansible-lint/execute'\nUnexpected argument(s): "
        "molecule_playbook_test, molecule_role_test")


def response(outcome, *, messages=(), **attrs):
    attributes = {"phase": "ended", "outcome": outcome, **attrs}
    return {"http_status": 200, "body": {"data": {"attributes": attributes},
            "meta": {"messages": [{"title": m} for m in messages]}}}


def simulated_compile(source):
    """Small independent doubles for the observed compiler responses."""
    job = yaml.safe_load(source)["jobs"]["consumer"]
    step = job["steps"][-1]
    if isinstance(step, dict):
        keys = step["ansible-lint/execute"]
        return response("failed", messages=[PAIR.rsplit(": ", 1)[0] + ": " + ", ".join(sorted(keys))])
    route = job["executor"].split("/")[1]
    steps = ["checkout"]
    if route == "python":
        steps.append({"run": {"name": "Install", "command": "python - <<'END'\nEND\n"}})
    steps.append({"run": {"name": "Lint", "command": "ansible-lint"}})
    compiled = {"workflows": {"verify": {"jobs": ["consumer"]}}, "jobs": {"consumer": {
        "docker": [{"image": route}], "resource_class": "small", "steps": steps,
    }}}
    return response("succeeded", compiled_config=yaml.safe_dump(compiled))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.orb = {
            "executors": {r: {"parameters": {"image": {"default": r}, "resource_class": {"default": "small"}}}
                          for r in ("default", "python")},
            "commands": {
                "install": {"steps": [{"run": {"name": "Install", "command": "python - \\<<'END'\nEND\n"}}]},
                "execute": {"steps": [{"run": {"name": "Lint", "command": "ansible-lint"}}]},
            },
        }
        raw = yaml.safe_dump(self.orb).encode()
        archive = self.work / "orb_source.tar.gz"
        with tarfile.open(archive, "w:gz") as t:
            member = tarfile.TarInfo("./orb.yml")
            member.size = len(raw)
            t.addfile(member, io.BytesIO(raw))
        self.record = {
            "commit": "local", "pipeline_id": "offline", "purpose": "publication", "job_url": "pack",
            "result": "passed", "baseline": {"version": "2.1.0"}, "baseline_version": "2.1.0",
            "target_release": "3.0.0", "comparison_status": "run", "category": "adopted-differences",
            "archive": "dist/orb_source.tar.gz", "archive_sha256": compiler.sha256(archive.read_bytes()),
            "input_source": "src", "candidate": {"member": "./orb.yml", "size_bytes": len(raw),
                                                 "sha256": compiler.sha256(raw)},
        }
        (self.work / BASELINE).write_text(json.dumps(self.record))

    def test_inventory(self):
        cases = list(compiler.CASES.values())
        self.assertEqual(len(cases), 14)
        self.assertCountEqual([r for r, args in cases if not args], ["default", "python"])
        flags = (False, True)
        single = [{key: v} for key in (ROLE, PLAY, "molecule-role-test", "molecule-playbook-test") for v in flags]
        pairs = [{ROLE: a, PLAY: b} for a, b in itertools.product(flags, repeat=2)]
        self.assertCountEqual([args for _, args in cases if args], single + pairs)
        for route, args in cases:
            doc = compiler.consumer_config(self.orb, route, args)
            call = {"ansible-lint/execute": args} if args else "ansible-lint/execute"
            steps = ["checkout", call] if route == "default" else ["checkout", "ansible-lint/install", call]
            self.assertEqual(doc["jobs"]["consumer"], {"executor": "ansible-lint/" + route, "steps": steps})

    def test_rejection_needs_the_specific_command_and_all_supplied_keys(self):
        args = {ROLE: False, PLAY: True}
        for messages in ([], [PAIR, PAIR], [PAIR.replace("verify", "other")], [PAIR + "\nwrong syntax"],
                         [PAIR.replace("execute", "install")], [PAIR.replace(", " + ROLE, "")],
                         [PAIR.replace(PLAY, ROLE)], [PAIR.replace(ROLE, "molecule-role-test")]):
            self.assertFalse(compiler.undefined_arguments(messages, args))
        self.assertTrue(compiler.undefined_arguments([PAIR], args))
        self.assertFalse(compiler.undefined_arguments([PAIR], {ROLE: False}))

    def test_unrelated_errors_never_count_as_rejections(self):
        for status in (401, 403, 429, 500):
            reply = response("failed", messages=[PAIR])
            reply["http_status"] = status
            self.assertNotEqual(self.inspect(reply), "undefined-key")
        for error in ("authentication-error", "transport-error", "invalid-compiler-response"):
            self.assertEqual(self.inspect({"error": error}), error)
        self.assertEqual(self.inspect(response("failed", messages=["unauthorized"])), "authentication-error")
        self.assertEqual(self.inspect(response("failed", messages=["unrecognised step"])), "other-config-error")
        for extra in ({"phase": "running"}, {"compiled_config": "stale"}):
            with self.assertRaises(ValueError):
                self.inspect(response("failed", messages=[PAIR], **extra))

    def inspect(self, reply):
        row = compiler.inspect_response(reply, self.orb, "default", {ROLE: True, PLAY: False}, self.work / "no.yml")
        return row["outcome"]

    def test_expansion(self):
        reply = simulated_compile(yaml.safe_dump(compiler.consumer_config(self.orb, "python", {})))
        config = yaml.safe_load(reply["body"]["data"]["attributes"]["compiled_config"])
        for bad in ("duplicate", "missing-install", "wrong-lint", "wrong-image", ROLE, PLAY):
            modified = deepcopy(config)
            job = modified["jobs"]["consumer"]
            steps = job["steps"]
            if bad == "duplicate":
                steps.append(steps[-1])
            elif bad == "missing-install":
                steps.pop(1)
            elif bad == "wrong-lint":
                steps[-1]["run"]["command"] += " || true"
            elif bad == "wrong-image":
                job["docker"][0]["image"] = "default"
            else:
                job["environment"] = {"PARAM_" + bad.upper(): False}
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compiler.verify_expansion(modified, self.orb, "python")

    def test_publication_identity(self):
        for name, value in [("category", "equal"), ("pipeline_id", "other"), ("purpose", "injection"),
                            ("archive_sha256", "foreign"), ("target_release", "2.1.0"), ("baseline_version", "2.0.0")]:
            (self.work / BASELINE).write_text(json.dumps({**self.record, name: value}))
            with self.subTest(name=name), self.assertRaises(ValueError):
                compiler.candidate_pack(self.work, "local", "offline")

    def test_confirm_replays_the_same_evidence_without_resubmitting(self):
        args = (self.work, "local", "offline", "verify")
        override = patch.object(compiler, "compile_config", side_effect=simulated_compile)
        with override as stub, redirect_stdout(io.StringIO()):
            compiler.check(self.work, self.work, "local", "offline", "validate")
            compiler.confirm(*args)
            receipt = json.loads((self.work / "confirmed-execute-config.json").read_bytes())
            self.assertTrue(compiler.passed(receipt["cases"]))
            cases = deepcopy(receipt["cases"])
            cases["role-false"]["arguments"][ROLE] = 0
            self.assertFalse(compiler.passed(cases))
            cases = deepcopy(receipt["cases"])
            del cases["python"]
            self.assertFalse(compiler.passed(cases))
            summary_hash = compiler.sha256((self.work / compiler.SUMMARY).read_bytes())
            self.assertEqual(receipt["confirmation"]["summary_sha256"], summary_hash)
            self.assertEqual(receipt["pack"]["comparison_sha256"], compiler.sha256((self.work / BASELINE).read_bytes()))
            for name, token, other in [
                ("role.yml", b"true", b"false"),
                ("both.response.json", ROLE.encode(), PLAY.encode()),
                ("default.compiled.yml", b"ansible-lint", b"other"),
                (compiler.SUMMARY, b'"undefined-key"', b'"accepted"'),
            ]:
                path = self.work / name
                old = path.read_bytes()
                self.assertIn(token, old)
                path.write_bytes(old.replace(token, other))
                with self.subTest(name=name), self.assertRaises(ValueError):
                    compiler.confirm(*args)
                path.write_bytes(old)
            self.assertEqual(stub.call_count, 14)


if __name__ == "__main__":
    unittest.main()
