---
id: claims-ingestion
title: Claims-to-FHIR Ingestion
sidebar_label: Claims Ingestion
description: "Map tabular claims data — CSV, Parquet, DuckDB or Postgres tables — into CARIN-targeted FHIR R4 with a declarative mapping, deterministic conversion, reviewable diagnostics, and optional direct load into fhir4ds."
---

# Claims-to-FHIR Mapping and Ingestion

Most claims data never starts as FHIR. It lives in CCLF files, payer exports, or
warehouse tables. The `fhir4ds claims` command turns those **tabular claims feeds
into FHIR R4 resources** — `ExplanationOfBenefit` as the principal resource, plus
`Patient`, `Coverage`, `Organization` and `Practitioner`, targeting the
[CARIN Blue Button](https://hl7.org/fhir/us/carin-bb/STU2.2/) profiles — so every
CQL measure, ViewDefinition and FHIRPath query you already have runs over claims
data unchanged.

| | |
|---|---|
| **Input sources** | CSV files, Parquet files, DuckDB tables, Postgres tables, any `TableProvider` |
| **Output** | `ExplanationOfBenefit`, `Patient`, `Coverage`, `Organization`, `Practitioner` (NDJSON, or loaded directly) |
| **Profiles** | CARIN Blue Button professional / institutional / pharmacy, with an honest per-run coverage report |
| **Mapping** | Declarative JSON (YAML when `pyyaml` is installed); CCLF-shaped example ships in the package |

## How it works

1. **One common tabular contract.** Your feed maps onto a versioned set of logical
   tables — beneficiary, eligibility, medical claim headers and lines, diagnoses,
   procedures, pharmacy claims, providers, payers — with declared grains and
   required fields.
2. **A declarative mapping config** binds your source columns to the contract
   fields. The same FHIR generation runs for every source kind; adding a feed
   means writing a mapping, not code.
3. **Preflight diagnostics** run before anything moves: grain violations, null
   required fields, orphan claim lines and unmapped claim types become reviewable
   findings; a feed without its bound columns fails fast with a typed error.
4. **Deterministic conversion** copies codes, dates, sequences and amounts —
   nothing is invented. Missing values become `dataAbsentReason` or findings.
   Repeated deliveries, claim adjustments and cancellations keep stable resource
   identities, full source-record provenance and an active-claim-state review
   table. Two runs over the same input are byte-identical.
5. **Land it your way**: NDJSON by resource type (with `0600` permissions — claims
   are PHI), or load directly through fhir4ds's existing FHIR loader.

## Quick start

```bash
# Diagnose a mapped feed before converting
fhir4ds claims preflight --mapping my-claims-feed.json

# Convert to FHIR R4 NDJSON (validated against the FHIR schema)
fhir4ds claims convert --mapping my-claims-feed.json --out ndjson/

# ... or load straight into DuckDB and review the active claim state
fhir4ds claims convert --mapping my-claims-feed.json --out ndjson/ --load --db claims.db
fhir4ds claims status --db claims.db
```

A CCLF-shaped example mapping ships at `fhir4ds/claims/examples/cclf.json` —
copy it, point the `source.tables` paths at your files, and adjust the column
bindings.

## Mapping config sketch

```json
{
  "mapping_id": "my-payer-feed",
  "source_system": "payer-x",
  "contract_version": "0.1",
  "source": {
    "type": "csv",
    "tables": {
      "beneficiary": "beneficiary.csv",
      "medical_header": "claims.csv",
      "medical_line": "lines.csv"
    }
  },
  "tables": {
    "beneficiary": {"beneficiary_id": "MEMBER_ID", "birth_date": "DOB"},
    "medical_header": {
      "claim_id": "CLM_NBR", "claim_version": "CLM_VRSN",
      "beneficiary_id": "MEMBER_ID", "claim_type": "72",
      "total_submitted": "BILLED_AMT"
    },
    "medical_line": {"claim_id": "CLM_NBR", "line_number": "LINE", "code": "CPT"}
  }
}
```

Use `"type": "parquet"`, `"duckdb"` or `"postgres"` to read the same logical
tables from Parquet files, DuckDB tables, or a Postgres database (attached
through DuckDB's postgres extension). Claim-type values map to the
professional/institutional/pharmacy profiles through `claim_type_codings` and
`claim_type_bindings`.

## What conversion preserves

- Codings with their systems (and versions, when the mapping supplies them —
  the seam for terminology enrichment).
- Claim header-to-line relationships, diagnosis and procedure sequences.
- Monetary amounts and service dates, verbatim.
- Every resource carries a provenance extension: source system, mapping id and
  version, contract version, delivery id, and the source record ids that
  contributed.

## Honest limits (v0)

- CARIN conformance is a **coverage report**, not a full IG validation —
  unavailable profile elements and validation failures are reported, never
  silently dropped. Cancelled claims carry `status = cancelled`, which the CARIN
  profiles deliberately constrain; the deviation is flagged per resource.
- No cost analytics, reimbursement optimization, or automatic creation of
  clinical resources from billing records — the boundary between adjudicated
  billing evidence and clinical observations is preserved.

## Learn more

- Package docs: `fhir4ds/claims/README.md`
- For claims that are *already* FHIR, see the [CMS BCDA connector](/docs/integrations/cms-bcda/)
  — both land through the same loader, so clinical and claims data can be
  analyzed together.
