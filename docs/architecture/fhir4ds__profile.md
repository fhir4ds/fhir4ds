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
| `schema.py` | Schema 2 of the artifact; every number a `Metric` with `status` and `source`; `from_dict` refuses another major version | `Profile`, `Metric`, `DefinitionRow`, `CteRow`, `identity_contradiction`, `TIMING_NOTE`, `LIMITATIONS` |
| `capture.py` | The capture session: stages, settings, input sizes, memory, results and digest, backends, mapping; imports DuckDB and the translator | `capture_profile`, `verify_identity_arguments`, `CaptureInputError`, `PLAN_PREFIX`, `PROFILE_PREFIX`, `NOISE_BAND_MS` |
| `bindings.py` | The engine-side functions `compare` needs, handed to it: the harness's `classify` and `verify_identity` over one field. With `capture` the only module that imports the engine packages | `classify_results`, `verify_identity_field` |
| `operators.py` | `EXPLAIN ANALYZE` JSON (1.5 and 2.0 shapes) -> families, top nodes, repeated filters, fanout, plan CTE nodes | `analyze`, `detect_shape`, `read_query_totals`, `plan_ctes`, `total_own_time_ms`, `UnsupportedProfileError` |
| `ctemap.py` | Statement -> CTE ranges (INV-8), kinds, consumers; definition -> attribution status; the unattributed share | `split_ctes`, `reconstruct`, `map_ctes`, `DefinitionInfo`, `CteMapping` |
| `backends.py` | Function name -> `python_only` / `python_preferred` / `native_or_builtin` (bundles-only presence), plus `provided_by` / `execution` from three catalogs compared by name (PR124-R06) | `classify`, `plan_function_names`, `execution_text` |
| `compare.py` | Two profiles -> refusal, not-comparable, warnings, equivalence class, then cost differences; pure, takes its comparator and identity check as arguments | `compare_profiles`, `not_comparable_reason`, `render_markdown`, `result_to_dict` |
| `_sqlscan.py` | Paren-, string- and comment-aware scanner of ONE statement | `tokenize`, `cte_entries`, `base_tables`, `mask_literals` |
| `report.py` | Markdown and one self-contained escaped `index.html` from an artifact | `render_markdown`, `render_html`, `sections`, `md_cell` |
| `fhir4ds/cli/profile.py` | `fhir4ds profile run|compare|report` | `configure_parser`, `run` |

## How it fits together

1. **Capture.** `capture_profile(connection, *, identity, cql_text, library_loader, populations,
   parameters, patient_ids, repeats=5, engine="as-is", plan=True)` registers, reads the engine,
   then times exactly one call per stage: parse, `prepare_population_metadata`, SQL generation,
   `PREPARE`, one warm-up plus `repeats` executions, and `EXPLAIN ANALYZE`. The statement runs
   unchanged behind the two prefixes (ADR 0014). A failure is recorded, not raised.
   Before the engine registers, the identity's `populations` and `parameters` are checked
   against the arguments (`verify_identity_arguments`, PR124-R02); `snapshot`, `terminology`
   and `contract_hash` are what the caller attests, and `run.identity_verification` says so.
   The schema (major 2) records what ran in `identity.run`: the loader refuses an artifact
   whose `identity.workload` contradicts it (`identity_contradiction`), and `compare`
   refuses it by the field `identity`.
   A failure after the first timed sample keeps the completed samples and the first result,
   labelled: `stages.execute_ms.completion` (`complete`, `incomplete`, `not run`) with
   `samples_requested` / `samples_completed`; the median, min and max over a partial set carry
   `incomplete: N of M samples` - for `execute_prepared_ms` too. The loader recomputes the
   label: `complete` with other counts, other samples or a capture `error` outside the
   `profile` stage is refused by name; `compare` refuses an incomplete prepared stage as well
   as the raw one. `run.mode` says `execute`, `plan-only` or `translate-only`.
   `results.stable_across_samples` digests the rows of every execution that returned rows
   (warm-up and timed samples) and says whether they all answered the same; rows are stored once. Two stop
   modes for a statement too slow to run, each leaving what it did not measure `unavailable` with
   the reason: `repeats=0` stops after `PREPARE`; `plan=False` (with `repeats=0`; CLI
   `--translate-only`) stops after translation, for a statement whose PLAN is the problem.
