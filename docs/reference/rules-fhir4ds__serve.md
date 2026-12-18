# Rules — Serve layer

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/serve/AGENTS.md`. Each entry keeps its id
(`SV###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SV002 | Structure | fhir4ds/serve/AGENTS.md |
| SV003 | Rules | fhir4ds/serve/AGENTS.md |
| SV004 | Rules (phase 3) | fhir4ds/serve/AGENTS.md |

<a id="SV002"></a>

## Structure

| Module | Responsibility |
| --- | --- |
| `app.py` | `create_app(ServeConfig, connection=...)` — builds the FastAPI app, one shared DuckDB connection + `threading.Lock`, error handlers, conditional `$cql` mount |
| `config.py` | `ServeConfig` (host/port/database/source_table/sources/max_rows/data_root/cql_facade/cql_max_request_bytes), `ServeContext` (runtime bundle incl. `loaded_sources`), `context_for(request)` |
| `routes/health.py` | `GET /health` |
| `routes/capability.py` | `GET /metadata` (serves the derived document) |
| `routes/library.py` | Library CRUD + `$sqlquery-run` at instance/type/system level |
| `routes/viewdefinition.py` | ViewDefinition CRUD + `$run` at instance/type level |
| `routes/cql.py` | `POST /fhir/$cql` — the facade mount, its raw-body middleware, and its capability declaration |
| `sources.py` | `source` resolution: configured names, data-root paths (loaded once), dataset URIs (400) |
| `versioning.py` | **The versioning model, and the only place it lives**: `resources_base` (append-only), the latest-wins `resources` view, `_history`/vread reads, legacy-table migration, patient-ref extraction |
| `writes.py` | FHIR write surface: `POST /{type}`, `PUT`, `DELETE` tombstone, `GET`, `_history`, vread, `POST /Bundle`, `/admin/flush`, `/$bulk-publish`; `ResourceWriter` assigns `_seq` and `meta.versionId` |
| `store.py` | also holds the phase-3 publish store: `PublishStore` protocol, `TreeStore` (part naming, `meta/state.json`, dirty tracking), `LocalDirStore` |
| `hf_store.py` | `HfDatasetStore`: `snapshot_download` at boot, one `create_commit` per flush, one retry on a `409` parent conflict |
| `flusher.py` | `FlushManager`: pending buffer, 30 s / 50-row cadence, forced flush, health counters |
| `bulk_publish.py` | `$bulk-publish` feed: the SMART Scheduling Links manifest, the per-type NDJSON stream (its own DuckDB connection), dataset README and definition files. Path constants |
| `metadata.py` | `RouteSpec`, `cap_interaction`, `cap_operation`, `build_capability_statement` |
| `parameters.py` | FHIR `Parameters` body parsing → typed bag; `ParameterSpec` declarations |
| `execution.py` | Operation pipeline: validate → negotiate format → cap `_limit` → run under lock → serialize |
| `formats.py` | `json`/`ndjson`/`csv`/`parquet`/`fhir` encoders, format negotiation, `value[x]` encoding |
| `store.py` | `ResourceStore` (DuckDB table `serve_resource_registry`), canonical resolution, dependency resolver |
| `resources.py` | CRUD helpers (body validation, `searchset` Bundle, `_count`/`_offset`) |
| `errors.py` | `ServeError`, `Issue`, `OperationOutcome` builders, `DiagnosticCode` → HTTP status |
| `__main__.py` | `python -m fhir4ds.serve` — the slim entry point (no pandas) |

Capabilities live in `fhir4ds/operations/capabilities/`
(`sqlquery.py`, `viewdefinition_run.py`, shared `tabular.py`); the CLI entry is
`fhir4ds/cli/serve.py` (`fhir4ds serve`).


<a id="SV003"></a>

## Rules

- **Adapter only.** No engine logic here: translation/execution belongs to
  `fhir4ds.sqlquery` / `fhir4ds.viewdef`. If a change is needed there, change it
  there (with its own tests) rather than working around it in a route.
- **Every handler is a plain `def`.** DuckDB is synchronous; `async def` would
  block the event loop. All connection work goes through
  `ServeContext.run_locked`, which holds the one connection lock for the whole
  call.
- **`ResourceStore` never takes the lock.** Callers hold it. The SQLQuery
  runner resolves dependencies *while* holding it, so an internal lock would
  deadlock (`threading.Lock` is not reentrant).
