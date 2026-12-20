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
fhir4ds claims preflight  --mapping my-feed.json      # diagnostics before anything moves
fhir4ds claims convert    --mapping my-feed.json --out ndjson/
fhir4ds claims convert    --mapping my-feed.json --out ndjson/ --load --db claims.db
fhir4ds claims status --db claims.db                  # active claim state review
```

`convert` always writes NDJSON first (audit trail / reproducibility unit) and loads
afterwards; there is no in-memory-only load. Output files are `0600` in a `0700`
directory (claims data is PHI).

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
- `preflight.py` — SQL diagnostics (missing columns = typed error; grain
  violations, required-field nulls, orphan lines, unmapped claim types = findings).
- `identity.py` — digest resource ids over the identity tuple ONLY
  `(mapping_id, source_system, kind, business_key, version_discriminator)`.
- `lifecycle.py` — version discriminator, cancellation status, active-state
  reduction. Cancelled EOBs are knowingly outside the CARIN `status` constraint
  and are flagged in the coverage report.
- `convert.py` — deterministic conversion; fixed resource order; provenance
  extension (source system, mapping, contract version, delivery, record ids);
  coverage report; findings — never invented facts.
- `report.py` — `Finding` (stable digest id, opportunity-1 shape), preflight and
  conversion reports.
- `examples/cclf.json` — CCLF-shaped example mapping (paths are placeholders).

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
