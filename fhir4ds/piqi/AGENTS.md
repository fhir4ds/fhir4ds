# fhir4ds.piqi — working rules


Architecture overview: [docs/architecture/piqi.md](../../docs/architecture/piqi.md).

## Where things live

- `fhir4ds/piqi/__init__.py` — public API; re-exports only. Add new public names to
  both the imports and `__all__`.
- `fhir4ds/piqi/authoring.py` — author-time layer: view specs (`VIEWS`), SAM SQL
  builders (`sam_*`), SAM catalog (`build_sam_catalog`, `SAMSpec`), rubric builder
  (`build_rubric`), parameterized SAMs (`build_parameterized_sam`), and the resource
  generator (`generate_all`, `write_resources`).
- `fhir4ds/piqi/registry.py` — runtime loader for the packaged JSON
  (`piqi_resolver`, `get_view`, `get_sam`, `get_rubric`, `all_views`).
- `fhir4ds/piqi/scorecard.py` — evaluation facade (`load_piqi_views`, `run_sam`,
  `run_parameterized_sam`, `evaluate_rubric`, `PIQIScorecard`, `PIQIIssue`).
- `fhir4ds/piqi/taxonomy.py` — the 13 HDQT dimensions and SAM→dimension binding
  (`PIQIDimension`, `resolve_dimension`, `dimension_for_sam`).
- `fhir4ds/piqi/codesystems.py` — code-system registry and alias resolution
  (`resolve_code_system`, `recognized_system_strings`, `registry_document`).
- `fhir4ds/piqi/terminology.py` — terminology-server SAMs (`run_terminology_sam`,
  `COULD_NOT_ASSESS`).
- `fhir4ds/piqi/resources/` — GENERATED JSON: `views/*.json` (14 view definitions),
  `sams/*.sqlquery.json` (174 SAM Libraries),
  rubrics/piqi-rubric-sample.sqlquery.json,
  `codesystems.json`. Regenerate with `python3 -m fhir4ds.piqi.authoring`; never hand
  edit.

## Rules to keep

- This package composes resources through the existing `fhir4ds.sqlquery` runner: no
  runner or viewdef core changes.
- SQL safety: SAM SQL builders interpolate only author-time constants; runtime values
  go through DuckDB prepared statements. Anything reaching a SQL identifier/literal
  position must pass `assert_sql_identifier`. Public-input validation raises typed
  ValueError, never `assert`.
- Dimension classification only through `taxonomy.py`: SAM SQL carries mnemonics, never
  dimension strings. New guide spellings go into `_ALIASES`, not new dimensions.
- Code-system registry entries derive from `STANDARD_CODE_SYSTEM_URLS`; do not hardcode
  entries in `codesystems.py`. Environment aliases resolve only after standard
  spellings.
- Terminology SAMs program against the `TerminologyEndpoint` protocol — never a hard
  medterm4ds import. Env endpoint only when `use_env=True`.
- Getters in `registry.py` raise TypeError/ValueError with helpful messages, never bare
  KeyError.

## Traps

- Medication is special-cased: its SAMs read the UNION ALL of
  `MEDICATION_SOURCE_VIEWS` with columns selected BY NAME, and its Libraries carry
  three extra `depends-on` view artifacts — omit them and the views never materialize.
- Parameterized SAMs are NOT packaged under `fhir4ds/piqi/resources/sams/`: runner
  parameters bind only in the MAIN query body, so they are built on demand via
  `build_parameterized_sam` and executed by `run_parameterized_sam`.
- Prerequisite chains LEFT JOIN from the ROOT view so a root failure stays in the
  denominator, attributed to the prerequisite's dimension; conditional-SAM failure is
  otherwise row absence (SKIPPED).
- Class_HasDuplicates passes when duplicates ARE found (inverted vs other SAMs) and
  excludes NULL identity keys from grouping.
- Temporal SAMs: date-only values FAIL timestamp checks; tz checks require Z or
  ±hh:mm; unparseable dates FAIL.
- Authored view quirks are intentional: birth/death dates are string columns;
  `performedDatetime` (HealthAssessment) vs `performedDateTime` (LabResult,
  VitalSign); guarded BP sys/dias text.
- `registry.py` caches the resource registry process-wide (`functools.lru_cache`):
  newly added resource files are invisible until the cache clears. Views are keyed by
  filename stem, SAMs/rubrics by their `url` field; only `*.sqlquery.json` is globbed.
- View and SAM resources are coupled by canonical URL — renaming a view breaks the
  SAMs that depend on it.
- Scorecard: weighted keys appear in the dict serialization only when some weight ≠ 1;
  the PIQI Index is 0.0 on an empty scoring denominator; informational rows never
  affect the unweighted index; a rubric Library without piqiCriteria raises — pass the
  `(library, criteria)` tuple from `build_rubric`.
- `PIQIDimension` is deliberately not an Enum (`Enum` reserves `.name`); do not "fix"
  it. Creating new instances outside the module definitions mutates the canonical
  table.
- Codesystem caches use `functools.lru_cache(maxsize=1)`; mutating returned entries
  poisons the cache for all callers.
- Concept_IsActive is always `COULD_NOT_ASSESS` (no protocol code-status lookup yet).

## Tests

Run the package tests with:

```
python3 -m pytest fhir4ds/piqi/tests -q
```

