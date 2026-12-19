"""The three artifacts and the code must describe the same design (card §2.4, §3.5).

`manifest.json`, `vocabulary.json` and `conceptmap-supplements.json` used to describe a "Rev-2"
architecture the code did not implement: a monolithic ConceptMap as the converter contract, a
`conceptmap-view.json` flattening it, and event Views joining that View through `Join.view` with
inferred materialisation order. No shipped event View declared `joins` — the joining happened in the
SQL Queries — and the two data files were read only by tests.

The manifest now describes what the code does. This file is what makes that a claim with a referee
rather than a paragraph: every view stem and Library the manifest names must exist, every shipped file
must be named, no View may declare a join the manifest says is not there, the `vocabulary` CTEs in the
Queries must equal `vocabulary.json`, and the supplements resource must be the FHIR-vocabulary anchors
the manifest says it is.
"""

import base64
import json
import re
from pathlib import Path

OMOP_DIR = Path(__file__).parents[2] / "resources" / "omop"
MANIFEST = json.loads((OMOP_DIR / "manifest.json").read_text())
VOCABULARY = json.loads((OMOP_DIR / "vocabulary.json").read_text())
SUPPLEMENTS = json.loads((OMOP_DIR / "conceptmap-supplements.json").read_text())

VOCABULARY_ROW = re.compile(r"\(\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*(\d+)\s*\)")


def library_sql(name: str) -> str:
    path = OMOP_DIR / "sqlqueries" / name
    library = json.loads(path.read_text())
    entries = [c for c in library["content"] if c.get("contentType", "").startswith("application/sql")]
    duckdb = [c for c in entries if "dialect=duckdb" in c.get("contentType", "")]
    return base64.b64decode((duckdb or entries)[0]["data"]).decode()


# Every table whose Query reduces exploded codings — DERIVED, never a literal list (review REV-007):
# the manifest names the Queries and the reduction is the `QUALIFY ROW_NUMBER` that selects one coding
# per event, so a table that starts (or stops) reducing is picked up by these gates with no edit here.
#
# QA-D05-008 (v0.0.29): the derivation must cover EVERY Query the manifest names. It read
# `sql_queries` only, so a reducing Query filed under `analytics_queries` escaped the vocabulary
# gates entirely. Note the two maps are shaped differently: `sql_queries` maps a CDM table to a
# Library name, `analytics_queries` maps a Library name to a prose description.
def manifest_queries(manifest: dict | None = None) -> dict[str, str]:
    """`{key: library file}` for every Query the manifest names, CDM table or analytics Query."""
    if manifest is None:
        manifest = MANIFEST
    found = {
        table: library if library.endswith(".json") else f"{library}.json"
        for table, library in (manifest.get("sql_queries") or {}).items()
    }
    for name in manifest.get("analytics_queries") or {}:
        found.setdefault(name, f"{name}.json")
    return found


def reducing_queries(manifest: dict | None = None) -> dict[str, str]:
    """`{table: library file}` for every manifest Query whose SQL reduces exploded codings."""
    found: dict[str, str] = {}
    for table, name in manifest_queries(manifest).items():
        if not (OMOP_DIR / "sqlqueries" / name).is_file():
            continue
        if "QUALIFY ROW_NUMBER" in library_sql(name):
            found[table] = name
    return found


REDUCING = reducing_queries()

#: The reduction's ordering chain (manifest `coding_reduction.rule`): (1) a coding the map RESOLVES,
#: (2) the vocabulary priority from `vocabulary.json`, (3) a stable tie-break. The first two keys are
#: FIXED and the tie-break tail is per-table (drug_exposure orders the referenced Medication's
#: codings too, REV-001), so the gate holds the documented prefix and the tie-break's shape rather
#: than one literal key list. QA-D05-008 (v0.0.29): the gate used to assert only that the priority
#: string appeared SOMEWHERE in the SQL, so deleting it from the ORDER BY stayed green while the
#: table silently stopped ordering by vocabulary.
REDUCTION_ORDER = [
    "CASE WHEN concept_id IS NULL OR concept_id = 0 THEN 1 ELSE 0 END",
    "vocabulary_priority NULLS LAST",
]


