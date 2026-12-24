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
| `fixtures/` | small slices of synthetic or public sample data |

## Invariants

1. **Public API only.** `tests/test_workflow.py::test_the_workflow_imports_no_private_name_and_no_product_internals` fails on a private import.
2. **Expected results are independent of the engine.** No expected value is read from converter output.
3. **Identity is explicit.** The crosswalk is an identifier equality; matcher output is scored against it, never merged into it.
4. **Content and provenance are digested separately.** A repeat delivery legitimately changes bytes (it appends a provenance block) and must not change content.
5. **A refusal must be for its declared reason.** An exit code alone can be produced by a file lock.
6. **A report that cannot be read is a failure**, not an empty findings list.
7. **The sandbox is the only BCDA environment this code names.**
8. **One product copy.** The spawned `fhir4ds` command must import the same package as the tests (`run.assert_same_product`).
9. **Exit codes survive the invocation form.** `fhir4ds.cli.main.main` returns its code; the fallback wraps it in `sys.exit`.
10. **The reference cohort's normalizations live in its SQL, never in the product.** A charge that states no end (Synthea's `1970-01-01` placeholder, or a `TODATE` that precedes `FROMDATE`) is read as an open end in one place, `sql/synthea_v4_claims.sql` view `synthea_charge_end`; the count is derived independently by `rt_b/derive_expected.py` (`claims_with_reversed_period`, `claims_with_open_period`). The product's converter still refuses a reversed period on a real feed (FHIR4-186, owner ruling 2026-12-24).

## How to check

`python -m pytest examples/reference-workflows` (about one minute; see the README for the environment).
