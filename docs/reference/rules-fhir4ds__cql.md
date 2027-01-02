# Rules — CQL translator and runner (Python)

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/cql/AGENTS.md`. Each entry keeps its id
(`CL###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| CL002 | CQL `$cql` Facade Design Notes | fhir4ds/cql/AGENTS.md |
| CL003 | CQL Named Type Target Boundaries | fhir4ds/cql/AGENTS.md |
| CL005 | Release 0.0.8 Domain 4 EXPLORER Rerun | fhir4ds/cql/AGENTS.md |
| CL006 | Release 0.0.8 Domain 6 SKEPTIC Rerun | fhir4ds/cql/AGENTS.md |
| CL040 | CQL-08 SKEPTIC Iteration 1 (Nullological Operators) — 2026-07-01 | fhir4ds/cql/AGENTS.md |
| CL062 | CQL-15 EXPLORER Iteration 1 (Interval Operators Part 1) — 2026-07-02 | fhir4ds/cql/AGENTS.md |
| CL093 | medterm4ds Phase 1 — Terminology Abstraction (Foundation) | fhir4ds/cql/AGENTS.md |
| CL094 | medterm4ds Phase 2 — Auto-Coding Loader | fhir4ds/cql/AGENTS.md |
| CL095 | Iteration 1 Domain 3 SKEPTIC (Interval / List Translation) — 2026-07-04 | fhir4ds/cql/AGENTS.md |
| CL100 | Iteration 6 / Domain 8 SKEPTIC (Error Handling, Robustness, API Contract) — 2026-07-05 | fhir4ds/cql/AGENTS.md |
| CL103 | CQL-03 Spec Compliance (Temporal and Complex Types) SKEPTIC iter 1 — 2026-08-19 | fhir4ds/cql/AGENTS.md |
| CL104 | CQL-03 Spec Compliance HISTORIAN iter 1 — 2026-08-20 | fhir4ds/cql/AGENTS.md |
| CL105 | CQL-04 HISTORIAN launch (2026-08-20, iter 1 → CLEAN) | fhir4ds/cql/AGENTS.md |
| CL106 | CQL-05 Structural Type Operators (2026-08-20, SKEPTIC launch) | fhir4ds/cql/AGENTS.md |
| CL107 | CQL-07 To-Conversions (2026-08-20, HISTORIAN launch) | fhir4ds/cql/AGENTS.md |
| CL109 | CQL-09 EXPLORER Iteration 1 (Comparison Operators) — 2026-08-21 | fhir4ds/cql/AGENTS.md |
| CL110 | CQL-10 Arithmetic Part 1 (SKEPTIC re-launch iter 1, 2026-08-21) — ALL RESOLVED | fhir4ds/cql/AGENTS.md |
| CL113 | CQL-12 SKEPTIC QA launch (2026-08-21) — string operators | fhir4ds/cql/AGENTS.md |
| CL119 | CQL-18 SKEPTIC Re-launch (List Operators Part 1) — 2026-08-22 | fhir4ds/cql/AGENTS.md |
| CL121 | CQL-20 HISTORIAN additions (2026-08-22) | fhir4ds/cql/AGENTS.md |
| CL122 | CQL-20 EXPLORER iteration additions (2026-08-22) | fhir4ds/cql/AGENTS.md |
| CL124 | medterm4ds 0.0.2 integration remediation (MT-001..MT-007, 2026-08-24) | fhir4ds/cql/AGENTS.md |
| CL136 | cql-tests-runner gate + dual-engine facade doctrine (2026-09-21) | fhir4ds/cql/AGENTS.md |
| CL137 | Notes Pipeline Remote Extraction (v0.0.22 code review, REV-001/002) | fhir4ds/cql/AGENTS.md |
| CL138 | Static Scalar-Literal Define Inlining (V22-QA-001, v0.0.22 Domain 3) | fhir4ds/cql/AGENTS.md |
| CL139 | Notes pipeline family-status knob (V22-QA-003, v0.0.22 loop) | fhir4ds/cql/AGENTS.md |
| CL140 | Iteration 5 / Domain 6 HISTORIAN — FHIR R4 ValueSet membership extraction | fhir4ds/cql/AGENTS.md |
| CL141 | Iteration 6 / Domain 6 EXPLORER — membership UDF must read the cache LIVE | fhir4ds/cql/AGENTS.md |
| CL142 | Iteration 7 / Domain 7 SKEPTIC — ingestion costs must be scope-bounded | fhir4ds/cql/AGENTS.md |
| CL143 | Iteration 8 / Domain 7 HISTORIAN — measured throughput baselines and the | fhir4ds/cql/AGENTS.md |
| CL144 | engine-declaration rule for perf probes | fhir4ds/cql/AGENTS.md |
| CL146 | Iteration 10 / Domain 8 SKEPTIC — attribution on the ValueSet boundaries | fhir4ds/cql/AGENTS.md |
| CL147 | Iteration 11 / Domain 8 HISTORIAN — closed-connection symmetry (INV-8) | fhir4ds/cql/AGENTS.md |
| CL148 | Iteration 12 / Domain 8 EXPLORER — the error path is a contract too | fhir4ds/cql/AGENTS.md |
| CL150 | Iteration 23 / Domain 12 HISTORIAN — intensional expansion return shape | fhir4ds/cql/AGENTS.md |
| CL151 | AutoCoding provenance must name the medterm4ds release actually running (2026-11-12, medterm4ds 0.0.12) | fhir4ds/cql/AGENTS.md |
| CL153 | Interval-point `properly includes` (AMUX-168, 2026-11-24; SUPERSEDED by FHIR4-135, 2026-12-10) | fhir4ds/cql/AGENTS.md |
| CL154 | AMUX-171 — Time ms-null combined precision at interval boundaries (2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL155 | AMUX-169 — duration-uncertainty minimum uses the first comparand's LATEST possible value (2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL156 | AMUX-170 — successor/predecessor are CQL-VERSION aware (2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL157 | FHIR4-35 — Time point-in-literal-`Interval` compares instants, not text (2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL158 | cql-tests corpus pin + official-gate failure ledger (FHIR4-37, 2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL159 | `properly contains` is not CQL (FHIR4-43, 2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL160 | FHIR4-46 — `properly between` / `properly within ... of` (2026-11-24) | fhir4ds/cql/AGENTS.md |
| CL161 | FHIR4-48 — generated SQL must be single-row BY CONSTRUCTION (2026-11-25) | fhir4ds/cql/AGENTS.md |
| CL162 | FHIR4-53 — the other two multi-row shapes, and the flag is now ON (2026-11-25) | fhir4ds/cql/AGENTS.md |
| CL163 | A list-valued query source binds its alias per ELEMENT (FHIR4-60) | fhir4ds/cql/AGENTS.md |
| CL164 | A list-valued CONSUMER materializes the full list; the define keeps its row CTE (FHIR4-65) | fhir4ds/cql/AGENTS.md |
| CL165 | `within N unit of` is Time-aware (FHIR4-50) | fhir4ds/cql/AGENTS.md |
| CL166 | FHIR4-79 — reciprocal per-volume units: a null is a RESULT, not a warning | fhir4ds/cql/AGENTS.md |
| CL167 | FHIR4-94 — a UDF registration is not dead until you check what the TRANSLATOR emits | fhir4ds/cql/AGENTS.md |
| CL168 | FHIR4-99 — a declared element type the COLUMN contradicts is worse than no type | fhir4ds/cql/AGENTS.md |
| CL169 | FHIR4-83 — a fold accumulator's CQL type is its STARTING VALUE's type | fhir4ds/cql/AGENTS.md |
| CL170 | A query define is typed by its RETURN, never its source (FHIR4-106, 2026-11-28) | fhir4ds/cql/AGENTS.md |
| CL171 | A DEFINE's materialized list is evaluated ONCE (FHIR4-109) | fhir4ds/cql/AGENTS.md |
| CL172 | A bare-alias `return` over a LIST source is one row per ELEMENT (FHIR4-92) | fhir4ds/cql/AGENTS.md |
| CL173 | FHIR4-113(ii) — a precomputed column answers only the paths it OWNS (2026-11-29) | fhir4ds/cql/AGENTS.md |
| CL174 | Match-grade vocabulary — one source of truth (QA it19 QA-19-001, v0.0.28) | fhir4ds/cql/AGENTS.md |
| CL175 | Ingestion parity — one reference grammar, one patient (v0.0.29 D6) | fhir4ds/cql/AGENTS.md |
| CL176 | A QUOTED identifier is a library definition; an alias shadows only the UNQUOTED spelling (REV-009, v0.0.29) | fhir4ds/cql/AGENTS.md |
| CL177 | A missing string CELL is `nan` under duckdb 2.0 + pandas 3, not `None` (v0.0.29 CI) | fhir4ds/cql/AGENTS.md |
| CL178 | FHIR4-135 — cql-tests pin refresh past 79139fc (2026-12-10) | fhir4ds/cql/AGENTS.md |
| CL179 | CQL Artifact Distribution (FHIR4-139) — doctrine | fhir4ds/cql/AGENTS.md |
| CL180 | IndexOf over a query is per-patient and order-unsafe to assert (AMUX-282b) | fhir4ds/cql/AGENTS.md |

<a id="CL002"></a>

## CQL `$cql` Facade Design Notes

- The planned FHIR `$cql` facade is CQL-specific and belongs under
  `fhir4ds/cql/fhir_server/`; do not create a broad generic FHIR server
  namespace for this V1 conformance harness.
- Keep HTTP/FHIR `Parameters` handling outside the translator. The translator
  may expose immutable result metadata, but it must not know about
  `cqframework/cql-tests-runner` or FHIR operation envelopes.
- Result serialization for the runner must be CQL-metadata-driven. Do not pick
  `valueDate`, `valueTime`, `valueCoding`, `valueRange`, tuple parts, or list
  repetition based only on DuckDB physical type or JSON/VARCHAR transport shape.
- Current runner discovery on 2026-06-04: `$cql` requests post a FHIR
  `Parameters` resource with one `expression` `valueString`; responses are
  extracted from `return` parameters, nested `part`, repeated names, null/empty
  extensions, and `evaluation error` OperationOutcome parameters.
- For V1, keep the HTTP adapter dependency-free unless a later approved design
  adds an optional ASGI/web framework extra. Runner acquisition belongs in a
  conformance script, not as a git submodule.
- Facade parser validation is a public HTTP boundary. Malformed nested
  `Parameters` value shapes must raise typed `CQLFacadeError` results, not
  Python `TypeError`, `KeyError`, `InvalidOperation`, or `JSONDecodeError`
  leaks through `handle_cql_operation()` or the stdlib HTTP adapter.
- Keep the facade request-size cap configurable through
  `CQLServerConfig.max_request_bytes` and covered by HTTP tests. The server is
  a local conformance harness, but it still accepts arbitrary runner request
  bodies.


<a id="CL003"></a>

## CQL Named Type Target Boundaries

- CQL `is`, nullable `as`, and strict `cast ... as` must accept valid FHIR R4
  primitive, complex datatype, and resource names from generated FHIR type
  metadata, including qualified targets such as `FHIR.Coding` and
  `FHIR.instant`; unsupported names must still raise `TranslationError`.
- Do not route FHIR complex datatypes through generic resourceType probing.
  Direct FHIRPath extractions should guard against `type().name`; when native
  FHIRPath reports `Coding` as an ambiguous complex container such as
  `BackboneElement`, only use a narrow Coding JSON shape fallback so
  JSON-looking string values are not treated as Coding evidence.


<a id="CL005"></a>

## Release 0.0.8 Domain 4 EXPLORER Rerun

- `QA-003` VERIFIED on 2026-06-07. CQL-authored interval parameter defaults
  must preserve parsed `low`, `high`, `lowClosed`, and `highClosed` metadata
  through population SQL generation. Do not flatten
  `Interval<DateTime> default Interval[@start, @end)` into a date-only closed
  tuple.
- Runtime two-tuple parameter bindings retain their compatibility behavior as
  closed intervals. The structured-default path is specifically for defaults
  parsed from CQL, where the authored bracket syntax is known.
- Keep measurement-period changes covered by
  `fhir4ds/cql/tests/integration/test_population_measurement_period.py`,
  native-loaded and forced Python fallback DQM-style probes, CMS integration,
  and CQL/DQM conformance.


<a id="CL006"></a>

## Release 0.0.8 Domain 6 SKEPTIC Rerun

- VERIFIED CLEAN on 2026-06-07 for `FHIRDataLoader` ingestion boundaries.
  Strict NDJSON and Bundle loads must validate the full batch before deleting
  or inserting rows, including duplicate identities queued for replacement,
  valid-JSON non-object records, missing/invalid `resourceType`, invalid ids,
  and decoded non-standard JSON numbers such as `NaN`.
- Non-strict NDJSON remains skip-and-warn. Keep
  `.temp/qa/domain6_skeptic_probe.py`,
  `fhir4ds/cql/tests/unit/test_fhir_loader.py`, source adapter tests, DQM
  integration, and DQM conformance aligned when changing loader ingestion.


<a id="CL040"></a>

## CQL-08 SKEPTIC Iteration 1 (Nullological Operators) — 2026-07-01

- `QA-001` RESOLVED. CQL v1.5.3 Developer's Guide §Nullological Operators
  and Translation Semantics Table 6-F mandate that infix forms
  (`X is true`, `X is false`, `X is null`, `X is not null`,
  `X is not true`, `X is not false`) are equivalent to their function-call
  forms (`IsTrue(X)`, `IsFalse(X)`, `IsNull(X)`). The translator previously
  emitted divergent SQL when `X` was a top-level `define` alias wrapping a
  static literal: `IsTrue(MyVal)` correctly inlined to `IsTrue(TRUE)` via
  the `static_inline_functions` set in
  `fhir4ds/cql/translator/expressions/_functions.py:1148-1163`, but
  `MyVal is true` emitted
  `IsTrue(EXISTS (SELECT 1 FROM "MyVal" AS sub WHERE sub.patient_id = _pt.patient_id))`,
  treating the scalar alias as a FHIR resource retrieve. Population-SQL
  output was functionally correct by accident (the alias CTE emits
  `WHERE TRUE` for Boolean scalars and projects the literal value for other
  types), but standalone SQL was unusable and the translation was
  semantically inconsistent with the spec.
  Root cause: `_translate_unary_expression` in
  `fhir4ds/cql/translator/expressions/_operators.py:6558-6588` called
  `self.translate(expr.operand)` directly for the infix nullological
  operators without consulting `_static_conversion_source_node` (the same
  helper the function-call path already used).
  Fix: consolidated the six scattered `if operator == "is ..."` blocks
  into one block that resolves the operand via
  `_static_conversion_source_node(expr.operand)` first, falling back to
  `expr.operand` only when no static alias is available. The fix preserves
  `boolean_context=True` for Boolean-test operators (`is true`, `is false`,
  `is not true`, `is not false`) so dynamic FHIR Boolean fields continue to
  project through `fhirpath_bool` — an earlier draft used
  `boolean_context=False` uniformly and regressed `Patient.active is true`.
  Coverage:
  `test_cql_infix_nullological_inlines_static_define_aliases_cql08_skeptic`
  added to
  `fhir4ds/cql/duckdb/tests/integration/test_nullological_parity.py`.
  Full conformance 2822/2822 unchanged; CQL unit 4478/4478 unchanged.

### Architecture Invariant (CQL-08 SKEPTIC 2026-07-01)

The translator MUST produce semantically equivalent SQL for the infix and
function-call forms of every CQL operator that has both forms. CQL v1.5.3
Translation Semantics Table 6-F establishes this equivalence for
`is true`/`IsTrue`, `is false`/`IsFalse`, `is null`/`IsNull`. Any
optimization applied to one form (e.g., static-alias inlining) MUST be
applied to both. When adding new optimizations or new operator forms,
audit the parallel paths in
`fhir4ds/cql/translator/expressions/_functions.py::_translate_function_call`
and
`fhir4ds/cql/translator/expressions/_operators.py::_translate_unary_expression`
together.


<a id="CL062"></a>

## CQL-15 EXPLORER Iteration 1 (Interval Operators Part 1) — 2026-07-02

- Fresh EXPLORER fuzz/pathological probe (87 cases × 2 backends) found
  **4 new bugs** on the `expand` surface that the prior SKEPTIC + HISTORIAN
  passes had missed. All 4 RESOLVED with surgical fixes; full conformance
  2822/2822 preserved.

- **EXPLORER-001 HIGH §Expand RESOLVED**: `expand Interval[@2024-01-01,
  @2025-01-01] per 1 year` returned `["2024T","2025T"]` on native C++
  extension. The `"YYYYT"` form is malformed — `T` is only valid as a
  date/time separator (e.g. `YYYY-MM-DDTHH:mm:ss`), not as a year-precision
  terminator. Per CQL §9 Date, year-precision dates serialize as the
  canonical 4-digit year YYYY. Root cause:
  `extensions/cql/src/cql/datetime.cpp:295-297` in
  `DateTimeValue::to_string()` emitted `oss << "T"` for
  `precision == Precision::Year && !has_time`. Fix: removed the `T`
  emission. The parser still accepts both `YYYY` and `YYYYT` forms for
  backward compatibility.

- **EXPLORER-002 MEDIUM §Expand RESOLVED**: Python fallback `expand` did
  NOT truncate temporal bounds to per-precision, while C++ did. Per CQL
  §19.10 Expand: "If the interval boundaries are more precise than the per
  quantity, the more precise values will be truncated to the precision
  specified by the per quantity." Example: `expand Interval[@2024-01-01,
  @2024-03-31] per 1 month` must return `["2024-01","2024-02","2024-03"]`
  (month precision), not `["2024-01-01",...]` (day precision). Root cause:
  `_format_dt` in `_expand_temporal` at
  `fhir4ds/cql/duckdb/udf/interval.py:3240-3245` always used
  `strftime('%Y-%m-%d')` for date or full datetime format. Fix: updated
  `_format_dt` to truncate output to the step unit's precision (year,
  month, day, hour, minute, second, millisecond), mirroring the C++
  `PrecisionForExpandUnit` truncation pattern.

- **EXPLORER-003 MEDIUM §Expand RESOLVED**: `expand Interval[null as
  Integer, null as Integer]` returned `[]` on Python vs `None` on C++.
  Spec is permissive ("implementations are allowed to not return
  results"), but the two backends must agree on the surface contract.
  Root cause: Python `_expand_impl` fell through to `[]` for empty
  intervals. The translator emits bounds as the sentinel string
  `"__null__"` (via `intervalFromBounds`), not as JSON null, so the
  original `low_raw is None` check didn't match. Fix: added explicit
  null-bounds detection at the top of `_expand_impl`'s single-interval
  path that recognizes both JSON null and the `"__null__"` sentinel
  string, returning None.

- **EXPLORER-004 LOW §Expand RESOLVED**: `expand Interval[1 'g', 5 'g']
  per 1 'mg'` (4001-item list) had IEEE 754 floating-point accumulation
  drift in C++ (index 3999 = `4.9990000000000006` instead of clean
  `4.999`). Python used Decimal-based accumulation and was clean. Root
  cause was two layers: (1) C++ `ExpandQuantityInterval` accumulated by
  repeated `current += step_value` instead of index-based
  `start + n*step_value`; (2) C++ `FormatExpandQuantity` did not round
  to spec-mandated 8-digit Decimal scale before serialization. Fix:
  index-based accumulation + `std::round(value * 1e8) / 1e8` rounding in
  `FormatExpandQuantity`.

- **Side discovery during EXPLORER-002 verification (RESOLVED)**: Python
  `_expand_points_impl` aggressively coerced string values to int/float,
  which would have turned year-precision `"2024"` into integer `2024`
  (changing the type from Date to Integer). Added a temporal-string
  regex guard so date/datetime/time strings preserve their string form.

- **NOT A BUG Registry (EXPLORER additions)**:
  - `5 in (null as Interval<Integer>)` → False. Per §19.11 In, "If the
    second argument is null, the result is false" (not null).
  - `(null as Interval<Integer>) includes Interval[1, 5]` → None. Per
    §19.12 Includes interval-interval overload, "if either argument is
    null, the result is null" (NOT False — that is the point-interval
    overload's null-first-arg contract, which is a synonym for contains).

- **Recurring pattern reinforced (1st instance for "expand per-precision
  truncation requires symmetric Python/C++ formatting" bug class)**: When
  the C++ extension's expand truncates output to per-precision via
  `PrecisionForExpandUnit`, the Python fallback must mirror this
  truncation in its formatting helper. The Python `_format_dt` (or
  equivalent) must branch on the step unit, not unconditionally use the
  input date/datetime format. Otherwise the Python backend returns
  full-precision strings while C++ returns truncated strings, creating
  parity diffs that surface as silent type drift in downstream
  consumers.

- **Recurring pattern reinforced (1st instance for "DateTimeValue
  year-precision serialization must not emit a trailing T" bug class)**:
  Any `to_string()` for date/datetime values must NOT emit a `T` unless
  time components follow. Year-precision dates serializing as `"YYYYT"`
  produce literals that violate CQL §9 Date's canonical 4-digit-year
  form. When adding new precision-truncation branches to a
  date/datetime serializer, the year-precision case must produce just
  `YYYY`, NOT `YYYY` + `T`. The parser may continue to accept the
  malformed form for backward compatibility, but the serializer must
  emit canonical form.


<a id="CL093"></a>

## medterm4ds Phase 1 — Terminology Abstraction (Foundation)

**Implemented:** 2026-07-03, target version 0.0.11.
**FDD:** `fhir4ds-private/docs/architecture/plans/FEATURE_MEDTERM4DS_PHASE1_TERMINOLOGY.md`.

### Architecture

- New subpackage `fhir4ds/cql/terminology/` exposes a structural
  `TerminologyEndpoint` Protocol with two adapters
  (`HTTPTerminologyEndpoint` for the medterm4ds sidecar,
  `InProcessTerminologyEndpoint` for in-process calls) and an
  env-driven `get_terminology_endpoint()` factory.
- `DependencyResolver` gained an optional `terminology_endpoint=` kwarg
  (default `None`). On a local lookup miss, if an endpoint is configured,
  the resolver calls `endpoint.expand(url)` and synthesizes a
  `ResolvedValueSet` with `provenance="terminology_endpoint"` and
  `source_path=None`.

### Integration Notes (initial fragile areas)

1. **Zero-dependency import invariant.** `import fhir4ds` and
   `import fhir4ds.cql.terminology` MUST NOT pull `httpx` or
   `medterm4ds`. Adapter modules are imported only inside the factory
   body. The `__init__.py` re-exports only the Protocol, dataclasses,
   and the factory function reference — never the adapters. Test
   coverage lives in `test_import_isolation.py`.
2. **Env-var laziness.** `factory.py` reads `FHIR4DS_TERMINOLOGY_*` only
   when `get_terminology_endpoint()` is called — never at module import.
   Tested in `test_env_laziness.py`.
3. **`ResolvedValueSet.source_path` is now `Optional[Path]`.** It is
   `None` for endpoint-resolved values. `loader.load_valuesets()` only
   reads `codes` so this is safe at the loader boundary. Future
   consumers MUST check `provenance` before dereferencing `source_path`.
4. **Failure-mode scoping (INV-8).** Endpoint exceptions in the
   resolver fallback path are swallowed and logged at WARNING. This
   applies ONLY to `DependencyResolver.resolve_valueset`. Direct callers
   of `endpoint.expand()` should let exceptions propagate.
5. **medterm4ds symbol drift.** `InProcessTerminologyEndpoint` lazily
   imports the canonical post-PyPI medterm4ds 0.0.1 surface — never the
   pre-PyPI `fhir_api_helpers` paths that were removed in commit
   `bd5d7ded`. The four symbols the adapter depends on are:
   - `medterm4ds.LocalDuckDBEngine` (top-level re-export; preferred
     import path used in `in_process_adapter.py:94`).
   - `medterm4ds.engines.duckdb.engine.LocalDuckDBEngine` (full path,
     used as a safety-net fallback at `in_process_adapter.py:97` when
     the top-level re-export is not present).
   - `medterm4ds.Terminology.expand_url` (preferred ValueSet-expansion
     entry point — `Terminology` is the object returned by
     `medterm4ds.connect()`; the adapter calls it via
     `getattr(self._terminology, "expand_url", None)` at
     `in_process_adapter.py:265`).
   - `medterm4ds.apps.fhir_api.expand_url_pattern` (fallback path used
     when `Terminology.expand_url` is unavailable, at
     `in_process_adapter.py:296`).
   - `medterm4ds.services.discovery.search_names` (the canonical
     text-search service used at `in_process_adapter.py:388`).
   **Known limitation:** the pre-PyPI draft mentioned
   `expand_intensional` as a programmatic entry point. On the published
   PyPI medterm4ds 0.0.1 wheel `expand_intensional` has NO programmatic
   entry point — it is reachable only via the HTTP FHIR server. The
   adapter does NOT call `expand_intensional`; intensional ValueSet
   expansion goes through `expand_url` / `expand_url_pattern` instead.
   If these symbols drift between medterm4ds releases the adapter
   degrades to empty results with a WARNING — it does NOT crash the
   resolver. Verify symbol stability at Phase 2 / Phase 3 time.
6. **Phase 1.5 deferred.** Plumbing `terminology_endpoint=` through
   `evaluate_measure(...)` and removing `terminologyEndpoint` from
   `_UNSUPPORTED_TOP_LEVEL` in `fhir_server/parameters.py` is explicitly
   out of Phase 1 scope. Phase 1.5 task will own that work.


<a id="CL094"></a>

## medterm4ds Phase 2 — Auto-Coding Loader

**Implemented:** 2026-07-03, target version 0.0.11.
**FDD:** `fhir4ds-private/docs/architecture/plans/FEATURE_MEDTERM4DS_PHASE2_AUTOCODING.md`.

### Architecture

- New module `fhir4ds/cql/loader/auto_coder.py` exposes `AutoCoder`,
  `AutoCoderConfig`, and `augment_resource()`. The AutoCoder runs
  text-only `CodeableConcept.text` through a Phase 1
  `TerminologyEndpoint.search_batch`, takes the top-k ranked
  `SearchResult` matches, and writes them back as Codings on the
  same CodeableConcept — each carrying the structured
  `autocoding_extension` and `userSelected=False`.
- New module `fhir4ds/cql/loader/autocoding_extension.py` owns the
  canonical URL
  `https://fhir4ds.com/fhir/StructureDefinition/autocoding` plus
  builder/parser/predicate for the 6-field extension (engine,
  engine-version, search-mode, score, match-grade, index-version).
- New module `fhir4ds/cql/loader/category.py` owns the
  resource-type → category map and the NFKC text normalizer.
- `FHIRDataLoader.__init__` gained `auto_coder: Optional[AutoCoder] = None`
  (TYPE_CHECKING forward-quoted — zero runtime dependency). When
  non-None, `augment_resource(resource)` fires at the top of both
  `load_resource` and `load_resources`, BEFORE validate/serialize.
  With `auto_coder=None` (the default), behavior is byte-identical
  to pre-Phase-2 (INV-1 regression enforced by tests).
- The `autocoding_cache` DuckDB table lives in the same connection
  as the `resources` table (one transactional scope). PK is
  `(text_hash, category, search_mode, index_version)` so an
  index refresh changes the key and forces fresh searches (INV-8).
  The cache stores the FULL pre-filter `result_json` so threshold /
  top_k changes do not invalidate cache entries.

### Integration Notes (initial fragile areas)

1. **Opt-in / zero-behavior-change default.** With `auto_coder=None`
   (the default), `FHIRDataLoader` is byte-identical to pre-Phase-2.
   This is enforced by `test_inv1_*` regression tests. Reviewers: any
   edit to `load_resource` / `load_resources` MUST preserve the
   `if self._auto_coder is not None:` guard pattern.
2. **Never raise from augment_resource (INV-9).** A bad resource MUST
   NOT break the load pipeline. `augment_resource` wraps every internal
   call in try/except Exception, logs WARNING, and returns the resource
   unchanged. Reviewers: do NOT narrow this exception clause — it is
   load-bearing.
3. **Cache stores FULL pre-filter result_json.** Threshold and top_k
   are applied AFTER cache lookup. If you change this, threshold/top_k
   changes will silently invalidate cache entries and break INV-7.
4. **Index-version probe-and-pin.** When
   `AutoCoderConfig.index_version=None` (default), the AutoCoder does
   a one-shot `endpoint.search_text("diabetes", "condition", mode=...)`
   probe at first cache miss and pins the version for the rest of the
   run. The probe is best-effort; on failure, "unknown" is pinned.
5. **v1 path walker limitations.** The dotted-path walker is
   dict-only; list-valued intermediates (e.g. `BodyStructure.image[]`)
   return None and the resource is skipped silently. Phase 4 NER
   pipeline will introduce list-aware path resolution.
6. **Top-level plumbing deferred (Phase 2.5).** Wiring `auto_coder=`
   through `evaluate_measure(...)` and `execute_cql(...)` is out of
   Phase 2 scope, mirroring Phase 1's deferral pattern. Callers
   construct `FHIRDataLoader` directly with the `auto_coder=` kwarg.
7. **Cache row growth.** `autocoding_cache` grows unbounded across
   runs. Acceptable for batch backfill. LRU eviction is a Phase 5
   streaming-readiness concern.
8. **Zero-dep guarantee preserved.** `AutoCoder` imports only stdlib
   at runtime (`hashlib`, `json`, `logging`, `dataclasses`, `math`,
   `typing`). The `TerminologyEndpoint` Protocol is imported only
   under `TYPE_CHECKING`. No `httpx`, no `medterm4ds` in the loader
   runtime path. Tested in `test_import_isolation.py` (Phase 1) +
   zero-dep smoke check in the FDD validation commands.


<a id="CL095"></a>

## Iteration 1 Domain 3 SKEPTIC (Interval / List Translation) — 2026-07-04

- `QA-001` RESOLVED (HIGH). Fluent-form `X.distinct()` previously
  lowered to DuckDB's native `ARRAY_DISTINCT`, which (a) did NOT
  preserve first-occurrence order and (b) silently dropped NULL
  elements. CQL §22 / Appendix B and the official
  `CqlListOperatorsTest.xml` (lines 119–159) require both order
  preservation and NULL preservation. The function form `distinct X`
  correctly lowered to the `"Distinct"` macro (alias for
  `CQLListDistinctEq`).
- Fix location: `fhir4ds/cql/translator/expressions/_lists.py:544-545`
  (method-form `.distinct()` dispatch). Changed from
  `SQLFunctionCall(name="ARRAY_DISTINCT", ...)` to
  `SQLFunctionCall(name='"Distinct"', ...)`, matching the function-form
  path in `_translate_distinct_expression` (`_lists.py:908,946-947`).
- Why CI missed it: the official CQL conformance suite only exercises
  the function form; no test in `CqlListOperatorsTest.xml` uses
  `.distinct()` fluent syntax. Real-world CQL measures frequently use
  fluent style.
- Regression tests:
  `fhir4ds/cql/tests/unit/test_sql_structure.py::TestFluentDistinctMacroEmission::test_fluent_distinct_uses_distinct_macro`
  and
  `::test_fluent_distinct_matches_function_form`.
- Residual risk: the function-form dispatch in
  `fhir4ds/cql/translator/functions.py:286-287` still references
  `array_distinct` as a defensive fallback, but the upstream
  function-form translator overrides it with the `"Distinct"` macro
  before SQL emission. Do NOT delete the override without verifying
  that fallback path is unreachable.
- Future maintainers: if you add a new list operator with both fluent
  and function forms, ensure BOTH dispatch paths route to the
  spec-compliant macro. The two paths live in different files
  (`expressions/_lists.py` for fluent method form,
  `expressions/_operators.py` / `_functions.py` for function form).

### NOT A BUG Registry additions (Domain 3 SKEPTIC iter 1)

- `intervalContains` / `intervalIncludes` correctly honor
  `lowClosed`/`highClosed`. Boundary points are included only when
  the relevant closed flag is true.
