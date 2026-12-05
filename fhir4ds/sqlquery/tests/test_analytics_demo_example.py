"""The "Analytics on FHIR Demo" workspace: the CMS125 measure AND every OMOP table, over one dataset.

The owner (release 0.0.28, 2026-12-04): "New workspace 'Analytics on FHIR Demo': a bundled example
that contains the CMS125 workspace (its libraries, measure, value sets, tests …) PLUS all the OMOP
Views and Queries from the OMOP example (its 13 Views and 10 Queries here, including ``omop_conceptmap``
reading the pinned terminology-server map), using the CMS125 test data as its dataset (no HF
download)."

``web/cql-cleanroom/public/examples/analytics-on-fhir-demo.zip`` is written by
``web/cql-cleanroom/scripts/build_analytics_demo.py``, a sibling of the OMOP generator that IMPORTS it
(one implementation of the mapping: a second copy of the SQL could drift). It is the CMS125 package
as it ships, plus ``resources/extras/compose.json`` (the canvas: the measure's own View first, then the
OMOP nodes), minus the CMS125 package's separate View carrier (its View is a node of that canvas now —
carrying both would make the app open one and warn about the other).

What this module pins, none of which a browser screenshot shows:

1. **The CMS125 half is untouched** — every library, the Measure, the value sets, the 66 test cases and
   their expected MeasureReports ride along byte-for-byte, so the workspace IS the CMS125 workspace;
2. **The OMOP half is the mapping's own** — 13 Views and 10 Queries of the wheel source, labelled
   with their table names, with the same SQL as the OMOP example's nodes (the two examples cannot
   disagree), and no ``omop.<name>`` left anywhere;
3. **The data is the CMS125 test data** — the package declares no ``remoteData``, and its resource
   counts are the counts the browser row measurements follow from (the row table in the app notes);
4. **The default node answers without the terminology server** — it is the measure's View over the CQL
   output, not an OMOP table that joins the map.

The browser journeys (``web/cql-cleanroom/tests/e2e/journey-analytics-demo.spec.ts``) are what actually
RUN the composition; this module is offline and needs no network.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "web" / "cql-cleanroom" / "public" / "examples"
EXAMPLE = EXAMPLES / "analytics-on-fhir-demo.zip"
CMS125 = EXAMPLES / "cms125-workspace.zip"
OMOP_EXAMPLE = EXAMPLES / "omop-workspace.zip"
GENERATOR = REPO / "web" / "cql-cleanroom" / "scripts" / "build_analytics_demo.py"
OMOP = REPO / "fhir4ds" / "viewdef" / "resources" / "omop"
PIN = REPO / "web" / "viewing-room" / "scripts" / "omop_concept_map_pin.json"
COMPOSE = "resources/extras/compose.json"
CMS125_VIEW = "resources/extras/view-MeasureReportPopulations.json"
DEFAULT_NODE = "MeasureReportPopulations"
CONCEPTMAP_QUERY = "omop_conceptmap"
DATASET_CONCEPTMAP = "dataset_conceptmap"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SUPPLEMENT = FIXTURES / "omop-supplements-conceptmap.json"
OMOP_VIEWS = OMOP / "conceptmap-view.json"

# The generator's own pattern: a schema-qualified view reference (`omop.<name>`).
QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)

# The CMS125 test data, by resource type — what the dataset IS, and what the OMOP row counts follow from
# (person = one row per Patient, visit_occurrence = one per Encounter, condition_occurrence = one per
# Condition, …). Measured in the browser on 2026-12-04; these are the counts of the PACKAGE.
RESOURCE_COUNTS: dict[str, int] = {
    "Patient": 66,
    "Encounter": 74,
    "Condition": 24,
    "Procedure": 10,
    "MedicationRequest": 8,
    "DeviceRequest": 6,
    "Observation": 15,
    "Coverage": 2,
}


def _manifest() -> dict[str, Any]:
    return json.loads((OMOP / "manifest.json").read_text(encoding="utf-8"))


def _zip(path: Path) -> zipfile.ZipFile:
    assert path.is_file(), f"{path} is missing — run its generator under web/cql-cleanroom/scripts"
    return zipfile.ZipFile(path)


def _document() -> dict[str, Any]:
    with _zip(EXAMPLE) as archive:
        extras = json.loads(archive.read(COMPOSE).decode("utf-8"))
    return extras


def _nodes() -> list[dict[str, Any]]:
    return _document()["document"]["nodes"]


# --------------------------------------------------------------------------------------------------
# The generator
# --------------------------------------------------------------------------------------------------


def test_the_generator_would_write_exactly_the_committed_example():
    """Offline: the committed zip IS what the pin and the CMS125 package regenerate (byte for byte)."""
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--check", "--offline"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"--check --offline reported a drift:\n{result.stdout}{result.stderr}"
    )


def test_the_cms125_package_rides_along_byte_for_byte():
    """The workspace IS the CMS125 workspace — minus the View carrier the canvas replaces."""
    with _zip(EXAMPLE) as example, _zip(CMS125) as cms125:
        theirs = {name: cms125.read(name) for name in cms125.namelist()}
        ours = {name: example.read(name) for name in example.namelist()}
    assert set(theirs) - {CMS125_VIEW} <= set(ours), (
        f"the example dropped CMS125 files: {sorted(set(theirs) - {CMS125_VIEW} - set(ours))}"
    )
    for name, content in theirs.items():
        if name == CMS125_VIEW:
            continue
        assert ours[name] == content, f"{name} is not byte-identical to the CMS125 package's copy"
    # …and the View carrier is REPLACED by a node, never carried twice (the app would warn and ignore it).
    assert CMS125_VIEW not in ours
    assert COMPOSE in ours


def test_the_cms125_half_is_complete():
    """10 libraries, the Measure, 32 value sets, 66 test cases with their expected MeasureReports."""
    with _zip(EXAMPLE) as archive:
        names = archive.namelist()
    assert len([n for n in names if n.startswith("resources/library-")]) == 10
    assert len([n for n in names if n.startswith("resources/measure-")]) == 1
    assert any(
        "CMS125FHIRBreastCancerScreening" in n for n in names if n.startswith("resources/measure-")
    )
    assert len([n for n in names if n.startswith("resources/valueset-")]) == 32
    assert len([n for n in names if n.startswith("cql/")]) == 10
    cases = {n.split("/")[1] for n in names if n.startswith("tests/")}
    assert len(cases) == 66, len(cases)
    # One expected MeasureReport per case (the Expected grid reads them).
    assert len([n for n in names if n.startswith("resources/extras/expected-measurereport-")]) == 66


# --------------------------------------------------------------------------------------------------
# The canvas
# --------------------------------------------------------------------------------------------------


def test_every_omop_view_and_query_is_a_node_of_the_same_canvas():
    document = _document()["document"]
    assert document["compose"] == 3
    nodes = document["nodes"]
    labels = [node["label"] for node in nodes]
    assert len(labels) == len(set(labels)), f"labels are not unique: {labels}"
    assert labels[0] == DEFAULT_NODE, (
        "the measure's View is the first node, so the canvas opens on it"
    )
    assert len(nodes) == 24, len(nodes)  # 1 measure View + 13 OMOP Views + 10 OMOP Queries

    manifest = _manifest()
    seen_views = {node["label"] for node in nodes if node["kind"] == "view"}
    seen_queries = {node["label"] for node in nodes if node["kind"] == "query"}
    assert len(seen_views) == 14 and len(seen_queries) == 10, (len(seen_views), len(seen_queries))
    assert set(manifest["sql_queries"]) | {CONCEPTMAP_QUERY} == seen_queries
    # The dataset's own ConceptMap is NOT a node here (owner batch 5, 2026-12-05): the CMS125 package
    # holds no ConceptMap resource, so that View could only ever answer 0 rows — and read as if the
    # concept ids depended on it. The map is the QUERY, which reads the pinned server file.
    assert DATASET_CONCEPTMAP not in seen_views
    mapNode = next(node for node in nodes if node["label"] == CONCEPTMAP_QUERY)
    assert mapNode["dependsOn"] == [], "the map reads the server file alone: no dataset supplement"
    assert f'FROM "{DATASET_CONCEPTMAP}"' not in json.dumps(nodes)

    # Every dependency names a node of THIS document, and every canonical is unique.
    assert len({node["resource"] for node in nodes}) == len(nodes)
    for node in nodes:
        for dependency in node.get("dependsOn") or []:
            assert dependency in labels, (
                f"{node['label']} depends on {dependency}, which this example lacks"
            )


def test_the_omop_nodes_are_the_omop_examples_own():
    """The two examples' OMOP nodes are identical — one generator, so they cannot drift.

    ONE node differs, deliberately: ``omop_conceptmap``. The OMOP example's dataset carries ConceptMaps,
    so its map is the server file plus that supplement; this demo's dataset carries none, so its map is
    the server file plus the FHIR-vocabulary anchors and has no dataset supplement at all (owner batch 5,
    2026-12-05). ``dataset_conceptmap`` is a node of the OMOP example only, for the same reason.
    """
    ours = {node["label"]: node for node in _nodes() if node["label"] != DEFAULT_NODE}
    with _zip(OMOP_EXAMPLE) as archive:
        theirs = {
            node["label"]: node
            for node in json.loads(archive.read(COMPOSE).decode("utf-8"))["document"]["nodes"]
        }
    assert set(theirs) - set(ours) == {DATASET_CONCEPTMAP}, sorted(set(theirs) - set(ours))
    assert set(ours) - set(theirs) == set(), sorted(set(ours) - set(theirs))
    for label, node in theirs.items():
        if label in (CONCEPTMAP_QUERY, DATASET_CONCEPTMAP):
            continue
        assert ours[label] == node, f"{label} differs between the OMOP example and the demo"


def test_the_demo_s_concept_map_is_the_server_s_alone_plus_the_fhir_anchors():
    """What the demo's map node IS: no dataset arm, and one anchor arm (the owner's item 1)."""
    with _zip(OMOP_EXAMPLE) as archive:
        their_map = next(
            node
            for node in json.loads(archive.read(COMPOSE).decode("utf-8"))["document"]["nodes"]
            if node["label"] == CONCEPTMAP_QUERY
        )
    our_map = next(node for node in _nodes() if node["label"] == CONCEPTMAP_QUERY)
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    assert f"read_parquet('{pin['file_url']}')" in our_map["sql"]
    # …the OMOP example keeps its dataset supplement arm; the demo has none.
    assert f'FROM "{DATASET_CONCEPTMAP}"' in their_map["sql"]
    assert f'FROM "{DATASET_CONCEPTMAP}"' not in our_map["sql"]
    # …and the demo carries the anchors as a CTE, ANTI-joined against the server map (server wins).
    assert "fhir_vocabulary AS (" in our_map["sql"]
    assert "FROM fhir_vocabulary AS f" in our_map["sql"]
    assert our_map["sql"].count("ANTI JOIN server_map") == 1
    # The header makes it discoverable: it is the Athena map, and every system the example uses.
    assert "the Athena concept map from the terminology demo server" in our_map["sql"]
    assert "every system this example uses" in our_map["sql"]


def test_the_measure_view_is_cms125s_own_viewdefinition():
    node = next(n for n in _nodes() if n["label"] == DEFAULT_NODE)
    assert node["kind"] == "view"
    assert node["source"] == "measureReports", "it reads the CQL output, not the dataset"
    with _zip(CMS125) as archive:
        theirs = json.loads(archive.read(CMS125_VIEW).decode("utf-8"))
    assert node["viewDefinition"] == theirs


def test_the_default_node_needs_no_terminology_server():
    """A demo's first screen answers: the default node does not join the concept map."""
    node = next(n for n in _nodes() if n["label"] == DEFAULT_NODE)
    assert node["kind"] == "view"
    assert CONCEPTMAP_QUERY not in (node.get("dependsOn") or [])
    assert "concept_id" not in json.dumps(node["viewDefinition"])


