# fhir4ds.devserver — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

fhir4ds.devserver implements the cleanroom dev server behind the `fhir4ds dev` command (`run_dev_server`, entry from `fhir4ds/cli/dev.py:75`). It is a stdlib `http.server`-based, single-user (127.0.0.1) HTTP server with a WebSocket events/run channel, serving the CQL cleanroom UI and a thin JSON API over the evaluation capabilities of fhir4ds.operations. Around that core it provides: workspace discovery and a polling file watcher, a lock-serialized DuckDB evaluation kernel, a notebook-cell model over plain `.cql` files, a per-patient expected-results store, MADiE package import/export, terminology (VSAC/UMLS) integration, a run-history log, and a one-time legacy→FHIR-type workspace migration.

Design constraints asserted throughout the notes: stdlib-only server (no web framework, dependency-free RFC 6455 implementation in `fhir4ds/devserver/ws.py`), errors reported as HTTP 200 `ok=false` envelopes plus diagnostics rather than 4xx/5xx, secrets never stored or echoed (only env-var *names*), and the workspace itself treated as mostly read-only except for clearly delimited write routes.

## Module map

### `fhir4ds/devserver/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | Package init; eagerly re-exports config symbols, lazily resolves `run_dev_server` so importing the package stays light. | `DevConfigError`, `DevServerConfig`, `load_config`, `run_dev_server` (via `__getattr__`) |
| `config.py` | Builds the effective `DevServerConfig` by merging convention dirs, the workspace fhir4ds.toml `[dev]`/`[terminology]` tables, and CLI flags; terminology connectivity settings. | `load_config`, `DevServerConfig`, `DevConfigError`, `TerminologySettings`, `terminology_settings`, `CONVENTION_DIRS`, `TYPE_CONVENTION_DIRS` |
| `api.py` | The 4469-line HTTP module: response envelope/diagnostic helpers, `_Handler` with all routes (`do_GET`/`do_POST`), WebSocket events/run channel, static UI serving, server factory and the blocking `run_dev_server` entry point. | `run_dev_server`, `create_server`, `DevHTTPServer`, `_Handler`, `do_GET`, `do_POST`, `_envelope`, `_diag`, `_serve_static`, `_websocket_events`, `_execute_cell_run`, `_route_translate`, `_route_evaluate`, `_route_tests_run`, `_route_measure_run` |
| `kernel.py` | The evaluation kernel: one DuckDB connection with workspace datasets/valuesets loaded, op-lock serialized; pointer-swap restart manager. | `Kernel`, `KernelManager`, `Kernel.locked`, `Kernel.evaluate`, `Kernel.translate`, `Kernel.verify`, `Kernel.explain`, `Kernel.libraries_for` |
| `discovery.py` | Scans the workspace into a `WorkspaceSnapshot`: libraries (parsed CQL), valuesets, measures, datasets, views; tolerant of malformed input. | `scan_workspace`, `WorkspaceSnapshot`, `LibraryFile` |
| `watcher.py` | Stdlib polling watcher diffing workspace snapshots (mtime+size) and fanning out typed events to subscriber queues. | `Watcher`, `EventBus`, `WorkspaceEvent`, `Watcher.rescan`, `POLL_INTERVAL` |
| `cells.py` | Notebook-cell model: splits a `.cql` library on `// # %%` markers, per-cell dependency graphs from the AST, in-memory per-connection cell sessions with run planning and composition. | `split_cells`, `CellSession`, `CellSessionRegistry`, `CellRecord`, `dependency_closure`, `refs_of`, `ParsedCell`, `ParsedLibrary` |
| `ws.py` | Minimal stdlib-only RFC 6455 codec for the server→client events channel (server frames unmasked; client frames masked). | `accept_key`, `encode_text_frame`, `encode_close_frame`, `encode_pong_frame`, `read_client_frame`, `WsEOF`, `event_json` |
| `workspace_types.py` | The FHIR-type workspace layout (Library/, ValueSet/, `Patient/<id>/…`), one-time legacy migration with _attic/ archiving, lenient JSON read/write, ndjson normalize-on-ingest. | `migrate_workspace`, `normalize_ndjson_ingest`, `read_resource`, `write_resource`, `list_patient_ids`, `test_cases_list`, `FHIR_TYPE_FOLDERS`, `is_legacy_workspace` |
| `expected_store.py` | Per-patient expected-results store persisted as cqfm-test-cases-style MeasureReport JSON files; canonical `MeasureReport/<measure>/<pid>.json` layout, legacy layout read-only. | `save_expected_report`, `load_expected_reports`, `delete_expected_report`, `build_expected_report`, `parse_expected_groups`, `patient_from_report`, `is_test_case_report`, `IS_TEST_CASES_URL` |
| `madie_import.py` | The two MADiE ZIP importers: measure package (CQL/valuesets/measures) and test-case ZIP (patient bundles + trailing expected MeasureReport); writes files then rescan + publish "changed". | `import_package_zip`, `import_tests_zip`, `is_expected_measure_report`, `IS_TEST_CASES_URL`, `CQFM_TEST_CASES_PROFILE` |
| `madie_export_closure.py` | Builds a closure-driven MADiE export package zip (Measure, CQL include closure, referenced ValueSets, test patients, expected reports) as in-memory bytes. | `export_measure_closure_zip`, `_include_names`, `_resolve_measure`, `_expected_reports` |
| `resources.py` | Slice-1 helpers: regex-based CQL header surgery (parameter declarations) and in-memory ValueSet table editing; zero-write by doctrine. | `parse_parameters`, `upsert_parameter`, `delete_parameter`, `header_info`, `apply_valueset_edit`, `validate_valueset_edit`, `valueset_used_by`, `ValueSetEdit`, `ParameterInfo` |
| `toml_writer.py` | Text-level line-oriented editor for fhir4ds.toml: replaces/appends exactly one `[section]` while keeping all other bytes identical (tomllib cannot serialize). | `write_section`, `_render_value`, `_toml_string`, `_section_re` |
| `runlog.py` | Append-only per-workspace run-history JSONL (`.runlog.jsonl`), capped at 500 events / 256 KB with oldest-third prune; stores SHA digests, never SQL/library bodies. | `RunLogStore`, `RunLogStore.record`, `RunLogStore.load`, `RunLogStore.clear`, `_sha`, `MAX_EVENTS`, `MAX_BYTES` |

