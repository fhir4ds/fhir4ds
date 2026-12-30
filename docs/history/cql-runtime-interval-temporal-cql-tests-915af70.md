# CQL runtime interval/temporal fixes for the cql-tests 915af70 pin (2026-12-29)

Thirteen cells of the refreshed corpus (cqframework/cql-tests `915af70`) failed
at the gate on five runtime root causes.  Each fix landed in BOTH engines (the
Python fallback UDFs and the C++ extension sources) with a three-surface parity
test, `fhir4ds/cql/duckdb/tests/integration/test_cql_tests_915af70_runtime_parity.py`
(C++ only / desktop / Python only).

| Cells | Root cause | Rule (CQL reference) | Fix |
|---|---|---|---|
| DurationInDaysA, DurationInDaysAA | `days between` normalized offsets at day precision | Duration: offsets are normalized "only when the comparison precision is hours, minutes, seconds, or milliseconds" | `_compute_duration` reads the wall clock for day/week; C++ `ComputeDurationBetweenValue` likewise |
| ExpandPer3HoursPastMidnight ×2, ExpandPer3HoursPastMidnightIntervalOverload, ExpandPer25Hours ×2 | Time `expand` clipped a step that crossed midnight and emitted degenerate points | Expand: contribute "all the intervals of size per that start on or after the lower boundary and end on or before the upper boundary" | `_expand_time` / `ExpandTimeInterval`: a step leaving the day contributes nothing; `[start, start + per − one per-unit]` per contribution |
| StartOfOpenNullLowInterval, StartOfOpenNullLowOpenHighInterval, EndOfOpenNullHighInterval, EndOfOpenNullHighOpenLowInterval | `start of` / `end of` returned null for an open null boundary | Start / End (2.0): an open null boundary is an uncertainty from the point-type extremum to the other boundary | `_interval_start` / `_interval_end` → `_open_null_*_uncertainty`; C++ `IntervalBoundFunc` + `UncertaintyIntervalJson` |
| DateTimeIncludedInNoMillisecondsTrue | DateTime second-vs-millisecond bounds were uncertain | every interval operator: "seconds and milliseconds are combined as a single precision using a decimal" (1.4) | `_precision_aware_compare`, C++ `compare_bounds_nullable` |
| TestMeetsAfterOpenNullFalse | `meets` returned null for any open null operand | Meets over the §Start/§End uncertainties: false when no possible pair can meet | `_meets_before_with_uncertain_bounds`; C++ `meets_before_over_uncertainties` |

## How it was verified without a rebuild

The native bundles on disk predate the fixes, so the corpus was run on a
PYTHON-FALLBACK connection (the gate's own `iter_corpus_tests`/`run_test`,
scratch script, superseded cells skipped as the gate skips them): 2454 cells,
0 failing, 0 regressions against a `git archive HEAD` baseline of the same
run (14 failing there, 13 of them these cells).  The three changed C++
translation units compile (`-fsyntax-only`, 1.5.6 build flags); the native
answers themselves are unverified until the orchestrator rebuilds every slot.

## Expectations that changed in existing tests

Three existing tests pinned the pre-1.4 / pre-2.0 readings that the corpus
has since superseded; they now pin the spec values:
`test_amux297_interval_offset_parity.py` (two `meets` cases, null → false),
`test_interval_shadow_retirement.py` (`end of` an open null bound; a
second-precision bound included in a millisecond interval),
`test_interval_part2_parity.py` (`meets after` with open null bounds) and
`test_interval_part1_parity.py` (`per 2 hours` over `[T10, T14]` no longer
clips a partial last interval).
