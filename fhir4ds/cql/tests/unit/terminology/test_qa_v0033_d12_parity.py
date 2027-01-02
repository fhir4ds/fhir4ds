"""v0.0.33 Domain 12 (QA-D12-001, 003..007): both transports report a truncated
expansion the same way, never turn a refusal into an empty answer, and read a
malformed item the same way.

Every payload here is a RECORDED medterm4ds 0.0.18 answer (the shape
``medterm4ds.apps.fhir_api._truncation_extensions`` / ``expand_url_pattern``
emit): no database and no server is involved.
"""

from __future__ import annotations

import sys
import threading
from typing import Any
from unittest import mock
from unittest.mock import MagicMock

import httpx
import pytest

from fhir4ds.cql.terminology.errors import TerminologyCapabilityError
from fhir4ds.cql.terminology.http_adapter import HTTPTerminologyEndpoint
from fhir4ds.cql.terminology.in_process_adapter import InProcessTerminologyEndpoint
from fhir4ds.cql.valueset_codes import iter_expansion_codes

from .test_http_adapter import _expand_payload, _MockResponse, _search_bundle
from .test_in_process_adapter import _install_medterm4ds_stub

TOO_COSTLY = "http://hl7.org/fhir/StructureDefinition/valueset-toocostly"
_URL = "http://snomed.info/sct?fhir_vs=isa/73211009"
_SNOMED = "http://snomed.info/sct"
#: medterm4ds 0.0.18: ``valueBoolean`` plus the text in a nested ``reason`` extension.
_DEPTH_REASON = "depth-limited at 5; set FHIR_VS_MAX_DEPTH to override"


def _contains(n: int) -> list[dict[str, Any]]:
    return [{"system": _SNOMED, "code": str(73211009 + i)} for i in range(n)]


def _medterm_depth_limited(n: int = 748) -> dict[str, Any]:
    """The recorded ``isa/73211009`` answer: ``n`` codes, ``total = n + 1``, too costly."""
    return {
        "resourceType": "ValueSet",
        "expansion": {
            "total": n + 1,
            "contains": _contains(n),
            "extension": [
                {
                    "url": TOO_COSTLY,
                    "valueBoolean": True,
                    "extension": [{"url": "reason", "valueString": _DEPTH_REASON}],
                }
            ],
        },
    }


def _http() -> HTTPTerminologyEndpoint:
    return HTTPTerminologyEndpoint("http://localhost:8001/fhir", breaker_threshold=3)


def _in_process(monkeypatch) -> tuple[InProcessTerminologyEndpoint, MagicMock]:
    _install_medterm4ds_stub(monkeypatch)
    adapter = InProcessTerminologyEndpoint(breaker_threshold=3)
    return adapter, sys.modules["medterm4ds.apps.fhir_api"]


def _over_http(adapter: HTTPTerminologyEndpoint, payload: dict[str, Any]) -> list:
    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, url: str, params: dict | None = None) -> _MockResponse:
            return _MockResponse(payload)

    with mock.patch.object(adapter, "_client", return_value=_Client()):
        return adapter.expand(_URL)


class TestAnInProcessExpandSaysWhenItIsIncomplete:
    """QA-D12-001: ``_expand_locked`` never read ``total`` or the extension."""

    def test_the_recorded_depth_limited_answer_is_counted_logged_and_flagged(
        self, monkeypatch, caplog
    ):
        adapter, fhir_api = _in_process(monkeypatch)
        fhir_api.expand_url_pattern = MagicMock(return_value=_medterm_depth_limited())
        with caplog.at_level("WARNING"):
            refs = adapter.expand(_URL)
        assert len(refs) == 748  # the partial list is still answered
        assert adapter.truncated_expansion_count == 1
        assert adapter.last_expansion_truncated == f"too costly: {_DEPTH_REASON}"
        assert "INCOMPLETE" in caplog.text and _DEPTH_REASON in caplog.text
        assert adapter.degradation_report() == {
            "endpoint_errors": 0,
            "first_endpoint_error": None,
        }

    def test_total_above_contains_is_a_truncation_without_the_extension(self, monkeypatch):
        adapter, fhir_api = _in_process(monkeypatch)
        payload = _expand_payload(_contains(1000))
        payload["expansion"]["total"] = 1001
        fhir_api.expand_url_pattern = MagicMock(return_value=payload)
        assert len(adapter.expand(_URL)) == 1000
        assert adapter.truncated_expansion_count == 1
        assert adapter.last_expansion_truncated == "count-limited: 1000 of 1001 codes returned"

    def test_a_complete_expansion_resets_a_stale_reason(self, monkeypatch):
        """QA-D12-005: the flag survived a complete ``expand()``."""
        adapter, fhir_api = _in_process(monkeypatch)
        fhir_api.expand_url_pattern = MagicMock(return_value=_medterm_depth_limited(7))
        adapter.expand(_URL)
        assert adapter.last_expansion_truncated is not None
        fhir_api.expand_url_pattern = MagicMock(return_value=_expand_payload(_contains(3)))
        assert len(adapter.expand(_URL)) == 3
        assert adapter.last_expansion_truncated is None
        assert adapter.truncated_expansion_count == 1

    def test_the_facade_fallback_resets_the_reason_too(self, monkeypatch):
        adapter, fhir_api = _in_process(monkeypatch)
        adapter.last_expansion_truncated = "stale"
        monkeypatch.delattr(fhir_api, "expand_url_pattern")
        adapter._terminology.expand_url = MagicMock(return_value=[])
        assert adapter.expand(_URL) == []
        assert adapter.last_expansion_truncated is None


