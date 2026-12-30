# fhirpath — v0.0.31 evolution FIX phase (2026-12-28, R1-FHIRPATH)

Area: `fhir4ds/fhirpath/**`, `extensions/fhirpath/src/**`. Native binaries were NOT
rebuilt in this phase; every native-side fix is in source and fails on the stale 1.5.6
bundle until the release engineer rebuilds the slots.

## Fixed

| id | fix |
|---|---|
| QA-D01-002 (HIGH) | `parser.cpp`: a root-less `ofType(...)` is now an `OfTypeCall` (implicit context input) instead of a plain `FunctionCall`. |
| QA-D01-001 (MEDIUM) | `invocations/datetime.py`: explicit-precision boundaries return `FP_Date`/`FP_DateTime`/`FP_Time`; digit-precision thresholds aligned with native. |
| QA-D01-003/004/011 (LOW) | wrong-typed precision, Boolean input and multi-item input are empty on both engines (`datetime.py`, `evaluator.cpp` `fn_lowBoundary`/`fn_highBoundary`). |
| QA-D01-007 (LOW) | precision-0 Decimal boundary renders without `.0` (`FP_IntegerPrecisionBoundary`, `udf.py`). |
| QA-D01-005 (LOW) | `evaluator.cpp::currentTime()` floors a pre-1970 evaluation instant. |
| QA-D02-001 (MEDIUM) | multi-item `~` uses a perfect matching (`equality.py::_perfect_matching`, `evaluator.cpp` multi-element equivalence). |
| QA-D02-002 (MEDIUM) | cross-unit Quantity `~` in exact Decimal (`evaluator.cpp::exactCrossUnitQuantityState`); the Python fallback (strict `<` at the half-width) was spec-correct and is unchanged. |
| QA-D02-003 (LOW) | `equality.py::_child_equality`: a non-convertible primitive leaf makes a complex `=` false; Quantity unit uncertainty still propagates as empty. |
| Time rendering | the native Time boundary no longer emits `T` (`formatDateTimeBoundary`), matching the Time literal shape of both engines. |

## Deferred (LOW)

QA-D01-006 (uint64 JSON integers wrap in native), QA-D01-008 (U+0000 in strings: ~46 `yyjson_get_str` sites), QA-D01-009 (`$this.$this`, `FHIR.<type>` namespace: parser + TypeInfo decision), QA-D01-010 (28-digit Decimal parity of UCUM arithmetic), QA-D02-004 (defineVariable scope in union branches / lambda shadowing: semantics decision across both engines).

## Validation

`fhir4ds/fhirpath/tests` + `fhir4ds/fhirpath/duckdb/tests`: 2463 passed, 7 failed — all
seven assert the rebuilt native binary (Time `T`, root-less `ofType`, boundary validation,
matching, cross-unit boundary, pre-epoch instant) and pass on the fallback. Official R4
runner (pure Python): 1028/1038; the ten boundary cells compare `@`-prefixed fixture text
against a now-typed value, `compare_single_output` needs the two-line `@`/`@T`
normalisation (verified 1038/1038 with a patched copy of the runner).
