"""v0.0.33 Domain 17 claims findings: a missing billablePeriod start is a HIGH finding
(QA-D17-001), decimal lexical discipline (QA-D17-004), a coded ``secondary`` diagnosis
type (QA-D17-005), an alphabetic NPI is flagged (QA-D17-006)."""

from __future__ import annotations

import copy

import pytest

from fhir4ds.claims.convert import convert_tables
from fhir4ds.claims.mapping import MappingError, mapping_from_dict, normalize_rows

from .fixtures import TABLES, mapping_dict, normalized


def _mapping():
    return mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))


def _convert(rows_by_table):
    return convert_tables(rows_by_table, _mapping())


def _eob_by_id(result, resource_id: str):
    return next(r for r in result.resources if r.get("id") == resource_id)


def _one_eob_with_periods(result):
    """The single EOB that carries a ``billablePeriod``."""
    eobs = [r for r in result.resources if r.get("resourceType") == "ExplanationOfBenefit"
            and "billablePeriod" in r]
    assert len(eobs) == 1
    return eobs[0]


def _rules(result, rule: str):
    return [f for f in result.findings if f.rule == rule]


# --- QA-D17-001: billablePeriod.start is 1..1 MS in every CARIN BB EOB profile ---


def test_a_medical_claim_with_no_dates_is_a_high_finding_and_no_period():
    rows = normalized()
    header = copy.deepcopy(rows["medical_header"])
    for row in header:
        if row["claim_id"] == "C100" and row["claim_version"] == "1":
            row["from_date"] = None
            row["through_date"] = None
    rows["medical_header"] = header
    result = _convert(rows)
    findings = _rules(result, "claims.period-start-missing")
    assert len(findings) == 1 and findings[0].severity == "HIGH"
    assert findings[0].path == "from_date"
    assert findings[0].resource_ref.startswith("ExplanationOfBenefit/")
    eob = _eob_by_id(result, findings[0].resource_ref.split("/", 1)[1])
    assert "billablePeriod" not in eob


def test_a_pharmacy_claim_without_a_fill_date_is_a_high_finding_and_no_period():
    rows = normalized()
    pharmacy = copy.deepcopy(rows["pharmacy_claim"])
    for row in pharmacy:
        row["fill_date"] = None
    rows["pharmacy_claim"] = pharmacy
    result = _convert(rows)
    findings = _rules(result, "claims.period-start-missing")
    assert findings and all(f.severity == "HIGH" for f in findings)
    assert {f.path for f in findings} == {"fill_date"}
    assert all(
        "billablePeriod" not in _eob_by_id(result, f.resource_ref.split("/", 1)[1]) for f in findings
    )


def test_dated_claims_raise_no_start_finding():
    result = _convert(normalized())
    assert _rules(result, "claims.period-start-missing") == []
    eobs = [r for r in result.resources if r.get("resourceType") == "ExplanationOfBenefit"]
    assert len(eobs) == 4 and all("billablePeriod" in e for e in eobs)


# --- QA-D17-004: a non-decimal spelling fails before resource generation ---


@pytest.mark.parametrize("text", ["1_250", "1e2", "1E+2", "1,250.00"])
@pytest.mark.parametrize("field", ["total_submitted", "total_paid"])
def test_underscore_and_exponent_spellings_are_rejected_like_a_comma(text, field):
    with pytest.raises(MappingError, match="invalid decimal value"):
        normalize_rows(
            "medical_header",
            [dict(TABLES["medical_header"][0], **{"CLM_TOT_CHRG_AMT" if field == "total_submitted"
                                                   else "CLM_PMT_AMT": text})],
            _mapping(),
        )


def test_plain_decimals_and_engine_numbers_still_normalize():
    """An engine number (int, float, Decimal from a warehouse column) is the engine's
    own value: a small double arrives as ``1e-07`` and is not authored text."""
    from decimal import Decimal

    rows = normalize_rows(
        "medical_header",
        [dict(TABLES["medical_header"][0], CLM_TOT_CHRG_AMT=1e-07, CLM_PMT_AMT=Decimal("12.50"))],
        _mapping(),
    )
    assert Decimal(rows[0]["total_submitted"]) == Decimal("1e-07")
    assert Decimal(rows[0]["total_paid"]) == Decimal("12.5")
    text = normalize_rows(
        "medical_header", [dict(TABLES["medical_header"][0], CLM_PMT_AMT="1250.00")], _mapping()
    )
    assert Decimal(text[0]["total_paid"]) == 1250


# --- QA-D17-005: CARIN defines a code for a secondary diagnosis type ---


def test_secondary_and_other_diagnosis_types_are_coded():
    rows = normalized()
    rows["diagnosis"] = [
        dict(rows["diagnosis"][0], sequence=2, diagnosis_type="secondary"),
        dict(rows["diagnosis"][0], sequence=3, diagnosis_type="other"),
    ]
    result = _convert(rows)
    eob = next(r for r in result.resources if r.get("resourceType") == "ExplanationOfBenefit"
               and len(r.get("diagnosis", [])) == 2)
    types = {d["sequence"]: d["type"][0] for d in eob["diagnosis"]}
    assert types[2]["coding"][0] == {
        "system": "http://hl7.org/fhir/us/carin-bb/CodeSystem/C4BBClaimDiagnosisType",
        "code": "secondary",
    }
    assert types[3]["coding"][0]["code"] == "other"
    assert "text" not in types[2]


def test_principal_keeps_the_ex_diagnosis_type_code():
    result = _convert(normalized())
    eob = next(r for r in result.resources if r.get("resourceType") == "ExplanationOfBenefit"
               and r.get("diagnosis"))
    assert eob["diagnosis"][0]["type"][0]["coding"][0] == {
        "system": "http://terminology.hl7.org/CodeSystem/ex-diagnosistype", "code": "principal"
    }


# --- QA-D17-006: an NPI is ten digits (CMS NPI final rule) ---


def test_an_alphabetic_npi_is_flagged():
    rows = normalized()
    header = copy.deepcopy(rows["medical_header"])
    header[0]["rendering_provider_npi"] = "ABC-123"
    rows["medical_header"] = header
    result = _convert(rows)
    findings = _rules(result, "claims.invalid-npi")
    assert [(f.severity, f.path, f.evidence) for f in findings] == [
        ("MEDIUM", "rendering_provider_npi", "NPI 'ABC-123' is not ten digits")
    ]
    assert findings[0].resource_ref == "medical_header:C100:1"


def test_numeric_npis_raise_no_finding():
    result = _convert(normalized())
    assert _rules(result, "claims.invalid-npi") == []
