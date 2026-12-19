# 0005. A profile-qualified retrieve is a `meta.profile` membership test, and strict profile mode is on by default

**Status:** accepted (historical decision, extracted from the root AGENTS.md on 2026-12-18)

## Context

A retrieve written against a profile such as `[USQualityCore.MedicationRequest: ...]` has to decide whether "profile" means "the resource declares this profile" or "the resource is of this base type". US Core and QI-Core distinguish paired profiles (for example two Condition profiles with the same base type), which only `meta.profile` can tell apart.

## Decision

- A profile-qualified retrieve is a membership test: the generated CTE requires the profile canonical in the resource's `meta.profile`. This is an explicit mode, `strict_profiles`, default `True`, on `CQLToSQLTranslator`, `translate_library_to_sql`, `translate_cql`, `evaluate_measure` and the DQM CLI (`--no-strict-profiles`). Included-library translators inherit it.

- In strict mode a resource with no `meta.profile` fails a profiled retrieve (the membership test is NULL and the row is dropped). With the flag off the conjunct is omitted and the retrieve matches the base resource type.

- The negation-profile exclusion is never gated, and only the 65 profiles marked `meta_profile_filter: true` in `fhir4ds/cql/resources/profiles/uscore-usqualitycore-profiles.json` are membership-tested; base profiles match every resource of their type.

## Consequences

- Do not relax the filter to recover the measures that non-strict mode gets wrong, and do not add a fallback that guesses profile membership from `Condition.category`. `meta.profile` is the single source of truth.

- The cost of switching it off is measured: us-core 67/73 against 73/73 strict, qi-core 45/47 against 47/47. The six us-core regressions are the standard working, and the fixtures test them deliberately.

- Pinned by `fhir4ds/cql/tests/integration/test_profile_strict_mode_rows.py`.

## Source (verbatim)

<a id="S100"></a>

## STRICT PROFILE MODE — `meta.profile` membership is ON by default (2026-11-11)

A profile-qualified retrieve (`[USQualityCore.MedicationRequest: …]`,
`[USCore.BodyWeightProfile: …]`, `[ConditionProblemsHealthConcerns: …]`) is a
**membership test**, not a type hint: the generated CTE requires the profile
canonical in the resource's `meta.profile`. That behaviour is now an explicit,
user-facing mode rather than an implicit rule.

- **Flag:** `strict_profiles: bool = True` on `CQLToSQLTranslator`,
  `translate_library_to_sql`, `translate_cql`, `evaluate_measure`, and the DQM
  CLI (`--no-strict-profiles`). Included-library child translators and every
  per-library context inherit it, so a profiled retrieve inside `FHIRHelpers`
  or `QICoreCommon` behaves exactly like one in the caller.
- **ON (default):** profile-qualified retrieves emit
  `list_contains(from_json(json_extract(r.resource, '$.meta.profile'),
  '["VARCHAR"]'), '<canonical>')` OR-chained across registry alternate
  spellings. A resource with **no** `meta.profile` yields NULL from that
  membership test, and a NULL WHERE drops the row — so unlabelled data is
  invisible to a profiled retrieve. That is the correct US Core / QI-Core
  reading, and it is what US Quality Core relies on to keep its **paired**
  Condition profiles apart.
- **OFF:** the conjunct is omitted and the retrieve matches the base resource
  type. Intended for data that does not populate `meta.profile`.
- **Never gated:** the negation-profile EXCLUSION
  (`meta.profile IS NULL OR NOT (list_contains(...))`). It only removes
  not-done resources and already tolerates a missing `meta.profile`, so
  disabling strict mode cannot surface a `*notrequested` / `*notdone` record as
  positive evidence. Pinned by
  `fhir4ds/cql/tests/integration/test_profile_strict_mode_rows.py`.
- **Only the 65 named profiles** marked `meta_profile_filter: true` in
  `fhir4ds/cql/resources/profiles/uscore-usqualitycore-profiles.json` are
  membership-tested. Base profiles (plain `[Condition]`, base
  `us-quality-core-condition`) are deliberately exempt and match every
  resource of their type.

**Non-strict is a real trade-off, and the CMS 2025 data shows the cost.** Full
`--suite us-core` tally: strict **73/73 PERFECT**; `--no-strict-profiles`
**67/73**, mean accuracy 99.78%. The six regressions are all over-inclusion —
5 of them false-positive Denominator Exclusions:

