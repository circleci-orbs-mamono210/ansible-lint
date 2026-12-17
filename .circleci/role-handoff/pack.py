"""Pinned epel configuration shared with short-name/bundle.py.

The separate #5585 producer retired in v3. Only the v2 caller replay
uses replace_once. New callers take the header of this pinned file.
"""

BASE = "747af654d2a2e05c1cfabce9c0b79b2a1eae3650"
BASE_CONFIG_SHA256 = "840d1d6047e0bdc1db052443be8c23fc91ff8a34077903b5d0d3dc15e3cfcebf"


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"expected one insertion point: {old!r}")
    return source.replace(old, new)