def test_no_query_still_reads_omop_dot_something():
    for node in _nodes():
        if node["kind"] != "query":
            continue
        leftover = QUALIFIED.findall(node["sql"])
        assert not leftover, f"{node['label']} still reads {leftover} — a label is the table name"


def test_the_concept_map_query_reads_the_pinned_server_release():
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    node = next(n for n in _nodes() if n["label"] == CONCEPTMAP_QUERY)
    assert f"read_parquet('{pin['file_url']}')" in node["sql"]
    assert "SELECT DISTINCT" in node["sql"].upper()
    sources = _document()["document"]["sources"]
    assert sources and sources[0]["url"] == pin["file_url"]
    assert sources[0]["release"] == pin["release"]


# --------------------------------------------------------------------------------------------------
# The data
# --------------------------------------------------------------------------------------------------


def test_the_data_is_the_cms125_test_data_and_nothing_is_fetched():
    extras = _document()
    assert not extras.get("remoteData"), (
        "this example carries its data (the CMS125 test cases); a remote file would make it fetch"
    )
    assert extras["activeNode"] == DEFAULT_NODE
    resources: dict[str, int] = {}
    with _zip(EXAMPLE) as archive:
        for name in archive.namelist():
            if not name.startswith("tests/"):
                continue
            resource = json.loads(archive.read(name).decode("utf-8"))
            kind = resource.get("resourceType")
            resources[kind] = resources.get(kind, 0) + 1
    for kind, count in RESOURCE_COUNTS.items():
        assert resources.get(kind) == count, (
            f"{kind}: {resources.get(kind)} in the package, {count} expected"
        )
    # MeasureReport resources are the expected results, not clinical data for the OMOP Views.
    assert resources.get("MeasureReport") == 66, resources.get("MeasureReport")
    # DeviceUsage (what device_exposure reads) is NOT in this data — the browser journey pins that
    # device_exposure answers 0 rows and says why.
    assert "DeviceUsage" not in resources


