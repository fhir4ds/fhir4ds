# fhir4ds.piqi — architecture

Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

PIQI (Patient Information Quality Improvement) is a data-quality framework built
on ViewDefinition + SQLQuery resources. The author-time layer in
`fhir4ds/piqi/authoring.py` defines view specs, SAM (Structural Assessment
Measure) SQL builders, a prerequisite-chained SAM catalog, a rubric builder and
a generator that emits every packaged JSON resource under
`fhir4ds/piqi/resources/`. The runtime layer loads those resources
(`fhir4ds/piqi/registry.py`), materializes views and evaluates rubrics into a
scorecard (`fhir4ds/piqi/scorecard.py`), classifies failures into 13 HDQT
dimensions (`fhir4ds/piqi/taxonomy.py`), resolves code-system identifiers
(`fhir4ds/piqi/codesystems.py`) and runs terminology-server-backed SAMs
(`fhir4ds/piqi/terminology.py`). `fhir4ds/piqi/__init__.py` is a re-export-only
public API.

## Module map

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/piqi/__init__.py` | Public API surface; imports and re-exports only, no logic | `PIQIScorecard`, `evaluate_rubric`, `run_sam`, `piqi_resolver`, `__version__` |
| `fhir4ds/piqi/authoring.py` | Author-time layer: view catalog, SAM SQL builders, SAM catalog, rubric builder, resource generator | `CANONICAL_BASE`, `VIEWS`, `DATA_CLASS_TO_VIEW`, `view_canonical`, `build_view`, `assert_sql_identifier`, `SAMSpec`, `build_sam_catalog`, `build_sam_library`, `build_rubric`, `build_parameterized_sam`, `SAMPLE_RUBRIC_CRITERIA`, `generate_all`, `write_resources` |
| `fhir4ds/piqi/registry.py` | Runtime loader for packaged JSON; canonical URL → resource dict | `piqi_resolver`, `get_view`, `get_sam`, `get_rubric`, `all_views` |
| `fhir4ds/piqi/scorecard.py` | Evaluation facade: materialize views, run SAMs, evaluate rubrics, scorecard contract | `load_piqi_views`, `run_sam`, `run_parameterized_sam`, `evaluate_rubric`, `PIQIScorecard`, `PIQIIssue` |
| `fhir4ds/piqi/taxonomy.py` | The 13 HDQT quality dimensions, guide-spelling aliases, SAM→dimension binding | `PIQIDimension`, `resolve_dimension`, `dimension_for_sam`, `TERMINOLOGY_DEPENDENT_SAMS`, `RESTFUL_SAMS` |
| `fhir4ds/piqi/codesystems.py` | PIQI code-system identifier registry over the standard-system registry; alias/OID resolution | `code_system_registry`, `resolve_code_system`, `is_recognized_code_system`, `recognized_system_strings`, `registry_document`, `ENVIRONMENT_ALIASES`, `environment_alias_target` |
| `fhir4ds/piqi/terminology.py` | The three terminology-backed Concept_* SAMs against a local cache or endpoint | `run_terminology_sam`, `COULD_NOT_ASSESS` |
| `fhir4ds/piqi/resources/` | Generated, committed JSON: 14 views, 174 SAM Libraries, 1 rubric Library, `codesystems.json` | `fhir4ds/piqi/resources/views/piqi_condition.json`, `fhir4ds/piqi/resources/rubrics/piqi-rubric-sample.sqlquery.json` |
| `fhir4ds/piqi/tests/` | Completeness, acceptance and staleness tests | `fhir4ds/piqi/tests/test_completeness.py`, `fhir4ds/piqi/tests/test_amux152_batch4.py` |

## How it fits together

1. Authoring: `VIEWS` in `fhir4ds/piqi/authoring.py` holds per-data-class
   ViewDefinition specs (`build_view` materializes one; `view_canonical` builds
   its canonical URL). `DATA_CLASS_TO_VIEW` maps PIQI data-class names to views
   (Medication maps to `piqi_medication_request`).
2. SAM SQL builders (`sam_attr_is_populated`, `sam_concept_part`,
   `sam_obsvalue_has_type`, `sam_order_sql`, …) emit DuckDB SQL strings from
   author-time catalog constants only; `build_sam_catalog` instantiates them
   into `SAMSpec` records wired by prerequisite edges (instance ids).
3. `build_sam_library` wraps each `SAMSpec` into a FHIR Library whose
   `content[0].data` is base64 DuckDB SQL, declaring depends-on artifacts for
   the data-class view, the prerequisite SAM and any extra views.
4. `build_rubric` validates criteria (typed `ValueError`, allowlisted scoring
   effects, int-coerced sequence/weight), LEFT JOINs the full prerequisite
   chain from the root view, and returns a (library, criteria-metadata) tuple.
   `build_parameterized_sam` builds parameter-taking SAM Libraries on demand —
   these are deliberately NOT packaged.
5. `python3 -m fhir4ds.piqi.authoring` runs `generate_all` / `write_resources`,
   rewriting `fhir4ds/piqi/resources/` (including `registry_document()` output
   as `fhir4ds/piqi/resources/codesystems.json`). Tests assert committed files
   byte-match regeneration.
6. At runtime, `piqi_resolver` (via `_load_registry`, `lru_cache`d) reads the
   packaged JSON: views keyed by `view_canonical(filename stem)`, SAMs/rubrics
   keyed by their document `url` field. It feeds `SQLQueryRunner(conn,
   piqi_resolver())`.
7. `load_piqi_views` creates `piqi.<name>` views in DuckDB; `run_sam` /
   `run_parameterized_sam` execute individual SAMs; `evaluate_rubric` scores a
   rubric into a `PIQIScorecard` (numerator/denominator, prerequisite
   attribution, weighted variants; `to_dict()` serializes PascalCase).
8. `dimension_for_sam` / `resolve_dimension` classify failures into canonical
   `PIQIDimension` codes; `Concept_*` SAMs (`run_terminology_sam`) evaluate
   codings against a local `valueset_codes` cache or a `TerminologyEndpoint`,
   resolving systems through `resolve_code_system`, with a third result value
   `COULD_NOT_ASSESS`.

## Dependencies

- Repo-internal: `fhir4ds/sqlquery/__init__.py` (`SQLQueryRunner`),
  `fhir4ds/sqlquery/types.py` (`SQLQUERY_PROFILE_CANONICAL`),
  `fhir4ds/viewdef/generator.py` (`SQLGenerator`),
  `fhir4ds/viewdef/parser.py` (`parse_view_definition`),
  `fhir4ds/viewdef/utils.py` (`quote_identifier`),
  `fhir4ds/sources/base.py` (`quote_sql_literal`),
  `fhir4ds/cql/terminology/system_mappings.py` (`SOURCE_MNEMONIC_TO_URL`,
  `STANDARD_CODE_SYSTEM_URLS`), lazily
  `fhir4ds/cql/duckdb/udf/system_resolver.py` (SystemResolver) and
  `fhir4ds/cql/terminology/factory.py` (`get_terminology_endpoint`).
  Consumers: `fhir4ds/realism/piqi_autocoding.py` and
  `fhir4ds/realism/benchmark.py` call `evaluate_rubric` / `load_piqi_views` /
  `PIQIScorecard.to_dict()`.
- External: stdlib only in package modules (`base64`, `json`, `re`, `functools`,
  `typing`, `pathlib`, `dataclasses`, `logging`); `duckdb` is lazily imported
  in `load_piqi_views` for type checks. DuckDB SQL dialect is assumed in
  generated SQL (`TRY_CAST`, `regexp_matches`, `list_filter`).

## Resources

- `fhir4ds/piqi/resources/views/` — 14 ViewDefinition JSON files, one per data
  class (`piqi_<dataclass>.json`, `"status": "draft"`).
- `fhir4ds/piqi/resources/sams/` — 174 SAM SQLQuery Libraries
  (`piqi-sam-<entity>-<attr>-<check>.sqlquery.json`, `"status": "active"`,
  base64 SQL in `content[0].data`).
- `fhir4ds/piqi/resources/rubrics/piqi-rubric-sample.sqlquery.json` — the sole
  rubric Library, with a `piqiRubric` metadata block and optional `$patient_id`.
- `fhir4ds/piqi/resources/codesystems.json` — 20 code-system entries; checked
  for staleness by tests, read by no runtime module.
- All generated by `python3 -m fhir4ds.piqi.authoring`; never hand edit.

## Invariants and traps

- `fhir4ds/piqi/__init__.py` is re-export only: new public names must be added
  to both the imports and `__all__` (`fhir4ds/piqi/__init__.py:32`); `__version__`
  is hardcoded there and bumped manually (`fhir4ds/piqi/__init__.py:30`).
- Composition happens through the existing fhir4ds.sqlquery runner — no runner
  or viewdef core changes (`fhir4ds/piqi/__init__.py:5-7`).
- SAM bodies carry no parameters; patient scoping is applied only by the rubric
  body and the run_sam wrapper (`fhir4ds/piqi/authoring.py:14-17`).
- f-string SQL builders interpolate only author-time catalog constants; runtime
  values never reach them, and anything destined for a SQL identifier/literal
  position must pass `assert_sql_identifier`
  (`fhir4ds/piqi/authoring.py:524-533`, `fhir4ds/piqi/authoring.py:629`).
- Validation raises typed `ValueError`, never `assert` (asserts vanish under
  `python -O`) (`fhir4ds/piqi/authoring.py:1807-1813`).
- Medication is special-cased: FROM helpers branch on the literal string
  "Medication"; union columns are selected BY NAME from
  `MEDICATION_SOURCE_VIEWS`; adding a column requires updating
  `_MEDICATION_UNION_COLUMNS` and all four source views identically
  (`fhir4ds/piqi/authoring.py:583-616`). Medication SAM Libraries carry three
  extra depends-on view artifacts (`fhir4ds/piqi/authoring.py:1627-1635`).
- Rubric SQL LEFT JOINs from the ROOT prerequisite view so a root failure stays
  in the denominator, attributed to the prerequisite's mnemonic
  (`fhir4ds/piqi/authoring.py:1907`, `fhir4ds/piqi/authoring.py:1923-1935`);
  prerequisite-chained SAMs INNER JOIN on passing rows, so prerequisite failure
  removes the row (`fhir4ds/piqi/authoring.py:666-670`).
- Parameterized SAMs are not packaged — parameters bind only in the MAIN query
  body (`fhir4ds/piqi/authoring.py:2036-2042`).
- The recognized code-system list is embedded at AUTHOR time into generated
  SQL; registry changes require regeneration, not just a code change
  (`fhir4ds/piqi/authoring.py:910-914`).
- Dimension classification only through `taxonomy.py`; `PIQIDimension` is
  deliberately not an Enum; new guide spellings go into `_ALIASES`, which maps
  positive names to failure dimensions on purpose
  (`fhir4ds/piqi/taxonomy.py:15-20`, `fhir4ds/piqi/taxonomy.py:85-87`).
- Code-system registry entries derive from `STANDARD_CODE_SYSTEM_URLS`;
  resolution order is exact → upper-case → OID → environment aliases LAST
  (`fhir4ds/piqi/codesystems.py:245-247`, `fhir4ds/piqi/codesystems.py:266`).
- `code_system_registry`, `_lookup_index` (`fhir4ds/piqi/codesystems.py:169`,
  `fhir4ds/piqi/codesystems.py:197`) and `_load_registry`
  (`fhir4ds/piqi/registry.py:25`) are `lru_cache(maxsize=1)`: mutating returned
  entries poisons the cache; files added after first load are invisible.
- Views are keyed by filename stem, SAMs/rubrics by their `url` field — a
  mismatched view filename and url silently disagree
  (`fhir4ds/piqi/registry.py:29-35`). `all_views()` reports the authored
  mapping, not the packaged files (`fhir4ds/piqi/registry.py:113-114`).
- Registry getters raise TypeError/ValueError; only `piqi_resolver` raises
  KeyError (the DependencyResolver contract)
  (`fhir4ds/piqi/registry.py:46-49`).
- Custom SAM dicts must not reuse a packaged canonical url, and the packaged
  registry always wins in the fallback resolver
  (`fhir4ds/piqi/scorecard.py:189`, `fhir4ds/piqi/scorecard.py:193`).
- The SAM wrapper reads from a table literally named `"sam"`, materialized by
  SQLQueryRunner; rows are zipped to `RESULT_COLUMNS` positionally
  (`fhir4ds/piqi/scorecard.py:168`, `fhir4ds/piqi/scorecard.py:204`).
- PIQI Index is 0.0 when the scoring denominator is 0; weighted keys appear in
  `to_dict()` only when a weight is outside 0/1
  (`fhir4ds/piqi/scorecard.py:340`, `fhir4ds/piqi/scorecard.py:344`); issues
  are populated only with verbose=True (`fhir4ds/piqi/scorecard.py:378`).
- `Concept_IsActive` is always `COULD_NOT_ASSESS` (no protocol code-status
  lookup); source precedence is cache-first; endpoint failures degrade to
  could-not-assess rows, never raise; the cache column is `valueset_url`
  (`fhir4ds/piqi/terminology.py:190-195`,
  `fhir4ds/piqi/terminology.py:201-218`,
  `fhir4ds/piqi/terminology.py:104-122`).
- Terminology code paths: program against the `TerminologyEndpoint` protocol
  only; env factory runs only when `endpoint` is omitted AND `use_env=True`
  (`fhir4ds/piqi/terminology.py:58-65`). Missing-cache detection sniffs
  exception class names — fragile across driver versions
  (`fhir4ds/piqi/terminology.py:113-121`); malformed per-row coding JSON is
  silently skipped (`fhir4ds/piqi/terminology.py:95-99`).
- `Class_HasDuplicates` is inverted: pass means duplicates WERE found; NULL
  identity keys are excluded from grouping
  (`fhir4ds/piqi/authoring.py:1133-1135`,
  `fhir4ds/piqi/authoring.py:1140-1145`).
- birthDate/deathDate are deliberately string columns
  (`fhir4ds/piqi/authoring.py:132-134`); date-only values FAIL timestamp
  checks (`fhir4ds/piqi/authoring.py:713-717`).
- `SAMPLE_RUBRIC_CRITERIA` criterion 2 uses entity `genderIdentity`, not
  `gender` — deliberate IG v1.1 reconciliation
  (`fhir4ds/piqi/authoring.py:2142-2144`).
- Packaged resources are generated: tests fail with "is stale — regenerate
  resources" if committed files differ from `generate_all()` output
  (`fhir4ds/piqi/tests/test_amux152_batch4.py:303`).

## Open questions

- Whether `CANONICAL_BASE` is consumed anywhere outside tests — no non-test
  usage found (`fhir4ds/piqi/__init__.py` notes).
- Whether `RESTFUL_SAMS` has any non-test consumer — none found
  (`fhir4ds/piqi/taxonomy.py` notes).
- Whether any production caller wires `run_terminology_sam` into the scorecard
  facade — no non-test caller found (`fhir4ds/piqi/terminology.py` notes).
- `Concept_IsActive` needs a `TerminologyEndpoint` protocol extension; the
  notes flag it as an undecided design item ("a Joel decision").
- `RESULT_COLUMNS` in `fhir4ds/piqi/scorecard.py` duplicates `_RESULT_COLUMNS`
  in `fhir4ds/piqi/terminology.py`; whether they must stay in sync is not
  enforced in code (`fhir4ds/piqi/scorecard.py` notes).
- `_from_sql` and `_from_bare_sql` in `fhir4ds/piqi/authoring.py` are
  byte-identical for both branches; whether one is dead is not determinable
  from the notes.
- Why the sole rubric is named "sample" and whether more rubrics are planned —
  nothing in the notes indicates it (`fhir4ds/piqi/resources` notes).
- Whether external tooling (scripts, CI) invokes `python3 -m
  fhir4ds.piqi.authoring` — not established (`fhir4ds/piqi/authoring.py`
  notes).

