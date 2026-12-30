# Invariants and doctrine — fhir4ds/dqm

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Not auto-loaded into any agent's context.

| id | title | status |
|---|---|---|---|
| S114 | A DQM gate must not skip a measure that exists (WP-12, 2026-11-26) |  |
| S115 | A DQM run records what it answered (FHIR4-110, 2026-11-28) |  |
| S116 | The DQM gate must actually load the shipped extension (2026-11-12) |  |
| K007 | DQM Population Attribution | resolved |
| FHIR4-143 | Boolean output roles | implemented |

<a id="S114"></a>

## A DQM gate must not skip a measure that exists (WP-12, 2026-11-26)

`SKIP_ON_FAILURE` in `fhir4ds/dqm/tests/conformance/config.py` is for measures known to hang or
to be absent; the CLI never runs them, even without `--skip-errors`. CMS139 sat in it as "Not in
submodule" after the us-core fixture pin had moved past that: the measure WAS in the submodule
and passed 29/29, so the US-Core gate scored 73 of its 74 measures and every "73/73" further up
this file was one measure short. The entry is gone (the gate is 74/74), and
`test_skip_on_failure_never_names_a_measure_the_suite_contains`
(`fhir4ds/dqm/tests/unit/test_conformance_discovery.py`) fails when an entry names a measure its
suite contains. A measure that fails belongs in `KNOWN_FAILURES` with a reason.

<a id="S169"></a>

## `--skip-errors` continues past an error; an error is never an OK verdict (FHIR4-169, 2026-12-23)

The DQM conformance CLI (`fhir4ds/dqm.tests.conformance.cli`) used to leave a measure that raised
out of the regression count, so `--skip-errors` printed `BASELINE OK` and exited 0 for a run in
which a measure errored; a one-measure run printed no verdict at all, and `BASELINE REGRESSION`
also exited 0. The contract now:

- `--skip-errors` means "continue past an error so the rest of the suite is measured". It never
  means "an error is acceptable".
- `BASELINE OK` (exit 0) requires every measure to have passed or to be a declared difference
  (`KNOWN_FAILURES`, or `SKIP_ON_FAILURE`, which is never run).
- An error is `errored` whatever the measure's id: a `KNOWN_FAILURES` entry declares a difference
  in RESULTS (a sub-100 % score), never permission to crash. Classification order: errored, then
  known failure, then regression.
- An error is `BASELINE NOT OK`, an unexpected sub-100% measure is `BASELINE
  REGRESSION`; both name the measures and exit 1. A run that stopped on an error (no
  `--skip-errors`) says on either line which measure it stopped at and which were not run. The verdict is printed for a one-measure run
  too, and the process always exits explicitly.
- Every verdict line carries the three counts with ids: `passed P (p perfect + k known), failed N
  [ids], errored N [ids]`. `passed` is a 100 % measure or a `KNOWN_FAILURES` result, `failed`
  is a measure that ran below 100 % undeclared, `errored` one that raised; the SUMMARY block and
  `all_measures_summary.json` use the same words (`passed`, `failed` / `failed_ids`, `errored` /
  `errored_ids`, `legacy_failed_errors` = the pre-FHIR4-169 meaning of `failed`, which counted
  errors, kept for one release after 0.0.31 and removed in the next minor release; `regressions` / `regression_ids` is the older spelling of `failed`).
- "BASELINE" is a claim about the suite: a run of some of it (`--measure`, `--limit`) prints
  `(subset: N of M measures in <suite>)` in the verdict and `subset` in the JSON; a `--measure`
  id that matches nothing exits 2 instead of printing `OK` for a smaller run.
- `--allow-errors` is the one explicit opt-out, for a first exploratory run: an errored run
  prints `BASELINE OK WITH ERRORS (allowed by --allow-errors)` and exits 0. A regression still
  exits 1. It is not a gate verdict and the help text says so; `all_measures_summary.json`
  records `errors_allowed: true` for such a run.
- A measure that errored is named in `content_digests.json` under `errored` (`{id: {error,
  error_type}}`); its digest is otherwise absent, so without that key an errored run read like a
  run never asked for the measure. `repeat_compare` refuses (exit 2) a pair in which either run
  errored a measure unless `--allow-errors` is given; with it, a measure errored in both runs is
  `same` and one errored in a single run is `missing`.

`conformance/scripts/run_all.py` and `run_dqm.py` have their own loop and do not call this CLI;
the in-repo callers of the CLI's `main` are `repeat_compare.py` (the only one that passes
`--skip-errors`; it prints the not-OK exit beside its digest comparison), the legacy shim
`benchmarks/runner/__main__.py` (inherits the exit code) and `conformance/scripts/run_dqm_bind.py`
(`--bind-check` only, which returns before the verdict path). Pinned by `fhir4ds/dqm/tests/unit/test_conformance_verdict_fhir4_169.py`.

<a id="S115"></a>

## A DQM run records what it answered (FHIR4-110, 2026-11-28)