The package splits into four cooperating layers. **Config/entry** (`__init__.py`, `config.py`, `toml_writer.py`): `load_config` resolves directories and terminology settings, and the TOML writer lets the API persist config edits without corrupting the file. **Workspace state** (`discovery.py`, `watcher.py`, `workspace_types.py`): discovery produces the snapshot the watcher diffs; the watcher publishes events the API forwards over the `ws.py` WebSocket channel; `workspace_types.py` owns both the one-time migration run at startup and the ongoing ndjson normalize-on-ingest triggered by data writes. **Evaluation core** (`kernel.py`, `cells.py`, `resources.py`, `runlog.py`): the kernel wraps the DuckDB connection behind a lock that every route must hold; cells compose edited tabs into synthetic libraries on that kernel; resources.py is pure in-memory text/dict surgery whose writes are decided by the API layer; runlog records digests of what ran. **FHIR content routes' helpers** (`expected_store.py`, `madie_import.py`, `madie_export_closure.py`): expected-store persistence is shared by the test loop, the MADiE importers write into the workspace then rescan, and the closure exporter reads the workspace without writing it.

## How it fits together

1. **Startup** — `run_dev_server` (`api.py`, lines 4001-4469) migrates a legacy workspace layout via `migrate_workspace` (failures swallowed with a printed notice), scans the workspace with `scan_workspace`, builds a `KernelManager` (which loads datasets/valuesets onto a DuckDB connection), spawns best-effort warm translation of the primary library, starts the `Watcher` + `EventBus`, creates the server via `create_server` (picking cleanroom vs legacy mode from a `.cleanroom` marker) and serves forever (`api.py:4450-4469`).
2. **Config resolution** — every startup/reload goes through `load_config`, which appends convention dirs, fhir4ds.toml `[dev]` entries and CLI flags in that order; terminology settings come from `[terminology]` plus env overrides.
3. **Request handling** — `_Handler` dispatches `do_GET` (read-only routes: patients, valuesets, views, schema, run history, filesystem browse, static UI) and `do_POST` (~25 `/api/*` endpoints: translate, evaluate, verify, explain, measure run/compare/baseline, tests expected/capture/run, MADiE import/export, terminology, resource builder, patient save). Failures return HTTP 200 `ok=false` envelopes with diagnostics. Before dispatch, both methods call `_reject_untrusted_request` (403 for a non-loopback `Host` or an `Origin` other than `http://<Host>`); every file a route serves, reads or deletes is resolved through `sandbox.resolve_inside` against its allowed root(s) (`_serve_static`, `_workspace_member`, `_baseline_dir`), and the valueset edit runs its read-modify-write under `sandbox.file_lock` with `sandbox.atomic_write_text`.
4. **Evaluation** — routes resolve the library set via `_resolve_main` (inline edited tabs win, disk backfills the rest), then call Kernel.translate/evaluate/verify/explain inside `with kernel.locked():`. The kernel is the only path to DuckDB; fhir4ds.operations does the actual work.
5. **Workspace edits** — write routes (valueset edit, resource save/replace, patient save, terminology import, expected reports, MADiE import) write files, then rescan and publish `changed`/`data-hint`/`stale` events on the bus. Data-dir changes only emit `data-hint` — they never auto-reload the kernel (`watcher.py:184-189`); a kernel restart (`KernelManager.restart`, pointer swap) reloads valuesets and clears staleness.
6. **Live channel** — /api/events upgrades to WebSocket; `_websocket_events` subscribes to the bus, pushes JSON frames (mode nonce detects stale handshakes), and executes cell runs inline on the socket thread with a cap-1 latest-wins queue.
7. **Test loop** — capture seeds expected MeasureReports from actual results; run evaluates and diffs actual vs expected per patient/population code, logging to the runlog; MADiE import/export round-trips packages with the closure exporter.
8. **Shutdown** — retired kernels are deliberately never closed (see invariants); the watcher thread is stopped with a 5 s join.

