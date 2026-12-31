# fhir4ds.cql — working notes

Working rules for anyone editing the CQL engine under `fhir4ds/cql`. Full map with per-file details: [docs/architecture/fhir4ds__cql.md](../../docs/architecture/fhir4ds__cql.md).

## Where things are

- `fhir4ds/cql/parser/` — lexer, recursive-descent parser, AST dataclasses, comment-annotation scanner. Parse output is plain data (`fhir4ds/cql/parser/ast_nodes.py`); it preserves authored raw text (`Literal.raw_str`, `Quantity.raw_text`) for exact decimal round-trips.
- `fhir4ds/cql/translator/` — the CQL→SQL translator. `fhir4ds/cql/translator/translator.py` orchestrates; `fhir4ds/cql/translator/context.py` and `fhir4ds/cql/translator/types.py` define the shared context and SQL fragment AST.
- `fhir4ds/cql/translator/expressions/` — the LIVE expression lowering, split into family mixins composed into `ExpressionTranslator` by `fhir4ds/cql/translator/expressions/__init__.py`.
- `fhir4ds/cql/translator/patterns/`, `fhir4ds/cql/translator/operators.py`, `fhir4ds/cql/translator/queries.py`, `fhir4ds/cql/translator/functions.py`, `fhir4ds/cql/translator/library_resolver.py` — deprecated legacy modules (removal tracked as AMUX-123). Do not wire new code here; the live paths are in the expressions sub-package.
- `fhir4ds/cql/duckdb/` — execution: `fhir4ds/cql/duckdb/extension.py` picks the tier (bundled C++ extension vs Python/Arrow UDFs vs SQL macros); the macros/ subdirectory is zero-Python-overhead SQL, the udf/ subdirectory holds Python/Arrow implementations under the same CQL-facing names.
- `fhir4ds/cql/terminology/` — the `TerminologyEndpoint` adapter layer (HTTP, in-process medterm4ds, VSAC, UMLS) plus the subsumption closure table builder.
- `fhir4ds/cql/loader/` — FHIR data loading and the medterm4ds auto-coding / notes pipelines.
- `fhir4ds/cql/fhir_server/` — the FHIR `$cql` facade (parse request, evaluate, serialize response, stdlib HTTP server).
- `fhir4ds/cql/artifacts/` — package distribution: publish, resolve, pin, readiness. Domain modules must stay pure (a test AST-scans them).
- `fhir4ds/cql/resources/` — packaged JSON/CQL data, always resolved through `fhir4ds/cql/paths.py`.

## Rules to keep

