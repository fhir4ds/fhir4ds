# Invariants and doctrine — fhir4ds/dedup

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Not auto-loaded into any agent's context.

| id | title | status |
|---|---|---|---|
| S117 | Resource Dedup — duplicate-id doctrine + membership guard (v0.0.26 D15 SKEPTIC, 2026-11-22) |  |
| QA-D15 | Resource Dedup — value / identity / temporal-subsumption rules (v0.0.33 D15, 2026-12-31) |  |

<a id="S117"></a>

## Resource Dedup — duplicate-id doctrine + membership guard (v0.0.26 D15 SKEPTIC, 2026-11-22)

- **`(resourceType, id)` is the corpus resource identity.** Every dedup
  bookkeeping structure (union-find parents, encounter feature maps,
  component-edge maps, `records_by_rid`) keys on rid, so duplicate ids in one
  corpus fabricated clusters with zero pair evidence and made results depend
  on input order. `dedup_pass` and `encounter_pass` now collapse duplicate-id
  resources deterministically to the smallest `json.dumps(sort_keys=True)`
  form (the `MedicationIndex` precedent); stats carry
  `duplicate_id_resources`. `_partition_internal` returns `component_edges`
  as a list PARALLEL to `multi_groups` (never key edge evidence by rid).
- **Falsy `membership` masters never group strangers**: a blank/whitespace
  master id falls back to patient-identity grouping in `encounter_pass`
  (cross-patient merge is the hard invariant). In-repo producers
  (matching `build_membership`) emit union-find roots, never blanks.
- Pinned (NOT A BUG): reference-resolved medication concepts are a HYBRID
  tier — `code_fallback="off"` (canonical-only) never merges through them
  while still counting `reference_resolved_records`. Patient-less coded
  resources (patient_ref None) may merge on code+date+value equality — the
  unknown-patient bucket is one epistemic group (the Encounter strategy
  differs because its only signal is temporal). EMER hard-negative veto
  boundary: gap > 2h (exactly 2h is neither candidate nor veto); overlap
  containment >= 0.80 and adjacency gap <= 15m are inclusive.

<a id="QA-D15"></a>

## Resource Dedup — value / identity / temporal-subsumption rules (v0.0.33 D15, 2026-12-31)

- **A Quantity value is a Decimal at scale 8** (the CQL engine rule,
  `_CQL_DECIMAL_SCALE` in `fhir4ds/cql/duckdb/udf/quantity.py`). The value
  key is the converted value at scale 8 in the canonical unit closest to 1;
  rounding to 2dp after conversion merged every mass below 5 mg
  (QA-D15-001). FHIR R4 `Observation.valueQuantity.comparator` is part of the
  fact: a threshold is not the measurement (QA-D15-004). R4 defines no
  separate precision element — precision is the decimal's own digits.
- **A value CodeableConcept is its canonical `(system, code)` set** — the
  identity rule of resource codes (`codes.py`); `Coding.display` and
  `CodeableConcept.text` are not identity (FHIR R4 Coding: a code is
  meaningful only with its system). A coding without a usable system never
  bridges with a system-ful one (QA-D15-002).
- **`dedup_id` is a function of the sorted `(resourceType, id)` pairs**
  (S117 identity), so a cross-type id collision can never replace a Linkage
  row (QA-D15-003). Persisted state of the earlier scheme (bare rids,
  0.0.32 or before) is refused, never merged into:
  `linkage.refuse_legacy_linkage` raises `LegacyLinkageError` naming the
  remedy (rerun from the source after `delete_linkage(conn)`); see
  `fhir4ds/dedup/AGENTS.md` (REV2C-006).
- **Subsumption is not transitive through an imprecise row.** A MONTH/YEAR
  row joins a cluster only when the interval common to all members stays
  non-empty; a YEAR row that absorbed `2024-03` refuses `2024-06`
  (QA-D15-006). Consequence: the golden-corpus case
  `condition_year_subsumption` must be a NESTED chain (YEAR + one month),
  never YEAR + two different months.
  Recorded policy: [ADR 0019](../adr/0019-an-imprecise-date-does-not-bridge-two-precise-dates-that-contradict-each-other.md)
  (FHIR R4 `date`/`dateTime` reduced precision `YYYY` / `YYYY-MM`; a cluster is consistent
  only while one instant could satisfy every member; REV2C-009).
- **FHIR-valid boundary dates never abort a run.** Spans ending past
  `9999-12-31` clamp to `MAX_INSTANT`; instants below year 1 (positive
  offset) clamp to `MIN_INSTANT`; every rendered instant carries a 4-digit
  year (QA-D15-005).

