# fhir4ds.piqi — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

PIQI (Patient Information Quality Improvement) is a data-quality framework built
on ViewDefinition + SQLQuery resources (card AMUX-148). At author time,
`fhir4ds/piqi/authoring.py` defines data-class views, SAM (Structural Assessment
Measure) SQL builders and rubric builders, and generates the packaged FHIR
resources committed under `fhir4ds/piqi/resources/`. At runtime,
`fhir4ds/piqi/registry.py` resolves canonical URLs to those packaged resources,
`fhir4ds/piqi/scorecard.py` runs SAMs and rubrics against a DuckDB connection
into a `PIQIScorecard`, `fhir4ds/piqi/taxonomy.py` classifies failures into the
13 HDQT quality dimensions, `fhir4ds/piqi/terminology.py` runs the
terminology-server-dependent Concept_* SAMs in Python, and
`fhir4ds/piqi/reporting.py` renders findings as CSV/HTML reports over a snapshot
warehouse.

## Module map

### `fhir4ds/piqi/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/piqi/__init__.py` | Public API only — imports and re-exports the sibling modules' names; no logic of its own | `build_rubric`, `build_sam_catalog`, `build_view`, `build_parameterized_sam`, `all_views`, `get_rubric`, `get_sam`, `get_view`, `piqi_resolver`, `PIQIIssue`, `PIQIScorecard`, `evaluate_rubric`, `load_piqi_views`, `run_sam`, `run_parameterized_sam`, `run_terminology_sam`, `COULD_NOT_ASSESS`, `PIQIDimension`, `dimension_for_sam`, `resolve_dimension`, `CANONICAL_BASE`, `__version__` |
| `fhir4ds/piqi/authoring.py` | Author-time layer (2200 lines): URL constants, view specs (VIEWS), SAM SQL builders, SAMSpec catalog, SAM Library and rubric Library builders, parameterized SAMs, and the `generate_all`/`write_resources` generators behind `python3 -m fhir4ds.piqi.authoring` | `CANONICAL_BASE`, `VIEWS`, `DATA_CLASS_TO_VIEW`, `build_view`, `build_sam_catalog`, `SAMSpec`, `build_sam_library`, `build_rubric`, `build_parameterized_sam`, `generate_all`, `write_resources`, `assert_sql_identifier`, `view_canonical`, `sam_canonical`, `SAMPLE_RUBRIC_CRITERIA` |
| `fhir4ds/piqi/registry.py` | Runtime loader for the packaged JSON resources; canonical-URL resolver plus typed getters; process-wide `lru_cache` | `piqi_resolver`, `get_view`, `get_sam`, `get_rubric`, `all_views`, `_load_registry` |
| `fhir4ds/piqi/codesystems.py` | PIQI code-system identifier registry on top of `fhir4ds/cql/terminology/system_mappings.py`; alias/mnemonic/OID resolution; produces the packaged `codeSystems` document | `resolve_code_system`, `recognized_system_strings`, `registry_document`, `is_recognized_code_system`, `ENVIRONMENT_ALIASES`, `code_system_registry` |
| `fhir4ds/piqi/taxonomy.py` | The 13 HDQT quality dimensions as canonical `PIQIDimension` objects plus guide-spelling alias table; single source of dimension classification | `PIQIDimension`, `resolve_dimension`, `dimension_for_sam`, `TERMINOLOGY_DEPENDENT_SAMS`, `RESTFUL_SAMS` |
| `fhir4ds/piqi/terminology.py` | Terminology-backed SAMs (`Concept_IsValidMember`, `Concept_IsConsistent`, `Concept_IsActive`) against a local `valueset_codes` cache or a `TerminologyEndpoint`; introduces the third result value | `run_terminology_sam`, `COULD_NOT_ASSESS` |
| `fhir4ds/piqi/scorecard.py` | Evaluation facade: materialize packaged views, run SAMs (packaged or custom), evaluate rubrics into the handbook page-24 scorecard with scoring rules and prerequisite attribution | `PIQIScorecard`, `PIQIIssue`, `load_piqi_views`, `run_sam`, `run_parameterized_sam`, `evaluate_rubric` |
| `fhir4ds/piqi/reporting.py` | Read-only reporting layer: declarative feed `Check`s run as DuckDB SQL, merged with dedup Linkage clusters and optional rubric issues into `Finding`s; writes CSV + HTML; CLI entry | `Check`, `Finding`, `QualityReport`, `SourceContext`, `DEFAULT_CHECKS`, `build_quality_report`, `write_quality_report` |
| `fhir4ds/piqi/reporting_notes.py` | Opt-in "shadow evidence" experiment: mammography DiagnosticReports claiming a completed study whose referenced Observations are missing from the export; emits JSONL candidates | `NoteCandidate`, `mammography_note_candidates`, `write_mammography_shadow` |

