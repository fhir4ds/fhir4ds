# RT-C: quality assessment, terminology and workload relevance

This integration example runs the existing public fhir4ds APIs and CLI. Its inputs are the shared RT-A clinical bundles and gold manifest, the RT-B combined snapshot and optionally the local MIMIC demo. It is unpackaged. Outputs belong in a private scratch directory, especially patient-level MIMIC and licensed terminology artifacts.

## Run the workflow

Run these commands from the repository root, using the Python environment that has the checkout's dependencies installed. The example package must be on `PYTHONPATH` along with the checkout. Run the heavy steps serially.

```bash
export PYTHONPATH="$PWD:$PWD/examples/reference-workflows"
export TZ=UTC
scripts/capped.sh 100 4 python3 -m pytest examples/reference-workflows/tests/test_rt_c_*.py -q
```

For prepared RT-A data, set `CLINICAL` to the clean FHIR bundle directory, `PREPARED` to the corresponding prepared directory containing `gold.json`, `prepared.json` and `variants/`, and `OUT` to a new scratch output directory. Set `COMBINED` to the RT-B snapshot directory containing its `manifest.json`.

```bash
scripts/capped.sh 100 4 python3 -m rt_c.quality --clean "$CLINICAL" --prepared "$PREPARED" --out "$OUT/quality"
scripts/capped.sh 100 4 python3 -m rt_c.quality --snapshot "$COMBINED" --out "$OUT/combined-quality"
```

The report contains `findings.csv`, `findings.json`, `index.html`, rule/category scores and a PIQI scorecard. Clean, corrupted and repaired content digests must match the RT-A manifest. The repaired assessment uses the clean-equivalent input established by RT-A's repair proof. Quality scores use independently labelled patient/rule cases and require resource attribution for seeded positives; unlabelled findings are reported separately. An unavailable prerequisite is shown explicitly. The separate workload replay executes the supplied repairs on a scratch snapshot.