## Dependencies

**Into the package (what it imports):**
- fhir4ds.operations — the evaluation seam: `evaluate_library`, `translate_cql`, `run_tests`, `explain_patient`, `load_dataset`, `flatten_view`, `measure_report_from_rows`, `output_columns_from_measure`, `fhirpath_eval`, `validate_resource`, `OperationError`, and fhir4ds.operations.envelopes (`LibraryText`, `DatasetSpec`).
- fhir4ds.cql — `parse_cql`, the translator, terminology adapters (`vsac_adapter`, `umls_adapter`), and a loader private helper `_extract_codes_from_valueset_resource` (imported under its underscore name at `api.py:1764` and `api.py:2222`).
- fhir4ds.cli — the reverse: `fhir4ds/cli/dev.py` calls `load_config` and `run_dev_server` (`fhir4ds/cli/dev.py:56`, `:75`).
- Third-party: `duckdb` (best-effort version chip; reached only through the package connection factory from `kernel.py`), `tomli` on Python 3.10.

**Out of the package (what imports it):**
- fhir4ds.cli.dev (the `fhir4ds dev` command).
- fhir4ds.devserver.tests (26 test modules under `fhir4ds/devserver/tests/`).
- The cleanroom web clients (`web/dev-server/src/http-transport.ts`, `web/cql-cleanroom/src/lib/cell-deps.ts`) consume the HTTP/WS contract and mirror cell dependency logic in TypeScript; `web/dev-server/src/transport.ts` has an unrelated same-named `WorkspaceEvent` interface.

## Resources

- **Workspace root** (read heavily): `*.cql` libraries, `*.json`/`*.ndjson` datasets, valuesets, measures, views, `Patient/<id>/` trees, fhir4ds.toml, bundled `examples/*-workspace`.
- **Written by the server** (the exceptions to its mostly read-only posture): `[terminology]`/`[dev]` sections of fhir4ds.toml (via `toml_writer.py`), expected MeasureReports under the canonical expected root, valueset JSON files (edit/import routes), ndjson dataset files and `Patient/<pid>/` canonical files (builder/patient routes), MADiE imports (cql/, valuesets/, measures/, `Patient/<pid>/` or legacy data/), package zips saved to user-chosen folders, `.runlog.jsonl`, and _attic/ archives during migration/ingest.
- **In-memory only**: SQL-text store (50-entry cap), cell sessions, terminology endpoint holders, browse-roots cache (30 s TTL).
- **Static UI**: served from `fhir4ds/devserver/static-cleanroom/` snapshot or web/cql-cleanroom/dist (build artifact, not committed; whichever is newer; `FHIR4DS_CLEANROOM_ROOT` env override), legacy shell from `fhir4ds/devserver/static/`.
- **Environment**: `UMLS_API_KEY` / `FHIR4DS_VSAC_API_KEY` (names configured in config, read lazily), `FHIR4DS_TERMINOLOGY_PROVIDER`, `FHIR4DS_TERMINOLOGY_URL`, `FHIR4DS_UMLS_API_KEY`, `FHIR4DS_CLEANROOM_ROOT`.

