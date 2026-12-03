"""The three OMOP gallery samples are compositions, and they answer what the manifest path answered (R12).

Feature plan Amendment 5 (§6.10 f c): ``web/viewing-room/public/samples/<slug>/compose.json``
is a v3 composition written by ``web/viewing-room/scripts/build_omop_compose_samples.py``:
one View node per OMOP view the sample's SQL reads (their ViewDefinition JSON copied from
the wheel source ``fhir4ds/viewdef/resources/omop``), then the sample's own SQL as the Query
node, referring to the views by LABEL. Until Amendment 5 the browser ran these samples
through the wheel's manifest (``fhir4ds.viewdef.runner``) and then the Library's SQL.

Ruling R23 (2026-12-03): in each composition the former ``omop_conceptmap`` View is TWO nodes —
``dataset_conceptmap`` (that same View) and a QUERY labelled ``omop_conceptmap`` (so the dependent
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
PIN = REPO / "web" / "viewing-room" / "scripts" / "omop_concept_map_pin.json"
SERVER_TABLE = "omop_conceptmap"
DATASET_TABLE = "dataset_conceptmap"
# The generator's own pattern (build_omop_compose_samples.QUALIFIED): a schema-qualified view reference.
_QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)

# slug -> (the wheel-source Library file the sample IS, the rows the gallery pins)
TARGETS: Dict[str, Tuple[str, int]] = {
    "omop-person-sqlquery": ("person-omop.json", 8),
    "omop-encounters": ("visit-occurrence-omop.json", 464),
    "omop-drug-exposure-sqlquery": ("drug-exposure-omop.json", 524),
}
# slug -> (the column naming a row's source code, how many rows gain a concept id the DATASET map does not hold
# and the SERVER map does — measured 2026-12-03 on release 2026.11.16.1: the medications fixture's ConceptMap has
# no CVX, ICD-9-CM or NDC codes for its immunizations, so the manifest path answered 0 there).
SERVER_MAPS_BEYOND_DATASET: Dict[str, Tuple[str, int]] = {"omop-drug-exposure-sqlquery": ("drug_source_value", 106)}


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


def _server_file() -> str:
    """The pinned server file, reachable — else the test that reads it SKIPS, saying why."""
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(urllib.request.Request(pin["file_url"], headers={"Range": "bytes=0-0"}), timeout=30) as response:
            etag = response.headers.get("ETag", "").strip('"')
    except (urllib.error.URLError, OSError) as err:
        pytest.skip(f"the terminology demo server is unreachable, so the pinned concept map cannot be read: {err}")
    assert etag == pin["md5"], f"the server file's ETag {etag!r} is not the pinned md5 {pin['md5']!r}"
    return pin["file_url"]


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
def test_the_concept_map_node_reads_the_server_and_supplements_from_the_dataset(slug: str):
    """R23's node shape: same label, depends on the dataset View, reads the PINNED file, anti-joins it."""
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    nodes = {node["label"]: node for node in document["nodes"]}
    server, dataset = nodes[SERVER_TABLE], nodes[DATASET_TABLE]
    assert server["kind"] == "query" and server["dependsOn"] == [DATASET_TABLE]
    assert dataset["kind"] == "view" and dataset["viewDefinition"]["resource"] == "ConceptMap"
    assert f"read_parquet('{pin['file_url']}')" in server["sql"]
    assert "UNION ALL" in server["sql"] and f'FROM "{DATASET_TABLE}" AS d' in server["sql"]
    assert "ANTI JOIN server_map ON" in server["sql"]
    # No list of codes, no other URL, and the browser never calls the descriptor.
    assert server["sql"].count("https://") == 1
    assert server["sql"].count(pin["descriptor_url"]) == 1, "the descriptor URL appears only as the pinned file's prefix, never as a call of its own"
    assert document["sources"] == [
        {"url": pin["file_url"], "release": pin["release"], "md5": pin["md5"], "row_count": pin["row_count"], "size_bytes": pin["size_bytes"], "used_by": [SERVER_TABLE]}
    ]


@pytest.mark.parametrize("slug", list(TARGETS))
def test_every_omop_sample_is_a_composition_and_no_library_file_remains(slug: str):
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    assert document["compose"] == 3
    labels = [node["label"] for node in document["nodes"]]
    assert len(labels) == len(set(labels)), labels
    query = document["nodes"][-1]
    assert query["kind"] == "query"
    assert [node["label"] for node in document["nodes"][:-1] if node["label"] != DATASET_TABLE] == query["dependsOn"]
    assert "omop." not in query["sql"], "the Query refers to views by label, never omop.<name>"
    assert not (SAMPLES / slug / "viewdefinition.json").exists(), "the old Library file is gone (plan A5-3)"


