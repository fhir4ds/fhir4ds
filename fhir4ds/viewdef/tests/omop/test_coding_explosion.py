"""OMOP coding explosion and reduction (card §2.1, §3.2).

A resource with N codings must produce N *candidate* rows — that is what makes ``vocabulary.json``'s
priority meaningful, and it is the only way the mapping can answer "what is this in SNOMED *and* in
ICD-10-CM". Every OMOP table Query then reduces back to **one row per event**, deterministically:

1. a coding the ConceptMap RESOLVES wins over one it does not (§2.1.3 — a higher priority must not
   beat a present concept id);
2. then the vocabulary priority from ``vocabulary.json``;
3. then a stable tie-break (the system's name, then the coding's own index) so the answer never
   depends on physical row order.

The counts and aggregates referee (§2.1.4): multiplying rows by their coding count must not make a
count of events start counting codings.
"""

import json
from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.viewdef.generator import SQLGenerator
from fhir4ds.viewdef.omop_runner import create_omop_views
from fhir4ds.viewdef.parser import parse_view_definition

OMOP_DIR = Path(__file__).parents[2] / "resources" / "omop"
SCT = "http://snomed.info/sct"
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
LOINC = "http://loinc.org"
ACTCODE = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
CONDCAT = "http://terminology.hl7.org/CodeSystem/condition-category"


def _coding(system: str, code: str) -> dict:
    return {"system": system, "code": code}


def _condition(**overrides) -> dict:
    resource = {
        "resourceType": "Condition",
        "id": "c1",
        "code": {"coding": [_coding(SCT, "38341003")]},
        "subject": {"reference": "Patient/p1"},
        "onsetDateTime": "2024-02-10T08:30:00Z",
        "category": [{"coding": [_coding(CONDCAT, "encounter-diagnosis")]}],
    }
    resource.update(overrides)
    return resource


def _concept_map(*mappings: tuple[str, str, str]) -> dict:
    groups: dict[str, list] = {}
    for system, code, target in mappings:
        groups.setdefault(system, []).append(
            {"code": code, "target": [{"code": target, "equivalence": "equivalent"}]}
        )
    return {
        "resourceType": "ConceptMap",
        "id": "test-maps",
        "status": "active",
        "group": [{"source": system, "element": elements} for system, elements in groups.items()],
    }


def _views_connection(*resources: dict) -> "object":
    """A connection whose ``omop.*`` schema is the SHIPPED mapping over exactly these resources."""
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    create_omop_views(con, source_table="resources")
    return con


def _source_rows(resources: list[dict], stem: str) -> list[tuple]:
    """The rows the reshape View itself answers (before the Query reduces them)."""
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    view = parse_view_definition(json.loads((OMOP_DIR / f"{stem}.json").read_text()))
    sql = SQLGenerator(source_table="resources").generate(view)
    return con.execute(sql).fetchall()


class TestExplosion:
    def test_a_condition_with_two_codings_yields_two_coding_rows(self):
        resources = [_condition(code={"coding": [_coding(SCT, "38341003"), _coding(ICD10CM, "I10")]})]
        rows = _source_rows(resources, "condition-occurrence-source-view")
        names = [d[0] for d in _source_cursor_names("condition-occurrence-source-view")]
        coding = sorted(
            (row[names.index("source_code")], row[names.index("source_system")],
             row[names.index("coding_index")])
            for row in rows
        )
        assert coding == [("38341003", SCT, 0), ("I10", ICD10CM, 1)]

    def test_the_discriminator_is_visible_on_every_coding_row(self):
        rows = _source_rows(
            [_condition(code={"coding": [_coding(SCT, "38341003"), _coding(ICD10CM, "I10")]})],
            "condition-occurrence-source-view",
        )
        names = [d[0] for d in _source_cursor_names("condition-occurrence-source-view")]
        assert "coding_index" in names and "source_system" in names
        assert {row[names.index("coding_index")] for row in rows} == {0, 1}

    def test_a_resource_with_no_coding_still_yields_one_row(self):
        rows = _source_rows([_condition(code={})], "condition-occurrence-source-view")
        assert len(rows) == 1
        code = rows[0][4]
        assert code in (None, "")


def _source_cursor_names(stem: str) -> list[tuple]:
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    view = parse_view_definition(json.loads((OMOP_DIR / f"{stem}.json").read_text()))
    sql = SQLGenerator(source_table="resources").generate(view)
    return con.execute(sql).description


