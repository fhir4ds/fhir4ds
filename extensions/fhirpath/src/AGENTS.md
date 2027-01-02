# extensions/fhirpath/src — working notes

## Where things live

- Engine library: `extensions/fhirpath/src/fhirpath/` — `lexer.hpp`/`lexer.cpp`
  (tokens), `parser.hpp`/`parser.cpp` (AST construction), `ast.hpp` (node and
  C++11 tagged-union value types), `evaluator.hpp`/`evaluator.cpp` (the
  13,491-line tree-walking evaluator and value model), `expression_cache.hpp`
  (LRU AST cache), `arena_allocator.hpp` (per-batch string arena),
  `ucum_units.hpp` (shared UCUM table).
- DuckDB host: `extensions/fhirpath/src/include/fhirpath_extension.hpp`/
  `fhirpath_extension.cpp` — extension entry point, bind-time analysis,
  raw-JSON fast paths, the eleven UDF callbacks, UDF registration in
  `LoadInternal`.
- The evaluator is a monolith: read the surrounding lines before editing
  anything — many chunks start or end mid-function.

## Rules to keep

- C++11 only (DuckDB v1.5.2 constraint): no `std::optional`, `std::variant`,
  `std::string_view`.
- Reference yyjson types via `namespace duckdb_yyjson` only; a plain forward
  declaration breaks with DuckDB v1.5.x (evaluator.hpp:14-20).
- Preserve Decimal parity with the Python fallback (the conformance
  authority): every Decimal/Quantity result must carry `source_text`; exact
  text arithmetic uses 28 significant digits, ROUND_HALF_EVEN.
- Row resilience: return empty collections / NULL for data-dependent errors;
  only `std::bad_alloc` propagates from `EvaluateFhirpath`. Spec errors
  throw `FHIRPathSpecError` (a distinct type — do not collapse it into
  `runtime_error`; the UDF layer branches on it).
- `now()`/`today()`/`timeOfDay()` and the offset-less-DateTime offset come from the evaluation request (`extensions/common/evaluation_request.hpp`, FHIR4-167): the fixed instant when one is set, else the live clock, rendered at the request offset (default UTC). Read the state only through that header; never add a host local-time reader. This extension registers `cql_set_evaluation_offset` / `cql_set_evaluation_timestamp` over the same object the CQL extension uses.
- Fast paths must decline (return false) to the full evaluator on any
  uncertainty; never return a fast-path "absent" as an authoritative answer.
- Shared instance/thread-safety: `fhirpath::Parser` is not thread-safe — use
  per-call or thread-local instances; `ExpressionCache` is mutex-protected
  but single-lock (get-heavy workloads serialize).
- Convert JSON-backed `FPValue`s to owned values before `yyjson_doc_free`;
  collect list offsets/counts before any `ListVector::PushBack` and write
  `list_entries` afterwards.
- Keep tables in sync: `KEYWORDS` with the `TokenType` enum, the known-function
  set, arity/singleton lists in `evalFunction`, `fhirTypeIsA`/`fhirFieldType`
  maps, the `fhirpath_is_valid` error-prefix list with Python's
  `_is_valid_empty_result_error`.
- `kFhirChoiceArms` is generated (from
  `fhir4ds/fhirpath/models/r4/choiceTypePaths.json` via
  `scripts/build_fhirpath_choice_arms.py`) and tripwire-tested — never
  hand-edit it.
