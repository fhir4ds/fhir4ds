# fhir4ds.fhirpath — architecture
Part of: [fhir4ds](../../../AGENTS.md).

The FHIRPath evaluation package. It contains two parallel evaluation stacks —
the Python fallback engine (`fhir4ds/fhirpath/engine/`) and the DuckDB integration layer
(`fhir4ds/fhirpath/duckdb/`) — plus the ANTLR-based parser (`fhir4ds/fhirpath/parser/`) and R4 model JSON data
(`fhir4ds/fhirpath/models/r4/`). Native↔fallback parity with the C++ extension is an explicit
recurring contract in the code comments.

## Purpose

Implements FHIRPath parsing and evaluation over FHIR resource dicts, exposed
to SQL through DuckDB scalar UDFs, SQL macros, and an optional compiled C++
extension binary that is preferred when loadable.

## Module map

### `fhir4ds/fhirpath/parser/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/fhirpath/parser/ASTPathListener.py` | ANTLR parse-tree listener that builds a plain-dict AST with a parent stack while generated listener callbacks fire | `ASTPathListener`, `has_node_type_text` |

The listener wraps every enter/exit callback dynamically via `__getattribute__`,
pushing dict nodes onto a parent stack; the parser package consumes the finished
dict AST. (No notes cover `fhir4ds/fhirpath/parser/__init__.py` itself.)

### `fhir4ds/fhirpath/engine/`

