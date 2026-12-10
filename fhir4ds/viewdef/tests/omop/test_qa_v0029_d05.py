"""v0.0.29 QA wave 2, Domain 5 — the shipped OMOP library's data contract.

Seven findings from the v0.0.29 QA sweep, each pinned here against the composed
``omop.*`` schema that ``create_omop_views()`` builds (native-loaded DuckDB, real
resources table — the same surface the demo runner uses):

``QA-D05-001`` the MedicationRequest drug arm's ``end_datetime`` read
``authoredOn`` while ``end_date`` read ``dosageInstruction.timing.boundsPeriod.end``,
so an exposure with a bounds end was six months long in the date pair and zero
length in the datetime pair.

``QA-D05-002`` ``person_id`` hashed ``person_source_value`` with no NULL guard.
DuckDB's ``hash(NULL)`` is not NULL, so every id-less Patient shared one
fabricated primary key.

``QA-D05-003`` every ``reference -> id`` derivation was
``split('/').last()``: a versioned reference keyed the *version*, a trailing
slash keyed ``''``, and ``Group/`` references fabricated patients. FHIR R4
publishes the reference grammar, and the ingestion adapters already enforce it;
the views did not.

``QA-D05-004`` ``omop.person`` omitted ``race_concept_id`` / ``ethnicity_concept_id``
(both ``NOT NULL`` in CDM v5.5) and typed the birth date parts VARCHAR where the
DDL says ``integer``.

``QA-D05-005`` the event date columns read only the dateTime arm of a FHIR
choice, so ``onsetPeriod`` / ``performedPeriod`` / ``effectivePeriod`` /
``timingPeriod`` produced NULL in ``NOT NULL`` CDM date columns.

``QA-D05-006`` the ``map`` CTE's ``MIN(concept_id)`` preferred an explicit ``0``
(OMOP's "no matching concept"), which the reduction's first rule reads as
unresolved, so a real mapping for the same code was discarded.

``QA-D05-007`` ``death.cause_source_value`` carried the death timestamp.

``QA-D05-008`` is a gate finding and lives in ``test_manifest_contract.py``.
"""

import json
from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.viewdef.omop_runner import create_omop_views

SCT = "http://snomed.info/sct"
ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"


def _views_connection(*resources: dict):
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    for resource in resources:
        con.execute("INSERT INTO resources VALUES (?)", [json.dumps(resource)])
    create_omop_views(con, source_table="resources")
    return con


def _condition(identifier: str, reference: str, **extra) -> dict:
    return {
        "resourceType": "Condition", "id": identifier,
        "subject": {"reference": reference},
        "code": {"coding": [{"system": SCT, "code": "38341003"}]},
        **extra,
    }


class TestTheDrugArmEndPairIsConsistent:
    """QA-D05-001: the datetime arm must mirror the date arm of the same fact."""

    def test_bounds_period_end_sets_both_end_columns(self):
        con = _views_connection({
            "resourceType": "MedicationRequest", "id": "mr1", "status": "active",
            "subject": {"reference": "Patient/p1"},
            "authoredOn": "2024-01-01",
            "medicationCodeableConcept": {"coding": [{"system": RXNORM, "code": "197361"}]},
            "dosageInstruction": [{"timing": {"boundsPeriod": {"end": "2024-06-30"}}}],
        })
        start_date, end_date, end_datetime = con.execute(
            "SELECT drug_exposure_start_date, drug_exposure_end_date, "
            "drug_exposure_end_datetime FROM omop.drug_exposure"
        ).fetchone()
        assert start_date == "2024-01-01"
        assert end_date == "2024-06-30", "the date arm already read boundsPeriod.end"
        assert end_datetime == "2024-06-30", (
            "drug_exposure_end_datetime must be the precise form of the SAME fact as "
            "drug_exposure_end_date (CDM v5.5)"
        )

    def test_authored_only_exposure_keeps_authored_end(self):
        """The fallback arm still ends the exposure at authoredOn."""
        con = _views_connection({
            "resourceType": "MedicationRequest", "id": "mr2", "status": "active",
            "subject": {"reference": "Patient/p1"},
            "authoredOn": "2024-02-02",
            "medicationCodeableConcept": {"coding": [{"system": RXNORM, "code": "197361"}]},
        })
        end_date, end_datetime = con.execute(
            "SELECT drug_exposure_end_date, drug_exposure_end_datetime FROM omop.drug_exposure"
        ).fetchone()
        assert (end_date, end_datetime) == ("2024-02-02", "2024-02-02")

    def test_a_versioned_medication_reference_resolves_to_the_medication(self):
        """A reference to ``Medication/m1/_history/7`` names ``m1``, not version 7."""
        con = _views_connection(
            {
                "resourceType": "ConceptMap", "id": "drug-map", "status": "active",
                "group": [{"source": RXNORM, "element": [{
                    "code": "111", "target": [{"code": "5000", "equivalence": "equivalent"}],
                }]}],
            },
            {
                "resourceType": "Medication", "id": "med1", "status": "active",
                "code": {"coding": [{"system": RXNORM, "code": "111"}]},
            },
            {
                "resourceType": "MedicationRequest", "id": "mr3", "status": "active",
                "subject": {"reference": "Patient/p1"},
                "authoredOn": "2024-03-03",
                "medicationReference": {
                    "reference": "https://example.org/fhir/Medication/med1/_history/7",
                },
            },
        )
        assert con.execute(
            "SELECT drug_concept_id FROM omop.drug_exposure"
        ).fetchone()[0] == 5000


