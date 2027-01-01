# Resource dedup — release v0.0.33 (evolution FIX phase, engineer I "dedup")

2026-12-31 — remediation of the D15 QA sweep (`qa_handoff_d15.md`), file area `fhir4ds/dedup/**`.

- QA-D15-001 (HIGH): the value key rounded to 2dp after conversion into the first canonical
  unit, so 1 mg and 4 mg shared `0.00|g`. Keys are now the converted value at scale 8 in the
  canonical unit closest to 1 (`values.py::_quantity_key`).
- QA-D15-002: `valueCodeableConcept` keyed on the bare first code; now the canonical
  `(system, code)` set (`codes.py::concept_keys`).
- QA-D15-003: `survivor_dedup_id` hashed bare rids; now the sorted `(resourceType, id)` pairs.
- QA-D15-004: `Quantity.comparator` is part of the value key.
- QA-D15-005: `9999` / `9999-12` / `9999-12-31` aborted the whole corpus (span end outside the
  `datetime` domain); instants clamp to the domain sentinels and render with a 4-digit year.
- QA-D15-006: a YEAR row bridged two different MONTH rows; a cluster is now represented by
  the INTERSECTION of its member spans (`pipeline.py::_cluster_core`).
- Resolved (orchestrator): the golden generator (`scripts/gen_dedup_golden.py`, `condition_year_subsumption`)
  encoded the false merge; the `-09` row is now a `condition_year_bridge` hard negative, fixture
  regenerated and the baseline re-recorded (72 negatives, 202 pairs; all metrics 1.0).
  1.0 under the fix.
- Follow-ups (design decisions, not fixed): QA-D15-007 (user-guide text in `web/`), 008
  (lot/site on same-instant Immunizations), 009 (history-bundle versions).

Measurements: `../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_dedup.md`.

## Second code review (REV2C, 2027-01-01)

- REV2C-006: persisted `dedup_linkage` state written by 0.0.32 or earlier (bare-rid ids) is
  refused, never mixed with the new ids: `linkage.refuse_legacy_linkage` raises
  `LegacyLinkageError` naming the remedy; `run_dedup`, `run_encounter_dedup` (a caller's
  connection) and `upsert_dedup_linkage` call it. Migration note in `fhir4ds/dedup/AGENTS.md`,
  a Breaking-changes bullet in the release notes (`tests/test_dedup_r3_legacy_linkage.py`).
- REV2C-009: the year-bridge policy is [ADR 0019](../adr/0019-an-imprecise-date-does-not-bridge-two-precise-dates-that-contradict-each-other.md),
  referenced from `fhir4ds/dedup/AGENTS.md` and `docs/reference/invariants-fhir4ds__dedup.md`.
