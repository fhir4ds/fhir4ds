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
        zf.writestr("fhir4ds/__init__.py", "__version__ = '0.0.28'\n")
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


def test_every_committed_wheel_copy_is_covered(checker: ModuleType) -> None:
    """All 15 committed copies are looked at by one check or the other (REV-P-004).

    Before the fix the guard covered 8 of them (the five snapshots' root+assets
    copies) and named no directory it skipped, so a corrupt copy at
    ``bulk-publisher-app`` or in an app's ``public/`` passed everything.
    """
    tracked = checker.tracked_wheel_dirs()
    assert tracked is not None, "git must be available to enumerate the committed copies"
    assert len(tracked) == 15, tracked
    assert checker.uncovered_wheel_dirs() == []


def test_a_truncated_copy_in_a_public_dir_is_reported(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-snapshot copy is opened as a zip too: truncation is a dead surface."""
    public = tmp_path / "web" / "website" / "static" / "bulk-publisher-app"
    public.mkdir(parents=True)
    good = _synthetic_wheel(public / "fhir4ds_v2-0.0.28-py3-none-any.whl", _GOOD_RUNNER, _GOOD_INIT)
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)
    assert checker.check_wheel_copy_dir("web/website/static/bulk-publisher-app") == []

    data = good.read_bytes()
    good.write_bytes(data[: len(data) // 2])
    problems = checker.check_wheel_copy_dir("web/website/static/bulk-publisher-app")
    assert problems and all("not a zip" in p for p in problems), problems


def test_a_non_composer_snapshot_wheel_is_opened_as_a_zip(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """wasm-app is not a composer snapshot, so before the fix its wheel was never opened."""
    snapshot = tmp_path / "web" / "website" / "static" / "wasm-app"
    (snapshot / "assets").mkdir(parents=True)
    wheel = snapshot / "fhir4ds_v2-0.0.28-py3-none-any.whl"
    wheel.write_bytes(b"PK\x03\x04truncated")
    (snapshot / "worker.js").write_text('const w = "fhir4ds_v2-0.0.28-py3-none-any.whl";')
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)

    problems = checker.check_snapshot("web/website/static/wasm-app")
    assert any("not a zip" in p for p in problems), problems


def test_a_mis_named_wheel_is_reported_not_a_traceback(checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """REV-P-005: a name the pattern does not match must be a PROBLEM, not an AttributeError.

    ``present`` comes from the glob ``fhir4ds_v2-*.whl``, so it can hold a name
    the regex rejects (``fhir4ds_v2-final-py3-none-any.whl``); the old
    ``WHEEL_REF.match(n).group(1)`` raised AttributeError out of the guard,
    which reads as a broken checker instead of a bad copy.
    """
    snapshot = tmp_path / "web" / "website" / "static" / "wasm-app"
    (snapshot / "assets").mkdir(parents=True)
    good = _synthetic_wheel(snapshot / "fhir4ds_v2-0.0.28-py3-none-any.whl", _GOOD_RUNNER, _GOOD_INIT)
    (snapshot / "assets" / good.name).write_bytes(good.read_bytes())
    good.with_name("fhir4ds_v2-final-py3-none-any.whl").write_bytes(good.read_bytes())
    (snapshot / "worker.js").write_text('const w = "fhir4ds_v2-0.0.28-py3-none-any.whl";')
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)

    problems = checker.check_snapshot("web/website/static/wasm-app")
    assert any("fhir4ds_v2-final-py3-none-any.whl" in p and "not a recognisable wheel name" in p for p in problems), problems



def _release_tree(root: Path, version: str) -> None:
    """A minimal tree whose pyproject.toml names the release being cut."""
    (root / "pyproject.toml").write_text(
        '[project]\nname = "fhir4ds-v2"\nversion = "%s"\n' % version, encoding="utf-8"
    )


def test_a_snapshot_one_release_behind_is_refused(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA-D10-003 (v0.0.29): a stale snapshot used to pass every check.

    ``check_snapshot`` only proved a snapshot is INTERNALLY consistent (its JS
    names a wheel it contains, one version, opens as a zip), so a release that
    bumped the package and left ``static/`` a whole release behind shipped a
    demo that installs the PREVIOUS release while every gate stayed green. It
    must now compare the committed wheel with the tree's version.
    """
    _release_tree(tmp_path, "0.0.28")
    snapshot = tmp_path / "web" / "website" / "static" / "wasm-app"
    (snapshot / "assets").mkdir(parents=True)
    old = _synthetic_wheel(
        snapshot / "fhir4ds_v2-0.0.27-py3-none-any.whl", _GOOD_RUNNER, _GOOD_INIT
    )
    (snapshot / "assets" / old.name).write_bytes(old.read_bytes())
    (snapshot / "worker.js").write_text(
        'new URL("fhir4ds_v2-0.0.27-py3-none-any.whl", import.meta.url)'
    )
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)

    problems = checker.check_snapshot("web/website/static/wasm-app")
    assert problems, "a snapshot a release behind must not pass"
    assert any(
        "0.0.27" in p and "predates" in p and "0.0.28" in p for p in problems
    ), problems


def test_a_current_snapshot_passes_the_version_comparison(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The comparison must not be decoration: the matching case stays clean."""
    _release_tree(tmp_path, "0.0.28")
    snapshot = tmp_path / "web" / "website" / "static" / "wasm-app"
    (snapshot / "assets").mkdir(parents=True)
    wheel = _synthetic_wheel(
        snapshot / "fhir4ds_v2-0.0.28-py3-none-any.whl", _GOOD_RUNNER, _GOOD_INIT
    )
    (snapshot / "assets" / wheel.name).write_bytes(wheel.read_bytes())
    (snapshot / "worker.js").write_text(
        'new URL("fhir4ds_v2-0.0.28-py3-none-any.whl", import.meta.url)'
    )
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)

    assert checker.check_snapshot("web/website/static/wasm-app") == []


def test_a_stale_copy_in_an_app_public_dir_is_refused(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The apps' build-time ``public/`` copies carry the same version contract."""
    _release_tree(tmp_path, "0.0.28")
    public = tmp_path / "web" / "wasm-demo" / "public"
    public.mkdir(parents=True)
    _synthetic_wheel(public / "fhir4ds_v2-0.0.27-py3-none-any.whl", _GOOD_RUNNER, _GOOD_INIT)
    monkeypatch.setattr(checker, "REPO_ROOT", tmp_path)

    problems = checker.check_wheel_copy_dir("web/wasm-demo/public")
    assert any("predates" in p and "0.0.28" in p for p in problems), problems