class TestPersonIdIsNullGuarded:
    """QA-D05-002: ``hash(NULL)`` is not NULL, so the guard is not optional."""

    def test_two_id_less_patients_do_not_share_a_fabricated_key(self):
        con = _views_connection(
            {"resourceType": "Patient", "gender": "male", "birthDate": "1970-01-01"},
            {"resourceType": "Patient", "gender": "female", "birthDate": "1980-02-02"},
        )
        rows, distinct, keyed = con.execute(
            "SELECT count(*), count(DISTINCT person_id), count(person_id) FROM omop.person"
        ).fetchone()
        assert rows == 2, "both Patients are still rows"
        assert distinct == 0 and keyed == 0, (
            f"{distinct} distinct / {keyed} non-null person_id(s): an id-less Patient has "
            "no identity to key, and a shared fabricated key is a duplicate primary key"
        )

    def test_a_keyed_patient_is_unaffected(self):
        con = _views_connection(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970-01-01"},
            {"resourceType": "Patient", "gender": "female", "birthDate": "1980-02-02"},
        )
        keyed = dict(con.execute(
            "SELECT person_source_value, person_id FROM omop.person"
        ).fetchall())
        assert keyed[None] is None
        assert keyed["p1"] == con.execute(
            "SELECT CAST(hash('p1') & 9223372036854775807 AS BIGINT)"
        ).fetchone()[0]


class TestReferenceNormalization:
    """QA-D05-003: only well-formed, Patient-typed references key a person."""

    #: (reference, expected person id). The FHIR R4 reference grammar allows no
    #: empty segment and no trailing slash, so the malformed forms attribute
    #: nothing — exactly what ``sources/filesystem.py`` already enforces.
    PATIENT_FORMS = [
        ("Patient/p1", "p1"),
        ("Patient/p1/_history/9", "p1"),
        ("https://example.org/fhir/Patient/p1", "p1"),
        ("https://example.org/fhir/Patient/p1/_history/4", "p1"),
        ("urn:uuid:p1", "p1"),
        ("Patient/p1/", None),
        ("/Patient/p1", None),
        ("Patient//p1", None),
        ("urn:uuid:", None),
        ("Group/g7", None),
        ("p1", None),
        (" Patient/p1", None),
        ("#contained-1", None),
    ]

    def test_the_view_attributes_exactly_the_well_formed_patient_references(self):
        resources = [
            _condition(f"c{index:02d}", reference)
            for index, (reference, _) in enumerate(self.PATIENT_FORMS)
        ]
        con = _views_connection(*resources)
        got = dict(con.execute(
            "SELECT condition_occurrence_id, person_id FROM omop.condition_occurrence_source"
        ).fetchall())
        expected = {
            f"c{index:02d}": want
            for index, (_, want) in enumerate(self.PATIENT_FORMS)
        }
        assert got == expected

    def test_versioned_and_relative_forms_join_the_person_row(self):
        """End to end: a versioned absolute reference must key the SAME person."""
        con = _views_connection(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970-01-01"},
            _condition("c-plain", "Patient/p1", onsetDateTime="2024-01-01"),
            _condition("c-versioned", "https://example.org/fhir/Patient/p1/_history/2",
                       onsetDateTime="2024-01-02"),
            _condition("c-group", "Group/g7", onsetDateTime="2024-01-03"),
        )
        assert con.execute("SELECT count(*) FROM omop.person").fetchone()[0] == 1
        orphans = con.execute(
            "SELECT count(*) FROM omop.condition_occurrence c "
            "LEFT JOIN omop.person p ON p.person_id = c.person_id "
            "WHERE c.person_id IS NOT NULL AND p.person_id IS NULL"
        ).fetchone()[0]
        assert orphans == 0, "an event keyed to a person_id with no person row"
        joined = con.execute(
            "SELECT count(*) FROM omop.condition_occurrence c "
            "JOIN omop.person p ON p.person_id = c.person_id"
        ).fetchone()[0]
        assert joined == 2, "the relative and the versioned reference key the same person"
        group_person = con.execute(
            "SELECT person_id FROM omop.condition_occurrence WHERE condition_source_value IS NOT NULL "
            "AND condition_start_date = '2024-01-03'"
        ).fetchone()[0]
        assert group_person is None, "a Group subject is not a patient"

    def test_encounter_derived_visit_id_uses_the_same_normalisation(self):
        con = _views_connection({
            "resourceType": "Encounter", "id": "e1",
            "subject": {"reference": "https://example.org/fhir/Patient/p1/_history/3"},
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "AMB"},
            "period": {"start": "2024-01-01", "end": "2024-01-02"},
        })
        person_id, visit_id = con.execute(
            "SELECT person_id, visit_occurrence_id FROM omop.visit_occurrence_source"
        ).fetchone()
        assert person_id == "p1"
        assert visit_id == "e1"


