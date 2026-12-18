# fhir4ds.operations — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`fhir4ds/operations/` is the adapter-only operations layer between the engine packages and the surfaces that consume them (CLI, MCP server, devserver, browser/Pyodide cleanroom worker). Each capability orchestrates existing engine APIs — it changes no engine code — and returns a typed, versioned `schema: 1` envelope: `ok` (execution succeeded), `passed` (assertions held, set only by test/compare-style results), `diagnostics` (typed `Diagnostics` with stable `DiagnosticCode` values). The layer's contract is "failures become diagnostics, never raised exceptions": a capability boundary catches engine exceptions and maps them via `diagnostic_from_exception` (`fhir4ds/operations/errors.py:59`). Inputs are validated at the boundary by strict `*_from_dict` parsers and frozen input dataclasses in `fhir4ds/operations/envelopes.py`.

## Module map

### `fhir4ds/operations/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/operations/__init__.py` | Package facade: re-exports the entire public capability surface, declares `__all__`, pins `__version__ = "0.0.30"`; the single import point for adapters | `load_dataset`, `evaluate_library`, `run_tests`, `explain_patient`, `translate_cql`, `measure_from_definitions`, `DiagnosticCode`, `LibraryResolver`, `__version__` |
| `fhir4ds/operations/envelopes.py` | Typed envelope building blocks: diagnostic codes, `Diagnostics`/`ErrorLocation`, the shared field mixin, and strict validated input models with `*_from_dict` parsers | `DiagnosticCode`, `Diagnostics`, `ErrorLocation`, `_EnvelopeFields`, `LibraryText`, `DatasetSpec`, `TestCase`, `TestsInput`, `dataset_spec_from_dict`, `tests_input_from_dict` |
| `fhir4ds/operations/errors.py` | Error taxonomy: total engine-exception → coded-`Diagnostics` mapping plus builders for non-engine codes | `OperationError`, `diagnostic_from_exception`, `input_error`, `not_found`, `dataset_error` |
| `fhir4ds/operations/library_sources.py` | The §3.3.1 library resolution chain: inline libraries → bundled wheel `.cql` → adapter-supplied extra loaders | `LibraryResolver`, `LibraryResolver.resolve`, `LibraryResolver.unresolved_diagnostic`, `_bundled_index`, `_bundled_text`, `bundled_library_names` |

These four files are the layer's skeleton: `envelopes.py` defines the vocabulary every other module imports, `errors.py` turns engine failure into that vocabulary, `library_sources.py` resolves CQL includes for the evaluate/translate capabilities, and `__init__.py` publishes the assembled surface. Adapters are expected to import from the package `__init__`, though in practice the serve layer imports concrete submodules directly.

