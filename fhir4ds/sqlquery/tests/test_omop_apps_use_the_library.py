"""Both web apps must ship the LIBRARY's OMOP mapping, not a rewritten copy (owner 2026-12-09).

The CQL Cleanroom and the Viewing Room used to build their OMOP samples from `fhir4ds/viewdef/
resources/omop` and then apply a documented "deliberately divergent copy" layer: strip the vocabulary
constants, force `source_code`/`source_system` to the first coding, move the type concepts into the
Query, widen the drug map join for a `medication` reference, and filter every map join to the systems a
table could use. The apps therefore demonstrated a mapping the package does not ship.

The library carries all of that now (BUGFIX-001/002/003), so both apps compose it verbatim: the View
nodes are the shipped ViewDefinitions and the Query bodies are the shipped Libraries' SQL, with only
the rewrite a canvas needs (`omop.<table>` -> the label of the node that produces it).

This file is the guard. It fails if either app starts rewriting the mapping again, or if the retired
layer's names come back.
"""

import base64
import json
import sys
from pathlib import Path

REPO = Path(__file__).parents[3]
OMOP = REPO / "fhir4ds" / "viewdef" / "resources" / "omop"
CLEANROOM_SCRIPTS = REPO / "web" / "cql-cleanroom" / "scripts"
VIEWING_ROOM_SCRIPTS = REPO / "web" / "viewing-room" / "scripts"
EXAMPLE = REPO / "web" / "cql-cleanroom" / "public" / "examples" / "omop-workspace.zip"
SAMPLES = REPO / "web" / "viewing-room" / "public" / "samples"

# The layer's fingerprints. None of them may appear in either generator any more.
RETIRED = (
    "DELIBERATELY DIVERGENT",
    "demo_query_sql",
    "FIRST_CODING_ELEMENT",
    "MEDICATION_REFERENCE",
    "TABLE_CODE_SYSTEMS",
    "FHIR_VOCABULARY_ANCHORS",
    "VOCABULARY_RULE",
    "apply_concept_map_system_filters",
    "_refuse_a_constant_reference",
)


def _code_only(text: str) -> str:
    """`text` without its comments: the retired layer may still be DESCRIBED, never executed."""
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _generator():
    if str(CLEANROOM_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(CLEANROOM_SCRIPTS))
    import build_omop_example

    return build_omop_example


def _stem_for_label(label: str, generator) -> str | None:
    """The wheel View file a node's label came from (the demo's label rules, read back)."""
    manifest = json.loads((OMOP / "manifest.json").read_text())
    label_by_stem = generator.node_labels(manifest)[1]
    for stem, stem_label in label_by_stem.items():
        if stem_label == label and (OMOP / f"{stem}.json").is_file():
            return stem
    return None


def _library_sql(name: str) -> str:
    library = json.loads((OMOP / "sqlqueries" / f"{name.removesuffix('.json')}.json").read_text())
    entries = [c for c in library["content"] if c.get("contentType", "").startswith("application/sql")]
    duckdb = [c for c in entries if "dialect=duckdb" in c.get("contentType", "")]
    return base64.b64decode((duckdb or entries)[0]["data"]).decode()


class TestNoDivergenceLayerSurvives:
    def test_neither_generator_names_the_retired_layer(self):
        for script in (
            CLEANROOM_SCRIPTS / "build_omop_example.py",
            VIEWING_ROOM_SCRIPTS / "build_omop_compose_samples.py",
        ):
            text = _code_only(script.read_text())
            found = [marker for marker in RETIRED if marker in text]
            assert found == [], f"{script.name} still carries {found}"

    def test_neither_generator_adjusts_a_shipped_query(self):
        """The only rewrite left is the label one; a `*_type_concept_id` move would be a divergence."""
        for script in (
            CLEANROOM_SCRIPTS / "build_omop_example.py",
            VIEWING_ROOM_SCRIPTS / "build_omop_compose_samples.py",
        ):
            text = _code_only(script.read_text())
            for marker in ("32810", "38000177", "subn(", "concept_map_system_sets"):
                assert marker not in text, f"{script.name} still rewrites with {marker}"


class TestTheExampleIsTheLibrary:
    def test_every_view_node_is_the_shipped_view_definition(self):
        import zipfile

        generator = _generator()
        document = json.loads(
            zipfile.ZipFile(EXAMPLE).read("resources/extras/compose.json")
        )["document"]
        compared = 0
        for node in document["nodes"]:
            if node["kind"] != "view":
                continue
            stem = _stem_for_label(node["label"], generator)
            if stem is None:
                continue  # the runtime map's `concept_map` View: an artifact of the app, not the mapping
            wheel = json.loads((OMOP / f"{stem}.json").read_text())
            wheel.pop("name", None)
            shipped = {key: value for key, value in node["viewDefinition"].items() if key != "name"}
            assert shipped == wheel, f"{node['label']} is not the shipped {stem}.json"
            compared += 1
        assert compared >= 14, f"only {compared} View nodes were compared with the wheel"

    def test_every_query_node_is_the_shipped_library_sql(self):
        import re
        import zipfile

        generator = _generator()
        manifest = json.loads((OMOP / "manifest.json").read_text())
        label_by_table = generator.node_labels(manifest)[0]
        document = json.loads(
            zipfile.ZipFile(EXAMPLE).read("resources/extras/compose.json")
        )["document"]
        nodes = {node["label"]: node for node in document["nodes"]}
        qualified = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)
        for table, library_file in manifest["sql_queries"].items():
            expected = qualified.sub(
                lambda m: f'"{label_by_table[m.group(1)]}"', _library_sql(library_file)
            )
            assert nodes[table]["sql"] == expected, table

    def test_the_viewing_room_samples_are_the_library_too(self):
        manifest = json.loads((OMOP / "manifest.json").read_text())
        for slug, library_file in (
            ("omop-person-sqlquery", "person-omop.json"),
            ("omop-encounters", "visit-occurrence-omop.json"),
            ("omop-drug-exposure-sqlquery", "drug-exposure-omop.json"),
        ):
            document = json.loads((SAMPLES / slug / "compose.json").read_text())
            sql = next(node["sql"] for node in document["nodes"] if node["kind"] == "query" and node["label"] != "athena_concept_map")
            wheel = _library_sql(library_file)
            # same columns, same joins, same constants: compare the statement bodies with the labels
            # stripped out, which is all the canvas rewrite touches.
            normalise = lambda text: __import__("re").sub(r'"[A-Za-z_][A-Za-z0-9_]*"|omop\.[a-z_]+', "X", text)
            assert normalise(sql) == normalise(wheel), slug


class TestTheRuntimeMapNamesNoVocabulary:
    """Review REV-006: the runtime map Query must not carry a `vocabulary_id` nobody reads.

    It derived one from its own rule plus the server descriptor, and no shipped Query reads the column
    any more (the `map` CTE selects only `source_system`, `concept_code`, `concept_id`), so it was dead
    data that read as authoritative and could drift from `vocabulary.json`. Dropped rather than
    re-documented: the library is the only place a vocabulary is named.
    """

    def test_the_map_query_selects_no_vocabulary_id(self):
        generator = _generator()
        sql = generator.conceptmap_query_sql(generator.load_pin())
        assert "vocabulary_id" not in sql, sql

    def test_the_map_query_keeps_the_contract_the_queries_join_on(self):
        generator = _generator()
        sql = generator.conceptmap_query_sql(generator.load_pin())
        for column in ("source_system", "concept_code", "concept_id", "concept_name", "equivalence"):
            assert column in sql, column
