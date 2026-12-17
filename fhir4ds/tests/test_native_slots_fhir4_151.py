"""FHIR4-151: DuckDB 1.5.6 and 2.0.1 are the only releases with a bundled
native engine; any other release is an explicit error with an override.

Before this, a DuckDB release with no matching bundle silently ran on the
(much slower) Python implementation. The error names the required versions and
the ``FHIR4DS_ALLOW_PYTHON_FALLBACK`` override, which runs on Python anyway
with a WARNING that says the override is active and the engine is slower.
"""

from __future__ import annotations

import json
import logging
import pathlib

import duckdb
import pytest

from fhir4ds import native_slots

FORCED = native_slots.FORCED_PYTHON_FALLBACK_VERSION
OVERRIDE = native_slots.ALLOW_PYTHON_FALLBACK_ENV


@pytest.mark.parametrize(
    "version, suffix",
    [
        ("1.5.6", ".duckdb156_extension"),
        ("2.0.1", ".duckdb201_extension"),
        ("1.5.5", None),  # dropped slot
        ("2.0.0", None),  # dropped slot
        ("1.5.7", None),  # a future patch of a supported series
        ("2.0.2", None),
        ("1.6.0", None),
        ("2.1.0", None),
        ("1.4.4", None),
        ("1.5", None),  # no patch: cannot be matched exactly
        (FORCED, None),
        ("", None),
    ],
)
def test_only_the_latest_patch_of_each_series_has_a_slot(version, suffix):
    assert native_slots.suffix_for(version) == suffix


@pytest.mark.parametrize("version", ["1.5.5", "2.0.0", "1.5.7", "2.0.2", "1.6.0", "1.5.7.dev12"])
def test_a_release_without_a_slot_is_an_error_by_default(version):
    assert native_slots.no_slot_outcome(version) == native_slots.NO_SLOT_ERROR


@pytest.mark.parametrize(
    "value, outcome",
    [
        ("1", native_slots.NO_SLOT_OVERRIDE),
        ("true", native_slots.NO_SLOT_OVERRIDE),
        ("0", native_slots.NO_SLOT_ERROR),
        ("", native_slots.NO_SLOT_ERROR),
    ],
)
def test_the_override_is_opt_in(monkeypatch, value, outcome):
    monkeypatch.setenv(OVERRIDE, value)
    assert native_slots.no_slot_outcome("1.5.5") == outcome


@pytest.mark.parametrize("version", [FORCED, "", "not-a-version"])
def test_the_forced_python_switch_and_unparseable_versions_stay_silent(monkeypatch, version):
    """The test suite forces the Python engine through the ``duckdb.__version__``
    spoof; that is a deliberate switch and must never raise. A string that is
    not a release triple names no requirement, so it stays silent as before."""
    monkeypatch.delenv(OVERRIDE, raising=False)
    assert native_slots.no_slot_outcome(version) == native_slots.NO_SLOT_SILENT


@pytest.mark.parametrize("version", ["1.5.5", "2.0.0", "1.5.7"])
def test_register_raises_naming_the_required_versions(monkeypatch, version):
    import fhir4ds

    monkeypatch.delenv(OVERRIDE, raising=False)
    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    monkeypatch.setattr(duckdb, "__version__", version)
    with pytest.raises(RuntimeError) as excinfo:
        fhir4ds.register(duckdb.connect(config={"allow_unsigned_extensions": True}))
    message = str(excinfo.value)
    assert f"DuckDB {version}" in message
    assert "1.5.6" in message and "2.0.1" in message
    assert OVERRIDE in message and "slower" in message


@pytest.mark.parametrize("version", ["1.5.5", "2.0.0"])
def test_the_override_runs_on_python_with_a_warning(monkeypatch, caplog, version):
    import fhir4ds

    monkeypatch.setattr(duckdb, "__version__", version)
    monkeypatch.setenv(OVERRIDE, "1")
    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    with caplog.at_level(logging.WARNING):
        result = fhir4ds.register(con)
    assert result == {"fhirpath_cpp": False, "cql_cpp": False}
    override_warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and OVERRIDE in record.getMessage()
    ]
    assert override_warnings, "the override must be visible at the default logging level"
    # One per engine: fhir4ds.register() loads FHIRPath and CQL separately.
    assert len(override_warnings) == 2, override_warnings
    for message in override_warnings:
        assert f"DuckDB {version}" in message and "slower" in message
    # ...and the Python engine really answers:
    assert con.execute("SELECT fhirpath_text('{\"resourceType\":\"Patient\",\"id\":\"1\"}', 'id')").fetchone()[0] == "1"


def test_require_cpp_is_not_satisfied_by_the_override(monkeypatch):
    import fhir4ds

    monkeypatch.setattr(duckdb, "__version__", "1.5.5")
    monkeypatch.setenv(OVERRIDE, "1")
    monkeypatch.setenv("FHIR4DS_REQUIRE_CPP", "1")
    with pytest.raises(RuntimeError, match="no native engine for DuckDB 1.5.5"):
        fhir4ds.register(duckdb.connect(config={"allow_unsigned_extensions": True}))


def test_the_dropped_bundles_are_not_shipped_and_the_manifest_agrees():
    repo = pathlib.Path(__file__).resolve().parents[1]
    manifest = json.loads((repo / "extension_bundles.json").read_text())["slots"]
    shipped = {(slot["extension"], slot["suffix"]) for slot in manifest}
    assert shipped == {
        (extension, suffix) for extension in ("fhirpath", "cql") for suffix in native_slots.SUPPORTED_SLOTS.values()
    }
    assert {slot["abi"] for slot in manifest} == set(native_slots.SUPPORTED_SLOTS)
    for extension in ("fhirpath", "cql"):
        directory = repo / extension / "duckdb" / "extensions"
        bundled = sorted(p.name for p in directory.glob(f"{extension}.*_extension"))
        assert bundled == sorted(f"{extension}{suffix}" for suffix in native_slots.SUPPORTED_SLOTS.values())
