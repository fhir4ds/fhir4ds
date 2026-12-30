# `examples/reference-workflows` — reference workflows

Demonstration and integration code for the Developer Tooling Reference Workflows plan. It calls the
public `fhir4ds` command line and API and changes no product module. It is not packaged: the wheel
contains `fhir4ds` only (`pyproject.toml`, `[tool.hatch.build.targets.wheel]`). Tests live beside the
code and run in their own CI job because `testpaths` is `["fhir4ds"]`.

## Layout

| Path | Responsibility |
|---|---|
| `rt_b/run.py` | runs delivery scenarios through the `fhir4ds claims` CLI in a subprocess; I/O only |
| `rt_b/scenarios.py` | the declarative scenarios and their SQL overlays |
| `rt_b/reconcile.py` | pure rules: expected current claim state, reconciliation table, patient and version isolation, digests |
| `rt_b/synthea.py` | registers Synthea v4 CSV as all-VARCHAR tables, installs and materializes the contract tables, slices a cohort |
| `rt_b/identity.py` | crosswalk by source identifier; seeded duplicates and gold labels (pure) |
| `rt_b/linkage.py` | runs the public matching and dedup evaluators and writes the Linkage output |
| `rt_b/desynpuf.py`, `rt_b/bcda.py` | the two independent CMS sources |
| `rt_b/derive_expected.py` | expected facts from the SOURCE files only |
| `rt_b/reference_run.py` | ingestion → linkage → snapshot, one entry point |
| `rt_c/quality.py` | local PIQI, feed-check, dedup reports, and independent patient/rule gold scoring |
| `rt_c/enrichment.py` | fixture mapping oracle, public enrichment CLI audit, and linked/local integrity evidence |
| `rt_c/workload.py` | workload extraction, assessment, measured population flags, independent gold, and correction replay |
| `rt_c/snapshot.py` | verifies the RT-B physical snapshot manifest before and after use |
| `sql/` | the documented normalizations from a source layout to the claims contract |
| `mappings/` | declarative claims mappings (contract 0.1) |
| `expected/` | facts and pinned headers, each with the rule that produced it |
| `expected/gold/<tier>.json` | RT-A: per tier the facts, the CMS125/CMS50 populations with their rules, the expected detections and the negative controls |
| `fixtures/` | small slices of synthetic or public sample data |
| `fixtures/synthea_v4_tutorial/variants/` | RT-A: the tutorial's committed variants as deltas — `corrupted` (the changed bundle files), `repaired` (the repair log), `delivery_*` (CSV), `enrichment_*` (policy) |
| `rt_a/crosswalk.py` | RT-A (pure): patient scope in sorted-id order, owned/orphan/shared partition, shared-entity closure, the three-source crosswalk |
| `rt_a/variants.py` | RT-A (pure): applies the declarative defects to the clean bundles and undoes them, each repair traceable to one defect id |
| `rt_a/gold.py` | RT-A (pure): expected facts and CMS125/CMS50 populations from the SOURCE files, three-valued (unknown is `null`, never `0`) |
| `rt_a/digest.py` | RT-A: byte, CSV-row and FHIR content digests (reusing `rt_b.reconcile`) |
| `rt_a/prepare.py` | RT-A: slice → closure → crosswalk → variants → gold → digests for one tier; deterministic |
| `rt_a/binding.py` | RT-A (pure): binds a tier to its manifest entry before any stage — source digests, patient count and id set, clean digest, gold digest, defect list, library sha256, value-set expansion digests; each `verified` / `mismatch` / `unverified` |
| `rt_a/enrichment.py` | RT-A (pure): checks one enrichment run's output — originals preserved, candidate-only adds nothing, `on` adds only provenanced, policy-admitted codings |
| `rt_a/schema.py` | RT-A: validates `datasets/manifest.json`, `datasets/inventory.json` and the gold files (no dependency) |
| `rt_a/inventory.py`, `rt_a/manifest.py` | RT-A: write the inventory from `git ls-tree` and the files, and the manifest from a prepared tier |
| `rt_a/generate.py` | RT-A, maintainer only, not collected by pytest: the pinned Synthea call, refusing any other jar |
| `scenarios/` | RT-A: declarative defects, deliveries (with the RT-B scenario each is the input of) and enrichment policies |
| `datasets/manifest.json`, `datasets/inventory.json` | RT-A: the shared contract between the workstreams — data, not code |
| `run_reference_workflows.py` | RT-A: runs the stages through public entry points and writes `run_manifest.json` and `summary.json` |

