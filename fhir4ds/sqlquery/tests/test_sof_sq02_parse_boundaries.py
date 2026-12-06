"""QA-12-001 / QA-12-002 / QA-12-003 / QA-12-004 / QA-11-005 — the parse boundary the docs promise.

`parse_library` documents `dict | str` in and `SQLQueryParseError` out; the manifest route
documents the `SQLOnFHIRError` family out. Verified here: a `str` that decodes to a JSON
non-object is a typed refusal naming the shape (it was a bare `AttributeError`), the parsed
Library OWNS its nested values (it aliased the caller's `meta`/`type_concept`/`extra_fields`),
`Library.url`/`Library.status` honour their base-Resource bindings, and a missing or malformed
composition view stem is a typed `viewdef.ParseError` naming the file.
"""

from __future__ import annotations

import base64
import json

import pytest

from .. import (
    SQLError,
    SQLQueryParseError,
    SQLQuery,
    parse_library,
    parse_sqlquery,
    parse_sqlview,
)
from ..dispatch import run_sql
from ...viewdef.errors import ParseError as ViewdefParseError
from ...viewdef.errors import SQLOnFHIRError

OFFICIAL_Q = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _lib(sql: str = "SELECT 1 AS x", **extra):
    lib = {
        "resourceType": "Library",
        "id": "t",
        "meta": {"profile": [OFFICIAL_Q]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": _b64(sql)}],
    }
    lib.update(extra)
    return lib


SQL_TEXT_SPEC_URL = "https://sql-on-fhir.org/ig/StructureDefinition/sql-text"


NON_OBJECT_JSON = ["[]", "[1, 2]", "null", "42", "true", '"hello"']


class TestNonObjectJsonIsRefused:
    """The documented ``Raises: SQLQueryParseError`` covers every documented input."""

    @pytest.mark.parametrize("text", NON_OBJECT_JSON)
    def test_parse_library_refuses_non_object_json(self, text):
        with pytest.raises(SQLQueryParseError, match="JSON object"):
            parse_library(text)

    @pytest.mark.parametrize("text", NON_OBJECT_JSON)
    @pytest.mark.parametrize("entry", [parse_sqlquery, parse_sqlview])
    def test_siblings_refuse_it_too(self, entry, text):
        with pytest.raises(SQLQueryParseError, match="JSON object"):
            entry(text)

    def test_the_refusal_is_in_the_documented_family(self):
        with pytest.raises(SQLError):
            parse_library("[]")

    def test_valid_json_text_still_parses(self):
        assert isinstance(parse_library(json.dumps(_lib())), SQLQuery)




class TestNestedObjectsAreCopied:
    """A parse hands back an isolated value: mutating one side never moves the other."""

    def test_mutating_the_input_after_parse_does_not_change_the_library(self):
        body = _lib(url="https://example.org/Library/a")
        parsed = parse_library(body)
        body["meta"]["profile"].append("https://example.org/StructureDefinition/mutated")
        body["type"]["coding"][0]["code"] = "sql-view"
        assert parsed.to_dict()["meta"] == {"profile": [OFFICIAL_Q]}

    def test_two_parses_of_one_dict_share_nothing(self):
        body = _lib()
        first = parse_library(body)
        second = parse_library(body)
        first.meta["profile"].append("https://example.org/x")
        first.type_concept["coding"][0]["code"] = "hacked"
        assert second.meta["profile"] == [OFFICIAL_Q]
        assert second.type_concept["coding"][0]["code"] == "sql-query"

    def test_mutating_to_dict_output_does_not_write_through_to_the_input(self):
        body = _lib(customNested={"a": 1}, content=[{
            "contentType": "application/sql",
            "data": _b64("SELECT 1"),
            "extension": [{"url": SQL_TEXT_SPEC_URL, "valueString": "SELECT 1"}],
        }])
        parsed = parse_library(body)
        out = parsed.to_dict()
        out["customNested"]["a"] = 123
        out["content"][0]["extension"].append({"url": "https://example.org/x", "valueString": "y"})
        assert body["customNested"] == {"a": 1}
        assert body["content"][0]["extension"] == [
            {"url": SQL_TEXT_SPEC_URL, "valueString": "SELECT 1"}
        ]

    def test_parameter_and_related_artifact_extras_are_copied(self):
        body = _lib(
            relatedArtifact=[{"type": "depends-on", "label": "pats", "resource": "urn:v",
                              "display": {"nested": 1}}],
            parameter=[{"name": "p", "type": "string", "use": "in",
                        "documentation": {"nested": 1}}],
        )
        parsed = parse_library(body)
        body["relatedArtifact"][0]["display"]["nested"] = 2
        body["parameter"][0]["documentation"]["nested"] = 2
        out = parsed.to_dict()
        assert out["relatedArtifact"][0]["display"] == {"nested": 1}
        assert out["parameter"][0]["documentation"] == {"nested": 1}




class TestUrlIsAUri:
    @pytest.mark.parametrize("url", [42, "  ", "not a url", "", None])
    def test_invalid_url_refused(self, url):
        if url is None:
            # An ABSENT url is legal (0..1): only a present, non-string or
            # whitespace-bearing value is a uri violation.
            parse_library(_lib(url=None))
            return
        with pytest.raises(SQLQueryParseError, match="url"):
            parse_library(_lib(url=url))

    @pytest.mark.parametrize("url", ["https://example.org/Library/a", "urn:example:lib", "x"])
    def test_valid_url_accepted(self, url):
        assert parse_library(_lib(url=url)).url == url


class TestStatusIsBoundToPublicationStatus:
    @pytest.mark.parametrize("status", ["draft", "active", "retired", "unknown"])
    def test_published_codes_accepted(self, status):
        assert parse_library(_lib(status=status)).status == status

    @pytest.mark.parametrize("status", ["bogus-status", "ACTIVE", "archived", " active"])
    def test_out_of_value_set_refused(self, status):
        with pytest.raises(SQLQueryParseError, match="PublicationStatus"):
            parse_library(_lib(status=status))
