# extensions.fhirpath.src — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

The native C++ source of the FHIRPath DuckDB extension. It is a hand-written
tokenizer, recursive-descent parser and tree-walking evaluator for FHIRPath R4
wrapped as a DuckDB extension that exposes eleven scalar SQL UDFs
(`fhirpath`, `fhirpath_text`, `fhirpath_number`, `fhirpath_date`,
`fhirpath_bool`, `fhirpath_json`, `fhirpath_timestamp`, `fhirpath_quantity`,
`fhirpath_is_valid`, `fhirpath_predicate`, `fhirpath_repeat`) over JSON
resource columns (fhirpath_extension.cpp:2495+ registration notes,
fhirpath_extension.cpp notes for lines 2001-2500). It exists to match the
Python fallback engine digit-for-digit — the Python engine is the R4
conformance authority — which is why large parts of the code are devoted to
exact decimal-text arithmetic, authored-number-spelling recovery and
source_text preservation rather than plain binary64 math.

Constraints that shape everything: DuckDB builds this code as C++11 (no
`std::optional`/`variant`/`string_view`), yyjson types must be referenced via
the `duckdb_yyjson` namespace (DuckDB v1.5.x convention), and the whole code
is C-style-conservative for parity with the Python engine.

## Module map

### extensions/fhirpath/src/fhirpath/ (engine library)

| file | responsibility | key symbols |
|---|---|---|
| `ast.hpp` | FHIRPath abstract syntax tree: node enum, shared_ptr node type, and a hand-rolled C++11 tagged union replacing `std::variant` | `NodeType`, `ASTNode`, `ASTNodePtr`, `NodeValue`, `node_value_get`, `QuantityValue` |
| `lexer.hpp` | Tokenizer interface: token types for every FHIRPath literal, keyword and symbol | `TokenType`, `Token`, `Lexer`, `Lexer::tokenize`, `Lexer::hasError` |
| `lexer.cpp` | Tokenizer implementation: keyword table, date/time literal validation, Unicode escape decoding, string/number/identifier/date readers | `KEYWORDS`, `isValidDateLiteralFormat`, `isValidTimeLiteralFormat`, `appendUnicodeEscape`, `Lexer::nextToken`, `Lexer::readNumber`, `Lexer::readDateLiteral` |
| `parser.hpp` | Recursive-descent parser interface, one method per FHIRPath §6.8 precedence level | `Parser`, `Parser::parse`, `parseExpression` … `parsePrimaryExpression` |
| `parser.cpp` | Parser implementation: precedence chain, literal parsing (int32 cap, LLONG_MIN sentinel), invocation/indexer chains, `{}` as `empty_collection` | `Parser::parse`, `parseTypeExpression`, `parseInvocationExpression`, `parseLiteral`, `isTimeUnitKeyword`, `parseLongLiteralToken` |
| `evaluator.hpp` | Evaluator interface: value model, spec-error exception, the `Evaluator` class (~90 private eval/fn_ members), shared choice-arm lookup | `FPValue`, `FPCollection`, `FHIRPathSpecError`, `Evaluator::evaluate`, `Evaluator::setArena`, `Evaluator::setAuthoredSource`, `FhirChoiceArmsFor` |
| `evaluator.cpp` | The 13,491-line evaluator monolith: regex normalization, exact decimal arithmetic, UCUM/quantity math, type hierarchy, all FHIRPath §5 functions, operators, date arithmetic, factory methods | `Evaluator::eval`, `Evaluator::evalFunction`, `Evaluator::evalBinaryOp`, `fn_isType`, `normalizeFHIRPathRegex`, `fhirpathFindUnitConversion`, `parseDateTimeParts`, `kFhirChoiceArms`, `evalFactoryMethod` |
| `expression_cache.hpp` | Thread-safe LRU cache mapping expression strings to parsed ASTs (capacity 1024) | `ExpressionCache`, `ExpressionCache::get`, `ExpressionCache::put` |
| `arena_allocator.hpp` | Bump-pointer arena over 64 KB blocks for per-batch temporary string storage | `ArenaAllocator`, `ArenaAllocator::copy_string`, `DEFAULT_BLOCK_SIZE` |
| `ucum_units.hpp` | Shared UCUM unit-conversion table (duplicated copy; canonical source lives outside this repo) | `fhir::UnitConversion`, `fhir::GetUcumTable` via `fhir::GetUcumUnitTable`, `fhir::ConvertToBaseUnit` |

