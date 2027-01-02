# fhir4ds/matching — working notes

Architecture overview: [docs/architecture/fhir4ds__matching.md](../../docs/architecture/fhir4ds__matching.md).

## Where things live

- Normalization / extraction (pure, no I/O): `fhir4ds/matching/normalizers.py` (Patient,
  CMS A–D normalizers, nickname table), `fhir4ds/matching/entity_extractors.py`
  (Practitioner/Organization/Location), `fhir4ds/matching/fuzzy.py` (comparators).
- Persistence on the caller's DuckDB connection: `fhir4ds/matching/store.py`
  (`field_values` exact index), `fhir4ds/matching/audit.py` (`match_audit`),
  `fhir4ds/matching/linkage.py` (Linkage resources), `fhir4ds/matching/corpus.py`
  (`patient_membership` + views).
- Rule data (declarative only): `fhir4ds/matching/rules.py` (29 CMS patient rules +
  E1–E3 embedding rules), `fhir4ds/matching/entity_rules.py` (identity-resource RuleSets).
- Decision engine: `fhir4ds/matching/engine.py` (`match_patient`, `match_fields`).
- Orchestrators: `fhir4ds/matching/ingest.py`, `fhir4ds/matching/corpus.py`,
  `fhir4ds/matching/related_person.py`.
- Model runtime + artifact: `fhir4ds/matching/name_embedding.py` reading
  `fhir4ds/matching/artifacts/name_embed_v1.npz`.
- Gates: `fhir4ds/matching/evaluation/__init__.py` (golden corpus) and
  `fhir4ds/matching/evaluation/onc_gate.py` (ONC regression gate), whose fixture comes from
  `fhir4ds/matching/scripts/fetch_onc_test_data.py` into the gitignored
  `fhir4ds/matching/tests/fixtures/onc/`.
- Tests: `fhir4ds/matching/tests/` (including golden corpus fixture
  `fhir4ds/matching/tests/fixtures/golden_corpus.json`).

## Rules to keep

- First firing rule wins; confidence is always `1 - P(collision)`, never a computed
  posterior (`fhir4ds/matching/engine.py:1-6`).
- Keep the sorted-table contract: rules sort by `(p_collision, rule_id)`; the numeric ids
  are labels, not priority (`fhir4ds/matching/entity_rules.py:130`).
- Determinism doctrine: no wall-clock timestamps in match artifacts; evidence and audit
  JSON are serialized sorted (`fhir4ds/matching/audit.py:10-11`, `fhir4ds/matching/audit.py:78`,
  `fhir4ds/matching/linkage.py:19-22`).
- Linkage keys are canonical (sorted references) — never key by call order
  (`fhir4ds/matching/linkage.py:58-63`).
- In ingest, match BEFORE index (`fhir4ds/matching/ingest.py:74-75`).
- Threshold enforcement only works through `entity_rules.RuleSet` instances, and only for
  non-Patient entities; Patients are exempt (`fhir4ds/matching/entity_rules.py:58-68`,
  `fhir4ds/matching/engine.py:403-406`).
- Band constants in `rules.py` are pinned and rewritten in place by
  `scripts/calibrate_name_embedding.py`; change them via calibration, not by hand
  (`fhir4ds/matching/rules.py`, `scripts/calibrate_name_embedding.py:259-264`).
- An embedding band is evidence only for a pair that may be variants of ONE name. The
  nickname table is the authority: a known nickname of the other side links at any
  length or first letter (Leo/Leon, Bob/Rob). Without that relation, distinct initials,
  a 3-letter-or-shorter side, a mixed-script name, and a given name with another first
  letter are refusals, never a band (`fhir4ds/matching/fuzzy.py::name_variant_band`,
  QA-D14-001, REV2C-008). A nickname-table entry therefore acts in Category-1 too
  (`name_fuzzy_match`); add one only from a cited diminutive list row.
- A placeholder given name (`Babyboy`, `Test Patient` ...) is indexed as `first` so the
  rule-30 sibling guard can see a disagreement, and is stripped from every rule-field
  comparison: it contradicts, it never agrees (`fhir4ds/matching/engine.py::_evidence_values`).
- `evaluate_golden` runs the default table (E1–E3 included); the household-twin fixture
  `tests/fixtures/twin_negatives.json` is its precision 1.0 gate and is regenerated only by
  `python3 -m fhir4ds.matching.scripts.gen_twin_negatives` (self-checks, never hand-edited).
  Its negatives are pairs with NO nickname-table relation; a sourced diminutive is a
  positive there, never a twin negative.
- A veto names a PAIR, not an edge: `build_membership(veto_pairs=...)` never lets the two
  members share a component; `excluded_linkage_edges` reports what that cost; an unindexed
  member raises `ValueError` (`fhir4ds/matching/corpus.py::_components`).
- `match_on_ingest` validates the whole batch before the first write; a malformed Patient
  aborts with nothing linked (`fhir4ds/matching/ingest.py::validated_batch`).
- FHIR `list<string>` elements (`given`, `line`) go through `normalizers.string_values`.
- Public entry points guard the connection with `_conn.require_open_connection`; note
  `fhir4ds/dedup/_conn.py` is an independent copy — don't cross-wire them
  (`fhir4ds/matching/_conn.py:25-34`).

## Traps

- Guards are per-rule skips, not pair negation; missing values never fail a guard
  (`fhir4ds/matching/engine.py:212-219`).
- Ambiguous outcomes count as not-matched in both gates — changing that silently changes
  recall (`fhir4ds/matching/evaluation/onc_gate.py:159`).
- `linkage_id` parsing splits on the first `|`; FHIR id validation in
  `fhir4ds/matching/store.py:46`, `fhir4ds/matching/store.py:90`, `fhir4ds/matching/store.py:120` is what keeps ids separator-free.
- Re-indexing with empty fields wipes prior index rows (`fhir4ds/matching/store.py:96-103`).
- `fhir4ds/matching/fuzzy.py`: distance is restricted (OSA) Damerau-Levenshtein, not the
  full variant; short names (< 5 chars) never edit-distance match
  (`fhir4ds/matching/fuzzy.py:3-5`, `fhir4ds/matching/fuzzy.py:110-111`).
- `name_distance_band` is the raw model measurement and bands almost every pair of
  distinct initials; only `fuzzy.name_variant_band` decides what a rule may use.
- Rule 01's `street_line` is fuzzy (`text_fuzzy_match`, DL <= 1 at >= 5 chars); a
  transposed house number on the same street is within that distance.
- A single-letter given token is an initial (`"V."`, `"V"`); only an undotted letter
  closing a multi-token display string (`"John Smith V"`) is a generation suffix
  (`fhir4ds/matching/normalizers.py::norm_name_parts`).
- `name_embedding.embed` raises `RuntimeError` when degraded — check
  `artifact_available()` first (`fhir4ds/matching/name_embedding.py:216-219`).
- Precision/recall of an empty run score as 1.0 in both gates
  (`fhir4ds/matching/evaluation/onc_gate.py:238-239`).
- Do not turn the onc gate's crash-swallowing or the loader's fail-on-first-bad-line into
  skips; both fail loudly on purpose (`fhir4ds/matching/evaluation/onc_gate.py:191-201`,
  `fhir4ds/matching/scripts/fetch_onc_test_data.py:132-140`).

## Tests

```
python3 -m pytest fhir4ds/matching/tests -q
```

Do not run it here. The ONC-gate tests need the fetched fixture; without it they skip
upstream of `fhir4ds/matching/evaluation/onc_gate.py`.

