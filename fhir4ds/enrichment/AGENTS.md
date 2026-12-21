# fhir4ds.enrichment — working rules

The fhir4ds consumer of the medterm4ds enrichment contract (AMUX-315, chunk C5). Design:
`fhir4ds-private/docs/architecture/plans/FEATURE_TERMINOLOGY_ENRICHMENT_FHIR4DS.md`; parent:
`FEATURE_TERMINOLOGY_ENRICHMENT.md`.

## Where things are

- `contract.py` — the boundary: `parse_result` validates a wire payload, refuses an unknown
  `contract_version`, mirrors the closed outcome set.
- `collect.py` — `CODING_PATHS` (where codings live) and `collect_codings`.
- `service.py` — the `Enricher` protocol and the one medterm4ds implementation
  (`MedtermEnricher`), imported lazily.
- `provenance.py` — the appended Coding: autocoding extension + enrichment extension.
- `apply.py` — `apply_enrichment` / `enrich_resources`: the safety-critical part.
- `normalize.py` — `lookup_code` (the ICD-10-CM decimal), the `NORMALIZERS` registry and
  `policy_from_dict`.
- `records.py`, `findings.py`, `concept_map.py`, `compare.py`, `measure.py`, `cli.py`.

## Rules to keep

- No clinical logic here: every answer comes from `enrich_codes`; this package never maps,
  resolves or ranks codes.
- Format normalisation derives the *lookup* spelling only (`normalize.lookup_code`): the
  source coding is never changed and the entry and provenance record `lookup_code`. Add a
  vocabulary to `NORMALIZERS` only when the engine measurably fails to join its spelling:
  NDC is absent because medterm4ds already normalises hyphenated NDCs.
- Authored codings are never modified, reordered or removed; only `auto_enriched` appends a
  coding; a target equal to its source or without a `system_uri` is never appended.
- Idempotency key of an appended coding: `(system, code, terminology release, policy digest)`.
  Codings that carry the enrichment extension are never re-submitted as source.
- Every answer is validated before anything is written; a missing or duplicated answer for a
  collected coding is `EnrichmentContractError` and applies nothing.
- An appended coding must satisfy `is_autocoded` (existing consumers key on it).
- `import fhir4ds` imports neither medterm4ds nor this package's modules (`__init__` is lazy).
- Findings are MEDIUM/LOW in the claims report (HIGH aborts the claims CLI).

## Traps

- The claims conversion writes `ExplanationOfBenefit`, not `ClaimResponse`.
- Engine spelling gap (measured): undotted ICD-10-CM (`E119`) is `unresolved`, hence the
  normaliser. A 4-4-2 NDC is normalised correctly by the engine (`0002-0821-01` becomes
  `00002082101`): do not fix it here.
- `test_enrichment_engine.py` imports medterm4ds, so it carries `pytest.mark.ml` and runs in
  a child process through `tests/conftest.py` (the FHIR4-103 isolation plugin). Never import
  medterm4ds at module level in another test here, and never `importorskip` it in-process:
  `test_ml_isolation_fhir4_103` asserts the shared pytest process never imported it (a PR
  CI run was red for exactly that).
- The full sweep collects both this conftest and `cql/tests/integration/conftest.py`: the
  plugin's option declaration is idempotent and its protocol hook tears down collectors when
  an ml module's items end. Keep both properties.
- Never run `black` or `ruff --fix` on `fhir4ds/claims/cli.py`: it is not black-formatted
  upstream and the whole file changes.
- `inactive` comes from a suppressed atom or a replaced code; an ambiguous NDC needs two
  different RxNorm codes carrying the same NDC attribute.
- The claims CLI runs under `umask 077` and its output directory does not exist until
  materialisation: create it before writing the enrichment artifacts.
- ConceptMap groups need the source named by its vocabulary: map the FHIR URI with
  `fhir_uri_to_system` first, otherwise the exporter prints `urn:medterm4ds:CodeSystem:…`.

## Tests

```
python3 -m pytest fhir4ds/enrichment/tests -q   # 53 run without medterm4ds; the engine and
                                                # CLI end-to-end tests skip until it is installed
```