The Python fallback engine core: dispatch, values, type metadata, errors.

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/fhirpath/engine/__init__.py` | Recursive AST evaluator dispatcher, function-invocation dispatch, argument type checks, type-specifier resolution | `do_eval`, `doInvoke`, `infix_invoke`, `make_param`, `type_specifier`, `param_check_table` |
| `fhir4ds/fhirpath/engine/errors.py` | Canonical FHIRPath exception hierarchy plus Levenshtein-based field-name suggestions | `FHIRPathError`, `FHIRPathSyntaxError`, `FHIRPathTypeError`, `FHIRPathEvaluationError`, `suggest_field_name` |
| `fhir4ds/fhirpath/engine/nodes.py` | Value node classes (temporal literals, Quantity, resource wrappers, type info) and R4 model JSON loading | `FP_Quantity`, `FP_Date`, `FP_DateTime`, `FP_Time`, `FP_TimeBase`, `ResourceNode`, `TypeInfo`, `_load_json` |
| `fhir4ds/fhirpath/engine/util.py` | Shared value unwrapping/coercion and collection helpers | `get_data`, `parse_value`, `is_true`, `arraify`, `is_empty`, `is_number`, `set_paths` |

These four cooperate as the spine: `do_eval` dispatches AST nodes to evaluators;
evaluators produce `ResourceNode`/`FP_*` values described by `nodes.py`; `util.py`
normalizes values at every boundary; `errors.py` is the one error vocabulary both
engines import. `nodes.py` loads `fhir4ds/fhirpath/models/r4/` JSON at import time.

### `fhir4ds/fhirpath/engine/evaluators/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/fhirpath/engine/evaluators/__init__.py` | One evaluator per ANTLR node type (literals, invocations, operators) plus the terminal dispatch dict; shared FHIRPath string unescaping; member-access closure resolving choice types and primitive extensions | `evaluators` (dict), `member_invocation`, `invocation_expression`, `create_reduce_member_invocation`, `_unescape_fhirpath_string`, `polarity_expression` |

Each function handles one node-type string and is looked up from the `evaluators`
dispatch dict by the engine's `do_eval`; member access goes through the reduce
factory that resolves choice-type arms from the model's declared arms.

### `fhir4ds/fhirpath/engine/invocations/`

FHIRPath functions and operators, one module per spec section, registered by
name (with arity tables) in `fhir4ds/fhirpath/engine/invocations/__init__.py`.

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/fhirpath/engine/invocations/aggregate.py` | `aggregate()` fold with sentinel-based scope save/restore | `aggregate_macro` |
| `fhir4ds/fhirpath/engine/invocations/collections.py` | `sort()`, `comparable()`, `contains`/`in` membership operators | `sort_fn`, `comparable`, `contains`, `inn`, `DescendingSortMarker` |
| `fhir4ds/fhirpath/engine/invocations/combining.py` | union (`|`, `union()`), `combine()`, `exclude()` | `union_op`, `combine_fn`, `exclude_fn` |
| `fhir4ds/fhirpath/engine/invocations/constants.py` | Pinned UTC system clock and per-evaluation constants (today/now/timeOfDay) | `SystemTime`, `Constants` |
| `fhir4ds/fhirpath/engine/invocations/datetime.py` | `lowBoundary()`/`highBoundary()`/`precision()` and memoized `now()`/`today()`/`timeOfDay()` | `lowBoundary`, `highBoundary`, `precision`, `now`, `today`, `timeOfDay` |
| `fhir4ds/fhirpath/engine/invocations/equality.py` | §6.1 equality/§6.2 equivalence tri-state semantics, Quantity unit conversion, ordering comparisons | `equality`, `equivalence`, `typecheck`, `_compare`, `lt`, `gt`, `lte`, `gte`, `equal`, `unequal`, `equival`, `unequival` |
| `fhir4ds/fhirpath/engine/invocations/existence.py` | §5.1 existence/quantifier functions, subsetOf/supersetOf, distinct, hasValue/getValue | `empty_fn`, `count_fn`, `exists_macro`, `all_macro`, `distinct_fn`, `subset_of`, `has_value_fn`, `get_value_fn` |
| `fhir4ds/fhirpath/engine/invocations/filtering.py` | §5.2 where/select/repeat/repeatAll/ofType/extension plus subsetting helpers | `where_macro`, `select_macro`, `repeat_macro`, `repeat_all_macro`, `of_type_fn`, `extension`, `single_fn` |
| `fhir4ds/fhirpath/engine/invocations/logic.py` | §6.5 three-valued or/and/xor/implies truth tables | `or_op`, `and_op`, `xor_op`, `implies_op`, `_singleton_boolean` |
| `fhir4ds/fhirpath/engine/invocations/math.py` | §5.7 math functions and arithmetic with quantity-aware rounding | `ceiling`, `floor`, `rround`, `sqrt`, `power`, `exp`, `ln`, `log`, `truncate` |
| `fhir4ds/fhirpath/engine/invocations/misc.py` | `iif`, `trace`, `defineVariable`, §5.5 scalar conversions, `convertsTo*` family, `conformsTo` | `iif_macro`, `trace_fn`, `define_variable`, `to_integer`, `to_string`, `to_date_time`, `to_quantity`, `create_converts_to_fn`, `conforms_to` |
| `fhir4ds/fhirpath/engine/invocations/navigation.py` | §5.8 children/descendants/resolve and SQL-on-FHIR key helpers | `children`, `descendants`, `resolve`, `create_reduce_children`, `get_resource_key`, `get_reference_key` |
| `fhir4ds/fhirpath/engine/invocations/strings.py` | §5.6 string functions plus regex-safety/PCRE-translation machinery | `matches`, `replace_matches`, `_compile_regex`, `_validate_regex`, `_translate_named_groups`, `index_of`, `substring`, `length` |
| `fhir4ds/fhirpath/engine/invocations/subsetting.py` | §5.3.8 `intersect()` | `intersect_fn` |
| `fhir4ds/fhirpath/engine/invocations/types.py` | §6.3 `type()`/`is()`/`as()` reflection and choice-primitive assertions | `type_fn`, `is_fn`, `as_fn`, `_is_any_type`, `_matches_unqualified_choice_primitive` |

Every module exposes plain functions registered by the invocation table; modules
cross-call each other lazily (e.g. equality is imported inside combining,
existence, filtering, navigation, subsetting) to avoid circular imports.

### `fhir4ds/fhirpath/duckdb/`

