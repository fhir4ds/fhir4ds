# ADR 0018: the wheel carries only the committed extension bundles, and the build never writes into the tree

Date: 2026-12-28 · Status: accepted · Card: QA-D10-001 (v0.0.31 evolution, R4-INFRA-DOCS)

## Context

`hatch_build.py` searched, in order, a `DUCKDB_<NAME>_EXT` environment override, a compiler
output under `extensions/<name>/build/release/repository/v<release>/<platform>/`, and a
legacy layout, and copied the first hit onto the tracked slot path
(`fhir4ds/<name>/duckdb/extensions/<name>.duckdb<slot>_extension`) before declaring it an
artifact. Only when none of those existed did it fall back to the committed file.

The release checkout held such a build-tree binary for FHIRPath 1.5.6, dated 2026-11-30,
while the committed bundle had been rebuilt on 2026-12-22 with 26 later source commits.
`pip wheel .` in a clone with that one file planted shipped the stale binary and left the
tracked path modified. `scripts/build_extension_bundles.py --verify` reported 4/4 in both
cases because it checks stamps, not content. The repository rule (S098) already says to
build only with the script and to verify the artifact md5 after a rebuild; the build hook
bypassed that rule by preferring an unverified file.

## Decision

- `hatch_build.py` derives the bundle list from `fhir4ds/extension_bundles.json` (the slot
  manifest `fhir4ds/native_slots.py` already reads) and each extension's committed bundle
  directory. It declares those files as build artifacts and reads nothing else.
- There is no environment-variable override and no build-tree discovery. A binary reaches a
  wheel only by being built with `scripts/build_extension_bundles.py`, verified, and
  committed at the slot path.
- The hook never writes into the source tree. A manifest slot whose committed file is
  absent is a build-time WARNING that names the runtime consequence; it is not replaced.
- A manifest extension without a bundle directory in the hook is a `KeyError`: a new
  extension must be wired in explicitly, never discovered by a scan.

## Consequences

- A wheel built from a release tag is reproducible from the tag alone: its bundles are the
  tagged files, byte for byte (`fhir4ds/tests/test_hatch_build_bundles.py`).
- A fresh local build no longer reaches `pip wheel .` by accident. A rebuilt bundle must be
  committed (the release engineer's workflow: build with the script, verify, commit) before
  it ships; `deploy/hf-space/README.md` states this rule (the `DUCKDB_*_EXT` overrides
  are gone).
- `fhir4ds/tests/test_qa_v0029_d10.py` keeps the QA-D10-005 contract (a committed bundle is
  reported as shipped) on the new hook signature; the FHIR4-151 review rule it used to
  pin (take a fresh build from the slot's own release directory) is superseded by this
  decision.
