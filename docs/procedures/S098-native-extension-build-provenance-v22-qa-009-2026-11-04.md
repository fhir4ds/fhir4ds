# Native Extension Build Provenance (V22-QA-009, 2026-11-04)

Moved verbatim from the repository root `AGENTS.md` (section S098).
Edit here when the rule changes; the root file links to this page.

> **Superseded in part on 2026-12-18 by PR #99, commit `8583a911d9d` (FHIR4-151, 2026-12-17): the 1.5.5 slot was dropped, so there is no 1.5.5 binary to restore. The rule still holds in substance: after building another ABI, put a binary stamped for the DuckDB you run (today 1.5.6 or 2.0.1) back on the harness load path.**

<a id="S098"></a>

## Native Extension Build Provenance (V22-QA-009, 2026-11-04)

- **Each ABI variant must build from its matching source state**: 1.5.5
  plain bundles ← `3e753080fbd^` (pre-port) @ v1.5.5 submodules; 1.5.6
  bundles ← HEAD @ v1.5.6; 2.0 bundles ← `3e753080fbd` @ v2.0.0.
  **SUPERSEDED 2026-11-12**: extensions/common/duckdb_compat.hpp lets ONE source
  tree build all three ABIs, so no per-ABI source pin is needed — see "Bundled
  extension ABI slots — one source tree, three ABIs". Historic: HEAD
  source does NOT compile against v2.0.0 (member-vs-accessor API split).
- **The build tree can silently no-op**: artifacts newer than objects make
  `make fhirpath_loadable_extension` claim success while linking nothing;
  CMakeCache dirs copied from /mnt/d refuse or misdirect builds. After ANY
  rebuild, VERIFY the artifact md5 actually changed and the behavior
  changed; nuke the build dir (mv build/release aside) when in doubt.
- The no-python parity harness loads from
  `extensions/*/build/release/extension/*/{name}.duckdb_extension` — after
  building a non-1.5.5 variant in the main tree, restore the 1.5.5 binary
  to that path or the harness fails to LOAD on duckdb 1.5.5 (189 phantom
  failures observed).
- A 1.5.6-vs-1.5.5 LOAD failure message naming the binary's build version
  is the fast tell that a wrong-ABI binary sits in a load path.

