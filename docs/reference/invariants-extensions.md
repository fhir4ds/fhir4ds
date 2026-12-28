# Invariants and doctrine — extensions

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Subsequent corrections reflect current code.
Read the relevant entries when working in this area.

| id | title | status |
|---|---|---|---|
| K009 | C++ Extension Security | resolved |
| K010 | C++ Fast Path: FHIRPath Resource-Type Prefix Rule | resolved |
| K011 | C++ Extension: Type Coercion Bugs in toNumber() and FastPathLookup | resolved |
| K021 | C++ Extension: Partial DateTime Timezone Validation | resolved |
| K025 | FHIRPath §6.3 Type Operators: Quantity Profile Subtype Rejection | resolved |
| K034 | FHIRPath §6.6/§6.7 Math + Date/Time Arithmetic — FP-18 HISTORIAN launch (2026-08-18, spec-compliance campaign) | resolved |
| K051 | FHIRPath Tree Navigation Nulls and Trace Projection | resolved |
| K052 | FHIRPath Current-Time Function Determinism | resolved |
| K062 | FHIRPath Direct Math Helper Semantics | resolved |
| FHIR4-143-WASM | WASM compiled-source provenance (WP-63) | implemented |

<a id="K009"></a>

### C++ Extension Security
All JSON injection sites have been remediated with `escapeJsonString()`.
- `evaluator.cpp:711` type() — **fixed** (uses escapeJsonString)
- `interval.cpp` to_json() string bounds — **fixed** (Pass 4)
- `interval.cpp` width_string() — already safe (numeric output only)
- `quantity.cpp` wrapInConcept — **null deref fixed** (Pass 4)
Regex hardening was tightened in review-10 remediation (2026-05-17):
native `matches()`/`replaceMatches()` now reject overlong patterns and common
catastrophic backtracking shapes before compiling `std::regex`; direct Python
string helpers apply the same nested-quantifier/alternation guard. RE2 migration
remains the stronger long-term option for fully untrusted regex input, but new
regex paths must at minimum call the shared guard before evaluation.

<a id="K010"></a>

### C++ Fast Path: FHIRPath Resource-Type Prefix Rule

**Fixed in 2026-Q2 (commit fb920e1e).** This section documents the pattern to prevent future regressions.

FHIRPath expressions may begin with a resource type qualifier that is semantically transparent:
`Observation.valueQuantity.value` is identical to `valueQuantity.value` when evaluated against an Observation resource. The first segment is **not a JSON key** — it is a type filter.

The Phase 7 fast path in `fhirpath_extension.cpp` must honor this rule. The helper `ComputeSegStart(yyjson_val *root, segments)` reads the `resourceType` field from the already-parsed root object and returns `1` if `segments[0]` matches it, otherwise `0`. Both `FastPathLookup` and `FhirpathNumberFunction`'s inline fast path call this before walking the segment list.

**Three invariants to maintain in `fhirpath_extension.cpp`:**

1. **`ComputeSegStart` always uses the already-parsed root** — never call `yyjson_read` a second time just to compute the prefix skip. The JSON is parsed once; `ComputeSegStart` gets a `yyjson_val*`.

2. **Fast-path misses must fall through to `EvaluateFhirpath`** — if the fast path finds the node but it is not the expected type (e.g. `fhirpath_number` finds a string value), fall through instead of emitting NULL. `fhirpath_text` already does this; `fhirpath_number` was fixed to match.

3. **Guard `seg_start >= segments.size()`** — if the prefix skip consumes all segments (e.g. expression `'Patient'` with no field path), `FastPathLookup` returns `{false,""}` and the caller falls through to the full evaluator rather than serialising the entire root object.

When adding a new `fhirpath_*` UDF function with a fast path, copy this pattern from `FhirpathNumberFunction`. Any new fast path that omits these three invariants will silently return NULL for all resource-type-prefixed expressions.

<a id="K011"></a>

### C++ Extension: Type Coercion Bugs in toNumber() and FastPathLookup

**Discovered in QA Iteration 5 (ARCHAEOLOGIST).** Three bugs cause behavioral divergence between the C++ extension and the Python fallback:

1. **`fhirpath_number` converts strings to numbers** (CRITICAL) — `toNumber()` in `evaluator.cpp:3439-3444` calls `std::stod()` on string values and returns `0.0` on failure instead of signaling that the conversion failed. The caller (`FhirpathNumberFunction`) should return NULL for non-numeric types. **Fix**: `toNumber()` should return a sentinel (e.g., NaN with a flag) or the caller should check the effective type before calling `toNumber()`.