@pytest.mark.parametrize("slug", list(TARGETS))
def test_the_composition_answers_what_the_manifest_path_answered(slug: str):
    library_file, pinned_rows = TARGETS[slug]
    """Rows and column values equal the manifest path's; a concept-id disagreement is NAMED, never passed over.

    The composition path runs with the REAL pinned server file (network); when the server is unreachable
    that half is skipped with the reason — the manifest half is desktop-only.
    """
    library_sql = _library_sql(library_file)
    url = _server_file()
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    # The Query is the Library's SQL with ONLY the view references rewritten (omop.<name> -> "<name>").
    assert _QUALIFIED.sub(lambda m: f'"{m.group(1)}"', library_sql) == document["nodes"][-1]["sql"]

    lines = _resources(slug)
    before = _connection()
    _stage(before, lines, "__vd_src")
    manifest_rows = _run_manifest_path(before, library_sql)
    manifest_columns = [d[0] for d in before.description]

    after = _connection(http=True)
    _stage(after, lines, "__vd_src")
    composition_rows = _run_composition(after, document)
    composition_columns = [d[0] for d in after.description]

    # The concept-map TABLE the composition builds: exactly the former View's columns, names, order and types.
    former = before.execute(f"DESCRIBE omop.{SERVER_TABLE}").fetchall()
    built = after.execute(f'DESCRIBE "{SERVER_TABLE}"').fetchall()
    assert [(c[0], c[1]) for c in built] == [(c[0], c[1]) for c in former], (built, former)

    disagreements = _concept_id_disagreements(before, after)
    supplement = after.execute(
        f"""
        SELECT o.source_system, o.concept_code, o.concept_id
        FROM "{SERVER_TABLE}" AS o
        WHERE EXISTS (SELECT 1 FROM "{DATASET_TABLE}" AS d
                      WHERE d.source_system = o.source_system AND d.concept_code = o.concept_code)
          AND NOT EXISTS (SELECT 1 FROM read_parquet(?) AS p
                          WHERE p.source_system_uri = o.source_system AND p.source_code = o.concept_code)
        ORDER BY 1, 2, 3
        """,
        [url],
    ).fetchall()
    # Every pair the dataset holds that the server lacks MUST still answer from the dataset, under the dataset's own id.
    unsupplemented = after.execute(
        f"""
        SELECT DISTINCT d.source_system, d.concept_code FROM "{DATASET_TABLE}" AS d
        WHERE d.concept_code IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM read_parquet(?) AS p
                          WHERE p.source_system_uri = d.source_system AND p.source_code = d.concept_code)
          AND NOT EXISTS (SELECT 1 FROM "{SERVER_TABLE}" AS o
                          WHERE o.source_system = d.source_system AND o.concept_code = d.concept_code AND o.concept_id = d.concept_id)
        """,
        [url],
    ).fetchall()
    concept_maps = sum(json.loads(line).get("resourceType") == "ConceptMap" for line in lines)
    source_column, expected_server_only = SERVER_MAPS_BEYOND_DATASET.get(slug, (None, 0))
    print(
        f"{slug}: staged {len(lines)} resources ({concept_maps} ConceptMap) | "
        f"manifest {len(manifest_rows)} rows / {len(manifest_columns)} columns | "
        f"composition {len(composition_rows)} rows / {len(composition_columns)} columns | read {url} | "
        f"concept-map table: {len(built)} columns = the former View's | supplemented from the dataset {len(supplement)} rows "
        f"{[tuple(r[:2]) for r in supplement]!r} | concept-id disagreements {len(disagreements)}"
    )
    assert not disagreements, "the server map and the dataset map disagree on these concept ids:\n" + "\n".join(map(repr, disagreements))
    assert not unsupplemented, "pairs the dataset holds and the server lacks, but the composition does not answer:\n" + "\n".join(map(repr, unsupplemented))
    assert len(manifest_rows) == pinned_rows
    assert len(composition_rows) == pinned_rows
    assert composition_columns == manifest_columns

    # What may differ: ONLY a concept id the dataset map did not hold (0) and the server map does. Nothing else.
    concept_columns = [i for i, column in enumerate(manifest_columns) if column.endswith("_concept_id")]
    other = [i for i, column in enumerate(manifest_columns) if i not in concept_columns]
    key = lambda row: tuple(row[i] for i in other)  # noqa: E731
    by_key_manifest = {key(row): row for row in manifest_rows}
    by_key_composition = {key(row): row for row in composition_rows}
    assert len(by_key_manifest) == len(manifest_rows) and len(by_key_composition) == len(composition_rows), "a row's non-concept columns are not a key here; the comparison below needs another one"
    assert set(by_key_manifest) == set(by_key_composition), "the rows themselves differ, not only a concept id"
    server_only: Dict[tuple, List[int]] = {}
    for row_key, manifest_row in by_key_manifest.items():
        composition_row = by_key_composition[row_key]
        for i in concept_columns:
            if manifest_row[i] == composition_row[i]:
                continue
            source_value = row_key[other.index(manifest_columns.index(source_column))] if source_column in manifest_columns else None
            assert manifest_row[i] == 0 and composition_row[i] != 0, (
                f"a concept id changed in a way the server map does not explain: {manifest_columns[i]} "
                f"{manifest_row[i]!r} -> {composition_row[i]!r} on {row_key!r}"
            )
            server_only.setdefault(source_value, []).append(composition_row[i])
    named = after.execute(
        f"SELECT DISTINCT source_system_uri, source_code, concept_id FROM read_parquet(?) WHERE source_code IN ({', '.join('?' for _ in server_only)}) ORDER BY 2, 1",
        [url, *server_only],
    ).fetchall() if server_only else []
    print(
        f"{slug}: {sum(len(v) for v in server_only.values())} rows gain a concept id the dataset map lacks (were 0), "
        f"from the server's map of {len(named)} (system, code) pairs: {[(r[1], r[0].rsplit('/', 1)[-1], r[2]) for r in named]!r}"
    )
    assert sum(len(v) for v in server_only.values()) == expected_server_only, (
        "the number of rows whose concept id comes from the server alone changed; name the new pairs above before re-pinning"
    )
    for i, column in enumerate(manifest_columns):
        if i in concept_columns:
            continue
        assert Counter(repr(row[i]) for row in composition_rows) == Counter(repr(row[i]) for row in manifest_rows), column


