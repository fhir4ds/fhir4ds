# Reference workflows — reference datasets (RT-A), ingestion and identity (RT-B), quality and terminology (RT-C), clinical authoring (RT-D), analytical delivery (RT-E)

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

## RT-A: reference datasets and the repeatable runner (AMUX-334)

RT-A adds what the other workstreams share: **named tiers** of one pinned synthetic cohort, **variants** of a tier
(clean, corrupted, repaired, deliveries, enrichment policies), **gold** (facts and expected CMS125 / CMS50
populations derived from the source files) and **one runner**. It extends this directory; it forks nothing in
`rt_b`. Design decision: [ADR 0016](../../docs/adr/0016-the-shared-manifest-is-data-and-expected-populations-come-from-the-source-files.md).

### Inputs

| Tier | Patients | Where | Status |
|---|---|---|---|
| `tutorial` | 3 | committed: `fixtures/synthea_v4_tutorial` (the same slice RT-B uses) | complete |
| `smoke100` | 100 (of 104 generated) | data root, not committed | generated 2026-12-23; prepared twice, identical; gold committed |
| `scale1000` | 1,000 (of 1,155 generated) | data root, not committed | generated 2026-12-23; prepared twice, identical (4.5 min, 25 GB RSS) |

The **data root** is `FHIR4DS_REFERENCE_DATA` (default `~/.cache/fhir4ds/reference-workflows`); the repository holds
only the tutorial tier. The generator is pinned: Synthea v4.0.0, jar sha256
`ed43c20a…e6ecc1`, seed `20261222`, flags in `datasets/manifest.json`.

### Outputs

| Path | Content |
|---|---|
| `datasets/manifest.json` | the shared contract (**format 2**): generator, tiers with digests, the gold digest and defect list of each tier's corrupted variant, crosswalk, variants, measures with their library sha256 and value-set expansion digests. Data, not code: relative paths, every value measured or `null` with its reason |
| `datasets/inventory.json` | every dataset and whether it is committed, a gitlink, local or **absent** in this checkout |
| `expected/gold/<tier>.json` | facts, populations of every derived measure (CMS125, CMS50, CMS69, CMS130, CMS124) with the rule beside each number, expected detections, negative controls |
| `fixtures/synthea_v4_tutorial/variants/` | the committed tutorial variants as **deltas** (1.7 MB): `corrupted/` the 3 bundle files a defect changed; `repaired/` the repair log; `delivery_*/` CSV; `enrichment_*/` the policy |
| `<out>/run_manifest.json` | `identity`: the tier bound to its manifest entry before any stage (below); per stage: command, status, reason, elapsed time, outputs with hashes, checks, counts |
| `<out>/summary.json` | the aggregate `verdict` (`passed` / `failed` / `blocked`), `complete`, stages not requested / blocked / failed; row counts per variant; an unmeasured count is `null` with its reason |

### Commands

```bash
cd examples/reference-workflows

# The runner uses the INSTALLED fhir4ds. With several checkouts on one machine, install this one
# (pip install -e ".[dev,measures]" at the repository root) or a stage that fails names the copy that answered.

# every stage on the committed tier (~30 s): ingest, identity, quality, measures, workload, enrichment.
# Ends `blocked` (exit 2) where the enrichment service is not installed: see "Executing is not being accepted".
python run_reference_workflows.py --tier tutorial --out /tmp/rt-a

# the core workflow, complete on a fresh checkout (exit 0, verdict passed)
python run_reference_workflows.py --tier tutorial --out /tmp/rt-a-core --stages ingest,identity,quality,measures

# a subset; a tier under the data root; a terminology database for the enrichment stage
python run_reference_workflows.py --tier smoke100 --out /tmp/rt-a-100 --stages ingest,quality,measures \
    --data-root ~/.cache/fhir4ds/reference-workflows [--terminology-db terminology.duckdb]

# prepare a tier (slice -> closure -> crosswalk -> variants -> gold -> digests); deterministic.
# The value-set expansions default to the checkout's own directory, so a fact the sources decide is a value, not a null.
python -m rt_a.prepare --dataset-root <dir with csv/ and fhir/> --tier smoke100 --count 100 --out <dir> \
    --valuesets tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset/external

# a larger tier: generate (maintainers; Java), prepare under the data root, run
python -m rt_a.generate --jar synthea-with-dependencies.jar --patients 100 --out $FHIR4DS_REFERENCE_DATA/smoke100/source
python -m rt_a.prepare --dataset-root $FHIR4DS_REFERENCE_DATA/smoke100/source --tier smoke100 --count 100 \
    --out $FHIR4DS_REFERENCE_DATA/smoke100/prepared
python run_reference_workflows.py --tier smoke100 --data-root $FHIR4DS_REFERENCE_DATA --out /tmp/rt-a-100

# regenerate the two data files (maintainers)
python -m rt_a.inventory
python -m rt_a.manifest --prepared tutorial=<dir> [--prepared smoke100=<dir> --prepared scale1000=<dir>]
```