- Keep scalar Boolean CTE values nullable and use explicit output membership roles. Match builtin typing to declared overload dispatch. See [FHIR4-143 invariants](../../docs/reference/invariants-fhir4ds__cql.md#FHIR4-143).
- Live lowering goes in `fhir4ds/cql/translator/expressions/`. Every deprecated module's notes say the live translator does not use it.
- Audit macros must stay flattened, never nested — textual macro substitution once hung the DuckDB planner on a 7-level chain (`fhir4ds/cql/translator/cte_manager.py:49-63`).
- A compound Boolean's value CTE (`__pre_<name>`) carries the plain Boolean, never the audit macros: `_fully_demote_audit_to_bool` before `TRY_CAST(... AS BOOLEAN)`, so each operand lookup appears once (a nested `audit_and` chain copied every leaf ~3^k times and blew the plan: k=8 hit the binder depth limit) (`fhir4ds/cql/translator/cte_manager.py`, `is_already_audit` branch; `duckdb/tests/integration/test_qa_d07_001_audit_boolean_chain_plan.py`).
- Let-CTEs (`_cse_deflist_*`, `_let_*`) are emitted BEFORE the owner definition's `__pre_*` value CTE, never after it: the definition's expression lives in `__pre_*` in audit mode (`fhir4ds/cql/translator/translator.py`, population emission loop).
- An evidence target synthesised from an ORDERED/LIMIT-1 lookup aggregates over an inner select that keeps the ORDER BY/LIMIT; an ORDER BY on a non-aggregated column next to `list()` is a binder error (`_synthesize_target_from_resource_select` in `fhir4ds/cql/translator/expressions/_operators.py`).
- A typed list field of a tuple (`(Tuple { a: { 1, 2, 3 } }).a`, `T.a` of a stored tuple define) is parsed back with its ELEMENT type (`from_json(..., '["INTEGER"]')`), never `["VARCHAR"]`: element equality against a typed needle was FALSE (`_tuple_field_numeric_cast(list_element=True)`, `json_list_element_type` on the navigation, `_promote_fhirpath_text_list`).
- `choose_call_overload` answers `None` for every legitimate miss: never wrap it in `except Exception`; the same for `_navigable_retrieve_query`. `_connection_knows_function` catches `duckdb.Error` only and logs at WARNING; its catalog snapshot lives on the context (`sql_function_names`) and `context.clear()` resets it per translation.
- A provable tie of equal-precedence implicit conversions is the spec's ambiguous resolution error, not a by-name pick: the two non-fluent lowering sites in `fhir4ds/cql/translator/expressions/_functions.py` call `choose_call_overload(..., strict=True)`; the dependency graph, the read-only type map and fluent calls stay non-strict (`fhir4ds/cql/translator/overload_call.py`, CQL Developer's Guide §Function Resolution; `test_overload_resolution.py`).
- The evaluation request is explicit and the default evaluation is UTC (FHIR4-167): `fhir4ds/evaluation.py::current_evaluation_request()` is the ONLY source of the evaluation offset and of Now/Today/TimeOfDay (a NEUTRAL top-level module: the FHIRPath core imports it too, so it must never import `fhir4ds.cql`, `fhir4ds.fhirpath`, duckdb or the translator; there is no `cql/duckdb/evaluation.py` any more) (`translator/evaluation_sql.py`). Nothing in `fhir4ds/cql` reads the host clock or the session `TimeZone` for the offset: no `datetime.now().astimezone()`, `date.today()`, bare `CURRENT_DATE`/`CURRENT_TIME`/`CAST(CURRENT_TIMESTAMP AS VARCHAR)`. A caller sets it with `fhir4ds.set_evaluation_request(con, timestamp=..., offset_minutes=...)` or `CQLToSQLTranslator(evaluation_timestamp=...)`; the C++ engines take `cql_set_evaluation_offset` (stage 2). Pinned by `duckdb/tests/integration/test_fhir4_167_evaluation_request.py`.
- SQL macros that share a name with a DuckDB built-in must call it via the `system.` prefix, or the macro recurses into itself (`fhir4ds/cql/duckdb/macros/list.py:9-10`).
- A macro that mentions its argument more than once must bind the argument once (derived-table pattern, see `CQLListDistinctEq`); re-evaluation under parallel scans intermittently drops list elements (`fhir4ds/cql/duckdb/macros/list.py:314-341`).
- Duration (whole periods) and difference (boundary crossings) are different operators; the calendar engine truncates toward zero with int(x/divisor), not floor division (`fhir4ds/cql/duckdb/udf/datetime.py:417-429`).
- Quantity `mod` / `div` bring the operands to the DIVISOR's unit (CQL §Modulo / §TruncatedDivide, FHIR-59659): `1.0 'm' mod 30.0 'cm'` is `10.0 'cm'`; a unitless divisor (a number, the Quantity `3 '1'`) has no dimension to convert, so `10.0 'g' mod 3` is `1.0 'g'`. The remainder is integer arithmetic on 1e-8 unit counts of the converted magnitudes (`_cql_scale_units`, C++ `to_cql_scale_units`), never a binary64 product: `0.3 'g' mod 0.1 'g'` is `0.0 'g'` (`test_cql_tests_cbba01a_limits_parity.py`).
- `predecessor` / `successor` of a Quantity stop at the Decimal range: a step past ±99999999999999999999.99999999 is NULL in both engines, as for a Decimal operand (`_step_quantity_json`, C++ `step_quantity_json` through `decimal_step_overflows`).
- Integer and Long `^` is exact: `mathPower` takes an integer power on integer operands (`_exact_integer_power`, C++ `exact_integer_power`) and a binary64 power is never narrowed into a Long (`2L^62L` is `4611686018427387904L`). A result past the CQL Decimal maximum is NULL in every path (§Power: not representable), and the size is judged from the operands before the power is taken (`2L^4294967297L`).
- `Size` returns the point type: NULL above the Integer maximum for an Integer interval and above the Long maximum for a Long interval (§Arithmetic Operators header). Authored Long-ness is erased at translation, so a bound outside int32 is the Long signal (`_is_long_peer`, `Interval::size_string`); `Size(Interval[-2147483648, 2147483647])` is null. `expand ... per <integer>` on Integer/Long bounds runs on exact integers (`ExpandIntegerInterval`, Python ints), never through a DOUBLE: the native path read `9223372036854775805` as `9223372036854775808` and answered `[]`.
- Date/DateTime arithmetic whose result leaves the CQL range (year 0001..9999, reference §1.6/§1.7) is NULL, never a run-time error (§6 Arithmetic Operators header); the year/month branches check the year before `replace`, the fixed-unit branches turn `datetime`'s own `OverflowError` into None (`_CQL_MIN_YEAR`/`_CQL_MAX_YEAR`, `_shift_within_cql_range`; C++ `ValidateCqlDateTimeRange` caught in the Add/Subtract scalars). Time arithmetic wraps within the day as before. The collapse merge window (`_extend_bound_by_per`, C++ `extend_high` → `MaxCqlDateTimeLike`) stops at the type maximum as well (CQL 1.5 §9.1: the window is `[low, high + per]`, and an extension past `@9999-12-31` / `@9999-12-31T23:59:59.999` reaches every point of the type), so the high bound is taken as the maximum — neither an error nor the unextended bound. A `per` VALUE past the supported cap (`_is_supported_date_quantity_value`) is not a range stop: it applies no extension and the bounds stay apart, and a `per 1 unit` decision whose successor leaves the range merges (`_temporal_precision_meets_or_overlaps`).
- `ToTime` / `ConvertsToTime` accept a Time string WITHOUT a timezone offset only (reference §3.26: "hh:mm:ss.fff"; not formatted correctly → null): `'T14:30:00.0+05:30'`, `'-05:45'`, `'Z'` are null / false (`_is_valid_cql_time`; C++ `ToDateValidTimePrefix` + `ConvertsValidTimeText`). `ToDateValidTimeAndTz` still accepts an offset for the DateTime suffix.
- A DateTime/Time STRING may carry any number of fractional second digits (`ToDateTime('2020-12-31T23:59:59.9996Z')`, `ToTime('10:30:00.1239')`, `convert ... to DateTime/Time`): it is TRUNCATED to milliseconds, never rounded and never null, and the result is written at millisecond precision (`…59.999`, `…00.123`). Only the grammar gate rejects (two-digit fields, ranges, the `ToTime` offset). One gate per engine: `_DATETIME_RE` / `_TIME_RE` + `_truncated_to_millisecond` in `udf/conversion.py`; C++ `ToDateValidTimePrefix` + `ToDateTruncateFraction`. The `@` Time literal path already truncated (`_translate_time_literal`; C++ `DateTimeValue::parse`). A `@` DateTime literal with more than three fraction digits keeps its AUTHORED text as the VARCHAR transport (`_translate_date_time_literal` writes it verbatim; `_translate_time_literal` truncates only the `@T` form): its VALUE is truncated by every UDF (`millisecond from @…59.9996` is 999) but `toString` of it answers the authored text, because the `ToString` macro's `[0-9]{1,3}` shape does not match and falls to its plain `CAST` branch (`macros/evaluation.py`). `ToString` of a computed or `To*`-converted DateTime is always written at three digits.
- The FHIR4-71 second-precision exactness carve-out is age-family only (`fhir4ds/cql/duckdb/udf/age.py:82-94`); do not generalize it.
- A closed null interval bound is the point-type extremum; an open null bound is an UNCERTAINTY from that extremum to the other boundary: `start of` / `end of` return it as a closed interval's JSON (unknown when the other boundary is itself an open null), and `meets` answers FALSE when the two uncertainties cannot touch, TRUE when they must, else NULL (CQL §Start / §End / §Meets) (FHIR4-38 / `fhir4ds/cql/duckdb/udf/interval.py` `_open_null_start_uncertainty`, `_meets_before_with_uncertain_bounds`; C++ `IntervalBoundFunc`, `meets_before_over_uncertainties`).
- Seconds and milliseconds are ONE combined decimal precision for DateTime as well as Time, for EVERY interval operator (Included In, Overlaps, Meets, Before/After ...): a second-precision bound reads as `.000` next to a millisecond one, so the comparison is determined (CQL 1.4; `DateTimeIncludedInNoMillisecondsTrue` supersedes the pre-1.4 `DateTimeIncludedInNull` null pin, for overlaps as well). Every other mixed-precision pair stays uncertain (`_precision_aware_compare`, `compare_bounds_nullable`).
- A point beside a temporal interval bound is the point type's own three-valued comparison, on every surface: `point in Interval[l, h]` with statically Date/DateTime operands of DIFFERENT precision lowers to `intervalContains`, never to VARCHAR `BETWEEN` / `<` / `>` (a string ordering decided `'2024-01-01T'` against a `.000` boundary and sorted `'…00:00:00'` below its own closed `.000` start); `intervalContains` (point path) and C++ `contains_point_nullable` compare through `_precision_aware_compare` / `compare_bounds_nullable` with a three-valued AND, so a day-precision point on a millisecond boundary is null, a second-precision one is in, and a point definitely outside one boundary is false whatever the other knows (CQL §In, §Greater Or Equal; cql-tests cbba01a `DateTimeIn…PrecisionAtMillisecond…`). A bound stepped from an open bracket is the effective Start/End at the authored precision and compares the same way (`test_cql_tests_cbba01a_interval_in_parity.py`).
- `properly includes` / `properly included in` with an explicit precision and a POINT operand excludes only the UNIT interval: "contains the point, and the interval is not a unit interval containing only the point" means `includesPrecise AND NOT (start same as point AND end same as point)`, never an OR of the two boundaries (CQL §Properly Includes / §Properly Included In; a closed boundary point is properly included, like the no-precision `intervalProperlyContains`; cql-tests afa54db `TimeProperContainsPrecisionStart`). The clause is lowered once in `translator/expressions/_operators.py::_point_is_unit_interval_at_precision`, so both engines move together (`test_cql_tests_915af70_runtime_parity.py`).
- An interval VALUE's text is the engine's interval text (`{"low": ..., "high": ..., "lowClosed": ...}`, stdlib `json.dumps` spacing, what `intervalFromBounds` emits and C++ `Interval::to_json`); never emit a compact variant (`_uncertainty_interval_json`). Every bound of it is serialized as `intervalFromBounds` serializes a bound of that point type: Integer, Long and Decimal as the QUOTED point text, a Quantity as the canonical object (`value`/`unit`/`code`/`system`), never a JSON number or a value/unit-only sentinel. The §Start/§End uncertainty follows it too (`_uncertainty_interval_json`, C++ `UncertaintyIntervalJson`).
- The uncertainty that `start of` / `end of` return for an open null boundary is still TYPED as the point type by the translator, and point arithmetic on it (`start of Interval(null, 5] + 1`) is not modelled: it raises a `ConversionException` on both engines rather than answering null or an uncertainty. A known gap (deferred), pinned by an `xfail` in `test_cql_tests_915af70_runtime_parity.py`.
- A String point type has no successor/predecessor and no maximum in either interval engine, so `meets` over String intervals is not evaluated (Python answers FALSE, native NULL, where the spec says `Interval['a', 'b'] meets Interval['b', 'c']` is true). The only decided case is "the first interval starts after the second ends" → FALSE (`_meets_before_with_uncertain_bounds`; the native fallback still answers NULL there).
- `days`/`weeks` duration reads the WRITTEN wall clock: offsets are normalized only for hour-or-finer precisions (CQL §Duration) (`_compute_duration`, `ComputeDurationBetweenValue`).
- A Time `expand` step that would leave the day contributes nothing, and each contributed interval spans a whole number of per-units (`Interval[@T20, @T22]` for `per 3 hours`) (`_expand_time`, `ExpandTimeInterval`).
- `exists` over an empty list must be FALSE; list selectors do not flatten (WP-54) (`fhir4ds/cql/translator/expressions/_lists.py`).
- Keep `_is_duckdb_list_sql` narrow — widening it changed CMS190's answer (`fhir4ds/cql/translator/expressions/_utils.py:184-194`).
- Keep the generic alias-collection walk in `fhir4ds/cql/translator/ast_helpers.py:70-77`; an explicit attribute list once emptied Hospice/PalliativeCare defines.
- Keep the WP-59 bare-CTE passthrough and CR-013 alias passthrough in `fhir4ds/cql/translator/include_handler.py:103-151`.
- The include-translation cache key must cover every translation-influencing knob (parameters, model config, UDF flag, audit mode, comparison-precision directive, CQL 2.0 bindings, alias) (`fhir4ds/cql/translator/include_handler.py:286-318`).
- `type_map.py`'s builder is read-only: SQL must be byte-identical with or without it (`fhir4ds/cql/translator/type_map.py:10-13`).
- `translate_library_to_population_sql` prepares definition metadata itself when the library's definitions have none; a caller never needs `prepare_population_metadata` first (`fhir4ds/cql/translator/translator.py`; test `test_amux322_population_sql_without_prepared_metadata.py`).
- Facade errors intentionally carry status 200 (typed result inside a 200 envelope) (`fhir4ds/cql/fhir_server/expression_service.py:32`).
- `AutoCoder.augment_resource` never raises (INV-9) and `NotesPipeline.extract_resources` never raises (INV-3); medterm4ds is imported lazily only (`fhir4ds/cql/loader/auto_coder.py:430`, `fhir4ds/cql/loader/notes_pipeline.py`).
- Artifact tarballs must stay byte-deterministic (zeroed uid/gid/mtime, sorted members) (`fhir4ds/cql/artifacts/publisher.py:250-263`); offline mode must raise before any transport call (`fhir4ds/cql/artifacts/registry.py:180-184`).
- Adapter type guards run before any circuit-breaker check (`fhir4ds/cql/terminology/endpoint.py:126-132`); system URIs are normalized via `SystemResolver` before joining with `valueset_codes`.
- Swap the library loader via `set_library_loader` only — it clears the AST cache (`fhir4ds/cql/translator/translator.py:486-497`).
- A library-loader failure keeps its cause: `_load_required_library` raises its `TranslationError` `from` the loader's exception (`fhir4ds/cql/translator/include_handler.py:65-77`), and every harness reports the chained exception, never `str(exc)` alone: the DQM conformance runner has its own loader (`fhir4ds/dqm/tests/conformance/runner.py`) and is covered by `format_measure_error` (`error_reporting.py`), which records the cause chain and the chained traceback; the test helper loader (`fhir4ds/cql/tests/integration/helpers.py`) also logs the class's module and the original traceback.
- Every native scalar that can throw must be marked fallible (``SetFallible()`` in ``RegisterSpecialScalar``, the evaluation-request setters and the fhirpath registrations): DuckDB 2.0 turns an execution error from a non-fallible scalar into an INTERNAL error and invalidates the database. Guard: ``test_fhir4_167_native_evaluation_request.py::test_6b_every_native_scalar_is_marked_fallible_for_duckdb_2``.
- A digit-only unit code (``"0"``) is not a UCUM symbol: ``_is_bare_number_unit`` rejects it at both the source and the target, because pint >= 0.25 parses it as a dimensionless quantity instead of raising (``test_quantity_udf.py``).
- ``FHIRDataLoader._replace_rows`` feeds Arrow tables to DuckDB through the replacement scan (a local variable named in the SQL), never ``con.register``: a registered table cannot be unregistered inside the aborted transaction a failed write leaves on DuckDB 2.0, and the cleanup masked the constraint error.
## Traps

