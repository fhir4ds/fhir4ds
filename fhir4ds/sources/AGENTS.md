# fhir4ds.sources — Zero-ETL Source Adapters

## Overview

`fhir4ds.sources` provides a unified **SourceAdapter** interface that allows
`fhir4ds` to evaluate CQL measures and FHIRPath queries directly against
external data sources — Parquet files, NDJSON exports, Postgres databases,
Mongo-backed FHIR servers, or CSV files — without copying data into a local
DuckDB file.

## Architecture

Each adapter registers the external source as a DuckDB `resources` **view**
(never a table copy).  The view is schema-validated at registration time so
failures surface immediately, not during measure evaluation.

```
┌────────────────────────────────────────────┐
│  User Code                                 │
│  fhir4ds.create_connection(source=...)     │
│  fhir4ds.attach(con, adapter)              │
└──────────────┬─────────────────────────────┘
               │ calls register(con)
               ▼
┌────────────────────────────────────────────┐
│  SourceAdapter Protocol                    │
│  fhir4ds/sources/base.py                   │
└──────────────┬─────────────────────────────┘
               │ CREATE OR REPLACE VIEW resources AS ...
               ▼
┌────────────────────────────────────────────┐
│  DuckDB 'resources' View                   │
│  Schema: id, resourceType, resource,       │
│           patient_ref                      │
└──────────────┬─────────────────────────────┘
               │
               ▼
┌────────────────────────────────────────────┐
│  CQL / DQM / FHIRPath Engines              │
│  (query the view — no changes needed)      │
└────────────────────────────────────────────┘
```

## Available Adapters

| Adapter | Module | Use Case |
|---------|--------|----------|
| `ExistingTableSource` | `existing.py` | Wrap pre-loaded DuckDB table/view |
| `FileSystemSource` | `filesystem.py` | Parquet / NDJSON / Iceberg (local or cloud) |
| `PostgresSource` | `relational.py` | FHIR JSON stored in Postgres columns |
| `HapiPostgresSource` | `hapi_postgres.py` | HAPI FHIR JPA Server on PostgreSQL |
| `MongoFhirServerSource` | `mongo_fhir.py` | Mongo-backed FHIR servers via DuckDB `mongo_scan` |
| `CSVSource` | `csv.py` | CSV files with user-defined SQL projection |
| `BCDASource` | `bcda/source.py` | CMS BCDA v3 bulk FHIR export (Medicare claims); **materializes**, the others mount

## Schema Contract

Every adapter must produce a view with exactly these columns:

| Column | Type | Description |
|--------|------|-------------|
| `id` | `VARCHAR` | FHIR resource ID |
| `resourceType` | `VARCHAR` | FHIR resource type (e.g. `"Patient"`) |
| `resource` | `JSON` | Complete FHIR resource as JSON |
| `patient_ref` | `VARCHAR` | Patient ID this resource belongs to |

## File Structure

```
fhir4ds/sources/
├── __init__.py       # Exports all adapters and public API
├── base.py           # SourceAdapter Protocol, SchemaValidationError, helpers
├── existing.py       # ExistingTableSource
├── filesystem.py     # FileSystemSource, CloudCredentials
├── relational.py     # PostgresSource, PostgresTableMapping
├── hapi_postgres.py  # HapiPostgresSource, HapiPostgresSchema
├── mongo_fhir.py     # MongoFhirServerSource, MongoFhirServerSchema
├── csv.py            # CSVSource
├── bcda/            # BCDASource — CMS BCDA v3 connector (protocol/ vs source/ split)
└── tests/
    ├── unit/         # Unit tests per adapter
    └── integration/  # End-to-end API tests
```

## Adding a New Adapter

1. Create `fhir4ds/sources/<name>.py`
2. Implement a class with `register(con)` and `unregister(con)` methods
3. Call `validate_schema(con, self.__class__.__name__)` at the end of `register()`
4. Optionally implement `supports_incremental()` and `get_changed_patients()` for delta tracking
5. Register in `fhir4ds/sources/__init__.py` and add to `__all__`
6. Write unit tests covering: happy path, schema validation error, idempotency, unregister safety

