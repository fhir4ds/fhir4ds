# cli — release v0.0.33 (evolution FIX round, 2026-12-31)

Engineer F. One input boundary for every command (`fhir4ds/cli/inputs.py`, a phase-aware
`fhir4ds/cli/exit_codes.py::exit_code_for`, `cli/main.py` as the last boundary); the ARCH-003
table and every reproducer are pinned in `fhir4ds/cli/tests/test_input_boundary.py`.
Fixed: QA-D08-001/002/003/004/005, QA-D09-002, QA-D20-006/007/008/009/010/011/012/013/014,
QA-D08-009 (partly). `verify --timeout-seconds` was removed (never enforced);
`fhir4ds --version` added. Details: `../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_cli.md`.

## Second code review (REV2C, 2027-01-01)

- REV2C-004: one rule, ARCH-003 — a CQL text that does not parse or translate is user input,
  `2`, on every entry point; `cql`, `verify` and `fhirpath` keep printing the JSON envelope and
  take their code from `exit_codes.exit_code_for_envelope` (was a hand-written `return 1`;
  `test_verify_cli.py::test_broken_cql_exit_2_with_parse_diagnostic` replaced the `exit_1` pin).
  A `PermissionError` on an output is a refused write (`inputs.output_problem` raises
  `RefusedWriteError`, exit `1`) whether or not the file exists; it was `2` for an existing file.
- REV2C-005: a `--data` directory contributes its NDJSON files and reads its `.json` files only
  when it holds no NDJSON (the 0.0.32 behaviour restored; `--help` says so). A `.json` member is
  classified (Bundle or resource) from its first 64 KiB (`inputs._document_kind`), a Bundle is
  never parsed to be classified.
- Handoff: `../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_cli_sources_dedup_r3.md`.
