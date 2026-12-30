"""`scripts/build_wasm_extensions.py` must build with the SDK the shipped bundle used.

Found in the v0.0.29 release loop (QA wave 1). ``emsdk_root()`` took "the newest
``~/emsdk*``", and ``~/emsdk-6.0.9`` sorts above ``~/emsdk-3.1.71`` — so a rebuild
silently produced a wasm module that duckdb-wasm 1.5.5 could not LOAD. Nothing in
the build failed: the module linked, installed to all fourteen manifest paths and
matched the manifest's sha256. The damage showed up only in the browser, as Tier B
reporting **1001 parity gaps** for ``fhirpath_*`` functions that had simply
disappeared because the extension never loaded.

The SDK recorded in ``wasm_extension_bundles.json`` is the one the shipped bundle
was built with, i.e. the one known to load, so it outranks the ``$HOME`` glob. An
explicit ``$EMSDK`` still wins: a human overriding the toolchain on purpose is a
decision, a newer directory appearing in ``$HOME`` is not.

CI coverage (FHIR4-150): nothing in ``.github/workflows`` runs ``fhir4ds/tests``.
It is in ``pyproject.toml``'s ``testpaths``, but every CI job passes an explicit
path list, so this file only runs on a developer machine. That is how a stale
expectation sat red on ``dev`` without CI noticing. This module is therefore kept
machine-independent on purpose: it asserts what the manifest RECORDS, never that
an SDK is installed in ``$HOME`` (``emsdk_root`` probes that at build time and
raises there).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "build_wasm_extensions.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("build_wasm_extensions", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def _fake_sdk(root: Path, name: str) -> Path:
    """A directory that passes the SDK probe (``upstream/emscripten/emcmake``)."""
    sdk = root / name
    (sdk / "upstream" / "emscripten").mkdir(parents=True, exist_ok=True)
    (sdk / "upstream" / "emscripten" / "emcmake").write_text("#!/bin/sh\n", encoding="utf-8")
    return sdk


def test_the_recorded_sdk_outranks_a_newer_one_in_home(tmp_path, monkeypatch):
    """The defect itself: 6.0.9 sorts above 3.1.71, and newest used to win."""
    module = _load_script()
    monkeypatch.delenv("EMSDK", raising=False)
    monkeypatch.setattr(module.Path, "home", staticmethod(lambda: tmp_path))
    _fake_sdk(tmp_path, "emsdk-3.1.71")
    newer = _fake_sdk(tmp_path, "emsdk-6.0.9")

    bundle = {"extension": "fhirpath", "source": {"emsdk": "emsdk-3.1.71"}}
    assert module.emsdk_root(bundle).name == "emsdk-3.1.71"
    # …and the glob alone would have picked the one that does not load in the browser.
    assert max(tmp_path.glob("emsdk*"), key=lambda p: p.name) == newer


def test_an_explicit_emsdk_wins_over_the_recorded_one(tmp_path, monkeypatch):
    module = _load_script()
    monkeypatch.setattr(module.Path, "home", staticmethod(lambda: tmp_path))
    _fake_sdk(tmp_path, "emsdk-3.1.71")
    chosen = _fake_sdk(tmp_path, "emsdk-9.9.9")
    monkeypatch.setenv("EMSDK", str(chosen))

    bundle = {"extension": "fhirpath", "source": {"emsdk": "emsdk-3.1.71"}}
    assert module.emsdk_root(bundle) == chosen


def test_a_bundle_without_provenance_falls_back_to_the_newest(tmp_path, monkeypatch):
    """A first build has no recorded SDK to trust, so the glob is the only answer."""
    module = _load_script()
    monkeypatch.delenv("EMSDK", raising=False)
    monkeypatch.setattr(module.Path, "home", staticmethod(lambda: tmp_path))
    _fake_sdk(tmp_path, "emsdk-3.1.71")
    _fake_sdk(tmp_path, "emsdk-6.0.9")

    assert module.emsdk_root({"extension": "fhirpath", "source": None}).name == "emsdk-6.0.9"
    assert module.emsdk_root(None).name == "emsdk-6.0.9"


def test_a_recorded_sdk_that_is_absent_falls_through(tmp_path, monkeypatch):
    """Provenance names a directory that was removed: build with what exists, do not crash."""
    module = _load_script()
    monkeypatch.delenv("EMSDK", raising=False)
    monkeypatch.setattr(module.Path, "home", staticmethod(lambda: tmp_path))
    _fake_sdk(tmp_path, "emsdk-6.0.9")

    bundle = {"extension": "fhirpath", "source": {"emsdk": "emsdk-3.1.71"}}
    assert module.emsdk_root(bundle).name == "emsdk-6.0.9"


def recorded_sdks(manifest: dict) -> dict[str, str | None]:
    """``{extension: source.emsdk}`` for every bundle the manifest names."""
    return {b["extension"]: (b.get("source") or {}).get("emsdk") for b in manifest["bundles"]}


def test_the_shipped_bundles_record_one_sdk():
    """The manifest is the evidence: every bundle names an SDK, and all name the SAME one.

    A mixed toolchain is how the browser broke — one module built by 6.0.9 and the
    other by 3.1.71, both stamped for the same duckdb-wasm release.

    WHICH SDK is deliberately not pinned here. It is a property of the duckdb-wasm
    release the bundles target, not of the build script: 3.1.71 was the SDK that
    loaded for duckdb-wasm 1.5.5 (v0.0.29), and the move to 1.33.1-dev129.0 /
    ABI 2.0.1 (commit 166c445630a) rebuilt both bundles with 6.0.9. A literal
    version in this test goes stale on every such move, and a stale expectation
    invites "fixing" the manifest to match the test instead of the reverse.
    """
    module = _load_script()
    recorded = recorded_sdks(module.shipped_bundles.load_manifest())

    assert recorded, "the manifest names no bundles"
    assert all(recorded.values()), recorded
    assert set(recorded.values()) == {next(iter(recorded.values()))}, recorded


def test_a_manifest_whose_bundles_record_different_sdks_is_rejected(tmp_path):
    """The guard must still catch a mixed toolchain (FHIR4-150).

    One bundle's SDK is changed in a COPY of the real manifest and the same
    uniformity assertion is applied to it through the same loader, so the
    negative case is demonstrated rather than assumed.
    """
    module = _load_script()
    shipped = module.shipped_bundles.load_manifest()
    mixed = copy.deepcopy(shipped)
    assert len(mixed["bundles"]) >= 2, "needs two bundles to disagree"
    mixed["bundles"][0]["source"]["emsdk"] = "emsdk-0.0.0-mixed"
    tampered = tmp_path / "wasm_extension_bundles.json"
    tampered.write_text(json.dumps(mixed), encoding="utf-8")

    recorded = recorded_sdks(module.shipped_bundles.load_manifest(tampered))
    assert len(set(recorded.values())) == 2, recorded  # the fixture really disagrees
    with pytest.raises(AssertionError):
        assert set(recorded.values()) == {next(iter(recorded.values()))}


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
