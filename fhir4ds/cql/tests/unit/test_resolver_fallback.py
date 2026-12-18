"""Unit tests for the DependencyResolver terminology-endpoint fallback hook.

These tests verify:
    * INV-2: ``terminology_endpoint=None`` preserves existing behavior.
    * INV-8: endpoint exceptions degrade to ``None`` + WARNING inside the
      resolver fallback path (no exceptions escape).
    * Local match always wins (endpoint is never consulted for a hit).
    * Endpoint-resolved ValueSets carry ``provenance="terminology_endpoint"``
      and ``source_path=None``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock

import pytest

from fhir4ds.cql.dependency import DependencyResolver
from fhir4ds.cql.dependency.types import ResolvedValueSet
from fhir4ds.cql.terminology import CodeRef


class _StubEndpoint:
    """In-memory endpoint implementing the TerminologyEndpoint protocol."""

    def __init__(
        self,
        *,
        expand_result: Optional[list[CodeRef]] = None,
        expand_exception: Optional[Exception] = None,
        intensional_result: list[CodeRef] | None = None,
        intensional_exception: Exception | None = None,
    ) -> None:
        self.expand_result = expand_result
        self.expand_exception = expand_exception
        self.intensional_result = intensional_result
        self.intensional_exception = intensional_exception
        self.expand_calls: list[str] = []
        self.intensional_calls: list[dict] = []

    def expand(self, valueset_url: str) -> list[CodeRef]:
        self.expand_calls.append(valueset_url)
        if self.expand_exception is not None:
            raise self.expand_exception
        return self.expand_result or []

    def expand_intensional(self, value_set: dict) -> list[CodeRef]:
        self.intensional_calls.append(value_set)
        if self.intensional_exception is not None:
            raise self.intensional_exception
        return self.intensional_result or []

    def search_text(
        self, query: str, category: str, *, mode: str = "hybrid"
    ):  # pragma: no cover - not exercised by resolver
        return []

    def search_batch(
        self, queries: list[tuple[str, str]], *, mode: str = "hybrid"
    ):  # pragma: no cover - not exercised by resolver
        return []


# ----------------------------------------------------------------------
# Regression: terminology_endpoint=None is the byte-identical default.
# ----------------------------------------------------------------------


def test_none_endpoint_preserves_existing_behavior(tmp_path: Path) -> None:
    """Without an endpoint, miss returns None exactly as before (INV-2)."""
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=None)
    assert resolver.resolve_valueset("http://example.org/ValueSet/Missing") is None


def test_default_construction_equivalent_to_none_endpoint(tmp_path: Path) -> None:
    """Omitting the kwarg is identical to passing None explicitly."""
    resolver_default = DependencyResolver(paths=[tmp_path])
    resolver_explicit = DependencyResolver(paths=[tmp_path], terminology_endpoint=None)
    # Local miss behavior identical.
    url = "http://example.org/ValueSet/Missing"
    assert resolver_default.resolve_valueset(url) is None
    assert resolver_explicit.resolve_valueset(url) is None


# ----------------------------------------------------------------------
# Fallback hit.
# ----------------------------------------------------------------------


def test_endpoint_returns_codes_synthesizes_resolved_valueset(tmp_path: Path) -> None:
    endpoint = _StubEndpoint(
        expand_result=[
            CodeRef(system="http://snomed.info/sct", code="73211009", display="Diabetes")
        ]
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)

    vs = resolver.resolve_valueset("http://example.org/ValueSet/Remote")
    assert vs is not None
    assert vs.url == "http://example.org/ValueSet/Remote"
    assert vs.provenance == "terminology_endpoint"
    assert vs.source_path is None
    assert vs.codes == [
        {
            "system": "http://snomed.info/sct",
            "code": "73211009",
            "display": "Diabetes",
        }
    ]
    assert endpoint.expand_calls == ["http://example.org/ValueSet/Remote"]


def test_endpoint_returns_empty_returns_none(tmp_path: Path) -> None:
    endpoint = _StubEndpoint(expand_result=[])
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    assert resolver.resolve_valueset("http://example.org/ValueSet/Empty") is None


# ----------------------------------------------------------------------
# INV-8: failure degradation.
# ----------------------------------------------------------------------


def test_endpoint_exception_returns_none_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Any endpoint exception is swallowed and logged as WARNING (INV-8)."""
    endpoint = _StubEndpoint(expand_exception=RuntimeError("network down"))
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)

    with caplog.at_level(logging.WARNING, logger="fhir4ds.cql.dependency.resolver"):
        result = resolver.resolve_valueset("http://example.org/ValueSet/Remote")
    assert result is None
    assert any(
        "terminology endpoint expand failed" in rec.message for rec in caplog.records
    ), f"expected WARNING in log; got: {[r.message for r in caplog.records]}"


