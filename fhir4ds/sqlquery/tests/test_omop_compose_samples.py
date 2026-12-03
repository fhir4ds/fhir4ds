"""The three OMOP gallery samples are compositions, and they answer what the manifest path answered (R12).

Feature plan Amendment 5 (§6.10 f c): ``web/viewing-room/public/samples/<slug>/compose.json``
is a v3 composition written by ``web/viewing-room/scripts/build_omop_compose_samples.py``:
one View node per OMOP view the sample's SQL reads (their ViewDefinition JSON copied from
the wheel source ``fhir4ds/viewdef/resources/omop``), then the sample's own SQL as the Query
node, referring to the views by LABEL. Until Amendment 5 the browser ran these samples
through the wheel's manifest (``fhir4ds.viewdef.runner``) and then the Library's SQL.

This module pins that the two paths answer the SAME thing on desktop DuckDB: for each
sample it (i) runs the manifest path — ``build_composition_plan`` + ``render_view_sqls`` +
``render_composition_ddl`` + the Library's SQL — and (ii) runs the composition the way
``plan_sqlquery`` does (every ``plan["ddl"]``, then ``plan["sql"]``), on two connections
staged identically from the sample's committed ``resources.ndjson``, and asserts the column
lists are equal and the rows are equal as MULTISETS. It also asserts each committed file is
exactly what the generator writes (``--check``), so a wheel-source change cannot leave a
stale sample behind.

Run serially (one module, three samples; the fixtures are the committed local ones).
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from fhir4ds.viewdef.runner import (
    build_composition_plan,
    render_composition_ddl,
    render_view_sqls,
)
from fhir4ds.sqlquery import plan_sqlquery

REPO = Path(__file__).resolve().parents[3]
OMOP = REPO / "fhir4ds" / "viewdef" / "resources" / "omop"
MANIFEST = OMOP / "manifest.json"
SAMPLES = REPO / "web" / "viewing-room" / "public" / "samples"
GENERATOR = REPO / "web" / "viewing-room" / "scripts" / "build_omop_compose_samples.py"
# The generator's own pattern (build_omop_compose_samples.QUALIFIED): a schema-qualified view reference.
_QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)

# slug -> (the wheel-source Library file the sample IS, the rows the gallery pins)
TARGETS: Dict[str, Tuple[str, int]] = {
    "omop-person-sqlquery": ("person-omop.json", 8),
    "omop-encounters": ("visit-occurrence-omop.json", 464),
    "omop-drug-exposure-sqlquery": ("drug-exposure-omop.json", 524),
}


def _library_sql(name: str) -> str:
    library = json.loads((OMOP / "sqlqueries" / name).read_text(encoding="utf-8"))
    sql_entries = [c for c in library["content"] if c.get("contentType", "").startswith("application/sql")]
    assert len(sql_entries) == 1, f"{name}: expected one application/sql content, got {len(sql_entries)}"
    return base64.b64decode(sql_entries[0]["data"]).decode("utf-8")


def _resources(slug: str) -> List[str]:
    lines = (SAMPLES / slug / "resources.ndjson").read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.strip()]


def _stage(con, lines: List[str], table: str) -> None:
    con.execute(f"CREATE TABLE {table} (resource JSON)")
    for i in range(0, len(lines), 150):
        chunk = lines[i : i + 150]
        con.execute(f"INSERT INTO {table} VALUES " + ", ".join("(?)" for _ in chunk), chunk)


def _connection():
    pytest.importorskip("duckdb")
    import duckdb

    import fhir4ds

    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    fhir4ds.register(connection)
    return connection


def _run_manifest_path(con, library_sql: str) -> List[tuple]:
    """The manifest path, as the browser worker ran it: the plan's DDL, then the Library's SQL."""
    plan = build_composition_plan(MANIFEST)
    schema = plan["schema"]
    con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    sql_by_view: Dict[str, str] = {}
    columns_by_view: Dict[str, List[str]] = {}
    for view in render_view_sqls(plan, MANIFEST.parent, "__vd_src"):
        con.execute(f'CREATE OR REPLACE VIEW {view["table_sql"]} AS\n{view["sql"]}')
        sql_by_view[view["name"]] = view["sql"]
        columns_by_view[view["name"]] = [d[0] for d in con.execute(f'SELECT * FROM {view["table_sql"]} LIMIT 0').description]
    for statement in render_composition_ddl(plan, columns_by_view, sql_by_view=sql_by_view):
        con.execute(statement)
    return con.execute(library_sql).fetchall()


def _library_for(node: Dict[str, Any], views: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The Query node as the Library ``plan_sqlquery`` takes (the shape the browser builder emits)."""
    return {
        "resourceType": "Library",
        "id": node["label"],
        "status": "draft",
        "url": node["resource"],
        "meta": {"profile": ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]},
        "type": {"coding": [{"system": "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", "code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": base64.b64encode(node["sql"].encode("utf-8")).decode("ascii")}],
        "relatedArtifact": [
            {"type": "depends-on", "label": view["label"], "resource": view["resource"], "display": view["label"]}
            for view in views
        ],
    }


