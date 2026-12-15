"""Regression tests for v0.0.30 Track 2 remediation (unit & contract surfaces).

Covers:
- QA-D03-005: collect_cte_references walks SQLCase/SQLCast/SQLExists & guards cycles
- QA-D03-009: ToChars rejects statically non-String arguments with TranslationError
- QA-D08-001: RegistryClient.locate_in_feeds skips FeedParseError into feed_errors
- QA-D08-006: resolve_retrieve_terminology rejects list & unhandled AST nodes
- QA-D08-007: artifact lock parser wraps malformed shapes / RecursionError / bad UTF-8
- QA-D08-008: DependencyResolver.resolve_valueset validates url type up front
- QA-D11-001: PackageLibraryLoader rejects ambiguous multi-version dotted names
- QA-D11-008: SQLDispatchError in dispatch.__all__, readiness_json in readiness.__all__
- QA-D12-001: authoritative empty ValueSet.expansion does not fall through to compose
- QA-D12-002: non-dict truthy ValueSet.expansion raises TypeError (no AttributeError)
- QA-D12-003: resolve_valueset honors explicit value_set= over authoritative local file
- QA-D12-004: InProcessTerminologyEndpoint.expand flattens nested contains & filters bad entries
- QA-D12-005 / REV-007: transient endpoint failure on unexpanded local VS returns None
- QA-D12-006: bare ValueSet stub with "expansion": null is treated as unexpanded stub
- REV-018: snapshots.py reports SESSION_SETTINGS_MISSING for missing files
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from fhir4ds.cql.artifacts import readiness
from fhir4ds.cql.artifacts.errors import (
    ArtifactAmbiguityError,
    ArtifactLockSchemaError,
    ArtifactResolutionError,
)
from fhir4ds.cql.artifacts.loader import PackageLibraryLoader
from fhir4ds.cql.artifacts.lock import lock_from_mapping, lock_from_text
from fhir4ds.cql.artifacts.registry import RegistryClient
from fhir4ds.cql.artifacts.transport import BinaryResponse
from fhir4ds.cql.artifacts.types import (
    LOCK_SCHEMA,
    ClosureGraph,
    LibraryNode,
    LibrarySource,
    PackageRef,
)
from fhir4ds.cql.dependency.resolver import DependencyResolver
from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.terminology.errors import TerminologyCapabilityError
from fhir4ds.cql.terminology.in_process_adapter import InProcessTerminologyEndpoint
from fhir4ds.cql.terminology.types import CodeRef
from fhir4ds.cql.translator import CQLToSQLTranslator
from fhir4ds.cql.translator.ast_utils import collect_cte_references
from fhir4ds.cql.translator.types import (
    SQLArray,
    SQLBinaryOp,
    SQLCase,
    SQLCast,
    SQLExists,
    SQLIdentifier,
    SQLLiteral,
    SQLSelect,
    SQLSubquery,
)
from fhir4ds.cql.valueset_codes import extract_codes_from_valueset_resource
from fhir4ds.operations.tests.wasm_parity import snapshots
from fhir4ds.sqlquery import dispatch


# ---------------------------------------------------------------------------
# QA-D03-005: collect_cte_references walks SQLCase / SQLCast / SQLExists + cycles
# ---------------------------------------------------------------------------


def test_collect_cte_references_walks_case_cast_exists_and_handles_cycles() -> None:
    target_a = SQLIdentifier(name="Helper.TargetA", quoted=True)
    target_b = SQLIdentifier(name="Helper.TargetB", quoted=True)
    target_c = SQLIdentifier(name="Helper.TargetC", quoted=True)
    target_d = SQLIdentifier(name="Helper.TargetD", quoted=True)

    case_expr = SQLCase(
        operand=SQLCast(expression=target_a, target_type="VARCHAR"),
        when_clauses=[
            (
                SQLExists(
                    subquery=SQLSubquery(
                        query=SQLSelect(
                            columns=[SQLLiteral(1)],
                            from_clause=target_b,
                        )
                    )
                ),
                SQLArray(elements=[target_c]),
            )
        ],
        else_clause=target_d,
    )
    refs = collect_cte_references(case_expr)
    assert refs == {
        "Helper.TargetA",
        "Helper.TargetB",
        "Helper.TargetC",
        "Helper.TargetD",
    }

    # Cycle guard must actually execute (previously sat inside the docstring!).
    cyclic = SQLBinaryOp(operator="AND", left=target_a, right=SQLLiteral(True))
    cyclic.right = cyclic
    assert collect_cte_references(cyclic) == {"Helper.TargetA"}


# ---------------------------------------------------------------------------
# QA-D03-009: ToChars rejects statically non-String arguments
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_arg", ["123", "true", "1.5"])
def test_tochars_rejects_static_non_string_argument(bad_arg: str) -> None:
    cql = f"""library TestToCharsBad version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Bad: ToChars({bad_arg})
