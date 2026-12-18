# Rules — FHIRPath (Python)

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/fhirpath/AGENTS.md`. Each entry keeps its id
(`FP###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| FP003 | NOT A BUG Registry | fhir4ds/fhirpath/AGENTS.md |

<a id="FP003"></a>

## NOT A BUG Registry

- **FHIRPath FP-09 HISTORIAN iter 1 §5.6.1-§5.6.5 string search
  spec-walkthrough (2026-06-28):** **VERIFIED CLEAN:** A 68-case
  systematic HISTORIAN spec-walkthrough re-verified every normative
  rule from FHIRPath v2.0.0 §5.6.1-§5.6.5 across all five functions
  (`indexOf`, `substring`, `startsWith`, `endsWith`, `contains`) at
  the public DuckDB UDF boundary comparing bundled native C++
  extension vs forced Python fallback. The HISTORIAN pass independently
  confirms the FP-09 SKEPTIC archive below: zero native↔fallback diffs.
  The canonical trap for this surface — the empty-STRING vs empty-
  COLLECTION distinction — is correctly handled by both paths because
  `arg.empty()` (C++) and `util.is_empty(...)` (Python) check
  FHIRPath-collection emptiness, not string emptiness. The FHIRPath
  literal `''` evaluates to a 1-item collection containing an empty
  string, so it reaches the function body and produces the spec-defined
  result (`indexOf('')→0`, `startsWith('')→true`, `endsWith('')→true`,
  `contains('')→true`). Probe artifact:
  `~/src/fhir4ds/.temp/qa/fp09_historian_2026_06_28/probe.py`. Full
  conformance 2822/2822 unchanged.

- **FHIRPath FP-09 SKEPTIC §5.6.1-§5.6.5 string search parity (2026-06-28):**
  **VERIFIED CLEAN:** SKEPTIC predict-then-probe pass over §5.6 String
  Manipulation search functions (`indexOf(substring)`,
  `substring(start, [length])`, `startsWith(prefix)`,
  `endsWith(suffix)`, `contains(substring)`) covered 60+ expressions
  across 4 rounds comparing bundled native C++ extension vs forced
  Python fallback at the public DuckDB UDF boundary. All 8 SKEPTIC-
  predicted bugs (H1-H8) were empirically REJECTED:
  - Empty input propagation: both paths return `[]` (orchestrator
    catches legacy `ensure_string_singleton` errors and converts).
  - Empty-string argument: `'abc'.indexOf('')` → `0`,
    `'abc'.startsWith('')` → `true`, `'abc'.endsWith('')` → `true`,
    `'abc'.contains('')` → `true` — matches spec §5.6.1/3/4/5.
  - Empty-collection argument: `'abc'.indexOf({})` → `[]`,
    `'abc'.substring(0, {})` → `'abc'` (treated as no length per
    §5.6.2), `'abc'.startsWith({})` → `[]`.
  - substring boundary: `'abc'.substring(3)` → `[]`,
    `'abc'.substring(2, 100)` → `'c'`, `'abc'.substring(1, -1)` → `''`
    (empty string, not collection — C++ implementation choice).
  - Unicode code-point positions: `'café'.indexOf('é')` → `3`;
    `'a😀b'.indexOf('😀')` → `1` (4-byte UTF-8 handled by native
    `utf8ByteToChar`/`utf8CharToByte` helpers).
  - Multi-element input/argument: errors caught upstream, return `[]`
    (row-resilience policy, same as FP-03 EXPLORER finding).
  - Sourced calls (e.g., `s.indexOf(term)`): argument resolves in
    outer focus correctly in both paths.
  - Case sensitivity: `'café'.indexOf('É')` → `-1`,
    `'café'.contains('CAF')` → `false` (no case folding).
  Pre-existing parity test
  `fhir4ds/fhirpath/duckdb/tests/integration/test_string_search_parity.py`
  provides regression coverage including arity/type validation and
  union-argument validation. Full conformance held at 2822/2822.
  Evidence lives in
  `fhir4ds-private/docs/prompts/.ai_loop/.temp/qa/fp09_reproducer*.py`.

