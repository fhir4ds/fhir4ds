# fhir4ds.enrichment — terminology enrichment through medterm4ds

Validates the codings of FHIR resources with [medterm4ds](https://github.com/fhir4ds/medterm4ds)
and, only where the mapping relationship justifies it, adds a normalized coding with full
provenance. Source codings are never modified. Everything that is not automatic becomes a
finding a person can review. Card AMUX-315 (developer tooling opportunity 8).

```bash
pip install 'fhir4ds-v2[terminology]'      # medterm4ds >=0.0.18,<0.0.19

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
2. Normalises the lookup spelling, then asks medterm4ds once per distinct
   `(system, lookup code, declared version)`: `E119` and `E11.9` are one question, and each
   entry keeps the code as its source wrote it.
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

Every answer is validated before anything is written: the batch must answer each collected
coding exactly once and nothing else, carry one terminology release, one policy digest and
one release verification state, name a known relationship and a FHIR equivalence that means
the same thing, and an automatic answer must relate to each target as `equivalent` (the v0
policy; the set is a parameter of `apply_enrichment`) with provenance and an absolute
`system_uri`. A malformed answer anywhere leaves every resource byte-identical.

The release label travels with its verification state (`manifest_verified`,
`manifest_mismatch`, `unverified`; an older answer without the field reads as `unverified`):
it is preserved on the typed answer, the run record and the ConceptMap (a
`terminology-release-verification` extension next to `version`). A batch whose release the
producer's manifest contradicts (`manifest_mismatch`) is refused before anything is
written — the appended codings' provenance would record a known-wrong release; pass
`refused_verifications` to `apply_enrichment` where policy requires otherwise.

Running the same enrichment twice adds nothing. A different terminology release or policy
adds a second, distinguishable coding — that is how a terminology change becomes visible.

## Artifacts

`enrich run` writes `enriched.ndjson`, `enrichment_run.json` (the run record: one entry per
source coding, with the release verification state), `conceptmap.json` (a FHIR R4 ConceptMap
of the applied mappings, `version` = the terminology release, plus the
`terminology-release-verification` extension) and `findings.json`. The claims stage writes
the run record and the ConceptMap next to its NDJSON and adds the findings to
`conversion_report.json` at MEDIUM or LOW — an unresolvable code never fails a feed.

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

The parser is strict: an unknown key (a misspelled `automatic_max_target` included), an
unknown catalogue row key, an invalid cap, an unsupported mode or resolve mode, an unknown
relationship, or two rows for one `(source, target)` pair is an error naming the field,
raised before the terminology database is opened, so no output is produced.

## Publication and privacy

`enrich run` writes its four files as one set: staged in the output directory, then swapped
in together, with the previous set restored if any step fails. Only the managed names are
replaced; the output directory may not be an input or hold one under a managed name. Every
output is private whatever the caller's umask — directory `0700`, files `0600`, including
`compare --out` and `measure --out` — because the artifacts carry patient-linked evidence.
The input is one JSON document (a Bundle, or a single resource; pretty-printed or minified)
or NDJSON, one resource per non-blank line; the whole file is parsed before anything is
written, so a malformed line late in the file publishes nothing.

The claims conversion publishes `enrichment_run.json` and `conceptmap.json` with its
resources and report: staged, backed up, committed and rolled back together, and removed
by a later plain conversion. `--terminology-db` and `--enrich-policy` may not be an output
destination.

## Precision and coverage

`enrich measure` scores a run against `{"<system>|<code>": {"outcome": ..., "version": ...,
"targets": [["source", "code"], ...]}}` (a single expected target may be given as
`"target": ["source", "code"]`). Per vocabulary pair and at two granularities — `unique`
(one unit per `(system, code, version)`) and `occurrences` (one per collected coding):

- `tp`: automatic, expected automatic, target **set** equal to the expected set;
- `fp`: automatic for a gold code but not a `tp` (not expected automatic, wrong target,
  extra unsupported targets);
- `fn`: expected automatic, anything else delivered, including nothing;
- `unreviewed`: automatic for a code absent from the gold set — reported, never correct;
- `precision` = `tp / (tp + fp)`, `coverage` = `tp / (tp + fn)`, `null` on a zero
  denominator; `outcome_agreement` = the share of **distinct gold keys** whose expected
  outcome was returned by at least one occurrence (never above 1.0, duplicates included);
  `outcome_agreement_occurrences` = the same judgement per run entry matched to gold,
  reported separately so occurrence-level behaviour stays visible.

`enrich compare` classifies every occurrence; a coding whose occurrences disagree within
one run is counted under `conflicting`, never silently collapsed.

## Matching strategies beyond the identifier path

The identifier step resolves codes by spelling, shared concept, crosswalk or NDC attribute.
A catalogue entry may name further strategies, tried in order for the codes left unsettled:

```json
{"catalogue": [
  {"source": "ICD10CM", "target": "SNOMEDCT_US", "strategies": [
    {"kind": "search", "mode": "semantic", "min_match_grade": "certain", "max_candidates": 3},
    {"kind": "umls_hierarchy"}]},
  {"source": "SNOMEDCT_US", "strategies": [{"kind": "umls_hierarchy", "directions": ["ancestors"], "max_depth": 2}]}
]}
```

- `search` (default `unresolved`: only codes the identifier path could not settle) asks the
  engine's name search restricted to the target vocabulary, using the coding's own display.
  `semantic` is the default mode; `hybrid` and `lexical` are alternatives. Only hits at or
  above `min_match_grade` are kept.
- `umls_hierarchy` (default `always`) walks the UMLS hierarchy. On a pair entry it starts
  from the code's equivalent in the target vocabulary (broader and narrower codes on the
  other side of a one-way mapping); on a target-less entry, in the code's own vocabulary.

What a strategy finds is a **candidate** for review, written to `candidates` on the run
entry with its strategy, match grade, score, depth and index version; nothing is applied.
`apply: automatic` is refused until a measurement supports it. Each strategy reports one
outcome per code — `found`, `not_found`, `not_indexed` (the vocabulary is outside the search
index; never "no such concept"), `unavailable` (the mode's model or index is not installed
here), `no_display`, or `error` — summarised under `counters.by_strategy`. Candidates
become `terminology.candidate` findings; a failing call becomes `terminology.search-error`.

Measured on 2026-12-21 (design §2, §10): semantic search finds the shared-concept code first
in 54–78% of cases across SNOMED CT ↔ ICD-10-CM and RxNorm → SNOMED CT (lexical 38–72%); a
top-1 `certain` hit is right 80.4% of the time — hence candidates only.

## Known limits (v0)

- **medterm4ds 0.0.18 is on PyPI** (2026-12-28); the integration was verified from the local wheel on
  2026-12-27 and re-verified from the published wheel on 2026-12-28 (same sha256). The integration imports `medterm4ds.services.enrichment` lazily and
  refuses with a clear error when it is absent; the tests that need it skip until the extra
  is installed. On Python 3.11 the `[ner]` extra carries `pyarrow<26`, because medterm4ds
  0.0.18 holds NumPy below 2 there and pyarrow 26 needs NumPy 2 (measured; see `pyproject.toml`).
  Install every extra you want in ONE `pip install` command: a later `pip install
  "fhir4ds-v2[measures]"` or `pip install pandas` upgrades NumPy past that bound and breaks
  the NER runtime (`pip check` reports thinc's requirement).
- **The consumer is stale against medterm4ds 0.0.18 (a fhir4ds defect, not an open question).**
  medterm4ds removed the finding `declared_version_differs` on purpose (its commit `57ebd2c`,
  2026-12-26: a declared version is not compared and raises no finding; it rides on the input
  for the consumer). `neutral_findings` still reports `terminology.version-mismatch` only when
  an answer carries that finding, so that branch is dead, and
  `test_enrichment_engine.py::test_a_declared_version_mismatch_is_a_finding_never_a_substitution`
  asserts removed behaviour and fails wherever medterm4ds >= 0.0.18 is installed. It is left
  red on purpose until the decision is taken: compare the declared version in fhir4ds, or drop
  the finding.
- **Other code formats are not normalised.** Only undotted ICD-10-CM is; a code in any
  other non-canonical spelling comes out `unresolved`. The source coding is never rewritten.
- **Cost grows with distinct codes.** Measured on the synthetic fixture: about 71 distinct
  unresolved codes per second (about 14 ms each), however many resources carry them.
- Ambiguous mappings are never automatic; candidates are recorded, never applied.
- Findings are adapted to the claims and PIQI report shapes; the workload-aware report
  (AMUX-308) is not on `dev` yet.
- Reference corpora for real precision and coverage numbers need pair-level licences; the
  `measure` command reports them for any expectation file you supply.
