# Bundled extension ABI slots — one source tree, four ABIs (2026-11-12)

Moved verbatim from the repository root `AGENTS.md` (section S105).
Edit here when the rule changes; the root file links to this page.

> **Superseded in part on 2026-12-18 by PR #99, commit `8583a911d9d` (FHIR4-151, 2026-12-17): only two slots ship now, `*.duckdb156_extension` (1.5.6) and `*.duckdb201_extension` (2.0.1); the 1.5.5 and 2.0.0 slots were dropped and a DuckDB release with no slot raises an explicit error (see S121). The slot table, sizes and failure stories below are historical.**

<a id="S105"></a>

## Bundled extension ABI slots — one source tree, four ABIs (2026-11-12)

The four bundled filenames are ABI-specific and DuckDB selects one purely by
suffix. ALL of them build from HEAD sources; there is no per-ABI source pin:

| file | DuckDB ABI |
|---|---|
| `*.duckdb_extension` | 1.5.5 |
| `*.duckdb156_extension` | 1.5.6 |
| `*.duckdb2_extension` | 2.0.0 |
| `*.duckdb201_extension` | 2.0.1 |

`extensions/common/duckdb_compat.hpp` bridges the 1.5.x ↔ 2.0 API split
(`validity()`, `data<T>()`, `bind_info()`, `const_value()`, `FHIR4DS_BIND_FN`,
plus the `vector/list_vector.hpp` include and the `Utf8Proc::UTF8ToCodepoint`
length argument). It detects 2.0 by `__has_include` on
`duckdb/common/vector/flat_vector.hpp`, which exists in no 1.5.x tag. The
`CQL_FN_IDENTIFIER` shim in cql_extension.cpp handles 1.5.5 (plain string) vs
1.5.6+ (`Identifier`) function registration.

Two packaging failures shipped before this existed, both silent:

- `cql.duckdb2_extension` was stamped with a commit hash instead of the tag
  while its fhirpath sibling was stamped `v2.0.0`; DuckDB compares that string
  EXACTLY, so only fhirpath went native on a released 2.0.0 wheel. Cause: the
  duckdb submodule is a shallow clone, `git describe` degrades to
  `v2.0.0-devNNNNN`, and DuckDB then stamps the hash.
- A rebuild wrote the 1.5.6 artifact into BOTH cql slots, so native CQL could
  not load on 1.5.5 despite `duckdb>=1.5.5,<2` being supported.

Build/verify with `scripts/build_extension_bundles.py` (`--verify`,
`--build --abi X`, `--dry-run`); `fhir4ds/extension_bundles.json` is the shared
slot manifest. Every build passes `OVERRIDE_GIT_DESCRIBE=v<abi>` (the tag is
authoritative regardless of clone depth) and the script REFUSES to install a
bundle whose embedded stamp does not match its slot.

Sizes (2026-11-12, all from HEAD, release config): 1.5.5 ≈ 12.1 MB,
1.5.6 ≈ 12.1-12.4 MB, 2.0 ≈ 14.1-14.3 MB. An earlier 1.5.6 pair shipped at
~40 MB because those builds came from mis-configured build trees; with a clean
configure the whole set is ~12-14 MB per binary. Do NOT strip: full `strip`
removes DuckDB's metadata trailer (the file becomes unloadable) and
`--strip-debug` is a no-op.

