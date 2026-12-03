"""The cross-language seam of the composition model v3 — ONE CANVAS (feature
plan §6.9 f, §7 step P8 31).

ONE fixture, ``web/shared/compose/__fixtures__/compose-fixture-v3.json``, is
read by both languages: the vitest (``web/viewing-room/tests/unit/
composeDocument.test.ts``) asserts the TypeScript migration and the per-node
builders produce exactly its Bundles and dependency maps; this module hands
EVERY node's Bundle to the real planner — ``library = bundle.entry[0];
deps = {e.url: e for e in bundle.entry[1:]}``, the desktop recipe — and
executes it to the expected rows. So "what the browser plans IS what the
desktop runs" holds PER NODE, and the two implementations can drift only by
failing one of the two tests.

The model-v2 seam (``test_compose_fixture.py``) is unchanged beside this one.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Dict

import pytest

from fhir4ds.viewdef.metadata import VIEWDEFINITION_RESOURCE_TYPE
from fhir4ds.sqlquery import (
    SQLQueryCycleError,
    SQLQueryMaterializationError,
    plan_sqlquery,
    plan_sqlquery_parts,
)

FIXTURE = Path(__file__).resolve().parents[3] / "web" / "shared" / "compose" / "__fixtures__" / "compose-fixture-v3.json"

# Two levels deep: Query (summary) → Query (joined) → View (patients).
QUERY_TWO_LEVELS = "summary"
ENTRY_QUERY = "sharedComposeFixture"
VIEW_NODE = "patients"


@pytest.fixture(scope="module")
def fx() -> Dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def con(fx):
    """A real connection holding the fixture's dataset in the `resources` table."""
    pytest.importorskip("duckdb")
    import duckdb

    from fhir4ds.fhirpath.duckdb import register_fhirpath

    connection = duckdb.connect(":memory:")
    register_fhirpath(connection)
    connection.execute("CREATE TABLE resources (resource JSON)")
    for resource in fx["resources"]:
        connection.execute("INSERT INTO resources VALUES (?::JSON)", [json.dumps(resource)])
    return connection


def _recipe(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """``library = bundle.entry[0]; deps = {e.url: e for e in bundle.entry[1:]}``."""
    entries = bundle["entry"]
    return {"library": entries[0], "deps": {e["url"]: e for e in entries[1:]}}


def _tables(fx, canonical: str) -> str:
    return fx["sourceTables"][canonical]


def _sql(library: Dict[str, Any]) -> str:
    return base64.b64decode(library["content"][0]["data"]).decode("utf-8")


def test_the_fixture_is_the_migrated_model_v2_document(fx):
    """The v2 document lifts to exactly the v3 document the Bundles were built from."""
    v2, v3 = fx["v2Document"], fx["document"]
    assert v3["compose"] == 3 and "sql" not in v3
    assert [n["label"] for n in v3["nodes"][: len(v2["views"])]] == [v["label"] for v in v2["views"]]
    former = v3["nodes"][-1]
    assert former["kind"] == "query" and former["sql"] == v2["sql"]
    assert former["dependsOn"] == [v["label"] for v in v2["views"]]


@pytest.mark.parametrize("label", [QUERY_TWO_LEVELS, "joined", ENTRY_QUERY])
def test_each_query_nodes_bundle_plans_and_executes_to_the_expected_rows(con, fx, label):
    """The Bundle of a Query node, read by the one-line recipe, is exactly what `plan_sqlquery` accepts."""
    node = fx["document"]["nodes"][[n["label"] for n in fx["document"]["nodes"]].index(label)]
    node_fixture = fx["nodes"][label]
    entries = node_fixture["bundle"]["entry"]

    # Entry first; everything after it keyed by url IS the dependencies map.
    assert entries[0]["resourceType"] == "Library"
    assert entries[0]["meta"]["profile"] == ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]
    assert entries[0]["type"]["coding"][0]["code"] == "sql-query"
    assert _sql(entries[0]) == node["sql"]
    assert entries[0].get("parameter") in (None, [])
    # The entry's relatedArtifact are its DIRECT dependencies: label + resource.
    by_label = {n["label"]: n for n in fx["document"]["nodes"]}
    assert entries[0]["relatedArtifact"] == [
        {"type": "depends-on", "label": d, "resource": by_label[d]["resource"]} for d in node["dependsOn"]
    ]
    assert {e["url"]: e for e in entries[1:]} == node_fixture["dependencies"]
    # Every exported View is a RESOURCE under the one resourceType the ViewDefinition parser
    # accepts (RV-A4-06); the planner below is handed exactly this object.
    for e in entries[1:]:
        if e.get("resourceType") != "Library":
            assert e["resourceType"] == VIEWDEFINITION_RESOURCE_TYPE
    # Every Query dependency is an `sql-view` Library with its own relatedArtifact and no parameters.
    for e in entries[1:]:
        if e.get("resourceType") == "Library":
            assert e["type"]["coding"][0]["code"] == "sql-view"
            assert e["meta"]["profile"] == ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]
            assert e.get("parameter") in (None, [])
            own = by_label[next(n["label"] for n in fx["document"]["nodes"] if n["resource"] == e["url"])]
            assert _sql(e) == own["sql"]
            assert [ra["label"] for ra in e["relatedArtifact"]] == own["dependsOn"]

    recipe = _recipe(node_fixture["bundle"])
    plan = plan_sqlquery(recipe["library"], recipe["deps"], source_table=lambda c: _tables(fx, c))

    assert [v["label"] for v in plan["views"]] == node_fixture["expectedPlanLabels"]
    assert plan["ddl"] == [v["create_sql"] for v in plan["views"]]
    assert plan["sql"] == node["sql"]

    for ddl in plan["ddl"]:
        con.execute(ddl)
    cur = con.execute(plan["sql"])
    assert [d[0] for d in cur.description] == node_fixture["expectedColumns"]
    # As a multiset: a node's own SQL may not order its rows (the seam is content, not order).
    assert sorted(map(repr, cur.fetchall())) == sorted(repr(tuple(r)) for r in node_fixture["expectedRows"])