# --------------------------------------------------------------------------------------------------
# The concept ids (owner batch 5, 2026-12-05: "it looks like the dataset_conceptmap has no results and
# as a result none of the concept id columns populate in the queries")
# --------------------------------------------------------------------------------------------------
#
# Two facts this module can measure offline, and one it must not need the network for:
#
# 1. the anchors the demo's map carries are EXACTLY what the mapping's own ConceptMap View yields for
#    the `fhir4ds-omop-supplements` resource the OMOP example's data ships (so nothing was invented);
# 2. on CMS125 data the concept ids POPULATE from the map — gender 8507/8532, encounter class 9202,
#    condition category 38000245/43542353 — with the dataset ConceptMap EMPTY, which is the whole point:
#    an empty supplement must not disable the server map;
# 3. and the OMOP example's map (which HAS the supplement arm) answers from the server map even when
#    `dataset_conceptmap` holds no rows at all (the anti-join tolerates an empty supplement).


def _connection():
    duckdb = pytest.importorskip("duckdb")
    import fhir4ds

    connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
    fhir4ds.register(connection)
    return connection


def _stage_conceptmap(con, supplement: dict[str, Any]) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources "
        "(patient_ref VARCHAR, resourceType VARCHAR, id VARCHAR, resource JSON)"
    )
    con.execute(
        "INSERT INTO resources VALUES (NULL, ?, ?, ?)",
        [supplement["resourceType"], supplement["id"], json.dumps(supplement)],
    )


