# Reference workflows — RT-B: data ingestion and identity

Workstream B of the Developer Tooling Reference Workflows plan (AMUX-335). It proves, on small
synthetic data and one independent CMS sample, that the **existing public tools** take tabular
claims to FHIR without losing, duplicating or migrating evidence, that repeated deliveries reach
the expected current claim state, and that clinical and claims patients can be linked through an
explicit crosswalk with measured precision and recall.

It changes no product module. Everything here calls the `fhir4ds` command line or the public
Python API. Nothing in this directory ships in the wheel (`pyproject.toml` packages `fhir4ds`
only).

## What runs, and where

| Step | Offline CI (committed fixture; both stacks) | Local / scheduled (generated or full data) |
|---|---|---|
| Synthea v4 CSV → claims contract → FHIR | 3 patients, 23 claims | 42 patients, 1,556 claims |
| Delivery lifecycle (7 scenarios, 15 deliveries) | yes | yes |
| Crosswalk, patient matching, record dedup | yes (small denominators) | yes |
| DE-SynPUF inpatient mapping | 3 segment rows, 2 beneficiaries | 66,773 segment rows, 66,705 claims |
| BCDA static v3 sample | 3 patients, 18 EOBs | 94 patients, 269 EOBs |
| BCDA sandbox | never | only with `BCDA_CLIENT_ID` / `BCDA_CLIENT_SECRET` |

CI: the job **Reference workflows (offline integration smoke)** runs
`python -m pytest examples/reference-workflows` on both supported stacks (Python 3.10 / DuckDB 1.5.6
and Python 3.11 / DuckDB 2.0.1); a skip, an error or a failing test fails it. Before every run the harness
checks that the `fhir4ds` command it spawns imports the same package copy as the tests; with several
checkouts installed on a machine that is otherwise easy to get wrong silently. Run the tests with the
repository root first on `PYTHONPATH` (as above); the entry-point tests and every spawned command put it
there themselves, so a subprocess imports the checkout under test, not an installed copy.

## Commands

From a checkout with `fhir4ds` installed (`pip install -e ".[dev,measures]"`, Python 3.11):

```bash
# everything on the committed Synthea fixture: ingestion, identity, snapshot (~25 s)
PYTHONPATH=examples/reference-workflows python -m rt_b.reference_run \
    --dataset-root examples/reference-workflows/fixtures/synthea_v4_tutorial --out /tmp/rt-b

# the lifecycle scenarios alone, optionally a subset (the first delivery is always run too:
# the import gate and the snapshot are built from it)
PYTHONPATH=examples/reference-workflows python -m rt_b.run \
    --dataset-root <dir with csv/> --out /tmp/rt-b-lifecycle --scenario cancellation

# an independent CMS claims source (two DE-SynPUF sample files in one directory)
PYTHONPATH=examples/reference-workflows python -m rt_b.desynpuf --dataset-root <dir> --out /tmp/rt-b-desynpuf

# the public BCDA sample offline; --sandbox adds the sandbox step when credentials are set
PYTHONPATH=examples/reference-workflows python -m rt_b.bcda --sample-dir <dir> --out /tmp/rt-b-bcda --sandbox

# re-derive the expected facts from the source files (never from converter output)
cd examples/reference-workflows && python -m rt_b.derive_expected \
    --dataset-root fixtures/synthea_v4_tutorial --out expected/synthea_v4_tutorial.json
```

Reports: `lifecycle_report.json` (per delivery: exit code, reconciliation table, state digests,
findings), `linkage/linkage_report.json` (crosswalk, matching and dedup metrics, misses and false
posititives by seed kind), `snapshot/manifest.json` (counts, normalized digests, per-file sha256).
`reference_run` exits non-zero and lists every `PROBLEM` when a check fails.

## What the verdict covers, and how the snapshot is published

- **One verdict.** `rt_b.run` and `rt_b.reference_run` exit on the same list (`run.lifecycle_problems`):
  every failed scenario check **and** the NDJSON import gate. An absent NDJSON directory, no files or no
  resources make the gate *unavailable* (never "equal"), and a refused first delivery is named.