def reduction_order_terms(sql: str) -> list[str]:
    """The ORDER BY keys of the ROW_NUMBER window that picks one coding per event."""
    marker = "QUALIFY ROW_NUMBER() OVER ("
    assert marker in sql, "no reduction window in this Query"
    window = sql[sql.index(marker) + len(marker):]
    window = window[: window.index(") = 1")]
    ordering = window[window.index("ORDER BY") + len("ORDER BY"):]
    terms = []
    for line in ordering.splitlines():
        term = " ".join(line.split("--")[0].split()).rstrip(",").strip()
        if term:
            terms.append(term)
    return terms


def reduction_order_violations(sql: str) -> list[str]:
    """Why this Query's reduction would not order by the documented chain (empty when it does)."""
    terms = reduction_order_terms(sql)
    problems = []
    for position, expected in enumerate(REDUCTION_ORDER):
        actual = terms[position] if position < len(terms) else None
        if actual != expected:
            problems.append(f"key {position + 1}: expected {expected!r}, found {actual!r}")
    # (3) the stable tie-break: a system key and a coding key at least, and a TOTAL order
    # (`NULLS LAST` on the last key) so the winner never depends on row order.
    if len(terms) < len(REDUCTION_ORDER) + 2:
        problems.append(f"the tie-break needs a system and a coding key, found {terms!r}")
    if not terms or not terms[-1].endswith("NULLS LAST"):
        problems.append(f"the last key must be NULLS LAST for a total order, found {terms!r}")
    return problems


def vocabulary_cte_rows(sql: str) -> list[list[str]]:
    body = sql[sql.index("vocabulary AS ("):]
    body = body[: body.index(") AS v(vocabulary_id, source_system, priority)")]
    return [list(match) for match in VOCABULARY_ROW.findall(body)]


class TestTheManifestNamesRealFiles:
    def test_every_view_stem_exists(self):
        missing = [stem for stem in MANIFEST["views"] if not (OMOP_DIR / f"{stem}.json").is_file()]
        assert missing == []

    def test_every_shipped_view_is_named(self):
        shipped = {path.stem for path in OMOP_DIR.glob("*-view.json")}
        assert shipped - set(MANIFEST["views"]) == set()

    def test_every_sql_query_library_exists(self):
        missing = [
            name for name in MANIFEST["sql_queries"].values()
            if not (OMOP_DIR / "sqlqueries" / f"{name}.json").is_file()
        ]
        assert missing == []

    def test_every_shipped_library_is_named(self):
        shipped = {path.stem for path in (OMOP_DIR / "sqlqueries").glob("*.json")}
        named = set(MANIFEST["sql_queries"].values()) | set(MANIFEST.get("analytics_queries") or {})
        assert shipped - named == set()

    def test_every_materialize_target_is_a_shipped_view(self):
        unknown = [stem for stem in MANIFEST["materialize"].values() if stem not in MANIFEST["views"]]
        assert unknown == []

    def test_the_manifest_keeps_no_key_it_does_not_use(self):
        """`unions` and `projections` were retired with the migration to SQL Queries."""
        assert "unions" not in MANIFEST and "projections" not in MANIFEST


class TestTheDesignTheManifestDescribesIsTheOneInTheFiles:
    def test_no_view_declares_a_join(self):
        """The manifest says the joining happens in the Queries: nothing may contradict it."""
        joined = [path.name for path in OMOP_DIR.glob("*-view.json") if json.loads(path.read_text()).get("joins")]
        assert joined == []

    def test_the_manifest_does_not_advertise_a_join_view(self):
        blob = json.dumps({key: value for key, value in MANIFEST.items() if key != "description"})
        assert "Join.view" not in blob
        assert "Rev-2" not in blob and "rev 2" not in blob

    def test_a_drug_reads_the_medication_view_its_columns_come_from(self):
        sql = library_sql("drug-exposure-omop.json")
        assert "LEFT JOIN omop.medication AS md" in sql
        # ... and the medication View is one the manifest ships (a drug may point at a Medication).
        assert "medication-view" in MANIFEST["views"]


