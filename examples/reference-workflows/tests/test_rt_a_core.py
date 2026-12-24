"""RT-A pure modules on the committed tutorial fixture: scope, closure, digests, gold.

No CLI, no generator, no optional dependency: the functions under test take rows and
resources and return tables.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from rt_a import crosswalk, digest, gold
from rt_b import reconcile, synthea

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
GOLD = ROOT / "expected" / "gold" / "tutorial.json"

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def tier():
    rows = crosswalk.read_csv_dir(FIXTURE / "csv")
    resources = synthea.read_fhir_directory(FIXTURE / "fhir")
    scope = crosswalk.patient_scope(list(crosswalk.csv_patients(rows)), count=3)
    return rows, resources, scope


def test_scope_is_the_sorted_patient_ids_and_rejects_an_unknown_patient(tier):
    _, _, scope = tier
    assert scope == sorted(scope) and len(scope) == 3
    assert crosswalk.patient_scope(["b", "a"], count=1) == ["a"]
    with pytest.raises(ValueError, match="not in the source"):
        crosswalk.patient_scope(["a"], patient_ids=["z"])
    with pytest.raises(ValueError, match="exactly one"):
        crosswalk.patient_scope(["a"], count=1, patient_ids=["a"])


def test_the_slice_is_patient_complete_and_lists_its_shared_closure(tier):
    _, resources, scope = tier
    parts = crosswalk.partition(resources, scope)
    assert parts["orphans"] == {}
    assert len(parts["owned"]) + len(parts["shared"]) == len(resources)
    closure = crosswalk.shared_entity_closure(resources)
    assert set(closure["by_type"]) == {"Location", "Organization", "Practitioner", "PractitionerRole"}
    # The information files list 129 of each; only the referenced ones are the closure.
    assert all(cell["referenced"] < cell["present"] for cell in closure["by_type"].values())
    assert len(closure["referenced_ids"]) == sum(c["referenced"] for c in closure["by_type"].values())


def test_the_crosswalk_is_an_identifier_equality_across_three_sources(tier):
    rows, resources, scope = tier
    clinical = [r for r in resources if r["resourceType"] == "Patient"]
    claims = [{"resourceType": "Patient", "id": f"claims-{p['id']}", "identifier": [{"value": p["id"]}]} for p in clinical]
    xw = crosswalk.build_crosswalk(scope, clinical, claims)
    assert [r["csv_patient_id"] for r in xw["linked"]] == scope
    assert xw["csv_patients_without_clinical"] == xw["clinical_patients_without_csv"] == []
    assert xw["claims_patients_unmatched"] == [] and all(r["in_csv_patients"] for r in xw["linked"])
    assert crosswalk.demographic_agreement(rows, clinical)["disagreements"] == []
    broken = json.loads(json.dumps(claims[0]))
    broken["identifier"][0]["value"] = "nobody"
    assert crosswalk.build_crosswalk(scope, clinical, [broken])["claims_patients_unmatched"]


def test_digests_separate_bytes_from_content(tmp_path):
    source = FIXTURE / "csv"
    first = digest.csv_content_digest(source)
    assert first == digest.csv_content_digest(source)
    (tmp_path / "patients.csv").write_text("")
    reordered = tmp_path / "re"
    reordered.mkdir()
    for name in synthea.SYNTHEA_CSV_FILES:
        lines = (source / f"{name}.csv").read_text().splitlines()
        (reordered / f"{name}.csv").write_text("\r\n".join([lines[0], *reversed(lines[1:])]) + "\r\n")
    again = digest.csv_content_digest(reordered)
    assert again["sha256"] == first["sha256"] and again["rows"] == first["rows"]
    assert digest.tree_digest(source)["sha256"] != digest.tree_digest(reordered)["sha256"]
    fhir = digest.fhir_digests(FIXTURE / "fhir")
    assert fhir["resources"] == 777
    # The generator's FHIR carries no provenance extension, so content and full digest agree.
    assert fhir["normalized"] == fhir["content"] == reconcile.normalized_digest(synthea.read_fhir_directory(FIXTURE / "fhir"))


def test_three_valued_logic_never_turns_unknown_into_false():
    assert gold.and3(False, None) is False and gold.and3(True, None) is None
    assert gold.or3(True, None) is True and gold.or3(False, None) is None


def test_age_is_completed_calendar_years():
    at = dt.date(2026, 12, 31)
    assert gold.age_in_years(dt.date(1996, 1, 3), at) == 30
    assert gold.age_in_years(dt.date(2000, 2, 29), dt.date(2021, 2, 27)) == 20
    assert gold.age_in_years(dt.date(2000, 2, 29), dt.date(2021, 2, 28)) == 21


def test_a_missing_value_set_makes_a_count_null_with_its_reason_not_zero(tier):
    rows, resources, scope = tier
    out = gold.populations(resources, scope, gold.load_valuesets(None))
    unknown = {u["population"] for u in out["CMS125"]["unknown"]}
    # the Numerator definition (a Mammography observation) reads a value set: unknown without it; it no longer
    # hides behind the initial population, which is a separate layer (attribution)
    assert unknown == {"denominator_exclusions", "numerator"}
    assert out["CMS125"]["counts"]["initial_population"] == 0  # decided: every patient is male
    assert out["CMS125"]["attributed_counts"]["numerator"] == 0  # decided: nobody is in the denominator
    assert out["CMS50"]["counts"]["initial_population"] == 0  # decided: no ServiceRequest at all
    assert out["CMS50"]["counts"]["denominator_exclusions"] is None
    legs = [(r["has_encounter_in_period"], r["has_intervention_in_period"], r["first_referral_in_first_10_months"]) for r in out["CMS50"]["per_patient"]]
    # no ServiceRequest in a Synthea v4 export: the referral leg is decided for everyone
    assert [leg[2] for leg in legs] == [False, False, False]
    assert any(leg[0] is None or leg[1] is None for leg in legs)


def test_a_count_that_depends_on_an_unknown_is_null(tier):
    _, _, scope = tier
    patient = {"resourceType": "Patient", "id": scope[0], "gender": "female", "birthDate": "1960-05-01", "extension": [{"url": gold.US_CORE_SEX, "valueCode": gold.FEMALE}]}
    encounter = {"resourceType": "Encounter", "id": "e", "status": "finished", "subject": {"reference": f"Patient/{scope[0]}"}, "period": {"start": "2026-03-01T10:00:00Z", "end": "2026-03-01T11:00:00Z"}, "type": [{"coding": [{"system": "http://snomed.info/sct", "code": "185349003"}]}]}
    out = gold.populations([patient, encounter], scope[:1], gold.load_valuesets(None))
    row = out["CMS125"]["per_patient"][0]
    assert (row["age_at_period_end"], row["qicore_sex_is_female"], row["qualifying_encounter"]) == (66, True, None)
    # without the us-core-sex extension the QI-Core Patient.sex leg is false whatever gender says
    plain = gold.populations([{**patient, "extension": []}, encounter], scope[:1], gold.load_valuesets(None))
    assert plain["CMS125"]["counts"]["initial_population"] == 0 and plain["CMS125"]["per_patient"][0]["gender_female"] is True
    assert out["CMS125"]["counts"]["initial_population"] is None


def test_differences_name_the_paths_that_disagree():
    assert gold.differences({"a": {"b": 1}}, {"a": {"b": 2}}) == ["a.b"]
    assert gold.differences({"a": 1}, {"a": 1}) == []
    assert reconcile.content_digest([])  # the RT-B digest is the one RT-A reuses
