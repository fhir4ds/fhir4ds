# FHIR4-143 verification record — 2026-12-18

Draft [PR #90](https://github.com/fhir4ds/fhir4ds/pull/90) implements
[ADR 0010](../adr/0010-nullable-scalar-boolean-definition-ctes.md). Product commit
`582cbe0dbf9`, final test-pin commit `54f19dc3e76`. The recorded comparison baseline
was `dev` at `ddaa512a879`. After synchronization with `dev` at `ccec899c166`,
commit `afb7b1a1ae9` repaired the WASM source-provenance false positive described
in [ADR 0007](../adr/0007-wasm-build-input-provenance.md).

## Correctness verification

- Official desktop CQL conformance reached 2,226/2,226 owed cells. Four upstream fixture
  ledger entries remained recorded.
- Normal and audit evaluation reached QI-Core 47/47 and US-Core 74/74. Normalized
  normal-mode digests matched the baseline exactly.
- Audit coverage matched the baseline. QI-Core ran 34 measures in full audit and 12 in
  population-only audit, with CMS117 using its existing non-audit fallback. US-Core ran
  53 in full audit and 19 in population-only audit, with existing fallbacks for CMS136
  and CMS156.
- The original audit digests differed only in membership results. Three CMS135 denominator
  cells in each suite now agreed with false initial population and normal denominator values.
  Twenty-four CMS314 US-Core numerator cells mapped previous null membership to false.
  Reconstructing the baseline with those corrections reproduced the candidate digests
  `bb279d161725e3ae4fe1fe37dced1022` (QI-Core) and `1441415c9bcd1e2fd2e814d8c2edfe9b`
  (US-Core). Evidence content matched. These corrections await independent conductor review.
- The final DuckDB integration and CQL/DQM unit run passed 6,204 cases, had 15 environment
  skips and 40 expected failures, and collected one stale WP22 membership pin before the
  test-only commit. Its corrected recheck passed. The separate CQL integration suite
  passed 283 cases with five environment skips.
- Following the dev synchronization, real WASM Step 0 and Tiers A/B/C passed 47 tests
  with two scheduled-only opt-ins skipped. The focused stale-source, version and Step 0
  suite passed 33 tests, and both shipped bundles passed `--verify --require-source`.

## Synthea scaling verification

DuckDB 1.5.6, both native extensions, 32 threads. Baseline and candidate SQL executed
in alternating order on the same cohort. All 15 paired normalized result digests matched
across 100, 1,000 and 5,000 patients. The latter cohort held 6,275,114 resources.

| Measure | 1,000 patients, median change | 5,000 patients, median change |
|---|---:|---:|
| CMS2 | −4.6% | −4.8% |
| CMS125 | −2.4% | −1.0% |
| CMS130 | −3.7% | — |

The three measures with changed SQL had fewer physical plan nodes and joins at 1,000
patients. CMS2 and CMS125 also had lower median EXPLAIN timings at 5,000 patients.
The unchanged SQL controls show the timing variation present in the environment.

The PR remains draft for independent conductor review of the implementation and the
intentional audit digest corrections.