"""
    with pytest.raises(TranslationError, match="ToChars"):
        CQLToSQLTranslator().translate_library_to_population_sql(parse_cql(cql))


# ---------------------------------------------------------------------------
# QA-D08-006: WP-56 retrieve terminology rejects list & unhandled AST expressions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "retrieve_expr",
    [
        "[Observation: code in { 'http://example.org/nope' }]",
        "[Observation: code in { '' }]",
        "[Observation: { 'http://example.org/nope' }]",
        "[Observation: code in 'https://example.org/a' and category in 'https://example.org/b']",
    ],
)
def test_retrieve_terminology_rejects_list_and_unhandled_ast_nodes(
    retrieve_expr: str,
) -> None:
    cql = f"""library TestWP56Bypass version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Bad: {retrieve_expr}
"""
    with pytest.raises(TranslationError):
        CQLToSQLTranslator().translate_library_to_population_sql(parse_cql(cql))


# ---------------------------------------------------------------------------
# QA-D08-001: RegistryClient.locate_in_feeds catches FeedParseError
# ---------------------------------------------------------------------------


def test_locate_in_feeds_skips_malformed_feed_and_records_error() -> None:
    bad_feed_url = "https://bad.example.org/package-feed.xml"
    good_feed_url = "https://good.example.org/package-feed.xml"
    good_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Good Feed</title>
    <link>https://good.example.org</link>
    <item>
      <title>demo.pkg#1.0.0</title>
      <link>https://good.example.org/demo.pkg/1.0.0/package.tgz</link>
    </item>
  </channel>
</rss>
"""

    class _StubTransport:
        def get(self, url: str) -> BinaryResponse:
            if url == bad_feed_url:
                return BinaryResponse(
                    url=url,
                    status=200,
                    data=b"<!DOCTYPE foo [<!ENTITY xxe 'bad'>]><rss/>",
                    content_type="application/xml",
                )
            return BinaryResponse(
                url=url,
                status=200,
                data=good_xml,
                content_type="application/xml",
            )

    client = RegistryClient(
        transport=_StubTransport(),
        feeds=(bad_feed_url, good_feed_url),
    )
    found = client.locate_in_feeds(PackageRef(id="demo.pkg", version="1.0.0"))
    assert found is not None
    assert found.feed == good_feed_url
    assert found.tarball_url == "https://good.example.org/demo.pkg/1.0.0/package.tgz"
    assert len(client.feed_errors) == 1
    assert client.feed_errors[0][0] == bad_feed_url


# ---------------------------------------------------------------------------
# QA-D11-001: PackageLibraryLoader ambiguity check on dotted include names
# ---------------------------------------------------------------------------


