---
id: enrichment
title: Terminology Enrichment
sidebar_label: Terminology enrichment
description: "Validate the codings of FHIR resources through medterm4ds with fhir4ds enrich: run, compare and measure, with provenance on every appended coding."
---

# Terminology Enrichment

`fhir4ds enrich` validates the codings of FHIR resources with
[medterm4ds](https://github.com/fhir4ds/medterm4ds) and, only where the mapping
relationship justifies it, appends a normalized coding with full provenance.
The source coding is never modified; everything that is not automatic becomes
a finding a person can review.

```bash
pip install 'fhir4ds-v2[terminology]'      # medterm4ds >=0.0.18,<0.0.19
```

## 1. Run

```bash
fhir4ds enrich run --input resources.ndjson --terminology-db terminology.duckdb \
        --out enriched/ [--paths paths.json] [--policy policy.json] [--no-normalize-formats]
```

The input is NDJSON or a JSON Bundle. The run collects the codings under a
bounded catalogue of locations, normalises the lookup spelling (`E119` is asked
as `E11.9`; the coding on the resource is unchanged), and asks medterm4ds once
per distinct key.

| Outcome | Resource | Record |
|---------|----------|--------|
| `auto_enriched` | one coding appended per target | applied |
| `candidate` | nothing | finding with the proposed targets |
| `unresolved`, `invalid_code`, `inactive` | nothing | finding |
| `validated` | nothing | counter |

An appended coding carries the terminology-enrichment extension
(`https://fhir4ds.com/fhir/StructureDefinition/terminology-enrichment`) with
the outcome, contract version, terminology release, policy digest, relationship
and provenance steps. Every answer is validated before anything is written; a
malformed answer anywhere leaves every resource byte-identical.

`enriched/` holds `enriched.ndjson`, `enrichment_run.json` (one entry per
source coding), `conceptmap.json` (a FHIR R4 ConceptMap of the applied mappings)
and `findings.json`. Files are `0600` in a `0700` directory. Running the same
enrichment twice adds nothing.

## 2. Compare and measure

```bash
fhir4ds enrich compare before/enrichment_run.json after/enrichment_run.json --out report.json
fhir4ds enrich measure run/enrichment_run.json expectations.json --out score.json
```

`compare` reports change counts per vocabulary pair, with the release and
policy difference stated. `measure` scores a run against a gold set:
`outcome_agreement` is the share of distinct expectation keys whose expected
outcome was returned; `outcome_agreement_occurrences` is the per-occurrence
ratio.

## 3. Inside a claims conversion

```bash
fhir4ds claims convert mapping.json --out ndjson/ --enrich --terminology-db terminology.duckdb
```

The findings join `conversion_report.json` at MEDIUM; an unresolvable code
never fails a feed.

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | The run completed. |
| `1` | A contract failure, or medterm4ds / its enrichment service is not installed. |
| `2` | Invalid input: a missing input, a path that is not a terminology database, a malformed policy, an output that is also an input, a malformed NDJSON line. Nothing is published. |

## Python API and tutorial

[`fhir4ds.enrichment`](/docs/api-reference/enrichment/): `open_terminology_engine`,
`MedtermEnricher`, `enrich_resources`, `apply_enrichment`, `measure`,
`compare_runs`, `build_concept_map`. The
[terminology enrichment](https://github.com/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/terminology-enrichment.ipynb)
tutorial states each promise, then runs the real `enrich run` on a synthetic
terminology database.