def _dataset_conceptmap_view(con) -> None:
    """The mapping's own ConceptMap View, as the OMOP example builds it (`dataset_conceptmap`)."""
    from fhir4ds.viewdef import SQLGenerator
    from fhir4ds.viewdef.parser import parse_view_definition

    view = json.loads(OMOP_VIEWS.read_text(encoding="utf-8"))
    sql = SQLGenerator(source_table="resources").generate(parse_view_definition(json.dumps(view)))
    con.execute(f'CREATE OR REPLACE VIEW "{DATASET_CONCEPTMAP}" AS {sql}')


def _omop_example_map_sql() -> str:
    with _zip(OMOP_EXAMPLE) as archive:
        nodes = json.loads(archive.read(COMPOSE).decode("utf-8"))["document"]["nodes"]
    return next(node for node in nodes if node["label"] == CONCEPTMAP_QUERY)["sql"]


def _demo_map_sql() -> str:
    return next(node for node in _nodes() if node["label"] == CONCEPTMAP_QUERY)["sql"]


def _local_server_map(tmp_path: Path) -> Path:
    """A tiny stand-in for the pinned server file: the same three columns, two SNOMED codes."""
    con = _connection()
    target = tmp_path / "concept-map.parquet"
    con.execute(
        "CREATE TABLE server (source_system_uri VARCHAR, source_code VARCHAR, concept_id INTEGER)"
    )
    con.executemany(
        "INSERT INTO server VALUES (?, ?, ?)",
        [
            ("http://snomed.info/sct", "170935008", 4062333),
            ("http://snomed.info/sct", "137671000119105", 761041),
        ],
    )
    con.execute(f"COPY server TO '{target}' (FORMAT PARQUET)")
    return target