How the root modules cooperate: `__init__.py` re-exports the surface built by
authoring (author-time API) and registry/scorecard/terminology/taxonomy
(runtime API). `authoring.py` is the origin of the shared constants
(`CANONICAL_BASE`, `DATA_CLASS_TO_VIEW`) that registry re-exports for
terminology and scorecard. `scorecard.py` consumes registry getters and
taxonomy dimensions; `reporting.py` consumes `evaluate_rubric` from scorecard
and delegates its mammography shadow check to `reporting_notes.py`
(`fhir4ds/piqi/reporting.py:522`).

### `fhir4ds/piqi/resources/` (generated, committed)

| file / directory | responsibility | key contents |
|---|---|---|
| `fhir4ds/piqi/resources/views/` | 14 ViewDefinition JSON files, one per data class, every file `"status": "draft"` | e.g. `fhir4ds/piqi/resources/views/piqi_condition.json`, `fhir4ds/piqi/resources/views/piqi_medication_request.json` |
| `fhir4ds/piqi/resources/sams/` | 174 SAM SQLQuery FHIR Libraries, base64 DuckDB SQL in `content[0].data`, `"status": "active"` | e.g. `fhir4ds/piqi/resources/sams/piqi-sam-condition-condition-hascode.sqlquery.json` |
| `fhir4ds/piqi/resources/rubrics/` | 1 rubric SQLQuery Library with `piqiRubric` scoring metadata, optional `$patient_id` parameter | `fhir4ds/piqi/resources/rubrics/piqi-rubric-sample.sqlquery.json` |
| `fhir4ds/piqi/resources/codesystems.json` | Registry document of 20 code systems; generated by `registry_document`, checked for staleness by tests, read by no runtime code | `{codeSystems: [...]}` |

All of these are emitted by `python3 -m fhir4ds.piqi.authoring` and must stay
byte-identical to `generate_all()` output; edit `authoring.py` and regenerate,
never hand-edit (staleness guard in `fhir4ds/piqi/tests/test_amux152_batch4.py`).

### `fhir4ds/piqi/tests/`

| file | responsibility |
|---|---|
| `fhir4ds/piqi/tests/test_completeness.py` | Completeness checks incl. packaged-resource staleness and `build_parameterized_sam` |
| `fhir4ds/piqi/tests/test_amux152_batch4.py` | AMUX-152 batch 4 work; asserts committed resources match regeneration (test_packaged_resources_match_authoring_amux152) |
| `fhir4ds/piqi/tests/test_amux152_batch5.py`, `fhir4ds/piqi/tests/test_acceptance.py`, `fhir4ds/piqi/tests/test_environment_aliases.py`, `fhir4ds/piqi/tests/test_reporting.py`, `fhir4ds/piqi/tests/fixtures.py` | Remaining suite and fixtures (roles beyond what the notes establish are not detailed here) |

## How it fits together

