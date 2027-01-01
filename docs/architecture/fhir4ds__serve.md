# fhir4ds.serve — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds/serve` is the FHIR R4 HTTP adapter that projects the engine as a FHIR
REST API: registries for Library and ViewDefinition definitions, SQL-on-FHIR v2
operations (`$sqlquery-run`, `$viewdefinition-run`/`$run`), a `$cql` facade, a
derived CapabilityStatement, phase-3 versioned writes with buffered publication
to a local or Hugging Face dataset, and `$bulk-publish` as a SMART Scheduling
Links feed. FastAPI is an optional `[serve]` extra; importing the package must
not pull it in (`fhir4ds/serve/__init__.py:36-41`).

## Module map

### `fhir4ds/serve/`

| file | responsibility | key symbols |
| --- | --- | --- |
| `fhir4ds/serve/__init__.py` | Package init; lazy PEP 562 export of `create_app` so FastAPI stays optional | `__getattr__`, `__dir__`, `ServeConfig` re-export |
| `fhir4ds/serve/__main__.py` | Slim `python -m fhir4ds.serve` entry point reusing the CLI serve parser without importing the heavy CLI | `main` |
| `fhir4ds/serve/app.py` | Composition root: FastAPI app factory wiring connection + lock, guard, CORS, writes/publish machinery, CQL mount, error handlers | `create_app`, `_configure_writes`, `_TrackedResourceStore`, `_lifespan` |
| `fhir4ds/serve/config.py` | `ServeConfig` (validated frozen dataclass) and `ServeContext` (connection, lock, concurrency gate) per app | `ServeConfig`, `ServeContext.run_locked`, `context_for` |
| `fhir4ds/serve/errors.py` | `Issue`/`ServeError` and builders that turn any failure into a FHIR OperationOutcome; maps capability diagnostics to HTTP | `ServeError`, `bad_request`, `not_found`, `unprocessable`, `from_diagnostics` |
| `fhir4ds/serve/auth.py` | Two-tier API-key model (immutable admin key, runtime-managed write keys) with expiry, constant-time compare, optional JSON persistence | `KeyRegistry`, `AuthError`, `ROLE_ADMIN`, `ROLE_WRITE` |
| `fhir4ds/serve/guard.py` | Pure-ASGI middleware: body size cap (413) and key-tier enforcement (401) via (method, path) predicates | `GuardMiddleware`, `required_role` |
| `fhir4ds/serve/metadata.py` | Derives the CapabilityStatement from the live route table via `RouteSpec` decorators on handlers | `build_capability_statement`, `cap_interaction`, `cap_operation`, `RouteSpec` |
| `fhir4ds/serve/parameters.py` | Parses FHIR Parameters bodies + query strings into a validated typed bag, structurally against `ParameterSpec` | `ParametersBag`, `ParameterSpec`, `decode_json_body` |
| `fhir4ds/serve/formats.py` | Output negotiation and encoding of `TabularResult` to json/ndjson/csv/parquet or FHIR Parameters | `negotiate_format`, `serialize`, `to_parquet`, `to_parameters` |
| `fhir4ds/serve/execution.py` | Shared pipeline for SQL-on-FHIR operation routes: validate parameters, negotiate format, cap rows, run under lock, watchdog + interrupt | `execute_operation`, `sqlquery_operation`, `viewdefinition_operation`, parameter spec tuples |
| `fhir4ds/serve/sources.py` | Resolves the operation `source` parameter: configured name, confined path materialized once, or rejected scheme | `resolve_source_table`, `SOURCE_TABLE_PREFIX` |
| `fhir4ds/serve/versioning.py` | The whole versioning model: append-only `resources_base` table, latest-wins `resources` view, history/vread queries, legacy migration | `ensure_schema`, `next_seq`, `insert_version`, `latest_row`, `extract_patient_ref` |
| `fhir4ds/serve/writes.py` | Versioned-write core (`ResourceWriter`) plus the FastAPI routes for Bundle, `$bulk-publish` feeds, admin key/flush, generic `/{type}` CRUD, conditional writes, read/vread/history/delete | `ResourceWriter`, `WriteResult`, `apply_bundle` route, `create_resource`, `conditional_update`, `etag_for` |
| `fhir4ds/serve/search.py` | Small strict FHIR search subset over the latest-wins view; also decides conditional create/update matches | `parse_search`, `condition_sql`, `search`, `match_count` |
| `fhir4ds/serve/store.py` | Registry of served Library/ViewDefinition definitions (`serve_resource_registry`, canonical resolution, dependency resolver) plus the phase-3 publish-store family | `ResourceStore`, `TreeStore`, `LocalDirStore`, `PublishStore`, `find_by_canonical` |
| `fhir4ds/serve/hf_store.py` | Hugging Face-backed publish store: local TreeStore cache plus one `create_commit` per flush with 409-conflict retry | `HfDatasetStore` |
| `fhir4ds/serve/flusher.py` | Buffered publication: in-memory row buffer, daemon tick flushing to the publish store, `$bulk-publish` manifest, key snapshot staging | `FlushManager`, `KEY_SNAPSHOT_PATH` |
| `fhir4ds/serve/bulk_publish.py` | `$bulk-publish` feed: SMART manifest, per-type NDJSON streaming over a private connection, dataset README/definition staging files | `build_manifest`, `iter_type_ndjson`, `count_published_rows`, `dataset_files`, `definition_files` |
| `fhir4ds/serve/rehydrate.py` | Boot-time fold of the published dataset back into a fresh process: rows with original `_seq`, definitions upserted (dataset wins) | `rehydrate` |
| `fhir4ds/serve/resources.py` | Shared helpers for registry CRUD routes: body validation, FHIR responses, 404 lookups, searchset bundles, paging | `parse_resource_body`, `resource_response`, `resolve_reference`, `searchset_bundle`, `paging_links` |