def test_httpx_connect_error_returns_none(tmp_path: Path) -> None:
    """The factory's typical failure mode (httpx.ConnectError) is swallowed."""
    try:
        import httpx
        exc: Exception = httpx.ConnectError("connection refused")
    except ImportError:  # pragma: no cover - httpx should be installed
        exc = RuntimeError("connection refused")
    endpoint = _StubEndpoint(expand_exception=exc)
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    assert resolver.resolve_valueset("http://example.org/ValueSet/Remote") is None


# ----------------------------------------------------------------------
# Local match always wins.
# ----------------------------------------------------------------------


def test_local_match_wins_over_endpoint(tmp_path: Path) -> None:
    """Pre-loaded local ValueSet must short-circuit the endpoint call."""
    vs_file = tmp_path / "LocalVS.json"
    vs_file.write_text(
        json.dumps(
            {
                "resourceType": "ValueSet",
                "url": "http://example.org/ValueSet/Local",
                "status": "active",
                "expansion": {
                    "contains": [
                        {"system": "http://loinc.org", "code": "12345", "display": "Local"}
                    ]
                },
            }
        )
    )
    endpoint = _StubEndpoint(
        expand_result=[CodeRef(system="http://snomed.info/sct", code="WRONG")]
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/Local")
    assert vs is not None
    assert vs.provenance == "local_file"
    assert vs.source_path == vs_file
    assert vs.codes == [{"system": "http://loinc.org", "code": "12345", "display": "Local"}]
    # Endpoint should never have been called.
    assert endpoint.expand_calls == []


# ----------------------------------------------------------------------
# source_path=None is a new, well-defined state.
# ----------------------------------------------------------------------


def test_endpoint_resolved_valueset_has_none_source_path(tmp_path: Path) -> None:
    endpoint = _StubEndpoint(
        expand_result=[CodeRef(system="http://snomed.info/sct", code="73211009")]
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/Remote")
    assert vs is not None
    assert vs.source_path is None
    # And provenance is set to mark the origin.
    assert vs.provenance == "terminology_endpoint"


def test_local_resolved_valueset_has_local_file_provenance(tmp_path: Path) -> None:
    """Existing local path keeps the default provenance marker."""
    vs_file = tmp_path / "Local.json"
    vs_file.write_text(
        json.dumps(
            {
                "resourceType": "ValueSet",
                "url": "http://example.org/ValueSet/Local",
                "status": "active",
                "expansion": {"contains": []},
            }
        )
    )
    resolver = DependencyResolver(paths=[tmp_path])
    vs = resolver.resolve_valueset("http://example.org/ValueSet/Local")
    assert vs is not None
    assert vs.provenance == "local_file"
    assert vs.source_path == vs_file


# ----------------------------------------------------------------------
# AMUX-115: POSTed-ValueSet-body fallback + fhir_vs implicit passthrough
# ----------------------------------------------------------------------


def test_amux115_local_intensional_valueset_falls_back_to_expand_intensional(
    tmp_path: Path,
) -> None:
    """When backend refuses canonical url=, resolver falls back to expand_intensional."""
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    vs_body = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/DiabetesIntensional",
        "version": "1.0.0",
        "name": "DiabetesIntensional",
        "status": "active",
        "compose": {
            "include": [
                {
                    "system": "http://snomed.info/sct",
                    "filter": [
                        {"property": "concept", "op": "is-a", "value": "73211009"}
                    ],
                }
            ]
        },
    }
    vs_file = tmp_path / "DiabetesIntensional.json"
    vs_file.write_text(json.dumps(vs_body))

    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400: no stored ValueSets"),
        intensional_result=[
            CodeRef("http://snomed.info/sct", "73211009", "Diabetes mellitus"),
            CodeRef("http://snomed.info/sct", "44054006", "Type 2 diabetes mellitus"),
        ],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/DiabetesIntensional")

    assert vs is not None
    assert vs.provenance == "terminology_endpoint"
    assert vs.source_path == vs_file
    assert vs.version == "1.0.0"
    assert vs.name == "DiabetesIntensional"
    assert [c["code"] for c in vs.codes] == ["73211009", "44054006"]
    assert endpoint.expand_calls == ["http://example.org/ValueSet/DiabetesIntensional"]
    assert endpoint.intensional_calls == [vs_body]


def test_amux115_explicit_value_set_body_fallback_on_capability_error(
    tmp_path: Path,
) -> None:
    """Caller-supplied value_set= body is POSTed when expand(url) refuses url=."""
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    vs_body = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/OnTheFly",
        "status": "active",
        "compose": {
            "include": [
                {
                    "system": "http://snomed.info/sct",
                    "filter": [
                        {"property": "concept", "op": "is-a", "value": "404684003"}
                    ],
                }
            ]
        },
    }
    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"),
        intensional_result=[CodeRef("http://snomed.info/sct", "404684003", "Clinical finding")],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(
        "http://example.org/ValueSet/OnTheFly", value_set=vs_body
    )

    assert vs is not None
    assert vs.provenance == "terminology_endpoint"
    assert vs.source_path is None
    assert [c["code"] for c in vs.codes] == ["404684003"]
    assert endpoint.intensional_calls == [vs_body]


