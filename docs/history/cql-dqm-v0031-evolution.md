# CQL / DQM evolution — v0.0.31 FIX phase (area R2-CQL-DQM, 2026-12-28)

Remediation pass over the QA D03 / D04 / D07 / D09 findings and the REV-A code-review
items. Branch `release/v0.0.31` from `4fda1c6b9c8`.

## Fixed

| Id | Root cause | Change |
|---|---|---|
| QA-D09-001 (HIGH) | (a) `_synthesize_target_from_resource_select` copied an ORDERED/LIMIT-1 lookup's ORDER BY next to a `list()` aggregate (binder error); (b) the let-CTE `_cse_deflist_*` was emitted AFTER the owner's `__pre_*` value CTE (forward reference) | ordered lookups aggregate over an inner select that keeps ORDER BY/LIMIT (`_operators.py`); let-CTEs emitted before the pre-compute CTE (`translator.py`) |
| QA-D07-001 (MED) | the compound-Boolean value CTE carried the NESTED audit macros; textual substitution copies each operand 3-4x, so depth k gave ~3^k leaf subqueries (k=5 3.6 s, k=8 binder depth limit) | `_fully_demote_audit_to_bool` in the `is_already_audit` branch of `cte_manager.py`; k=5/6/8 now 0.25/0.34/0.57 s (main: 0.26/0.32/0.59); NULL preserved |
| QA-D03-001 (MED) | test asserted the removed host-offset behaviour (pre FHIR4-167) | test asserts UTC by default and the request offset after `set_evaluation_request` |
| QA-D03-003 (MED) | tuple list fields were parsed back as `["VARCHAR"]` | element type from the field's static CQL type (`_property.py`, `_utils.py`); the query-ALIAS shape over a tuple is still VARCHAR (ledgered) |
| QA-D09-002 (MED) | `extract_population_evidence_filters` read only the plain star-select; the criteria of `exists(inlineA union inlineB)` live in the union arms | arms of the union (also through an `SQLSubquery` wrapper) are read |
| QA-D09-003 (MED) | digest artifacts were engine-blind | `engine` in `content_digests.json` + `all_measures_summary.json`, `>>> engine:` banner on the run path |
| QA-D09-004 (LOW) | a stopped run did not name the measures it never reached | `not_run` in the digest file; `repeat_compare` refuses it (and an engine mismatch) |
| QA-D04-001 (LOW) | measure population gated on an undeclared IPP (all-False mask) | gate only when the group declares IPP |
| QA-D04-002 (LOW) | the `connection` argument implied per-connection scope | docstring states the process-wide scope |
| REV-A-001 (MED) | setters constant-folded | `SetVolatile(true)` on both setters (C++, needs the release rebuild) |
| REV-A-002 (MED) | `except Exception` → None/False hid resolver defects | removed at `translator.py`, `function_inliner.py`, `inference.py`, `_property.py` |
| REV-A-003 (MED) | catalog probe returned True on any exception; cache stale | `duckdb.Error` only + WARNING; `context.sql_function_names` reset by `clear()`; marker named |

## Deferred (with reason)

- QA-D03-002 point `during` ignores timezone offsets: net-new semantics in both engines
  (`intervalContains`, `interval.cpp` + `udf/interval.py`), no fixture pins it, DQM blast
  radius unknown — needs a corpus run before any change. Recorded as a known gap in
  `extensions/cql/src/AGENTS.md`.
- QA-D03-004/005/006/007/008 (LOW, pre-existing, python_only tier or authored edge shapes).
- QA-D07-002 (repeat memory growth, C++ guard is by count not bytes), QA-D07-003/004
  (native cost model / inliner CSE) — pre-existing, not v0.0.31 regressions, net-new work.
- QA-D09-005 (runner vs evaluator evidence pruning), QA-D09-006 (false-branch comparison
  evidence), QA-D09-007 (undefined identifier inside a criteria is a binder error, not a
  typed one — the fix is an unknown-identifier check in the translator with wide blast radius).

## Validation