- **The snapshot is staged, then published.** `reference_run.build_snapshot` fills a staging directory
  beside the destination, checks it (inventory, every file hashed, every `Linkage.item` reference resolved
  against the typed resources in the snapshot; a `Linkage` always names both of its two resources) and only
  then replaces the destination. What a rerun leaves depends on why it did not produce a verified snapshot:
  - **The snapshot could not be built or swapped** (a missing or unreadable input, an unresolved `Linkage`
    reference, a failed copy or rename): nothing is published, the previous snapshot is untouched and no
    staging directory stays behind.
  - **The snapshot was built but a check failed** (a scenario check, an import equality, the identity
    stage): it is published with `verified: false`, and the snapshot it replaces is kept, not deleted.
    If that one was verified it stays as `.snapshot.previous` and `manifest.json` / `summary.json` name
    it (`previous_snapshot`); a further failed rerun replaces only the unverified snapshot. The first run
    of a dataset that fails publishes an unverified snapshot and keeps nothing. A clean rerun removes
    `.snapshot.previous`.
  - **The previous publish was interrupted** between its two renames (`snapshot/` missing,
    `.snapshot.previous` present): the next `reference_run` puts the last good snapshot back before it
    reads anything (`snapshot_restored` in `summary.json`), whether or not that run builds a snapshot.
  A destination that is a symlink or overlaps an input is refused.
- **One verdict on the import.** An import that could not be performed is one problem (`unavailable`),
  not three: the two equalities are false for that same reason.
- **Two Linkage artifacts, two scopes.** `linkage/Linkage.ndjson` (the only one the snapshot carries)
  holds one `Linkage` per crosswalk row, about this dataset's own patients. The matcher's `Linkage` over
  seeded duplicates goes to `linkage/seeded_matcher_Linkage.test-only.ndjson`: benchmark evidence about
  patients that exist only inside the test, never an input to RT-C or RT-E.
- **When the identity stage fails**, its output directory is cleared and rewritten for the current run:
  an empty `Linkage.ndjson` and a `crosswalk.json` that says `unavailable` and why. Nothing from an
  earlier run is reused.
- **Crosswalk policy** (`rt_b/identity.py::CROSSWALK_POLICY`). The key is the claims Patient's identifier
  that names no system (the source beneficiary id), whatever its position; identifiers with a system (MBI,
  HICN) are never the key. A link needs exactly one such identifier on the claims Patient and exactly one
  clinical Patient with that id. Anything else is counted under `ambiguous`, gets no `Linkage`, and fails
  the verdict. A clinical Patient without a claims Patient is listed, not a defect.

## How the expected results stay independent

- `expected/synthea_v4_tutorial.json` is produced by `rt_b.derive_expected`, which reads **only
  the source CSV**. The test compares it with what the SQL normalization and the converter produced.
  This is what caught 120 duplicated lines (a repeating join) that the converter-against-SQL
  comparison could not see.
- Lifecycle expectations are computed from the delivered header rows (`reconcile.expected_active_state`),
  never read back from the tool's state table.
- Gold duplicate labels come from the seed list and are true by construction; the matcher's and the
  deduplicator's output is only scored against them.
- Every rule test plants one defect and requires the rule to report it.

## The Synthea v4 mapping — what had to be derived

Synthea v4.0.0's CSV export is **not** a claim-header/line layout. `claims.csv` is a charge table
(one row per claim, diagnoses 1–8, per-payer status fields) and `claims_transactions.csv` is a money
ledger. `sql/synthea_v4_claims.sql` is the documented normalization in front of the public contract.
Every rule is measured on the 42-patient cohort (v4.0.0, seed 20261222):

| Source fact | Rule | Measured |
|---|---|---|
| No amount per claim; the ledger's money sits in different columns by row type | submitted = charges + transfers in − transfers out; paid = payment rows; patient = `METHOD = COPAY` payments | Σ charges = Σ payments = 1,207,129.43 |
| No claim type field (`HEALTHCARECLAIMTYPEID1/2` is a payer sequence) | pharmacy when every charged line matches `medications.csv` on (encounter, code); institutional for inpatient/emergency/hospice/virtual encounters; else professional | agrees with the generator's own FHIR type on 1,556 / 1,556 claims |
| Insurance id matches `payer_transitions.MEMBERID` for 108 / 1,556 claims | payer resolved by patient and first service date | 1,526 / 1,556 resolved |
| `TODATE = 1970-01-01` means "no end" | read as an open end, never as a date | 270 charge rows |
| A charge row's `TODATE` precedes its `FROMDATE` (none on this cohort; 12 claims on the 1,000-patient tier) | read as an open end, the same rule as the placeholder, in one place (`synthea_charge_end`); the row is kept and the CLAIM is counted. Dates are compared as the first ten characters. The product's converter is unchanged and still refuses a reversed period on a real feed (FHIR4-186, owner ruling 2026-12-24) | 0 claims here; 12 on scale1000, equal to the count derived from the source rows |
| `medications.csv` repeats (encounter, code) pairs | lookups joined on distinct keys | 120 duplicated lines before, 0 after |
| 403 coverage periods have no member id | not mappable (`plan_id` is required); counted, not dropped | eligibility 1,615 → 1,212 |