def _concept_id_disagreements(before, after) -> List[tuple]:
    """(system, code, dataset concept id, server concept id) for every pair BOTH maps hold with DIFFERENT ids.

    The dataset's view lives in the ``before`` connection and the composition's in ``after``, so the dataset
    pairs travel as a VALUES list (the dataset map is small: tens of pairs).
    """
    pairs = before.execute(f"SELECT DISTINCT source_system, concept_code, concept_id FROM omop.{SERVER_TABLE}").fetchall()
    values = ", ".join("(?, ?, ?)" for _ in pairs)
    flat = [v for row in pairs for v in row]
    return after.execute(
        f"""
        SELECT p.source_system, p.concept_code, p.concept_id AS dataset_concept_id, s.concept_id AS server_concept_id
        FROM (VALUES {values}) AS p(source_system, concept_code, concept_id)
        JOIN "{SERVER_TABLE}" AS s ON s.source_system = p.source_system AND s.concept_code = p.concept_code
        WHERE s.concept_id <> p.concept_id AND p.concept_id IS NOT NULL AND s.concept_name IS NULL
        ORDER BY 1, 2
        """,
        flat,
    ).fetchall()
def _concept_id_disagreements(before, after) -> List[tuple]:
    """(system, code, dataset concept id, server concept id) for every pair BOTH maps hold with DIFFERENT ids.

    The dataset's view lives in the ``before`` connection and the composition's in ``after``, so the dataset
    pairs travel as a VALUES list (the dataset map is small: tens of pairs).
    """
    pairs = before.execute(f"SELECT DISTINCT source_system, concept_code, concept_id FROM omop.{SERVER_TABLE}").fetchall()
    values = ", ".join("(?, ?, ?)" for _ in pairs)
    flat = [v for row in pairs for v in row]
    return after.execute(
        f"""
        SELECT p.source_system, p.concept_code, p.concept_id AS dataset_concept_id, s.concept_id AS server_concept_id
        FROM (VALUES {values}) AS p(source_system, concept_code, concept_id)
        JOIN "{SERVER_TABLE}" AS s ON s.source_system = p.source_system AND s.concept_code = p.concept_code
        WHERE s.concept_id <> p.concept_id AND p.concept_id IS NOT NULL AND s.concept_name IS NULL
        ORDER BY 1, 2
        """,
        flat,
    ).fetchall()
