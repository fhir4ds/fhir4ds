# fhir4ds.sources — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds/sources` is the zero-ETL source-adapter layer: each adapter mounts an external
FHIR data store (Parquet/NDJSON/Iceberg files, CSV, an existing DuckDB table, Postgres,
HAPI FHIR JPA on Postgres, a Mongo-backed FHIR server) as a DuckDB view literally named
`resources` with the fixed column contract `id, resourceType, resource, patient_ref`
(`fhir4ds/sources/base.py:59`). One adapter is the exception: `BCDASource` in the `fhir4ds/sources/bcda/`
subpackage materializes a CMS BCDA bulk export into a backing DuckDB table instead of
mounting lazily (`fhir4ds/sources/bcda/source.py`).

## Module map

### `fhir4ds/sources/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/sources/__init__.py` | Public API: re-exports every adapter, credential helper, error type and schema descriptor; defines `__all__`; carries usage docstring | `SourceAdapter`, `SchemaValidationError`, `CSVSource`, `ExistingTableSource`, `FileSystemSource`, `CloudCredentials`, `PostgresSource`, `PostgresTableMapping`, `HapiPostgresSource`, `HapiPostgresSchema`, `MongoFhirServerSource`, `MongoFhirServerSchema`, `MongoResourceCollection`, `MongoCollectionStrategy`, `BCDASource`, `BCDACredentials`, `BCDAError` (and BCDA exception subclasses) |
| `fhir4ds/sources/base.py` | Core contracts: the adapter Protocol, the schema validator, SQL quoting helpers | `SourceAdapter`, `SchemaValidationError`, `validate_schema`, `quote_identifier`, `quote_sql_literal`, `_REQUIRED_COLUMNS` |
| `fhir4ds/sources/csv.py` | Adapter mounting a CSV file via a user-supplied SQL projection | `CSVSource` |
| `fhir4ds/sources/existing.py` | Reference adapter wrapping an already-loaded DuckDB table/view as the `resources` view | `ExistingTableSource` |
| `fhir4ds/sources/filesystem.py` | Adapter for Parquet/NDJSON/JSON/Iceberg on local or cloud storage; cloud secret configuration; raw-FHIR NDJSON projection with patient_ref derivation; mtime-based incremental deltas | `FileSystemSource`, `CloudCredentials`, `_build_scan_expression`, `_raw_fhir_patient_ref_sql`, `_resources_view_sql`, `get_changed_patients` |
| `fhir4ds/sources/relational.py` | Adapter for FHIR JSON columns in a Postgres database; UNION ALL view over per-table mappings; `updated_at` deltas | `PostgresSource`, `PostgresTableMapping`, `PostgresTableMapping.to_select` |
| `fhir4ds/sources/hapi_postgres.py` | Adapter for HAPI FHIR JPA Server on PostgreSQL (`hfj_resource`/`hfj_res_ver`); patient scoping; inline-JSON-only restriction | `HapiPostgresSource`, `HapiPostgresSchema`, `_normalize_patient_scope`, `set_patient_scope`, `get_changed_patients` |
| `fhir4ds/sources/mongo_fhir.py` | Adapter for Mongo-backed FHIR servers via DuckDB's community `mongo` extension; collection strategies (per_resource/explicit/shared), auto-discovery, URI redaction, field scrubbing | `MongoFhirServerSource`, `MongoFhirServerSchema`, `MongoResourceCollection`, `MongoCollectionStrategy`, `_json_path_to_mongo_key`, `_redact_mongo_uri`, `_discover_collection_specs`, `_patient_ref_expression` |

The root modules cooperate in a strict pattern: `fhir4ds/sources/base.py` defines the contract and the
shared SQL safety helpers; each adapter module independently implements
`register`/`unregister` (plus optional `supports_incremental`/`get_changed_patients`) and
ends `register` with a `validate_schema` call; `fhir4ds/sources/__init__.py` is a pure re-export surface
with no logic.

