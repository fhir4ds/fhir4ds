# fhir4ds — AGENTS.md

fhir4ds ("FHIR for Data Science") is a Python package on DuckDB. It translates CQL measures,
FHIRPath queries and SQL-on-FHIR ViewDefinitions into SQL, and runs them with DuckDB UDFs backed by
a FHIRPath engine and by C++ extensions. This file is the entry point: it holds only the rules that
apply everywhere in the repository and links to everything else.

## Where to look

Read the package page and the package's own `AGENTS.md` before changing code in that package.

| Need | Go to |
|---|---|
| How the repository is laid out | [Repository overview](docs/procedures/S003-repository-overview.md) (S003), [package structure](docs/procedures/S004-package-structure-unified.md) (S004), [subpackage details](docs/procedures/S006-subpackage-details.md) (S006), [what the project is](docs/procedures/S002-preamble-title-line-and-preamble-of-the-root-agents-md.md) (S002), [where assets live](docs/procedures/S011-asset-relocation-reference.md) (S011) |
| Architecture of a package or area | [docs/architecture/](docs/architecture/): [fhir4ds](docs/architecture/fhir4ds.md), [claims](docs/architecture/fhir4ds__claims.md), [cli](docs/architecture/fhir4ds__cli.md), [cql](docs/architecture/fhir4ds__cql.md), [dedup](docs/architecture/fhir4ds__dedup.md), [dbt](docs/architecture/fhir4ds__dbt.md), [devserver](docs/architecture/fhir4ds__devserver.md), [dqm](docs/architecture/fhir4ds__dqm.md), [enrichment](docs/architecture/fhir4ds__enrichment.md), [fhirpath](docs/architecture/fhir4ds__fhirpath.md), [matching](docs/architecture/fhir4ds__matching.md), [mcp](docs/architecture/fhir4ds__mcp.md), [operations](docs/architecture/fhir4ds__operations.md), [piqi](docs/architecture/fhir4ds__piqi.md), [profile](docs/architecture/fhir4ds__profile.md), [realism](docs/architecture/fhir4ds__realism.md), [serve](docs/architecture/fhir4ds__serve.md), [sources](docs/architecture/fhir4ds__sources.md), [testgen](docs/architecture/fhir4ds__testgen.md), [sqlquery](docs/architecture/fhir4ds__sqlquery.md), [examples/reference-workflows (RT-D)](docs/architecture/examples__reference-workflows-rt_d.md), [examples/reference-workflows (RT-E)](docs/architecture/examples__reference-workflows-rt_e.md), [viewdef](docs/architecture/fhir4ds__viewdef.md), [workload](docs/architecture/fhir4ds__workload.md), [extensions/cql](docs/architecture/extensions__cql__src.md), [extensions/fhirpath](docs/architecture/extensions__fhirpath__src.md), [web/shared](docs/architecture/web__shared.md), [web/compose-ui](docs/architecture/web__compose-ui.md), [scripts](docs/architecture/scripts.md), [benchmarks](docs/architecture/benchmarks.md), [conformance scripts](docs/architecture/conformance__scripts.md) |
| A package's working rules | `fhir4ds/<package>/AGENTS.md`: [claims](fhir4ds/claims/AGENTS.md), [cli](fhir4ds/cli/AGENTS.md), [cql](fhir4ds/cql/AGENTS.md), [dbt](fhir4ds/dbt/AGENTS.md), [enrichment](fhir4ds/enrichment/AGENTS.md), [dedup](fhir4ds/dedup/AGENTS.md), [devserver](fhir4ds/devserver/AGENTS.md), [dqm](fhir4ds/dqm/AGENTS.md), [fhirpath](fhir4ds/fhirpath/AGENTS.md), [matching](fhir4ds/matching/AGENTS.md), [mcp](fhir4ds/mcp/AGENTS.md), [operations](fhir4ds/operations/AGENTS.md), [piqi](fhir4ds/piqi/AGENTS.md), [profile](fhir4ds/profile/AGENTS.md), [realism](fhir4ds/realism/AGENTS.md), [serve](fhir4ds/serve/AGENTS.md), [sources](fhir4ds/sources/AGENTS.md), [testgen](fhir4ds/testgen/AGENTS.md), [sqlquery](fhir4ds/sqlquery/AGENTS.md), [viewdef](fhir4ds/viewdef/AGENTS.md), [workload](fhir4ds/workload/AGENTS.md), plus [scripts/AGENTS.md](scripts/AGENTS.md) |
| A repository-wide rule or procedure, in full | [docs/procedures/](docs/procedures/) (one page per rule; linked from the rules below) |
| Package invariants and doctrine (do-not-change rules) | [docs/reference/](docs/reference/): [cql](docs/reference/invariants-fhir4ds__cql.md), [fhirpath](docs/reference/invariants-fhir4ds__fhirpath.md), [viewdef](docs/reference/invariants-fhir4ds__viewdef.md), [dqm](docs/reference/invariants-fhir4ds__dqm.md), [serve](docs/reference/invariants-fhir4ds__serve.md), [dedup](docs/reference/invariants-fhir4ds__dedup.md), [realism](docs/reference/invariants-fhir4ds__realism.md), [extensions](docs/reference/invariants-extensions.md), [web](docs/reference/invariants-web.md) |
| Why the code is this way | [docs/adr/](docs/adr/) |
| Dated records (iterations, reviews, launches, the 2026-Q2 audit) | [docs/history/](docs/history/) — read only when asked about history |