2. **`fhirpath_number` converts booleans to numbers** (CRITICAL) — `toNumber()` in `evaluator.cpp:3437-3438` converts `true` → `1.0` and `false` → `0.0`. FHIRPath booleans are not numbers. **Fix**: Remove the boolean case from `toNumber()` or add type-checking in `FhirpathNumberFunction`.

3. **`fhirpath_text` fast path returns string "null" for JSON null** (HIGH) — `FastPathLookup` in `fhirpath_extension.cpp:278-284` serializes JSON null via `yyjson_val_write()` as the string `"null"` without checking `yyjson_is_null()`. **Fix**: Add `if (yyjson_is_null(current)) { yyjson_doc_free(doc); return {false, ""}; }` before the serialization fallback.

**Pattern**: All three bugs share the same root cause — the C++ path doesn't validate type constraints before producing output, while the Python fallback uses `isinstance()` checks that naturally reject non-numeric types.

<a id="K021"></a>

### C++ Extension: Partial DateTime Timezone Validation

**Discovered in FP-01 HISTORIAN literal audit (2026-05-16).** DateTime literals may carry timezone offsets at hour, minute, or second precision, and offsets must use `(+|-)hh:mm` or `Z`. The C++ evaluator must validate and consume trailing timezone text at every DateTime precision; otherwise malformed values such as `@2014-01-25T14+99:99` can pass through as literal strings while the Python fallback returns empty. Keep `fhirpath_is_valid` false for malformed lexical shapes such as `@2014-01-25T14+09`.

<a id="K025"></a>

### FHIRPath §6.3 Type Operators: Quantity Profile Subtype Rejection

**Fixed in FP-15 SKEPTIC iter 1 (2026-06-29).** Native C++ `fn_isType` at
`extensions/fhirpath/src/fhirpath/evaluator.cpp:8845` had an over-permissive
branch that treated ANY Quantity literal as matching the FHIR R4 profiles
`Age` and `Duration`. FHIR R4 defines `Age`, `Distance`, `Duration`, `Count`,
`Money`, and `SimpleQuantity` as profiles on `Quantity` that require specific
UCUM unit categories (e.g., Age uses calendar `a`/`yr` units; Duration uses
`s`/`min`/`h`/`d`/`wk`). A bare Quantity literal like `5 'mg'` (mass) is NOT
an Age or Duration. The pre-fix code inconsistently rejected `Distance`,
`Count`, `Money` (correct) but accepted `Age` and `Duration` (wrong).

Surgical fix at evaluator.cpp:8845-8851 removed `Age` and `Duration` from the
over-permissive branch; only `target == "Quantity"` now matches a literal
Quantity. The FHIR profiles must be matched via FHIR model metadata (not yet
implemented for runtime Quantity literals — future work).

Spec citations: FHIRPath v2.0.0 §6.3.1 ("is returns true if the type of the
left operand is the type specified, or a subclass thereof"); §4.1.8 (Quantity
literal is `System.Quantity`); FHIR R4 (Age/Distance/Duration/Count/Money/
SimpleQuantity are profiles with specific UCUM unit constraints).

Regression coverage: `test_quantity_literal_fhir_profile_subtypes_reject_in_both_backends_fp15_skeptic`
(10 cases) and `test_is_as_type_specifier_form_parity_fp15_skeptic` (15 paired
cases) in `fhir4ds/fhirpath/duckdb/tests/integration/test_type_parity.py`.
After native changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

<a id="K034"></a>

### FHIRPath §6.6/§6.7 Math + Date/Time Arithmetic — FP-18 HISTORIAN launch (2026-08-18, spec-compliance campaign)

Fresh divergence hunt after the FP-18 SKEPTIC fixes (re-verified intact: exact
int64 div/mod, native Integer div rendering, exact Decimal mod, unsuffixed
>INT32 literal errors, Quantity div/mod + 'a'/'mo' temporal error contracts).
Probe: `.temp/qa/fp18_historian2_2026_08/{probe,drill}.py` (95 three-engine
cases). Conformance 2832/2832 held; fhirpath unit tree 66/66 in
test_fp18_math_operators.py.

Fixed (both mirrored where applicable; extension rebuilt + redeployed):
- **Native §6.7 Time ± Quantity result rendering (QA-002, MEDIUM):**
  `fn_dateArith` stored the Time result with a leading `T` while every other
  native Time path stores bare `hh:mm:ss[.fff]` (§5.5.8 Time toString has NO
  `T`; Time literals render without it on BOTH engines). `'@T10:30 + 90
  minutes'` now renders `12:00`/`10:31:00`-style, parity with fallback.
  DOCTRINE: Time FPValue.string_val NEVER carries the leading `T`.