- **Parameters are bound, never interpolated.** Values reach DuckDB only through
  the runner's prepared statements. Table names from config are validated as
  identifiers (`require_identifier`); column identifiers are never built from
  request data.
- **Errors are `OperationOutcome`s.** Raise `ServeError` (or a capability
  envelope with diagnostics); never return a bare `{"detail": ...}`. Status
  comes from `errors.STATUS_BY_DIAGNOSTIC_CODE`, issue codes from
  `ISSUE_CODE_BY_DIAGNOSTIC_CODE`.
- **No message-string matching.** Failure classification branches on exception
  types; a resolver miss is detected by walking `__cause__` for `LookupError`.
- **`/metadata` stays derived.** Declare a route's FHIR role with
  `@cap_interaction` / `@cap_operation` (below the `@router.*` decorator — the
  attribute must exist on the function before FastAPI registers it). Never
  hand-write operations into the document.
- **One copy of the IG's type table.** `SQL_TO_FHIR_VALUE_TYPE`
  (`operations/capabilities/tabular.py`); `formats.py` reads
  `ResultColumn.fhir_type` instead of re-deriving it.
- **The `$cql` facade is used, never re-implemented.** `routes/cql.py` calls
  `fhir4ds.cql.fhir_server.handle_cql_operation` and serializes with that
  package's `dumps_fhir_json`. `fhir4ds/cql/fhir_server/**` must stay
  byte-identical: it is the surface `cqframework/cql-tests-runner` drives, and
  `tests/test_cql_facade.py` compares both servers' status **and** body for ten
  request shapes. Never "fix" a facade behavior from this side.
- **The `$cql` route declares no body parameter on purpose.** FastAPI parses
  `application/*+json` bodies itself (and answers malformed JSON in its own
  words), which breaks byte parity with `fhir4ds cql-server`. `RawBodyCapture`
  buffers the raw body for that one path into `scope["state"]` and the handler
  decodes it. Adding `body: dict = Body(...)` back would silently restore the
  divergence.
- **Anything that touches the connection happens under `ServeContext.lock`,
  including constructors.** `FHIRDataLoader.__init__` issues SQL (table +
  `resolve()` macro); building it outside the lock deadlocks concurrent
  path-source requests inside DuckDB. Found by
  `test_concurrent_path_source_requests_load_once` — keep that test.
- **`source` paths are confined to `--data-root`.** `sources.py` resolves and
  re-checks containment (`..` included) before touching the filesystem; a
  request may only name a path the deployment exposed. Dataset URIs (`hf://`)
  are a typed 400, not a crash and not a silent empty query.


<a id="SV004"></a>

## Rules (phase 3)

- **One versioning model.** `versioning.py` owns the base table, the view and the
  history queries. Reads, writes and the SQL-on-FHIR path all go through the
  `resources` **view**; do not add a second "latest" query anywhere, and never
  write to `resources` directly (it is a view).
- **`_seq` is assigned by the writer and never reused.** It resumes at
  `max(local log max(_seq), published meta/state.json seq)`. A buffered-but-unknown
  row leaves a gap, which is correct; renumbering is not.
- **Writes hold the connection lock; the flush loop does not.** `ResourceWriter`
  methods and `apply_bundle` run inside `ServeContext.run_locked`. `FlushManager`
  only touches its own buffer lock and the store's files/network, so a Hub
  round-trip never blocks a request.
- **A transaction bundle is one DuckDB transaction.** `apply_bundle` wraps the
  entries in `BEGIN`/`COMMIT`/`ROLLBACK`; publish rows are handed to the flusher
  only after `COMMIT`, so an aborted bundle publishes nothing.
- **Generic resource routes are registered last.** FastAPI matches in
  registration order; `/Library/{id}`, `/ViewDefinition/{id}` and the operations
  must keep winning over `/{type}/{id}`. `POST /Bundle`, `/$bulk-publish` and
  `/admin/flush` are registered before `/{type}` for the same reason.
- **Status codes are FHIR's** (`201`/`200`/`204`/`410`/`412`/`415`), not `202`.
  The brief's `202 {accepted, pending}` would contradict its own FHIR surface
  table; buffer state rides `X-Pending-Commits`, `/health` and `/admin/flush`.
  See `docs/design/serve-writes.md` decisions 1-6.
