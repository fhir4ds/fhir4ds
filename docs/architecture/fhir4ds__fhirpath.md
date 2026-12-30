# fhir4ds.fhirpath — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds/fhirpath` implements FHIRPath expression evaluation for fhir4ds. It has three cooperating layers:

- a **pure-Python engine** (`fhir4ds/fhirpath/engine`) that parses expressions into a dict AST (via an ANTLR listener) and evaluates them against FHIR resource data, with its own value types (`FP_Quantity`, `FP_Date`/`FP_DateTime`/`FP_Time`, `ResourceNode`, `TypeInfo`);
- a **DuckDB integration** (`fhir4ds/fhirpath/duckdb`) that exposes evaluation as SQL: it first tries to load a bundled compiled C++ DuckDB extension, and falls back to vectorised/scalar Python UDFs plus SQL macros;
- an **explicit parity contract** with the native C++ evaluator (`extensions/fhirpath/src/fhirpath/evaluator.cpp`, outside this package): output shapes, error families and edge-case verdicts are pinned fixture-by-fixture, and several code comments mark behaviour that must not be "fixed" because native does it that way.

The Python engine is also the fallback evaluator used by the DuckDB layer, which re-uses engine helpers (equality, regex machinery, choice-type filtering) rather than duplicating semantics everywhere.

## Module map

### `fhir4ds/fhirpath/parser`

| file | responsibility | key symbols |
|---|---|---|
| `ASTPathListener.py` | ANTLR parse-tree listener that builds a plain-dict AST (with `type`/`text`/`terminalNodeText` keys) via a parent-stack, wrapping all enter/exit callbacks through `__getattribute__` | `ASTPathListener`, `has_node_type_text` |

The listener is the only documented file here; `fhir4ds/fhirpath/parser/__init__.py` consumes it (retrieves the listener after the walk) but has no notes in this package's set. Every attribute access on the listener goes through a dynamic wrapper (ASTPathListener.py:41-55), which is why this file is high-risk to edit.

### `fhir4ds/fhirpath/engine`

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | Core runtime: argument type-checking, the recursive AST evaluator dispatcher, function/operator invocation dispatch, type-specifier resolution | `do_eval`, `doInvoke`, `infix_invoke`, `make_param`, `type_specifier`, `param_check_table` |
| `errors.py` | Canonical FHIRPath exception hierarchy plus Levenshtein-based field-name suggestions, kept here so parser and duckdb layers import from one place | `FHIRPathError`, `FHIRPathSyntaxError`, `FHIRPathTypeError`, `FHIRPathNotFoundError`, `FHIRPathEvaluationError`, `FHIRPathFunctionError`, `FHIRPathResourceError`, `suggest_field_name` |
| `nodes.py` | Value model: Quantity/temporal literal types with UCUM and calendar conversion tables, resource-node wrapper with layered type inference, type-metadata holder; loads R4 model JSON at import time | `FP_Type`, `FP_Quantity`, `FP_TimeBase`, `FP_Date`, `FP_Time`, `FP_DateTime`, `ResourceNode`, `TypeInfo`, `_load_json` |
| `util.py` | Shared helpers: value unwrapping/coercion, singleton-Boolean evaluation, Quantity-shape parsing, collection utilities, user-invocation-table wrapping | `get_data`, `parse_value`, `is_number`, `is_empty`, `is_true`, `arraify`, `flatten`, `set_paths`, `process_user_invocation_table` |

`__init__.py` imports `evaluators` and `invocation_registry` from the subpackages below and converts `RecursionError` to `FHIRPathEvaluationError` at the dispatcher level (engine/__init__.py:63-67). `nodes.py` is the substrate everything else builds on: its conversion tables (UCUM base reduction, calendar duration factors) are the semantic authority for quantity math.