def _run_composition(con, document: Dict[str, Any]) -> List[tuple]:
    """The composition, as ``composeAndRun`` runs it: the plan's DDL, then the plan's SQL."""
    nodes = document["nodes"]
    views, query = nodes[:-1], nodes[-1]
    assert all(node["kind"] == "view" for node in views) and query["kind"] == "query"
    dependencies = {view["resource"]: view["viewDefinition"] for view in views}
    plan = plan_sqlquery(_library_for(query, views), dependencies, source_table=lambda canonical: "__vd_src")
    assert plan["sql"] == query["sql"]
    for statement in plan["ddl"]:
        con.execute(statement)
    return con.execute(plan["sql"]).fetchall()


def test_the_generator_would_write_exactly_the_committed_samples():
    result = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"--check reported a drift:\n{result.stdout}{result.stderr}"


@pytest.mark.parametrize("slug", list(TARGETS))
def test_every_omop_sample_is_a_composition_and_no_library_file_remains(slug: str):
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    assert document["compose"] == 3
    labels = [node["label"] for node in document["nodes"]]
    assert len(labels) == len(set(labels)), labels
    query = document["nodes"][-1]
    assert query["kind"] == "query"
    assert [node["label"] for node in document["nodes"][:-1]] == query["dependsOn"]
    assert "omop." not in query["sql"], "the Query refers to views by label, never omop.<name>"
    assert not (SAMPLES / slug / "viewdefinition.json").exists(), "the old Library file is gone (plan A5-3)"


@pytest.mark.parametrize("slug", list(TARGETS))
def test_the_composition_answers_what_the_manifest_path_answered(slug: str):
    library_file, pinned_rows = TARGETS[slug]
    library_sql = _library_sql(library_file)
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    # The Query is the Library's SQL with ONLY the view references rewritten (omop.<name> -> "<name>").
    assert _QUALIFIED.sub(lambda m: f'"{m.group(1)}"', library_sql) == document["nodes"][-1]["sql"]

    lines = _resources(slug)
    before = _connection()
    _stage(before, lines, "__vd_src")
    manifest_rows = _run_manifest_path(before, library_sql)
    manifest_columns = [d[0] for d in before.description]

    after = _connection()
    _stage(after, lines, "__vd_src")
    composition_rows = _run_composition(after, document)
    composition_columns = [d[0] for d in after.description]

    assert len(manifest_rows) == pinned_rows
    assert len(composition_rows) == pinned_rows
    assert composition_columns == manifest_columns
    concept_maps = sum(json.loads(line).get("resourceType") == "ConceptMap" for line in lines)
    print(
        f"{slug}: staged {len(lines)} resources ({concept_maps} ConceptMap) | "
        f"manifest {len(manifest_rows)} rows / {len(manifest_columns)} columns | "
        f"composition {len(composition_rows)} rows / {len(composition_columns)} columns"
    )
    assert Counter(map(repr, composition_rows)) == Counter(map(repr, manifest_rows))
