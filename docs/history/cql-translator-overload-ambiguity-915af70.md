# CQL translator — an ambiguous overload call is a translation error (cql-tests pin refresh 2026-12-29)

Loop: `bug_fix`, cql-tests corpus pin `915af70`. Issue BUGFIX-002 (MEDIUM, translator).
Dated record; the rule lives in `fhir4ds/cql/AGENTS.md`.

## What was wrong

`CqlOverloadMatching.xml::AmbiguousOverload` (version 1.5, `<library invalid="semantic">`):

```cql
define function A(foo Long): 'LongOverload'
define function A(foo Decimal): 'DecimalOverload'
define output: A(1)
```

The engine emitted `'DecimalOverload'`: the by-name lookup returned the last-declared
overload. `overload.choose_overload` already raised on a provable tie, but the call-site
policy `overload_call.choose_call_overload` answered `None` on any tie, and the lowering
sites fell back to the by-name record.

## Spec

CQL Developer's Guide §Function Resolution: "the least converting signature is chosen …
If multiple signatures have the same number of required conversions, an ambiguous
resolution error is thrown, and the author must provide an explicit cast or conversion
to resolve the ambiguity." §Conversion Precedence / Table 9-E list Integer→Long and
Integer→Decimal as equally ranked implicit conversions, so `A(1)` ties.

## Fix

- `fhir4ds/cql/translator/overload.py`: the error text moved into
  `ambiguous_call_error(...)`, shared by `choose_overload` and the call-site policy.
- `fhir4ds/cql/translator/overload_call.py`: `choose_call_overload(..., strict=True)`
  raises that `TranslationError` when the tied candidates convert equally AND declare
  types the value model can tell apart (`_is_provable_ambiguity`). Ties caused by
  unknown argument types or indistinguishable declared types still answer `None`.
- `fhir4ds/cql/translator/expressions/_functions.py`: the two non-fluent lowering
  sites pass `strict=True`. The dependency-graph pass (`translator.py`), the read-only
  type map, the nested-call inliner and fluent calls (receiver not ranked) stay
  non-strict.

Deliberately NOT made strict: the `NO_CANDIDATE` outcome. The type model does not know
author-declared implicit conversions (`define convert`, model conversions), so "no
candidate" here is not proof that the spec has no candidate.

## Verification

- `fhir4ds/cql/tests/unit/test_overload_resolution.py`: 3 failing-first ambiguity
  cases (2 candidates, 3 candidates with one dominated, two-argument tie) and 9
  non-ambiguous resolutions (exact Integer over Decimal, exact Decimal via `1.0`,
  Integer→Decimal when only Decimal exists, exact Long via `1L`, simple beats class
  conversion, a non-candidate dropped, `convert` resolves the family, declaration
  order), plus the not-provable tie.
- `fhir4ds/cql/tests/unit`: 2592 passed (DuckDB 1.5.6, Python 3.10).
- Real libraries: translating every `.cql` under `tests/data/dqm-content-cms-2025` and
  `tests/data/ecqm-content-qicore-2025` gives identical before/after tallies (0
  ambiguous either way).
