# 0012. The workload contract is separate from the finding model

**Status:** accepted (AMUX-308).

## Context

A data-quality report lists findings: a record, an element, a rule, a patient.
A measure author asks a different question — "does this data hold what my
measure reads?" — and a data-quality team asks "which of these findings could
change a measure's answer?". The two could be answered by teaching the finding
model about workloads (a finding rule per requirement, a join table of
requirements to rules), or by deriving the workload's needs independently and
projecting them onto findings.

Workload needs come from CQL and its included libraries, with functions
inlined into every caller; they are many (319 requirements and 54 gaps for one
QI-Core measure), they change with every measure revision, and a finding rule
names a check, not a FHIR element a measure reads. Findings are also produced
by three different mechanisms (feed checks, rubric SAMs, dedup clusters), only
some of which name an element a requirement could be matched on.

A further question was whether "is this patient counted by the measure?" could
be answered by the relevance projection alone. It cannot: a projection says
the patient has the kind of record a requirement reads, not that the
conjunction of every requirement holds; only evaluating the measure decides
that, and the public `fhir4ds.evaluate_measure` is known to give wrong flags
on 6 of 33 CMS50 patients (the conformance-harness shape is faithful).

## Decision

1. **The workload contract is a separate, versioned data structure**
   (`fhir4ds/workload/contract.py`, schema version 1), derived from the CQL by
   a pure extractor, holding no SQL and no patient data. The quality report
   reads its assessment as mappings and **projects** it onto findings
   (`Finding.workloads`); nothing merges into the finding model. One contract
   answers on many snapshots; one finding is projected onto many workloads.
2. **Relevance is a projection with four states** (`potential`,
   `no_matching_record`, `unscoped`, `unavailable`) and is computed from the
   patient, the resource type and the element path alone. A predicate row is
   "records satisfying this requirement alone" and is never called eligibility.
   `unavailable` is written when the assessment could not answer the
   requirement (its value set was not loaded, its predicate is not evaluable):
   "not measured" must never be reported as "measured, no match" (INV-8).
3. **Population membership is a separate field** (`membership`:
   `in_population` / `not_in_population`) that exists only when a **baseline
   run** evaluated the workload's populations on the snapshot. Without a
   baseline run relevance is coarser than "in population" and the report must
   label which of the two it is showing; a patient the baseline has no row for
   gets `None`, never a default.
4. **Replay writes the four-state impact.** A replay applies a proposed change
   from a small, explicit edit vocabulary to an in-memory copy of the snapshot
   (the file is attached read-only and hash-checked) for one finding at a time
   and compares the population flags before and after:
   `potential` (no change proposed, the finding may matter), `replay_confirmed`
   (a flag moved), `no_change` (no flag moved) and `undetermined` (an edit
   outside the vocabulary or a failed evaluation; the error is recorded, never
   defaulted). It is written into the `measure_impacts` the report already
   accepts; only a failing baseline run raises.
5. **The evaluation used for the baseline and the replays is the
   conformance-harness shape** (`CQLToSQLTranslator` +
   `prepare_population_metadata` + `translate_library_to_population_sql`),
   not the public `fhir4ds.evaluate_measure`.
6. **The listing for measure authors is generated from the contract and never
   hand-edited**, so it cannot drift from what the assessment uses.
7. **`fhir4ds/cql` is not modified**; its parser, translator and profile
   registry are used read-only.

## Consequences

- The report is identical with and without workloads except for one added
  `workloads` column and the added files (INV-4); every pre-existing
  `finding_id` is stable, so a stored no-workload output still matches.
- A new workload is a new contract file; no finding rule changes. A new
  finding mechanism is projected by its resource type and element path alone.
- What the contract cannot carry is visible as a `CoverageGap` with a fixed
  reason (QI-Core model extensions such as `Patient.race` land there), never
  silently dropped; the extractor raises when its own conservation check fails.
- "In population" costs a measure evaluation (M0 measured ~0.6 s for the whole
  CMS50 case set, ~0.35 s per replayed patient); the report works without it
  and says so.
- An edit the vocabulary does not cover yields `undetermined`; extending the
  vocabulary is a deliberate change to `fhir4ds/workload/replay.py`, with a
  hand-authored expected case per op.
- Every derived artifact (baseline, assessment, report projection) carries one
  identity envelope: workload id and version, contract hash, snapshot identity
  (the file's sha256, or a name the caller gives an in-memory connection), loaded
  value-set URLs. A boundary that joins two artifacts refuses a mismatch by field
  name rather than merging them; an older artifact without the envelope is refused.
- A replay edit never changes a resource's identity (type, id) or moves it to
  another patient: the vocabulary is single-patient, so such an edit is
  `undetermined` with the reason, never a counterfactual population change.
- Two CQL walkers now exist by decision (this package and AMUX-309's
  `testgen`); a parser change must be reflected in both.

See [fhir4ds.workload](../architecture/fhir4ds__workload.md) and
[fhir4ds.piqi](../architecture/fhir4ds__piqi.md).
