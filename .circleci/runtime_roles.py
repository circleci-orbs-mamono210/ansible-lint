"""Observe the two pinned roles in the playbook regression without changing search paths."""

import os
from pathlib import Path
import re

PIN = "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
PLAYBOOK_CASES = ("resource-class", "custom-image")
SCENARIO_ROLE = "fixture_molecule_epel"
EXTERNAL_ROLE = "fixture_playbook_epel"


def revision(directory):
    # The isolated Python checker runs outside the managed venv, without PyYAML.
    text = (directory / "meta/.galaxy_install_info").read_text(encoding="utf-8")
    match = re.search(r"""^version: ['"]?([^\s'"]+)['"]?\s*$""", text, re.M)
    if not match:
        raise ValueError("No version in the install record of role " + directory.name)
    return match.group(1)


def snapshot(phase):
    """Check the real state before execute, at bare lint entry and after lint."""
    if "ANSIBLE_ROLES_PATH" in os.environ or "ANSIBLE_HOME" in os.environ:
        raise ValueError("Playbook regression requires the default role and cache paths")
    user = Path.home() / ".ansible/roles"
    cache = Path.cwd() / ".ansible/roles"
    expected = {"clean": set(), "before": {user / SCENARIO_ROLE},
                "after": {user / SCENARIO_ROLE, cache / EXTERNAL_ROLE}}[phase]
    paths = {root / name for root in (user, cache, Path.cwd() / "roles")
             for name in (SCENARIO_ROLE, EXTERNAL_ROLE) if os.path.lexists(root / name)}
    if paths != expected:
        raise ValueError(f"Wrong role inventory at {phase}: {sorted(map(str, paths))}")
    observed = {}
    for path in paths:
        version = revision(path)
        if path.resolve() != path or version != PIN:
            raise ValueError(f"Wrong path or revision at {phase}: {path}")
        observed[path.name] = version
    return observed