Pass/fail against the fixtures cannot show whether two runs of the same tree answer the same
thing. Every conformance run therefore records a content digest per measure and per suite
(`content_digests.json`, `stats/<ID>.json` under `"content"`, `dqm_report.json` under
`_summary.content_digest`), in two forms: **normalised** (patients, columns and list elements
sorted — compare this one across runs) and **exact** (output order kept). The cell comparison is
the Tier C comparator (`wasm_parity/tier_c.py`), not a second one.
`python -m fhir4ds.dqm.tests.conformance.repeat_compare --suite S --measures A B --runs 2
--attempts N` runs the CLI in fresh processes on one tree and compares the runs; it never retries.
Its referees (`test_content_digest_fhir4_110.py`): ONE changed constant must move exactly one
named cell in one run, and five clean run pairs of one real measure must agree. A difference that
is the same multiset is reported as `order` (FHIR4-109); anything else is `content`.

<a id="S116"></a>

## The DQM gate must actually load the shipped extension (2026-11-12)

`fhir4ds/dqm/tests/conformance/database.py` used to hand-pick
`fhirpath.duckdb_extension` / `cql.duckdb_extension` (the **1.5.5-suffixed**
bundle) out of the build tree or the wheel and `LOAD` them directly. Two
defects followed, both silent:

1. The ABI-suffixed slot for the RUNNING duckdb (`.duckdb156_extension` on
   1.5.6, `.duckdb2_extension` on 2.0) was never considered, so the load always
   failed on 1.5.6.
2. The failure was swallowed, and `is_cpp` was latched BEFORE the authoritative
   registration — so the gate printed "Python fallback UDFs loaded successfully
   (C++ extension NOT loaded)" even when `fhir4ds.register()` had, in fact,
   loaded the extension a few lines later.

Net effect: the conformance gate was running the Python fallback and could not
tell. The shipped native binaries were covered only by the pytest parity
suites, which is the same blind spot that let the unstampable 2.0 bundle ship
(BUGFIX-017).

It now calls `fhir4ds.register(self.conn)` — the ABI-aware, staging-aware entry
point — and derives `is_cpp` from its return value
(`{'fhirpath_cpp', 'cql_cpp'}`). `USE_CPP_EXTENSIONS=0` still forces the
fallback, via the documented `duckdb.__version__` spoof. Both DQM suites report
`>>> C++ extension and Python fallback UDFs loaded successfully` and hold
47/47 and 73/73, so fallback and native agree on this corpus.

Check the banner when reading a gate log: "Python fallback … (C++ extension NOT
loaded)" means the run did NOT exercise the shipped binaries.

<a id="K007"></a>

### DQM Population Attribution
`MeasureEvaluator.summary_report()` must apply subject-based proportion
population labels in FHIR CQM order, not by independently counting raw CQL
definition truth values. Label denominator only inside initial population,
denominator exclusion only inside denominator, numerator only after denominator
exclusion is removed, denominator exception only for denominator/non-excluded
patients that did **not** meet numerator, and numerator exclusion only inside
numerator. Aggregate caps cannot repair patient-level misattribution: if the
only numerator patient is denominator-excluded, numerator_final is 0; if a
denominator-exception patient also meets numerator, the exception does not
remove that patient from denominator_final.

**Release 0.0.7 Domain 4 confirmation (2026-05-24).** The current
`summary_report()` population mask order matches these FHIR CQM attribution
rules across synthetic edge cases: denominator exclusions are removed before
numerator counting, denominator exceptions apply only to denominator/non-
excluded patients that did not meet numerator, and numerator exclusions apply
inside numerator only. Keep `test_evaluator.py` population-order tests, DQM
integration tests, and DQM conformance together when changing this logic.

**Release 0.0.7 Domain 9 fix (2026-05-24).** DQM audit evidence and narratives
must use the same effective population masks as summary attribution for
exclusion-style populations. Preserve the raw CQL definition `result`, but add
and narrate from `effective_result` for denominator exclusions, denominator
exceptions, and numerator exclusions when the required gating populations are
present. This prevents denominator exceptions from being narrated as applied
for numerator-positive patients and numerator exclusions from being narrated as
applied outside the numerator.



<a id="FHIR4-143"></a>

## Boolean output roles

`MeasureEvaluator._compile_group` supplies the population column aliases as `membership_columns`
to `translate_library_to_population_sql`. The same CQL definition can also be a stratifier or
supporting evidence expression, where false and unknown are distinct values. Null Boolean
stratifiers occupy the unknown stratum. Preserve this distinction in normal, population-audit
and full-audit results. The executable regression is
`test_nullable_boolean_membership_and_stratifier` in the DQM integration suite.

## A digest names its engine and the measures it never reached (QA-D09-003/004, 2026-12-28)

- `content_digests.json` and `all_measures_summary.json` carry `engine`
  (`{fhirpath_cpp, cql_cpp, duckdb, fhir4ds}`, from `BenchmarkDatabase.engine_identity()`)
  and `not_run` / `not_run_ids`. The CLI prints `>>> engine: {...}` once per run, on the
  non-bind path too. A release digest made on the Python fallback is therefore tellable
  from a native one after the fact.
- `repeat_compare --compare` fails when either run has a not-run measure or the two runs
  answered on different engines.
- The measure population is gated on IPP only when the group declares an initial
  population (QA-D04-001); an undeclared column is an all-False mask and silently zeroed
  every continuous-variable count.
- Tests: `test_content_digest_fhir4_110.py`, `test_conformance_verdict_fhir4_169.py`,
  `test_population_evidence_causality.py`, `test_qa_d004_001_cv_measure_without_ipp.py`.
