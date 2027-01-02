# viewdef — release v0.0.33 FIX round (`viewdef_serve`, 2026-12-31)

QA Domain 5 findings in `fhir4ds/viewdef/generator.py`, all RESOLVED:

| id | fix | tests |
|---|---|---|
| QA-D05-001 | collection branch runs before the `$this` fast path | `test_qa_v0033_d05.py::TestQAD05001…` |
| QA-D05-002 | `_next_alias` emits ASCII, letter-first aliases | `TestQAD05002…` |
| QA-D05-003 | cardinality is its own `CASE` with its own message (`_guard_case`) | `TestQAD05003…` |
| QA-D05-005 | FHIRPath-to-FHIRPath join key aborts on several values (`_scalar_join_key`) | `TestQAD05005…` |

QA-D05-004 (CanonicalResource field types) was not in this engineer's brief.
Engine-neutral: SQL generation only, no C++ change, no bundle rebuild.

## BENCH-001 round (`viewdef_join_perf`, 2027-01-02) — one evaluation per guard

The OMOP demo ladder (182x) lost 15–17 % in `e93cc308070` (`query_all` 459.8 → 539.6 ms,
`compose` 246.7 → 285.0 ms). The bisection named `_scalar_join_key`, but no OMOP view
has a root join: the cost was the QA-D05-003 column guard, whose two lazy `CASE` levels
(type message outside, cardinality message inside) each carried the type probe, so every
passing row paid cardinality + type + type + value. The generated OMOP SQL held 789
FHIRPath UDF calls (measured on `d3197ff9250`) against 747 on the pre-split tree.

| id | fix | tests |
|---|---|---|
| BENCH-001 | the cardinality `CASE` is built from the cardinality alone and evaluated first; the type probe appears once (`_cardinality_guard`, `_guard_case` wraps in list order) | `test_qa_v0033_d05.py::TestBENCH001OneEvaluationPerGuard…` |
| BENCH-001 | `_scalar_join_key` projects once per side: `list_transform([fhirpath(...)], lambda _key: CASE … _key[1] …)[1]` (measured 4.0 → 3.0 ms on a 2,000-row join; a scalar subquery costs 390 ms and is not used) | same class, join-key pins |

Ladder after the fix, 3 runs, rows identical: `query_all` 460.1 ms (median; dev 459.8),
`compose` 251.2 ms (dev 246.7, +1.8 %). SQL generation only; no C++, no bundle rebuild.
