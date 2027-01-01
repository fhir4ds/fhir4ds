# fhir4ds.matching — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

Deterministic, record-linkage style matching of FHIR resources (Patient plus identity
resources Practitioner, Organization, Location) stored in DuckDB. The package is a port of
the CMS patient-matching rule set from icanbwell/cms-hte-patient-matching (Proposal v3.4.0):
resources are normalized into match fields, indexed in an exact-match store, evaluated
against an ordered rule table where the first firing rule wins with confidence
`1 - P(collision)`, and every decision is audited and — when approved — written as a FHIR R4
Linkage resource. A calibrated character-level name-embedding model adds distance-band rules
(E1–E3) on top of the deterministic table. Determinism doctrine: no wall-clock timestamps in
any match artifact; the same patient set yields byte-identical outputs
(`fhir4ds/matching/corpus.py:20-22`, `fhir4ds/matching/audit.py:10-11`).

## Module map

### `fhir4ds/matching/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `_conn.py` | One-function guard: public entry points raise an actionable, fhir4ds-namespaced error instead of DuckDB's raw "Connection already closed!" (the INV-8 convention). | `require_open_connection` |
| `audit.py` | Match-decision audit trail in DuckDB: one outcome shape per decision, no timestamps, sorted deterministic evidence JSON. | `record_match_audit`, `create_audit_tables`, `MATCH_AUDIT_DDL`, `_evidence_payload` |
| `corpus.py` | Full-corpus matching pass; union-find membership (`patient_membership`) over linkage pairs; contradiction detection; individual-context SQL views. | `match_corpus`, `build_membership`, `find_contradictions`, `individual_context_patients`, `individual_patients_view`, `CorpusReport`, `_components`, `_linkage_edges` |
| `engine.py` | Matching engine core: rule evaluation in table order (first firing wins), exact-index blocking plus pairwise fuzzy verification, guards, suffix-conflict negation, CR-002 threshold enforcement (non-Patient only). | `match_patient`, `match_fields`, `MatchResult`, `_verify_candidate`, `_combined_p_with_corroboration`, `_exceeds_threshold` |
| `entity_extractors.py` | Field extractors for Practitioner/Organization/Location, mirroring the patient extractor pattern; auditable ViewDefinition artifacts live under `fhir4ds/matching/artifacts/`. | `extract_practitioner_fields`, `extract_organization_fields`, `extract_location_fields`, `_addr_key`, `_identifier_system` |
| `entity_rules.py` | Identity-resource rule tables (P1–P4, O1–O5, L1–L2) as `RuleSet` lists carrying per-set approval thresholds; name-only linking deliberately absent. | `RuleSet`, `PRACTITIONER_RULES`, `ORGANIZATION_RULES`, `LOCATION_RULES`, `PRACTITIONER_APPROVAL_THRESHOLD`, `_rule`, `_ruleset` |
| `fuzzy.py` | Pure-Python fuzzy comparators: restricted Damerau-Levenshtein <= 1, name matching (exact/nickname/abbreviation/DL<=1), text comparator, DOB within one day. | `damerau_le1`, `name_fuzzy_match`, `text_fuzzy_match`, `dob_fuzzy_matches`, `FUZZY_NAME_MIN_LEN` |
| `ingest.py` | Ingest-time matching hook (standalone API, not yet wired into FHIRDataLoader): match-before-index per Patient, audit, and threshold-gated Linkage upserts. | `match_on_ingest`, `maybe_match_on_ingest`, `IngestReport`, `VALID_OUTCOMES` |
| `linkage.py` | FHIR R4 Linkage writer: one resource per matched pair under a direction-independent canonical key, deterministic timestamp-free evidence extension, DuckDB table. | `upsert_linkage`, `build_linkage_resource`, `canonical_pair_key`, `create_linkage_tables`, `load_linkage_resources`, `_canonical_evidence`, `MATCHING_EXTENSION_URL` |
| `name_embedding.py` | Pure-NumPy inference runtime for the pinned char-level triplet-loss name-embedding model; loads the hash-checked `fhir4ds/matching/artifacts/name_embed_v1.npz`, assigns cosine-distance bands, degrades gracefully when the artifact is unavailable. | `embed`, `distance`, `name_distance_band`, `artifact_available`, `band_edges`, `band_u_values`, `embedding_model_id`, `reload`, `BAND_HYSTERESIS` |
| `normalizers.py` | CMS A–D field normalizers (text/phone/date/name) plus the ~210-family nickname table and `extract_patient_fields`; pure-Python port, leaf module. | `norm_text`, `norm_phone`, `norm_date`, `norm_name_parts`, `nickname_set`, `extract_patient_fields`, `parse_suffix`, `suffix_conflict` |
| `related_person.py` | RP1 piggyback dedup rule for RelatedPerson: duplicates iff same resolved patient individual, shared relationship coding, and overlapping-or-nesting periods. | `match_related_persons`, `RelatedPersonReport`, `RP1`, `_periods_overlap_or_nest`, `_group_key` |
| `rules.py` | Category-1 deterministic rule table: 29 CMS patient rules (ids 01-28 + 30), field u-probability tables, collision-P computation, guards vocabulary, calibrated embedding rules E1–E3. | `MatchRule`, `CATEGORY1_RULES`, `patient_rules_with_embedding`, `embedding_rules`, `p_collision`, `FIELD_U_PROBS`, `GUARD_FIELD_BY_NAME`, `BAND_U_VALUES`, `BAND_EDGES`, `EMBED_APPROVAL_P` |
| `store.py` | DuckDB store for the entity-typed `field_values` exact-match index; in-place migration of pre-AMUX-150 single-column schemas. | `index_patient`, `index_entity`, `exact_candidates`, `create_matching_tables`, `FIELD_VALUES_DDL` |
| `__init__.py` | Public re-export surface (not covered by these notes; see Open questions). | — |

