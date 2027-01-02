# cql-tests refresh, round 4: the tests area (2026-12-30)

Round 4 of the `bug_fix` workflow on `fix/cql-tests-pin-refresh` (PR #167), remediation
engineer "tests" (BUGFIX-101, BUGFIX-102, BUGFIX-105). No engine source changed; no C++
changed; nothing waits on the rebuild.

## BUGFIX-101 (HIGH) — the ambiguity tests failed as `[XPASS(strict)]`

`fhir4ds/cql/duckdb/tests/integration/test_overload_resolution_parity.py` marks its
ambiguity tests `STAGE2 = pytest.mark.xfail(strict=True)` and says in its own comment that
they "must be un-marked" once the behaviour lands. The translator fix `8c04e5e6495`
(`overload_call.choose_call_overload(..., strict=True)`) landed it on both engines, so the
strict marks failed on the four cells (native and python-fallback, two tests). The message
contract (`Ambiguous call to function 'A'(Integer)...'A(Long)', 'A(Decimal)'`,
`fhir4ds/cql/translator/overload.py:698`) and the multi-argument tie `A(1, 1)` already
satisfied the parity file; the newer unit file asserts the same text. Nothing in the
translator was changed. The two tests were un-marked; the 20 cells that are still Stage 2
(an unresolvable call, fluent/method receiver resolution) keep their strict marks.

## BUGFIX-102 (MEDIUM) — three `None` pins for a second-versus-millisecond bound

All three pinned the pre-1.4 reading of cql-tests `DateTimeIncludedInNull`. From CQL 1.4
"seconds and milliseconds are combined as a single precision using a decimal"
(CqlIntervalOperatorsTest.xml:1137-1141, `DateTimeIncludedInNoMillisecondsTrue`, v1.4,
expected `true`), the same rule the runtime rounds put into `_precision_aware_compare` and
the native `compare_bounds_nullable`. Each new value was checked against the rule:

- `test_iter2_qa_regression.py`: `_precision_aware_compare('...00:00:00.000', '...00:00:00')`
  is `0` (the `.000` reads equal). The test is renamed
  `test_precision_aware_compare_returns_zero_for_ms_vs_second`; a new
  `..._returns_none_for_second_vs_minute` keeps the "every other mismatch is uncertain"
  half of the QA-002 claim pinned.
- `test_wasm_cpp_surface.py` (AMUX-287): `intervalOverlaps([Jun 30 23:59:59.000Z],
  [Jan 1 00:00:00.000, Jul 1 00:00:00))` is `True`: the open end is the predecessor of
  Jul 1 at second precision and the instant is same-or-before it. Native and Python agree.
- `test_fhir4_167_engine_agreement.py::test_the_fixture_restores_the_native_request_state_too`:
  NOT a regression of the evaluation-request fixture. Under the combined rule the old probe
  answers `True` at offset 0 AND at the shifted `-360`, so its "polluted is not None" half
  passed vacuously and its `None` half could never pass. The probe was re-designed to a
  shape whose answer is determined and offset-dependent: `[Jan 1 00:00:00, Jul 1 00:00:00)`
  (offset-less, so it assumes the request offset) against `Jan 1 00:30:00+00:00`, both at
  second precision: `False` under `-06:00`, `True` under the UTC default. The test now
  asserts both values exactly (it used to assert only `is not None`).

Sweep of both test trees for the old reading: no further assertion; two stale COMMENTS that
still cited `DateTimeIncludedInNull` as doctrine were corrected
(`test_interval_part2_parity.py`, `test_interval_part1_parity.py`).

## BUGFIX-105 (MEDIUM) — the gate-integrity test is expat-build dependent, not order dependent

`test_a_ledger_names_only_cells_its_corpus_still_asserts` rewrote its fixture with
`_FAILING_XML.replace('version="1.0"', 'version="2.0"')`, which also rewrites the XML
declaration to `<?xml version="2.0"?>`. The CI traceback stops at
`XML declaration not well-formed: line 1, column 15` — the declaration's `version`
pseudo-attribute. The libexpat linked into GitHub's hosted Python (3.10.22 and 3.11)
rejects an XML version other than `1.x`; the local builds (expat 2.4.7 on 3.10.12, 2.5.0 on
3.11.10) accept it. The replace now targets the `<test name="AwaitingUpstream" version="1.0">`
element only; the declaration stays `1.0`. The test's three assertions are unchanged.
Reproduced only as the rewritten first line (the local expat cannot raise); the CI run is
the confirmation.

## Not in this area, for the orchestrator

- The 12 `test_cql20_functions.py::TestRoundQuantityNativeSurface` failures in the local
  sweep are the build-tree loader (`Failed to load .../build/release/extension/cql/cql.duckdb_extension`,
  built for v2.0.1, run under 1.5.6), the same environmental cause as the 17 errors.

## Validation (DuckDB 1.5.6 native slot, Python 3.10.12 unless noted)

Touched files under `scripts/capped.sh 64 4 python3 -m pytest <paths> -q -p no:cacheprovider`:
parity + unit overload files 228 passed, 20 xfailed; interval/eval-request files 94 passed;
`test_cql_corpus_gate_integrity.py` 31 passed (serial and `-n auto`). Python 3.11.10 /
DuckDB 2.0.1: 240 passed, 20 xfailed (overload parity, engine agreement, iter2, overload
unit); 38 passed (gate integrity, wasm cpp surface). Whole `fhir4ds/cql/tests` tree on
3.10: see the handoff (`engineer_handoff_tests.md`) for the count.

## Doctrine added

`fhir4ds/cql/AGENTS.md`, Testing and procedures: strict `xfail` marks are un-marked when
they pass; a second-vs-ms `None` pin is the superseded reading and a probe that relied on it
is re-designed; an XML fixture rewrite targets the element, never the declaration.