def test_package_library_loader_rejects_ambiguous_dotted_include_name() -> None:
    pkg_a = PackageRef(id="pkg.a", version="1.0.0")
    pkg_b = PackageRef(id="pkg.b", version="2.0.0")
    src_a = LibrarySource(
        resource={
            "resourceType": "Library",
            "id": "Helper",
            "name": "Helper",
            "url": "http://example.org/Library/Helper",
            "version": "1.0.0",
        },
        package=pkg_a,
        path="package/Library-Helper.json",
        sha256="a" * 64,
    )
    src_b = LibrarySource(
        resource={
            "resourceType": "Library",
            "id": "Helper",
            "name": "Helper",
            "url": "http://example.org/Library/Helper",
            "version": "2.0.0",
        },
        package=pkg_b,
        path="package/Library-Helper.json",
        sha256="b" * 64,
    )
    graph = ClosureGraph(
        root=pkg_a,
        nodes=(
            LibraryNode(
                source=src_a,
                kind="readable",
                url=src_a.url,
                version="1.0.0",
            ),
            LibraryNode(
                source=src_b,
                kind="readable",
                url=src_b.url,
                version="2.0.0",
            ),
        ),
    )
    loader = PackageLibraryLoader(graph)
    with pytest.raises(ArtifactAmbiguityError):
        loader("Helper")
    with pytest.raises(ArtifactAmbiguityError):
        loader("SomePkg.Helper")
    with pytest.raises(ArtifactResolutionError):
        loader(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# QA-D08-007: artifact lock parser raises ArtifactLockSchemaError on bad shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_identity",
    [
        {"packages": "bad"},
        {"libraries": [None]},
        {"libraries": [{"name": "A", "includes": ["x"]}]},
        {"root": 123},
        {"valuesets": 123},
        {"valuesets": "http://example.org/vs"},
    ],
)
def test_lock_from_mapping_malformed_identity_raises_schema_error(
    bad_identity: dict[str, Any],
) -> None:
    payload = {
        "schema": LOCK_SCHEMA,
        "digest": "sha256:deadbeef",
        "identity": bad_identity,
    }
    with pytest.raises(ArtifactLockSchemaError):
        lock_from_mapping(payload)


def test_lock_from_mapping_none_and_lock_from_text_recursion_and_utf8() -> None:
    with pytest.raises(ArtifactLockSchemaError):
        lock_from_mapping(None)  # type: ignore[arg-type]

    deep_json = "{" * 2000 + "}" * 2000
    with pytest.raises(ArtifactLockSchemaError):
        lock_from_text(deep_json)

    with pytest.raises(ArtifactLockSchemaError):
        lock_from_text(b"\xff\xfe")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# QA-D12-001 & QA-D12-002: valueset_codes authoritative empty expansion & non-dict guard
# ---------------------------------------------------------------------------


def test_valueset_empty_expansion_is_authoritative_over_compose() -> None:
    vs_empty_contains = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/empty-exp",
        "expansion": {"total": 0, "contains": []},
        "compose": {
            "include": [
                {"system": "http://loinc.org", "concept": [{"code": "12345-6"}]}
            ]
        },
    }
    assert extract_codes_from_valueset_resource(vs_empty_contains) == []

    vs_omitted_contains = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/empty-exp-2",
        "expansion": {"total": 0},
        "compose": {
            "include": [
                {"system": "http://snomed.info/sct", "concept": [{"code": "111"}]}
            ],
            "exclude": [
                {
                    "system": "http://snomed.info/sct",
                    "filter": [{"property": "concept", "op": "is-a", "value": "999"}],
                }
            ],
        },
    }
    assert extract_codes_from_valueset_resource(vs_omitted_contains) == []


def test_valueset_non_dict_expansion_raises_type_error_and_does_not_abort_resolver(
    tmp_path: Path,
) -> None:
    bad_vs = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/bad-exp",
        "expansion": "bad",
    }
    with pytest.raises(TypeError, match="ValueSet.expansion must be an object"):
        extract_codes_from_valueset_resource(bad_vs)

    good_vs = {
        "resourceType": "ValueSet",
        "url": "http://example.org/ValueSet/good",
        "expansion": {"contains": [{"system": "http://loinc.org", "code": "8867-4"}]},
    }
    (tmp_path / "bad.json").write_text(json.dumps(bad_vs), encoding="utf-8")
    (tmp_path / "good.json").write_text(json.dumps(good_vs), encoding="utf-8")

    resolver = DependencyResolver(paths=[tmp_path])
    assert "http://example.org/ValueSet/bad-exp" in resolver.valueset_index_errors
    good = resolver.resolve_valueset("http://example.org/ValueSet/good")
    assert good is not None and [c["code"] for c in good.codes] == ["8867-4"]


