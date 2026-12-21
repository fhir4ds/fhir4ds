"""Conversion unit tests: shapes, validation gate, determinism, reconciliation."""

from __future__ import annotations

import json

from fhir4ds.claims.convert import (
    CBB_PROFILES,
    RESOURCE_ORDER,
    TARGET_PROFILE_EXTENSION_URL,
    convert_tables,
)
from fhir4ds.claims.mapping import mapping_from_dict

from .fixtures import mapping_dict, normalized


def _convert(rows=None):
    mapping = mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))
    return convert_tables(rows if rows is not None else normalized(), mapping)


def _eobs(result):
    return [r for r in result.resources if r["resourceType"] == "ExplanationOfBenefit"]


def test_resource_order_is_fixed():
    result = _convert()
    types = [r["resourceType"] for r in result.resources]
    rank = {t: i for i, t in enumerate(RESOURCE_ORDER)}
    positions = [rank[t] for t in types]
    assert positions == sorted(positions)
    # ids sorted within type
    for t in RESOURCE_ORDER:
        ids = [r["id"] for r in result.resources if r["resourceType"] == t]
        assert ids == sorted(ids)


def test_all_five_resource_types_generated():
    result = _convert()
    present = {r["resourceType"] for r in result.resources}
    assert present == {
        "Patient",
        "Coverage",
        "Organization",
        "Practitioner",
        "ExplanationOfBenefit",
    }


def test_claim_versions_get_distinct_resources():
    eobs = _eobs(_convert())
    ids = {e["id"] for e in eobs}
    assert len(ids) == len(eobs)  # every version distinct
    assert len(eobs) == 4  # C100 v1, C100 v2, C200 v1, P300


def test_eob_shape_and_codings():
    eobs = _eobs(_convert())
    eob = next(
        e
        for e in eobs
        if e["type"]["coding"][0]["code"] == "professional"
        and e["item"]
        and e["item"][0]["productOrService"]["coding"][0]["code"] == "99213"
    )
    assert eob["use"] == "claim"
    assert eob["status"] == "active"
    assert eob["patient"]["reference"].startswith("Patient/")
    assert (
        next(
            ext["valueCanonical"]
            for ext in eob["extension"]
            if ext["url"] == TARGET_PROFILE_EXTENSION_URL
        )
        == CBB_PROFILES["professional"]
    )
    assert "meta" not in eob
    assert eob["item"][0]["sequence"] == 1
    assert eob["item"][0]["net"]["value"] == eob["total"][0]["amount"]["value"]
    assert eob["diagnosis"][0]["sequence"] == 1
    assert eob["diagnosis"][0]["diagnosisCodeableConcept"]["coding"][0]["code"] == "E119"
    assert eob["total"][0]["amount"]["value"] in (250.0, 275.0)
    assert eob["insurer"]["reference"].startswith("Organization/")


def test_pharmacy_eob_uses_ndc_system():
    eobs = _eobs(_convert())
    rx = next(
        e
        for e in eobs
        if any(ext.get("valueCanonical") == CBB_PROFILES["pharmacy"] for ext in e["extension"])
    )
    coding = rx["item"][0]["productOrService"]["coding"][0]
    assert coding["code"] == "0002-0821-01"
    assert coding["system"] == "http://hl7.org/fhir/sid/ndc"


def test_validation_gate_all_resources_pass():
    from fhir4ds.operations import validate_resource

    result = _convert()
    failures = []
    for resource in result.resources:
        verdict = validate_resource(resource)
        if not verdict.valid:
            failures.append((resource["resourceType"], resource["id"], verdict.to_dict()))
    assert failures == []


def test_cancellation_flips_status_and_active_state():
    rows = normalized()
    rows["medical_header"][1]["final_action"] = "1"
    rows["medical_header"][1]["cancel_flag"] = "1"  # cancel the ACTIVE version (v2)
    result = _convert(rows)
    active = [a for a in result.active_state if a.claim_id == "C100"]
    assert active and active[0].status == "cancelled"
    coverage_notes = " ".join(c.note for c in result.coverage)
    assert "cancelled" in coverage_notes  # deviation recorded (A-002)


def test_determinism_byte_identical():
    first = _convert()
    second = _convert()
    a = [json.dumps(r, separators=(",", ":")) for r in first.resources]
    b = [json.dumps(r, separators=(",", ":")) for r in second.resources]
    assert a == b


def test_content_change_same_tuple_same_id():
    rows = normalized()
    result1 = _convert()
    rows["medical_header"][0]["total_submitted"] = "999.99"
    result2 = _convert(rows)
    id1 = {e["id"] for e in _eobs(result1)}
    id2 = {e["id"] for e in _eobs(result2)}
    assert id1 == id2  # in-place update semantics (I5/A-001)


def test_missing_beneficiary_skips_claim_with_finding():
    rows = normalized()
    rows["medical_header"][2]["beneficiary_id"] = None
    result = _convert(rows)
    rules = [f.rule for f in result.findings]
    assert "claims.beneficiary-missing" in rules


def test_no_service_date_uses_data_absent_created():
    # Regression (code review): a claim with no date columns must carry the
    # FHIR primitive absence extension under "_created" — never an invented
    # timestamp and never a nested object under "created".
    rows = normalized()
    for field in ("from_date", "through_date"):
        rows["medical_header"][2][field] = None
    result = _convert(rows)
    eob = next(e for e in _eobs(result) if e["status"] == "cancelled")  # the C200 claim
    assert "created" not in eob
    absent = eob["_created"]["extension"][0]
    assert absent["valueCode"] == "unknown"
    assert any(f.rule == "claims.created-missing" for f in result.findings)
    from fhir4ds.operations import validate_resource

    assert validate_resource(eob).valid


def test_provenance_extension_present():
    result = _convert()
    eob = next(e for e in _eobs(result) if e["type"]["coding"][0]["code"] == "professional")
    ext = eob["extension"][0]
    children = {e["url"]: e["valueString"] for e in ext["extension"]}
    assert children["mapping-id"] == "test-mapping"
    assert children["contract-version"] == "0.1"
    assert children["delivery-id"] == "delivery-1"
    assert (
        "medical_header" in children["source-record-ids"]
        or "pharmacy_claim" in children["source-record-ids"]
    )


def test_reconciliation_counts():
    rows = normalized()
    result = _convert(rows)
    by_type = {}
    for r in result.resources:
        by_type[r["resourceType"]] = by_type.get(r["resourceType"], 0) + 1
    assert by_type["Patient"] == len({b["beneficiary_id"] for b in rows["beneficiary"]})
    # every delivered version becomes an EOB (history preserved)
    assert by_type["ExplanationOfBenefit"] == len(rows["medical_header"]) + len(
        rows["pharmacy_claim"]
    )
    # active-state reconciliation: one active version per source claim,
    # items over active versions reconcile with the corresponding source versions
    eobs = _eobs(result)
    active_ids = {v.resource_id for v in result.active_state}
    active_eobs = [e for e in eobs if e["id"] in active_ids]
    items = sum(len(e.get("item", [])) for e in active_eobs)
    active_keys = {
        (v.claim_id, v.version) for v in result.active_state if v.source_kind == "medical_header"
    }
    assert items == sum(
        (line["claim_id"], line["claim_version"]) in active_keys for line in rows["medical_line"]
    ) + len(rows["pharmacy_claim"])
    assert len(active_ids) == 3  # C100, C200, P300


def test_no_clinical_resources_derived():
    result = _convert()
    clinical = {"Condition", "Observation", "Encounter", "MedicationRequest"}
    assert not {r["resourceType"] for r in result.resources} & clinical
