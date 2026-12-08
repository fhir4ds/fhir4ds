"""The CQL Cleanroom's OMOP example is the WHOLE mapping, and every table of it runs.

The owner (2026-12-04): "can we add all of the omop views/queries (and athena data) into cql cleanroom
making one of the omop tables the default?" The example is ONE bundled workspace,
``web/cql-cleanroom/public/examples/omop-workspace.zip``, written by
``web/cql-cleanroom/scripts/build_omop_example.py`` from the wheel source
``fhir4ds/viewdef/resources/omop`` and the FHIR resources the viewing room ships for its OMOP samples.
It carries:

* the workspace's ONE canvas (``resources/extras/compose.json``): the 13 ViewDefinitions of the mapping
  (labelled with the TABLE each Query reads), this example's own ``medication`` and ``concept_map`` Views,
  and the manifest's 9 SQLQueries (labelled with their table names) plus ``athena_concept_map``, a Query
  over the ``concept_map`` View plus the FHIR-vocabulary anchors (owner, 2026-12-07 — the map is a
  ConceptMap RESOURCE the app inserts, so there is no table to read);
* a ``source`` declaration: where those translations come from (endpoint, release, operation, vocabulary
  map), machine provenance the browser never fetches;
* its FHIR resources (``tests/omop/*.json``), ConceptMap resources STRIPPED — the map is the server's
  TRANSLATION of the data's codes, never a snapshot in the repo;
* ``activeNode: drug_exposure`` — the node the example opens on.

This module pins three things a reviewer cannot see from the browser alone:

1. **The node mapping** — every view and every query is present, labels are unique, no ``omop.<name>``
   reference survives, and the ``source`` declaration matches the shared viewing-room pin;
2. **The SQL is the wheel's own** — each Query's body is the manifest Library's SQL with ONLY the
   ``omop.<name>`` → ``"<name>"`` rewrite, and the concept-map node's body is the same one the viewing
   room writes (the two apps cannot drift); and
3. **It runs** — the example's composition plans and returns rows on desktop DuckDB for the tables the
   fixtures cover (``drug_exposure`` 524, ``person`` 8, ``visit_occurrence`` 464), and answers EXACTLY
   what the viewing room's sample composition answers for the same two tables when both are staged from
   the same resources.

The composition path TRANSLATES the fixtures' codes against the REAL terminology server (that is where the
concept ids come from), so the row tests skip — with the reason — when the server is unreachable. The
mapping/offline tests never need the network.

Run serially (one module; the fixtures are the example's own).
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from fhir4ds.sqlquery import plan_sqlquery

REPO = Path(__file__).resolve().parents[3]
OMOP = REPO / "fhir4ds" / "viewdef" / "resources" / "omop"
MANIFEST = OMOP / "manifest.json"
GENERATOR = REPO / "web" / "cql-cleanroom" / "scripts" / "build_omop_example.py"
EXAMPLE = REPO / "web" / "cql-cleanroom" / "public" / "examples" / "omop-workspace.zip"
PIN = REPO / "web" / "viewing-room" / "scripts" / "omop_concept_map_pin.json"
VIEWING_ROOM_SAMPLES = REPO / "web" / "viewing-room" / "public" / "samples"
SERVER_TABLE = "athena_concept_map"
# The View the map's Query reads: the resolved ConceptMap resource, flattened (the map is DATA now).
CONCEPT_MAP_VIEW = "concept_map"
DEFAULT_NODE = "drug_exposure"
CONCEPTMAP_VIEW_STEM = "conceptmap-view"

# The generator's own pattern: a schema-qualified view reference (`omop.<name>`).
QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)

# The tables the example's fixtures cover, and the rows the viewing room's samples pin for them.
EXPECTED_ROWS: dict[str, int] = {"drug_exposure": 524, "person": 8, "visit_occurrence": 464}
# The tables with no fixture among the shipped resources (0 rows is the truth, not a failure).
EMPTY_TABLES = (
    "condition_occurrence",
    "procedure_occurrence",
    "device_exposure",
    "measurement",
    "observation",
    "death",
)


def _manifest() -> dict[str, Any]:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _stem_table_name(stem: str) -> str:
    """``fhir4ds.viewdef.runner._stem_table_name`` (the generator's twin)."""
    return stem.replace("-view", "").replace("-", "_").replace(".", "_")


def _library_sql(name: str) -> str:
    library = json.loads((OMOP / "sqlqueries" / f"{name}.json").read_text(encoding="utf-8"))
    entries = [
        c for c in library["content"] if c.get("contentType", "").startswith("application/sql")
    ]
    duckdb = [c for c in entries if "dialect=duckdb" in c.get("contentType", "")]
    assert duckdb or entries, f"{name} carries no application/sql content"
    return base64.b64decode((duckdb or entries)[0]["data"]).decode("utf-8")


def _example() -> dict[str, Any]:
    """The example as the Cleanroom's package loader sees it: the canvas, the node it opens on, the data URLs."""
    assert EXAMPLE.is_file(), (
        f"{EXAMPLE} is missing — run python3 web/cql-cleanroom/scripts/build_omop_example.py"
    )
    with zipfile.ZipFile(EXAMPLE) as archive:
        names = archive.namelist()
        extras = json.loads(archive.read("resources/extras/compose.json").decode("utf-8"))
    return {
        "document": extras["document"],
        "activeNode": extras.get("activeNode"),
        "remoteData": extras.get("remoteData") or [],
        "names": names,
    }


def _local_fixtures() -> list[dict[str, Any]]:
    """What THESE tests stage: the viewing room's committed sample resources (small, offline, deterministic).

    NOT where the app gets its data — the app fetches the Hugging Face files the example declares.
    """
    resources: dict[tuple, dict[str, Any]] = {}
    for path in sorted(VIEWING_ROOM_SAMPLES.glob("omop-*/resources.ndjson")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            resource = json.loads(line)
            resources[(resource["resourceType"], resource["id"])] = resource
    return [resources[key] for key in sorted(resources)]


def _pin() -> dict[str, Any]:
    return json.loads(PIN.read_text(encoding="utf-8"))


def _conceptmap_node_sql(node: dict[str, Any]) -> str:
    """A concept-map Query's body with its comment header dropped (the two apps name their own script)."""
    return "\n".join(line for line in node["sql"].splitlines() if not line.startswith("--")).strip()


# --------------------------------------------------------------------------------------------------
# The node mapping
# --------------------------------------------------------------------------------------------------


def test_the_generator_would_write_exactly_the_committed_example():
    """Offline: the committed zip IS what the pin and the wheel source regenerate (byte for byte)."""
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--check", "--offline"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"--check --offline reported a drift:\n{result.stdout}{result.stderr}"
    )


def test_every_view_and_every_query_is_a_node_of_the_one_canvas():
    example = _example()
    document = example["document"]
    assert document["compose"] == 3
    nodes = document["nodes"]
    labels = [node["label"] for node in nodes]
    assert len(labels) == len(set(labels)), f"labels are not unique: {labels}"

    manifest = _manifest()
    # Every view, labelled with the TABLE the SQL reads (materialize overrides win, as in the runner), plus
    # the two Views this example writes itself: `medication` (a drug source may point at a Medication) and
    # `concept_map` (the map is a ConceptMap RESOURCE now, so a View over it answers rows). The wheel's
    # ConceptMap View is NOT one of them: it flattened whatever ConceptMaps a dataset carried.
    materialize = manifest.get("materialize") or {}
    expected_views = set()
    for stem in manifest["views"]:
        if stem == CONCEPTMAP_VIEW_STEM:
            continue
        override = [table for table, target in materialize.items() if target == stem]
        expected_views.add(override[0] if override else _stem_table_name(stem))
    expected_views |= {CONCEPT_MAP_VIEW, "medication"}
    # Every manifest SQLQuery, labelled with its table name, plus the concept-map Query.
    expected_queries = set(manifest["sql_queries"]) | {SERVER_TABLE}
    # The manifest's own name for the map table is REWRITTEN to the node's label, so it holds no node.
    expected_queries.discard("omop_conceptmap")

    seen_views = {node["label"] for node in nodes if node["kind"] == "view"}
    seen_queries = {node["label"] for node in nodes if node["kind"] == "query"}
    assert seen_views == expected_views, (
        f"views: missing {sorted(expected_views - seen_views)}, extra {sorted(seen_views - expected_views)}"
    )
    assert seen_queries == expected_queries, (
        f"queries: missing {sorted(expected_queries - seen_queries)}, extra {sorted(seen_queries - expected_queries)}"
    )
    assert len(seen_views) == 15 and len(seen_queries) == 10, (len(seen_views), len(seen_queries))

    # Every View SAYS which table it reads (the Cleanroom's source rule), and it is the DATASET: this
    # example has no CQL library, so nothing could ever fill the MeasureReports table.
    assert all(node["source"] == "dataset" for node in nodes if node["kind"] == "view")

    # Every dependency names a node of THIS document, and every canonical is unique.
    assert len({node["resource"] for node in nodes}) == len(nodes)
    for node in nodes:
        for dependency in node.get("dependsOn") or []:
            assert dependency in labels, (
                f"{node['label']} depends on {dependency}, which this example does not hold"
            )


def test_no_query_still_reads_omop_dot_something():
    document = _example()["document"]
    for node in document["nodes"]:
        if node["kind"] != "query":
            continue
        leftover = QUALIFIED.findall(node["sql"])
        assert not leftover, (
            f"{node['label']} still reads {leftover} — a label is the table name, never omop.<name>"
        )


def test_the_default_node_is_a_query_the_example_holds():
    """The owner's "making one of the omop tables the default" is part of the EXAMPLE, not app code."""
    example = _example()
    assert example["activeNode"] == DEFAULT_NODE
    node = next((n for n in example["document"]["nodes"] if n["label"] == DEFAULT_NODE), None)
    assert node is not None, f"the example opens on {DEFAULT_NODE}, which is not one of its nodes"
    assert node["kind"] == "query"


def test_the_concept_map_is_the_terminology_server_s_translation_never_a_snapshot():
    """The map is a DECLARATION plus a table: no file, no URL in any SQL, no ConceptMap in the package."""
    example = _example()
    pin = _pin()
    document = example["document"]
    source = document["source"]
    assert "sources" not in document, "the Parquet-file declaration must be gone"
    # Machine provenance, exactly the shared pin's release and the View's own vocabulary rule.
    assert source["endpoint"] == "https://fhir4ds-terminology-demo-server.hf.space"
    assert source["operation"] == "ConceptMap/$translate"
    assert source["concept_map"] == "urn:medterm4ds:athena-conceptmap"
    assert source["target_system"] == "urn:athena:concept-id"
    # No `table`: the answer is a ConceptMap RESOURCE the app inserts, and a View reads it (owner,
    # 2026-12-07). A table name here would name nothing.
    assert "table" not in source
    assert source["release"] == pin["release"]
    assert source["used_by"] == [SERVER_TABLE]
    assert source["code_paths"] == [
        {
            "resource": "Patient",
            "field": "gender",
            "system": "http://hl7.org/fhir/administrative-gender",
        }
    ]
    assert source["vocabularies"]["SNOMED"] == "http://snomed.info/sct"
    for label, uri in pin["vocabularies"].items():
        assert source["vocabularies"][label] == uri, label

    server = next(node for node in document["nodes"] if node["label"] == SERVER_TABLE)
    assert server["kind"] == "query" and server["dependsOn"] == [CONCEPT_MAP_VIEW]
    # The map is read THROUGH a View: `concept_map` flattens the ONE resource the app inserts, and the
    # View's filter is what keeps a ConceptMap a dataset happens to carry out of the map.
    assert f'FROM "{CONCEPT_MAP_VIEW}"' in server["sql"]
    concept_map = next(node for node in document["nodes"] if node["label"] == CONCEPT_MAP_VIEW)
    assert concept_map["kind"] == "view" and concept_map["source"] == "dataset"
    assert concept_map["viewDefinition"]["resource"] == "ConceptMap"
    assert "athena-crosswalk" in json.dumps(concept_map["viewDefinition"])
    # …and no View carries a vocabulary fact: no constant, no `%name` reference, no OMOP constant, and none
    # of the nine vocabulary URIs the wheel's Views named (the list this rewrite deleted).
    DELETED_SYSTEMS = (
        "http://www.nlm.nih.gov/research/umls/rxnorm",
        "http://hl7.org/fhir/sid/ndc",
        "http://snomed.info/sct",
        "http://loinc.org",
        "http://hl7.org/fhir/sid/cvx",
        "http://hl7.org/fhir/sid/icd-10-cm",
        "http://hl7.org/fhir/sid/icd-10",
        "http://www.ihe.net/CodeSystem/procedureCodes",
        "http://www.ama-assn.org/go/cpt",
    )
    for node in document["nodes"]:
        if node["kind"] != "view":
            continue
        blob = json.dumps(node["viewDefinition"])
        assert "constant" not in node["viewDefinition"], node["label"]
        assert "%" not in blob, f"{node['label']} still names a constant"
        for uri in DELETED_SYSTEMS:
            assert uri not in blob, f"{node['label']} still names {uri}"
        for concept in ("32810", "38000177", "38000175", "38000180"):
            assert concept not in blob, f"{node['label']} still carries the type concept {concept}"
    assert "read_parquet" not in server["sql"]
    assert ".parquet" not in server["sql"]
    assert "fhir4ds-terminology-demo-server" not in server["sql"]
    # The FHIR-vocabulary anchors ride it, because no Athena source-code map can express them.
    for concept in ("8507", "8532", "9201", "9202", "9203", "38000245", "43542353"):
        assert concept in server["sql"], concept
    # No FHIR resource rides along at all — not the data, and not a ConceptMap snapshot.
    assert example["remoteData"], (
        "the example declares no data files: its Views would read an empty dataset"
    )
    bundled = [name for name in example["names"] if name.startswith("tests/")]
    assert not bundled, "the example still bundles resources: " + ", ".join(bundled)
    # …and no map file is committed or shipped next to the app.
    assert not list(REPO.glob("web/cql-cleanroom/public/**/*.parquet")), (
        "a concept map must never be under public/"
    )
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "*.parquet"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked.stdout.strip() == "", f"a parquet file is committed: {tracked.stdout.strip()}"


def _generator():
    """The example's generator, imported: ONE implementation of the label rewrite and the system filter.

    Re-implementing either rule here would let the test and the shipped SQL drift — and the shipped SQL is
    what the browser runs. The module is a script, so it is loaded by path.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_omop_example", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_example_s_sql_is_the_wheel_source_s_own():
    """Every Query body is the manifest Library's SQL: the demo's two adjustments, the label rewrite, and
    the DERIVED system filter.

    Nothing hand-written: a type concept the Views gave up is the Query's constant (or its `src` CASE), and
    the concept-map join's system filter comes from the generator's measured table — by the same functions
    the generator ships with, so the test and the shipped SQL cannot drift.
    """
    generator = _generator()
    manifest = _manifest()
    tables = generator._tables(manifest)
    label_by_table, _ = generator.node_labels(manifest)
    nodes = {node["label"]: node for node in _example()["document"]["nodes"]}
    for table, library_file in manifest["sql_queries"].items():
        library_sql = generator.demo_query_sql(table, _library_sql(library_file))
        labelled = QUALIFIED.sub(lambda m: f'"{label_by_table[m.group(1)]}"', library_sql)
        expected = generator.apply_concept_map_system_filters(
            labelled, generator.concept_map_system_sets(library_sql, table)
        )
        assert expected == nodes[table]["sql"], table


def test_each_table_reads_only_the_code_systems_it_can_use():
    """The owner's list, now written down per table: a SYSTEM filter on every concept-map join, no code filter.

    It used to be DERIVED from the source View's own `%*_uri` constants. The Views carry no vocabulary now,
    so the sets are the generator's measured `TABLE_CODE_SYSTEMS` (the value that derivation produced on the
    shipped dataset, verbatim) — a join that names its system as a literal (`person`) keeps that equality.
    A table that reads no concept (device_exposure, death) has no join at all; the map node is the map and is
    never filtered.
    """
    generator = _generator()
    manifest = _manifest()
    nodes = {node["label"]: node for node in _example()["document"]["nodes"]}
    expected_systems: dict[str, list[str]] = {
        "person": ["http://hl7.org/fhir/administrative-gender"],
        "visit_occurrence": ["http://terminology.hl7.org/CodeSystem/v3-ActCode"],
        "condition_occurrence": [
            "http://snomed.info/sct",
            "http://hl7.org/fhir/sid/icd-10-cm",
            "http://hl7.org/fhir/sid/icd-10",
            "http://terminology.hl7.org/CodeSystem/condition-category",
        ],
        "procedure_occurrence": ["http://snomed.info/sct", "http://www.ama-assn.org/go/cpt"],
        "drug_exposure": [
            "http://www.nlm.nih.gov/research/umls/rxnorm",
            "http://hl7.org/fhir/sid/cvx",
        ],
        "measurement": ["http://loinc.org", "http://snomed.info/sct"],
        "observation": ["http://loinc.org", "http://snomed.info/sct"],
    }
    for table, library_file in manifest["sql_queries"].items():
        systems = generator.concept_map_system_sets(
            generator.demo_query_sql(table, _library_sql(library_file)), table
        )
        listed = [system for group in systems.values() for system in group]
        assert sorted(listed) == sorted(expected_systems.get(table, [])), table
        # The shipped SQL carries exactly those systems, as an IN list at each join, and never a code test.
        sql = nodes[table]["sql"]
        for system in listed:
            assert f"'{system}'" in sql, f"{table} does not filter on {system}"
        if listed:
            # A join that names ONE system keeps its equality (`person`); every other join gets the IN list.
            assert re.search(r"AND \w+\.source_system (IN \(|=\s*')", sql), table
            assert not re.search(r"\bconcept_code\s+IN\s*\(", sql), f"{table} filters CODES, not systems"
    # The two tables that read no concept have no join; the map node is the map, unfiltered.
    for label in ("device_exposure", "death"):
        assert f'"{SERVER_TABLE}"' not in nodes[label]["sql"], label
    assert "IN (" not in _conceptmap_node_sql(nodes[SERVER_TABLE])


def test_the_concept_map_node_is_the_same_body_the_viewing_room_writes():
    """One algorithm, two apps: a drift here would give the two OMOP demos different maps."""
    nodes = {node["label"]: node for node in _example()["document"]["nodes"]}
    sample = json.loads(
        (VIEWING_ROOM_SAMPLES / "omop-drug-exposure-sqlquery" / "compose.json").read_text(
            encoding="utf-8"
        )
    )
    other = next(node for node in sample["nodes"] if node["label"] == SERVER_TABLE)
    assert _conceptmap_node_sql(nodes[SERVER_TABLE]) == _conceptmap_node_sql(other)


def test_the_example_declares_the_viewing_room_s_own_dataset_files():
    """The app's data source, pinned against the viewing room's: one base URL and the same three file names.

    The example carries no data (owner, 2026-12-04); it declares the public Hugging Face files, and this
    test reads them out of ``web/viewing-room/src/lib/samples.ts`` so the two apps cannot drift.
    """
    remote = _example()["remoteData"]
    samples = (REPO / "web" / "viewing-room" / "src" / "lib" / "samples.ts").read_text(
        encoding="utf-8"
    )
    base = re.search(r'OMOP_DATA_BASE\s*=\s*"([^"]+)"', samples)
    assert base is not None, "the viewing room's samples.ts no longer names OMOP_DATA_BASE"
    names = [
        "patient-resources.ndjson",
        "encounter-resources.ndjson",
        "medication-resources.ndjson",
    ]
    for name in names:
        assert f'"{name}"' in samples, f"the viewing room no longer reads {name}"
    assert remote == [f"{base.group(1)}/{name}" for name in names], remote
    # The package itself carries the document and its note, nothing else — no data, no map.
    assert sorted(_example()["names"]) == ["omop-example.md", "resources/extras/compose.json"], (
        _example()["names"]
    )


# --------------------------------------------------------------------------------------------------
# It runs on desktop DuckDB
# --------------------------------------------------------------------------------------------------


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


def _prepare(con, resources: list[dict[str, Any]], document: dict[str, Any]) -> dict[str, int]:
    """Stage the resources and resolve this data's concept map — the two things the app does first."""
    from fhir4ds.sqlquery.tests.omop_translate import prepare

    return prepare(con, resources, document)