Claim identity is the source id: CSV `patients.Id` equals the generated `Patient.id` (42 / 42) and
CSV claim `Id` equals the generated `Claim.id` (1,556 / 1,556). No patient key is hardcoded.

The fixture's headers are pinned in `expected/synthea_v4_csv_headers.json` and checked before every run.

## Lifecycle scenarios (`rt_b/scenarios.py`)

| Scenario | What must hold |
|---|---|
| `first_delivery` | every source row accounted; nothing duplicated; no evidence crosses patients or versions |
| `repeat_delivery` | content digest identical; the active state unchanged. Bytes differ because a re-delivery appends a provenance block per resource |
| `revision` | version 1 supersedes 0; version 0 is still published (each delivery is a complete snapshot) |
| `cancellation` | latest version has `status = cancelled`; nothing deleted |
| `out_of_order` | version 3 delivered after version 5 does not demote the current state |
| `invalid_required_null` | refused **for the declared reason** (`claims.required-field-nulls`); everything stored is byte-identical before and after |
| `childless_version` | a new version with no lines is accepted; version 0 keeps its own rows (see behaviours below) |

## Identity

- **Crosswalk.** `claims Patient.identifier == clinical Patient.id` (see the policy above). On the
  fixture and the cohort every claims patient links to a clinical patient and none is unmatched; birth
  date and gender agree between the two sources for every linked pair. One `Linkage` per crosswalk row is
  written through the public `build_linkage_resource`.
- **Matching** (`fhir4ds.matching`, scored by its own `evaluate_golden`): one seeded duplicate per
  patient, kinds cycling (exact copy, given/family swapped, date of birth off by one, nickname).
- **Dedup** (`fhir4ds.dedup`, scored by its own `evaluate_dedup_golden`): the clinical Conditions and
  Observations plus seeded copies (exact copy, date shifted one day, display text changed).

| Corpus | precision | recall | Reading |
|---|---|---|---|
| matching, 3-patient fixture (3 duplicates, 12 negatives) | 1.000 | 0.667 | swapped given/family name not caught |
| dedup, fixture (104 clusters, 1,783 negatives) | 1.000 | 0.500 | a copy whose date moved by one day is never merged |
| dedup, 42-patient cohort | **did not complete** | | `run_dedup` raises `TokenError` on Observations whose unit is `{#}` — defect FHIR4-170 |

The cohort numbers for matching are in the local run's `linkage/linkage_report.json`; the reference run
reports a failed step by name and keeps the other step's result.

No pair that is not a duplicate was linked in any run (precision 1.000), which is the property the
"no wrongly merged evidence" criterion needs. Recall is a measurement of the tools, reported with its
denominators, not a promise.

## Independent CMS sources

**DE-SynPUF (DE1.0).** `sql/desynpuf_inpatient.sql` maps Inpatient Claims sample 1 joined to the 2008
Beneficiary Summary sample 1. Older semantics are kept, not modernized: ICD-9-CM codes exactly as
published (undotted, leading zeros, V and E codes), `YYYYMMDD` dates re-formatted to ISO and nothing
else, sex codes translated by `gender_codes`. Full sample 1 (local run): 66,773 segment rows →
66,705 claims, 95,871 lines, 603,445 diagnoses, 116,352 beneficiaries; all 37,780 claimants are present
in the beneficiary file; preflight clean; every table agrees with the independent Python derivation;
zero rows unaccounted; no evidence crosses patients or versions. Reported, not resolved: 68 claims
have two segments and 59 of them carry different amounts per segment (the header takes segment 1);
2,173 segment-1 rows have an empty payment, deductible or coinsurance cell (read as no amount). The
converter reports 9 CARIN elements mapped and 16 unsupported for this source.