def _replace_server_file(sql: str, local: Path) -> str:
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    declared = f"read_parquet('{pin['file_url']}')"
    assert declared in sql, "the node no longer reads the pinned server file"
    return sql.replace(declared, f"read_parquet('{local}')")


def _generator_anchors() -> set[tuple[str, str, str]]:
    """The anchors the demo's generator writes (imported, so the test and the shipped SQL cannot drift)."""
    scripts = REPO / "web" / "cql-cleanroom" / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        import build_omop_example  # noqa: PLC0415

        return set(build_omop_example.FHIR_VOCABULARY_ANCHORS)
    finally:
        sys.path.remove(str(scripts))


def test_the_anchors_are_the_conceptmap_views_own_rows():
    """Not invented: the seven anchors are exactly what `dataset_conceptmap` yields for the supplement."""
    supplement = json.loads(SUPPLEMENT.read_text(encoding="utf-8"))
    con = _connection()
    _stage_conceptmap(con, supplement)
    _dataset_conceptmap_view(con)
    rows = con.execute(
        f'SELECT source_system, concept_code, concept_id FROM "{DATASET_CONCEPTMAP}"'
    ).fetchall()
    assert rows, "the View answered nothing for the supplement ConceptMap"
    assert set(rows) == _generator_anchors(), (
        "the demo's anchors are not what the mapping's ConceptMap View yields for the supplement "
        "(change web/cql-cleanroom/scripts/build_omop_example.py's FHIR_VOCABULARY_ANCHORS to match)"
    )
    assert len(rows) == 7, rows


def _cms125_like_resources() -> list[dict[str, Any]]:
    """A patient (each sex), an encounter (AMB), a condition (SNOMED, encounter-diagnosis): CMS125's shape."""
    return [
        {"resourceType": "Patient", "id": "p-male", "gender": "male", "birthDate": "1970-01-01"},
        {
            "resourceType": "Patient",
            "id": "p-female",
            "gender": "female",
            "birthDate": "1980-02-02",
        },
        {
            "resourceType": "Encounter",
            "id": "e1",
            "status": "finished",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "AMB"},
            "subject": {"reference": "Patient/p-male"},
            "period": {"start": "2026-01-01", "end": "2026-01-01"},
        },
        {
            "resourceType": "Condition",
            "id": "c1",
            "subject": {"reference": "Patient/p-male"},
            "code": {
                "coding": [{"system": "http://snomed.info/sct", "code": "170935008"}],
            },
            "category": [
                {
                    "coding": [
                        {
                            "system": "http://terminology.hl7.org/CodeSystem/condition-category",
                            "code": "encounter-diagnosis",
                        }
                    ]
                }
            ],
            "clinicalStatus": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                        "code": "active",
                    }
                ]
            },
            "onsetDateTime": "2026-01-01",
        },
    ]


