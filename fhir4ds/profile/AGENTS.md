# fhir4ds.profile — working notes

Rules for editing `fhir4ds/profile` (the workload profiler, AMUX-312).
Module map: [docs/architecture/fhir4ds__profile.md](../../docs/architecture/fhir4ds__profile.md).
Decision: [ADR 0014](../../docs/adr/0014-a-profile-is-passive-the-profiler-never-changes-the-statement.md).

## Rules to keep

- Only `capture.py` and `bindings.py` import DuckDB and the translator; `schema`,
  `operators`, `ctemap`, `backends`, `report`, `compare` import neither (INV-7;
  `tests/test_imports.py` loads them under a stub package). `ctemap` receives
  `DefinitionMeta` fields as plain values from `capture.definition_infos`; never
  hand it the translator.
- `compare` needs the harness's `classify` and `WorkloadIdentity.verify_identity`.
  Both files are stdlib-only but sit under packages whose `__init__` imports
  DuckDB (`fhir4ds.dqm`, `fhir4ds.workload`), so `compare_profiles` takes them as
  ARGUMENTS (`classify=`, `verify_field=`) and `bindings.py` supplies the real
  ones. Never import them into `compare.py` and never copy their logic.
- `fhir4ds/cql`, `fhir4ds/operations`, `fhir4ds/dqm`, `benchmarks/` are read-only
  (INV-1). The capture reads `context.definition_meta` and nothing else.
- Passive capture (INV-2): the statement is executed as the translator wrote it;
  only `PREPARE <name> AS ` and `EXPLAIN ANALYZE ` go in front of it (and, PR124-R08,
  `EXECUTE`/`DEALLOCATE` of the capture's own statement name, which carry no SQL) (PR124-R05: the name is
  allocated by a check-then-PREPARE with NO lock - captures on one connection are serialised by
  the CALLER (a stated limitation); a connection per thread is DuckDB's recommendation; the name
  is `_fhir4ds_profile` when free, else `_fhir4ds_profile_<n>`, allocated from
  `duckdb_prepared_statements()` right before PREPARE and quoted with `quote_identifier`;
  "free" compares FOLDED case - DuckDB resolves prepared names case-insensitively while
  the catalog reports them as written (PR124-R2-002); a name the caller holds is never
  replaced, DEALLOCATE removes only the capture's own statement, it runs in the `finally` of
  the block that starts at PREPARE (an exception after PREPARE deallocates too, PR124-R2-009)
  and a failed cleanup is TEXT in `run.prepared_statement_cleanup`, never raised;
  tests read the prefix from `run.execution_prefixes["plan"]`, not `PLAN_PREFIX`),
  and only `enable_profiling` and (for an in-memory database) `temp_directory`
  are set, each restored in `finally` TO ITS PRIOR VALUE (an empty prior goes
  back with `SET x = ''`, never `RESET`, which gives the default) and recorded
  with prior, set and restored value in
  `identity.settings.settings_changed_by_capture`. `temp_directory` is set only
  when its prior value is empty (a fresh connection holds `.tmp`, so usually it
  is not set); a failing `SET` removes the directory it made.
- Every number is a `Metric` with `status` and `source`; a missing measurement
  is `unavailable` with a reason and value `None`, never 0 (INV-3).
  `tests/test_schema.py::assert_every_number_is_labelled` fails on a bare
  number anywhere in the document — a count that is a measurement is a `Metric`
  too; only `repeats`, `warmup`, `depth`, `start`, `end` are structural.
- No per-definition wall time (INV-4): definition and CTE figures are a plan
  subtree's thread-summed `cpu_time` and its share. Wall time exists in
  `stages` only; the report test pins that.
- Names into SQL only through `quote_identifier`, text through
  `quote_sql_literal`, values bound as parameters. In HTML every text goes
  through `html.escape`; the report has no script and no stylesheet.
- `repeats=0` is a documented mode (plan, stop, no execution): execution
  stages and the operator section are `unavailable`, with that reason.
  `plan=False` (with `repeats=0`; CLI `--translate-only`) stops after translation:
  `PREPARE` of the PERF-01 "before" CMS0334 statement did not finish in 8.5 min.
