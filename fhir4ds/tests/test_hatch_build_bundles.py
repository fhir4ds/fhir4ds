"""The wheel takes only the committed extension bundles (QA-D10-001, v0.0.31).

``hatch_build.py`` used to prefer a compiler output under
``extensions/<name>/build/release/repository/`` (or ``DUCKDB_*_EXT``) over the committed
bundle and copy it onto the tracked slot path. A stale build-tree binary then shipped in
the wheel and the release tree was modified by the build. Now the build reads the slot
manifest and nothing else, and never writes into the tree.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from fhir4ds import native_slots

hatchling = pytest.importorskip("hatchling")  # a build dependency; absent in a runtime env

REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLE_MANIFEST = REPO_ROOT / "fhir4ds" / "extension_bundles.json"


def _load_hook_module():
    spec = importlib.util.spec_from_file_location("fhir4ds_hatch_build", REPO_ROOT / "hatch_build.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _App:
    """The slice of the Hatch application the hook uses."""

    def __init__(self) -> None:
        self.info: list[str] = []
        self.warnings: list[str] = []

    def display_info(self, message: str) -> None:
        self.info.append(message)

    def display_warning(self, message: str) -> None:
        self.warnings.append(message)


def _run_hook(module, root: Path, build_data: dict) -> _App:
    app = _App()
    hook = module.CustomBuildHook(str(root), {}, None, None, "", "wheel", app)
    hook.initialize("standard", build_data)
    return app


def _digest(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def _fake_tree(tmp_path: Path, module) -> Path:
    """A checkout holding a committed bundle per slot, plus a stale build-tree binary
    and a legacy-layout binary for every slot."""
    root = tmp_path / "src"
    (root / "fhir4ds").mkdir(parents=True)
    shutil.copy(BUNDLE_MANIFEST, root / "fhir4ds" / "extension_bundles.json")
    for relative in module.committed_bundles(root):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"committed-bundle:" + relative.name.encode())
    for extension in module.BUNDLE_DIRS:
        name = f"{extension}.duckdb_extension"
        stale = root / "extensions" / extension / "build" / "release" / "repository"
        for abi in ("v1.5.6", "v2.0.1"):
            for platform in ("linux_amd64", "osx_arm64"):
                p = stale / abi / platform / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"stale-build-tree")
        legacy = root / f"duckdb-{extension}-cpp" / "build" / "release" / "repository" / "v2.0.1" / "linux_amd64" / name
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"legacy-layout")
    return root


def test_the_hook_ships_exactly_the_manifest_slots_from_their_committed_paths():
    module = _load_hook_module()
    committed = module.committed_bundles(REPO_ROOT)
    tracked = {
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / "fhir4ds").glob("*/duckdb/extensions/*.duckdb*_extension")
    }
    assert sorted(p.as_posix() for p in committed) == sorted(tracked)
    # Every slot of every manifest extension, under its committed name.
    assert sorted(Path(p).name for p in committed) == sorted(
        f"{slot['extension']}{slot['suffix']}"
        for slot in json.loads(BUNDLE_MANIFEST.read_text())["slots"]
    )
    # ... and the runtime loader asks for exactly those names.
    assert {Path(p).suffix for p in committed} == set(native_slots.SUPPORTED_SLOTS.values())
    assert all((REPO_ROOT / p).is_file() for p in committed)


def test_a_stale_build_tree_binary_never_reaches_the_build_and_the_tree_is_untouched(tmp_path, monkeypatch):
    module = _load_hook_module()
    root = _fake_tree(tmp_path, module)
    before = {p: _digest(p) for p in root.rglob("*") if p.is_file()}
    # Every override the old hook honoured, all pointing at something else.
    for name in ("DUCKDB_FHIRPATH_EXT", "DUCKDB_CQL_EXT", "DUCKDB_FHIRPATH_EXT2", "DUCKDB_CQL_EXT2"):
        monkeypatch.setenv(name, str(tmp_path / "override.duckdb_extension"))
    (tmp_path / "override.duckdb_extension").write_bytes(b"override")

    build_data: dict = {}
    app = _run_hook(module, root, build_data)

    assert sorted(build_data["artifacts"]) == sorted(p.as_posix() for p in module.committed_bundles(root))
    assert app.warnings == []
    after = {p: _digest(p) for p in root.rglob("*") if p.is_file()}
    assert after == before, "the build modified a tracked path"
    assert not (root / "fhir4ds" / "fhirpath" / "duckdb" / "extensions" / "fhirpath.duckdb_extension").exists()


def test_a_missing_committed_bundle_is_announced_and_not_replaced(tmp_path):
    module = _load_hook_module()
    root = _fake_tree(tmp_path, module)
    missing = module.committed_bundles(root)[0]
    (root / missing).unlink()

    build_data: dict = {}
    app = _run_hook(module, root, build_data)

    assert missing.as_posix() in build_data["artifacts"]
    assert not (root / missing).exists()
    assert len(app.warnings) == 1 and missing.as_posix() in app.warnings[0]
    assert "FHIR4DS_ALLOW_PYTHON_FALLBACK" in app.warnings[0]


def test_an_unknown_manifest_slot_is_refused_rather_than_skipped(tmp_path):
    """A new extension in the manifest must be given a bundle directory in the hook;
    the build must not quietly ship a wheel without it."""
    module = _load_hook_module()
    root = _fake_tree(tmp_path, module)
    manifest_path = root / module.SLOT_MANIFEST
    manifest = json.loads(manifest_path.read_text())
    manifest["slots"].append({"extension": "newext", "abi": "1.5.6", "suffix": ".duckdb156_extension"})
    manifest_path.write_text(json.dumps(manifest))

    with pytest.raises(KeyError, match="newext"):
        _run_hook(module, root, {})