### `fhir4ds/sources/bcda/` (CMS BCDA v3 connector subpackage)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/sources/bcda/__init__.py` | Package init: re-exports the public surface of the four sibling modules via `__all__` (18 names) | `__all__` |
| `fhir4ds/sources/bcda/types.py` | Pure value types and protocol constants for the connector (no I/O, no network, no DuckDB) | `BCDACredentials`, `BCDAJob`, `ExportManifest`, `DownloadedFile`, `ErrorIssue`, `ErrorReport`, `BCDASyncReport`, `ENVIRONMENTS`, `validate_resource_types`, `ON_PARTIAL_ERROR_POLICIES`, `KNOWN_RESOURCE_TYPES`, `DEFAULT_RESOURCE_TYPES` |
| `fhir4ds/sources/bcda/errors.py` | Typed exception hierarchy plus URL/body redaction helpers; errors are built only from redacted parts | `BCDAError`, `BCDAConfigError`, `BCDATransportError`, `BCDAAuthError`, `BCDARateLimited`, `BCDAJobError`, `BCDAPartialError`, `redact_url`, `body_excerpt`, `BODY_EXCERPT_CHARS` |
| `fhir4ds/sources/bcda/client.py` | BCDA v3 protocol client: lazy stdlib transport, redirect refusal, truncated-body defence, token cache with generation-scoped refresh, job lifecycle, downloads, error-report fetch | `BCDAClient`, `Transport`, `UrllibTransport`, `HttpResponse`, `redirect_refusing_handler`, `decode_body`, `write_private`, `_validate_job_id`, `start_export`, `wait_for_job`, `download`, `fetch_error_report`, `_require_trusted_url` |
| `fhir4ds/sources/bcda/source.py` | The materializing adapter: syncs an export into a DuckDB backing table, mounts the `resources` view; parallel download, single-transaction load, PHI-safe temp handling | `BCDASource`, `DEFAULT_MAX_WORKERS`, `BCDASource.sync`, `BCDASource.register`, `_apply_partial_error_policy`, `_persist_kept_files`, `_create_view` |

The bcda modules layer strictly: `fhir4ds/sources/bcda/types.py` and `fhir4ds/sources/bcda/errors.py` are dependency-free leaves;
`fhir4ds/sources/bcda/client.py` imports only those two plus stdlib (network stack imported lazily); only
`fhir4ds/sources/bcda/source.py` touches DuckDB (via a lazily imported loader); `fhir4ds/sources/bcda/__init__.py` re-exports all.

## How it fits together

1. A caller constructs an adapter (validated in the constructor where the notes say so) and
   hands it to the attachment/`create_connection` machinery outside this package
   (`fhir4ds/sources/__init__.py:37`, orchestration noted as living outside the package).
2. The machinery calls `adapter.register(con)`. Every adapter builds a `CREATE OR REPLACE
   VIEW resources AS …` statement — from a CSV projection (`fhir4ds/sources/csv.py:96`),
   a file scan (`fhir4ds/sources/filesystem.py:444`), an existing table
   (`fhir4ds/sources/existing.py:78`), a Postgres UNION ALL
   (`fhir4ds/sources/relational.py:203`), HAPI tables
   (`fhir4ds/sources/hapi_postgres.py`), or `mongo_scan`
   (`fhir4ds/sources/mongo_fhir.py:439`) — and then calls `validate_schema`
   (`fhir4ds/sources/base.py:59`).
3. BCDA diverges: `BCDASource.register` is network-free by default and mounts the view over
   a backing table; `BCDASource.sync` performs the CMS export, downloads NDJSON in a thread
   pool, and lands the whole batch as one transaction (`fhir4ds/sources/bcda/source.py:230`,
   `fhir4ds/sources/bcda/source.py:385`).
4. Detach calls `adapter.unregister(con)`, which drops the view and (for the external-DB
   adapters) detaches the DuckDB attachment; teardown is best-effort everywhere.
5. Incremental consumers (the DQM reactive evaluator is named in the notes) check
   `supports_incremental()` and call `get_changed_patients(since)`; supported by
   `FileSystemSource` (parquet/ndjson/json only), `PostgresSource`, `HapiPostgresSource`,
   `BCDASource`; not supported by `CSVSource`, `ExistingTableSource`, iceberg paths, or
   `MongoFhirServerSource`.
6. Patient-scoped adapters (`HapiPostgresSource`, `MongoFhirServerSource`) expose
   `set_patient_scope`/`clear_patient_scope` for DQM materialization workers to narrow the
   mounted view to a batch of patients.

