"""Offline scoring and malformed-response probes. The optional service runner
is invoked explicitly with a supported medterm4ds checkout, outside pytest.
"""

import pytest
from rt_c.enrichment import CASES, fixture_score, response_atomicity, score_table


def test_rt_c_response_atomicity():
    results = response_atomicity()
    results.pop("duplicate-source-coding")
    assert all(
        row["refused"] and row["unchanged"] and row["specific_refusal"] for row in results.values()
    ), results


def test_rt_c_scoring_exposes_unsafe_addition_and_missing_record():
    case = CASES[0]
    resource = case.resource()
    resource["code"]["coding"].append({"system": case.target[0], "code": "unexpected"})
    rows = fixture_score((case,), {"entries": []}, [resource])
    assert rows[0]["fp"] == 1 and rows[0]["fn"] == 1 and rows[0]["tp"] == 0
    assert not rows[0]["outcome_agrees"]
    assert all(row["precision"] == 0 and row["recall"] == 0 for row in score_table(rows))


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="AMUX-347 duplicate enrichment per CodeableConcept",
)
def test_rt_c_duplicate_source_coding_appends_one_target():
    assert response_atomicity()["duplicate-source-coding"] == {
        "first_added": 1,
        "second_added": 0,
        "sources_preserved": True,
        "unchanged": True,
        "target_count": 1,
    }


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="AMUX-348 distinct outcome agreement exceeds 100% on repeated occurrences",
)
def test_rt_c_public_measure_repeated_occurrences_are_one_distinct_code():
    from fhir4ds.enrichment import EnrichmentRun
    from fhir4ds.enrichment.measure import measure

    rows = [
        {
            "resource_ref": f"Condition/{name}",
            "path": "code.coding[0]",
            "system": CASES[0].system,
            "code": "E11.9",
            "outcome": "validated",
        }
        for name in ("a", "b")
    ]
    record = EnrichmentRun.from_dict(
        {
            "schema_version": 1,
            "contract_version": "1.0.0",
            "terminology_release": "fixture",
            "policy_digest": "fixture",
            "entries": rows,
        }
    )
    expected = {f"{CASES[0].system}|E11.9": {"outcome": "validated"}}
    (score,) = measure(record, expected).values()
    assert score["outcome_agreement"] == 1.0


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="AMUX-349 producer release verification does not survive consumer parsing",
)
def test_rt_c_release_verification_survives_contract_parse():
    from rt_c.enrichment import release_verification_preserved

    assert release_verification_preserved()


def test_rt_c_source_evidence_rejects_replaced_or_unattributed_coding():
    from copy import deepcopy

    from rt_c.enrichment import source_evidence

    source = CASES[0].resource()
    enriched = deepcopy(source)
    enriched["code"]["coding"].append({"system": "http://example.org", "code": "other"})
    assert source_evidence(source, enriched) == (False, 0)
    enriched["code"]["coding"][-1]["extension"] = [
        {"url": "https://fhir4ds.com/fhir/StructureDefinition/terminology-enrichment"}
    ]
    assert source_evidence(source, enriched) == (True, 1)
    enriched["code"]["coding"][0]["code"] = "changed"
    assert not source_evidence(source, enriched)[0]


def test_rt_c_inventory_and_coding_multiplicity_are_independently_checked():
    from copy import deepcopy

    from rt_c.enrichment import resource_inventory_diff

    case = CASES[0]
    source = case.resource()
    other = deepcopy(source)
    other["resourceType"] = "Observation"
    assert resource_inventory_diff((case,), [source, other]) == {
        "missing": [],
        "unexpected": [{"type": "Observation", "id": case.id, "count": 1}],
    }
    # Multiple incorrect additions on one resource must count as multiple FP.
    source["code"]["coding"] += [
        {"system": case.target[0], "code": "wrong-1"},
        {"system": case.target[0], "code": "wrong-2"},
    ]
    scores = score_table(fixture_score((case,), {"entries": []}, [source]))
    occurrence = next(row for row in scores if row["level"] == "occurrences")
    distinct = next(row for row in scores if row["level"] == "distinct-source-code-version")
    assert occurrence["fp"] == 2
    assert distinct["fp"] == 1


def test_rt_c_linked_integrity_rejects_mutation_or_unaccounted_additions():
    from rt_c.enrichment import linked_integrity

    summary = {
        "source_unchanged": True,
        "source_evidence_preserved": True,
        "observed_added_codings": 1,
        "reported_added_codings": 1,
        "rerun_added_codings": 0,
        "enriched_output_sha256": "a",
        "rerun_output_sha256": "a",
        "findings_unchanged": True,
    }
    assert linked_integrity(summary)
    for key, invalid in {
        "source_unchanged": False,
        "source_evidence_preserved": False,
        "reported_added_codings": 3,
        "rerun_added_codings": 1,
        "rerun_output_sha256": "b",
        "findings_unchanged": False,
    }.items():
        assert not linked_integrity(summary | {key: invalid})
