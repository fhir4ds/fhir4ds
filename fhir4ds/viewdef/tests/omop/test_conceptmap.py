"""OMOP S1: the ConceptMap view + curated supplements.

The STANDARD MONOLITHIC ConceptMap (all groups in one resource) is the converter contract; the
conceptmap VD flattens it into one row per mapping (Muse-R1 functional dependency), materialized as
the ``omop.omop_conceptmap`` join target for the event Queries.

The View answers a MAPPING question — "for this (system, code), which OMOP concept?" — and nothing
else. It used to also name each source system's ``vocabulary_id`` through an ``iif`` chain over eight
``%<name>_uri`` constants, i.e. the View decided which vocabulary a coding belonged to. That is
vocabulary knowledge, not extraction, so it moved out: the row shape is now
``(source_system, concept_code, concept_id, concept_name, equivalence)`` and ``vocabulary.json`` /
the SQL Queries own everything about vocabularies (card §2.2, BUGFIX-001).
"""

import json
from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator

OMOP_DIR = Path(__file__).parents[2] / "resources" / "omop"

ATHENA_STYLE = {
    "resourceType": "ConceptMap", "id": "athena-loinc", "status": "active",
    "group": [{"source": "http://loinc.org", "element": [
        {"code": "718-7", "target": [
            {"code": "3024929", "equivalence": "equal",
             "display": "Hemoglobin [Mass/volume] in Blood"}]}]}],
}

MULTI_TARGET = {
    "resourceType": "ConceptMap", "id": "multi", "status": "active",
    "group": [{"source": "http://loinc.org", "element": [
        {"code": "x1", "target": [{"code": "111", "equivalence": "unmatched"}]},
        {"code": "x2", "target": [
            {"code": "222", "equivalence": "equal"},
            {"code": "333", "equivalence": "wider"}]}]}],
}

LOCAL_CS = {
    "resourceType": "ConceptMap", "id": "local", "status": "active",
    "group": [{"source": "http://example.org/local-cs", "element": [
        {"code": "L1", "target": [{"code": "999", "equivalence": "equivalent"}]}]}],
}

# The row the View answers, by position: the mapping, and nothing that classifies it.
COLUMNS = ("source_system", "concept_code", "concept_id", "concept_name", "equivalence")


def _run(con, *resources):
    for r in resources:
        con.execute("INSERT INTO __vd_src VALUES (?)", [json.dumps(r)])
    vd = parse_view_definition(json.loads((OMOP_DIR / "conceptmap-view.json").read_text()))
    sql = SQLGenerator(source_table="__vd_src").generate(vd)
    return con.execute(sql).fetchall()


@pytest.fixture()
def conn():
    con = fhir4ds.create_connection()
    con.execute("CREATE OR REPLACE TABLE __vd_src (resource JSON)")
    return con


class TestConceptMapView:
    def test_row_shape_carries_the_mapping_only(self, conn):
        rows = _run(conn, ATHENA_STYLE)
        assert rows and len(rows[0]) == len(COLUMNS)

    def test_supplements_resolve(self, conn):
        sup = json.loads((OMOP_DIR / "conceptmap-supplements.json").read_text())
        rows = _run(conn, sup)
        by = {(r[0], r[1]): r[2] for r in rows}
        assert by[("http://hl7.org/fhir/administrative-gender", "male")] == "8507"
        assert by[("http://hl7.org/fhir/administrative-gender", "female")] == "8532"
        assert by[("http://terminology.hl7.org/CodeSystem/v3-ActCode", "IMP")] == "9201"
        assert by[("http://terminology.hl7.org/CodeSystem/v3-ActCode", "AMB")] == "9202"
        assert by[("http://terminology.hl7.org/CodeSystem/v3-ActCode", "EMER")] == "9203"
        assert by[("http://terminology.hl7.org/CodeSystem/condition-category", "problem-list-item")] == "38000245"
        assert by[("http://terminology.hl7.org/CodeSystem/condition-category", "encounter-diagnosis")] == "43542353"

    def test_athena_style_conversion(self, conn):
        rows = _run(conn, ATHENA_STYLE)
        hit = [r for r in rows if r[1] == "718-7"]
        assert hit == [("http://loinc.org", "718-7", "3024929",
                        "Hemoglobin [Mass/volume] in Blood", "equal")]

    def test_unknown_source_system_passes_through_verbatim(self, conn):
        rows = _run(conn, LOCAL_CS)
        hit = [r for r in rows if r[1] == "L1"]
        assert hit[0][0] == "http://example.org/local-cs"

    def test_functional_dependency_first_target_only(self, conn):
        rows = _run(conn, MULTI_TARGET)
        hit = [r for r in rows if r[1] == "x2"]
        assert len(hit) == 1 and hit[0][2] == "222"
        assert [r for r in rows if r[1] == "x1"] == []

    def test_unmatched_equivalence_filtered(self, conn):
        rows = _run(conn, MULTI_TARGET)
        assert [r for r in rows if r[1] == "x1"] == []


class TestVocabularyTable:
    def test_closed_set_shape(self):
        vocab = json.loads((OMOP_DIR / "vocabulary.json").read_text())
        by_system = {e["system"]: e for e in vocab["vocabulary"]}
        assert by_system["http://loinc.org"]["vocabulary_id"] == "LOINC"
        assert by_system["http://snomed.info/sct"]["vocabulary_id"] == "SNOMED"
        assert by_system["http://www.nlm.nih.gov/research/umls/rxnorm"]["vocabulary_id"] == "RxNorm"
        assert by_system["http://hl7.org/fhir/sid/icd-10-cm"]["vocabulary_id"] == "ICD10CM"
        assert by_system["http://hl7.org/fhir/sid/ndc"]["vocabulary_id"] == "NDC"
        assert all("priority" in e for e in vocab["vocabulary"])
        assert by_system["http://snomed.info/sct"]["priority"] < by_system["http://hl7.org/fhir/sid/ndc"]["priority"]

    def test_no_vocabulary_fact_is_left_in_a_view(self):
        """`vocabulary.json` is the ONE place a system is named as a vocabulary."""
        view = json.loads((OMOP_DIR / "conceptmap-view.json").read_text())
        assert "constant" not in view
        names = {
            column["name"]
            for item in view["select"]
            for column in item.get("column") or []
        }
        assert "vocabulary_id" not in names