These files form a straight pipeline: the lexer produces tokens, the parser
turns tokens into an `ast.hpp` tree, `expression_cache.hpp` memoizes parsed
trees by expression text, and `evaluator.cpp` walks the tree against a
yyjson-parsed resource, using `arena_allocator.hpp` for per-batch string
scratch space and `ucum_units.hpp` for quantity unit conversion. The headers
in this directory are thin; nearly all logic is in `lexer.cpp`, `parser.cpp`
and above all `evaluator.cpp`.

### extensions/fhirpath/src/ (DuckDB host extension)

| file | responsibility | key symbols |
|---|---|---|
| `extensions/fhirpath/src/include/fhirpath_extension.hpp` | Declaration of the DuckDB extension entry-point class | `FhirpathExtension`, `FhirpathExtension::Load`, `Name`, `Version` |
| `fhirpath_extension.cpp` | The 2,518-line host: bind-time AST analysis and fast-path pattern extraction, raw-JSON fast evaluators, per-row evaluation core, all eleven UDF callbacks, UDF registration | `FhirpathBind`, `GetOrCompile`, `FastPathLookup`, `ResolveJsonPath`, `TryEvaluateWhereExistsFast`/`TryEvaluateTextFast`/`TryEvaluateListFast`, `EvaluateFhirpath`, `FhirpathFunction` … `FhirpathRepeatFunction`, `LoadInternal` |

This layer owns the DuckDB lifecycle: `FhirpathExtension::Load` (via
`LoadInternal`) registers every UDF with `FhirpathBind`, which at bind time
parses constant expression arguments once, caches the AST in the shared
`ExpressionCache`, and extracts fast-path patterns. At execution time each
UDF first tries a raw-JSON fast path (`FastPathLookup`, the `Try*Fast`
family) and falls back to `EvaluateFhirpath`, which compiles/caches the
expression, parses the resource with yyjson, runs `fhirpath::Evaluator`
(with an optional per-batch arena and the authored source text), and converts
JSON-backed results into owned `FPValue`s before freeing the document.

## How it fits together

1. `LOAD fhirpath` makes DuckDB construct `FhirpathExtension` and call its
   `Load`; `LoadInternal` registers the eleven scalar UDFs, most with
   `FhirpathBind` as bind callback and SPECIAL_HANDLING null handling
   (fhirpath_extension.cpp notes, lines 2001-2500).
2. At bind time `FhirpathBind` detects a `VALUE_CONSTANT` expression argument,
   parses it once, stores the AST in `FhirpathBindData` (sharing the
   process-wide `ExpressionCache` and parser globals), and extracts
   simple-path segments and fast-path patterns (where/exists predicates as
   DNF clauses capped at 64, text and list patterns)
   (fhirpath_extension.cpp:391-428, 168-176).
3. Per row, a UDF first attempts the fast path: `FastPathLookup` walks simple
   path segments directly over yyjson JSON, and the `Try*Fast` family
   evaluates where/exists, text and list patterns via `ResolveJsonPath` /
   `ApplySourceStep`. Any "decline" (shadow `_field` possibility, choice-arm
   shadow, non-string terms, scalar member access) falls through — never
   produces an answer by itself (fhirpath_extension.cpp:641-712, 825-980).
4. Otherwise `EvaluateFhirpath` runs: `GetOrCompile` returns the cached or
   freshly parsed AST (a fresh local `Parser` per call — the parser is not
   thread-safe), the resource JSON is parsed with yyjson, and
   `fhirpath::Evaluator::evaluate` walks the AST with an optional
   `ArenaAllocator` and `setAuthoredSource` text for Decimal precision
   (fhirpath_extension.cpp:444-458, 1083-1119; evaluator.hpp:134-136, 278).
5. Inside the evaluator, `eval` dispatches on `NodeType`; member access
   resolves choice arms only against the model-declared `kFhirChoiceArms`
   table and marks `_field`-synthesized elements with `is_shadow_extension`
   provenance; `evaluate()` drops those shadow items at the single top-level
   exit (evaluator.cpp:3838-3863, 4087-4182).
6. Function calls go through `Evaluator::evalFunction`'s hand-maintained
   dispatch chain — strict arity validation first, singleton-input rules for
   scalar functions, then per-function implementations `fn_*`; operators go
   through `evalBinaryOp`/`evalUnaryOp` (evaluator.cpp:4511+, 9641+).
7. Numeric results keep Decimal parity with the Python engine by carrying
   `source_text` everywhere: exact decimal-text arithmetic
   (28-significant-digit ROUND_HALF_EVEN), authored-number recovery from the
   raw JSON (`authoredNumberText`), and shortest-round-trip /
   scientific-notation-expansion formatting
   (evaluator.cpp:7447-8007, 12022-12033, 3392-3451).
