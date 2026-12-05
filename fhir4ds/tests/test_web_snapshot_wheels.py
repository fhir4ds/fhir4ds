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


def _synthetic_wheel(path: Path, runner_py: str, init_py: str) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("fhir4ds/sqlquery/runner.py", runner_py)
        zf.writestr("fhir4ds/sqlquery/__init__.py", init_py)
    return path


_GOOD_RUNNER = "def plan_sqlquery(library, dependencies, *, source_table='resources'):\n    return {}\n\n\ndef plan_sqlquery_parts(library, dependencies, *, parts, source_table='resources'):\n    return {}\n"
_GOOD_INIT = "from .runner import plan_sqlquery, plan_sqlquery_parts\n\n__all__ = ['plan_sqlquery', 'plan_sqlquery_parts']\n"


def test_a_wheel_without_the_planner_is_refused(checker: ModuleType, tmp_path: Path) -> None:
    wheel = _synthetic_wheel(
        tmp_path / "fhir4ds_v2-0.0.28-py3-none-any.whl",
        _GOOD_RUNNER.replace("plan_sqlquery_parts", "something_else"),
        _GOOD_INIT.replace("plan_sqlquery_parts", "something_else"),
    )
    why = checker.wheel_lacks_planner(wheel)
    assert why is not None and "plan_sqlquery_parts" in why and "runner.py" in why


def test_a_wheel_that_defines_but_does_not_export_the_planner_is_refused(checker: ModuleType, tmp_path: Path) -> None:
    wheel = _synthetic_wheel(
        tmp_path / "fhir4ds_v2-0.0.28-py3-none-any.whl",
        _GOOD_RUNNER,
        "from .runner import plan_sqlquery\n\n__all__ = ['plan_sqlquery']\n",
    )
    why = checker.wheel_lacks_planner(wheel)
    assert why is not None and "__all__" in why


def test_a_wheel_with_the_planner_passes_and_a_pre_release_one_is_exempt(checker: ModuleType, tmp_path: Path) -> None:
    good = _synthetic_wheel(tmp_path / "fhir4ds_v2-0.0.28-py3-none-any.whl", _GOOD_RUNNER, _GOOD_INIT)
    assert checker.wheel_lacks_planner(good) is None

    # The capability is required from the release that introduces it; an
    # earlier wheel in a snapshot is the (unchanged) wheel rule's business.
    assert checker.planner_problems("web/website/static/viewing-room-app", {"fhir4ds_v2-0.0.27-py3-none-any.whl"}) == []
    assert checker.planner_problems("web/website/static/wasm-app", {"fhir4ds_v2-0.0.28-py3-none-any.whl"}) == []


def test_the_composer_check_reads_the_wheel_the_browser_installs(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A composer snapshot whose 0.0.28+ wheel lacks the planner fails the guard."""
    snapshot = tmp_path / "web" / "website" / "static" / "cql-cleanroom"
    (snapshot / "assets").mkdir(parents=True)
    bad = _synthetic_wheel(snapshot / "fhir4ds_v2-0.0.28-py3-none-any.whl", _GOOD_RUNNER, "from .runner import plan_sqlquery\n")
    (snapshot / "assets" / bad.name).write_bytes(bad.read_bytes())
    (snapshot / "worker.js").write_text('const w = "fhir4ds_v2-0.0.28-py3-none-any.whl";')
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)

    problems = checker.check_snapshot("web/website/static/cql-cleanroom")
    # Both copies the deploy step places (snapshot root and assets/) are checked.
    assert len(problems) == 2
    assert all("cannot compose" in p and "__all__" in p for p in problems)
