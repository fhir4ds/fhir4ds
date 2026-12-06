"""QA-11-001 — the `sql-text` extension is read for the spelling the profile defines.

The extension is `content.extension:sqlText` with URL `…/StructureDefinition/sql-text`
(SQL-on-FHIR v2 `input/fsh/profiles/library-profiles.fsh: Extension: SqlText / Id: sql-text`).
`parser._parse_content` matched the URL with `endswith("sqlText")`, so `SQLContent.sql_text`
was None for every conformant Library, while the non-spec camelCase spelling populated it.
Now pinned in `parser.SQL_TEXT_EXTENSION_SEGMENTS`: the spec `sql-text` segment wins, the legacy
camelCase stays readable, and the comparison folds case like every other URL matching here.
"""

from __future__ import annotations

import base64
import json

import pytest

from .. import parse_library

OFFICIAL_Q = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"
SQL_TEXT_SPEC_URL = "https://sql-on-fhir.org/ig/StructureDefinition/sql-text"
SQL_TEXT_HL7_URL = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/sql-text"
SQL_TEXT_LEGACY_URL = "https://sql-on-fhir.org/ig/StructureDefinition/sqlText"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _lib(**extra):
    lib = {
        "resourceType": "Library",
        "id": "t",
        "meta": {"profile": [OFFICIAL_Q]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": _b64("SELECT 1 AS x")}],
    }
    lib.update(extra)
    return lib




class TestSqlTextExtension:
    """The plain-text copy rides ``content.extension`` whose URL ends ``sql-text``."""

    @pytest.mark.parametrize("ext_url", [SQL_TEXT_SPEC_URL, SQL_TEXT_HL7_URL])
    def test_spec_spelling_populates_sql_text(self, ext_url):
        lib = _lib(content=[{
            "contentType": "application/sql",
            "data": _b64("SELECT 40 + 2 AS answer"),
            "extension": [{"url": ext_url, "valueString": "SELECT 40 + 2 AS answer"}],
        }])
        parsed = parse_library(lib)
        assert parsed.content[0].sql_text == "SELECT 40 + 2 AS answer"

    def test_legacy_camelcase_still_read(self):
        lib = _lib(content=[{
            "contentType": "application/sql",
            "data": _b64("SELECT 1"),
            "extension": [{"url": SQL_TEXT_LEGACY_URL, "valueString": "SELECT 1"}],
        }])
        assert parse_library(lib).content[0].sql_text == "SELECT 1"

    def test_extension_url_case_is_ignored(self):
        """An extension URL is a URI (case-insensitive scheme/host); the segment is compared folded."""
        lib = _lib(content=[{
            "contentType": "application/sql",
            "data": _b64("SELECT 2"),
            "extension": [{"url": "https://sql-on-fhir.org/ig/StructureDefinition/SQL-TEXT",
                           "valueString": "SELECT 2"}],
        }])
        assert parse_library(lib).content[0].sql_text == "SELECT 2"

    def test_a_different_extension_is_not_sql_text(self):
        lib = _lib(content=[{
            "contentType": "application/sql",
            "data": _b64("SELECT 3"),
            "extension": [{"url": "https://sql-on-fhir.org/ig/StructureDefinition/other-text",
                           "valueString": "SELECT 3"}],
        }])
        assert parse_library(lib).content[0].sql_text is None

    def test_sql_text_round_trips_through_to_dict(self):
        """``sql_text`` is readable AND the raw extension survives the round trip."""
        lib = _lib(content=[{
            "contentType": "application/sql",
            "data": _b64("SELECT 4"),
            "extension": [{"url": SQL_TEXT_SPEC_URL, "valueString": "SELECT 4"}],
        }])
        parsed = parse_library(lib)
        out = parsed.to_dict()
        assert out["content"][0]["extension"] == [
            {"url": SQL_TEXT_SPEC_URL, "valueString": "SELECT 4"}
        ]
        assert parse_library(out).content[0].sql_text == "SELECT 4"