class TestPersonIsCdmShaped:
    """QA-D05-004: the NOT NULL person columns exist and the birth parts are integers."""

    def test_race_and_ethnicity_are_unmapped_not_missing(self):
        con = _views_connection(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970-03-04"},
        )
        description = {row[0]: row[1] for row in con.execute("DESCRIBE omop.person").fetchall()}
        assert description["race_concept_id"] == "INTEGER"
        assert description["ethnicity_concept_id"] == "INTEGER"
        race, ethnicity = con.execute(
            "SELECT race_concept_id, ethnicity_concept_id FROM omop.person"
        ).fetchone()
        assert (race, ethnicity) == (0, 0), (
            "CDM 5.5 has no unmapped-value sentinel of its own; 0 is 'No matching concept'"
        )

    def test_the_birth_date_parts_are_integers(self):
        con = _views_connection(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970-03-04"},
        )
        description = {row[0]: row[1] for row in con.execute("DESCRIBE omop.person").fetchall()}
        for column in ("year_of_birth", "month_of_birth", "day_of_birth"):
            assert description[column] == "INTEGER", column
        assert con.execute(
            "SELECT year_of_birth, month_of_birth, day_of_birth FROM omop.person"
        ).fetchone() == (1970, 3, 4)

    def test_a_partial_birth_date_keeps_its_known_parts_and_nulls_the_rest(self):
        con = _views_connection(
            {"resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970"},
        )
        assert con.execute(
            "SELECT year_of_birth, month_of_birth, day_of_birth FROM omop.person"
        ).fetchone() == (1970, None, None)


