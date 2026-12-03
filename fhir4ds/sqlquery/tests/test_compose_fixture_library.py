"""A Query's JSON tab is the real Library (owner ruling R19, 2026-12-03) — the
cross-language seam.

ONE fixture, ``web/shared/compose/__fixtures__/compose-fixture-library.json``,
is read by both languages. The vitest
(``web/viewing-room/tests/unit/composeQueryLibrary.test.ts``) asserts that the
TypeScript builder (``web/shared/compose/queryLibrary.ts``) writes exactly its
``libraries`` texts and refuses exactly its ``refused`` edits; this module hands
the SAME texts to the REAL parser and planner, so what the JSON tab shows is
proven to be what the desktop accepts:

- every ``libraries[label]`` text: ``parse_library`` accepts it (it takes a JSON
  string, as pasted), and ``plan_sqlquery`` plans it — with the node's
  dependency map from the v3 fixture — to the same views and the same SQL;
- every ``refused`` edit is refused HERE too, with a typed answer: the parser
  for a Library it cannot read, the planner for a depends-on label that names
  no dependency (INV-1: a dangling label is the planner's answer, on both sides).

Pure test; no product code changes.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Dict

import pytest

from fhir4ds.sqlquery import (
    SQLQueryMaterializationError,
    SQLQueryParseError,
    SQLQueryValidationError,
    parse_library,
    plan_sqlquery,
)
from fhir4ds.sqlquery.types import SQLQuery

FIXTURES = Path(__file__).resolve().parents[3] / "web" / "shared" / "compose" / "__fixtures__"
LIBRARY_FIXTURE = FIXTURES / "compose-fixture-library.json"
V3_FIXTURE = FIXTURES / "compose-fixture-v3.json"

# Which refused edits the PARSER refuses (a Library it cannot read) and which it
# accepts so that the PLANNER can answer. The split is the fixture's own: the
# TypeScript decoder refuses all of them before anything is sent.
PARSER_REFUSES = {"invalid base64", "base64 of invalid UTF-8", "missing content", "content absent", "wrong profile", "not a Library"}
PLANNER_REFUSES = {"unknown dependency label"}


@pytest.fixture(scope="module")
def fx() -> Dict[str, Any]:
    return json.loads(LIBRARY_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def v3() -> Dict[str, Any]:
    return json.loads(V3_FIXTURE.read_text(encoding="utf-8"))


def _node(fx: Dict[str, Any], label: str) -> Dict[str, Any]:
    return next(n for n in fx["document"]["nodes"] if n["label"] == label)


def test_the_fixture_is_the_v3_fixture_s_document(fx, v3):
    """One composition, two fixtures: the Library texts were written from the v3 document."""
    assert fx["document"] == v3["document"]
    assert sorted(fx["libraries"]) == sorted(n["label"] for n in fx["document"]["nodes"] if n["kind"] == "query")
    assert {r["name"] for r in fx["refused"]} == PARSER_REFUSES | PLANNER_REFUSES


@pytest.mark.parametrize("label", ["joined", "summary", "sharedComposeFixture"])
def test_what_the_json_tab_shows_is_what_the_parser_accepts_and_the_planner_plans(fx, v3, label):
    """The text of a Query's JSON tab, parsed as pasted, plans to the node's own views and SQL."""
    text = fx["libraries"][label]
    library = parse_library(text)
    assert isinstance(library, SQLQuery)
    node = _node(fx, label)
    raw = json.loads(text)["content"][0]["data"]
    assert json.loads(text)["content"][0]["contentType"] == "application/sql;dialect=duckdb"
    # The SQL is the node's, byte for byte, after strict base64 → UTF-8 (the decoder's own rule).
    assert base64.b64decode(raw, validate=True).decode("utf-8") == node["sql"]
    assert library.content[0].data == node["sql"]
    assert [ra.label for ra in library.related_artifact] == node["dependsOn"]

    plan = plan_sqlquery(library, {e["url"]: e for e in v3["nodes"][label]["bundle"]["entry"][1:]}, source_table=lambda c: v3["sourceTables"][c])
    assert [v["label"] for v in plan["views"]] == v3["nodes"][label]["expectedPlanLabels"]
    assert plan["sql"] == node["sql"]
    assert plan["lint"] == []


@pytest.mark.parametrize(
    "name",
    sorted(PARSER_REFUSES),
)
def test_an_edit_the_tab_refuses_is_refused_by_the_parser_too(fx, name):
    """Invalid base64, invalid UTF-8, no SQL content, a wrong profile, not a Library: typed parser errors."""
    edit = next(r for r in fx["refused"] if r["name"] == name)
    with pytest.raises((SQLQueryParseError, SQLQueryValidationError)):
        parse_library(json.dumps(edit["library"]))


def test_an_unknown_dependency_label_is_the_planners_typed_answer(fx, v3):
    """INV-1: a depends-on label naming no node parses; the planner refuses it, naming the label."""
    edit = next(r for r in fx["refused"] if r["name"] == "unknown dependency label")
    library = parse_library(json.dumps(edit["library"]))
    with pytest.raises(SQLQueryMaterializationError, match=r"Resolver failed for relatedArtifact\.label='nowhere'"):
        plan_sqlquery(library, {e["url"]: e for e in v3["nodes"]["summary"]["bundle"]["entry"][1:]}, source_table=lambda c: v3["sourceTables"][c])
