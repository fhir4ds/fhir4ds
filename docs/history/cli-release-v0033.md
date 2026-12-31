# cli — release v0.0.33 (evolution FIX round, 2026-12-31)

Engineer F. One input boundary for every command (`fhir4ds/cli/inputs.py`, a phase-aware
`fhir4ds/cli/exit_codes.py::exit_code_for`, `cli/main.py` as the last boundary); the ARCH-003
table and every reproducer are pinned in `fhir4ds/cli/tests/test_input_boundary.py`.
Fixed: QA-D08-001/002/003/004/005, QA-D09-002, QA-D20-006/007/008/009/010/011/012/013/014,
QA-D08-009 (partly). `verify --timeout-seconds` was removed (never enforced);
`fhir4ds --version` added. Details: `fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_cli.md`.
