"""WP-60: a dev server run from SOURCE serves the build beside it, not an older snapshot.

``fhir4ds/devserver/static-cleanroom/`` is a committed snapshot rebuilt by hand at release
time. 32 cleanroom e2e specs start their own backend and load the app from it, so with the
snapshot hard-wired they tested the last deployed UI whatever the source said.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from fhir4ds.devserver.api import _Handler


def _tree(tmp_path: Path, *, built_older_by: float | None) -> Path:
    """A source checkout: ``<root>/fhir4ds/devserver/static-cleanroom`` and ``<root>/web/cql-cleanroom/dist``."""
    pkg = tmp_path / "fhir4ds" / "devserver"
    snapshot = pkg / "static-cleanroom"
    built = tmp_path / "web" / "cql-cleanroom" / "dist"
    (snapshot / "assets").mkdir(parents=True)
    (built / "assets").mkdir(parents=True)
    (snapshot / "index.html").write_text("snapshot", encoding="utf-8")
    (snapshot / "assets" / "App-old.js").write_text("old", encoding="utf-8")
    (built / "index.html").write_text("built", encoding="utf-8")
    (built / "assets" / "App-new.js").write_text("new", encoding="utf-8")
    if built_older_by is not None:
        past = time.time() - built_older_by
        for f in (built / "index.html", built / "assets" / "App-new.js"):
            os.utime(f, (past, past))
    return pkg


def test_an_installed_package_serves_its_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FHIR4DS_CLEANROOM_ROOT", raising=False)
    pkg = tmp_path / "site-packages" / "fhir4ds" / "devserver"
    (pkg / "static-cleanroom").mkdir(parents=True)
    assert _Handler._cleanroom_root(pkg) == pkg / "static-cleanroom"


def test_a_newer_source_build_is_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FHIR4DS_CLEANROOM_ROOT", raising=False)
    pkg = _tree(tmp_path, built_older_by=None)
    assert _Handler._cleanroom_root(pkg) == tmp_path / "web" / "cql-cleanroom" / "dist"


def test_an_older_source_build_does_not_replace_the_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FHIR4DS_CLEANROOM_ROOT", raising=False)
    pkg = _tree(tmp_path, built_older_by=3600)
    assert _Handler._cleanroom_root(pkg) == pkg / "static-cleanroom"


def test_a_source_checkout_without_a_build_serves_its_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FHIR4DS_CLEANROOM_ROOT", raising=False)
    pkg = _tree(tmp_path, built_older_by=None)
    for f in (tmp_path / "web" / "cql-cleanroom" / "dist").rglob("*"):
        if f.is_file():
            f.unlink()
    assert _Handler._cleanroom_root(pkg) == pkg / "static-cleanroom"


def test_an_explicit_root_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = _tree(tmp_path, built_older_by=None)
    chosen = tmp_path / "elsewhere"
    monkeypatch.setenv("FHIR4DS_CLEANROOM_ROOT", str(chosen))
    assert _Handler._cleanroom_root(pkg) == chosen


def test_the_resolution_is_not_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that keeps running across a rebuild must pick the new build up."""
    monkeypatch.delenv("FHIR4DS_CLEANROOM_ROOT", raising=False)
    pkg = _tree(tmp_path, built_older_by=3600)
    assert _Handler._cleanroom_root(pkg) == pkg / "static-cleanroom"
    (tmp_path / "web" / "cql-cleanroom" / "dist" / "index.html").touch()
    assert _Handler._cleanroom_root(pkg) == tmp_path / "web" / "cql-cleanroom" / "dist"