## Repository-wide rules

Each rule is the short form; the linked page is authoritative.

### Testing

- **Official conformance:** `python3 conformance/scripts/run_all.py` runs every suite (ViewDefinition,
  FHIRPath R4, CQL, DQM `qi-core-2025`, DQM `us-core-2025`, OMOP, IPS Patient Summary) plus two DQM
  bind-only sweeps that add no test counts (`FHIR4DS_BIND_CHECK=0` skips them); reports land in
  `conformance/reports/`. ([S007](docs/procedures/S007-official-compliance-testing.md), [S008](docs/procedures/S008-run-all-conformance-tests-fhirpath-cql-viewdef-dqm.md))
- **Release gate:** ViewDefinition 144 + FHIRPath R4 1038 + CQL 2479 + DQM `qi-core-2025` 47 + DQM
  `us-core-2025` 74 + OMOP 39 + IPS Patient Summary 48 = 3869/3869 (run 2026-12-30 UTC on
  `fix/cql-tests-pin-refresh` at the cql-tests `915af70` pin; the upstream-pending ledger is empty). Suite names carry the release year. ([S113](docs/procedures/S113-conformance-suite-names-qi-core-us-core-2026-11-12.md))
- **Pytest:** keep `-p no:benchmark` in `pyproject.toml`; benchmarks have their own scripts. Never use
  `pytest.skip` to hide behavior that should work: use `xfail(raises=...)` for known gaps, and skip
  only for a missing environment or fixture. ([S008](docs/procedures/S008-run-all-conformance-tests-fhirpath-cql-viewdef-dqm.md))
- **Before every push:** run `python3 -m pytest --collect-only -q` from the repository root; two test
  files with the same basename break collection. ([S008](docs/procedures/S008-run-all-conformance-tests-fhirpath-cql-viewdef-dqm.md))
- **Reference workflows** (`examples/reference-workflows/`) are unpackaged and are run only by the CI job
  *Reference workflows (offline integration smoke)*, which fails on any skip; they call public API only and
  derive expected facts from source files, never from engine output. The shared `datasets/manifest.json` (RT-A) is data, not code: relative paths, every value measured or `null` with its reason, and a stage that cannot run is `unavailable`, never a zero. ([architecture](docs/architecture/examples__reference-workflows.md), [ADR 0015](docs/adr/0015-reference-workflows-live-outside-the-package-behind-their-own-ci-job.md), [ADR 0016](docs/adr/0016-the-shared-manifest-is-data-and-expected-populations-come-from-the-source-files.md))
- **ML tests** (torch, faiss, spaCy, …) carry `pytest.mark.ml` and run in a child pytest process; do
  not remove the marker. ([S008](docs/procedures/S008-run-all-conformance-tests-fhirpath-cql-viewdef-dqm.md))
- **Run test lists through `scripts/capped.sh`** and pass `100` for more than a few dozen files: an
  abort inside `LOAD` of a bundled extension late in a long run is the address-space cap, not a crash;
  early in a run it is a native crash. Core dumps are off by default (`FHIR4DS_KEEP_CORES=1` restores them).
  ([S109](docs/procedures/S109-an-abort-inside-load-of-the-bundled-extension-has-two-causes.md))
