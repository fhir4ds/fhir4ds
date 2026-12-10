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
"""

from __future__ import annotations

import importlib.util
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


def test_the_shipped_fhirpath_bundle_records_the_sdk_that_loads():
    """The manifest is the evidence: both bundles must name one SDK, and it must exist.

    A mixed toolchain is how the browser broke — one module built by 6.0.9 and the
    other by 3.1.71, both stamped for the same duckdb-wasm release.
    """
    module = _load_script()
    manifest = module.shipped_bundles.load_manifest()
    recorded = {(b.get("source") or {}).get("emsdk") for b in manifest["bundles"]}
    assert recorded == {"emsdk-3.1.71"}, recorded
    for name in recorded:
        assert (Path.home() / name / "upstream" / "emscripten" / "emcmake").exists(), name


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