def _sqlview_library(node: dict[str, Any]) -> dict[str, Any]:
    """A dependency Query node as the apps' builders emit it (an ``sql-view`` Library)."""
    return {
        "resourceType": "Library",
        "id": node["label"],
        "url": node["resource"],
        "name": node["label"],
        "status": "active",
        "meta": {"profile": ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]},
        "type": {
            "coding": [
                {
                    "system": "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",
                    "code": "sql-view",
                }
            ]
        },
        "content": [
            {
                "contentType": "application/sql;dialect=duckdb",
                "data": base64.b64encode(node["sql"].encode("utf-8")).decode("ascii"),
            }
        ],
        "relatedArtifact": [
            {
                "type": "depends-on",
                "label": dep,
                "resource": f"https://example.org/ViewDefinition/{dep}",
            }
            for dep in node["dependsOn"]
        ],
    }


def _library_for(node: dict[str, Any], nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """The Query node as the Library ``plan_sqlquery`` takes: its SQL plus one depends-on per dependency."""
    canonical = {other["label"]: other["resource"] for other in nodes}
    return {
        "resourceType": "Library",
        "id": node["label"],
        "status": "draft",
        "url": node["resource"],
        "meta": {"profile": ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]},
        "type": {
            "coding": [
                {
                    "system": "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes",
                    "code": "sql-query",
                }
            ]
        },
        "content": [
            {
                "contentType": "application/sql",
                "data": base64.b64encode(node["sql"].encode("utf-8")).decode("ascii"),
            }
        ],
        "relatedArtifact": [
            {"type": "depends-on", "label": dep, "resource": canonical[dep]}
            for dep in node["dependsOn"]
        ],
    }