## Invariants

1. **Public API only.** `tests/test_workflow.py::test_the_workflow_imports_no_private_name_and_no_product_internals` fails on a private import.
   The same guard covers `rt_a` to `rt_e` and the runner, and `test_the_workflow_imports_no_test_support_module` fails on any `fhir4ds.*.tests.*` module (RT-C builds its own terminology fixture in `rt_c/terminology_fixture.py`; the one exception is the official conformance gate, which RT-D runs as a command).
2. **Expected results are independent of the engine.** No expected value is read from converter output.
3. **Identity is explicit.** The crosswalk is an identifier equality; matcher output is scored against it, never merged into it.
4. **Content and provenance are digested separately.** A repeat delivery legitimately changes bytes (it appends a provenance block) and must not change content.
5. **A refusal must be for its declared reason.** An exit code alone can be produced by a file lock.
6. **A report that cannot be read is a failure**, not an empty findings list.
7. **An unknown fact stays unknown.** An absent amount is `None` on both sides of a claim-version comparison (`rt_b/reconcile.py`), and an unknown age keeps a measure criterion `None` (`rt_a/gold.py`); neither is ever decided through a zero (ADR 0016).
7. **The sandbox is the only BCDA environment this code names.**
8. **One product copy.** The spawned `fhir4ds` command must import the same package as the tests (`run.assert_same_product`).
9. **Exit codes survive the invocation form.** `fhir4ds.cli.main.main` returns its code; the fallback wraps it in `sys.exit`.
10. **The reference cohort's normalizations live in its SQL, never in the product.** A charge that states no end (Synthea's `1970-01-01` placeholder, or a `TODATE` that precedes `FROMDATE`) is read as an open end in one place, `sql/synthea_v4_claims.sql` view `synthea_charge_end`; the count is derived independently by `rt_b/derive_expected.py` (`claims_with_reversed_period`, `claims_with_open_period`). The product's converter still refuses a reversed period on a real feed (FHIR4-186, owner ruling 2026-12-24).
11. **The reference cohort's normalizations live in its SQL, never in the product.** A charge that states no end (Synthea's `1970-01-01` placeholder, or a `TODATE` that precedes `FROMDATE`) is read as an open end in one place, `sql/synthea_v4_claims.sql` view `synthea_charge_end`; the count is derived independently by `rt_b/derive_expected.py` (`claims_with_reversed_period`, `claims_with_open_period`). The product's converter still refuses a reversed period on a real feed (FHIR4-186, owner ruling 2026-12-24).
12. **One verdict, two entry points.** `run.lifecycle_problems` is what `rt_b.run` and `rt_b.reference_run` both exit on: scenario checks and the NDJSON import gate. An import that could not be performed is `unavailable`, never equal.
13. **The first delivery is a dependency of every run.** `run_all` adds `first_delivery` to any `--scenario` subset; the import gate, the identity stage and the snapshot read `first_delivery/delivery-1/out`.
14. **A snapshot is published whole or not at all, and a failed check never removes the last verified one.** `reference_run.build_snapshot` stages beside the destination, validates inventory, digests and Linkage references (every `Linkage` has at least two items), then swaps by rename. Three cases. (a) The snapshot cannot be built or swapped: `SnapshotError`, the previous snapshot and its source bytes are as they were. (b) It is built but a check failed (scenario, import equality, identity stage): it is published with `verified: false`; the verified snapshot it replaces is kept as `.snapshot.previous` and named in `manifest.json` and `summary.json` (`previous_snapshot`) until a clean run removes it; a further unverified rerun replaces only the unverified snapshot. (c) A publish was interrupted between its two renames: `reference_run` restores the last good snapshot before it reads the lifecycle (`snapshot_restored`). The identity stage's output directory is rewritten for the current run, never reused. The previous run's `work/` is moved to `.work.previous` while a new one is produced and kept (reported as `previous_work`) when the new run fails a check.
15. **The published `Linkage.ndjson` speaks only about the dataset's own patients.** It holds the crosswalk rows; every item reference must resolve to a typed resource in the snapshot. The matcher's Linkages over seeded duplicates stay in `linkage.SEED_MATCHER_FILE` (test-only) and are scored, not published.
16. **Ambiguity is counted and refused.** A crosswalk link needs exactly one untyped beneficiary identifier and exactly one clinical Patient with that id (`identity.CROSSWALK_POLICY`); anything else is listed under `ambiguous` with no Linkage and fails the verdict.

