# 0014. A profile is passive: the profiler never changes the statement

**Status:** accepted (AMUX-312).

## Context

`fhir4ds profile` answers "where does the time go, and which CQL definition is each part of the
SQL?" for a CQL workload on a pinned dataset. A profiler that rewrites what it measures would
answer a question nobody asked: the engineer reading the profile is diagnosing the statement the
viewer and the engine actually run (the repository's EXACT-SQL doctrine), and the conformance gate
validates that statement, not an optimized one. The alternative — letting the profiler restate
retrieve predicates to count "eligible" rows, add accessors under `fhir4ds/cql` for retrieve
terminology, or set engine tuning — each buys a figure at the price of measuring something other
than the workload.

## Decision

The capture executes the statement the translator wrote, unchanged. The only text added is
`PREPARE _fhir4ds_profile AS ` (the plan stage) and `EXPLAIN ANALYZE ` (the profile run); the only
settings changed are `enable_profiling='json'` around the profile run and `temp_directory` for an
in-memory database, each restored in a `finally` and recorded in the artifact. The profiler reads
`fhir4ds/cql`, `fhir4ds/operations`, `fhir4ds/dqm` and `benchmarks/` and modifies none of them;
the mapping from CTE to definition uses the SQL text and the public `context.definition_meta`
only. A figure that cannot be had passively is `unavailable` with its reason, never 0 and never
an estimate presented as a measurement. Two engine profiles are two processes.

Alternatives that were not taken:

- Restating retrieve predicates to count eligible rows: a second copy of the translator's rules.
- One read-only accessor for retrieve-CTE terminology: relaxes the no-change rule for a figure
  v0 does not need (open decision, plan section 12.3).
- Optimizing or hinting the statement: outside the strategy's scope (no query optimizer).

## Consequences

- `capture.sql` is byte-identical to `translate_library_to_population_sql` for the same inputs,
  and the conformance gate is unaffected by the profiler's existence.
- Per-definition figures are shares of thread-summed `cpu_time`; wall time exists per stage only.
  Retrieve-CTE terminology and eligible-row counts are unavailable in v0 and listed in
  `limitations`.
- `schema`, `operators`, `ctemap`, `backends`, `report` import neither DuckDB nor the translator,
  so the analysis is testable on recorded plans.
