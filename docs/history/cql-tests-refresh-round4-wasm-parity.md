# cql-tests refresh, bug_fix round 4 — WASM parity (2026-12-30)

Engineer "wasm", branch `fix/cql-tests-pin-refresh`. Two issues, both closed.

## BUGFIX-103 — browser catalog stale after the CQL wasm rebuild

`2570d299c9a` rebuilt the CQL wasm bundle without re-capturing `browser_catalog.json`, so Step 0
T8 failed (`macro_bundle.browser_catalog_stale`, `fhir4ds/operations/tests/wasm_parity/macro_bundle.py:677-688`).
Fixed by the documented sequence on real headless chromium: `--capture-browser` (1415 names,
duckdb-wasm 1.33.1-dev129.0, core v2.0.1), then `--write` (149 emitted, 58 native, 1 blocked).
`web/cql-cleanroom/src/lib/cql-macros.ts` did not change: no desktop macro body changed.

## BUGFIX-104 — two new corpus cells fail on the browser contract

`predecessor of 1.00000000` and `successor of 1.00000000` (CQL 2.0 §22.25/§22.26) pass on
desktop and give 0.9 / 1.1 on the browser contract. The translator emits
`predecessorOf(1.00000000)`, a `DECIMAL(9,8)` literal. Desktop's same-name macro hands a
`Decimal` with scale 8 to the Python UDF. The browser has only the native VARCHAR/BIGINT/DOUBLE
namesakes; the DECIMAL argument binds to the DOUBLE overload, which cannot carry the authored
scale, so `extensions/cql/src/cql/boundary.cpp` steps by the rendered text's scale. Reproduced on
the simulator and on real duckdb-wasm 2.0.1 with the bundle `c425ad53…`; the explicit-VARCHAR call
is correct everywhere.

Registered, not fixed: the fix is a DECIMAL-typed overload in the C++ extension plus x86 and wasm
rebuilds. Ledger entry `parity-gap-cql-ordinal-decimal-authored-scale` in
`fhir4ds/operations/tests/wasm_parity/known_gaps.json` (owner `fhir4ds`, expires 2027-03-30).

## Numbers

Non-browser wasm parity tests 175 passed / 2 skipped (capped); Tier B 15 passed / 1 skipped and
Tier C 19 passed / 1 skipped (real chromium, uncapped, foreground). `tests/output/wasm-parity/` is
untracked and was rewritten by Tier A; nothing there is committed or hand-edited.
