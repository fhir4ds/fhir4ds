# fhir4ds.dqm — working notes


Working rules for editing the DQM (Digital Quality Measure Orchestrator &
Audit Engine) package. Architecture overview:
[docs/architecture/fhir4ds__dqm.md](../../docs/architecture/fhir4ds__dqm.md).

## Where things are

- Public surface and re-exports: `fhir4ds/dqm/__init__.py` — eager for
  pandas-free modules, lazy (PEP 562 `_LAZY_EXPORTS`) for evaluator/reactive.
- Types (no logic): `fhir4ds/dqm/types.py`; errors: `fhir4ds/dqm/errors.py`.
- Measure parsing: `fhir4ds/dqm/parser.py`.
- Artifact resolution (files / HAPI REST): `fhir4ds/dqm/artifacts.py`.
- Evidence pruning and compaction: `fhir4ds/dqm/audit.py`; narrative text:
  `fhir4ds/dqm/narrative.py`.
- Core compile/evaluate orchestration, summaries, MeasureReport export:
  `fhir4ds/dqm/evaluator.py` (~2092 lines).
- Batch runner and its config schema: `fhir4ds/dqm/batch.py`,
  `fhir4ds/dqm/config.py`.
- Materialization workers (near-complete twins, independently maintained):
  `fhir4ds/dqm/hapi_materialization.py` (PostgreSQL LISTEN/NOTIFY) and
  `fhir4ds/dqm/mongo_materialization.py` (Mongo change streams); SQL template
  under `fhir4ds/dqm/sql/`.
- Incremental re-evaluation: `fhir4ds/dqm/reactive.py`.

## Rules to keep

