-- RT-B reference workflow — Synthea v4 CSV -> fhir4ds claims contract 0.1
--
-- Synthea's CSV export is NOT a claim-header/line layout:
--   claims.csv              one row per claim: ids, diagnoses 1..8, per-payer status fields
--   claims_transactions.csv a money ledger: one row per CHARGE / PAYMENT / TRANSFERIN /
--                           TRANSFEROUT movement, carrying the line code and units
-- Every rule below is written next to the column it derives. Measured on the
-- 42-patient cohort (Synthea v4.0.0, seed 20261222); see README.md and expected/synthea_v4_tutorial.json.
--
-- Inputs (all VARCHAR, registered by rt_b.synthea.load_synthea_csv):
--   synthea_patients, synthea_claims, synthea_claims_transactions,
--   synthea_encounters, synthea_medications, synthea_immunizations,
--   synthea_payer_transitions, synthea_payers
-- Outputs: one view per contract table, columns named exactly as the contract fields.

-- OPEN END - the reference cohort's ONE rule for a transaction that states no end: TODATE is
-- Synthea's placeholder 1970-01-01, or (on a CHARGE row) TODATE precedes FROMDATE, or TODATE is
-- empty. Such a period is read as open, never as a date and never refused (owner ruling
-- 2026-12-24, FHIR4-186). This is a property of the synthetic generator, not of the claims
-- contract: the product's converter still refuses a period that ends before it starts.
-- * Only CHARGE rows set a claim's period (payment rows can carry an accounting date), so the
--   reversed rule applies to CHARGE rows; reversed rows of other types are left as written and
--   bound nowhere (on the 1,000-patient tier: 12 CHARGE, 17 PAYMENT, 11 TRANSFERIN, 11 TRANSFEROUT).
-- * The placeholder applies to every row type.
-- * The comparison is over the first ten characters as text (YYYY-MM-DD of Synthea's
--   YYYY-MM-DDThh:mm:ssZ); it assumes that format. The header check covers columns, not formats.
-- * A claim with one reversed and one valid charge end keeps the valid end (max ignores NULL).
-- The counts (of CLAIMS) are derived independently from the source rows by rt_b.derive_expected.
-- Measured: 42-patient cohort - 270 charge rows with the placeholder, none reversed;
-- 1,000-patient tier (2026-12-23) - 12 claims with a reversed charge end.
CREATE OR REPLACE VIEW synthea_charge_end AS
SELECT
    ID                                           AS transaction_id,
    CASE WHEN substr(TODATE, 1, 10) = '1970-01-01'
               OR (TYPE = 'CHARGE' AND TODATE IS NOT NULL
                   AND substr(TODATE, 1, 10) < substr(FROMDATE, 1, 10))
         THEN NULL ELSE substr(TODATE, 1, 10) END AS to_date
FROM synthea_claims_transactions;

CREATE OR REPLACE VIEW synthea_line AS
SELECT
    t.CLAIMID                                   AS claim_id,
    t.ID                                        AS transaction_id,
    t.TYPE                                      AS tx_type,
    TRY_CAST(t.AMOUNT AS DECIMAL(18, 2))        AS amount,
    TRY_CAST(t.UNITAMOUNT AS DECIMAL(18, 4))
        * TRY_CAST(t.UNITS AS DECIMAL(18, 4))   AS unit_amount,
    t.METHOD                                    AS method,
    t.PROCEDURECODE                             AS code,
    t.MODIFIER1                                 AS modifier1,
    t.MODIFIER2                                 AS modifier2,
    substr(t.FROMDATE, 1, 10)                   AS from_date,
    ce.to_date                                  AS to_date,
    TRY_CAST(t.UNITS AS DECIMAL(18, 4))         AS units,
    t.APPOINTMENTID                             AS encounter_id,
    e.ENCOUNTERCLASS                            AS encounter_class,
    -- A line is a pharmacy line when the same encounter and the same code appear in
    -- medications.csv (RxNorm). Joining on encounter AND code keeps a code that is
    -- merely shaped like an RxNorm code from being treated as a drug.
    m.CODE IS NOT NULL                          AS is_medication,
    i.CODE IS NOT NULL                          AS is_immunization
FROM synthea_claims_transactions AS t
LEFT JOIN synthea_charge_end AS ce ON ce.transaction_id = t.ID
LEFT JOIN synthea_encounters AS e ON e.Id = t.APPOINTMENTID
-- The lookups are joined on DISTINCT keys: medications.csv and immunizations.csv
-- can repeat an (encounter, code) pair, and a repeating join would emit the same
-- source line twice (120 duplicated lines on the cohort before this rule).
LEFT JOIN (SELECT DISTINCT ENCOUNTER, CODE FROM synthea_medications) AS m
    ON m.ENCOUNTER = t.APPOINTMENTID AND m.CODE = t.PROCEDURECODE