- A CTE's `rows` is the cardinality of the `CTE_SCAN` nodes reading it. The `CTE`
  node's own `operator_cardinality` is 0 on 1.5.6 AND 2.0.1 whatever the CTE holds,
  and a body root that is a delim join reports 0 too: never read rows off those.
  No scan, or scans that disagree, is `unavailable` with the counts in the reason.
- `function_backends.backend` keeps the plan's class by presence in a bundles-only connection
  (never relabel the artifact: on a FALLBACK engine `fhirpath_text` still reads
  `native_or_builtin`). PR124-R06 supersedes the PR's decisions 2 and 3 (backend classes):
  what RUNS is each row's `execution`, a `Metric` decided from THREE catalogs compared by
  NAME (`capture._function_backends`, pure logic in `backends.classify`): the bare DuckDB
  catalog (one fresh in-memory `duckdb.connect()` per capture, read once and closed, about
  20 ms on 1.5.6, cost in `catalogs.bare_read_ms`), the bundles-only catalog PER BUNDLE
  (`capture._native_catalogs`, cached per process) and the profiled connection's
  `duckdb_functions()` with `function_type`. `provided_by` lists the providers:
  `duckdb_builtin` (in the bare catalog), `native_extension` (in a bundle, not bare),
  `registered_macro` (`macro` on the profiled connection where the bare catalog has no
  `macro` for the name: DuckDB's own `ifnull` macro is not "registered"; fhir4ds's `lower`,
  `concat` macros are), `python_udf` (profiled, absent from the other two, not a macro; or
  named in `_PYTHON_PREFERRED_CPP_CONFLICTS`, whose shadow list is that evidence).
  `execution`: only built-in -> "DuckDB built-in" (both engines); only macro -> the macro
  sentence; only Python UDF -> "Python UDF registered by fhir4ds"; only extension -> C++ when
  both flags are true, the Python fallback when both are false, per the PROVIDING bundle when
  mixed, else "cannot be established"; several providers -> "cannot be established by name", except a DuckDB built-in
  + a registered macro -> "SQL macro defined at registration (shadows the DuckDB built-in of
  the same name)" (PR124-R2-010: verified on 1.5.6 and 2.0.1 that the macro wins name
  resolution - `concat(1, 2)` gives `'12'` bare and the CQL macro's error registered),
  except a shadow-list name, whose desktop rule is stated. An unreadable catalog is
  `unavailable` with the reason. Measured on 1.5.6: `coalesce` is grammar (absent from the
  bare catalog), so fhir4ds's `coalesce` is a `python_udf`; `lower`/`concat` are built-in AND
  registered macro; `from_json` is a shadow-list name. The report's "what runs" prints
  `figure(execution)`; `FALLBACK_NOTE` is true (built-ins stay DuckDB); the occurrences column
  is "textual occurrences in the statement (an estimate, not a call count)". HTML escapes
  quotes: tests compare a sentence in HTML through `html.escape`. Limit: a comparison by
  name cannot see a Python UDF under a built-in's name AND type (said in `LIMITATIONS`).
- No `# type: ignore` and no `Any` in any signature of `capture.py`,
  `compare.py` or `cli/profile.py` (`tests/test_typing_escapes.py`): a
  Protocol (`TranslatorView`, `DefinitionMetaView`), a plain-data type
  (`FamilyRow`, `Metric`), `object` with an isinstance narrowing, or
  `Mapping[str, object]` for a parameters/JSON document.
- A statement that fails is recorded (`Profile.error`), not raised; bad
  arguments raise `CaptureInputError` before anything runs.
- PR124-R02: `capture_profile` checks the identity's `populations` and `parameters`
  against its own arguments before the engine registers (`capture.verify_identity_arguments`:
  one definition per label, the one evaluated; equal parameter sets; empty = None).
  `snapshot`, `terminology` and `contract_hash` stay caller-attested
  (`run.identity_verification` says so). `Profile` refuses an artifact whose
  `identity.workload` contradicts its `identity.run` (`schema.identity_contradiction`),
  and `compare` refuses it by field `identity`; the schema major is 2 (no schema-1
  artifact was released).