- Supply explicit population membership aliases to the translator. Boolean stratifiers and evidence retain null in all audit modes. See [DQM invariants](../../docs/reference/invariants-fhir4ds__dqm.md#FHIR4-143).
- `_population_masks` gates the measure population on the IPP mask only when the group DECLARES an initial population; a continuous-variable measure without IPP counts its own criteria (an undeclared column is an all-False mask) (`fhir4ds/dqm/evaluator.py`, `_declared_populations`).
- Population-audit evidence filters are read from each EXISTS row select, including the ARMS of a union under `exists` (`extract_population_evidence_filters` in `fhir4ds/cql/translator/ast_utils.py`); a measure whose criteria live in union arms must not cite out-of-period decoys.
- The conformance run names its engine once (`>>> engine: {...}`) and records it (`engine`) and the measures it never reached (`not_run`) in `content_digests.json` and `all_measures_summary.json`; `repeat_compare --compare` refuses a pair with a not-run measure or two different engines (`fhir4ds/dqm/tests/conformance/database.py::engine_identity`, `content_digest.py`, `repeat_compare.py`).
- Keep eager imports in `fhir4ds/dqm/__init__.py` pandas-free; anything
  pandas-bound goes through `_LAZY_EXPORTS`, and `_LAZY_EXPORTS` must stay in
  sync with `__all__` (fhir4ds/dqm/__init__.py:39-45). cql imports stay lazy
  inside evaluator methods.
- Population attribution: every published count goes through
  `_population_masks`, and every truthiness check uses `_audit_cell_is_true`.
  Never re-derive masks or truthiness in a consumer — that is the QA-D04-001 /
  QA-D9E-001 bug class (fhir4ds/dqm/evaluator.py:553-563, 1890-1904).
- Absent-cell checks use `_cell_is_absent`, never `is None` or `== None`
  (fhir4ds/dqm/evaluator.py:2009-2014). Empty denominator →
  `performance_rate=None`, never 0.0 (fhir4ds/dqm/evaluator.py:583-588).
- Never run compiled measure SQL through DuckDB PREPARE/EXECUTE (QA-D09-001,
  fhir4ds/dqm/evaluator.py:1701-1714). The SQL-string cache is safe because
  translation, not planning, is cached.
- Parser policy: unknown population codes are fatal `MeasureParseError`
  (fhir4ds/dqm/parser.py:162-168); missing CQL expressions are
  warning-and-drop. `MeasureParser.POPULATION_CODES` must stay the complete
  R4 value set (fhir4ds/dqm/parser.py:24-41).
- `MeasureResult`: `measure_url` is the Measure canonical (QA-D09-003), and
  any new field must also be added to `per_patient` or per-patient copies
  silently lose it (REV-010, fhir4ds/dqm/models.py:33-39).
- Narrative strings are contractual (Iteration-14); do not reword them.
  `evidence_captured` must reflect actual evidence presence, not the audit
  mode (QA-018, fhir4ds/dqm/evaluator.py:1934-1948).
- When touching both materialization workers, mirror the change in each file
  consciously or keep them deliberately divergent — same-named helpers
  (`_compact_row`, `_jsonable`, `ClaimedPatient`, `mark_patient_failed`) are
  separate definitions, not shared code.
- Config validation additions go through `DQMConfigError`; remember the
  packaged SQL template (`materialization_sql` / `_render_materialization_sql`)
  fails on unrendered `{{PLACEHOLDER}}` tokens, so new template variables need
  a renderer entry (fhir4ds/dqm/hapi_materialization.py:206-211).

## Traps

- Two unrelated classes named `MeasureResult`: the dqm one and the operations
  envelope in `fhir4ds/operations/capabilities/measure.py` — grep for callers
  mixes them (fhir4ds/dqm/models.py notes).
- `_CQL_INCLUDE_RE` and `_is_cloud_path` are duplicated across modules with
  subtly different patterns; update all copies or split them deliberately
  (fhir4ds/dqm/evaluator.py:44 area, fhir4ds/dqm/config.py:346,
  fhir4ds/dqm/batch.py tail).
- `FileArtifactResolver` is stateful and not thread-safe; resolving a library
  mutates default include paths and its caches are unbounded and permanent
  (fhir4ds/dqm/artifacts.py:270, 338-355).
- pandas 3 / duckdb 2.0: missing cells arrive as NaN; boolean strings decode
  via `_audit_cell_is_true` or `'false'` counts as True
  (fhir4ds/dqm/evaluator.py:2031-2036).
- Silent coercions in config: `bool("false")` is True, one-sided
  `period.start`/`end` is dropped, cloud/glob paths skip existence checks
  (fhir4ds/dqm/config.py:164-167, 147-148; fhir4ds/dqm/batch.py:66-73).
- Materialization failure semantics: a batch failure marks ALL claimed
  patients failed with one error string; Mongo `mark_patient_failed` never
  increments `attempts` (fhir4ds/dqm/mongo_materialization.py:1031).
- ReactiveEvaluator is for patient-level measures only and produces silently
  wrong results for population-dependent ones; no merge API exists for its
  delta (fhir4ds/dqm/reactive.py:36-43).
- The evaluator sets max_expression_depth=10000 connection-globally on every
  execution and does not restore it (fhir4ds/dqm/evaluator.py:1681).

## Testing and procedures

```
python3 -m pytest fhir4ds/dqm/tests -q
python3 conformance/scripts/run_dqm.py --help
```

- The DQM conformance runner is `conformance/scripts/run_dqm.py` (`fhir4ds/dqm/tests/conformance/` is the harness it uses); `python3 conformance/scripts/run_all.py` runs every suite. The suite names carry the release year (`qi-core-2025`, `us-core-2025`).
- The conformance CLI (`fhir4ds.dqm.tests.conformance.cli`): `--skip-errors` continues past an error; an error is never an OK verdict. `BASELINE OK` (exit 0) requires every measure to have passed or be in `KNOWN_FAILURES` at a sub-100 % result (an errored measure is always `errored`, whatever its id: classification order is errored, then known failure, then regression); otherwise `BASELINE NOT OK` / `BASELINE REGRESSION` and exit 1. `--allow-errors` is the explicit exploratory opt-out and is not a gate verdict.
- `--audit` enables audit-mode SQL emission in the runner; the default stays `audit=False` to preserve the 47/47 baseline (DQ005, DQ009).
- The 2025 conformance suite uses measurement period 2026-01-01..2026-12-31 for all measures; look it up with `load_test_suite` (DQ008).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__dqm.md](../../docs/architecture/fhir4ds__dqm.md) |
| Package invariants and doctrine | [invariants-fhir4ds__dqm.md](../../docs/reference/invariants-fhir4ds__dqm.md) |
| Rules a maintainer must keep (9 sections) | [docs/reference/rules-fhir4ds__dqm.md](../../docs/reference/rules-fhir4ds__dqm.md) |
| Procedures and commands (1 section) | [docs/reference/procedures-fhir4ds__dqm.md](../../docs/reference/procedures-fhir4ds__dqm.md) |
| Behaviours verified correct (NOT A BUG) (1 section) | [docs/reference/not-a-bug-fhir4ds__dqm.md](../../docs/reference/not-a-bug-fhir4ds__dqm.md) |
| Known fragile areas (1 section) | [docs/reference/fragile-areas-fhir4ds__dqm.md](../../docs/reference/fragile-areas-fhir4ds__dqm.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (DQ001) | H1 title and one-line intro (institutional memory for the DQM sub-package). | [text](../../docs/reference/procedures-fhir4ds__dqm.md#DQ001) |
| (DQ002) | Package layout: module map of fhir4ds/dqm (evaluator, audit, narrative, parser, types, artifacts, models, errors, tests/conformance). | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ002) |
| (DQ003) | Population attribution model: _population_masks is the single authority, every published key must resolve to the effective mask, to_measure_report raises instead of publishing 0, evidence … | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ003) |
| (DQ004) | Architectural invariants (Domain 9 audit): inner-clause audit macros must not be load-bearing for evidence; _pt is the canonical outer patient correlation alias. | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ004) |
| (DQ008) | Measurement Period gotcha: the 2025 conformance suite uses MP 2026-01-01..2026-12-31 for all measures; a 2025 MP silently returns all False. | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ008) |
| (DQ009) | Conformance runner audit tier strategy: FULL under 200KB, POPULATION under 350KB, skip above; silent fallback to non-audit SQL at runner.py:292-293 is the mechanism that masks audit … | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ009) |
| (DQ010) | Iteration 13 / Domain 9 SKEPTIC (dated): attribution truth table verified on the 2^6 population space; the oracle's rules to use when writing attribution tests (gating by IP, exclusion … | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ010) |
| (DQ011) | Iteration 14 / Domain 9 HISTORIAN (dated): pinned evidence/narrative contract - prune_evidence is row-oriented and must be wrapped, persona relevance, compaction grouping, contractual … | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ011) |
| (DQ012) | Iteration 15 / Domain 9 EXPLORER (dated): audit mode verified on real measures (results unchanged, one row per patient, evidence targets resolve, per-column struct/scalar invariant, … | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ012) |
| (DQ013) | MeasureReport completeness (v0.0.29 D4): POPULATION_CODES is the complete R4 value set and an unknown code is a MeasureParseError, measure_population keys in the summary, per-group … | [text](../../docs/reference/rules-fhir4ds__dqm.md#DQ013) |

## v0.0.33 rules

- One output column per DECLARED population: `MeasureEvaluator._population_columns`
  (first `measure_observation`, then `measure_observation__2`, `__3` ...); every reader of a
  population's column zips it with `group.populations`, never `_col_name(pop.population_code)`
  (which is the first declaration's column). A code declared twice in a group (CMS1017,
  CMS871: `measure-observation`) is evaluated, counted (`summary["measure_observation__2"]`)
  and published twice; a stratum summary keys the repeats `<code>#2`, `<code>#3`
  (`_population_summary_key`). A code declared once is spelled exactly as before
  (`tests/unit/test_qa_v0033_d04_repeated_population.py`).
