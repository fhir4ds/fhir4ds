#!/usr/bin/env python3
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

This script looks at the committed snapshot. It is stdlib-only on purpose: the
website CI job has no Python package installed, and the repo-root conftest
imports ``fhir4ds`` (which needs duckdb), so it cannot run under pytest there.
``fhir4ds/tests/test_web_snapshot_wheels.py`` wraps it for the regular pytest
run; keep ONE implementation here.

Exit status: 0 when every snapshot is self-consistent, 1 otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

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


def wheels_present(snapshot: Path) -> set[str]:
    """Wheel basenames in the two locations the deploy steps use."""
    names: set[str] = set()
    for sub in (snapshot, snapshot / "assets"):
        if sub.is_dir():
            names.update(p.name for p in sub.glob("fhir4ds_v2-*.whl"))
    return names


def check_snapshot(snapshot_rel: str) -> list[str]:
    """Problems found in one snapshot; empty when it is self-consistent."""
    snapshot = REPO_ROOT / snapshot_rel
    if not snapshot.is_dir():
        return [f"{snapshot_rel}: snapshot directory absent"]
    present = wheels_present(snapshot)
    problems: list[str] = []

    referenced: set[str] = set()
    missing: dict[str, list[str]] = {}
    for js in sorted(p for p in snapshot.rglob("*") if p.suffix in JS_SUFFIXES and "node_modules" not in p.parts):
        for version in WHEEL_REF.findall(js.read_text(errors="replace")):
            name = f"fhir4ds_v2-{version}-py3-none-any.whl"
            referenced.add(name)
            if name not in present:
                missing.setdefault(name, []).append(str(js.relative_to(snapshot)))
    for name, chunks in sorted(missing.items()):
        problems.append(
            f"{snapshot_rel}: worker bundle(s) reference a wheel that is not in the snapshot "
            f"(present: {sorted(present) or 'none'}). The app must be REBUILT, not just "
            f"given the new wheel: {name} <- {chunks}"
        )
    if not referenced:
        problems.append(f"{snapshot_rel}: no JS references an fhir4ds wheel; snapshot layout changed?")

    # Stale wheels beside the current one are harmless to the app but would let
    # a mismatch slip past the check above, so keep snapshots to one version.
    versions = sorted({WHEEL_REF.match(n).group(1) for n in present})
    if len(versions) > 1:
        problems.append(f"{snapshot_rel}: multiple wheel versions committed: {versions}")
    return problems


def main() -> int:
    problems = [p for rel in SNAPSHOT_DIRS for p in check_snapshot(rel)]
    if problems:
        print("browser snapshot / wheel consistency: FAIL")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(f"browser snapshot / wheel consistency: ok ({len(SNAPSHOT_DIRS)} snapshots)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
