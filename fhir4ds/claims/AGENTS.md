# fhir4ds.claims — working notes

Working rules for editing the `fhir4ds/claims` package. Overview:
[README.md](README.md), [architecture](../../docs/architecture/fhir4ds__claims.md). Design:
`fhir4ds-private/docs/architecture/plans/FEATURE_CLAIMS_TO_FHIR_INGESTION.md` (AMUX-314).

## Rules to keep

- `contract.py`, `mapping.py`, `identity.py`, `lifecycle.py`, `registry.py`,
  `convert.py`, `report.py` are pure except for `mapping.load_mapping_file`: no DuckDB or
  network — pinned by `tests/test_import_isolation.py`.
- Implementation-guide knowledge is data, not code: the CARIN BB profile canonicals, the
  claim-type codings and the contract column -> code-system table live in
  `resources/cbb_registry.json` and are read through `registry.py` (WP-66). Never add such
  a literal to `convert.py` again; a mapping configuration always wins over the registry.
  The file is hand-maintained, not generated — `tests/test_registry.py` holds independently
  authored copies of its values as the drift guard; if generation is ever introduced, add a
  staleness check there first. `sources.py`/`preflight.py` receive a
  connection; only `cli.py` constructs one (lazily inside `run()`).
- Resource ids come from the identity tuple only (mapping, source system, kind,
  business key, version discriminator). Separate medical and pharmacy claim
  identities. Content changes under the same tuple update in place via the
  loader's delete-before-insert; preserve contributing delivery provenance.
- Associate medical children by effective claim version. An unversioned child
  must have an unambiguous parent; do not send the same evidence to every version.
- Coverage identity includes the eligibility plan and period grain. Select a
  coverage only when supported by the claim and eligibility evidence.
- Conversion invents nothing: values are copied, translated via explicit config
  tables, or reported as `dataAbsentReason`/findings. Cancelled EOBs deviate
  from the CARIN `status` constraint on purpose and are flagged in the coverage
  report — do not "fix" this by dropping cancellations.
- NDJSON output is deterministic: fixed type order (Patient, Coverage,
  Organization, Practitioner, ExplanationOfBenefit), ids sorted within type, no
  run timestamps in resources. Two runs must be byte-identical.
- `convert` materializes NDJSON before loading; output perms 0600/0700. Load
  the current output manifest only. Persist resources, accumulated provenance
  and namespaced latest-claim state together in one database transaction.
- Complete replacement of an existing claim version must not silently discard
  previously supplied evidence due to omitted child/eligibility/provider tables.
  Reject incomplete overlapping deliveries; mapped empty child tables remain
  authoritative. Independent eligibility deliveries are valid.
- Reconcile materialized claim state against generated EOBs at each load, and
  refuse stale state in `status`. Publication backups protect old output on
  recoverable failures; a retained publication lock requires recovery inspection.
- HCPCS Level II uses the CMS release code set URI. Explicit institutional setting
  bindings are supported. Eligibility-derived conflicting payer names produce a
  finding; payer master takes precedence. A Postgres provider owns one connection
  until detached.
- SQL safety: identifiers via `quote_identifier`, paths/connection strings via
  `quote_sql_literal`; mapping configs carry no raw SQL. The Postgres provider
  attaches as `fhir4ds_claims_pg` and raises on a conflicting existing
  attachment.
- Contract changes within a version are additive only; breaking changes bump
  `CONTRACT_VERSION` and mappings must declare it (preflight enforces).
- `normalize_rows` canonicalizes types per contract field type — CSV/Parquet/
  DuckDB/Postgres must yield equivalent rows. Preflight checks the same normalized
  rows that conversion consumes; fail on missing mappings and malformed values.

## Traps

- Read CSV columns as strings, preserving identifier and code spelling before
  contract normalization. A database column already stored as numeric has lost
  its original code spelling.
- The operations `validate_resource` verdict distinguishes envelope success
  (`ok`) from resource validity (`valid`). Check both and serialize with strict
  JSON numeric handling. Loader validation covers resource identity and JSON
  serialization. CARIN profile coverage is mapping metadata and requires
  separate IG validation for a conformance assertion.
- `claim_type` values must have both a coding and a profile binding
  (professional/institutional/pharmacy) or preflight/conversion flags them;
  pharmacy claims imply the pharmacy profile when unbound.
- EOB patients are referenced through `patient`. Keep the loader's
  `patient_ref` extraction integration tests green.

## Tests

```
python3 -m pytest fhir4ds/claims -q
```

`test_postgres_docker.py` needs Docker (skips otherwise; disable with
`FHIR4DS_CLAIMS_PG_TEST=0`).

## v0.0.31 rules

- Exit codes follow the CLI table: invalid command-line/config input (a missing or
  malformed mapping, a bad policy, a missing database, an output that aliases an input)
  exits `2`; a completed run with a CRITICAL or HIGH finding, a stale state or an
  I/O failure exits `1` (MEDIUM and LOW findings exit `0` and are only reported);
  (`fhir4ds/cli/exit_codes.py::exit_code_for`, shared with every package CLI;
  `cli.py` returns 1 on `severity in ("CRITICAL", "HIGH")`).
- `sources.py` keeps the engine's reason for a relation that cannot be read
  (`PreflightError ... from exc`, the class and first line in the message); only the
  Postgres provider's errors stay redacted. A quoted location may not contain a quote.
- One defect, one rule id: `contract.py::PERIOD_REVERSED_RULE` and
  `PERIOD_START_MISSING_RULE` are the only spellings (preflight and convert).
  `billablePeriod.start` is 1..1 MS in every CARIN BB EOB profile: an end without a
  start is a HIGH finding.
- A publication rollback goes through `fhir4ds.enrichment.publish.rollback_publication`:
  every restore is attempted; when one fails the backups, the `pending` marker and the
  lock directory stay for the next run's recovery.

## v0.0.33 rules

- `billablePeriod.start` is required on EVERY claim: a medical header with no
  `from_date` (with or without `through_date`) and a pharmacy claim with no
  `fill_date` are the one HIGH finding `claims.period-start-missing`
  (`convert.py::_period`, `start_required`); the EOB is still produced, without a
  `billablePeriod`, and the run exits 1.
- An authored number (a string from a feed) must be in decimal lexical form
  (`mapping.py::_NUMBER_TEXT`): `1_250`, `1e2` fail like `1,250.00` with a
  `MappingError`; an engine number (int, float, `Decimal` from a warehouse column)
  is taken as the engine's value.
- `diagnosis_type` codings come from the registry (`DEFAULT_DIAGNOSIS_TYPES`):
  `principal` = `ex-diagnosistype#principal`, `secondary` / `other` =
  `C4BBClaimDiagnosisType`; any other value stays source text.
- An NPI that is not ten digits is carried as authored and reported as the MEDIUM
  finding `claims.invalid-npi` (`contract.py::NPI_INVALID_RULE`), one per field.
