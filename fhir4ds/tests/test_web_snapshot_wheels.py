"""Every committed browser snapshot must be able to install its own wheel.

The browser apps (wasm-app, cql-clinic-app, viewing-room-app, cql-cleanroom) ship
as PRE-BUILT snapshots under ``web/website/static/`` and ``fhir4ds/devserver/``.
Each app's worker bundle bakes in one wheel filename at build time
(``new URL("./fhir4ds_v2-<version>-py3-none-any.whl", import.meta.url)``) and
resolves it relative to the worker chunk, i.e. ``<snapshot>/assets/``.

A release that copies the new wheel into the snapshot WITHOUT rebuilding the app
leaves the worker asking for the previous version's filename. GitHub Pages
answers that with a 404 HTML page, micropip hands the HTML to ``zipfile``, and
the user sees::

    zipfile.BadZipFile: File is not a zip file

That is what shipped with 0.0.27 for cql-clinic, viewing-room and the
cleanroom: three of four demos were dead in every browser while every test was
green, because the Playwright suites rebuild from source (so they test a fresh,
consistent build) and nothing looked at the committed snapshot.

This test looks at the committed snapshot. A wheel is "present" when a file with
that exact basename exists in the snapshot's root or its ``assets/`` directory
(the two locations the deploy steps use).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# Every directory that is copied verbatim to a public web surface.
SNAPSHOT_DIRS = [
    "web/website/static/wasm-app",
    "web/website/static/cql-clinic-app",
    "web/website/static/viewing-room-app",
    "web/website/static/cql-cleanroom",
    "fhir4ds/devserver/static-cleanroom",
]

WHEEL_REF = re.compile(r"fhir4ds_v2-(\d+\.\d+\.\d+)-py3-none-any\.whl")
JS_SUFFIXES = (".js", ".mjs")


def _snapshot(path: str) -> Path:
    return REPO_ROOT / path


def _js_files(snapshot: Path) -> list[Path]:
    return sorted(p for p in snapshot.rglob("*") if p.suffix in JS_SUFFIXES and "node_modules" not in p.parts)


def _wheels_present(snapshot: Path) -> set[str]:
    names: set[str] = set()
    for sub in (snapshot, snapshot / "assets"):
        if sub.is_dir():
            names.update(p.name for p in sub.glob("fhir4ds_v2-*.whl"))
    return names


@pytest.mark.parametrize("snapshot_rel", SNAPSHOT_DIRS, ids=lambda s: s.split("/")[-1])
def test_every_wheel_a_snapshot_references_exists_in_that_snapshot(snapshot_rel: str) -> None:
    snapshot = _snapshot(snapshot_rel)
    if not snapshot.is_dir():
        pytest.skip(f"snapshot directory absent: {snapshot_rel}")
    present = _wheels_present(snapshot)
    missing: dict[str, list[str]] = {}
    referenced: set[str] = set()
    for js in _js_files(snapshot):
        text = js.read_text(errors="replace")
        for version in WHEEL_REF.findall(text):
            name = f"fhir4ds_v2-{version}-py3-none-any.whl"
            referenced.add(name)
            if name not in present:
                missing.setdefault(name, []).append(str(js.relative_to(snapshot)))
    assert not missing, (
        f"{snapshot_rel}: worker bundle(s) reference a wheel that is not in the snapshot "
        f"(present: {sorted(present) or 'none'}). The app must be REBUILT, not just "
        f"given the new wheel: {missing}"
    )
    # A snapshot with no wheel reference at all is not covered by this test;
    # say so rather than passing vacuously.
    assert referenced, f"{snapshot_rel}: no JS references an fhir4ds wheel; snapshot layout changed?"


@pytest.mark.parametrize("snapshot_rel", SNAPSHOT_DIRS, ids=lambda s: s.split("/")[-1])
def test_a_snapshot_carries_exactly_one_wheel_version(snapshot_rel: str) -> None:
    """Stale wheels beside the current one are harmless to the app but make
    ``present`` above unable to catch a mismatch, so keep snapshots to one."""
    snapshot = _snapshot(snapshot_rel)
    if not snapshot.is_dir():
        pytest.skip(f"snapshot directory absent: {snapshot_rel}")
    versions = {WHEEL_REF.match(n).group(1) for n in _wheels_present(snapshot)}
    assert len(versions) <= 1, f"{snapshot_rel}: multiple wheel versions committed: {sorted(versions)}"
