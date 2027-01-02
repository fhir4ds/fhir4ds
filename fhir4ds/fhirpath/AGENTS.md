# fhir4ds/fhirpath — working notes

Working rules for editing the FHIRPath package. Architecture overview: [docs/architecture/fhir4ds__fhirpath.md](../../docs/architecture/fhir4ds__fhirpath.md).

## Where things are

- `fhir4ds/fhirpath/parser/` — ANTLR listener building the dict AST (`ASTPathListener.py`).
- `fhir4ds/fhirpath/engine/` — pure-Python evaluator: `__init__.py` (`do_eval`, `doInvoke`, `infix_invoke`), `nodes.py` (value types: `FP_Quantity`, `FP_Date`/`FP_DateTime`/`FP_Time`, `ResourceNode`, `TypeInfo`), `util.py`, `errors.py`; `fhir4ds/fhirpath/engine/evaluators/` (per-node-type dispatch), `fhir4ds/fhirpath/engine/invocations/` (one module per FHIRPath function family, registered by name/arity in `fhir4ds/fhirpath/engine/invocations/__init__.py`).
- `fhir4ds/fhirpath/duckdb/` — SQL integration: `extension.py` (native-extension LOAD vs Python UDF registration), `udf.py` (scalar/validity/typed UDFs, prechecks, recursion budgets), `evaluator.py` (`FHIRPathEvaluator`), plus `collection.py`/`context.py`/`fhir_model.py`/`operators.py`/`types.py`; `fhir4ds/fhirpath/duckdb/functions/` (direct Python helpers), `fhir4ds/fhirpath/duckdb/macros/` (SQL macros).
- Data: `fhir4ds/fhirpath/models/r4/*.json` (loaded at import time — missing files fail the import); generated `fhir4ds/fhirpath/duckdb/fhir_types_generated.py`; bundled native binaries under `fhir4ds/fhirpath/duckdb/extensions/`.

## Rules to keep