## Dependencies

- In: `fhir4ds/sources` adapters import `duckdb` (deferred in bcda and filesystem's
  lambda-syntax check) and stdlib only; the bcda subpackage imports nothing third-party.
  `fhir4ds/sources/filesystem.py` defers a `duckdb` import inside
  `_raw_fhir_patient_ref_sql` (`fhir4ds/sources/filesystem.py:338`).
- Out: `fhir4ds/sources/__init__.py` is imported by the package top level;
  `FileSystemSource` is used by `fhir4ds/connection.py` and `fhir4ds/dqm/batch.py`;
  `HapiPostgresSource`/`HapiPostgresSchema` by `fhir4ds/dqm/hapi_materialization.py`;
  Mongo symbols by `fhir4ds/dqm/mongo_materialization.py` and
  `scripts/mongo/smoke_mongo_source.py`; `BCDASource` by `fhir4ds/cli/bcda.py`; the
  incremental interface by `fhir4ds/dqm/reactive.py`; patient-identity and quoting
  doctrines are mirrored by `fhir4ds/cql/loader/fhir_loader.py`. `BCDASource` lazily uses
  the `FHIRDataLoader` class from `fhir4ds/cql`.

## Resources

- DuckDB objects created on the caller's connection: the `resources` view everywhere;
  attachments `fhir4ds_pg` (`fhir4ds/sources/relational.py:25`),
  `fhir4ds_hapi_pg` (`fhir4ds/sources/hapi_postgres.py`), `fhir4ds_mongo`
  (`fhir4ds/sources/mongo_fhir.py:30`); DuckDB secrets via `CloudCredentials.configure`;
  BCDA's backing table (default `bcda_resources`).
- External systems: Postgres/HAPI/Mongo/BCDA servers; cloud storage via DuckDB extensions
  (`postgres`, `mongo` community, secret providers).
- Files: BCDA downloads into a private temp dir always removed in `finally`
  (`fhir4ds/sources/bcda/source.py:301`); optional `keep_files_dir` archives with 0700/0600
  modes (`fhir4ds/sources/bcda/source.py:455`); `write_private` claims files at 0600
  (`fhir4ds/sources/bcda/client.py:256`).
- Credentials: BCDA env vars `BCDA_CLIENT_ID`/`BCDA_CLIENT_SECRET` read by name only
  (`fhir4ds/sources/bcda/types.py`); cloud credential kwargs translated to DuckDB secrets
  (`fhir4ds/sources/filesystem.py:29`); Mongo URIs redacted in all error text
  (`fhir4ds/sources/mongo_fhir.py:133`).

## Invariants and traps

- Every adapter must mount a view literally named `resources` with columns
  `id, resourceType, resource, patient_ref`; `validate_schema` hard-codes the name
  (`fhir4ds/sources/base.py:59`).
- Schema type checks are substring-based, not exact (`fhir4ds/sources/base.py:74`); a
  `LONG VARCHAR` column passes the `VARCHAR` check.
- `register` must be idempotent and `unregister` safe-before-register — contract, not
  enforced (`fhir4ds/sources/base.py:145`).
- `quote_identifier` vs `quote_sql_literal` confusion does not raise; it silently produces
  wrong SQL (`fhir4ds/sources/base.py:82`). File paths are quoted as literals because
  DuckDB parses globs itself (`fhir4ds/sources/filesystem.py:282`).
- Importing the fhir4ds.sources package loads every adapter module, so no adapter may import network
  or heavyweight machinery at module level; the bcda layering is pinned by
  tests/unit/bcda/test_import_isolation.py (`fhir4ds/sources/__init__.py:41`).
- Only the BCDA adapter materializes data; `create_connection(source=...)` touches the
  network only for `BCDASource` with `sync_on_register=True` and a never-existing table
  (`fhir4ds/sources/__init__.py:19`, `fhir4ds/sources/bcda/source.py:196`).
- An empty (not missing) BCDA table does not trigger a sync (`fhir4ds/sources/bcda/source.py:201`).
- BCDA `table_name` must not be `resources` — DuckDB cannot replace a table with a view
  (`fhir4ds/sources/bcda/source.py:132`).
