"""Independent truth and minimal public-API workload correction smoke."""

from rt_c.workload import compare_flags, smoke


def test_rt_c_gold_comparison_preserves_unknown_and_missing_rows():
    gold = {
        "a": {"numerator": True, "denominator": None},
        "b": {"numerator": False},
    }
    result = compare_flags(gold, {"a": {"numerator": False}, "c": {"numerator": False}})
    assert result["reviewed_cells"] == 2
    assert result["unknown_cells"] == 1
    assert result["matching_cells"] == 0
    assert result["patients_missing"] == ["b"]
    assert result["patients_without_gold"] == ["c"]
    assert result["mismatches"] == [
        {"patient_id": "a", "population": "numerator", "expected": True, "actual": False},
        {"patient_id": "b", "population": "numerator", "expected": False, "actual": None},
    ]


def test_rt_c_smoke_status_correction_uses_public_replay_and_preserves_source(tmp_path):
    outcome = smoke(tmp_path)
    assert outcome["patient_id"] == "case-positive"
    assert outcome["before_matches"]
    assert not outcome["after_matches"]
    assert outcome["expected_after"]["numerator"] is True
    assert outcome["original_unchanged"]
    assert outcome["impact"]["state"] == "undetermined"
    assert outcome["impact"]["after"] is None
    assert "field 'status' is not present" in outcome["impact"]["error"]
    # The missing status cannot satisfy the requirement. The approved R10 rule
    # records absence here while the actual gold correction changes numerator.
    assert any(row["relevance"] == "no_matching_record" for row in outcome["candidate_relevance"])


def test_rt_c_smoke_existing_invalid_status_is_replay_confirmed(tmp_path):
    outcome = smoke(tmp_path, missing_status=False)
    assert outcome["before_matches"]
    assert outcome["after_matches"]
    assert outcome["original_unchanged"]
    assert outcome["impact"]["state"] == "replay_confirmed"


def test_rt_c_gold_preserves_explicit_measurement_period():
    from rt_c.workload import gold_parameters

    period = {"start": "2026-01-01T00:00:00.0", "end": "2026-12-31T00:00:00.0"}
    assert gold_parameters(
        {"populations": {"measurement_period": period | {"rule": "fixture"}}}
    ) == {"Measurement Period": period}


def test_rt_c_smoke_missing_status_is_proposed_and_replay_confirmed(tmp_path):
    """FHIR4-191 acceptance (a), RT-C smoke: the absence is observed, the value
    is a candidate derived from the requirement, the replay adds it and the
    numerator goes false -> true. Expected flags come from the authored smoke
    (``SMOKE_CQL``: the numerator is ``exists ([Observation] O where O.status =
    'final')``; the record has no status)."""
    outcome = smoke(tmp_path)
    missing = outcome["missing_status"]
    assert missing["patient_id"] == "case-positive"
    assert missing["resource"] == "Observation/obs-missing-status"
    assert missing["original_unchanged"] and missing["numerator_false_to_true"]
    observed = [o for o in missing["observed"] if o["element_path"] == "status"]
    assert observed and all(
        o["resource_type"] == "Observation" and o["patient_id"] == "case-positive"
        and o["absent_as"] == "missing_key" and o["category"] == "observed" for o in observed)
    (candidate,) = missing["candidates"]
    assert candidate["category"] == "candidate" and candidate["basis"] == "added_value"
    assert candidate["status"] == "proposed" and candidate["value"] == "final"
    assert candidate["provenance"]["source"] == "literal"
    assert candidate["sufficiency"] == "alone" and candidate["predicted"] == ["numerator"]
    assert candidate["ops"] == [{"op": "add_field", "resource": "Observation/obs-missing-status",
                                 "path": "status", "value": "final"}]
    impact = missing["impacts"][candidate["id"]]
    assert impact["state"] == "replay_confirmed" and impact["confirmation"] == "confirmed"
    assert impact["edit_basis"] == "added_value"
    assert impact["before"] == {"initial_population": True, "denominator": True, "numerator": False}
    assert impact["after"] == {"initial_population": True, "denominator": True, "numerator": True}
    assert missing["confirmed"] == [candidate["id"]]
    assert outcome["original_unchanged"]


def test_rt_c_smoke_wrong_status_has_no_absence_to_propose(tmp_path):
    outcome = smoke(tmp_path, missing_status=False)
    assert "missing_status" not in outcome  # the field is present: not an absence
    assert outcome["impact"]["state"] == "replay_confirmed"  # the existing-but-invalid case
