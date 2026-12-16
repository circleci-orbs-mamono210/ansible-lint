"""Offline checks of the epel checkout and the single permitted working-tree change."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import inputs


class InputTests(unittest.TestCase):
    def test_reference(self):
        a, b, standalone = [inputs.expected_input(case) for case in ("a", "b", "preinstall")]
        self.assertEqual(b, standalone)
        self.assertEqual(a["reference"], "epel")
        self.assertEqual(b["reference"], "mamono210.epel")
        self.assertEqual(a["diff"], "")
        self.assertEqual(b["diff"].splitlines()[-2:], ["-    - epel", "+    - mamono210.epel"])
        self.assertEqual(
            a["scenario_sha256"], "ea37a6e9b3793d65cdf242f665f4a139abf13407e33b3639652c62e163ea7474"
        )
        self.assertEqual(
            b["scenario_sha256"], "dc5231791e2ff9aeb1c0d1caf0f3842f2c2b34f1af2471af83f0cd503363dfd4"
        )
        self.assertEqual(len(a["files"]), 9)
        self.assertEqual(
            [p for p in a["files"] if a["files"][p] != b["files"][p]], [inputs.SCENARIO]
        )

    def checkout(self):
        # Use a temporary Git tree as HEAD, without creating commits or contacting GitHub.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        scenario = root / inputs.SCENARIO
        scenario.parent.mkdir(parents=True)
        scenario.write_bytes(inputs.ORIGINAL)
        other = root / "tasks/main.yml"
        other.parent.mkdir()
        other.write_bytes(b"---\n[]\n")
        (root / ".circleci").mkdir()
        (root / ".circleci/config.yml").write_bytes(b"version: 2.1\n")
        git = inputs._git
        git(root, "init", "-q")
        git(root, "add", "-f", ".")
        self.tree = git(root, "write-tree").decode().strip()
        pins = patch.object(
            inputs, "OTHER_FILES", {"tasks/main.yml": inputs._hashes(other.read_bytes())}
        )
        pins.start()
        self.addCleanup(pins.stop)

        def use_tree(directory, *args):
            return git(directory, *(self.tree if a == "HEAD" else a for a in args))

        head = patch.object(inputs, "_git", use_tree)
        head.start()
        self.addCleanup(head.stop)
        return root

    def test_independent_inputs(self):
        for case in inputs.CASES:
            with self.subTest(case=case):
                root = self.checkout()
                actual = inputs.prepare_input(root, case)
                self.assertEqual(actual, inputs.expected_input(case))
                (root / ".ansible").mkdir()
                (root / ".ansible/cache").write_bytes(b"runtime")
                self.assertEqual(inputs.inspect_input(root, case), actual)
                with self.assertRaisesRegex(ValueError, "pre-existing"):
                    inputs.prepare_input(root, case)

    def test_reject_before_edit(self):
        root = self.checkout()
        scenario = root / inputs.SCENARIO
        for bad in [
            inputs.QUALIFIED,
            inputs.ORIGINAL.replace(b"    - epel\n", b""),
            inputs.ORIGINAL.replace(b"true", b"false"),
        ]:
            scenario.write_bytes(bad)
            with self.assertRaises(ValueError):
                inputs.prepare_input(root, "b")
            self.assertEqual(scenario.read_bytes(), bad)
        scenario.write_bytes(inputs.ORIGINAL)
        (root / ".git/info/exclude").write_text("hidden.yml\n")
        (root / "hidden.yml").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "untracked"):
            inputs.prepare_input(root, "preinstall")
        self.assertEqual(scenario.read_bytes(), inputs.ORIGINAL)

    def test_reject_extra_changes(self):
        root = self.checkout()
        inputs.prepare_input(root, "b")
        scenario = root / inputs.SCENARIO
        scenario.write_bytes(inputs.QUALIFIED.replace(b"all", b"other"))
        with self.assertRaises(ValueError):
            inputs.inspect_input(root, "b")
        scenario.write_bytes(inputs.QUALIFIED)
        inputs._git(root, "add", inputs.SCENARIO)
        with self.assertRaisesRegex(ValueError, "staged"):
            inputs.inspect_input(root, "b")
        self.tree = inputs._git(root, "write-tree").decode().strip()
        with self.assertRaisesRegex(ValueError, "consumer commit"):
            inputs.inspect_input(root, "b")

    def test_reject_other_target_or_symlink(self):
        root = self.checkout()
        inputs.prepare_input(root, "preinstall")
        other = root / "tasks/main.yml"
        raw = other.read_bytes()
        other.write_bytes(raw + b"\n")
        with self.assertRaises(ValueError):
            inputs.inspect_input(root, "preinstall")
        other.unlink()
        target = root / ".ansible/main.yml"
        target.parent.mkdir()
        target.write_bytes(raw)
        other.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "file type"):
            inputs.inspect_input(root, "preinstall")


if __name__ == "__main__":
    unittest.main()
