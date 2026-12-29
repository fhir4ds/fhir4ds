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
[CARIN Blue Button](https://hl7.org/fhir/us/carin-bb/STU2.2/) profiles. The
resulting resources can be queried with CQL, ViewDefinition and FHIRPath. For
clinical measures, check that their required resource types and clinical
evidence are present in the combined dataset.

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
3. **Preflight diagnostics** check the normalized input before conversion:
   grain violations, null required fields, orphan claim children, ambiguous
   version relationships and unmapped claim types become reviewable findings.
   Missing source tables or bound columns and malformed values are errors.
4. **Deterministic conversion** copies codes, dates, sequences and amounts —
   nothing is invented. Missing values become `dataAbsentReason` or findings.
   Repeated deliveries, claim adjustments and cancellations keep stable resource
   identities, source-record provenance and an active-claim-state review
   table. Two fresh conversions over the same input are byte-identical.
5. **Land it your way**: NDJSON by resource type (with `0600` permissions — claims
   are PHI), or load directly through fhir4ds's existing FHIR loader.

## Quick start

```bash
# Diagnose a mapped feed before converting
fhir4ds claims preflight my-claims-feed.json

# Convert to FHIR R4 NDJSON (loader/JSON validation and mapping diagnostics)
fhir4ds claims convert my-claims-feed.json --out ndjson/

# ... or load straight into DuckDB and review the active claim state
fhir4ds claims convert my-claims-feed.json --out ndjson/ --load --db claims.db
fhir4ds claims status --db claims.db
```

For a DuckDB source, pass `--db` to preflight or convert to open the database
containing the source tables. When `--load` writes claims to a database, its
file and WAL permissions are restricted to the owner (0600).

A CCLF-shaped example mapping ships at `fhir4ds/claims/examples/cclf.json` —
copy it, point the `source.tables` paths at your files, and adjust the column
bindings. It expects normalized, related claim records. For raw CMS CCLF
deliveries, prepare the claims and their related records and resolve the
business claim key and revision order using the file-specific rules in the
[CMS CCLF Information Packet](https://www.cms.gov/files/document/cclf-information-packet.pdf),
sections 5.1–5.2, before configuring the mapping.

Give each delivery its own `delivery_id` while keeping `mapping_id` and
`source_system` stable across deliveries from the same feed. The loaded
`resources` table retains historical claim versions. To query the latest
non-cancelled version of each claim, use the active-state review table:

```sql
SELECT r.*
FROM resources AS r
JOIN claims_active_state AS s ON s.resource_id = r.id
WHERE r.resourceType = 'ExplanationOfBenefit' AND s.status = 'active';
```

For databases populated by the initial claims implementation, replay the
available source deliveries into a new database to rebuild version-specific
relationships and coverage identities. The converter detects legacy claim state
before adding new deliveries.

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
      "beneficiary_id": "MEMBER_ID", "claim_type": {"literal": "professional"},
      "total_submitted": "BILLED_AMT"
    },
    "medical_line": {"claim_id": "CLM_NBR", "claim_version": "CLM_VRSN", "line_number": "LINE", "code": "CPT"}
  }
}
```

Use `"type": "parquet"`, `"duckdb"` or `"postgres"` to read the same logical
tables from Parquet files, DuckDB tables, or a Postgres database (attached
through DuckDB's postgres extension). Claim-type values map to the
professional/institutional/pharmacy profiles through `claim_type_codings` and
`claim_type_bindings`. A binding can also supply a constant via `{"literal": ...}`.
Bind `claim_version` on lines, diagnoses and procedures when a delivery contains
several versions of a claim. A source with one unambiguous claim version may
leave the child version unbound. Adjustments and cancellations require an
explicit numeric revision. Equivalent numeric spellings identify the same
revision.

Use `lifecycle_rules` to specify how the source represents adjustments,
cancellations and final-action flags, and `gender_codes` to translate
source-specific gender codes to FHIR administrative gender codes. See the
package mapping contract for supported fields. CSV values are read as text,
then converted according to the field types in the contract. Preserve code and
identifier columns as strings in database and Parquet sources.

## What conversion preserves

- Codings with their systems (and versions, when the mapping supplies them —
  the seam for terminology enrichment).
- Claim header-to-line relationships, diagnosis and procedure sequences.
- Monetary amounts and service dates, verbatim.
- Every resource carries a provenance extension: source system, mapping id and
  version, contract version, delivery id, and the source record ids that
  contributed.

## Honest limits (v0)

- The **coverage report** describes mapped elements and gaps relative to the
  CARIN target profile. Full IG validation is a separate step. The target profile
  is recorded as mapping metadata. Cancelled claims carry `status = cancelled`,
  which the CARIN profiles constrain; the deviation is reported.
- No cost analytics, reimbursement optimization, or automatic creation of
  clinical resources from billing records — the boundary between adjudicated
  billing evidence and clinical observations is preserved.

## Learn more

- Package docs: `fhir4ds/claims/README.md`
- For claims that are *already* FHIR, see the [CMS BCDA connector](/docs/integrations/cms-bcda/)
  — both land through the same loader, so clinical and claims data can be
  analyzed together.
