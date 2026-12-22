# fhir4ds.claims — claims-to-FHIR mapping and ingestion (AMUX-314)

Bring a tabular claims feed — CSV files, Parquet files, DuckDB tables, Postgres
tables, or any source that plugs into the `TableProvider` protocol — through a
declarative mapping into FHIR R4 resources (`ExplanationOfBenefit` principal, plus
`Patient`, `Coverage`, `Organization`, `Practitioner`), targeting the CARIN Blue
Button profiles, then write NDJSON and optionally load it through the existing
`FHIRDataLoader`.

Design: `fhir4ds-private/docs/architecture/plans/FEATURE_CLAIMS_TO_FHIR_INGESTION.md`.

## Workflow

```bash
fhir4ds claims preflight  my-feed.json      # diagnostics before anything moves
fhir4ds claims convert    my-feed.json --out ndjson/
fhir4ds claims convert    my-feed.json --out ndjson/ --load --db claims.db
fhir4ds claims status --db claims.db                  # active claim state review
```

`convert` always writes NDJSON first (audit trail / reproducibility unit) and loads
afterwards; there is no in-memory-only load. Output files are `0600` in a `0700`
directory (claims data is PHI).

Each delivery has a unique `delivery_id`; retain the same `mapping_id` and
`source_system` for a feed. The database preserves claim versions and a
namespaced `claims_active_state` table for latest-version review. Join
`resources.id` to `claims_active_state.resource_id` and filter the state to
`active` for analytics over current, non-cancelled claims. Historical resource
versions remain individually queryable. Rebuild databases populated by the
initial implementation by replaying the retained source deliveries, since
earlier conversions discarded some version and coverage detail.

Each re-delivery of an existing version is a complete replacement. A mapped
empty child table can remove evidence, but the loader refuses overlapping
versions that omit tables and would discard previously supplied evidence.
Provide the complete claim version in that case. Eligibility-only mappings
are accepted; a later claim-only conversion does not automatically reconstruct
eligibility from historical FHIR Coverage resources. Supply relevant eligibility
rows with claims to establish those links.

The next `convert --load` reconstructs active state from generated EOBs already
in the database, including independently loaded NDJSON. `status` reports an error
if the materialized state is stale. This reconciliation scans generated EOBs;
it is a correctness-first implementation.

A failed publication restores the previous output files on recoverable errors.
If publication is interrupted or restoration cannot finish, the private
`.claims-publication` directory prevents a new publication. Inspect retained
backups, database state and the prior report before recovering the directory.
The database and filesystem are separate stores and a process crash can require
manual recovery.

Use `hcpcs` or `hcpcs-level-ii` for CMS HCPCS Level II. Use `cpt` for CPT;
configure `code_systems` for other source conventions. Explicit
`inpatient-institutional` and `outpatient-institutional` claim type bindings
select their CARIN targets. The legacy `institutional` binding selects the
inpatient target with an advisory finding; a target alone does not establish
profile conformance. Payer master names take precedence; conflicting eligibility
names without an authoritative name produce a finding and leave the name absent.

## Pieces

- `contract.py` — the versioned common tabular claims contract (logical tables,
  field types, grains). Single source of truth; nothing downstream sees a
  source-specific column name.
- `mapping.py` — `MappingConfig` (JSON always; YAML when `pyyaml` is installed —
  typed error otherwise), bindings, and `normalize_rows` with canonical type
  coercion so every source kind yields identical rows.
- `sources.py` — `TableProvider` protocol + `FileProvider` (CSV/Parquet),
  `DuckDBProvider`, `PostgresProvider` (ATTACH via DuckDB's postgres extension,
  dedicated attachment name `fhir4ds_claims_pg`, typed conflict error).
- `preflight.py` — diagnostics over normalized source rows (missing source tables
  or columns = typed error; grain, required-field, claim-version and claim-type
  issues = findings).
- `identity.py` — digest resource ids over the identity tuple ONLY
  `(mapping_id, source_system, kind, business_key, version_discriminator)`.
- `lifecycle.py` — version discriminator, cancellation status, active-state
  reduction. Cancelled EOBs are knowingly outside the CARIN `status` constraint
  and are flagged in the coverage report.
- `registry.py` + `resources/cbb_registry.json` — the CARIN BB profile canonicals,
  the claim-type codings and the contract column -> code-system table, packaged as data
  and validated at import; a mapping configuration overrides them.
- `convert.py` — deterministic conversion; fixed resource order; provenance
  extension (source system, mapping, contract version, delivery, record ids);
  coverage report; findings — never invented facts.
- `report.py` — `Finding` (stable digest id, opportunity-1 shape), preflight and
  conversion reports.
- `examples/cclf.json` — CCLF-shaped example mapping (paths are placeholders).

When a delivery contains several versions of a medical claim, bind
`claim_version` in the child tables as well as the header. An unversioned child
is usable when the parent version is unambiguous. Adjustments and cancellations
require an explicit numeric revision, and equivalent numeric spellings share
one canonical version. `Coverage` keeps the plan and
eligibility period supplied by the source. Missing information, ambiguous
relationships and CARIN profile coverage gaps are reviewable diagnostics.
Use `lifecycle_rules` to configure source-specific lifecycle flags and
`gender_codes` for source-to-FHIR administrative gender mappings. Read CSV
identifiers as text and retain string types for code and identifier columns in
database and Parquet sources.

## Adding a source kind

Implement `TableProvider` (`relation_sql(table)`, `tables()`) and register it in
`provider_from_spec`. No FHIR-layer change is needed.

## Tests

```
python3 -m pytest fhir4ds/claims -q
```

`tests/test_postgres_docker.py` spins up a throwaway `postgres:16-alpine` container
(Joel, 2026-12-19); it skips when Docker is unavailable or
`FHIR4DS_CLAIMS_PG_TEST=0`.