1. Author time — `fhir4ds/piqi/authoring.py` holds the `VIEWS` view catalog and
   `DATA_CLASS_TO_VIEW` mapping; `build_sam_catalog` instantiates `SAMSpec`
   records with prerequisite edges by instance id, calling the per-SAM SQL
   builders (`sam_attr_is_populated`, `sam_concept_part`, `sam_order_sql`, …)
   that emit DuckDB SQL strings.
2. `build_sam_library` turns each `SAMSpec` into a FHIR Library (sql-query
   type, base64 SQL) declaring depends-on artifacts for the data-class view,
   extra Medication union views, the prerequisite SAM and any `extra_deps`
   views; `build_rubric` validates criteria and emits a UNION-of-SELECTs
   rubric Library plus per-criteria metadata.
3. `generate_all`/`write_resources` (`__main__` entry) serialize everything
   into `fhir4ds/piqi/resources/`; `codesystems.py::registry_document` supplies
   `codesystems.json`.
4. Runtime — `fhir4ds/piqi/registry.py`, whose `_load_registry` (lru_cached) globs the
   packaged files into a canonical→dict registry exposed via `piqi_resolver`,
   `get_view`, `get_sam`, `get_rubric`, `all_views`.
5. `fhir4ds/piqi/scorecard.py`, whose `load_piqi_views` creates `piqi.<name>` views in
   DuckDB; `run_sam` executes a packaged or custom SAM (dependencies
   materialized under the table name `"sam"` by `SQLQueryRunner`);
   `evaluate_rubric` scores a rubric into a `PIQIScorecard`, attributing
   failures to prerequisites and classifying dimensions via `taxonomy.py`.
6. Terminology-dependent SAMs bypass SQL: `fhir4ds/piqi/terminology.py`, whose `run_terminology_sam`
   reads the view's `<entity>_codings` column, resolves systems via
   `codesystems.py::resolve_code_system`, and judges membership against the
   local `valueset_codes` cache first, else a `TerminologyEndpoint`.
7. Reporting — `fhir4ds/piqi/reporting.py`, whose `build_quality_report` runs
   declarative `Check`s as parameterized DuckDB SQL, folds in dedup Linkage
   clusters and PIQI rubric issues (`evaluate_rubric`), and
   `write_quality_report` emits `findings.csv`, `findings.json` + `index.html`
   (`findings.json` opens with `input`: the feed, export id and
   the one snapshot the workload assessments name, so a consumer can refuse
   findings of another input; PR119-CR-005);
   the CLI can also invoke `reporting_notes.py::write_mammography_shadow` for
   JSONL shadow evidence. With one or more `workload_assessments` (the files
   `fhir4ds workload assess` writes; see
   [fhir4ds.workload](fhir4ds__workload.md)) every finding also gains a
   `workloads` projection — per requirement whether it may matter to that
   workload (`relevance`: `potential` / `no_matching_record` / `unscoped` / `unavailable`) and,
   when the assessment carries a baseline run, whether the patient is in each
   population (`membership`: `in_population` / `not_in_population`) — and the
   report gains `workload_coverage.csv` / `.json` and a "Workload coverage"
   HTML section. `measure_impacts` (from `fhir4ds workload replay`) fills each
   finding's `measure_impact` column; `read_measure_impacts` reads the replay's
   `IMPACTS.json` schema 2 or the unversioned per-finding mapping and gives the
   column the four legacy keys either way. With `candidates_document` (the
   `CANDIDATES.json` of `fhir4ds workload candidates`; ADR 0017) the report
   keeps three categories apart: OBSERVED (a field a requirement names is
   absent on a record), CANDIDATE (a value derived only from the requirement's
   expected value, labelled proposed) and CONFIRMED (a replay that moved
   population flags, only as a candidate predicted). A finding then gains the
   last column `workload_candidates` (the column exists only with a candidates
   file), `findings.json` gains `evidence` (`observed`, `candidates`,
   `confirmed`, `not_confirmed`, and `counts` = `observed`, `candidate`,
   `replay_outcomes`, never summed across categories; a stored candidate holds
   only what was proposed plus `replay_id`, a reference), and the HTML page
   gains Observed / Proposed / Confirmed sections. An added value is always
   called a witness; an observed or proposed sentence never says found /
   recovered / corrected / should be / caused outside the bound stem
   `Proposed — not found in the data: `. Without a candidates file every output
   is byte-identical.