class TestVocabularyJsonIsThePriorityTheQueriesUse:
    def test_every_reducing_query_carries_the_same_vocabulary_table(self):
        expected = [
            [entry["vocabulary_id"], entry["system"], str(entry["priority"])]
            for entry in VOCABULARY["vocabulary"]
        ]
        assert REDUCING, "no reducing Query found: this gate would be vacuous"
        for name in REDUCING.values():
            assert vocabulary_cte_rows(library_sql(name)) == expected, name

    def test_the_priority_order_is_the_one_the_reduction_reads(self):
        for name in REDUCING.values():
            sql = library_sql(name)
            assert "vocabulary_priority NULLS LAST" in sql, name
            assert "CASE WHEN concept_id IS NULL OR concept_id = 0 THEN 1 ELSE 0 END" in sql, name

    def test_the_reduction_orders_by_the_whole_chain(self):
        """QA-D05-008: presence is not use — the ORDER BY itself must carry the priority."""
        assert REDUCING, "no reducing Query found: this gate would be vacuous"
        for name in REDUCING.values():
            terms = reduction_order_terms(library_sql(name))
            assert terms[: len(REDUCTION_ORDER)] == REDUCTION_ORDER, (name, terms)
            assert reduction_order_violations(library_sql(name)) == [], name

    def test_dropping_the_priority_from_the_order_by_is_caught(self):
        """The gate's own teeth: this is the edit that used to stay green (QA-D05-008)."""
        sql = library_sql("measurement-omop.json")
        broken = sql.replace("            vocabulary_priority NULLS LAST,\n", "")
        assert broken != sql, "the measurement reduction no longer orders by the priority"
        assert reduction_order_violations(broken), (
            "a reduction ordered without vocabulary_priority must be a gate failure"
        )

    def test_priority_is_ascending_and_unique_per_system(self):
        systems = [entry["system"] for entry in VOCABULARY["vocabulary"]]
        assert len(systems) == len(set(systems))
        assert {entry["priority"] for entry in VOCABULARY["vocabulary"]} == {1, 2, 3}


class TestTheSupplementsAreTheAnchorsTheManifestNames:
    def test_it_is_a_monolithic_concept_map(self):
        assert SUPPLEMENTS["resourceType"] == "ConceptMap"
        assert SUPPLEMENTS["status"] == "active"
        assert SUPPLEMENTS["group"], "a map with no group anchors nothing"

    def test_it_anchors_exactly_the_three_fhir_vocabularies(self):
        assert [group["source"] for group in SUPPLEMENTS["group"]] == [
            "http://hl7.org/fhir/administrative-gender",
            "http://terminology.hl7.org/CodeSystem/v3-ActCode",
            "http://terminology.hl7.org/CodeSystem/condition-category",
        ]

    def test_the_wheel_conceptmap_view_flattens_it(self):
        """It is DATA for the shipped View, not a private table: the View answers its seven rows."""
        import fhir4ds
        from fhir4ds.viewdef.generator import SQLGenerator
        from fhir4ds.viewdef.parser import parse_view_definition

        con = fhir4ds.create_connection()
        con.execute("CREATE TABLE resources (resource JSON)")
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(SUPPLEMENTS)])
        view = parse_view_definition(json.loads((OMOP_DIR / "conceptmap-view.json").read_text()))
        rows = con.execute(SQLGenerator(source_table="resources").generate(view)).fetchall()
        assert {(row[0], row[1], row[2]) for row in rows} == {
            ("http://hl7.org/fhir/administrative-gender", "male", "8507"),
            ("http://hl7.org/fhir/administrative-gender", "female", "8532"),
            ("http://terminology.hl7.org/CodeSystem/v3-ActCode", "IMP", "9201"),
            ("http://terminology.hl7.org/CodeSystem/v3-ActCode", "AMB", "9202"),
            ("http://terminology.hl7.org/CodeSystem/v3-ActCode", "EMER", "9203"),
            ("http://terminology.hl7.org/CodeSystem/condition-category", "problem-list-item", "38000245"),
            ("http://terminology.hl7.org/CodeSystem/condition-category", "encounter-diagnosis", "43542353"),
        }

    def test_the_manifest_points_at_the_resource(self):
        assert MANIFEST["conceptmap_source"]["supplements"] == "conceptmap-supplements.json"


