# fhir4ds/piqi — working notes

## Where things live

- Author-time layer: `fhir4ds/piqi/authoring.py` — view catalog (`VIEWS`,
  `DATA_CLASS_TO_VIEW`), SAM SQL builders, `SAMSpec` catalog
  (`build_sam_catalog`), Library/rubric builders (`build_sam_library`,
  `build_rubric`), parameterized SAMs (`build_parameterized_sam`), and the
  generators (`generate_all`, `write_resources`) behind
  `python3 -m fhir4ds.piqi.authoring`.
- Runtime layer: `fhir4ds/piqi/registry.py` (packaged-resource loader +
  `piqi_resolver`/getters), `fhir4ds/piqi/scorecard.py` (evaluation facade:
  `load_piqi_views`, `run_sam`, `run_parameterized_sam`, `evaluate_rubric`),
  `fhir4ds/piqi/taxonomy.py` (13 HDQT dimensions), `fhir4ds/piqi/terminology.py`
  (Concept_* SAMs, `COULD_NOT_ASSESS`).
- Code systems: `fhir4ds/piqi/codesystems.py` — derives everything from
  `fhir4ds/cql/terminology/system_mappings.py`.
- Reporting: `fhir4ds/piqi/reporting.py` (feed checks → CSV/HTML/JSON) and
  `fhir4ds/piqi/reporting_notes.py` (mammography shadow JSONL).
  `fhir4ds/piqi/view_metadata.py` maps a rubric data class / entity to its
  resource type and element path from the packaged SAMs and views.
- Public API: `fhir4ds/piqi/__init__.py` re-exports only — put nothing there.
- Generated data: `fhir4ds/piqi/resources/` (`fhir4ds/piqi/resources/views/`, `fhir4ds/piqi/resources/sams/`, `fhir4ds/piqi/resources/rubrics/`,
  `codesystems.json`) — committed, regenerated in place by the authoring
  `__main__` block.

## Rules to keep

- Generated resources are never hand-edited. Change `authoring.py`, then run
  `python3 -m fhir4ds.piqi.authoring`; the staleness test
  (`fhir4ds/piqi/tests/test_amux152_batch4.py:303`) fails otherwise. The
  `__main__` run rewrites all of `fhir4ds/piqi/resources/`.
- SQL builders interpolate ONLY author-time catalog constants; runtime values
  never reach them (`fhir4ds/piqi/authoring.py:524-533`). Validate public
  inputs with typed `ValueError`, never `assert` (asserts vanish under
  `python -O`), and int()-coerce anything that lands in SQL text —
  `fhir4ds/piqi/authoring.py:1807-1813`, `1686-1688`.
- New guide dimension spellings go into `taxonomy.py::_ALIASES` — never as new
  dimensions; the aliases classify failures, so do not "fix" them to positive
  dimensions (`fhir4ds/piqi/taxonomy.py:85-87`).
- Code-system registry entries must derive from `STANDARD_CODE_SYSTEM_URLS`,
  never hardcode (`fhir4ds/piqi/codesystems.py:179`); keep the resolution
  order exact → upper-case → OID → environment aliases LAST.
- Never mutate values returned by the lru_cached registries
  (`registry.py::_load_registry`, `codesystems.py::code_system_registry`) —
  mutation poisons the process-wide cache.
- Custom SAM dicts must not reuse a packaged canonical url; the packaged
  registry always wins in the fallback resolver (`fhir4ds/piqi/scorecard.py:189`, `193`).