- **FHIRPath FP-05 SKEPTIC §5.3/§5.4 subsetting/combining parity (2026-06-28):**
  **VERIFIED CLEAN:** SKEPTIC predict-then-probe pass over §5.3 Subsetting
  (`[index]`, `single()`, `first()`, `last()`, `tail()`, `skip(num)`,
  `take(num)`, `intersect(other)`, `exclude(other)`) and §5.4 Combining
  (`union(other)` / `|`, `combine(other)`, 2-arg `combine(other,
  preserveOrder)` extension) covered 76 expressions across both native
  DuckDB/C++ and forced Python fallback paths. All 8 predicted bug
  hypotheses (H1-H8) empirically REJECTED:
  - `[index]` correctly accepts Integer/Long, rejects Boolean/Decimal/String
    via native `extractStrictInteger` (evaluator.cpp:2476) and fallback
    `indexer_expression` type guard (evaluators/__init__.py:589-591).
  - `single()` on multi-element input logs "scalar evaluation error" in
    both paths and returns `[]` (row-resilience, same policy as FP-03
    EXPLORER finding above); strict-mode raising is symmetric.
  - `skip(num<=0)` returns input, `take(num<=0)` returns `[]`, both paths
    agree across negative/zero/INT_MIN/INT_MAX/LONG_MAX boundaries.
  - `intersect`/`union` dedup; `exclude`/`combine` do not; order
    preservation verified on resource-backed paths (`Patient.name`,
    `Patient.identifier` with duplicates).
  - 2-arg `combine(other, preserveOrder=true/false)` extension matches
    across both paths; non-normative 2-arg form returns empty in both
    paths when second arg evaluates to empty collection (consistent
    extension behavior, not a spec violation).
  - ResourceNode unwrapping in set operations is correct in both paths;
    `fpValuesEqual` (native) and `equality()` (fallback) agree on
    complex-resource, primitive, and Quantity equality.
  Full conformance held at 2822/2822. Evidence lives in
  `.temp/qa/fp05_skeptic/probe.py` and `.temp/qa/fp05_skeptic/deep_probe.py`.

- **FHIRPath FP-03 EXPLORER non-Boolean/arity inputs to §5.1 existence functions return empty `[]` (2026-06-28):**
  **VERIFIED INTENDED:** EXPLORER fuzz pass on §5.1 existence functions
  surfaced 11 pathological inputs (non-Boolean inputs to `allTrue()` /
  `anyTrue()` / `allFalse()` / `anyFalse()`, arity violations on `all()` /
  `exists()` / `subsetOf()` / `supersetOf()`, non-Boolean criteria in
  `all()`) that return `[]` instead of raising. Verified this is the
  documented row-resilience policy:
  - `extensions/fhirpath/src/fhirpath_extension.cpp:865-868` catches
    `fhirpath::FHIRPathSpecError` and returns `{}` with the comment
    "Resilience: per user mandate, row-level spec violations return empty,
    not crash."
  - `fhir4ds/fhirpath/duckdb/udf.py:1961-1989` mirrors the policy and
    adds `FHIRPATH_STRICT_MODE=1` opt-in for callers requiring raising.
  - `fhirpath_is_valid()` correctly distinguishes:
    statically-detectable arity violations (returns `False`) from runtime
    type violations (returns `True`, parser cannot know runtime types).
  - Both native and fallback paths agree exactly (zero divergence) on all
    11 cases. Native C++ does not currently expose a strict-mode toggle
    (feature gap, not a bug).
  Large-collection stress (10K/50K/100K elements through `count()` /
  `distinct()` / `isDistinct()`) produced full native/fallback parity at
  every size with no crashes; native is ~30x faster on `distinct()` /
  `isDistinct()` at 100K. Guard with `.temp/qa/fp03_explorer_probe.py`,
  `.temp/qa/fp03_explorer_focused_probe.py`, and
  `.temp/qa/fp03_explorer_validity.py`.

- **FHIRPath FP-12 HISTORIAN fresh rerun (2026-06-12):**
  **VERIFIED CLEAN:** Fresh §5.8/§5.9 probing against the current source tree
  matched bundled native DuckDB/C++ and forced Python fallback behavior for
  `children()`, `descendants()`, `trace(name, [projection])`, `now()`,
  `timeOfDay()`, and `today()`. The rerun independently covered the
  2026-06-12 trace projection fix: optional projection is evaluated once per
  input item with `$this`/`$index`, but `trace()` still returns the original
  input and restores surrounding scope. Preserve parity for split primitive
  extension hiding in tree navigation, `descendants() = repeat(children())`
  de-duplication, deep traversal, invalid utility signatures, and same-expression
  determinism of current-time helpers. Evidence lives in
  `.temp/qa/fp12_historian_fresh_probe.py` and
  `test_tree_utility_parity.py`.