Root directory cooperation: `normalizers.py` and `entity_extractors.py` are the pure
front half — FHIR dicts in, normalized field maps out, no I/O. `store.py` persists those
maps into the entity-typed `field_values` index on the caller's DuckDB connection, guarded
by `_conn.require_open_connection`. `rules.py` and `entity_rules.py` are pure declarative
tables; `name_embedding.py` feeds the calibrated band data into `rules.py`'s E-rules.
`engine.py` consumes index, tables and comparators (`fuzzy.py`) to produce `MatchResult`
decisions. The back half persists decisions: `audit.py` records every outcome, `linkage.py`
writes approved pairs, `corpus.py` and `related_person.py` orchestrate whole-corpus and
RelatedPerson passes, and `ingest.py` offers the per-patient ingest hook.

### `fhir4ds/matching/evaluation/`

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | Golden-set precision/recall evaluation harness: index the golden corpus, rerun the matcher, score predicted pairs against labels with per-false-negative diagnostics and recorded floors/baseline. | `evaluate_golden`, `catching_rules`, `load_golden_corpus`, `load_baseline`, `GoldenMetrics`, `PRECISION_FLOOR`, `RECALL_FLOOR` |
| `onc_gate.py` | ONC 2017 real-corpus precision/recall regression gate over isolated two-patient decisions; CLI to print metrics or re-record the committed baseline. | `evaluate_onc_pairs`, `assert_no_regression`, `evaluate_onc_fixture`, `load_onc_baseline`, `ONCMetrics`, `rationale_family`, `TOLERANCE` |

The two gates share semantics — ambiguous counts as not-matched (a false negative on
positives, never a false positive), and empty runs score 1.0 — but differ in floor model:
`fhir4ds/matching/evaluation/__init__.py` enforces absolute floors plus a recorded baseline, while
`onc_gate.py` asserts only that measured precision/recall did not regress more than
`TOLERANCE` (0.02) below its committed baseline and that no new engine crashes appeared.

### `fhir4ds/matching/scripts/`

