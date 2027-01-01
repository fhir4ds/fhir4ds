# fhir4ds/dedup — working notes

## Where things live

- `fhir4ds/dedup/pipeline.py` — the core: `DedupRecord`, Stage-1 `partition`, Stage-2 `escalate`, end-to-end `dedup_pass`.
- `fhir4ds/dedup/temporal.py`, `category.py`, `codes.py`, `values.py`, `lexical.py` — leaf normalization modules (pure, deterministic; the only intra-package imports are `lexical`→`codes` and a lazy `values`→`codes`).
- `fhir4ds/dedup/concept_index.py`, `medication.py` — tier-2 concept resolution and bounded medication-reference resolution.
- `fhir4ds/dedup/survivorship.py` — survivor ranking and merged-survivor construction.
- `fhir4ds/dedup/linkage.py`, `audit.py`, `curation.py` — persistence and the tier-3 queue.
- `fhir4ds/dedup/runner.py`, `encounter.py` — end-to-end runners (`run_dedup`, `run_encounter_dedup`).
- `fhir4ds/dedup/_conn.py` — shared closed-connection guard (`require_open_connection`), always imported lazily at call sites.
- `fhir4ds/dedup/evaluation/__init__.py` — golden-corpus gate; fixtures in `fhir4ds/dedup/tests/fixtures/dedup_golden_corpus.json` and `fhir4ds/dedup/evaluation/baseline.json`.

Architecture overview: [docs/architecture/fhir4ds__dedup.md](../../docs/architecture/fhir4ds__dedup.md).

## Rules to keep