- **FHIRPath Section 5.6.1-5.6.5 HISTORIAN fresh rerun (FP-09, 2026-06-12):**
  **VERIFIED CLEAN:** Fresh 66-expression probing matched bundled native
  DuckDB/C++ and forced Python fallback behavior for `indexOf(substring)`,
  `substring(start[, length])`, `startsWith(prefix)`, `endsWith(suffix)`, and
  string-function `contains(substring)`. Preserve current behavior for empty
  String search terms, empty input/argument collections, Unicode scalar-value
  indexing over emoji and combining marks, dynamic sibling-field argument focus
  inside and outside `select()`, runtime row-resilient type/cardinality errors,
  and the string `.contains()` versus collection `contains` operator split.
  Guard with `.temp/qa/fp09_historian_fresh_probe.py` and
  `test_string_search_parity.py`.
- **FHIRPath Section 5.6.1-5.6.5 SKEPTIC fresh rerun (FP-09, 2026-06-12):**
  **VERIFIED CLEAN:** A fresh native DuckDB/C++ vs forced Python fallback
  probe covered string search functions `indexOf(substring)`,
  `substring(start[, length])`, `startsWith(prefix)`, `endsWith(suffix)`, and
  string-function `contains(substring)`. Preserve the distinction between
  expression validity and runtime evaluation: dynamic resource-backed
  non-String/non-Integer arguments such as `s.indexOf(badTerm)` return
  row-resilient empty/NULL outputs but keep `fhirpath_is_valid()` true, while
  statically invalid calls such as `s.substring(1.5)` remain invalid. Keep
  Unicode scalar-value indexing and function/operator `contains`
  disambiguation guarded by `.temp/qa/fp09_skeptic_fresh_probe.py` and
  `test_string_search_parity.py`.
- **FHIRPath Section 5.1 HISTORIAN fresh rerun (FP-03, 2026-06-11):**
  **VERIFIED CLEAN:** A fresh 36-expression matrix found no additional
  defects after the FP-03 SKEPTIC scoped `subsetOf()`/`supersetOf()` fix.
  Native DuckDB, forced Python fallback, and direct Python wrappers matched
  for `empty()`, `exists([criteria])`, `all(criteria)`, `allTrue()`,
  `anyTrue()`, `allFalse()`, `anyFalse()`, `subsetOf()`, `supersetOf()`,
  `count()`, `distinct()`, and `isDistinct()`. Preserve coverage for vacuous
  empty defaults, strict Boolean criteria, full Boolean aggregate validation,
  scoped set-comparison arguments, structural JSON equality, compatible
  Quantity equality, and public wrapper row resilience. Evidence lives in
  `.temp/qa/fp03_historian_fresh_probe.py` and
  `test_existence_parity.py`.
- **Release 0.0.8 Domain 2 ARCHAEOLOGIST rerun (2026-06-07):**
  **VERIFIED CLEAN:** Fresh native C++ vs forced Python fallback probes found no
  defects across lazy `iif()` branch evaluation, `$index` scoping inside
  `repeat(iif(...))`, `trace()` identity with valid projection, self-cycle
  `repeat($this)` de-duplication, union duplicate elimination versus
  `combine()` duplicate preservation, and strict equality versus
  whitespace/case-normalizing string equivalence. Evidence lives in
  `.temp/qa/domain2_archaeologist_probe.py`; targeted parity pytest passed 5/5
  and FHIRPath R4 conformance stayed 935/935.
- **FHIRPath Section 7/8 HISTORIAN rerun (FP-19, 2026-05-24):**
  **VERIFIED CLEAN:** A fresh 31-case native C++ vs forced Python fallback
  probe plus 7 direct core checks found no additional aggregate or lexical
  issues after the FP-19 SKEPTIC fixes. Preserve coverage for aggregate init
  outer focus, empty-source init, `$total`/`$index` restoration, comments
  outside strings/identifiers, comment delimiters inside strings and delimited
  identifiers, strict whitespace (space/tab/LF/CR only), NBSP/form-feed/
  vertical-tab rejection outside comments, identifier keyword exceptions
  (`as`, `contains`, `in`, `is`), reserved keywords/duration units requiring
  delimiters, case-sensitive keywords, invalid numeric literal syntax, and
  no-whitespace calendar quantities.
