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

It also looks at the OTHER committed wheel copies -- the apps' build-time
``public/`` sources and the bulk publisher SPA (``WHEEL_COPY_DIRS``) -- and
opens each of them as a zip, because every copy is downloaded by a browser:
a truncated copy at an uncovered path was the same dead-demo failure with a
different cause. ``uncovered_wheel_dirs`` fails the run when a committed copy
is not looked at by either check, so a new app cannot re-open that gap.

Exit status: 0 when every snapshot is self-consistent, 1 otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# The version the tree is releasing. Read from ``pyproject.toml`` rather than
# the installed package: the website CI job has no fhir4ds install, and
# ``main()`` must compare the committed snapshots with the tree it is checking.
# A snapshot that is internally consistent but one release behind is exactly the
# 0.0.18 / 0.0.27 dead-demo class one level up: the demo installs the previous
# release while every self-consistency check passes (v0.0.29 QA-D10-003).
_PYPROJECT = Path("pyproject.toml")


def current_package_version(root: Path | None = None) -> str | None:
    """The ``[project] version`` of this tree, or None when it cannot be read."""
    base = REPO_ROOT if root is None else root
    try:
        text = (base / _PYPROJECT).read_text(encoding="utf-8")
    except OSError:
        return None
    project = re.search(r"(?ms)^\[project\]\s+.*?^version\s*=\s*\"([^\"]+)\"", text)
    return project.group(1) if project else None


def release_version_problems(label: str, names: set[str], current: str | None) -> list[str]:
    """Problems for wheel names that are not the tree's release version.

    ``names`` are wheel basenames (``fhir4ds_v2-<x.y.z>-py3-none-any.whl``).
    A committed copy from an older release means the browser installs that
    release: the snapshot (or app ``public/`` dir) has to be REBUILT and
    re-copied, not merely tolerated because its JS agrees with itself.
    """
    if current is None:
        return []
    problems: list[str] = []
    for name in sorted(names):
        match = WHEEL_REF.match(name)
        if match is None:
            continue  # already reported as an unrecognisable name
        version = match.group(1)
        if version == current:
            continue
        older = tuple(int(x) for x in version.split(".")) < tuple(
            int(x) for x in current.split(".")
        )
        where = "predates" if older else "is ahead of"
        problems.append(
            f"{label}: committed wheel {name} {where} the release version "
            f"{current}: this surface would serve the {'previous' if older else 'wrong'} "
            f"release. Rebuild the app against the {current} wheel and re-copy it "
            f"(both the snapshot root and assets/); see the deploy steps in AGENTS.md."
        )
    return problems


# Every directory that is copied verbatim to a public web surface.
SNAPSHOT_DIRS = [
    "web/website/static/wasm-app",
    "web/website/static/cql-clinic-app",
    "web/website/static/viewing-room-app",
    "web/website/static/cql-cleanroom",
    "fhir4ds/devserver/static-cleanroom",
]

# Committed wheel copies that are NOT one of the SNAPSHOT_DIRS above: the apps'
# build-time sources (each app copies its own wheel into ``public/`` at build
# time) and the bulk publisher SPA, which serves its wheel as a static file.
# Every one of them is downloaded by a browser, so every one must be a valid
# wheel -- not merely present under a name (REV-P-004: 7 of the 15 committed
# copies were never looked at, and no copy outside the composer snapshots was
# ever opened as a zip).
WHEEL_COPY_DIRS = [
    "web/website/static/bulk-publisher-app",
    "web/cql-cleanroom/public",
    "web/cql-clinic/public",
    "web/viewing-room/public",
    "web/wasm-demo/public",
]

WHEEL_REQUIRED_MEMBER = "fhir4ds/__init__.py"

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


def wheel_copy_problems(wheel: Path, label: str) -> list[str]:
    """Why `wheel` is not a usable copy, or [].

    A copy is downloaded by a browser, so a truncated or mis-named file is a
    dead surface even when its name looks right: open it as a zip (stdlib only,
    central directory, so it stays fast on a 31 MB wheel) and require the
    package root to be inside.
    """
    import zipfile

    problems: list[str] = []
    if not WHEEL_REF.match(wheel.name):
        problems.append(
            f"{label}: {wheel.name} is not a recognisable wheel name "
            f"(expected fhir4ds_v2-<x.y.z>-py3-none-any.whl)"
        )
    if not zipfile.is_zipfile(wheel):
        problems.append(f"{label}: {wheel.name} is not a zip file (truncated or corrupt copy)")
        return problems
    with zipfile.ZipFile(wheel) as zf:
        if WHEEL_REQUIRED_MEMBER not in zf.namelist():
            problems.append(f"{label}: {wheel.name} has no {WHEEL_REQUIRED_MEMBER} member")
    return problems


