"""T9 + T10: every deployed snapshot is ONE DuckDB release, with ONE session setting.

WHY THIS EXISTS (PR #57, December 2026). The wasm side modules are installed
into every directory the manifest lists. A rebuild of those modules overwrote
the copies inside four COMMITTED snapshots (the cleanroom, the devserver
cleanroom, the clinic and the viewing room) whose engine and JavaScript were
still the 1.5.5 build, and a fifth (the Bulk Publish demo) was pointed at
engine files that were never shipped. Each of those pages was broken as
committed. No gate could see it: T7 compares each side module with its SOURCE
copy, so a mixed set is green there.

T9  in every snapshot that ships an engine, the engine, every side module and
    the JavaScript are the SAME DuckDB release — the one the wasm manifest
    names — and the engine files the source asks for are present.
T10 the session settings DuckDB 2.0 made necessary come from ONE module; no app
    carries its own copy, and every connection applies them.

How a release is READ from a binary: DuckDB embeds its own version as a
NUL-delimited ``vX.Y.Z`` string. The engines also embed many third-party
``vX.Y.Z`` strings and a table of OLDER storage versions, so neither "any
version string" nor "the highest string in the file" identifies the engine. The
set of DuckDB releases this repo knows is exactly the ABIs of its bundle slots
(``fhir4ds/extension_bundles.json``) plus the wasm manifest's ``duckdb_abi``; a
binary's release is the highest of THOSE it contains. A binary naming none of
them is a violation, never a pass.

Observations are ``gap kind -> sorted targets``, as T7 reports file-level kinds.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import shipped_bundles
from .reference_bundle import REPO_ROOT

#: The parts of a snapshot its engine files live in; the snapshot root is what precedes them.
_SNAPSHOT_PARTS = ("assets", "extensions", "workers")
_SIDE_FILE = re.compile(r"^(cql|fhirpath)\.duckdb_extension\.wasm$")
#: A NUL-delimited release string, the way DuckDB writes its own version.
_RELEASE_TOKEN = re.compile(rb"\x00v(\d+\.\d+\.\d+)\x00")
#: Engine file names from before the 2.0.1 build; a snapshot's JavaScript must not name them.
_OLD_ENGINE_NAMES = ("duckdb-eh", "duckdb-browser-eh", "duckdb-node-eh")
_SESSION_SETTING = "error_on_division_by_zero"
_SESSION_HELPER = "applyCqlSessionSettings("
_EXTENSION_LOAD = "LOAD '"
_KNOWN_RELEASES_FILE = "fhir4ds/extension_bundles.json"
#: The two shared sources of the session settings (TypeScript for the bundled apps, plain JS for Node scripts).
_SESSION_SOURCES = ("web/shared/duckdbSession.ts", "web/shared/duckdbSessionPlain.mjs")
#: Every file that opens a duckdb-wasm connection in the apps.
_CONNECTION_FILES = (
    "web/wasm-demo/src/lib/duckdb-wasm.ts",
    "web/cql-cleanroom/src/lib/duckdb-wasm.ts",
    "web/cql-clinic/src/lib/duckdb-wasm.ts",
    "web/viewing-room/src/lib/duckdb-wasm.ts",
    "web/website/src/components/BulkPublishDemo/lib/duckdb-wasm.ts",
    "web/wasm-demo/src/test-extensions.ts",
)
_SESSION_STATEMENT = re.compile(r"SET lambda_syntax='[^']+'; SET error_on_division_by_zero=\w+;")


def _version_key(release: str) -> tuple[int, int, int]:
    major, minor, patch = release.lstrip("v").split(".")
    return int(major), int(minor), int(patch)


def known_releases(repo_root: Path = REPO_ROOT) -> frozenset[str]:
    """Every DuckDB release this repo builds bundles for, as ``vX.Y.Z``."""
    slots = json.loads((repo_root / _KNOWN_RELEASES_FILE).read_text())["slots"]
    releases = {"v" + slot["abi"] for slot in slots}
    releases.add("v" + shipped_bundles.load_manifest()["duckdb_abi"])
    return frozenset(releases)


def release_of(path: Path, known: frozenset[str]) -> str | None:
    """The DuckDB release a wasm binary (engine or side module) was built for.

    The highest KNOWN release the binary contains. None when it names none.
    """
    found = {"v" + m.group(1).decode() for m in _RELEASE_TOKEN.finditer(path.read_bytes())}
    found &= known
    return max(found, key=_version_key) if found else None


def snapshot_roots(manifest: dict) -> dict[str, list[str]]:
    """``snapshot root -> the manifest's install directories inside it``."""
    roots: dict[str, list[str]] = {}
    for bundle in manifest["bundles"]:
        for install in bundle.get("install", []):
            parts = install.split("/")
            cut = next((i for i, part in enumerate(parts) if part in _SNAPSHOT_PARTS), None)
            root = "/".join(parts[:cut]) if cut is not None else "/".join(parts[:-1])
            roots.setdefault(root, []).append(install)
    return roots


