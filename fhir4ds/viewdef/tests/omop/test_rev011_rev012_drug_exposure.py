"""Second v0.0.29 review — the drug_exposure Query's reference grammar and surrogate key.

``REV-011`` The medication join took the LAST PATH SEGMENT of ``medicationReference`` with no
target-type check while the ten Views enforce FHIR R4's anchored reference grammar
(``^(https?://.*)?Medication/{id}(/_history/{vid})?$`` plus ``urn:uuid:{id}``). A
``Group/m1`` / ``Device/m1``-shaped reference therefore resolved to ``Medication/m1`` and
keyed a medication it never named.

``REV-012`` ``drug_exposure_id`` hashed the bare resource ``id`` although the table unions
FIVE resource types, so two events of different types that share an id produced two rows
with the SAME primary key (CDM v5.5: ``drug_exposure_id`` is the primary key). The hash now
includes the resource type the row came from, and a NULL id still yields NULL.
"""

from __future__ import annotations

import json

import fhir4ds
from fhir4ds.viewdef.omop_runner import create_omop_views

RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
_KEY_MASK = 9223372036854775807


def _connection(*resources: dict):
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    create_omop_views(con, source_table="resources")
    return con


def _concept_map() -> dict:
    return {
        "resourceType": "ConceptMap",
        "id": "drug-map",
        "status": "active",
        "group": [
            {
                "source": RXNORM,
                "element": [
                    {
                        "code": "111",
                        "target": [{"code": "5000", "equivalence": "equivalent"}],
                    }
                ],
            }
        ],
    }


def _medication() -> dict:
    return {
        "resourceType": "Medication",
        "id": "med1",
        "status": "active",
        "code": {"coding": [{"system": RXNORM, "code": "111"}]},
    }


def _request(reference: str, identifier: str = "mr1") -> dict:
    return {
        "resourceType": "MedicationRequest",
        "id": identifier,
        "status": "active",
        "subject": {"reference": "Patient/p1"},
        "authoredOn": "2024-03-03",
        "medicationReference": {"reference": reference},
    }


class TestTheMedicationReferenceIsTargetTyped:
    """REV-011 — only a Medication-typed reference may key a medication."""

    def test_a_group_typed_reference_does_not_key_a_medication(self):
        con = _connection(_concept_map(), _medication(), _request("Group/med1"))
        concept_id = con.execute("SELECT drug_concept_id FROM omop.drug_exposure").fetchone()[0]
        assert concept_id == 0, (
            "Group/med1 is not a reference to Medication/med1; the reference must resolve to "
            "nothing (concept 0) exactly as the anchored View grammar does"
        )

    def test_a_device_typed_reference_does_not_key_a_medication(self):
        con = _connection(_concept_map(), _medication(), _request("Device/med1"))
        assert con.execute(
            "SELECT drug_concept_id FROM omop.drug_exposure"
        ).fetchone()[0] == 0

    def test_a_bare_id_reference_does_not_key_a_medication(self):
        """A relative reference needs its type segment; ``med1`` alone is not a reference."""
        con = _connection(_concept_map(), _medication(), _request("med1"))
        assert con.execute(
            "SELECT drug_concept_id FROM omop.drug_exposure"
        ).fetchone()[0] == 0

    def test_an_empty_id_segment_does_not_key_a_medication(self):
        con = _connection(_concept_map(), _medication(), _request("Medication/"))
        assert con.execute(
            "SELECT drug_concept_id FROM omop.drug_exposure"
        ).fetchone()[0] == 0

    def test_the_anchored_forms_still_resolve(self):
        """Every spelling the Views accept resolves — relative, absolute, versioned, urn:uuid."""
        for reference in (
            "Medication/med1",
            "https://example.org/fhir/Medication/med1",
            "https://example.org/fhir/Medication/med1/_history/7",
            "urn:uuid:med1",
        ):
            con = _connection(_concept_map(), _medication(), _request(reference))
            assert con.execute(
                "SELECT drug_concept_id FROM omop.drug_exposure"
            ).fetchone()[0] == 5000, reference


class TestTheSurrogateKeyCarriesTheResourceType:
    """REV-012 — one primary key per event across five unioned resource types."""

    def _two_types_same_id(self):
        return _connection(
            {
                "resourceType": "MedicationRequest",
                "id": "same-id",
                "status": "active",
                "subject": {"reference": "Patient/p1"},
                "authoredOn": "2024-03-03",
                "medicationCodeableConcept": {"coding": [{"system": RXNORM, "code": "111"}]},
            },
            {
                "resourceType": "MedicationDispense",
                "id": "same-id",
                "status": "completed",
                "subject": {"reference": "Patient/p1"},
                "whenHandedOver": "2024-03-04",
                "medicationCodeableConcept": {"coding": [{"system": RXNORM, "code": "111"}]},
            },
        )

    def test_two_resource_types_sharing_an_id_get_distinct_primary_keys(self):
        con = self._two_types_same_id()
        rows = con.execute(
            "SELECT src, drug_exposure_id FROM omop.drug_exposure ORDER BY src"
        ).fetchall()
        assert [row[0] for row in rows] == ["MedicationDispense", "MedicationRequest"]
        keys = [row[1] for row in rows]
        assert len(set(keys)) == 2, f"two events share the primary key: {keys}"
        assert all(0 < key < 2**63 for key in keys)

    def test_the_primary_key_is_the_hash_of_type_and_id(self):
        con = self._two_types_same_id()
        expected = con.execute(
            "SELECT CAST(hash('MedicationRequest/same-id') & ? AS BIGINT)", [_KEY_MASK]
        ).fetchone()[0]
        assert con.execute(
            "SELECT drug_exposure_id FROM omop.drug_exposure WHERE src = 'MedicationRequest'"
        ).fetchone()[0] == expected

    def test_the_key_is_stable_across_a_recompute(self):
        con = self._two_types_same_id()
        first = con.execute(
            "SELECT drug_exposure_id FROM omop.drug_exposure WHERE src = 'MedicationDispense'"
        ).fetchone()[0]
        create_omop_views(con, source_table="resources")
        second = con.execute(
            "SELECT drug_exposure_id FROM omop.drug_exposure WHERE src = 'MedicationDispense'"
        ).fetchone()[0]
        assert first == second

    def test_an_id_less_event_keeps_a_null_primary_key(self):
        """``hash(NULL)`` is not NULL; the guard is the same class as ``person_id``."""
        con = _connection(
            {
                "resourceType": "MedicationRequest",
                "status": "active",
                "subject": {"reference": "Patient/p1"},
                "authoredOn": "2024-03-05",
                "medicationCodeableConcept": {"coding": [{"system": RXNORM, "code": "111"}]},
            }
        )
        assert con.execute("SELECT drug_exposure_id FROM omop.drug_exposure").fetchone()[0] is None
