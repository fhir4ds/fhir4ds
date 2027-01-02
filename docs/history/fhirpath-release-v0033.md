# fhirpath — release v0.0.33 (evolution FIX round, 2026-12-31)

Engineer G (`fhirpath_python`), `fhir4ds/fhirpath/engine/**`. Native half: Engineer A
(`ae65ee6c6b2`, bundles not rebuilt) plus the round-2 asks in
`../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_fhirpath_python.md`.

- QA-D02-001 (HIGH): `[lb_av]`→kg converted through a 6-digit table and rounded UP to a whole
  unit (`1 '[lb_av]'` → `1 'kg'`). One exact UCUM mass table now (`[lb_av]` = 0.45359237 kg).
- QA-D02-002: FHIR R4 §2.9.1.6 equivalence (`~`) for datatypes (`id` ignored), Coding
  (`system` + `code`) and CodeableConcept (non-empty coding intersection); `=` unchanged.
- QA-D02-003: `1 'x' = 1 year` was `false`; an invalid unit is empty on either side.
- QA-D02-005: `toDate` accepted DateTime-shaped strings (and a trailing newline, `$` anchor).
- QA-D02-007: a root `$this` raised a bare `KeyError` in the core engine.
- QA-D01-003: the Python UDF path now reads `models/r4/path2Type.json`; `id.ofType(Element)`
  is `id` (a datatype specifier keeps the subclass rule, a primitive specifier stays exact).
- QA-D01-006 `trim()`, QA-D01-005 `join(<empty>)`/typed error/`indexOf` cardinality.
- R4 gate 1038/1038. Deferred: QA-D01-009/010/011/012 (native-only or parser).

## Round 2 — native engine (Engineer R1 `fhirpath_native2`, 2026-12-31)

`extensions/fhirpath/src/**`; every native half is pending the orchestrator's rebuild
(`fhir4ds/fhirpath/tests/unit/test_v0033_r2_native_parity.py`, strict xfails on the
native surface). The R4 gate is the Python engine and was not moved by this round.

- QA-D02-002: `jsonValuesEquivalentState` compared every child under `~`; the object branch
  now follows FHIR R4 §2.9.1.6 (`jsonObjectsEquivalentState`). `=` is unchanged.
- QA-D02-005: `toDate`/`convertsToDate` truncated any date-prefixed String (§5.5.4
  "using the format YYYY-MM-DD"); `isDateOnlyString` accepts YYYY, YYYY-MM, YYYY-MM-DD only.
- QA-D01-005: `div` of two Decimals was typed Decimal (§6.6.5 `5.5 div 0.7 // 7`) — an
  Integer whenever the exact quotient fits int64; `toDate({})` ignored an empty argument
  (§4.4.1); `fn_round` returned empty for an empty argument before judging the input type
  and an empty operand short-circuited the multi-item arithmetic check, so
  `fhirpath_is_valid` said true for `'ab'.round({})` and `(1|2) + {}`.
- QA-D01-003: `fn_asType` set `exact` from the input's effective type, so `id as Element`
  was empty although `id is Element` was true; §6.3.3 "or a subclass thereof", exactness
  is a property of the specifier.
- UCUM: the FHIRPath copy of `ucum_units.hpp` had the mean-tropical year (`a` = 365.2425 d);
  now `a` = 365.25 d and `mo` = a/12, the UCUM definitions, as the CQL atom table.
- Decision (Engineer G's item 7): the native engine is right that `1.encode('hex')` /
  `6.decode('hex')` are invalid — the official corpus marks a non-String input to a String
  function `invalid="semantic"` (testStartsWithNonString1); the Python engine must follow.

## Post-rebuild round (Engineer P, 2027-01-01, bundles from `3c17223a521`)

- 27 + 6 strict "pending rebuild" xfails of round 1/2 turned green on both slots and are plain
  assertions now (R1's `NATIVE_PENDING`, G's `_ROUND2_NATIVE`, A's seven native-only type pins
  are three-surface parity cases).
- POST-REBUILD-002: the UCUM `a` entry written in round 2 was 31536000 s (365 d), not
  365.25 d; `1 'a' = 365.25 days` was false and `1 'a' = 365 days` true on the native engine
  while `mo` (2629800 s) already assumed the 31557600 s year. Both engines now carry 31557600 s
  (Python `nodes.py`, native `ucum_units.hpp`; the native half waits for a rebuild).
- POST-REBUILD-003: `fn_round` still returned `{}` for an empty precision argument before the
  input type check (the round-2 comment said otherwise), so `fhirpath_is_valid('ab'.round({})')`
  was true; the empty argument now applies to a numeric/Quantity input only.
- Python lockstep (R1's asks): `encode`/`decode` raise the typed "Expected string" error on a
  non-String input (`ensure_string_singleton`), so all three surfaces report
  `1.encode('hex')` / `6.decode('hex')` invalid (corpus testStartsWithNonString1 class).
- `name.select(given.join(prefix))`: §5.3.1 `join(separator: String)` — the separator is a
  singleton collection holding a String; native and Python agree on `["JohnMr.Q"]`, the
  child-process pin expected the pre-fix empty. No per-item separator list exists in the spec.

## Final sweep (Engineer FS, 2027-01-01)

- Regression on the native surface (round 2, `evalBinaryOp`): the multi-item arithmetic
  check was placed before the empty propagation, so `true | ('a'|'b') / {}` answered `[]`
  where `origin/dev` (`2b81b17d8af`), the Python engine and `fhir4ds.fhirpath.evaluate` answer
  `[true]`. No corpus cell covers it (`tests-fhir-r4.xml` has no `('a'|'b') / {}`). FHIRPath
  §4.4.1 "if any operand to a single-input operator is an empty collection, the result is an
  empty collection" and §6.5 do not order the two rules; the reference engine does: fhirpath.js
  `src/fhirpath.js` `infixInvoke` returns `[]` from the `nullable` check before `math.plus`
  can throw its cardinality error (arithmetic arity `["Any","Any"]`). The block was removed;
  the C++ is byte-identical to `origin/dev` there; rebuilt at `64b698e2a08`.
- The validity helper divergence for `(1|2) + {}` (native true, Python static precheck false)
  predates this release and is pinned per surface (plain assertions) in
  `test_v0033_r2_native_parity.py`; after the rebuild that file plus
  `test_evol_it6_domain2_explorer.py` are 257 passed on both slots.

