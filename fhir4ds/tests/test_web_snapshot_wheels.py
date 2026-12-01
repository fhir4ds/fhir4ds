"""Pytest wrapper around ``web/website/scripts/check_snapshot_wheels.py``.

The check itself lives in that stdlib-only script because the website CI job
has no Python package installed and the repo-root conftest imports ``fhir4ds``.
This wrapper keeps the same check in the regular pytest run, which is what
runs on changes to ``fhir4ds/devserver/static-cleanroom`` (``ci.yml`` ignores
``web/website/**``). Do not duplicate the logic here.

Why it exists: 0.0.27 shipped three of four browser demos dead
(``zipfile.BadZipFile``) because the release copied the new wheel into the
committed snapshots without rebuilding the apps, whose worker bundles bake in
the wheel filename. See the script's docstring.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "web" / "website" / "scripts" / "check_snapshot_wheels.py"


@pytest.fixture(scope="session")
def checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_snapshot_wheels", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_snapshot_wheels"] = module
    spec.loader.exec_module(module)
    return module


def test_every_public_snapshot_is_self_consistent(checker: ModuleType) -> None:
    problems = [p for rel in checker.SNAPSHOT_DIRS for p in checker.check_snapshot(rel)]
    assert problems == [], "\n".join(problems)
