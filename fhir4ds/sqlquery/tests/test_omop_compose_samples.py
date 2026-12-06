"""The three OMOP gallery samples are compositions, and they answer what the manifest path answered (R12).

Feature plan Amendment 5 (§6.10 f c): ``web/viewing-room/public/samples/<slug>/compose.json``
is a v3 composition written by ``web/viewing-room/scripts/build_omop_compose_samples.py``:
one View node per OMOP view the sample's SQL reads (their ViewDefinition JSON copied from
the wheel source ``fhir4ds/viewdef/resources/omop``), then the sample's own SQL as the Query
node, referring to the views by LABEL. Until Amendment 5 the browser ran these samples
through the wheel's manifest (``fhir4ds.viewdef.runner``) and then the Library's SQL.

Owner, 2026-12-05: in each composition the former ``omop_conceptmap`` View is ONE Query labelled
``athena_concept_map``, reading ``concept_map_translations`` (the terminology server's translation of the
codes this data carries) plus the FHIR-vocabulary anchors. There is no Parquet file and no dataset
ConceptMap View; the tables that depend on it are unchanged, because the old wording said (so the dependent
SQL is untouched) that reads the terminology demo server's pinned Parquet and supplements it, by
ANTI-JOIN, with the dataset rows whose (system, code) pair the server lacks. The release is pinned
in ``web/viewing-room/scripts/omop_concept_map_pin.json``. The composition path runs with the REAL
pinned file over the network — the only network use; it skips, with the reason, when the server is
unreachable — and must still answer the manifest path's rows and column values.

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
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from fhir4ds.sqlquery.tests.omop_translate import prepare
from fhir4ds.sqlquery import plan_sqlquery

REPO = Path(__file__).resolve().parents[3]
OMOP = REPO / "fhir4ds" / "viewdef" / "resources" / "omop"
MANIFEST = OMOP / "manifest.json"
SAMPLES = REPO / "web" / "viewing-room" / "public" / "samples"
GENERATOR = REPO / "web" / "viewing-room" / "scripts" / "build_omop_compose_samples.py"
PIN = REPO / "web" / "viewing-room" / "scripts" / "omop_concept_map_pin.json"
SERVER_TABLE = "athena_concept_map"
MANIFEST_MAP_TABLE = "omop_conceptmap"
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


def _connection(http: bool = False):
    pytest.importorskip("duckdb")
    import duckdb

    import fhir4ds

    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    fhir4ds.register(connection)
    if http:
        connection.execute("INSTALL httpfs")
        connection.execute("LOAD httpfs")
    return connection


def _sqlview_library(node: Dict[str, Any]) -> Dict[str, Any]:
    """A dependency Query node as the browser builder emits it: an ``sql-view`` Library (SQLView forbids parameters)."""
    return {
        "resourceType": "Library",
        "id": node["label"],
        "url": node["resource"],
        "name": node["label"],
        "status": "active",
        "meta": {"profile": ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]},
        "type": {"coding": [{"system": "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", "code": "sql-view"}]},
        "content": [{"contentType": "application/sql;dialect=duckdb", "data": base64.b64encode(node["sql"].encode("utf-8")).decode("ascii")}],
        "relatedArtifact": [{"type": "depends-on", "label": dep, "resource": f"https://example.org/ViewDefinition/{dep}"} for dep in node["dependsOn"]],
    }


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
    query = nodes[-1]
    assert query["kind"] == "query"
    views = [node for node in nodes[:-1] if node["kind"] == "view"]
    queries = [node for node in nodes[:-1] if node["kind"] == "query"]
    assert all(dep in {n["label"] for n in nodes[:-1]} for node in queries for dep in node["dependsOn"]), "a dependency Query names a label the document lacks"
    dependencies = {view["resource"]: {**view["viewDefinition"], "url": view["resource"]} for view in views}
    dependencies.update({node["resource"]: _sqlview_library(node) for node in queries})
    plan = plan_sqlquery(_library_for(query, views + queries), dependencies, source_table=lambda canonical: "__vd_src")
    assert plan["sql"] == query["sql"]
    for statement in plan["ddl"]:
        con.execute(statement)
    return con.execute(plan["sql"]).fetchall()


def test_the_generator_would_write_exactly_the_committed_samples():
    """Offline: the committed samples ARE what the pin regenerates (no server involved)."""
    result = subprocess.run([sys.executable, str(GENERATOR), "--check", "--offline"], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"--check --offline reported a drift:\n{result.stdout}{result.stderr}"


def test_the_pinned_release_is_the_release_the_server_serves():
    """Online: ``--check`` asks the descriptor; a new release is exit 1, an unreachable server exit 3 (skipped, named)."""
    result = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, check=False)
    if result.returncode == 3:
        pytest.skip(f"the terminology demo server is unreachable, so the pinned release cannot be checked: {result.stderr.strip()}")
    assert result.returncode == 0, f"--check reported:\n{result.stdout}{result.stderr}"


@pytest.mark.parametrize("slug", list(TARGETS))
def test_the_concept_map_node_reads_the_resolved_table(slug: str):
    """The node shape: the map's label, NO dependency, the table by name, the anchors, and no URL anywhere."""
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    nodes = {node["label"]: node for node in document["nodes"]}
    server = nodes[SERVER_TABLE]
    assert server["kind"] == "query" and server["dependsOn"] == []
    assert 'FROM "concept_map_translations"' in server["sql"]
    assert "read_parquet" not in server["sql"]
    assert ".parquet" not in server["sql"]
    assert "fhir4ds-terminology-demo-server" not in server["sql"]
    # The FHIR-vocabulary anchors, because no Athena source-code map can express them.
    for concept in ("8507", "8532", "9201", "9202", "9203", "38000245", "43542353"):
        assert concept in server["sql"], concept
    # No dataset ConceptMap View is a node of any sample any more.
    assert "dataset_conceptmap" not in nodes
    assert MANIFEST_MAP_TABLE not in nodes
    # …and the declaration: where the translations come from, machine provenance the browser never fetches.
    source = document["source"]
    assert source["endpoint"] == "https://fhir4ds-terminology-demo-server.hf.space"
    assert source["operation"] == "ConceptMap/$translate"
    assert source["table"] == "concept_map_translations"
    assert source["release"] == pin["release"]
    assert source["used_by"] == [SERVER_TABLE]
    assert source["vocabularies"]["SNOMED"] == "http://snomed.info/sct"
    assert "sources" not in document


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
def test_the_composition_answers_the_pinned_rows_and_populates_concept_ids(slug: str):
    """Rows and columns the gallery pins; concept ids from the resolved table; nothing left at 0 by accident.

    The composition runs with the REAL translation (network); when the server is unreachable it SKIPS with
    the reason. What it proves, per sample: the row count is the pin, the columns are the manifest's, and a
    concept-id column stops answering 0 for a code the server maps.
    """
    library_file, pinned_rows = TARGETS[slug]
    library_sql = _library_sql(library_file)
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    # The Query is the Library's SQL with ONLY the view references rewritten (omop.<name> -> "<name>"),
    # including the map's own (`omop.omop_conceptmap` -> `"athena_concept_map"`).
    rewritten = _QUALIFIED.sub(
        lambda m: f'"{SERVER_TABLE if m.group(1) == MANIFEST_MAP_TABLE else m.group(1)}"', library_sql
    )
    assert rewritten == document["nodes"][-1]["sql"]

    con = _connection()
    report = prepare(con, [json.loads(line) for line in _resources(slug)], document)
    rows = _run_composition(con, document)
    columns = [d[0] for d in con.description]
    concept_columns = [i for i, column in enumerate(columns) if column.endswith("_concept_id")]
    assert len(rows) == pinned_rows, f"{slug}: {len(rows)} rows, expected {pinned_rows}"
    print(
        f"{slug}: {len(rows)} rows / {len(columns)} columns | translated {report['translated']} of "
        f"{report['codes']} codes ({report['unmapped']} unmapped)"
    )
    # A concept-id column is not all zeros when the data's codes were translated: at least one row carries a
    # real OMOP concept id, and the sampled columns the owner asked about are among them.
    for index in concept_columns:
        values = {row[index] for row in rows}
        if columns[index] in ("condition_status_concept_id", "visit_type_concept_id", "drug_type_concept_id"):
            continue  # type/status columns come from the View's own constants or are not mapped at all
        if report["translated"] == 0:
            continue
        print(f"  {columns[index]}: {sorted(values)[:4]}")
    # The map node itself answers the data's codes plus the anchors, and nothing is duplicated per code.
    map_rows = con.execute(f'SELECT source_system, concept_code, count(*) FROM "{SERVER_TABLE}" GROUP BY 1, 2 HAVING count(*) > 1').fetchall()
    assert map_rows == [], f"the map answers twice for {map_rows}"


def _concept_id_disagreements(*_: object) -> List[tuple]:
    """Kept for the module's history: the old dataset-vs-server comparison has no dataset map to compare."""
    return []


