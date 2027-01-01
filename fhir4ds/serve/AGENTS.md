# fhir4ds/serve — working notes

Architecture page: [docs/architecture/fhir4ds__serve.md](../../docs/architecture/fhir4ds__serve.md).

## Where things are

- App assembly and boot: `fhir4ds/serve/app.py` (`create_app` is the
  composition root); config/context in `fhir4ds/serve/config.py`.
- HTTP routes: `fhir4ds/serve/routes/` (registry CRUD and operations);
  generic `/{type}` write routes live in `fhir4ds/serve/writes.py`.
- Operation pipeline: `fhir4ds/serve/execution.py` (validate → format →
  cap → run under lock), `fhir4ds/serve/parameters.py`,
  `fhir4ds/serve/formats.py`, `fhir4ds/serve/sources.py`.
- Versioning and storage: `fhir4ds/serve/versioning.py` (base table +
  latest-wins view), `fhir4ds/serve/store.py` (registry + publish stores),
  `fhir4ds/serve/hf_store.py`, `fhir4ds/serve/rehydrate.py`.
- Publication and feed: `fhir4ds/serve/flusher.py`,
  `fhir4ds/serve/bulk_publish.py`.
- Errors: `fhir4ds/serve/errors.py` — build every failure with its helpers
  (`bad_request`, `not_found`, `unprocessable`, `unsupported`), never raise
  bare HTTP exceptions.

## Rules to keep

- Handlers are plain `def`, never `async def` — DuckDB is synchronous
  (`fhir4ds/serve/app.py:5-6`).
- All connection work goes through `context.run_locked`
  (`fhir4ds/serve/config.py:247-280`); `ResourceStore` must never take the
  lock itself (`fhir4ds/serve/store.py:18-20`).
- Registering a new router? Update `ROUTERS` in
  `fhir4ds/serve/routes/__init__.py:12-18` and re-check precedence: fixed
  `$`-paths and registry routes must beat generic `/{type}` routes.
- Capability decorators go BELOW the `@router.*` decorator
  (`fhir4ds/serve/metadata.py:77-84`).
- Keep heavy imports lazy: no FastAPI at package import
  (`fhir4ds/serve/__init__.py:36-41`); `duckdb`/`huggingface_hub`/`pyarrow`
  only inside functions (`fhir4ds/serve/bulk_publish.py:250`,
  `fhir4ds/serve/formats.py:267-269`).
- A new search parameter must be added to `parse_search` AND `condition_sql`
  together (`fhir4ds/serve/search.py:14`) — unknown filters are a 400, never
  ignored (`fhir4ds/serve/search.py:66-71`).
- Seq is global, writer-assigned, never reused; after rehydration call
  `ResourceWriter.advance_to` (`fhir4ds/serve/writes.py:118-128`).
- Publish-store implementations must report `pending_files`/`retry_publish`
  honestly or upload retries double-publish
  (`fhir4ds/serve/store.py:399-410`).
- Parquet part paths passed to DuckDB must be absolute
  (`fhir4ds/serve/bulk_publish.py:201-215`).

## Traps

- Registry-owned types (`Library`, `ViewDefinition`) are refused on generic
  routes and inside bundles (`fhir4ds/serve/writes.py`).
- Create on a tombstoned id is allowed and 201; existence checks must branch
  on `deleted` (`fhir4ds/serve/writes.py:143`,
  `fhir4ds/serve/versioning.py:168`).
- Conditional create/update must match and write in ONE `run_locked` section
  (`fhir4ds/serve/writes.py:870-879`).
- Three different `RESOURCE_TYPE_PATTERN` constants exist
  (`writes.py:430`, `search.py:28`, `bulk_publish.py:88`) — not one shared
  definition.
- `extract_patient_ref` has three near-copies in the repo
  (`fhir4ds/serve/versioning.py:220-243`,
  `fhir4ds/cql/loader/fhir_loader.py:418`); a doctrine change must touch all.
- The `$cql` facade must stay byte-identical to `fhir4ds cql-server`; do not
  add a FastAPI body parameter (`fhir4ds/serve/routes/cql.py:12-22`).
- The health endpoint must stay lock-free (`fhir4ds/serve/routes/health.py:3-5`).
- The admin key is immutable at runtime; the persisted key snapshot wins
  over env bootstrap keys (`fhir4ds/serve/auth.py:78`,
  `fhir4ds/serve/auth.py:299`).
- `manage_keys` swallows key-state persistence failure deliberately
  (`fhir4ds/serve/writes.py:795-796`) — read the comment before "fixing".
- Interrupt detection matches the `"InterruptException"` type name by string
  (`fhir4ds/serve/execution.py:307`) — renaming the class silently breaks
  the 408 mapping.
- Route strings and media types in `parameters.py` are prose, not symbols;
  don't backtick-quote them into new docs.

## Testing and procedures

```
python3 -m pytest fhir4ds/serve/tests -q
python3 -m pytest fhir4ds/cql/tests/unit -q       # the facade's own suite, unchanged
python3 -m ruff check fhir4ds/serve fhir4ds/operations/capabilities/ fhir4ds/cli/
python3 fhir4ds/serve/tests/container_smoke.py    # docker build + run + 24 probes
```

