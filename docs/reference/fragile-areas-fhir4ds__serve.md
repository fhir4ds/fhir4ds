# Rules — Serve layer

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/serve/AGENTS.md`. Each entry keeps its id
(`SV###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SV005 | Known Fragile Areas | fhir4ds/serve/AGENTS.md |

<a id="SV005"></a>

## Known Fragile Areas

- **FastAPI/Starlette route enumeration.** Starlette ≥1.6 wraps included
  routers in `_IncludedRouter`, so `app.routes` is *not* flat; older versions
  are. `metadata.collect_route_specs` walks the tree and unwraps
  `original_router`, with `DECLARED_ROUTE_SPECS` as a fallback so `/metadata`
  can never silently empty out. Re-check this when bumping FastAPI: a version
  that changes the wrapper shape must not break discovery.
- **`$` in path segments.** `/Library/$sqlquery-run` and
  `/Library/{id}/$sqlquery-run` coexist because they differ in segment count.
  Do not add a `/{id}/...` route that could shadow a fixed `$` path.
- **Request bodies must stay tolerant.** FastAPI decodes
  `application/json`/`application/fhir+json` bodies to a dict but hands raw
  bytes for other content types, so handlers type the body as
  `Optional[Any] = Body(default=None)` and `parameters.decode_json_body`
  normalizes bytes | str | dict | None. Tightening that annotation to `dict`
  breaks curl-style clients.
- **URL router order matters for `{id}` vs `$op`.** Register fixed operation
  paths from the same router as their resource routes; FastAPI matches in
  registration order.
- **`ServeConfig.max_rows` capping is silent** (IG: returning fewer rows is not
  an error). Never turn a cap into a 4xx.
- **`_format=fhir` is a 422 minefield.** A column whose SQL type has no
  `value[x]` mapping must 422 *even when every value is NULL* (`to_parameters`
  checks columns first, not values), and duplicate column names 422 for
  parquet. Flat formats tolerate both.
- **`to_parquet` declares the schema from the cursor types**, not from the
  values: values are normalized (tz-aware datetimes → UTC, string fallback for
  exotic types). A new DuckDB scalar type will silently land in the string
  fallback — add it to `_arrow_type` if that matters.
- **Instance-level operations must reject the type-level parameters**
  (`queryReference`/`queryResource`, `viewReference`/`viewResource`) with 400;
  the path identifies the resource.
- **`resource` / `patient` / `group` / `_since` are declared
  `supported=False`.** They 400 with `not-supported` so clients are never left
  believing a filter was applied. Remove the flag only when the filter is
  implemented.
- **`source` only routes to configured tables** (`ServeConfig.sources`,
  `NAME=TABLE` on the CLI). A fixture SQLView that hardcodes `resources` will
  ignore it — documented, not a bug.
- **`getResourceKey()` columns must declare `type: "string"`.** Declaring `id`
  trips the viewdef runtime type guard (`type().name` for a computed string is
  `String`). The fixture views show the working form.
- **The `fhir4ds` console script cannot serve a `[serve]`-only install.**
  `fhir4ds/cli/main.py` imports every subcommand, and `dqm` needs pandas (the
  `[measures]` extra). The container therefore runs
  `python -m fhir4ds.serve` (`__main__.py`), which builds the same parser and
  calls the same `run()`. `tests/test_slim_entrypoint.py` pins that pandas is
  never imported by that path — do not "simplify" it back to the console script.
- **`RawBodyCapture` replays the body once, then answers `http.disconnect`** to
  anything that keeps reading. That matches Starlette's own buffering
  middleware contract; a hand-written loop that echoes `receive()` afterwards
  can hang on an exhausted stream.
- **uvicorn logs to stderr by default.** The image passes
  `--log-config /app/uvicorn-log.json` (uvicorn's default config with handlers
  pointed at `sys.stdout`) so `docker logs` shows a single unbuffered stream.
  Do not drop that flag while "simplifying" the CMD.
- **A flush failure after the local commit is an UPLOAD retry, not a re-buffer.**
  `FlushManager._handle_failure` checks `store.current_seq()` before re-prepending
  rows: rows already written to the tree stay there and only `retry_publish()`
  is retried. Re-buffering them would write a second part and double-publish
  once new rows join the batch (`test_upload_failure_does_not_double_publish`).
  Any new store must implement `pending_files()`/`retry_publish()` honestly.
- **Version ids are global `_seq`, not per-resource counters.** A second version
  of the third resource is `W/"4"`, not `W/"2"`; tests that assume per-resource
  numbering are wrong (one did).
- **`GET /{type}` is registered before `GET /{type}/{id}`** but after every
  phase-1/2 router: `/Library`, `/ViewDefinition`, `/metadata`, `/health`,
  `/openapi.json`, `/docs` all keep winning by registration order. Adding a new
  single-segment route means checking that list.
- **The latest-wins view introduces no row order.** `row_number()` decides
  *which* row survives, not the order rows come back in, so ViewDefinition and
  SQLQuery output order can differ from insertion order. Tests must assert
  membership, never position (three phase-1 tests were order-dependent and were
  corrected in phase 3).
- **Migration runs once, at boot.** `ensure_schema` folds a legacy plain
  `resources` table into `resources_base` and drops it. If a future change makes
  `resources` a table again (e.g. a loader call on a fresh connection), the next
  boot re-migrates with fresh `_seq` values — fine, but never delete
  `resources_base` while a dataset holds later versions.
- **`apply_bundle` opens a DuckDB transaction.** Anything that nests a bundle
  inside another transaction (or holds the lock while calling it) will fail
  loudly; do not call it from inside another `run_locked`-held helper.
- **`FHIR4DS_HF_INTEGRATION=1` + `HF_TOKEN` is the only live-Hub path.**
  `test_store_hf.py` stubs `huggingface_hub` for the retry semantics (they run
  everywhere) and skips the publish otherwise. The live test writes to the
  public demo repo — keep its data synthetic and its ids run-scoped.
- **Path-source tables are cached per app, not per connection.**
  `ServeContext.loaded_sources` maps `serve_source_<digest>` → path; two apps
  over one connection each re-load once (the loader's delete-before-insert makes
  that idempotent). Do not move the cache to module scope: tests and the CLI
  rely on per-app isolation.