These files cooperate in layers. `app.py` is the composition root: it builds the
`ServeContext` (`config.py`), mounts the guard/auth stack (`guard.py`,
`auth.py`), includes the routers, and installs the OperationOutcome handlers
(`errors.py`). Operation requests flow through `parameters.py` →
`execution.py` → the engine capabilities, with `formats.py` encoding the reply
and `sources.py` resolving data sources; the CapabilityStatement is derived
afterwards by `metadata.py`. The write surface is `writes.py` (routes +
`ResourceWriter`) on top of `versioning.py`, publishing rows via `flusher.py`
into a store from `store.py`/`hf_store.py`, read back at boot by
`rehydrate.py` and served outward by `bulk_publish.py`.

### `fhir4ds/serve/routes/`

| file | responsibility | key symbols |
| --- | --- | --- |
| `fhir4ds/serve/routes/__init__.py` | Fixes router registration order, which also orders CapabilityStatement operations | `ROUTERS` |
| `fhir4ds/serve/routes/capability.py` | `GET /metadata`: serves the precomputed CapabilityStatement | `router`, `capability_statement` |
| `fhir4ds/serve/routes/health.py` | liveness endpoint (lock-free flush/rehydrate state) and static API docs HTML | `health`, `api_docs` |
| `fhir4ds/serve/routes/library.py` | Library CRUD plus `$sqlquery-run` at system/type/instance level | `create_library`, `system_sqlquery_run`, `instance_sqlquery_run` |
| `fhir4ds/serve/routes/viewdefinition.py` | ViewDefinition CRUD plus `$run` at type and instance level | `create_view_definition`, `type_level_view_run`, `instance_view_run` |
| `fhir4ds/serve/routes/summary.py` | Instance-level `Patient/{id}/$summary` IPS composition (delegating to `fhir4ds/viewdef/ips_summary.py`) | `patient_summary`, `SUMMARY_PARAMETERS` |
| `fhir4ds/serve/routes/cql.py` | `POST /fhir/$cql` facade: byte-parity with the stdlib `fhir4ds cql-server`, raw-body-buffering middleware | `mount`, `RawBodyCapture`, `build_router` |

