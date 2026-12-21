# 2026-12-20 — AMUX-308, the workload contract: dated records

Dated findings of the `fhir4ds/workload` work (branch `feat/amux-308-workload-contract`). The rules
that came out of them live in [fhir4ds/workload/AGENTS.md](../../fhir4ds/workload/AGENTS.md) and the
architecture page; this page is read only when asked about history.

## M0 — replay feasibility (2026-12-20)

- The public `fhir4ds.evaluate_measure` gives wrong population flags on **6 of 33 CMS50 patients** on
  the case-set fixtures (it skips `prepare_population_metadata`). Replay therefore evaluates with the
  conformance-harness shape (`CQLToSQLTranslator` + `prepare_population_metadata` +
  `translate_library_to_population_sql(patient_ids=...)`). The public defect is pre-existing and is
  not fixed by this package.
- Cost measured then: about 0.6 s for the whole CMS50 case set, about 0.35 s per replayed patient.

## M5 — the first assessment on the MIMIC demo (2026-12-20, before CR-001)

- The CMS125 assessment took **4,034 s (67 min)**, one run. The cause was the grouped query's
  conditions: each carried its own JSON extraction, and a value-set condition is a correlated
  `EXISTS` whose join predicate is `list_contains(list_transform(flatten(...json_extract(resource)...)))`
  — not an equi-join, so DuckDB re-evaluated the extraction of the row for every (row x value-set code)
  pair: 40,000 Observation rows x 119 codes = 12.1 s; the Observation query alone 3,996 s.
- After CR-001 (one materialized column per extraction, each condition once per record): CMS125
  22.8 s (median of 3, byte-identical), CMS50 0.37 s; base report 8.3 s, report with both workloads
  8.5 s. The answers are byte-identical to the pre-fix run. A first attempt that only moved the
  conditions into a per-row subquery still took 20 s on the synthetic 200k-row input: the extraction
  has to be a column of a materialized row set.
- Replay on MIMIC was not run (the measurement period and the de-identification-shifted dates would
  need a parameter choice). The full write-up is the loop's `m5_evidence.md`.

## Code review of the branch (2026-12-20, CR-001 … CR-013)

- A reference-resolution test in the assessment once answered FALSE silently: a fragment's subquery
  carried its own `FROM` and an unqualified column resolved to the innermost scope. The rows are
  aliased (`fhir4ds_workload_rows`) for that reason.
- The expected-requirements files (`tests/fixtures/expected_cms125.json`, `expected_cms50.json`) were
  written by a separate agent pass from the CQL only. Against the contract: CMS125 166 correct / 20
  missing / 10 misleading (221 items), CMS50 47 / 9 / 11 (75). Every disagreement is adjudicated in
  the loop's `m2_adjudication.md` and named in the comparison test's allowlist (A-01 … A-09, B-01 …
  B-03); **no human has reviewed them** (plan decision 3).
- The contract schema moved from 1 to 2 when predicate values gained their typed `items` (CR-006); a
  schema-1 file is refused with its version named.
