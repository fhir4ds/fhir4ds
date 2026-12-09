"""The reduction's map read and its partition key (code review REV-002, REV-003).

Two invariants the shipped Queries must hold, both found by the reviewer's probes against the
decoded SQL rather than by the earlier tests:

* **REV-002 — the map is read through ONE deduplicated lookup.** The five reducing Queries wrap
  `omop.omop_conceptmap` in a `map` CTE (`GROUP BY source_system, concept_code`, `MIN(concept_id)`)
  because `conceptmap-view` flattens whatever ConceptMap the corpus carries and nothing forbids two
  groups with the same `source`. `person` and `visit_occurrence` were still joining the map raw, so one
  duplicated map row doubled a patient and a visit — and a doubled `person` table doubles every
  patient-level aggregate downstream.

* **REV-003 — the partition key must separate id-less events.** The reduction partitions by the event
  key, and every NULL key is one partition, so N id-less resources collapsed to 1 row where `dev`
  emitted N. Dropping an event that HAS a resolvable coding is the one failure mode this design must
  not have (card §2.1.4).
"""

import json
from pathlib import Path

import fhir4ds
from fhir4ds.viewdef.omop_runner import create_omop_views

OMOP_DIR = Path(__file__).parents[2] / "resources" / "omop"
GENDER = "http://hl7.org/fhir/administrative-gender"
ACTCODE = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
SCT = "http://snomed.info/sct"
CONDCAT = "http://terminology.hl7.org/CodeSystem/condition-category"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"


def _coding(system: str, code: str) -> dict:
    return {"system": system, "code": code}


def _duplicated_map(*mappings: tuple[str, str, str]) -> list[dict]:
    """Two ConceptMaps that answer the SAME (system, code) — one duplicated map row, either way round."""
    def one(identifier: str, flt: bool) -> dict:
        groups: dict[str, list] = {}
        for system, code, target in mappings:
            groups.setdefault(system, []).append(
                {"code": code, "target": [{"code": target, "equivalence": "equivalent"}]}
            )
        return {
            "resourceType": "ConceptMap", "id": identifier, "status": "active",
            "group": [{"source": system, "element": elements} for system, elements in groups.items()],
        }

    return [one("maps-a", True), one("maps-b", False)]


def _views_connection(*resources: dict):
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    create_omop_views(con, source_table="resources")
    return con


class TestTheMapIsReadOncePerCode:
    """REV-002: one duplicated map row must not duplicate a person or a visit."""

    def test_a_duplicated_gender_row_is_still_one_person(self):
        con = _views_connection(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970-01-01"},
            *_duplicated_map((GENDER, "male", "8507")),
        )
        assert con.execute("SELECT count(*) FROM omop.person").fetchone() == (1,)
        assert con.execute("SELECT gender_concept_id FROM omop.person").fetchone() == (8507,)

    def test_a_duplicated_encounter_class_row_is_still_one_visit(self):
        con = _views_connection(
            {"resourceType": "Encounter", "id": "e1", "status": "finished",
             "class": _coding(ACTCODE, "AMB"), "subject": {"reference": "Patient/p1"},
             "period": {"start": "2024-01-01", "end": "2024-01-02"}},
            *_duplicated_map((ACTCODE, "AMB", "9202")),
        )
        assert con.execute("SELECT count(*) FROM omop.visit_occurrence").fetchone() == (1,)
        assert con.execute("SELECT visit_concept_id FROM omop.visit_occurrence").fetchone() == (9202,)

    def test_the_two_tables_now_read_the_same_lookup_as_the_rest(self):
        """Every shipped Query reads the map through the `map` CTE; person/visit used to read it raw."""
        import base64

        for table in ("person", "visit_occurrence", "condition_occurrence", "measurement",
                      "observation", "procedure_occurrence", "drug_exposure"):
            path = OMOP_DIR / "sqlqueries" / f"{table.replace('_', '-')}-omop.json"
            library = json.loads(path.read_text())
            entries = [c for c in library["content"]
                       if c.get("contentType", "").startswith("application/sql")]
            sql = base64.b64decode(entries[0]["data"]).decode()
            assert "FROM omop.omop_conceptmap" in sql, table
            assert "GROUP BY source_system, concept_code" in sql, table
            # ... and nothing joins the raw table outside that CTE.
            joins = [
                line for line in sql.splitlines()
                if "JOIN omop.omop_conceptmap" in line
            ]
            assert joins == [], f"{table} joins the raw map: {joins}"


class TestIdlessEventsAreNotCollapsed:
    """REV-003: two events without an `id` must stay two rows."""

    def test_two_idless_conditions_are_two_rows(self):
        con = _views_connection(
            {"resourceType": "Condition",
             "code": {"coding": [_coding(SCT, "38341003")]},
             "subject": {"reference": "Patient/p1"},
             "onsetDateTime": "2024-02-10T08:30:00Z"},
            {"resourceType": "Condition",
             "code": {"coding": [_coding(SCT, "38341003")]},
             "subject": {"reference": "Patient/p1"},
             "onsetDateTime": "2024-05-11T09:15:00Z"},
            *_duplicated_map((SCT, "38341003", "313217"), (CONDCAT, "encounter-diagnosis", "43542353")),
        )
        rows = con.execute(
            "SELECT count(*), count(DISTINCT condition_concept_id) FROM omop.condition_occurrence"
        ).fetchone()
        assert rows == (2, 1), rows

    def test_two_idless_drugs_are_two_rows(self):
        def request(authored: str) -> dict:
            return {
                "resourceType": "MedicationRequest", "status": "active",
                "medicationCodeableConcept": {"coding": [_coding(RXNORM, "1049697")]},
                "subject": {"reference": "Patient/p1"}, "authoredOn": authored,
            }

        con = _views_connection(
            request("2024-03-02T09:00:00Z"), request("2024-04-03T09:00:00Z"),
            *_duplicated_map((RXNORM, "1049697", "1128940")),
        )
        assert con.execute("SELECT count(*) FROM omop.drug_exposure").fetchone() == (2,)

    def test_an_idless_event_still_reduces_its_own_codings(self):
        """The point of the key is separation, not exemption: one id-less event, two codings, one row."""
        con = _views_connection(
            {"resourceType": "Condition",
             "code": {"coding": [_coding(SCT, "38341003"), _coding("http://hl7.org/fhir/sid/icd-10", "I10")]},
             "subject": {"reference": "Patient/p1"},
             "onsetDateTime": "2024-02-10T08:30:00Z"},
            *_duplicated_map((SCT, "38341003", "313217"),
                             ("http://hl7.org/fhir/sid/icd-10", "I10", "31991")),
        )
        assert con.execute(
            "SELECT count(*), min(condition_concept_id) FROM omop.condition_occurrence"
        ).fetchone() == (1, 313217)

    def test_an_idless_row_does_not_collide_with_an_identified_one(self):
        con = _views_connection(
            {"resourceType": "Condition", "id": "c1",
             "code": {"coding": [_coding(SCT, "38341003")]},
             "subject": {"reference": "Patient/p1"}, "onsetDateTime": "2024-02-10T08:30:00Z"},
            {"resourceType": "Condition",
             "code": {"coding": [_coding(SCT, "38341003")]},
             "subject": {"reference": "Patient/p1"}, "onsetDateTime": "2024-02-10T08:30:00Z"},
            *_duplicated_map((SCT, "38341003", "313217")),
        )
        assert con.execute("SELECT count(*) FROM omop.condition_occurrence").fetchone() == (2,)