## Security Notes

- Release 0.0.8 Domain 6 SKEPTIC verified clean (2026-06-07): source adapter
  SQL safety remained aligned under malicious file paths, cloud secret names,
  and credential values. Keep `.temp/qa/domain6_skeptic_probe.py` and
  `fhir4ds/sources/tests/unit/test_filesystem.py` aligned when changing path,
  secret, credential, or identifier interpolation.
- All user-supplied identifiers must be quoted with `quote_identifier()` before interpolation
- Cloud storage paths are passed to DuckDB's own parser — never used as SQL identifiers
- `resource_type` string literals are escaped by doubling single quotes before interpolation
- Connection strings are passed to DuckDB's `ATTACH` — never interpolated into SQL statements
- Mongo source URIs, database names, collection names, JSON paths, and filter
  documents must be passed as SQL string literals with `quote_sql_literal()`;
  never interpolate them raw into `mongo_scan`.
- Mongo filter documents must be built as Python mappings and serialized with
  `json.dumps`; do not hand-build JSON filter strings.
- Mongo error messages must use redacted connection strings. Keep credential and
  sensitive query parameter redaction tests when changing `mongo_fhir.py`.
- Milestone code review finding (2026-05-20, FIXED): `CSVSource` quotes the
  CSV path with `quote_sql_literal()` before substituting it into
  `read_csv_auto(...)`. Keep the malicious-path regression test covering
  `'); DROP TABLE ...; --` patterns when changing the adapter.

## API Contract Notes

- `CSVSource` validates `path` and `projection_sql` at construction time.
  Invalid argument types must raise `TypeError`, and empty strings must raise
  `ValueError`; do not let bad public constructor inputs fall through to
  internal `AttributeError` during `register()`.
- Release 0.0.8 Domain 8 HISTORIAN fixed the same constructor-boundary leak in
  `FileSystemSource`: validate `path_pattern` and `format` before cloud URI
  checks, SQL literal quoting, or DuckDB registration. Keep
  `fhir4ds/sources/tests/unit/test_filesystem.py::TestUnsupportedFormat`
  aligned when changing filesystem source initialization.
- `MongoFhirServerSchema` supports `per_resource`, `explicit`, and `shared`
  collection layouts. Preserve explicit `resource_path`, `id_path`, and
  `resource_type_path` configurability when changing collection projection SQL.
- Keep `MongoFhirServerSource` read-only. HAPI-like queue processing,
  change-stream watching, and generated MeasureReport writes belong in
  `fhir4ds/dqm/mongo_materialization.py`, not in the source adapter.
- Mongo integration tests are environment-gated. Use
  `FHIR4DS_RUN_MONGO_INTEGRATION=1`, `FHIR4DS_MONGO_URI`, and
  `FHIR4DS_MONGO_DATABASE` for live extension/database checks; skips are
  appropriate only when the Mongo service, `mongosh`, or DuckDB community
  extension is unavailable.

## Known Limitations (Phase 6: Incremental Delta Tracking)

`PostgresSource.get_changed_patients()` only detects updates/inserts. Hard
deletes require soft-delete patterns with an `updated_at` timestamp.

`FileSystemSource.get_changed_patients()` uses file mtime, which is not a
reliable proxy for patient-level data changes — a file touched without data
changes produces false positives.

See the `ReactiveEvaluator` documentation for full limitations.

## Cross-Reference: Loader QA Findings (Iteration 4 / Domain 6)

The `FHIRDataLoader` lives in `fhir4ds/cql/loader/fhir_loader.py` (not
`fhir4ds/loader/`). It populates the `resources` table contract documented
in §Schema Contract above. Iteration-4 EXPLORER QA probed this surface
and filed 5 issues (QA-006..010); all five were RESOLVED in the iter-4
FIX phase:

- QA-006 (HIGH): `NotesPipeline.extract_conditions_batch` now raises
  `TypeError` for non-list inputs.
- QA-007 (MEDIUM): `NotesPipelineConfig` / `AutoCoderConfig` `__post_init__`
  raises `ValueError` for non-positive `workers`/`batch_size`.