### `fhir4ds/operations/capabilities/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/operations/capabilities/__init__.py` | Capabilities facade: re-exports envelopes and run functions plus the two OperationDefinition URI constants | `parse_cql`, `translate_cql`, `sqlquery_run`, `viewdefinition_run`, `compare_evidence`, `SQLQUERY_RUN_DEFINITION`, `VIEWDEFINITION_RUN_DEFINITION` |
| `fhir4ds/operations/capabilities/tabular.py` | Shared tabular-result types for the two row-returning SQL-on-FHIR capabilities and the ISO/IEC 9075 → FHIR `value[x]` mapping table | `TabularResult`, `ResultColumn`, `columns_from_description`, `failed`, `chain_contains`, `normalize_sql_type`, `SQL_TO_FHIR_VALUE_TYPE` |
| `fhir4ds/operations/capabilities/parse.py` | `parse_cql` capability: engine-parses CQL text into a `ParseResult` with declaration metadata and optional serialized AST | `parse_cql`, `ParseResult`, `_declarations`, `_ast_to_dict` |
| `fhir4ds/operations/capabilities/translate.py` | `translate_cql` capability: stateless CQL-to-SQL translation of inline library texts, with a module-level LRU of successful results | `translate_cql`, `TranslateResult`, `_resolve_all`, `_TRANSLATE_CACHE`, `_type_ref_name` |
| `fhir4ds/operations/capabilities/evaluate.py` | The evaluation capabilities: `evaluate_library`, `run_tests`, `explain_patient`, `evaluate_snippet` over a caller-supplied DuckDB connection, sharing an internal `_evaluate` core | `evaluate_library`, `run_tests`, `explain_patient`, `evaluate_snippet`, `EvaluateResult`, `VerifyEnvelope`, `EvidenceResult`, `_evaluate`, `_write_main_library`, `_definition_meta_map` |
| `fhir4ds/operations/capabilities/compare.py` | `compare_evidence` capability: population-membership delta between two evaluated evidence payloads (baseline vs current) | `compare_evidence`, `CompareEvidenceResult`, `evidence_payload_from_dict` |
| `fhir4ds/operations/capabilities/fhirpath.py` | `fhirpath_eval` capability: thin seam over the core FHIRPath evaluator with validation and JSON-safety | `fhirpath_eval`, `FhirpathResult` |
| `fhir4ds/operations/capabilities/dataset_ops.py` | `load_dataset` capability: loads a `DatasetSpec` transactionally via `FHIRDataLoader`, stripping MADiE expected MeasureReports | `load_dataset`, `DatasetResult`, `_is_expected_measure_report` |
| `fhir4ds/operations/capabilities/validate.py` | `validate_resource` capability: would one resource dict load cleanly, reusing the loader's private validation helpers | `validate_resource`, `ValidateResourceResult` |
| `fhir4ds/operations/capabilities/schema.py` | `resource_schema` capability: direct-child element metadata from bundled R4 StructureDefinition snapshots | `resource_schema`, `ResourceSchemaResult` |
| `fhir4ds/operations/capabilities/schema_tree.py` | `resource_schema_tree` capability: recursive element tree with synthesized choice arms, contentReference redirects, and depth-cap hatch nodes | `resource_schema_tree`, `SchemaTreeResult`, `_children_of`, `_typed_node`, `_load_sd`, `_RESOURCE_SD_NAMES` |
| `fhir4ds/operations/capabilities/sqlquery.py` | `$sqlquery-run` capability: wraps the engine SQLQuery runner and adds column metadata via a connection proxy | `sqlquery_run`, `_DescriptionRecordingConnection`, `SQLQUERY_RUN_DEFINITION` |
| `fhir4ds/operations/capabilities/viewdefinition_run.py` | `$viewdefinition-run` capability: materializes one ViewDefinition against the connection's `resources` table via the shared generator | `viewdefinition_run`, `normalize_view_definition`, `VIEWDEFINITION_RUN_DEFINITION` |
| `fhir4ds/operations/capabilities/measure.py` | Measure/MeasureReport capabilities: build a FHIR Measure from CQL defines via explicit mapping, resolve population roles via the DQM MeasureParser, rows ⇄ MeasureReports, and `flatten_view` | `measure_from_definitions`, `measure_population_map`, `measure_report_from_rows`, `rows_from_measure_reports`, `flatten_view`, `dependency_closure`, `output_columns_from_measure`, `POPULATION_ORDER`, `DEFAULT_MEASURE_REPORT_VIEW` |

The capabilities directory is the heart of the layer. `tabular.py` is the shared substrate for the two row-returning capabilities. The CQL pipeline capabilities (`parse` → `translate` → `evaluate`) build on each other: evaluate calls translate and the library resolver; translate's `_resolve_all` is reused by measure. `dataset_ops` feeds evaluate's dataset loading. The resource-inspection capabilities (`schema`, `schema_tree`, `validate`) are stateless one-shot checks; `sqlquery`, `viewdefinition_run` and `flatten_view` all execute generated SQL verbatim on the caller's connection. `measure.py` bridges evaluation rows and FHIR CQM resources.