- Hand-written PIQI SQL (``authoring.py``, ``reporting.py``) uses the ``lambda x:`` form only, never the ``->`` arrow: it runs on caller-owned connections that never pass through ``fhir4ds.register`` (no 2.x session tuning), and DuckDB 2.0 rejects the arrow. Packaged Library SQL is base64 in ``resources/sams/*.json``; after editing a SAM template run ``python3 -m fhir4ds.piqi.authoring`` (``test_completeness.py`` pins the regeneration). Guard: ``test_acceptance.py::test_d24b_packaged_sql_uses_portable_lambda_syntax``.
## Traps

- Medication is special-cased everywhere: FROM helpers branch on the literal
  string "Medication" and union columns are selected BY NAME. Adding a column
  means updating `_MEDICATION_UNION_COLUMNS` AND all four source views
  identically (`fhir4ds/piqi/authoring.py:583-616`); adding a new unioned data
  class means touching all four FROM helpers.
- View files are keyed by FILENAME stem; SAMs/rubrics by their `url` field
  (`fhir4ds/piqi/registry.py:29-35`). Renaming a view file changes its
  canonical; renaming a SAM file does not.
- The registry is lru_cached: new files are invisible until the cache clears
  (`fhir4ds/piqi/registry.py:25`); `all_views()` reflects the authored mapping,
  not the packaged files (`registry.py:113-114`).
- Rubric SQL LEFT JOINs from the ROOT prerequisite view so root failures stay
  in the denominator (`fhir4ds/piqi/authoring.py:1907`); prerequisite joins are
  INNER JOINs on `result = 'pass'` — prerequisite failure SKIPS rows.
- Parameterized SAMs bind parameters only in the MAIN query body and are
  deliberately NOT packaged (`fhir4ds/piqi/authoring.py:2036-2042`).
- `Concept_IsActive` is always `COULD_NOT_ASSESS`; the local `valueset_codes`
  cache wins over any endpoint, and its column is `valueset_url`, not `url`
  (`fhir4ds/piqi/terminology.py:201-218`, `104-122`).
- The scorecard SAM wrapper reads dependencies from a table literally named
  `"sam"` (`fhir4ds/piqi/scorecard.py:168`); result rows zip positionally.
  PIQI Index is 0.0 when the denominator is 0; issues need `verbose=True`.
- Deliberate oddities — do not "fix": birthDate/deathDate are `string` columns
  (`authoring.py:132-134`); `performedDatetime` is lowercase-t on
  HealthAssessment (`authoring.py:233-240`); Class_HasDuplicates passes when
  duplicates WERE found (`authoring.py:1133-1135`); the sample rubric uses
  entity `genderIdentity`, not `gender` (`authoring.py:2142-2144`).
- Reporting binds every runtime value as a `$param` (only the quoted table
  identifier is interpolated); param names must be lowercase snake_case or the
  auto-discovery regex drops them (`fhir4ds/piqi/reporting.py:223`). CSV cells
  starting `=`/`+`/`-`/`@` get an apostrophe prefix.
- `reporting_notes.py` span offsets point into extracted plain text, not the
  raw FHIR `conclusion`.
- `reporting.py` never imports `fhir4ds.workload`: workload assessments cross
  as duck-typed mappings (`workload_assessments=`), validated to a typed
  `ValueError`; a malformed one is never skipped.
- INV-4 identity: without workloads `findings.csv` and every `finding_id` equal
  `tests/fixtures/findings_baseline.csv` (written by the pre-workload code;
  regenerate it only with a deliberate format change). `Finding.workloads` is
  the last column and empty without a workload. A finding keeps one entry per
  workload in the order the assessments were given (`items_of`, never an
  overwrite per workload loop); the coverage count reads those same items; the
  same workload id AND version twice is a `ValueError`.
- `population_flags` on an assessment (a baseline run, `PopulationRun.to_dict()`)
  adds `membership` = `{population: in_population|not_in_population}` to every
  matched `workloads` item; without a baseline run, or for a patient with no
  baseline row, it is `None`. It is a separate field: `relevance` never changes.
- With `--candidates CANDIDATES.json` (ADR 0017) the report keeps OBSERVED,
  CANDIDATE and CONFIRMED apart: `Finding.workload_candidates` is the LAST
  column and exists only when the report has candidates (the CSV header is
  otherwise exactly the 15 columns of the baseline), `findings.json` gains
  `evidence` (`observed`, `candidates`, `confirmed`, `not_confirmed`, `counts`
  = `observed`, `candidate`, `replay_outcomes`, never summed across categories;
  a stored candidate carries only `replay_id`, a reference, never the replay item), the HTML page gains Observed / Proposed /
  Confirmed sections. An added value is always called a witness; an observed or
  proposed sentence never says found / recovered / corrected / should be /
  caused outside the bound stem `Proposed — not found in the data: `.
  `read_measure_impacts` reads `IMPACTS.json` schema 2 or the unversioned v1
  mapping and gives the finding's `measure_impact` column the legacy four keys
  either way.
- Relevance states: `potential`, `no_matching_record`, `unscoped`, `unavailable`.
  `potential` means the patient has a record satisfying the requirement ALONE on
  the same resource type with a related element path; it is not population
  membership. `unavailable` is for a requirement whose assessment status is not
  `assessed`: never report "not measured" as "no match" (INV-8).
  Dedup (`duplicate-event`) findings are never matched; resource/profile/context
  requirements name no element and match nothing.
- Finding scope: `Check` findings take the check's resource type and the JSONPaths
  in `field`; rubric findings take `piqi/<data_class>/<entity>/<mnemonic>` through
  `view_metadata.rubric_element_scope` (Medication spans four views/types; a
  computed column such as `resultValue_type` is `unscoped`). Never add a
  hand-written data-class table.
- `view_metadata.data_class_views` reads each SAM's FIRST `FROM` (one view, or
  the parenthesised UNION ALL of a union class); a view that is another class's
  whole set is dropped (Condition joins Demographics first in one SAM).
- `write_quality_report` always writes `findings.json`; `workload_coverage.csv`
  and `.json` only with a workload. Both CSVs pass every string through
  `_spreadsheet_safe`.
- `findings.json` carries `input` = `QualityReport.input_identity` (PR119-CR-005):
  the `SourceContext` (`feed`, `export_id`) and the ONE
  `snapshot` the workload assessments' identity envelopes name (`None`
  without an assessment). Two assessments naming two snapshots are a
  `ValueError`: a report has one input. `fhir4ds workload replay` refuses a
  findings file whose `input.snapshot` is not its `--db` file's sha256, one
  that names no snapshot, and one without `input` (`FindingsIdentityError`).
- `view_metadata.py` scans every packaged SAM once (lru_cached): a new SAM with
  no `FROM view_...` or no `'X' AS data_class` raises at the first rubric
  projection.

## Tests

```
python3 -m pytest fhir4ds/piqi/tests -q
```

Key suites: `test_amux152_batch4.py` (packaged-resource staleness),
`test_completeness.py` (staleness + parameterized SAMs), plus acceptance,
environment-alias and reporting tests. Do not hand-edit expected resources —
regenerate.

Architecture details: [docs/architecture/fhir4ds__piqi.md](../../docs/architecture/fhir4ds__piqi.md).

