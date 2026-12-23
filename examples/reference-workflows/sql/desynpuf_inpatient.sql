-- RT-B reference workflow — CMS DE-SynPUF (DE1.0, inpatient claims) -> fhir4ds claims contract 0.1
--
-- Bounded example: Inpatient Claims sample 1 joined to the 2008 Beneficiary Summary
-- sample 1. Older code systems and date semantics are KEPT, not modernized:
--   * diagnosis and procedure codes are ICD-9-CM exactly as published, undotted,
--     with leading zeros ('0073') and V/E codes intact;
--   * dates are YYYYMMDD and are re-formatted to ISO dates and nothing else;
--   * sex is the code 1 / 2 and is translated by the mapping's gender_codes.
-- Measured on sample 1 (2026-12-22): 66,773 segment rows, 66,705 claims, 37,780
-- beneficiaries, every claimant present in the beneficiary file.
--
-- Inputs (all VARCHAR): desynpuf_inpatient, desynpuf_beneficiary

-- One header per claim. 68 claims have two segments; the header is the first
-- segment (SEGMENT = 1). For 58 of those the amounts differ between segments;
-- the difference is reported by the reconciliation, not resolved here.
CREATE OR REPLACE VIEW desynpuf_contract_medical_header AS
SELECT
    CLM_ID                                       AS claim_id,
    '0'                                          AS claim_version,
    DESYNPUF_ID                                  AS beneficiary_id,
    'institutional'                              AS claim_type,
    strftime(strptime(CLM_FROM_DT, '%Y%m%d'), '%Y-%m-%d')     AS from_date,
    strftime(strptime(CLM_THRU_DT, '%Y%m%d'), '%Y-%m-%d')     AS through_date,
    strftime(strptime(CLM_ADMSN_DT, '%Y%m%d'), '%Y-%m-%d')    AS admission_date,
    strftime(strptime(NCH_BENE_DSCHRG_DT, '%Y%m%d'), '%Y-%m-%d') AS discharge_date,
    -- PRVDR_NUM is a provider number, not an NPI, and is deliberately not bound.
    AT_PHYSN_NPI                                 AS rendering_provider_npi,
    'USD'                                        AS currency,
    TRY_CAST(CLM_PMT_AMT AS DECIMAL(18, 2))      AS total_paid,
    TRY_CAST(NCH_BENE_IP_DDCTBL_AMT AS DECIMAL(18, 2))
      + TRY_CAST(NCH_BENE_PTA_COINSRNC_LBLTY_AM AS DECIMAL(18, 2)) AS patient_paid
FROM desynpuf_inpatient
WHERE TRY_CAST(SEGMENT AS INTEGER) = 1;

-- Lines: the ICD-9-CM procedure codes and the HCPCS codes of every segment.
-- DE-SynPUF gives no line number; one is assigned that stays unique per claim:
--   procedures  (segment - 1) * 60 + n     n = 1..6
--   HCPCS       (segment - 1) * 60 + 10 + n     n = 1..45
CREATE OR REPLACE VIEW desynpuf_contract_medical_line AS
WITH procedures AS (
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 1, ICD9_PRCDR_CD_1 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 2, ICD9_PRCDR_CD_2 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 3, ICD9_PRCDR_CD_3 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 4, ICD9_PRCDR_CD_4 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 5, ICD9_PRCDR_CD_5 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 6, ICD9_PRCDR_CD_6 FROM desynpuf_inpatient
), hcpcs AS (
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 1, HCPCS_CD_1 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 2, HCPCS_CD_2 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 3, HCPCS_CD_3 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 4, HCPCS_CD_4 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 5, HCPCS_CD_5 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 6, HCPCS_CD_6 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 7, HCPCS_CD_7 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 8, HCPCS_CD_8 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 9, HCPCS_CD_9 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 10, HCPCS_CD_10 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 11, HCPCS_CD_11 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 12, HCPCS_CD_12 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 13, HCPCS_CD_13 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 14, HCPCS_CD_14 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 15, HCPCS_CD_15 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 16, HCPCS_CD_16 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 17, HCPCS_CD_17 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 18, HCPCS_CD_18 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 19, HCPCS_CD_19 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 20, HCPCS_CD_20 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 21, HCPCS_CD_21 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 22, HCPCS_CD_22 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 23, HCPCS_CD_23 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 24, HCPCS_CD_24 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 25, HCPCS_CD_25 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 26, HCPCS_CD_26 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 27, HCPCS_CD_27 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 28, HCPCS_CD_28 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 29, HCPCS_CD_29 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 30, HCPCS_CD_30 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 31, HCPCS_CD_31 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 32, HCPCS_CD_32 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 33, HCPCS_CD_33 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 34, HCPCS_CD_34 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 35, HCPCS_CD_35 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 36, HCPCS_CD_36 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 37, HCPCS_CD_37 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 38, HCPCS_CD_38 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 39, HCPCS_CD_39 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 40, HCPCS_CD_40 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 41, HCPCS_CD_41 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 42, HCPCS_CD_42 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 43, HCPCS_CD_43 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 44, HCPCS_CD_44 FROM desynpuf_inpatient
UNION ALL
    SELECT CLM_ID, TRY_CAST(SEGMENT AS INTEGER), 45, HCPCS_CD_45 FROM desynpuf_inpatient
)
SELECT claim_id, '0' AS claim_version, (segment - 1) * 60 + n AS line_number,
       code, 'icd-9-cm' AS code_system