### `fhir4ds/operations/resources/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/operations/resources/__init__.py` | Empty marker so the tree ships as a Python data package | — |
| `fhir4ds/operations/resources/schemas/__init__.py` | Empty marker | — |
| `fhir4ds/operations/resources/schemas/datatypes/` | 47 vendored full FHIR R4 4.0.1 datatype StructureDefinition JSONs plus a provenance README; loaded lazily by the schema-tree capability | — |

This is a pure data tree: the datatype snapshots are FULL by policy, deliberately unlike the trimmed resource snapshots the translator ships. `fhir4ds/operations/capabilities/schema_tree.py` resolves the directory relative to its own file and opens each JSON through an LRU cache.

## How it fits together

1. An adapter (CLI, MCP tool, devserver kernel, cleanroom worker) parses its raw request dict through a strict parser in `fhir4ds/operations/envelopes.py` (`dataset_spec_from_dict`, `tests_input_from_dict`, `_library_text_from_dict`) into a frozen input model; unknown keys and wrong shapes are rejected at the boundary.
2. For CQL evaluation, the adapter imports from `fhir4ds/operations/__init__.py` and calls `evaluate_library` / `run_tests` / `explain_patient` / `evaluate_snippet` in `fhir4ds/operations/capabilities/evaluate.py`, passing its own DuckDB connection.
3. `evaluate.py` translates the library via `translate_cql` (`fhir4ds/operations/capabilities/translate.py`), which resolves the include chain with `LibraryResolver` (`fhir4ds/operations/library_sources.py`: inline → bundled → extra loaders) and delegates to the engine translator; `_write_main_library` materializes inline libraries to a temp dir for the path-based evaluator.
4. If the request carries a `DatasetSpec`, `_evaluate` calls `load_dataset` (`fhir4ds/operations/capabilities/dataset_ops.py`), which loads everything inside one transaction and strips expected MADiE MeasureReports.
5. The generated SQL runs verbatim on the caller's connection; rows are JSON-safed and returned in a schema-1 envelope (`EvaluateResult` / `VerifyEnvelope` / `EvidenceResult`). Metadata for column types is recovered by re-running parse+translate in `_definition_meta_map` (LRU-cached, best-effort).
6. Downstream Measure flows turn rows into per-patient MeasureReports (`measure_report_from_rows`) and back (`rows_from_measure_reports`), with population roles resolved through the DQM MeasureParser (`measure_population_map`); `flatten_view` runs a ViewDefinition over staged resources in a temp table.
7. Row-returning SQL-on-FHIR capabilities (`sqlquery_run`, `viewdefinition_run`) share `fhir4ds/operations/capabilities/tabular.py` types; the serve layer serializes those envelopes, using the ISO→FHIR type table for `_format=fhir`.
8. Any engine exception anywhere in steps 3–7 is caught at the capability boundary and mapped by `diagnostic_from_exception` into a typed `Diagnostics` value on an `ok=False` envelope; callers inspect the envelope instead of catching exceptions.

## Dependencies

**In (who calls this package):** `fhir4ds/cli/` (`cql.py`, `verify.py`, `fhirpath_cli.py`), `fhir4ds/mcp/server.py`, `fhir4ds/devserver/` (`kernel.py`, `api.py`, `discovery.py`, `expected_store` logic mirrored not imported), `fhir4ds/serve/` (`execution.py`, `metadata.py`, `formats.py`, `fhir4ds/serve/routes/library.py`, `fhir4ds/serve/routes/viewdefinition.py`, `store.py`), and the browser cleanroom worker (`web/cql-cleanroom/src/workers/cleanroom.worker.ts` via Pyodide).

