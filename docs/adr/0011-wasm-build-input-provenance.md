# 0011. Distinguish WASM build inputs from agent guidance

**Status:** superseded by WP-63 ([PR #112](https://github.com/fhir4ds/fhir4ds/pull/112), merged into dev). This records the approach verified during FHIR4-143 before reconciliation. The current implementation uses compiled-source fingerprints.

## Context

The WASM Step 0 staleness gate compares recorded Git source trees with `HEAD`. A
`dev` documentation reorganization added `AGENTS.md` under the CQL and FHIRPath
extension source directories. The gate reported both bundles as stale even though
Git showed that the added guidance files were the only differences from the recorded
build-source trees. The failure reproduced on unmodified `dev`.

Shallow CI checkouts may lack the historical tree objects referenced by a legacy manifest.

## Decision

- Preserve the original commit and source-tree hashes in
  `fhir4ds/wasm_extension_bundles.json` as build provenance.
- Compare unequal source trees for build-input differences with `AGENTS.md` excluded.
  `source_input_tree` computes a Git-compatible filtered tree hash from committed
  entries, without writing Git objects. A legacy recorded raw tree can also match a
  filtered current tree when the historical tree is missing.
- On future WASM rebuilds, record `source.<name>_source_inputs` and
  `source.common_source_inputs` in addition to the original tree hashes. The gate can
  then compare input hashes in shallow checkouts.
- A changed build input or an unequal tree whose equivalence cannot be established
  remains stale. A changed input in `extensions/common` stales both bundles.

## Consequences

Documentation-only guidance edits no longer require recompiling the WASM extensions.
Actual compiler-input changes remain subject to the mandatory rebuild gate. Existing
bundle bytes and the manifest's original provenance are preserved. Regression tests
cover both full and shallow checkouts and verify that native source changes remain
stale.

See [extension invariants](../reference/invariants-extensions.md#FHIR4-143-WASM) and
[WASM parity procedure S119](../procedures/S119-wasm-parity-gates-the-browser-surface-is-gated-like-the-desk.md).