- BCDA downloads are parallel but loading is serial on the caller's thread: DuckDB Python
  connections are not thread-safe (`fhir4ds/sources/bcda/source.py:363`).
- The whole BCDA export lands as ONE transaction; a failed `BEGIN` aborts the caller's
  transaction, hence the `sync(con, transaction=False)` escape hatch
  (`fhir4ds/sources/bcda/source.py:385`).
- BCDA redirects must never be followed — urllib re-sends `Authorization`
  (`fhir4ds/sources/bcda/client.py:132`); every authenticated URL passes
  `_require_trusted_url` first (`fhir4ds/sources/bcda/client.py:619`).
- HTTP 400 as well as 401 signals a dead BCDA token (`fhir4ds/sources/bcda/client.py:549`);
  refresh happens once per token generation to avoid a refresh herd
  (`fhir4ds/sources/bcda/client.py:522`).
- Truncated or corrupt BCDA bodies are fatal, never silently accepted
  (`fhir4ds/sources/bcda/client.py:191`); unreadable error files raise rather than read as
  "no errors" (`fhir4ds/sources/bcda/client.py:916`).
- `validate_resource_types` rejects bare strings because a `str` is a `Sequence[str]`
  (`fhir4ds/sources/bcda/types.py:84`); BCDA error files are always present in routine
  exports — blocking is decided by severity, not presence
  (`fhir4ds/sources/bcda/types.py:64`).
- `unregister` in every adapter swallows exceptions (deliberate best-effort teardown):
  `fhir4ds/sources/csv.py:109`, `fhir4ds/sources/existing.py:96`,
  `fhir4ds/sources/filesystem.py:463`, `fhir4ds/sources/relational.py:213`,
  `fhir4ds/sources/hapi_postgres.py:148`, `fhir4ds/sources/mongo_fhir.py:445`.
- `CREATE OR REPLACE VIEW` silently replaces any prior view named `resources` — two CSV or
  existing-table sources on one connection clobber each other
  (`fhir4ds/sources/csv.py:96`, `fhir4ds/sources/existing.py:78`).
- Postgres attachment name is always `fhir4ds_pg`; `ATTACH IF NOT EXISTS` with a changed
  connection string silently keeps the first database
  (`fhir4ds/sources/relational.py:190`).
- Postgres `resource_type` is a constant per mapping, never read from the table
  (`fhir4ds/sources/relational.py:36`); deltas need `updated_at` on EVERY mapped table
  (`fhir4ds/sources/relational.py:269`); hard deletes are invisible
  (`fhir4ds/sources/relational.py:236`).
- HAPI: only current, non-deleted, inline-JSON rows are exposed; compressed JSONC and
  LOB-only rows are filtered, and `register` raises `NotImplementedError` unless
  `fail_on_unsupported_storage=False` — which then silently shrinks the dataset
  (`fhir4ds/sources/hapi_postgres.py:122`, `fhir4ds/sources/hapi_postgres.py:274`).
- Empty patient scope means "no resources" (`1 = 0` / `{"_id": {"$in": []}}`), None means
  unscoped — do not conflate (`fhir4ds/sources/hapi_postgres.py:295`,
  `fhir4ds/sources/mongo_fhir.py:686`).
- Mongo discovery matches only `[A-Z][A-Za-z0-9]*_<base_version>` collection names and
  skips `_History` (`fhir4ds/sources/mongo_fhir.py:585`); per_resource synthesizes
  `<resource_type>_<base_version>` (`fhir4ds/sources/mongo_fhir.py:520`).
- Mongo error text must pass the connection string through `_redact_mongo_uri` (fail-closed,
  `fhir4ds/sources/mongo_fhir.py:133`); all SQL interpolation uses `quote_sql_literal`
  (`fhir4ds/sources/mongo_fhir.py:573`).
- Filesystem: bare local directories are expanded to a recursive `/**` glob because DuckDB
  globs match nothing on a bare directory (`fhir4ds/sources/filesystem.py:263`); patient_ref
  accepts only Patient-typed references and bundle-local `urn:uuid:` — other forms
  deliberately yield NULL (`fhir4ds/sources/filesystem.py:305`); DuckDB lambda syntax is
  chosen per installed version (`fhir4ds/sources/filesystem.py:337`); mtime-based deltas
  have touch false positives and no deletion detection
  (`fhir4ds/sources/filesystem.py:479`); iceberg is excluded from incremental support
  (`fhir4ds/sources/filesystem.py:469`).
