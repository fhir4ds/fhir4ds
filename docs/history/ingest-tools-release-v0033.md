# Ingest and tooling — release v0.0.33 (evolution FIX phase, engineer H `ingest_tools`)

2026-12-31 — remediation of the evolution sweep, file area `fhir4ds/cql/loader/fhir_loader.py`,
`fhir4ds/sources/filesystem.py`, `fhir4ds/claims/**`, `fhir4ds/workload/**`,
`fhir4ds/sqlquery/runner.py`, `fhir4ds/realism/corrupt.py`, `fhir4ds/dqm/evaluator.py` and the
reference-workflow runner.

- QA-D06-001: `load_resource()` (and `load_file()` of one document) is one atomic write
  (`_atomic_write`, the v0.0.31 batch discipline); a failed INSERT keeps the previous version.
- QA-D06-002: raw-FHIR `FileSystemSource` reads with `read_json_auto(..., sample_size=-1)`;
  a key first seen past DuckDB's 20,480-row sniff sample no longer fails every scan.
- QA-D11-001: the reference-workflow runner's medterm4ds service path is relative to the
  installed package (`services/enrichment.py`); the enrichment stage is no longer `unavailable`
  on every machine, and the tests exercise the real derivation.
- QA-D16-001: a comparison read through a call (`E.subject.refId() = 'x'`) is the predicate kind
  `call` — `partial` in the contract, `predicate_not_evaluable` in the assessment.
- QA-D16-002: `assess_workload` runs its grouped statements under `_bounded_address_space`
  (`threads` ≤ 4, `allocator_flush_threshold` 8 MB): +109 GB → +22 GB of address space for
  CMS125 over 13 rows on 32 cores; `workload assess` now runs under `capped.sh 64`.
- QA-D17-001/004/005/006/008: a claim with no start date is a HIGH `claims.period-start-missing`
  finding (exit 1); authored numbers must be in decimal lexical form; `secondary` / `other`
  diagnosis types carry the CARIN C4BB codes (registry data); an NPI that is not ten digits is
  flagged; the claims AGENTS exit-code line corrected.
- QA-D18-001/002: a `:Name` placeholder is matched case-insensitively and rewritten to the
  declared spelling; every sibling ViewDefinition name is registered before any SQL of the
  level is generated (both declaration orders answer identical rows).
- QA-D19-001: `rebase_future_birthdates` shifts only birthDates after today.
- QA-D04-003: one output column per declared population; a code declared twice in a group
  (CMS1017, CMS871) is evaluated, counted and published twice.

Measurements, citations and validation counts:
`../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_ingest_tools.md`.

## Second code review (REV2C, 2027-01-01)

- REV2C-010: `FileSystemSource` sniffs the raw-FHIR JSON schema once, at `register()`
  (`_freeze_json_columns`), and the view reads `read_json(..., columns={...})` from the frozen
  spec; the sniff was in the view expression, so every query re-read the whole file. Measured on
  a 210 MB / 602,004-row NDJSON (DuckDB 1.5.6, 4 cores): register 3.2 s -> 1.05 s, each
  `count(*)` query 1.27 s -> 0.17 s. Rule and cost in `fhir4ds/sources/AGENTS.md`.
- REV2C-016: the `fhir_loader.py` comment now says the derived Conditions are a second
  `_atomic_write` (comment only, as assigned).
- REV2C-018: `workload.assess.setting_to_bytes` raises `SettingUnitError` naming the setting
  for a unit it does not list (`workload/tests/test_r3_setting_to_bytes.py`).