- **The token is never in this package.** `HfDatasetStore` passes `token=None`
  and lets `huggingface_hub` read `HF_TOKEN`; nothing logs or stores it, and the
  unit suite must pass with no token at all (`LocalDirStore`).
- **Search is an explicit subset and refuses the rest.** `search.py` supports
  `_id`, `identifier` plus the non-filter `_count`/`_offset`/`_format`; any
  other parameter is `400 not-supported`. Never "just ignore" an unknown
  *filter* — an unfiltered answer that looks filtered is the worst failure mode
  here. `_format` is the deliberate exception (representation, not result set;
  every client sends it). A new parameter must land in `parse_search` **and**
  `condition_sql` together.
- **Conditional create/update decide and act inside ONE `run_locked` section.**
  Splitting the match check from the write is a check-then-act race under
  concurrent requests (sync handlers interleave between lock acquisitions);
  `test_conditional_create_is_atomic_under_concurrency` pins it.
- **Bundle `entry.request.ifMatch` is a STRING** (FHIR form). A non-string is a
  400, never silently dropped — the first implementation ignored the
  precondition entirely and its own test encoded the wrong shape.
- **`DELETE` takes no Content-Type** (no body). Only `POST`/`PUT` enforce 415.
- **Generic writes refuse registry-owned types.** `Library`/`ViewDefinition`
  are `400 not-supported` on the generic routes; the registry owns their
  canonical handling. Do not "helpfully" route them into the log.
- **Publish only to `fhir4ds/bulk-publish-demo-data`.** Other `fhir4ds/*` and
  `joelmontavon/*` repositories belong to other teams. The demo repository is
  **private today**: its Hub API and every `resolve` URL answer `401` to an
  anonymous client (that is why the dataset's own manifest copy could never be
  a working feed). Data must stay synthetic regardless — the repository could
  be made public without a history rewrite, and published resource bodies are
  permanent.
- **`$bulk-publish` is SMART Scheduling Links 1.0.0, not Bulk Data `$export`.**
  The manifest is `{transactionTime, request (URL **string**), output[], error[]}`
  with one `output` entry **per resource type** naming
  `/bulk-publish/<Type>.ndjson`; there is no `requiresAccessToken`. Files carry
  no `$` in the path, are public (§sched-9) and `Accept`-independent
  (§sched-2/§sched-3), and both routes send `Cache-Control: max-age` (§sched-5)
  plus `Vary: X-Forwarded-Proto, Host` (RFC 9111 §4.1: the advertised URLs
  depend on those headers, and the response is cacheable).
  The type file streams the store's local snapshot over its OWN DuckDB
  connection — never the server lock. Before the body starts it runs
  `count(*) … WHERE resourceType = ?` over the whole `read_parquet(...)` list
  (`bulk_publish.count_published_rows`): that reading scan opens every part's
  footer and the payload column's validity, so an unreadable part is a status
  code instead of a truncated `200`, and its count answers the type's `404` in
  the same pass. `LIMIT 0` does **not** work here — it short-circuits the plan
  and reads no file at all (REV-65-001). The stream is then OPENED before the
  response too (`iter_type_ndjson` fetches its first batch eagerly), which
  closes the window between the count and the first `fetchmany`; a part that
  disappears *during* the body is still a truncated `200`, and that is
  unavoidable while streaming (no in-repo path deletes a part: the store is
  append-only and the snapshot root is stable, so it needs an external actor;
  REV-005). Parts are listed once and that list
  feeds the stream. Advertised types go through the same
  `RESOURCE_TYPE_PATTERN` the route enforces (log-and-skip the rest), so the
  manifest never names a URL the route answers `400` for; a type name is
  percent-encoded into the path. A non-type name is a 400, an absent type a 404,
  unreadable parts a 422 whose body says only that (the paths and SQL go to the
  log — both routes are public), and a manifest whose *every* part is unreadable
  is a 422, never a `200` with an empty `output`. The dataset carries **no**
  manifest: it could not be a working feed (private repo, parquet parts), and a
  document named `$bulk-publish` that is not a manifest misleads clients. The
  store only adds files, so a dataset published by an older release may still
  hold a stale `$bulk-publish`; the README says so instead of claiming it does
  not exist. Tests name their clause: `tests/test_bulk_publish_files.py`.



