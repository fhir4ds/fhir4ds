"""Shared synthetic claims fixtures for fhir4ds.claims tests."""

from __future__ import annotations

import csv
from pathlib import Path

BENEFICIARY = [
    {
        "BENE_ID": "B1",
        "MBI_ID": "1S00E00AA14",
        "DOB_DT": "1950-01-02",
        "GNDR_CD": "F",
    },
    {
        "BENE_ID": "B2",
        "MBI_ID": "1S00E00BB25",
        "DOB_DT": "1961-03-04",
        "GNDR_CD": "M",
    },
]

ELIGIBILITY = [
    {
        "BENE_ID": "B1",
        "PLAN_ID": "PLAN-A",
        "PAYER_ID": "PAY1",
        "PAYER_NAME": "Example Payer",
        "ELIG_START_DT": "2026-01-01",
        "ELIG_END_DT": "2026-12-31",
    },
]

MEDICAL_HEADER = [
    {
        "CLM_ID": "C100",
        "CLM_VRSN": "1",
        "DSEG_IND": "1",
        "FINAL_ACTION_IND": "1",
        "CANCEL_IND": "",
        "BENE_ID": "B1",
        "CLM_TYPE": "72",
        "CLM_FROM_DT": "2026-02-01",
        "CLM_THRU_DT": "2026-02-03",
        "PRNPAR_NPI": "1234567890",
        "SRVC_PRVDR_NPI": "1234567890",
        "PAYER_ID": "PAY1",
        "CLM_TOT_CHRG_AMT": "250.00",
        "CLM_PMT_AMT": "200.00",
        "CLM_BENE_PMT_AMT": "20.00",
    },
    {
        "CLM_ID": "C100",
        "CLM_VRSN": "2",
        "DSEG_IND": "2",
        "FINAL_ACTION_IND": "1",
        "CANCEL_IND": "",
        "BENE_ID": "B1",
        "CLM_TYPE": "72",
        "CLM_FROM_DT": "2026-02-01",
        "CLM_THRU_DT": "2026-02-03",
        "PRNPAR_NPI": "1234567890",
        "SRVC_PRVDR_NPI": "1234567890",
        "PAYER_ID": "PAY1",
        "CLM_TOT_CHRG_AMT": "275.00",
        "CLM_PMT_AMT": "225.00",
        "CLM_BENE_PMT_AMT": "20.00",
    },
    {
        "CLM_ID": "C200",
        "CLM_VRSN": "1",
        "DSEG_IND": "1",
        "FINAL_ACTION_IND": "0",
        "CANCEL_IND": "",
        "BENE_ID": "B2",
        "CLM_TYPE": "71",
        "CLM_FROM_DT": "2026-03-01",
        "CLM_THRU_DT": "2026-03-08",
        "ORG_NPI_NUM": "1987654321",
        "PAYER_ID": "PAY1",
        "CLM_TOT_CHRG_AMT": "8000.00",
        "CLM_PMT_AMT": "7000.00",
    },
]

MEDICAL_LINE = [
    {
        "CLM_ID": "C100",
        "CLM_VRSN": "1",
        "CLM_LINE_NUM": "1",
        "HCPCS_CD": "99213",
        "HCPCS_SYS": "cpt",
        "SRVC_DT": "2026-02-01",
        "LINE_SRVC_CNT": "1",
        "LINE_CHRG_AMT": "250.00",
        "LINE_PMT_AMT": "200.00",
        "SRVC_PRVDR_NPI": "1234567890",
    },
    {
        "CLM_ID": "C200",
        "CLM_VRSN": "1",
        "CLM_LINE_NUM": "1",
        "HCPCS_CD": "99231",
        "HCPCS_SYS": "cpt",
        "SRVC_DT": "2026-03-02",
        "LINE_CHRG_AMT": "8000.00",
        "SRVC_PRVDR_NPI": "1234567890",
    },
]

DIAGNOSIS = [
    {
        "CLM_ID": "C100",
        "CLM_VRSN": "1",
        "CLM_DGNS_SEQ": "1",
        "PRNCPAL_DGNS_CD": "E119",
        "DGNS_SYS": "icd-10-cm",
        "DGNS_TYPE": "principal",
    },
    {
        "CLM_ID": "C200",
        "CLM_VRSN": "1",
        "CLM_DGNS_SEQ": "1",
        "PRNCPAL_DGNS_CD": "I214",
        "DGNS_SYS": "icd-10-cm",
        "DGNS_TYPE": "principal",
    },
]

MEDICAL_LINE.append(
    dict(MEDICAL_LINE[0], CLM_VRSN="2", LINE_CHRG_AMT="275.00", LINE_PMT_AMT="225.00")
)
DIAGNOSIS.append(dict(DIAGNOSIS[0], CLM_VRSN="2"))

PHARMACY = [
    {
        "PDE_ID": "P300",
        "PDE_VRSN": "1",
        "BENE_ID": "B1",
        "SRVC_DT": "2026-04-10",
        "PROD_SRVC_ID": "0002-0821-01",
        "DSPNSG_QTY": "30",
        "DAYS_SUPLY_NUM": "30",
        "PRSCRB_NPI": "1234567890",
        "PAYER_ID": "PAY1",
        "TOT_COST_AMT": "45.00",
        "PMT_AMT": "40.00",
    },
]