## Dependencies

Into the package:

- `fhir4ds/cql/terminology/system_mappings.py` (`SOURCE_MNEMONIC_TO_URL`,
  `STANDARD_CODE_SYSTEM_URLS`) — basis of the code-system registry
  (`fhir4ds/piqi/codesystems.py`).
- `fhir4ds/cql/terminology/system_resolver.py` (SystemResolver, via the `fhir4ds/cql/duckdb/udf/system_resolver.py` name; lazy, optional)
  and `fhir4ds/cql/terminology/factory.py` (env endpoint factory, opt-in).
- `fhir4ds/viewdef/` — `generator.py::SQLGenerator`, `parser.py::parse_view_definition`,
  `utils.py::quote_identifier` / `quote_sql_identifier`.
- `fhir4ds/sources/base.py`, whose `quote_sql_literal`.
- `fhir4ds/sqlquery/` (`SQLQueryRunner`) and `fhir4ds/sqlquery/types.py`
  (`SQLQUERY_PROFILE_CANONICAL`) — scorecard runtime.
- `fhir4ds/cql/loader/autocoding_extension.py` and
  `fhir4ds/cql/loader/notes_text_extractor.py` — reporting and notes.
- Consumers inside the repo: `fhir4ds/realism/piqi_autocoding.py` (inspects
  `VIEWS` coverage; calls `build_rubric`, `evaluate_rubric`, `PIQIScorecard`)
  and `fhir4ds/realism/benchmark.py` (`load_piqi_views`, `evaluate_rubric`,
  `PIQIScorecard.to_dict`). Grep found no non-test callers of most
  `__init__` re-exports beyond these and docstring references.
- External: `duckdb` (lazy in scorecard/reporting), otherwise stdlib only.

Out of the package: the public surface is `fhir4ds/piqi/__init__.py`'s
re-exports (authoring: `build_view`, `build_rubric`, `build_sam_catalog`,
`build_parameterized_sam`; runtime: `piqi_resolver`, getters, `load_piqi_views`,
`run_sam`, `run_parameterized_sam`, `evaluate_rubric`, `run_terminology_sam`,
`PIQIScorecard`, `PIQIIssue`, `PIQIDimension`, dimension helpers,
`COULD_NOT_ASSESS`, `CANONICAL_BASE`, `__version__`).

## Resources

- `fhir4ds/piqi/resources/` — see module map; generated by
  `python3 -m fhir4ds.piqi.authoring`, committed, load-only at runtime
  (`fhir4ds/piqi/registry.py` never writes).
- `fhir4ds/piqi/reporting.py` reads the snapshot table named by
  `SourceContext.source_table` and writes `findings.csv`, `findings.json`,
  `index.html` (and, with a workload, `workload_coverage.csv` / `.json`) to a
  CLI-provided directory; with `--rubric` it ATTACHes the snapshot database
  read-only as `report_snapshot` on a `:memory:` connection
  (`fhir4ds/piqi/reporting.py:489-498`).
- `fhir4ds/piqi/reporting_notes.py` reads `id`/`resource` columns and writes a
  JSONL shadow file (truncating mode).
- `fhir4ds/piqi/terminology.py` expects a `valueset_codes` cache table on the
  caller's connection (column `valueset_url`) and optionally a `resources`
  table; reads/writes no files.
- No other file I/O in the package beyond the generators above.

## Invariants and traps

- Generated resources are never hand-edited; a committed file differing from
  `generate_all()` output fails the staleness test —
  `fhir4ds/piqi/tests/test_amux152_batch4.py:303`.
