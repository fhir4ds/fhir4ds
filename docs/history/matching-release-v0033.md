# Patient matching — release v0.0.33 (evolution FIX phase, engineer D)

2026-12-31 — remediation of the D14 QA sweep (`qa_handoff_d14.md`), file area `fhir4ds/matching/**`.

- QA-D14-001 (HIGH): E1–E3 linked same-DOB, same-household twins whose given names merely
  fell in an embedding band (distinct initials band `tight` 87.6% of the time). The engine now
  admits a band only through `fuzzy.name_variant_band`. Added the household-twin fixture
  `tests/fixtures/twin_negatives.json` and made `evaluate_golden` run the default table.
  Three existing tests swapped their vehicle name pair for a genuine variant pair
  (assertions unchanged).
- QA-D14-002: placeholder given names no longer pass the rule-30 sibling guard vacuously.
- QA-D14-003: typed FHIR `list<string>` boundary; ingest batches validate before the first write.
- QA-D14-004: vetoes apply transitively and are reported (`excluded_linkage_edges`).
- QA-D14-005, 008, 010: street-line comparator for rule 01; "V." is an initial; docstring.
- Deferred by instruction: D14-006/007/009/011. Open: recalibrate `BAND_U_VALUES` with
  same-anchor household-twin negatives (residual: Mary/Myra-class pairs still band).

Measurements: `../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_matching.md`.

## Round 3 (2027-01-01, engineer Q4 "matching_r3") — REV2C-008

- The round-1 variant veto refused every non-prefix diminutive the ONC corpus labels
  `given_nickname` (Leo/Leon, Eve/Evelyn, Mat/Martha, Karla/Carly, Hannah/Nanny,
  Philadelphia/Delphia) and every nickname pair with another first letter (Bob/Rob).
  `name_variant_band` now asks the nickname table first; the table gained the six
  missing entries, each a row of the PyPI `nicknames` list the corpus generator itself
  uses. A short name or a different first letter with no table relation is still refused.
- The twin fixture had labelled Leo/Leon, Evelyn/Eve and Martha/Mat as twins (negatives);
  the generator now lists them as `nickname_positive` and the three negatives are
  same-letter short names with no relation (Eve/Eva, Leo/Lex, Mat/Mia).
- Open: `BAND_U_VALUES` recalibration with same-household negatives (Mary/Myra still
  bands `mid`); the calibration script is outside the matching file area.