- **Stalls:** a root pytest run names its current test and exits 66 after `--stall-timeout`. Never load
  a fresh copy of an extension bundle per call: stage each bundle once per process
  (`fhir4ds/cql/duckdb/tests/extension_staging.py::staged_extension_path`). ([S120](docs/procedures/S120-a-loaded-extension-is-permanent-stage-the-bundle-once-per-pr.md))
- **Web UI:** confirm every UI issue with a failing Playwright test first, then fix, then the same test
  green. ([S095](docs/procedures/S095-playwright-first-doctrine-standing-rule-2026-10-17.md))
  Every plan section needs a journey-level Playwright test before it is called complete; Playwright
  and Pyodide suites run uncapped, one at a time, in the foreground. ([S096](docs/procedures/S096-journey-test-doctrine-s23-process-fix-2026-10-20.md))
- **A native crash** can be captured without root: unpack the `gdb` `.deb` files locally
  ([S110](docs/procedures/S110-capturing-a-native-crash-without-root-2026-11-12-bugfix-019.md),
  [S111](docs/procedures/S111-1-gdb-without-root-fetch-the-debs-and-unpack-them-locally.md)) and run
  the suite under it ([S112](docs/procedures/S112-2-run-the-suite-under-it-a-captured-crash-prints-the-signal.md)).

### Extensions (C++, bundled with the wheel)

- **Build only with the script:** `python3 scripts/build_extension_bundles.py --verify` (gate),
  `--build --abi <abi> [--extension <name>]`. Never hand-run `make release` for a release.
  To pin sources for a build use `git restore --source=<pin> --worktree -- <path>`, never
  `git checkout <rev> -- <path>` (it also stages the pin). ([S107](docs/procedures/S107-rebuilding-the-bundled-extensions-is-now-scripted-2026-11-11.md))
- **Two ABI slots, one source tree:** `*.duckdb156_extension` (1.5.6) and `*.duckdb201_extension`
  (2.0.1) only; there is no plain `*.duckdb_extension` (1.5.5 and 2.0.0 were dropped on 2026-12-17).
  A DuckDB release with no slot raises an explicit error from `register()`; `FHIR4DS_ALLOW_PYTHON_FALLBACK=1`
  is the override. The slot manifest is `fhir4ds/extension_bundles.json`. Never `strip` a bundle.
  ([S121](docs/procedures/S121-supported-duckdb-versions-are-exactly-the-bundled-slots-fhir.md),
  build history in [S105](docs/procedures/S105-bundled-extension-abi-slots-one-source-tree-four-abis-2026-1.md))
- **After any rebuild** check that the artifact md5 changed; a build tree can silently link nothing.
  Restore a binary stamped for the DuckDB you run to the harness load path after building another ABI.
  ([S098](docs/procedures/S098-native-extension-build-provenance-v22-qa-009-2026-11-04.md))
- **Supported DuckDB versions are exactly the bundled slots:** `fhir4ds/native_slots.py` is the
  authority; move a `pyproject.toml` duckdb bound only together with a slot in the manifest.
  ([S121](docs/procedures/S121-supported-duckdb-versions-are-exactly-the-bundled-slots-fhir.md))

### Git and worktrees

- **Merge, never copy** another worktree's files: `git diff` against its base, then `git apply --3way`;
  read failing test names before believing an exit code; ask for the base commit. ([S102](docs/procedures/S102-a-file-lifted-from-a-stale-worktree-silently-reverts-whateve.md))
