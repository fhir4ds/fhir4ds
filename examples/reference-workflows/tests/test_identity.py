"""Crosswalk and gold labels are built from source identifiers and the seed list."""

import pytest
from rt_b import identity


def patient(pid, birth, family, given):
    return {"resourceType": "Patient", "id": pid, "identifier": [{"value": pid}], "birthDate": birth, "gender": "female",
            "name": [{"family": family, "given": [given]}]}


CLINICAL = [patient("p1", "1980-01-01", "Smith", "Anthony"), patient("p2", "1990-02-02", "Doe", "Jane"), patient("p3", "2000-03-03", "Roe", "Arthur")]


def claims_patient(beneficiary, pid="pat-x"):
    return {"resourceType": "Patient", "id": pid, "identifier": [{"value": beneficiary}], "birthDate": "1980-01-01", "gender": "female"}


def test_crosswalk_links_on_the_identifier_and_lists_what_it_cannot():
    x = identity.build_crosswalk(CLINICAL, [claims_patient("p1", "pat-a"), claims_patient("nope", "pat-b")])
    assert x["linked"] == [{"claims_patient_id": "pat-a", "beneficiary_id": "p1", "clinical_patient_id": "p1"}]
    assert x["claims_patients_unmatched"] == [{"claims_patient_id": "pat-b", "beneficiary_id": "nope", "clinical_patient_id": ""}]
    assert x["clinical_patients_without_claims"] == ["p2", "p3"]


def test_seeded_ids_are_valid_fhir_ids_and_seeds_never_share_an_identifier():
    seeded, seeds = identity.seed_duplicates(CLINICAL)
    assert [s["kind"] for s in seeds] == ["exact_copy", "name_transposition", "dob_off_by_one"]
    assert all(set(s["id"]) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-.") for s in seeded)
    assert all("identifier" not in s for s in seeded)
    by_id = {s["id"]: s for s in seeded}
    assert by_id[seeds[1]["duplicate"]]["name"][0] == {"family": "Jane", "given": ["Doe"]}
    assert by_id[seeds[2]["duplicate"]]["birthDate"] == "2000-03-04"


def test_gold_pairs_label_exactly_the_seeded_pairs_as_duplicates():
    seeded, seeds = identity.seed_duplicates(CLINICAL)
    pairs = identity.gold_pairs(CLINICAL, seeds)
    duplicates = {tuple(sorted((p["a"], p["b"]))) for p in pairs if p["label"] == "duplicate"}
    assert duplicates == {tuple(sorted((s["original"], s["duplicate"]))) for s in seeds}
    assert len(pairs) == 15 and sum(p["label"] == "non_duplicate" for p in pairs) == 12


def test_dedup_clusters_are_transitive_and_negatives_never_touch_a_seed():
    records = [
        {"resourceType": "Condition", "id": "c1", "subject": {"reference": "Patient/p1"}, "code": {"text": "a"}, "onsetDateTime": "2020-01-01"},
        {"resourceType": "Condition", "id": "c2", "subject": {"reference": "Patient/p1"}, "code": {"text": "b"}, "onsetDateTime": "2020-01-01"},
    ]
    seeded, seeds = identity.seed_record_duplicates(records)
    assert len(seeded) == 6
    corpus = identity.dedup_corpus(records, seeded, seeds)
    assert sorted(corpus["clusters"][0]["members"]) == sorted(["c1"] + [s["duplicate"] for s in seeds if s["original"] == "c1"])
    negatives = {tuple(sorted((n["a"], n["b"]))) for n in corpus["negatives"]}
    seeded_ids = {s["duplicate"] for s in seeds}
    assert negatives == {("c1", "c2")}
    assert not any(a in seeded_ids or b in seeded_ids for a, b in negatives)


def test_record_kinds_without_a_field_are_skipped_not_counted():
    records = [{"resourceType": "Observation", "id": "o1", "subject": {"reference": "Patient/p1"}, "code": {"coding": [{"code": "x"}]}}]
    _, seeds = identity.seed_record_duplicates(records)
    assert [s["kind"] for s in seeds] == ["exact_copy"]


@pytest.mark.parametrize("kind", ["bogus"])
def test_unknown_kind_is_an_error(kind):
    with pytest.raises(ValueError, match="unknown duplicate kind"):
        identity.seed_duplicates(CLINICAL, (kind,))
    with pytest.raises(ValueError, match="unknown record duplicate kind"):
        identity.seed_record_duplicates([{"resourceType": "Condition", "id": "c", "onsetDateTime": "2020-01-01"}], (kind,))