## Invariants and traps

Deduplicated across notes; each with its establishing reference.

1. **Every DuckDB touch must hold the kernel op lock.** Overlapping executes across request threads previously corrupted the interpreter; use `with kernel.locked():`, never raw `Kernel.conn` (`kernel.py:42-46`).
2. **Retired kernels are never closed.** Closing raced in-flight requests (use-after-close SEGV) and GC finalized a connection on an arbitrary thread; one leaked connection per restart is the accepted cost — do not "fix" it (`kernel.py:216-218`, `kernel.py:227-233`).
3. **Failing routes answer HTTP 200 with `ok=false` envelopes + diagnostics, not 4xx/5xx** (e.g. `api.py:2009`, `api.py:512-524`, `api.py:2637`); only malformed bodies get 400 (`api.py:2306`). Clients must branch on the envelope.
4. **Data-dir changes never auto-reload the kernel** — they emit `data-hint` only; every write route publishes a `data-hint` and expects an explicit kernel restart (`watcher.py:184-189`, `api.py:3632`).
5. **Workspace switch reloads must poke `watcher._cfg` directly**, rescan with `silent=True`, and rotate the server `mode_nonce` so stale WebSocket embeds disconnect (`api.py:1018`, `api.py:1021`, `api.py:1029`).
6. **API-key doctrine: only env-var *names* are ever stored, validated, or echoed** — never the key value (`config.py:199-203`, `api.py:565-571`, `api.py:405-431`). Same for API keys never passing through `toml_writer.py` (`toml_writer.py:15-16`).
7. **isTestCases detection is duplicated, not shared**: `expected_store.py` redefines `IS_TEST_CASES_URL` locally instead of importing `madie_import.py`'s, and `fhir4ds/operations/capabilities/dataset_ops.py:43` has a private twin `_is_expected_measure_report` that must be kept in lockstep with `is_expected_measure_report` (`madie_import.py:52` docstring, `expected_store.py:32`).
8. **Config merge is append-only, not override** — manifest/CLI flags add to convention dirs (first occurrence wins on dedupe); legacy dirs deliberately precede type-cased dirs (`config.py:144-149`, `config.py:153-159`).
9. **`toml_writer.write_section` ends a section at any line starting with `[`** — multi-line arrays inside a block would be cut; key validation against `config.py` allowlists is the caller's job (`toml_writer.py:96-99`, `toml_writer.py:11-12`).
10. **Migration is version-not-overwrite**: duplicate targets become `<stem>-1`, `<stem>-2`…; it is idempotent only via the legacy-marker check, and cql files are copied (not moved) so a crash can leave them in both places (`workspace_types.py:178-184`, `workspace_types.py:158`, `workspace_types.py:196-197`).
11. **Malformed workspace content must never crash the server**: discovery catches parse errors per file (`discovery.py:275`), the watcher swallows rescan/publish exceptions, runlog skips corrupt lines, warm-up swallows everything (`api.py:254-279`), `_runlog_record` never raises into the request (`api.py:2528-2557`).
12. **Population counts use identity `is True`, not truthiness** — truthy non-True values silently drop out of counts (`api.py:2623`, `api.py:3055`).
13. **Cells: identity is the define NAME, not the marker label** (mismatch is a split error, `cells.py:91-95`); run mode `cell` auto-closes over transitive deps while `cell_only` is the strict legacy mode; header defines are always-resolvable deps (`cells.py:376-409`, `cells.py:359-364`).
14. **`dependency_closure` name collision**: `cells.py`'s is unrelated to the same-named helper in `fhir4ds/operations/__init__.py`; likewise `ParameterInfo` in `resources.py` is unrelated to the translator's (`fhir4ds/cql/translator/context.py:140`).
15. **Legacy layouts are read-only, canonical is write-only**: expected-store saves always target the canonical dir even when reads came from legacy (`expected_store.py:190-196`); `_expected_root` silently falls back to legacy for reads, so a stale legacy dir can be read while new saves land elsewhere (`api.py:2559-2586`).
16. **Expected-root/baseline path guards are containment checks**: baseline raw and delete resolve the caller's path through `sandbox.resolve_inside([_baseline_dir()])` (`api.py` `_route_baseline_delete`, `/api/measure/baseline/raw`; fixed 2026-12-31, QA-D20-003 — they used to trust any file whose parent was named `expected`). Filesystem trust boundaries differ per route: /api/fs/list is sandboxed to the workspace root, /api/fs/browse deliberately allows the user's home (`api.py:651-654`, `api.py:754-762`).
17. **Patient id matching in ndjson is textual, not parsed JSON**: `f'"id": "{pid}"'` substring probes (`madie_import.py:413-429`, `api.py:3952`) assume exact JSON formatting.
18. **Duplicated layout detection**: "cql/ OR Library/ exists" appears at `api.py:702`, `api.py:779`, `api.py:821-822`, `api.py:835`, `api.py:970` — a third layout requires updating all sites.
19. **`_workspace_parameter_defaults`: first Parameters file wins per name; caller-supplied parameters override workspace defaults** (`api.py:185-222`, `api.py:2379-2384`).
20. **WebSocket channel quirks**: unmasked/fragmented/oversized client frames raise `WsEOF` — indistinguishable from a dead client (`ws.py:88`, `ws.py:111-112`); the `connected` frame doubles as the subscription barrier (`api.py:4216-4218`); runs are inline with a cap-1 latest-wins queue (`api.py:4161-4170`); EventBus silently drops events for slow subscribers (queue maxsize 256, `watcher.py:47`).
21. **No-dataset detection is intentionally narrow** — only the specific `resources` catalog message is rewritten to NO_DATASET so genuine catalog errors surface verbatim (`api.py:65-89`). The `_did_you_mean_payload` hint depends on the exact translator ValueError text — a cross-layer contract (`api.py:122-140`).
22. **`run_dev_server`'s lazy export**: resolved only via `__getattr__` (`fhir4ds/devserver/__init__.py:13`); adding a new lazy symbol requires editing `__all__` and the `__getattr__` branch together (`fhir4ds/devserver/__init__.py:9`, `:18`).
23. **Silent data narrowing in shared helpers**: `parse_expected_groups` drops non-int populations (`expected_store.py:138-142`); `load_expected_reports` silently drops unparseable files (`expected_store.py:216-222`); migration silently skips malformed resources (`workspace_types.py:228-237`); closure export silently drops missing includes (`madie_export_closure.py:170`).
24. **`_case_dir` is dead code while the zip loop looks up patient folders by name** — bundle-style `<uuid>-bundle` folders ship nothing despite id-based resolution existing (`madie_export_closure.py:216-229`, `madie_export_closure.py:276-279`); see open questions.
25. **`log_message` silences all stdlib access logging** (`api.py:1344-1345`); /api/mode advertises a hardcoded `server_range ">=0.0.13"` contract consumed by the UI (`api.py:1382`).
26. **Replace-loop shadowing suspicion**: in `_route_resource_replace`, the ndjson rewrite uses `p`/`lines` from the last dataset read — earlier ndjson datasets are effectively shadowed (`api.py:3717-3724`, `api.py:3749-3775`); intent unclear (see open questions).
- Every path a route reads, writes or deletes goes through `fhir4ds/devserver/sandbox.py`: `resolve_inside(roots, candidate)` for reads and deletes, `resolve_write_target(roots, candidate)` for a file a route creates or rewrites (an existing target or any symlink resolves inside a root; a new file needs one ordinary name and a parent that strictly resolves inside a root). A NUL byte or a non-string part is refused before any resolve (`_reject_non_text`, `PathEscapeError`); every id that becomes a path component is a FHIR R4 `id` (`api._is_fhir_id`).
- Every write lands through `atomic_write_text` / `atomic_write_bytes` (temporary file in the same directory, `fsync`, `os.replace`, directory `fsync`; an existing file keeps its mode); read-modify-write cycles take `file_lock(path)`.
- Request boundary (`api._Handler._reject_untrusted_request`, `_host_is_trusted`): a `Host` that is neither loopback nor the address the server is bound to, or a present `Origin` that is not `http://<Host>`, is a `403` envelope and nothing is mutated.