- QA-008 (MEDIUM): `load_bundle` validates `Bundle.type` 1..1 cardinality
  and BundleType code set per FHIR R4.
- QA-009 (MEDIUM): `load_ndjson(strict=True)` validates per-line FHIR shape
  with line-number attribution.
- QA-010 (LOW): `load_resources` dedup overwrite logs WARNING (was DEBUG).

See `fhir4ds/cql/AGENTS.md` "Iteration 4 / Domain 6 EXPLORER additions"
for full details. The `resources` view schema contract
(`id VARCHAR`, `resourceType VARCHAR`, `resource JSON`, `patient_ref
VARCHAR`) is enforced by `validate_schema()` and is NOT affected by these
loader-layer issues — adapters that bypass the loader and register their
own `resources` view are unaffected.

## Cloud Secret Option Doctrine (DuckDB 1.5.5, 2026-09-19 bug_fix workflow)

`FileSystemSource`/`CloudCredentials` build CREATE SECRET SQL through
`_SECRET_OPTION_ALIASES` (fhir4ds/sources/filesystem.py): snake_case
kwargs map to native DuckDB option names — S3 `access_key_id→KEY_ID`,
`secret_access_key→SECRET`, `session_token→SESSION_TOKEN`, `region→REGION`,
`endpoint_url→ENDPOINT`, `url_style→URL_STYLE`, `use_ssl→USE_SSL`; AZURE
`connection_string→CONNECTION_STRING`, `account_name→ACCOUNT_NAME`,
`endpoint→ENDPOINT`, plus `tenant_id`/`client_id`/`client_secret` which
emit an unquoted `PROVIDER service_principal` clause; GCS accepts native
HMAC `key_id`/`secret`/`session_token` (+`bearer_token`). AZURE
`account_key` and GCS `service_account_json` were REMOVED by DuckDB and
raise typed ValueError with guidance. When bumping DuckDB, re-probe the
option surface (`SHOW SECRET OPTIONS`-equivalent via trial CREATE SECRET)
and keep values quote_sql_literal'd; injection tests in
tests/unit/test_filesystem.py pin the quoting.

## CMS BCDA Connector (FHIR4-138) — doctrine

Design: `fhir4ds-private/docs/architecture/plans/FEATURE_CMS_BCDA_CONNECTOR.md`.
Protocol facts below are **measured** against `sandbox.bcda.cms.gov` (2026-12-11), not taken
from the card. Where the card and the live API disagreed, the live API won.

**Layering.** `bcda/{client,types,errors}.py` speak BCDA and import no `duckdb`, no `fhir4ds.cql`
(AST-scanned by `tests/unit/bcda/test_import_isolation.py`). Only `bcda/source.py` touches
DuckDB, and it lands through the EXISTING `FHIRDataLoader.load_ndjson(strict=True)` — proven on
the real export (707 resources, zero rejections, every row attributed, re-run does not duplicate).
Do not add a second loader.

**Mounting is not downloading.** `register()` — what `fhir4ds.create_connection(source=...)`
calls — never touches the network. For every other adapter that call is a local mount, and an
unasked Medicare claims download inside it is a surprise. `sync()` runs the export;
`sync_on_register=True` is opt-in and fires only when the table has never been created — NOT
merely when it is empty, because an empty table is a real outcome (see "no-op" below).
Pinned by a test whose transport raises on ANY request.

**The backing table must not be named `resources`.** The adapter mounts a VIEW named
`resources` over the backing table (default `bcda_resources`); DuckDB refuses to replace a table
with a view. Rejected at construction with a message saying so.

**An adapter must not import the network stack at module level.** `fhir4ds.sources` imports every
adapter and `import fhir4ds` imports `fhir4ds.sources`, so a top-level `import urllib.request`
in a connector puts it on the import path of the whole library. FHIR4-139 pins that
`import fhir4ds` loads neither `urllib.request` nor the artifact layer; the BCDA client builds
its transport on first use (`UrllibTransport.opener()`, `redirect_refusing_handler()`) and
`tests/unit/bcda/test_import_isolation.py` pins that here too. `urllib.parse` and
`urllib.error` do not pull it in; `urllib.request` does.

