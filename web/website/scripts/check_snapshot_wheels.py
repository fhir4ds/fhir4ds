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

# Snapshots that ship a SQLQuery composer (the viewing room and the Cleanroom).
# Their wheel must carry the planner: an app rebuilt over an old wheel shows
# a composer that fails on every run (the 0.0.27 incident, inverted). The
# capability is required from the release that introduces it.
COMPOSER_SNAPSHOTS = {
    "web/website/static/viewing-room-app",
    "web/website/static/cql-cleanroom",
    "fhir4ds/devserver/static-cleanroom",
}
PLANNER_SINCE = (0, 0, 28)
PLANNER_MEMBER = "fhir4ds/sqlquery/runner.py"
PLANNER_EXPORTER = "fhir4ds/sqlquery/__init__.py"


def wheel_lacks_planner(wheel: Path) -> str | None:
    """Why `wheel` cannot compose, or None when it defines and exports the planner.

    Read with `zipfile` + `ast` only: this script runs in CI without the
    package installed, so it never imports the wheel it checks.
    """
    import ast
    import zipfile

    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        for member in (PLANNER_MEMBER, PLANNER_EXPORTER):
            if member not in names:
                return f"{wheel.name}: {member} missing"
        runner = ast.parse(zf.read(PLANNER_MEMBER).decode("utf-8"))
        exporter = ast.parse(zf.read(PLANNER_EXPORTER).decode("utf-8"))
    defined = any(
        isinstance(node, ast.FunctionDef) and node.name == "plan_sqlquery_parts" for node in runner.body
    )
    exported = any(
        isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
        and isinstance(node.value, (ast.List, ast.Tuple))
        and any(isinstance(e, ast.Constant) and e.value == "plan_sqlquery_parts" for e in node.value.elts)
        for node in exporter.body
    )
    if not defined:
        return f"{wheel.name}: plan_sqlquery_parts is not defined in {PLANNER_MEMBER}"
    if not exported:
        return f"{wheel.name}: plan_sqlquery_parts is not in __all__ ({PLANNER_EXPORTER})"
    return None


def planner_problems(snapshot_rel: str, present: set[str]) -> list[str]:
    """Composer snapshots must ship a wheel that can compose (from PLANNER_SINCE on)."""
    if snapshot_rel not in COMPOSER_SNAPSHOTS:
        return []
    problems: list[str] = []
    for sub in (REPO_ROOT / snapshot_rel, REPO_ROOT / snapshot_rel / "assets"):
        for wheel in sorted(sub.glob("fhir4ds_v2-*.whl")):
            match = WHEEL_REF.match(wheel.name)
            version = tuple(int(x) for x in match.group(1).split(".")) if match else (0, 0, 0)
            if version < PLANNER_SINCE:
                continue
            why = wheel_lacks_planner(wheel)
            if why:
                problems.append(f"{snapshot_rel}: the shipped wheel cannot compose — {why}")
    return problems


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
    problems.extend(planner_problems(snapshot_rel, present))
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
