# fhir4ds.enrichment — architecture

Part of [fhir4ds](../../AGENTS.md). See the [package rules](../../fhir4ds/enrichment/AGENTS.md).

## Purpose

The fhir4ds consumer of the medterm4ds terminology-enrichment contract (AMUX-315): it
collects every coding of a FHIR resource set, asks the terminology engine
(`enrich_codes`) for an equivalent target coding, validates the whole answer, and appends
only the automatic ones as provenance-carrying codings. The package holds no clinical
logic: every answer comes from the engine, and this package never maps, resolves or ranks
codes itself.

## Module map

| Module | Responsibility | Key symbols |
|---|---|---|
| `contract.py` | The boundary: validates a wire payload, refuses an unknown `contract_version`, mirrors the closed outcome set | `parse_result`, `EnrichedCoding`, `EnrichedTarget`, `EnrichmentContractError`, `OUTCOMES`, `AUTOMATIC_OUTCOME` |
| `collect.py` | Where codings live and how they are gathered | `collect_codings`, `concept_at`, `CodingRef`, `CODING_PATHS` |
| `normalize.py` | The lookup spelling of a code and the validated policy | `lookup_code`, `normalize_icd10cm`, `policy_from_dict`, `PolicyError`, `NORMALIZERS` |
| `service.py` | The `Enricher` protocol, the one medterm4ds implementation, and the strategy engine; medterm4ds is imported lazily | `Enricher`, `MedtermEnricher`, `open_terminology_engine`, `enrich_tuples`, `EnrichmentUnavailable` |
| `apply.py` | The safety-critical part: plan every coding first, then append | `apply_enrichment`, `enrich_resources`, `DEFAULT_AUTOMATIC_RELATIONSHIPS`, `DEFAULT_REFUSED_VERIFICATIONS` |
| `strategies.py` | Search and hierarchy strategies beyond the identifier path; they add candidates, never codings | `run_strategies`, `specs_by_source`, `StrategySpec`, `StrategyEngine` |
| `records.py` | The run record and one entry per source coding | `EnrichmentRun`, `EnrichmentEntry`, `entry_from` |
| `provenance.py` | The appended Coding: autocoding and enrichment extensions | `build_enriched_coding`, `build_enrichment_extension`, `has_enrichment`, `enrichment_identity` |
| `concept_map.py` | The run as a FHIR ConceptMap | `build_concept_map`, `release_verification_extension` |
| `findings.py` | Run entries as claims-report and PIQI findings | `to_claims_findings`, `to_piqi_findings`, `neutral_findings` |
| `compare.py` | Two runs classified entry by entry | `compare_runs` |
| `precision.py` | A run scored against a reviewed gold set (named `measure.py` until 0.0.31; a submodule called `measure` shadowed the exported function of the same name) | `measure` |
| `publish.py` | Private, coherent publication of the run files | `publish_files`, `refuse_aliases` |
| `cli.py` | `fhir4ds enrich run|compare|measure` and the Bundle-or-NDJSON reader | `configure_parser`, `run` |

## Invariants

- The source coding is never changed, reordered or removed; format normalisation derives
  the lookup spelling only, and both the entry and the provenance record it.
- Every answer is validated before anything is written: a missing, duplicated or
  unrequested answer, two releases or two policy digests in one batch, or a refused
  release-verification state is an `EnrichmentContractError` that applies nothing.
- An appended coding is keyed by `(system, code, terminology release, policy digest)`
  within its CodeableConcept, so a re-run is idempotent.
- A strategy never changes a contract outcome and never adds a coding.
- `import fhir4ds` imports neither medterm4ds nor this package's modules (`__init__` is
  lazy). Findings are MEDIUM/LOW in the claims report; HIGH aborts the claims CLI.