- `fhir4ds/cql/tests/unit` + `fhir4ds/dqm/tests/unit`: 2914 passed (after the fake-DB fix).
- Integration subset (audit, FHIR4-104/143 nullability, track2, wp30, wp62, amux275, FHIR4-167,
  interval part2, comparison parity, FHIR4-149): 71 + 251 passed; one expected red —
  `test_7_setters_are_volatile_...` (behavioural half needs the rebuilt bundle).
- DQM conformance CLI, us-core-2025 `--measure CMS2,CMS69`: 2/2 perfect, native engine,
  with and without `--audit`.

## C++ files changed

`extensions/common/evaluation_request_setters.hpp` only (both setters volatile). No rebuild done.

## Review 2 remediation (R7-REVIEW2, 2026-12-29)

Scope: the MEDIUM findings of code review 2 plus the small LOW ones. Python only: no C++
source changed, so no bundle was rebuilt (the four native md5s and the wasm manifest are
those of the release-readiness rebuild).

### Decisions

- Boundary precision argument (CR2-C-002). No official cell covers a `null` precision or a
  precision beyond a type's finest unit. Decided: `null` is an omitted argument (the same
  rule as `substring(1, null)` and the native engine); a precision beyond millisecond (17)
  is taken at 17 (the native behaviour; the reference clamps rather than errors, while
  the official Decimal cells `lowBoundary(32)`/`(39)` stay empty as pinned). The fallback
  also widened a Date only to the hour step (`@2014.lowBoundary(17)` = `2014-01-01T00`);
  it now fills every step like native.
- Exit codes (CR2-P-003). One classifier, `fhir4ds/cli/exit_codes.py`. A refused write is
  exit 1 everywhere; an existing file the process may not read stays exit 2 (the `testgen`
  include-closure rule pins it and was not weakened).

### Fixed

| Id | Root cause | Fix |
|---|---|---|
| CR2-C-002 | fallback `_boundary` rejected a null/empty precision collection; `_date_boundary` beyond day built `T{hour}` only; `to_string` dropped the precision-0 marker | `datetime.py::_normalize_precision`, Date widens through `_datetime_boundary`, precision capped at 17; `misc.py::to_string` keeps the marker |
| CR2-C-001 | Kuhn's augmenting paths re-evaluated pairs | n x n verdict matrix in `equality.py::_perfect_matching` (Python). C++ half DEFERRED (needs a rebuild of every slot) |
| CR2-P-001 | `meta` shape never validated at the boundary; the writer called `.get` on it | `resources.py::require_object_meta`, called by `parse_resource_body` and `writes.py::_decode`: 400 `value` on `meta` |
| CR2-P-002 | a conditional `pytest.skip` turned a failed premise green | the premise (the composer carries three hops) is asserted |
| CR2-P-003 | three CLIs, three exit-code rules | shared `exit_code_for`; `enrich` and `testgen` call it, `claims` keeps its behaviour through it |
| CR2-P-004 | comment described the other branch | reworded |
| CR2-C-006 | `ROLLBACK` in the `except` path could replace the original error | rollback failure logged at WARNING, original re-raised |

### Deferred

CR2-C-003 (doc entry outside my area: `docs/reference/`), CR2-C-004 (C++ exponent bound,
needs a rebuild), CR2-C-005, C-007, C-008, C-009, C-010, CR2-P-005, P-006, P-007 (LOW,
pre-existing, not v0.0.31 regressions or net-new behaviour).

### Validation

- `test_v0031_r1_fhirpath.py` 17 passed; every test file naming a boundary function: 418 passed.
- `fhir4ds/fhirpath/tests/unit/test_perfect_matching_memo.py` 2 passed (first run: red).
- `fhir4ds/cql/tests/unit/loader` 323 passed; `fhir4ds/viewdef/tests/ips` 86 passed, 0 skipped.
- `fhir4ds/cli/tests/test_exit_codes.py` + `fhir4ds/{enrichment,claims,testgen}/tests`: 437 passed.
- `fhir4ds/serve/tests`: 390 passed, 1 skipped (HF environment). FHIRPath R4 1038/1038
  (report under /tmp); `build_extension_bundles.py --verify` 4/4.

### C++ files changed

None.
