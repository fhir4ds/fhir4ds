# Invariants and doctrine — fhir4ds/operations

<a id="FHIR4-143"></a>

## Nullable Boolean values and population interpretation

`translate_cql` uses an empty `membership_columns` collection when translating arbitrary
CQL evaluation. `evaluate_library` and `evaluate_snippet` return nullable Boolean values.
The Boolean population field of `explain_patient` reports membership, while an audited
definition's `result` retains null. `run_tests` distinguishes missing columns from existing
null values. A population case interprets null as false; a definition case expecting a
Boolean cannot match null. The browser executor follows the same rules, as pinned by
`test_evaluate_library_preserves_nullable_boolean_values` and the cleanroom
`tests/unit/parity.test.ts` cases.