- `kUnicodeCaseFold`, `kFhirElementNameTypes` and `kFhirTypeChildren` in
  `evaluator.cpp` are GENERATED (Python 3.11 `str.casefold()`; the Python
  engine's `models/r4/path2Type.json`) and sit between GENERATED markers —
  never hand-edit them; the generator belongs in `scripts/`.
- Every `arg[n]` read in `evalFunction` follows an `arg.empty()` check
  (`X.join(<empty>)` segfaulted the process without it, v0.0.33 QA-D01-001).
- `ucum_units.hpp` (this copy) is no longer byte-identical to the CQL copy
  (`extensions/cql/src/include/shared/ucum_units.hpp`, which the CQL engine no
  longer reads): `a` = 365.25 d (31557600 s, the Julian year) and `mo` = a/12 (2629800 s) are the
  UCUM definitions, pinned by `fhir4ds/fhirpath/tests/unit/test_v0033_r2_native_parity.py`;
  never multiply by the temperature sentinel factors (-1.0/-2.0).
- `type()` of a JSON object the R4 model and the structural heuristic cannot name is `FHIR.object`: `inferredFHIRComplexType` answers `""` there, so the `type()` site substitutes `object` (the `is`/`as`/`ofType` site keeps `""` as "not inferred"). An empty name reached a ViewDefinition `type().name` column (`test_unnest_large_collections.py`, v0.0.33 sweep); the Python twin answers `object`.
- `fn_round` judges the input type BEFORE an empty precision argument returns
  empty (§4.4.1 applies to a well-typed call only): `'ab'.round({})` is the
  non-numeric-input error `'ab'.round(2)` raises, so `fhirpath_is_valid` is false.
- `~` alone carries FHIR R4 §2.9.1.6 (`jsonObjectsEquivalentState`: a datatype
  ignores `id`, a Coding is `system`+`code`, a CodeableConcept is a non-empty
  coding intersection); `=` (`jsonValuesEqualState`) compares every child.
- `fhirpath_is_valid` judges an operand's TYPE before an empty argument
  short-circuits (`'ab'.round({})` is invalid, as the Python engine says); an empty
  operand still beats a sibling's CARDINALITY error in arithmetic (`true | (1|2) + {}`
  is `[true]`, as the reference engine's nullable check runs before its cardinality
  throw). Round 2 moved the multi-item check ahead of `evalBinaryOp`'s empty
  propagation; the final sweep reverted it — do not reintroduce it.
- Equal-error-policy asymmetries are deliberate: `=`/`!=` return empty for
  incomparable operands while `~`/`!~` return false; `length`/`upper`/`lower`
  throw on non-String while `trim` returns empty. Do not "normalize" them.
- After any change, rebuild and copy the extension to
  `fhir4ds/fhirpath/duckdb/extensions/`.

## Traps

- `is_shadow_extension` is provenance, not shape; shadow items are dropped
  only at the single top-level exit of `Evaluator::evaluate` — filtering
  earlier breaks `birthDate.count()` (evaluator.cpp:3838-3863).
- `~`/`!~` share token types with `=`/`!=`; distinguish by token text
  (parser.cpp:173-192).
- Integer literals cap at 2147483648 (int32 minus-headroom); the Long
  literal `9223372036854775808` is an LLONG_MIN parser sentinel, and unary
  minus special-cases it before evaluating the operand (parser.cpp:18-33;
  evaluator.cpp:10739-10750).
- Evaluator error-message wording is a cross-language contract
  (`fhirpath_is_valid` prefix-matches it); changing strings silently flips
  validity results.
- Parser/lexer errors are split-brained: flag (`hasError()`) vs thrown
  `std::runtime_error`; the parser hardcodes "unterminated comment" as the
  lexer error message regardless of kind (parser.cpp:42-44).
- Scope state (`defined_variables_`, `chain_defined_vars_`,
  `index_context_`) must be saved AND restored around criteria/projection
  evaluation or `defineVariable`/`$index` leak across chained expressions.
- String functions use Unicode code-point positions, not byte offsets; the
  `utf8*` helpers exist for that — don't mix in byte arithmetic.
- `toNumber` silently returns 0.0 for garbage input while `toBoolean`
  throws — intentional asymmetry.
- The `__fhirpath_factory__` sentinel string reroutes any function call to
  `evalFactoryMethod` before arity checks.
- Dates: precision encoding is positional (1=year…7=millisecond);
  `tz_offset_minutes == INT_MIN` means "no timezone"; timezone offsets cap
  at 14:00; year must be 1..9999.
- `ArenaAllocator` pointers are valid only until `reset()`/destruction or a
  growing `allocate()`; `arenaString` silently falls back to the input
  pointer when no arena is set (lifetime differs between batched and
  unbatched use).

## Tests

- The notes do not establish a `pytest` suite for this C++ package; the
  instructions template `python3 -m pytest extensions/fhirpath/src/fhirpath/tests -q`
  does not correspond to an existing directory. C++/SQL test code lives under
  `extensions/fhirpath/test/` (`extensions/fhirpath/test/python/conftest.py`,
  `extensions/fhirpath/test/sql/fhirpath.test`); check `extensions/fhirpath/Makefile` and
  `extensions/fhirpath/CMakeLists.txt` for the actual runner. Do not assume
  pytest here.

## Further reading

- Architecture page:
  [docs/architecture/extensions__fhirpath__src.md](../../docs/architecture/extensions__fhirpath__src.md).