def _run_node(con, document: dict[str, Any], label: str) -> list[tuple]:
    """One Query of the example, the way ``plan_sqlquery`` runs it: every ``plan["ddl"]``, then its SQL."""
    nodes = document["nodes"]
    query = next(node for node in nodes if node["label"] == label)
    dependencies: dict[str, Any] = {}
    for node in nodes:
        if node["kind"] == "view":
            dependencies[node["resource"]] = {**node["viewDefinition"], "url": node["resource"]}
        elif node is not query:
            dependencies[node["resource"]] = _sqlview_library(node)
    plan = plan_sqlquery(
        _library_for(query, nodes), dependencies, source_table=lambda canonical: "__vd_src"
    )
    for statement in plan["ddl"]:
        con.execute(statement)
    return con.execute(plan["sql"]).fetchall()


@pytest.mark.parametrize("label", sorted(EXPECTED_ROWS))
def test_the_example_answers_rows_for_the_tables_its_fixtures_cover(label: str):
    """drug_exposure / person / visit_occurrence answer the rows the viewing room's samples pin.

    Staged from the LOCAL sample corpus (this module's docstring): these numbers are about the
    composition, not about the Hugging Face data the browser fetches.
    """
    document = _example()["document"]
    fixtures = _local_fixtures()
    con = _connection()
    report = _prepare(con, fixtures, document)
    print(f"translated {report['translated']} of {report['codes']} codes ({report['unmapped']} unmapped)")
    rows = _run_node(con, document, label)
    print(f"{label}: {len(rows)} rows from the {len(fixtures)} local fixtures these tests stage")
    assert len(rows) == EXPECTED_ROWS[label], (
        f"{label}: {len(rows)} rows, expected {EXPECTED_ROWS[label]}"
    )