The DuckDB integration layer: a second Python evaluator, vectorized UDFs,
macros, and native-extension loading.

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/fhirpath/duckdb/extension.py` | Registers FHIRPath UDFs/macros, preferring a bundled C++ extension binary; staging cache and strict mode | `register_fhirpath`, `_try_load_bundled_cpp_extension`, `_is_cpp_extension_loaded`, `set_debug_logging` |
| `fhir4ds/fhirpath/duckdb/evaluator.py` | `FHIRPathEvaluator`: literal prechecks, compilation, fhirpathpy-based evaluation with built-in let/variable fallback | `FHIRPathEvaluator`, `compile`, `evaluate`, `_has_out_of_range_integer_literal`, `_strip_comments_for_precheck` |
| `fhir4ds/fhirpath/duckdb/udf.py` | Arrow/PyArrow UDF layer: validity prechecks, recursion budgets, choice-type rescues, row-resilient scalar/typed UDFs, repeat traversal | `fhirpath_scalar`, `fhirpath_is_valid_udf`, `_get_compiled_evaluator`, `_eval_with_recursion_budget`, `_resolve_choice_type_assertion_any`, `fhirpath_repeat_udf` |
| `fhir4ds/fhirpath/duckdb/collection.py` | DuckDB-layer collection semantics: list-backed collection, empty sentinel, propagation helpers | `FHIRPathCollection`, `EmptyCollectionSentinel`, `EMPTY`, `wrap_as_collection` |
| `fhir4ds/fhirpath/duckdb/context.py` | Evaluation context dataclass with scoped variable/environment lookup | `EvaluationContext`, `create_context` |
| `fhir4ds/fhirpath/duckdb/errors.py` | Re-exports the engine error hierarchy for the DuckDB layer | `FHIRPathError`, `FHIRPathSyntaxError`, `FHIRPathEvaluationError` |
| `fhir4ds/fhirpath/duckdb/fhir_model.py` | Builds the fhirpathpy model dict (choice types, path2Type, hierarchy) as a thread-safe singleton | `build_fhir_model`, `get_fhir_model` |
| `fhir4ds/fhirpath/duckdb/operators.py` | DuckDB-layer operator helpers over `FHIRPathCollection` with registry dicts | `equals`, `equivalent`, `membership`, `contains`, `ALL_OPERATORS` |
| `fhir4ds/fhirpath/duckdb/types.py` | FHIRPathType enum, Arrow↔FHIRPath type mapping, `Resource` wrapper | `FHIRPathType`, `TypeInfo`, `Resource`, `infer_fhirpath_type` |
| `fhir4ds/fhirpath/duckdb/functions/conversion.py` | Pure-Python type-system helpers and scalar converters (separate surface from engine misc) | `is_type`, `as_type`, `to_string`, `to_integer`, `to_date_time`, `to_quantity` |
| `fhir4ds/fhirpath/duckdb/functions/datetime.py` | Precision-tracking temporal value classes, literal parsers, duration arithmetic, comparisons | `FHIRDate`, `FHIRDateTime`, `FHIRTime`, `FHIRDuration`, `DateTimeLiteral`, `DateTimeArithmetic`, `DateTimeComparisons` |
| `fhir4ds/fhirpath/duckdb/functions/existence.py` | Direct §5.1 existence helpers over collections | `empty`, `exists`, `all_true`, `any_true`, `count`, `distinct`, `EXISTENCE_FUNCTIONS` |
| `fhir4ds/fhirpath/duckdb/functions/filter.py` | Direct §5.2/§5.3 filtering/projection/subsetting helpers | `where`, `select`, `repeat`, `repeat_all`, `first`, `tail`, `of_type` |
| `fhir4ds/fhirpath/duckdb/functions/math.py` | Direct math helper surface plus `MATH_FUNCTIONS`/`MATH_OPERATORS` registries | `add`, `divide`, `div`, `mod`, `sum_fn`, `round_fn`, `MathFunctions`, `MATH_FUNCTIONS` |
| `fhir4ds/fhirpath/duckdb/functions/string.py` | Direct §5.6 string helpers with ReDoS guards and registry | `matches`, `replace_matches`, `split`, `join`, `concatenate`, `STRING_FUNCTIONS` |
| `fhir4ds/fhirpath/duckdb/functions/typecheck.py` | DuckDB-layer `is()`/`as()`/`type()` helpers over generated type metadata | `is_type`, `as_type`, `type_fn`, `resolve_polymorphic_field` |
| `fhir4ds/fhirpath/duckdb/macros/conversion.py` | Tier-1 SQL macros for conversion functions (plain CASTs) | `register_conversion_macros` |
| `fhir4ds/fhirpath/duckdb/macros/logical.py` | Tier-1/2 SQL macros for logical operators | `register_logical_macros` |
| `fhir4ds/fhirpath/duckdb/macros/math.py` | Tier-1 SQL macros for math functions wrapping DuckDB builtins | `register_math_macros` |
| `fhir4ds/fhirpath/duckdb/macros/string.py` | Tier-1 SQL macros for string functions (0-based→1-based conversion) | `register_string_macros` |

The duckdb layer cooperates in two tiers: `extension.py` tries the native C++
binary first and falls back to Python UDFs from `udf.py` (which drive
`evaluator.py` and lazily call into the engine invocations) plus the macros/ SQL macros; the functions/ modules are a parallel direct-helper surface re-exported
through `fhir4ds/fhirpath/duckdb/functions/__init__.py`, largely mirroring engine
implementations (several notes could not find non-test production callers for them).

### `fhir4ds/fhirpath/models/r4/`

Data-only: `choiceTypePaths.json`, `type2Parent.json`, `fhir_type_hierarchy.json`,
`fhir_path_to_type.json`, `valid_fhir_types.json`, `path2Type.json`,
`pathsDefinedElsewhere.json` — loaded at import time by `nodes.py` and `fhir_model.py`.

## How it fits together

1. Registration: `register_fhirpath` (in `fhir4ds/fhirpath/duckdb/extension.py`) first tries to LOAD the bundled C++ extension for the running DuckDB version; if unavailable it registers Python UDFs from `fhir4ds/fhirpath/duckdb/udf.py` and SQL macros from `fhir4ds/fhirpath/duckdb/macros/`.
2. Compile: a UDF call goes through the LRU-cached `_get_compiled_evaluator` (`fhir4ds/fhirpath/duckdb/udf.py:499`), which runs static literal/arity/regex prechecks then compiles via `FHIRPathEvaluator.compile` (`fhir4ds/fhirpath/duckdb/evaluator.py`).
3. Parse: the evaluator prefers the in-repo parser package, whose `ASTPathListener` (`fhir4ds/fhirpath/parser/ASTPathListener.py`) builds a dict AST; a fhirpathpy fallback covers bare-variable forms.
4. Evaluate: `do_eval` (`fhir4ds/fhirpath/engine/__init__.py`) dispatches each AST node via the `evaluators` dict (`fhir4ds/fhirpath/engine/evaluators/__init__.py`); functions dispatch through `doInvoke` to the invocation registry in `fhir4ds/fhirpath/engine/invocations/__init__.py`.
5. Values: navigation and member access produce `ResourceNode`s (`fhir4ds/fhirpath/engine/nodes.py`); temporal/quantity literals are `FP_Date`/`FP_DateTime`/`FP_Time`/`FP_Quantity` with unit-aware equality and conversion.
6. Semantics: operators and functions implement tri-state equality (`fhir4ds/fhirpath/engine/invocations/equality.py`), three-valued logic (`logic.py`), and empty-propagation throughout; scopes (`$this`, `$index`, `vars`) are saved/restored in `finally` blocks by the macros (`filtering.py`, `existence.py`, `aggregate.py`, `misc.py`).
7. Result: UDF wrappers serialize results to JSON/text (`fhir4ds/fhirpath/duckdb/udf.py`), apply choice-type rescues only when the engine result is falsy, and swallow data-dependent errors unless `FHIRPATH_STRICT_MODE` is set (row resilience).

## Dependencies

**In (repo):** the package is consumed by the DuckDB extension registration path
(`fhir4ds/fhirpath/duckdb/extension.py` is called from core registration code)
and by conformance tooling (per notes, `register_fhirpath` is also called by
conformance scripts). `fhir4ds/fhirpath/engine/errors.py` is deliberately placed
so parser and duckdb layers can import errors without upward dependencies.

**Out (repo-internal):** engine modules import from `fhir4ds/fhirpath/engine/nodes.py`
and `fhir4ds/fhirpath/engine/util.py`; duckdb modules lazily import engine
invocations (equality, strings, filtering) to avoid circular imports;
`fhir4ds/fhirpath/duckdb/fhir_model.py` reads generated data in
`fhir4ds/fhirpath/duckdb/fhir_types_generated.py` and the models/r4 JSON.

**External:** `antlr4` (parser runtime), `duckdb`, `pyarrow`, `orjson`, `dateutil`
(`relativedelta`), optional `fhirpathpy` fallback.

## Resources

- Model JSON data under `fhir4ds/fhirpath/models/r4/` — read at **import time** by `fhir4ds/fhirpath/engine/nodes.py:24` and `fhir4ds/fhirpath/duckdb/fhir_model.py:38`.
- Bundled extension binaries under `fhir4ds/fhirpath/duckdb/extensions/` — selected by DuckDB version (`fhir4ds/fhirpath/duckdb/extension.py:215`) and staged into a content-addressed temp cache (`fhir4ds/fhirpath/duckdb/extension.py:156`).
- `choiceTypePaths.json` read via `nodes._load_json` by the evaluators module (FHIR4-120).
- Environment variables: `FHIRPATH_STRICT_MODE` (read once at `fhir4ds/fhirpath/duckdb/udf.py:42`), `FHIR4DS_REQUIRE_CPP` (checked in four separate native-load failure paths in `fhir4ds/fhirpath/duckdb/extension.py`), `FHIRPATH_DEBUG`.

## Invariants and traps

- Native↔fallback shape parity is a hard contract: `now()` strips microseconds and `timeOfDay()` forces ".000" to match the C++ output shape (`fhir4ds/fhirpath/engine/invocations/datetime.py:459`, `fhir4ds/fhirpath/engine/invocations/datetime.py:483`).
- Tri-state equality: `None` means empty/indeterminate, never `False`; callers compare `is True` / `is None` (`fhir4ds/fhirpath/engine/invocations/equality.py:48`). Mixed calendar-vs-UCUM year/month equality is deliberately `None`, pinned by official R4 fixtures (`fhir4ds/fhirpath/engine/nodes.py:495`).
- Bool must be checked before int everywhere (`isinstance(True, int)` is True): `fhir4ds/fhirpath/engine/__init__.py:14`, `fhir4ds/fhirpath/engine/util.py:71`, `fhir4ds/fhirpath/duckdb/types.py:205`, `fhir4ds/fhirpath/duckdb/functions/math.py:785`.
- Integer literals are 32-bit per FHIRPath: out-of-range raises in the engine (`fhir4ds/fhirpath/engine/evaluators/__init__.py` number_literal, FP-18) and prechecks allow `-(2147483648)` only in unary-minus context (`fhir4ds/fhirpath/duckdb/evaluator.py:256`).
- The regex ASCII rule: literal regexes must use `[0-9]` and `\Z` anchors — Python `$` matches before a trailing newline and `\d` is Unicode-aware, both diverging from native (`fhir4ds/fhirpath/engine/invocations/misc.py:16`).
- Scope mutation discipline: `where`/`select`/`repeat`/`aggregate`/`all`/`trace` mutate the shared ctx and restore it in `finally` blocks; callers holding references into `ctx["vars"]` see a mutated view (`fhir4ds/fhirpath/engine/invocations/filtering.py:40`).
- repeat/repeatAll infinite-loop guards raise FHIRPathError with messages that must match native exactly and must NOT be added to the UDF `_is_valid_empty_result_error` allowlist (`fhir4ds/fhirpath/engine/invocations/filtering.py:121`, `fhir4ds/fhirpath/duckdb/udf.py:2748`).
- The math-literal-operand validity scan must stay memoized: unmemoized it is exponential and SIGSEGV'd the fallback `fhirpath_is_valid` UDF (`fhir4ds/fhirpath/duckdb/udf.py:1316`).
- Recursion budgets: all UDF evaluation routes through `_eval_with_recursion_budget`; budgets above 20000 must run on a dedicated worker thread with sized stack, never raised in-place on CPython ≤3.10 (`fhir4ds/fhirpath/duckdb/udf.py:263`).
- `conv_duration_to_spec` must be tried before `conv_unit_to` — reordering changes year/month conversion factors (spec table: 1 year = 365 d, 1 month = 30 d) (`fhir4ds/fhirpath/duckdb/functions/conversion.py:676`, `fhir4ds/fhirpath/engine/invocations/misc.py:518`).
- `exp`/`ln`/`log`/`sqrt` return raw floats deliberately (shortest-round-trip text per FP-11); do not re-wrap in Decimal (`fhir4ds/fhirpath/engine/invocations/math.py:525`).
- `round` normalizes negative zero to positive zero; `-0.0` must never leak (`fhir4ds/fhirpath/engine/invocations/math.py:647`).
- `type2Parent.json` merge order is load-bearing: canonical R4 first, legacy generated hierarchy after — reversing it reintroduces the FP-15 bug (`fhir4ds/fhirpath/duckdb/fhir_model.py:131`, `fhir4ds/fhirpath/engine/nodes.py:2435`).
- Choice arms resolve only from the model's *declared* arms; a name-prefix heuristic misfires on ordinary elements like birthDate (FHIR4-120, `fhir4ds/fhirpath/engine/evaluators/__init__.py:442`). Choice-type rescues in the UDF layer must return None (defer to engine) rather than clobber correct results (`fhir4ds/fhirpath/duckdb/udf.py:2074`).
- Children projection mangles element names containing underscores anywhere (`fullPath.replace("_", "")`), not just primitive-extension prefixes (`fhir4ds/fhirpath/engine/invocations/navigation.py:147`).
- `_iterative_canonical_json` must stay iterative — the recursive version it replaced caused RecursionError on ~500-deep resources (`fhir4ds/fhirpath/engine/invocations/navigation.py:264`).
- `FHIRPathCollection` shares the caller's list by reference when constructed from a plain list; only `to_list` copies (`fhir4ds/fhirpath/duckdb/collection.py:77`).
- Macro registration uses `CREATE MACRO IF NOT EXISTS`: editing a macro body does not take effect on a reused connection that already registered the old definition (`fhir4ds/fhirpath/duckdb/macros/conversion.py:21`).
- SQL macros shadowing builtins must qualify with `system.` or they recurse infinitely (`fhir4ds/fhirpath/duckdb/macros/math.py:23`); FHIRPath 0-based indices need +1 conversion in SQL macros (`fhir4ds/fhirpath/duckdb/macros/string.py:53`).
- `_function_exists` must fully drain DuckDB results (fetchall) or DuckDB 2.0 blocks `create_function` with ResourceInUse (`fhir4ds/fhirpath/duckdb/extension.py:310`).
- `SystemTime` pins UTC deliberately to mirror native `gmtime_r`; do not "fix" to local time (`fhir4ds/fhirpath/engine/invocations/constants.py:16`).
- `FHIRPathTypeError`'s constructor has expression as the *fourth* positional parameter, unlike the base class — passing expression second silently sets expected_type (`fhir4ds/fhirpath/engine/errors.py:78`).
- The engine has three different "failure" shapes in one ordering function: raise / None / empty (`fhir4ds/fhirpath/engine/invocations/equality.py:780`).

## Open questions

- Which dispatcher (if any) consumes the DuckDB direct-helper registries at runtime — `ALL_OPERATORS` (`fhir4ds/fhirpath/duckdb/operators.py:641`), `MATH_FUNCTIONS`/`MATH_OPERATORS`, `STRING_FUNCTIONS`, `EXISTENCE_FUNCTIONS` — had no non-test callers found in the notes; these surfaces may be test/parity-only (raised across `fhir4ds/fhirpath/duckdb/operators.py`, `fhir4ds/fhirpath/duckdb/functions/math.py`, `fhir4ds/fhirpath/duckdb/functions/string.py`, `fhir4ds/fhirpath/duckdb/functions/existence.py` notes).
- Whether the engine's `is_fn` empty-input `[]` was superseded by the FP-15 "missing is Integer → false" change described in the package AGENTS.md; the code as noted still returns `[]` (`fhir4ds/fhirpath/engine/invocations/types.py:78` note).
- `escape()`/`unescape()`/`matchesFull()` are not in FHIRPath v2.0.0 §5.6; whether they are project extensions or target a future spec version is not established (`fhir4ds/fhirpath/engine/invocations/strings.py` note).
- Why `combine_fn` compares `preserve_order` to `[]` rather than falsiness — possibly historical; no caller exercises that value (`fhir4ds/fhirpath/engine/invocations/combining.py:13` note).
- Whether `Constants.reset`/`SystemTime.reset` is called between evaluations in production, or `eval_constants` is reused, is not established (`fhir4ds/fhirpath/engine/invocations/constants.py` note).
- The relationship between `fhir4ds/fhirpath/duckdb/extension.py`'s `register_fhirpath` and the separate `duckdb_fhirpath_py` package's own implementation (duplicate vs re-export) could not be established (`fhir4ds/fhirpath/duckdb/extension.py` note).
- `FHIRPathTypeError`, `FHIRPathNotFoundError`, `FHIRPathResourceError` have no non-test raiser found; reserved-for-future or dynamically raised is unknown (`fhir4ds/fhirpath/engine/errors.py` note).
- Whether the C++ native extension mirrors the exact error classes/messages of `fhir4ds/fhirpath/engine/errors.py` was not established from the notes.