- **Integer minimum literal (QA-006, LOW):** §4.1.3's minus sign is unary
  negation, not part of the literal, so `-2147483648` (INT32_MIN) is a valid
  Integer. Core's `number_literal` range check fired on the unsigned literal
  before negation; `polarity_expression` now special-cases unary minus over
  the exact 2^31 NumberLiteral (mirrors the existing
  `-9223372036854775808L` Long convention). Bare `2147483648` and
  `-2147483649` still raise.

NOT A BUG registry (fixture-pinned — GREP tests-fhir-r4.xml BEFORE treating
§6.7 prose as binding; a name-filtered grep for "testDate" misses the
testPlusDate* family):
- **UCUM definite durations above seconds ARE valid §6.7 units** (`'d'`,
  `'wk'`, `'h'`, `'min'`, `'s'`, `'ms'`): fixtures testPlusDate13/15/18-22
  pin them as valid; only `'mo'`/`'a'` are execution-invalid
  (testPlusDate14/16). The §6.7 prose "definite-duration above seconds →
  error" is overridden by fixtures.
- **Fractional time-valued quantities truncate** even at second
  precision: testPlusDate19 pins `+ 0.1 's'` on a ms-precision DateTime as a
  NO-OP; testPlusDate2 pins `+ 7.7 days` truncation. Do not "fix"
  `+ 1.5 seconds` to carry `.5`.
- **Integer arithmetic overflow degrades to the exact Decimal value**
  (`2147483647 + 1` → `2147483648.0`) instead of §6.6's "overflow → empty":
  documented cross-engine doctrine (`_numeric_arithmetic_result` in
  engine/invocations/math.py; FP-11 power() doctrine comment). Both engines
  behave identically.

DEFERRED (QA-001, MEDIUM — needs a dedicated native UCUM port chunk): native
Quantity `+`/`-`/`*`//` composes results in SI base units (`3 'm' + 3 'cm'`
→ `3.03 'm'`, `12 'cm' * 3 'cm'` → `0.0036 'm2'`, `3 'cm' * 12 'cm2'` →
non-canonical `0.000036 'm.m2'`) while the spec examples and Python fallback
use operand-unit-space composition with most-granular-unit results
(`303 'cm'`, `36 'cm2'`, `4.0 'cm'`; see `_parse_unit_exponents`/
`_render_unit_exponents` + FP-02 HISTORIAN selection in nodes.py). Values are
semantically equal and no fixture pins the rendered unit (testQuantity9
compares via base-reduced equality and passes on both engines). Fix requires
porting the UCUM term-exponent algebra to evaluator.cpp.

<a id="K051"></a>

### FHIRPath Tree Navigation Nulls and Trace Projection

**Fixed in FP-12 SKEPTIC tree/utility audit (2026-05-17).** `children()` and `descendants()` expose child nodes, including JSON null-valued children; ordinary field navigation may still skip nulls. Native UDF result materialization must preserve nulls with an owned sentinel after `yyjson_doc_free()` so `fhirpath_json(..., 'children()')` can emit JSON `null` and `count()` sees the child-node item. `trace(name, projection)` must return the original input unchanged while logging the projection result, with `$this` restored after projection evaluation. Regression coverage lives in `test_tree_utility_parity.py`, `test_new_functions.py`, and `extensions/fhirpath/test/sql/fhirpath.test`; after native changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

<a id="K052"></a>

### FHIRPath Current-Time Function Determinism

**Fixed in FP-12 EXPLORER utility audit (2026-05-16).** FHIRPath §5.9.2 requires `now()`, `today()`, and `timeOfDay()` to return the same value regardless of how many times they are evaluated within one expression. Native C++ must cache one timestamp per `Evaluator::evaluate()` call; do not call `time(nullptr)` separately in each function branch. Long expressions can otherwise cross a second boundary and make `now() = now()` false. Regression coverage lives in `fhir4ds/fhirpath/duckdb/tests/integration/test_tree_utility_parity.py`; after native changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

<a id="K062"></a>

### FHIRPath Direct Math Helper Semantics

**Fixed in FP-11 HISTORIAN math audit (2026-05-17).** Exported direct helpers in `fhir4ds/fhirpath/duckdb/functions/math.py` are public enough to keep aligned with §5.7 semantics, not only with Python built-ins. `round_fn()` uses FHIRPath half-away-from-zero rounding, rejects non-Integer or negative precision, and avoids Python's bankers-rounding behavior.

