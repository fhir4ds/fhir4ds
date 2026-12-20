# fhir4ds.claims — working notes

Working rules for editing the `fhir4ds/claims` package. Overview:
[README.md](README.md). Design:
`fhir4ds-private/docs/architecture/plans/FEATURE_CLAIMS_TO_FHIR_INGESTION.md` (AMUX-314).

## Rules to keep

- `contract.py`, `mapping.py`, `identity.py`, `lifecycle.py`, `convert.py`,
  `report.py` are pure: no duckdb, no I/O, no network — pinned by
  `tests/test_import_isolation.py`. `sources.py`/`preflight.py` receive a
  connection; only `cli.py` constructs one (lazily inside `run()`).
- Resource ids come from the identity tuple only (mapping, source system, kind,
  business key, version discriminator). Content changes under the same tuple
  update in place via the loader's delete-before-insert; provenance records
  every contributing delivery.
- Conversion invents nothing: values are copied, translated via explicit config
  tables, or reported as `dataAbsentReason`/findings. Cancelled EOBs deviate
  from the CARIN `status` constraint on purpose and are flagged in the coverage
  report — do not "fix" this by dropping cancellations.
- NDJSON output is deterministic: fixed type order (Patient, Coverage,
  Organization, Practitioner, ExplanationOfBenefit), ids sorted within type, no
  run timestamps in resources. Two runs must be byte-identical.
- `convert` materializes NDJSON before loading; output perms 0600/0700.
- SQL safety: identifiers via `quote_identifier`, paths/connection strings via
  `quote_sql_literal`; mapping configs carry no raw SQL. The Postgres provider
  attaches as `fhir4ds_claims_pg` and raises on a conflicting existing
  attachment.
- Contract changes within a version are additive only; breaking changes bump
  `CONTRACT_VERSION` and mappings must declare it (preflight enforces).
- `normalize_rows` canonicalizes types per contract field type — CSV/Parquet/
  DuckDB/Postgres must yield identical rows (test pins this).

## Traps

- `read_csv_auto` types columns (ints, floats, NULLs); never compare raw fetch
  results across source kinds — normalize first.
- Amounts are canonicalized via `Decimal.normalize()` ("250.00" → "2.5E+2" is
  the Decimal string form; the converter parses to float for FHIR Money).
- `claim_type` values must have both a coding and a profile binding
  (professional/institutional/pharmacy) or preflight/conversion flags them;
  pharmacy claims imply the pharmacy profile when unbound.
- The loader's `patient_ref` comes from EOB `subject`; claims EOBs reference
  patients via `patient` — verified handled by the loader's candidate order.

## Tests

```
python3 -m pytest fhir4ds/claims -q
```

`test_postgres_docker.py` needs Docker (skips otherwise; disable with
`FHIR4DS_CLAIMS_PG_TEST=0`).