### `fhir4ds/fhirpath/engine/evaluators`

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | One evaluator per ANTLR node type (literals, invocations, operators, member access), plus the terminal `evaluators` dispatch dict consumed by `do_eval`; also strict-mode member validation and the shared string-unescape helper | `evaluators` (dict), `do_eval` callers, `member_invocation`, `invocation_expression`, `number_literal`, `_unescape_fhirpath_string`, `create_reduce_member_invocation`, `polarity_expression` |

Evaluators are looked up by node-type string; the dispatch dict is defined at the end of the file. Choice-type resolution and primitive-extension "shadow" handling live in the member-access closure factory (`create_reduce_member_invocation`).

### `fhir4ds/fhirpath/engine/invocations`

| file | responsibility | key symbols |
|---|---|---|
| `aggregate.py` | `aggregate()` fold with sentinel-based scope save/restore | `aggregate_macro` |
| `collections.py` | `sort()`, `comparable()`, `contains`/`in` membership operators | `sort_fn`, `comparable`, `contains`, `inn`, `DescendingSortMarker` |
| `combining.py` | `union`/`|`, `combine`, `exclude` | `union_op`, `combine_fn`, `exclude_fn` |
| `constants.py` | Pinned UTC system clock and per-evaluation constants (today/now/timeOfDay) | `SystemTime`, `Constants` |
| `datetime.py` | `lowBoundary`/`highBoundary`/`precision`, memoized `now()`/`today()`/`timeOfDay()` | `lowBoundary`, `highBoundary`, `precision`, `now`, `today`, `timeOfDay` |
| `equality.py` | §6.1 equality (`=`) and equivalence (`~`), quantity unit conversion, ordering operators | `equality`, `equivalence`, `equal`, `unequal`, `equival`, `unequival`, `typecheck`, `_compare`, `lt`, `gt`, `lte`, `gte` |
| `existence.py` | §5.1 existence/quantifier functions, `distinct`/`subsetOf`/`supersetOf`, FHIR `hasValue`/`getValue` | `exists_macro`, `all_macro`, `distinct_fn`, `subset_of_fn`, `superset_of_fn`, `has_value_fn`, `get_value_fn` |
| `filtering.py` | §5.2 `where`/`select`/`repeat`/`repeatAll`/`ofType`/`extension` plus subsetting helpers | `where_macro`, `select_macro`, `repeat_macro`, `repeat_all_macro`, `of_type_fn`, `single_fn`, `first_fn` |
| `logic.py` | §6.5 three-valued Boolean operators | `or_op`, `and_op`, `xor_op`, `implies_op` |
| `math.py` | §5.7/§6.6 arithmetic and math functions, Quantity-aware, with native-parity float/Decimal regimes | `ceiling`, `floor`, `rround` (as `round`), `power`, `sqrt`, `exp`, `ln`, `log`, `truncate` |
| `misc.py` | `iif`, `trace`, `defineVariable`, the §5.5 scalar conversion family (`toInteger`/`toString`/`toQuantity`/…), `conformsTo` | `iif_macro`, `trace_fn`, `define_variable`, `to_integer`, `to_string`, `to_quantity`, `to_date`, `create_converts_to_fn`, `conforms_to` |
| `navigation.py` | §5.8 `children`/`descendants`/`resolve` and SQL-on-FHIR `getResourceKey`/`getReferenceKey` | `resolve`, `create_reduce_children`, `children`, `descendants`, `get_resource_key`, `get_reference_key` |
| `strings.py` | §5.6 string manipulation plus the regex-safety/PCRE-translation machinery reused by the DuckDB layer | `matches`, `replace_matches`, `substring`, `join`, `split`, `encode`, `decode`, `_compile_regex`, `_translate_named_groups`, `_translate_pcre_ascii_classes` |
| `subsetting.py` | §5.3.8 `intersect()` | `intersect_fn` |
| `types.py` | §6.3 `type()`/`is()`/`as()` with choice-primitive special cases | `type_fn`, `is_fn`, `as_fn`, `_is_any_type`, `_matches_unqualified_choice_primitive` |