**BCDA.** The public v3 sample is imported offline through `FHIRDataLoader.load_ndjson` (the BCDA
connector has no static-file mode — recorded as a follow-up). Full sample: 94 patients, 175 Coverage,
269 ExplanationOfBenefit, all loaded, digest equal to the files, no dangling patient reference; the
EOBs carry CARIN BB 2.2.0 profiles. The sandbox step passes `--environment sandbox` and nothing else;
without credentials it records `blocked` and the missing variable names.

## Unsupported fields and recorded behaviours

Not producible from Synthea v4 CSV: pharmacy claims (no NDC anywhere in the export; the generator's
FHIR output has 568 pharmacy EOBs), practitioners and provider NPIs (only in the FHIR export),
claim outcome and created date, `PLACEOFSERVICE` (an internal identifier, not a place-of-service code).
Not mapped from DE-SynPUF: `total_submitted` (no submitted charge in the file), `PRVDR_NUM` (a provider
number, not an NPI), payer and coverage (no tables), claim versions and cancellations (not recorded),
DRG and the remaining claim columns. `rt_b/desynpuf.py::UNSUPPORTED_FIELDS` is the list.

Behaviours observed, for the owner to review (none is worked around here):

1. A new claim version with no lines or diagnoses is **accepted**; the current claim then has no
   lines while version 0 keeps its own. No evidence moves; whether this should be refused is a
   product decision.
2. A re-delivery of unchanged data appends a second provenance block per resource and reports the
   same findings again.
3. The claims Patient carries no name, so a demographic matcher cannot recover the claims↔clinical
   link; only the explicit crosswalk can.
4. Coverage resources can exceed coverage rows (1,284 against 1,212 on the cohort) when a claim names a
   plan the eligibility table lacks; the converter reports this as `claims.insurance-inferred`.
5. Matching does not catch a swapped given/family name or a nickname; dedup does not merge records
   whose dates differ by one day.
6. `run_dedup` raises on an Observation whose unit is the UCUM annotation `{#}` (14 on the cohort).
   Recorded as FHIR4-170; pinned by a strict xfail in `tests/test_known_gaps.py`.

## Validation

`fhir4ds claims convert` validates each resource with the loader's ingestion rules and reports CARIN
Blue Button **coverage** per element (`mapped` / `unsupported`). The repository has no
StructureDefinition-based instance validator, so **CARIN conformance is not claimed**; the converter's
own report says "Full CARIN profile validation was not performed".

## What is not claimed

- The card's Acceptance section is **not** claimed as fully met: the shared manifest and cohort from
  RT-A (AMUX-334) had not landed when this was written. `rt_b/synthea.py::slice_cohort` and the
  `--dataset-root` argument are the seam; switching to the shared cohort is a path change.
- Nothing is published publicly (owner decisions in plan §8 are unmade).
- No cohort was generated with the rolling `master-branch-latest` build; everything is pinned to
  Synthea v4.0.0.

## Regenerating the fixtures (maintainers; not needed to run the tests)

```bash
# Synthea v4.0.0 (201 MB; ~20 s for 40 patients)
curl -L --limit-rate 8M -o synthea.jar https://github.com/synthetichealth/synthea/releases/download/v4.0.0/synthea-with-dependencies.jar
java -jar synthea.jar -p 40 -s 20261222 --exporter.csv.export=true --exporter.fhir.export=true \
     --exporter.fhir.bundlebundled=false --exporter.years_of_history=3
# then rt_b.synthea.slice_cohort(output/csv, output/fhir, {3 patient ids}, fixtures/synthea_v4_tutorial)
```

DE-SynPUF sample 1 and the BCDA v3 sample come from `cms.gov` / `bcda.cms.gov`;
`rt_b.desynpuf.slice_sample` and `rt_b.bcda.slice_static` cut the committed slices. Checksums of
everything downloaded are in the card's evidence directory.

## RT-C quality and terminology

See [RT-C quality assessment, terminology and workload relevance](rt_c/README.md) for local reference runs, independent gold scoring, and the linked snapshot workflow.