| measure | strict | non-strict |
|---|---|---|
| CMS22 | 100.0% | 93.2% |
| CMS155 | 100.0% | 97.1% |
| CMS832 | 100.0% | 97.3% |
| CMS138 | 100.0% | 97.9% |
| CMS108 | 100.0% | 99.3% |
| CMS72 | 100.0% | 99.4% |

The same relaxation costs the QI-Core suite: `--suite qi-core --no-strict-profiles`
is 45/47, regressing the same two families (CMS72 99.4%, CMS832 97.1%).

**The six regressions are the standard working, not a bug to chase.** The
fixtures test this deliberately, in both directions. CMS22 ships an explicit
paired matrix — same hypertension value set (`2.16.840.1.113883.3.600.263`,
which does contain SNOMED `10725009`), differentiated ONLY by `meta.profile`:

| test case | Condition profile | expected DENEX |
|---|---|---|
| `DENEXPass/HypertensionBeforeEnc` | `condition-problems-health-concerns` | **1** |
| `DENEXPass/HTNOneDayBeforeEnc` | `condition-problems-health-concerns` | **1** |
| `DENEXFail/HypertensionAfterEnc` | `condition-encounter-diagnosis` | **0** |
| `DENEXFail/HypertensionDuringEnc` | `us-quality-core-enounter-diagnosis` (fixture typo) | **0** |

Mechanisms behind the other four, all the same class and each verified by
diffing the generated SQL/CSV between modes:

- **CMS72** (`9f4bc5cc`): the tPA-prior-to-arrival retrieve
  `[ConditionProblemsHealthConcerns: "Intravenous or Intraarterial Thrombolytic
  tPA Therapy Prior to Arrival"]` (single-code VS, ICD-10 `Z92.82` "status post
  administration of tPA … prior to admission") picks up a Condition tagged
  `condition-encounter-diagnosis` → `Denominator Exclusions` `[]` →
  `['Encounter/b82aaea4…']`.
- **CMS108** (`23f1ece5`): a Condition tagged the **abstract base**
  `us-quality-core-condition` (code `1001000119102`) is matched by the
  "prior or present diagnosis of atrial fibrillation" retrieve → `Numerator`
  `[]` → `['Encounter/daa71c31…']`.
- **CMS832** (`fcb1c94b`): same abstract-base tag, code `100801000119107`, which
  **is** in "Obstetrics and VTE Obstetrics". `encounterDiagnosis().code in
  "Obstetrics…"` starts firing, so `where not (...)` drops the encounter from
  Initial Population — the one case that moves the other way (under-inclusion;
  a `where not` gains a match).
- **CMS138** (`4e4e6417`): an Observation tagged base `us-quality-core-observation`
  is matched by the `us-core-smokingstatus` retrieve → `Numerator 1` and
  `Denominator 2` false → true.
- **CMS155** (`055edb62`): the patient's **`us-core-bmi`** Observation (LOINC
  `39156-5`) is also matched by the `pediatric-bmi-for-age` retrieve, because
  sibling BMI/vital-sign profiles share the same codes → `Numerator 1` false →
  true.

A base-only-tagged Condition/Observation is not a valid instance of any
concrete US Quality Core sub-profile, which is exactly what the strict filter
encodes.

**Do NOT "fix" these by relaxing the filter, and do not add a "category
fallback" that guesses profile membership from `Condition.category`** — that
re-implements the membership rule with data-dependent semantics and would break
`meta.profile` being the single source of truth.

Note: 10 measures contain resources with **no** `meta.profile` at all
(CMS1017 42 Organizations, CMS177 17 Conditions/17 Encounters, CMS108 4
Procedures, …) and strict mode is still 100%, so no current expectation depends
on including an unlabelled resource in a profiled retrieve. Fixture defect worth
reporting upstream (inert here): `DENEXFail/HypertensionDuringEnc` misspells the
profile `us-quality-core-enounter-diagnosis` (missing `c`), which makes that
Condition invisible to *every* Condition retrieve; the expected DENEX of 0 still
holds, but the case is not exercising what its name claims.

Verification on the strict-mode tree: `--suite us-core --skip-errors` 73/73,
`--suite qi-core --skip-errors` 47/47, CQL conformance 1706/1706.