**No redirect is ever followed.** stdlib `urllib` re-sends every header except `content-*` on a
`301/302/303/307` — *including* `Authorization` — to any host. The transport installs a handler
that raises. The base URL must be `https://`; the only exception is loopback, which exists for the
test stub and adds no insecure knob to the production client.

**A short read is never a complete file.** `read()` can return short without raising and a gzip
stream cut at a member boundary decompresses cleanly. `decode_body` requires the gzip stream's
`.eof`, compares `Content-Length` on identity bodies, and writes NOTHING on failure. A silently
short claims file is a plausible, wrong measure — the worst failure class this project has.

**Partial errors key on SEVERITY, not presence.** Every routine sandbox export returns a
non-empty `error` array (a `warnings-and-info` file plus one `-error.ndjson` per output file;
6 beneficiaries of 100 cannot be resolved). A flat "any error entry raises" rule makes the only
verifiable environment permanently unloadable. So: any `error`/`fatal` issue raises
`BCDAPartialError` BEFORE anything is loaded (default); warning-only content loads with the
report attached; an error file that cannot be fetched or parsed raises under BOTH policies. There
is no "ignore".

**An empty `output` is a successful no-op.** CMS answers `output: []` to
`_since = <the previous transactionTime>` when nothing changed. It was being raised as an error.
The error policy still runs first (that manifest can carry error files).

**One token refresh per expiry, however many threads.** Downloads run in a thread pool on a
shared token cache. Threads rejected on the same dead token each forced their own refresh: N
downloads made N+1 token requests, and CMS rate-limits that endpoint. A refresh is now allowed
once per token GENERATION (`_refresh_after_rejection`). The test uses a barrier to force the
overlap, so the old logic is red on every run (measured N+1: 3, 5, 9 for widths 2, 4, 8).
WHAT THIS WAS NOT: downloads did not fail from it — an early note claiming "1 in 6 fail" was an
artefact of a probe stub that rejected freshly issued tokens. CMS does not.

**An export lands as ONE unit.** Per-file ``strict=True`` makes a file
all-or-nothing, which is not enough: one resource type routinely spans several
files and the Patients precede the claims, so a failure on the LAST file used to
leave the earlier ones committed — a population missing part of its claims that
measures score as if it were complete. ``_load_files`` opens a transaction
around the whole batch (design D-009). DuckDB cannot nest transactions and a
FAILED ``BEGIN`` also ABORTS the caller's transaction (measured, so it cannot be
probed), which is why ``sync(con, transaction=False)`` exists: a caller who owns
the transaction passes it explicitly.

**The bearer token never leaves the API host.** ``Content-Location`` (the poll
URL) and ``manifest.output[]``/``manifest.error[]`` (the file URLs) are
server-supplied STRINGS, i.e. data. ``_require_trusted_url`` compares
``(scheme, netloc)`` against the configured base before any authenticated
request, in both ``_request`` and ``_download_once`` — redirects are refused for
the same reason and following a manifest entry off-host would need no redirect
at all. Measured: CMS serves export files from the API host (sandbox and
production share the pattern), so the strict comparison costs nothing. A job id
is validated with ``_validate_job_id`` because it becomes a URL PATH segment.

**Protocol facts worth keeping** (all measured): `expires_in` is the JSON *string* `"1200"`;
`X-Progress` reads `In Progress (25%)` with parentheses — treat it as opaque; one resource type
can span several output files, so group by `type`; a bad token is a `400`, not `401` (a
nonexistent job is `401`); `DELETE` on a completed job answers `202` and does not undo it; ids
are negative integers and `Coverage` references its patient via `beneficiary` (already in the
loader's `_extract_patient_ref` order). A `_since` instant must be URL-encoded — a literal `+`
in a URL is a space, which is why the card's hand-typed examples get `400`.

**Known limit (left as is):** if the token endpoint refuses every token, each worker discovers
its own dead generation (~one refresh per worker). Bounded, every failure typed, no evidence CMS
behaves that way.