The route modules are thin adapters: each validates input (`parameters.py`
helpers), holds the connection lock via `context.run_locked`, delegates to the
registry/execution machinery, and maps typed errors to OperationOutcomes.
Router order in `fhir4ds/serve/routes/__init__.py` is load-bearing so
`$`-paths and the Library and ViewDefinition registry routes win over
generic type-level routes (`fhir4ds/serve/routes/__init__.py:12-18`).

## How it fits together

1. `fhir4ds/cli/serve.py` (or the container image via `__main__.py`) builds a
   `ServeConfig` and calls `create_app` (`fhir4ds/serve/app.py`).
2. `create_app` validates config/connection, creates the DuckDB connection,
   builds a `ServeContext` with a plain non-reentrant lock, and calls
   `_configure_writes` (`fhir4ds/serve/app.py`), which creates the versioning
   schema (`versioning.ensure_schema`), rehydrates the published dataset
   (`rehydrate.rehydrate`), advances the writer's seq floor
   (`ResourceWriter.advance_to`), adopts persisted write keys, and starts the
   `FlushManager` daemon tick.
3. Middleware runs first: `GuardMiddleware` caps body size and enforces the
   admin/write key tiers using `KeyRegistry.authenticate` (`guard.py`,
   `auth.py`).
4. Read/operation requests (`$sqlquery-run`, `$run`, `$summary`, `$cql`) are
   handled by route modules that parse a `ParametersBag`, hold the lock via
   `context.run_locked`, and delegate to `execution.py`, which negotiates a
   format (`formats.negotiate_format`), caps `_limit`, arms an interrupt
   watchdog, and runs the engine capability. `sources.py` maps the `source`
   parameter to a physical table.
5. Registry requests (the Library and ViewDefinition CRUD routes) go through
   `ResourceStore` under the lock; `metadata.py` derived the
   CapabilityStatement from these handlers' `RouteSpec` decorators at boot,
   and `fhir4ds/serve/routes/capability.py` serves it.
6. Generic writes (type-level create/update/delete and Bundle posts) go through
   `ResourceWriter`, which appends versioned rows via `versioning.py`, builds
   publish rows, and hands them to `FlushManager.enqueue`. Conditional
   create/update decisions use `search.py` inside the same locked section.
7. The flusher daemon drains the buffer into a `PublishStore` (`TreeStore` or
   `HfDatasetStore`), staging definition files, README and key snapshot; on
   failure rows keep their `_seq` and are re-buffered.
8. `$bulk-publish` (`writes.py` routes + `bulk_publish.py`) reads the
   published parquet parts through a private in-memory DuckDB connection and
   streams NDJSON; the health endpoint reports flush and rehydration state without
   touching the connection lock.

## Dependencies

In: `fhir4ds/cli/serve.py` (builds config, drives the app),
`fhir4ds/connection.py` (`create_connection`),
`fhir4ds/operations/capabilities/` (`sqlquery_run`, `viewdefinition_run`,
`TabularResult`), `fhir4ds/cql/fhir_server/` (the `$cql` facade),
`fhir4ds/cql/loader/` (`FHIRDataLoader`, lazily in `sources.py`),
`fhir4ds/viewdef/metadata.py` (`KNOWN_FHIR_RESOURCE_TYPES`, lazily), and
`fhir4ds/viewdef/ips_summary.py` (IPS composition and valuesets).

Out: the CLI and container image run this package; `fhir4ds/serve/__init__.py`
exports `create_app` lazily so embedders can import the package without the
`[serve]` extra. Tests live in `fhir4ds/serve/tests`.

## Resources

- DuckDB, on the one shared server connection: `serve_resource_registry`
  (`store.py`), `resources_base` + `resources` view (`versioning.py`), and
  `serve_source_<digest>` tables (`sources.py`).
- On-disk publish dataset tree under the publish root:
  `resources/dt=YYYY-MM-DD/part-{seq:08d}.parquet`, a meta/state.json file
  (`store.py`), a meta/keys.json file (`flusher.py`), plus README and
  viewdefinitions//sqlqueries/ files staged by `bulk_publish.py`.