def test_amux115_unenumerable_exclude_local_vs_expands_via_endpoint(
    tmp_path: Path,
) -> None:
    """Local ValueSet with unenumerable compose.exclude can still expand via endpoint."""
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    vs_body = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/WithExcludeFilter",
        "status": "active",
        "compose": {
            "include": [
                {
                    "system": "http://snomed.info/sct",
                    "concept": [{"code": "73211009"}, {"code": "44054006"}],
                }
            ],
            "exclude": [
                {
                    "system": "http://snomed.info/sct",
                    "filter": [{"property": "concept", "op": "is-a", "value": "44054006"}],
                }
            ],
        },
    }
    (tmp_path / "WithExcludeFilter.json").write_text(json.dumps(vs_body))

    # Without an endpoint, local index error behavior is preserved (returns None).
    resolver_no_ep = DependencyResolver(paths=[tmp_path])
    assert "http://example.org/ValueSet/WithExcludeFilter" in resolver_no_ep.valueset_index_errors
    assert resolver_no_ep.resolve_valueset("http://example.org/ValueSet/WithExcludeFilter") is None

    # With an endpoint, capability refusal on url= falls back to expand_intensional(body).
    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"),
        intensional_result=[CodeRef("http://snomed.info/sct", "73211009", "Diabetes")],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/WithExcludeFilter")
    assert vs is not None
    assert [c["code"] for c in vs.codes] == ["73211009"]
    assert endpoint.intensional_calls == [vs_body]


def test_amux115_both_canonical_and_intensional_refused_escalates(
    tmp_path: Path,
) -> None:
    """If both expand(url) and expand_intensional(body) refuse, escalate."""
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    vs_body = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/UnsupportedSystem",
        "status": "active",
        "compose": {
            "include": [
                {
                    "system": "http://example.org/unknown-system",
                    "filter": [{"property": "concept", "op": "is-a", "value": "1"}],
                }
            ]
        },
    }
    (tmp_path / "UnsupportedSystem.json").write_text(json.dumps(vs_body))

    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400 url refused"),
        intensional_exception=TerminologyCapabilityError("HTTP 400 unknown system"),
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    with pytest.raises(TerminologyCapabilityError, match="unknown system"):
        resolver.resolve_valueset("http://example.org/ValueSet/UnsupportedSystem")