def test_a_query_two_levels_deep_is_planned_dependencies_first(con, fx):
    """Query → Query → View: the inner Query's dependencies are created before it, it before the entry."""
    node_fixture = fx["nodes"][QUERY_TWO_LEVELS]
    recipe = _recipe(node_fixture["bundle"])
    plan = plan_sqlquery(recipe["library"], recipe["deps"], source_table=lambda c: _tables(fx, c))

    assert [v["label"] for v in plan["views"]] == ["patients", "joined"]
    assert plan["views"][0]["resource"] == "https://example.org/ViewDefinition/patients"
    assert plan["views"][1]["resource"] == "https://example.org/SQLView/joined"
    # `parts` concatenates to the full plan on a per-node Library too.
    n = len(recipe["library"]["relatedArtifact"])
    parts = plan_sqlquery_parts(
        recipe["library"], recipe["deps"], parts=[*range(n), "query"], source_table=lambda c: _tables(fx, c)
    )
    assert [v["create_sql"] for v in parts["views"]] == plan["ddl"]
    assert [v["root_index"] for v in parts["views"]] == [0, 0]
    assert parts["sql"] == plan["sql"]


def test_an_exported_view_is_what_the_viewdefinition_parser_accepts(fx):
    """RV-A4-06: the desktop parser takes `resourceType` absent or the canonical — and
    REFUSES the literal "ViewDefinition" — so the export stamps the canonical."""
    from fhir4ds.viewdef.parser import ParseError, parse_view_definition

    seen = 0
    for node_fixture in fx["nodes"].values():
        for dep in node_fixture["dependencies"].values():
            if dep.get("resourceType") == "Library":
                continue
            parsed = parse_view_definition(dep)
            assert parsed.resourceType == VIEWDEFINITION_RESOURCE_TYPE
            assert parsed.url == dep["url"]
            seen += 1
            with pytest.raises(ParseError, match="resourceType must be"):
                parse_view_definition({**dep, "resourceType": "ViewDefinition"})
            # The fixtures' own form (resourceType absent) is accepted too.
            assert parse_view_definition({k: v for k, v in dep.items() if k != "resourceType"}).resource is not None
    assert seen >= 4


