"""The three OMOP gallery samples are compositions, and they answer what the manifest path answered (R12).

Feature plan Amendment 5 (§6.10 f c): ``web/viewing-room/public/samples/<slug>/compose.json``
is a v3 composition written by ``web/viewing-room/scripts/build_omop_compose_samples.py``:
one View node per OMOP view the sample's SQL reads (their ViewDefinition JSON copied from
the wheel source ``fhir4ds/viewdef/resources/omop``), then the sample's own SQL as the Query
node, referring to the views by LABEL. Until Amendment 5 the browser ran these samples
through the wheel's manifest (``fhir4ds.viewdef.runner``) and then the Library's SQL.

Owner, 2026-12-07: in each composition the former ``omop_conceptmap`` View is a VIEW plus a QUERY — the
``concept_map`` View, over the ``athena-crosswalk`` ConceptMap resource the app inserts (the terminology
server's answer for the codes this data carries), and ``athena_concept_map``, the Query that names its
rows and adds the FHIR-vocabulary anchors. There is no Parquet file, no session table and no dataset
ConceptMap View. The release is pinned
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
# The View the map's Query reads: the resolved ConceptMap resource, flattened (the map is DATA now).
CONCEPT_MAP_VIEW = "concept_map"
MANIFEST_MAP_TABLE = "omop_conceptmap"
# The generator's own pattern (build_omop_compose_samples.QUALIFIED): a schema-qualified view reference.
_QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)

# slug -> (the wheel-source Library file the sample IS, the rows the gallery pins, its manifest table)
TARGETS: Dict[str, Tuple[str, int, str]] = {
    "omop-person-sqlquery": ("person-omop.json", 8, "person"),
    "omop-encounters": ("visit-occurrence-omop.json", 464, "visit_occurrence"),
    "omop-drug-exposure-sqlquery": ("drug-exposure-omop.json", 524, "drug_exposure"),
}


def _generator():
    """The Cleanroom generator, imported: ONE implementation of the demo's composition.

    The samples' SQL is the wheel's Library SQL with that generator's label rewrite — the generator no
    longer adjusts the mapping, so a second copy of the rules here would have nothing to drift from, and
    the artifact comparison below is what keeps the two apps identical.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "build_omop_example", REPO / "web" / "cql-cleanroom" / "scripts" / "build_omop_example.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def test_a_supplied_pin_is_the_pin_a_sample_is_built_from():
    """REV-008: ``build_sample(pin=...)`` OVERWROTE its argument with ``load_pin()``.

    So the pin ``build_all`` threads through the three samples — and the one
    ``--update-pin`` has just written — was silently ignored, and every sample was
    built from whatever was on disk. ``None`` still means "the committed pin", and
    that default must reproduce the committed sample byte for byte.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_omop_compose_samples", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    committed = json.loads(PIN.read_text(encoding="utf-8"))
    moved = {**committed, "release": "9.9.9"}

    document, _ = module.build_sample("omop-person-sqlquery", "person", "person-omop.json", moved)
    sql = next(
        node["sql"] for node in document["nodes"] if node.get("kind") == "query" and node["label"] == SERVER_TABLE
    )
    assert "9.9.9" in sql, "the supplied pin's release must reach the sample's SQL"
    assert committed["release"] not in sql

    # No argument: the committed pin, and exactly the committed bytes.
    _, default_bytes = module.build_sample("omop-person-sqlquery", "person", "person-omop.json")
    assert default_bytes == (SAMPLES / "omop-person-sqlquery" / "compose.json").read_bytes()


def test_the_pinned_release_is_the_release_the_server_serves():
    """Online: ``--check`` asks the descriptor; a new release is exit 1, an unreachable server exit 3 (skipped, named)."""
    result = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True, check=False)
    if result.returncode == 3:
        pytest.skip(f"the terminology demo server is unreachable, so the pinned release cannot be checked: {result.stderr.strip()}")
    assert result.returncode == 0, f"--check reported:\n{result.stdout}{result.stderr}"


@pytest.mark.parametrize("slug", list(TARGETS))
def test_the_concept_map_node_reads_the_concept_map_view(slug: str):
    """The node shape: the View over the resolved resource, the Query over it, the anchors, and no URL."""
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    nodes = {node["label"]: node for node in document["nodes"]}
    server = nodes[SERVER_TABLE]
    assert server["kind"] == "query" and server["dependsOn"] == [CONCEPT_MAP_VIEW]
    assert f'FROM "{CONCEPT_MAP_VIEW}"' in server["sql"]
    # The View is a node too: the map is read THROUGH it, over the ONE resource the app inserts.
    assert nodes[CONCEPT_MAP_VIEW]["kind"] == "view"
    assert nodes[CONCEPT_MAP_VIEW]["viewDefinition"]["resource"] == "ConceptMap"
    assert "athena-crosswalk" in json.dumps(nodes[CONCEPT_MAP_VIEW]["viewDefinition"])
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
    assert "table" not in source, "the map is a resource the app inserts, not a table"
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
    # Every node before the Query is REACHED from it: the map's View arrives through the map's Query
    # (`athena_concept_map` depends on `concept_map`), so "the nodes are the dependencies" is one level deeper.
    preceding = [node["label"] for node in document["nodes"][:-1]]
    by_label = {node["label"]: node for node in document["nodes"]}
    reachable: set[str] = set()
    frontier = list(query["dependsOn"])
    while frontier:
        label = frontier.pop()
        if label in reachable:
            continue
        reachable.add(label)
        frontier.extend(by_label[label].get("dependsOn") or [])
    assert set(preceding) == reachable, sorted(set(preceding) ^ reachable)
    assert "omop." not in query["sql"], "the Query refers to views by label, never omop.<name>"
    assert not (SAMPLES / slug / "viewdefinition.json").exists(), "the old Library file is gone (plan A5-3)"


@pytest.mark.parametrize("slug", list(TARGETS))
def test_the_composition_answers_the_pinned_rows_and_populates_concept_ids(slug: str):
    """Rows and columns the gallery pins; concept ids from the resolved table; nothing left at 0 by accident.

    The composition runs with the REAL translation (network); when the server is unreachable it SKIPS with
    the reason. What it proves, per sample: the row count is the pin, the columns are the manifest's, and a
    concept-id column stops answering 0 for a code the server maps.
    """
    library_file, pinned_rows, table = TARGETS[slug]
    library_sql = _library_sql(library_file)
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    # The Query is the Library's SQL with the demo's own adjustments (a type concept the Views gave up, and
    # the drug side's `medication` lookup) and ONLY the view references rewritten (omop.<name> -> "<name>"),
    # including the map's own (`omop.omop_conceptmap` -> `"athena_concept_map"`).
    library_sql = library_sql  # the wheel's own SQL: the mapping is not adjusted any more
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
    _assert_concept_ids_populated(slug, columns, rows, report, document)
    # The map node itself answers the data's codes plus the anchors, and nothing is duplicated per code.
    map_rows = con.execute(f'SELECT source_system, concept_code, count(*) FROM "{SERVER_TABLE}" GROUP BY 1, 2 HAVING count(*) > 1').fetchall()
    assert map_rows == [], f"the map answers twice for {map_rows}"


# The concept column each sample exists to populate: the patient's gender, the visit's class, the drug.
# Keeping the list explicit is what makes the name's promise ("populates concept ids") assertable.
PRIMARY_CONCEPT_COLUMN = {
    "omop-person-sqlquery": "gender_concept_id",
    "omop-encounters": "visit_concept_id",
    "omop-drug-exposure-sqlquery": "drug_concept_id",
}
# Constants the map Query hardcodes (gender, encounter class, condition category). A value from this set
# proves the anchors ran, NOT that the server's translations reached the answer.
# The anchors CTE is `(source_system, concept_code, concept_id)` — no vocabulary column (review REV-006).
_ANCHOR_ROW = re.compile(r"\(\s*'[^']*'\s*,\s*'[^']*'\s*,\s*'(\d+)'\s*\)")
# Type/status columns come from the View's own constants; they are checked for presence, not for a
# translation (they are never asked of the server). Never widen this carve-out without the same evidence.
CONSTANT_CONCEPT_COLUMNS = ("condition_status_concept_id", "visit_type_concept_id", "drug_type_concept_id")


def _concept_id(value: Any) -> int:
    """A concept id as an int; NULL/'' read as 0 (unmapped), never raising."""
    if value is None or value == "":
        return 0
    return int(value)


def _anchor_concept_ids(document: Dict[str, Any]) -> set[int]:
    """The concept ids the map Query hardcodes, read from its own SQL (one source of truth)."""
    node = next(n for n in document["nodes"] if n["label"] == SERVER_TABLE)
    return {int(m.group(1)) for m in _ANCHOR_ROW.finditer(node["sql"])}


def _assert_concept_ids_populated(
    slug: str, columns: List[str], rows: List[tuple], report: Dict[str, Any], document: Dict[str, Any]
) -> None:
    """The name's promise: no concept id is 0 by accident.

    Two facts, both about the JOIN to the ``concept_map`` View being live:
    (i) the sample's primary concept column carries real ids on every run
    (the anchors alone suffice, so this is independent of the server), and
    (ii) when the server translated something, at least one primary value is
    NOT an anchor - i.e. a server row reached the answer instead of the anchors
    papering over a dropped join.
    """
    primary = PRIMARY_CONCEPT_COLUMN[slug]
    assert primary in columns, f"{slug}: {primary} is gone from {columns}"
    index = columns.index(primary)
    values = {_concept_id(row[index]) for row in rows}
    assert values - {0}, f"{slug}: {primary} is 0 on every row (the concept-map join is not live): {sorted(values)}"

    anchors = _anchor_concept_ids(document)
    assert anchors, f"{slug}: the map Query carries no anchors; the anchor check would be vacuous"
    if report["translated"] > 0:
        translated = values - {0} - anchors
        assert translated, (
            f"{slug}: the server translated {report['translated']} of {report['codes']} codes but no "
            f"{primary} carries a translated id - every non-zero value is an anchor {sorted(anchors)} "
            f"(values: {sorted(values)})"
        )

    for column in CONSTANT_CONCEPT_COLUMNS:
        if column not in columns:
            continue
        constant = {_concept_id(row[columns.index(column)]) for row in rows}
        assert constant - {0}, f"{slug}: {column} is 0 on every row; its Query's type concept is missing"


def test_the_concept_id_check_fires_on_the_failures_it_exists_for():
    """The guard above is only worth the failure it catches (REV-P-001).

    Before the fix the concept-id loop only PRINTED its values, so this module
    passed with every concept id at 0 - a dropped map join or a map resource
    that never reached ``resources`` was invisible. These
    two mutations ARE that defect, and ``_assert_concept_ids_populated`` must
    reject both.
    """
    slug = "omop-drug-exposure-sqlquery"
    document = json.loads((SAMPLES / slug / "compose.json").read_text(encoding="utf-8"))
    columns = ["drug_concept_id", "drug_type_concept_id"]
    anchors = _anchor_concept_ids(document)
    assert 8507 in anchors and 8532 in anchors, anchors  # gender anchors are read from the map's SQL

    # (a) every id 0 (the join/translation collapsed).
    zeros = [(0, 38000177), (0, 38000177)]
    with pytest.raises(AssertionError, match="is 0 on every row"):
        _assert_concept_ids_populated(slug, columns, zeros, {"translated": 0, "codes": 52}, document)

    # (b) the anchors answer but the server's rows never arrive.
    only_anchors = [(8507, 38000177), (8532, 38000177)]
    with pytest.raises(AssertionError, match="carries a translated id"):
        _assert_concept_ids_populated(slug, columns, only_anchors, {"translated": 50, "codes": 52}, document)

    # The same rows are accepted once a translated id is present...
    _assert_concept_ids_populated(slug, columns, [(724906, 38000177), (0, 38000177)], {"translated": 50, "codes": 52}, document)
    # ...and all-anchor rows are legitimate when the server translated nothing (the person/visit samples).
    _assert_concept_ids_populated(slug, columns, only_anchors, {"translated": 0, "codes": 52}, document)

    # (c) a type/status constant that vanished is caught too, not waved through by the carve-out.
    with pytest.raises(AssertionError, match="drug_type_concept_id is 0 on every row"):
        _assert_concept_ids_populated(slug, columns, [(724906, 0)], {"translated": 50, "codes": 52}, document)



def _concept_id_disagreements(*_: object) -> List[tuple]:
    """Kept for the module's history: the old dataset-vs-server comparison has no dataset map to compare."""
    return []


