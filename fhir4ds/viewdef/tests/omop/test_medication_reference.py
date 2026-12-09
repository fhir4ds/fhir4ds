"""OMOP medication references (card §2.3, §3.3).

`MedicationRequest.medication[x]` is a CHOICE: the code is either inline (`medicationCodeableConcept`)
or a pointer (`medicationReference`) to a `Medication` resource. The drug Views used to read
`medication.ofType(CodeableConcept)` only, so a reference produced a NULL `source_code`, the map join
found nothing, and `drug_concept_id` became `0` — silently, in a column that looks legitimate.

The shipped mapping now carries a `medication` View (id + exploded codings) and the drug Views name the
reference, so `drug_exposure` can COALESCE the inline coding with the joined one. A resource with
neither yields concept id 0 rather than an error: "no concept" is an answer, a crash is not.
"""

import json
from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.viewdef.generator import SQLGenerator
from fhir4ds.viewdef.omop_runner import create_omop_views
from fhir4ds.viewdef.parser import parse_view_definition

OMOP_DIR = Path(__file__).parents[2] / "resources" / "omop"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"


def _coding(system: str, code: str) -> dict:
    return {"system": system, "code": code}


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


def _views_connection(*resources: dict):
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    create_omop_views(con, source_table="resources")
    return con


def _request(**overrides) -> dict:
    resource = {
        "resourceType": "MedicationRequest",
        "id": "mr1",
        "status": "active",
        "subject": {"reference": "Patient/p1"},
        "authoredOn": "2024-03-02T09:00:00Z",
    }
    resource.update(overrides)
    return resource


class TestMedicationView:
    def test_it_answers_the_id_and_every_coding(self):
        view = json.loads((OMOP_DIR / "medication-view.json").read_text())
        assert view["resource"] == "Medication"
        con = fhir4ds.create_connection()
        con.execute("CREATE TABLE resources (resource JSON)")
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps({
            "resourceType": "Medication", "id": "med-1",
            "code": {"coding": [_coding(RXNORM, "1049697"), _coding(ICD10CM, "Z79")]},
        })])
        sql = SQLGenerator(source_table="resources").generate(parse_view_definition(view))
        rows = con.execute(sql).fetchall()
        assert sorted(rows) == [("med-1", "1049697", RXNORM, 0), ("med-1", "Z79", ICD10CM, 1)]

    def test_the_manifest_ships_it(self):
        manifest = json.loads((OMOP_DIR / "manifest.json").read_text())
        assert "medication-view" in manifest["views"]


class TestReferenceResolves:
    MAP = ((RXNORM, "1049697", "1128940"),)

    def test_a_medication_reference_resolves_through_the_medication_view(self):
        con = _views_connection(
            _request(medicationReference={"reference": "Medication/med-1"}),
            {"resourceType": "Medication", "id": "med-1",
             "code": {"coding": [_coding(RXNORM, "1049697")]}},
            _concept_map(*self.MAP),
        )
        assert con.execute(
            "SELECT count(*), min(drug_concept_id), min(drug_source_value) FROM omop.drug_exposure"
        ).fetchone() == (1, 1128940, "1049697")

    def test_an_absolute_reference_resolves_too(self):
        con = _views_connection(
            _request(medicationReference={"reference": "https://example.org/fhir/Medication/med-1"}),
            {"resourceType": "Medication", "id": "med-1",
             "code": {"coding": [_coding(RXNORM, "1049697")]}},
            _concept_map(*self.MAP),
        )
        assert con.execute("SELECT drug_concept_id FROM omop.drug_exposure").fetchone() == (1128940,)

    def test_an_inline_codeable_concept_still_works(self):
        con = _views_connection(
            _request(medicationCodeableConcept={"coding": [_coding(RXNORM, "1049697")]}),
            _concept_map(*self.MAP),
        )
        assert con.execute("SELECT drug_concept_id FROM omop.drug_exposure").fetchone() == (1128940,)

    def test_the_inline_coding_wins_over_the_reference(self):
        """`COALESCE(inline, joined)`: a resource that carries both is answered by what it carries."""
        con = _views_connection(
            _request(
                medicationCodeableConcept={"coding": [_coding(RXNORM, "999")]},
                medicationReference={"reference": "Medication/med-1"},
            ),
            {"resourceType": "Medication", "id": "med-1",
             "code": {"coding": [_coding(RXNORM, "1049697")]}},
            _concept_map(*self.MAP),
        )
        assert con.execute(
            "SELECT count(*), min(drug_source_value) FROM omop.drug_exposure"
        ).fetchone() == (1, "999")

    def test_neither_inline_nor_reference_is_concept_zero_not_a_crash(self):
        con = _views_connection(_request(), _concept_map(*self.MAP))
        assert con.execute("SELECT count(*), min(drug_concept_id) FROM omop.drug_exposure").fetchone() == (1, 0)

    def test_a_reference_to_a_medication_the_data_does_not_carry_is_concept_zero(self):
        con = _views_connection(
            _request(medicationReference={"reference": "Medication/missing"}),
            _concept_map(*self.MAP),
        )
        assert con.execute("SELECT count(*), min(drug_concept_id) FROM omop.drug_exposure").fetchone() == (1, 0)

    def test_a_dispense_reference_resolves_as_well(self):
        con = _views_connection(
            {"resourceType": "MedicationDispense", "id": "md1", "status": "completed",
             "subject": {"reference": "Patient/p1"}, "whenHandedOver": "2024-03-03",
             "medicationReference": {"reference": "Medication/med-1"}},
            {"resourceType": "Medication", "id": "med-1",
             "code": {"coding": [_coding(RXNORM, "1049697")]}},
            _concept_map(*self.MAP),
        )
        assert con.execute(
            "SELECT drug_concept_id, drug_type_concept_id FROM omop.drug_exposure"
        ).fetchone() == (1128940, 38000175)


class TestTheDrugArmsCarryTheReference:
    """`drug_exposure` unions the five arms positionally, so every arm must carry the column."""

    ARMS = ("medication-request", "medication-statement", "medication-administration",
            "medication-dispense", "immunization")

    def test_every_arm_exposes_medication_reference_in_the_same_position(self):
        """The UNION is positional, so the five arms must emit one identical column list.

        Checked on the GENERATED SQL (what the union actually reads), not on the JSON: the nested
        coding select is projected after the arm's own columns, and only the SQL knows the order.
        """
        schemas = []
        for arm in self.ARMS:
            con = fhir4ds.create_connection()
            con.execute("CREATE TABLE resources (resource JSON)")
            view = json.loads((OMOP_DIR / f"drug-exposure-{arm}-source-view.json").read_text())
            sql = SQLGenerator(source_table="resources").generate(parse_view_definition(view))
            schemas.append([d[0] for d in con.execute(sql).description])
        assert len({tuple(schema) for schema in schemas}) == 1, schemas
        assert "medication_reference" in schemas[0]