def test_an_entry_view_is_one_viewdefinition_and_no_library(fx):
    """Export on a View: the Bundle carries that ViewDefinition (stamped with its url) and nothing else."""
    node_fixture = fx["nodes"][VIEW_NODE]
    entries = node_fixture["bundle"]["entry"]
    assert len(entries) == 1
    view = entries[0]
    assert view.get("resourceType") != "Library"
    assert "select" in view and "resource" in view
    assert view["url"] == node_fixture["dependencies"][view["url"]]["url"]

    from fhir4ds.viewdef.parser import parse_view_definition
    from fhir4ds.viewdef.generator import SQLGenerator

    generated = SQLGenerator(source_table=fx["sourceTables"][view["url"]]).generate(parse_view_definition(view))
    # The planner's own path for the same View (as a dependency of a Query) gives the same body.
    entry_recipe = _recipe(fx["nodes"][ENTRY_QUERY]["bundle"])
    plan = plan_sqlquery(entry_recipe["library"], entry_recipe["deps"], source_table=lambda c: _tables(fx, c))
    assert plan["views"][0]["label"] == VIEW_NODE
    assert f'CREATE OR REPLACE VIEW "{VIEW_NODE}" AS {generated}' == plan["views"][0]["create_sql"]


def test_an_exported_bundle_runs_end_to_end_on_duckdb(con, fx):
    """The desktop recipe: manual CREATE VIEWs from the plan, then the entry Query's own text."""
    recipe = _recipe(fx["nodes"][ENTRY_QUERY]["bundle"])
    plan = plan_sqlquery(recipe["library"], recipe["deps"], source_table="resources")
    for ddl in plan["ddl"]:
        con.execute(ddl)
    rows = [list(r) for r in con.execute(plan["sql"]).fetchall()]
    assert rows == fx["nodes"][ENTRY_QUERY]["expectedRows"]
    assert plan["lint"] == []


def test_a_cycle_in_the_canvas_is_a_typed_error(fx):
    """`a dependsOn b`, `b dependsOn a` — the planner names the ring; nothing is created."""
    entry = json.loads(json.dumps(fx["nodes"][ENTRY_QUERY]["bundle"]["entry"][0]))
    deps = dict(fx["nodes"][ENTRY_QUERY]["dependencies"])
    ring = {
        "resourceType": "Library",
        "status": "active",
        "type": {"coding": [{"system": "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", "code": "sql-view"}]},
        "meta": {"profile": ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]},
        "url": "https://example.org/SQLQuery/a",
        "name": "a",
        "content": [{"contentType": "application/sql;dialect=duckdb", "data": base64.b64encode(b"SELECT * FROM b").decode()}],
        "relatedArtifact": [{"type": "depends-on", "label": "b", "resource": "https://example.org/SQLQuery/b"}],
    }
    ring_b = json.loads(json.dumps(ring))
    ring_b["url"], ring_b["name"] = "https://example.org/SQLQuery/b", "b"
    ring_b["content"][0]["data"] = base64.b64encode(b"SELECT * FROM a").decode()
    ring_b["relatedArtifact"][0]["resource"] = ring["url"]
    entry["relatedArtifact"] = [{"type": "depends-on", "label": "a", "resource": ring["url"]}]
    deps[ring["url"]] = ring
    deps[ring_b["url"]] = ring_b

    with pytest.raises(SQLQueryCycleError, match="Cycle detected"):
        plan_sqlquery(entry, deps, source_table=lambda c: _tables(fx, c))


def test_a_dangling_label_is_a_typed_error(fx):
    """A `dependsOn` naming no node is emitted as a dependency on that name — the planner refuses it, naming the label."""
    node_fixture = fx["nodes"][QUERY_TWO_LEVELS]
    recipe = _recipe(node_fixture["bundle"])
    dangling = json.loads(json.dumps(recipe["library"]))
    dangling["relatedArtifact"].append({"type": "depends-on", "label": "nowhere", "resource": "nowhere"})

    with pytest.raises(SQLQueryMaterializationError, match=r"Resolver failed for relatedArtifact\.label='nowhere'"):
        plan_sqlquery(dangling, recipe["deps"], source_table=lambda c: _tables(fx, c))