- PR124-R03: a failure after the first timed sample keeps the samples and the first
  result, labelled: `stages.execute_ms.completion` is `incomplete` with
  `samples_requested` / `samples_completed`, and median/min/max (still `measured`) carry
  `incomplete: N of M samples` in `reason` (`figure` prints a measured figure's reason).
  `run.mode` is `execute`, `plan-only` or `translate-only`; `results.stable_across_samples`
  digests every execution that returned rows (warm-up and timed samples; 8 to 35 ms per
  execution on CMS125/CMS0334 fixture rows, about 0.7 of its fetchall) while rows are stored
  once. `compare.not_comparable_reason` makes a capture `error`, a non-`complete` execute
  stage, an unstable result or a non-`execute` mode exit 1 with no equivalence and no cost
  table (`Comparison.not_comparable`), before `classify` runs; the report keeps the
  structural sections of a translate-only profile. PR124-R2-003/R2-004: the same gate covers
  an `execute_prepared_ms` stage that is not `complete` (the reason names the stage: the
  non-overlapping `plan_ms + execute_prepared_ms` split is not a measurement then), and the
  label is RECOMPUTED on load (`schema.completion_contradiction`, also in
  `Profile.__post_init__`): `complete` needs `samples_completed == samples_requested`, as many
  `samples` as completed executions, both counts `measured`, and no capture `error` outside
  the `profile` stage (`EXPLAIN ANALYZE` runs after both stages; such a capture is still
  refused as failed). A contradictory artifact is refused by name
  (`execute_ms.completion`, `execute_prepared_ms.completion`); a label claiming LESS is not
  second-guessed.
- PR124-R01: `identity.input_identity` (block version `INPUT_IDENTITY_VERSION`; block version 2 since
  PR124-R2-001; schema major 2 since R02/R03) records what ACTUALLY ran - `source_relation` (row count +
  `RELATION_FINGERPRINT_EXPRESSION` of the relation the CLI named: `sum(hash(row)::HUGEINT)`
  keeps multiplicity - `bit_xor` alone cancelled duplicated rows and gave two tables of one row
  count one digest - plus `bit_xor` and `count(DISTINCT)`; `hash(COLUMNS(*))` gives one hash PER
  COLUMN, never use it), `terminology` (per-URL member digest of the `valueset_codes` table
  the loader filled, loaded-empty URLs included on the `--snapshot` path; on the `--suite` path only URLs that have rows can be read, a limitation stated in `LIMITATIONS`), `patient_scope`, `libraries`, `fixture` -
  taken once, after `register` and before the parse stage, from `capture_profile(
  input_sources=InputSources(...))`: what only the CLI knows is PASSED in, never re-derived in
  `capture.py`. Every value is a `Metric`; what cannot be taken is `unavailable` with the
  reason, never raised. Overhead (PR124-R2-007, measured 2026-12-23, DuckDB 1.5.6, one worker
  box): 200k rows of about 900 bytes -> 39 ms median for the relation, 200k terminology rows ->
  17 ms; one scan each, taken once per capture, inside `capture_duration_ms` (not isolated). An artifact without the block loads as `absent_input_identity()`
  (unverified). `compare` binds to it (PART 2): a DIFFERENCE in any field refuses (exit 2, nothing written,
  one line per field naming both sides; `Comparison.input_refusals`) BEFORE the not-comparable
  and equivalence steps - independent of whether the results match. What is compared is the
  CONTENT (`content_sha256`, the patient-scope and fixture digests, each library text by alias):
  the relation's name (table or view) is shown but not compared, and rows and ValueSets may come
  in any order. A field `unavailable` on either side, or an absent block, is an
  `input_warnings` entry (NOT in `warnings`) and `inputs_unverified` - except two
  `unavailable` for a reason in `INPUT_IDENTITY_NOT_APPLICABLE` (a snapshot has no suite
  fixture): that input does not exist, so it is not unverified.

- PR124-R08: the stage figures OVERLAP. `plan_ms` is a separate `PREPARE` probe; `execute_ms`
  is the statement text submitted as is, end to end (binding, planning, execution, fetch): never
  add them. `Stages.overlap_note` (`schema.STAGE_OVERLAP_NOTE`, beside `TIMING_NOTE`) says so and
  is printed by the report's stage section and by compare; wall time stays in that section only.
  `execute_prepared_ms` (an `ExecuteStage`, same samples/median structure) times
  `EXECUTE <the capture's own prepared statement>` - warm-up, then `repeats` samples - between
  the raw samples and the `DEALLOCATE`, which moved after it (still text in
  `prepared_statement_cleanup`). Passive: the statement is unchanged; the prefixes sent are in
  `run.execution_prefixes` (`plan`, `execute_prepared`, `profile`, `deallocate`). A failing
  EXECUTE is the stage's reason (incomplete / unavailable), the raw execution stays the answer.
  Where it is complete, `plan_ms + execute_prepared_ms` is the non-overlapping split. Verified
  on DuckDB 1.5.6 and 2.0.1 (same rows as the raw statement). Compare lists its median too.
- PR124-R07: `compare` warns on EVERY recorded difference. `Difference.kind`:
  `cost_comparability` (settings `threads`, `memory_limit`, `temp_directory`,
  `scalar_subquery_error_on_multiple_rows`, `TimeZone` - it renders `CURRENT_TIMESTAMP`, PR124-R2-008; `native.*` flags; `mode`; a name in
  `extensions_loaded` or `python_preferred_functions` present on one side only; `run.repeats`,
  `run.warmup` - they also say the medians rest on different sample counts) labels the timing
  table "settings differ" (`Comparison.settings_differ`); `informational` (another order of the
  extension list, `duckdb_version`, `platform`, `fhir4ds_version`, bundle slot/sha256,
  `run.patient_count`) does not; workload and input-identity warnings have no kind. The two lists
  are compared as SETS. The settings compared are the `Metric` fields of `Settings`; a test pins
  that they are `capture.RECORDED_SETTINGS` (compare imports no capture module).

## Traps

- DuckDB 1.5 nests the plan's `CTE` nodes in a chain: a CTE node's children are
  its body AND the next CTE node, and the final projection sits under the last
  one. A CTE's subtree must skip its child `CTE` nodes (`operators._body_children`),
  or every CTE "contains" every later one and shares exceed 100 %. The node's
  own `cpu_time` is chain-inclusive on 1.5 and is not used.
- The 2.0 JSON is a different shape (`operator` list, `name`/`type`/`timing`);
  `operators.detect_shape` refuses anything else by name. Its delim CTEs
  (`__duckdb_delim_N`) are plan-only and simply match no SQL CTE.
- A `LOAD` ed extension is permanent: `engine="fallback"` only takes effect on
  a connection that has not registered. On the fixture database (`BenchmarkDatabase`)
  the CLI goes through the harness's own `USE_CPP_EXTENSIONS=0`; on `--snapshot`
  the connection is left unregistered for the capture. The artifact reports what
  `register` returned, never what was asked for.
- `python_only` + `function_type` `macro` is a macro registered from Python and
  expanded by the engine: label it a macro (`report.backend_label`), never
  "Python execution".
- A shared CTE (two consumers, or two definitions listing it as a source) is
  never counted as attributed to one definition and never enters the
  "measured" set the unattributed share is the complement of.
- A consumer is a CTE whose text references the name as an identifier; a name
  inside a string literal is not a read (`cte_entries`, `consumers_of`).
  `consumers_of` finds each token's owner with ONE walk over the tokens and a
  moving CTE index; never scan every token against every CTE range (quadratic
  in the CTEs: 15 s for 650 CTEs on a 2 MB statement, 1 s linear).
- The profile suite loads the fixture database once per module; run it capped
  (`scripts/capped.sh 10`) and keep `TZ=UTC`.
- Analysis cost on a large statement: every `tokenize` / `mask_literals` of the
  2 MB CMS0334 "before" SQL costs 0.2 to 0.7 s, and the capture tokenizes it
  several times (`base_tables`, `cte_names`, `split_ctes`, `consumers_of`,
  backends). Never scan it once PER function or per CTE: `backends.classify`
  did (9.3 s for 25 names) and now counts every name in one pass.
- A capture's wall time is more than its stages: `fhir4ds.register` (about 3 s
  on the harness connection, 231 `duckdb_functions()` lookups) is not a stage.


## v0.0.31 rules

- One capture at a time per process: `_NATIVE_NAMES_CACHE` and the `duckdb.__version__`
  spoof in `_Capture._register` are process-global and unsynchronised (FHIR4-184, S120).
- `_Capture._inputs` matches input tables by their three-part name over every catalog
  (`duckdb_columns()` without a `current_database()` filter): a bare name resolves in
  the current schema only, a table in an attached catalog is found by its own name, and
  a name no catalog holds is reported as such.
