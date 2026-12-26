# 0017. A missing field is observed, its value is a candidate, and only a replay confirms

**Status:** accepted (FHIR4-191, AMUX-351, approved by Joel 2026-12-24).

## Context

The workload tool finds why a measure gives a patient the wrong result and
replays a corrected version of the data to confirm the cause. It treated a
WRONG value and a MISSING value differently. A wrong value was a finding, an
authored `set_field` edit, and a replay that moved the population flag. A
missing required field was a dead end: the finding said `no_matching_record`
and nothing else, no candidate existed as a tool concept, and `set_field`
refused the absent field (`field 'status' is not present`). On RT-C's smoke
workload and on the official CMS125 mammogram with its `status` removed, the
numerator was false and the tool stopped there.

The RT-C agent's condition, accepted with the change: observed coverage,
candidate relevance and confirmed population change are three separate things
and are never blended. A proposed value for a missing field has no wrong value
to reason from, so it must not be shown with the confidence of a correction
that replaced an observed value.

## Decision

1. **Three categories, never blended, never summed.**
   - OBSERVED — what the data shows: a field a requirement names is absent on
     a record (`AbsentField`: resource type, `Type/id`, element path,
     `missing_key` / `json_null` / `empty_value`, the first missing prefix, the
     patient's counts and baseline flags).
   - CANDIDATE — what the tool proposes: one value per observed record,
     derived ONLY from the requirement's typed `PredicateValue` (a literal, the
     first declared list member, a named code, or a member of a LOADED
     expansion) and labelled `proposed`. Never found, recovered or inferred
     from the data.
   - CONFIRMED — what a replay proved: exists only after a replay, only for
     flags that moved, and for a candidate only as it predicted.
2. **`CANDIDATES.json` (schema 1)** is a separate artifact with `observed` and
   `candidates` arrays and no `confirmed` key; `fhir4ds workload candidates`
   writes it under a `WorkloadIdentity`.
3. **A candidate's value is validated against the field's FHIR type**
   (`field_values.validate_field_value`, the type read from
   `FHIRSchemaRegistry` by `(resource_type, element_path)`). A pinned table of
   FHIR type codes gives the accepted JSON shape; everything else is refused
   with the reason. INV-10 grows by a type table, not by an element.
4. **A candidate states its `sufficiency` before any replay** (`alone`,
   `with_other_absent_fields`, `blocked_by_present_values`, `unknown`): the
   proposal is never suppressed because of a sibling, and absent siblings whose
   own values are derivable are merged into the candidate's ops so the replay
   verifies their combined effect.
5. **`add_field`** joins the edit vocabulary, appended last: it adds ONE
   absent field. Present (JSON null included), absent parent, path ending in
   an index, unknown or unsupported type, a value not valid for the field, and
   the same path twice in one list are each refused with the reason.
6. **`IMPACTS.json` is schema 2:** the four legacy keys are unchanged in every
   item, new keys sit beside them, `confirmed` holds only items whose
   `confirmation` is `confirmed`, and `counts` is three sibling objects.
   `ReplayResult.measure_impacts()` is unchanged.
7. **The report** gains an optional `--candidates`: a last `workload_candidates`
   column, an `evidence` object in `findings.json`, and three HTML sections
   with bound wording. An added value is always called a witness. Without
   `--candidates` every output is byte-identical.

## Consequences

- A new artifact and command; the impacts file is versioned (a version-1
  mapping is still read).
- `set_field`, the finding model, the relevance projection
  (`no_matching_record`) and the existing replay states are unchanged.
- A candidate's `basis` (`added_value` versus `replaced_value`) says how its
  value was reasoned; the operation says how it is written (a JSON-null key is
  written by `set_field`).
- `set_field` does not type-validate its value (out of scope; its own card).
- A requirement that is `partial` produces no observed record and no
  candidate: its failure cannot be called an absence.
- A value-set witness is the first member in sorted `(system, code)` order,
  never expansion-file order, so two runs propose the same value.
