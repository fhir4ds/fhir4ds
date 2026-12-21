# fhir4ds.profile — architecture

Part of: [fhir4ds](../../../AGENTS.md). Working notes: [fhir4ds/profile/AGENTS.md](../../fhir4ds/profile/AGENTS.md).
Decision record: [ADR 0014](../adr/0014-a-profile-is-passive-the-profiler-never-changes-the-statement.md).
Plan: `fhir4ds-private/docs/architecture/plans/FEATURE_WORKLOAD_PROFILER.md` (v2).

## Purpose

`fhir4ds/profile` is a passive, versioned record of ONE evaluation of a CQL library on one
connection (AMUX-312). One command answers: where the time goes (stage timings, operator
shares), what the SQL is and which CQL definition each CTE belongs to (with an attribution
status on every figure), what it read and on which engine it ran, and — from M5 — whether a
change altered the answer. It is a diagnostic for fixtures and snapshots; it does not optimize.

## Module map

| file | responsibility | key symbols |
|---|---|---|
| `schema.py` | Schema 1 of the artifact; every number a `Metric` with `status` and `source`; `from_dict` refuses another major version | `Profile`, `Metric`, `DefinitionRow`, `CteRow`, `TIMING_NOTE`, `LIMITATIONS` |
| `capture.py` | The capture session: the only module that imports DuckDB and the translator; stages, settings, input sizes, memory, results and digest, backends, mapping | `capture_profile`, `CaptureInputError`, `PLAN_PREFIX`, `PROFILE_PREFIX`, `NOISE_BAND_MS` |
| `operators.py` | `EXPLAIN ANALYZE` JSON (1.5 and 2.0 shapes) -> families, top nodes, repeated filters, fanout, plan CTE nodes | `analyze`, `detect_shape`, `read_query_totals`, `plan_ctes`, `total_own_time_ms`, `UnsupportedProfileError` |
| `ctemap.py` | Statement -> CTE ranges (INV-8), kinds, consumers; definition -> attribution status; the unattributed share | `split_ctes`, `reconstruct`, `map_ctes`, `DefinitionInfo`, `CteMapping` |
| `backends.py` | Function name -> `python_only` / `python_preferred` / `native_or_builtin` | `classify`, `plan_function_names` |
| `_sqlscan.py` | Paren-, string- and comment-aware scanner of ONE statement | `tokenize`, `cte_entries`, `base_tables`, `mask_literals` |
| `report.py` | Markdown and one self-contained escaped `index.html` from an artifact | `render_markdown`, `render_html`, `sections` |
| `fhir4ds/cli/profile.py` | `fhir4ds profile run|report` | `configure_parser`, `run` |

## How it fits together

1. **Capture.** `capture_profile(connection, *, identity, cql_text, library_loader, populations,
   parameters, patient_ids, repeats=5, engine="as-is")` registers, reads the engine, then times
   exactly one call per stage: parse, `prepare_population_metadata`, SQL generation, `PREPARE`,
   one warm-up plus `repeats` executions, and `EXPLAIN ANALYZE`. The statement runs unchanged
   behind the two prefixes (ADR 0014). A failure is recorded, not raised.
2. **Operator analysis** reads the profile JSON without DuckDB. Shares are taken of each node's
   own thread time, which adds up to the query `cpu_time` on both shapes.
3. **Mapping.** `ctemap.map_ctes` takes the statement, the plan's `CTE` nodes and the public
   `DefinitionMeta` fields. Statuses: `measured` (own CTE node, one consumer), `shared` (own
   node, two or more consumers or two definitions listing it), `estimated` (no own node; the
   sum over the source retrieve CTEs, an upper bound), `unavailable` (nothing guessed). The
   share outside every `measured` CTE is stored as `unattributed_cpu_share`.
4. **Backends.** A name absent from a connection loading only the two bundles is `python_only`;
   a name in `_PYTHON_PREFERRED_CPP_CONFLICTS` is `python_preferred`; else `native_or_builtin`.
5. **Report.** `report.sections` builds the content from a `Profile`; the renderers format it.
   The banner is the first line; every figure carries its status; wall time appears in the stage
   table only.

## Resources

- The QI-Core 2025 fixture database through `BenchmarkDatabase` (CMS50, CMS125 light; CMS0334
  heavy); `tests/fixtures/` holds a recorded CMS50 1.5.6 plan and a trivial 2.0.1 plan.

## Invariants and traps

- INV-1 no file under `fhir4ds/cql` changes; INV-2 passive capture; INV-3 every number
  labelled; INV-4 no per-definition wall time; INV-7 pure analysis modules; INV-8 CTE ranges
  reconstruct the text; INV-9 nothing workload-specific, no new dependency.
- On DuckDB 1.5 the plan's `CTE` nodes form a nested chain: a CTE's subtree excludes its child
  `CTE` nodes, and the final projection is counted in the last CTE.
- The harness database registers the UDFs itself: the CLI reaches the fallback engine on a
  fixture through `USE_CPP_EXTENSIONS=0`, on a snapshot by leaving the connection unregistered.
- `--snapshot` profiles every patient in the table with the `--population` labels; Measure
  resources as population sources are a `fhir4ds workload` feature, not a profiler input.