def check_wheel_copy_dir(dir_rel: str) -> list[str]:
    """Problems in one committed wheel copy directory (bulk publisher, app public/)."""
    directory = REPO_ROOT / dir_rel
    if not directory.is_dir():
        return [f"{dir_rel}: wheel copy directory absent"]
    problems: list[str] = []
    wheels = sorted(directory.glob("fhir4ds_v2-*.whl"))
    if not wheels:
        problems.append(f"{dir_rel}: no fhir4ds wheel committed; the app cannot build/serve")
    for wheel in wheels:
        problems.extend(wheel_copy_problems(wheel, dir_rel))
    problems.extend(
        release_version_problems(
            dir_rel, {wheel.name for wheel in wheels}, current_package_version()
        )
    )
    return problems


def tracked_wheel_dirs() -> list[str] | None:
    """Directories holding a tracked ``fhir4ds_v2-*.whl``, or None when git cannot say.

    Coverage is defined over COMMITTED copies only: ``dist/`` and
    ``web/website/build/`` hold untracked build outputs of a local run, and
    flagging those would fail the guard on a developer machine that has just
    built an app.
    """
    import subprocess

    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", ":(glob)**/fhir4ds_v2-*.whl"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return sorted({str(Path(p).parent) for p in out.split("\0") if p.strip()})


def uncovered_wheel_dirs() -> list[str]:
    """Tracked copies on disk that no check above looks at.

    The coverage promise is the point of this function: the guard must name a
    directory it does not cover rather than quietly skip it.
    """
    covered: set[str] = set()
    for rel in SNAPSHOT_DIRS:
        covered.add(rel)
        covered.add(f"{rel}/assets")
    covered.update(WHEEL_COPY_DIRS)
    tracked = tracked_wheel_dirs()
    if tracked is None:
        return ["cannot list the committed wheel copies (git unavailable): coverage not verified"]
    return [
        f"{p}: a committed wheel copy that no check covers (add it to SNAPSHOT_DIRS or WHEEL_COPY_DIRS)"
        for p in tracked
        if p not in covered
    ]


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
    versions: set[str] = set()
    for name in sorted(present):
        match = WHEEL_REF.match(name)
        if match is None:
            problems.append(
                f"{snapshot_rel}: {name} is not a recognisable wheel name "
                f"(expected fhir4ds_v2-<x.y.z>-py3-none-any.whl)"
            )
            continue
        versions.add(match.group(1))
    if len(versions) > 1:
        problems.append(f"{snapshot_rel}: multiple wheel versions committed: {sorted(versions)}")

    # Every copy is installed by a browser, so every copy must be a real zip
    # with the package inside -- not only the composer snapshots' wheels.
    for sub in (snapshot, snapshot / "assets"):
        label = f"{snapshot_rel}/{sub.relative_to(snapshot).as_posix()}" if sub != snapshot else snapshot_rel
        for wheel in sorted(sub.glob("fhir4ds_v2-*.whl")):
            problems.extend(wheel_copy_problems(wheel, label))
    problems.extend(planner_problems(snapshot_rel, present))
    problems.extend(release_version_problems(snapshot_rel, present, current_package_version()))
    return problems


def main() -> int:
    problems = [p for rel in SNAPSHOT_DIRS for p in check_snapshot(rel)]
    problems.extend(p for rel in WHEEL_COPY_DIRS for p in check_wheel_copy_dir(rel))
    problems.extend(uncovered_wheel_dirs())
    if current_package_version() is None:
        # Without the tree's version the staleness comparison above silently
        # becomes a no-op, which is the failure mode this whole check exists to
        # prevent. Say so instead of reporting "ok".
        problems.append(
            "pyproject.toml: cannot read the [project] version, so the committed "
            "snapshots cannot be compared with the release being built"
        )
    if problems:
        print("browser snapshot / wheel consistency: FAIL")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(
        f"browser snapshot / wheel consistency: ok "
        f"({len(SNAPSHOT_DIRS)} snapshots, {len(WHEEL_COPY_DIRS)} wheel copy dirs)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