- CSV: `{source}` is a plain string replace over the whole projection (`fhir4ds/sources/csv.py:94`);
  there is no guard that `projection_sql` is a SELECT (`fhir4ds/sources/csv.py:70`); the
  path must stay quoted via `quote_sql_literal` (injection regression test pins this,
  `fhir4ds/sources/csv.py:93`).
- Existing tables: the view SELECT hard-codes the four-column projection
  (`fhir4ds/sources/existing.py:79`); when wrapping the default `resources` table, nothing
  is created and nothing is dropped on detach (`fhir4ds/sources/existing.py:93`).
- Secrets in `BCDACredentials` are redacted only in repr/str/format; attribute access still
  exposes the real value (`fhir4ds/sources/bcda/types.py:107`).
- `BCDASyncReport` is documented safe to log in full; adding secret-bearing fields breaks
  that guarantee (`fhir4ds/sources/bcda/types.py:297`).
- Validation of adapter arguments is deferred to `register()` for some adapters (CSV path
  columns, existing table names) — construction succeeds for bad inputs
  (`fhir4ds/sources/csv.py:95`, `fhir4ds/sources/existing.py:84`).
- `FileSystemSource` detects the raw-FHIR JSON column spec ONCE, at `register()` (`fhir4ds/sources/filesystem.py::_freeze_json_columns`: `DESCRIBE` over `read_json_auto(..., sample_size=-1)`), and the `resources` view reads `read_json(..., columns={...})` from that frozen spec. DuckDB's default 20,480-row sniff sample made a key that first appears later fail every `to_json(src)` while `register()` passed. A file that appears under the glob later is read under the frozen spec; `unregister` and a failed `register` drop the spec; `get_changed_patients` keeps the full sniff on changed files only.

## Open questions

- Which module exactly invokes `register`/`unregister`/`supports_incremental` — the
  attach/detach orchestration and the `create_connection` factory live outside the package
  and were not read; whether the docstring example signatures match
  (`fhir4ds/sources/__init__.py:37`, raised in `__init__.py.md` and `csv.py.md`).
- Whether `validate_schema` re-validates the HAPI `decoded_view` path's column types
  identically (`hapi_postgres.py.md`).
- Whether `hive_partitioning` should also apply to the filesystem incremental rescan
  (`filesystem.py#L1-500.md`).
- Whether a module-level `datetime` import in `fhir4ds/sources/filesystem.py` was rejected
  for startup-cost reasons (the annotation uses a deferred import with
  `# type: ignore[name-defined]`) (`filesystem.py#L1-500.md`); the same pattern exists in
  `fhir4ds/sources/relational.py:231` (`relational.py.md`).
- Where `parse_expires_in` is defined for the BCDA client (called at
  `fhir4ds/sources/bcda/client.py:474`, not defined in the noted ranges)
  (`client.py#L1-500.md`).
- Whether `SourceAdapter` is ever used with `isinstance` (it is `runtime_checkable`) and
  whether `ReactiveEvaluator` is the sole consumer of the optional incremental interface
  (`base.py.md`).
- No non-test caller found for `BCDAEnvironment`, `severities_in`,
  `ISSUE_SEVERITIES_THAT_RAISE` outside the bcda package itself (`types.py.md`); `poll`
  and BCDA `cancel` similarly have no non-test caller found (`client.py#L501-1000.md`,
  `source.py#L1-500.md`).
- Whether `_redact_mongo_uri` output is relied on for logging by DQM code, and whether
  collisions with user DuckDB attachments named `fhir4ds_mongo` are handled elsewhere
  (`mongo_fhir.py#L1-500.md`).
- Whether HAPI `hfj_resource.res_ver` current-version semantics (deleted-flag timing) hold
  beyond the equality join (`hapi_postgres.py.md`).
- Whether CSV glob patterns in `path` are actually expanded by `read_csv_auto` in current
  DuckDB versions (`csv.py.md`).