def test_amux115_fhir_vs_implicit_url_passes_through_to_expand(
    tmp_path: Path,
) -> None:
    """SNOMED fhir_vs implicit URLs pass straight through to endpoint.expand()."""
    from fhir4ds.cql.terminology.endpoint import is_fhir_vs_url

    url_path_form = "http://snomed.info/sct/404684003?fhir_vs=isa"
    url_query_form = "http://snomed.info/sct?fhir_vs=isa/404684003"
    url_bare_form = "http://snomed.info/sct/404684003?fhir_vs"
    assert is_fhir_vs_url(url_path_form) is True
    assert is_fhir_vs_url(url_query_form) is True
    assert is_fhir_vs_url(url_bare_form) is True
    assert is_fhir_vs_url("http://cts.nlm.nih.gov/fhir/ValueSet/2.16.840.1.113883.3.464") is False

    endpoint = _StubEndpoint(
        expand_result=[CodeRef("http://snomed.info/sct", "404684003", "Clinical finding")]
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(url_path_form)
    assert vs is not None
    assert vs.url == url_path_form
    assert [c["code"] for c in vs.codes] == ["404684003"]
    assert endpoint.expand_calls == [url_path_form]
    assert endpoint.intensional_calls == []


def test_amux115_empty_authoritative_expansion_is_not_reexpanded(
    tmp_path: Path,
) -> None:
    """A local ValueSet WITH an explicit expansion block is authoritative (no endpoint call)."""
    vs_file = tmp_path / "ExplicitEmpty.json"
    vs_file.write_text(
        json.dumps(
            {
                "resourceType": "ValueSet",
                "url": "http://example.org/ValueSet/ExplicitEmpty",
                "status": "active",
                "expansion": {"contains": []},
            }
        )
    )
    endpoint = _StubEndpoint(
        expand_result=[CodeRef("http://snomed.info/sct", "999999", "Wrong")]
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/ExplicitEmpty")
    assert vs is not None
    assert vs.provenance == "local_file"
    assert vs.codes == []
    assert endpoint.expand_calls == []
    assert endpoint.intensional_calls == []


def test_amux115_non_dict_value_set_kwarg_raises_type_error(tmp_path: Path) -> None:
    endpoint = _StubEndpoint()
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    with pytest.raises(TypeError, match="value_set"):
        resolver.resolve_valueset(
            "http://example.org/ValueSet/Bad", value_set="not-a-dict"  # type: ignore[arg-type]
        )


# ----------------------------------------------------------------------
# AMUX-115 review: index consistency and metadata attribution
# ----------------------------------------------------------------------


def _intensional_body(url: str) -> dict:
    return {
        "resourceType": "ValueSet",
        "url": url,
        "version": "1.0.0",
        "name": "Intensional",
        "status": "active",
        "compose": {
            "include": [
                {
                    "system": "http://snomed.info/sct",
                    "filter": [{"property": "concept", "op": "is-a", "value": "73211009"}],
                }
            ]
        },
    }


def test_amux115_review_reindex_drops_stale_intensional_entry(tmp_path: Path) -> None:
    """A later file for the same URL overrides every coupled map (no stale body)."""
    url = "http://example.org/ValueSet/Reindexed"
    resolver = DependencyResolver(paths=[])
    resolver._index_valueset(tmp_path / "a.json", _intensional_body(url))
    assert url in resolver._intensional_valuesets

    expanded = {
        "resourceType": "ValueSet",
        "url": url,
        "status": "active",
        "expansion": {"contains": []},
    }
    endpoint = _StubEndpoint(expand_result=[CodeRef("http://snomed.info/sct", "1", None)])
    resolver._terminology_endpoint = endpoint
    resolver._index_valueset(tmp_path / "b.json", expanded)

    assert url not in resolver._intensional_valuesets
    assert url not in resolver.valueset_index_errors
    vs = resolver.resolve_valueset(url)
    assert vs is not None and vs.provenance == "local_file"
    assert vs.codes == [] and vs.source_path == tmp_path / "b.json"
    assert endpoint.expand_calls == []

    # An index error for a URL is cleared by a later good file too.
    bad = tmp_path / "c.json"
    resolver._index_valueset(bad, {"resourceType": "ValueSet", "url": url, "status": "active"})
    resolver.valueset_index_errors[url] = "stale"
    resolver._index_valueset(tmp_path / "d.json", expanded)
    assert url not in resolver.valueset_index_errors


def test_amux115_review_locally_enumerable_exclude_filter_is_not_intensional(
    tmp_path: Path,
) -> None:
    """`compose.exclude` with an exact-match filter is enumerable locally on both sides."""
    from fhir4ds.cql.dependency.resolver import _is_intensional_valueset
    from fhir4ds.cql.valueset_codes import extract_codes_from_valueset_resource

    body = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/LocalExclude",
        "status": "active",
        "compose": {
            "include": [{"system": "http://snomed.info/sct", "concept": [{"code": "1"}, {"code": "2"}]}],
            "exclude": [{"system": "http://snomed.info/sct", "filter": [{"op": "=", "value": "2"}]}],
        },
    }
    assert _is_intensional_valueset(body) is False
    assert [c["code"] for c in extract_codes_from_valueset_resource(body)] == ["1"]
    (tmp_path / "LocalExclude.json").write_text(json.dumps(body))
    endpoint = _StubEndpoint(expand_result=[CodeRef("http://snomed.info/sct", "9", None)])
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/LocalExclude")
    assert vs is not None and vs.provenance == "local_file"
    assert endpoint.expand_calls == []


def test_amux115_review_mixed_enumerated_and_intensional_include_is_a_subset(
    tmp_path: Path,
) -> None:
    """Concepts beside an unenumerated include filter: the local list is incomplete."""
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    body = _intensional_body("http://example.org/ValueSet/Mixed")
    body["compose"]["include"].insert(
        0, {"system": "http://snomed.info/sct", "concept": [{"code": "111"}]}
    )
    (tmp_path / "Mixed.json").write_text(json.dumps(body))

    # No endpoint: the partial local list is still the best available answer.
    no_ep = DependencyResolver(paths=[tmp_path])
    assert [c["code"] for c in no_ep.resolve_valueset(body["url"]).codes] == ["111"]

    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"),
        intensional_result=[
            CodeRef("http://snomed.info/sct", "111", None),
            CodeRef("http://snomed.info/sct", "73211009", None),
        ],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(body["url"])
    assert [c["code"] for c in vs.codes] == ["111", "73211009"]
    assert endpoint.intensional_calls == [body]


def test_amux115_review_metadata_and_source_follow_the_serving_body(
    tmp_path: Path,
) -> None:
    """version/name/source_path come from the body that was actually expanded."""
    url = "http://example.org/ValueSet/Meta"

    # 1. Explicit value_set= (no local file): body metadata, no source path.
    body = _intensional_body(url)
    body["version"] = "2.0.0"
    body["name"] = "CallerSupplied"
    endpoint = _StubEndpoint(
        expand_result=[CodeRef("http://snomed.info/sct", "1", None)],
        intensional_exception=RuntimeError("unused"),
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(url, value_set=body)
    assert (vs.version, vs.name, vs.source_path) == ("2.0.0", "CallerSupplied", None)

    # 2. Direct expand(url) with nothing local: bare stub, no metadata invented.
    other = "http://example.org/ValueSet/RemoteOnly"
    vs = resolver.resolve_valueset(other)
    assert (vs.version, vs.name, vs.source_path) == (None, None, None)
    assert vs.codes[0]["display"] is None

    # 3. Local metadata-only stub: the file lends its identity to the expansion.
    stub = tmp_path / "Stub.json"
    stub.write_text(
        json.dumps(
            {
                "resourceType": "ValueSet",
                "url": "http://example.org/ValueSet/Stub",
                "version": "3.0.0",
                "name": "Stub",
                "status": "active",
            }
        )
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    calls_before = len(endpoint.expand_calls)
    vs = resolver.resolve_valueset("http://example.org/ValueSet/Stub")
    assert len(endpoint.expand_calls) == calls_before + 1
    assert vs.provenance == "terminology_endpoint"
    assert [c["code"] for c in vs.codes] == ["1"]
    assert (vs.version, vs.name, vs.source_path) == ("3.0.0", "Stub", stub)


def test_amux115_review_explicit_body_wins_over_a_different_local_file(
    tmp_path: Path,
) -> None:
    """An explicit value_set= body is the definition of record, not the indexed file."""
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    url = "http://example.org/ValueSet/Shadowed"
    (tmp_path / "Shadowed.json").write_text(json.dumps(_intensional_body(url)))
    explicit = _intensional_body(url)
    explicit["version"] = "9.9.9"
    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"),
        intensional_result=[CodeRef("http://snomed.info/sct", "1", None)],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(url, value_set=explicit)
    assert endpoint.intensional_calls == [explicit]
    assert (vs.version, vs.source_path) == ("9.9.9", None)


def test_v0030_review_explicit_body_is_not_shadowed_without_an_endpoint(
    tmp_path: Path, caplog
) -> None:
    """Second code review: with NO terminology endpoint an explicit value_set=
    body cannot be served, and the resolver used to return the indexed local
    file's codes in its place - silently shadowing the caller's definition of
    record. It returns None (unresolved) and warns instead."""
    url = "http://example.org/ValueSet/ShadowedNoEndpoint"
    local = _intensional_body(url)
    (tmp_path / "ShadowedNoEndpoint.json").write_text(json.dumps(local))
    explicit = _intensional_body(url)
    explicit["version"] = "9.9.9"
    resolver = DependencyResolver(paths=[tmp_path])  # no endpoint
    assert resolver.resolve_valueset(url) is not None  # the local file alone still resolves
    with caplog.at_level("WARNING"):
        vs = resolver.resolve_valueset(url, value_set=explicit)
    assert vs is None
    assert any(
        "cannot be used without a terminology endpoint" in rec.getMessage()
        for rec in caplog.records
    ), [rec.getMessage() for rec in caplog.records]


def test_amux115_review_bare_stub_without_endpoint_keeps_local_behaviour(
    tmp_path: Path,
) -> None:
    (tmp_path / "Stub.json").write_text(
        json.dumps({"resourceType": "ValueSet", "url": "http://example.org/Stub", "status": "active"})
    )
    vs = DependencyResolver(paths=[tmp_path]).resolve_valueset("http://example.org/Stub")
    assert vs is not None and vs.provenance == "local_file" and vs.codes == []


def test_amux115_review_malformed_filter_does_not_abort_indexing(tmp_path: Path) -> None:
    from fhir4ds.cql.valueset_codes import is_locally_enumerable_exclude_filter

    assert "is_locally_enumerable_exclude_filter" in __import__(
        "fhir4ds.cql.valueset_codes", fromlist=["__all__"]
    ).__all__
    url = "http://example.org/ValueSet/BadFilter"
    (tmp_path / "BadFilter.json").write_text(
        json.dumps(
            {
                "resourceType": "ValueSet",
                "url": url,
                "status": "active",
                "compose": {
                    "include": [{"system": "s", "concept": [{"code": "1"}]}],
                    "exclude": [{"system": "s", "filter": 42}],
                },
            }
        )
    )
    (tmp_path / "BadFilter2.json").write_text(
        json.dumps(
            {
                "resourceType": "ValueSet",
                "url": "http://example.org/ValueSet/BadFilter2",
                "status": "active",
                "compose": {"include": [{"system": "s", "filter": True}]},
            }
        )
    )
    endpoint = _StubEndpoint(expand_result=[CodeRef("s", "9", None)])
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    # The malformed file is recorded, not a crash; it has no local entry, so the
    # pre-existing behaviour for an unindexed URL applies (endpoint lookup).
    assert url in resolver.valueset_index_errors
    assert url not in resolver._unexpanded_stub_urls
    assert [c["code"] for c in resolver.resolve_valueset(url).codes] == ["9"]
    assert endpoint.expand_calls == [url]


@pytest.mark.parametrize(
    ("intensional_exception", "intensional_result"),
    [(RuntimeError("timeout"), None), (None, [])],
)
def test_amux115_review_explicit_body_failure_does_not_fall_back_to_local_file(
    tmp_path: Path, intensional_exception, intensional_result
) -> None:
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    url = "http://example.org/ValueSet/Shadowed"
    (tmp_path / "Shadowed.json").write_text(json.dumps(_intensional_body(url)))
    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"),
        intensional_exception=intensional_exception,
        intensional_result=intensional_result,
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(url, value_set=_intensional_body(url))
    assert vs is None


def test_amux115_review_local_intensional_empty_expansion_degrades_to_local(
    tmp_path: Path,
) -> None:
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    url = "http://example.org/ValueSet/EmptyIntensional"
    (tmp_path / "E.json").write_text(json.dumps(_intensional_body(url)))
    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"), intensional_result=[]
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    vs = resolver.resolve_valueset(url)
    assert vs is not None and vs.provenance == "local_file" and vs.codes == []


def test_amux115_review_fhir_vs_with_body_escalates_without_intensional_call(
    tmp_path: Path,
) -> None:
    from fhir4ds.cql.terminology.errors import TerminologyCapabilityError

    endpoint = _StubEndpoint(
        expand_exception=TerminologyCapabilityError("HTTP 400"),
        intensional_result=[CodeRef("s", "1", None)],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    with pytest.raises(TerminologyCapabilityError):
        resolver.resolve_valueset(
            "http://snomed.info/sct/999999999999?fhir_vs=isa", value_set=_intensional_body("x")
        )
    assert endpoint.intensional_calls == []


def test_amux115_review_expand_transient_with_explicit_body_returns_none(
    tmp_path: Path,
) -> None:
    endpoint = _StubEndpoint(expand_exception=RuntimeError("timeout"))
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=endpoint)
    assert resolver.resolve_valueset("http://example.org/ValueSet/T", value_set=_intensional_body("http://example.org/ValueSet/T")) is None