**Executing is not being accepted** (PR136-R05). Every stage is `not_requested`, `ran`, `failed` or
`unavailable` (its tool, data or upstream is missing; the reason says which). Stages run in dependency order:
asking for `identity` also runs `ingest` (and says so); `measures` needs a *passed* `quality` when quality was
requested — otherwise it uses the committed gold, whose digest the identity binding verified — and `workload`
needs the `measures` database. A consumer never runs on an upstream that failed or could not run. The aggregate
`verdict` over the **requested** stages is:

| Verdict | Exit | Meaning |
|---|---|---|
| `passed` | 0 | identity verified, every requested stage ran, every check held, sources unchanged |
| `failed` | 1 | a check did not hold, the identity is a mismatch, or a source changed under the run |
| `blocked` | 2 | nothing failed, but a requested stage was `unavailable`, an identity field is unverified, or the run is exploratory |

A stage you did not ask for does not count against the run. `ok` keeps its meaning ("no check failed"), so it can be
true while the run is not complete: read `verdict`. On a machine without the enrichment service the default
all-stages command therefore ends `blocked`, exit 2; the core workflow is
`--stages ingest,identity,quality,measures`.

**The tier is bound to its declared identity before any stage runs** (PR136-R01). `rt_a.binding` measures the
tier's own files and compares each with what `datasets/manifest.json` declares: CSV content digest and row count,
FHIR byte digest and resource count, the clean content digest, the patient count, the patient-id set (CSV against
FHIR, then against the manifest's digest), the gold digest, the defect list, each measure library's sha256 and each
value-set expansion's content digest. Every check is `verified`, `mismatch` or `unverified` (the manifest declares
nothing for it) and is written under `identity` in `run_manifest.json`. A `mismatch` (a tampered file, a stale
manifest, another cohort under a tier's name, an explicitly passed `--gold` that is not the declared one) or an
`unverified` field stops every stage; nothing touches the tier. The sources are measured again after the stages, and
a tier that changed while the run was in progress fails the run. The crosswalk digest is verified whenever the run
regenerates the crosswalk (the ingest stage); otherwise it is reported `unverified` and, being the one
as-available check, does not decide the tier's status.

**The measures stage compares patient flags, not counts** (PR136-R03). The patient scope is the tier's own Patients, read
from the database the stage loaded (never the gold's list). For each measure the stage requires that the gold names exactly
those patients, each once, and that the engine returns one row per patient — none omitted, none duplicated, none unexpected —
and then compares every population flag of every patient: a cell whose gold is `null` (or that the gold's `unknown` list
names) stays unknown, is counted under `<measure>_not_compared` and is never judged, and never hides a known cell. Counts
are a reconciliation only (each known gold count is the sum of its own flags; where no cell is unknown the measured count
equals the gold count). Before the engine is asked, the gold is bound to what the stage uses: its library must be the one
the manifest names, the manifest's measurement period — parsed at full precision and offset (`parse_period`) — must be the
period `rt_a.gold` derived the populations for, and the value sets loaded must be the files the manifest identifies. A
measure whose gold is not bound is not evaluated. The per-patient answer is written to `measures/<measure>.rows.json`.

**Two layers, never blended: definition flags and attributed counts.** A population definition in CQL
(`define "Numerator": ...`) is evaluated on its own for each patient and is true whenever its expression is true. In
all five derived measures the `Denominator` definition is literally `"Initial Population"`, and no `Numerator`,
`Denominator Exclusions` or `Denominator Exceptions` definition conditions on membership in another population. FHIR
CQM attribution — a numerator counts only for a patient in the denominator, exclusions only inside it, exceptions only
for denominator members outside the numerator — is applied when the measure is SCORED. So `expected/gold/<tier>.json`
gives each patient each population's own flag (`per_patient`, summarised in `counts`) and, beside it, what a
MeasureReport would count (`attributed_counts`, `attributed_bounds`, and `attribution_differences`: the patients whose
numerator definition is true outside the initial population). The attribution rule is the one
`MeasureEvaluator._population_masks` applies (`fhir4ds/dqm/evaluator.py`; the repository note "DQM Population
Attribution"). Where an exclusion is not derived, the attributed count is `null` with its reason and
`attributed_bounds` gives the least and most it could be; a numerator's upper bound never contains a patient outside
the initial population. The runner makes two comparisons and keeps them apart: (a) the engine's per-patient
definition flags against the gold's flags; (b) the engine's scored counts (`fhir4ds.dqm.MeasureEvaluator` +
`summary_report`) against the gold's attributed counts, or inside its bounds. No public surface exposes scored
membership per patient; that comparison is a recorded follow-up.

**Five measures are declared, and the engine evaluates all five on this checkout.** `datasets/manifest.json`
carries, for CMS125, CMS50, CMS69, CMS130 and CMS124, the library, its sha256, the measurement period, the identity of
every value-set expansion, the include paths of its suite and every included library at every depth with the file it
was resolved from (and its sha256). The include paths are the ones the DQM conformance harness passes for the suite:
the measure's own CQL directory, and for us-core-2025 also the qi-core CQL directory (FHIRHelpers) and the vendored
shared libraries in `tests/data/cql/dqm-content-cms-2025/` (FHIRCommon, USCoreCommon, USCoreElements — see its README).
`evaluable` is true only when every include resolved over those paths and parsed with the public parser; the
manifest records where each one came from. CMS130 (colorectal cancer screening) is the tutorial measure.

On the tutorial tier the engine and the independently derived gold agree for all five measures, patient by patient.

**The quality stage verifies the published variants, not their description** (PR136-R02). It materialises the
committed (or prepared) `corrupted/` overlay onto the clean FHIR files with `rt_a.prepare.materialise_variant`,
hashes every resource of the result and requires that digest to equal both what the defects produce when applied
here and what `variant.json` (and the manifest) declares. It then checks that the overlay holds exactly the files
`variant.json` lists and exactly the files the defects change, that each differs from the clean file it replaces and
that nothing else is in the overlay; that the persisted `repair_log.json` names the clean digest, belongs to the tier
and carries exactly the inverse operation of each defect; that applying those repairs to the *published* overlay
restores the clean content; and that every required variant directory is present (`corrupted`, `repaired` and every
delivery of `scenarios/deliveries.json`). A missing overlay, repair log or delivery is a failed check; the checks
that depend on it do not run.

An intentionally alternate input is either a newly prepared manifest or a labelled exploratory run:
`--allow-unverified-identity` runs the stages, stamps `identity.exploratory: true` in `run_manifest.json`, and the
run is never a complete verification (its exit status is non-zero). Value-set files are recorded as the manifest
finds them in this checkout (the earlier manifest said every expansion was absent; they are present, with versions).

### Defect vocabulary (11)

`scenarios/defects.json`. The target is the k-th resource of a sorted, filtered list (no RNG); each defect names
the rule that must fire, the mutation, its impact on each measure when applied alone, the repair, and — since
PR136-R06 — the `source_predicate` that says whether a patient's own clean resources already show the issue (or
`source_predicate_reason` when the source cannot decide it). Targets never overlap, so every defect is visible in
the combined corrupted variant (a test runs them together).

**Two scenarios that were one are now two** (PR136-R06, [AMUX-352](#gold-controls-and-seeded-errors)):

- `quantity_unit_absent` is **display-unit absence** (`unit` removed, UCUM `code` kept: the quantity stays usable
  through its code, and a code-aware check accepts it); `quantity_usable_unit_absent` removes `unit` and `code`.
- `duplicate_event` is the **raw delivery collision** (same `resourceType` and `id`: a loader that upserts shows
  one resource); `duplicate_event_distinct_id` is the **semantic duplicate** (same content under its own id).

The two newer defects were added on 2026-12-24. `datasets/manifest.json` records, per tier, the defect ids its
corrupted variant was built with, and the runner verifies a tier on exactly those and says in the quality stage's
reason which vocabulary defects the tier does not carry. All three tiers were re-prepared on 2026-12-24 and carry
all 11 (tutorial, smoke100, scale1000), each prepared twice with identical digests.

**Which rules exist.** Three are product checks (`fhir4ds/piqi/reporting.py`): `observation-status`,
`encounter-period-order`, `duplicate-event`. The other six are **planned, with no product check yet (RT-C)**:
`quantity-unit-absent`, `referral-unresolved`, `codeable-concept-without-coding`, `code-system-mismatch`,
`code-version-unknown`, `resource-type-missing`. `rule_status` in `defects.json` and `defect_rules` in the
manifest say so rule by rule; a test fails when a rule is neither a product check nor listed as planned.

| Defect | Rule | Mutation |
|---|---|---|
| `observation_status_missing` | `observation-status` (product check) | remove `/status` |
| `encounter_period_invalid` | `encounter-period-order` (product check) | swap start and end |
| `quantity_unit_absent` | a Quantity without a display unit | remove `/valueQuantity/unit` (the UCUM `code` stays) |
| `quantity_usable_unit_absent` | a Quantity without any usable unit | remove `/valueQuantity/unit` and `/valueQuantity/code` |
| `duplicate_event` | `duplicate-event` (product check), raw delivery collision | duplicate the entry with the same id |
| `duplicate_event_distinct_id` | `duplicate-event` (product check), semantic duplicate | duplicate the entry under its own id (`…-rt-a-semantic-duplicate`) |
| `referral_unresolved` | an active referral with no consultant report | add a `ServiceRequest` (Synthea emits none) |
| `coding_missing` | a CodeableConcept with no coding | remove `/code/coding` |
| `system_mismatch` | a SNOMED CT code under another system | set the ICD-10-CM system |
| `version_mismatch` | a coding naming an unknown release | set a non-existent version |
| `resource_type_missing` | a required resource type absent | remove every `AllergyIntolerance` (no other defect touches that type) |

On the tutorial tier every impact is **none** (the initial populations are 0 before any defect), verified against
the value-set expansions. `repaired` restores the clean content digest and each repair maps to one defect id.
That proves the variant machinery is reversible; it does not show that a tool detects or repairs anything.

### Gold controls and seeded errors

Where a rule must fire is derived from what the seeded defects did. Where it must **not** fire — the negative
controls — is derived from the **patient's own clean resources** (PR136-R06): for every rule and every patient the
seed did not target, the rule's `source_predicate` counts natural instances of the same issue; the control is
`not detected` only when it finds none, and otherwise `unknown`, with the count and the reason. Rules whose issue
cannot be decided from the source (`duplicate-event`, `referral-unresolved`, `code-system-mismatch`,
`code-version-unknown`) have no predicate and their controls are always `unknown`. Nothing is relabelled from a
detector's output and no threshold is weakened.

On the tutorial tier this turns 10 of the 16 controls to `unknown`: two patients carry CodeableConcepts with no
coding of their own, one patient owns no `AllergyIntolerance` at all, and four rules have no predicate. Measured
before this change (AMUX-352, kept as measured in `scenarios/defects.json` under `related_cards`): 3 TP, 0 FP,
1 FN on the tutorial and smoke100 corrupted variants, and at scale1000 three negative controls counted as false
positives where the clean source held nine Quantities with neither `unit` nor `code`.

CMS125 and CMS50 populations and the facts are derived from the clean source and did not change: the two measures'
blocks digest `ceb49b57a11f…68af` (the same on both sides of the merge with the measure derivation), facts digest
`0c4dc68dfd7c…1dee8`. The remediation branch alone had `14222e9897cc…c9544e`: the same flags except two
mammography cells that the us-core Mammography expansion turned from unknown to false, and other note wording.

### Deliveries → RT-B scenarios

| Delivery variant | RT-B scenario |
|---|---|
| `delivery_1` | `first_delivery` |
| `delivery_2` (same rows, reversed order) | `repeat_delivery` |
| `delivery_retry` (`invalid/`, `retry/`) | `invalid_required_null` — refused for `claims.required-field-nulls`, retry accepted (the runner checks both through the CLI) |
| `delivery_out_of_order` (contract tables as CSV: version 5, then version 3) | `out_of_order` |
| `delivery_eligibility` (no `payer_transitions` row with `START_DATE` before 2012-01-01: 57 → 41 rows), `delivery_missing_table` (no `medications.csv`) | none yet: recorded as gaps in `scenarios/deliveries.json` |

### Gold populations on the tutorial tier

| Measure | Initial population | Denominator | Numerator | Why |
|---|---|---|---|---|
| CMS125 Breast Cancer Screening | 0 | 0 | 0 | age 42–74 **and** `Patient.sex = '248152002'`: all three patients are male (aged 30, 11, 13 at 2026-12-31). `Patient.sex` is the QI-Core `us-core-sex` extension, which Synthea does not write (it writes `us-core-birthsex`) |
| CMS50 Receipt of Specialist Report | 0 | 0 | 0 | needs a referral: a Synthea v4 export has no **top-level** `ServiceRequest` (it has 23 *contained* ones, without `code` or `authoredOn`, which cannot match) |

Both denominators are zero, as [RT-D found at 42 patients](#what-is-not-claimed). The engine agrees
(`fhir4ds.evaluate_measure` answers 0/0/0 for both). With the checkout's expansions, `qualifying_encounter` and `has_encounter_in_period` are decided `false` for the two
patients with a 2026 encounter; `mammography_in_window` stays `null` (no Mammography expansion in the checkout).
Denominator exclusions are `null`: CMS125's need the Hospice,
Palliative Care and Advanced Illness libraries and are not derived. The official CMS125 / CMS50 test cases stay
the correctness referee; synthetic tiers only show that a pipeline runs and answers what the sources say.

### Larger tiers (under the data root; not committed)

| Tier | Patients in the tier | CMS125 IP / DENOM / NUM | CMS50 IP / DENOM / NUM | Why |
|---|---|---|---|---|
| `smoke100` (104 generated, first 100 by sorted id) | 100 | 0 / 0 / 0 | 0 / 0 / 0 | CMS125: 48 patients are `gender = female` and 42 are 42–74, but none carries `us-core-sex`, so the measure's sex leg is false. CMS50: no top-level `ServiceRequest` (2,656 contained ones, none with `code` or `authoredOn`) |
| `scale1000` (1,155 generated, first 1,000) | 1,000 | 0 / 0 / 0 | 0 / 0 / 0 | same two reasons (511 female, 395 aged 42–74; 41,327 contained referrals) |

CMS125's numerator and both measures' denominator exclusions cannot be derived in this checkout (no Mammography
expansion; exclusion libraries not derived) and are `null`. **The synthetic tiers give no non-zero measure
coverage**: the measures read elements Synthea does not produce. The cohort was not tuned to change that; the
official test cases remain the referee. At this size Synthea also writes pharmacy claims whose period ends before
it starts (12 of 41,327 on `scale1000`), which the public claims conversion refuses (`claims.reversed-period`).

**CMS130 (colorectal cancer screening) is the tutorial measure**; CMS69 (BMI screening and follow-up) is the second
usable one. Both read plain FHIR fields Synthea writes, and both are derived from the sources with every official
case agreeing on the definition flags (`tests/test_rt_a_uscore_measures.py`). The numbers below are definition flags;
the attributed numerator is lower wherever the definition is true outside the initial population:

| Tier | CMS69 IP / DENOM / NUM | CMS130 IP / DENOM / NUM | CMS124 IP / DEN / NUM |
|---|---|---|---|
| `tutorial` | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |
| `smoke100` | 41 / 41 / 12 (a report counts at most 3) | 18 / 18 / 12 (at most 10) | 0 / 0 / 0 |
| `scale1000` | 423 / 423 / 125 (at most 30) | 193 / 193 / 106 (at most 76) | 0 / 0 / 0 |

Why CMS69: its window is the measurement period itself, so nothing depends on history older than the generator's
three years; its initial population is the largest; and its numerator is decided rather than unknown. Its numerator is
thin for a reason in the sources: Synthea writes no top-level referral or follow-up order, so every patient with a
high or low BMI fails the follow-up leg and only patients with a normal BMI (18.5 to under 25) satisfy the Numerator
definition; nine of them have no qualifying encounter, so a report counts 3 of the 12 (CMS130: 2 of 12). CMS130's
numerator is colonoscopy only (the other four tests are never generated), and its nine-year look-back is truncated
by the three years of history. CMS124 needs `us-core-sex`, so it is 0. Denominator exclusions are `null`
everywhere: Hospice and Palliative Care are library calls not derived.

The three tiers are **disjoint populations**: the same seed at `-p 100` shares 0 of 42 patients (id, birth date,
gender) with the `-p 40` run behind the tutorial slice, so the tutorial tier keeps its own pin and no tier can be
derived from another.

### Enrichment variants

`scenarios/enrichment_policies.json` defines `enrichment_off`, `enrichment_on` and `enrichment_candidate_only`; their
policies are validated by the public `fhir4ds.enrichment.validate_policy`, and `vocabulary_systems` in the same file
gives each policy system its FHIR URI (a policy cannot carry it). **A run needs medterm4ds 0.0.18+ (unpublished) with
`services/enrichment.py` and a terminology database**; without them the stage is `unavailable` with the reason. That is
the case in this checkout, so the run path has still never executed against the real service; its checks are proven by
`tests/test_pr136_enrichment.py` with a stub behind the stage's own command-runner seam (nothing is skipped).

What the stage does when the service is there (PR136-R04):

- it runs the **public command**, `python -m fhir4ds.cli enrich run` (`fhir4ds.enrichment.cli` only defines the
  sub-command and has no entry point: `python -m fhir4ds.enrichment.cli run` exits 0 and writes nothing);
- it records the service's version and source, read in a subprocess under the same environment (the caller's
  `PYTHONPATH` is kept after this checkout's path, so an authorized local terminology output stays visible);
- `enrichment_off` is the unchanged source and invokes nothing;
- each other variant runs into a fresh private directory: one that already exists is refused, never read; every
  artifact of a run (`enriched.ndjson`, `enrichment_run.json`, `conceptmap.json`, `findings.json`) must be present and
  newer than the call;
- the OUTPUT is checked resource by resource (`rt_a/enrichment.py`): one output per input in order; every original
  field and coding preserved, with additions allowed only as elements appended to a `coding` list; candidate-only adds
  nothing; `on` adds only codings that carry the enrichment provenance (`auto_enriched`, the terminology release and
  policy digest of this run, the source coding), whose relationship the catalogue admits as automatic for that
  vocabulary pair, at most `automatic_max_targets` per source coding, and as many as the run record says it applied.

Product defects found by this stage belong to their own cards (AMUX-347/348/349); this workflow reports them, it does
not work around them.

### What a contributor must run in a fresh checkout

The tutorial tier, RT-B and the RT-A preparation and runner tests run **without any submodule**. One thing does
not: `tests/test_rt_a_uscore_measures.py` derives CMS69, CMS130 and CMS124 against the official cases and value sets
of the us-core-2025 suite, so it needs `tests/data/dqm-content-cms-2025` (the CI job initialises it):

```bash
pip install -e ".[dev,measures]"
python -m pytest examples/reference-workflows          # ~2.5 min; no skip, no error
python run_reference_workflows.py --tier tutorial --out /tmp/rt-a
```

`git submodule update --init tests/data/dqm-content-cms-2025` is also needed for the **DQM conformance suites**
(`python3 conformance/scripts/run_all.py`: the measure test cases in `tests/data/dqm-content-cms-2025` and
`tests/data/dqm-content-qicore-2026`, which are gitlinks and empty after a plain clone). The measure libraries and
value sets under `tests/data/ecqm-content-qicore-2025` are an ordinary committed tree. Check what your checkout
actually has with `python -m rt_a.inventory`.

### Known limits

- **Regeneration is not day-stable.** Synthea's simulation end is the run date. The `dev42` cohort was generated
  without a clock argument; Synthea v4.0.0 does accept `-r YYYYMMDD` and `-e YYYYMMDD` (checked with `--help` on
  the pinned jar), so pinning is possible but would produce a different cohort than `dev42`. The committed
  digests are the authority. `rt_a.generate` keeps the clock unset until that is decided.
- **The seed-prefix property is false** (verified 2026-12-23): see "Larger tiers". `rt_a.generate` takes the
  generator's layout as `--dataset-root`; the tier files stay under the data root.
- Synthea's routine encounter types (`410620009` wellness, `185347001` ambulatory) are in **none** of the office-visit
  value sets, so a synthetic cohort needs many patients before CMS125 or CMS50 has any member.
- The workload stage's `fhir4ds workload assess` needs more address space than `scripts/capped.sh` allows on this
  machine for CMS125; it is recorded `unavailable` with the reason, not as a result.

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

- RT-B does not yet read RT-A's shared manifest. The tiers and gold are in this directory (`datasets/manifest.json`;
  the 100- and 1,000-patient tiers under the data root), but `rt_b` still takes `--dataset-root` and runs on the
  committed tutorial fixture by path (`rt_b/synthea.py::slice_cohort` is the seam); switching it is a path change
  that has not been made.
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
