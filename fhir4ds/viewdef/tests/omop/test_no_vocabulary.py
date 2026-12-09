"""OMOP library: the Views carry no vocabulary and no OMOP semantics (card §2.2/§3.1).

A ViewDefinition under ``fhir4ds/viewdef/resources/omop`` is a *FHIR extraction*: it may reshape a
resource, and it may not decide which vocabulary a coding belongs to nor which OMOP type concept
classifies a row. Both are facts about the mapping, not about the resource, and the SQL Queries own
them (``sqlqueries/*.json``) — that is the whole point of the split.

This file is the grep-level assertion the card asks for, expressed as a test rather than a habit:
**zero** ``%constant`` reference survives in any shipped View, and no View declares a ``constant``
array at all. It also pins where the four OMOP type concepts went, so "the Views lost them" cannot
quietly become "they were dropped on the floor".
"""

import base64
import json
import re
from pathlib import Path

OMOP_DIR = Path(__file__).parents[2] / "resources" / "omop"

# The nine vocabulary URIs and the four OMOP type concepts the Views used to carry.
REMOVED_CONSTANTS = (
    "rxnorm_uri",
    "ndc_uri",
    "snomed_uri",
    "loinc_uri",
    "cvx_uri",
    "icd10cm_uri",
    "icd10_uri",
    "icd10pcs_uri",
    "cpt4_uri",
    "rx_prescription_written",
    "rx_dispensed",
    "rx_administered",
    "ehr_type_concept",
)
# The type concepts, and the value each source had while the Views carried it.
EHR_TYPE_CONCEPT = "32810"
DRUG_TYPE_CONCEPT_ARM = {
    "MedicationRequest": "38000177",
    "MedicationStatement": "38000175",
    "MedicationAdministration": "38000180",
    "MedicationDispense": "38000175",
    "Immunization": "38000180",
}
# Every table whose type concept is the EHR-record family, in the query that owns it.
EHR_TYPED_TABLES = (
    "visit_occurrence",
    "procedure_occurrence",
    "device_exposure",
    "measurement",
    "observation",
    "death",
)
ASYNC_REFERENCE = re.compile(r"%([A-Za-z][A-Za-z0-9_]*)")
# The built-in FHIRPath environment variables are runtime values, not ViewDefinition constants.
BUILTIN = {"context", "resource", "rootResource", "rowIndex", "ucum"}


def view_files() -> list[Path]:
    return sorted(OMOP_DIR.glob("*.json"))


def _paths(select: list[dict]) -> list[str]:
    found: list[str] = []
    for item in select:
        for column in item.get("column") or []:
            found.append(str(column["path"]))
        for where in item.get("where") or []:
            found.append(str(where["path"]))
        if item.get("forEach"):
            found.append(str(item["forEach"]))
        if item.get("forEachOrNull"):
            found.append(str(item["forEachOrNull"]))
        found.extend(_paths(item.get("select") or []))
    return found


def _library_sql(table: str) -> str:
    path = OMOP_DIR / "sqlqueries" / f"{table.replace('_', '-')}-omop.json"
    library = json.loads(path.read_text(encoding="utf-8"))
    entries = [
        c for c in library["content"] if c.get("contentType", "").startswith("application/sql")
    ]
    duckdb = [c for c in entries if "dialect=duckdb" in c.get("contentType", "")]
    return base64.b64decode((duckdb or entries)[0]["data"]).decode("utf-8")