RT-A (AMUX-334) adds four, on the same footing ([ADR 0016](../adr/0016-the-shared-manifest-is-data-and-expected-populations-come-from-the-source-files.md)):

10. **The manifest is data, not code.** Paths are relative; the data root is resolved at run time. Every value
    is measured or `null` with its reason; a count is never a stand-in for an unknown (`rt_a/schema.py`).
11. **Expected populations come from the source files.** `rt_a.gold` reads the tier's CSV and the generator's FHIR
    only; a measure engine's answer is compared to it, never copied from it.
12. **An unavailable stage is not a zero.** The runner records `unavailable` with the reason and leaves the count
    `null`; `failed` is reserved for a check that ran and did not hold.
13. **No random choice in the preparation.** A defect's target is the k-th resource of a sorted, filtered list;
    preparing a tier twice gives identical digests.
14. **A tier is bound to its declared identity before anything consumes it** (PR136-R01; `rt_a/binding.py`,
    `run_reference_workflows.run`). The manifest's source digests, patient count and id-set digest, clean digest,
    gold digest, defect list, library sha256 and value-set expansion digests are each compared with a value measured
    from the files. A `mismatch` refuses the tier; an `unverified` field (the manifest declares nothing) blocks it;
    neither is skipped. `--allow-unverified-identity` is a labelled exploratory mode, stamped into
    `run_manifest.json`, that can never be a complete verification. The sources are measured again after the stages.
15. **A published variant is verified on its files.** The quality stage materialises the corrupted overlay with
    `rt_a.prepare.materialise_variant` and compares the digest of the result with the defects applied here, with
    `variant.json` and with the manifest; it checks the overlay inventory, the persisted repair log (digest and
    operations) and the presence of every required variant. A missing one is a failed check (PR136-R02).
16. **A measure is compared patient by patient over the tier's own patients.** The scope comes from the loaded tier, not
    from the gold; the engine must answer one row per patient; every KNOWN per-patient flag is compared and an unknown
    cell is counted, never judged and never hiding a known cell; counts are a reconciliation. The gold is bound to the
    library, the manifest's period (full precision and offset) and the value-set files before the engine is asked
    (PR136-R03; `compare_patients`, `parse_period`).
17. **An enrichment run is the public command, into a fresh path, judged on its output.** The stage invokes
    `python -m fhir4ds.cli enrich run`; `off` invokes nothing; an existing output directory is refused; every artifact
    must be newer than the call; every original field and coding must be preserved and each added coding must be
    provenanced and admitted by the policy. The service's version and source are recorded (PR136-R04).
18. **Execution success is not complete acceptance.** Stages run in dependency order (`identity` implies
    `ingest`; `measures` needs a passed `quality` when one was requested; `workload` needs the `measures`
    database) and never on a failed or unavailable upstream. The aggregate `verdict` over the requested stages
    is `passed` (exit 0), `failed` (1) or `blocked` (2: a requested stage `unavailable`, an identity field
    unverified, or exploratory); `not_requested` stages do not count. Measures evaluate the committed,
    digest-verified gold only (PR136-R05; `unmet_prerequisites`, `aggregate_verdict`).
19. **A negative control comes from the source, not from the seed.** `rt_a.gold.detections` asserts `not detected`
    for a patient only when the rule's `source_predicate` finds no natural instance in the patient's own clean
    resources; otherwise the control is `unknown` with its reason. Each tier's manifest entry lists the defect ids
    its corrupted variant was built with; the runner verifies those and names the rest. An older gold file (no
    `negative_control_model`) is re-derived with the seed complement and the run says so (PR136-R06, AMUX-352).

20. **Definition flags and attributed counts are two layers.** A population's flag is the truth of its own CQL
    definition for a patient; FHIR CQM attribution is applied when the measure is scored. `rt_a.gold` records both
    (`counts` from `per_patient`, then `attributed_counts`, `attributed_bounds` and `attribution_differences`) and the
    runner compares the engine twice, separately: (a) per-patient definition flags against the gold flags;
    (b) scored counts from the public `fhir4ds.dqm.MeasureEvaluator.summary_report` against the gold's attributed
    counts or inside their bounds. Scored membership per patient is not public and is not compared.

## How to check

`python -m pytest examples/reference-workflows --ignore=examples/reference-workflows/rt_e` (about eight
minutes; RT-E's tests need a dbt environment and run in their own CI job; the README says which
tests need the fixture submodules).