- Optional JSON key store file (`auth.py`); optional static HTML
  `fhir4ds/serve/static/api-docs.html`
  (`fhir4ds/serve/routes/health.py`).
- Network, only via `hf_store.py` Hub calls (token from `HF_TOKEN` env, never
  config) (`config.py:189-191`).

## Invariants and traps

- Every served handler is a plain `def`, never `async def` — DuckDB is
  synchronous and would block the event loop
  (`fhir4ds/serve/app.py:5-6`).
- All connection work holds `context.lock` via `run_locked`; the lock is a
  non-reentrant `threading.Lock`, and `ResourceStore` must never take it
  itself or it deadlocks (`fhir4ds/serve/config.py:247-280`,
  `fhir4ds/serve/store.py:18-20`).
- The seq is global, writer-assigned, never reused; after rehydration the
  writer must `advance_to` the log's max `_seq` or the next write can collide
  and be silently dropped on a later boot (`fhir4ds/serve/writes.py:118-128`,
  `fhir4ds/serve/app.py:237-241`).
- Router registration order is load-bearing: fixed `$`-paths and registry
  routes must be registered before generic `/{type}` routes
  (`fhir4ds/serve/routes/__init__.py:12-18`,
  `fhir4ds/serve/app.py:188-191`).
- Capability decorators sit below the `@router.*` decorator so the attribute
  exists before FastAPI registration; reordering breaks the derived
  /metadata document (`fhir4ds/serve/metadata.py:77-84`).
- Importing the package must not import FastAPI, and `hf_store.py`/
  `bulk_publish.py` import `huggingface_hub`/`duckdb` only lazily
  (`fhir4ds/serve/__init__.py:36-41`,
  `fhir4ds/serve/bulk_publish.py:250`).
- A delete version must vread as 410, and `latest_row` includes tombstones —
  existence checks must also branch on `deleted`
  (`fhir4ds/serve/writes.py:271-290`,
  `fhir4ds/serve/versioning.py:168`).
- Conditional create/update must run the match check and the write in ONE
  `run_locked` section or it is a check-then-act race
  (`fhir4ds/serve/writes.py:870-879`).
- Unknown search filter parameters are a hard 400, never ignored; a new
  parameter must be added to `parse_search` AND `condition_sql` together
  (`fhir4ds/serve/search.py:66-71`, `fhir4ds/serve/search.py:14`).
- Path sources must be resolved before confinement and the loader built while
  the connection lock is held, or symlink escapes and deadlocks follow
  (`fhir4ds/serve/sources.py:91-94`,
  `fhir4ds/serve/sources.py:115-123`).
- Flush failures keep rows' `_seq` and only re-buffer rows the store did not
  already commit — re-buffering committed rows double-publishes them
  (`fhir4ds/serve/flusher.py:159-179`).
- Parquet part paths must be absolute (DuckDB resolves relative paths against
  CWD), and `LIMIT 0` cannot substitute for a real count when detecting
  unreadable parts (`fhir4ds/serve/bulk_publish.py:201-215`,
  `fhir4ds/serve/bulk_publish.py:130-149`).
- Auth failures are uniform: wrong key and right-key-wrong-tier both return
  None; comparisons run on UTF-8 bytes with `surrogatepass`
  (`fhir4ds/serve/auth.py:90-104`).
- The `$cql` facade must stay byte-identical to the stdlib `fhir4ds
  cql-server`; the route must declare no FastAPI body parameter or parity
  breaks (`fhir4ds/serve/routes/cql.py:20-22`,
  `fhir4ds/serve/routes/cql.py:12-16`).
- The health endpoint must never touch the DuckDB connection or its lock so
  orchestrators can tell "busy" from "down"
  (`fhir4ds/serve/routes/health.py:3-5`).
- `extract_patient_ref` mirrors loader doctrine and three near-copies exist
  in the repo (`fhir4ds/serve/versioning.py:220-243`,
  `fhir4ds/cql/loader/fhir_loader.py:418`); a doctrine change must touch all.
- `RESOURCE_TYPE_PATTERN` exists in three variants with different bounds
  (`writes.py:430` `{1,63}`, `search.py:28` `{0,63}`, `bulk_publish.py:88`
  uncapped) — they are not one shared definition.