PAYER = [{"PAYER_ID": "PAY1", "PAYER_NAME": "Example Payer"}]
PROVIDER = [{"NPI": "1234567890", "ENTITY_TYPE": "Practitioner"}]

TABLES = {
    "beneficiary": BENEFICIARY,
    "eligibility": ELIGIBILITY,
    "medical_header": MEDICAL_HEADER,
    "medical_line": MEDICAL_LINE,
    "diagnosis": DIAGNOSIS,
    "pharmacy_claim": PHARMACY,
    "payer": PAYER,
    "provider": PROVIDER,
}

# CCLF-shaped column name -> contract field (the example mapping's bindings)
BINDINGS = {
    "beneficiary": {
        "beneficiary_id": "BENE_ID",
        "mbi": "MBI_ID",
        "birth_date": "DOB_DT",
        "gender": "GNDR_CD",
    },
    "eligibility": {
        "beneficiary_id": "BENE_ID",
        "plan_id": "PLAN_ID",
        "payer_id": "PAYER_ID",
        "start_date": "ELIG_START_DT",
        "end_date": "ELIG_END_DT",
    },
    "medical_header": {
        "claim_id": "CLM_ID",
        "claim_version": "CLM_VRSN",
        "adjustment_indicator": "DSEG_IND",
        "final_action": "FINAL_ACTION_IND",
        "cancel_flag": "CANCEL_IND",
        "beneficiary_id": "BENE_ID",
        "claim_type": "CLM_TYPE",
        "from_date": "CLM_FROM_DT",
        "through_date": "CLM_THRU_DT",
        "billing_provider_npi": "PRNPAR_NPI",
        "rendering_provider_npi": "SRVC_PRVDR_NPI",
        "facility_provider_npi": "ORG_NPI_NUM",
        "payer_id": "PAYER_ID",
        "total_submitted": "CLM_TOT_CHRG_AMT",
        "total_paid": "CLM_PMT_AMT",
        "patient_paid": "CLM_BENE_PMT_AMT",
    },
    "medical_line": {
        "claim_id": "CLM_ID",
        "claim_version": "CLM_VRSN",
        "line_number": "CLM_LINE_NUM",
        "code": "HCPCS_CD",
        "code_system": "HCPCS_SYS",
        "service_date": "SRVC_DT",
        "quantity": "LINE_SRVC_CNT",
        "charged_amount": "LINE_CHRG_AMT",
        "paid_amount": "LINE_PMT_AMT",
        "rendering_provider_npi": "SRVC_PRVDR_NPI",
    },
    "diagnosis": {
        "claim_id": "CLM_ID",
        "claim_version": "CLM_VRSN",
        "sequence": "CLM_DGNS_SEQ",
        "code": "PRNCPAL_DGNS_CD",
        "code_system": "DGNS_SYS",
        "diagnosis_type": "DGNS_TYPE",
    },
    "pharmacy_claim": {
        "claim_id": "PDE_ID",
        "claim_version": "PDE_VRSN",
        "beneficiary_id": "BENE_ID",
        "fill_date": "SRVC_DT",
        "ndc": "PROD_SRVC_ID",
        "quantity": "DSPNSG_QTY",
        "days_supply": "DAYS_SUPLY_NUM",
        "prescriber_npi": "PRSCRB_NPI",
        "payer_id": "PAYER_ID",
        "total_submitted": "TOT_COST_AMT",
        "total_paid": "PMT_AMT",
    },
    "payer": {"payer_id": "PAYER_ID", "name": "PAYER_NAME"},
    "provider": {"npi": "NPI", "entity_type": "ENTITY_TYPE"},
}


def mapping_dict(source: dict) -> dict:
    import copy

    return {
        "mapping_id": "test-mapping",
        "mapping_version": "1",
        "source_system": "test",
        "contract_version": "0.1",
        "delivery_id": "delivery-1",
        "source": source,
        "tables": copy.deepcopy(BINDINGS),
        "claim_type_codings": {
            "71": {
                "system": "http://terminology.hl7.org/CodeSystem/claim-type",
                "code": "institutional",
                "display": "Institutional",
            },
            "72": {
                "system": "http://terminology.hl7.org/CodeSystem/claim-type",
                "code": "professional",
                "display": "Professional",
            },
        },
        "claim_type_bindings": copy.deepcopy({"71": "institutional", "72": "professional"}),
    }


def normalized() -> dict[str, list[dict]]:
    from fhir4ds.claims.mapping import mapping_from_dict, normalize_rows

    mapping = mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))
    return {table: normalize_rows(table, rows, mapping) for table, rows in TABLES.items()}


def write_csvs(directory: str | Path) -> dict[str, str]:
    """Write each table as <table>.csv; returns the table->path map."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for table, rows in TABLES.items():
        path = directory / f"{table}.csv"
        columns = sorted({k for row in rows for k in row})
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
        paths[table] = str(path)
    return paths
