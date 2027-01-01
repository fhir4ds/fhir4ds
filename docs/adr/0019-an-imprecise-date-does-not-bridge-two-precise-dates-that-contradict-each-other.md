# ADR 0019: an imprecise date does not bridge two precise dates that contradict each other

Date: 2027-01-01 · Status: accepted · Review: REV2C-009 (v0.0.33, second code review); fix QA-D15-006

## Context

FHIR R4 `date` and `dateTime` allow reduced precision: `YYYY` and `YYYY-MM` are valid
values alongside full dates and instants (`datatypes.html#date`, `datatypes.html#datetime`).
A value written as `2024` is consistent with every day of 2024; `2024-03` with every day of
March 2024. The package's precision gate is a hard 1.0: any false merge fails, including on
unlabelled pairs (`fhir4ds/dedup/evaluation/__init__.py`, `fhir4ds/dedup/AGENTS.md`).

Until v0.0.33 the OTHER escalation (`fhir4ds/dedup/pipeline.py::_escalate_other`) represented
a cluster by the UNION of its members' spans and let an imprecise row join the first cluster
whose union contained it. After `2024` (a year) had joined `2024-03`, the union was still the
whole year, so `2024-06` joined too: one Condition whose onset was asserted in March and
again in September, of the same code for the same subject. That is a false merge under the
precision gate.

The v0.0.33 fix represents a cluster by the INTERSECTION of its members' spans
(`_cluster_core`) and lets a MONTH/YEAR row join only while that intersection stays
non-empty (`_subsumes`). The QA sweep found the fix correct; the second code review
(REV2C-009) found the missing half: the golden generator (`scripts/gen_dedup_golden.py`,
`condition_year_subsumption`) had been changed in the same release to label the `-09` row a
hard non-duplicate (`condition_year_bridge`, 12 former positives became negatives, 214 to
202 positive pairs). That label is a policy choice, not a labelled fact, and a golden
regenerated to agree with the engine cannot detect a regression of the choice on its own.

## Decision

- A cluster of resources whose date is compared is consistent only when one and the same
  instant could satisfy every member. A reduced-precision value therefore joins a cluster
  only while the interval common to all members is non-empty; the common interval never
  widens when a member joins.
- Consequently a YEAR-level row joins at most ONE MONTH-level row per (subject, code,
  category) partition, and repeated values of the SAME month still merge with it. A second,
  different month is another resource, never a duplicate of either.
- `condition_year_bridge` (YEAR + month A versus month B of the same code and subject) is a
  hard negative in the golden corpus. The label records this decision; it is not an
  observation from a labelled dataset.
- Subsumption remains transitive only among values of the same precision and among nested
  values that do not contradict each other (YEAR + `2024-03` + `2024-03-05`).

## Consequences

- Precision stays 1.0 with one rule and no special case for the bridge shape; the previous
  test `test_year_absorbs_multiple_months` pinned the false merge and was replaced by
  `test_year_does_not_bridge_two_different_months` and
  `test_year_absorbs_repeated_same_month` (`fhir4ds/dedup/tests/test_dedup_slice2.py`),
  plus `TestSubsumptionNotTransitive`
  (`fhir4ds/dedup/tests/test_dedup_v0033_dom15_fixes.py`).
- The golden corpus cannot detect a regression of this policy by itself, because its
  labels for the bridge shape come from this decision. The unit tests above are the guard;
  a future change to the policy must change them, this ADR and the generator together.
- Recall cost: a YEAR-level Condition that truly is the same episode as two MONTH-level
  Conditions with different onsets is no longer merged. That case cannot be distinguished
  from the false merge by the data, so the precision gate decides it.
- Known limits left as recorded follow-ups (not changed here): same-instant
  Immunizations with different lot or site (QA-D15-008); history-bundle versions
  (QA-D15-009).