- **A claim about a commit** needs a clean detached worktree at that commit (`git status --porcelain`
  empty). CI only started running `fhir4ds/cql/duckdb/tests` on 2026-12-12 (PR #82), so older red tips
  were invisible; still run the tree locally before claiming a tip is clean. ([S103](docs/procedures/S103-a-claim-about-a-commit-must-come-from-a-clean-worktree-at-th.md))
- **Submodule pin bumps** need `git -c diff.ignoreSubmodules=none commit`; verify with `git ls-tree HEAD <path>`.
  ([S104](docs/procedures/S104-diff-ignoresubmodules-all-hides-submodule-pin-bumps-from-git.md))
- **A CI job that passes explicit paths can hide a red directory:** the `Sweep shard` jobs each
  collect `testpaths` in full with no path and run the files `scripts/shard_testpaths.py plan`
  deals them; a new explicit list must be justified against that sweep. ([S122](docs/procedures/S122-every-ci-job-that-passes-explicit-paths-can-hide-a-red-direc.md))
- **The full sweep is ten sharded jobs plus `Sweep summary (every test once)`**, the status to require. Shards
  come from a run-time collection dealt by `scripts/shard_testpaths.py`; never add a path list to them, and
  never give the shard id artifacts a shared name. ([S123](docs/procedures/S123-the-testpaths-sweep-is-sharded-from-the-collected-set-never-from-a-list-wp-70.md))
- **Never `git stash`:** the stash stack is shared by every worktree of this clone. ([S109](docs/procedures/S109-an-abort-inside-load-of-the-bundled-extension-has-two-causes.md))

### Browser (WASM) parity

- **The browser surface is gated like the desktop:** Step 0 (macro bundle and staleness check), Tier A
  (official corpora on a simulated browser), Tier B (real duckdb-wasm in headless chromium), Tier C
  (real measure SQL on duckdb-wasm). Every gap is registered in
  `fhir4ds/operations/tests/wasm_parity/known_gaps.json` with an
  owner and an expiry, or fixed. ([S119](docs/procedures/S119-wasm-parity-gates-the-browser-surface-is-gated-like-the-desk.md))
- **After any C++ change** rebuild the wasm bundles too (`scripts/build_wasm_extensions.py --build --extension <name>`),
  then re-capture the browser catalog (`python -m fhir4ds.operations.tests.wasm_parity.macro_bundle --capture-browser`;
  it records each bundle's hash and Step 0 fails `GENERATED_BUNDLE` on a stale one), then regenerate the macro bundle
  (`python -m fhir4ds.operations.tests.wasm_parity.macro_bundle --write`). Build the 1.5.6 native slot LAST: some tests
  load the build-tree binary and fail on a 2.0.1 stamp (S098). ([S119](docs/procedures/S119-wasm-parity-gates-the-browser-surface-is-gated-like-the-desk.md))

### Releases

- **Versions move together:** `pyproject.toml`, every public `fhir4ds.*.__version__`, install snippets,
  the website version and the WASM wheel; `fhir4ds/tests/test_version.py` guards it. ([S009](docs/procedures/S009-development-workflow.md))
- **WASM/Pyodide release:** build the wheel, put it in `web/wasm-demo/public/`, update version
  references and subpackage versions, build the demo, copy `web/wasm-demo/dist/` to
  `web/website/static/wasm-app/`, run the Playwright tests. New pure-Python dependencies go into the
  worker's manual install list; `duckdb` never does. ([S016](docs/procedures/S016-wasm-pyodide-release-checklist.md))
- **New functions:** FHIRPath goes in `fhir4ds/fhirpath/engine/invocations/`, tests in
  `fhir4ds/fhirpath/tests/unit/`, registration in `fhir4ds/fhirpath/duckdb/udf.py`; CQL goes in
  `fhir4ds/cql/translator/functions.py`, `fhir4ds/cql/duckdb/udf/`, `fhir4ds/cql/duckdb/extension.py`. ([S009](docs/procedures/S009-development-workflow.md))

## Keeping the documentation current

When you change code, update the documents that describe it, in the same PR:

- **A behaviour change in a package:** that package's `AGENTS.md` (the rule or trap) and its page
  under `docs/architecture/` (module map, invariants).
- **A design decision:** a new file in `docs/adr/` (context, decision, consequences). Do not leave
  it in a commit message or a log.
- **A new repository-wide rule:** a page in `docs/procedures/` and one line in this file.
- **A package rule or verified doctrine:** `docs/reference/invariants-<area>.md`.
- **A dated record** (iteration, review, launch, audit): `docs/history/`. Never add it to an
  `AGENTS.md`.
- **User-facing documentation** (website, notebooks): update it with the release it ships in.

Every `AGENTS.md` in this repository follows the same shape: short, present tense, rules and
traps only; link to the longer page instead of copying it. Put paths, symbols and commands in
backticks so they can be checked mechanically.

The pages under `docs/architecture/` were generated from the code. Correct them by hand for a
small fix; for a large change ask for them to be regenerated for the files that changed.

This file itself holds rules only, no logs. A new dated record goes to `docs/history/`, a new
decision to `docs/adr/`, a new repository-wide rule to `docs/procedures/` with a line here.