- A JSON object that merely CONTAINS `"value"` and `"unit"` reaches `quantityCompare` through `CQLListElementEqual` (`fhir4ds/cql/duckdb/macros/list.py`), including FHIR resources whose `code` is an object; every Python quantity UDF must read the unit as a STRING only (`_parse_quantity` / `_quantity_unit` in `fhir4ds/cql/duckdb/udf/quantity.py`, mirroring native `parse_quantity_json`) — a dict in the unit slot is `TypeError: unhashable type` (CMS832, FHIR4-168).
- Same-code comparison validity is checked on the WHOLE unit first (`_same_code_unit_valid_for_compare`: `UCUM_TO_PINT` ∪ `_UCUM_VALIDITY_SYMBOLS`, which must cover every entry of `extensions/cql/src/include/shared/ucum_units.hpp` including the quoted spellings); splitting at `/`/`.` first rejected the table unit `/min` and nulled every `Observation.value < 50 '/min'` (CMS145, FHIR4-168). UCUM `a`/`mo` ordering is null on both engines, never a `KeyError`.
- A FHIR array member is not hashable evidence: `claim_principal_diagnosis` / `claim_principal_procedure` only collect integer `diagnosisSequence`/`procedureSequence` values (`_item_sequences` in `fhir4ds/cql/duckdb/udf/clinical.py`); an object or array there raised `TypeError: unhashable type` on the fallback where native answers NULL (FHIR4-168).
- Duplicate dataclass names: `SymbolInfo`, `FunctionInfo`, `LibraryInfo`, `PatientContext`, `ParameterBinding` exist in more than one module; import them from the module you mean (`fhir4ds/cql/translator/translator.py:122`).
- Several JSON configs load once at import with silent-empty fallbacks (`fhir4ds/cql/translator/retrieve_config.py`, `fhir4ds/cql/translator/column_generation.py:77`, `fhir4ds/cql/translator/expressions/_property.py:137-138`): a missing file changes behavior without an error.
- The C++ engine (`extensions/cql`) mirrors the Python UDFs (`fhir4ds/cql/duckdb/udf/datetime.py`, `fhir4ds/cql/duckdb/udf/valueset.py`); a one-sided change breaks cross-engine parity. The browser copy of `ExpandValueSet` lives in `web/cql-cleanroom/src/lib/cql-macros.ts`.
- `FHIR4DS_REQUIRE_CPP=1` must raise, not degrade (`fhir4ds/cql/duckdb/extension.py:223-277`); conflicting UDF names are handled by `_PYTHON_PREFERRED_CPP_CONFLICTS` shadowing, not by callers.
- Keyword lookup in the lexer is exact-then-lowercase and the multi-word table is order-sensitive; `properly contains` must stay OUT of the pre-tokenizer (FHIR4-43) (`fhir4ds/cql/parser/lexer.py:727-734`).
- `PropertyAccess`-style in-place AST mutation: several passes mutate shared SQL AST nodes (`fhir4ds/cql/translator/correlation.py:184-205`, `fhir4ds/cql/translator/correlate_counts.py:181`); copy before editing shared subtrees.
- Placeholder resolution memoizes by node `id()` and shares resolved subtrees by reference (`fhir4ds/cql/translator/placeholder.py:141-150`).
- `fhir4ds/cql/library/resolver.py` is a stub: importing `LibraryResolver` from it raises today.
- Both `fhir4ds/cql/evaluator/context.py` evaluate methods raise `NotImplementedError`; the evaluator is skeletal.