- Registry is cached process-wide (`lru_cache(maxsize=1)`); files added after
  first load are invisible — `fhir4ds/piqi/registry.py:25`. Views are keyed by
  the FILENAME stem while SAMs/rubrics are keyed by their `url` field, so a
  mismatched filename and url silently disagree — `fhir4ds/piqi/registry.py:29-35`.
- `all_views()` reports the authored `DATA_CLASS_TO_VIEW` mapping, not the
  packaged files — `fhir4ds/piqi/registry.py:113-114`.
- f-string SQL builders interpolate ONLY author-time catalog constants; runtime
  values must never reach them, and `build_rubric` is the sole public entry
  accepting caller fields (validated first) — `fhir4ds/piqi/authoring.py:524-533`.
- Medication is special-cased: FROM helpers branch on the literal string
  "Medication" and union columns are selected BY NAME; adding a column requires
  updating `_MEDICATION_UNION_COLUMNS` AND all four source views identically —
  `fhir4ds/piqi/authoring.py:583-616`, `586-587`. Adding a new unioned data
  class means touching all four FROM helpers (`_union_bare` raises ValueError
  otherwise).
- Validation uses typed `ValueError`, never `assert` (asserts vanish under
  `python -O`); sequence/weight are int()-coerced because they interpolate into
  SQL text — `fhir4ds/piqi/authoring.py:1807-1813`, `1686-1688`.
- Rubric SQL LEFT JOINs start at the ROOT prerequisite view so root failures
  stay in the denominator — `fhir4ds/piqi/authoring.py:1907`, `1923-1935`.
- Parameterized SAMs bind parameters only in the MAIN SQLQuery body and are
  deliberately NOT packaged under fhir4ds/piqi/resources/sams/ —
  `fhir4ds/piqi/authoring.py:2036-2042`.
- The recognized-system list is embedded at AUTHOR time into generated SQL;
  registry changes require regeneration — `fhir4ds/piqi/authoring.py:910-914`.
- Code-system registry entries must derive from `STANDARD_CODE_SYSTEM_URLS`;
  hardcoding entries violates the package rule — `fhir4ds/piqi/codesystems.py:179`.
  Resolution order (exact → upper-case → OID → environment aliases LAST) is
  contractual — `fhir4ds/piqi/codesystems.py:245-247`, `266`. Mutating a
  returned lru_cached entry poisons the cache — `fhir4ds/piqi/codesystems.py:169`, `197`.
- `PIQIDimension` is deliberately not an Enum; every guide spelling goes into
  `_ALIASES` (they classify failures, not positive states) —
  `fhir4ds/piqi/taxonomy.py:15-20`, `85-87`.
- `Concept_IsActive` is ALWAYS `COULD_NOT_ASSESS` (protocol lacks a code-status
  lookup) — `fhir4ds/piqi/terminology.py:190-195`. Cache-first precedence:
  local `valueset_codes` wins over the endpoint; endpoint failures degrade to
  could-not-assess rows, never raise — `fhir4ds/piqi/terminology.py:201-218`.
- Custom SAM dicts must not reuse a packaged canonical url; the packaged
  registry always wins in the fallback resolver — `fhir4ds/piqi/scorecard.py:189`, `193`.
- The SAM wrapper reads dependencies from a table literally named `"sam"` —
  `fhir4ds/piqi/scorecard.py:168`. Result rows are zipped positionally, not by
  name — `fhir4ds/piqi/scorecard.py:204`.
- PIQI Index is 0.0 (not 100) when the scoring denominator is 0 —
  `fhir4ds/piqi/scorecard.py:340`; issues are populated only with
  `verbose=True` — `fhir4ds/piqi/scorecard.py:378`.
- Reporting interpolates only the quoted table identifier; every runtime value
  is a `$param`, and bound-param names are auto-discovered from the SQL text by
  regex `\$([a-z_]+)` (lowercase snake_case only, else silently dropped) —
  `fhir4ds/piqi/reporting.py:117-118`, `223`.