class TestChoiceArmsReachTheDateColumns:
    """QA-D05-005: a Period arm must land in the NOT NULL CDM date column."""

    def test_condition_period_onset_and_abatement(self):
        con = _views_connection(_condition(
            "c1", "Patient/p1",
            onsetPeriod={"start": "2023-05-01", "end": "2023-05-02"},
            abatementPeriod={"start": "2023-06-01", "end": "2023-06-02"},
        ))
        assert con.execute(
            "SELECT condition_start_date, condition_end_date FROM omop.condition_occurrence"
        ).fetchone() == ("2023-05-01", "2023-06-02")

    def test_procedure_performed_period(self):
        con = _views_connection({
            "resourceType": "Procedure", "id": "pr1", "status": "completed",
            "subject": {"reference": "Patient/p1"},
            "code": {"coding": [{"system": SCT, "code": "80146002"}]},
            "performedPeriod": {"start": "2024-02-01", "end": "2024-02-02"},
        })
        assert con.execute(
            "SELECT procedure_date FROM omop.procedure_occurrence"
        ).fetchone()[0] == "2024-02-01"

    def test_observation_effective_period_reaches_both_value_splits(self):
        con = _views_connection(
            {
                "resourceType": "Observation", "id": "o-quantity", "status": "final",
                "subject": {"reference": "Patient/p1"},
                "code": {"coding": [{"system": "http://loinc.org", "code": "29463-7"}]},
                "effectivePeriod": {"start": "2024-03-01", "end": "2024-03-02"},
                "valueQuantity": {"value": 70, "unit": "kg"},
            },
            {
                "resourceType": "Observation", "id": "o-string", "status": "final",
                "subject": {"reference": "Patient/p1"},
                "code": {"coding": [{"system": "http://loinc.org", "code": "72166-2"}]},
                "effectivePeriod": {"start": "2024-04-01", "end": "2024-04-02"},
                "valueString": "Former smoker",
            },
        )
        assert con.execute(
            "SELECT measurement_date FROM omop.measurement WHERE measurement_id IS NOT NULL"
        ).fetchone()[0] == "2024-03-01"
        assert con.execute(
            "SELECT observation_date FROM omop.observation"
        ).fetchone()[0] == "2024-04-01"

    def test_device_timing_period(self):
        con = _views_connection({
            "resourceType": "DeviceUsage", "id": "d1", "status": "active",
            "patient": {"reference": "Patient/p1"},
            "device": {"reference": "Device/dev1"},
            "timingPeriod": {"start": "2024-05-01", "end": "2024-05-02"},
        })
        assert con.execute(
            "SELECT device_exposure_start_date, device_exposure_end_date FROM omop.device_exposure"
        ).fetchone() == ("2024-05-01", "2024-05-02")


class TestTheMapPrefersARealMapping:
    """QA-D05-006: ``MIN`` over (0, 4242) picked the "no matching concept" row."""

    @staticmethod
    def _map() -> dict:
        # A converter that emits an explicit `0` ("no matching concept") for a code
        # ALONGSIDE its real target: two map rows for one (system, code). The
        # conceptmap View keeps one target per element, so the pair arrives as two
        # elements — exactly the "two rows for one code" the `map` CTE dedups.
        return {
            "resourceType": "ConceptMap", "id": "qa-map", "status": "active",
            "group": [
                {"source": SCT, "element": [
                    {"code": "38341003",
                     "target": [{"code": "0", "equivalence": "equivalent"}]},
                    {"code": "38341003",
                     "target": [{"code": "4242", "equivalence": "equivalent"}]},
                ]},
                {"source": ICD10CM, "element": [{
                    "code": "I10",
                    "target": [{"code": "9999", "equivalence": "equivalent"}],
                }]},
            ],
        }

    def test_a_resolved_mapping_beats_a_higher_priority_unresolved_one(self):
        # SNOMED has priority 1 and ICD10CM priority 2, so with the SNOMED mapping
        # resolved (4242) the SNOMED coding wins; while MIN() answers 0 the SNOMED
        # coding reads as UNRESOLVED and the ICD10 coding wins instead.
        con = _views_connection(
            self._map(),
            {
                "resourceType": "Condition", "id": "c1", "status": "active",
                "subject": {"reference": "Patient/p1"},
                "code": {"coding": [{"system": SCT, "code": "38341003"},
                                    {"system": ICD10CM, "code": "I10"}]},
                "onsetDateTime": "2024-01-01",
            },
        )
        assert con.execute(
            "SELECT condition_concept_id FROM omop.condition_occurrence"
        ).fetchone()[0] == 4242


class TestDeathCauseIsNotTheDeathDate:
    """QA-D05-007: no FHIR Patient carries a death *cause*, so the column is NULL."""

    def test_cause_source_value_is_not_the_timestamp(self):
        con = _views_connection({
            "resourceType": "Patient", "id": "p1", "gender": "male", "birthDate": "1970-01-01",
            "deceasedDateTime": "2024-04-05T10:00:00Z",
        })
        death_date, death_datetime, cause = con.execute(
            "SELECT death_date, death_datetime, cause_source_value FROM omop.death"
        ).fetchone()
        assert (death_date, death_datetime) == ("2024-04-05", "2024-04-05T10:00:00Z")
        assert cause is None, f"cause_source_value carried {cause!r} instead of a cause code"