- **FHIRPath Section 5.5.4-5.5.6 EXPLORER rerun (FP-07, 2026-05-24):**
  **VERIFIED CLEAN:** A fresh 46-case pathological native C++ vs forced Python
  fallback probe matched for Date, DateTime, and Decimal conversion behavior
  across invalid calendar/timezone ranges, partial precision, strict decimal
  grammar, empty and resource-backed multi-item row resilience, invalid arity,
  lazy `iif()` branches, `select()` chains, and explicit root-filter chains.
  Resource-backed cardinality errors are data-dependent: public result UDFs
  return empty/NULL while `fhirpath_is_valid()` can remain true.
- **FHIRPath Section 5.5.4-5.5.6 HISTORIAN rerun (FP-07, 2026-05-24):**
  **VERIFIED CLEAN:** A fresh 56-case probe matched native C++ and forced
  Python fallback public DuckDB behavior for `toDate()`, `convertsToDate()`,
  `toDateTime()`, `convertsToDateTime()`, `toDecimal()`, and
  `convertsToDecimal()`. Preserve coverage for strict decimal grammar,
  valid/invalid calendar ranges, timezone-offset shape/range checks, partial
  DateTime precision, empty propagation, multi-item singleton row resilience,
  invalid arity, and resource-backed string values.
- **FHIRPath Section 5.3/5.4 HISTORIAN rerun (FP-05, 2026-05-24):**
  **VERIFIED CLEAN:** A fresh 53-case probe matched native C++ and forced
  Python fallback public DuckDB outputs for every requested subsetting and
  combining surface: `[index]`, `single()`, `first()`, `last()`, `tail()`,
  `skip(num)`, `take(num)`, `intersect(other)`, `exclude(other)`,
  `union(other)`/`|`, and `combine(other)`. Preserve coverage for strict
  Integer index/count arguments, malformed arity invalidation, row-resilient
  multi-item `single()`, duplicate-preserving `exclude()`/`combine()`, and
  equality-backed `union()`/`intersect()` across native and forced fallback
  registrations.
- **FHIRPath Section 5.1 HISTORIAN rerun (FP-03, 2026-05-24):**
  **VERIFIED CLEAN:** A fresh section-by-section probe covered all mandatory
  existence functions across 52 native C++ and forced Python fallback cases:
  `empty()`, `exists([criteria])`, `all(criteria)`, Boolean aggregates,
  `subsetOf()`, `supersetOf()`, `count()`, `distinct()`, and `isDistinct()`.
  Native and fallback outputs matched, including empty/default truth values,
  `$index` criteria binding, row-resilient invalid criteria, full Boolean
  aggregate validation, structural JSON equality, numeric equality, and
  compatible Quantity equality. Keep `test_existence_parity.py` plus fresh
  ad hoc parity probes as guardrails for future section 5.1 changes.
- **FHIRPath Section 5.1 SKEPTIC rerun (FP-03, 2026-05-24):**
  **VERIFIED CLEAN:** Fresh native C++ vs forced Python fallback probes over
  existence functions found no parity or spec issues across 35 targeted cases.
  Keep coverage for `$index` inside `exists(criteria)`/`all(criteria)`, scope
  restoration after early returns, strict Boolean criteria, full-collection
  Boolean aggregate validation, empty/default results, FHIR Quantity path
  equality, structural JSON equality, and numeric `1` vs `1.0` equality in
  `test_existence_parity.py`.
- **FHIRPath §4.2-§4.5 HISTORIAN rerun (FP-02, 2026-05-24):**
  **VERIFIED CLEAN:** A fresh section-by-section pass over operator syntax,
  function invocation, null/empty propagation, and singleton evaluation found
  no native C++ vs forced Python fallback mismatches across 24 public DuckDB
  cases. Keep probes isolated by subprocess and force the workspace root onto
  `sys.path`; otherwise local scripts can accidentally import an installed
  package with a stale bundled extension.
- **Release 0.0.6 Domain 1 null/singleton wrapper behavior (2026-05-20):**
  Public DuckDB FHIRPath wrappers intentionally convert strict singleton and
  criteria-evaluation errors to empty/NULL for row resilience. A SKEPTIC sweep
  over missing paths, JSON nulls, `where()` criteria, multi-item singleton
  failures, scalar wrappers, and native-vs-forced-fallback registration found
  no parity mismatch; keep `test_existence_parity.py` and `test_type_parity.py`
  as guardrails.