LEFT JOIN (SELECT DISTINCT ENCOUNTER, CODE FROM synthea_immunizations) AS i
    ON i.ENCOUNTER = t.APPOINTMENTID AND i.CODE = t.PROCEDURECODE
WHERE t.TYPE = 'CHARGE';

-- Claim type is not exported as a field (HEALTHCARECLAIMTYPEID1/2 is a payer
-- sequence: both of its values occur under every FHIR claim type). It is derived:
--   pharmacy      every charged line of the claim is a medication line
--   institutional the encounter class is inpatient, emergency, hospice or virtual
--   professional  everything else
CREATE OR REPLACE VIEW synthea_claim_type AS
SELECT
    claim_id,
    CASE
        WHEN bool_and(is_medication) THEN 'pharmacy'
        WHEN min(encounter_class) IN ('inpatient', 'emergency', 'hospice', 'virtual')
            THEN 'institutional'
        ELSE 'professional'
    END AS claim_type
FROM synthea_line
GROUP BY claim_id;

-- Amounts are derived from the ledger, never taken from a single column. Where the
-- money sits depends on the row type (measured on the cohort):
--   CHARGE       AMOUNT      = UNITAMOUNT * UNITS (3,313 / 3,313 rows)
--   PAYMENT      AMOUNT is NULL; the value is PAYMENTS; OUTSTANDING is the balance
--   TRANSFERIN   TRANSFERS   (AMOUNT carries the same figure)
--   TRANSFEROUT  TRANSFERS   (AMOUNT is NULL)
--   submitted = charges + transfers in - transfers out (a transfer out of one claim
--               is a transfer into another; summing every row would double count)
--   paid      = payment rows
--   patient   = payment rows whose METHOD is COPAY
-- Cohort check: sum of charges = sum of payments = 1,207,129.43.
CREATE OR REPLACE VIEW synthea_claim_amount AS
SELECT
    CLAIMID AS claim_id,
    sum(CASE WHEN TYPE IN ('CHARGE', 'TRANSFERIN') THEN TRY_CAST(coalesce(AMOUNT, TRANSFERS) AS DECIMAL(18, 2))
             WHEN TYPE = 'TRANSFEROUT' THEN -TRY_CAST(TRANSFERS AS DECIMAL(18, 2))
             ELSE 0 END)                        AS total_submitted,
    sum(CASE WHEN TYPE = 'PAYMENT' THEN TRY_CAST(PAYMENTS AS DECIMAL(18, 2))
             ELSE 0 END)                        AS total_paid,
    sum(CASE WHEN TYPE = 'PAYMENT' AND METHOD = 'COPAY'
             THEN TRY_CAST(PAYMENTS AS DECIMAL(18, 2)) ELSE 0 END)
                                                AS patient_paid,
    -- The service period is taken from charge rows only: payment rows can carry an
    -- accounting date earlier than the first service date.
    min(CASE WHEN TYPE = 'CHARGE' THEN substr(FROMDATE, 1, 10) END)  AS from_date,
    -- Gross charges before any transfer leg. Not bound in the mapping; the
    -- reconciliation report compares the generated FHIR Claim.total against both.
    sum(CASE WHEN TYPE = 'CHARGE' THEN TRY_CAST(AMOUNT AS DECIMAL(18, 2))
             ELSE 0 END)                        AS total_gross,
    -- The claim's end is the latest charge end that states one; a charge that states none
    -- (placeholder, or TODATE preceding FROMDATE) contributes nothing. The rule lives in
    -- synthea_charge_end.
    max(CASE WHEN TYPE = 'CHARGE' THEN ce.to_date END) AS through_date,
FROM synthea_claims_transactions AS t
LEFT JOIN synthea_charge_end AS ce ON ce.transaction_id = t.ID
GROUP BY CLAIMID;

-- The insurance id on the claim matches payer_transitions.MEMBERID for only a
-- share of claims (108 / 1,556 on the cohort), so the payer of a claim is
-- resolved by patient and service date against the coverage periods instead.
CREATE OR REPLACE VIEW synthea_claim_payer AS
SELECT
    c.Id AS claim_id,
    pt.PAYER AS payer_id,
    pt.MEMBERID AS plan_id
FROM synthea_claims AS c
LEFT JOIN synthea_claim_amount AS am ON am.claim_id = c.Id
LEFT JOIN synthea_payer_transitions AS pt
    ON pt.PATIENT = c.PATIENTID
   AND am.from_date >= substr(pt.START_DATE, 1, 10)
   AND am.from_date <= substr(pt.END_DATE, 1, 10)