class TestTheTruncationReasonIsKept:
    """QA-D12-004: the reason lived in a nested extension and was replaced by
    ``"too costly"``; an extension with no text read ``"too costly: too costly"``."""

    def test_both_transports_report_the_nested_reason(self, monkeypatch, caplog):
        payload = _medterm_depth_limited(3)
        adapter, fhir_api = _in_process(monkeypatch)
        fhir_api.expand_url_pattern = MagicMock(return_value=payload)
        with caplog.at_level("WARNING"):
            adapter.expand(_URL)
        expected = f"too costly: {_DEPTH_REASON}"
        assert adapter.last_expansion_truncated == expected
        assert caplog.records[-1].getMessage().endswith(
            f"is INCOMPLETE ({expected}): membership against it matches a subset of the ValueSet"
        )
        http = _http()
        _over_http(http, payload)
        assert http.last_expansion_truncated == adapter.last_expansion_truncated

    @pytest.mark.parametrize("text", ["depth-limited at 5", None])
    def test_a_top_level_value_string_still_reads_and_no_text_is_not_repeated(self, text):
        extension: dict[str, Any] = {"url": TOO_COSTLY}
        if text is not None:
            extension["valueString"] = text
        payload = _expand_payload(_contains(2))
        payload["expansion"]["extension"] = [extension]
        adapter = _http()
        _over_http(adapter, payload)
        assert adapter.last_expansion_truncated == (
            f"too costly: {text}" if text else "too costly"
        )


class _RefusingClient:
    """Answers each ``$search`` from a queue; one status per request, in order."""

    def __init__(self, statuses: list[int]) -> None:
        self._statuses = list(statuses)
        self._lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def get(self, url: str, params: dict | None = None) -> _MockResponse:
        with self._lock:
            status = self._statuses.pop(0)
        body: dict[str, Any]
        if status == 200:
            body = _search_bundle([{"system": _SNOMED, "code": "73211009"}])
        else:
            body = {
                "resourceType": "OperationOutcome",
                "issue": [{"diagnostics": "query is blank"}],
            }
        return _MockResponse(body, status_code=status)


class TestARefusalIsNeverAnEmptyAnswer:
    """QA-D12-003: a batch of two or more turned a ``TerminologyCapabilityError``
    into ``[]`` plus a warning; QA-D12-007: text the transport cannot encode
    raised a raw ``UnicodeEncodeError`` and counted toward the breaker."""

    def test_a_batch_of_three_propagates_the_refusal(self):
        adapter = _http()
        with mock.patch.object(adapter, "_client", return_value=_RefusingClient([200, 422, 200])):
            with pytest.raises(TerminologyCapabilityError, match="HTTP 422.*query is blank"):
                adapter.search_batch([("diabetes", "condition"), ("   ", "condition"), ("asthma", "condition")])
        assert adapter._consecutive_failures == 0

    def test_a_lone_surrogate_is_a_typed_refusal_that_does_not_count(self, caplog):
        """The real httpx encoder raises before any request; no transport is reached."""
        adapter = _http()
        reached: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            reached.append(str(request.url))
            return httpx.Response(200, json=_search_bundle([]))

        def client() -> httpx.Client:
            return httpx.Client(transport=httpx.MockTransport(handler))

        with mock.patch.object(adapter, "_client", client):
            for _ in range(4):
                with pytest.raises(TerminologyCapabilityError, match="refused terminology search"):
                    adapter.search_text("lone \ud800", "condition")
        assert reached == []
        assert adapter._consecutive_failures == 0
        assert adapter.degradation_report() == {
            "endpoint_errors": 0,
            "first_endpoint_error": None,
        }


class TestMalformedItemsAreReadTheSameWay:
    """QA-D12-006: FHIR R4 ``code`` is 1..1 string. The in-process rule
    (``InProcessTerminologyEndpoint._to_coderef``) is the one both follow:
    a non-string or blank code and a non-string system are dropped, a
    non-string display is ``None``, a source mnemonic becomes its URL."""

    @staticmethod
    def _in_process_refs(items: list[tuple[Any, Any, Any]]) -> list[tuple[str | None, str, str | None]]:
        refs = InProcessTerminologyEndpoint._to_coderefs(items)
        return [(r.system, r.code, r.display) for r in refs]

    @staticmethod
    def _shape(ref) -> tuple[str | None, str, str | None]:
        return (ref.system, ref.code, ref.display)

    def test_search_items(self):
        items = [
            {"system": "RXNORM", "code": "123", "display": 5},
            {"system": "http://snomed.info/sct", "code": 7},
            {"system": "http://snomed.info/sct", "code": ""},
            {"system": "http://snomed.info/sct", "code": "   "},
            {"system": 42, "code": "9"},
            {"system": "http://loinc.org", "code": "15074-8", "display": "Glucose"},
        ]
        expected = self._in_process_refs(
            [(i.get("system"), i.get("code"), i.get("display")) for i in items]
        )
        assert expected == [
            ("http://www.nlm.nih.gov/research/umls/rxnorm", "123", None),
            ("http://loinc.org", "15074-8", "Glucose"),
        ]
        adapter = _http()
        results = adapter._search_payload_to_results(_search_bundle(items), mode="lexical")
        assert [self._shape(r) for r in results] == expected

    def test_expansion_items(self):
        contains = [
            {"system": "SNOMEDCT_US", "code": "73211009", "display": "Diabetes"},
            {"system": _SNOMED, "code": 7, "display": "coerced"},
            {"system": _SNOMED, "code": ""},
            {"system": _SNOMED, "code": "44054006", "display": 5},
        ]
        expected = self._in_process_refs(list(iter_expansion_codes(contains)))
        assert expected == [(_SNOMED, "73211009", "Diabetes"), (_SNOMED, "44054006", None)]
        assert [self._shape(r) for r in _http()._contains_to_coderefs(contains)] == expected