**Fixed in FP-11 SKEPTIC iter 1 (2026-06-28).** Native C++ Quantity
`+`/`-`/`*`/`/` arithmetic at
`extensions/fhirpath/src/fhirpath/evaluator.cpp:7107-7166` used `double`
arithmetic and produced a result FPValue with empty `source_text`, causing
the `.value` projection at `evaluator.cpp:2646-2669` to leak raw binary64
noise (e.g. `(0.1 'mg' + 0.2 'mg').value` returned `0.30000000000000004`
instead of `0.3`). This was the deferred §5.7 root cause from FP-08
SKEPTIC. The surgical fix introduces a reusable helper
`normalizeQuantityArithmeticSourceText(double &value, bool
apply_integral_normalize = true)` at `evaluator.cpp:2125` that mirrors
FP-08 SKEPTIC's precision-15 shortest-round-trip mask AND re-parses the
shortest text back to `double` via `strtod` to re-anchor to the
nearest-double matching Python's `float(Decimal('0.3'))`. The re-parse
step is critical: `float(Decimal('0.3'))` is `0x3FD3333333333333` but
`0.1 + 0.2` (binary64 arithmetic) is `0x3FD3333333333334` — 1 ULP larger.
The helper is applied at all 8 Quantity arithmetic result sites at
`evaluator.cpp:7216/7230/7244/7251/7266/7273/7289/7303`. The
`apply_integral_normalize=true` parameter (default, used for `+`/`-`)
mirrors Python's `_normalize_quantity_value` integral-quantize rule;
`apply_integral_normalize=false` (used for `*`/`/`) mirrors Python's
`__mul__`/`__truediv__` non-normalizing behavior. The general lesson:
every native C++ Decimal-producing arithmetic path on FHIRPath Quantity
values MUST both (a) populate source_text with shortest-round-trip text,
AND (b) re-anchor the double field to `strtod(source_text)` so that
`toNumber()` (which ignores source_text) returns the same double as the
Python fallback. Audit pattern: `grep -n "quantity_value ="
extensions/fhirpath/src/fhirpath/evaluator.cpp` returns all
Decimal-producing Quantity sites; each one without a matching
`source_text = normalizeQuantityArithmeticSourceText(...)` call is a
binary64-drift leak candidate. Spec citations: FHIRPath v2.0.0 §5.7.1
(arithmetic on Quantity operands requires Decimal semantics), §4.1.4
(System.Decimal is "rational number with implicit precision" — not
binary64 noise), §4.1.8 (Quantity.value is Decimal). Regression
coverage: `test_arithmetic_parity.py::
test_quantity_arithmetic_value_no_binary64_drift_fp11_skeptic` and
`test_quantity_arithmetic_no_binary64_drift_dot_value_fp11_skeptic`. After
native changes, rebuild and copy the bundled
`fhirpath.duckdb_extension` to dev and user install paths.



<a id="FHIR4-143-WASM"></a>

## WASM compiled-source provenance

`fhir4ds/operations/tests/wasm_parity/shipped_bundles.py::stale_sources` checks committed
build inputs in `extensions/<name>/src` and `extensions/common` against
`fhir4ds/wasm_extension_bundles.json`. WP-63 ([PR #112](https://github.com/fhir4ds/fhir4ds/pull/112))
records `files-sha256:` fingerprints over sorted committed Git tree entries selected by
`_is_build_input`. Compiled source suffixes and build configuration inputs (`CMakeLists.txt`,
`*.cmake`, `*.def`) participate. Guidance and other documentation do not. Extend the input
selection when a new build-input file type is introduced. A changed common input stales both
bundles. Legacy 40-hex tree hashes keep their whole-tree comparison. If Git cannot compute
a fingerprint, the check cannot establish staleness. `STALE_WASM_SOURCE` cannot be registered
in the gap ledger.

`scripts/build_wasm_extensions.py` records fingerprints on builds. The existing manifest was
migrated after verifying that the old build-source and current compiled fingerprints were
equal; the bundle bytes and original build commit were retained. See
[the WASM parity procedure](../procedures/S119-wasm-parity-gates-the-browser-surface-is-gated-like-the-desk.md)
and the WP-63 tests in `fhir4ds/operations/tests/test_wasm_parity_stale_source.py`.

## The evaluation-request setters are volatile (REV-A-001, 2026-12-28)

- `cql_set_evaluation_offset` / `cql_set_evaluation_timestamp` change process-wide state
  and are registered with `SetVolatile(true)` (`extensions/common/evaluation_request_setters.hpp`).
  With the default stability DuckDB folded them at plan time: `SELECT cql_set_evaluation_offset(60)
  WHERE false` moved the offset although no row was produced.
- The behavioural half of `test_fhir4_167_native_evaluation_request.py::test_7_setters_are_volatile_...`
  needs a bundle built from this source; the source guard half holds now.
