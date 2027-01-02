# fhir4ds.dedup — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

fhir4ds/dedup implements deterministic, idempotent temporal deduplication of FHIR resources (AMUX-142, extended by AMUX-145 and AMUX-150). It normalizes resources into per-record dedup records, partitions them on exact axes (Stage 1), escalates ambiguous partitions through temporal windowing and a tiered code-fallback cascade (Stage 2), and collapses each cluster to one survivor resource with a full audit trail, N-way Linkage resources, and a tier-3 curation queue for anything unresolved. A separate strategy pass deduplicates Encounter resources with an additive-corroboration scoring model and a veto constraint (CR-003). The golden-corpus evaluation harness gates the whole pipeline: precision must be exactly 1.0 — any false merge is a failure.

## Module map

### fhir4ds/dedup/

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | Package exports (referenced by many notes as the re-export hub) | re-exports of most public symbols below |
| `_conn.py` | INV-8 closed-connection guard: actionable fhir4ds-namespaced errors instead of raw DuckDB messages | `require_open_connection` |
| `temporal.py` | Pure temporal normalization: primary temporal field per type → `NormalizedDate` with precision signature, authored-local date, UTC bounds; period overlap primitives | `Signature`, `NormalizedDate`, `DEFAULT_TZ`, `normalize_temporal`, `secondary_timestamp`, `period_overlap`, `overlap_fraction` |
| `category.py` | Deterministic VITAL / LAB / OTHER classification of Observations against a vendored US Core vital-signs LOINC set | `Category`, `US_CORE_VITAL_LOINC`, `categorize` |
| `codes.py` | Code-system canonicalization (OID aliases, SNOMED module folding, UMLS mnemonics); set-based `(system, code)` keys | `normalize_code`, `normalize_codes`, `medication_code_keys`, `_CODE_RESOURCE_TYPES`, `_CODE_FIELD_BY_TYPE` |
| `values.py` | Deterministic value partition key; a Quantity is keyed at scale 8 with its comparator in the canonical unit (the CQL engine's own Decimal rule, through `quantityConvert`), a CodeableConcept on its `(system, code)` set; conservative fallback keys that never cause a false merge | `normalize_value`, `CANONICAL_UNITS` |
| `lexical.py` | Tier-2 conservative lexical normalization of display texts; any-intersection text-set compatibility | `normalize_lexical_text`, `tier2_text_set`, `tier2_provenance`, `raw_code_texts`, `UCUM_DISPLAY_ALIASES`, `UCUM_ALIAS_TABLE_VERSION` |
| `concept_index.py` | Versioned display index of four vocabularies (LOINC, SNOMED, RxNorm, CVX) with deterministic hybrid BM25 + trigram-Dice resolution | `ConceptIndex`, `Resolution`, `default_concept_index`, `HYBRID_MIN_SCORE`, `HYBRID_MIN_MARGIN` |
| `medication.py` | Bounded same-corpus resolver for `medicationReference` (contained fragment first, then corpus index) | `MedicationIndex`, `LazyMedicationIndex`, `resolve_medication_reference` |
| `pipeline.py` | Core two-stage pipeline: `DedupRecord` building, Stage-1 exact-axis partitioning with union-find, Stage-2 temporal escalation, near-miss collection, end-to-end `dedup_pass` | `DedupRecord`, `DedupResult`, `partition`, `escalate`, `dedup_pass`, `POC_TROPONIN`, `VITAL_EXTENDED_WINDOW_LOINC`, `CODE_FALLBACK_MODES` |
| `survivorship.py` | Survivor ranking (total order) and merged-survivor construction; sources stay untouched | `select_survivor`, `merge_resources`, `survivor_ranking_key`, `survivor_rule_tuple`, `survivor_dedup_id`, `DEDUP_EXTENSION_URL`, `RICHNESS_KEYS`, `SURVIVOR_SIGNATURE_RANK` |
| `linkage.py` | One deterministic N-way FHIR Linkage per cluster, stored in the `dedup_linkage` DuckDB table | `build_linkage_resource`, `build_linkage_row`, `upsert_dedup_linkage`, `refuse_legacy_linkage`, `LegacyLinkageError`, `count_legacy_linkage_rows`, `prefetch_linkage`, `write_linkage_many`, `delete_linkage`, `load_dedup_linkage_resources`, `create_dedup_linkage_table`, `TEMPORAL_DEDUP_EXTENSION_URL`, `DEDUP_LINKAGE_DDL` |
| `audit.py` | One audit row per survivorship decision in the `dedup_audit` DuckDB table; no wall clock anywhere | `DEDUP_AUDIT_DDL`, `create_dedup_audit_table`, `audit_params`, `record_dedup_audit`, `record_dedup_audit_many`, `load_dedup_audit` |
| `curation.py` | Tier-3 JSONL curation queue plus the default-off `DedupCodeProposer` Protocol (proposers may only append entries, never affect merges) | `write_curation_queue`, `CURATION_QUEUE_FILENAME`, `DedupCodeProposer`, `PROPOSER_INTERFACE_VERSION` |
| `runner.py` | End-to-end runner composing pipeline, survivorship, linkage, audit and optional curation queue | `run_dedup`, `DedupRunResult`, `DedupCancelled` |
| `encounter.py` | Encounter-dedup strategy: corroboration features, additive pair scoring, union-find with the CR-003 cluster-level veto, shared back end | `encounter_pass`, `run_encounter_dedup`, `EncounterFeatures`, `ENCOUNTER_MERGE_THRESHOLD`, `EncounterRunResult` |

The package splits into leaf normalization modules with no intra-package imports (`temporal.py`, `category.py`; `codes.py` and `values.py` reach only into the `fhir4ds/cql` module tree), a lexical/concept layer (`lexical.py` feeding `concept_index.py`), and the orchestration layer (`pipeline.py` → `survivorship.py` → `linkage.py`/`audit.py`/`curation.py` → `runner.py`). `pipeline.py` imports the normalization leaves (some lazily, to avoid circular module-level dependencies and keep package import light), and `runner.py` composes everything; `encounter.py` reuses the same survivorship/audit/linkage back end instead of the generic pipeline. `_conn.py` is a shared leaf imported lazily by `linkage.py`, `audit.py`, `runner.py` and `encounter.py`.

### fhir4ds/dedup/evaluation/

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | Golden-corpus precision/recall harness and regression gate over `run_dedup` | `evaluate_dedup_golden`, `assert_no_regression`, `load_golden_corpus`, `load_baseline`, `predicted_clusters`, `GOLDEN_CORPUS_PATH`, `BASELINE_PATH`, `PRECISION_TARGET`, `RECALL_TOLERANCE`, `DedupGoldenMetrics` |

### fhir4ds/dedup/tests/

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/dedup/tests/fixtures/dedup_golden_corpus.json` | Labeled corpus fixture read by the evaluation harness | (data) |

## How it fits together

1. **Normalize.** Each resource dict becomes a `DedupRecord` via `DedupRecord.from_resource` in `fhir4ds/dedup/pipeline.py`: temporal extraction (`normalize_temporal`, `secondary_timestamp`), category (`categorize`), canonical code keys (`normalize_codes`), value key (`normalize_value`), and — only when authored codes are empty and the type is medication-related — a bounded `medicationReference` resolution that replaces the code keys with the referenced Medication's codes.
2. **Stage 1 — partition.** `partition` groups records by exact axes (patient ref, resource type, partition date, value key) and unions within each bucket on any-intersection of canonical code sets, with an optional tier-2 lexical cascade (`on` / `audit_only` / `off`).
3. **Stage 2 — escalate.** `escalate` re-clusters each Stage-1 group by category: LAB/VITAL groups use code-dependent temporal windows with single-linkage chaining and exact cross-field merges; OTHER groups merge on same local date and MONTH/YEAR subsumption.
4. **Survive and merge.** Per cluster, `select_survivor` picks the winner by the fixed ranking order (signature tier, earliest timestamp, richness, smallest rid) and `merge_resources` builds the new merged survivor without mutating sources.
5. **Persist.** `run_dedup` (or `run_encounter_dedup` for the Encounter strategy) writes one N-way Linkage row per cluster (`dedup_linkage`) and one audit row per decision (`dedup_audit`), batched and idempotent, keyed by deterministic ids such as `survivor_dedup_id`.
6. **Curate.** Near-misses (temporal-rejected, mode-suppressed, cross-bucket) and unresolved records are written to `dedup_curation_queue.jsonl` via `write_curation_queue`; external proposers may only append entries.
7. **Gate.** `evaluate_dedup_golden` reruns the pipeline over the labeled corpus and `assert_no_regression` enforces precision 1.0, recall within tolerance of the baseline, and survivorship accuracy 1.0.

## Dependencies

**Into the package (from the rest of fhir4ds):**
- codes.py imports `SystemResolver` (from the DuckDB-free CQL system-resolver module, `fhir4ds/cql/terminology/system_resolver.py`) and `SOURCE_MNEMONIC_TO_URL` (from CQL terminology system mappings, `fhir4ds/cql/terminology/system_mappings.py`)
- values.py lazily uses the CQL `quantityConvert` UDF (`fhir4ds/cql/duckdb/udf/quantity.py`, pint/orjson)
- CQL UDF concepts touch `concept_index.py` only through its note that no dense vectors are used; the module itself is stdlib-only
- Consumers: `fhir4ds/realism/benchmark.py` calls `run_dedup` / `dedup_pass`; `fhir4ds/matching` shares the `require_open_connection` pattern (by convention, not import)

**Out of the package:** `duckdb` (linkage, audit, runner, encounter, evaluation), stdlib only everywhere else (`curation.py` deliberately never imports medterm4ds — the dependency direction is reversed: the terminology stack registers a proposer).

## Resources

- DuckDB tables `dedup_linkage` and `dedup_audit` (idempotent DDL, per-connection WeakSet memo); a fresh in-memory connection is used when none is passed.
- File `dedup_curation_queue.jsonl` written under the caller's `output_dir` when requested.
- Read-only fixtures: ValueSet JSONs under `tests/data/valuesets/` (default concept index) and `fhir4ds/dedup/tests/fixtures/dedup_golden_corpus.json` plus `fhir4ds/dedup/evaluation/baseline.json` (evaluation harness).

- The value key changed in 0.0.33 (`fhir4ds/dedup/values.py`): rounding to 2 decimals after conversion collapsed every mass below 5 mg onto one key; a Quantity is now `<comparator>|<value at scale 8>|<canonical unit>` and a CodeableConcept is keyed on its `(system, code)` set, exactly as `codes.normalize_codes` keys resource codes.
- `survivor_dedup_id` hashes the sorted `(resourceType, id)` pairs (`fhir4ds/dedup/survivorship.py`), so `Patient/1` and `Observation/1` clusters no longer share one id.
- `dedup_linkage` is keyed by that id with `INSERT OR REPLACE`; rows written by 0.0.32 or earlier are refused, never merged: `refuse_legacy_linkage` raises `LegacyLinkageError` (a `RuntimeError` exported from `fhir4ds.dedup`) naming the remedy, and `run_dedup`, `run_encounter_dedup` and `upsert_dedup_linkage` call it (`fhir4ds/dedup/linkage.py`). Migration note: `fhir4ds/dedup/AGENTS.md`; decision on imprecise dates: `docs/adr/0019`.
- A YEAR-precision row joins at most one MONTH row per partition: a cluster is consistent only while one instant could satisfy every member (`fhir4ds/dedup/pipeline.py`; `condition_year_bridge` is a hard negative of the golden).

## Invariants and traps

- Determinism doctrine: no wall clock, no RNG; output is a pure function of the resource set — shuffled input yields byte-identical survivors, Linkage rows and audit contents (`fhir4ds/dedup/runner.py:9-12`).
- Precision gate is hard: any false merge fails, including on unlabeled pairs (`fhir4ds/dedup/evaluation/__init__.py:281`).
- Patient-reference matching is end-anchored; mid-path Patient segments must not attribute (`fhir4ds/dedup/pipeline.py:104`).
- FHIR ids are unique per resource *type* only — rid lookups must be rtype-aware or cross-type pairs collide (`fhir4ds/dedup/pipeline.py:833-861`).
- Duplicate `(resourceType, id)` collapse keeps the lexicographically smallest sorted-JSON serialization, never input order (`fhir4ds/dedup/pipeline.py:991-1000`).
- Category precedence is fixed: LAB beats VITAL (`fhir4ds/dedup/category.py:98-105`); code-set comparison is any-intersection, not first-coding (`fhir4ds/dedup/codes.py:88-99`).
- Temperatures are excluded from UCUM canonical units (pint offset-unit error) and take the raw-unit fallback (`fhir4ds/dedup/values.py:27-28`); non-finite floats get distinct malformed sentinels so inf never merges with -inf (`fhir4ds/dedup/values.py:104-111`).
- `_format_instant` emits exactly 3 fraction digits so lexicographic string order equals chronological order (`fhir4ds/dedup/temporal.py:139-145`); local_date for Z instants is rendered in `DEFAULT_TZ`, not UTC (`fhir4ds/dedup/temporal.py:339-341`).
- `_single_linkage` chains against the last appended member, so gaps accumulate transitively (`fhir4ds/dedup/pipeline.py:580-587`).
- The survivor ranking key is minimized (negated rank/richness; None timestamp sorts last) and higher signature tier always beats an earlier timestamp (`fhir4ds/dedup/survivorship.py:111-122`); `survivor_rule_tuple` deliberately omits timestamps — audit `rule_json` must be the rule tuple, not the ranking key (`fhir4ds/dedup/runner.py:240-246`).
- `merge_resources` merges only identifiers, meta.source, code/category codings and the extension; other fields are dropped (`fhir4ds/dedup/survivorship.py:288-289`); merged `meta.source` becomes a list, a fhir4ds convention that is not standard FHIR (`fhir4ds/dedup/survivorship.py:187-207`).
- `create_dedup_linkage_table` memoizes DDL per connection object in a WeakSet: an externally dropped table on a live connection is not recreated (`fhir4ds/dedup/linkage.py:160-170`); `delete_linkage` with `dedup_id=None` wipes ALL rows (`fhir4ds/dedup/linkage.py:274-278`).
- `linkage.py` mirrors `fhir4ds/matching/linkage.py` by convention without importing — changes there do not propagate (`fhir4ds/dedup/linkage.py:3-8`).
- Curation queue: proposals are append-only after sorted main entries; sorting everything in one pass breaks the format (`fhir4ds/dedup/curation.py:66-69`); every line must stay `json.dumps(..., sort_keys=True)` (`fhir4ds/dedup/curation.py:61-63`).
- The cross-bucket near-miss sweep is quadratic, only feeds curation, and never changes merges (`fhir4ds/dedup/pipeline.py:1159-1161`).
- Encounter strategy: hard-negative EMER veto is checked before the adjacency gate or it would be dead logic (`fhir4ds/dedup/encounter.py:267-276`); the CR-003 veto constrains the whole resulting cluster, not just the pair (`fhir4ds/dedup/encounter.py:442-462`); a blank membership master id falls back to patient-identity grouping so cross-patient merges stay impossible (`fhir4ds/dedup/encounter.py:394-400`).
- Editing `UCUM_DISPLAY_ALIASES` requires bumping `UCUM_ALIAS_TABLE_VERSION` (`fhir4ds/dedup/lexical.py:41-43`); editing `HYBRID_MIN_SCORE`/`HYBRID_MIN_MARGIN` is a reviewed data change calibrated against known false positives (`fhir4ds/dedup/concept_index.py:68-78`).
- `require_open_connection` raises TypeError (not `duckdb.ConnectionException`) on None or wrong type — callers catching only the DuckDB exception will not see it (`fhir4ds/dedup/_conn.py:17-22`).

## Open questions

- Whether any production caller invokes `partition` directly (vs only via `dedup_pass`) could not be established (`pipeline.py#L1-500.md`).
- Who, outside tests, calls `delete_linkage` and `load_dedup_linkage_resources` (`linkage.py.md`); likewise for `record_dedup_audit` — runner uses the batch path, and whether the single-row path is deprecated is not stated (`audit.py.md`).
- Whether any caller relies on `LazyMedicationIndex.built` or `MedicationIndex.__len__` for observability (`medication.py.md`).
- Which test or CI entry point actually enforces `assert_no_regression` outside tests and the mirrored matching/onc_gate modules (`__init__.py.md`, evaluation).
- Whether downstream FHIR consumers tolerate the non-standard list-valued `meta.source` on merged survivors (`survivorship.py.md`).
- Whether ZoneInfo lookup failures for an invalid `default_tz` should be caught by callers or propagate (`temporal.py#L1-500.md`).
- The exact schema of curation-queue entry dicts is only implied by `_entry_sort_key`; it is defined by callers in `encounter.py`/`runner.py` (`curation.py.md`).
- The meaning of `near_miss`, `vetoed_pair`, `groups`, `duplicate_ids` and edge dict fields in the first half of `encounter.py` is inferred from usage in the second half only (`encounter.py#L501-692.md`).
- CVX is admitted by the concept-index filter but does not occur in current fixtures — confirmed by docstring only (`concept_index.py.md`).
- The observation-category OID alias in `category.py` is asserted in code with no source reference; not verified against the HL7 OID registry (`category.py.md`).

