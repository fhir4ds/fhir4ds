"""v0.0.31 Domain 12: both transports answer the same way for a truncated
expansion, a refused search and a malformed database path (QA-D12-001..008)."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import duckdb
import pytest

from fhir4ds.cql.terminology.errors import TerminologyCapabilityError
from fhir4ds.cql.terminology.http_adapter import HTTPTerminologyEndpoint
from fhir4ds.cql.terminology.in_process_adapter import (
    InProcessTerminologyEndpoint,
    TerminologyDatabaseUnavailable,
)

from .test_http_adapter import _expand_payload, _MockClient, _MockResponse
from .test_in_process_adapter import (
    _install_medterm4ds_stub,
    _install_search_service_stub,
)

TOO_COSTLY = "http://hl7.org/fhir/StructureDefinition/valueset-toocostly"
_URL = "http://snomed.info/sct/73211009?fhir_vs=isa"


def _contains(n: int) -> list[dict]:
    return [{"system": "http://snomed.info/sct", "code": str(i)} for i in range(n)]


def _http() -> HTTPTerminologyEndpoint:
    return HTTPTerminologyEndpoint("http://localhost:8001/fhir", breaker_threshold=3)


def _in_process(monkeypatch) -> tuple[InProcessTerminologyEndpoint, MagicMock]:
    _install_medterm4ds_stub(monkeypatch)
    adapter = InProcessTerminologyEndpoint(breaker_threshold=3)
    return adapter, sys.modules["medterm4ds.apps.fhir_api"]


class TestATruncatedExpansionSaysSo:
    """QA-D12-001: the extension was never read; both adapters returned a
    strict subset that membership resolution treated as the whole ValueSet."""

    def test_http_too_costly_extension_is_logged_and_counted(self, caplog):
        payload = _expand_payload(_contains(3))
        payload["expansion"]["extension"] = [
            {"url": TOO_COSTLY, "valueString": "depth-limited at 5"}
        ]
        adapter = _http()
        with patch.object(adapter, "_client", return_value=_MockClient(_MockResponse(payload), [])):
            refs = adapter.expand(_URL)
        assert len(refs) == 3  # the codes are still answered
        assert adapter.truncated_expansion_count == 1
        assert adapter.last_expansion_truncated == "too costly: depth-limited at 5"
        assert "INCOMPLETE" in caplog.text and "depth-limited at 5" in caplog.text
        assert adapter.degradation_report() == {
            "endpoint_errors": 0,
            "first_endpoint_error": None,
        }

    def test_http_total_above_contains_is_a_truncation(self):
        payload = _expand_payload(_contains(1000))
        payload["expansion"]["total"] = 73000
        adapter = _http()
        with patch.object(adapter, "_client", return_value=_MockClient(_MockResponse(payload), [])):
            adapter.expand(_URL)
        assert adapter.truncated_expansion_count == 1
        assert adapter.last_expansion_truncated == "count-limited: 1000 of 73000 codes returned"

    def test_http_a_complete_expansion_resets_the_flag(self):
        payload = _expand_payload(_contains(2))
        adapter = _http()
        adapter.last_expansion_truncated = "stale"
        with patch.object(adapter, "_client", return_value=_MockClient(_MockResponse(payload), [])):
            adapter.expand(_URL)
        assert adapter.last_expansion_truncated is None
        assert adapter.truncated_expansion_count == 0

    def test_in_process_depth_cap_is_not_dropped(self, monkeypatch, caplog):
        adapter, fhir_api = _in_process(monkeypatch)
        fhir_api.expand_intensional_value_set = MagicMock(
            return_value=([{"system": "SNOMEDCT_US", "code": str(i)} for i in range(748)], True)
        )
        refs = adapter.expand_intensional({"resourceType": "ValueSet", "url": "urn:vs:1"})
        assert len(refs) == 748
        assert adapter.truncated_expansion_count == 1
        assert "depth-limited" in adapter.last_expansion_truncated
        assert "INCOMPLETE" in caplog.text

    def test_in_process_slices_to_the_count_like_the_fhir_handler(self, monkeypatch):
        """QA-D12-002: 1002 in-process against 1000 over HTTP for one request."""
        adapter, fhir_api = _in_process(monkeypatch)
        fhir_api.expand_intensional_value_set = MagicMock(
            return_value=([{"system": "SNOMEDCT_US", "code": str(i)} for i in range(1002)], False)
        )
        refs = adapter.expand_intensional({"resourceType": "ValueSet"})
        assert [r.code for r in refs] == [str(i) for i in range(1000)]
        assert adapter.truncated_expansion_count == 1
        assert adapter.last_expansion_truncated == "count-limited: 1000 of 1002 codes returned"


class TestRefusedSearchText:
    """QA-D12-003 / QA-D12-004: a refused query raised over HTTP and read as
    'no match' in-process; refusals tripped the HTTP breaker."""

    @pytest.mark.parametrize("query", ["   ", "", "x" * 5000, "lone \ud800"])
    def test_in_process_raises_the_typed_refusal_without_counting(self, monkeypatch, query):
        _install_medterm4ds_stub(monkeypatch)
        _install_search_service_stub(monkeypatch, ValueError("query is blank"))
        adapter = InProcessTerminologyEndpoint(breaker_threshold=3)
        for _ in range(3):
            with pytest.raises(TerminologyCapabilityError, match="refused terminology search"):
                adapter.search_text(query, "condition", mode="lexical")
        assert adapter._consecutive_failures == 0

    def test_http_422_does_not_trip_the_breaker(self):
        adapter = _http()
        refused = _MockResponse(
            {"resourceType": "OperationOutcome", "issue": [{"diagnostics": "bad searchMode"}]},
            status_code=422,
        )
        with patch.object(adapter, "_client", return_value=_MockClient(refused, [])):
            for _ in range(3):
                with pytest.raises(TerminologyCapabilityError, match=r"HTTP 422.*bad searchMode"):
                    adapter.search_text("diabetes", "condition", mode="fuzzy")
        good = _MockResponse(
            {"resourceType": "Bundle", "entry": [], "total": 0}, status_code=200
        )
        with patch.object(adapter, "_client", return_value=_MockClient(good, [])):
            assert adapter.search_text("diabetes", "condition", mode="lexical") == []
        assert adapter._consecutive_failures == 0

    def test_http_transient_failure_still_counts(self):
        adapter = _http()
        broken = _MockResponse({}, status_code=503)
        with patch.object(adapter, "_client", return_value=_MockClient(broken, [])):
            for _ in range(3):
                with pytest.raises(RuntimeError):
                    adapter.search_text("diabetes", "condition")
        assert adapter._consecutive_failures == 3


class TestConstructionAndMalformedItems:
    """QA-D12-006, QA-D12-007, QA-D12-008."""

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), 0, -1, None])
    def test_only_a_finite_positive_timeout_is_accepted(self, bad):
        with pytest.raises(ValueError, match="finite positive"):
            HTTPTerminologyEndpoint("http://localhost:8001/fhir", timeout_seconds=bad)

    def test_a_non_database_path_is_the_typed_configuration_error(self, tmp_path):
        # The real package is under test (the adapter imports it before it
        # opens the path); where it is not installed this is an environment skip.
        pytest.importorskip("medterm4ds")
        not_db = tmp_path / "notes.txt"
        not_db.write_text("not a database", encoding="utf-8")
        for path in (str(not_db), str(tmp_path)):
            with pytest.raises(TerminologyDatabaseUnavailable, match="medterm4ds terminology database"):
                InProcessTerminologyEndpoint(medterm4ds_db_path=path)

    def test_a_blank_environment_path_reads_as_unset(self, monkeypatch):
        from fhir4ds.cql.terminology.factory import _config_from_env

        monkeypatch.setenv("FHIR4DS_TERMINOLOGY_DB", "")
        monkeypatch.setenv("FHIR4DS_TERMINOLOGY_MODE", "in_process")
        assert _config_from_env().medterm4ds_db_path is None

    def test_a_blank_adapter_path_reads_as_no_database(self, monkeypatch):
        engine = _install_medterm4ds_stub(monkeypatch)
        adapter = InProcessTerminologyEndpoint(medterm4ds_db_path="")
        connect = sys.modules["medterm4ds"].connect
        assert connect.call_args.kwargs.get("db_path") is None
        assert adapter._engine is engine

    def test_intensional_items_are_not_coerced(self, monkeypatch):
        adapter, fhir_api = _in_process(monkeypatch)
        fhir_api.expand_intensional_value_set = MagicMock(
            return_value=(
                [
                    {"system": 5, "code": "7"},
                    {"system": "SNOMEDCT_US", "code": 7},
                    {"system": "SNOMEDCT_US", "code": ""},
                    {"system": "SNOMEDCT_US", "code": "   "},
                    {"system": "SNOMEDCT_US", "code": "73211009", "display": 5},
                ],
                False,
            )
        )
        refs = adapter.expand_intensional({"resourceType": "ValueSet"})
        # Nothing is coerced; a blank or whitespace-only code is not a code.
        assert [(r.code, r.display) for r in refs] == [("73211009", None)]


def test_the_enrichment_engine_names_a_bad_terminology_path(tmp_path):
    # The error under test is raised by the engine opened through medterm4ds,
    # not by its absence: where it is not installed this is an environment skip.
    pytest.importorskip("medterm4ds")
    from fhir4ds.enrichment.service import open_terminology_engine

    with pytest.raises(ValueError, match="terminology database not found: '/nope/x.duckdb'"):
        open_terminology_engine("/nope/x.duckdb")
    text = tmp_path / "t.txt"
    text.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="is not a DuckDB database") as info:
        open_terminology_engine(str(text))
    assert isinstance(info.value.__cause__, duckdb.IOException)
    with pytest.raises(ValueError, match="not found"):
        open_terminology_engine("")