- **bool before int.** Every numeric check must reject `bool` first (`isinstance(True, int)` is True in Python): engine/__init__.py:14, duckdb/types.py:205, duckdb/functions/math.py:785, udf.py:3154.
- **Tri-state equality.** `equality`/`FP_Quantity.__eq__` return None for empty/indeterminate; callers compare `is True`/`is None`. Mixed calendar-vs-UCUM year/month stays None (official fixtures pin it) — nodes.py:495-496, equality.py:87-89.
- **Macro scope hygiene.** `where`/`select`/`repeat`/`aggregate`/`iif`/`trace` mutate shared `ctx` (`$this`, `$index`, `vars`, `_chain_defined_vars`) and must restore prior values in `finally`, using the sentinel pattern (`missing = object()`), never `None` — aggregate.py:2,17-31, filtering.py:40.
- **Native↔fallback parity pins.** The C++ engine (`extensions/fhirpath/src/fhirpath/evaluator.cpp`) is the shape authority: `exp`/`ln`/`log`/`sqrt` stay raw floats (math.py:525-533); `now()`/`timeOfDay()` output shapes fixed (datetime.py:459-490); UTC-pinned clock (constants.py:16); ASCII `\Z`-anchored literal regexes (misc.py:16-30); duration conversion order `conv_duration_to_spec` then UCUM (misc.py:518-537); `_FIELD_NAME_COMPLEX_TYPES`/`_BACKBONE_ELEMENT_FIELDS` in lockstep with native (nodes.py:2177-2197).
- **Recursion budgets are mandatory.** New UDF evaluation paths must route through `_eval_with_recursion_budget`; new deep-structure serializers must be iterative (navigation.py:264-279). The math-literal-operand precheck must keep its memo (udf.py:1316-1323) — unmemoized it is exponential and SIGSEGVs. Keep recursion-limit ownership and restoration synchronized across DuckDB workers. See [the recursion-budget invariant](../../docs/reference/invariants-fhir4ds__fhirpath.md#FHIR4-143-CI).
- **Row-resilience classification.** Do not add repeat/repeatAll "infinite loop detected" messages to `_is_valid_empty_result_error` (udf.py:2748-2753); match error families by message SHAPE, not operand substrings (QA-14-001, udf.py:2733-2754).
- **DuckDB extension loading.** `_function_exists` must `fetchall()` (DuckDB 2.x connection-busy trap, extension.py:264-276); honour `FHIR4DS_REQUIRE_CPP` for fatal failures; staged bundles stay digest-validated and atomically published (extension.py:102-145).
- **Boundaries keep the input type.** `lowBoundary(p)`/`highBoundary(p)` return `FP_Date`/`FP_DateTime`/`FP_Time` (never `@`-prefixed strings), in both engines; a Time renders without `T` (`@T10:30.highBoundary(9)` = `10:30:59.999`). A precision that is not an Integer literal, a Boolean input, or more than one input item is empty on both engines (§5.2.8). A precision-0 Decimal result is an `FP_IntegerPrecisionBoundary` and renders without `.0` (official `1.587.lowBoundary(0)` = `1`), through `toString()` too. A `null` precision is an omitted one, and a precision beyond the finest unit of the type (millisecond, 17) is taken at that unit; a Date widens to a DateTime at every precision beyond day (`@2014.lowBoundary(17)` = `2014-01-01T00:00:00.000+14:00`) (`datetime.py::_normalize_precision`).
- **Equivalence never compares binary64.** Same-unit and cross-unit Quantity `~` use exact Decimal text arithmetic (`fpDecMul`/`compareDecimalText`, `equality.py::_quantities_equivalent`); the half-width boundary is strictly `<`. Multi-item `~` finds a perfect matching (Kuhn), never a greedy first match (§6.1.2 "not order dependent"); the pair verdicts are computed once into an n×n matrix (`equality.py::_perfect_matching`), never re-evaluated on the augmenting paths.
- **Root-less calls are dedicated nodes.** A standalone `ofType(...)`/`extension(...)` must parse to `OfTypeCall`/`ExtensionCall` in `parser.cpp` (implicit context input); a plain `FunctionCall` named `ofType` evaluates to empty.
- **Guard-on-empty for choice-type rescues.** Rescue helpers return None/[] to defer to the engine rather than clobbering correct results (udf.py:1951, 2074-2095); single-option `CHOICE_TYPES` entries are plain fields, never choices (udf.py:1550).
- **Deferred imports across layers.** duckdb modules import engine helpers inside function bodies to avoid circular imports (e.g. duckdb/collection.py:21-23, subsetting.py:3, operators.py:632) — keep that pattern when adding cross-layer calls.
- Regex-dialect pins for the Python fallback are per interpreter: Python 3.11 made a mid-expression global flag an error and added possessive quantifiers. Write such pins through ``_py_re_311()`` in ``duckdb/tests/integration/test_string_transform_parity.py``; the native engine does not move.
- **FHIR R4 §2.9.1.6 is `~` only.** For equivalence a datatype ignores `id`, a Coding is its `system` + `code`, two CodeableConcepts are a non-empty intersection of equivalent codings (`equality.py::_codings_equivalent`, `_codeable_concepts_equivalent`); `=` compares every child.
- **A primitive SPECIFIER is exact, a datatype specifier is a subtype test.** `gender.ofType(string)` is empty (fixture), `id.ofType(Element)` is `id` (R4 primitives derive from Element), keyed on the specifier in `types.py::as_fn` and `filtering.py::of_type_fn`. Datatypes come from `models/r4/path2Type.json` (`TypeInfo.R4_PATH_TO_TYPE`, `r4_element_type`); an element NAME decides only when every R4 occurrence is a datatype and the object's keys fit it (the table omits backbones).
- **Mass is one exact UCUM table.** `[lb_av]` = 0.45359237 kg, `[oz_av]` = 0.028349523 kg (`FP_Quantity._g_mg_conversion_factor`); never round a conversion to a whole unit. An invalid unit makes `=` empty on either side (§6.1.1).
- **Temporal regexes end in `\Z`.** `dateRE`/`dateTimeRE`/`timeRE` in `nodes.py`; `$` also matches before a trailing newline.
- **UCUM `a` is the Julian year: 365.25 d = 31557600 s, `mo` = a/12 = 2629800 s** (`nodes.py` UCUM table and the native `ucum_units.hpp`, one value in both; 365 × 86400 is not it). The calendar KEYWORD `year` stays 365 d / 31536000 s for unanchored conversion (§5.5.7); never merge the two tables.
## Traps

- Temporal constructors (`FP_Date`/`FP_Time`/`FP_DateTime`) return **None** for invalid input instead of raising — always None-check (nodes.py:1707-1729, 1812-1835, 1983-1999); `FP_TimeBase.plus` raises bare `ValueError`, not `FHIRPathError` (nodes.py:1484-1489).
- `FP_Quantity` division by zero returns `[]`, not an exception (nodes.py:734-735).
- Empty-string vs empty-collection: `substring` returns `''` for length ≤ 0 but `[]` for bad start (strings.py:220-229); `join` of empty returns empty, not `''` (strings.py:341-345).
- Type-hierarchy merge order is load-bearing: `type2Parent.json` layers over the legacy hierarchy (fhir_model.py:131-135, nodes.py:2435-2442) — reordering reintroduces the `Account is Resource` bug.
- Three parallel implementations exist per domain (engine invocations / duckdb functions / SQL macros) with deliberately different strictness; the duckdb `to_quantity` returns a dict, the engine's returns `FP_Quantity` (conversion.py:711-722 vs misc.py:469). Editing one surface may not change UDF behaviour.
- `ASTPathListener.__getattribute__` wraps every attribute access — high-risk file (ASTPathListener.py:41-55); new grammar rules needing `text` go into `has_node_type_text` (ASTPathListener.py:8-14).
- DuckDB macros use `IF NOT EXISTS`: edits to macro bodies silently don't apply on a reused connection; macro bodies must `system.`-qualify built-ins to avoid infinite recursion (macros/math.py:23-27, macros/string.py:28-29).
- `get_fhir_model` returns a shared mutable singleton — never mutate the returned dict (fhir_model.py:389-406).
- Many `fhir4ds/fhirpath/duckdb/functions/*` and `fhir4ds/fhirpath/duckdb/operators.py` helpers have no non-test production caller (see Open questions in the architecture page) — check whether a surface is live before extending it.

## Testing and procedures

```
python3 -m pytest fhir4ds/fhirpath/tests fhir4ds/fhirpath/duckdb/tests -q
python3 conformance/scripts/run_all.py
```

Parity tests such as `fhir4ds/fhirpath/duckdb/tests/integration/test_collection_operator_parity.py` and `test_type_parity.py` pin native against fallback behaviour; when one fails after a change, suspect a parity pin before "fixing" the implementation. Sweep every expression in `tests-fhir-r4.xml` through both `fhirpath_is_valid` implementations after touching the classifier (FP007).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__fhirpath.md](../../docs/architecture/fhir4ds__fhirpath.md) |
| Package invariants and doctrine | [invariants-fhir4ds__fhirpath.md](../../docs/reference/invariants-fhir4ds__fhirpath.md) |
| Rules a maintainer must keep (1 section) | [docs/reference/rules-fhir4ds__fhirpath.md](../../docs/reference/rules-fhir4ds__fhirpath.md) |
| Procedures and commands (1 section) | [docs/reference/procedures-fhir4ds__fhirpath.md](../../docs/reference/procedures-fhir4ds__fhirpath.md) |
| Behaviours verified correct (NOT A BUG) (1 section) | [docs/reference/not-a-bug-fhir4ds__fhirpath.md](../../docs/reference/not-a-bug-fhir4ds__fhirpath.md) |
| Known fragile areas (1 section) | [docs/reference/fragile-areas-fhir4ds__fhirpath.md](../../docs/reference/fragile-areas-fhir4ds__fhirpath.md) |
| Dated records (launches, iterations, audits) (3 sections) | [docs/history/fhir4ds__fhirpath-agents-log.md](../../docs/history/fhir4ds__fhirpath-agents-log.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (FP001) | H1 title line only (no content): # fhir4ds.fhirpath Notes. | [text](../../docs/reference/procedures-fhir4ds__fhirpath.md#FP001) |
| (FP007) | Dated v0.0.28 QA it14 fix record that states a contract to keep: _is_valid_empty_result_error classifies arithmetic type errors by message shape, temporal operands stay a separate INVALID family (do not unify), format arg … | [text](../../docs/reference/rules-fhir4ds__fhirpath.md#FP007) |