class TestNoConstantSurvives:
    def test_no_view_declares_a_constant(self):
        declared = {
            path.name: [c["name"] for c in json.loads(path.read_text()).get("constant") or []]
            for path in view_files()
        }
        assert declared, "the OMOP resource directory is empty — this test would pass vacuously"
        assert {name: names for name, names in declared.items() if names} == {}

    def test_no_view_references_a_constant(self):
        referenced: dict[str, list[str]] = {}
        for path in view_files():
            view = json.loads(path.read_text())
            named = sorted(
                {
                    m.group(1)
                    for expr in _paths(view.get("select") or [])
                    for m in ASYNC_REFERENCE.finditer(expr)
                    if m.group(1) not in BUILTIN
                }
            )
            if named:
                referenced[path.name] = named
        assert referenced == {}

    def test_the_removed_constant_inventory_is_complete(self):
        """A guard on this file itself: the inventory must still describe the removal."""
        vocabulary = {name for name in REMOVED_CONSTANTS if name.endswith("_uri")}
        assert vocabulary == {
            "rxnorm_uri",
            "ndc_uri",
            "snomed_uri",
            "loinc_uri",
            "cvx_uri",
            "icd10cm_uri",
            "icd10_uri",
            "icd10pcs_uri",
            "cpt4_uri",
        }
        type_concepts = set(REMOVED_CONSTANTS) - vocabulary
        assert type_concepts == {
            "rx_prescription_written",
            "rx_dispensed",
            "rx_administered",
            "ehr_type_concept",
        }


class TestTypeConceptsMovedToTheQueries:
    def test_the_ehr_family_is_a_literal_in_each_table_s_query(self):
        for table in EHR_TYPED_TABLES:
            sql = _library_sql(table)
            column = {
                "visit_occurrence": "visit_type_concept_id",
                "procedure_occurrence": "procedure_type_concept_id",
                "device_exposure": "device_type_concept_id",
                "measurement": "measurement_type_concept_id",
                "observation": "observation_type_concept_id",
                "death": "death_type_concept_id",
            }[table]
            assert re.search(
                rf'{EHR_TYPE_CONCEPT}\s+AS\s+"{column}"', sql
            ), f"{table} does not name {EHR_TYPE_CONCEPT} as {column}:\n{sql}"

    def test_the_drug_query_keeps_each_source_s_own_type_concept(self):
        sql = _library_sql("drug_exposure")
        for source, concept in DRUG_TYPE_CONCEPT_ARM.items():
            assert re.search(
                rf"WHEN\s+'{source}'\s+THEN\s+{concept}\b", sql
            ), f"drug_exposure lost {source} -> {concept}"

    def test_condition_keeps_its_map_derived_type_concept(self):
        sql = _library_sql("condition_occurrence")
        # Vocabulary, not a constant: the condition's CATEGORY concept id, from the map join.
        assert "LEFT JOIN map AS t" in sql
        assert "t.concept_code = c.category_source_code" in sql
        assert re.search(r'COALESCE\(w\.type_concept_id, 0\) AS "condition_type_concept_id"', sql)


class TestViewsStillReshape:
    """Removing the constants must not remove the columns the Queries read."""

    SOURCE_COLUMNS = {
        "condition-occurrence-source-view": ("code", ("source_code", "source_system")),
        "procedure-occurrence-source-view": ("code", ("source_code", "source_system")),
        "measurement-source-view": ("code", ("source_code", "source_system")),
        "observation-source-view": ("code", ("source_code", "source_system")),
        "drug-exposure-medication-request-source-view": (
            "medication.ofType(CodeableConcept)",
            ("source_code", "source_system"),
        ),
        "drug-exposure-immunization-source-view": ("vaccineCode", ("source_code", "source_system")),
        "visit-occurrence-source-view": ("class", ("source_code", "source_system")),
    }

    def test_each_staging_view_still_emits_code_and_system(self):
        for stem, (_element, columns) in self.SOURCE_COLUMNS.items():
            view = json.loads((OMOP_DIR / f"{stem}.json").read_text())
            names = set()
            for item in view["select"]:
                for column in item.get("column") or []:
                    names.add(column["name"])
                for nested in item.get("select") or []:
                    for column in nested.get("column") or []:
                        names.add(column["name"])
            missing = [name for name in columns if name not in names]
            assert missing == [], f"{stem} lost {missing}"
