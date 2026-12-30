# History — SQLQuery

Dated records, moved VERBATIM from `fhir4ds/sqlquery/AGENTS.md`. Each entry keeps its id
(`SQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SQ006 | SOF-SQ-02 SKEPTIC launch (2026-08-24) — Runner parameter coercion fidelity | fhir4ds/sqlquery/AGENTS.md |
| SQ007 | SOF-SQ-02 EXPLORER runner launch (2026-08-24) — Spec-example placeholders + tz determinism | fhir4ds/sqlquery/AGENTS.md |
| SQ008 | SOF-SQ-03 HISTORIAN launch (2026-08-24) — Cross-package integration audit | fhir4ds/sqlquery/AGENTS.md |
| SQ009 | SOF-SQ-03 EXPLORER final launch (2026-08-24) — Integration-seam boundary sweep | fhir4ds/sqlquery/AGENTS.md |
| SQ017 | Known scaling note — plan cost above ~320 nodes (QA-06-001/002, CARDED) | fhir4ds/sqlquery/AGENTS.md |

<a id="SQ006"></a>

## SOF-SQ-02 SKEPTIC launch (2026-08-24) — Runner parameter coercion fidelity
- Fixed 5 (1 HIGH + 4 MEDIUM) in `runner.py::_coerce`: the registry-derived DuckDB type was computed but never applied to temporal params — date/dateTime/time values bound verbatim as VARCHAR, so `'not-a-date'` silently produced lexicographic-compare results and non-strings surfaced as raw DuckDB errors (QA-001, HIGH). Temporal strings now cast through a DuckDB prepared `SELECT CAST(? AS <type>)` (registry-whitelisted type name, value bound — never interpolated) and failures raise `SQLQueryTypeError` with declared-vs-got detail. QA-002: Python `bool` (int subclass) rejected for integer/integer64/decimal. QA-003: int32/int64 range enforced for `integer`/`integer64` (FHIR signed-width). QA-004: `decimal.Decimal` accepted for `decimal` (converted to float). QA-005: FHIR partial dates (`2020`, `2020-06`) and partial dateTimes normalize to the earliest instant of the stated period before the cast (strict regex grammar; garbage still rejected).
- Regression tests: `fhir4ds/sqlquery/tests/test_integration.py::TestParameterCoercionFidelity` (19). Suite 89/89.
- NOT A BUG Registry: cycle detection verified complete for self-cycle, mutual 2-cycle (SQLViews), 3-cycle, and root-cycle back to the executed library's own canonical; diamond dependencies do not false-positive. Parameter path injection-safe end-to-end (dict named-params to `con.execute`; `sql-name` label validation + `quote_identifier` on DDL).


<a id="SQ007"></a>

## SOF-SQ-02 EXPLORER runner launch (2026-08-24) — Spec-example placeholders + tz determinism
- Fixed 2 (both HIGH) in `runner.py`:
  - QA-001: official spec-example SQL bodies use `:name` placeholders (sql-on-fhir-v2 `sql-query-examples.fsh` `:city`; `StructureDefinition-SQLQuery-notes.md` SQL Annotations `:patient_id`/`:from_date`); DuckDB only accepts `$name`/`?`, so such bodies died with a raw ParserException. `SQLQueryRunner._rewrite_named_placeholders` now rewrites declared-and-supplied `:name` tokens to `$name` before execution. The scanner skips single-quoted literals (`''` escapes), double-quoted identifiers, `--`/`/* */` comments, and the `::` cast operator; undeclared `:name` tokens are left verbatim so the engine's original error surfaces. Values remain prepared-statement bound — never interpolated.
  - QA-002: tz-aware native datetime params bound host-timezone-dependently (10:30+00:00 → 05:30 on host tz −5) while the same instant as a string cast to wall time 10:30. `_coerce` now normalizes aware datetimes to naive wall time (`replace(tzinfo=None)`) before the registry CAST: deterministic across hosts and identical to the string path.
- Regression tests: `TestSpecExamplePlaceholders` (6) + `TestTimezoneAwareDatetimeBinding` (2); sqlquery suite 102/102; master gate 2832/2832.
- NOT A BUG Registry additions: (1) Positional/mixed `?` bodies surface raw engine errors — named placeholders (`$name`/`:name`) are the only supported form (consistent with prior adjudication of raw undeclared-placeholder errors). (2) duckdb 1.5.2 `CAST('24:00:00' AS TIME)` returns a str — engine quirk, pass-through. (3) Dependency mechanics verified clean: 30-deep SQLView→VD chain (correct, ~0.02 s), idempotent re-execution, clean rebuild after mid-chain `DROP VIEW`, interleaved queries on one connection, None binds as SQL NULL, same param referenced 3× binds once, unicode/emoji values round-trip, DATE/TIMESTAMP params yield typed result columns with microsecond fidelity.


<a id="SQ008"></a>

## SOF-SQ-03 HISTORIAN launch (2026-08-24) — Cross-package integration audit
- Re-verified all 4 SKEPTIC fixes regression-free (resolver isinstance branch
  incl. SUBCLASS instances, typed materialization-error wrapping with
  label+canonical + `__cause__`, Library/select ambiguity carve-out,
  parameter.name sql-name validation).
- New verifications (now locked in `TestHistorianLaunch`, 4 tests): mixed
  resolver shapes (dict VD + Library dict + parsed SQLView object) in ONE
  dependency list; parse→to_dict→re-parse byte-stable + identical execution;
  nested resolver failure carries inner label+canonical; duckdb dialect
  preferred over plain `application/sql`; native C++ vs Python-fallback
  parity on VD-backed SQLQuery (identical rows both paths).
- Public API: `from fhir4ds.sqlquery import *` lands exactly `__all__` (26
  names, all accurate). `DependencyResolver` resolves at runtime to
  `Callable[[str], Union[Dict, ViewDefinition, SQLQuery, SQLView]]`.
- Fixed (LOW): `SQLQueryRunner.__init__` resolver docstring understated the
  contract (omitted parsed SQLQuery/SQLView objects); now states the full
  `DependencyResolver` contract. Suite 113/113; gate 2832/2832.


<a id="SQ009"></a>

## SOF-SQ-03 EXPLORER final launch (2026-08-24) — Integration-seam boundary sweep
- Zero code defects found; 10 boundary areas verified end-to-end on real
  DuckDB connections (probes: `.temp/qa/explorer_probe1.py`, `explorer_probe2.py`).
- Verified clean: diamond dependency graphs (shared VD canonical
  materialized per consumer edge — rows correct from both consumers;
  idempotent via CREATE OR REPLACE, documented statelessness), depth-5
  mixed chain (SQLQuery→SQLView→SQLQuery→SQLView→VD), main body combining
  a dependency view AND `:param` placeholders, dependency label colliding
  with the SOURCE table name (DuckDB Catalog error typed as
  `SQLQueryMaterializationError`, source table NOT clobbered), unicode/
  emoji SQL-body literals execute byte-correct, unicode labels rejected by
  sql-name (ASCII-only invariant), interleaved runner instances on one
  shared connection, 3-level nested failure surfaces the INNERMOST
  label+canonical with `__cause__` chain, native-vs-fallback parity on the
  depth-5 chain, parameter name equal to a dependency label (no collision).
- NOT A BUG Registry additions: (1) diamond shared canonicals are NOT
  deduplicated (resolver invoked per edge) — spec silent, runner documented
  as stateless, CREATE OR REPLACE keeps it idempotent. (2) Parameters do
  NOT flow through materialized dependency views: a dependency SQLView
  body containing `:param` fails at CREATE VIEW with a typed
  `SQLQueryMaterializationError` (label+canonical) — parameters bind only
  in the main SQLQuery body; SQLView profile forbids parameters, and
  dependency views are static CREATE VIEW statements.
- Suites: sqlquery+viewdef 1354 passed; master gate recorded in launch
  handoffs (final tree).


<a id="SQ017"></a>

## Known scaling note — plan cost above ~320 nodes (QA-06-001/002, CARDED)

Measured 2026-12-06 (Domain 7 scale pass), not fixed here because the shipped
documents are 20–30 nodes and the fix touches the planner's hot loop:

* full plan: 77 ms at 200 views (385 µs/view) → 304 ms at 640 → **1,528 ms at
  2,000** (764 µs/view, per-view cost DOUBLES). Cause: `viewdef/generator.py:133
  _fold_view_tables` folds the whole plan-wide relation map once per
  `SQLGenerator`, and a fresh generator is built per view, so it is
  `N × fold(2N entries)` (16 % of the plan at 200, 57 % at 2,000).
* one-node edit (`parts=[i]`): 0.6 ms at 60 → 11.4 at 640 → **121.5 ms at
  2,000**, because `_plan_wide_tables` snapshots the whole map once per entry
  (2 → 55 µs/entry).
* `sessionSignatures` (browser, chain document): 31 ms at 200 → 885 ms at 640,
  ~cubic, because a signature embeds its inherited signatures' SQL text.

Proposed fix (unchanged in shape): fold the map ONCE per plan and hand the
generator a pre-folded map; hand each part a read-only view of ONE map instead
of a per-entry copy; and either fold the signature graph topologically (with the
current bounded fixpoint as the cycle fallback) or hash each level instead of
embedding its text. SQL bytes and memory are already linear (927 B/view,
1.0/2.5/7.6 MB), so this is CPU only.