FROM (SELECT * FROM procedures) AS p(claim_id, segment, n, code)
WHERE code IS NOT NULL AND code <> ''
UNION ALL
SELECT claim_id, '0', (segment - 1) * 60 + 10 + n, code, 'hcpcs'
FROM (SELECT * FROM hcpcs) AS h(claim_id, segment, n, code)
WHERE code IS NOT NULL AND code <> '';

-- Diagnoses belong to the claim, not to a segment, so they are taken from the
-- first segment only. The admitting diagnosis is the principal one (sequence 1);
-- ICD9_DGNS_CD_1..10 follow as secondary.
CREATE OR REPLACE VIEW desynpuf_contract_diagnosis AS
WITH first AS (
    SELECT * FROM desynpuf_inpatient WHERE TRY_CAST(SEGMENT AS INTEGER) = 1
)
SELECT CLM_ID AS claim_id, '0' AS claim_version, seq AS sequence, code, 'icd-9-cm' AS code_system,
       CASE WHEN seq = 1 THEN 'principal' ELSE 'secondary' END AS diagnosis_type
FROM (
    SELECT CLM_ID, 1 AS seq, ADMTNG_ICD9_DGNS_CD AS code FROM first
    UNION ALL
    SELECT CLM_ID, 1 + 1, ICD9_DGNS_CD_1 FROM first
    UNION ALL
    SELECT CLM_ID, 2 + 1, ICD9_DGNS_CD_2 FROM first
    UNION ALL
    SELECT CLM_ID, 3 + 1, ICD9_DGNS_CD_3 FROM first
    UNION ALL
    SELECT CLM_ID, 4 + 1, ICD9_DGNS_CD_4 FROM first
    UNION ALL
    SELECT CLM_ID, 5 + 1, ICD9_DGNS_CD_5 FROM first
    UNION ALL
    SELECT CLM_ID, 6 + 1, ICD9_DGNS_CD_6 FROM first
    UNION ALL
    SELECT CLM_ID, 7 + 1, ICD9_DGNS_CD_7 FROM first
    UNION ALL
    SELECT CLM_ID, 8 + 1, ICD9_DGNS_CD_8 FROM first
    UNION ALL
    SELECT CLM_ID, 9 + 1, ICD9_DGNS_CD_9 FROM first
    UNION ALL
    SELECT CLM_ID, 10 + 1, ICD9_DGNS_CD_10 FROM first
) WHERE code IS NOT NULL AND code <> '';

CREATE OR REPLACE VIEW desynpuf_contract_beneficiary AS
SELECT
    DESYNPUF_ID AS beneficiary_id,
    strftime(strptime(BENE_BIRTH_DT, '%Y%m%d'), '%Y-%m-%d') AS birth_date,
    NULLIF(strftime(strptime(BENE_DEATH_DT, '%Y%m%d'), '%Y-%m-%d'), '') AS death_date,
    BENE_SEX_IDENT_CD AS gender
FROM desynpuf_beneficiary;
