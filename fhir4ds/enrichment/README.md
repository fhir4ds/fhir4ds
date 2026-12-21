# fhir4ds.enrichment — terminology enrichment through medterm4ds

Validates the codings of FHIR resources with [medterm4ds](https://github.com/fhir4ds/medterm4ds)
and, only where the mapping relationship justifies it, adds a normalized coding with full
provenance. Source codings are never modified. Everything that is not automatic becomes a
finding a person can review. Card AMUX-315 (developer tooling opportunity 8).

```bash
pip install 'fhir4ds-v2[terminology]'      # medterm4ds 0.0.18+ once published

# clinical FHIR inputs (NDJSON or a Bundle)
fhir4ds enrich run --input resources.ndjson --terminology-db terminology.duckdb --out enriched/

# inside the claims conversion
fhir4ds claims convert mapping.json --out out/ --enrich --terminology-db terminology.duckdb

# two runs, or a run against hand-authored expectations
fhir4ds enrich compare before/enrichment_run.json after/enrichment_run.json --out report.json
fhir4ds enrich measure run/enrichment_run.json expectations.json
```

## What a run does

1. Collects the source codings under a bounded catalogue of locations (claims
   `ExplanationOfBenefit` items, diagnoses and procedures; `Condition.code`,
   `MedicationRequest.medicationCodeableConcept`, `Observation.code`, …).
2. Asks medterm4ds once per distinct `(system, code, declared version)`.
3. Per answer:

| Outcome | Resource | Record |
|---|---|---|
| `auto_enriched` | one coding appended per target | applied |
| `candidate` | nothing | finding with the proposed targets |
| `unresolved`, `invalid_code`, `inactive` | nothing | finding |
| `validated` | nothing | counter (a declared-version mismatch is a finding) |

The appended coding follows the autocoding convention (`is_autocoded` is true, so existing
consumers treat it as derived) and carries a second extension,
`https://fhir4ds.com/fhir/StructureDefinition/terminology-enrichment`, with the outcome,
the contract version, the terminology release, the policy digest, the relationship, the
source coding and the engine's provenance steps.

Running the same enrichment twice adds nothing. A different terminology release or policy
adds a second, distinguishable coding — that is how a terminology change becomes visible.

## Artifacts

`enrich run` writes `enriched.ndjson`, `enrichment_run.json` (the run record: one entry per
source coding), `conceptmap.json` (a FHIR R4 ConceptMap of the applied mappings, `version` =
the terminology release) and `findings.json`. The claims stage writes the run record and the
ConceptMap next to its NDJSON and adds the findings to `conversion_report.json` at MEDIUM or
LOW — an unresolvable code never fails a feed.

## Code formats and policy

Claims feeds spell ICD-10-CM without its decimal (`E119`). By default the engine is asked
for the vocabulary's own spelling (`E11.9`); the coding on the resource is never changed and
the normalised spelling is recorded as `lookup-code` in the provenance of anything added
(`--no-normalize-formats` turns this off). medterm4ds normalises hyphenated NDCs itself.

`--policy policy.json` (claims: `--enrich-policy`) sets what may be automatic, as data:

```json
{"catalogue": [{"source": "ICD10CM", "target": "SNOMEDCT_US", "mode": "candidates_only"}]}
```

The policy's digest is stamped on every result, so two runs can be compared by policy.

## Known limits (v0)

- **medterm4ds 0.0.18 is unpublished** (PR fhir4ds/medterm4ds#35). The integration imports
  `medterm4ds.services.enrichment` lazily and refuses with a clear error when it is absent;
  the tests that need it skip until a release carries it.
- **Other code formats are not normalised.** Only undotted ICD-10-CM is; a code in any
  other non-canonical spelling comes out `unresolved`. The source coding is never rewritten.
- **Cost grows with distinct codes.** Measured on the synthetic fixture: about 71 distinct
  unresolved codes per second (about 14 ms each), however many resources carry them.
- Ambiguous mappings are never automatic; candidates are recorded, never applied.
- Findings are adapted to the claims and PIQI report shapes; the workload-aware report
  (AMUX-308) is not on `dev` yet.
- Reference corpora for real precision and coverage numbers need pair-level licences; the
  `measure` command reports them for any expectation file you supply.