8. Spec-mandated failures throw `FHIRPathSpecError`; data-dependent failures
   return empty collections. The UDF layer converts every
   exception except `std::bad_alloc` into row resilience (empty result /
   NULL), so one bad row never fails a query
   (evaluator.hpp:106-109; fhirpath_extension.cpp:1083-1119).

## Dependencies

In: DuckDB C++ API (`duckdb.hpp`, v1.5.2, C++11) and vendored
`duckdb_yyjson`; the generated choice-arm blob built from
`fhir4ds/fhirpath/models/r4/choiceTypePaths.json` by
`scripts/build_fhirpath_choice_arms.py` (regenerated into evaluator.cpp);
`duckdb_compat.hpp` (`fhir4ds_compat` shims). `ucum_units.hpp` is also
consumed by the cql extension (`extensions/cql/src/cql/quantity.cpp`).

Out: the Python fallback engine (`fhir4ds/fhirpath/duckdb/udf.py` wrappers)
is the parity authority for results and error messages (several error-string
prefixes in `fhirpath_is_valid` are synchronized with
`_is_valid_empty_result_error` in Python, fhirpath_extension.cpp notes
2152-2207); the cql extension reuses `FhirChoiceArmsFor`, `FPValue`,
`FPCollection`, `Evaluator` and `ucum_units.hpp`. After any change the
rebuilt extension must be copied to `fhir4ds/fhirpath/duckdb/extensions/`
(fhirpath_extension.cpp notes, lines 2001-2500).

## Resources

- Generated data: `kFhirChoiceArms` in evaluator.cpp (from
  `fhir4ds/fhirpath/models/r4/choiceTypePaths.json`; tripwire-tested, do not
  hand-edit, evaluator.cpp:4092-4097).
- Hand-maintained tables that must stay in sync with counterparts:
  `KEYWORDS` (lexer.cpp:20-21 vs lexer.hpp enum), the known-function set in
  fhirpath_extension.cpp (56-93), the arity and singleton lists in
  `evalFunction` (evaluator.cpp:4519-4633), `fhirFieldType` and
  `fhirTypeIsA` hierarchy maps (evaluator.cpp:3740-3794, 1238), the UCUM
  table in `ucum_units.hpp` (canonical copy in duckdb-fhirpath-cpp,
  ucum_units.hpp:3).
- No files are read or written at runtime; everything is in-memory JSON.

## Invariants and traps

- Boundary and equivalence contracts (0.0.31, Python and native together, each with
  a parity test): `lowBoundary`/`highBoundary` on a Time render without `T`
  (`10:30:59.999`); an explicit-precision boundary returns a typed Date, DateTime or
  Time, and several input items, a non-Integer precision or a Boolean input give
  empty (`shortestRoundTripText`, `fpDecFromNumberText` in evaluator.cpp:1877 and
  its declaration at the top of the file - there is ONE definition; a second was
  removed). A root-less `ofType(X)[...]` is accepted (`parser.cpp:346`). A `~` over
  several items is a perfect matching (Kuhn's augmenting paths,
  `evaluator.cpp:10052`), a cross-unit Quantity `~` compares in exact Decimal
  (`exactCrossUnitQuantityState`, `evaluator.cpp:1877`), and `now()` handles
  instants before 1970.

- Row resilience is policy, not an accident: `EvaluateFhirpath` returns empty
  for empty expression, unparseable JSON, failed compile and any
  `FHIRPathSpecError`/`std::exception`; only `std::bad_alloc` rethrows. Do
  not "fix" empty results by throwing (fhirpath_extension.cpp:1083-1119).
- JSON-backed `FPValue`s must be converted to owned values BEFORE
  `yyjson_doc_free`; JsonVal pointers dangle after the free
  (fhirpath_extension.cpp:1121-1157).
- `is_shadow_extension` is provenance (a `_field`-synthesized element with no
  value, dropped by `evaluate()`), never inferred from JSON shape: an
  element whose only member is `extension` is a VALUE
  (evaluator.hpp:48-55; evaluator.cpp:4175-4182).
- Choice arms resolve only against the model's declared table — "base +
  uppercase letter" is NOT an arm (`birthDate`, `referenceRange`)
  (evaluator.cpp:4087-4090; fhirpath_extension.cpp:609-613).
