---
id: enrichment-api
title: enrichment
sidebar_label: enrichment
description: "API reference for fhir4ds.enrichment: validate codings through medterm4ds, append a normalized coding only for an automatic answer, and turn everything else into a finding."
---

# `fhir4ds.enrichment`

`fhir4ds.enrichment` validates the codings of FHIR resources through
[medterm4ds](https://github.com/fhir4ds/medterm4ds). A source coding is never
modified. A normalized coding is appended **only** for an `auto_enriched`
answer, with provenance; every other outcome becomes a reviewable finding.
The clinical answers come from medterm4ds (`medterm4ds.services.enrichment`),
imported lazily, so `import fhir4ds` does not import it.

```bash
pip install 'fhir4ds-v2[terminology]'   # medterm4ds >=0.0.18,<0.0.19
```

## 1. At a Glance

```python
from fhir4ds.enrichment import (
    open_terminology_engine,   # terminology .duckdb file -> engine (read-only)
    MedtermEnricher,           # engine -> the Enricher fhir4ds asks
    enrich_resources,          # resources + enricher -> EnrichmentRun (in place)
    apply_enrichment,          # already-validated answers -> EnrichmentRun
    parse_result,              # one medterm4ds EnrichmentResult dict -> EnrichedCoding
    compare_runs,              # two run records -> change counts
    measure,                   # a run against a gold set -> precision and coverage
    build_concept_map,         # a run -> FHIR R4 ConceptMap
    to_claims_findings, to_piqi_findings,
)
```

## 2. Functions

| Function | Returns | Purpose |
|----------|---------|---------|
| `open_terminology_engine(db_path)` | engine | Open a medterm4ds terminology database read-only. A missing path or a file that is not a terminology database raises a typed error naming the path. |
| `MedtermEnricher(engine, *, policy=None)` | `Enricher` | `enrich_codes` from medterm4ds over an open engine, under a policy. |
| `enrich_resources(resources, enricher, *, paths=<default catalogue>, normalize_formats=True, automatic_relationships=frozenset({'equivalent'}), policy_data=None, strategy_engine=None, refused_verifications=frozenset({'manifest_mismatch'}))` | `EnrichmentRun` | Collect the codings under `paths`, ask once per distinct lookup key, validate every answer, apply, and return the run record. |
| `apply_enrichment(resources, results, *, paths=..., normalize_formats=False, automatic_relationships=frozenset({'equivalent'}), refused_verifications=frozenset({'manifest_mismatch'}))` | `EnrichmentRun` | Apply already-validated answers in place. Refuses a batch that answers a coding twice or not at all, mixes releases or policies, or (by default) carries a `manifest_mismatch` release verification. On any refusal every resource stays byte-identical. |
| `parse_result(data)` | `EnrichedCoding` | Validate one `EnrichmentResult.to_dict()` payload; a malformed payload raises `EnrichmentContractError`. |
| `measure(run, expectations)` | `dict` | Precision and coverage of a run against a gold set. `outcome_agreement` counts distinct expectation keys; the per-occurrence ratio is `outcome_agreement_occurrences`. |
| `compare_runs(before, after)` | `dict` | Change counts per vocabulary pair, with the release and policy difference stated. |
| `build_concept_map(run, *, id_='terminology-enrichment', url='urn:fhir4ds:ConceptMap:terminology-enrichment', status='draft')` | `dict` | One group per (source system, target system) pair; `version` is the terminology release. |
| `to_claims_findings(run, feed)` / `to_piqi_findings(run, feed, export_id)` | `list[Finding]` | The run's findings as `fhir4ds.claims.report.Finding` or `fhir4ds.piqi.reporting.Finding` objects. |

The default `paths` catalogue names the coding locations that are read:
`ExplanationOfBenefit` (`item[].productOrService`,
`diagnosis[].diagnosisCodeableConcept`, `procedure[].procedureCodeableConcept`),
`Condition.code`, `MedicationRequest.medicationCodeableConcept`,
`Medication.code`, `Observation.code`, `Procedure.code`, `Encounter.type[]`,
`AllergyIntolerance.code`, `Immunization.vaccineCode`.

## 3. Data classes

`EnrichmentRun` (`entries: tuple[EnrichmentEntry, ...]`,
`terminology_release`, `policy_digest`, `contract_version`,
`schema_version=1`, `release_verification='unverified'`);
`EnrichedCoding` (the typed answer for one source coding: `system`, `code`,
`declared_version`, `outcome`, `targets: tuple[EnrichedTarget, ...]`,
`findings`, `release_verification`); `EnrichmentTarget` (one proposed
normalized coding with its `relationship`, `fhir_equivalence` and
provenance); `EnrichmentEntry` (one source coding in the run record).

Outcomes: `auto_enriched` (one coding appended per target), `candidate`,
`unresolved`, `invalid_code`, `inactive` (findings), `validated` (a counter).

## 4. Errors

| Error | Raised when |
|-------|-------------|
| `EnrichmentContractError` | A payload is not a well-formed enrichment result this consumer understands. |
| `EnrichmentUnavailable` | medterm4ds, or its enrichment service, is not installed. |

## 5. Command line

`fhir4ds enrich run | compare | measure`; see the
[enrichment guide](/docs/user-guide/workflows/enrichment/).