For MIMIC, set `MIMIC_FHIR` to the `fhir/` directory of the locally downloaded [MIMIC-IV FHIR demo v2.1.0](https://physionet.org/content/mimic-iv-fhir-demo/2.1.0/). Its input is unmodified. No record-level output from this run should be committed or published. The findings are observed quality signals without independently reviewed positive/negative labels.

```bash
scripts/capped.sh 100 4 python3 -m rt_c.quality --mimic "$MIMIC_FHIR" --out "$OUT/mimic"
```

For terminology commands and evidence, see [ENRICHMENT.md](ENRICHMENT.md). The optional service must be available in the selected medterm4ds version. Invented fixture mappings provide independent gold; linked snapshot and licensed terminology results are unlabelled measurements.

For workload coverage, set `QICORE` to the local QI-Core 2025 measure repository's `input/` directory. Use an output path that does not already contain a snapshot.

```bash
scripts/capped.sh 100 4 python3 -m rt_c.workload --qicore "$QICORE" --official --clinical "$CLINICAL" --gold "$PREPARED/gold.json" --prepared "$PREPARED" --combined "$COMBINED" --out "$OUT/workload"
```

The workload outputs include contract JSON, a requirements listing, assessment coverage, measured baseline population flags, independently checked gold comparisons, and multi-workload quality reports. The authored smoke verifies a patient-level correction and keeps the original snapshot unchanged. A missing required field is now observed, proposed from the requirement and replayed (`missing_status_replay.json`, `*_candidates.json`; FHIR4-191); `owner_decision.json` records that decision as resolved. Population flags that disagree with gold are recorded as observed, untrusted evidence.

## Evidence and known limits

- RT-B's manifest is verified before and after consumption. Clinical and claims patient identities remain separate, with their explicit Linkage resources retained. Scope counts specify source identities rather than silently merging them.
- The selected eight existing PIQI SAM instances and configured feed checks are a bounded reference rubric. Tests on a small independent fixture validate status, period order, missing quantity unit, missing coding and semantic duplicate attribution. An unassessed rule, unavailable terminology, or failed dedup stage is visible in the artifacts.
- `FHIR4-170` tracks dedup failure on UCUM annotation units. `FHIR4-181` tracks the existing workload valueset membership regression. Product defects have separate cards; expected clinical flags are retained in the reference data.
- The tutorial cohort and combined snapshot have distinct gold/identity scopes. Compare a manifest only with the exact cohort and variant it describes.
- This workstream does not publish patient-level artifacts or website tutorials. The notebook team can use the reference workflow once the shared input and compatible releases are approved.

## Measured aggregate outcomes

The final tutorial and 100-patient shared runs used RT-A's independently derived gold and corresponding content digests. The quality and linked reports repeat identically, with loaded snapshot digests unchanged.

| Source/variant | Source occurrences | Findings | Dedup status |
|---|---:|---:|---|
| Tutorial clean / repaired | 777 each | 3 each | completed |
| Tutorial corrupted | 772 | 10 | completed |
| 100-patient clean / repaired | 29,508 each | 153 each | FHIR4-170 |
| 100-patient corrupted | 29,338 | 159 | FHIR4-170 |
| 1,000-patient clean / repaired | 449,651 each | 6,261 each | FHIR4-170 |
| 1,000-patient corrupted | 448,769 | 6,267 | FHIR4-170 |
| Combined 100 clinical and 100 claims source identities | 35,247 | 253 | FHIR4-170 |
| Local MIMIC demo, 100 patients | 928,935 | 309,221 | not requested |

The two corrupted cohorts each have three labelled detected defects (missing status, reversed Encounter period and no Condition coding), one missed labelled unit defect, and zero false positive patient/rule cases among the assessed labelled controls. The tutorial has 10 true-negative and 13 unassessed cases; the 100-patient cohort has 396 true-negative and 500 unassessed cases. There were five and 156 unreviewed findings respectively. The unit seed removes display text while retaining the UCUM code. The same-ID duplicate is a source delivery collision collapsed by the loader, and distinct-instance dedup is blocked for the larger cohort. AMUX-352 records these gold/coverage decisions. The independent authored fixture proves detection of a missing unit with neither unit nor code present and a duplicate with distinct resource IDs.

The 1,000-patient corrupted manifest comparison recorded 3 TP, 3 FP, 1 FN, 3,993 TN and 5,000 unassessed cases, with 6,255 unreviewed findings. The three patient/rule controls marked false positive also appear in the clean tier. Direct source review found nine Quantities with a value and UCUM system but neither `unit` nor `code`. The manifest counts are retained as measured. That run predates the source-verified control labels: the regenerated gold marks those three patients `unknown` with the `quantity_without_usable_unit` source predicate (natural occurrences in their own clean resources), and the scorer now honours the gold's expectation — such a case is scored in its own `natural` class, never a false positive nor a true negative, so precision at scale is asserted over decided cases only. Re-scoring the preserved original corrupted-variant findings against that gold: 3 TP, 0 FP, 2 FN, 2,994 TN, 5,000 unassessed and 1,002 natural (the three quantity controls plus 999 `codeable-concept-without-coding` controls the gold had likewise marked `unknown` — their earlier "true negative" counts were never source-certified either), precision 1.0 over the decided cases. The second FN is the regenerated gold's `quantity_usable_unit_absent` expectation, which the preserved pre-R06 corrupted overlay cannot satisfy (that variant never carried the usable-unit seed); the display-unit FN is the original run's recorded miss. This result demonstrates why unseeded natural issues cannot be assumed absent from a generated baseline.

The MIMIC rubric's largest observed finding counts were LabResult test population (110,994), quantity unit absence (101,210), medication population (88,380), condition population (5,051) and procedure population (3,450). These may reflect representation and applicability of the selected rubric. The run took 43.7 seconds to load and digest, and 82.3 seconds for quality assessment, export, repeat and scorecard; full dedup was deferred. No accuracy claims on unlabelled MIMIC records.

In the shared 100-patient clinical workload, CMS125 and CMS50 each matched all 300 independently labelled population cells. For CMS125 the assessment classified 282 requirements as assessed, 36 unavailable and one not applicable; CMS50 classified 69, nine and one respectively. CMS122 was selected from ten exact diabetes Condition coding matches and had 279 assessed, 35 unavailable and one not applicable requirement. Its population flags are observed without gold. The linked snapshot has separate clinical and claims source identities and baseline flags without independent gold are kept out of the finding membership projection. The 713-row clinical workload coverage report distinguishes unavailable requirements and observed evidence.

The official positive CMS125 case has 3/3 independently known matching population flags. The official positive CMS50 case reproduces FHIR4-181 (0/3 matching), and its baseline flags are excluded from the quality report membership projection. An authored existing-but-invalid status repair is replay-confirmed (numerator false to true) with original snapshot bytes unchanged; a missing status repair remains undetermined because the current replay vocabulary cannot add absent fields. The registered-connection assessment Trim macro collision was tracked as AMUX-353 and is fixed in fhir4ds (assessment SQL qualifies the shadowed builtins); the quality report uses normal public fhir4ds registration on both DuckDB ABI slots. Unregistered PIQI legacy-lambda support is tracked in AMUX-324. AMUX-351 records the owner decision on candidate relevance and add-field replay. A completed integration run and full acceptance are distinct: these open product and coverage gaps remain visible.