The container smoke needs a Docker daemon and is a script, not a pytest module; the live Hub publish test (`test_store_hf.py`) runs only with `FHIR4DS_HF_INTEGRATION=1` and `HF_TOKEN` (SV007).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__serve.md](../../docs/architecture/fhir4ds__serve.md) |
| Package invariants and doctrine | [invariants-fhir4ds__serve.md](../../docs/reference/invariants-fhir4ds__serve.md) |
| Rules a maintainer must keep (3 sections) | [docs/reference/rules-fhir4ds__serve.md](../../docs/reference/rules-fhir4ds__serve.md) |
| Procedures and commands (2 sections) | [docs/reference/procedures-fhir4ds__serve.md](../../docs/reference/procedures-fhir4ds__serve.md) |
| Behaviours verified correct (NOT A BUG) (1 section) | [docs/reference/not-a-bug-fhir4ds__serve.md](../../docs/reference/not-a-bug-fhir4ds__serve.md) |
| Known fragile areas (1 section) | [docs/reference/fragile-areas-fhir4ds__serve.md](../../docs/reference/fragile-areas-fhir4ds__serve.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (SV001) | Title and intro: what the serve layer is (SQL-on-FHIR v2 operations, registries, CapabilityStatement, $cql facade, write surface) and where its design doc and container assets are. | [text](../../docs/reference/procedures-fhir4ds__serve.md#SV001) |
| (SV002) | Structure: module-by-module responsibility table of fhir4ds/serve (app, config, routes, versioning, writes, stores, flusher, bulk_publish, execution, formats, errors, __main__) and where the capabilities live. | [text](../../docs/reference/rules-fhir4ds__serve.md#SV002) |
| (SV003) | Rules: adapter only, plain def handlers under ServeContext.run_locked, ResourceStore never takes the lock, parameters bound never interpolated, OperationOutcome errors, no message-string matching, /metadata stays derived, one … | [text](../../docs/reference/rules-fhir4ds__serve.md#SV003) |
| (SV004) | Rules (phase 3): one versioning model, _seq never reused, writes hold the lock and the flush loop does not, bundle is one transaction, route registration order, FHIR status codes, token never in this package, search refuses … | [text](../../docs/reference/rules-fhir4ds__serve.md#SV004) |
| (SV007) | Validation commands: pytest over serve tests and the cql facade suite, ruff on touched files, the container smoke script, the live Hub publish test. | [text](../../docs/reference/procedures-fhir4ds__serve.md#SV007) |

## v0.0.31 rules (HTTP spec)

- Version ids are ASCII digits (`writes.py::is_version_id`): `str.isdigit()` alone
  accepts `²` and `２` and `int()` then raises or re-reads them.
- A request body carrying `NaN` / `Infinity` (as a token or as an already decoded
  float) is a 400 `structure` (`parameters.py::decode_json_body`): the server only
  emits and stores RFC 8259 JSON.
- Deleting an already deleted resource answers 204 with no new version
  (`writer.delete(..., idempotent=True)`); a never-existing id stays 404.
- A conditional update whose one match has another id than the body is a 400.
- A body whose `meta` is not a JSON object (a scalar, an array or null) is a 400 `value`
  on `meta` (`resources.py::require_object_meta`), on every write path, never a 500.
- Every response that carries a resource sends `Last-Modified` from
  `meta.lastUpdated` (`writes.py::last_modified_header`).
- `HEAD /{type}/{id}` and `HEAD /health` answer with the GET status and headers.
- `_offset` is bounded to a 64-bit integer (400 beyond).
- Rehydration restores one `_seq` once per part (`QUALIFY row_number() ... = 1`).

## v0.0.33 rules (Domain 13)

- Search AND/OR is R4 `search.html` §3.1.1.1-3.1.1.2: a repeated parameter
  ANDs, a comma list inside ONE parameter ORs (`search.py::SearchQuery.identifier_groups`).
- Resource read/search/history negotiate (`writes.py::representation_media_type`):
  `_format` wins, then `Accept`; only `application/fhir+json` and `application/json`
  are produced (the latter answered as that type), anything else is a 406 `not-supported`.
  A `q` that is not a qvalue (RFC 9110 §12.4.2: `nan`, `inf`, `2`, text) weighs 0.
- A transaction bundle whose entries repeat a `type/id` identity is a 400 and applies
  nothing (R4 http.html §3.1.0.11.2); a `batch` keeps ordered semantics.
- A JSON write body is decoded and validated ONCE, from the raw bytes:
  `GuardMiddleware` joins the chunks, runs `parameters.parse_json_body`
  (encoding detected per RFC 8259 §8.1 through `json.detect_encoding` — UTF-8,
  UTF-16, UTF-32 — `parse_constant` refusing `NaN`/`Infinity` per §6,
  `object_pairs_hook` refusing a repeated key per §7 → 400 `structure` naming
  it) and publishes the document under `scope["state"]`; every body-taking
  route consumes it through `body: Any = Depends(parsed_json_body)`, never
  `Body(default=None)` (the framework's decode is last-wins and UTF-8-only).
  Without a JSON content type the guard does not read the body and the same
  dependency parses it (generic writes answer 415 first).
- `_count`/`_offset` match the FHIR `integer` regex (`resources.py::FHIR_INTEGER_PATTERN`).
- Every 401 carries `WWW-Authenticate: Bearer realm="fhir4ds"`; every 405 keeps its `Allow`.
- `HEAD /bulk-publish/{Type}.ndjson` mirrors GET (FastAPI does not derive HEAD from GET).

