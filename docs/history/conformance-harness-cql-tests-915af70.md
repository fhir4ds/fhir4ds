# CQL conformance harness and the cql-tests `915af70` pin (2026-12-29)

Dated record of the harness side of the cql-tests pin refresh (`79139fc` → `915af70`,
branch `fix/cql-tests-pin-refresh`). Engine-side findings of the same refresh are
recorded by their owners; this page covers `conformance/scripts/run_cql.py` and its readers.

## What the refresh exposed in the harness

- **The `<library>` cell shape.** `CqlOverloadMatching.xml` (upstream PR #142) carries the
  whole library in a `<library>` child and scores the define named by
  `<output name="output">`. `testSchema.xsd` (`Test`) makes `<expression>` and `<library>` an
  exclusive choice; `Library` carries the same `InvalidType` attribute as `Expression`. The
  gate read only `<expression>`, so all 7 cells were scored `"No expression found"` before the
  engine was asked.
- **`<capability>`** (`TestCapability`, suite → group → test). The reference runner only types
  it (cqframework/cql-tests-runner `src/models/test-types.ts`; `src/conf/test-selection.ts`,
  `src/services/test-runner.ts` and `src/shared/run-test-core.ts` contain no reader), so it
  is declared metadata. The gate records it on the cell and the report and never skips on it.
- **A stale upstream-pending ledger.** `UPSTREAM_PENDING_FIXTURES` listed 4 cells against
  PRs #183/#184; both merged and the cells passed, so the gate exited 3 by design.

## What changed

- `run_cql.py`: `iter_file_tests` reads the item under test (expression or library), its
  `invalid`, its output name and its inherited capabilities onto `CorpusTest`
  (`is_library`, `output_name`, `capabilities`); `translate_test_sql` translates a library
  as written (`library=True, output_name=...`) and returns `None` for a library with no
  `<output>`; `run_test` scores "translates although `invalid=`" as a failure. The
  `versionTo` superseding rule compares the item under test in the same shape.
- The WASM parity reader (`evaluators/cql.py::_translate`) passes the same two shapes, so
  both readers score a library cell identically.
- The shipped ledger is empty; the audit rule is exercised on a synthetic non-empty ledger
  and an empty ledger does not trip `UPSTREAM_PENDING_EXPIRY`. The two matching
  `cql-desktop-defects-*` entries left `known_gaps.json`.
- Report cells carry `shape`, `output_name` and `capabilities`.

## Measured

- Before: `2459/2479`, exit 3 (`EXIT_LEDGER_STALE`); the 7 overload cells were never run.
- After (shared tree, DuckDB 1.5.6, native slot loaded, 2026-12-29):
  `2467/2479`, exit 0. `CqlOverloadMatching.xml` 7/7.
  The 12 remaining cells are engine-side (runtime UDF/C++): `DurationInDaysA`,
  `DurationInDaysAA`, the five `Expand*` Time cells, the four `StartOf/EndOf…Null…` cells and
  `TestMeetsAfterOpenNullFalse`, all in `CqlDateTimeOperatorsTest.xml` /
  `CqlIntervalOperatorsTest.xml`.

## Round 3 (2026-12-30): REV-003, REV-004

- REV-003. `translate_test_sql` raised the unresolved `<output name>` as a bare `KeyError`
  inside the `try` whose `except Exception` reads any exception as the translation error an
  `invalid=` cell expects: a `<library invalid="semantic">` with a typo'd output name passed
  with no engine being asked. It now raises `UnresolvedOutputError(HarnessError)` and
  `run_test` catches `HarnessError` first, returning `(False, "corpus harness: …", FAILURE_HARNESS)`
  whatever `invalid=` says. `run_test` returns a 3-tuple `(passed, reason, failure_class)`;
  `FAILURE_HARNESS` is printed in the gate's attribution block with a warning.
  The WASM parity reader (`evaluators/cql.py::_translate`) catches the same class
  (label `corpus harness`).
- REV-004. `test_the_shipped_corpus_has_no_unexplained_failing_cell` asserted a non-empty
  failing set and went red on the 2479/2479 report. It now states the per-cell rule
  (every failing cell carries a `failure_class`, none is `UNEXPLAINED`) and additionally
  requires at least one scored cell, so an empty or wrong-shaped report cannot pass vacuously.