class TestTheTypeConceptSplitTheManifestDocuments:
    """§2.2's split, asserted against the Queries: constants in the Queries, vocabulary via the map."""

    def test_the_ehr_family_is_literal_in_six_queries(self):
        for name in ("visit-occurrence-omop.json", "procedure-occurrence-omop.json",
                     "device-exposure-omop.json", "measurement-omop.json",
                     "observation-omop.json", "death-omop.json"):
            assert "32810 AS" in library_sql(name), name

    def test_condition_keeps_a_map_derived_type_concept(self):
        sql = library_sql("condition-occurrence-omop.json")
        assert "32810" not in sql
        assert "LEFT JOIN map AS t" in sql


class TestTheGateIsSelfExtending:
    """Review REV-007: the reducing set must follow the manifest, not a hand-kept list.

    `REDUCING` was five literal filenames, so a sixth reducing Query (or a table that starts reducing)
    would silently escape the vocabulary-equality and reduction-shape gates below.
    """

    def test_the_reducing_set_is_derived_from_the_manifest_not_listed(self):
        # A manifest naming the same libraries plus a synthetic entry pointing at a reducing one: the
        # derivation must find it with nobody editing a list.
        synthetic = {"sql_queries": dict(MANIFEST["sql_queries"])}
        synthetic["sql_queries"]["not_a_table"] = "measurement-omop.json"
        synthetic["sql_queries"]["plain_table"] = "person-omop.json"
        derived = reducing_queries(synthetic)
        assert "not_a_table" in derived, derived
        assert "plain_table" not in derived, derived  # person does not reduce
        assert set(derived) - {"not_a_table"} == set(REDUCING), derived

    def test_every_manifest_query_that_reduces_is_gated(self):
        derived = reducing_queries(MANIFEST)
        declared = {
            table
            for table, library in manifest_queries(MANIFEST).items()
            if "QUALIFY ROW_NUMBER" in library_sql(
                library if library.endswith(".json") else f"{library}.json")
        }
        assert set(derived) == declared, (sorted(derived), sorted(declared))
        assert derived, "no reducing query found: the gates below would be vacuous"

    def test_a_reducing_query_filed_under_analytics_queries_is_still_gated(self):
        """QA-D05-008: the derivation read `sql_queries` only, so this Query escaped every gate."""
        synthetic = {
            "sql_queries": dict(MANIFEST["sql_queries"]),
            # `analytics_queries` maps a Library name to a description: the KEY is the file.
            "analytics_queries": {"measurement-omop": "a reducing Query filed as an analytical one"},
        }
        assert "measurement-omop" in reducing_queries(synthetic)


class TestTheAgentsDoctrineNamesTheDriftGate:
    """Review REV-005: AGENTS.md is the file a maintainer reads first; it must not stop short."""

    def test_agents_md_says_the_cte_is_rendered_and_names_the_gate(self):
        agents = (OMOP_DIR.parents[1] / "AGENTS.md").read_text()
        reference = "docs/reference/rules-fhir4ds__viewdef.md"
        assert f"../../{reference}#VD002" in agents, (
            "AGENTS.md must link maintainers to the OMOP mapping doctrine"
        )
        rules = (OMOP_DIR.parents[3] / reference).read_text()
        doctrine = rules[rules.index("THE VIEWS EXTRACT AND THE QUERIES MAP"):]
        assert "vocabulary.json" in doctrine
        assert "rendered from" in doctrine.lower(), "the CTE's provenance must be stated"
        assert "TestVocabularyJsonIsThePriorityTheQueriesUse" in doctrine, (
            "the drift gate must be named, or the duplication has no referee a maintainer can find"
        )