**Out (what this package calls):**
- The CQL engine: `parse_cql` and the translator (lazy imports from the fhir4ds.cql package), error classes in `fhir4ds/cql/errors.py`, loader helpers `_serialize_resource` / `_validate_resource_identity` from `fhir4ds/cql/loader/fhir_loader.py`, bundled `.cql` under `fhir4ds/cql/resources/cql/`, R4 resource snapshots via `get_resource_path` (`fhir4ds/cql/paths.py`).
- The SQLQuery runner (`fhir4ds/sqlquery/runner.py`) and its error classes.
- The ViewDefinition parser/generator (`fhir4ds/viewdef/parser.py`, `fhir4ds/viewdef/generator.py`, `fhir4ds/viewdef/errors.py`).
- The DQM MeasureParser (`fhir4ds/dqm/parser.py`) for population-role resolution.
- The core FHIRPath evaluator (`evaluate` in `fhir4ds/fhirpath/__init__.py:119`).
- `FHIRDataLoader` from the cql loader, lazily inside `load_dataset`.
- Heavy engine imports are deliberately deferred into function bodies across the package to keep the operations layer light; several are noted per-module below.

## Resources

- `fhir4ds/operations/resources/schemas/datatypes/` — 47 vendored full R4 datatype StructureDefinitions (read-only data; refresh wholesale, never hand-edit).
- Bundled standard CQL libraries under `fhir4ds/cql/resources/cql/`, read via `importlib.resources` and cached process-lifetime.
- Bundled R4 resource SD snapshots under `fhir4ds/cql/resources/fhir/r4/`, read at call time by `schema.py` and `schema_tree.py`.
- `fhir4ds/operations/tests/` — the package test suite.

## Invariants and traps