| file | responsibility | key symbols |
|---|---|---|
| `fetch_onc_test_data.py` | Prep-only download of one pinned labeled-pair JSONL artifact from icanbwell/cms-hte-patient-matching-test-set (tag 0.0.6) into the gitignored `fhir4ds/matching/tests/fixtures/onc/`, with provenance JSON; also the pair loader. | `fetch`, `load_onc_pairs`, `LabeledPair`, `main`, `DEFAULT_ARTIFACT`, `ONC_FIXTURE_DIR`, `PINNED_TAG` |

### `fhir4ds/matching/artifacts/`

Not covered by these notes (see Open questions). `name_embedding.py` reads
`fhir4ds/matching/artifacts/name_embed_v1.npz`, and `entity_extractors.py` points at
ViewDefinition files such as `fhir4ds/matching/artifacts/patient_match_fields.vd.json` as
the auditable raw counterparts of the extractors.

## How it fits together

1. **Normalize.** A FHIR resource dict is extracted into a `field_name -> list[str]` map of
   normalized values: `normalizers.extract_patient_fields` for Patient,
   `entity_extractors.extract_*_fields` for Practitioner/Organization/Location
   (`fhir4ds/matching/store.py:127`, `fhir4ds/matching/engine.py`).
2. **Index.** `store.index_patient`/`index_entity` delete-then-insert the extracted rows
   into the `field_values` table keyed by `(entity_type, field_name, value)`, after
   `create_matching_tables` (idempotent, with in-place migration). FHIR id validation here
   also protects the linkage `|` pair key from separator injection
   (`fhir4ds/matching/store.py:46`, `fhir4ds/matching/store.py:90`, `fhir4ds/matching/store.py:120`).
3. **Build rules.** `rules.CATEGORY1_RULES` — 29 CMS rules sorted by P(collision) ascending,
   ties by rule id — optionally with `embedding_rules` E1–E3 appended last by
   `patient_rules_with_embedding` when `name_embedding.artifact_available()`; identity
   resources instead get an `entity_rules.RuleSet` carrying its own approval threshold
   (`fhir4ds/matching/rules.py:349`, `fhir4ds/matching/rules.py:488-496`).
