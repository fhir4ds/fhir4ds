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
- `strategies.py` — matching strategies beyond the identifier path (WP-69): `run_strategies`
  over a `StrategyEngine` (search and hierarchy), `specs_by_source`, `INDEX_COVERAGE`.
- `records.py`, `findings.py`, `concept_map.py`, `compare.py`, `measure.py`.
- `publish.py` — the private, coherent publication of the `enrich run` artifacts.
- `cli.py` — `run` / `compare` / `measure` and the Bundle-or-NDJSON input reader.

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
  The key's SCOPE is the containing CodeableConcept (`CodingRef.concept_path`), not the
  source coding: repeated source occurrences, or distinct sources in one concept whose
  answers share a target, append that target once, on behalf of the first occurrence.
  Codings that carry the enrichment extension are never re-submitted as source.
- Every answer is validated before anything is written (`apply._plan` builds every coding to
  add first): a missing, duplicated or unrequested answer, two releases, two policy digests
  or two release verification states in one batch, or an automatic target outside the
  automatic relationship set (default `{"equivalent"}`, a parameter) is
  `EnrichmentContractError` and applies nothing. A target without `system_uri` is recorded,
  never a coding, and is not an error.
- The producer's `release_verification` (`manifest_verified`/`manifest_mismatch`/
  `unverified`, AMUX-349) is preserved through the typed answer, the run record (replay
  via `EnrichmentRun.from_dict`) and the ConceptMap extension
  (`terminology-release-verification`). Absence on the wire means `unverified` (an older
  producer); a `manifest_mismatch` batch is refused before anything is written
  (`apply.refused_verifications`, default `{"manifest_mismatch"}`).
- Request identity is the normalised lookup key: `enrich_tuples` normalises, then
  deduplicates; keys with a `None` version sort through `normalize.nullable_sort_key`, never
  as raw tuples.
- An appended coding must satisfy `is_autocoded` (existing consumers key on it).
- `import fhir4ds` imports neither medterm4ds nor this package's modules (`__init__` is lazy).
- Findings are MEDIUM/LOW in the claims report (HIGH aborts the claims CLI).
- A strategy never changes a contract outcome and never adds a coding: it adds
  `candidates` and `strategy_outcomes` to the run entry. `apply: automatic` on a strategy is
  a `PolicyError` until a measurement supports it (design §11 D-5).
- Strategy outcomes are told apart: `found`, `not_found`, `not_indexed`, `unavailable`,
  `no_display`, `error`. "Not indexed" and "unavailable" are never reported as "no such
  concept".
- Ask the engine for index coverage and index version first (`SearchService.index_coverage`,
  `SearchResult.index_version`, medterm4ds PR #38); `strategies.INDEX_COVERAGE` is only the
  fallback for an older medterm4ds.
- `strategies` is a fhir4ds-side policy field: `policy_from_dict` strips it before building
  medterm4ds's policy, and fills a missing `target` with None (its entry takes it positionally).

## Traps

- The medterm4ds mapping is one-way by design (SNOMED CT → ICD-10-CM). For breadth in the
  other direction use the hierarchy strategy on the pair entry, or search.
- Lexical and semantic search read the *serving* index, not the engine passed in a test:
  search tests are not hermetic on the synthetic fixture (they skip without a local index).
- `strategy_outcomes` keys are `kind` or `kind->TARGET`; a strategy with `when: always` is
  skipped once an earlier one found candidates for the code.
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
- Policy parsing is strict (`normalize.validate_policy`): an unknown key is a misspelled
  safety knob and must fail naming the field, never fall back to defaults.
- `enrich run` publishes through `publish.publish_files` (stage, swap, restore on failure)
  under `umask 077`; `claims convert` stages `enrichment_run.json` and `conceptmap.json`
  through `_materialize_and_load(extra=...)`. Never write a managed artifact any other way.
- `claims convert --enrich-policy` without `--enrich` is refused, not ignored.
- ConceptMap groups need the source named by its vocabulary: map the FHIR URI with
  `fhir_uri_to_system` first, otherwise the exporter prints `urn:medterm4ds:CodeSystem:…`.

## Tests

```
python3 -m pytest fhir4ds/enrichment/tests -q   # 125 run without medterm4ds; the engine and
                                                # CLI end-to-end tests skip until it is installed
```

## v0.0.31 rules

- A lazily exported name (`measure`) must never be the name of a submodule: importing a
  submodule rebinds the package attribute. The module is `precision.py`; import it as
  `from . import precision` inside the CLI, never `from .measure import measure`.
- `publish_files` removes its staging directory by hand: a rollback that could not put
  every previous file back keeps it (it then holds the only copy) and says so on stderr.
  `rollback_publication` is shared with `claims`.
- `open_terminology_engine` raises `ValueError` naming the path for a missing file and
  for a file that is not a DuckDB database; the CLI maps a `duckdb.CatalogException` to
  "not a terminology database" by TYPE, never by matching the message.
