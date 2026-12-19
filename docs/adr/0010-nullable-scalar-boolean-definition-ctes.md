# 0010. Preserve nullable scalar Boolean definition CTE values

**Status:** implemented, independent review complete, pending merge approval (FHIR4-143, PR #90)

## Context

Predicate Boolean definitions historically emitted patient rows only when their expression
was true. The encoding supported efficient population joins but lost the distinction between
false and unknown when a later CQL definition read the predicate. FHIR4-104 introduced
value-bearing CTEs for Boolean selectors and navigation. FHIR4-143 completes the scalar
Boolean migration, including ordinary predicates and full audit evaluation.

CQL 1.5.3 Appendix B defines three-valued logical results. For a subject-based measure,
[HL7 CQM IG 2.0.0, requirement 3.10(2.a)](https://hl7.org/fhir/uv/cqm/en/measure-conformance.html)
interprets a null population criterion as false.

## Decision

- Represent every patient-scalar Boolean definition with `(patient_id, value BOOLEAN)`.
  Preserve the nullable value in local, forward and included-library references.
  `DefinitionMeta.is_scalar_boolean` identifies the physical scalar Boolean contract.
  `is_predicate_boolean` identifies predicate wrapping and its audit evidence handling.
- Convert null to false at population membership with `COALESCE(value, FALSE)`.
  Keep the nullable value in full audit pre-compute CTEs and preserve evidence through
  the final audit projection. Included aliases retain source evidence and local aliases
  retain their evidence breadcrumbs. The population SQL API accepts `membership_columns`,
  a collection of output aliases. The default treats every Boolean output as a membership
  criterion. DQM supplies its actual population aliases, and arbitrary CQL evaluation supplies
  an empty collection. A definition may serve both roles in a single query. Stratifiers,
  supporting evidence and arbitrary CQL values retain null in normal and audit output.
- Keep independent existence semantics for list and resource-row definitions. Preserve
  patient correlation across set operations and distinguish scalar null tests from
  multi-row existential checks.
- Type Boolean results explicitly at the CTE producer. Read the value directly from
  guaranteed unique patient rows, avoiding redundant casts and ranking where possible.

## Consequences

CQL expressions can distinguish false from unknown and use that distinction in negation,
comparisons, null tests and `Coalesce`. Population membership remains Boolean. Normal and
full audit evaluation share the same semantics, with evidence retained.

The physical plan can use scalar joins for value reads. Paired Synthea verification checks
content digests and end-to-end execution as well as plan shape. Regression tests cover
Python, native and no-Python evaluation. The verification record describes the measured
results and the audit membership corrections awaiting review.

See [current CQL invariants](../reference/invariants-fhir4ds__cql.md#FHIR4-143) and
[the verification record](../history/2026-12-18-fhir4-143-verification.md).