- Version-order in `_find_by_url` is lexicographic, not semantic
  (`fhir4ds/serve/store.py:211`).
- `_TrackedResourceStore.dirty` is cleared only after a successful shutdown
  publish; clearing it unconditionally silently drops runtime definition
  edits (`fhir4ds/serve/app.py:307-324`).
- Interrupt/timeout detection matches the exception type NAME
  `"InterruptException"` by string, not by importing the class — fragile to
  renames (`fhir4ds/serve/execution.py:307`,
  `fhir4ds/serve/routes/summary.py:174-187`).
- Content negotiation (`fhir4ds/serve/writes.py::representation_media_type`): `_format` wins, then `Accept`; only `application/fhir+json` and `application/json` are produced and anything else is a `406 not-supported`. An `Accept` weight outside the qvalue grammar (`nan`, `inf`, `2`, text) weighs 0 (`parameters.py`).
- Search parameters (`fhir4ds/serve/search.py::SearchQuery.identifier_groups`): a repeated parameter ANDs, a comma list inside one parameter ORs (R4 `search.html` §3.1.1.1), so a conditional create finds every match.
- One parse of the raw JSON body (`fhir4ds/serve/parameters.py::parse_json_body`, consumed through `parsed_json_body`): `GuardMiddleware` joins the chunks once, detects the encoding per RFC 8259 §8.1 (`json.detect_encoding`), refuses `NaN`/`Infinity` and a repeated key (400 `structure` naming the key), and publishes the document under `scope["state"]`; every body-taking route takes `body: Any = Depends(parsed_json_body)`, never the framework's decode (last-wins, UTF-8-only). Without a JSON content type the guard does not read the body and the same dependency parses it.
- Every `405` keeps its `Allow` header, every `401` carries `WWW-Authenticate: Bearer realm="fhir4ds"` (`fhir4ds/serve/guard.py`), and `HEAD` on a resource, `$bulk-publish/{Type}.ndjson` and `/health` answers with the GET status and headers. A transaction whose entries repeat a `type/id` identity is a 400 and applies nothing (`writes.py`, `ResourceWriter.apply_bundle`).

## Open questions

- Whether `LocalDirStore.snapshot()` copies or aliases the tree (a rehydrate
  concurrent with writes could race) — raised by
  `rehydrate.py` notes (`fhir4ds/serve/rehydrate.py`).
- Whether rehydrate's direct `BASE_TABLE` insert respects the writer's
  no-`_seq`-reuse rule — raised by the `versioning.py` notes.
- Nothing in `flusher.py` enforces the batch-size threshold itself; whether a
  full buffer triggers an early flush elsewhere was not established
  (flusher notes, `fhir4ds/serve/flusher.py:111-117`).
- Whether generic (non-registry) resource writes go through the store's
  `put` and thus spuriously set the dirty flag — app.py notes
  (`fhir4ds/serve/app.py`).
- The tail of `writes.py` (lines 1001-1114) and `store.py` (line 501+) and
  `bulk_publish.py` (lines 501-516) were outside their documented line
  ranges; route-level symbol usage there is inferred from grep hits, not
  read (`fhir4ds/serve/writes.py`).
- Whether ViewDefinition update/delete (PUT/DELETE) is deliberately absent
  from `fhir4ds/serve/routes/viewdefinition.py` was not establishable from
  the file's notes.
- `ParametersBag._from_body_impl` is a dead duplicate of `from_body` with
  different error wording; whether it is kept intentionally
  (`fhir4ds/serve/parameters.py:237-285`) is undecided.
- Whether `iter_type_ndjson`'s eager-first-batch generator interacts safely
  with Starlette client-disconnect handling was not verifiable
  (`fhir4ds/serve/bulk_publish.py:364-397`).
- The file for a unit the parent listed as blocked was not documented: the
  notes directory contains no notes beyond the ones above, so any such gap
  (e.g. an uncovered `writes.py`/`store.py` tail) is listed here rather than
  guessed at.