QUALIFY row_number() OVER (PARTITION BY c.Id ORDER BY pt.START_DATE DESC) = 1;

CREATE OR REPLACE VIEW synthea_contract_beneficiary AS
SELECT
    Id                          AS beneficiary_id,
    substr(BIRTHDATE, 1, 10)    AS birth_date,
    GENDER                      AS gender,
    NULLIF(substr(DEATHDATE, 1, 10), '') AS death_date
FROM synthea_patients;

CREATE OR REPLACE VIEW synthea_contract_eligibility AS
SELECT
    pt.PATIENT                  AS beneficiary_id,
    pt.MEMBERID                 AS plan_id,
    pt.PAYER                    AS payer_id,
    p.NAME                      AS payer_name,
    substr(pt.START_DATE, 1, 10) AS start_date,
    substr(pt.END_DATE, 1, 10)  AS end_date
FROM synthea_payer_transitions AS pt
LEFT JOIN synthea_payers AS p ON p.Id = pt.PAYER
-- A coverage period without a member id cannot be represented (plan_id is
-- required by the contract). Those rows are excluded here and COUNTED by
-- rt_b.reconcile as rejected, so they are accounted for rather than lost.
WHERE pt.MEMBERID IS NOT NULL AND pt.MEMBERID <> '';

CREATE OR REPLACE VIEW synthea_contract_payer AS
SELECT Id AS payer_id, NAME AS name FROM synthea_payers;

CREATE OR REPLACE VIEW synthea_contract_medical_header AS
SELECT
    c.Id                                        AS claim_id,
    '0'                                         AS claim_version,
    c.PATIENTID                                 AS beneficiary_id,
    ct.claim_type,
    am.from_date,
    am.through_date,
    cp.payer_id,
    cp.plan_id,
    'USD'                                       AS currency,
    am.total_submitted,
    am.total_paid,
    am.patient_paid
FROM synthea_claims AS c
LEFT JOIN synthea_claim_type AS ct ON ct.claim_id = c.Id
LEFT JOIN synthea_claim_amount AS am ON am.claim_id = c.Id
LEFT JOIN synthea_claim_payer AS cp ON cp.claim_id = c.Id;

-- Line number: a stable ordinal within the claim. Synthea gives no line number.
CREATE OR REPLACE VIEW synthea_contract_medical_line AS
SELECT
    claim_id,
    '0'                                         AS claim_version,
    row_number() OVER (PARTITION BY claim_id ORDER BY from_date, transaction_id)
                                                AS line_number,
    code,
    CASE
        WHEN is_medication   THEN 'rxnorm'
        WHEN is_immunization THEN 'cvx'
        WHEN regexp_matches(code, '^[A-Z][0-9]{4}$') THEN 'hcpcs'
        ELSE 'cpt'
    END                                         AS code_system,
    NULLIF(concat_ws(',', modifier1, modifier2), '') AS modifiers,
    from_date                                   AS service_date,
    units                                       AS quantity,
    amount                                      AS charged_amount
FROM synthea_line;

CREATE OR REPLACE VIEW synthea_contract_diagnosis AS
SELECT
    claim_id,
    '0'                                         AS claim_version,
    seq                                         AS sequence,
    code,
    'snomed-ct'                                 AS code_system,
    CASE WHEN seq = 1 THEN 'principal' ELSE 'secondary' END AS diagnosis_type
FROM (
    SELECT Id AS claim_id, DIAGNOSIS1 AS code, 1 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS2 AS code, 2 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS3 AS code, 3 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS4 AS code, 4 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS5 AS code, 5 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS6 AS code, 6 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS7 AS code, 7 AS seq FROM synthea_claims    UNION ALL
    SELECT Id AS claim_id, DIAGNOSIS8 AS code, 8 AS seq FROM synthea_claims
)
WHERE code IS NOT NULL AND code <> '';

-- Not produced from Synthea v4 CSV, by design (see README.md, "Unsupported fields"):
--   place_of_service  PLACEOFSERVICE is an internal identifier, not a place-of-service code
--   procedure        claims.csv PROCEDURE1..6 is empty on every row of the cohort
--   pharmacy_claim   no NDC exists in the CSV export (medications.csv carries RxNorm)
--   provider         providers.csv has no NPI
-- place_of_service: claims_transactions.PLACEOFSERVICE is an internal Synthea
--   identifier (a UUID on the cohort), not a place-of-service code, so it is not
--   bound to the CMS-coded contract field.
