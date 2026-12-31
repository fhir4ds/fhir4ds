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
