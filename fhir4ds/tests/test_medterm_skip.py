"""FHIR4-153: tests that build the in-process medterm4ds engine must SKIP when
it cannot be built, instead of erroring at setup. On the CI runner medterm4ds
is installed but its terminology database is not (it needs a UMLS licence):
`RuntimeError: medterm4ds terminology database unavailable: UMLS API key
required to build lookup.duckdb`."""

from __future__ import annotations

import sys

import pytest

from fhir4ds.tests import medterm_skip


def test_skips_when_the_engine_cannot_be_built(monkeypatch):
    import fhir4ds.cql.terminology.in_process_adapter as adapter

    class _NoDatabase:
        def __init__(self, *args, **kwargs):
            raise adapter.TerminologyDatabaseUnavailable(
                "medterm4ds terminology database unavailable: UMLS API key required"
            )

    monkeypatch.setattr(adapter, "InProcessTerminologyEndpoint", _NoDatabase)
    with pytest.raises(pytest.skip.Exception, match="cannot be built here.*UMLS API key required"):
        medterm_skip.skip_unless_medterm4ds_engine()


def test_skips_when_medterm4ds_is_not_importable(monkeypatch):
    monkeypatch.setitem(sys.modules, "medterm4ds", None)
    with pytest.raises(pytest.skip.Exception):
        medterm_skip.skip_unless_medterm4ds_engine()


def test_does_not_skip_when_the_engine_builds(monkeypatch):
    import fhir4ds.cql.terminology.in_process_adapter as adapter

    class _Builds:
        built = 0

        def __init__(self, *args, **kwargs):
            _Builds.built += 1

    monkeypatch.setattr(adapter, "InProcessTerminologyEndpoint", _Builds)
    medterm_skip.skip_unless_medterm4ds_engine()  # no exception
    assert _Builds.built == 1


def test_the_decorator_skips_the_whole_test_before_it_runs(monkeypatch):
    import fhir4ds.cql.terminology.in_process_adapter as adapter

    class _NoDatabase:
        def __init__(self, *args, **kwargs):
            raise adapter.TerminologyDatabaseUnavailable("database unavailable")

    monkeypatch.setattr(adapter, "InProcessTerminologyEndpoint", _NoDatabase)
    ran = []

    @medterm_skip.needs_medterm4ds_engine
    def _test():
        ran.append(True)

    with pytest.raises(pytest.skip.Exception):
        _test()
    assert ran == []


def test_any_other_engine_failure_is_still_an_error(monkeypatch):
    """A broken engine must fail the test. Only the database condition skips."""
    import fhir4ds.cql.terminology.in_process_adapter as adapter

    class _Broken:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("index corrupted")

    monkeypatch.setattr(adapter, "InProcessTerminologyEndpoint", _Broken)
    with pytest.raises(RuntimeError, match="index corrupted"):
        medterm_skip.skip_unless_medterm4ds_engine()


def test_the_adapter_raises_its_own_type_for_a_missing_database(monkeypatch):
    """The guard keys on a typed exception the adapter itself raises."""
    import medterm4ds

    import fhir4ds.cql.terminology.in_process_adapter as adapter

    def _connect(*args, **kwargs):
        raise RuntimeError("UMLS API key required to build lookup.duckdb.")

    monkeypatch.setattr(medterm4ds, "connect", _connect)
    with pytest.raises(adapter.TerminologyDatabaseUnavailable, match="FHIR4DS_TERMINOLOGY_DB") as exc:
        adapter.InProcessTerminologyEndpoint()
    assert isinstance(exc.value, RuntimeError)