## Testing and procedures

```
python3 -m pytest fhir4ds/cql/tests/unit -q
bash scripts/capped.sh 100 python3 -m pytest fhir4ds/cql/duckdb/tests fhir4ds/cql/terminology/tests -q
python3 conformance/scripts/run_all.py
```

- The whole official conformance gate is `python3 conformance/scripts/run_all.py`; reports land in `conformance/reports/`.
- Run long test lists through `scripts/capped.sh` (an abort inside `LOAD` of the bundled extension late in a long run is the address-space cap, not a crash).
- A loaded extension is permanent in a process: stage each bundle once per process (`fhir4ds/cql/duckdb/tests/extension_staging.py::staged_extension_path`).
- A strict `xfail` mark is a claim that turns into `[XPASS(strict)]` the moment the behaviour lands: un-mark exactly the cells that pass and keep the rest (`STAGE2` in `duckdb/tests/integration/test_overload_resolution_parity.py`).
- An old `None`/`NULL` pin for a second-versus-millisecond bound is the superseded pre-1.4 reading (`DateTimeIncludedInNull`); the cell is determined (`DateTimeIncludedInNoMillisecondsTrue`, v1.4). A probe that relied on that null for its discriminating power must be re-designed, not just re-pinned (`_offset_sensitive_probe` in `test_fhir4_167_engine_agreement.py`).
- When a test rewrites a `version="..."` attribute of an XML corpus fixture, target the element: a blanket replace also rewrites `<?xml version="1.0"?>`, and some libexpat builds (GitHub's hosted Python) reject `<?xml version="2.0"?>` where expat 2.4-2.5 accept it (`test_cql_corpus_gate_integrity.py`).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__cql.md](../../docs/architecture/fhir4ds__cql.md) |
| Package invariants and doctrine | [invariants-fhir4ds__cql.md](../../docs/reference/invariants-fhir4ds__cql.md) |
| Rules a maintainer must keep (64 sections) | [docs/reference/rules-fhir4ds__cql.md](../../docs/reference/rules-fhir4ds__cql.md) |
| Procedures and commands (1 section) | [docs/reference/procedures-fhir4ds__cql.md](../../docs/reference/procedures-fhir4ds__cql.md) |
| Behaviours verified correct (NOT A BUG) (21 sections) | [docs/reference/not-a-bug-fhir4ds__cql.md](../../docs/reference/not-a-bug-fhir4ds__cql.md) |
| Known fragile areas (22 sections) | [docs/reference/fragile-areas-fhir4ds__cql.md](../../docs/reference/fragile-areas-fhir4ds__cql.md) |
| Dated records (launches, iterations, audits) (70 sections) | [docs/history/fhir4ds__cql-agents-log.md](../../docs/history/fhir4ds__cql-agents-log.md) |
| Decisions (ADRs) | [0006-terminology-adapter-failure-models-stay-different.md](../../docs/adr/0006-terminology-adapter-failure-models-stay-different.md) — terminology adapter failure models stay different | [0007-a-capability-mismatch-escalates-a-transient-failure-degrades.md](../../docs/adr/0007-a-capability-mismatch-escalates-a-transient-failure-degrades.md) — a capability mismatch escalates, a transient failure degrades |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (CL001) | H1 title line only (no content) | [text](../../docs/reference/procedures-fhir4ds__cql.md#CL001) |
| (CL002) | CQL $cql facade design rules: lives under fhir4ds/cql/fhir_server/, no … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL002) |
| (CL003) | CQL is/as/cast must accept FHIR R4 primitive, datatype and resource names … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL003) |
| (CL005) | Dated 0.0.8 Domain 4 EXPLORER rerun (QA-003): CQL-authored interval parameter … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL005) |
| (CL006) | Dated 0.0.8 Domain 6 SKEPTIC rerun: strict NDJSON/Bundle loads validate the … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL006) |
| (CL040) | Dated CQL-08 SKEPTIC iter 1 (2026-07-01): QA-001 infix is true/is null fix … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL040) |
| (CL062) | Dated CQL-15 EXPLORER: 4 expand bugs fixed (EXPLORER-001..004); keeps two … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL062) |
| (CL093) | medterm4ds Phase 1 (implemented 2026-07-03): terminology package architecture … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL093) |
| (CL094) | medterm4ds Phase 2 (implemented 2026-07-03): AutoCoder architecture plus … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL094) |
| (CL095) | Dated Domain 3 SKEPTIC: fluent .distinct() now uses the Distinct macro; rule: … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL095) |
| (CL100) | Dated Iteration 6 / Domain 8 SKEPTIC: adds INV-8 typed exceptions on public … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL100) |
| (CL103) | Dated CQL-03 SKEPTIC: strict temporal literal shape in lexer and quantity … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL103) |
| (CL104) | Dated CQL-03 HISTORIAN: UCUM validity by structural grammar … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL104) |
| (CL105) | Dated CQL-04 HISTORIAN: unary not precedence fixed (not between comparisons … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL105) |
| (CL106) | CQL-05 structural type operators contract: First/Last/singleton over a … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL106) |
| (CL107) | CQL-07 To-Conversions: ToQuantity JSON dispatch is dual-shape (Ratio then … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL107) |
| (CL109) | Dated CQL-09 EXPLORER: fixture doctrine that unit-'1' promotion applies only … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL109) |
| (CL110) | Dated CQL-10 SKEPTIC relaunch: 5 arithmetic spec violations fixed; doctrine: … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL110) |
| (CL113) | Dated CQL-12 SKEPTIC string operators: scalar String define indexer fixed; … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL113) |
| (CL119) | Dated CQL-18 SKEPTIC: root-cause doctrine that dynamic multi-valued FHIR … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL119) |
| (CL121) | Dated CQL-20 HISTORIAN: _element_type placement invariant (after the as-cast … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL121) |
| (CL122) | Dated CQL-20 EXPLORER: exact-decimal shifted statistical aggregates invariant … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL122) |
| (CL124) | medterm4ds 0.0.2 remediation record (MT-001..MT-007, 2026-08-24) carrying … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL124) |
| (CL136) | Dated (2026-09-21) runner-gate result plus dual-engine facade doctrine: … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL136) |
| (CL137) | REV-001/002: NotesPipeline._remote_extract must forward include_* flags, … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL137) |
| (CL138) | V22-QA-001: static scalar-literal define inlining contract in … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL138) |
| (CL139) | V22-QA-003: NotesPipelineConfig.include_family must reach both extraction … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL139) |
| (CL140) | Dated HISTORIAN iteration: FHIR R4 ValueSet membership rules … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL140) |
| (CL141) | Iteration 6 EXPLORER: createValuesetMembershipUdf must read the … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL141) |
| (CL142) | Iteration 7 SKEPTIC: ingestion cost rules: _collect_expansion_codes stays … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL142) |
| (CL143) | One-line heading fragment split from CL144 (Iteration 8 / Domain 7 HISTORIAN … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL143) |
| (CL144) | Iteration 8 HISTORIAN: per-stage throughput baseline table (not SLAs) and the … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL144) |
| (CL146) | Iteration 10 SKEPTIC (INV-8): load_valuesets errors must name the offending … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL146) |
| (CL147) | Iteration 11 HISTORIAN (INV-8): every connection-touching FHIRDataLoader … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL147) |
| (CL148) | Iteration 12 EXPLORER: error-path contract (24/24 PASS): attribution wrap is … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL148) |
| (CL150) | Iteration 23 HISTORIAN: expand_intensional must accept both medterm4ds return … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL150) |
| (CL151) | Dated (2026-11-12): AutoCoderConfig.engine_version defaults to None and … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL151) |
| (CL153) | AMUX-168 superseded by FHIR4-135: intervalProperlyContains delegates to … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL153) |
| (CL154) | Mainly interval null-bound and Time precision DOCTRINES (2026-11-24): … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL154) |
| (CL155) | AMUX-169: cqlDurationBetween duration-uncertainty minimum uses the first … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL155) |
| (CL156) | AMUX-170: successor/predecessor are CQL-version aware (1.5.3 step 10^-8 vs … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL156) |
| (CL157) | FHIR4-35: Time point in literal Interval lowers to intervalContains via … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL157) |
| (CL158) | Mainly cql-tests pin/refresh rules (FHIR4-37, FHIR4-45 vendored corpus, … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL158) |
| (CL159) | FHIR4-43: there is no properly contains operator; parser rejects it with … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL159) |
| (CL160) | FHIR4-46: properly between / properly within lowerings per the HL7 reference … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL160) |
| (CL161) | FHIR4-48: generated SQL must be single-row BY CONSTRUCTION; harness flag … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL161) |
| (CL162) | FHIR4-53: two more multi-row shapes (fluent overload resolved by arguments … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL162) |
| (CL163) | FHIR4-60: a list-valued query source binds its alias per ELEMENT via … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL163) |
| (CL164) | Mainly rules for element-rows defines (one row per element): FHIR4-65 … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL164) |
| (CL165) | FHIR4-50: within N unit of is Time-aware via _translate_within_time_offsets … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL165) |
| (CL166) | FHIR4-79: reciprocal per-volume units; quantityConvert/quantity_convert added … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL166) |
| (CL167) | FHIR4-94: a UDF registration is dead only if the TRANSLATOR never emits it; … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL167) |
| (CL168) | FHIR4-99: (null as List<T>) column type must match the declared element type … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL168) |
| (CL169) | FHIR4-83: a fold accumulator alias carries its STARTING VALUE CQL type and … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL169) |
| (CL170) | FHIR4-106: a query define is typed by its RETURN, never its source (untypable … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL170) |
| (CL171) | FHIR4-109: a define materialized list is evaluated ONCE per patient … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL171) |
| (CL172) | FHIR4-92 (+FHIR4-112): bare-alias return over a LIST source is one row per … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL172) |
| (CL173) | FHIR4-113(ii): a precomputed column answers only the paths it OWNS: … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL173) |
| (CL174) | QA-19-001: match-grade vocabulary single source of truth is … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL174) |
| (CL175) | v0.0.29 D6 ingestion parity: loader _patient_id_from_reference must match the … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL175) |
| (CL176) | REV-009: a QUOTED identifier is a library definition and an alias shadows … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL176) |
| (CL177) | v0.0.29 CI trap: a missing string cell is nan (not None) under duckdb 2.0 + … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL177) |
| (CL178) | FHIR4-135 cql-tests pin refresh to 79139fc: pin bookkeeping in 3 places, … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL178) |
| (CL179) | FHIR4-139 CQL Artifact Distribution doctrine: fhir4ds/cql/artifacts purity … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL179) |
| (CL180) | AMUX-282b: IndexOf over a query is materialized as the per-patient list and … | [text](../../docs/reference/rules-fhir4ds__cql.md#CL180) |
| (CL181) | cql-tests pin refresh to 915af70: the corpus can change shape (`<library>` fixtures), seven engine rules fixed, native round after every C++ rebuild | [text](../../docs/reference/rules-fhir4ds__cql.md#CL181) |