def test_the_concept_ids_populate_with_no_dataset_conceptmap(tmp_path: Path):
    """The owner's item 1: the ids come from the map, not from a dataset ConceptMap that has no rows."""
    from fhir4ds.viewdef import SQLGenerator
    from fhir4ds.viewdef.parser import parse_view_definition

    local = _local_server_map(tmp_path)
    con = _connection()
    con.execute(
        "CREATE OR REPLACE TABLE resources "
        "(patient_ref VARCHAR, resourceType VARCHAR, id VARCHAR, resource JSON)"
    )
    for resource in _cms125_like_resources():
        con.execute(
            "INSERT INTO resources VALUES (NULL, ?, ?, ?)",
            [resource["resourceType"], resource["id"], json.dumps(resource)],
        )
    # Every dataset View of the demo's canvas…
    generator = SQLGenerator(source_table="resources")
    for node in _nodes():
        if node["kind"] != "view" or node.get("source") != "dataset":
            continue
        con.execute(
            f'CREATE OR REPLACE VIEW "{node["label"]}" AS '
            + generator.generate(parse_view_definition(json.dumps(node["viewDefinition"])))
        )
    # …the map node, reading the local stand-in for the pinned server file…
    con.execute(
        f'CREATE OR REPLACE VIEW "{CONCEPTMAP_QUERY}" AS '
        + _replace_server_file(_demo_map_sql(), local)
    )
    # …and NO dataset ConceptMap anywhere (the demo ships none, and could not: CMS125 has none).
    columns = {row[0] for row in con.execute("DESCRIBE resources").fetchall()}
    assert columns
    assert (
        con.execute("SELECT count(*) FROM resources WHERE resourceType = 'ConceptMap'").fetchone()[
            0
        ]
        == 0
    )

    def values(label: str, column: str) -> list[Any]:
        sql = next(node for node in _nodes() if node["label"] == label)["sql"]
        return [row[0] for row in con.execute(f"SELECT {column} FROM ({sql}) AS r").fetchall()]

    assert sorted(values("person", "gender_concept_id")) == [8507, 8532], (
        "person.gender_concept_id did not populate from the map's FHIR-vocabulary anchors"
    )
    assert values("visit_occurrence", "visit_concept_id") == [9202], "class AMB → 9202"
    assert values("condition_occurrence", "condition_concept_id") == [4062333], (
        "SNOMED from the map"
    )
    assert values("condition_occurrence", "condition_type_concept_id") == [43542353], (
        "condition category encounter-diagnosis → 43542353"
    )


def test_an_empty_dataset_conceptmap_still_answers_from_the_server_map(tmp_path: Path):
    """The OMOP example's map (with the supplement arm) tolerates a supplement of ZERO rows."""
    local = _local_server_map(tmp_path)
    con = _connection()
    con.execute(
        "CREATE OR REPLACE TABLE resources "
        "(patient_ref VARCHAR, resourceType VARCHAR, id VARCHAR, resource JSON)"
    )
    # The supplement View over a dataset with no ConceptMap: it exists, and it is empty.
    _dataset_conceptmap_view(con)
    assert con.execute(f'SELECT count(*) FROM "{DATASET_CONCEPTMAP}"').fetchone()[0] == 0
    con.execute(
        f'CREATE OR REPLACE VIEW "{CONCEPTMAP_QUERY}" AS '
        + _replace_server_file(_omop_example_map_sql(), local)
    )
    rows = con.execute(
        f'SELECT concept_code, concept_id FROM "{CONCEPTMAP_QUERY}" '
        "WHERE source_system = 'http://snomed.info/sct' ORDER BY concept_code"
    ).fetchall()
    assert rows == [("137671000119105", "761041"), ("170935008", "4062333")], rows