@pytest.mark.parametrize("label", EMPTY_TABLES)
def test_a_table_with_no_fixture_answers_no_rows_not_an_error(label: str):
    """Six of the mapping's tables have no resource among these fixtures: they answer 0 rows."""
    document = _example()["document"]
    con = _connection()
    _prepare(con, _local_fixtures(), document)
    assert _run_node(con, document, label) == []


def test_the_example_answers_what_the_viewing_room_s_sample_answers():
    """The example is a superset of the gallery's samples, not a near-copy: same rows, same columns.

    Both legs are staged from the SAME resources (the samples' ndjson) and both translate the SAME code set,
    so the only thing that could differ is the composition itself.
    """
    example = _example()
    resources: dict[tuple, dict[str, Any]] = {}
    for path in sorted(VIEWING_ROOM_SAMPLES.glob("omop-*/resources.ndjson")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                resource = json.loads(line)
                resources[(resource["resourceType"], resource["id"])] = resource
    shared = [resources[key] for key in sorted(resources)]

    for label, slug in (
        ("drug_exposure", "omop-drug-exposure-sqlquery"),
        ("person", "omop-person-sqlquery"),
    ):
        sample = json.loads(
            (VIEWING_ROOM_SAMPLES / slug / "compose.json").read_text(encoding="utf-8")
        )
        # The sample's own Query node is the manifest Library's SQL (its concept map is the same Query).
        mine = _connection()
        _prepare(mine, shared, example["document"])
        my_rows = _run_node(mine, example["document"], label)
        my_columns = [d[0] for d in mine.description]

        theirs = _connection()
        _prepare(theirs, shared, example["document"])
        sample_query = sample["nodes"][-1]
        their_document = {"nodes": [*sample["nodes"][:-1], sample_query]}
        their_rows = _run_node(theirs, their_document, sample_query["label"])
        their_columns = [d[0] for d in theirs.description]

        assert my_columns == their_columns, (
            f"{label}: columns differ from the viewing room's sample"
        )
        assert sorted(map(repr, my_rows)) == sorted(map(repr, their_rows)), (
            f"{label}: rows differ from the viewing room's sample"
        )
        print(f"{label}: {len(my_rows)} rows, identical to {slug}")