- Determinism doctrine: no wall clock, no RNG anywhere (`fhir4ds/dedup/runner.py:9-12`). `run_id` is caller-supplied and validated non-empty. Curation lines must stay `json.dumps(..., sort_keys=True)` (`fhir4ds/dedup/curation.py:61-63`).
- Precision gate is a hard 1.0 — any false merge fails, including on unlabeled pairs (`fhir4ds/dedup/evaluation/__init__.py:281`). Conservative fallback keys must never cause a false merge (`fhir4ds/dedup/values.py:9-11`).
- A value Quantity key is `<value at scale 8>|<canonical unit>`, the unit chosen by magnitude (closest to 1), never a 2dp rounding: 1 mg and 4 mg are different facts; `comparator` is part of the key (`<5 mg` ≠ `5 mg`) (`fhir4ds/dedup/values.py::_quantity_key`, `_scale8`).
- A `valueCodeableConcept` keys on the canonical `(system, code)` SET — the same identity rule as resource codes; `display`/`text` are not identity, a systemless coding never bridges with a system-ful one (`fhir4ds/dedup/values.py::_concept_key`, `fhir4ds/dedup/codes.py::concept_keys`).
- `survivor_dedup_id` hashes the sorted `(resourceType, id)` pairs, not bare rids (`fhir4ds/dedup/survivorship.py::survivor_dedup_id`).
- `run_dedup`/`run_encounter_dedup` (caller's connection) and `upsert_dedup_linkage` refuse a
  `dedup_linkage` table that holds rows of another id scheme with `LegacyLinkageError`
  (`linkage.py::refuse_legacy_linkage`; a row is legacy when its id is not the hash of the
  `(resourceType, id)` pairs its own Linkage names): two id schemes are never mixed in one table.
- Subsumption is not transitive through an imprecise row: a MONTH/YEAR row joins only a cluster whose member spans still share a non-empty interval (`fhir4ds/dedup/pipeline.py::_subsumes`, `_cluster_core`).
  This is a recorded policy ([ADR 0019](../../docs/adr/0019-an-imprecise-date-does-not-bridge-two-precise-dates-that-contradict-each-other.md)):
  a YEAR row joins at most one MONTH row per partition; `condition_year_bridge` is a hard
  negative whose label comes from that decision, so the unit tests, not the golden alone, guard it.
- Category precedence LAB > VITAL is fixed (`fhir4ds/dedup/category.py:98-105`); code comparison is set-based any-intersection, never first-coding (`fhir4ds/dedup/codes.py:88-99`).
- Source resources are never mutated; survivors are new dicts.
- External `DedupCodeProposer` implementations may only append queue entries — never affect merge decisions (`fhir4ds/dedup/curation.py:8-12`).
- Audit `rule_json` must be `survivor_rule_tuple` (no timestamps), not `survivor_ranking_key` (`fhir4ds/dedup/runner.py:240-246`).
- Reviewed data changes need version bumps: `UCUM_DISPLAY_ALIASES` → `UCUM_ALIAS_TABLE_VERSION` (`fhir4ds/dedup/lexical.py:41-43`); `HYBRID_MIN_SCORE`/`HYBRID_MIN_MARGIN` are calibrated against known false positives (`fhir4ds/dedup/concept_index.py:68-78`); Protocol changes bump `PROPOSER_INTERFACE_VERSION`.
- Keep lazy imports lazy (`codes`, `quantityConvert`, `_conn`, `curation`, `categorize`) — they exist to avoid circular imports and keep package import light.

## Traps

- Migrating persisted dedup state from 0.0.32 or earlier: every `dedup_id` changed in 0.0.33
  (it now hashes `(resourceType, id)`), and `INSERT OR REPLACE` by the new id would leave each
  old Linkage row beside the new one. A user with a persisted `dedup_linkage` table must rerun
  dedup from the SOURCE resources after `fhir4ds.dedup.linkage.delete_linkage(conn)` (deletes
  every Linkage row; `dedup_audit` rows name the old ids too), or drop the table; survivors are
  a pure function of the resource set, so nothing else is lost. The run refuses with
  `LegacyLinkageError` until then (`tests/test_dedup_r3_legacy_linkage.py`).
- Patient-reference regex is end-anchored (`fhir4ds/dedup/pipeline.py:104`); FHIR ids are unique per resource type only (`fhir4ds/dedup/pipeline.py:833-861`).
- `_format_instant` must keep a 4-digit year and exactly 3 fraction digits — lexicographic order equals chronological order (`fhir4ds/dedup/temporal.py::_format_instant`); instants beyond years 0001..9999 clamp to the domain sentinels (`_utc_instant`), so a FHIR-valid `9999`/`9999-12-31` never aborts a run.
- Temperatures are excluded from UCUM canonical units on purpose (`fhir4ds/dedup/values.py::CANONICAL_UNITS`); non-finite floats and unkeyable values get `DAR:malformed:*` sentinels, never `DAR:null` (`fhir4ds/dedup/values.py::normalize_value`).
- `create_dedup_linkage_table` memoizes per connection in a WeakSet — a dropped table on a live connection is not recreated (`fhir4ds/dedup/linkage.py:160-170`); `delete_linkage(None)` wipes ALL rows (`fhir4ds/dedup/linkage.py:274-278`).
- `fhir4ds/dedup/linkage.py` mirrors `fhir4ds/matching/linkage.py` without importing it — changes do not propagate (`fhir4ds/dedup/linkage.py:3-8`).
- Curation proposals are append-only after the sorted main entries; one-pass sorting breaks the format (`fhir4ds/dedup/curation.py:66-69`).
- Survivor ranking is a minimized key; higher signature tier always beats an earlier timestamp (`fhir4ds/dedup/survivorship.py:111-122`). Merged `meta.source` becomes a list — a fhir4ds convention, not standard FHIR (`fhir4ds/dedup/survivorship.py:187-207`).
- Encounter: the EMER hard-negative veto runs before the adjacency candidate gate (`fhir4ds/dedup/encounter.py:267-276`), and the CR-003 veto constrains the whole cluster (`fhir4ds/dedup/encounter.py:442-462`).
- `require_open_connection` raises TypeError on None/wrong type, not `duckdb.ConnectionException` (`fhir4ds/dedup/_conn.py:17-22`).
- Do not "improve" lexical matching with stemming, synonyms, word-order or numeric tolerance — pinned out of scope by acceptance tests (`fhir4ds/dedup/lexical.py:20-22`).

## Tests

```
python3 -m pytest fhir4ds/dedup/tests -q
```