- `intervalMeets` correctly distinguishes share-a-point (False) from
  immediate-successor (True). Open-high + closed-low at the same
  point value correctly registers as a meet (because the open-high
  interval's effective end is the predecessor).
- `intervalOverlaps` correctly returns False for two intervals that
  share only an open boundary point.
- `intervalProperlyIncludes` returns False for self-inclusion and
  True for proper subsets including the case where one boundary is
  shared (per CQL §19.6 formal definition: `IncludedIn(B, A) and
  (start(A) <> start(B) or end(A) <> end(B))`).
- `AgeInYearsAt` correctly handles Feb 29 birthdays. Per CQL
  Appendix H, in non-leap years the anniversary is Feb 28; in leap
  years it remains Feb 29. Existing test
  `fhir4ds/cql/duckdb/tests/test_age_udfs.py:218-224` covers this.
- `Parameter "MP" Interval<DateTime> default Interval[@s, @e)`
  preserves `highClosed=FALSE` through population SQL generation
  (historical QA-003 fix is intact).
- `end of Interval[@s, @e)` correctly emits `intervalEnd(...)`,
  which returns the predecessor of the open-high bound (e.g.,
  `Interval[..., @2024-12-31T)` end = `2024-12-30T`).


<a id="CL100"></a>

## Iteration 6 / Domain 8 SKEPTIC (Error Handling, Robustness, API Contract) — 2026-07-05

Five issues filed (see evolution.json). SKEPTIC hypothesis-driven pass
over public API entry points and the medterm4ds integration surface.
All five RESOLVED in iter-6 FIX phase.

### Known Fragile Areas (Iteration 6 additions)

- `fhir4ds/__init__.py:24` and six sibling `__init__.py` files: every
  `__version__` string must be hand-bumped at release time. As of
  iter-6 FIX they all now report `0.0.11` matching `pyproject.toml`
  (QA-011 RESOLVED). Future release engineer: bump all 7 files in
  lockstep with `pyproject.toml`. Consolidation to a single
  `fhir4ds/_version.py` source of truth remains a recommended
  follow-up to prevent recurrence. The pip-installed
  `fhir4ds-v2==0.0.10` site-packages copy is replaced during the
  Release Engineer artifact gate.
- `fhir4ds/cql/loader/fhir_loader.py:571` (`load_file` JSON parse):
  now wraps `json.JSONDecodeError` into
  `ValueError("Malformed JSON in <path>: ...")` (QA-012 RESOLVED),
  symmetric with the sibling `load_ndjson:616-622` wrap. Keep the two
  paths symmetric when touching either.
- `fhir4ds/cql/loader/fhir_loader.py:300-308`
  (`FHIRDataLoader.load_resource`): now wraps closed-connection
  errors into `ConnectionException("Cannot load FHIR resource: DuckDB
  connection is closed")` (QA-015 RESOLVED), symmetric with the
  `cql/__init__.py:384-389` `evaluate_measure` wrap pattern.
- `fhir4ds/core.py:285-302` (`fhir4ds.register`): same closed-
  connection wrap pattern (QA-015 RESOLVED) —
  `ConnectionException("Cannot register fhir4ds UDFs: DuckDB
  connection is closed")`. The guard runs after the TypeError
  isinstance check but before any `con.execute` so the closed
  connection no longer leaks the raw DuckDB message.
- `fhir4ds/cql/terminology/factory.py:72-78`
  (`get_terminology_endpoint` entry): now type-validates `config`
  and raises `TypeError("config must be a TerminologyConfig or None,
  got <type>")` for non-`TerminologyConfig` inputs (QA-013 RESOLVED).
  Docstring `Raises:` section updated.
- `fhir4ds/cql/terminology/http_adapter.py:155-165`
  (`HTTPTerminologyEndpoint.__init__`): now validates `base_url`
  shape via `urllib.parse.urlparse` and rejects non-`http(s)` schemes
  or missing `netloc` with `ValueError("base_url must be an http(s)
  URL with host, got <url>")` (QA-014 RESOLVED). Common typos
  (`localhost:8001/fhir` missing scheme, `ftp://`, plain strings) are
  caught at construction instead of being deferred to the first
  network call.

### NOT A BUG Registry (Iteration 6 additions)

- `fhir4ds.viewdef.generate_view_sql` and `parse_view_definition`
  raise typed `ParseError` / `ValidationError` / `TypeError` with
  actionable messages across all probed malformed input shapes
  (truncated JSON, missing `resource`, missing `select`, non-str/dict
  input, None). The viewdef parser path is well-typed and need not be
  touched.
- `fhir4ds.cql.parse_cql` raises `TypeError` (non-str), `ValueError`
  (empty string), and `ParseError` (syntactically invalid CQL with
  line/column attribution). The CQL parser path is well-typed.
- `fhir4ds.cql.evaluate_measure` validates `audit_mode`,
  `library_path` (existence, file-vs-dir), and `output_columns` /
  `patient_ids` types, all with actionable messages. The closed-
  connection path correctly wraps into "Cannot evaluate measure:
  DuckDB connection is closed". The CQL evaluator path is well-typed.

### Architecture Invariants (Iteration 6 / Domain 8 SKEPTIC additions)

- **INV-8 (typed exceptions on public surfaces)**: every public entry
  point in `fhir4ds`, `fhir4ds.cql`, `fhir4ds.cql.terminology`, and
  `fhir4ds.cql.loader.FHIRDataLoader` must raise typed fhir4ds
  exceptions (`TypeError`, `ValueError`, `ConnectionException` with
  fhir4ds-namespaced messages) on bad input. Raw stdlib exceptions
  (`json.JSONDecodeError`, `AttributeError`) and raw DuckDB messages
  (`duckdb.ConnectionException: Connection Error: Connection already
  closed!`) must never leak from these surfaces. The closed-connection
  wrap pattern established by `evaluate_measure` is now applied at
  `register` and `load_resource` as well — keep the pattern when
  adding new public entry points.
- **INV-9 (fail-fast construction)**: constructors accepting URLs
  (`HTTPTerminologyEndpoint`, future `*Endpoint` classes) must
  validate scheme + host at `__init__` time, not defer to the first
  network call. Use `urllib.parse.urlparse` and reject schemes
  outside the documented set (`http`, `https`) or missing `netloc`.
- **INV-10 (release version lockstep)**: every public `__init__.py`
  `__version__` string must equal `pyproject.toml`'s `version` at
  commit time. The pre-release pytest at `fhir4ds/tests/test_version.py`
  enforces this; failure is a release blocker. Consolidation to a
  single `fhir4ds/_version.py` source of truth remains a recommended
  follow-up.

### Architecture Verdict (Iteration 6 / Domain 8 — Architect phase)

All 5 RESOLVED issues verified minimal, correct, and consistent with
existing patterns. QA-011 version drift catch is high-value. No new
drift. No new findings. Structural health: SOUND. ARCH-001, ARCH-002,
ARCH-004 (LOW) remain OPEN as pre-existing iter-1/2/4 follow-ups,
unchanged by iter-6.


<a id="CL103"></a>

## CQL-03 Spec Compliance (Temporal and Complex Types) SKEPTIC iter 1 — 2026-08-19

- `QA-001` RESOLVED. CQL 1.5 grammar DATE/TIME/DATETIME literals must be
  strictly shaped. `fhir4ds/cql/parser/lexer.py:_validate_datetime_literal`
  was rewritten from ad-hoc partial checks to a full grammar-shape match:
  zero-padded components, optional `Z|±hh:mm` offset limited to
  [-14:00,+14:00], calendar validation incl. leap years, Time-literal range
  checks and no offset on Time literals. Previously accepted silently:
  `@2024-01-15.year` (evaluated to string "2024-01-15.year"), `@2024-1-1`
  (`= @2024-01-01` → True), `@2024-02-30` / `@2019-02-29` round-trips,
  `+99:00` / `+02` offsets, `@T14:30:22+02:00`, `@T24:00` at lex time.
  Coverage: `test_cql_malformed_temporal_literals_rejected_at_lex_time_per_spec`
  in `fhir4ds/cql/duckdb/tests/integration/test_temporal_complex_parity.py`.
- `QA-002` RESOLVED. CQL 1.5 §Equal (Quantity): "operating on quantities
  with invalid units will result in a null". Native C++
  `quantity_compare()` same-code branch compared values without unit
  validation (`5 'xyz' = 5 'xyz'` → True, `~` → True). Added
  `same_code_unit_valid_for_compare()` guard in
  `extensions/cql/src/cql/quantity.cpp`: identical codes compare by value
  only for valid units — table/calendar/'1' units, UCUM annotations
  ('{dose}', '[pH]'), annotated known units ('mm[Hg]' → 'mm'), or
  compounds of valid components ('mg/m2'). Unknown codes ('xyz') → null
  (Equal) / false (Equivalent). CAUTION: a first table-only guard version
  regressed 3 DQM measures (CMS69/CMS771/CMS1218 — their CQL compares
  '{...}', 'mg/m2', and '[pH]' quantities); the baseline gate caught it.
  Extension rebuilt md5 `67c1b10a93db5cc47b26082dfc43de21`, deployed to
  repo bundle + site-packages. Coverage:
  `test_cql_invalid_unit_quantity_comparison_returns_null_per_spec`.
- `QA-003` INTENDED: `ToString(1:8)` renders `1.0 '1':8.0 '1'` (Decimal
  semantics, pinned in `test_ratio_udfs.py`) while `ToString(5 'mg')` strips
  trailing `.0` (macro). Both backends agree; spec silent. No change.

### NOT A BUG Registry additions (CQL-03 spec-compliance SKEPTIC 2026-08-19)

- Dot component access on temporals (`@2024-01-15.year`) is NOT CQL syntax;
  the canonical accessor is `year from X` (verified correct, all
  components). Dot access on computed temporals (`ToDate('...').year`)
  returns null as unknown-property semantics.
- `ToQuantity('5.5 cm')` (unquoted unit) → null: the spec format is
  `(+|-)?#0(.0#)?('<unit>')?` — the unit must be a quoted literal inside
  the string.
- `ToQuantity(1 'mg')` → null: no Quantity overload of ToQuantity in the
  spec (String/Integer/Long/Decimal/Ratio only).
- `@2012-01 ~ @2012-01-15` → false and `=` → null: uncertainty semantics
  (Equivalent is total, equality is uncertain) — confirmed on both backends.
- `1:8 ~ null` → false per §Equivalent's always-boolean contract.

### Known Fragile Areas (CQL-03 spec-compliance additions)

- `fhir4ds/cql/parser/lexer.py:_validate_datetime_literal`: regex patterns
  MUST be composed by string concatenation, NOT rf-strings — f-strings
  treat regex quantifiers like `{2}` as replacement fields and silently
  corrupt the pattern (`\d2` instead of `\d{2}`).
- `extensions/cql/src/cql/quantity.cpp:quantity_compare` same-code branch:
  MUST keep the `same_code_unit_valid_for_compare` guard so unknown UCUM
  codes return null instead of value-comparing. The guard MUST accept UCUM
  annotations ('{dose}', '[pH]'), annotated units ('mm[Hg]'), and compound
  units ('mg/m2') — eCQMs depend on them (CMS69/771/1218). Do not simplify
  it to a bare table lookup. A separator-free bare code MUST NOT recurse
  into itself (early return false) or the extension segfaults on stack
  overflow. Keep in lockstep with the Python fallback's pint-failure →
  null path in `fhir4ds/cql/duckdb/udf/quantity.py` (note: the Python
  fallback still nulls '{dose}'-style annotations that native accepts —
  pre-existing divergence, conformance runs native).

### CQL-03 spec-compliance doctrine refinements (2026-08-19, remediation)

- Timezone-offset RANGE errors in temporal literals (+14:30, +99:00) are a
  VALUE error, NOT a lexical error: they must lex fine and evaluate to null
  at runtime (pinned by test_datetime_part1_parity.py
  AddInvalidTimezone/BeforeInvalidTimezone/etc.). The lexer enforces offset
  SHAPE only (`Z` or `±hh:mm`, two-digit zero-padded). Do not add a ±14:00
  range check to the lexer.
- The Python fallback quantityCompare now has a same-code fast path
  (`_same_code_unit_valid_for_compare` in
  `fhir4ds/cql/duckdb/udf/quantity.py`) mirroring the native guard:
  identical codes compare by value only for valid units; UCUM annotations
  ('{dose}', '[pH]') and annotated/compound cores resolve through
  `_is_valid_quantity_unit` after stripping `{...}`/`[...]` segments.
  Equivalence (`~`/`!~`) in the fast path MUST use
  `_apply_quantity_compare` with `_decimal_equivalence_precision` (plain
  float equality breaks the pinned `1.24 'mg' ~ 1.2 'mg'` → True case).
- Out-of-range offsets only surface on USE: `@...+99:00 = @...+99:00`
  → null, `+ 1 hour` → null; a bare literal define echoes the literal
  text. Consistent with the translate-valid/runtime-null doctrine.


<a id="CL104"></a>

## CQL-03 Spec Compliance HISTORIAN iter 1 — 2026-08-20

Probed constructors (partial precision, out-of-range → null), MinValue/
MaxValue, calendar month-end truncation (incl. leap years), uncertain-
precision ORDERING, UCUM case-sensitivity lattice, Ratio tuple selector,
Time wrap-around; ~130 dual-backend cases
(`.temp/qa/cql03_historian2_2026_08_20/`). SKEPTIC's two fixes re-verified
intact.

### Resolved (details in .ai_loop/engineer_handoff.md)

- QA-001 HIGH: same-code quantity comparison validity is now judged by a
  STRUCTURAL UCUM grammar (metric prefixes incl. two-char 'da', power-of-
  ten terms `10*3`/`10^-6`, single-digit exponent suffixes `cm3`/`m3`,
  supplement symbols 'l' liter / 'G' gauss), NOT conversion-table/pint
  lookup. `*` is NOT a compound separator (UCUM uses it only inside power
  prefixes). Native `is_valid_ucum_atom()` in
  `extensions/cql/src/cql/quantity.cpp` and Python
  `_is_valid_ucum_atom()` in `fhir4ds/cql/duckdb/udf/quantity.py` must
  stay in lockstep (`_UCUM_VALIDITY_SYMBOLS` mirrors the 85-entry shared
  table keys). The Python same-code path must NOT fall through to pint for
  invalid identical codes (pint is case-insensitive and rescues the bare
  prefix 'M'). This also fixed the prior '{dose}'-annotation python-null
  divergence. Extension md5 3da236e1fb13c991704fc89acce5a65d.
- QA-002 HIGH: `Ratio { numerator: X, denominator: Y }` tuple selectors
  fold to canonical FHIR Ratio JSON via `_fold_ratio_instance()`
  (`fhir4ds/cql/translator/expressions/_lists.py`) with quantity-object
  components (CAST(parse_quantity(...) AS JSON)); Integer/Decimal
  components implicitly convert to unit-'1' quantities. Generic
  json_object emission breaks ratioCompare validity (double-encoded
  strings) — do not revert.
- QA-003 MEDIUM: MinValue/MaxValue(T) fold to compile-time constants in
  `_translate_min_max_value()` (`_functions.py`) for Integer/Long/Decimal/
  Date/DateTime/Time; other types raise typed TranslationError. Prevents
  untranslated passthrough → DuckDB Catalog Error.
- QA-004 LOW DEFERRED: cross-code comparisons across metric-PREFIXED units
  (`5 'ML' < 5 'ml'`, `5 'kg' = 1000 'dag'`) still null on native (no
  prefix-aware conversion algebra; FP-18 deferred family).

### NOT A BUG Registry additions (CQL-03 HISTORIAN 2026-08-20)

- DateTime constructor vs literal comparisons are PRECISION-driven:
  `DateTime(...,0,2) = @...T10:30:22.000+02:00` → True, but ms-precision
  ctor vs second-precision literal → `=` null / `~` false — identical to
  literal-vs-literal ms-mismatch semantics. Not a ctor-comparison bug.
- Month-end truncation (`@2024-01-31 + 1 month` → 2024-02-29), Time
  wrap-around, uncertain-precision ordering (decidable → bool, requiring
  missing precision → null), out-of-range constructor components → null:
  all verified conformant both backends.

Gate after fixes: 2832/2832 conformance; chunk parity file 20/20; CQL
duckdb suite 780 passed / 5 skipped.


<a id="CL105"></a>

## CQL-04 HISTORIAN launch (2026-08-20, iter 1 → CLEAN)

- QA-001 (HIGH, RESOLVED): unary `not` was parsed at the deepest precedence
  tier (`parse_unary_expression`), binding tighter than equality/comparison/
  membership/`between`. The CQL 1.5 grammar (HL7/cql v1.5 `cql.g4`
  `expression` alternative ordering) places `notExpression` BETWEEN `and`
  and the comparison alternatives — `not X in Y` must parse as
  `not (X in Y)`. Canonical forms `not 5 in {1,2}`, `not 1 = 2`, `not 3 < 2`
  previously raised TranslationError. Fixed by adding
  `parse_not_expression()` between `parse_and_expression` and
  `parse_equality_expression` (parser.py) and removing NOT from
  `parse_unary_expression`. Regression test:
  `test_cql_not_precedence_looser_than_comparisons_per_grammar` in
  `fhir4ds/cql/duckdb/tests/integration/test_logical_parity.py`.
- Precedence doctrine (grammar-verified): not > and > or/xor > implies is
  only the LOWER half; the full order is `is null/is true/...` and
  comparisons/membership/between/union > not > and > or/xor > implies.
  `not X is null` correctly parses as `not (X is null)` (postfix binds
  tighter).
- Gate: conformance 2832/2832; CQL pytest 5710 passed / 9 skipped;
  test_logical_parity.py 53/53.
- Probes: ~/src/fhir4ds/.temp/qa/cql04_historian2_2026_08_20/probe.py.


<a id="CL106"></a>

## CQL-05 Structural Type Operators (2026-08-20, SKEPTIC launch)

**Hardened in CQL-05 SKEPTIC iteration (2026-08-20).** First/Last/`singleton from` over a bare
retrieve must lower to a per-patient correlated subquery over the retrieve CTE
(`_translate_first_last_over_retrieve` in `translator/expressions/_functions.py`); never emit
`LIST_EXTRACT("<CTE>", 1)` without a FROM. Query sources over Children()/Descendants() bind
their alias per element via UNNEST + `_lt_<alias>` (structural handler in
`translator/expressions/_query.py`); element-value aliases (list literals, Children/Descendants
sources) must not be qualified with `.resource` in is-checks (`_alias_is_element_value`), and
`_cql_typed_value_type_check` reads the `__fhir4ds_cql_type` tag for `_lt_` items.
`translator/correlation.py` must not inject patient_id correlation into subqueries with no FROM
clause (unnest list sources are patient-independent). `exists()` over row-subquery list sources
lowers to EXISTS, never `list_count(subquery)`. FHIR primitive families satisfy System-type
`is` targets through the data-driven `FHIR_TYPE_TO_CQL_TYPE` map in `translator/inference.py`
(FHIR.code/id/uri/... are System.String); FHIR-qualified targets (`FHIR.code`, `FHIR.string`)
skip both the static System-type shortcut and the clinical Code routing — FHIR.code is not the
CQL clinical Code type. Known deferred gap (QA-005): value comparisons (`C > 3`) over tagged
Children/Descendants items still see the JSON tag wrapper as VARCHAR; `is`/`as`/Convert unwrap
correctly. Regression coverage: `duckdb/tests/integration/test_structural_type_parity.py`.


<a id="CL107"></a>

## CQL-07 To-Conversions (2026-08-20, HISTORIAN launch)

**ToQuantity JSON dispatch is dual-shape (2026-08-20, HISTORIAN fix).** CQL 1.5
Appendix B §ToQuantity (Table 9-E) accepts BOTH Ratio JSON (divide numerator by
denominator) and Quantity JSON (identity: "the quantity itself").
`udf/quantity.py::toQuantity()` tries `_quantity_from_ratio_json()` first, then
`_quantity_identity_from_json()` (shape-validated via `is_valid_quantity_object`,
re-emitted canonically; invalid shapes stay null). Native `cql::to_quantity`
(quantity.cpp) carries the same '{'-identity branch — keep the two in lockstep.
Reminder: `ToQuantity` is Python-preferred (`_PYTHON_PREFERRED_CPP_CONFLICTS`,
macro → `__fhir4ds_py_toquantity`), so the Python UDF is the conformance
authority on both backends; the native implementation is the WASM fallback.
Twin invariant re-verified: what `ConvertsToQuantity` accepts, `ToQuantity`
converts.
- NOT A BUG Registry additions (verified spec-compliant this iteration):
  - `ToQuantity(Ratio)` with non-annihilable cross units yields a ratio unit
    (e.g. `g/mg`), consistent with quantity division — not null.
  - `RatioToString` trailing `.0` Decimal formatting (e.g. `10.0 'mg':2.0 'mL'`)
    is pinned (`test_ratio_udfs.py`).
  - `ToTime` normalizes away a timezone offset and preserves input precision
    (`T14:30:00.0+05:30` → `T14:30:00.0`), fixture-pinned.
  - Direct-SQL `ToString(<raw Ratio JSON VARCHAR>)` passes the JSON through;
    the translator dispatches `RatioToString` for Ratio-typed operands.


<a id="CL109"></a>

## CQL-09 EXPLORER Iteration 1 (Comparison Operators) — 2026-08-21

- Fixture doctrine (CMS72/CMS190 regression guard): `O.value as Quantity > 3.5`
  where the FHIR valueQuantity carries a non-UCUM unit display (e.g. "0" with
  no `code`) compares NUMERICALLY per official eCQM fixture expectations
  (FHIRHelpers unit: Coalesce(code, unit, '1')). The unit-'1' promotion applies
  only to static Quantity literals; making it global regressed CMS72
  (Denominator Exception) and CMS190 (Numerator) by one patient each —
  verified by A/B SQL diff (`quantity_value(...) > 3.5` vs promoted
  `quantity_compare`), root: quantityCompare cannot convert "0"→'1' and
  errors toward null. Future work (DEFERRED): UCUM-validity-gated numeric
  fallback inside quantity_compare for unparseable units, dual-engine.
- RESOLVED QA-001: static bare-numeric vs Quantity comparisons dropped units
  (`1 = 1 'm'` → true, `1 < 2 'm'` → true). Now promote the literal to a
  unit-'1' quantity (Table 9-E) and route through `quantity_compare`
  (`_operators.py` mixed branches). Dynamic choice-value disambiguation
  (`O.value = 1 'm'` JSON-check CASE) is unchanged.
- RESOLVED QA-002: `1 ~ 1 'm'` / `1 !~ 1 'm'` raised DuckDB BinderException
  (quantityCompare got a raw INTEGER). Same promotion added in
  `_translate_equivalence_op` → false / true per §9.7.
- NOT A BUG pins verified against fetched §9 text:
  - Equivalent on temporals at differing precision → FALSE (not null):
    `@2012-01-01T12:00 ~ @2012-01-01T12:00:00` → false; seconds+ms is one
    combined decimal precision (`.000` ~ no-ms → true); offsets compare as
    instants (`+01:00 ~ Z` shifted-instant → true).
  - `1 'year' ~ 1 'a'`, `1 'month' ~ 1 'mo'`, `7 'day' ~ 1 'week'` → true
    (calendar/definite-duration counterparts); `12 'month' ~ 1 'year'` → false.
  - Code/Concept ordered comparisons (`Code < Code`) → null: §9.10 defines
    Greater only for Integer/Long/Decimal/Quantity/Date/DateTime/Time/String
    and is silent on others; conservative null is the pinned behavior.
  - `true > false` → true: Boolean ordering unspecified in CQL (FHIRPath
    defines false < true); kept, unspecified-but-consistent.
  - Between with Date operand and DateTime bound deciding at day precision
    → true (`@2015-01-15 between @2015-01-01T00 and @2015-12-31`); §9.1 is
    `>= low and <= high`, decided at the first differing precision.
  - count(where-predicate all-null) → 0 (Count ignores null).
  - Out-of-range Integer literal (no L suffix) correctly rejected; >8
    fraction-digit Decimal literal rounds half-up (repo path; stale
    site-packages copies may still hard-reject — always use PYTHONPATH).
- Fragile area: stale site-packages `fhir4ds` shadowing the repo when
  PYTHONPATH is unset — probes must run with `PYTHONPATH=~/src/fhir4ds`.


<a id="CL110"></a>

## CQL-10 Arithmetic Part 1 (SKEPTIC re-launch iter 1, 2026-08-21) — ALL RESOLVED

Five spec violations found on both Python and C++ backends (zero parity
drift; probes in `.temp/qa/cql10/`). NOT A BUG confirmations below.

- RESOLVED QA-001: High/LowBoundary Decimal precision semantics — when precision
  < current decimal places the input is returned unchanged; spec requires the
  precision-bucket boundary (HighBoundary(1.587,2)=1.59, Low=1.58, prec 0 →
  2/1). Python `udf/math.py` and C++ `boundary.cpp` both affected.
- RESOLVED QA-002: Ceiling/Floor of Decimal beyond Integer extent must be null
  (Ceiling(3147483647.05), Floor(2147483648.2)); currently returns the value.
- RESOLVED QA-003: Mixed Integer+Long Add loses Long typing → DuckDB INT32
  OutOfRangeError (`1 + 2147483647L`); spec: Integer implicitly promoted to
  Long → 2147483648.
- RESOLVED QA-004: Abs typed-overflow guard only matches literal AST shapes;
  `Abs(-2147483648 - 0)` returns 2147483648 instead of null.
- RESOLVED QA-005: Exp/Ln/Log lower to DOUBLE, spec return type is Decimal
  (scale-8 per CQL-01 doctrine).

NOT A BUG (verified this pass): no Quantity overload exists for
High/LowBoundary — Quantity input → null is spec-correct. Log argument order
(Log(8,2)=3 via system.log(2,8)) correct. Mixed Integer+Decimal Add, exact
cqlDivide semantics, Exp/Ln/Log domain-error nulls, quantity Add unit-space
composition, and temporal boundary paths all verified correct.


### CQL-10 re-launch fix notes (2026-08-21)

- High/LowBoundary Decimal semantics now mirror the HL7 reference
  implementation (append 99999999/00000000 then setScale(precision, DOWN)):
  `HighBoundary(1.587, 2)` = 1.58, NOT 1.59 as the v2 spec prose example
  claims — fixtures/reference outrank prose (doctrine). Applied in Python
  `udf/math.py::_decimal_boundary_text` AND C++ `boundary.cpp`
  (`decimal_boundary_text` helper); extension rebuilt (md5
  774abbac349f6e6a755f7317ba4a4978) and deployed to repo bundle +
  site-packages.
- Ceiling/Floor are typed Integer with null on out-of-extent results
  (TRY_CAST AS INTEGER in translator registry/macros; Integer-extent guards
  in mathCeiling/mathFloor Python + C++). `Ceiling(2147483647.05)` → null.
- Mixed Integer+Long +,-,* lowers with BIGINT casts (CQL implicit
  Integer→Long promotion); previously `1 + 2147483647L` raised a DuckDB
  INT32 OutOfRangeError.
- Abs on statically-integral COMPUTED operands (e.g. `Abs(-2147483648 - 0)`)
  narrows via TRY_CAST to INTEGER/BIGINT → null on overflow. Bare literal /
  unary / minimum-FunctionRef forms keep the exact-NULL Step 2b guards
  (`test_primitive_parity` asserts to_sql == 'NULL' for those shapes).
- Exp/Ln/Log return DECIMAL(38,8) (Exp(1) → 2.71828183), per CQL Decimal
  return signatures and CQL-01 exact-Decimal doctrine; official fixtures
  (Round(Exp(1),8)) unaffected.
- NOT A BUG: `1 + 2147483647L` may INT32-overflow in DuckDB if Long typing
  is dropped again — regression-tested in
  test_arithmetic_operator_parity.py::test_cql_arithmetic_spec_compliance_boundaries_typing_and_promotion.

### CQL-10 HISTORIAN launch notes (2026-08-21)

- Reference-implementation verification (fetched
  `HighBoundaryEvaluator.kt`/`LowBoundaryEvaluator.kt` from
  cqframework/clinical_quality_language main): the Decimal boundary semantics
  are setScale(precision, DOWN) = toward zero. NEGATIVE results are therefore
  correct as implemented (`LowBoundary(-1.587, 2)` = -1.58, NOT -1.59) — do
  not "fix" toward floor semantics. Closes REV-030-002's negative-value
  concern for the decimal surface.
- Temporal boundaries: default precision maps through the reference's
  expandPartialMax/withPrecision precision-RANGE mapping
  (Date <=4/<=6/<=8; DateTime <=4/6/8/10/12/14/17; Time <=2/4/6/9).
  `HighBoundary(@2014)` = @2014 (expandPartialMax(YEAR) fills month/day with
  MINIMUMs) — pinned correct.
- QA-001 (HIGH): Decimal High/LowBoundary define results were degraded to
  DOUBLE (`TRY_CAST(CAST(... AS VARCHAR) AS DOUBLE)`) — 16-sig corruption on
  >15-sig values and loss of the fixture-mandated scale-8 rendering
  (LowBoundaryDecimal expects `1.58700000`). Now DECIMAL(38,8), same seam as
  Exp/Ln/Log.
- QA-002 (MEDIUM): statically-wrong-typed operands on the chunk operator
  family now raise a uniform typed TranslationError (previously a three-way
  split: silent null for Divide/Exp/Ln/Log/boundaries, raw BinderException
  for Abs/Floor/Ceiling, raw Conversion Error for HighBoundary precision).
- Probe-harness trap: `SELECT <generated> ::VARCHAR` binds the cast tighter
  than infix operators (`a + b::VARCHAR`); always parenthesize generated SQL
  before appending casts.


<a id="CL113"></a>

## CQL-12 SKEPTIC QA launch (2026-08-21) — string operators

- 77-case CQL 1.5 §17 spec-example matrix verified clean on BOTH native/C++ and
  Python-supplement engines (Combine null/empty-list → NULL, null separator
  ignored; +/Concatenate null propagation vs & null-to-empty; PositionOf
  empty pattern → 0 / not-found → −1; LastPositionOf('', s) → Length(s);
  Substring 0-based truncation with invalid bounds → NULL; Matches/
  ReplaceMatches single-line + `$1` substitution + escaped `$`).
- FRAGILE: string bracket indexing on a scalar string-valued define
  (`define Fam: First([Patient]).name.family; Fam[3]`) returned NULL — the
  RESOURCE_ROWS list-index branch in `_translate_indexer_expression`
  (`translator/expressions/_lists.py`) fired on `has_resource` alone instead
  of the RESOURCE_ROWS shape; scalar defines containing a Retrieve also set
  `has_resource`. See evolution.json QA-001.
- NOT A BUG (spec-silent, parity-consistent, do not "fix" without a fixture):
  `Split('A,',',')` → `['A','']` and `SplitOnMatches('a1b2','\d')` →
  `['a','b','']` keep trailing empty strings on both engines; the Java RI
  drops them but CQL 1.5 §17 does not specify trailing-empty handling.

- FIXED (CQL-12 SKEPTIC launch, 2026-08-21): bracket indexing a scalar
  String-valued define now routes through the public `Indexer` macro.
  `_definition_resource_cte_name` gates the RESOURCE_ROWS list-index lowering
  on `meta.shape == RowShape.RESOURCE_ROWS` (scalar defines containing a
  Retrieve also set `has_resource` and previously hijacked the lowering);
  `_is_string_index_source` treats scalar defines with cql_type String/Any as
  string indexer sources. Regression:
  test_string_operator_parity.py::test_cql_string_indexer_over_scalar_string_define.
- ARCHITECTURE DRIFT (open, LOW): static type inference returns Any for
  property chains over `First(Retrieve)` because schema metadata does not
  resolve complex-type subfields (`get_element_type('HumanName','family')`
  → None). Landing modelinfo-backed chained-property inference would remove
  the defensive Any-typed-scalar dispatch in `_is_string_index_source`.


<a id="CL119"></a>

## CQL-18 SKEPTIC Re-launch (List Operators Part 1) — 2026-08-22

- ROOT CAUSE DOCTRINE: dynamic multi-valued FHIR property operands lower to
  scalar `fhirpath_text` (FIRST-node truncation). Every CQL list operator
  (§10.x) must promote such operands to the full list projection
  `from_json(fhirpath(...), '["VARCHAR"]')` before list-macro dispatch. This
  is now centralized in
  `_promote_fhirpath_text_list()` (translator/expressions/_utils.py) and
  applied in `_list_contains_call`/`_list_has_all_call`/`_list_except_call`/
  `_list_intersect_call`/`_list_equal_call`/`_list_index_of_call`, the
  CQLListEquivalentEq dispatch, the Contains fallthrough (equality semantics,
  NOT substring, over dynamic FHIR paths), the Exists fhirpath_bool branch
  (COALESCE(list_count(...),0) > 0), the Distinct generic fallback, and the
  new `flatten` pre-translate (`_translate_flatten_pre`, preserves
  List<List<T>> nesting for `flatten { <dynamic list> }`).
- Fixed in this launch: `exists Patient.name.given` silently returned false
  with data present; `contains` used substring-over-first-node semantics;
  Distinct/Equal/Equivalent/Except/Intersect/IndexOf/Includes/IncludedIn/
  Flatten-of-list-literal raised DuckDB BinderExceptions over dynamic lists.
- Spec adjudications (fixtures outrank prose; verified against
  CqlListOperatorsTest.xml): distinct dedupes nulls ({null,null,null} →
  {null}) despite the §10.2 prose note; `null in {1,null}` → true despite the
  §10.9 IsNull example; ExceptLeft example pins null-right → left list.
  Both = and ~ on lists are ORDER-SENSITIVE (§10.3/§10.4 "in order").
- Regression test:
  test_cql_list_part1_dynamic_fhir_lists_execute_and_match_cpp_registration
  (population-SQL, py + cpp engines).


<a id="CL121"></a>

## CQL-20 HISTORIAN additions (2026-08-22)

- Dynamic query-element numeric aggregates (`Sum((from [Observation] O return
  O.valueQuantity.value as Integer))`, `ToDecimal(...)` elements, arithmetic
  `D + 0.0` derivations) route through the exact-typed list dispatcher
  (INTEGER/BIGINT width restore; DECIMAL(38,8) exact Sum/Product per CQL 1.5
  §2.3) — the generic row aggregate lowers through
  `SUM(TRY_CAST(x AS DOUBLE))` and loses Decimal exactness / Integer typing.
- Static element-type inference now covers Boolean-result operators
  (`is null`, comparisons, and/or/xor, in/is/like) and CQL arithmetic
  promotion (Integer/Long/Decimal; `/` always Decimal). PLACEMENT INVARIANT:
  these branches must stay AFTER the `as`-cast branch in `_element_type` —
  placing them earlier short-circuits choice-casts and re-breaks
  Min/Max(List<DateTime>) (CQL-20 SKEPTIC QA-003 regression vector).
- Arithmetic-inference soundness rule: unknown-typed operands are treated as
  numeric ONLY when they are plain Identifiers (query/lambda aliases);
  unknown function results (`all(...) + 1` in CumulativeMedicationDuration)
  must stay None — treating them as numeric misroutes struct-valued elements
  into `list_aggregate(..., 'sum')` and breaks DQM CMS128.
- Untyped-identifier × numeric-literal arithmetic no longer hardcodes
  TRY_CAST(... AS INTEGER) (_operators.py): target follows inferred static
  type, else the literal kind (float → DECIMAL(38,8)). `Sum((from {0.1, 0.2}
  D return D + 0.0))` previously returned 0 via NULL truncation.
- DEFERRED (out-of-chunk, pre-existing — verified by git-stash bisect):
  `Ratio { numerator: 1 'mg', denominator: 2 'mg' }.numerator.value` returns
  a list (test_temporal_complex_parity.py ratio accessor case fails on the
  inherited tree; equality/equivalence cases pass). Owner: CQL-03 surface.


<a id="CL122"></a>

## CQL-20 EXPLORER iteration additions (2026-08-22)

- Statistical aggregates (Median/StdDev/Variance/Population*) over DECIMAL
  lists use the shifted exact-decimal lowering (deviations from first
  non-null element; Median = anchor + median(devs)) in BOTH the translator
  static branch and the SQL macros (`macros/aggregate.py`). Rationale: DOUBLE
  casts corrupt sub-centesimal deviations at ≥1e10 magnitudes
  (Variance({1e11+.01, 1e11+.03}) was 0.00020024). INVARIANT: the
  dispatch-site shifted form is SQLArray-only — dynamic subquery lists must
  not embed the anchor inside the deviations lambda (DuckDB forbids
  subqueries in lambda bodies).
- `_static_list_element_types` sees through unary +/- numerics; negative
  decimal literals keep their element type (previously fell to the untyped
  DOUBLE path).
- NOT A BUG registry: AllTrue(null/empty/all-null) → true, AnyTrue → false,
  Count(null) → 0 (spec examples verified); GeometricMean zero → 0.0,
  negative → null (INTENDED); StdDev/Variance single-element → null,
  Population* single-element → 0; Sum Integer/Long extent overflow → null;
  scientific-notation literals rejected and 28-integer-digit Decimal limit
  enforced (§2.3); `iif` is FHIRPath not CQL (pass-through catalog error is
  prior CQL-06 doctrine).
- Known fragile (pre-existing, verified by stash bisect):
  `fhir4ds/cql/tests/unit/test_audit_mode.py` TestMinMaxAttribution arg_min/
  arg_max shape failures exist on the inherited tree.
- DEFERRED: GeometricMean exp(avg(ln)) artifact at 1e13+ (needs decimal
  ln/exp/sqrt); aggregates over query-as-query-source / define-alias list
  sources ("More than one row returned by a scalar subquery") — CQL-05
  QA-107 row-shape family, owner: query-plumbing chunk.

### Age-operator uncertainty (CQL-21, fixed 2026-08-22)

- `fhir4ds/cql/duckdb/udf/age.py`, `extensions/cql/src/cql/age.cpp` +
  `cql_extension.cpp` (`AgeFromStringTexts` = `AgeTextGuarded(
  CqlDurationBetweenString(...))`), translator `_functions.py`
  (`_translate_age_function` / `_translate_age_at_function`), and
  `_operators.py` (`_UNCERTAIN_BETWEEN_UDFS`, `_CQL_AGE_FUNC_NAMES`): ALL
  age surfaces are §22.21 duration calculations returning VARCHAR
  (integer string when certain, closed-interval JSON when the birthDate/asOf
  precision is below the operator precision). Crisp negative age → NULL;
  intervals spanning negatives are surfaced per spec. Full-precision
  birthDates give identical crisp results as before. The 1706-test gate has
  NO age fixtures (no CqlAgeOperatorsTest.xml), so spec prose is the sole
  anchor. FRAGILE: any new consumer of age results must go through
  `cqlUncertainCompare` — `age in Interval[a,b]` must lower to the
  uncertain-compare conjunction in `_operators.py` (interval-`in` branch),
  NOT raw SQL BETWEEN (VARCHAR vs INTEGER_LITERAL BinderException; broke 11
  DQM measures when missed). Uncertain Boolean comparisons stay nullable in their definition
  CTE and surface as false at population membership. See
  [FHIR4-143 invariants](invariants-fhir4ds__cql.md#FHIR4-143).
- After ANY cql_extension.cpp / age.cpp edit, rebuild
  (`cmake --build extensions/cql/build/release`) and deploy the binary to
  the repo bundle AND site-packages, and clear `~/.duckdb/extensions` —
  a stale binary produced NULL-instead-of-interval divergences that looked
  like code bugs (bit again in CQL-21).

### Known out-of-chunk unit-suite failure (logged CQL-21 QA-002, 2026-08-22)

- `test_logical_parity.py::test_cql_boolean_define_alias_feeds_logic_by_value`
  fails in the shared campaign tree: a define alias of a SINGLE-valued
  Boolean FHIR property (`define F: Patient.active`) is marked
  `_definition_is_dynamic_list` (fhirpath_text shape) → meta cql_type
  `List<Any>`, which `_validate_boolean_operand` then rejects for
  `F and true`. Works at HEAD db1e4164. Owner: list/property-typing chunk
  (CQL-19 family). Suggested fix: gate the dynamic-list marking on FHIR
  max-cardinality > 1 (schema metadata already resolves Patient.active as
  Boolean) or look through stored-list aliases of Boolean-typed properties
  in `_validate_boolean_operand`.


<a id="CL124"></a>

## medterm4ds 0.0.2 integration remediation (MT-001..MT-007, 2026-08-24)

- Dependency bounded: `medterm4ds>=0.0.2,<0.0.3` in `pyproject.toml`
  (unbounded minors ship silent behavior changes; re-verify before bumps).
- HTTP `$search` now sends `system` (canonical URL via
  `system_mappings.category_to_system_param`; unknown/empty category →
  param omitted = all-systems), `searchMode`, `count=25`. The legacy
  `category`/`mode` params were never read by medterm4ds — every HTTP
  search was all-systems lexical. Do not reintroduce them.
- HTTP `$expand`/`$expand_intensional` now send `count=1000` +
  `activeOnly=false` (medterm defaults are count=20 / activeOnly=true —
  deliberate divergence from R4; expansion feeds membership so retired
  codes are IN, per the settled retired-code policy: include-retired on
  expansion/membership, active-only on search/autocoding).
- In-process `expand()` primary path is
  `apps.fhir_api.expand_url_pattern(engine, url, count=1000,
  include_retired=True)`; facade `Terminology.expand_url` is fallback
  only (no include_retired). In-process `expand_intensional` is wired:
  `expand_intensional_value_set(engine, vs, 1000, include_retired=True)`
  — count is POSITIONAL — with facade fallback.
- `connect()` RuntimeError (db set but missing) is re-raised with a
  FHIR4DS_TERMINOLOGY_DB hint naming build-duckdb / auto-provision /
  prepare-derived (schema 0.9) remediations. `cache_indexes=True` is
  passed (long-lived engine). `search_index_dir` exists only on the
  TypeError legacy fallback path.
- Category→source mapping moved to
  `terminology/system_mappings.py` (shared with HTTP adapter);
  `_category_to_sources`/`_CATEGORY_TO_SOURCES` in in_process_adapter
  are backward-compat aliases.
- Known Fragile Area (pre-existing, OUT OF SCOPE for MT): unit tests
  `test_audit_mode.py::TestMinMaxAttribution::test_min/max_on_query_uses_arg_*`
  fail on the uncommitted campaign tree (arg_min/arg_max not emitted for
  query-level Min/Max attribution) — reproduced in a terminology-free
  subprocess env; unrelated to medterm4ds. Logged as MT-008 NEW.
- Code-review audited (2026-08-24, CLEAN_WITH_NOTES): all MT-001..MT-007
  verified against the INSTALLED 0.0.2 wheel (note: the /mnt/d/medterm4ds
  working tree can diverge from the wheel — trust site-packages). Latent
  REV-001 (LOW, open): `category_to_system_param` comma-joins multi-system
  values, but `$search`'s `system` is a single URI — dead path today (every
  category maps to one mnemonic); if a multi-mnemonic category is ever added,
  send `system` per-request instead of comma-joining.


<a id="CL136"></a>

## cql-tests-runner gate + dual-engine facade doctrine (2026-09-21)

- **Runner gate is GREEN on BOTH engines**: 1691/0/40 (Python UDFs and native
  C++ via `run_cql_tests_runner.py --cpp --runner-path
  /mnt/d/claude/cql-tests-runner`). Reports:
  `conformance/reports/cql_tests_runner_report{,_cpp}.json`. The 40 skips are
  all "No output specified" fixtures (invalid="true" / EXPECT comments) —
  identical set to the June clean baseline; not a coverage gap.
- **Facade native mode**: `evaluate_cql_request` opens
  `duckdb.connect(config={'allow_unsigned_extensions': True})` when
  `use_cpp_extensions=True`. Without it the bundled unsigned dev extensions
  NEVER loaded and the facade silently ran Python UDFs even in "cpp" mode.
- **includes/included-in null-element uncertainty**: the element overload of
  `includes`/`included in` returns NULL for a definitely-null element unless
  the list itself contains a null element (emitted as a CASE over
  `array_length(COALESCE(lst,[])) != list_count(...)`). Official fixtures
  IncludesNullRight/IncludedInNullLeft outrank the §10.10/§10.11 "synonym of
  contains/in" prose. `contains`/`in` KEEP the true/false semantics
  (ContainsNullIn1Null/InNullAnd1Null).
- **List-element temporal equality is precision-strict**: the macro
  `CQLListTemporalElementEqual` routes to the new
  `cqlDateTimeEqualListElement` UDF (Python `udf/datetime.py` + native
  `CqlDateTimeEqualListElementFunc` in cql_extension.cpp — keep both in
  lockstep; extension rebuild+deploy required after native edits). Unlike
  direct `=` (§12.1 combined seconds/milliseconds decimal precision),
  second-vs-millisecond precision mismatch on LIST ELEMENTS is uncertain
  (null) per ProperContainsTimeNull/ProperInTimeNull; the null propagates
  through contains/in/list =/!= per 3VL.
- **Serializer rescue scope**: runtime String inference MAY rescue failed
  `List<T>` metadata (translator produced a scalar — Coalesce over a list
  literal, non-list query sources). String never rescues scalar metadata
  (VARCHAR transport doctrine).
- **Internal-runner caveat**: `run_cql.py compare_results` treats
  False ≡ None as equal (line ~236 leniency hack). The external
  cql-tests-runner is the strict authority for null-vs-false semantics;
  when fixing nullological bugs, verify against the external runner, not
  only the internal suite.


<a id="CL137"></a>

## Notes Pipeline Remote Extraction (v0.0.22 code review, REV-001/002)

`NotesPipeline._remote_extract` must FORWARD the include_* config flags
and min_grade/mode as the sidecar `$extract` query params
(`includeNegated`/`includeUncertain`/`includeHistorical`/`minGrade`/
`mode`) — the sidecar EXCLUDES non-affirmed statuses by default, so
client-side filtering alone silently drops concepts the config opted
into. httpx failures surface as typed RuntimeError naming the endpoint
(never raw httpx errors / import-time ImportError). Regression:
test_notes_pipeline_remote_extraction_amux60_gap2.


<a id="CL138"></a>

## Static Scalar-Literal Define Inlining (V22-QA-001, v0.0.22 Domain 3)

- `translate_library_to_sql` Binder-failed end-to-end for valid CQL where a
  static scalar-literal define was referenced by alias (`define S: 'hello';
  define T: S`): references emit patient-correlated lookups
  (`SELECT sub.value FROM "S" ... WHERE sub.patient_id = _pt.patient_id`)
  against literal CTEs (`SELECT 'hello'`) that have NO patient_id column.
- Fix (same pattern as CQL-02 clinical / CQL-03 temporal inlining):
  `_is_static_scalar_literal_definition` +
  `_is_pure_static_scalar_expression` in `_query.py` with a choke point in
  `_core.py::_translate_identifier`. INLINED: String/Boolean/null Literals,
  Quantity literals, ListExpressions of Literals (numeric literals allowed
  INSIDE lists), and alias chains to those. NOT inlined: bare
  Integer/Decimal/Long Literals — CQL-01 pins alias-chain arithmetic
  semantics (DECIMAL(28,8)/DECIMAL(38,0)-narrow cast path in
  `_operators.py`) that ride the definition-alias SUBQUERY shape; inlining
  a numeric alias silently reroutes it onto the literal exact-fold path.
  Binary/Unary expression defines are likewise kept on the CTE path.
- Message severity (CQL-22 doctrine preserved): `_translate_function_ref`
  intercepts 5-arg Message before generic dispatch;
  `severity_was_identifier=True` only for DEFINITION references (parameter
  refs keep folding per the pinned ParameterSeverity expectation). The
  inlined severity literal now flows INTO CQLMessage (better runtime SQL
  than the old SQLParameterRef/getvariable shape for resolved defines).
- Known residual (convenience surface only): numeric-literal and
  arithmetic-expression defines referenced by alias still Binder-fail on
  `translate_library_to_sql` (population SQL — the real evaluator surface —
  handles them correctly and is pinned by TestDefineAliasArithmeticExactness).
  Regression tests: `TestStaticLiteralDefineInlining` in
  `fhir4ds/cql/tests/unit/test_cql01_primitive_types.py`.
- Pre-existing flake (NOT this fix): 3 test_in_process_adapter search tests
  fail order-dependently in the full-suite run (mock pollution), pass in
  isolation, fail identically on the pre-change tree.


<a id="CL139"></a>

## Notes pipeline family-status knob (V22-QA-003, v0.0.22 loop)

`NotesPipelineConfig.include_family` (default False) is forwarded to BOTH
extraction paths: local `medterm4ds.extract(include_family=...)` and the
sidecar `$extract?includeFamily=` query param. medterm4ds 0.0.10 defaults
family-history concepts OFF at the extraction layer, so client-side gating
alone can never surface them — the flag must reach extraction. The
`_build_condition` family-status guard mirrors the flag for defense in
depth. Same doctrine as REV-001: every extraction-side status flag needs a
config knob that reaches BOTH paths; keep
`test_notes_pipeline_forwards_include_family_v22_qa003` green when adding
new status flags.


<a id="CL140"></a>

## Iteration 5 / Domain 6 HISTORIAN — FHIR R4 ValueSet membership extraction

**Single source of truth:** `fhir4ds/cql/valueset_codes.py::
extract_codes_from_valueset_resource` (pure stdlib; no duckdb/medterm4ds
import). Both `fhir4ds/cql/loader/fhir_loader.py` (bound under the historical
private name `_extract_codes_from_valueset_resource`, which
`fhir4ds/devserver/api.py` imports directly) and
`fhir4ds/cql/dependency/resolver.py::_index_valueset` now delegate to it. The
resolver previously carried an independent copy; the two had already drifted
identically, which is why the fix is centralized rather than patched twice.

FHIR R4 semantics implemented (verified against
`https://hl7.org/fhir/R4/valueset.profile.json`, snapshot elements):

- **`ValueSet.expansion.contains` is authoritative.** When an expansion is
  present it IS the membership (what a terminology server computed from
  filters/excludes/activity). `compose` must NOT be re-read on top of it —
  doing so re-adds codes the expansion deliberately omitted, and duplicates
  rows. Previously both call sites read expansion AND compose.
- **`expansion.contains.contains` (0..*) is recursive** ("Codes contained
  under this entry"). Hierarchical expansions (SNOMED/ICD ancestor trees —
  what a terminology server returns for is-a expansions) were silently
  truncated to top-level ancestors, under-reporting membership. The tree is
  now flattened depth-first.
- **`expansion.contains.code` is 0..1** ("Code - if blank, this is not a
  selectable code"). Grouping/header nodes carry no code and are NOT members;
  they used to produce `code=None` rows that made `load_valuesets` raise
  `ValueError`. Blank codes are skipped.
- **`compose.exclude` (0..*) removes codes** ("Explicitly exclude codes from
  a code system or other value sets"). Was ignored entirely, so excluded codes
  stayed members (false-positive clinical evidence). Supported forms: explicit
  `concept` list; `filter` with `property=concept`/`op='='` (VSAC's
  exclude-one-code spelling); no `concept`/`filter` at all = the whole system
  is excluded.
- **Unenumerable excludes fail loud, unless moot.** `is-a`/`descendent-of`/
  regex filters and nested `valueSet` references cannot be enumerated locally
  → `ValueSetExpansionError` (a `ValueError` subclass). BUT only when there
  are included codes to remove: a system-only include (VSAC's
  fully-intensional shape, e.g. the SOPT race ValueSet) yields zero codes, so
  its filter excludes are moot and the existing zero-code WARNING is the
  honest signal. Raising there would fail every measure loading that
  ValueSet — this is why the guard is `has_included_codes`.
- Members are de-duplicated by `(system, code)` preserving authored order: a
  code reachable through two parents in a hierarchical expansion is one
  member.

NOT A BUG registry additions (verified this launch):

- `compose.include` with `filter`/`valueSet` and no `concept` list still
  yields zero codes with only a WARNING (unchanged, pre-existing). Enumerating
  it needs a terminology server; `vsac_adapter.expand_intensional` raises in
  the same situation, but the loader's warning-then-empty behaviour is pinned
  by existing tests and is not a membership *mis*statement.
- `resolve()` bare-id cross-type ambiguity (a bare `p1` matching Patient and
  Practitioner with `LIMIT 1`) remains documented convenience, not a bug.
- `load_valuesets` is ADDITIVE on reload (no delete-before-insert), unlike
  `load_resources`; membership is a set so duplicate rows are inert.

### Same contract on the terminology-endpoint adapters (found by the same walk)

The identical FHIR R4 rule was violated in three more places, all fixed by
sharing the new module:

- `terminology/http_adapter.py::_contains_to_coderefs` walked only the
  TOP-LEVEL `expansion.contains` list, so an HTTP `$expand` response with a
  hierarchical expansion (what a server returns for an is-a expansion) lost
  every descendant. Now uses `iter_expansion_codes` (recursive, blank-code
  skip preserved).
- `terminology/vsac_adapter.py::_expand_versioned` had the same flat walk over
  paged `expansion.contains`. Now uses `iter_expansion_codes`.
- `terminology/vsac_adapter.py::expand_intensional` read
  `compose.include[].concept[]` and IGNORED `compose.exclude`, so excluded
  codes came back as members. It now subtracts `excluded_members(...)` after
  normalizing both sides through `SystemResolver` (a SNOMED module-URL exclude
  still matches the base-system member).

`in_process_adapter.expand_intensional` is NOT affected: it delegates to
medterm4ds, which owns ValueSet expansion. Nothing else in `fhir4ds/` reads
`expansion`/`compose` for membership (`grep -rn 'get("expansion")'` is the
audit query; keep it that way — new membership readers must call
`fhir4ds/cql/valueset_codes.py`, not re-walk the FHIR shape).


<a id="CL141"></a>

## Iteration 6 / Domain 6 EXPLORER — membership UDF must read the cache LIVE

`fhir4ds/cql/duckdb/udf/valueset.py::createValuesetMembershipUdf` must NOT
snapshot its `valueset_codes_cache` argument. `FHIRDataLoader` registers the
UDF exactly once per connection
(`_VALUESET_UDF_REGISTERED_CONNECTIONS`) and every subsequent
`load_valuesets` call only clears/repopulates the shared dict in place
(`_refresh_in_valueset_udf`). A factory-time snapshot makes every ValueSet
loaded after the first `load_valuesets` call invisible: `in_valueset` answers
SQL NULL (CQL unknown) instead of true/false — silent under-membership on the
Python-fallback engine (browser/WASM and any unsigned dev connection). The
native C++ cache rebuilds from the table on every load, so N/N parity hides
the bug on native connections.

Current implementation: `_normalized(url)` memoizes the tuple normalization on
the IDENTITY of that URL's entry set (`cached[0] is entries`), because the
loader replaces sets (`clear()` + `setdefault(url, set())`) rather than
mutating them. Keep both documented cache shapes working (bare strings →
`("", code)`, `(system, code)` tuples pass through) and keep the "no valueset
data loaded" warning keyed off the live dict.

`load_valuesets` also validates `display` as a string (FHIR R4
`expansion.contains.display` is `string 0..1`). Without it the pyarrow bulk
insert leaks a raw `ArrowTypeError` (INV-8). Validation runs before any insert,
so a rejected batch commits nothing. Corpus check when touching this: 0
non-string displays across the 712 corpus ValueSets.


<a id="CL142"></a>

## Iteration 7 / Domain 7 SKEPTIC — ingestion costs must be scope-bounded

Two measured cliffs in the ValueSet ingestion path, both fixed:

- **Hierarchy depth**: `_collect_expansion_codes` (valueset_codes.py) is
  ITERATIVE by requirement, not style. A recursive walk raised a raw
  `RecursionError` from the public loader at ~1000 nesting levels (CPython's
  frame limit); the explicit stack has no ceiling and is ~40% faster on deep
  trees. Keep it iterative and keep the depth-first DOCUMENT order (push
  children reversed).
- **Cache refresh scope**: `_refresh_in_valueset_udf` / 
  `_refresh_cpp_in_valueset_cache` must be scoped to the URLs just written.
  Re-reading and rebuilding the whole `valueset_codes` table per call cost
  O(rows in table) per incremental load — measured 273 ms/call at a 200k-row
  table vs 8 ms scoped (33x), i.e. quadratic aggregate cost when loading a
  corpus one ValueSet at a time. `load_valuesets` passes
  `urls=sorted(set(valueset_urls))`; `clear_valuesets` passes `urls=None` for a
  full reset. The native add-only path is correct ONLY because
  `valueset_codes` is additive — if a delete/replace path is ever added to
  `load_valuesets`, the native branch must clear again.
  CONSEQUENCE TO DOCUMENT FOR USERS: rows written to `valueset_codes` by
  direct SQL (outside `load_valuesets`) are not observed by later incremental
  loads; use `clear_valuesets()` + reload, or a full refresh, after external
  mutation.
- **Capability probing**: `_cpp_valueset_cache_available()` probes
  `duckdb_functions()` once per loader. Do not "detect" native cache support by
  attempting a mutating call: the previous code only discovered it on
  `cql_valueset_cache_clear()` (silently swallowed) and then logged a WARNING
  per load from `cql_valueset_cache_add()`, spamming any build without the
  cache API.


<a id="CL143"></a>

## Iteration 8 / Domain 7 HISTORIAN — measured throughput baselines and the

<a id="CL144"></a>

## engine-declaration rule for perf probes

Baselines (idle machine, duckdb 1.5.6, Python 3.10.12, WSL2; use these to spot
a regression, not as SLAs):

| stage | per-unit cost |
|---|---|
| ValueSet extraction | 0.5-0.7 µs per code (flat 100k = 66 ms) |
| `load_resources` | 7.7-14.8 µs per row (falls with batch size) |
| `translate_cql` | ~197-234 µs per define after warm-up (5-define cold call ~120 ms) |
| ViewDefinition gen+exec (NATIVE) | 0.3-1.1 µs per column-cell |
| `fhirpath` navigation | ~0.9 µs per navigated node |
| repeated translation memory | plateaus ~0.18 MB after ~500 runs (bounded caches) |
| independent connections in threads | 4 connections = 2.4x throughput (GIL-bound, graceful) |

**PERF-PROBE RULE (gotcha that produced a false 61-second "cliff"):** a
connection built with plain `duckdb.connect()` cannot load the bundled unsigned
extension, so `fhir4ds.register()` silently falls back to the Python FHIRPath
UDFs — roughly 1000x slower per call. Measure FHIRPath-bearing paths
(ViewDefinition execution, CQL translation+execution, DQM runs) on
`duckdb.connect(config={"allow_unsigned_extensions": True})` and state the
engine in the probe output. A "cliff" measured on a default connection is an
engine artefact until re-measured natively.


<a id="CL146"></a>

## Iteration 10 / Domain 8 SKEPTIC — attribution on the ValueSet boundaries

Two INV-8 (typed, actionable errors) gaps in the paths iterations 5-7 created:

- **`load_valuesets` must name the offending ValueSet.** Extraction errors are
  re-raised with `valuesets[i] (url=...)` context while PRESERVING the
  exception type (`ValueSetExpansionError` stays a `ValueError`) and chaining
  the cause. Every sibling validation in that method already names the index;
  a corpus of hundreds of ValueSets with an unattributed error is unactionable.
  Regression: `TestValuesetExtractionErrorsAreAttributed`.
- **`DependencyResolver._index_valueset` must not abort the corpus.** It now
  follows the class convention (`_index_json_file`, `_index_cql_file`:
  warn + skip) but RECORDS the failure: `resolver.valueset_index_errors[url] =
  "<path>: <cause>"` plus a WARNING that states membership against that
  ValueSet will be false until fixed. Before this, one malformed file raised an
  unattributed `TypeError` out of `DependencyResolver(paths=[corpus])` and
  blocked every measure loaded from that tree. A silent skip is not acceptable
  either — it under-reports membership, so the record is mandatory; surface
  `valueset_index_errors` in any diagnostics output you add.
  Regression: `test_resolver_records_bad_valueset_file_without_aborting`.


<a id="CL147"></a>

## Iteration 11 / Domain 8 HISTORIAN — closed-connection symmetry (INV-8)

Every connection-touching public method of `FHIRDataLoader` must report a
closed connection as `Cannot <operation>: DuckDB connection is closed`. Before
this pass only `__init__`/`load_resource`/`load_file`/`load_directory` did; the
rest leaked the raw `Connection Error: Connection already closed!`, which names
no FHIR4DS operation.

Implementation: `_translate_closed_connection(operation)` decorator (module
level, applied to `load_resources`, `load_bundle`, `load_ndjson`,
`load_from_url`, `load_valuesets`, `count`, `clear`, `count_valueset_codes`,
`clear_valuesets`, `valueset_table_exists`; `load_resource` keeps its inline
guard). Two properties are load-bearing:
- it is a MESSAGE TRANSLATION, not a pre-flight `SELECT 1` — no extra round
  trip on the happy path (`count()` runs in loops);
- it is IDEMPOTENT (an already-`Cannot …` message passes through), so a call
  chain reports the innermost precise operation instead of stacking prefixes.

PINNED, do not "fix": `load_bundle({"resourceType": "Bundle"})` with no entries
returns 0 without touching the connection (no work to do, and it does not claim
work it did not do). `DependencyResolver(paths=[missing])` tolerates missing
search paths and `resolve_valueset`/`resolve_library` return `None` for unknown
names (documented `Optional[...]`), unlike the raising `build_context` path.
`create_connection(**kwargs)` forwards to `duckdb.connect`, so a bad `config=`
surfaces the ENGINE's error (documented passthrough; do not swallow it).


<a id="CL148"></a>

## Iteration 12 / Domain 8 EXPLORER — the error path is a contract too

Adversarial verification of the iteration-10/11 error surfaces (24/24 PASS):

- 5,000 consecutive failures → one stable typed message, 0 rows committed, and
  traced memory returns to 0.00 MB after 2,000 more: the error path does not
  accumulate state.
- The attribution wrap is EXACTLY ONE layer: `exc.__cause__` holds the original
  extraction error with un-attributed text and no further cause. Do not nest
  re-wraps (retry loops would produce `valuesets[0]: valuesets[0]: …`).
- `table_name` injection attempts (`resources; DROP TABLE …`, quotes, spaces,
  digit-leading names) all raise `ValueError` and leave `valueset_codes`
  intact.
- Resolver over 150 files with 100 malformed ValueSets: all 100 recorded with
  their paths, all 50 good ones indexed, no abort.
- Closed-connection messages are stable across 1,000 calls; exceptions pickle
  (multiprocessing-safe).
- **DESIGN PIN — url echo uses `repr()`** (`valuesets[1] (url='…')`), so `\n`/
  `\t` in a hostile URL are escaped and cannot forge log lines or terminal
  control sequences. Assertions must check the repr form and the ABSENCE of a
  raw newline; do not "simplify" this to an f-string with `{vs_url}`.


<a id="CL150"></a>

## Iteration 23 / Domain 12 HISTORIAN — intensional expansion return shape

`InProcessTerminologyEndpoint.expand_intensional()` accepts BOTH shapes because
medterm4ds's own contract is ambiguous: `expand_intensional_value_set` is
annotated `-> list[dict]` but returns `(codes, depth_cap_hit)` at runtime in
0.0.10 (verified by calling it directly). Keep the
`isinstance(result, tuple) and len(result) == 2` check — do not "simplify" it to
a strict unpack (breaks if a build honours the annotation) or to plain iteration
(breaks today). Guards:
`test_expand_intensional_accepts_both_medterm4ds_return_shapes`,
`test_expand_intensional_positional_count_and_include_retired`.

RETRACTION worth remembering: an earlier version of this note claimed the
strict unpack silently disabled intensional expansion (HIGH). That was a PROBE
ARTEFACT — a 1-key mock dict produced "not enough values to unpack". The live
call returns 748 codes on the ORIGINAL code path. A mock is an assumption: call
the real partner function and print its runtime type before filing a
cross-package defect.


<a id="CL151"></a>

## AutoCoding provenance must name the medterm4ds release actually running (2026-11-12, medterm4ds 0.0.12)

`AutoCoderConfig.engine_version` defaulted to the literal `"0.0.1"` under a
"bump per release" instruction that was never carried out, so every autocoded
Coding claimed provenance from medterm4ds 0.0.1 regardless of which release was
installed — which defeats the Phase 5 staleness sweep the field exists for
(you cannot tell a 0.0.1 Coding from a 0.0.12 one). It now defaults to `None`
and resolves from `medterm4ds.__version__` at `AutoCoder` construction, falling
back to `"unknown"`; an explicit string still pins it, and an empty string is
rejected at construction. `notes_pipeline.py` already detected the version —
`AutoCoder` was the outlier.

Docs had drifted from the emitted extension shape and were corrected in the same
pass: the field is `score` (not `search-score`),
`search-mode`/`match-grade` are `valueCode` (not `valueString`), and there is no
`result-text-hash` field. `AUTOCODING_EXTENSION_URL` plus the six sub-url
constants in `loader/autocoding_extension.py` are the single source of truth
when documenting this extension.

medterm4ds 0.0.12 verification (adapter contract + behavior): all five symbols
the adapter binds to still exist with compatible signatures
(`LocalDuckDBEngine`, both import paths, `apps.fhir_api.expand_url_pattern`,
`expand_intensional_value_set`, `services.discovery.search_names`); the
`extraction` extra still exists (so the `ner` pin resolves); in-process
`connect()` + intensional expansion + `search_text` + `search_batch` + AutoCoder
all work. The documented runtime-shape quirk persists: `expand_intensional_value_set`
annotates `-> list[dict]` but returns a 2-tuple `(codes, depth_cap_hit)`, so the
adapter's tolerant both-shape handling must stay. Terminology suite: 379 passed
/ 3 failed, the 3 being the pre-existing order-dependent
`test_in_process_adapter` mock-pollution flake (they pass in isolation, and fail
identically on 0.0.10) — not a 0.0.12 regression.


<a id="CL153"></a>

## Interval-point `properly includes` (AMUX-168, 2026-11-24; SUPERSEDED by FHIR4-135, 2026-12-10)

`fhir4ds/cql/duckdb/udf/interval.py::intervalProperlyContains` now DELEGATES to
`intervalContains` and then rejects the unit interval `[point, point]`, which is
Appendix B §Properly Includes read literally: "returns true if the interval
contains (i.e. includes) the point, and the interval is not a unit interval
containing only the point." Containment owns the bracket rules, so a CLOSED
boundary point IS properly included.

AMUX-168 had derived a finer rule — compare the point strictly against the
AUTHORED bound (`cmp <= 0` when the bound came from an open bound, `cmp < 0`
when authored closed) — because the bundled fixtures `TimeProperContainsFalse` /
`TimeProperInFalse` required FALSE at a closed start. Upstream MERGED cql-tests
PR #159 (2026-12-08), renaming them `...Start` and pinning TRUE, so that
adjudication lost its premise. Two pieces of AMUX-168 SURVIVE and are still
asserted: an authored-OPEN bound's effective successor is INSIDE the interval
(`Interval(1, 5] properly includes 2` is TRUE while the authored boundary point
`1` is not), and an OPEN null bound stays UNCERTAIN. Do NOT re-derive the
bracket rules in this function again — the earlier duplication is what let the
two halves disagree.

The same AMUX-168 normalizer bug is unchanged and still load-bearing: Time
bounds are integers, so the Time case in `_parse_interval` must precede the
plain-integer case and re-render via `_format_time_bound_for_raw` at the
authored precision (otherwise `start of Interval(@T12:00:00.000, ...)` leaks
`'43200001'`). Pinned by
`duckdb/tests/integration/test_interval_part3_parity.py::
test_cql_interval_point_properly_includes_authored_bound_amux168` (dual-engine
+ no-Python parity).

NOTE — the cqframework REFERENCE ENGINE still answers `false`
(`cqframework/clinical_quality_language#1854`, opened with PR #159). Being
different from it here is expected: the spec prose and the merged corpus are the
authority, and the tracked issue is that engine catching up.


<a id="CL154"></a>

## AMUX-171 — Time ms-null combined precision at interval boundaries (2026-11-24)

CQL §Time (cql.hl7.org/09-b-cqlreference.html#time, text present from 1.5.3):
"Although the milliseconds are specified with a separate component, seconds and
milliseconds are combined and represented as a Decimal for the purposes of
comparison ... When milliseconds are null, they are combined as .0 ... This is
true of all comparison operations for time values, whether explicit ... or
implicit ... or when comparison is performed as part of other operations such
as interval meets and overlaps."

`fhir4ds/cql/duckdb/udf/interval.py::_precision_aware_compare` passed
`combined_seconds_ms=False` for EVERY temporal precision mismatch (the
DateTimeIncludedInNull doctrine, since superseded), so every TIME interval
operator returned NULL whenever one operand's milliseconds were null. It then
passed `combined_seconds_ms=` TRUE only when BOTH operands are TIME-only
(`datetime._is_time_only_text`), leaving DateTime/Date bounds untouched under
the then-current referee `CqlIntervalOperatorsTest.xml::DateTimeIncludedInNull`
(`versionTo` 1.3). Since the cql-tests 915af70 pin the same rule applies to
DateTime: the v1.4 cell `CqlIntervalOperatorsTest.xml::DateTimeIncludedInNoMillisecondsTrue`
supersedes the null cell, and every interval operator carries the sentence
"seconds and milliseconds are combined as a single precision using a decimal ...
performed before any comparisons used in the operation".

Visible behaviour changes (all on the Python authority, which serves every
desktop connection because the interval UDFs are in
`_PYTHON_PREFERRED_CPP_CONFLICTS`):

| expression | before | after |
|---|---|---|
| `Interval[@T12:00:00.001, @T21:59:59.999] properly includes @T12:00:00` | null | false |
| `@T12:00:00 properly included in Interval[@T12:00:00.001, @T21:59:59.999]` | null | false |
| `Interval[@T12:00:00.000, …] properly includes @T12:00:00` | null | false |
| `Interval[@T10:00:00, @T11:00:00] = Interval[@T10:00:00.000, @T11:00:00.000]` | null | true |
| same with `~` | false | true |

cql-tests PR #184 pins rows 1-2 at `version="1.5.3"` and caps the previous
`null` pins at `versionTo="1.5.2"`; harness run (corpus `d95d6c6`, conf
`Build.CqlVersion = "2.0"`) went 4 pass / 4 fail → 6 pass / 2 fail, with both
`*NoMillisecondsFalse` cases flipping null→false and the precision-pin referees
still null.

TWO ADJACENT GAPS LEFT OPEN (each deserves its own card — do not fold them
into an interval-boundary change):

1. **List-element temporal equality.** `cqlDateTimeEqualListElement` /
   `cqlDateTimeEquivalentListElement` (`udf/datetime.py`) also pass
   `combined_seconds_ms=False`, so `{ @T15:59:59.999, … } properly includes
   @T15:59:59` returns null where the official (version 1.0, still on main)
   fixtures `CqlListOperatorsTest.xml::ProperContainsTimeNull` /
   `ProperInTimeNull` expect FALSE. Their docstring claims the fixtures pin
   null — that is stale. Fixing it requires the C++ mirror
   (`CqlDateTimeEqualListElementFunc`) in lockstep plus an extension rebuild.
   FHIR4-33 (2026-11-24) made the INTERNAL gate see this class: `run_cql.py`
   now compares Boolean results strictly (null != false in both directions,
   with the single allowance that a fixture carrying no `<output>` element at
   all can only assert "empty"), so both fixtures are visible failures in the
   new 2022/2037 baseline and the external cql-tests-runner is no longer the
   only referee for null-vs-false.
2. ~~**`<point> in <Interval>` with literal Time bounds** lowers to raw SQL
   `BETWEEN` in `_translate_in_op` (lexicographic string compare), so
   `@T12:00:00 in Interval[@T12:00:00.000, @T21:59:59.999]` is FALSE where
   the combined-precision rule requires TRUE.~~ **RESOLVED by FHIR4-35
   (2026-11-24)** — see "FHIR4-35 — Time point-in-literal-Interval" below.
   The reroute is gated on a provably-certain operand set, so the DQM blast
   radius the note warned about is empty (79 `in Interval[` sites across the
   qi-core + us-core corpora contain ZERO `@T` Time literals).

REBUILD REQUIRED for the no-Python/WASM surface:
`extensions/cql/src/cql/interval.cpp`
(`Interval::properly_contains_point_nullable` and the sibling bound
comparison) has not been rebuilt with the Time rule, so a `no_python_connection`
still returns NULL for rows 1-3 above. `test_interval_part2_parity.py` pins
that gap in `_NO_PYTHON_TIME_MS_STALE` / the per-engine expectation in
`test_cql_interval_part2_boundary_regressions_match_no_python_cpp`; delete both
when the bundled extensions are rebuilt and the assertions become plain
cross-engine equality again.

### FHIR4-33 strict-gate ledger (2026-11-24)

`run_cql.py::compare_results` no longer treats `False ≡ None`; the internal CQL
baseline moved **2031/2037 -> 2022/2037** and the 9 newly-visible cells are the
honest inventory, not regressions: **7 real engine gaps** -
`TestMaxIntervalStartsFalse`/`TestMaxIntervalEndsFalse` (a CLOSED-null bound
needs the peer interval's point type inside `starts`/`ends`, the CQL-16
`_cql_maximum_for_peer_bound` doctrine applied to those two operators),
`ProperContains1`/`ProperIn1` (a null LIST operand with a SCALAR peer must be
false; the engine already answers false for a null SCALAR peer, so it is an
internal inconsistency — **CLOSED by FHIR4-39, see below; baseline is now
2024/2037**), `TestIntegerInUnknownIntervalNull` (`in`/`contains`
over an OPEN-null interval must be null, not false) and the two Time-list cells
of gap 1 above - plus **2 STALE fixtures** (`TimeProperContainsNull` /
`TimeProperInNull`, capped at `versionTo="1.5.2"` by cql-tests PR #184 commit
`d95d6c6`; our corpus pin predates it and the engine already answers the 1.5.3
`false`). Never re-add a blanket falsy rule to silence these.

### FHIR4-39 — list `properly includes`/`included in` null propagation is LIST-LIST only (2026-11-24)

CQL 2.0 §10.19 Properly Includes / §10.20 Properly Included In scope the null
rule explicitly: *"**For the list-list overload**, if either argument is null,
the result is null."* The list-singleton overload gets no null-propagation
clause — its rule is "returns true if the list contains (i.e. includes) the
element, and it is not the only element in the list" — and §10.1 Contains pins
the consequence for a null list: *"If the first argument is null, the result is
false."* Hence a NULL LIST against a SCALAR peer is **FALSE**: it contains
nothing (so it properly contains nothing), and `'a'` cannot be properly
included in it either. Only a null LIST-LIST pair is NULL.

`_operators.py` had the guard right for one side and wrong for the other: the
null LIST guards fired on `left_is_list and left_is_null` /
`right_is_list and right_is_null` WITHOUT checking that the peer was also a
list, so they hijacked the element overload before the
`left_is_list and not right_is_list` branch (the branch that already answers
the null-SCALAR-peer case, fixture `ProperInNullRightFalse`) could run. The
guards are now `left_is_list and right_is_list and (left_is_null or
right_is_null)`, with a residual `null in the LIST position that is not
list-typed` guard for the unsatisfiable-signature case (`null as Integer
properly includes { 1 }`).

Pinned by `test_list_part2_parity.py::
test_cql_list_part2_null_list_with_scalar_peer_is_false_per_spec` (4 fixed
cells + 2 non-null controls + 4 list-list null cells + 4 null-scalar-peer
cells, py == native == no-Python). Official gate 2022/2037 -> **2024/2037**
with exactly `ProperContains1` and `ProperIn1` flipping; DQM qi-core 47/47 and
us-core 73/73 unchanged. Translator-only — no extension rebuild.

### FHIR4-38 — `starts`/`ends` resolve a CLOSED null bound to the point-type extreme (2026-11-24)

CQL 1.5 §9.14 Start / §9.15 End: *"If the low [high] boundary is null and the
boundary is closed, the result is the minimum [maximum] value of the point
type."* `Starts` (§19.30) and `Ends` (§19.13) are defined through Start/End, so

    Interval[null, null] starts Interval[1, 10]   // false  (min Integer < 1)
    Interval[1, 10] ends Interval[null, null]     // false  (max Integer > 10)

are DEFINITE, while the OPEN form `Interval(null, null)` stays UNKNOWN (null)
because an open null bound is an unknown boundary. `intervalStartsSame` /
`intervalEndsSame` used to bail out whenever any low/high bound was null, so
both closed-null cells returned null (official fixtures
`TestMaxIntervalStartsFalse` / `TestMaxIntervalEndsFalse` expect false;
`TestUnknownIntervalStartsNull` / `TestUnknownIntervalEndsNull` keep null).

The point type is `Interval<T>` — SHARED by both operands — so when the
operand's own opposite bound is also null the extremum is inferred from the
PEER interval. `_sentinel_effective_start` / `_sentinel_effective_end`
(fhir4ds/cql/duckdb/udf/interval.py) now take an optional `peer_iv`; the
CQL-16 HISTORIAN `_cql_minimum_for_peer_bound` / `_cql_maximum_for_peer_bound`
tables are unchanged, and an unresolvable point type (`Interval<Any>`, e.g.
`Interval[null, null] starts Interval[null, null]`) still returns null. The
same rule is mirrored in `extensions/cql/src/cql/interval.cpp`
(`minimum_sentinel_text` / `maximum_sentinel_text`, peer-aware
`sentinel_start_bound` / `sentinel_end_bound`, `starts_same_nullable` /
`ends_same_nullable`); the UDF wrappers no longer reject any null-bound
interval up front.

Official gate 2024/2037 -> **2026/2037** with exactly those two fixtures
flipping (A/B: reverting only `udf/interval.py` restores 2024/2037); DQM
qi-core 47/47 and us-core 73/73 unchanged. Pinned by
`test_interval_part3_parity.py::test_cql_interval_part3_closed_null_bound_starts_ends_fhir4_38`
plus the direct-UDF sibling.

**REBUILD REQUIRED** for the no-Python/WASM surface: the bundled
`cql.duckdb_extension` predates the C++ change, so `intervalStartsSame` /
`intervalEndsSame` still return null there. The parity test carries a
`no_python_stale` map pinning that; delete it when the bundles are rebuilt.
Desktop is unaffected (both names are in `_PYTHON_PREFERRED_CPP_CONFLICTS`, so
py-fallback and native-loaded connections use the Python authority).

KNOWN SEPARATE GAP (not this fix): the PRECISION-qualified form
(`starts day of`) lowers to `cqlSameAsP(intervalStart(...), intervalStart(...),
precision)` per operand, and a single all-null interval cannot infer its point
type, so the closed-null cells stay null there. The same seam also returns null
for a NON-null Integer interval (`Interval[1, 10] starts day of Interval[1, 15]`)
because the precision qualifier is defined only for Date/DateTime/Time point
types. **CLOSED by FHIR4-41 — see below; the `*PrecisionGapNull` pins are now
determined booleans.**


### FHIR4-40 — point `in` an OPEN-null-bound interval is UNKNOWN (2026-11-24)

CQL 1.5.3 §In (Interval) is the whole rule:

> "For open interval boundaries, exclusive comparison operators are used. For
> closed interval boundaries, if the interval boundary is null, the result of
> the boundary comparison is considered true."

So a CLOSED null bound drops out of the conjunction (true — the point-type
extremum via §9.14/§9.15), while an OPEN null bound is an exclusive comparison
against an UNKNOWN value, i.e. the boundary comparison is NULL and three-valued
AND decides the rest. `_translate_in_op`'s literal-`Interval` branch
(`fhir4ds/cql/translator/expressions/_operators.py`) dropped open-null boundary
comparisons entirely and returned a literal FALSE when both bounds were open:

| expression | before | after |
|---|---|---|
| `5 in Interval(null, null)` (fixture `TestIntegerInUnknownIntervalNull`) | false | **null** |
| `5 in Interval[null, null]` (fixture `TestIntegerInMaxIntervalTrue`) | true | true |
| `5 in Interval(null, 10]` | true | **null** |
| `5 in Interval[0, null)` | true | **null** |
| `500 in Interval(null, 10]` | false | false (`NULL AND FALSE`) |
| `500 in Interval[0, null)` | true | **null** (`TRUE AND NULL`) |
| `5 in Interval[null, 10]` / `Interval[0, null]` | true | true (closed = true) |
| `null in Interval[null, null]` | null | null (§In: null point → null) |

Open null bounds contribute `CAST(NULL AS BOOLEAN)` operands, so the emitted SQL
is `CAST(NULL AS BOOLEAN) AND <other side>` — no new UDF, no C++ change, and the
both-closed-null maximum-interval `intervalContains` dispatch plus its §19.3
null-point handling are untouched.

Official gate 2028/2037 -> **2029/2037** with exactly that one fixture flipping
(A/B reverted only `_operators.py`); DQM qi-core 47/47 and us-core 73/73
unchanged. Pinned by
`test_interval_part2_parity.py::test_cql_point_in_interval_open_null_bound_is_unknown_fhir4_40`
(py-fallback == native-loaded == no-Python).

KNOWN SEPARATE GAP (not this fix): the PRECISION-qualified form
(`5 in day of Interval(null, null)`) delegates to the `intervalContainsPrecise`
UDF, and BOTH `intervalContains` and `intervalContainsPrecise`
(`fhir4ds/cql/duckdb/udf/interval.py`) still lack the
`_open_null_bound_uncertain` guard their sibling relationship predicates carry,
so an open null bound is treated as unbounded and the verdict is definite
(`5 in day of Interval(null, null)` -> false, `5 in day of Interval(null, 10]`
-> true). That is the same defect one layer down and it is NOT unpinned
boilerplate: real DQM data carries open-null bounds —
`collapse_intervals` turns a FHIR Period with only `end` (unknown start) into
`{"low": null, "high": "...", "lowClosed": false, "highClosed": true}` (the
CMS645/CMS133 one-sided-Period doctrine), and `intervalContains` answers true
for a point inside it. Adding the guard therefore changes measure SQL wherever a
point or interval is tested against such a period, and it needs a C++
`IntervalContains*Func` mirror plus an extension rebuild.
**CLOSED by FHIR4-42 — see below.**


### FHIR4-41 — the PRECISION-qualified `starts`/`ends` infer the point type from the PEER (2026-11-24)

FHIR4-38 fixed the unqualified form and pinned the precision-qualified one as a
gap: `starts day of` lowered to
`cqlSameAsP(intervalStart(X), intervalStart(Y), precision)` plus the end
conjunct, and `intervalStart` cannot infer a point type from a single all-null
interval. Two distinct shapes were both NULL:

1. **All-null closed operand, temporal point type** — `Interval[null, null]
   starts day of Interval[@2024-01-01, @2024-12-31]`. CQL 1.5 §19.30 Starts /
   §19.13 Ends: *"This operator uses the semantics described in the Start and
   End operators to determine interval boundaries, particularly when those
   boundaries are null."* §9.14/§9.15 make a CLOSED null bound the point-type
   extremum, and `Interval<T>` is satisfied by BOTH operands — so the type comes
   from the PEER, exactly as FHIR4-38's peer-aware sentinels do. New UDFs
   `intervalStartWithPeer(interval, peer)` / `intervalEndWithPeer(interval,
   peer)` (`fhir4ds/cql/duckdb/udf/interval.py`, thin wrappers over the shared
   `_interval_start`/`_interval_end` bodies, so 1-arg behaviour and bound
   formatting are byte-identical) supply it; the translator emits them in the
   precision branches of `_translate_starts_op` / `_translate_ends_op`.
   OPEN null bounds still return null (`Interval(null, null)`), and a pair where
   NEITHER side carries a bound (`Interval[null, null] ... Interval[null,
   null]`) stays null (`Interval<Any>`).

2. **Non-temporal point type with a precision qualifier** — ADJUDICATED, not a
   gap. §19.13/§19.30: *"If precision is specified **and the point type is a
   Date, DateTime, or Time type**, comparisons used in the operation are
   performed at the specified precision."* The qualifier is CONDITIONAL, and the
   reference implementation ignores it outside that branch:
   `StartsEvaluator`/`EndsEvaluator`
   (cqframework/clinical_quality_language,
   `engine/src/commonMain/kotlin/.../elm/executing/`) select the precision-aware
   comparison only under `leftStart is BaseTemporal && rightStart is
   BaseTemporal`; the else branch is `Equal + LessOrEqual` (starts) /
   `GreaterOrEqual + Equal` (ends). So `Interval[1, 10] starts day of
   Interval[1, 15]` is **TRUE**, not null, and
   `Interval[null, null] starts day of Interval[1, 10]` is **FALSE**.
   `_precision_qualifier_is_noop` (translator `_operators.py`) drops the
   qualifier and emits `intervalStartsSame`/`intervalEndsSame` when every
   STATICALLY KNOWN point type is non-temporal. Residual (documented, not
   pinned): a non-temporal interval whose point type is only known at runtime
   (static type `Any`) still takes the precision form and returns null — the
   static check is conservative on purpose, and CQL's own typing knows `T` here.

Lowering contract pinned in `test_interval_part3_parity.py`: temporal/unknown
point types emit `intervalStartWithPeer`, statically non-temporal ones emit
`intervalStartsSame` and no `cqlSameAsP`.

Official gate unchanged at 2036/2043 (A/B on a pristine `dev` worktree: the
same 7 pre-existing failures, no starts/ends fixture exercises an all-null
bound); DQM qi-core 47/47 and us-core 73/73 unchanged. Pinned by
`test_interval_part3_parity.py::
test_cql_interval_part3_precision_starts_ends_peer_point_type_fhir4_41`
(Date/DateTime/Time across `starts`/`ends`, plus the open-null and uninferrable
null controls, plus the Integer/Decimal/Quantity adjudication) and the
direct-UDF sibling.

**REBUILD REQUIRED** for the no-Python/WASM surface: the C++ mirrors
(`IntervalStartWithPeerFunc`/`IntervalEndWithPeerFunc` in
`extensions/cql/src/cql_extension.cpp`, sharing `SentinelForNullBound` with the
1-arg forms) are in the source but not in the shipped bundles. Until
`scripts/build_extension_bundles.py --build --abi <slot>` runs, translated SQL
that uses those two names raises a Catalog Error there.
`wasm_runtime_helpers.FHIR4_41_NO_PYTHON_STALE` pins the window (and
`test_wasm_cpp_surface.CQL_REQUIRED` subtracts the two pending names); set it to
False after the rebuild and the same tests assert real parity. Desktop is
unaffected — both names are in `_PYTHON_PREFERRED_CPP_CONFLICTS`, so the Python
UDFs are the conformance authority on py-fallback and native-loaded
connections alike.



<a id="CL155"></a>

## AMUX-169 — duration-uncertainty minimum uses the first comparand's LATEST possible value (2026-11-24)
CQL 1.5 Language Semantics "Determining Difference and Duration": *"The lower
bound of that range is found by determining the duration between the maximum
possible value of the first comparand and the minimum possible value of the
second comparand; and the upper bound is determined using the minimum possible
value of the first comparand and the maximum possible value of the second."*
Two consequences were missing from `cqlDurationBetween`
(`fhir4ds/cql/duckdb/udf/datetime.py::_duration_between_with_uncertainty` and
its C++ mirror in `extensions/cql/src/cql_extension.cpp`):

1. **A day-precision DATETIME is uncertain WITHIN its day.** §Types/DateTime
   values with partial precision are "an undefined DateTime occurring sometime
   during" that day — `[@2014-01-15T00:00:00.000, @2014-01-15T23:59:59.999]`.
   The engine encodes the difference in the operand text: `DateTime(2014, 1, 15)`
   lowers to the trailing-`T` marker `'2014-01-15T'`, while the DATE literal
   `@2014-01-15` lowers to `'2014-01-15'`. A DATE at day precision is COMPLETE
   (the spec's own `days between Date(2014, 1, 15) and Date(2014, 2, 1) // 17
   days`), so ONLY a marker-free Date value keeps the midnight convention for
   the uncertain start's high boundary.
2. **An operand whose precision is exactly the requested unit still has unknown
   finer components**, so sub-day duration certainty now requires `rank >
   unit_rank` on BOTH sides (not `>=`): `hours between @T06 and @T07:00:00` is
   `[0, 1]`, not `1`. Date-only operands were already `>`-gated, so DQM/FHIR
   data paths (day- or finer-precision values) are unaffected.

| expression | before | after |
|---|---|---|
| `days between DateTime(2014, 1, 15) and DateTime(2014, 2)` | [17, 44] | **[16, 44]** |
| `days between DateTime(2015, 2, 10) and DateTime(2015, 3)` | [19, 49] | **[18, 49]** |
| `days between @2014-01-15 and @2014-02` (Date, complete) | [17, 44] | [17, 44] (unchanged) |
| `hours between @T06 and @T07:00:00` | 1 | **[0, 1]** |
| `hours between @2014-01-15T10 and @2014-01-15T12` | 2 | **[1, 2]** |
| `minutes between @2014-01-15T10:30 and @2014-01-15T11:30` | 60 | **[59, 60]** |
| `months between @2012-01-02 and @2012` (Appendix B) | [0, 10] | [0, 10] (unchanged) |
| `years between DateTime(2005) and DateTime(2010)` | [4, 5] | [4, 5] (unchanged) |
| `days between @2014-01 and @2014-02` (month precision) | [1, 58] | [1, 58] (unchanged) |

Adjudicated from cql-tests PR #183 (`Count duration uncertainties from the end
of an imprecise start`), which is the spec-correct reading: the vendored
official fixtures are self-inconsistent without it —
`DateTimeDurationBetweenUncertainAdd` [32, 88] = 16+16,
`...Subtract` [0, 40] = 16−16, `...Multiply` [256, 1936] = 16² and
`CqlTypesTest.xml::DateTimeUncertain` [18, 49] all pin a 16/18-day minimum
while the standalone `DateTimeDurationBetweenUncertainInterval` oracle still
said 17. Note cql-tests PR #175/#176 assume a 17-day minimum and are NOT the
reference; and the Kotlin reference engine's `isUncertain(precision)` shortcut
(`own precision < requested precision`) misses both cases above, so it also
answers 17 — the spec text + fixture arithmetic govern, not that shortcut.

**REBUILD REQUIRED.** `cqlDurationBetween` is NOT in
`_PYTHON_PREFERRED_CPP_CONFLICTS`, so the bundled (pre-AMUX-169)
`cql.duckdb_extension` still serves desktop and the release referee stays
2029/2037. After `python3 scripts/build_extension_bundles.py --build --abi
<ver>` the official gate becomes ~2030/2037: the four duration-uncertainty
fixtures above start passing while the two vendored oracles PR #183 corrects
(`DateTimeDurationBetweenUncertainInterval` 17 and
`TimeDurationBetweenHourDiffPrecision2` 1) fail until the vendored
`fhir4ds/cql/tests/official/cql-tests` snapshot is refreshed from upstream
post-#183. `test_datetime_part1_parity.py::_NATIVE_DURATION_UNCERTAINTY_STALE`
and `test_wasm_translate_execute_gate.py::EXPECTED["DurationUncertainDays"]`
pin the stale values and auto-flip on rebuild — delete the map and update the
gate expectation then.


<a id="CL156"></a>

## AMUX-170 — successor/predecessor are CQL-VERSION aware (2026-11-24)

CQL changed the `successor of` / `predecessor of` step for Decimal and Quantity
values between 1.5.3 and 2.0, and the engine implements BOTH rules, selected by
translator configuration.

- CQL 1.5.3 (§6.14 Predecessor / §6.18 Successor,
  https://cql.hl7.org/2019May/09-b-cqlreference.html): "For Decimal, successor
  is equivalent to adding the minimum precision value for the Decimal type, or
  10^-08"; "For Quantity values, the successor is equivalent to adding 1 if the
  quantity is an integer, and the minimum precision value for the Decimal type
  if the quantity is a decimal." Fixtures: `successor of 1.0 // 1.00000001`,
  `predecessor of 1.0 // 0.99999999`.
- CQL 2.0.0 (§Successor, https://cql.hl7.org/09-b-cqlreference.html#successor):
  "For Decimal, successor is equivalent to adding 1 * the precision of the
  argument"; Quantity likewise. Fixtures: `successor of 1.0 // 1.1`,
  `successor of 1.00000000 // 1.00000001`. This is what the engine did
  unconditionally before AMUX-170 (the "CQL-11 doctrine" integer-authored ->
  step 1 / decimal-authored -> authored scale rule is exactly the 2.0 rule).

**Default is 2.0** (`fhir4ds/cql/translator/cql_version.py::
DEFAULT_CQL_VERSION`), so nothing moved: DQM result sets and the vendored
cql-tests snapshot's `version="2.0"` fixtures are gated on 2.0 semantics, and
the official gate stays 2029/2037. 1.5.3 semantics are opt-in per translation
via `cql_version` on `CQLToSQLTranslator`, `translate_cql` /
`translate_library` / `translate_library_to_sql`, `evaluate_measure`, and
`CQLServerConfig` (the `$cql` facade).

WHERE THE VERSION COMES FROM — there is no in-library CQL-version marker:
`library X version 'n'` is the library's own semantic version (the cql-tests
harness emits `library Conformance version '1.0'` for every fixture and the
official corpus carries BOTH version-gated variants), `using FHIR version` is
the model version, and the cql-tests-runner's `Build.CqlVersion` only selects
WHICH fixtures run (`versionSkipReason` in
`src/shared/run-test-core.ts`) — it is never sent to the engine. So the mode is
engine configuration and MUST match the conf the harness runs: a 1.5 conf
against a 2.0-mode facade still fails the 1.5-era rows.

Implementation: the version is translated into the emitted SQL by choosing the
UDF NAME (`_ordinal_helper_name` in `expressions/_operators.py`) —
`successorOf`/`predecessorOf` (2.0, authored precision) vs
`successorOfMinimumPrecision`/`predecessorOfMinimumPrecision` (<= 1.5.3, fixed
10^-8). No hidden session state, no arity change to the existing UDFs, and the
policy lives on the translation context (`context.cql_version`) so included
libraries inherit it through `include_handler` (pinned by
`test_cql_successor_predecessor_version_flows_into_included_libraries_amux170`).
Integer/Long/Date/DateTime/Time steps are identical in both versions and the
CQL-11 Integer-range boundary CASE guards are unchanged (the guard's else arm
swaps helper name only).

**NO REBUILD NEEDED, but the browser surface is 2.0-only.**
`predecessorOf`/`successorOf` are in `_PYTHON_PREFERRED_CPP_CONFLICTS` (Python
is the desktop authority), and the two new helpers are Python-only — so
`cql.duckdb_extension` is untouched. Consequence: a library translated with
`cql_version < 2.0` emits a function the C++/WASM surface does not implement.
The browser demo and every default path translate at 2.0, so nothing regresses;
if 1.5 mode is ever needed in WASM, port the two helpers to
`extensions/cql/src/cql/math.cpp` + `cql_extension.cpp` and add a
`cql-macros.ts` entry.

Harness evidence (cql-tests PR #187, corpus `c532391`, `$cql` facade on
127.0.0.1:8187, runner `npx tsx src/bin/cql-tests.ts run-tests`):
Successor+Predecessor groups at `Build.CqlVersion=1.5` went 14 pass / 8 fail
(engine 2.0) -> 20 pass / 2 fail (engine 1.5.3). The 6 semantic rows flipped
(`SuccessorOf1D/101D/1QCM`, `PredecessorOf1D/101D/1QCM`); the remaining 2 are
a pre-existing runner-side Long rendering artifact (`PredecessorOf1L` /
`SuccessorOf1L` compare `0L`/`2L` as text and fail identically in BOTH modes —
the internal conformance gate passes both).


<a id="CL157"></a>

## FHIR4-35 — Time point-in-literal-`Interval` compares instants, not text (2026-11-24)

CQL 1.5 §Time: "seconds and milliseconds are combined and represented as a
Decimal for the purposes of comparison ... When milliseconds are null, they are
combined as .0 ... This is true of all comparison operations for time values
... or when comparison is performed as part of other operations". So
`@T12:00:00` and `@T12:00:00.000` are the SAME instant.

The literal-`Interval` branch of `_translate_in_op` lowered closed/bounded
membership to a raw SQL `BETWEEN`, which compares the VARCHAR spellings
LEXICOGRAPHICALLY: `'T12:00:00' < 'T12:00:00.000'`, so the point fell below its
own closed low bound. The mirror operators (`contains`, `during`) and every
sibling interval predicate already dispatched to `intervalContains`; only the
point-in-interval form was lexicographic.

    'T12:00:00' BETWEEN 'T12:00:00.000' AND 'T21:59:59.999'        -- FALSE
    intervalContains(intervalFromBounds('T12:00:00.000', 'T21:59:59.999',
                     TRUE, TRUE), CAST('T12:00:00' AS VARCHAR))    -- TRUE

THE NARROWING RULE (why this is not a broad reroute). A new
`_is_engine_routed_time_interval_membership` gate fires ONLY when the point AND
both bounds are statically Time-valued at second-or-finer (and no finer than
millisecond) precision, with both bounds closed — i.e. exactly the set where
§Time makes every comparison CERTAIN. `_static_time_operand_rank` accepts
`@T..` `TimeLiteral`s, `T`-prefixed literals, `Time(...)` with all-literal
components, and `TimeOfDay()` (second precision). Everything else keeps its
existing lowering, deliberately:

* **Date/DateTime operands** — a second-vs-millisecond mismatch at a
  DATE/TIME BOUNDARY is DETERMINED: the v1.4 cell
  `CqlIntervalOperatorsTest.xml::DateTimeIncludedInNoMillisecondsTrue`
  supersedes `DateTimeIncludedInNull` (`versionTo` 1.3), and every interval
  operator combines seconds and milliseconds as one decimal precision before
  any comparison. This gate still admits Time values only because
  `_static_time_operand_rank` types Time operands, not because a fixture
  forbids a definite answer. `@2012-01-01T12:00:00 in Interval[@2012-01-01T12:00:00.000, ...]`
  therefore still returns FALSE (the `contains` mirror says TRUE — a
  pre-existing inconsistency between the two spellings, NOT this card).
* **hour/minute-precision Time operands** — the CQL verdict there is
  *uncertain*, not lexicographic; that is an orthogonal, still-unpinned gap
  (`@T12 in Interval[@T12:00:00.000, ...]` stays FALSE).
* **dynamic operands** (`Observation.effective`, `Encounter.period`, `.value`)
  and **numeric / String / Quantity** operands — the raw comparison is what
  those paths were introduced for; the `in`/`during` over measurement periods
  shape is untouched.

Evidence that the blast radius is empty: 79 `in Interval[` sites exist across
the qi-core-2025 and us-core-2025 CQL corpora and NOT ONE contains a `@T` Time
literal, so the gate cannot fire in any measure. Confirmed empirically — every
qi-core (47) and us-core (73) measure's `sql_size_bytes` is BYTE-IDENTICAL to
the pre-change report, and a pristine `git archive dev` snapshot generates the
same sizes for the four sentinels: CMS0334 766,779 / CMS1218 1,180,020 /
CMS190 146,248 / CMS2 135,193 bytes (delta 0 on each).

Gate: official CQL conformance stays 2029/2037 with ZERO cells moving (no
official fixture covers Time literal `in`); DQM qi-core 47/47 and us-core 73/73
unchanged. Pinned by
`duckdb/tests/integration/test_interval_part1_parity.py::
test_cql_interval_part1_time_point_in_literal_interval_match_no_python_cpp`
(11 Time cells on py-fallback / native-loaded / no-Python engines + a dispatch
assertion that the emitted SQL uses `intervalContains` and no `BETWEEN`) and
`::test_cql_interval_part1_dynamic_point_in_literal_interval_keeps_between_fast_path`
(the narrowing guard: dynamic FHIR, numeric, String, Quantity, Age-uncertainty,
hour-precision Time and DateTime operands all keep `BETWEEN`).

No C++ change and NO REBUILD: `intervalContains`/`intervalFromBounds` already
exist natively and the no-Python engine answers the Time cells correctly (the
parity test asserts all three engines).

SEPARATE PRE-EXISTING BUG found while probing the operator family (verified
identically on the pristine `dev` snapshot, out of this card's scope): the
`properly contains` KEYWORD spelling is not translated for ANY point type —
`Interval[1, 10] properly contains 5` emits the raw text
`intervalFromBounds(CAST(1 AS VARCHAR), CAST(10 AS VARCHAR), TRUE, TRUE)
properly contains 5` and raises a DuckDB ParserException at execution
(`properly included in` and `Interval properly contains Interval` are fine).
Give it its own card.


<a id="CL158"></a>

## cql-tests corpus pin + official-gate failure ledger (FHIR4-37, 2026-11-24)

**Pin (current)**: upstream `cqframework/cql-tests`
**79139fc** (2026-12-09, "Merge pull request #166 … fractional-second-literal-tests"),
previous `0a8f7d3` (2026-11-21). The refresh is FHIR4-135 — 12 merged PRs, +187
gate cells (2,043 -> 2,230); read that section for the eight defects it exposed
and the `versionTo` pairing rule it had to fix. The paragraph below records the
PREVIOUS pin's procedure and gate history, which is still how a refresh works.

**Pin (previous)**: upstream `cqframework/cql-tests` **0a8f7d3** (2026-11-21, "Merge pull
request #186 … truncate-integer-range-tests"), previous `316c493` (2026-11-16).
Both halves of the pin must agree: the `cql-tests` entry is a **gitlink**
in the fhir4ds index AND a working clone. They had drifted (gitlink `f724ee4`
vs tree `316c493`); a local `diff.ignoresubmodules=all` in this repo HIDES the
bump from `git diff`/`git show --stat`, so verify with
`git ls-tree HEAD fhir4ds/cql/tests/official/cql-tests` and
`git -C fhir4ds/cql/tests/official/cql-tests rev-parse HEAD` (both must equal
the pin). Refresh procedure + per-file counts: `official/CQL_TESTS_README.md`.

**Gate**: official CQL 2029/2037 -> **2035/2043** (+6 Truncate range-edge cells
from upstream #186, 0 newly failing). The 4 re-pinned expressions (#178
`System.Quantity`/`System.Ratio` qualification, #179 `ToBoolean(null as
String)`) already passed. The same 8 cells fail before and after — their
ledger, so nobody re-triages them as regressions:

| cell | class | why the engine is not wrong |
|---|---|---|
| `CqlDateTimeOperatorsTest.xml::DateTimeDurationBetweenUncertainInterval` | stale oracle (open upstream #183) | expects 17; **16** is the spec answer. Language Semantics "Determining Difference and Duration": the low bound is the duration from the first comparand's MAXIMUM possible value — `DateTime(2014,1,15)` is a day-precision datetime, i.e. `[…T23:59:59.999]` -> 16 days (AMUX-169 entry in the root AGENTS.md). |
| `CqlDateTimeOperatorsTest.xml::TimeDurationBetweenHourDiffPrecision2` | stale oracle (open upstream #183) | expects 1; `hours between @T06 and @T07:00:00` is `[0,1]` — an operand whose precision IS the requested unit still has unknown finer components (same normative sentence as above). |
| `CqlIntervalOperatorsTest.xml::TimeProperContainsNull` / `::TimeProperInNull` | stale oracle (open upstream #184) | pin `null` at `version="1.0"`; CQL §Time combines seconds+milliseconds as one decimal (".0 when milliseconds are null") for ALL comparison operations, so the 1.5.3 answer is **false** (AMUX-171). |
| `CqlComparisonOperatorsTest.xml::EquivTupleJohnJohnFalse` / `::…False2` | fixture asserts a STATIC error (`invalid="true"`), engine evaluates | §Equivalent: "two tuple values are equivalent if and only if the tuples are of the same type, and the values for all elements by name are equivalent" — different element sets are **false**, which is what the engine returns. Only a static type checker would reject the expression. |
| `CqlComparisonOperatorsTest.xml::NotEquivalentNullNull` | fixture asserts `invalid="semantic"` for the untyped `null` (`null !~ null`) | §Equivalent: "returns true if the arguments are equivalent in value, **or if they are both null**; and false otherwise" -> `!~` is false. Same untyped-null ambiguity class upstream #179 just fixed for `ToBoolean(null)`. |
**Failure attribution (2026-12-01).** `run_cql.py` labels every failing cell from the CORPUS XML —
`<expression invalid=...>` (the fixture demands the translator REJECT the call) or `<test
version="...">` below 2.0 (pre-2.0 semantics; this engine runs `DEFAULT_CQL_VERSION` = 2.0) — and
prints the composition under the summary, e.g. `7 failing cell(s): 3 fixture asserts a static error,
4 pre-2.0 fixture`. Per-cell fields land in `conformance/reports/cql_report.json`
(`failure_class`, `fixture_version`, `invalid`). Never derive attribution from a list of test
names: the classes come from the fixture's own declarations. A cell with NO fixture-level
explanation prints a WARNING and fails
`test_cql_corpus_gate_integrity::test_the_shipped_corpus_has_no_unexplained_failing_cell`, so a
regression cannot hide inside the rate. Current 4 = **4 pre-2.0**, 0 unexplained; the per-cell
table is in `official/CQL_TESTS_README.md`. **The 3 static-error cells are FIXED (WP-53, formerly
FHIR4-134, 2026-12-05; gate 2036 → 2039):** `_validate_equivalence_signature` in
`expressions/_operators.py` raises a typed `TranslationError` ("Could not resolve call to operator
… with signature (…)", the reference engine's message) for `~` / `!~` when BOTH operand types are
statically known and no `T` satisfies `Equivalent<T>(T, T)`: two tuple literals (or define aliases
of one) with different element sets (CQL 1.5.3 §9.6 "of the same type"). FHIR4-135 REMOVED the
other half — an AUTHORED untyped `null ~ null` is no longer rejected: §9.6 defines the answer
("or if they are both null; and false otherwise") with no `T` to infer, and upstream cql-tests #189
replaced both `invalid=` markers with those values (EquivUntypedNullNull -> true,
NotEquivalentNullNull -> false), so rejecting it kept two CORRECT cells permanently red. DOCTRINE: the element comparisons the translator synthesises for list/tuple literals
are not authored calls — `{1, 3, 5, null} !~ {1, 3, 5, null}` takes its type from the enclosing
literal (official NotEquivalentWithNullIsFalse) and must keep evaluating; they are marked
`_synthetic_element_comparison`. Unknown / `Any` / dynamic operands are never rejected. `=` / `!=`
on tuples with differing element sets are deliberately unchanged (no fixture, no corpus evidence).
Evidence at the fix: 121-measure population-SQL digest base vs fix 0 changed, DQM 47/47 + 74/74.
Pinned by `fhir4ds/cql/tests/unit/test_wp53_equivalence_static_signature.py`. The remaining group is
**FHIR4-135**

**Cyclic define references (WP-52, formerly FHIR4-133, 2026-12-05).** CQL 1.5.3 §4 Logical Specification
(ExpressionDef): "circular expression references are not allowed, but that named expressions can be
defined in any order, so long as the actual references do not result in a cycle."
`CQLToSQLTranslator._check_definition_cycles` runs in `translate_library` right after
`_definition_names` is registered and BEFORE the promotion scans, raising a typed
`TranslationError` ("Circular definition reference detected: \"A\" → \"B\" → \"A\""). DOCTRINE: guard the
cycle at the definition graph, not inside the type inferers — with only `type_map` guarded, the
`Max("B")`/`Max("A")` pair stopped crashing but translated to CTEs that reference themselves and
DuckDB failed at execution (or did not). An edge is an `Identifier` naming a definition, excluding
(a) identifiers bound by an enclosing query's aliases (source, let, with/relationship) and (b) a
Retrieve's terminology operand — `[Condition: "Diabetes"]` names a VALUE SET even when a define is
also called `Diabetes` (8 `test_sql_structure` tests pin that shape). `type_map.py` is untouched; the
expression-level `_infer_static_cql_type_for_logical_operand` still self-recurses on a cycle, which is
now unreachable through `translate_library`. Pinned by `fhir4ds/cql/tests/unit/test_wp52_cyclic_defines.py`.
Evidence: 121-measure digest 0 changed, DQM 47/47 + 74/74, CQL gate 2039/2043.

**Single-valued navigation defines (WP-49, formerly FHIR4-130, 2026-12-05).** `define "Gen": Patient.gender`
holds a String in CQL (the path is 0..1 in the FHIR R4 schema). It used to be filed as a stored list
(`List<Any>`, `stores_list_value`): a plain reference projected `[male]` (`VARCHAR[]`) where the inline
spelling projects `male`, `"Gen" union "Gen"` nested (`[['male']]`), and a define built on it
(`if Patient.active then "Gen" else 'none'`) inferred `Any`, which the materialisation reads as a
RESOURCE (`has_resource` True, value column `resource`). DOCTRINE: a navigation whose argument type is a
single FHIR PRIMITIVE (lower-case in the schema: `code`, `boolean`, `date`...; CamelCase complex types
such as `CodeableConcept`, choices and multi-valued paths are unchanged) keeps its scalar extraction — no
`_promote_fhirpath_text_list`, `stores_list_value` False — and is typed with the element's CQL type
(`inference.py::_navigation_scalar_cql_type`, consulted in the dynamic-list branch of
`translate_definition`). It follows a chain of bare identifier aliases (`"B2"` -> `"B"` ->
`Patient.birthDate`), so `define "R": "Gen"` is the scalar too. And `_is_element_list_union_operand`
treats a reference to a scalar define as an element-list operand: `union` promotes a scalar to a
one-element list (CQL 1.5.3 Appendix B, Union). The FHIR4-89 pin that a single-valued path keeps
`List<Any>` and the WP-23 `if result` SQL exemption are SUPERSEDED. Referee: the define and inline
spellings agree per patient, value and SQL type, at every operand position
(`test_wp49_single_valued_navigation.py`, three patients). Evidence: 121-measure digest 0 changed
(population columns), DQM 47/47 + 74/74.

**A single-valued CHOICE navigation define (WP-24, first half, 2026-12-06).** `define "D": Patient.deceased`
(0..1, Boolean or DateTime) was filed `List<Any>` / stored list, and every scalar consumer read a
one-element list — SILENTLY, not a binder error as the card says: `"D" is Boolean` was False for a
patient with `deceasedBoolean = true`, `exists {"D"}` True with no value, `Count({"D"})` 1 for
everyone; 11 of 13 operand positions wrong. DOCTRINE: cardinality (list vs scalar) and element type
are separate questions — the schema knew the path was single-valued all along. Two extensions of
existing rules: (1) `_navigation_scalar_cql_type` (the WP-49 rule) also answers for a `ChoiceType`
whose choices are all FHIR primitives -> `Choice<Boolean, DateTime>`, scalar extraction, not a stored
list; `Choice<...>` is excluded from the "not a primitive => holds a resource" filing. (2)
`_navigation_holds_one_element` (FHIR4-105) accepts a single-valued choice, so a reference to the
define IS the navigation at `is` / `as` and the other operand positions — without it `"D" as Boolean`
was FOLDED to a literal NULL at translation (static mismatch Choice vs Boolean) and `"D" is Boolean`
tested `typeof(VARCHAR) = 'BOOLEAN'`. Referee: `test_wp24_choice_navigation_define.py` (13 positions,
define == inline by value and SQL type, four patients, both engines).
SECOND HALF (2026-12-06): the same chain is now `List<String>` — `argument_types.
_single_element_retrieve_type` types a root that selects ONE element of a retrieve
(`First([Patient])`, `Last`, the indexer, `singleton from`, `.first()`) as that resource type, and
`_navigation_type` collects the parts itself when the root is not a name. It is the same element
as `Patient.name.family` (family is 0..1 under the repeated name). MEASURED BEFORE AND AFTER:
this changes NO consumer — the define already answered like its typed sibling at 23 operand
positions; it is a consistency change, and it supersedes the FHIR4-89 / FHIR4-100 pins that kept
it `List<Any>` (the FHIR4-81 escape hatch they cited was removed by FHIR4-101). Still untyped,
by design: a choice with complex arms (`Patient.extension.value`) and a root that does not select
from a retrieve.
NOT THIS CARD, found while measuring (two separate defects, WP-54 and WP-55): (1) the INLINE
list selector over a multi-valued navigation is lowered inconsistently — see the WP-54 doctrine
below; (2) a list selector over a navigation off `First([<retrieve>])` inside `=` / `~` / `intersect`
with a list literal fails to translate: "Unresolved retrieve placeholder: Patient" (WP-55). Also
noted, unresolved: `Tuple { v: <inline navigation>}` keeps only the first value inline but the
whole list through a define (whether a tuple element may be multi-valued is unsettled).

**A list selector does NOT flatten (WP-54 doctrine, 2026-12-06).** A list selector is a list of
its ELEMENTS; an element that is itself a list stays one element. Official fixture
`Flatten({{1,2}, {3,4}})` = 4 elements only makes sense if the selector nested, and the Developer
Guide's typing rule ("subsequent elements are required to be of the inferred type of the first
element") gives `List<List<T>>` for list-valued elements. So `First({"G"})` IS the whole list `G`,
`exists({"G"})` is TRUE even when `G` is empty (a one-element list holding an empty list), and
`Count({"G"})` is 1: the DEFINE spelling is SPEC-CORRECT (`_translate_list_expression`'s FHIR4-70
comment says so). DO NOT "fix" it to flatten. The defect is the INLINE spelling
`{Patient.name.given}`: `First` / `Last` / `[0]` flatten it to the first value, `exists` answers
False for an empty navigation (spec: True), `Count` answers 0 (spec: 1), and a selector mixing a
navigation with a literal (`{Patient.name.given, {'zz'}}`) loses the navigation's elements (or
binder-fails on `{'zz'}`) — while FIXED (Joel's option A, the spec): `_translate_list_expression` promotes a MULTI-VALUED
navigation element to the list it is (`_navigation_is_multi_valued` asks `argument_type` — the
schema, never the lowered SQL); a single-valued navigation element stays a scalar. Measured on the
inline spelling: `First` / `Last` / `[0]` the list, `exists` True / True, `Count` 1 / 1, agreeing
with the define spelling at 9 positions on both engines
(`test_wp54_list_selector_does_not_flatten.py`). BLAST RADIUS, measured: 1 of 121 measures
changed SQL (us-core NHSNGlycemicControl) and NO answer changed in either suite. That measure's
`define "SDE ...": (...) return { X.id, X.extension, X.text, X.component, ... }` — the CMS
supplemental-data pattern, a list selector whose elements are navigations — used to truncate every
multi-valued element to its FIRST value (`X.extension` -> one extension's text); it now carries
each element's whole list, nested. That is the spec's answer and information-preserving; the SDE
columns are not scored. NOT BUGS (ill-typed CQL, loud at bind time): `{Patient.name.given} union
{'zz'}` (List<List<String>> with List<String>) and `{Patient.name.given, {'zz'}}` (elements of
different types); a typed translation error up front would be better than a binder error — not
done. WARNING: the CQL-05 QA-102 doctrine above ("nested list literals ... flattening is
spec-required") contradicts the Flatten fixture; treat it as superseded by this entry.

**The list-operand hoist must not register an operand that still holds a retrieve placeholder
(WP-55, 2026-12-06).** `First({{ First([Patient]).name.family }}) = 'Montavon'` failed to
TRANSLATE with `Unresolved retrieve placeholder: Patient`, in both spellings, while every
ingredient alone was fine. The comparison path offers its operands to the hoist
(`_hoist_correlated_list_operands`, FHIR4-72; `_hoist_list_union_operand` is the sibling), and
`_register_value_cte` renders the operand to SQL text as its reuse key. A `RetrievePlaceholder`
cannot be rendered until the later placeholder pass resolves it, so the key raised. DOCTRINE: a
lowering-time optimisation may only consume SQL that is renderable at that moment — both hoist
gates (`_list_operand_is_hoistable`, and the CSE hoist's self-containment walk) now decline an
operand containing a `RetrievePlaceholder`, which stays inline and resolves with everything else.
Referee: `test_wp55_selector_over_retrieve_navigation.py` (the card's raw lines translate in both
spellings; well-typed lines answer alike on both engines). Blast radius measured: 0 of 121
measures changed SQL (no measure hit the placeholder branch). AFTER WP-54 the card's raw lines are
ill-typed CQL (a List<List<String>> compared with a String) and fail at bind time — loudly, which
is correct; a typed TranslationError up front would be better (not done).
Evidence: 121-measure digest 0 changed, DQM 47/47 + 74/74, answer digests unchanged.

**Aggregates over an INLINE query argument (WP-50, formerly FHIR4-131, 2026-12-05).**
`Min(([Observation] O return O.valueQuantity.value))` stayed lexicographic on text after FHIR4-126
fixed the define spelling: `_static_list_element_types` answered None for a Query whose return
expression is a navigation. Its Query branch now asks the library's own inference
(`type_map.infer_cql_type_compat`, the authority that types the define spelling) — DELIBERATELY
NARROW ON BOTH AXES: (a) only a navigation `Property` return; an arithmetic return
(`days between ... + 1`, CMS128 CumulativeMedicationDuration) keeps the None the CQL-20 guard
gives it; (b) only a numeric element type (Integer/Long/Decimal), the one route this feeds.
MEASURED: taking any numeric answer moved CMS128 and CMS136 to wrong answers (us-core 72/74,
Numerator 1/2 and Denominator 2) — the documented CMS128 regression, now reproduced with the exact
shape. With both axes: 121-measure SQL digest 0 changed, us-core answer digests (normalised) 0
changed, DQM 47/47 + 74/74. Referee: `test_wp50_inline_query_aggregate.py` (inline and define
spellings agree for Min/Max/Sum/Avg on both engines, two patients).

**A query source is not assumed to be a RETRIEVE (WP-51 epic, formerly FHIR4-132; CLOSED
2026-12-06).** Seven shapes lost clauses because the query lowering treated every source as
retrieve-shaped rows. DOCTRINES landed so far:
retrieve-shaped rows. DOCTRINE:
  operation iterates ELEMENTS" (union/intersect/except whose every operand is a list value: a
  literal, null, a nested such operation, or a define that stores a list and holds no resource).
  Decided on the AUTHORED shape, never on "any list-returning SQL" — a navigation projection is
  list-returning too and is owned by other lowering paths (widening the source hook to it
  re-routed CMS108/CMS136). Asked by the query source hook, `_translate_identifier`,
  `_source_contributes_a_list`, and `_is_list_typed_ast`'s source test (First/Last take the list
  path, WP-44).
- `_utils.alias_is_bound_to_elements(context, name)`: an alias bound to each ELEMENT (list literal
  source, element-list set operation, the FHIR4-96 marker, or a lambda element parameter with no
  table/CTE) has NO `patient_id`. A sort key naming it is the element column (WP-47), and patient
  correlation must not go through it.
- `ExpressionTranslator._correlation_patient_alias()` replaces the ~25 inline
  `resource_alias or patient_alias or "_pt"` computations: the recorded `patient_row_alias` (WP-25)
  first, then an alias that is not element-bound, else `_pt` (WP-41/WP-43). The EXISTS-correlation
  helper `_add_patient_id_correlation_to_exists` uses it too.
- WP-45: `_try_set_op_source` declines an element-list set operation, so a union of two
  stored-list defines as a QUERY SOURCE is one list value the query iterates. The row-level
  handler made every element a ROW holding the patient's whole list, with NO patient predicate:
  `First(from ("Givens" union "Families") N return N)` answered p1's names for EVERY patient
  (a silent cross-patient leak) and `Count(...)` counted other patients' lists.
- WP-45: in `_translate_union_op` an operand that was CONVERTED to a per-patient list value
  (a `(SELECT sub.value FROM "<define>" AS sub ... LIMIT 1)` lookup) is a list even though
  `_is_list_returning_sql` cannot see it in a subquery; without that, `Count("Givens" union
  "Families")` took the jsonConcat fallback and became `COUNT(<correlated subqueries>)`
  ("column patient_id must appear in the GROUP BY clause").
- WP-46 case c: in the return clause's list_transform block the LET clauses are translated
  AGAIN inside the lambda scope, where the alias IS each element. The first translation ran
  while the alias was still bound to the whole navigation.
- The same change closes WP-48 (a `let` over a PROPERTY-LIST source bound the whole navigation,
  `fhirpath_text(<resource>, 'name.given') = 'Jim'`, constant per patient). Pinned, with the record
  `N.field` controls, by `test_wp48_let_over_property_list_source.py`.
- A stored-list define unioned / intersected / excepted with a list LITERAL or another such
  define in VALUE position was already right and is pinned.
Referee: `fhir4ds/cql/duckdb/tests/integration/test_wp51_query_source_kind.py` (per patient, four
patients, both engines; 27 cases, no xfail left). Closed: WP-41, WP-42, WP-43, WP-44, WP-45,
WP-46, WP-47. The WP-23 pin that `aggregate body` raises in both spellings is SUPERSEDED (it
translates now). PROBE TRAP: in CQL `{"zz"}` is an IDENTIFIER list, not a string list
(strings are single-quoted) - a probe written with double quotes fails with "Referenced column
zz not found" and reads exactly like a translator defect. FOLLOW-UP (not this epic): the
source-kind notion is two predicates asked at seven sites; `_query.py` still classifies
sources by lowered SQL shape elsewhere (REV-010 family).
Evidence per step: 121-measure digest 0 changed, DQM 47/47 + 74/74, answer digests unchanged.

**Three residual query-source shapes the epic's referee did not reach (2026-12-07, salvaged from
the parallel `wp46-…` branch's referees `test_wp42_set_operation_source_query.py`,
`test_wp44_first_last_over_a_query.py`, `test_wp46_let_where_over_a_list_source.py`).** That
branch was an earlier implementation of the same cards; it was NOT merged, its three referee
files were ported, and 11 of their 56 cases failed on the epic's tree:
1. **The METHOD form over a query** — `(from … N where … return …).first()` — is the function
   form (CQL 1.5: `X.f()` IS `f(X)`). Translated as a LIST the query is a bare select, and
   `list_extract(<select>, 1)` made DuckDB read a SCALAR subquery: a binder error for an Integer
   result, and for a String the VARCHAR overload — the first CHARACTER of one arbitrary row.
   The method dispatch now delegates a `Query` receiver to `First`/`Last`: one implementation.
2. **A `sort by` inside `First(from Q …)`.** The parser hands `from Q` over as a TRANSPARENT
   wrapper (FHIR4-115, `_is_transparent_query_wrapper`): every clause, the sort included, is
   `Q`'s and the wrapper's own `sort` is None, so the window path ordered by the resource id and
   DROPPED the sort without a word (`First(from [Observation] O sort by O.valueInteger desc …)`
   answered 10 where 30 was right). The First/Last window path reads through the wrapper first.
3. **An INLINE navigation union as a query source** — `from (Patient.name.given union
   Patient.name.prefix) N where …`. No source path iterated a source that is still a bare list
   VALUE at the where site, so the where was lost silently (Count answered the unfiltered
   count). The where site now iterates such a source itself —
   `SELECT <alias> FROM (SELECT unnest(<list>) AS <alias>) AS _list WHERE …` — and binds the
   alias to the element column. First/Last recognise that wrap (`_element_iteration_select`,
   `_utils.py`) and take the element from the LIST: its window partitions by `patient_id` and
   reads a `resource` column, neither of which exists there. A stored-list define in the same
   position (`from "Fam" union …`) already worked and is a control in the referee.
Referee: the three ported files, 56 cases on both engines, per patient with the patients
deliberately disjoint (a value p1 never has for p2; a row the `where` filters out for p4).

**The PR #60 follow-up broke four shapes; all four were decided by LOWERED SQL SHAPE (code review
2026-12-07, fixed on `dev`).** Three went from a correct answer or a loud error to a wrong answer:
1. a set-operation source of OBJECT elements with a `where` on a property
   (`from (Patient.name union Patient.name) N where N.family = 'Doe'`) went from correct to
   `Binder Error: Referenced table "N" not found`: the where-site wrap did not record the source
   for the alias, and `N.family` fell to resource navigation (`N.resource`). Recorded now, and
   `_property._elements_are_typed` recognises a source whose elements are JSON values.
2. `First(from {1, 2, 3} N return Tuple { s: N * -1 } sort by s).s` answered '-1' (right: -3): a
   `list_sort` fallback re-sorted an already-ordered list by its SERIALIZED text.
3. `First(... return Tuple { v: N, w: N + 1 }).w` answered a one-element LIST: a property on the
   `First` result was lowered as navigation on a FHIR resource. `_property._is_tuple_json_source`
   decides by SQL shape (`json_object` or a subquery over one) and misses
   `list_extract(<such a subquery>, 1)`; `_source_is_tuple_typed` asks the TYPING layer
   (`TupleType`) instead, for a property on a function result only.
4. `(...).first(1)` was accepted: the method-form redirect to `First` dropped the arguments. It is
   a typed TranslationError now.
DOCTRINE — two facts are needed and neither alone is enough. To the typing layer a RETRIEVE is
also "a list of typed elements" while its alias is a table ROW; and the element TYPE cannot
decide it either, because `define "A": distinct [Observation]` is a list of the same resource
type stored as JSON VALUES. So `_property._iterates_resource_rows` decides by AUTHORED shape
first — a retrieve, a define reference that holds resources, an INCLUDED library's define
reference, or any set operation with such an operand is rows; a list literal, a navigation, a
define that stores a list value, or a set operation of those is JSON elements; anything else
counts as rows — and only then is the element type checked. THREE traps met on the way, each
caught by a gate: (1) an earlier draft skipped the row test and would have rewritten every
`alias.field` over a retrieve (the WP-42 control "a row-level union of two retrieves" failed);
(2) `context._alias_source_asts` is NOT cleared when a name is rebound — a library that binds
`X` to a list literal in one define and to a retrieve in a later one keeps the literal's entry
(8 failures in `test_wp30_combine_query_source_correlation`, us-core CMS108 a binder error), so
the typed-element branch is consulted only for an alias whose symbol has no `cte_name` (what an
element wrap binds; a retrieve alias carries its resource CTE); (3) `Library."Define"` and
`Patient.name` are BOTH a Property with an Identifier source: the first is a define reference
(rows when it holds resources), the second is a navigation — only an INCLUDED LIBRARY's alias
(`context.includes`) makes it the first; deciding by type alone re-broke CMS108, deciding
"any Property with an Identifier source is a define" re-broke the navigation union.
STILL BROKEN (carded, WP-59): a MIXED union of a stored resource list and a row retrieve
(`"A" union [Observation]`), and a query over an included library's define that stores a
navigation list (`from Helper."Names" N where N.family = ...`) — both binder errors on `dev`
too. SIDE EFFECT, pinned: a union of two resource-valued stored-list defines
(`define "A": distinct [Observation]`, PR #58 review HIGH) now binds and answers per patient;
it was a Binder error on every earlier tree.
HARNESS LESSON (twice in one card): `Count(from … return X.status)` counts the returned VALUES
(`'final'` is one value) — count `N.id` for a row count. And a query over an included library's
define is not reproduced by a minimal helper whose define is a bare retrieve (that define's own
SQL does not bind): test the shape with the real measure (`cli --measure CMS108 --bind-check`).
Referee: `fhir4ds/cql/duckdb/tests/integration/test_pr60_review_regressions.py` (35, both engines).

**A SORTED list source is not read through `list()` (second review of this fix, 2026-12-07).**
An earlier version of item 2 removed the text re-sort on the claim that `list()` keeps the
subquery's ORDER BY. THAT IS FALSE IN GENERAL: DuckDB's `list()` aggregate does not keep its
input's order once the input is large and is aggregated in parallel — measured by the reviewer,
250k rows on 16 threads: `list_extract(list(k), 1)` over `ORDER BY k desc` -> 4239 (right:
249999); end to end, 150k elements -> a wrong answer, 200k -> two different answers over six
runs, correct at <= 100k. So First/Last over a SORTED list-valued query take the row from the
ordered select itself: keep its `ORDER BY` for First, reverse EVERY key for Last (a direction
may read `DESC NULLS FIRST`, so test the prefix, not equality), `LIMIT 1`
(`_lists._translate_first_last_with_window`; `_functions._translate_function_ref` no longer
short-circuits a sorted list-typed query argument into `LIST_EXTRACT(list(...))`, looking
through the `from Q sort by …` transparent wrapper). An UNSORTED source still uses the list's
own (unspecified) order. LESSON: the small sorted tests passed with the `list()` version too,
by luck of size — pin the SHAPE (`ORDER BY … LIMIT 1`, no `list_extract`) when the behavioural
failure needs 150k elements to appear.
A library's OWN fluent `first(n)` / `last(n)` is not the built-in: the method-form redirect to
`First`/`Last` and the new "takes no arguments" error both step aside when the inliner can
expand the call (`_library_first` in `_lists.py`). That check MUST be gated on the method NAME:
a draft raised the error for every method called with arguments that the inliner could not
expand, and twenty gated measures failed to translate (`'hasprincipaldiagnosisof' takes no
arguments`) — the referee was green; the full integration and DQM gates caught it.

**REV-001/REV-002 (v0.0.29 delta review, 2026-12-09): the mirror re-derives the NULL ordering, and
the built-in dispatch is UNREACHABLE once `_library_first` is set.** Two silent wrong answers in the
youngest half of the fix above, both invisible to the gates:
1. The ELEMENT-LIST branch of this family (the sorted-source `ORDER BY … LIMIT 1`) rewrote only the
   direction WORD when reversing the sort for `Last`, dropping the explicit `NULLS FIRST/LAST` the
   CQL sort emits. DuckDB's `default_null_order` is `NULLS LAST` for BOTH directions, so `DESC` is
   not the mirror of `ASC NULLS LAST` and exactly ONE quadrant was wrong: `Last(from {1, null, 3}
   N sort by N asc)` emitted `ORDER BY N DESC LIMIT 1` and answered 3, where the CQL order
   `[1, 3, null]` makes the last element the null. `_mirror_sort_direction` (`_lists.py`) now
   reverses the direction and RE-DERIVES the null ordering from it — the rule the sibling
   ROW_NUMBER path has always used — and the other three quadrants are pinned as controls. A
   null-keyed sort is the axis: the null-free sorts this family was built for cannot see the bug.
2. `_library_first` made the ARITY guard step aside, and then the built-in dispatch below it answered
   `list_extract(<receiver>, 1)` with the ARGUMENTS DROPPED, so a library's own `first(n)`/`last(n)`
   (fluent AND non-fluent) was silently replaced by the built-in: `{5, 6, 7}.first(2)` answered 1,
   the built-in's element, instead of the library's answer. DOCTRINE: **the built-in First/Last
   dispatch must be UNREACHABLE once `_library_first` is set** — the method form inlines the library
   body there (`with context.inlined_library(...)`), and the two built-in branches carry
   `and not _library_first` so a future edit cannot reintroduce the substitution. The referee
   asserts the library's ANSWER
   (`test_pr60_review_regressions.py::test_a_librarys_own_first_answers_the_library_function`, both
   spellings, both operators, both engines); its previous version asserted only that one buggy SQL
   SUBSTRING was absent, which the buggy SQL also satisfied — a shadowing bug is invisible to a
   shape assertion on the shadow.

**Sorted list queries carry `ORDER BY` on the list itself (WP-59, 2026-12-13).** A `sort by`
over a list-valued query source is lowered as `list(<body> ORDER BY k1 d1, k2 d2)` — EVERY
key with its own direction, CQL null order (`ASC NULLS LAST`, `DESC NULLS FIRST`), numeric
keys cast to their numeric type — never as a `list_sort` over serialized text and never by
reading an ordered input through an unordered `list()` (that aggregate loses its input's
ORDER BY at ~150k rows on many threads). Rules the first cut got wrong and the review caught:
- **Decide "is this a list value" BEFORE translating `sort by` keys** in the First/Last window
  path, and never qualify a sort key in place: DQM translates every definition twice
  (metadata pass, then population SQL), so an in-place rewrite of `query.sort.by[i]` turned
  `start of $this` into `start of DrugPeriods.$this` on pass 2 (126 dead
  `fhirpath_text(_lt_X, '$this')` calls in CMS645/145/646). Deep-copy, or skip the branch.
- **A sort key naming THIS query's `let`, or a quoted library define, is that value** — not a
  FHIR property of the source alias. `let` SQL lives in `context.let_variables`; only the
  query's OWN `let_clauses` qualify (an included library's sort may share a main-library
  `let` name — CMS871 — so a global-name test is wrong).
- **An alias over a BackboneElement is untyped.** To cast `C.valueQuantity.value` numerically,
  re-root the chain on the alias's SOURCE (`O.component.valueQuantity.value`) and ask the
  path table by the parent DATATYPE (`Quantity.value`): a resource-relative lookup answers
  `Observation.component` as untyped and stops the walk.
- **An ordered list projection answers `[]`, not NULL, on an empty set** (`COALESCE(list(x
  ORDER BY …), [])`): `list()` is an aggregate. Consumers that recognise a `list(...)` column
  must unwrap the COALESCE (`_is_list_projection_expr`, `_strip_aggregates_for_exists`,
  `_list_expr_holds_intervals`).
- **Every SQL-AST walker must descend into `SQLFunctionCall.order_by`.** A retrieve that
  appears only in a sort key is discovered by `placeholder.find_all_placeholders`; missing
  it raised `UnresolvedPlaceholderError`. When adding a walker, walk `order_by` with `args`.
- **An unqualified call inside an included library's body resolves in THAT library**
  (`_inline_nested_calls_cql`): the bare key matched the calling library's same-named
  function, so `Helper.A() -> Helper.B()` silently expanded `Main.B()`.
- **Included defines are local defines.** Aggregates, `First`/`Last`, the indexer and
  `distinct` over `Helper."X"` go through the same choke points as the `Identifier` spelling
  (`_translate_stored_list_define_aggregate`, `_definition_resource_cte_name` reading
  `definition_meta` — included defines are not in the lexical symbol scope). The included
  CQL body is read from `LibraryInfo.library_ast`; `LibraryInfo.definitions` holds SQL.
- **A set operation mixing a stored list VALUE with a row-shaped operand is a LIST
  operation** for `union`, `intersect` AND `except` (`_mixed_setop_operands_as_lists`):
  decide by the AUTHORED operand, because a stored-list lookup is itself an `SQLSubquery`.
- **A tuple field keeps its type**: `json_extract_string` yields VARCHAR, so a statically
  Integer/Long/Decimal tuple element is cast on extraction (`.w + 10` must bind).
- SQL that `list_extract`s an included resource define has no defined ORDER: tests assert
  membership of the patient's own ids, never which one.

~~STILL BROKEN, pre-existing (WP-59): two
sibling sites lower First/Last over an already-built list value with `list_sort(<list>, dir)`,
which sorts the SERIALIZED text (`{9, 10}` sorted ascending -> '10' first) and uses only the
first sort key's direction;~~ **RESOLVED by WP-59 (2026-12-13)** — see "Sorted list queries
carry `ORDER BY` on the list itself" below. Still open from that note: an indexer over a query
receiver inside an inlined library function lowers to `list_extract(<a scalar subquery>, …)`,
which does not bind.
(corpus refresh past upstream #183/#184, → ~2039 — mind the `versionTo` pairing trap).

| `CqlNullologicalOperatorsTest.xml::CoalesceMoreThanFiveArgs` | **FIXED by FHIR4-44 (2026-11-24)** — see below | fixture is RIGHT; the former "variadic, no upper bound" doctrine was wrong. |

**COALESCE DOCTRINE CORRECTION (supersedes the CQL-08 "variadic, no upper
bound" note; ARITY GUARD LANDED as FHIR4-44).** The spec's own Coalesce
examples carry
`define CoalesceError: Coalesce(null, 15, null, null, null, null) // more than 5
inputs must be represented as list` — present verbatim in BOTH
`https://cql.hl7.org/2019May/09-b-cqlreference.html` (1.5.3) and the current
`https://cql.hl7.org/09-b-cqlreference.html`, alongside a CLOSED signature list
of four scalar overloads (2..5 args) plus one unbounded `Coalesce<T>(arguments
List<T>) T`. FHIR4-44 restored the cap on BOTH surfaces —
`_functions.py::_validate_coalesce_scalar_arity` (translator choke point +
`_translate_function_ref` pre-check, constant `_COALESCE_MAX_SCALAR_ARITY = 5`)
and `udf/logical.py::Coalesce` — measured on the AUTHORED CQL argument count so
the single-list overload stays unbounded and one list argument expanding to six
SQL `COALESCE` arguments is still the list overload. Gate 2035/2043 ->
**2036/2043** (exactly this cell), DQM qi-core 47/47 / us-core 73/73 unchanged
(no 6+ scalar `Coalesce` in either corpus). Do not re-assert the old "no upper
bound" doctrine without re-reading the signature list AND the example.

**`versionTo` gating caveat (`conformance/scripts/run_cql.py`).** A cell capped
at `versionTo < 2.0` is treated as a superseded pass ONLY when a sibling with
`version >= 2.0` and the BYTE-IDENTICAL expression exists; otherwise the
1.5-era cell still runs and fails. The five `SuccessorOf*/PredecessorOf*` rows
resolve that way today. When the pin moves past upstream #184 (which re-pins
the two Time cells at 1.5.3 and caps the null ones at 1.5.2), re-check that the
gate recognises the new pairing — a 1.5.2 cap with a 1.5.3 (not 2.0) sibling
would keep running the capped cell and keep failing.

**CLEAN-CHECKOUT HOLE — RESOLVED by FHIR4-45 (2026-11-24).** The `cql-tests`
gitlink had NO `.gitmodules` entry, so `git submodule update --init` could not
materialise it and the CI conformance job only checks out
`tests/data/ecqm-content-qicore-2025`. In a fresh `git worktree add … dev` the
directory was EMPTY; `run_cql.py` then printed "CQL tests directory not found"
and returned WITHOUT rewriting the TRACKED `conformance/reports/cql_report.json`
(exit 0), so `run_all.py`/CI reported the previously committed numbers as a
pass. Reproduced on this card: fresh `dev` worktree -> 0 XML files, exit 0,
report md5 unchanged (548f7c57), `run_all.get_summary` -> 2035/2043.

Two-part fix (both parts are load-bearing):

1. **The corpus is VENDORED** (plain tracked files, gitlink deleted) — precedent
   `fhir4ds/viewdef/tests/spec_tests/` and `tests/data/ecqm-content-qicore-2025/`.
   A `.gitmodules` entry was rejected because it does not fix the observed
   failure: linked worktrees do not materialise submodules either, and the CI
   step names a different path (verified: `git submodule update --init
   tests/data/ecqm-content-qicore-2025` exits 0 as a no-op because that path is
   itself vendored). Fresh worktree now has all 16 XML files.
2. **`run_cql.py` hard-fails on corpus problems**: absent / empty / fewer XML
   files than the pin -> exit **2**, stale report DELETED then replaced by an
   explicit `__corpus_integrity__` failure; fewer test cases collected than the
   pin -> exit 2 with the real numbers plus a shortfall sentinel; an unparseable
   corpus XML is a failed cell instead of a silently-dropped file; more files
   than the pin -> loud WARNING. `fhir4ds/cql/tests/official/corpus_manifest.json`
   (pin + 16 files + 2043 cases) is the single source of truth.
3. **`run_all.py` can no longer be fooled**: it keeps each child's outcome
   (a failed child is printed as NOT RUN and contributes nothing to the totals),
   verifies the report was REWRITTEN this run by `(mtime_ns, size)` fingerprint,
   rejects a 0-test report, and exits 1 on any of those. This closes the DQM
   "stale report summarized as 47/47" pattern for every suite, not just CQL.
   Rate-based failures (the 8 known cells above) still exit 0 with the
   INCOMPLETE banner, so those honest fixtures do not make the gate
   permanently red.

Doctrine for future corpora: a conformance corpus must either be vendored or be
a REAL submodule with a checkout step in the workflow that runs the gate — and
either way the runner must hard-fail when its input is missing. A runner that
prints an error and returns has no referee.


<a id="CL159"></a>

## `properly contains` is not CQL (FHIR4-43, 2026-11-24)

There is no `properly contains` operator. In CQL 1.5.3
(https://cql.hl7.org/2019May/grammar.html) and 2.0
(https://cql.hl7.org/grammar.html) the `properly` modifier is accepted only by
`between`, `includes`, `during` / `included in`, and `within ... of`; the
reference implementation's `grammar/cql.g4` agrees, and Appendix B has zero
`properly contains` entries in either version. The point-in-interval reads are
spelled

    properly includes      (left Interval<T>, right T)      -- §9.22
    properly included in   (left T, right Interval<T>)      -- §9.23 (also `properly during`)

The lexer used to pre-tokenize `properly contains` into a dedicated
`PROPER_CONTAINS` token, so the parser produced an operator string that no
translator dispatch site handled: `SQLBinaryOp` then carried the raw text
(`intervalFromBounds(...) properly contains 5`) into the generated SQL and
DuckDB raised a `ParserException` at execution — for every point type, the
list form and the interval-interval form. `properly in` was the same defect.
Both are now rejected in the parser's `PROPERLY` branch with a typed
`ParseError` naming the valid spellings; `BINARY_OPERATOR_MAP` no longer
carries the stale `"properly contains": None  # Handled specially` entry, which
no site ever handled.

**Do not "fix" this by adding a dispatch entry.** Translating a spelling the
language does not have would extend CQL silently (invisible to conformance)
and would require inventing the interval-interval reading too — CQL `contains`
over an interval only takes a point (§9.4). Rejecting it is also this branch's
established behaviour: an unrecognised `properly` combination already surfaced
as a trailing-token error rather than being silently accepted.

### Operator-string audit (repeat after parser changes)

`ast`-walk `fhir4ds/cql/parser/parser.py` for every `BinaryExpression(operator=...)`
site (static literals, one-hole f-strings, and the dynamic `op`/`operator`/
`full_operator` variables), then resolve each against the translator: a literal
reference anywhere under `fhir4ds/cql/translator/`, a documented prefix family
(`after <prec> of`, `starts ...`, `within <N> <unit> of`, `on or after <prec> of`,
...), or a bare timing quantifier (`_parse_bare_temporal_operator` /
`_parse_within_operator` in `_temporal_utils.py`). Re-run state after FHIR4-46:
**69 distinct literal/template specs + 3 dynamic-variable families
(`operator`, `op`, `full_operator`) + 1 fully-assembled template
(`"{} {} {} {}"`, the bare timing quantifier), 0 unresolved.** An earlier
note recorded "82 distinct emitted specs" from a per-SITE count; the
re-runnable audit (`ast` over every `BinaryExpression(operator=...)` keyword
plus operator strings assigned to the dynamic variables) reports 65 specs
before FHIR4-46 and 69 after — same 0-unresolved verdict either way, so quote
the method, not just the number. Two categories need explicit handling in any
reimplementation, because they carry no literal fragment to grep for: the
assembled `"{} {} {} {}"` (dispatched by `_parse_bare_temporal_operator` /
`_translate_bare_temporal_operator`) and `full_operator`
(`" ".join(operator_parts)`, dispatched by
`_translate_complex_interval_temporal` / `_translate_simple_starts_ends_temporal`).
The invariant is the CQL-19 doctrine — a parser-emitted operator string with no
dispatch falls through to SQL pass-through and produces Binder/Parser exceptions
at execution, so a new operator spelling must either get a dispatch site or be
rejected where it is produced.

After FHIR4-46 there is **no grammar-valid `properly` spelling left
unimplemented**: `properly between`, `properly within <N> <unit> of` (with the
optional `starts` / `ends` / `occurs` prefix), `properly includes`,
`properly included in` / `properly during` all parse AND dispatch.

Gate after the change: CQL conformance 2036/2043 unchanged (`cql_report.json`
byte-identical — no fixture uses the spelling), DQM qi-core-2025 47/47 and
us-core-2025 73/73.


<a id="CL160"></a>

## FHIR4-46 — `properly between` / `properly within ... of` (2026-11-24)

The CQL grammar accepts `properly` on FOUR productions
(https://cql.hl7.org/2019May/grammar.html, identical in 2.0):

    expression 'properly'? 'between' expressionTerm 'and' expressionTerm        #betweenExpression
    ('starts'|'ends'|'occurs')? 'properly'? 'within' quantity 'of'
        ('start'|'end')?                                                       #withinIntervalOperatorPhrase
    'properly'? 'includes' dateTimePrecisionSpecifier? ('start'|'end')?        #includesIntervalOperatorPhrase
    ('starts'|'ends'|'occurs')? 'properly'? ('during'|'included in') ...       #includedInIntervalOperatorPhrase

Before this card ONLY the last two were dispatched: the parser's `PROPERLY`
branch restored its position otherwise, so `5 properly between 1 and 10` was a
`ParseError: Unexpected trailing tokens ... PROPERLY 'properly'` and
`@2014-01-01 properly within 3 days of @2014-01-03` the same (FHIR4-43 recorded
them as "grammar-valid but still unsupported"). Both now parse and dispatch,
including the `starts` / `ends` prefixed forms.

**Semantics — Appendix B has no `Properly Between` / `Properly Within` section,
so the operators these phrases lower to are the norm, and the HL7 reference
implementation (`cqframework/clinical_quality_language`) is the authority for
the lowering.** Everything below was read from source, not inferred:

* `cql-to-elm` `Cql2ElmVisitor.visitBetweenExpression` — NON-interval first
  argument: `And(Greater(first, second), Less(first, third))` for
  `properly between`, `And(GreaterOrEqual, LessOrEqual)` for `between`;
  `cql-to-elm/src/commonTest/kotlin/.../ProperlyBetweenTest.kt` pins exactly
  that ("`between` should emit `And(GreaterOrEqual, LessOrEqual)`.
  `properly between` should emit `And(Greater, Less)`"). **Both bounds
  exclusive → boundary contact is FALSE.** (That test file exists because the
  legacy translator read `ctx.getChild(0).text == "properly"` — child 0 is the
  expression — so `isProper` was always false and `properly between` silently
  behaved like `between`.)
* `visitBetweenExpression` — INTERVAL first argument: `IncludedIn(first,
  Interval[second, third])`, and `ProperIncludedIn` for the proper form. The
  bound interval stays INCLUSIVE; the strictness is "first is strictly
  smaller". Appendix B §Between agrees on the plain reading ("a synonym for the
  during (or included in) operator, using the first argument and an inclusive
  interval constructed from the second and third arguments"), and the ELM
  schema pins `ProperIncludedIn(i1, i2) = IncludedIn(i1, i2) and i1 <> i2`, so
  `Interval[1, 9] properly between 1 and 10` is **TRUE** (shares the low bound
  but is strictly smaller) while `Interval[1, 10] properly between 1 and 10` is
  FALSE.
* `visitWithinIntervalOperatorPhrase` — `In(A, Interval(B - Q, B + Q))` where
  the constructed bounds are CLOSED for `within` and OPEN for
  `properly within` (`createInterval(lower, !isProper, upper, !isProper)`),
  i.e. `|A - B| < Q` instead of `|A - B| <= Q`. **Boundary contact is FALSE.**
  `starts` / `ends` extract `Start` / `End` of the left operand first; an
  Interval right operand uses its `Start`/`End` (this engine's `within ... of`
  still compares the right operand as a point — see the gap below).
* ELM schema `ProperIn` documents the `T, Interval` overload as "greater than
  the starting point, and less than the ending point"; `In` adds "for open
  interval boundaries, exclusive comparison operators are used ... If the
  second argument is null the result is false", and an OPEN NULL bound is an
  unknown boundary (FHIR4-40/FHIR4-42) — so `A properly within Q of null`
  is **null**. `A within Q of null` (plain) is null here too, while the
  reference's extra `not IsNull(B)` conjunct would answer false; PRE-EXISTING,
  unpinned by any fixture, and deliberately out of this card.

**Lowering (no new UDFs, no extension rebuild).** `properly between` reuses
`_translate_between_expression(expr, strict=True)`: point form re-uses the
normal `>` / `<` translation (so DateTime precision-uncertainty, Quantity unit
conversion and dynamic-FHIR dispatch are inherited — the reference's own
`Greater`/`Less` semantics), interval form switches `intervalIncludedIn` →
`intervalProperlyIncludedIn`. `properly within` is a `proper` flag on
`_parse_within_operator` + a `<`/`<=` choice in `_translate_within_operator`.
`properly between` keeps `between`'s null-argument guard (`CASE WHEN <any
operand> IS NULL THEN NULL`), so the two forms stay consistent — note the
reference's raw 3VL AND would answer false for `5 properly between null and 3`
where this engine answers null (the same divergence `between` already has;
unpinned by fixtures, engine-consistent by deliberate choice).

Known fragile areas:

* The parser parity is four separate code paths: the `PROPERLY` branch
  (`between`, `within`) plus the `STARTS` and `ENDS` branches (their own
  `properly within` arms, because `starts within` lives there). Adding a new
  `properly <phrase>` means touching the branch that owns the phrase, not just
  `PROPERLY`.
* `_parse_within_operator` now returns a third key (`proper`); any new caller
  must read it with `.get("proper")` so hand-built component dicts keep working.
* PRE-EXISTING GAP (kept visible by an `xfail` in
  `fhir4ds/cql/duckdb/tests/integration/test_properly_timing_phrases_parity.py`):
  the `within N unit of` lowering casts both operands through `TIMESTAMP`, so a
  TIME operand (`@T10:00 within 3 hours of @T12:00`) raises a DuckDB
  ConversionException. It reproduces identically for the plain form, so
  `properly` did not introduce it; fixing it means giving the whole
  `within ... of` family a Time-aware comparison path.

Coverage: `fhir4ds/cql/duckdb/tests/integration/test_properly_timing_phrases_parity.py`
(parse + lowering shape + 39-case semantic matrix on py-fallback /
native-loaded / no-Python + a population-WHERE-clause end-to-end case). Gate:
CQL conformance 2036/2043 (delta 0, same 7 known cells), DQM qi-core-2025
47/47 at 100%, us-core-2025 73/73 at 100%.

### FHIR4-42 — containment through an OPEN null bound is UNKNOWN, with 3VL (2026-11-24)

`intervalContains` / `intervalContainsPrecise` treated EVERY null bound as
unbounded, so an OPEN null bound produced a definite verdict. Every sibling
relationship predicate (`intervalOverlaps`, `intervalIncludes`,
`intervalProperlyContains`, `intervalMeets`, `intervalStartsSame`, …) already
carried `_open_null_bound_uncertain`. CQL 1.5.3 §In (Interval) is the whole
rule and it is asymmetric:

> "For open interval boundaries, exclusive comparison operators are used. For
> closed interval boundaries, if the interval boundary is null, the result of
> the boundary comparison is considered true."

So a CLOSED null bound drops out of the conjunction (the point-type extremum via
§9.14/§9.15 Start/End) while an OPEN null bound is an exclusive comparison
against an UNKNOWN value — the boundary comparison is NULL and three-valued AND
decides. Containment therefore does NOT hard-bail on open nulls the way the
one-sided sibling predicates do; it contributes an UNKNOWN operand
(`_and3` in `fhir4ds/cql/duckdb/udf/interval.py`):

| expression | before | after |
|---|---|---|
| `5 in day of Interval(null, null)` | false | **null** |
| `5 in day of Interval(null, 10]` | true | **null** (`NULL AND TRUE`) |
| `500 in day of Interval(null, 10]` | false | false (`NULL AND FALSE`) |
| `5 in day of Interval[0, null)` | true | **null** |
| `500 in day of Interval[0, null)` | true | **null** (`TRUE AND NULL`) |
| `5 in day of Interval[null, null]` / `Interval[null, 10]` / `Interval[0, null]` | true | true (closed) |
| `null in day of Interval(null, null)` | null | null (§In point-null) |

Both shapes reach the UDF through different routes and BOTH needed a fix:

1. **One-sided open null bounds** arrive as interval JSON (a null bound with its
   open flag) — `intervalFromBounds(NULL, 10, FALSE, TRUE)` works. The UDF
   three-valued bounds handle them (`intervalContains`,
   `intervalContainsPrecise`). Because `intervalIncludesPrecise` /
   `intervalIncludedInPrecise` delegate their bound checks to
   `intervalContainsPrecise`, they inherit it and finally agree with plain
   `intervalIncludes` (which already answered null for the same container).
2. **BOTH bounds untyped-null with at least one open bracket** never reach the
   UDF at all: both bounds are SQL NULL, `intervalFromBounds` returns NULL, and
   §19.3's first-argument-null rule then answers FALSE. That is why
   `5 in day of Interval(null, null)` was false even before the UDF question.
   `_translate_in_op`'s precision branch now short-circuits that authored shape
   to `NULL` (`Unknown AND <extra>` when the parser's AND-inside-precision
   workaround supplies a second condition). Note `Interval[null, null]` is
   unaffected: closed null bounds go through the `__null__` sentinel and render
   real interval JSON.

**DOCTRINE — the one-sided FHIR Period decision (option A: guard in general).**
`collapse_intervals` maps a Period with only `end` onto an OPEN null low
("the start is UNKNOWN": `start of` is null, Min/Max ignore it — CMS645) and a
Period with only `start` onto a CLOSED null high ("the period is ongoing": the
point-type maximum, so `overlaps` stays determined — CMS145). Only the OPEN half
moves: an unknown start cannot be claimed to contain a point, while an ongoing
period genuinely does extend past its start, which the spec's closed-null clause
sanctions. Making containment agree with `intervalOverlaps` /
`intervalProperlyContains` (both already returned null for the same one-sided
shape) is the coherence argument; DQM is the referee and it agrees —
instrumenting both gated corpora with the guard in place found **ZERO**
containment calls whose container carried an open null bound, so no measure
relies on the definite verdict (qi-core-2025 47/47, us-core-2025 73/73
unchanged). The `end`-only → unknown / `start`-only → ongoing asymmetry is
pinned by `test_cql_interval_contains_one_sided_period_doctrine_fhir4_42`.

Gate: CQL conformance 2036/2043 with ZERO cells moving (no official fixture
covers the precision form); DQM qi-core-2025 47/47, us-core-2025 73/73. Pinned
by `test_interval_part2_parity.py::
test_cql_interval_contains_open_null_bound_is_unknown_fhir4_42` and
`::test_cql_interval_contains_one_sided_period_doctrine_fhir4_42` (py-fallback
== native-loaded == no-Python, plus a dispatch assertion on the one-sided
Period shapes `collapse_intervals` emits and on the
`intervalIncludesPrecise` → `intervalIncludes` agreement).

**REBUILD REQUIRED** for the no-Python/WASM surface. The C++ mirrors
(`IntervalContainsFunc`, `IntervalContainsPreciseFunc`, plus the
`guard_open_null` instance of `DEFINE_PREC_INTERVAL_UDF` for
`IntervalIncludesPreciseFunc` and the container guard in
`IntervalIncludedInPreciseFunc`, all in
`extensions/cql/src/cql_extension.cpp`) are in the source and compile-check
clean with production flags, but the shipped bundles predate them.
`_FHIR4_42_NO_PYTHON_STALE` / `_FHIR4_42_ONE_SIDED_NO_PYTHON_STALE` in
`test_interval_part2_parity.py` pin the window and flip automatically
(`_fh42_native_guard_current` probes the loaded binary); delete both maps and
their branches after `python3 scripts/build_extension_bundles.py --build --abi
<slot>`. Desktop is unaffected on both connections — `intervalContains` and
`intervalContainsPrecise` are `_PYTHON_PREFERRED_CPP_CONFLICTS` members, so the
Python UDFs are the conformance authority.

KNOWN SIBLING GAP (out of this card): the other precision-qualified relationship
predicates (`intervalOverlapsPrecise`, `intervalBeforePrecise`,
`intervalAfterPrecise`, `intervalOverlapsBefore/AfterPrecise`) still lack the
open-null treatment on BOTH engines. Do not widen FHIR4-42's guard into them
without doing the dual-engine pair and re-running both DQM suites.


<a id="CL161"></a>

## FHIR4-48 — generated SQL must be single-row BY CONSTRUCTION (2026-11-25)

DuckDB's default is `scalar_subquery_error_on_multiple_rows=true`: a scalar
subquery that yields more than one row is an ERROR. The desktop DQM harness
masks that (`fhir4ds/dqm/tests/conformance/database.py` sets it false), so a
lowering emitting a multi-row scalar subquery ran green in the gate and raised
"More than one row returned by a subquery used as an expression" on EVERY
non-masked consumer — duckdb-wasm in all the web apps and any user connection.
The wasm-parity lane found it; the gate could not. **A harness flag that hides a
shape defect is part of the defect.** Two root causes and their fixes:

- **A query-return alias referenced from a nested scope was re-materialised as
  the whole source query.** `_temporal_intervals.py::_ensure_resource_to_interval`
  returned `symbol.ast_expr` — `intervalStart((SELECT <expr> FROM "<cte>" AS
  Inner))` — for any query-return alias whose source was a computed projection.
  That is multi-row (one per element of the source) AND uncorrelated (no
  `patient_id` predicate), so it could also answer from another patient's row.
  A query source `( <source> X return <expr> ) Y` iterates ELEMENTS, so `Y` has
  a value only for the CURRENT row: `_rebase_query_return_projection` re-points
  `<expr>` from `X` onto the enclosing row alias `Y` (exactly what the enclosing
  select projects). No aggregate and no LIMIT-1 "pick a row" guess is needed,
  and correctness does not depend on row order. The rebase is narrow on
  purpose — single column, no joins/grouping/ordering/DISTINCT, FROM must be a
  quoted identifier naming the symbol's own CTE, no nested subquery, no
  qualified reference to any OTHER alias — and returns None (previous shape)
  otherwise. The inner WHERE is deliberately NOT carried: it selects which
  source rows become elements, which the enclosing FROM already applied.
  FIXED CMS56 (5 "Has THA with Initial and Follow Up … Assessments" + "Numerator").
- **A multi-source query's `return` never de-duplicated.** CQL 1.5 §Query:
  `return` (no `all`) ELIMINATES DUPLICATE TUPLE RESULTS. The single-source
  path honoured it; the CROSS JOIN path did not, so `from A X, B Y … return X`
  emitted one row per B. Any definition — and every promoted `_fn_…` CTE
  derived from it — was then non-unique on `(patient_id, _row_key)`, and the
  `(SELECT value FROM "_fn_…" WHERE patient_id AND _row_key)` lookups returned
  several rows. FIXED CMS832 (10 CTEs incl. the three `_fn_` CTEs and
  "Denominator Exclusion"). The rule now lives in ONE helper,
  `_query.py::_return_clause_is_distinct`, used by BOTH lowering paths:
  explicit `return distinct` always de-duplicates; the IMPLICIT default of a
  plain `return` stays ROOT-scoped, because a nested DISTINCT leaks into scalar
  property extractions (`intervalStart((SELECT DISTINCT …))`, CMS56 54/58 /
  QI gate 46/47 history). `return all` and no-return-clause queries untouched.

Effect to expect from the de-dup fix: duplicated entries inside NON-population
list columns collapse (CMS832 "Qualifying Creatinine Lab Result by Time" lost
582 duplicate elements, "Inpatient Encounter with Creatinine" 14). Every
POPULATION column keeps identical patient membership — verified, and consistent
with qi-core staying 100%.

**Verification recipe (use it whenever you touch query/CTE lowering).** The gate
cannot see this class, so measure it directly: compile each measure, `SET
scalar_subquery_error_on_multiple_rows=true` on that connection, then (a)
`{with-head} SELECT count(*) FROM "<each definition CTE>"` and (b) execute the
FULL generated SQL. `all_columns=True` matters — column CTEs a population-only
projection never touches still crash a web app that asks for them. Measured:
qi-core-2025 **2/47 before → 0/47 after**; us-core-2025 **0/73 population
columns clean for CMS56/CMS832** but `CMS145` and `CMS156` still raise on a
strict connection (2 and 4 CTEs) — PRE-EXISTING (identical on the parent tree),
out of FHIR4-48's scope, and the reason the harness flag is not flipped yet (see
the recommendation in the FHIR4-48 report). Pinned for the fixed measures by
`fhir4ds/dqm/tests/integration/test_strict_scalar_subqueries_fhir4_48.py`,
whose synthetic case is built so a "just append LIMIT 1" non-correlated fix
fails the opposite patient's assertion.


<a id="CL162"></a>

## FHIR4-53 — the other two multi-row shapes, and the flag is now ON (2026-11-25)

FHIR4-48 fixed two shapes and left the harness flag permissive because us-core
still failed 2 of 73. Those two are fixed, the survey reads 0/N on BOTH suites,
and `fhir4ds/dqm/tests/conformance/database.py` now sets
`scalar_subquery_error_on_multiple_rows=true` explicitly — **the gate no longer
masks this class**. Two more shapes, both about *how many rows a construct may
contribute*, neither about "pick a row":

- **A fluent overload resolved by its RECEIVER chose the wrong SHAPE.**
  `X.f(y)` resolves on the receiver's resource type. When that type names no
  declared receiver — CMS145: `HypotensionDiagnosis` is a union of two
  US-QUALITY-CORE Condition profiles, whose shared base type is plain
  `Condition`, while both `overlapsDayOfEncounter` overloads declare
  `ConditionProblemsHealthConcerns` — `get_function` answered with
  `_functions[name]`, the LAST-DECLARED overload. That is a blind guess: the
  single-`Encounter` shape won for a `List<Encounter>` argument and its body
  (`TheEncounter Visit where … return …`) made the whole list an inline query
  source, one row per element. Fixed by routing the tie through the existing
  conservative policy (`overload_call.choose_call_overload(..., fluent=True)`):
  only a UNIQUE least-converting candidate among the parameters AFTER the
  receiver wins; a tie / unknown argument type / unreadable parameter keeps
  today's answer. **A fluent family whose shapes differ only in their arguments
  must be resolved by the arguments — "last declared" is not a resolution.**
  The `No overload … using the last-declared overload` warning now fires only
  when nothing could decide, and says the arguments were tried.
- **A promoted `let` CTE over a FLUENT-CALL source lost its row key.** Lets
  referenced ≥3× promote to `_let_<define>_<name>` CTEs correlated by
  `(patient_id, _row_key)`; the key is added only when the promotion proves the
  alias iterates resource rows (`definition_meta[cte].has_resource` or
  `_alias_resource_types[alias]`). A query source that is a fluent call over a
  retrieve (`([MedicationRequest: VS]).moreThanOneOrder() AntiInfectives`)
  iterates the SAME rows but is a `MethodInvocation`, so
  `_extract_query_source_resource_type` names no type and the CTE claimed to be
  patient-scoped. The sibling let that consumes it (`timing: dosage.timing`)
  then lowered to `(SELECT value FROM "_let_…_dosage" WHERE patient_id =
  <alias>.patient_id)` — one row per order. Fixed by recovering the resource
  type from the bound CTE name (`"<ResourceType>: <terminology>"`), which also
  pins `_resource_row_key_expr` to ONE branch (`id`) for the CTE column and
  every later lookup: the two branches render different keys (`Type/id` vs
  `id`), and a mismatch NULLs the value silently instead of raising.

Verification recipe (unchanged from FHIR4-48, one addition): compile the
measure, keep DuckDB's default strictness, then (a) execute the FULL generated
SQL and (b) scan every CTE with `SELECT *` — `count(*)` lets the optimizer prune
the very projection that raises, which is why a `count(*)` survey misses
CMS145's shape. Both suites: `qi-core-2025 0/47`, `us-core-2025 0/73`.
`all_columns=True` still matters. Dead CTEs are the one false positive: CMS832
(`_fn_FirstSerumCreatinineIn48Hours_…`) in both suites and CMS1028
("SDE SOC Procedure Detail") in us-core still contain a multi-row subquery, are
referenced from nowhere, are pre-existing, and are pruned by DuckDB — do not
"fix" a CTE no consumer reads, but do not let a `SELECT *` scan report it as a
measure failure either. The 3 us-core measures that fail to BIND at all
(CMS986 `value` ordering, NHSNAcuteCare/NHSNGlycemicControl
`str_split(VARCHAR[], …)`) are a separate pre-existing family, identical before
and after this card, and unaffected by the flag.

**FHIR4-56 (2026-11-25) fixed 2 of those 3 bind failures.** Neither was a
multi-row shape — both were scalars-vs-lists, so the strict flag was irrelevant:

* NHSNAcuteCare / NHSNGlycemicControl — `_promote_fhirpath_text_deep`
  (`expressions/_functions.py`), the flatten() row-projection promotion, was a
  BLIND recursion: it also rewrote `fhirpath_text` nodes living in WHERE
  clauses, so `references()`'s `LIST_EXTRACT(STR_SPLIT(<ref url>, '/'), -1)`
  chain received `from_json(fhirpath(...))` — a list. It is now a VALUE-position
  walk: SELECT columns and their transparent wrappers only; WHERE / HAVING /
  ORDER BY / GROUP BY / join ON-conditions and CASE WHEN-conditions stay scalar
  (a predicate never contributes a flattened element). Both measures now run to
  100% on a strict connection and are in the FHIR4-48 belt.
* CMS986's assigned error — the `value` column — was the method-form inliner
  bug, see the root-cause correction in the repo-root AGENTS.md
  ("Inlined-function parameter names shadowed by CTE columns").
* CMS986's SECOND defect was a list-valued QUERY SOURCE and is FIXED by
  FHIR4-60 — see "A list-valued query source binds its alias per ELEMENT"
  below.


<a id="CL163"></a>

## A list-valued query source binds its alias per ELEMENT (FHIR4-60)

CQL 1.5 §Query: `<source> <alias> <clauses>` binds `<alias>` to EACH ELEMENT of
the source collection. When a source lowers to a **one-row scalar LIST
projection** — `(SELECT list(<elem>) FROM ... )`, which is what a fluent
function whose body is a query with a `return` clause produces — the translator
used to bind the alias to the LIST itself. Every `<alias>.<property>` access
then emitted a list-valued `fhirpath_text(JSON[], '<property>')`, which has no
matching signature (`fhirpath_text(VARCHAR, VARCHAR)`), so the measure did not
BIND at all:

    -- CMS986, before (Binder Error: No function matches the given name and
    -- argument types 'fhirpath_text(JSON[], STRING_LITERAL)')
    fhirpath_text((SELECT list(CASE WHEN ... END) FROM (...) AS _lt_unnest),
                  'verificationStatus')

    -- after (per-element UNNEST, one-column scalar list preserved)
    fhirpath_text(_lt_A, 'verificationStatus')

`_query.py` now has ONE gate (`QueryMixin._should_iterate_list_source`) and ONE
lowering (`QueryMixin._translate_query_over_list_source`), applied at both
source paths that can produce the shape:

* the `ParameterPlaceholder` branch — an inlined function's body over an
  argument from an INCLUDED library (the CMS986 path:
  `FHIRCommon.verified(conditions List<FHIR.Condition>)` over
  `Encounter.encounterDiagnosis()`);
* the generic source branch — the same body with the argument expanded as a
  nested `MethodInvocation` in one library.

Three shape rules are load-bearing:

1. **The result must stay a ONE-COLUMN scalar list.** The first prototype
   unnested into a `patient_id`/`resource` row projection and scalar consumers
   (`in_valueset(...)`, `coding_matches(...)`) rejected it with
   `Subquery returns 2 columns - expected 1`. The lowering therefore rebuilds
   `SELECT list(<body>) FROM (SELECT unnest(<list>) AS _lt_<alias>) AS _lt_unnest
   [WHERE ...]` — the same discipline FHIR4-48 used when it rebased a
   projection onto the current row instead of aggregating.
2. **`EXISTS` is rewritten, not aggregated.** An aggregate projection emits one
   row even for empty input, so `EXISTS (SELECT list(...) ...)` would be
   unconditionally true. The method returns the list subquery for `EXISTS` usage
   and lets `_strip_aggregates_for_exists` turn it into `SELECT 1`; `BOOLEAN`
   usage yields `array_length(<list>) > 0` (mirroring the
   Children()/Descendants() list-source branch).
3. **Claim only the aggregate-projection shape** (`(SELECT list(...))`, plus its
   `COALESCE(list(...), [])` wrapper). JSON-array *text* sources
   (`expand(...)`, `collapse_intervals(...)`) and bare list macros
   (`from_json`, `list_transform`) are NOT claimed — `UNNEST` over a VARCHAR
   text is not a list iteration, and those already have their own element
   iterations. This is what keeps retrieve/set-op row sources (which are `SELECT`
   row shapes) off the branch. Queries with `sort` are also left alone: `list()`
   is an aggregate, so an ORDER BY cannot travel with it and silently dropping
   the sort would be worse than the old shape.

Evidence (A/B on the same tree, one commit apart in the working copy):

* CMS986 binds on a strict connection and produces **identical per-patient
  results** (146 patients; 0 diffs, order-insensitive, over the population
  columns; also 0 cell diffs with `all_columns=True` for CMS1028 — 55 columns ×
  141 patients — and CMS0334 — 14 × 135) while its SQL shrinks 174,916 →
  172,159 bytes. The pre-fix alias inlined the WHOLE list subquery at every
  property access, which is why the sizes fall: CMS1028 is −154 KB (−26%),
  CMS0334 −1.4 KB, CMS72/CMS832/CMS71 −0.1…−0.35 KB.
* Gates: DQM qi-core-2025 47/47 and us-core-2025 73/73 with ZERO
  accuracy/patient-count movement in either suite; official CQL 2036/2043
  (delta 0); `fhir4ds/dqm/tests` 248 passed; `fhir4ds/cql/tests/{unit,translator}`
  2244 passed.

Beware when probing this class: the DQM harness projects POPULATION columns only
for CMS986 (its population definitions are just the six `Initial Population N`),
and DuckDB does not bind an unreferenced CTE — so the broken CTE is invisible to
a default `run_dqm.py` run (`all_columns=False`) and the measure "passed" at
73/73 before the fix. The defect is only visible with `all_columns=True` (what
every web app requests), which is why it lives in
`fhir4ds/dqm/tests/integration/test_strict_scalar_subqueries_fhir4_48.py`
together with a translator-shape assertion.

Adjacent shapes FOUND but deliberately NOT fixed (each is a separate pre-existing
defect, verified identical before and after this change):

* a DEFINITION-ROOT list-valued query emits `SELECT <expr> AS C AS value`
  (double alias → `Parser Error: syntax error at or near "AS"`), from the
  nested-query-source value-projection branch;
* `Count(<list-valued expression>)` outside a query can reference the alias as a
  table (`fhirpath_text(C.resource, ...)` → `Referenced table "C" not found`).


<a id="CL164"></a>

## A list-valued CONSUMER materializes the full list; the define keeps its row CTE (FHIR4-65)

The FHIR4-60 rule covers a query alias inside a query body. Its mirror image is
outside: a define whose body is a query with a `return` clause
(`define Ids: ([Condition] C return C.id) X`) materializes as
`RowShape.PATIENT_MULTI_VALUE` — ONE ROW PER ELEMENT. Consuming it through the
generic SCALAR identifier lookup emitted
`(SELECT sub.value FROM "Ids" ... LIMIT 1)`, so a LIST operator inspected ONE
row:

    'c1' in "Ids"   -- Ids = [c2, c1, c3] -> FALSE   (c1 IS in Ids)

That is a SILENT WRONG ANSWER, not an error: it reads as correct whenever the
probed element happens to be the row the LIMIT kept, and both engines answer
wrong identically (so a parity probe looks clean). Carded and fixed as
FHIR4-65; the same family produced FHIR4-62 (doubled alias) and FHIR4-63
(aggregate over a query alias).

The rule, and the boundary that keeps DQM green:

* **Consumers materialize the full list; the define keeps its row CTE.**
  `OperatorsMixin._multi_row_define_list` delegates to
  `_list_operator_full_list_source` (`_list_operators`, CQL-19 EXPLORER
  doctrine), producing `COALESCE((SELECT list(<val>) FROM "<Def>" WHERE
  patient_id = _pt.patient_id), [])` — the same shape `Count(<define>)` already
  produced.
* **NEVER coerce in identifier resolution.** `_core.py`'s identifier /
  promoted-lookup branches must not add `list(sub.value)`: the flattening
  unwraps an aggregate next to bare `patient_id` columns and DuckDB demands
  GROUP BY (DQM 47 -> 28 observed). List coercion belongs at the consumer.
* **The gate**: `PATIENT_MULTI_VALUE` AND NOT `stores_list_value` AND NOT
  `has_resource`. A `stores_list_value` define (`define G:
  Patient.name.given`) already holds the WHOLE list in one row, and a
  `has_resource` define (`define Obs: [Observation]`) is a resource CTE scan —
  both keep the scalar lookup, which is correct for them. Mirrors
  `_union_operand_as_list` so one definition of "element-rows define" serves the
  set-operation and the membership consumers.
* **Library-qualified names** (`Common."SharedIds"`) are registered in
  `definition_meta` under their DOTTED name and had the identical defect; the
  parser spells them as `Property(Identifier('Common'), 'Def')` in an operand
  position, so a Property is claimed only when its dotted name resolves.

Audited consumers (translation-only, both engines) after FHIR4-65: `in` /
`contains` / `~in` are FIXED; `Count/Sum/Max/Avg/Length/Exists/Distinct/Skip/
Take/Tail/Union/SingletonFrom` were already correct. STILL SCALARIZED and carded:
`=`/`!=`/`~`, `includes`/`properly includes`, `IndexOf`, `First`, `Last`, and
arithmetic (`<define> + 1`) — the last four SILENTLY wrong. Corpus measurement:
0 firings across qi-core-2025 (47) and us-core-2025 (74) for the membership
gate, so the fix cannot move the DQM gate.

### The remaining list consumers of a multi-row define (FHIR4-70)

FHIR4-65 left the other consumers of the same element-rows define
(`RowShape.PATIENT_MULTI_VALUE`, one CTE row per element) on the generic
SCALAR lookup. FHIR4-70 wired all of them to the SAME gate
(`OperatorsMixin._multi_row_define_list`) — no second mechanism:

* **`First` / `Last`** — SILENT WRONG: `LIST_EXTRACT(<VARCHAR>, 1)` CHARACTER
  SLICED the single kept row (`'c1'` -> `'c'`, `... -> '1'`). Fixed at BOTH
  spellings and all three lowering sites: the function form
  (`_functions.py::_translate_first_last_list_define_pre`, the pre-translate
  hook that already owned the `stores_list_value` case), the method form
  (`_lists.py::_translate_method_invocation`), and the prefix form
  (`_lists.py::_translate_first_expression`/`_translate_last_expression`).
  A list-valued define must NEVER reach the string `Indexer` (the CQL-12
  EXPLORER `_is_string_index_source` boundary: `Patient.name.given[0]` is LIST
  indexing, not character indexing).
* **`IndexOf`** — SILENT WRONG: the define lowered to the scalar lookup and
  `_query_rows_as_index_list` wrapped that single row into a ONE-ELEMENT list,
  so `CQLIndexOf` answered 0 for whichever row `LIMIT 1` kept and -1 for every
  other member. Gate in `_functions.py` `indexof` branch, before the
  rows-to-list coercion (which keys off the scalar-subquery shape).
* **`=` / `!=` / `~` / `!~` / `includes` / `included in` / `properly
  includes` / `properly included in`** — LOUD (`array_length(VARCHAR)` binder
  error). ONE gate at the `_translate_binary_expression` list-consumer choke
  point, right after the `_coerce_query_rows_to_list` block, so each operator
  keeps its own already-correct list lowering. `in`/`contains` are deliberately
  EXCLUDED there (they own the identical FHIR4-65 gate inside
  `_translate_in_op`/`_translate_contains_op`; duplicating it re-shaped their
  tested SQL), and `union`/`intersect`/`except` keep `_union_operand_as_list`.
* **`Flatten({ <define> })`** — LOUD (`flatten(VARCHAR[])`). A list-selector
  ELEMENT is a list value (`{ "Ids" }` is `List<List<T>>`), so
  `_translate_list_expression` materializes element-rows defines the same way
  a `stores_list_value` define already nested.
* **Arithmetic (`<define> + 1`)** — TYPED ERROR, never elementwise. CQL 1.5
  Appendix B defines NO list arithmetic: Add (§9.1), Subtract (§9.2),
  Multiply (§9.3), Divide (§9.4), Truncated Divide (§9.5), Modulo (§9.6) and
  Power (§9.9) all take scalar operands, and there is no `List<T>` signature or
  elementwise promotion rule (the reference engine raises
  InvalidOperatorArgument). `_translate_binary_expression` raises a
  `TranslationError` for `+ - * / ^ div mod` over a claimed define.

ORDER IS NOT A GUARANTEE — the tests assert order-independent properties.
A query's row order is not a CQL guarantee, so `First`/`Last`/`IndexOf` values
legitimately differ across engines for the same data. The regression file
(`test_fhir4_70_list_consumer_scalarization.py`) therefore asserts membership
(`First(Ids) in Ids` — the card's own signature), distinct in-range indexes for
every member, and `includes` over MULTI-element lists; `=`/`!=`/`~` are
asserted only to EXECUTE (they are order-SENSITIVE over lists, so their value
depends on row order). `First("Ids").first()`'s projected column shape
(`['c1']`) remains a separate pre-existing list-typed-metadata issue: the
element is correct post-fix, the projection wrap is not part of this card.

Corpus measurement (translation-only, every definition as an output column,
qi-core-2025 47 + us-core-2025 74, Measurement Period supplied): the gate fires
**0 times**, so no measure SQL changes bytes and the DQM gate cannot move.
Red-first: neutralizing only the five new gate sites fails 7 of 7 tests.

### Set operations over a multi-row define are LIST operations (FHIR4-67)

`intersect` / `except` / `union` are the CQL 1.5 Appendix B **List** overloads
(`intersect(left List<T>, right List<T>) List<T>`, same for `except`/`union`),
and a define whose body is a query with a `return` clause IS a list — the
Developer's Guide, "Queries": *"If the query is plural, the result type is a
list whose element types are the type of the return expression."* So
`define Ids: ([Condition] C return C.id) X` is `List<String>` and every set
operation over it is the list overload, never a row-level SQL set operation.

`union` already normalized its operands back to the full CTE scan
(`_as_subquery` widening), which is why `"Ids" union "Other"` was correct.
`intersect`/`except` did not: each operand was consumed through the generic
SCALAR lookup `(SELECT sub.value FROM "Ids" ... LIMIT 1)`, so define-vs-define
answered from ONE arbitrary element (silently, row order deciding whether it
looked right) and any real list peer raised `UNNEST() for correlated
expressions is not supported yet` (or `array_length(VARCHAR)`).

`OperatorsMixin._setop_operands_as_lists` (one gate, delegating to the FHIR4-65
`_multi_row_define_list`) now materializes each operand as the per-patient
element list before dispatch. Two details are load-bearing:

* `_setop_operand_rows_shaped(..., define_aware=True)` decides "rows" from the
  DEFINE, not from the SQL shape — an element define's SCALAR translation is
  also a subquery, so the shape-first answer made every element define look
  like a row collection and suppressed the conversion.
* `union` keeps `define_aware=False` (the historical SQL-shape-first answer) so
  its row-level SQL UNION path and the CMS130/133 resource-union guard are
  untouched; the definition-shape inference in `translator.py` marks a
  list-returning `intersect`/`except` define as stored-list (one row, value =
  the whole list), without which the `PATIENT_MULTI_VALUE` projection aggregates
  the single row into `[[...]]`. That marking also fixes
  `Ids union { 'zz' }`, which had the same nesting.

Consumers outside this card still differ (each verified identical before/after):
a VALUE define against a RESOURCE peer (`"Ids" intersect [Condition]`) keeps
rows semantics and raises a column-count BinderException (it is a static type
error in CQL); a query operand (`"Ids" intersect ([Condition] C return C.id) X`)
is blocked by the pre-existing double-alias defect (`SELECT <expr> AS X AS
value`).

**Parallelism hazard, MEASURED and FIXED (card FHIR4-72):** a list-VALUE
comparison over an *element-rows define* was NOT deterministic at `threads>1`.
The earlier note here claimed the correlated `list()` materialisation "never
truncated" — that is true of the VALUE in isolation and FALSE once the value is
a list-macro argument, and it is not an operand-count effect. Measured on this
tree (patients p1={c1,c2,c3}, p2=empty, p3={c9}; 3000 executions of ONE
translated population SQL, p1's answer recorded):

| shape | threads=8 | threads=4 |
|---|---|---|
| `intersect` over two element-rows defines (two inline aggregates) | 71/3000 wrong (13 empty + 58 len-1) | 371/3000 wrong (90 empty + 281 len-1) |
| `"Ids" intersect { 'c2','zz' }` (**one** inline aggregate + literal list) | 88/3000 wrong | 560/3000 wrong |
| the same aggregate projected as a plain VALUE (no macro) | 0/3000 | 0/3000 |
| the same aggregate hoisted into a value CTE, passed as a lookup | 0/3000 | 0/3000 |
| `CQLListContainsEq(<inline aggregate>, 'c1')` (`in`/`contains`) | 0/3000 | 0/3000 |

So the VERIFIED rule is: **a correlated `list()` aggregate must be MATERIALIZED
before it becomes a list-macro argument.** The macros re-expand their arguments
textually (`CQLListEqualEq` mentions `left_lst` in `array_length` twice and again
inside two nested `EXISTS (… unnest(left_lst) …)` subqueries), so the aggregate
is re-evaluated inside nested subqueries and one of those evaluations
intermittently answers with a PARTIAL list. NOT the operand count (one is as bad
as two), NOT `DISTINCT`, distinct inner aliases or `AS MATERIALIZED` — those make
no difference. Fewer threads is WORSE, so a small CI runner is the worst case,
and plain `duckdb.connect()` defaults to the core count (**32 on the DQM host**),
so every desktop `run_dqm.py` / `conformance/scripts/run_all.py` gate run has
been executing inside this window.

WORKAROUND (now the lowering): `OperatorsMixin._hoist_correlated_list_operands`
(`fhir4ds/cql/translator/expressions/_operators.py`) evaluates each aggregated
operand ONCE into its own `_cse_*` value CTE (`SELECT _pt.patient_id, <operand>
AS value FROM "_patients" AS _pt`, emitted `AS MATERIALIZED` immediately before
the consuming definition CTE) and passes a correlated value lookup to the macro.
Wired into the `=`/`!=`, `~`/`!~`, `includes`/`included in`/`properly includes`/
`properly included in`, `intersect` and `except` lowerings, at the
`_translate_binary_expression` dispatch point AND inside the four list helpers so
every re-use of the operands (the audit wrapper's evidence args, `properly
includes`' length comparison) sees the hoisted form. `in`/`contains`/`IndexOf`
are deliberately NOT re-shaped: a single list operand there was measured clean in
both forms.

Consequence for tests: assert list VALUES at the DEFAULT thread count, never with
`SET threads=1` (that is what hid this) and never by non-emptiness. Regression
coverage: `duckdb/tests/integration/test_fhir4_72_list_operand_determinism.py`
(shape invariant + 250 executions × 2 engines at default threads with exact
per-patient content). `test_fhir4_67_setops_over_list_define.py` keeps its
`SET threads=1` only for the row-order-sensitive `First`/`Last` assertions.

**The SAME hazard on the UNARY wrap, fixed in the MACRO (FHIR4-123, 2026-11-29).**
The FHIR4-72 hoist covers the list-BINARY lowerings it was wired into. It never
covered the unary `"Distinct"(<correlated list()>)` wrap that
`_dedup_query_result_list` emits for `Count(<query>)`, the Min/Max/Sum/Avg family
and Tail/Skip/Take/Length/SingletonFrom — and that wrap re-evaluated its argument
INSIDE the macro: `CQLListDistinctEq` dereferenced `lst` three times (null guard,
item side, `prev` side) and de-duplicates by POSITION (`prev_pos < pos`), so the
`prev` copy could be a PERMUTATION of the item copy and every element was compared
against a shuffled version of itself. Measured on one translated library
(patients p1={c1,c2,c3}, threads=32, same SQL, old body re-registered in
connection): `Count(...)` 22/200 wrong (python supplements), 17/200 (desktop
`register()`), 10/200 (no-Python) — answers 1 or 2 instead of 3, and
`(… X)[1]` returned NULL because the collapsed list was too short. Same SQL,
new body: 0/200 on all three.

The fix is the MACRO body, deliberately not a translator materialisation: a hoist
at the call sites we remember would leave `Except`/`Intersect` (built on
`CQLListDistinctEq`) and every future consumer exposed, and this macro is pure SQL
so one change reaches desktop AND the browser. The list now travels as a COLUMN
of the item side's derived table (`_cql_distinct_all`) and the `prev` scan unnests
that column, so ONE evaluation feeds both sides. RULE for macro authors: **a macro
may not assume that re-evaluating its argument yields the same value — bind it
once (a derived-table column) and reference the column.** `CQLListEqualEq`,
`CQLIndexOf` and `CQLListHasAllEq` still mention their operands repeatedly; they
are not reachable with a correlated-aggregate operand today (those CQL shapes
binder-fail on `array_length(VARCHAR)`/`list_concat`), so convert them the same
way before making those shapes reachable.

Referee: `duckdb/tests/integration/test_fhir4_123_list_distinct_single_eval.py`
(120 executions × 2 engines at DEFAULT threads, the `Count` and indexer cases plus
an `Except`/`Intersect` pin and the seven Distinct semantics), red at 58/240 and
13/240 on the old body. The regenerated
`web/cql-cleanroom/src/lib/cql-macros.ts` is part of the change (Step 0 T8 fails
on a macro edit without it); no C++/wasm rebuild is needed because the macro is
pure SQL.

DQM REFEREE (both suites, `--all-columns`, DuckDB default 32 threads, per
patient × per column): qi-core-2025 92,737 cells and us-core-2025 166,351 cells
give **0 content differences and 0 POPULATION-column differences** before vs
after; both suites stay 47/47 and 73/73 perfect. The exact-text diffs that do
appear (17 qi-core, 13 us-core) are ALL non-population list columns whose
elements are reordered — the SAME churn appears between two identical runs of
the pre-fix tree (23 qi-core, 61 us-core), so it is pre-existing run-to-run list
order, not this change. The new hoist fires ZERO times across the corpora (no
measure uses a list `=`/`intersect`/`except`/`includes` over an element-rows
define), which is why the SQL of 45+60 measures is byte-identical; the one
material SQL change is CMS136, where the shared `_register_value_cte` DEDUPES
identical value-CTE bodies (14 `_cse_` CTEs -> 7, 22.3 MB -> 12.0 MB) with
identical results.


<a id="CL165"></a>

## `within N unit of` is Time-aware (FHIR4-50)

The whole family (`within`, `properly within`, `starts/ends [properly] within`)
used to cast both operands through TIMESTAMP (`_temporal_utils.py::
_temporal_target_type` is hardcoded TIMESTAMP), so a CQL Time value — a
'T'-prefixed clock string — raised `ConversionException` at bind time, for the
plain form as well as the FHIR4-46 `properly` variant.
`_temporal_comparisons.py::_translate_within_time_offsets` now owns the Time
path and is selected by `_within_operand_is_time` when either operand is
statically Time (literals, `Time(...)`, `ToTime(...)`, `x as Time`,
declares whose `definition_meta.cql_type` is `Time`/`Interval<Time>`, interval
literals with Time bounds, or an already-inlined Time literal SQL value).
It composes EXISTING helpers — no new UDF, no new macro, no native rebuild:

    |A - B| <= Q  ->  cqlSameOrAfter(A, dateSubtractQuantity(B, Q))
                      and cqlSameOrBefore(A, dateAddQuantity(B, Q))
    |A - B| <  Q  ->  cqlAfter(A, dateSubtractQuantity(B, Q))
                      and cqlBefore(A, dateAddQuantity(B, Q))

Reference (cqframework cql-to-elm `Cql2ElmVisitor.visitWithinIntervalOperatorPhrase`):
`In(left, Interval(right - Q, right + Q))` with bounds CLOSED for the plain form
and OPEN for `properly within`; the reference's Time arithmetic is
`java.time.LocalTime.plus` (AddEvaluator), i.e. it WRAPS modulo midnight, while
`InEvaluator` does NOT wrap the interval. So bound pairs that cross midnight
answer FALSE for points outside the wrapped range
(`@T23:30 within 1 hour of @T00:15` -> FALSE, `@T21:00 within 3 hours of
@T23:00` -> FALSE). Keep both halves: wrapping arithmetic
(`dateAdd/SubtractQuantity`) plus a directional precision-aware compare
(`cqlSameOrAfter/cqlSameOrBefore/cqlAfter/cqlBefore`, all four in
`_PYTHON_PREFERRED_CPP_CONFLICTS`, so desktop Python is the authority and the
C++ mirror serves WASM — verified identical on Time). Do NOT lower this to
`intervalContains(intervalFromBounds(...))` or to a reference-date TIMESTAMP
trick: both change the midnight answers.

Boundaries that are deliberate:
- DAY-LEVEL units on Time (`within 3 days of`) stay NULL: CQL 1.5 §8.1/§8.15
  allow only hours/minutes/seconds/milliseconds for Time, so the offset bounds
  are unknown. The reference inherits `LocalTime.plus(3, DAYS)` (a silent
  no-op), an artifact of the Java type rather than spec semantics; in a
  population WHERE a NULL is already read as not-in-population.
- A bare `Interval within Q of point` is NOT a CQL signature (`In` takes a
  point; the interval spellings are `starts/ends within`). It keeps its
  historical TIMESTAMP lowering on both engines — the Time path must not
  swallow it, or the engines diverge (Python answers NULL for a malformed
  operand where C++ answers FALSE). Pinned by
  `test_within_time_operands_parity.py::
  test_cql_bare_interval_within_is_left_on_its_historical_lowering`.
- Dynamically-typed operands on BOTH sides (e.g. `O.valueTime within 3 hours of
  N.valueTime`) still take the TIMESTAMP path: no static Time signal exists.
  One statically-Time side is enough (`O.valueTime within 3 hours of @T12:00`
  works and is covered end-to-end).
- The Date/DateTime lowering is BYTE-IDENTICAL to the pre-fix SQL; the new
  test file pins the golden strings.

Sub-precision Time arithmetic (found through this card):
`dateAddQuantity`'s Time branch shifted and THEN formatted the result, so
`@T12:00 - 30 seconds` produced 'T11:59' on the Python authority while the C++
extension and the reference (`truncateValueToTargetPrecision`) answer 'T12:00'.
CQL §8.1/§8.15 truncate the QUANTITY to the input precision BEFORE the shift;
the branch now does that (and restates the amount in the input unit, so
`@T12:00:00 + 1500 milliseconds` is 'T12:00:01', not 'T12:00:00'). Pinned by
`test_datetime_part1_parity.py::
test_cql_datetime_part1_time_subprecision_quantity_truncation_parity`.


<a id="CL166"></a>

## FHIR4-79 — reciprocal per-volume units: a null is a RESULT, not a warning

`1 / microliter` is per-volume (`1/uL`); the value a measure can meet in real
data is the exact UCUM code `1/uL`, the FHIR `unit` display promoted to a code
by FHIRHelpers' `Coalesce(code, unit, '1')` (`1 / microliter`), and the JSON code
the engine itself normalizes a CQL literal to (`1/microliter`). All three now
convert on the desktop engine: `quantityConvert(5 '1/uL', '1/L')` = 5,000,000
per litre instead of NULL.

- **The C++ quantity layer answers NULL for every compound/reciprocal
  conversion** (it is a flat table: `to_base`/`from_base` need BOTH unit codes
  to share a table base unit; `mg/dL -> g/L` fails too). This is the
  CQL-03 HISTORIAN QA-004 deferred family. `quantityConvert`/`quantity_convert`
  therefore joined `_PYTHON_PREFERRED_CPP_CONFLICTS` (same doctrine and
  precedent as `ratioCompare`, `CanConvertQuantity`, `ConvertsToQuantity`): the
  pint-backed Python UDF is the desktop authority, the C++ implementation stays
  the WASM/no-Python surface until a native compound-unit converter exists.
  Do NOT "fix" a desktop NULL for a compound unit by rerouting only the
  browser — check this list first.
- **`quantityConvert` preserves the authored target unit code verbatim**
  (`_format_quantity_with_code`). Routing the pint result back through
  `_pint_to_ucum_unit` invents a spelling for units the reverse table does not
  name (pint renders `1/uL` as `1 / microliter`, so a round-trip returned code
  `1/microliter`) and diverges from the C++ implementation, which emits
  `target_unit` verbatim.
- **A conversion CQL defines as NULL must not be logged at WARNING.** CQL 1.5
  Appendix B §ConvertQuantity: "if the units are not comparable, the result is
  null". `DimensionalityError`/`UndefinedUnitError` are that null and now log
  at DEBUG; `ValueError` (malformed input) keeps the WARNING. Reason it
  matters: `fhir4ds/dedup/values.py` probes nine canonical targets per
  quantity, so an incommensurable unit (per-volume against mass/length/time)
  produced 9 WARNINGs per value — 13,758 lines in one fhir4px dedup run. A
  row-resilient UDF that logs its SPECIFIED nulls at WARNING makes a normal
  data shape look like a defect.
- Known gaps (measured, unchanged, both engines agree where noted):
  identical-unit comparison of the DISPLAY spelling stays NULL
  (`1 / microliter` vs itself — `microliter` is the UCUM *name*, not the code
  `uL`, and CQL §Equal nulls invalid units) while `1/uL` compares by value;
  CROSS-unit reciprocal comparison (`5 '1/uL' > 1 '1/L'`) answers TRUE in the
  Python authority and NULL natively (`units_compatible` cannot resolve a
  reciprocal) — flipping `quantityCompare` to Python is a much larger card
  because it is every Quantity measure's per-row comparison primitive.
  Tests: `fhir4ds/cql/duckdb/tests/integration/test_fhir4_79_reciprocal_units.py`.


<a id="CL167"></a>

## FHIR4-94 — a UDF registration is not dead until you check what the TRANSLATOR emits

`ConvertQuantity(argument Quantity, unit String)` is a spec function (CQL 1.5
Appendix B) and it was listed in the translator's `static_inline_functions`
set — i.e. KNOWN — but it had **no lowering**, so `_translate_function_ref`
fell through to raw pass-through and emitted the CQL spelling as a SQL
identifier. Neither engine registers that name (the implementation is
`quantityConvert` in both), so every `ConvertQuantity(...)` in real CQL died at
`CatalogException: Scalar Function with name convertquantity does not exist`.

How it got that way matters more than the fix. `ConvertQuantity` was once a
Python registration and was deleted as **dead** during the v0.0.14 WASM
campaign *because nothing seemed to emit it*. Something did — the pass-through.
**A registration can only be judged dead by looking at what the TRANSLATOR
emits**, never by looking for other registrations of the same name; a
pass-through makes any name "unused" right up until a user writes the CQL.

Fixed as a RENAME (`"convertquantity": "quantityConvert"` in
`_translate_function_ref`'s `_RENAMES`), deliberately, rather than by adding a
second registration: `quantityConvert` already exists in BOTH engines and is in
`_PYTHON_PREFERRED_CPP_CONFLICTS` (FHIR4-79), so one rename fixes the desktop
authority AND the WASM/no-Python surface with no C++ rebuild and no new public
name. `_function_return_type` now declares it `Quantity` — a converter with an
undeclared return type is how mistyping creeps in downstream.

**The re-route exposed a second defect and the fix owns it rather than
introducing it:** `quantityConvert` is registered with
`null_handling="special"`, so DuckDB passes NULLs straight through and a NULL
target unit reached `_ucum_to_pint_unit` and raised
`TypeError: argument of type 'NoneType' is not iterable` →
`InvalidInputException`. CQL says *"If the unit is not specified ... the result
is null"*, so both arguments are now guarded at the top of the UDF. When
re-routing CQL onto an existing UDF, check that UDF's null contract against the
calling operator's — a rename inherits every weakness of its target.

Referees worth knowing about: NO corpus measure (qi-core 2025, us-core 2025,
qi-core 2026) and NO vendored official CQL fixture mentions `ConvertQuantity`,
so both the 121-measure digest and the official conformance count are
**0-diff by construction** here. The real referees are the unit/translator trees
and `fhir4ds/cql/duckdb/tests/integration/test_fhir4_94_convert_quantity.py`
(which pins the SQL text, the values, the nulls, and the CQL-06 UCUM Julian
factors so a future re-route cannot silently re-implement them).


<a id="CL168"></a>

## FHIR4-99 — a declared element type the COLUMN contradicts is worse than no type

A `(null as List<T>)` definition stores the whole element list in its value
column. FHIR4-75 made the META right (`List<Integer>`, `stores_list_value`,
`PATIENT_SCALAR`) but the column was hard-coded `CAST(NULL AS VARCHAR[])` for
every `T`, so the declared type and the physical type disagreed:

    define "L": (null as List<Integer>)
    "L" -> SELECT _pt.patient_id, CAST(NULL AS VARCHAR[]) AS value ...

Every consumer that took one element and did arithmetic then added VARCHAR to a
number — `"L"[0] + 1` and `("L") N return N + 1` both died with
`Binder Error: No function matches '+(VARCHAR, INTEGER_LITERAL)'`. A
statically null list has no data to transport, so the only thing its column type
can carry is the element type the cast just declared; `_utils._list_element_sql_type`
now emits it (`INTEGER[]`, `BIGINT[]`, `BOOLEAN[]`, `DECIMAL(38,8)[]`) and
REUSES `_FOLD_ACCUMULATOR_SQL_TYPES` so the two answers cannot drift.

- **Element types transported as JSON TEXT deliberately keep `VARCHAR[]`**:
  `Quantity`, `Interval<T>`, `Concept`, `Any`, tuples, and String (whose text IS
  the representation). Their consumers already decode text, so giving them a
  native array type would change the TRANSPORT, not the type. Pinned in
  `test_fhir4_99_typed_null_list_element_type.py` precisely so "make it typed"
  cannot quietly become "make everything typed".
- **`_fold_list_start_sql` (`_utils.py`) is a DIFFERENT site and still anchors
  folds with `VARCHAR[]`.** That is load-bearing: the corpus's only typed-null
  list starts are `null as List<Interval<Date>>` in
  `CumulativeMedicationDuration` (CMS122/CMS1017/CMS832), an element type that
  stays JSON text anyway. Do not "unify" the two without re-running DQM.
- Shape asserted, not just value: `CAST(NULL AS VARCHAR[])` also answers NULL
  for `"L"[0]`, so a value-only assertion passes on the broken form.
- **Known sibling gap, carded separately (FHIR4-108; RESOLVED 2026-11-28), do not attribute it
  here:** `Sum(<stored-list define>)` with a **Quantity** element type lowers to
  a SQL row aggregate `SUM(TRY_CAST(<scalar subquery> AS DOUBLE))` instead of
  the `list_sum(list_transform(...))` path the Integer case takes, so it
  binder-fails on `GROUP BY patient_id` AND would answer NULL anyway (a Quantity
  does not `TRY_CAST` to DOUBLE). It reproduces with `({} as List<Quantity>)`,
  which this change never touches, so it is not a regression from FHIR4-99.


<a id="CL169"></a>

## FHIR4-83 — a fold accumulator's CQL type is its STARTING VALUE's type

`({1, 2, 3}) X aggregate R starting 0 'mg': R + 1 'mg'` answered NULL: the fold
bound the accumulator alias to `__fold.__acc` with NO CQL type, so the `+`
dispatch could not see that `R` is a Quantity and took the "the peer is a
Quantity, so this operand must be a temporal" branch — every step lowered to
`dateAddQuantity('{"value":0,"unit":"mg",…}', …)` and nulled.

- The accumulator alias (`add_alias(..., cql_type=<starting value's CQL type>)`)
  and each fold ELEMENT alias whose source is statically `Quantity` now carry
  their CQL type; `_is_cql_quantity_expr` consults `lookup_symbol(name).cql_type`
  for an Identifier (a Quantity-typed PARAMETER benefits too). The element alias
  is typed ONLY for a statically `Quantity` source: a resource element must keep
  its alias untyped (resource property navigation depends on it) and an unknown
  element type must stay unknown.
- Answers, dual-engine (`fhir4ds/cql/duckdb/tests/integration/
  test_fhir4_83_quantity_fold_starting_value.py`): `3 'mg'` for the referee;
  `3000 'mg'` for `({1 'g', 2 'g'}) X … R + X` (unit-aware cross-unit fold);
  the starting value for an empty source; NULL for incompatible units
  (`+ 1 'cm'`, CQL §Add); Date/Integer/Decimal/String/Boolean accumulator
  typing (FHIR4-76) unchanged; the fold body contains `quantity_add` and no
  `dateAddQuantity` (SQL-shape pin). `R + X` over INTEGER elements is still
  NULL — that is CQL-correct (the Integer promotes to unit `'1'`, which is
  incompatible with `'mg'`), not a regression.
- Quantities are transported as float JSON, so three `0.1 'mg'` steps answer
  `0.30000000000000004` and `= 0.3 'mg'` is false — the engine-wide Quantity
  transport doctrine, NOT a fold defect (plain `0.0 'mg' + 0.1 'mg' + 0.1 'mg'
  + 0.1 'mg'` answers identically).
- Corpus gate for this change: 121-measure population-SQL content diff
  (CTE-order-normalised digests, qi-core-2025 + us-core-2025) = 0; DQM 47/47 and
  74/74. MEASUREMENT NOTE: capture the digest with `PYTHONHASHSEED=0` on BOTH
  trees. CTE emission order is hash-seed dependent for at least two large
  measures (us-core CMS145, CMS506: identical SQL length, different CTE order
  across processes), and a hand-rolled `WITH`-member sort does not fully
  normalise them, so an unpinned corpus diff shows 2 phantom measures.


<a id="CL170"></a>

## A query define is typed by its RETURN, never its source (FHIR4-106, 2026-11-28)

`define "Q": ([Observation] O return O.id)` was typed `List<Observation>`. Two causes, both in
`type_map.infer_cql_type_compat`'s Query branch:

* **A silent fall-through.** When the return expression's type could not be computed the code
  dropped through to the "no return clause" branch, which reports the SOURCE's type. The source
  is a query's INPUT; the define's value is its OUTPUT. A return clause that exists but cannot be
  typed must yield `List<Any>` (or the bare singular form for a singular source), NEVER the
  source type.
* **Base elements were missing from the metadata.** `infer_fhir_property_type_str` answers for
  resource-SPECIFIC elements (`Observation.status` → String) but the loaded schema carries no
  base `Resource`/`DomainResource` elements, so `Observation.id` resolved to nothing — which is
  what triggered the fall-through. `_RESOURCE_BASE_ELEMENT_TYPES` now supplies `id`,
  `implicitRules` and `language` (all String subtypes). The complex base elements (`meta`,
  `text`, `contained`, `extension`, `modifierExtension`) are deliberately NOT guessed: an honest
  `List<Any>` beats an invented element type.

**The consequence is part of the fix, not a follow-up.** With the typing corrected, `Combine(Q,
',')` stopped being rejected at translate time and started RUNNING — and answered the FIRST id,
because `Combine` lowered its source through the generic definition lookup, which is
`(SELECT sub.value FROM "Q" … LIMIT 1)`, one row wearing a list's clothes. `Combine` now routes a
multi-row define through the same FHIR4-65 `_multi_row_define_list` gate `in`/`contains` use. A
typing fix that turns a loud rejection into a silent wrong answer is a regression with better
manners; check what the newly-allowed path ANSWERS before calling the typing fix done.


<a id="CL171"></a>

## A DEFINE's materialized list is evaluated ONCE (FHIR4-109)

A define denotes ONE value (CQL). The translator MATERIALIZES a multi-row
define's list **per consumer**, and `list()` over a CTE whose row order is
undefined — the retrieve CTE is `SELECT DISTINCT …` — is free to return a
different PERMUTATION at each evaluation site (DuckDB's order for a
hash-deduped source is thread-schedule dependent). Every list is a complete
permutation, `Count` is always right (length is invariant), and every
POSITIONAL consumer silently disagrees with its sibling:
`define "A": "Ids"[0]` and `define "B": "Ids"[0]` answered different elements
in 44 of 120 executions at the default thread count and 0 of 200 at
`threads=1`. FIVE consumers of one define emitted the same aggregate five
times.

The fix shares ONE evaluation (`OperatorsMixin._share_define_list`,
`expressions/_operators.py`): the list is evaluated once per patient into a
MATERIALIZED `_cse_deflist_<define>_<column>_<n>` value CTE and every consumer
reads a correlated lookup. It is NOT an `ORDER BY` inside the aggregate —
that is a stop-gap: it leaves the redundant re-evaluation (5x the work) and the
whole class open (`string_agg` reproduces the defect).

Load-bearing details:

- **The reuse key is the DEFINE (+ the column), not the scope.**
  `_register_value_cte` keys on `(scope_name, rendered_operand)`, and `"Ids"[0]`
  in `A`, in `B` and in `I0` are three scopes, so a per-scope CTE is never
  shared. Worse, `A` and `B` are separate CTEs.
- **Placement: register under EVERY consuming definition's scope with the SAME
  name.** The emission loop emits a let-CTE immediately before its owner and
  skips names already emitted (`seen_lower`), so whichever consumer is emitted
  FIRST carries the CTE and no reference can be a forward one — independent of
  the order definitions were translated in.
- **One mechanism, FOUR builders.** The per-patient list of an element-rows
  define was built independently by the list-operator path
  (`_lists._list_operator_full_list_source`), the aggregate path
  (`_functions._element_rows_define_list`), the resource-rows path
  (`_functions._definition_resource_rows_list`) and `First`/`Last` over a
  resource define (`_functions._translate_first_last_over_cte`, which now
  delegates to the resource-rows path). All four key on the define, so a
  `Count` and a `First` of the same define read ONE CTE.
- **ROW-scoped operands are REFUSED** (`_list_operand_is_hoistable`, the
  FHIR4-72 rule: every free alias root must be `_pt`). An aggregate written
  INSIDE a query correlates to the query alias (`… WHERE _lst_src.patient_id =
  C.patient_id`) and cannot bind under the value CTE's `FROM "_patients"`, so
  it keeps its inline evaluation. CMS117's two defines are aggregated that way
  and are deliberately NOT shared — do not "fix" them by relaxing the rule.
- **The definition-only path now emits value CTEs.** `translate_library_to_sql`
  never drained `_let_variable_ctes`, so a hoisted `_cse_…` reference dangled
  (`Catalog Error: Table with name _cse_deflist_… does not exist`). It now
  emits the `_cse_`-prefixed entries before their owner (and `_patients`
  before them; it used to append `_patients` after all definitions). Scoped to
  `_cse_` on purpose — the `_let_` promotion mechanism is a population-path
  concern.
- **A shape test is not a meaning test.** `IndexOf`'s rows-to-list coercion
  keys on `isinstance(source_arg, SQLSubquery)`; the shared list IS a subquery
  (a correlated lookup), so the coercion re-wrapped it into
  `list([the whole list])` and every `IndexOf` answered -1. It is now skipped
  explicitly when the gate fired (`_multi_row_list is not None`).

Tests: `duckdb/tests/integration/test_fhir4_109_define_is_one_value.py` (the
card's gate: two consumers agree, 0..n-1 index every element, and ONE
`list(_lst_src.value)` in the SQL) and
`test_fhir4_109_define_list_is_shared.py` (resource defines indexed twice,
`First`/`Last`, aggregate + list-operator sharing, and the row-scoped
refusal). `test_fhir4_72_list_operand_determinism.py`'s
`in`/`contains` pin was SUPERSEDED: those operators still carry ONE list
operand and still must not be double-hoisted, but that operand is now the
shared define CTE, not a per-consumer aggregate.

Measured (this tree, `threads=8`, 200 executions of one translated population
SQL, positive control = the same harness with the mechanism disabled):
element-rows define 66-96/200 disagreeing -> 0/200 and 5 aggregates -> 1;
resource define indexed 71-79/200 -> 0/200; `First`/`Last` over a resource
define 89-90/200 -> 0/200; aggregate + `First` sharing 6 -> 1. At
`threads=1` the control is 0/200 (the race needs parallel execution). Corpus:
121 measures translated with the mechanism ON and OFF in ONE process —
exactly ONE measure changes (us-core CMS136, +242 bytes, the same aggregate
moved into a CTE); qi-core-2025 47/47 and us-core-2025 74/74 at 100% with
per-patient/per-column equality on the changed measure.


<a id="CL172"></a>

## A bare-alias `return` over a LIST source is one row per ELEMENT (FHIR4-92)

`define Result: from ({3,1,2}) D return D` is a three-element CQL value. It
translated to a SCALAR CTE — `SELECT _pt.patient_id, (SELECT D FROM (SELECT
unnest([3,1,2]) AS D) AS _list) AS value` — and every multi-element list died at
execution with `More than one row returned by a subquery used as an expression`.
The tell was a contradiction the translator produced itself: shape
`PATIENT_SCALAR`, `cql_type List<Integer>`. The `return all D * 10` twin was
correct (`PATIENT_MULTI_VALUE`), so the defect was never "a nested query source"
— it was the bare-alias RETURN.

ROOT CAUSE (`inference.py::_infer_row_shape`, Query/return branch): a bare
`return <alias>` inherited the SOURCE EXPRESSION's shape, and a list source is
classified `PATIENT_SCALAR` (a list literal is one value per patient). But a
query source binds its alias to ONE ELEMENT at a time (CQL 1.5 §Query), so
`return <alias>` over a list source is one row per ELEMENT. The new
`_query_source_contributes_elements` distinguishes the two list source shapes a
scalar-typed expression can hide: a list LITERAL, and a define whose
`DefinitionMeta.stores_list_value` is set (CQL-18 doctrine — never from `List<`
typing or SQL text). `RESOURCE_ROWS` and `PATIENT_MULTI_VALUE` sources keep
their shape (`return <resource alias>` is the resource itself).

Consequence, and the reason `in`/`contains` moved too: once the define is an
element-rows define, its generic LIST translation can be a list that is built
around a `LIMIT 1` scalar lookup — one element wearing a list's clothes.
`_translate_in_op` / `_translate_contains_op` therefore run the FHIR4-65
`_multi_row_define_list` gate BEFORE `_is_list_operands`; the SQL-shape test
accepts that one-element list and short-circuited the gate, so
`2 in <{1,2,3}>` answered FALSE (it ERRORED before the shape fix, so the
regression would have been a silent wrong answer).

Element-rows LIST construction (`_lists._list_operator_full_list_source`) now
builds the list from the define's OWN BODY when that body reads no CTE
(`_utils._rows_come_from_a_cte`): such rows are patient-independent, so the
`_cse_deflist_…` shared-evaluation CTE (FHIR4-109) buys nothing and an
EXPRESSION-ONLY consumer cannot emit it — `translate_cql` returns bare
expressions with no WITH clause, so `Last(<literal-list query define>)` dangled
(`Catalog Error: Table with name _cse_deflist_… does not exist`). CTE-backed
bodies keep the CTE scan, which carries the per-patient correlation. NOT A BUG
(eventually): `'c1' in <retrieve-backed define>` still dangles on that surface —
identical at HEAD, because the FHIR4-109 CTE is the shared list by design.

RESOLVED by FHIR4-112 (2026-11-28): implicit `return` de-duplication now fires
for EVERY query-form definition. `_return_clause_is_distinct` asks
`_is_definition_root_query`, which answers the real question — *is this select
the one that materialises a DEFINE's value?* — in TWO places, because a define is
evaluated in two:

1. the definition root, through the parser's TRANSPARENT wrapper
   (`_is_transparent_query_wrapper`: a single-source `Query` with no clause of
   its own). The parser's wrapper for a `from`-led body is
   `Query(alias='', …)` whose sole source expression is the query carrying the
   `return`, so `root_ast is node` could never see it; the wrapper is descended
   exactly ONE level and only when it is transparent. The same test recognises
   the alias-only user spelling `( <query> ) X`. A wrapper with ANY clause of
   its own (where/sort/let/aggregate/with/return) is NOT transparent and keeps
   the suppression.
2. the body of ANY definition, because consumers INLINE a define's body instead
   of reading its CTE — `Count("<query define>")` re-translates the body into the
   aggregate's source, so the de-duplicated LENGTH is otherwise invisible (the
   CMS136 `Count(…) >= 2` shape). The inlined select is still the DEFINE's
   select, so the DISTINCT lands at a materialisation boundary either way.

WARNING — do not widen this to "any query". What stays suppressed is a query
that is an OPERAND: CMS56's
`exists( ( "THA" THAProcedure return THAProcedure.performed.toInterval() ) TotalHip
with … )` breaks if its inner select becomes DISTINCT (54/58, QI gate 46/47), and
it is nobody's definition body. `test_fhir4_112_return_dedup.py` pins both
halves. `return all` is untouched everywhere (`distinct=False` answers before the
root question is asked).

MEASURED blast radius: 121-measure population-SQL digest (CTE-order-normalised,
`PYTHONHASHSEED=0`) — 2 of 121 measures changed, both CMS1017 (+18 bytes: two
`SELECT DISTINCT` insertions), because only 2 defines per corpus are a
SINGLE-source `from`-led query with a plain `return`. The other 43 (qi-core) / 56
(us-core) `from`-led plain-`return` defines are multi-source, where the parser
LIFTS the clauses onto the outer query — they were already the definition root
and already de-duplicated. CMS56/CMS136/CMS506/CMS190 population SQL is
byte-identical. DQM qi-core-2025 47/47 and us-core-2025 74/74, 33,907 result
cells with ZERO content changes.

A DEFINITION-BODY query with a duplicate-bearing projection now returns FEWER
elements, so consumers that COUNT or SUM it change: `define Nums:
([Condition] C return 1) X` is `[1]`, not `[1,1,1]`, and `Sum("Nums")` is 1 —
which is the spec answer, and `test_fhir4_70`'s pinned 3 was updated with a
distinct-valued control (`NumsDistinct`) so the list-completeness claim it exists
for survives. DOCUMENTED BOUNDARY (pinned `xfail(strict=False)`): a query written
INLINE as a function argument (`Count(from ({3,1,3,2}) D return D)`) is not a
definition body and still counts its duplicates — the spec answer there is 3, and
fixing it would put DISTINCT on an inner query select, i.e. the CMS56 shape.

Tests: `duckdb/tests/integration/test_fhir4_112_return_dedup.py` (values, the
`Count(…) >= 2` predicate, the emitted-DISTINCT shape, and the two suppression
pins) plus the FHIR4-92 `xfail` it turns green.

Tests: `duckdb/tests/integration/test_fhir4_92_scalar_query_source.py`
(multiset assertions only — a multi-row define's list is materialised per
consumer and its ORDER is not a contract, FHIR4-109). Referees: 510-test
`-k "fhir4_ or list or query or aggregate"` selection, `cql/tests/unit` +
`cql/tests/translator` (2286), `dqm/tests` (277), DQM qi-core-2025 47/47 and
us-core-2025 74/74, and the 121-measure population-SQL digest diff (0 diffs,
`PYTHONHASHSEED=0`, CTE-order-normalised). MEASUREMENT NOTE: the corpus digest
is VACUOUS here — instrumenting `_query_source_contributes_elements` over all
121 measures shows 10 consultations and ZERO True answers (CMS1218, CMS832), so
no measure takes this path; the digest proves "nothing else moved", not coverage.


<a id="CL173"></a>

## FHIR4-113(ii) — a precomputed column answers only the paths it OWNS (2026-11-29)

`ColumnRegistry.lookup` compared `ColumnInfo.fhirpath == fhirpath` while
`cte_builder` stored `fhirpath=", ".join(col_def.paths)`, so a column built from
more than one path could never be found and navigation fell back to an inline
`fhirpath_text`. Two halves fix it, and the SECOND is what makes the first
sound:

1. `ColumnInfo.paths: tuple[str, ...]` + `ColumnInfo.answers()`; `lookup` and
   the three `retrieve_optimizer` path-matching sites now use it. The
   `(self.fhirpath,)` fallback keeps any `ColumnInfo` built without `paths`
   (older constructions, tests) behaving exactly as before.
2. `column_generation._sanctioned_paths_for_column` keeps a path out of a
   column's group unless `fhir_schema._type_config["column_to_fhir_paths"]`
   authorises it for that name (with `[x]` as a choice wildcard).

WHY (2) IS LOAD-BEARING — the ticket's stated cause was wrong, and acting on it
would have shipped a wrong-value bug. Multi-path groups are NOT choice arms:
choice arms map to DISTINCT column names (`valueQuantity` -> `value_quantity`,
`effectiveDateTime` -> `effective_date`), so no genuine alternative-selector
multi-path column exists. They are LAST-SEGMENT COLLISIONS from
`property_to_column_name` (which reduces a path to its last segment):
`gender` and `contact.gender` both become `gender`; `code` and `component.code`
both become `code`. `is_valid_precomputed_column` cannot see this — it validates
the column NAME for the resource type, not whether a PATH belongs to that name —
so the writer COALESCEd unrelated elements into one column:

    COALESCE(fhirpath_text(r,'contact.gender'), fhirpath_text(r,'gender'))

For a patient whose contact has a different gender that column returns the
CONTACT's (measured: `male` where `gender` is `female`). Eight such groups exist
across the R20 schema (Condition.code, Coverage.type, Encounter.status,
Encounter.type, MedicationDispense.type, Observation.code, Patient.gender,
Task.type). Ticket-suggested membership matching alone would have served all
eight from these columns. After (2) `gender` becomes a truthful single-path
column, so it is REACHABLE — the emitted SQL is `P.gender` instead of
`fhirpath_text(P.resource, 'gender')` — and it serves the patient's own gender.

The single-path case was always correct and is the reason the collision stayed
invisible: `lookup`'s equality test never matched the joined string, so the
fallback produced the right answer at the cost of the column's work. A corpus
digest therefore cannot distinguish "column unused" from "column correct".
Pins: `fhir4ds/cql/tests/unit/test_column_registry_multipath_fhir4_113.py`
(6 tests; 5 of them fail on the pre-fix tree, including the value assertion that
serves `male` instead of `female` there).


<a id="CL174"></a>

## Match-grade vocabulary — one source of truth (QA it19 QA-19-001, v0.0.28)

The published `match-grade` vocabulary was stale in three surfaces while the
engine emitted five grades, so a consumer filtering auto-coded Codings by the
documented list dropped `exact` (rank 0, the STRONGEST), `possible` and
`broader`. The CODE was right; the docs (and a hard-coded copy of the rank map)
were wrong. Two distinct layers were being conflated:

- **Emitted grades** (medterm4ds `services/extraction.py::_GRADE_ORDER`):
  `certain`/`exact` (both rank 0), `probable` (1), `possible` (2), `broader` (3).
- **Accepted-on-read legacy aliases** (pre-medterm4ds-0.0.9 cache rows):
  `ambiguous` → ranks as `possible`, `no-match` → ranks as `broader`. No
  in-tree producer emits either; `ambiguous` is additionally the "endpoint
  reported no grade" sentinel (`UNRANKED_MATCH_GRADE`, also the
  `SearchResult.match_grade` default).

`fhir4ds/cql/terminology/types.py` now owns the vocabulary
(`MATCH_GRADES`, `MATCH_GRADE_RANK`, `MATCH_GRADE_ALIASES`,
`UNRANKED_MATCH_GRADE`, `match_grade_rank()`), and BOTH consumers derive from it:
`auto_coder._MATCH_GRADE_ORDER` (threshold table; `_VALID_MATCH_GRADES` is its
keys) and `notes_pipeline`'s `grade_rank`. Do not reintroduce a literal copy —
the drifted copy is what made the docs lie. Guards:
`fhir4ds/cql/tests/unit/terminology/test_match_grade_vocabulary.py` (rank map vs
the transcribed medterm4ds order, alias mapping, config acceptance, AND a doc
assertion that `web/website/docs/user-guide/terminology/autocoding.md` lists
every emitted grade and never presents an alias as emitted). When the emitted
vocabulary changes upstream, update `MATCH_GRADE_RANK` and the doc together;
the test fails otherwise.

### Patient cohort filters on shared retrieves

A shared resource-type CTE can apply the explicit cohort before terminology
evaluation when the main and included libraries use Patient-context
retrieves. Mixed contexts and related-context retrieves keep the original
scan scope. Keep subjectless resources available and leave direct reference
lookups on the original source. Recheck both fixture suites when expanding
this eligibility.

### Forward definition shapes in population SQL

First and Last preserve the selected query element's physical column,
including the implicit return of a retrieved resource. Promoted function
bodies need the CQL definition AST index before retrieve lowering. Preserve
authored lowering order. Dependency-order lowering changed CMS136 results
even after a metadata pass. The conformance runner's preliminary pass
collects definition metadata without building or rewriting retrieve SQL.

### Single-pass CTE rendering and lateral candidate keys

Materialization analysis and SQL emission share one rendering of each
CTE body. The lateral pass caches candidate identity only during
collection in one SELECT. Keep scope validation and the SQL equality
check used by substitution, since nested scopes and shared AST nodes
can be rewritten between passes.

### CTE reachability for explicit projections

Prune after definition and output validation, before final SQL property and
lateral passes. Follow transitive SQL references including identifiers carried
in raw fragments. Audit output and unresolved aggregate-fold markers keep
the complete CTE list because they can add dependencies during emission.


<a id="CL175"></a>

## Ingestion parity — one reference grammar, one patient (v0.0.29 D6)

`_extract_patient_ref` and `FileSystemSource._raw_fhir_patient_ref_sql` implement the same
doctrine by two mechanisms, so they drift unless a test holds them together. `QA-D06-001`
(v0.0.29) found they had: the loader split the reference on `/` and DROPPED empty segments, so
`Patient/p1/`, `/Patient/p1`, `Patient//p1` and `urn:uuid:` all attributed a patient while the
adapter's anchored regexes answered NULL — and a list-form `patient: [Patient/p2/, Patient/p3]`
picked p2 through the loader and p3 through the adapter. FHIR R4 `references.html` §2.3.0.2
publishes the grammar (one type segment, one id, optional `/_history/{vid}`; NO empty segment,
NO trailing slash), so the LOADER was wrong and was tightened, never the adapter.
`_patient_id_from_reference` now matches exactly
`^Patient/([^/]+)(/_history/[^/]+)?$`, `^https?://.*/Patient/([^/]+)(/_history/[^/]+)?$` and
`^urn:uuid:(.+)$`, and the candidate loop CONTINUES past a reference that names nobody (which
is what makes the list form pick the same entry as the adapter). Pinned by
`tests/unit/test_qa_v0029_d06_ingestion_parity.py`, which asserts ONE expected answer per
reference form through BOTH modes. Keep mongo/hapi in the same table when touching them (they
are stricter — typed relative/absolute only).

Two more loader boundaries from the same sweep: `load_ndjson` now wraps a decode failure as
`Invalid FHIR JSON in <path>: the file is not valid UTF-8 (...)` (`_decoded_lines`), because a
raw `UnicodeDecodeError` named no file, and a decode failure cannot be skipped line-by-line —
the reader is dead, so it raises in strict and non-strict mode alike; and `load_bundle`
validates `Bundle.entry`'s SHAPE before the falsy collapse, so `entry: {}` / `""` / `0` /
`false` is a `TypeError` like its truthy twin instead of a silent 0-row load (`entry: null`
and an absent `entry` remain legal empty bundles, 0..*).


<a id="CL176"></a>

## A QUOTED identifier is a library definition; an alias shadows only the UNQUOTED spelling (REV-009, v0.0.29)

CQL 1.5.3 §Queries / §Lexical: a query's `<alias>` is an unquoted identifier, and a
double-quoted identifier names a LIBRARY-level definition. So a define and an alias may share a
spelling and the two references stay apart:

    define "Obs": [Observation]
    define "Q": (from [Encounter] Obs return all Count("Obs"))   -- the DEFINE (2 per patient)
    define "R": (from [Encounter] Obs return all Obs.id)         -- the ALIAS  (the Encounter id)

`6ed9e64f0ee` (the QA-D08-002 aggregate-accumulator fix) put `and not is_alias(name)` in front
of the promote-to-CTE lookup without consulting `Identifier.quoted`, so the QUOTED reference was
captured by the alias and lowered to `COUNT(Obs.resource)` — a silent wrong count, no error.
`aggregate Result starting 0: Result + X` (unquoted, the fix) must stay 6 with `define "Result":
99` in scope, while `"Result"` in that body is the define (102). The rule lives in ONE predicate,
`expressions/_utils.py::identifier_binds_a_query_alias`, applied at every binding site in
`_core._translate_identifier` (the four definition-inlining gates, the promotion guard, the
alias branch, and the `lookup_symbol` alias-symbol guard) plus the FHIR4-63 aggregate gate in
`_functions.py`. A quoted identifier falls through to the library-definition lowering instead of
`symbol = None`, so any NEW "is this a lexical alias?" test must use the predicate rather than
`context.is_alias(name)`. Pinned by `tests/unit/test_rev009_quoted_definition_reference.py`.


<a id="CL177"></a>

## A missing string CELL is `nan` under duckdb 2.0 + pandas 3, not `None` (v0.0.29 CI)

`duckdb.connect().execute(sql).df()` marks a SQL NULL differently per generation: under
duckdb 1.5.x + pandas 1/2 a string column is `object` dtype whose missing marker is `None`;
under duckdb 2.0 + pandas 3 the same column is inferred to pandas' new `str` dtype whose
missing marker is `float('nan')`. The SQL answer never moved — `str(nan)` is `'nan'` and
`bool(nan)` is `True`, so only the Python-side reading did. Test assertions must therefore ask
"is this cell ABSENT" rather than compare it with `None`:
`fhir4ds/cql/duckdb/tests/integration/cell_absence.py::cell_is_absent` (a `pd.isna` test that
treats structured cells as values), the same predicate the product uses for the same reason —
`fhir4ds/dqm/evaluator.py::_cell_is_absent` (v0.0.29 QA-D09-004, the stratifier fix). Fixtures
that build a per-patient expectation table keep `None` for the absent cell and normalize the
projected column through the helper; do not blanket-rewrite every `None` in a test file — a
`None` that is a parameter, a sentinel, or a `fetchone()`/`fetchall()` result is correct as
written (`fetchone` is not dtype-inferred, so only pandas frames have this hazard).


<a id="CL178"></a>

## FHIR4-135 — cql-tests pin refresh past 79139fc (2026-12-10)

The card said "refresh the pin past upstream #183/#184". Upstream had other
plans: **#183 and #184 are still OPEN**, while **12 other PRs merged**
(#159, #166, #187, #189, #191, #195, #196, #197, #198, #201, #204, #205), taking
the gate corpus from 2,043 to **2,230** cells. Refreshing was therefore not a
rubber stamp — it exposed 8 defects, 5 of which had nothing to do with #183/#184.

**Pin bookkeeping.** `79139fcc69e16dc4e8a4546e608889f4fee61961` (2026-12-09) in
ALL THREE places that must agree: the vendored files, `corpus_manifest.json`
(pin/date/subject/`xml_file_count` 16/`test_count` 2230) and
`official/CQL_TESTS_README.md`. A refreshed corpus is a **1:1 rsync of the 20
tracked upstream files** (`--exclude .git --exclude .github`); the count in the
manifest is what the GATE collects, i.e. parsed `<test>` elements only —
`grep '<test name='` over-counts by 12 here because fixtures inside XML comments
are not tests. `test_cql_corpus_gate_integrity::
test_corpus_manifest_is_the_single_source_of_truth` now asserts the collected
count, so a stale `test_count` fails instead of quietly moving the denominator.

**Gate**: 2,218/2,230 at the refresh (all 12 failures mislabelled "pre-2.0"),
**2,226/2,230** after the four fixes below. The remaining 4 are upstream-open and
must NOT be "fixed" locally: `DateTimeDurationBetweenUncertainInterval` and
`TimeDurationBetweenHourDiffPrecision2` (oracle corrected only in open #183) and
`TimeProperContainsNull` / `TimeProperInNull` (capped at 1.5.2 only by open #184).

**The `versionTo` pairing trap, and the rule that replaces it.** The gate treated
a `versionTo < 2.0` pin as superseded only when a sibling asserted the same
expression with `version` starting `2.0`. The corpus declares "this pin is
replaced" in TWO spellings, and the second one was invisible:

| pairing | upstream | old gate |
|---|---|---|
| `versionTo="1.5.3"` + `version="2.0"` | #187 successor/predecessor | superseded |
| `versionTo="1.5.2"` + `version="1.5.3"` | #184 Time ms-null | **kept running and failing** |

`_version_tuple()` + a "later pin" comparison replace the string test: a cap is
superseded by a sibling asserting the byte-identical expression at any STRICTLY
LATER version. Measured behaviour-neutral on this pin (the 6 superable cells are
all the `2.0` spelling, the 7th has no sibling), and pinned by
`test_cql_corpus_gate_integrity::test_version_to_cap_is_superseded_by_any_later_pin`
+ `::test_a_cap_at_or_above_2_0_is_never_superseded_by_a_later_pin` (which also
pin the two negatives: a cap whose replacement asserts a DIFFERENT expression,
and a cap with no sibling, both keep running).

**What the 8 defects were, and the doctrine each left behind.**

1. **An AUTHORED untyped `null ~ null` must EVALUATE** (`EquivUntypedNullNull`
   -> true, `NotEquivalentNullNull` -> false, from merged #189). WP-53 had made
   it a static `TranslationError` because the fixtures then said
   `invalid="semantic"`. §9.6 defines the answer ("or if they are both null; and
   false otherwise") with no `T` needed, so the rejection was rejecting a correct
   answer. The TUPLE half of WP-53 stands and is still pinned; only the null half
   was removed (`_validate_equivalence_signature`). LESSON: WP-53 was right to
   reject calls the corpus declared invalid, but a fixture's `invalid=` marker is
   a CLAIM about the spec, not the spec — when upstream withdraws the claim, the
   rejection has to go with it.

2. **Quantity arithmetic is exact at the CQL Decimal scale.** `0.1 'mg' + 0.2
   'mg'` summed the binary64 pair -> `0.30000000000000004`, so
   `= 0.3 'mg'` was FALSE. Both engines fixed (see the commit for the
   Python-Decimal / C++-scale-8 split and why). DOCTRINE: a Quantity's `value` is
   a `Decimal` (§Types/Quantity), so any quantity arithmetic that transits
   binary64 must be brought back to the implementation scale (8) before it is
   compared or rendered. `quantityMultiply` / `quantityDivide` still render raw
   binary64 — same family, deliberately NOT widened here (they need a scale
   decision per operator, and a product legitimately exceeds 8 fractional
   digits), and that is the next card if a fixture asserts it.

3. **`ToChars` now exists** (3 cells). It is NOT in any published CQL reference —
   checked CQL 1.5.3/2019May, the current 2.0 R2 and build.fhir.org — but merged
   #201 added three fixtures (version 1.5) from the cqframework engine's own copy
   of the suite, so the reference engine has it and the corpus asserts it. It is
   implemented as a SQL MACRO in `duckdb/macros/conversion.py` (so the browser
   gets it from the generated `cql-macros.ts` with no C++ work), returns
   `List<String>`, and is declared in `_function_return_type` + registered in
   `_is_list_returning_sql` so list consumers see a LIST, not a row aggregate.
   DOCTRINE: the characters must come from a POSITION, never from a set —
   `'aab'` -> `{'a','a','b'}`, and `|`/union or any distinct path would destroy
   exactly the content the operator is about. The string is bound ONCE into a
   derived table (FHIR4-123) and the builtins are `system.`-qualified because
   this connection registers CQL macros named `Length`/`Substring`.

4. **A closed boundary point IS properly included** (2 cells) — see the
   AMUX-168 section above; the reference engine still disagrees and that is
   tracked upstream as cqframework/clinical_quality_language#1854.

**The upstream-pending ledger (`run_cql.py::UPSTREAM_PENDING_FIXTURES`, 2026-12-10).**
A cell whose FIXTURE upstream is still correcting — where the engine already
answers the corrected value — is not an engine failure and must not be counted as
one, but it also must not become a skip list. The ledger therefore answers four
questions, and any wrong answer FAILS the gate: a listed cell that starts passing
(the fix landed: delete the entry), a listed cell missing from its file (renamed
or dropped), an expired `UPSTREAM_PENDING_EXPIRY` (the claim needs
re-verification), and an entry whose fixture is not pre-2.0 (that would be OUR
2.0 disagreement wearing an upstream excuse — the test
`test_the_shipped_ledger_names_only_cells_the_corpus_still_asserts` enforces it).
The cell still records `passed: false` plus `pending_upstream: "<PR>"`, so nothing
claims it passed; `run_all.get_summary` drops those marked cells from BOTH sides
of the master total. DO NOT solve this class with `pytest.skip`, an XML edit, or a
"known failures" list keyed by test name: the first two shrink or falsify the
denominator and the third rots silently. The ledger is scoped to the files a run
reads, so a slice run is unaffected. Model:
`fhir4ds/operations/tests/wasm_parity/known_gaps.json`.

**The list-order seam (CQL ordered vs FHIRPath unordered) — a DOCTRINE, not a bug.**
CQL §9.3 Equal and §9.6 Equivalent both say "for each element in the lists, **in
order**", so BOTH of CQL's list comparisons are order-sensitive. FHIRPath `=`
compares collections in order but FHIRPath `~` is ORDER-INDEPENDENT. The two
engines therefore answer the same question differently, and both are right:

    CQL       {'a','b'} ~ {'b','a'}                    -> false
    FHIRPath  ('a'.combine('b')) ~ ('b'.combine('a'))  -> true

They are implemented twice ON PURPOSE — CQL in `duckdb/macros/list.py`
(`CQLListEqualEq` / `CQLListEquivalentEq` join on `generate_subscripts(...)
USING (_cql_*_pos)`, i.e. positional) and FHIRPath in its own engine. NEVER
"unify" them: routing CQL at a FHIRPath evaluator would silently make CQL `~`
order-independent, and routing FHIRPath at the CQL macro would break the
forthcoming FHIRPath spec alignment. The guard is
`duckdb/tests/integration/test_list_order_semantics_fhir4_135.py`, which pins the
three legitimate CQL lowerings (a static literal FOLDS element-wise, a define
alias uses `CQLListEquivalentEq`, a dynamic FHIR navigation passes
`from_json(fhirpath(...))` INTO that macro), asserts no comparison is ever
delegated to a FHIRPath predicate, and pins both languages' answers so the
FHIRPath change has one place to land. When FHIRPath aligns with CQL, edit the
FHIRPath half of that file and leave the CQL half alone.


<a id="CL179"></a>

## CQL Artifact Distribution (FHIR4-139) — doctrine

FDD: `fhir4ds-private/docs/architecture/plans/FEATURE_CQL_ARTIFACT_DISTRIBUTION.md`.
`fhir4ds/cql/artifacts/` resolves a FHIR package's dependency closure **and** the
CQL `include` graph inside it, pins it content-addressed, plugs into the
translator seam, and reports terminology readiness. fhir4ds is NOT a registry.

- **Layering is enforced, not documented.** `types`, `errors`, `feed`, `closure`,
  `lock`, `readiness` are PURE (no network, no disk, no clock);
  `transport`/`store`/`registry`/`resolve`/`loader`/`publisher`/`resources` do the
  I/O. `fhir4ds/cql/tests/unit/test_artifacts_import_isolation.py` AST-scans the six
  domain modules for forbidden imports and for `open`/write/clock calls, and pins
  the module split. Adding a domain module means asserting it is pure.
- **Resolution key is `(canonical url, version)` across the WHOLE closure** — never
  package id, never name, never "nearest version". E13 is why: `hl7.fhir.uv.cql`
  ships `FHIRHelpers` at 4.0.1 while `ELMExample` declares `|2.0.0`, which is the
  exact shape where a name-based fallback silently SUCCEEDS and is wrong.
- **Identical bytes in two packages are not an ambiguity**; differing bytes at the
  same `(url, version)` are `ArtifactAmbiguityError`. There is deliberately NO
  "prefer the declaring package" rule — the key cannot see package ids.
- **A versionless edge resolves iff its url is unambiguous** and is reported as an
  ambiguity when two versions exist. An absent constraint is not a version
  fallback. (Measured: `FHIRCommonTests` declares `…/Library/FHIRCommon` with no
  version.)
- **Declared `relatedArtifact[type=depends-on]` edges are PRIMARY; the CQL/ELM
  `include` graph is the FALLBACK** for a library that declares nothing (the F-9
  correction — the graph IS declared). Derived includes resolve by path **and by
  short name**, mirroring `_load_required_library` (`include_handler.py:45-48`).
- **An unparseable `text/cql` makes the node OPAQUE, not a leaf.** Classification
  and edge extraction are one pass (`_read_source`); a library whose payload does
  not parse routes to the existing `unresolved_opaque_required` diagnostic. Keying
  on the content TYPE instead let its edges vanish silently and made an edge
  targeting it look resolved (REV-139-001).
- **`Library.type` is a CodeableConcept in R4** — read the coding's `code`.
  `hl7.fhir.uv.cql` 2.0.0 emits `{"coding":[{"code":"model-definition"}]}`; `str()`
  on it made every ModelInfo look like a broken logic library (found by running
  real content, not fixtures).
- **FHIR's own code systems have no resource segment**: `hl7.org/fhir/<code>`
  (`observation-status`, `request-intent`) and the `…/fhir/sid/` tree
  (`icd-10-cm`) are CodeSystems, not unclassified edges.
- **The digest covers the IDENTITY projection only.** `provenance` (tarball_url,
  source, feed, generated_at, compile verdicts) is outside it by construction, so
  two origins and two `PYTHONHASHSEED` values produce the same digest.
  `identity.valuesets` holds VALUE-SET canonicals only; code systems stay in the
  graph for readiness. No codes, no expansions (INV-7).
- **`changed` is not `mismatch`.** `changed` = upstream republished these bytes
  (E4's double-published `-snapshot`); `mismatch` = this file is not what it
  claims; `missing` = absent from the store. Verification is integrity, NOT
  authenticity: the lock says "these are the bytes I resolved", first resolution is
  trust-on-first-use, and feed signing keys are recorded but never verified.
- **Offline is a sequencing guarantee.** The pre-flight diffs the lock's digests
  against the store BEFORE any fetch, lists every missing one, and asserts a
  transport call count of zero; `offline=True` never constructs a network
  transport. Materialisation is atomic (`os.replace`), so a failed resolve leaves
  nothing that a later command could read as complete.
- **A publish must be byte-reproducible.** `tarfile`'s `w:gz` stamps the gzip
  header with the current time, so `publisher.write_tarball` builds a normalised
  tar (uid/gid/mtime zeroed, members sorted) and compresses with `mtime=0`. Without
  it, publish-then-pin is meaningless because every rebuild changes the digest.
- **`extractall(filter=...)` only exists from 3.10.12/3.11.4.** `store._extract_all`
  tries the filtered call and falls back to the unfiltered one over the same
  member validation (absolute paths, `..`, links rejected before extraction).
- **Readiness precedence**: a value set the package SHIPS is `resolved` even when
  its canonical is licensed (the consumer has the content); a gated canonical no
  package ships is `access_gated` (a fact, not a failure — `gated_terminology_patterns.json`
  is DATA and is loaded lazily); `example.org` value sets a package genuinely does
  not ship are `missing`, which is the report doing its job.
- **CORRECTION to FDD §10.4 (measured, not matched):** the criterion predicts
  "exactly one" dangling edge in `hl7.fhir.uv.cql#2.0.0`. The published package has
  THREE (both `ELMExample` and `module-example` declare the stale
  `FHIRHelpers|2.0.0`, and `module-example` also reaches a QICore ModelInfo owned by
  another package). Reporting three is correct; do not tune the walker to the doc.

### Population relationship bindings and requested definitions

- A relationship predicate may share interval starts in the conjunction that
  already evaluates both starts. Keep the binding inside that predicate and
  leave surrounding alternatives in place. Use a positional row for DuckDB
  lambda bindings, and keep table captures and subqueries out of the lambda
  body. CMS156 exposed binding and scope errors on DuckDB 1.5.6 when the
  binding covered the entire branch.
- For explicit population outputs, run early reachability after translating
  and validating the definitions. Include tracked references, included CTEs,
  generated lets and their owners, and function-promotion prerequisites.
  Audit, all-column, name-collision, and unresolved aggregate-fold paths retain
  the existing wrapping boundary. The CMS1017 regression exercises forward
  references and the independent risk-variable definitions.

### Repeated array reads in sorted fold inputs

Project repeated direct FHIRPath array decoding in the fold's existing
resource-row query, before fold SQL is serialized. Keep singleton cardinality
checks and other consumers inside their original conditions. The projection
applies to plain row sources with a simple literal path and the existing
interval sort projection. Nested queries and lambda bodies keep their own
scope. CMS136 exercises the nine medication folds, and
`test_sorted_tuple_fold_projection.py` pins both reached and skipped
singleton errors.

### Singleton cardinality for list values

The list-value lowering emits one cardinality comparison for overflow and
uses `LIST_EXTRACT(list, 1)` for the ordinary result. DuckDB returns NULL
for null or empty lists and preserves the element type. The error stays
inside the original expression's conditions. Query-produced row sets keep
their separate patient-correlated path.

### Derived alias repair eligibility

Only scan a derived SELECT's scope for replacements when its alias appears
on a potentially precomputed column. Include interval `_start` and `_end`
references. Cache structural candidates for one repair pass, and keep
shadowing and the actual rewrite in the existing scope-aware walker.

### Alias discovery over shared SQL expressions

The retrieve optimizer's initial map uses the last declaration of each
alias in traversal order. Reverse that order for discovery so the first
binding found is definitive and shared AST nodes can be visited once.
The subsequent SELECT-level mappings still handle local visibility.

### Sharing expression copies during fold marker substitution

The fold marker pass still walks every kind of SQL node and preserves marker
registration order. Scope the copy cache to one input tree. Share copied
subtrees that contain no SELECT, and copy each SELECT occurrence along with
its ancestors because patient correlation can edit one occurrence later.
The copied tree must preserve all clauses and leave the input tree intact.

### Shared scalar trees in lateral scope traversal

The lateral deduplication walk records subtrees in which it found no nested
query scope. Keep this cache local to one CTE and record absence during the
same walk that visits nested SELECTs. Use the established alias visibility
and visit order for every subtree that can contain a scope. The later
scope-repair pass can modify the tree, so start fresh for the next CTE.


<a id="CL180"></a>

## IndexOf over a query is per-patient and order-unsafe to assert (AMUX-282b)

`IndexOf` is in the retrieve-shaped list-operator family (`_translate_function_ref`):
an authored inline query as its first argument is materialized as the CORRELATED
per-patient element list, never the corpus-wide one. IndexOf is order-dependent and an
unsorted retrieve has no defined element order — tests assert only order-independent
needles (an absent element, or a patient whose list is a singleton).



<a id="CL181"></a>

## A cql-tests pin refresh is a gate audit, not a copy (2026-12-30, `915af70`)

The pin `79139fc` → `915af70` (61 commits, 2,230 → **2,479** cells, 16 → 18 files)
read 2,459/2,479 on the first run. Twenty cells in seven groups; every one was a
root-cause fix, none a fixture edit.

**The corpus can change SHAPE, not just size.** `CqlOverloadMatching.xml` scores each
test through a `<library>` child and `<output name="…">`, not an `<expression>`.
`run_cql.py::test_expression` read only `ns:expression`, so the gate answered "No
expression found" for all seven cells *before the engine was asked* — a harness blind
spot that would have hidden whatever the engine does with overloads. The item under
test is now read from either element (`testSchema.xsd` makes them exclusive);
`<capability code="…"/>` is recorded on the cell and in the report and is never a
skip (the reference runner types it and nothing reads it). `iter_corpus_tests` and the
WASM parity reader (`wasm_parity/evaluators/cql.py`) move together.

**Engine rules the new cells fixed (both engines, each with a parity test):**

| rule | citation |
|---|---|
| a provable tie on implicit-conversion count is a `TranslationError` at every value-lowering call site; dependency analysis / type mapping / the nested inliner stay non-strict | Developer's Guide §Function Resolution, Table 9-E (Integer→Long and →Decimal rank equally) |
| `start of` / `end of` on a null boundary return the §Start/§End uncertainty interval (closed; extremum from the point type), not `null` | CQL 2.0 §Interval Operators |
| `expand` over a Time interval: a step that leaves the day contributes nothing; a contribution is `[start, start + per − one per-unit]` | CQL §Expand |
| `days` / `weeks between` read the written wall clock; offsets normalise only for hours and finer | CQL §Duration Between |
| the seconds-as-`.000` comparison rule applies to DateTime in §Included In, §Overlaps AND §Meets After (it was Time-only) — the sentence is repeated at 22 sites | CQL 1.4 interval operators |
| `meets` / `meets before` / `meets after` evaluate Start/End as ranges for open-null operands: `false` when no pair can meet, `true` when all must, else `null` | CQL §Meets |

**Python-verified is not native-verified.** Engineers cannot rebuild bundles (one
build tree, a shared `~/.duckdb` cache, and a concurrent gate LOADs them), so a
runtime round ends with "Python half passes, native pending". The first native run
of the EXISTING parity suite after the rebuild found three things the corpus does not
assert and the Python half could not: plain `meets` kept a guard its siblings had
lost (NULL where they said FALSE), the Python engine returned `None` for every
mixed-rank DateTime comparison on the offset-aware path where C++ said `True`, and a
new Python emitter used compact JSON where every interval-value emitter in both
engines is spaced. Budget a native round after every C++ rebuild; it is not optional.

**Old pins are claims, not scripture.** Four tests pinned `null` for DateTime
second-vs-millisecond (included in, overlaps) and for `meets after` with a null high
bound. Each was checked against the operator's own spec text and the v1.4 corpus cell
that supersedes the old referee, THEN updated with its citation; a minute-vs-second
control stays `null` so the rule is not over-broad. A test named `…_stays_null` was
renamed. Never edit a pin toward green without the citation, and never keep a pin the
corpus has superseded.

**The upstream-pending ledger empties loudly.** #183/#184 merged; the four ledgered
cells passed; the gate exited `EXIT_LEDGER_STALE` by design until the entries were
deleted. The ledger is now empty and its audit rule runs against a synthetic
non-empty ledger. Two `cql-desktop-defects-*` entries in the WASM `known_gaps.json`
had outlived their fix the same way and went too.

**The interval `equal` path follows the same sentence.** `bound_equals_nullable`
(`extensions/cql/src/cql/interval.cpp`, reached by `Interval::equals_nullable`, so by
`intervalEquals` and `intervalEquivalent`) used to return NULL for a DateTime second-vs-
millisecond bound while included in, overlaps and meets answered definitively, and its
comment named the superseded `DateTimeIncludedInNull`. It was not latent: on the native
engine `Interval[@…T00:00:00, @…T00:00:00] = Interval[@…T00:00:00.000, @…T00:00:00.000]`
answered NULL and `~` answered FALSE where the Python engine answered TRUE. It now combines
seconds and milliseconds for DateTime exactly as `compare_bounds_nullable` does (the Time
case already did); every other mixed-precision pair stays uncertain. No corpus cell asserts
it; the parity test `test_interval_equal_and_equivalent_combine_seconds_and_milliseconds`
does.