- Decimal parity depends on `source_text` end-to-end: dropping it on any
  Decimal/Quantity result leaks binary64 noise like
  0.30000000000000004 (FP-07/FP-08/FP-11/FP-14 bug class;
  evaluator.cpp:8454-8458, 10404-10413).
- Every fast path must decline (return false) to the full evaluator on
  uncertainty; a declined run is never an authoritative negative
  (fhirpath_extension.cpp:641-712, 1273-1304).
- `fhirpath::Parser` has mutable state and is NOT thread-safe: per-call or
  thread-local instances only (parser.hpp:15-16;
  fhirpath_extension.cpp:444-448, 2118-2119).
- `~`/`!~` share `TokenType::Equals`/`NotEquals` with `=`/`!=`; operator
  text, not token type, distinguishes equivalence (lexer.hpp:65;
  parser.cpp:173-192).
- Equality vs equivalence differ for incomparable pairs: `=` returns empty,
  `~` returns false; offset-temperature cross-unit and mixed
  calendar-vs-UCUM comparisons are deliberately rejected
  (evaluator.cpp:10157-10160, 1797-1819, 3102-3105).
- The UCUM temperature sentinels (factor -1.0/-2.0 in `ucum_units.hpp`)
  must never be used as multipliers (ucum_units.hpp:108-110).
- Caches and scope state: regex caches are thread-local and hard-cleared at
  256 entries (evaluator.cpp:356-382); `defined_variables_`/
  `chain_defined_vars_`/`index_context_` must be saved AND restored around
  criteria/projection evaluation or `defineVariable` leaks
  (evaluator.cpp:4394-4449, 5699-5728, 8836-8862).
- `FhirpathBindData::Equals()` always returns true — safe only because the
  payload is shared/immutable after bind (fhirpath_extension.cpp:305-307).
- List results must collect offsets/counts first and write `list_entries`
  after all `ListVector::PushBack` calls (reallocation hazard)
  (fhirpath_extension.cpp:1177-1238, 2231-2232).
- `fhirpath_is_valid` matches evaluator error-message text by prefix and
  treats several runtime errors as valid; any wording change flips results,
  and the list is mirrored in Python (fhirpath_extension.cpp:2152-2207).
- Anti-DoS caps are load-bearing: 1000-char regex patterns, 256-entry regex
  caches, 64-clause DNF, 1000 repeat iterations / 10000 results, 50000
  descendants, 10000-digit exact arithmetic, ±100000 date-arith amounts
  (evaluator.cpp:356-359, 8758-8802, 12657-12667, 8094-8346, 12902-12923).
- The lexer's `hasError()` is advisory: a failed lex still yields tokens and
  the parser must check the flag (lexer.hpp; parser.cpp:42-44).
- Errors are split-brained in the lexer: flag-set for most failures,
  `std::runtime_error` for unterminated strings — new failure modes must
  match this split (lexer.cpp:552-583).

## Open questions

- Whether `ArenaAllocator::reset()` has any production caller, and how arena
  string lifetimes interact with returned FPValues in multi-threaded DuckDB
  execution (arena_allocator.hpp notes).
- Whether `ExpressionCache::clear()` is invoked on extension shutdown/reload,
  and whether the 1024-entry capacity is ever tuned from configuration
  (expression_cache.hpp notes).
- Whether the lexer ever emits `TokenType::Boolean` (no producer found)
  (lexer.hpp notes).
- Where `FhirpathExtension` is instantiated/exported for loading (entry
  macro not visible from the header) (fhirpath_extension.hpp notes).
- Whether `htmlChecks2` is intended to differ from `htmlChecks` — both
  dispatch to an identical block (evaluator.cpp notes, lines 4501-5000).
- Whether `repeatAll` (`fn_repeat_all`) is an intentional non-standard
  extension (evaluator.cpp notes, lines 5501-6000).
- Whether the canonical `duckdb-fhirpath-cpp` copy of `ucum_units.hpp` is
  currently identical to this repo's copy, and whether
  `fhir::ConvertToBaseUnit` has any production caller here
  (ucum_units.hpp notes).
- Whether `evalFactoryMethod` has any production dispatch caller beyond the
  `__fhirpath_factory__` sentinel path (evaluator.cpp notes,
  lines 13001-13491).
- Whether Python-side code invokes `fhirpath_predicate`/`fhirpath_repeat` by
  name (evaluator.cpp/fhirpath_extension.cpp notes, lines 2001-2500).
- The full contract of `FPValue::primitive_shadow` relative to
  `is_shadow_extension` is implemented only inside evaluator.cpp and not
  fully derivable from the header (evaluator.hpp notes).