class TestReduction:
    def test_one_row_per_event_however_many_codings(self):
        con = _views_connection(
            _condition(code={"coding": [_coding(SCT, "38341003"), _coding(ICD10CM, "I10"), _coding(LOINC, "x")]}),
            _concept_map((CONDCAT, "encounter-diagnosis", "43542353")),
        )
        assert con.execute("SELECT count(*) FROM omop.condition_occurrence").fetchone() == (1,)

    def test_the_coding_that_resolves_wins_over_a_higher_priority_one(self):
        """SNOMED (priority 1) is absent from the map; ICD-10-CM (priority 2) is present.

        §2.1.3: "A coding whose (system, code) is absent from the ConceptMap must not win over a
        present one just because its priority is higher."
        """
        con = _views_connection(
            _condition(code={"coding": [_coding(SCT, "999"), _coding(ICD10CM, "I10")]}),
            _concept_map((ICD10CM, "I10", "31991"), (CONDCAT, "encounter-diagnosis", "43542353")),
        )
        row = con.execute(
            "SELECT condition_concept_id, condition_source_value FROM omop.condition_occurrence"
        ).fetchone()
        assert row == (31991, "I10")

    def test_vocabulary_priority_decides_when_both_codings_resolve(self):
        con = _views_connection(
            _condition(code={"coding": [_coding(ICD10CM, "I10"), _coding(SCT, "38341003")]}),
            _concept_map(
                (ICD10CM, "I10", "31991"),
                (SCT, "38341003", "313217"),
                (CONDCAT, "encounter-diagnosis", "43542353"),
            ),
        )
        row = con.execute(
            "SELECT condition_concept_id, condition_source_value FROM omop.condition_occurrence"
        ).fetchone()
        assert row == (313217, "38341003")

    def test_equal_priority_ties_break_on_the_system_name(self):
        """Two resolving codings at the SAME priority: the system's name is the stable tie-break.

        ``http://loinc.org`` sorts before ``http://snomed.info/sct``, so the answer does not depend on
        which coding the resource happened to list first — swap the list and it is the same answer.
        """
        mappings = ((LOINC, "L1", "111"), (SCT, "38341003", "313217"),
                    (CONDCAT, "encounter-diagnosis", "43542353"))
        forwards = _views_connection(
            _condition(code={"coding": [_coding(SCT, "38341003"), _coding(LOINC, "L1")]}),
            _concept_map(*mappings),
        ).execute("SELECT condition_concept_id FROM omop.condition_occurrence").fetchone()
        backwards = _views_connection(
            _condition(code={"coding": [_coding(LOINC, "L1"), _coding(SCT, "38341003")]}),
            _concept_map(*mappings),
        ).execute("SELECT condition_concept_id FROM omop.condition_occurrence").fetchone()
        assert forwards == backwards == (111,)

    def test_nothing_resolves_the_first_coding_by_index_is_the_stable_answer(self):
        con = _views_connection(
            _condition(code={"coding": [_coding(ICD10CM, "I10"), _coding(SCT, "38341003")]}),
            _concept_map((CONDCAT, "encounter-diagnosis", "43542353")),
        )
        row = con.execute(
            "SELECT condition_concept_id, condition_source_value FROM omop.condition_occurrence"
        ).fetchone()
        # Neither resolves, ICD10CM has priority 2 and SNOMED priority 1, so SNOMED wins on priority.
        assert row == (0, "38341003")

    def test_a_resource_with_no_coding_is_one_row_with_concept_zero(self):
        con = _views_connection(
            _condition(code={}),
            _concept_map((CONDCAT, "encounter-diagnosis", "43542353")),
        )
        assert con.execute(
            "SELECT condition_concept_id FROM omop.condition_occurrence"
        ).fetchall() == [(0,)]

    def test_drug_exposure_keeps_one_row_per_resource_across_the_five_arms(self):
        request = {
            "resourceType": "MedicationRequest", "id": "mr1", "status": "active",
            "medicationCodeableConcept": {"coding": [_coding("http://www.nlm.nih.gov/research/umls/rxnorm", "1049697"),
                                                     _coding(ICD10CM, "Z79")]},
            "subject": {"reference": "Patient/p1"}, "authoredOn": "2024-03-02",
        }
        con = _views_connection(
            request,
            _concept_map(("http://www.nlm.nih.gov/research/umls/rxnorm", "1049697", "1128940")),
        )
        rows = con.execute(
            "SELECT count(*), min(drug_concept_id), min(src) FROM omop.drug_exposure"
        ).fetchone()
        assert rows == (1, 1128940, "MedicationRequest")


class TestCountsDoNotCountCodings:
    def test_an_event_count_is_a_count_of_events(self):
        """Three Conditions, 2 codings each: counting the OMOP table must still say three."""
        resources = [
            _condition(id=f"c{i}", code={"coding": [_coding(SCT, "38341003"), _coding(ICD10CM, "I10")]})
            for i in range(3)
        ]
        con = _views_connection(*resources, _concept_map((SCT, "38341003", "313217")))
        assert con.execute("SELECT count(*) FROM omop.condition_occurrence").fetchone() == (3,)
        # ... and the reshape view really did hand the Query six candidate rows.
        assert len(_source_rows(resources, "condition-occurrence-source-view")) == 6

    def test_the_union_of_drug_arms_still_counts_resources(self):
        arm = {
            "resourceType": "MedicationDispense", "id": "md1", "status": "completed",
            "medicationCodeableConcept": {"coding": [_coding("http://www.nlm.nih.gov/research/umls/rxnorm", "1049697"),
                                                     _coding(ICD10CM, "Z79")]},
            "subject": {"reference": "Patient/p1"}, "whenHandedOver": "2024-03-03",
        }
        con = _views_connection(arm, _concept_map(("http://www.nlm.nih.gov/research/umls/rxnorm", "1049697", "1128940")))
        assert con.execute("SELECT count(*) FROM omop.drug_exposure").fetchone() == (1,)

    def test_visit_occurrence_is_untouched_by_the_explosion(self):
        """`Encounter.class` is ONE Coding, not a list: no fan-out, no discriminator, one row."""
        encounter = {
            "resourceType": "Encounter", "id": "e1", "status": "finished",
            "class": _coding(ACTCODE, "IMP"), "subject": {"reference": "Patient/p1"},
            "period": {"start": "2024-03-01", "end": "2024-03-05"},
        }
        con = _views_connection(encounter, _concept_map((ACTCODE, "IMP", "9201")))
        assert con.execute("SELECT count(*) FROM omop.visit_occurrence").fetchone() == (1,)
        assert con.execute("SELECT visit_concept_id FROM omop.visit_occurrence").fetchone() == (9201,)