2. **Operator analysis** reads the profile JSON without DuckDB. Shares are taken of each node's
   own thread time, which adds up to the query `cpu_time` on both shapes.
3. **Mapping.** `ctemap.map_ctes` takes the statement, the plan's `CTE` nodes and the public
   `DefinitionMeta` fields. Statuses: `measured` (own CTE node, one consumer), `shared` (own
   node, two or more consumers or two definitions listing it), `estimated` (no own node; the
   sum over the source retrieve CTEs, an upper bound), `unavailable` (nothing guessed). The
   share outside every `measured` CTE is stored as `unattributed_cpu_share`. A CTE's `rows` is
   the cardinality of the `CTE_SCAN` nodes that read it: the `CTE` node itself reports 0 on
   DuckDB 1.5.6 and 2.0.1 whatever it holds, and a body root that is a delim join reports 0 too.
4. **Backends.** A name absent from a connection loading only the two bundles is `python_only`;
   a name in `_PYTHON_PREFERRED_CPP_CONFLICTS` is `python_preferred`; else `native_or_builtin`.
   The class answers "could a browser answer this?", not "what ran": on a fallback engine a
   function with both implementations (`fhirpath_text`, `coding_matches`) still reads
   `native_or_builtin`. The engine is `identity.engine.mode` and the report's first line.
   What RUNS (PR124-R06; supersedes this design's backend-class decisions): each row carries
   `provided_by` and `execution`, decided from three catalogs compared by name - the bare
   DuckDB catalog (one fresh connection per capture, about 20 ms, `catalogs.bare_read_ms`),
   the bundles-only catalog per bundle, and the profiled connection's `duckdb_functions()`.
   DuckDB built-ins stay DuckDB on a fallback engine; a bundle-only function is C++ or the
   Python fallback by the engine flags (per the providing bundle when mixed); a registered
   macro is named as one; a built-in that a registered macro is defined over runs the macro
   (the label says it shadows the built-in; measured on DuckDB 1.5.6 and 2.0.1, where the
   macro wins name resolution); any other name several providers share is "cannot be
   established by name".
   The report's "what runs" column prints it; occurrences are textual, an estimate.
   PR124-R08: `plan_ms` (a separate PREPARE probe) and `execute_ms` (the statement text
   submitted as is: binding, planning, execution, fetch) OVERLAP and are never added;
   `Stages.overlap_note` says so beside the timing note and the report and compare print it
   with the stage table. `execute_prepared_ms` times `EXECUTE` of the capture's own prepared
   statement (same samples and median; deallocation moved after it); where complete,
   `plan_ms + execute_prepared_ms` is the non-overlapping split. The input fingerprints cost one
   scan each, taken once per capture: about 39 ms for 200k rows of ~900 bytes and 17 ms for 200k
   terminology rows (measured 2026-12-23, DuckDB 1.5.6); the time is inside `capture_duration_ms`
   and is not isolated.
5. **Report.** `report.sections` builds the content from a `Profile`; the renderers format it.
   The banner is the first line; every figure carries its status; wall time appears in the stage
   table only. A by-size table lists the largest CTEs of the statement text first.
6. **Compare** (`fhir4ds profile compare BEFORE AFTER --out DIR`). Refusal first: any identity
   field of plan 5.6 step 1 (`snapshot`, `contract_hash`, `terminology`, `populations`,
   `parameters`) -> exit 2 and no cost table (a profile of another schema major version is
   refused by the reader). Then the inputs that ran (PR124-R01): a difference in any
   `identity.input_identity` field - `source_relation` (its content digest: row count, column
   names, `sum(hash(row)::HUGEINT)` (multiplicity-sensitive), `bit_xor(hash(row))` and
   `count(DISTINCT hash(row))` (fingerprint v2, `RELATION_FINGERPRINT_EXPRESSION`; the relation's
   name, table or view, is shown but not compared),
   `terminology` (the per-URL member digest), `patient_scope`, `libraries` (each text by alias),
   `fixture` - refuses with one line per field naming both sides, whatever the results are
   (`Comparison.input_refusals`; the first is `refusal`). A field nobody took on either side, or
   an artifact without the block, is an `input_warnings` entry and the comparison is labelled
   `inputs unverified` in `compare.json`, `compare.md` and the summary line; the one exception is
   a reason in `INPUT_IDENTITY_NOT_APPLICABLE` (a snapshot capture has no suite fixture), which
   says the input does not exist. Then warnings (PR124-R07: EVERY recorded difference - engine:
   DuckDB version, native flags, bundles, fhir4ds version, mode, the loaded-extension list and
   the shadow-preference list as sets; settings: every `RECORDED_SETTINGS` field, the
   scalar-subquery mode included; run: repeats, warm-up, patient count). Each warning is
   `cost_comparability` (settings threads, memory limit, temp directory, scalar-subquery mode, TimeZone; optimizer and ordering settings are not recorded - `LIMITATIONS` says so;
   native flags; engine mode; a list name on one side only; repeats or warm-up, which also say
   the medians rest on different sample counts) and labels the timing table "settings differ",
   or `informational` (extension order, DuckDB version, platform, fhir4ds version, bundle
   slot/sha256, patient count). Then equivalence with the harness's `classify` over
   `results.content`: `same` / `order` are equivalent, `content` lists the moved columns and
   cells, `missing` says which side has no result; both exit 1 with no cost table. Before the
   comparator runs, each profile must be a complete, stable, executed capture
   (`compare.not_comparable_reason`, PR124-R03): a capture `error`, an execute stage that is
   not `complete`, a result that changed across the executions, or a `plan-only` / `translate-only`
   profile is "not comparable" - the sentence names the profile, the failed stage or the mode -
   exit 1, no equivalence, no cost table (`Comparison.not_comparable`). Only then the
   costs: stage medians with deltas against `noise_band_ms`, family shares, top operators by
   change, function occurrences, per definition the CTE bytes and cpu share with the status on
   each side, CTEs added or removed.

## Resources

- The QI-Core 2025 fixture database through `BenchmarkDatabase` (CMS50, CMS125 light; CMS0334
  heavy); `tests/fixtures/` holds a recorded CMS50 plan on 1.5.6 and on 2.0.1 and a trivial 2.0.1 plan.

## Invariants and traps

- INV-1 no file under `fhir4ds/cql` changes; INV-2 passive capture; INV-3 every number
  labelled; INV-4 no per-definition wall time; INV-7 pure analysis modules; INV-8 CTE ranges
  reconstruct the text; INV-9 nothing workload-specific, no new dependency.
- On DuckDB 1.5 the plan's `CTE` nodes form a nested chain: a CTE's subtree excludes its child
  `CTE` nodes, and the final projection is counted in the last CTE.
- The plan's "before" translation of CMS0334 (`lastEstimatedGestationalAge` not promoted) is
  not planned in a test: `PREPARE` of its 2 MB statement was still running after 8.5 minutes on
  2026-12-21. `test_bottleneck.py` captures both states translate-only; the CTE sizes that name
  the bottleneck are bytes of the statement text.
- The harness database registers the UDFs itself: the CLI reaches the fallback engine on a
  fixture through `USE_CPP_EXTENSIONS=0`, on a snapshot by leaving the connection unregistered.
- `--snapshot` profiles every patient in the table with the `--population` labels; Measure
  resources as population sources are a `fhir4ds workload` feature, not a profiler input.
