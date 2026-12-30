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
        # A build of a supported release is not that release: DuckDB compares the
        # bundle's build tag against the whole string (QA-D10-004 / REV-C-003).
        ("2.0.1-dev1234", None),
        ("1.5.6-dev12", None),
        ("2.0.1rc1", None),
        ("2.0.1+local", None),
        ("01.5.6", None),
        (FORCED, None),
        ("", None),
    ],
)
def test_only_the_latest_patch_of_each_series_has_a_slot(version, suffix):
    assert native_slots.suffix_for(version) == suffix


@pytest.mark.parametrize(
    "version",
    ["1.5.5", "2.0.0", "1.5.7", "2.0.2", "1.6.0", "1.5.7.dev12", "2.0.1-dev1234", "1.5.6-dev12", "2.0.1rc1"],
)
def test_a_release_without_a_slot_is_an_error_by_default(version):
    assert native_slots.no_slot_outcome(version) == native_slots.NO_SLOT_ERROR


@pytest.mark.parametrize(
    "value, outcome",
    [
        ("1", native_slots.NO_SLOT_OVERRIDE),
        ("true", native_slots.NO_SLOT_OVERRIDE),
        ("TRUE", native_slots.NO_SLOT_OVERRIDE),
        ("yes", native_slots.NO_SLOT_OVERRIDE),
        ("on", native_slots.NO_SLOT_OVERRIDE),
        (" 1 ", native_slots.NO_SLOT_OVERRIDE),
        ("0", native_slots.NO_SLOT_ERROR),
        ("", native_slots.NO_SLOT_ERROR),
        ("false", native_slots.NO_SLOT_ERROR),
        ("no", native_slots.NO_SLOT_ERROR),
        ("off", native_slots.NO_SLOT_ERROR),
    ],
)
def test_the_override_is_opt_in(monkeypatch, value, outcome):
    monkeypatch.setenv(OVERRIDE, value)
    assert native_slots.no_slot_outcome("1.5.5") == outcome


def test_the_forced_python_switch_stays_silent(monkeypatch):
    """The test suite forces the Python engine through the ``duckdb.__version__``
    spoof; that is a deliberate switch and must never raise."""
    monkeypatch.delenv(OVERRIDE, raising=False)
    assert native_slots.no_slot_outcome(FORCED) == native_slots.NO_SLOT_SILENT


@pytest.mark.parametrize("version", ["", "not-a-version", "0.0.0", "v1.5.6", None])
def test_any_other_version_string_is_an_error(monkeypatch, version):
    """A stub, a dev build or an unparseable string has no bundled engine either;
    it must not slip back onto the silent Python path."""
    monkeypatch.delenv(OVERRIDE, raising=False)
    assert native_slots.no_slot_outcome(version) == native_slots.NO_SLOT_ERROR
    with pytest.raises(RuntimeError, match="no native engine for DuckDB"):
        native_slots.suffix_for(version)
        native_slots.resolve_no_matching_slot(logging.getLogger("t"), version, "t")


def test_require_cpp_refuses_the_forced_python_switch_with_its_own_message(monkeypatch):
    logger = logging.getLogger("t")
    monkeypatch.setenv("FHIR4DS_REQUIRE_CPP", "1")
    with pytest.raises(RuntimeError, match="FHIR4DS_REQUIRE_CPP=1 requires the native engine") as excinfo:
        native_slots.resolve_no_matching_slot(logger, FORCED, "t")
    # The forced switch is a test affordance: do not advertise an override for it.
    assert "run anyway" not in str(excinfo.value)


@pytest.mark.parametrize(
    "version", ["1.5.5", "2.0.0", "1.5.7", "2.0.1-dev1234", "1.5.6-dev12", "2.0.1rc1"]
)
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
    with pytest.raises(RuntimeError, match="FHIR4DS_REQUIRE_CPP=1 requires the native engine") as excinfo:
        fhir4ds.register(duckdb.connect(config={"allow_unsigned_extensions": True}))
    assert "1.5.5" in str(excinfo.value)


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


# DuckDB releases a resolver may meet. 1.5.x ships wheels for every supported
# Python; 2.0.x ships cp311+ only.
_CANDIDATES_15 = ["1.5.5", "1.5.6", "1.5.7"]
_CANDIDATES_20 = ["2.0.0", "2.0.1", "2.0.2"]


def _admitted(python_version: str, candidates: list[str]) -> set[str]:
    """The candidate DuckDB releases the BASE requirement admits for a Python
    version, as pip's resolver would see them (extras excluded)."""
    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    environment = {
        **default_environment(),
        "python_version": python_version,
        "python_full_version": f"{python_version}.0",
    }
    lines = (
        pathlib.Path(__file__).resolve().parents[2].joinpath("pyproject.toml").read_text().splitlines()
    )
    requirements = [
        Requirement(line.strip().strip('\",')) for line in lines if line.strip().startswith('"duckdb>=')
    ]
    assert len(requirements) == 4, requirements  # base 1.5 line, base 2.0 line, two extras
    active = [r for r in requirements[:2] if r.marker is not None and r.marker.evaluate(environment)]
    return {version for version in candidates if any(version in r.specifier for r in active)}


def test_python_3_10_resolves_to_1_5_6_and_rejects_1_5_5():
    """`pip install fhir4ds-v2 duckdb==1.5.5` must fail to resolve on 3.10, and
    a plain install must land on the bundled 1.5.6. The 2.0 line is not offered
    there (no 2.x wheels)."""
    assert _admitted("3.10", _CANDIDATES_15) == {"1.5.6", "1.5.7"}
    assert _admitted("3.10", _CANDIDATES_20) == set()


def test_the_1_5_line_relies_on_the_runtime_error_for_a_future_patch():
    """DECIDED (FHIR4-151): the 1.5 line is not capped at `<1.5.7`. A cap would
    make a future 1.5.7 uninstallable; the explicit runtime error plus
    FHIR4DS_ALLOW_PYTHON_FALLBACK lets that user keep running and says what to
    do. This pins that the only non-slot release the pin admits is that
    hypothetical next patch — nothing older slips back in."""
    open_tail = _admitted("3.10", _CANDIDATES_15) - set(native_slots.SUPPORTED_SLOTS)
    assert open_tail == {"1.5.7"}
    assert native_slots.no_slot_outcome("1.5.7") == native_slots.NO_SLOT_ERROR


@pytest.mark.parametrize("python_version", ["3.11", "3.12", "3.13"])
def test_modern_python_resolves_to_2_0_1_and_rejects_2_0_0(python_version):
    """`pip install fhir4ds-v2 duckdb==2.0.0` must fail to resolve on 3.11+, and
    a plain install must land on the bundled 2.0.1. The 1.5 line is not offered
    by the base requirement there (it is the `[duckdb1]` extra)."""
    assert _admitted(python_version, _CANDIDATES_20) == {"2.0.1"}
    assert _admitted(python_version, _CANDIDATES_15) == set()


def test_the_dqm_gate_does_not_swallow_the_no_slot_error(monkeypatch):
    """`BenchmarkDatabase` reports other registration failures and carries on.
    The no-slot error is a deliberate stop: printing it would put the DQM gate
    on the Python engine with only a log line to show for it."""
    pytest.importorskip("fhir4ds.dqm.tests.conformance.database")
    from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase

    monkeypatch.delenv("USE_CPP_EXTENSIONS", raising=False)
    monkeypatch.delenv(OVERRIDE, raising=False)
    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    monkeypatch.setattr(duckdb, "__version__", "1.5.5")
    with pytest.raises(RuntimeError, match="no native engine for DuckDB 1.5.5"):
        BenchmarkDatabase()
