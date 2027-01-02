# fhir4ds.sources — working notes

Working rules for editing the `fhir4ds/sources` package. Architecture and flows:
see [docs/architecture/fhir4ds__sources.md](../../docs/architecture/fhir4ds__sources.md).

## Where things are

- `fhir4ds/sources/base.py` — the contract: `SourceAdapter` Protocol, `SchemaValidationError`,
  `validate_schema`, `quote_identifier` / `quote_sql_literal`. Everything else depends on it.
- One adapter per module at the root: `fhir4ds/sources/csv.py`, `fhir4ds/sources/existing.py`,
  `fhir4ds/sources/filesystem.py`, `fhir4ds/sources/relational.py`,
  `fhir4ds/sources/hapi_postgres.py`, `fhir4ds/sources/mongo_fhir.py`; the BCDA connector lives in
  `fhir4ds/sources/bcda/` (`fhir4ds/sources/bcda/types.py`, `fhir4ds/sources/bcda/errors.py`, `fhir4ds/sources/bcda/client.py`, `fhir4ds/sources/bcda/source.py`, `fhir4ds/sources/bcda/__init__.py`).
- `fhir4ds/sources/__init__.py` is a pure re-export surface; `fhir4ds/sources/bcda/__init__.py`
  likewise (18 names in `__all__`).

## Rules to keep

- Every adapter mounts a view literally named `resources` with columns
  `id, resourceType, resource, patient_ref`, and ends `register` with `validate_schema`.
- `register` must be idempotent; `unregister` must be safe before `register`.
- Quote SQL identifiers with `quote_identifier`, string literals with `quote_sql_literal` —
  the wrong choice silently produces wrong SQL. File paths and Mongo connection strings are
  literals.
- Adding a new adapter: implement the Protocol, and import it AND add it to `__all__` in
  `fhir4ds/sources/__init__.py` (the "Adding a New Adapter" checklist).
- No module reachable from `import fhir4ds` may import the network stack or DuckDB at module
  level where doctrine forbids it. In `fhir4ds/sources/bcda/`: `urllib.request` is imported
  lazily inside the transport only; only `fhir4ds/sources/bcda/source.py` touches DuckDB; the layering is pinned
  by tests/unit/bcda/test_import_isolation.py.
- Only `BCDASource` materializes data. Keep `register()` network-free by default;
  `sync_on_register=True` fires only when the backing table never existed. An empty table is
  not "never synced".
- Never follow redirects in the BCDA client and run every authenticated URL through
  `_require_trusted_url` — urllib re-sends `Authorization` on redirect.
- Error messages carry only redacted parts: `redact_url` for URLs, `body_excerpt` (200 chars)
  for bodies, `_redact_mongo_uri` for Mongo URIs. Never format request headers into messages;
  no credential may enter logs or reprs.
- BCDA loads the whole export as ONE transaction on the caller's thread (DuckDB connections
  are not thread-safe; DuckDB cannot nest transactions — use `sync(con, transaction=False)`
  when the caller owns one). Backing table is created inside that transaction.
- Patient-scope semantics: empty sequence means "no resources"; `None` means unscoped. Keep
  them distinct in every adapter.
- Empty BCDA error files are normal; blocking is decided by severity (`error`/`fatal`), and
  unreadable error files must raise, never read as "no errors".
- Keep `BCDASyncReport` safe to log in full; keep `BCDACredentials` redaction in
  repr/str/format.

## Traps

- `validate_schema` type checks are substring-based, not exact.
- `CREATE OR REPLACE VIEW resources` silently replaces any prior view — two CSV/existing
  sources on one connection clobber each other.
- `unregister` swallows exceptions in every adapter — deliberate best-effort, but failures
  there are invisible; Postgres detach failures can leave the ATTACH behind.
- The Postgres attachment is always `fhir4ds_pg`; `ATTACH IF NOT EXISTS` with a different
  connection string silently keeps the first database.
- Postgres `resource_type` is a constant per mapping; deltas need `updated_at` on every
  mapped table and never see hard deletes.
- HAPI: compressed JSONC / LOB-only rows are silently filtered; with
  `fail_on_unsupported_storage=False` results shrink silently instead of erroring.
- Mongo discovery only matches `[A-Z][A-Za-z0-9]*_<base_version>` collections (skipping
  `_History`); per_resource synthesizes `<resource_type>_<base_version>`.
- Filesystem: bare local directories must be expanded to a `/**` glob; `get_changed_patients`
  uses mtimes (touch false positives, no deletion detection); iceberg has no incremental
  support.
- CSV: `{source}` is a plain string replace anywhere in the projection; there is no guard
  that `projection_sql` is a SELECT; the path must stay quoted via `quote_sql_literal`
  (pinned by an injection regression test).
- Existing tables: wrapping the default `resources` table creates nothing and drops nothing
  on detach; the view SELECT hard-codes the four-column projection.
- Some adapters validate only at `register()` time, not in the constructor.
- A bare string must be rejected where a sequence of ids/types is expected — `str` is a
  `Sequence[str]` and would validate character-by-character.

