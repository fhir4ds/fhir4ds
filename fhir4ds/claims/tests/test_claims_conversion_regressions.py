"""Regression cases for version/coverage identity and lossless R4 claims output."""

from __future__ import annotations

import pytest

from fhir4ds.claims.convert import SOURCE_VALUE_EXTENSION_URL, ConversionError
from fhir4ds.claims.lifecycle import LifecycleError, LifecycleRules, version_discriminator

from .fixtures import normalized
from .test_convert import _convert, _eobs


def _metadata(resource):
    return {e["url"]: e["valueString"] for e in resource["extension"][0]["extension"]}


def _claim(result, source_kind, claim_id, version):
    return next(
        e
        for e in _eobs(result)
        if (
            _metadata(e)["claim-source-kind"],
            _metadata(e)["claim-id"],
            _metadata(e)["claim-version"],
        )
        == (source_kind, claim_id, version)
    )


def test_versions_have_independent_child_evidence_and_namespaces():
    rows = normalized()
    rows["medical_line"][0]["code"] = "11111"
    rows["medical_line"][2]["code"] = "22222"
    rows["diagnosis"][2]["code"] = "I10"
    rows["pharmacy_claim"][0].update(claim_id="C100", beneficiary_id="B2")
    result = _convert(rows)
    first = _claim(result, "medical_header", "C100", "1")
    second = _claim(result, "medical_header", "C100", "2")
    pharmacy = _claim(result, "pharmacy_claim", "C100", "1")
    assert first["item"][0]["productOrService"]["coding"][0]["code"] == "11111"
    assert second["item"][0]["productOrService"]["coding"][0]["code"] == "22222"
    assert second["diagnosis"][0]["diagnosisCodeableConcept"]["coding"][0]["code"] == "I10"
    assert len({first["id"], second["id"], pharmacy["id"]}) == 3
    assert first["patient"] != pharmacy["patient"]
    assert {v.source_kind for v in result.active_state if v.claim_id == "C100"} == {
        "medical_header",
        "pharmacy_claim",
    }


def test_ambiguous_children_are_reported_without_copying():
    rows = normalized()
    rows["medical_line"][0].pop("claim_version")
    result = _convert(rows)
    assert "item" not in _claim(result, "medical_header", "C100", "1")
    assert len(_claim(result, "medical_header", "C100", "2")["item"]) == 1
    assert any(
        f.rule == "claims.child-version-ambiguous" and f.severity == "HIGH" for f in result.findings
    )


def test_canonical_revision_matches_children_and_rejects_action_only_adjustment():
    rows = normalized()
    rows["medical_header"][0]["claim_version"] = "001"
    result = _convert(rows)
    assert _claim(result, "medical_header", "C100", "1")["item"]
    assert version_discriminator({"claim_version": "001"}, LifecycleRules()) == "1"
    with pytest.raises(LifecycleError, match="explicit numeric claim_version"):
        version_discriminator({"adjustment_indicator": "2"}, LifecycleRules())
    with pytest.raises(LifecycleError, match="explicit numeric claim_version"):
        version_discriminator({"cancel_flag": "1"}, LifecycleRules())


def test_eligibility_full_grain_includes_nonclaim_patients_and_selects_service_period():
    rows = normalized()
    rows["eligibility"].extend(
        [
            dict(
                rows["eligibility"][0],
                plan_id="OLD",
                start_date="2025-01-01",
                end_date="2025-12-31",
            ),
            dict(rows["eligibility"][0], beneficiary_id="B3", plan_id="ELIGIBILITY-ONLY"),
        ]
    )
    result = _convert(rows)
    coverages = [r for r in result.resources if r["resourceType"] == "Coverage"]
    assert len(coverages) == 4  # 3 explicit eligibility periods plus B2's inferred coverage
    assert len({c["id"] for c in coverages}) == 4
    plans = {c["class"][0]["value"]: c for c in coverages if c.get("class")}
    assert plans["OLD"]["period"]["end"] == "2025-12-31"
    claim = _claim(result, "medical_header", "C100", "1")
    assert claim["insurance"][0]["coverage"]["reference"] == f"Coverage/{plans['PLAN-A']['id']}"
    assert any(
        p["identifier"][0]["value"] == "B3"
        for p in result.resources
        if p["resourceType"] == "Patient"
    )
    inferred = next(c for c in coverages if "_status" in c)
    assert "period" not in inferred and "status" not in inferred