- Arbitrary CQL value output preserves null Booleans. Population tests and the evidence
  envelope membership fields interpret null as false; audited definition results retain null.
  See [operation invariants](../reference/invariants-fhir4ds__operations.md#FHIR4-143).

- The WASM parity harness (`fhir4ds/operations/tests/wasm_parity/shipped_bundles.py`) verifies
  committed build-input provenance as part of Step 0. `source_input_tree` excludes agent guidance
  and supports shallow checkouts. Build-input changes still fail the gate.
  See [ADR 0011](../adr/0011-wasm-build-input-provenance.md).

- Failure doctrine is total: capabilities convert every `Exception` into a diagnostic envelope and never re-raise (`fhir4ds/operations/capabilities/sqlquery.py:137`, `fhir4ds/operations/capabilities/viewdefinition_run.py:116`, `fhir4ds/operations/capabilities/translate.py:226`, `fhir4ds/operations/capabilities/measure.py:356-360`); callers must check `ok`, not expect exceptions.
- `ok` vs `passed` are different axes: `ok` means execution succeeded, `passed` means assertions held. `compare_evidence` sets `passed=False` with `ok=True` on non-empty diffs (`fhir4ds/operations/capabilities/compare.py:206-211`); a loader `ValueError` in `validate_resource` sets `valid=False` while `ok` stays True (`fhir4ds/operations/capabilities/validate.py:70-71`).
- One `DatasetSpec` = one transaction; rollback on any exception so a late file failure leaves nothing committed (`fhir4ds/operations/capabilities/dataset_ops.py:81`, rollback at `fhir4ds/operations/capabilities/dataset_ops.py:121`). Do not split back into per-file autocommits.
- resources / ndjson_paths / bundle_paths are mutually exclusive via elif — a spec setting two silently loads only the first (`fhir4ds/operations/capabilities/dataset_ops.py:83-88`).
- Population-role semantics come from exactly one authority, the DQM MeasureParser; do not add a second name-based resolver (`fhir4ds/operations/capabilities/measure.py:384-386`).
- `_validate_mapping` mixes failure styles: shape errors raise `OperationError`, semantic errors return diagnostics the caller must check (`fhir4ds/operations/capabilities/measure.py:153-187`).
- Population counts are strictly `1 if value is True else 0` — truthy non-booleans and null report as 0 (`fhir4ds/operations/capabilities/measure.py:461`); conversely `rows_from_measure_reports` treats any truthy count as population membership (`fhir4ds/operations/capabilities/measure.py:577`).
- `translate_cql`'s module-level LRU caches only successful results and is process-global mutable state — a deliberate, acknowledged perf tradeoff against the layer's no-state rule (`fhir4ds/operations/capabilities/translate.py:110-137`).
- `diagnostic_from_exception`'s isinstance order is specificity-ordered; reordering changes codes for parse/semantic errors (`fhir4ds/operations/errors.py:85-92`). The `CQLFacadeError` branch silently falls back on ImportError (`fhir4ds/operations/errors.py:95-109`).
- `validate_resource` deliberately calls private loader helpers; renaming them silently breaks the "passes validate ⇒ loads cleanly" invariant (`fhir4ds/operations/capabilities/validate.py:50-53`).
- `schema_tree`'s `_RESOURCE_SD_NAMES` is computed at import; SDs added after import are invisible until restart (`fhir4ds/operations/capabilities/schema_tree.py:373`). Depth-cap checks are placed inconsistently across branches, so equal-depth nodes can hatch differently (`fhir4ds/operations/capabilities/schema_tree.py:129`, `:276`, `:336`).
- The datatype snapshot tree is FULL while the translator's resource snapshots are deliberately trimmed — "fixing" one to match the other is wrong (`fhir4ds/operations/resources/schemas/datatypes/README.md:7`); choice (`value[x]`) arms are not materialized in snapshots and must be synthesized by consumers (`README.md:13`).
- Library resolution: inline beats bundled on name collision; `_bundled_index` swallows errors and caches possibly-empty for process lifetime (`fhir4ds/operations/library_sources.py:49-53`); name derivation splits on the first `-` (`fhir4ds/operations/library_sources.py:43`); `resolve` returns None and the CALLER emits NOT_FOUND (`fhir4ds/operations/library_sources.py:116`).
- `sqlquery_run`'s column metadata comes from the LAST executed statement's cursor description — it breaks silently if the runner ever executes something after the main query (`fhir4ds/operations/capabilities/sqlquery.py:45-48`). Its resolver must actually raise `LookupError` for a missing dependency to report NOT_FOUND (`fhir4ds/operations/capabilities/sqlquery.py:95-99`).
- `limit` in `sqlquery_run` / `viewdefinition_run` is a post-evaluation Python cap; the full query already ran (`fhir4ds/operations/capabilities/sqlquery.py:141-142`, `fhir4ds/operations/capabilities/viewdefinition_run.py:119-120`).
- `viewdefinition_run` strips `resourceType` only for the exact spelling "ViewDefinition"; a canonical-URL value must be preserved (`fhir4ds/operations/capabilities/viewdefinition_run.py:34`, strip at `fhir4ds/operations/capabilities/viewdefinition_run.py:45-50`). Any `LookupError` deep in generation surfaces as NOT_FOUND (`:75-76`). `source_table` defaults to "resources" (`:87`).
- `run_tests` keys rows by `patient_id` — duplicates silently overwrite keeping the last row; a missing patient row is a case failure, not an execution error (`fhir4ds/operations/capabilities/evaluate.py:567`, failure branch at `fhir4ds/operations/capabilities/evaluate.py:571-582`).
- `_json_safe` stringifies non-JSON values via `json.dumps(default=str)`, so envelope row values may not equal DB values (duplicated privately in `fhir4ds/operations/capabilities/evaluate.py:217` and `fhir4ds/operations/capabilities/fhirpath.py:70`).
- `_definition_meta_map` swallows all exceptions and returns `{}`; columns degrade to "Any" (`fhir4ds/operations/capabilities/evaluate.py:326-327`).
- `DiagnosticCode.TIMEOUT` is reserved and never emitted in v1 (`fhir4ds/operations/envelopes.py:27`).
- `TestCase` requires exactly one of population/define; `expect` must be a real bool, not JSON 0/1 (`fhir4ds/operations/envelopes.py:270-273`).
- `DatasetSpec` path validation is existence-only at construction; a path can vanish before load (`fhir4ds/operations/envelopes.py:204-206`).
- `_EnvelopeFields` is composition, not inheritance; result classes redeclare fields to keep stable key order (`fhir4ds/operations/envelopes.py:95-100`). Underscore-private names (`_library_text_from_dict`, `_EnvelopeFields`) are imported across modules — renames are breaking.
- `fhir4ds/operations/capabilities/__init__.py`'s `__all__` is the declared public contract; a new capability module not added there is invisible to the surface contract tests (`fhir4ds/operations/capabilities/__init__.py:10-31`).
- Name collisions across the repo: `ParseResult` also exists in `benchmarks/parser_audit/scanner.py` and `MeasureResult` in the dqm conformance runner — greps by bare name misattribute callers.
- `_is_expected_measure_report` intentionally duplicates devserver logic because operations must not import devserver; keep the two in sync by hand (`fhir4ds/operations/capabilities/dataset_ops.py:46-48`).
- `flatten_view` stages into temp table `__cleanroom_flatten_src` and must never touch the live `resources` table (`fhir4ds/operations/capabilities/measure.py:623-645`).

## Open questions

- `_ordered_groups`' reading of raw Measure group ids/codes could not be fully established, and `rows_from_measure_reports` / `flatten_view` contracts are known only from the module docstring (raised in `measure.py#L501-674.md`).
- No non-test caller found for `_ordered_groups`, `DEFAULT_MEASURE_REPORT_VIEW`, `dataset_error`, `_audit_definitions`, `FailedTabularResult`, `SQL_TO_FHIR_VALUE_TYPE` / `fhir_value_type_for_sql_type` outside this package — intended consumers unconfirmed (raised in `measure.py#L501-674.md`, `errors.py.md`, `evaluate.py#L501-748.md`, `tabular.py.md`).
- `_audit_definitions` in `evaluate.py` has no caller found anywhere; may be dead (raised in `evaluate.py#L501-748.md`).
- The `passed` field is never set by `parse_cql`, `translate_cql`, or `fhirpath_eval`; whether any adapter populates it for those envelopes is unknown (raised in `parse.py.md`, `translate.py.md`, `fhirpath.py.md`).
- Whether anything imports `fhir4ds/operations/__init__.py` purely for the side effect of loading all capability submodules, and where the canonical version lives vs package metadata (raised in `__init__.py.md`).
- Whether any code imports symbols through `fhir4ds/operations/capabilities/__init__.py` itself rather than the package `__init__` or concrete submodules (raised in `capabilities__init__.py.md`).
- Whether a `DatasetSpec` can legitimately combine `resources` with ndjson/bundle paths, and whether DuckDB rollback is guaranteed for all loader statement types (raised in `dataset_ops.py.md`).
- Whether MCP exposes `sqlquery_run` — only the serve HTTP layer was confirmed as a non-test caller (raised in `sqlquery.py.md`).
- Whether any bundled library filename actually uses the `-<version>` suffix form (raised in `library_sources.py.md`).
- Which adapter renders `__hatch__` nodes, whether any caller passes non-default `depth` to `resource_schema_tree`, and whether the duplicated `_target_profiles` in `schema_tree.py` must stay in sync with `schema.py`'s (raised in `schema_tree.py.md`, `schema.py.md`).
- No explicit packaging manifest entry was found guaranteeing the vendored datatype JSONs ship in the wheel, and the generator script for the derived `datatype_cardinality.json` was not located (raised in `resources.md`).
- Whether `CQLFacadeError`'s INVALID_REQUEST→input_error is the only engine-derived path to input_error (raised in `errors.py.md`).
- Whether `evidence_payload_from_dict` has any direct non-test caller outside `compare_evidence` (raised in `compare.py.md`).