## Testing and procedures

```
python3 -m pytest fhir4ds/sources -q
```

- Adding an adapter (SR007) and the Mongo integration-test gates (SR009).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__sources.md](../../docs/architecture/fhir4ds__sources.md) |
| Rules a maintainer must keep (9 sections) | [docs/reference/rules-fhir4ds__sources.md](../../docs/reference/rules-fhir4ds__sources.md) |
| Procedures and commands (2 sections) | [docs/reference/procedures-fhir4ds__sources.md](../../docs/reference/procedures-fhir4ds__sources.md) |
| Dated records (launches, iterations, audits) (1 section) | [docs/history/fhir4ds__sources-agents-log.md](../../docs/history/fhir4ds__sources-agents-log.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (SR001) | H1 title line only (no content). | [text](../../docs/reference/procedures-fhir4ds__sources.md#SR001) |
| (SR002) | Overview: one SourceAdapter interface lets the engines evaluate against external sources (Parquet, NDJSON, Postgres, Mongo, CSV) without copying data into a local DuckDB file. Descriptive. | [text](../../docs/reference/rules-fhir4ds__sources.md#SR002) |
| (SR003) | Architecture: each adapter registers the external source as a DuckDB resources VIEW (never a table copy), schema-validated at registration time; diagram of the call path from … | [text](../../docs/reference/rules-fhir4ds__sources.md#SR003) |
| (SR004) | Available adapters table (ExistingTableSource, FileSystemSource, PostgresSource, HapiPostgresSource, MongoFhirServerSource, CSVSource, BCDASource - the only one that materializes). … | [text](../../docs/reference/rules-fhir4ds__sources.md#SR004) |
| (SR005) | Schema contract: every adapter's view has exactly id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR. | [text](../../docs/reference/rules-fhir4ds__sources.md#SR005) |
| (SR006) | File structure of fhir4ds/sources (one module per adapter, bcda/ with protocol vs source split, tests/unit and tests/integration). Descriptive. | [text](../../docs/reference/rules-fhir4ds__sources.md#SR006) |
| (SR007) | Adding a new adapter: module, register/unregister, validate_schema at the end of register(), optional incremental hooks, __init__ exports, required unit tests. | [text](../../docs/reference/procedures-fhir4ds__sources.md#SR007) |
| (SR008) | Security notes: quote_identifier for identifiers, quote_sql_literal for Mongo literals, connection strings only through ATTACH, redacted Mongo errors, keep the malicious-path regression … | [text](../../docs/reference/rules-fhir4ds__sources.md#SR008) |
| (SR009) | API contract notes: CSVSource and FileSystemSource validate constructor inputs with TypeError/ValueError, MongoFhirServerSchema layouts, MongoFhirServerSource stays read-only, Mongo … | [text](../../docs/reference/rules-fhir4ds__sources.md#SR009) |
| (SR012) | Cloud secret option doctrine (bug_fix workflow, 2026-09-19): _SECRET_OPTION_ALIASES maps snake_case kwargs to DuckDB secret option names per provider, removed options raise typed errors, … | [text](../../docs/reference/rules-fhir4ds__sources.md#SR012) |
| (SR013) | CMS BCDA connector doctrine (FHIR4-138, measured 2026-12-11): layering with an import-isolation test, mounting is not downloading, backing table not named resources, no network stack at … | [text](../../docs/reference/rules-fhir4ds__sources.md#SR013) |

- The patient-id segment of a reference is the R4 id grammar, written once as
  `fhir4ds/sources/grammar.py::R4_ID_PATTERN` (a `re` string) and interpolated into
  `FileSystemSource._raw_fhir_patient_ref_sql` and the loader's `_patient_id_from_reference`;
  never spell `[A-Za-z0-9.-]{1,64}` again (`sources/tests/unit/test_r4_id_grammar.py`,
  `cql/tests/unit/test_qa_v0029_d06_ingestion_parity.py`). Interpolate it with `{R4_ID_PATTERN}`;
  doubling braces is only for literal text.

- `FileSystemSource` detects the raw-FHIR JSON column spec ONCE, at `register()`
  (`_freeze_json_columns`: `DESCRIBE` over `read_json_auto(..., sample_size=-1)`), and the
  `resources` view reads `read_json(..., columns={...})` from that frozen spec; never put the
  sniff in the view expression. DuckDB's default 20,480-row sniff sample made a key that first
  appears later fail every `to_json(src)` with a raw `InvalidInputException` while `register()`
  passed (`sources/tests/unit/test_qa_v0033_d06_late_key.py`). Cost, measured on a 210 MB /
  602,004-row NDJSON (DuckDB 1.5.6, 4 cores): register 3.2 s -> 1.05 s, each `count(*)` query
  1.27 s -> 0.17 s. Consequence: a file that appears under the glob after `register()` is read
  under the frozen spec (a key the spec does not know is not in the STRUCT); register again to
  see it. `get_changed_patients` keeps `sample_size=-1` on the changed files only (one pass per
  call).