## Open questions

Each was raised by the cited notes file and remains unresolved there.

- `discovery.py`: `_valueset_id` has no non-test caller (possibly superseded by `_valueset_label`); who ever sets `data_changed_hint` True — raised by `discovery.py` notes.
- `expected_store.py`: the intended caller of `stamp_capture` (where capture timestamps are triggered) and any non-test consumer of `CQFM_INPUT_PARAMETERS_URL` — raised by `expected_store.py` notes.
- `kernel.py`: whether `Kernel.lock` (vs `locked()`) and `kernel_id` are intended public surface — raised by `kernel.py` notes.
- `madie_export_closure.py`: is the omission at `madie_export_closure.py:276-279` an unfinished fix (its `_case_dir` comment claims resolution by resource id)? Are bare-name valueset declarations intentionally excluded? — raised by `madie_export_closure.py` notes.
- `madie_import.py`: ownership of the AM4a / S17 / S22d items referenced in comments (cloned sources under .temp/qa/ux5/ not verified); why `CQFM_TEST_CASES_PROFILE` uses substring matching rather than exact-endswith — raised by `madie_import.py` notes.
- `resources.py`: whether `json`/`field` imports are dead; where the valueset Apply write/staleness logic actually lives — raised by `resources.py` notes.
- `runlog.py`: where the SQL store that `sql_sha` "resolves against" lives (likely `api.py`) and whether `MAX_EVENTS`/`MAX_BYTES` are configurable — raised by `runlog.py` notes.
- `toml_writer.py`: whether `api.py` re-validates keys against `config.py` allowlists before calling; whether multi-line TOML arrays occur in real configs (the block-end heuristic would cut them) — raised by `toml_writer.py` notes.
- `watcher.py`: whether `DEBOUNCE` is vestigial; which api.py paths call `rescan()` directly (notably `silent=True` after switch); whether `valuesets_stale`/`workspace_snapshot` fields are populated by `api.py` — raised by `watcher.py` notes.
- `workspace_types.py`: who consumes `FHIR_TYPE_FOLDERS`/MEASURE_IN_TYPES outside tests; whether migration and the watcher ingest path can race — raised by `workspace_types.py` notes.
- `ws.py`: what the unused `queue` import was intended for; how `api.py` handles fragmented continuation frames — raised by `ws.py` notes.
- `api.py` (lines 1-500 slice): whether `create_server` has a non-test CLI caller outside the audited worktree — raised by the `api.py#L1-500` notes.
- `api.py` (lines 501-1000 slice): whether `_workspace_roots` scanning the active workspace's parent directory is intentional trust — raised by the `api.py#L501-1000` notes.
- `api.py` (lines 1001-1500 slice): whether `_LIST_FIELDS` covers every kind accepted at `api.py:1057` (the `next(...)` at `api.py:1089` would raise StopIteration otherwise) — raised by the `api.py#L1001-1500` notes.
- `api.py` (lines 2001-2500 slice): whether the mixed `if`/`elif` dispatch (e.g. /api/runs/clear fall-through at `api.py:2139-2141`) is intentional; why /api/rename-box ignores the client buffer while /api/parameters honors it — raised by the `api.py#L2001-2500` notes.
- `api.py` (lines 3001-3500 slice): whether any UI depends on the run-log asymmetry (measure runs logged; compare/baseline never) — raised by the `api.py#L3001-3500` notes.
- `api.py` (lines 3501-4000 slice): whether the last-dataset shadowing in `_route_resource_replace` is a latent bug or intentional — raised by the `api.py#L3501-4000` notes.
- `api.py` (lines 4001-4469 slice): whether any client still relies on the legacy `/legacy/*` shell — raised by the `api.py#L4001-4469` notes.
- `cells.py`: the session eviction policy per `conn_id` (lines 501-642 were not documented in these notes); whether `to_here`/`all` run modes intentionally skip the dangling-dep check — raised by the `cells.py` notes.
- `config.py`: whether `DevServerConfig.all_dirs` has a non-test consumer; whether the env vars named in the docstring are read elsewhere; the `type: ignore[arg-type]` at `config.py:289` — raised by `config.py` notes.
- `__init__.py`: whether tooling/docs rely on `run_dev_server` being statically present — raised by `__init__.py` notes.
- Cross-cutting: whether any client depends on exact envelope field names (raised by the `api.py#L2501-3000` notes); where route dispatch is wired for resource/save/patient/save (raised by the `api.py#L3501-4000` notes).

