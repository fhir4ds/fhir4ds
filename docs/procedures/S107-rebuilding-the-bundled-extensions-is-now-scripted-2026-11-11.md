# Rebuilding the bundled extensions is now scripted (2026-11-11)

Moved verbatim from the repository root `AGENTS.md` (section S107).
Edit here when the rule changes; the root file links to this page.

<a id="S107"></a>

## Rebuilding the bundled extensions is now scripted (2026-11-11)

Do not hand-run `make release` in `extensions/*` for a release — that is how two
packaging defects shipped:

- `cql.duckdb2_extension` was stamped with the commit hash `d54cbbe3df` while
  `fhirpath.duckdb2_extension` was stamped `v2.0.0`. DuckDB compares that
  source-id string EXACTLY, so only fhirpath went native on a released
  `duckdb==2.0.0` wheel and cql silently fell back to Python UDFs. Cause: the
  duckdb submodule is a shallow clone, so `git describe` degrades to
  `v2.0.0-devNNNNN` and DuckDB then stamps the hash.
- A rebuild once wrote the 1.5.6 artifact into BOTH cql slots, so native CQL
  could not load on 1.5.5 despite `duckdb>=1.5.5,<2`.

Use:

```bash
python3 scripts/build_extension_bundles.py --verify                  # fast, CI/release gate
python3 scripts/build_extension_bundles.py --build --abi 2.0.0       # rebuild a slot set
python3 scripts/build_extension_bundles.py --build --abi 1.5.5 --extension cql
python3 scripts/build_extension_bundles.py --build --abi 2.0.0 --dry-run
```

`fhir4ds/extension_bundles.json` is the single source of truth for
suffix → ABI → source pin, and BOTH the script and
`fhir4ds/tests/test_extension_abi_stamp.py` read it, so they cannot disagree.
The script always passes `OVERRIDE_GIT_DESCRIBE=v<abi>` (making the tag
authoritative regardless of clone depth), re-reads the produced file and
REFUSES to install it if the embedded stamp does not match the slot, and
restores sources, submodule commit and build cache in a `finally` block.

### Pinning extension sources for an ABI build — use `git restore`, never `git checkout`

`git checkout <tree-ish> -- <path>` updates the WORKING TREE **and the INDEX**.
The 2.0 build used it to pin `extensions/*/src` to the API-adapted commit, and a
later commit that staged unrelated files swept 1060 lines of pinned
`cql_extension.cpp` into itself — silently reverting the REV-002 interval UB
guards and the REV-009 `.value` fix (commit 71e6baac111 restored them). The
shipped binaries were unaffected; the tree no longer matched them.

For a temporary source pin use:

    git restore --source=<pin> --worktree -- extensions/<ext>/src   # worktree only

and restore with `git restore --source=HEAD --worktree -- ...`. Never leave a
pin staged, and verify afterwards: `git status --porcelain extensions/*/src`
must be empty and the guard symbols must be present (e.g.
`grep -c interval_open_null_uncertain extensions/cql/src/cql_extension.cpp` -> 18).