def test_ambiguous_coverage_is_indicated_instead_of_selecting_arbitrary_plan():
    rows = normalized()
    rows["eligibility"].append(dict(rows["eligibility"][0], plan_id="OTHER"))
    result = _convert(rows)
    claim = _claim(result, "medical_header", "C100", "1")
    assert any(
        f.rule == "claims.insurance-ambiguous" and f.resource_ref.endswith(claim["id"])
        for f in result.findings
    )
    coverage_id = claim["insurance"][0]["coverage"]["reference"].split("/")[1]
    cov = next(c for c in result.resources if c["id"] == coverage_id)
    assert "_status" in cov and "class" not in cov


def test_claim_facts_preserved_and_required_base_fields_represent_absence():
    rows = normalized()
    rows["medical_header"][0].update(
        created_date="2026-02-05",
        outcome="complete",
        currency="usd",
        admission_date="2026-01-31",
        discharge_date="2026-02-04",
    )
    rows["medical_line"][0].update(
        line_number=7, modifiers="25|59", place_of_service="11", revenue_code="0123"
    )
    rows["procedure"] = [
        {
            "claim_id": "C100",
            "claim_version": "1",
            "sequence": 8,
            "code": "12345",
            "code_system": "cpt",
            "date": "2026-02-01",
        }
    ]
    result = _convert(rows)
    claim = _claim(result, "medical_header", "C100", "1")
    assert claim["created"] == "2026-02-05" and claim["outcome"] == "complete"
    assert claim["billablePeriod"] == {"start": "2026-02-01", "end": "2026-02-03"}
    assert claim["supportingInfo"][0]["timingPeriod"] == {
        "start": "2026-01-31",
        "end": "2026-02-04",
    }
    assert claim["payment"]["amount"] == {"value": 200.0, "currency": "USD"}
    item = claim["item"][0]
    assert item["sequence"] == 7 and "provider" not in item
    assert item["careTeamSequence"][0] in {member["sequence"] for member in claim["careTeam"]}
    assert item["adjudication"][0]["amount"]["value"] == 200
    assert item["revenue"]["coding"][0]["code"] == "0123"
    assert item["locationCodeableConcept"]["coding"][0]["code"] == "11"
    assert [m["coding"][0]["code"] for m in item["modifier"]] == ["25", "59"]
    assert claim["procedure"][0]["sequence"] == 8
    assert any("procedure:C100:1:8" in v for v in _metadata(claim).values())
    pharmacy = _claim(result, "pharmacy_claim", "P300", "1")
    assert pharmacy["supportingInfo"][0]["valueQuantity"]["value"] == 30
    assert "created" not in pharmacy and pharmacy["_created"]["extension"]
    assert "outcome" not in pharmacy and pharmacy["_outcome"]["extension"]
    assert "sequence" not in pharmacy["insurance"][0]
    genders = {r["gender"] for r in result.resources if r["resourceType"] == "Patient"}
    assert genders == {"female", "male"}


def test_invalid_currency_and_untyped_provider_diagnostics_preserve_source_values():
    rows = normalized()
    rows["provider"][0].update(entity_type=None, role="clinic", organization_name="Example")
    rows["medical_header"][0]["currency"] = "dollars"
    result = _convert(rows)
    claim = _claim(result, "medical_header", "C100", "1")
    assert "currency" not in claim["payment"]["amount"]
    assert "identifier" in claim["provider"] and "reference" not in claim["provider"]
    assert any(e["url"] == SOURCE_VALUE_EXTENSION_URL for e in claim["provider"]["extension"])
    assert {"claims.currency-unmapped", "claims.provider-type-unknown"} <= {
        f.rule for f in result.findings
    }


def test_decimal_round_trip_is_enforced():
    rows = normalized()
    rows["medical_header"][0]["total_paid"] = "9007199254740993.01"
    with pytest.raises(ConversionError, match="unrepresentable decimal"):
        _convert(rows)


def test_undated_eligibility_cannot_establish_coverage_for_service():
    rows = normalized()
    rows["eligibility"][0].update(start_date=None, end_date=None)
    result = _convert(rows)
    claim = _claim(result, "medical_header", "C100", "1")
    coverage_id = claim["insurance"][0]["coverage"]["reference"].split("/")[1]
    assert "_status" in next(c for c in result.resources if c["id"] == coverage_id)