- Reporting CSV writer prefixes cells starting with `=`, `+`, `-`, `@` with an
  apostrophe (formula-injection guard) — `fhir4ds/piqi/reporting.py:429-437`.
- The workload projection is read-only on findings (INV-7 of the workload plan):
  `reporting.py` never imports `fhir4ds.workload`, it reads the assessment
  mappings duck-typed and raises a typed `ValueError` for a malformed one.
  Without workloads nothing changes: every `finding_id` and every pre-existing
  `findings.csv` column is identical (INV-4); `Finding.workloads` is the last
  column and empty then.
- `relevance == potential` means "same patient, resource type, on or under the
  requirement's element, and the patient has a record satisfying that ONE
  requirement"; it is not population membership. Membership is a separate
  field that exists only with a baseline run and is `None` for a patient the
  baseline has no row for.
- Dedup (`duplicate-event`) findings are never matched; resource, profile and
  context requirements name no element and match nothing.
- `reporting_notes.py` span offsets are relative to the extracted plain text,
  not the raw FHIR `conclusion` — `fhir4ds/piqi/reporting_notes.py:40`.
- birthDate/deathDate are deliberately `string` columns (toString preserves
  invalid lexical dates a `date` type would NULL out) —
  `fhir4ds/piqi/authoring.py:132-134`. `performedDatetime` (HealthAssessment)
  is lowercase-t on purpose; LabResult/VitalSign use `performedDateTime` —
  `fhir4ds/piqi/authoring.py:233-240`.
- Prerequisite joins are INNER JOINs on `result = 'pass'`: prerequisite failure
  removes the row (SKIPPED semantics) — `fhir4ds/piqi/authoring.py:666-670`, `18-21`.
- Class_HasDuplicates is inverted vs other SAMs: pass means duplicates WERE
  found — `fhir4ds/piqi/authoring.py:1133-1135`.

## Open questions

- Whether `_from_sql` and `_from_bare_sql` (byte-identical bodies) are both
  needed, or one is dead — raised by the `authoring.py` lines 501-1000 notes.
- Whether `SAMSpec` is (or should be) re-exported from the package `__init__` —
  `authoring.py` lines 1001-1500 notes.
- Whether any tooling outside the package invokes
  `python3 -m fhir4ds.piqi.authoring` (CI/scripts) — `authoring.py`
  lines 2001-2200 notes.
- Whether any code clears the registry.py (_load_registry) cache at runtime —
  `registry.py` notes.
- Which callers, if any, use `ENVIRONMENT_ALIASES` / `is_recognized_code_system`
  outside tests — `codesystems.py` notes.
- Whether production code wires `run_terminology_sam` into the scorecard facade
  (no non-test caller found) and the undecided `Concept_IsActive` protocol
  extension ("a Joel decision") — `terminology.py` notes.
- `RESULT_COLUMNS` in `scorecard.py` duplicates `_RESULT_COLUMNS` in
  `terminology.py`; sync is not enforced — `scorecard.py` notes. How
  `SQLQueryRunner` materializes the `"sam"` dependency view was not established
  from the notes.
- Whether `RESTFUL_SAMS` has any non-test consumer — `taxonomy.py` notes.
- No non-test production caller of `build_quality_report`/`write_quality_report`
  was found in this repo copy; the CLI may be the only entry point —
  `reporting.py` notes.
- Who consumes the JSONL shadow file downstream, and whether
  `NoteCandidate`/`mammography_note_candidates` are meant for export —
  `reporting_notes.py` notes.
- Why the sole rubric is named "sample" and whether more rubrics are planned —
  `resources.md` notes. Also whether any external consumer reads
  `fhir4ds/piqi/resources/codesystems.json` directly (runtime code does not).
- `fhir4ds/piqi/reporting.py` lines 501-530 (rest of `main`, including
  `--mammography-shadow` and `--checks` JSON parsing) had no dedicated notes
  file in this documentation run and were not documented; the `L1-500` notes
  flag them as outside its scope.

