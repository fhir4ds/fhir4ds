# ADR 0016: the shared dataset manifest is data, and expected populations come from the source files

Date: 2026-12-23 · Status: accepted · Card: AMUX-334 (RT-A)

## Context

The Developer Tooling Reference Workflows plan (§3, §4) needs several workstreams (ingestion and identity,
quality, measures, workload, terminology enrichment) to run against the **same** synthetic cohorts and to be
judged by the **same** expected results. RT-B (ADR 0015) had already put a 3-patient slice and its expected
facts under `examples/reference-workflows/`. What was missing was one description of which cohort is which
tier, and expected measure populations that no engine had a hand in writing.

Two failure modes were in view. A manifest that carried an absolute path would work on one machine and
silently read something else on another. An expected population read back from the DQM engine would agree
with the engine by construction and could not detect that the engine is wrong.

## Decision

- `examples/reference-workflows/datasets/manifest.json` (format version 2 since 2026-12-24; it was version 1 at
  this decision's date) describes the generator, the tiers, the crosswalk, the variants and the measures. The bump
  was forced by the fields a runner needs to bind a tier to its declared identity before any stage runs
  (PR136-R01): each tier's `gold_digest` and its `defects` (the ids its corrupted variant was built with), and
  per measure the `file` and `expansion_sha256` of every value-set expansion. A version 1 file is refused with a
  message naming both versions; regenerate with `python -m rt_a.prepare` then `python -m rt_a.manifest`. It is **data, not code**: every path in it is relative to the
  repository root, the data root (`FHIR4DS_REFERENCE_DATA`) is resolved at run time by the runner, and nothing
  imports the manifest or reads a cohort's location from anything but its `location` kind.
- Every value in the manifest and the inventory is either measured or `null` with a reason. A tier that was
  not generated has `patient_count: null`, never `0`. `rt_a/schema.py` enforces this with no new dependency:
  a `null` without a reason beside it, a non-positive patient count, an absolute path, and a "present" dataset
  without digests are each refused.
- Expected populations for CMS125 and CMS50 are **derived from the source files** (the tier's raw CSV and the
  generator's own FHIR resources) by `rt_a.gold`, with the rule written next to each number. They are never read
  from DQM, converter or engine output; an engine's answer is compared to them. A criterion that depends on a
  value set the checkout does not carry makes the dependent count `null` with the patients and the reason.
- Three-valued logic keeps decided cases decided: with no `ServiceRequest` in the cohort the referral leg of
  CMS50 is false whatever the value sets say (the export has no top-level `ServiceRequest`; its contained ones carry no `code` or `authoredOn`), so the tutorial's initial population is a decided `0`, not unknown.
- A zero denominator is an acceptable tutorial result and is stated with its derivation. The official CMS125 and
  CMS50 test cases remain the correctness referee for the measures themselves.
- Defects, deliveries and enrichment policies are declarative files under `scenarios/`. A defect's target is the
  k-th resource of a sorted, filtered list; there is no random choice anywhere in the preparation, so running it
  twice gives identical digests (a test runs it twice).

## Consequences

- RT-B, RT-C, RT-D and RT-E change a path, not a pipeline: the runner locates a tier through the manifest.
- Committed variant fixtures are deltas (the files a defect changed, the repair log), which keeps the tutorial
  tier at about 1.7 MB. `rt_a.prepare.materialise_variant` overlays a delta on the clean tier.
- `tests/data/ecqm-content-qicore-2025` is an ordinary committed tree at this HEAD, so the measure libraries
  are in a fresh checkout; the two `dqm-content-*` fixture paths are gitlinks and are empty until initialised.
  The inventory reads the tree's own mode (`git ls-tree`) rather than `.gitmodules`, which lists all three.
- The prepared `repaired` variant proves that the variant machinery is reversible and traceable to one defect
  id. It does not show that any tool detects or repairs a defect; that is scored by the other workstreams
  against `expected/gold`.
- The reference `dev42` cohort was generated without Synthea's `-r`/`-e` clock arguments (its metadata records
  the run date as reference time). Regenerating on another day does not reproduce it; the committed digests are
  the authority. Whether to pin the clock for the larger tiers is an open owner decision.
- The workload and enrichment stages record `unavailable` with the reason when their tool or a terminology
  database is absent, or when a sandbox's address-space ceiling stops an allocation. An unavailable stage never
  contributes a zero.
