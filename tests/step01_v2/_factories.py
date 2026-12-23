"""Shared offline test factories and frozen fixture loaders for step01_v2 tests."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from tests.step01_v2.test_chapter import _director2

R9_FROZEN_FIXTURES_DIR = Path(__file__).with_name("fixtures") / "r9_frozen"


def fresh_director2() -> tuple[dict, dict]:
    """Return a deep-copied (ir, plan) pair built from the canonical IR/2 trial."""
    ir, plan = _director2()
    return deepcopy(ir), deepcopy(plan)


def load_r9_frozen_fixture(filename: str) -> dict:
    """Load a version-controlled anonymized frozen JSON fixture (never skips)."""
    path = R9_FROZEN_FIXTURES_DIR / filename
    assert path.is_file(), f"Missing version-controlled frozen fixture: {path}"
    return json.loads(path.read_text(encoding="utf-8"))
