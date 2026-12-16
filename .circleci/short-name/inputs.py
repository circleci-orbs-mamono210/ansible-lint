"""Pin the epel inputs independently of the verification branch's CI files."""

import difflib
import hashlib
import os
from pathlib import Path
import stat
import subprocess

INPUT_BASE = "f8a2fbeb5843df6532f6d9eed2c45b2c94854c3d"
SCENARIO = "molecule/default/converge.yml"
SHORT = "epel"
FQRN = "mamono210.epel"
CASES = ("a", "b", "preinstall")

# The eight other non-CI files at INPUT_BASE. All nine inputs are regular 100644
# files. Keep the Git blob ID and the SHA-256 of the bytes available offline.
OTHER_FILES = {
    ".yamllint": (
        "5f788903abffb04716d61a8e6cc5905f9514ba2b",
        "187f6952f8a7e6465d902be97cf5ca7e4720c631c2cc38c63a3a542c7ef1eac3",
    ),
    "README.md": (
        "00aa57ecbbaede3ae964abe5b831f94b0caf9c6a",
        "b3bcea9694cd0c04b0a41f1eb8472f3d10ad1b823c151df7594f6b2f0a752175",
    ),
    "defaults/main.yml": (
        "44de8d5268447407de103c7e53128d50a5fc6fae",
        "623b57bdcab575fde8a488cf801abac6ee9cf597dbc3082813da13e6620b9470",
    ),
    "meta/main.yml": (
        "6982a2a378c7c653188682845e8417648060c7a9",
        "f4fc6bd3bbb06518795cbae1e63b70b36e4486afaef340b86009e4ec663cc42a",
    ),
    "molecule/default/molecule.yml": (
        "5cec8f8ab26d15e5f7819a6757295f5b571873bb",
        "1a759c924940bafa93751970e905afd5d55d4662459aea27cfad7ae27fee7538",
    ),
    "molecule/default/verify.yml": (
        "ce6a2270ed7596ef3e868f7d2ef50312eb3f08f6",
        "8c799c0c195391bb5a6c041b94f5549213520b3ed3fb37d95399c62897d97284",
    ),
    "molecule/requirements.txt": (
        "32e8f0b11a10ae0a8f5fd9474e10385790a70b83",
        "bfe08e2e8599d4b44d2c1f63bb744e00c0ace2f9e33ac2cd6bff23c0c7c5dad9",
    ),
    "tasks/main.yml": (
        "b720cc1ceb7b36fc7b3d85d2c6879e77acbbb177",
        "7acb651604505e510c9c9d61121f1fb9461d42f646620361e338a8ce327a9d8b",
    ),
}
ORIGINAL = b"""---
- name: Converge
  hosts: all
  become: true
  vars:
    ansible_user: ansible
  roles:
    - epel
"""
QUALIFIED = ORIGINAL.replace(b"    - epel\n", b"    - mamono210.epel\n")


def _hashes(data):
    blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    return blob, hashlib.sha256(data).hexdigest()


def _record(scenario, others):
    files = {
        path: dict(mode="100644", blob=blob, sha256=sha)
        for path, (blob, sha) in {**others, SCENARIO: _hashes(scenario)}.items()
    }
    diff = difflib.unified_diff(
        ORIGINAL.decode().splitlines(True),
        scenario.decode().splitlines(True),
        "a/" + SCENARIO,
        "b/" + SCENARIO,
    )
    return dict(
        base_commit=INPUT_BASE,
        playbook=SCENARIO,
        name=SHORT,
        fqrn=FQRN,
        reference=SHORT if scenario == ORIGINAL else FQRN,
        files=files,
        scenario_sha256=files[SCENARIO]["sha256"],
        diff="".join(diff),
    )


def expected_input(case):
    if case not in CASES:
        raise ValueError("unknown epel input")
    return _record(ORIGINAL if case == "a" else QUALIFIED, OTHER_FILES)


def _git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def _check_checkout(root):
    # A shallow clone need only contain the consumer commit. Its non-CI tree
    # must still be the pinned short-name input, even in the B jobs.
    tree = {}
    for entry in _git(root, "ls-tree", "-rz", "HEAD").rstrip(b"\0").split(b"\0"):
        attrs, path = entry.split(b"\t", 1)
        if not path.startswith(b".circleci/"):
            tree[os.fsdecode(path)] = attrs.decode()
    pinned = expected_input("a")["files"]
    if tree != {k: "100644 blob " + v["blob"] for k, v in pinned.items()}:
        raise ValueError("consumer commit differs from pinned epel input")
    if _git(root, "diff", "--cached", "--name-only", "HEAD", "--"):
        raise ValueError("staged changes to the consumer checkout")
    # Without --exclude-standard, this includes ignored files.
    for name in _git(root, "ls-files", "--others", "-z").split(b"\0"):
        if name and not name.startswith(b".ansible/"):
            raise ValueError("unexpected untracked file in consumer checkout")
    if (root / ".ansible").is_symlink():
        raise ValueError("unexpected cache symlink")


def inspect_input(root, case):
    """Read the working bytes again at each boundary, independently of Git's stat cache."""
    root = Path(root)
    expected = expected_input(case)
    _check_checkout(root)
    contents = {}
    for name in expected["files"]:
        path = root / name
        if any((root / parent).is_symlink() for parent in Path(name).parents):
            raise ValueError("symlink in input path: " + name)
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            raise ValueError("missing epel input: " + name) from exc
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o111:
            raise ValueError("wrong file type, link count or Git mode: " + name)
        contents[name] = path.read_bytes()
    scenario = contents.pop(SCENARIO)
    actual = _record(scenario, {name: _hashes(data) for name, data in contents.items()})
    if actual != expected:
        raise ValueError("unexpected epel working input or scenario diff")
    return actual


def prepare_input(root, case):
    """Only modify a verified clean A checkout. Both B jobs use the same edit."""
    root = Path(root)
    if os.path.lexists(root / ".ansible"):
        raise ValueError("pre-existing project cache")
    clean = inspect_input(root, "a")
    if case == "a":
        return clean
    if case not in CASES:
        raise ValueError("unknown epel input")
    (root / SCENARIO).write_bytes(QUALIFIED)
    return inspect_input(root, case)