4. **Match.** `engine.match_patient`/`match_fields` evaluates rules in table order:
   exact-index blocking via `store.exact_candidates`, pairwise fuzzy verification using
   `fuzzy` comparators (EMBED fields gated by the rule's approvable bands), disagreement
   guards, suffix-conflict negation, and CR-002 approval-threshold enforcement for
   non-Patient entities. The FIRST firing rule wins; confidence is `1 - P(collision)`,
   never a posterior (`fhir4ds/matching/engine.py:1-6`).
5. **Record.** Every decision is written by `audit.record_match_audit` (match: one row per
   pair; ambiguous/no_match: one row with evidence JSON). Approved matches become Linkage
   resources via `linkage.upsert_linkage` under a canonical, direction-independent pair
   key, with sorted, timestamp-free evidence (`fhir4ds/matching/audit.py:78-92`,
   `fhir4ds/matching/linkage.py:58-63`, `fhir4ds/matching/linkage.py:134-136`).
6. **Orchestrate.** Three callers drive the engine over a connection:
   `ingest.match_on_ingest` (match before index, per Patient),
   `corpus.match_corpus` (whole-corpus pass, then `build_membership` computes union-find
   components into `patient_membership`, plus SQL views and contradiction detection), and
   `related_person.match_related_persons` (RP1 pairwise Linkage + audit rows for
   RelatedPerson) (`fhir4ds/matching/ingest.py:74-75`, `fhir4ds/matching/corpus.py:249-252`).
7. **Gate.** `evaluation.evaluate_golden` scores against the golden corpus with absolute
   floors; `fhir4ds/matching/evaluation/onc_gate.py` runs isolated-pair decisions over the ONC fixture
   fetched by `fhir4ds/matching/scripts/fetch_onc_test_data.py` and asserts no regression beyond tolerance
   against the committed `fhir4ds/matching/evaluation/onc_baseline.json`.

## Dependencies

**Into the package (what it imports):**
- DuckDB for all persistence (`store.py`, `audit.py`, `linkage.py`, `corpus.py`, and the
  connection guard in `_conn.py`); numpy is `name_embedding.py`'s only runtime dependency;
  everything else is standard library. `fuzzy.py` and `normalizers.py` are dependency-free
  pure Python.
- Internally it is layered: `normalizers` (leaf) ← `entity_extractors`, `fuzzy`, `store`;
  `rules` ← `name_embedding`; `engine` ← `store`/`fuzzy`/`rules`/`normalizers`;
  `audit`/`linkage` ← `engine` (types); orchestrators (`corpus`, `ingest`,
  `related_person`) ← all of the above.

**Out of the package (who imports it):**
- `fhir4ds/realism` — `fhir4ds/realism/corrupt.py` uses `norm_text` and `nickname_set`;
  `fhir4ds/realism/benchmark.py` calls `create_matching_tables`, `index_patient`,
  `match_corpus`.
- Repo-root `scripts/` — `scripts/gen_matching_golden.py`, `scripts/bench_name_embedding.py`,
  `scripts/calibrate_name_embedding.py` (which rewrites the band constants in
  `fhir4ds/matching/rules.py` in place), and `scripts/train_name_embedding.py` (offline
  torch training; torch never appears in the package itself).
- `fhir4ds/dedup` maintains its own independent copy of the connection guard at
  `fhir4ds/dedup/_conn.py:15`; changes to one do not affect the other.

## Resources

- **DuckDB tables** (all on the caller's connection, never opened by the package):
  `field_values` (exact index, entity-typed), `linkage` (Linkage resources),
  `match_audit` + sequence `match_audit_id_seq`, `patient_membership`, and the
  `CREATE OR REPLACE` views `_individual_patients` / `_individual_resource_map`
  (`fhir4ds/matching/corpus.py:56-66`, `fhir4ds/matching/corpus.py:402-403`).
- **Files read:** `fhir4ds/matching/artifacts/name_embed_v1.npz` (hash-checked NPZ,
  `fhir4ds/matching/name_embedding.py:73`, `fhir4ds/matching/name_embedding.py:113-122`); the golden corpus
  `fhir4ds/matching/tests/fixtures/golden_corpus.json`; the ONC fixture
  `fhir4ds/matching/tests/fixtures/onc/` (gitignored, fetched at prep time).
- **Files written:** `fhir4ds/matching/evaluation/onc_baseline.json` via the onc-gate CLI
  `--write-baseline`; provenance `onc_fetch_meta.json` at fetch time.
- **Network:** only the fetch script, to raw.githubusercontent.com under the pinned tag.

## Invariants and traps

- Rules are evaluated in table order and the FIRST firing rule wins; the numeric rule ids
  (P1…, O1…) are semantic labels, not priority — lists are sorted by `(p_collision,
  rule_id)` at construction (`fhir4ds/matching/engine.py:1-6`,
  `fhir4ds/matching/entity_rules.py:130`, `fhir4ds/matching/entity_rules.py:170`, `fhir4ds/matching/entity_rules.py:189`).
- Guards are per-rule skip, not hard pair negation; missing values on either side never
  fail a guard (`fhir4ds/matching/rules.py:39-42`, `fhir4ds/matching/engine.py:212-219`).
- The embedding rules admit a band only for a pair that may be variants of one name
  (`fhir4ds/matching/fuzzy.py::name_variant_band`): distinct initials, a name whose
  letters the model's normalization drops, and — WITHOUT a nickname-table relation — a
  side of <= 3 letters and (for given names) a different first letter are refused. A
  known nickname of the other side is admitted at any length and first letter
  (`normalizers._NICKNAME_GROUPS`, sourced from the PyPI `nicknames` list).
  `name_embedding.name_distance_band` stays the raw measurement.
- A placeholder given name is indexed as `first` (so the rule-30 guard sees disagreement)
  and removed from every rule-field comparison (`fhir4ds/matching/engine.py::_evidence_values`).
- `evaluate_golden` runs `patient_rules_with_embedding()`; rule 01 compares `street_line`
  with `text_fuzzy_match`; a vetoed pair never shares a component and
  `excluded_linkage_edges` reports the edges removed (`fhir4ds/matching/corpus.py::_components`).
- Threshold enforcement is Patient-exempt and exists ONLY because identity rule lists are
  `RuleSet` instances — a plain list of `MatchRule` disables it entirely
  (`fhir4ds/matching/engine.py:403-406`, `fhir4ds/matching/entity_rules.py:58-68`).
- E-rules sort AFTER all Category-1 rules despite smaller P, deliberately, so embeddings
  never preempt fuzzy attribution (`fhir4ds/matching/rules.py:488-496`).
- Ambiguous counts as NOT matched in both gates — a false negative on positives, never a
  false positive (`fhir4ds/matching/evaluation/onc_gate.py:159`, `fhir4ds/matching/evaluation/onc_gate.py:202-224`,
  `fhir4ds/matching/evaluation/__init__.py:9-13`, `fhir4ds/matching/evaluation/__init__.py:176-179`).
- Determinism doctrine: no wall-clock timestamps anywhere in match artifacts; evidence is
  canonicalized (sorted `x~y` pairs) so stored JSON depends only on the patient set
  (`fhir4ds/matching/linkage.py:19-22`, `fhir4ds/matching/linkage.py:69-108`, `fhir4ds/matching/linkage.py:134-136`, `fhir4ds/matching/audit.py:10-11`).
- Order matters in ingest: match runs BEFORE index, so a patient never matches its own
  indexed copy; reversing the calls changes results
  (`fhir4ds/matching/ingest.py:74-75`).
- Re-indexing replaces rows, never appends (delete-before-insert); re-indexing with empty
  fields WIPES the entity's prior index rows (`fhir4ds/matching/store.py:96-103`).
- A rule with exact fields silently cannot fire when the query entity lacks any of them —
  missing field is a non-match, not an error (`fhir4ds/matching/engine.py:109-110`, `fhir4ds/matching/engine.py:418-419`).
- The distance variant is the RESTRICTED (optimal string alignment) Damerau-Levenshtein;
  edit-distance name matching requires both sides >= 5 chars, and 2-3 char prefixes are
  deliberately rejected (genuine diminutives belong in the nickname table)
  (`fhir4ds/matching/fuzzy.py:3-5`, `fhir4ds/matching/fuzzy.py:39-41`, `fhir4ds/matching/fuzzy.py:92-93`, `fhir4ds/matching/fuzzy.py:110-111`).
- `norm_date` is non-deterministic without an explicit `as_of`; `dob_fuzzy_matches`
  silently returns False on malformed dates (`fhir4ds/matching/normalizers.py:107-114`,
  `fhir4ds/matching/fuzzy.py:144-148`).
- The embedded `_normalize` keeps only a-z and space, truncates to 24 chars, and drops
  digits/hyphens/apostrophes ("O'Brien" ≡ "OBrien"); non-Latin names normalize to ""
  (`fhir4ds/matching/name_embedding.py:202-205`, `fhir4ds/matching/name_embedding.py:291-292`).
- `embed` raises `RuntimeError` when the artifact is degraded; check
  `artifact_available()` first. Degradation is cached per artifact path and only `reload()`
  clears it (`fhir4ds/matching/name_embedding.py:101-110`, `fhir4ds/matching/name_embedding.py:216-219`).
- The `linkage_id` format `Patient/<a>|Patient/<b>` is parsed by splitting on the FIRST
  `|`; ids containing `|` would mis-parse — the store's FHIR id validation is what keeps
  this safe (`fhir4ds/matching/corpus.py:182`,
  `fhir4ds/matching/store.py:46`, `fhir4ds/matching/store.py:90`, `fhir4ds/matching/store.py:120`).
- `build_membership` is a full DELETE-and-rebuild, not incremental; union-by-smaller-id
  makes the root the component label, so changing union strategy silently changes
  individual_id values; edges referencing unindexed patients are silently skipped
  (`fhir4ds/matching/corpus.py:218-228`, `fhir4ds/matching/corpus.py:249-252`).
- Contradiction detection never auto-splits components; the only split path is
  operator-supplied `veto_pairs` (`fhir4ds/matching/corpus.py:17-18`, `fhir4ds/matching/corpus.py:347-349`).
- Onc-gate isolation is delete-after-decision on one shared connection, not reconnecting;
  engine exceptions are swallowed into recorded crashes so the gate keeps measuring — do
  not "fix" either (`fhir4ds/matching/evaluation/onc_gate.py:161-163`, `fhir4ds/matching/evaluation/onc_gate.py:191-201`, `fhir4ds/matching/evaluation/onc_gate.py:225-233`).
- Precision/recall fall back to 1.0 when denominators are 0 in both gates — an empty run
  looks perfect (`fhir4ds/matching/evaluation/onc_gate.py:238-239`,
  `fhir4ds/matching/evaluation/__init__.py:182-183`).
- The fetcher's sha256 is recorded but never checked against a known-good value;
  integrity rests on the pinned tag (`fhir4ds/matching/scripts/fetch_onc_test_data.py:164-172`).
- Identity-resource u-probabilities (npi, clia, tax_id, org_name, loc_name, addr_key,
  geo_key) are fhir4ds estimates, NOT upstream CMS Table 3 values; O2's CLIA P is an
  authored 1e-8 override (`fhir4ds/matching/rules.py:100-109`,
  `fhir4ds/matching/entity_rules.py:147-148`).
- Band constants (`BAND_EDGES`, `BAND_U_VALUES`) are hand-pinned in `rules.py` and
  rewritten in place by `scripts/calibrate_name_embedding.py:259-264`.
- Two `_conn.py` copies exist (`fhir4ds/matching/_conn.py`, `fhir4ds/dedup/_conn.py`);
  they are independent (`fhir4ds/matching/_conn.py:25-34`).

## Open questions

- `fhir4ds/matching/__init__.py` (the public re-export surface) has no notes file — the
  file named `__init__.py.md` in the notes directory documents
  `fhir4ds/matching/evaluation/__init__.py` instead.
- The `fhir4ds/matching/artifacts/` directory (the NPZ model, ViewDefinition and SQL-query
  JSON files) was not documented; the shipped `name_embed_v1.npz` provenance is not
  inspectable from code (`name_embedding.py` notes).
- Tail sections not covered by the notes: `engine.py` lines 501–617 (winner selection,
  ambiguous outcome, `evaluate_rule`), `normalizers.py` lines 501–621 (body of
  `suffix_conflict`), `rules.py` lines 501–512 (module `__getattr__` lazy snapshot).
- How `engine.match_fields` combines a rule's effective P with corroborating-field
  u-probabilities under the threshold lives in the undocumented tail
  (`entity_rules.py` notes).
- Whether any CI/test harness invokes `onc_gate.assert_no_regression` (no non-test caller
  found) and whether the ONC/golden baselines ship in wheels
  (`fhir4ds/matching/evaluation/onc_gate.py` notes).
- Whether the fetched-fixture sha256 in `onc_fetch_meta.json` is cross-checked anywhere
  downstream (`fhir4ds/matching/scripts/fetch_onc_test_data.py` notes).
- No non-test caller found for `match_related_persons`, `match_on_ingest`, the entity
  extractors, `find_contradictions`, `individual_patients_view`, or `norm_date` beyond the
  package re-export — whether pipeline wiring exists or is planned is unestablished
  (`related_person.py`, `ingest.py`, `entity_extractors.py`, `corpus.py`,
  `normalizers.py` notes).
- Whether the duplicated connection guard in `fhir4ds/dedup/_conn.py` is intentionally
  separate or drift-prone (`_conn.py` notes).
- Whether rule SQL uses `norm_date` indirectly via package SQL macros
  (`normalizers.py` notes).

