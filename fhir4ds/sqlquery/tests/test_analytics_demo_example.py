"""The "Analytics on FHIR Demo" workspace: the CMS125 measure AND every OMOP table, over one dataset.

The owner (release 0.0.28, 2026-12-04): "New workspace 'Analytics on FHIR Demo': a bundled example
that contains the CMS125 workspace (its libraries, measure, value sets, tests …) PLUS all the OMOP
Views and Queries from the OMOP example (the 14 Views and 10 Queries, including ``omop_conceptmap``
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
2. **The OMOP half is the mapping's own** — the 14 Views and 10 Queries of the wheel source, labelled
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
    assert len(nodes) == 25, len(nodes)  # 1 measure View + 14 OMOP Views + 10 OMOP Queries

    manifest = _manifest()
    seen_views = {node["label"] for node in nodes if node["kind"] == "view"}
    seen_queries = {node["label"] for node in nodes if node["kind"] == "query"}
    assert len(seen_views) == 15 and len(seen_queries) == 10, (len(seen_views), len(seen_queries))
    assert set(manifest["sql_queries"]) | {CONCEPTMAP_QUERY} == seen_queries
    assert "dataset_conceptmap" in seen_views

    # Every dependency names a node of THIS document, and every canonical is unique.
    assert len({node["resource"] for node in nodes}) == len(nodes)
    for node in nodes:
        for dependency in node.get("dependsOn") or []:
            assert dependency in labels, (
                f"{node['label']} depends on {dependency}, which this example lacks"
            )


def test_the_omop_nodes_are_the_omop_examples_own(dict_is_not_sql=None):
    """The two examples' OMOP nodes are identical — one generator, so they cannot drift."""
    ours = {node["label"]: node for node in _nodes() if node["label"] != DEFAULT_NODE}
    with _zip(OMOP_EXAMPLE) as archive:
        theirs = {
            node["label"]: node
            for node in json.loads(archive.read(COMPOSE).decode("utf-8"))["document"]["nodes"]
        }
    assert set(ours) == set(theirs), sorted(set(ours) ^ set(theirs))
    for label, node in theirs.items():
        assert ours[label] == node, f"{label} differs between the OMOP example and the demo"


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