# ---------------------------------------------------------------------------
# QA-D08-008, QA-D12-003, QA-D12-005/REV-007, QA-D12-006: DependencyResolver
# ---------------------------------------------------------------------------


class _StubEndpoint:
    def __init__(
        self,
        *,
        expand_result: list[CodeRef] | None = None,
        expand_exc: Exception | None = None,
        intensional_result: list[CodeRef] | None = None,
        intensional_exc: Exception | None = None,
    ) -> None:
        self._expand_result = expand_result
        self._expand_exc = expand_exc
        self._intensional_result = intensional_result
        self._intensional_exc = intensional_exc
        self.expand_calls: list[str] = []
        self.intensional_calls: list[dict[str, Any]] = []

    def expand(self, url: str) -> list[CodeRef]:
        self.expand_calls.append(url)
        if self._expand_exc is not None:
            raise self._expand_exc
        return list(self._expand_result or [])

    def expand_intensional(self, body: dict[str, Any]) -> list[CodeRef]:
        self.intensional_calls.append(body)
        if self._intensional_exc is not None:
            raise self._intensional_exc
        return list(self._intensional_result or [])


def test_resolver_validates_url_type_up_front() -> None:
    ep = _StubEndpoint(expand_exc=TypeError("valueset_url must be str"))
    resolver = DependencyResolver(paths=[], terminology_endpoint=ep)
    with pytest.raises(TypeError, match="url must be a str"):
        resolver.resolve_valueset(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="url must be a str"):
        resolver.resolve_valueset(123)  # type: ignore[arg-type]
    assert ep.expand_calls == []


def test_resolver_honors_explicit_value_set_over_authoritative_local_file(
    tmp_path: Path,
) -> None:
    url = "http://example.org/ValueSet/override"
    local_vs = {
        "resourceType": "ValueSet",
        "url": url,
        "version": "1.0.0",
        "expansion": {"contains": [{"system": "http://loinc.org", "code": "LOCAL"}]},
    }
    caller_body = {
        "resourceType": "ValueSet",
        "url": url,
        "version": "2.0.0",
        "compose": {
            "include": [
                {
                    "system": "http://snomed.info/sct",
                    "filter": [{"property": "concept", "op": "is-a", "value": "73211009"}],
                }
            ]
        },
    }
    (tmp_path / "override.json").write_text(json.dumps(local_vs), encoding="utf-8")

    ep = _StubEndpoint(
        expand_exc=TerminologyCapabilityError("HTTP 400"),
        intensional_result=[CodeRef("http://snomed.info/sct", "REMOTE", None)],
    )
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=ep)
    res = resolver.resolve_valueset(url, value_set=caller_body)
    assert res is not None
    assert res.provenance == "terminology_endpoint"
    assert [c["code"] for c in res.codes] == ["REMOTE"]
    assert ep.intensional_calls == [caller_body]


def test_resolver_transient_failure_on_mixed_intensional_returns_none(
    tmp_path: Path,
) -> None:
    url = "http://example.org/ValueSet/mixed"
    mixed_vs = {
        "resourceType": "ValueSet",
        "url": url,
        "status": "active",
        "compose": {
            "include": [
                {"system": "http://snomed.info/sct", "concept": [{"code": "111"}]},
                {
                    "system": "http://snomed.info/sct",
                    "filter": [{"property": "concept", "op": "is-a", "value": "73211009"}],
                },
            ]
        },
    }
    (tmp_path / "mixed.json").write_text(json.dumps(mixed_vs), encoding="utf-8")

    ep_expand_fail = _StubEndpoint(expand_exc=TimeoutError("timed out"))
    resolver1 = DependencyResolver(paths=[tmp_path], terminology_endpoint=ep_expand_fail)
    assert resolver1.resolve_valueset(url) is None

    ep_int_fail = _StubEndpoint(
        expand_exc=TerminologyCapabilityError("HTTP 400"),
        intensional_exc=ConnectionError("connection reset"),
    )
    resolver2 = DependencyResolver(paths=[tmp_path], terminology_endpoint=ep_int_fail)
    assert resolver2.resolve_valueset(url) is None