def _tracked_files(repo_root: Path, suffixes: tuple[str, ...], within: tuple[str, ...]) -> list[Path]:
    """Existing files git tracks under any of ``within`` whose name ends with one of ``suffixes``.

    Scoped to git-tracked files for the reason T7 is (a developer's uncommitted
    build output is not shipped); a filesystem walk that skips build output is
    the fallback for a tree without git, an installed wheel, where everything
    present is shipped by definition.
    """
    tracked = shipped_bundles._git_tracked_paths(repo_root)
    found: list[Path] = []
    if tracked is not None:
        for rel in tracked:
            if rel.endswith(suffixes) and any(rel == w or rel.startswith(w + "/") for w in within):
                path = repo_root / rel
                if path.exists():
                    found.append(path)
        return found
    for scan in within:
        base = repo_root / scan
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if (
                path.is_file()
                and path.name.endswith(suffixes)
                and not shipped_bundles.SKIP_DIRS & set(path.relative_to(repo_root).parts)
            ):
                found.append(path)
    return found


def session_constants(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    """The string constants of the shared session module (``web/shared/duckdbSession.ts``)."""
    path = repo_root / _SESSION_SOURCES[0]
    if not path.exists():
        return {}
    text = path.read_text()
    return dict(re.findall(r'^export const ([A-Z_]+) =\s*"([^"]+)";', text, re.MULTILINE))


def observe_snapshots(manifest: dict | None = None, repo_root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """T9: ``gap kind -> sorted targets``. Empty means every snapshot is one DuckDB release."""
    manifest = manifest or shipped_bundles.load_manifest()
    known = known_releases(repo_root)
    current = "v" + manifest["duckdb_abi"]
    observed: dict[str, list[str]] = {
        "SNAPSHOT_RELEASE_UNKNOWN": [],
        "SNAPSHOT_STALE_ENGINE": [],
        "SNAPSHOT_ENGINE_DRIFT": [],
        "SNAPSHOT_MIXED_RELEASE": [],
        "SNAPSHOT_STALE_JAVASCRIPT": [],
        "SNAPSHOT_WITHOUT_SESSION_SETTINGS": [],
        "SNAPSHOT_ENGINE_FILES_MISSING": [],
    }

    def rel(path: Path) -> str:
        return path.relative_to(repo_root).as_posix()

    binaries = _tracked_files(repo_root, (".wasm",), shipped_bundles.SCAN_ROOTS)
    engines = [p for p in binaries if not _SIDE_FILE.match(p.name)]
    side_modules = [p for p in binaries if _SIDE_FILE.match(p.name)]

    # Every engine in the tree is the current release, and they are all the same file.
    engine_release: dict[str, str | None] = {}
    digests: dict[str, str] = {}
    for engine in engines:
        release = release_of(engine, known)
        engine_release[rel(engine)] = release
        if release is None:
            observed["SNAPSHOT_RELEASE_UNKNOWN"].append(rel(engine))
        elif release != current:
            observed["SNAPSHOT_STALE_ENGINE"].append(
                f"{rel(engine)} is {release}; the manifest says {current}"
            )
        else:
            digests[rel(engine)] = shipped_bundles.sha256_of(engine)
    if len(set(digests.values())) > 1:
        observed["SNAPSHOT_ENGINE_DRIFT"].append(
            "engines that all claim the current release but differ byte for byte: "
            + ", ".join(sorted(digests))
        )

    constants = session_constants(repo_root)
    for root, installs in sorted(snapshot_roots(manifest).items()):
        inside = [p for p in engines if rel(p) == root or rel(p).startswith(root + "/")]
        release = next((engine_release[rel(p)] for p in inside if engine_release[rel(p)]), None)
        for side in side_modules:
            if not any(rel(side) == i or rel(side).startswith(i + "/") for i in installs):
                continue
            side_release = release_of(side, known)
            if side_release is None:
                observed["SNAPSHOT_RELEASE_UNKNOWN"].append(rel(side))
            elif release is not None and side_release != release:
                observed["SNAPSHOT_MIXED_RELEASE"].append(
                    f"{rel(side)} is built for {side_release}; the engine in {root} is {release}"
                )
        # A directory that is deployed BY HAND must hold the engine files the source asks for.
        for install in (i for i in installs if i.endswith("/workers")):
            for name in ("DUCKDB_WASM_CORE_FILENAME", "DUCKDB_WASM_WORKER_FILENAME"):
                filename = constants.get(name)
                if filename and not (repo_root / install / filename).exists():
                    observed["SNAPSHOT_ENGINE_FILES_MISSING"].append(f"{install}/{filename}")
        if release is None or _version_key(release) < (2, 0, 0):
            continue
        pages = _tracked_files(repo_root, (".js", ".html"), (root,))
        for page in pages:
            if any(old in page.read_text(errors="replace") for old in _OLD_ENGINE_NAMES):
                observed["SNAPSHOT_STALE_JAVASCRIPT"].append(rel(page))
        # An app snapshot (it has an index.html) must carry the 2.x session settings in its own bundle.
        if any(p.name == "index.html" for p in pages) and not any(
            _SESSION_SETTING in p.read_text(errors="replace") for p in pages
        ):
            observed["SNAPSHOT_WITHOUT_SESSION_SETTINGS"].append(root)
    return {kind: sorted(set(targets)) for kind, targets in observed.items() if targets}


#: The browser catalog the reference bundle is checked against (T1, T8) records the core it was captured on.
_BROWSER_CATALOG = "fhir4ds/operations/tests/wasm_parity/browser_catalog.json"
_LOCK_ENTRY = "node_modules/@duckdb/duckdb-wasm"


def observe_pins(manifest: dict | None = None, repo_root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """T11: every lockfile installs the core the wasm manifest names, and the browser catalog was
    captured on it.

    T7 ties the five ``package.json`` pins to the manifest; a lockfile is what actually
    installs, and the catalog is what the reference bundle is compared with. The version was
    hand-copied into all of them (PR #57 review, PR57B-REV-005).
    """
    manifest = manifest or shipped_bundles.load_manifest()
    pinned = manifest["duckdb_wasm_version"]
    observed: list[str] = []
    catalog = repo_root / _BROWSER_CATALOG
    if catalog.exists():
        found = json.loads(catalog.read_text()).get("duckdb_wasm_version")
        if found != pinned:
            observed.append(f"{_BROWSER_CATALOG} records {found}; the manifest says {pinned}")
    for package in sorted((repo_root / "web").glob("*/package.json")):
        # Only an app that declares the dependency is judged (web/dev-server does not use it).
        declared = json.loads(package.read_text()).get("dependencies", {}).get("@duckdb/duckdb-wasm")
        lock = package.with_name("package-lock.json")
        if declared is None or not lock.exists():
            continue
        entries = json.loads(lock.read_text())["packages"]
        found = (entries.get(_LOCK_ENTRY) or {}).get("version")
        root = (entries.get("") or {}).get("dependencies", {}).get("@duckdb/duckdb-wasm")
        if found != pinned or root != pinned:
            observed.append(
                f"{lock.relative_to(repo_root).as_posix()} installs {found} (declares {root}); "
                f"the manifest says {pinned}"
            )
    return {"DUCKDB_WASM_PIN_DRIFT": observed}


def observe_session_settings(repo_root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """T10: the session settings have ONE source and every connection applies them."""
    observed: dict[str, list[str]] = {
        "SESSION_SETTINGS_TWINS_DISAGREE": [],
        "SESSION_SETTINGS_FORKED": [],
        "SESSION_SETTINGS_MISSING": [],
    }
    statements: dict[str, str] = {}
    for name in _SESSION_SOURCES:
        path = repo_root / name
        found = _SESSION_STATEMENT.findall(path.read_text()) if path.exists() else []
        if len(found) != 1:
            observed["SESSION_SETTINGS_MISSING"].append(f"{name}: expected exactly one session statement")
        else:
            statements[name] = found[0]
    if len(set(statements.values())) > 1:
        observed["SESSION_SETTINGS_TWINS_DISAGREE"].append(
            "; ".join(f"{n} has {s}" for n, s in sorted(statements.items()))
        )

    sources = _tracked_files(repo_root, (".ts", ".tsx", ".js", ".mjs", ".cjs"), ("web",))
    for path in sources:
        rel = path.relative_to(repo_root).as_posix()
        if rel in _SESSION_SOURCES or rel.startswith("web/website/static/"):
            continue
        if _SESSION_STATEMENT.search(path.read_text(errors="replace")):
            observed["SESSION_SETTINGS_FORKED"].append(rel)

    for name in _CONNECTION_FILES:
        path = repo_root / name
        if not path.exists():
            observed["SESSION_SETTINGS_MISSING"].append(f"{name}: file missing")
            continue
        text = path.read_text()
        connect = text.find(".connect()")
        helper = text.find(_SESSION_HELPER)
        if connect < 0 or helper < connect:
            observed["SESSION_SETTINGS_MISSING"].append(f"{name}: no applyCqlSessionSettings after connect()")
            continue
        first_load = text.find(_EXTENSION_LOAD, helper)
        if first_load < 0:
            # the helper must also precede any extension load that was written before it
            first_load = text.find(_EXTENSION_LOAD)
        if 0 <= first_load < helper:
            observed["SESSION_SETTINGS_MISSING"].append(
                f"{name}: an extension is loaded before the session settings are applied"
            )
    return observed