All of these are registered by name and arity in `fhir4ds/fhirpath/engine/invocations/__init__.py` (the dispatch tables the notes reference throughout, e.g. invocations/__init__.py:111-164). The registry file itself has no notes in this set. Macros (`where`, `select`, `aggregate`, `iif`, `repeat`) receive evaluated-or-raw argument ASTs via `make_param` and mutate/restore the shared `ctx` (`$this`, `$index`, `vars`, `_chain_defined_vars`) in `finally` blocks.

### `fhir4ds/fhirpath/duckdb`

| file | responsibility | key symbols |
|---|---|---|
| `extension.py` | Registers the FHIRPath SQL surface: loads the bundled C++ extension or falls back to Python UDFs + macros; extension-bundle staging | `register_fhirpath`, `_try_load_bundled_cpp_extension`, `_is_cpp_extension_loaded`, `_staged_load_path`, `set_debug_logging` |
| `udf.py` | The 3573-line Python-fallback UDF layer: literal/arity prechecks, recursion budgets, JSON depth handling, choice-type rescue, scalar/typed UDFs, `fhirpath_is_valid`, SQL-on-FHIR `repeat` | `fhirpath_scalar`, `fhirpath_is_valid_udf`, `fhirpath_udf`, `fhirpath_number_udf`, `fhirpath_json_udf`, `fhirpath_repeat_udf`, `_get_compiled_evaluator`, `_eval_with_recursion_budget`, `_has_invalid_math_literal_operands`, `_resolve_choice_type_assertion_any`, `_is_valid_empty_result_error` |
| `evaluator.py` | `FHIRPathEvaluator`: literal prechecks, compile/evaluate, fhirpathpy/in-repo parser routing, let-expression and `$var`/`%var` fallback evaluation | `FHIRPathEvaluator`, `compile`, `evaluate`, `_has_invalid_timezone_literal`, `_has_out_of_range_integer_literal`, `_strip_comments_for_precheck` |
| `collection.py` | FHIRPath collection value type with empty-propagation sentinel for the direct-helper layer | `FHIRPathCollection`, `EMPTY`, `EmptyCollectionSentinel`, `wrap_as_collection` |
| `context.py` | Evaluation context dataclass (resource/variable/environment/iteration state, parent scopes) | `EvaluationContext`, `create_context` |
| `fhir_model.py` | Builds the FHIR model dict (choice types, path2Type, hierarchy) consumed by the fhirpathpy fallback path; thread-safe singleton | `build_fhir_model`, `get_fhir_model`, `reset_model_cache` |
| `operators.py` | Direct-helper operator surface (boolean/comparison/collection ops) with registries | `equals`, `equivalent`, `membership`, `contains`, `union`, `ALL_OPERATORS` |
| `types.py` | FHIRPath type enum, `TypeInfo` dataclass (unrelated to the engine's same-named class), `Resource` wrapper, PyArrow↔FHIRPath type mapping | `FHIRPathType`, `TypeInfo`, `Resource`, `infer_fhirpath_type`, `arrow_to_fhirpath_type` |

`errors.py` here re-exports the engine exception hierarchy; it has no dedicated notes. `extension.py` is the entry point — `fhir4ds/core.py` wraps `register_fhirpath` as the public API.

### `fhir4ds/fhirpath/duckdb/functions`

A "direct helper" surface: pure-Python per-domain helpers re-exported via `fhir4ds/fhirpath/duckdb/functions/__init__.py`. The notes repeatedly found **no non-test production callers** for these beyond the barrel re-export — see Open questions.

| file | responsibility | key symbols |
|---|---|---|
| `conversion.py` | §5.5 scalar conversions and `is`/`as`/`ofType`/`type()` over Python values | `to_string`, `to_integer`, `to_decimal`, `to_date_time`, `to_date`, `to_time`, `to_boolean`, `to_quantity`, `is_type`, `as_type` |
| `datetime.py` | Precision-tracking temporal value classes, `@`-literal parsing, duration arithmetic, component extraction and §6.1/§6.2 comparisons | `FHIRDate`, `FHIRDateTime`, `FHIRTime`, `FHIRDuration`, `DateTimeLiteral`, `DateTimeDuration`, `DateTimeArithmetic`, `DateTimeFunctions`, `DateTimeComparisons` |
| `existence.py` | §5.1 existence/quantifier helpers with an `EXISTENCE_FUNCTIONS` registry | `empty`, `exists`, `all_true`, `any_true`, `count`, `distinct`, `EXISTENCE_FUNCTIONS` |
| `filter.py` | §5.2/§5.3 filtering and subsetting over `FHIRPathCollection` | `where`, `select`, `repeat`, `repeat_all`, `first`, `tail`, `take`, `skip`, `FHIR_TYPE_MAP` |
| `math.py` | Arithmetic operators and §5.7 math helpers as standalone functions with registries | `add`, `divide`, `div`, `mod`, `sum_fn`, `min_fn`, `power`, `round_fn`, `MATH_FUNCTIONS`, `MATH_OPERATORS` |
| `string.py` | §5.6 string helpers with ReDoS guards and a `STRING_FUNCTIONS` registry | `length`, `substring`, `matches`, `replace_matches`, `split`, `join`, `concatenate`, `STRING_FUNCTIONS` |
| `typecheck.py` | `is()`/`as()`/`type()` helpers over generated FHIR type metadata | `is_type`, `as_type`, `type_fn`, `get_fhir_type`, `resolve_polymorphic_field` |

### `fhir4ds/fhirpath/duckdb/macros`

| file | responsibility | key symbols |
|---|---|---|
| `logical.py` | DuckDB SQL macros for And/Or/Not/Coalesce/Xor/Implies (three-valued implies is a CASE) | `register_logical_macros` |
| `math.py` | SQL macros for math functions wrapping `system.`-qualified built-ins | `register_math_macros` |
| `string.py` | SQL macros for string functions, with 0-based→1-based index conversion | `register_string_macros` |
| `conversion.py` | SQL macros for the conversion functions as plain CASTs | `register_conversion_macros` |

Each module issues `CREATE MACRO IF NOT EXISTS` statements on the connection; registration is wired together by `fhir4ds/fhirpath/duckdb/macros/__init__.py` (no dedicated notes).

## How it fits together

1. **Registration.** A caller (usually `fhir4ds/core.py`) calls `register_fhirpath` on a DuckDB connection. `fhir4ds/fhirpath/duckdb/extension.py` probes for the already-loaded C++ extension (`fhirpath_predicate`), stages and `LOAD`s the bundled binary matching the running DuckDB version, or — on any benign failure — registers the Python fallback: scalar UDFs from `udf.py` plus the SQL macros from `fhir4ds/fhirpath/duckdb/macros`. The DuckDB 2.x session tuning (`fhir4ds.core._apply_engine_2x_planner_tuning`) is applied first on this path too, before the already-registered return. `register_fhirpath(con, use_cpp=False)` skips the `LOAD` and registers the Python UDFs only; an extension already active on the connection is not unloaded.
2. **Query time.** SQL invokes `fhirpath(resource, expression)` → `fhirpath_scalar` (or a typed wrapper such as `fhirpath_number_udf`). Validity questions go through `fhirpath_is_valid_udf`, which runs ~15 static prechecks (literal ranges, arity, literal unions, regex literals, delimiters) before compiling and evaluating against a minimal Patient.
3. **Prechecks and budgets.** `udf.py` masks strings/identifiers/comments before regex-based static analysis, sizes a Python recursion budget from JSON nesting depth plus expression nesting depth, and short-circuits row-resiliently on statically invalid literals. One logical evaluation owns the recursion-limit lock and propagates that ownership to stack-sized workers, including nested calls; see [the recursion-budget invariant](../reference/invariants-fhir4ds__fhirpath.md#FHIR4-143-CI). The math-literal-operand scan is memoized because the naive recursion is exponential.
4. **Compile.** `FHIRPathEvaluator.compile` (in `evaluator.py`) runs its own literal prechecks (comments, timezone, week dates, INT32/INT64 ranges), normalizes `10'mg'`-style quantities, and compiles — preferring the in-repo parser, optionally falling back to fhirpathpy, or to a built-in dot-path evaluator for `let`/`$var` forms fhirpathpy cannot parse. The in-repo parser builds the AST with `ASTPathListener`.
5. **Evaluate.** `engine.do_eval` dispatches AST nodes by type string through the `evaluators` dict; function and operator nodes go through `doInvoke`/`infix_invoke`, which resolve names against the invocation registry (user tables override it), enforce arity, and apply nullable-input/empty-propagation semantics.
6. **Semantics.** Invocation modules implement the FHIRPath function surface on top of `nodes.py` value types: quantity math and unit conversion (`FP_Quantity`), tri-state equality/equivalence, temporal precision-aware comparison, choice-type member access, and scope-saving macros (`where`, `select`, `repeat`, `aggregate`, `iif`).
7. **Back to SQL.** UDF wrappers serialize results to Arrow/string shapes (booleans as `true`/`false`, Decimals with forced `.0`, dicts as JSON), apply the choice-type "rescue" ladder when the engine returned falsy, and enforce **row resilience**: data-dependent errors become empty/NULL per row unless `FHIRPATH_STRICT_MODE=1`; `FHIRPathSyntaxError` and `NotImplementedError` propagate per documented policy.

## Dependencies

**Into the package** (who consumes it): `fhir4ds/core.py` (wraps `register_fhirpath`), `fhir4ds/realism/piqi_autocoding.py` and `fhir4ds/realism/benchmark.py`, and conformance runner scripts such as `conformance/scripts/run_fhirpath.py` — per extension.py notes, callers of `register_fhirpath`. Within the package, `duckdb` depends on `engine` (lazy imports of `fhir4ds/fhirpath/engine/invocations/equality.py`, `fhir4ds/fhirpath/engine/invocations/strings.py` regex helpers, `fhir4ds/fhirpath/engine/invocations/filtering.py` `of_type_fn`, `fhir4ds/fhirpath/engine/__init__.py` `type_specifier`, `fhir4ds/fhirpath/engine/nodes.py` value types) to avoid circular imports.

**Out of the package**: `antlr4` (parser runtime), `duckdb`, `pyarrow`/`pyarrow.compute` and `orjson` (udf.py), `python-dateutil` (`nodes.py`, duckdb datetime arithmetic), optional `fhirpathpy` (fallback evaluator), `pytz` (warned-for on DuckDB 2.x). The native engine it mirrors lives in `extensions/fhirpath/src/fhirpath/evaluator.cpp` (outside this package).

## Resources

- R4 model JSON under `fhir4ds/fhirpath/models/r4/` (`valid_fhir_types.json`, `type2Parent.json`, `fhir_type_hierarchy.json`, `fhir_path_to_type.json`, `choiceTypePaths.json`), loaded at import time by `nodes.py` and `fhir_model.py` — a missing file fails the import, not first use.
- Bundled C++ extension binaries under `fhir4ds/fhirpath/duckdb/extensions/` (`fhirpath.duckdb<N>_extension`, selected by DuckDB version); staged copies under `<tempdir>/fhir4ds-ext-cache/`.
- Environment variables: `FHIRPATH_DEBUG` (debug logging), `FHIRPATH_STRICT_MODE` (raise instead of row-resilient empty; read once at import in `udf.py`), `FHIR4DS_REQUIRE_CPP=1` (make native-load failures fatal).
- Generated metadata module `fhir4ds/fhirpath/duckdb/fhir_types_generated.py` (`CHOICE_TYPES` etc., generated by scripts such as `scripts/build_fhirpath_choice_arms.py` per evaluator notes).

## Invariants and traps

- **bool-before-int everywhere.** Python `bool` subclasses `int`; integer checks must reject bool first (engine/__init__.py:14, `nodes.py` equality guards, duckdb/types.py:205, duckdb/functions/math.py:785, udf.py:3154). Reordering silently misclassifies booleans.
- **Tri-state equality.** `equality` returns True/False/None; None means empty/indeterminate, never False, and callers compare `is True`/`is None` (equality.py:48-59). Mixed calendar-vs-UCUM year/month quantity equality is pinned to None by official fixtures (nodes.py:495-496, equality.py:87-89) — do not make it a boolean.
- **Shared-ctx mutation with finally-restore.** Macros (`where`/`select`/`repeat`/`aggregate`/`iif`/`trace`/`defineVariable`) mutate `ctx` (`$this`, `$index`, `vars`, `_chain_defined_vars`) and must restore in `finally`; `doInvoke`'s `AnyAtRoot` path leaks `ctx["$this"]` deliberately-differently from the `Expr` branch (engine/__init__.py:201-214, filtering.py:40, aggregate.py:17-31, misc.py:347-363).
- **Recursion safety.** Deep JSON/expressions have repeatedly blown the Python stack: all UDF evaluation routes through `_eval_with_recursion_budget` (udf.py), `descendants` dedup uses an explicit-stack canonical JSON serializer that must stay iterative (navigation.py:264-279), and `do_eval` converts `RecursionError` to `FHIRPathEvaluationError` (engine/__init__.py:63-67).
- **Memoization is load-bearing.** `_has_invalid_math_literal_operands` is exponential without its memo (~20 operators hung the validity UDF; ≥60 SIGSEGV'd) — udf.py:1316-1323; the pre-memoization provisional `False` is only safe because the recursion is acyclic.
- **Native-parity pins (do not "fix").** `exp`/`ln`/`log`/`sqrt` return raw floats so `toString` uses shortest-round-trip text (math.py:525-533); `now()` strips microseconds and `timeOfDay()` forces `.000` (datetime.py:459-490); the system clock is pinned UTC like native `gmtime_r` (constants.py:16); literal regexes are ASCII `[0-9]` and `\Z`-anchored (misc.py:16-30, 455-465); `is()` empty-input behaviour must stay in lockstep with the C++ `fn_isType` (types.py:73-78); duration conversions route `conv_duration_to_spec` before UCUM tables (misc.py:518-537, conversion.py:676-679).
- **Row-resilience error families.** `_is_valid_empty_result_error` classifies spec-valid-but-empty outcomes by message shape; repeat/repeatAll "infinite loop detected" messages must NOT be added to the allowlist (filtering.py:121-122, udf.py:2748-2753), concat-operator cardinality errors stay invalid, and §6.7 temporal unit violations stay invalid (udf.py:2821-2830).
- **Quantity arithmetic may return `[]`.** `FP_Quantity` division by zero returns the empty collection rather than raising (nodes.py:734-735, 769-770) — callers cannot assume an `FP_Quantity` result type.
- **Temporal constructors return None on invalid input** instead of raising; callers must None-check (nodes.py:1707-1729, 1812-1835, 1983-1999). `FP_TimeBase.plus` raises bare `ValueError` for bad units, which `udf.py` converts to `FHIRPathError` (nodes.py:1484-1489, udf.py:487-495).
- **Empty-string vs empty-collection asymmetry.** `substring` returns `''` for length ≤ 0 but `[]` for out-of-range start (strings.py:220-229, duckdb/functions/string.py:232-242); `join` of an empty collection returns empty, not `''` (strings.py:341-345).
- **Type-hierarchy merge order is load-bearing.** `type2Parent.json` must layer over the legacy hierarchy or `Account is Resource` regresses (fhir_model.py:131-135, nodes.py:2435-2442).
- **`ASTPathListener.__getattribute__` intercepts every attribute access** and must fall through to `object.__getattribute__` for non-listener names; any change here is high-risk (ASTPathListener.py:41-55). New grammar rules needing `text` in the AST must be added to `has_node_type_text` (ASTPathListener.py:8-14).
- **DuckDB extension loading.** `_function_exists` must fully drain results (`fetchall`) or DuckDB 2.x blocks later `create_function` (extension.py:264-276); existing `fhirpath*` function names force the Python-UDF path; staged bundles are digest-validated and published atomically (extension.py:102-145).
- **Choice-type rescues defer to the engine.** Every rescue in `udf.py` returns None/[] ("guard-on-empty") rather than clobbering a correct engine result (udf.py:1951, 2074-2095); the rescue ladder only fires on falsy engine results — note that a falsy result like `0` is silently replaceable (udf.py:3118-3128).
- **Three parallel implementations of many functions exist** — engine invocations, duckdb/functions direct helpers, and duckdb/macros SQL — with deliberately different strictness; the duckdb `to_quantity` returns a dict while the engine's returns an `FP_Quantity` (conversion.py:711-722 vs misc.py:469).

## Open questions

- Several `fhir4ds/fhirpath/duckdb/functions` and `fhir4ds/fhirpath/duckdb/operators.py` helper surfaces have **no non-test production caller** beyond the barrel re-export in `fhir4ds/fhirpath/duckdb/functions/__init__.py` — whether they are a public API, a parity-test surface, or vestigial is unresolved (notes: filter.py#L1-500.md, math.py#L501-1000.md, string.py#L1-500.md, operators.py#L501-670.md, typecheck.py.md, existence.py#L1-500.md, datetime.py#L501-1000.md, collection.py.md).
- The `is_fn` empty-input behaviour in `fhir4ds/fhirpath/engine/invocations/types.py` returns `[]`, while the package AGENTS.md FP-15 HISTORIAN entry records a change to return false for missing paths after type-specifier validation — possible divergence to check (notes: types.engine_invocations.py.md).
- `combine_fn` compares its `preserve_order` parameter against `[]` (an empty list) — dead/odd logic; whether the dispatcher can ever pass `[]` was not established (notes: combining.py.md).
- Whether `escape`/`unescape`/`matchesFull` belong to a FHIRPath spec version or are project extensions is unknown (notes: strings.py#L1-500.md).
- Who consumes the finished AST dict from `ASTPathListener` downstream, and the full semantics of the `nullable_input` vs `nullable` invocation keys, live in files without notes (notes: ASTPathListener.py.md, __init__.py.md).
- The lifecycle of `Constants.reset`/`SystemTime.reset` between evaluations (no non-test caller found) is not established (notes: constants.py.md).
- `resolve()` has no arity entry in the invocation table, unlike its siblings — intentional or not is unknown (notes: navigation.py.md).
- Several files referenced everywhere were **not documented** by any notes file in this set: `fhir4ds/fhirpath/__init__.py` (the package entry point that `util.py` and `constants.py` notes reference), `fhir4ds/fhirpath/engine/invocations/__init__.py` (the invocation/operator registry), `fhir4ds/fhirpath/duckdb/__init__.py`, `fhir4ds/fhirpath/duckdb/errors.py`, `fhir4ds/fhirpath/duckdb/functions/__init__.py`, `fhir4ds/fhirpath/duckdb/macros/__init__.py`, and `fhir4ds/fhirpath/duckdb/fhir_types_generated.py`. Their contents are known only from references in other notes.
- Partially covered files (tail slices had no notes): `fhir4ds/fhirpath/duckdb/extension.py` (lines 501-510), `fhir4ds/fhirpath/duckdb/functions/filter.py` (lines 501-636, including `of_type`/`infer_fhir_type`), `fhir4ds/fhirpath/duckdb/functions/typecheck.py` is complete but `conversion.py`'s `to_date` signature start (line ~494-501) was skipped, and `fhir4ds/fhirpath/engine/evaluators/__init__.py`'s reduce-factory head (lines ~440-500) was not read (notes: extension.py#L1-500.md, filter.py#L1-500.md, conversion.py#L1-500.md, __init__.py#L1-500.md).