def test_resolver_null_expansion_stub_consults_endpoint(tmp_path: Path) -> None:
    url = "http://example.org/ValueSet/null-exp-stub"
    stub_vs = {
        "resourceType": "ValueSet",
        "url": url,
        "status": "active",
        "expansion": None,
    }
    (tmp_path / "stub.json").write_text(json.dumps(stub_vs), encoding="utf-8")

    ep = _StubEndpoint(expand_result=[CodeRef("http://loinc.org", "4548-4", None)])
    resolver = DependencyResolver(paths=[tmp_path], terminology_endpoint=ep)
    assert url in resolver._unexpanded_stub_urls
    res = resolver.resolve_valueset(url)
    assert res is not None
    assert res.provenance == "terminology_endpoint"
    assert [c["code"] for c in res.codes] == ["4548-4"]
    assert ep.expand_calls == [url]


# ---------------------------------------------------------------------------
# QA-D12-004: InProcessTerminologyEndpoint nested expansion & bad entry filtering
# ---------------------------------------------------------------------------


def test_in_process_expand_walks_nested_contains_and_filters_bad_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "resourceType": "ValueSet",
        "expansion": {
            "contains": [
                {
                    "system": "http://snomed.info/sct",
                    "code": "73211009",
                    "display": "Diabetes mellitus",
                    "contains": [
                        {
                            "system": "http://snomed.info/sct",
                            "code": "44054006",
                            "display": "Type 2 DM",
                        }
                    ],
                },
                {"system": "http://snomed.info/sct", "code": "", "display": "Header"},
                {"system": 12345, "code": "999", "display": "Bad system"},
            ]
        },
    }

    fake_fhir_api = types.ModuleType("medterm4ds.apps.fhir_api")
    fake_fhir_api.expand_url_pattern = lambda engine, url, count=1000, include_retired=True: payload
    fake_apps = types.ModuleType("medterm4ds.apps")
    fake_apps.fhir_api = fake_fhir_api
    fake_root = types.ModuleType("medterm4ds")
    fake_root.apps = fake_apps

    monkeypatch.setitem(sys.modules, "medterm4ds", fake_root)
    monkeypatch.setitem(sys.modules, "medterm4ds.apps", fake_apps)
    monkeypatch.setitem(sys.modules, "medterm4ds.apps.fhir_api", fake_fhir_api)

    ep = InProcessTerminologyEndpoint.__new__(InProcessTerminologyEndpoint)
    ep._engine = MagicMock()
    ep._terminology = None
    ep._engine_lock = __import__("threading").RLock()
    ep._consecutive_failures = 0
    ep._tripped_until = 0.0
    ep._breaker_threshold = 5
    ep._breaker_cooldown_seconds = 60.0
    ep._swallowed_failures = 0
    ep._first_swallowed_error = ""

    refs = ep.expand("http://snomed.info/sct?fhir_vs=isa/73211009")
    assert [(r.system, r.code) for r in refs] == [
        ("http://snomed.info/sct", "73211009"),
        ("http://snomed.info/sct", "44054006"),
    ]


# ---------------------------------------------------------------------------
# QA-D11-008 & REV-018: __all__ exports & snapshots missing-file resilience
# ---------------------------------------------------------------------------


def test_submodule_all_exports_include_public_symbols() -> None:
    assert "SQLDispatchError" in dispatch.__all__
    assert "readiness_json" in readiness.__all__


def test_snapshots_reports_missing_files_instead_of_raising_file_not_found(
    tmp_path: Path,
) -> None:
    assert snapshots.session_constants(tmp_path) == {}
    obs = snapshots.observe_session_settings(tmp_path)
    missing = obs["SESSION_SETTINGS_MISSING"]
    assert any("duckdbSession.ts" in item for item in missing)
    assert any("duckdb-wasm.ts" in item and "file missing" in item for item in missing)
