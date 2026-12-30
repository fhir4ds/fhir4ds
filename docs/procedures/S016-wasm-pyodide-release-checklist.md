# WASM / Pyodide Release Checklist

Moved verbatim from the repository root `AGENTS.md` (section S016).
Edit here when the rule changes; the root file links to this page.

<a id="S016"></a>

## WASM / Pyodide Release Checklist

This section documents the recurring release steps required to keep the WASM demo working. Missing any of these steps causes Pyodide initialization failures in the CQL playground.

### Why This Breaks Every Release

`fhir4ds-v2` lists `duckdb~=X.Y.Z` as a Python dependency in `pyproject.toml`. In the browser, DuckDB is provided by **DuckDB-WASM** (JavaScript). There is no pure Python wheel for `duckdb` on PyPI — micropip cannot install it. This causes micropip to fail before the fhir4ds wheel is installed.

Additionally, `fhir4ds/cql/__init__.py` has a top-level `import duckdb` that must succeed at import time in Pyodide, even though DuckDB connections are never used in the translation code path.

Both issues are permanently mitigated:
1. **`fhir4ds/cql/__init__.py`**: `import duckdb` is wrapped in `try/except ImportError` that installs a minimal stub. The CQL translator works without the real duckdb package.
2. **`web/wasm-demo/src/workers/pyodide.worker.ts`**: Uses `micropip.install(wheel, deps=False)` and manually installs only the pure-Python deps (`antlr4-python3-runtime`, `python-dateutil`).

### CQL Cleanroom static deploy (wheel + hashed chunks)

Deploy the SPA with `scripts/deploy_cleanroom_app.sh` — it rebuilds and
**mirrors the whole `web/cql-cleanroom/dist/`** into both targets
(`fhir4ds/devserver/static-cleanroom/`, `web/website/static/cql-cleanroom/`),
then verifies the chunk graph. Never copy a fixed filename list: Vite
content-hashes every chunk (`App-*`, `main-*`, `monaco-setup-*`,
`cleanroom.worker-*`, `editor.worker-*`, `duckdb-*`), so a list silently
leaves the app referencing a missing worker. The wheel must exist at BOTH
the target root and `target/assets/`: the worker fetches it **relative to
its own bundle** (`<base>/assets/<wheel>`). 0.0.18 shipped with
`static-cleanroom/assets/` still on the previous wheel and the new
`cleanroom.worker-*` chunk missing — check the worker's embedded wheel name
and the App's worker reference after any deploy.

### Release Steps for WASM Demo

Every release must complete **all** of the following steps:

1. **Build the wheel:**
   ```bash
   cd /path/to/fhir4ds
   hatch build -t wheel
   # Output: dist/fhir4ds_v2-X.Y.Z-py3-none-any.whl
   ```

2. **Copy the wheel to `public/`:**
   ```bash
   cp dist/fhir4ds_v2-X.Y.Z-py3-none-any.whl web/wasm-demo/public/
   ```
   The `vite.config.ts` auto-discovers the newest `fhir4ds_v2-*.whl` in `public/` at build time. Remove the old wheel to avoid confusion.

3. **Remove the old wheel:**
   ```bash
   # Keep only the current version
   ls web/wasm-demo/public/fhir4ds_v2-*.whl
   rm web/wasm-demo/public/fhir4ds_v2-OLD_VERSION-py3-none-any.whl
   ```

4. **Update version references in docs and wasm-engine.md:**
   Search `web/website/docs/` and `web/wasm-demo/` for `fhir4ds_v2-OLD_VERSION` and update to the new version.

5. **Update `__version__` in subpackages:**
   All four subpackages must be updated to the new version:
   - `fhir4ds/cql/__init__.py`
   - `fhir4ds/dqm/__init__.py`
   - `fhir4ds/fhirpath/__init__.py`
   - `fhir4ds/viewdef/__init__.py`
   
   The root `fhir4ds/__init__.py` version is set by `pyproject.toml` via hatch; subpackage `__version__` strings must be updated manually.

6. **Build the WASM demo:**
   ```bash
   cd web/wasm-demo && npm run build
   ```

7. **⚠️ Deploy the build to the website static directory:**
   ```bash
   # Remove old build and replace with the fresh one
   rm -rf web/website/static/wasm-app
   cp -r web/wasm-demo/dist/. web/website/static/wasm-app/
   ```
   **This step is critical.** The website (`web/website/`) serves the WASM demo from
   `static/wasm-app/` — a pre-built snapshot that is NOT automatically updated when
   `web/wasm-demo/` is rebuilt. Skipping this step causes the website's CQL playground
   to silently use the stale build (old worker without `deps=False`, old wheel name, etc.)
   while the standalone demo works correctly, making the bug hard to diagnose.

8. **Run Playwright tests to verify (standalone + web component):**
   ```bash
   cd web/wasm-demo && npx playwright test tests/e2e/playground.spec.ts tests/e2e/web-component.spec.ts
   # All 11 tests must pass
   ```

### Pyodide Dependency Constraints

The Pyodide worker (`web/wasm-demo/src/workers/pyodide.worker.ts`) installs deps with `deps=False` and manually lists the required pure-Python deps:
- `antlr4-python3-runtime>=4.10` — CQL grammar parser
- `python-dateutil>=2.8` — date/time arithmetic in CQL

If new pure-Python dependencies are added to `fhir4ds-v2` that are required for CQL translation (not just data loading), they must be added to this manual install list in the worker.

**Do NOT add duckdb to this list.** DuckDB is provided by DuckDB-WASM and the Python stub in `fhir4ds/cql/__init__.py` handles the import-time reference.

### CQL Message Operator Fragile Area

**Fixed in CQL-22 SKEPTIC (2026-05-20).** `Message(source, condition, code, severity, message)` is generic over `source` and severity is a runtime `String` expression. Do not optimize nonliteral severity arguments to the bare source; parameters, definition references, and included-library inlined parameter names such as `ErrorLevel` must still reach `CQLMessage` so runtime `Error` severity stops evaluation. The public DuckDB `CQLMessage` surface must preserve the physical type of `source`; it should be a typed SQL macro around `error(...)`, not an effective string-returning Python UDF.

**CQL-22 HISTORIAN confirmation (2026-05-20).** This behavior is intentional
and spec-compliant: `Trace`, `Message`, and `Warning` severities continue
evaluation and return the unmodified source, including list and tuple sources;
only runtime `Error` severity stops evaluation. Keep parity checks covering
forced Python fallback and native-loaded DuckDB registrations.

**CQL-22 EXPLORER finding (2026-05-20).** The `Error` boundary must still stop
evaluation when optional `code` or `message` operands are SQL NULL. DuckDB
`error(NULL)` and NULL string concatenation can silently return SQL NULL, so
`CQLMessage` must coalesce nullable error text before calling `error(...)`.
Fixed in the DuckDB macro and Python fallback body with parity coverage for
forced Python fallback and native-loaded registrations.

**CQL-22 EXPLORER launch-3 finding (2026-08-23).** Queries over scalar
fhirpath navigation sources with an alias and BOTH where and return clauses
(`Patient.name N where <cond> return N.given`) silently dropped the where
clause — unfiltered lists per patient and swallowed Error-severity
`Message` raises (CQL 1.5 §9 + App B). Root cause in
`fhir4ds/cql/translator/expressions/_query.py`: the WHERE application
CASE-wrapped the whole scalar source, then the RETURN clause's
`_did_list_transform` path rebuilt `result` from the raw source call and
discarded that CASE. Fixed by deferring the where into the per-element list
path (`list_filter` before `list_transform`; a WHERE clause in the UNNEST
variant when the where/return body contains subqueries). Lesson: when two
clause handlers each rebuild `result`, audit what the second one drops.
Regression: `test_message_parity.py::test_cql_message_where_clause_in_navigation_query_applies_per_element_cql22_explorer`.
Also observed (pre-existing, bisected, out-of-chunk): `test_audit_mode.py`
`TestMinMaxAttribution::test_{min,max}_on_query_uses_arg_{min,max}` fail on
the cumulative uncommitted tree even with this launch's change disabled —
conformance gate unaffected; flagged for human review.

### Performance Scaling Probe

**NOT A BUG (Release 0.0.6 Domain 7, 2026-05-20).** Synthetic Patient loading
through `FHIRDataLoader.load_resources()` showed stable linear cost from 1k to
50k rows, with proportional tracemalloc peak growth and linear FHIRPath wrapper
query execution. Do not classify normal row-proportional slowdown as a
performance defect; Domain 7 findings require a qualitative scaling cliff,
memory spike, leak, or concurrency failure.

### Source Adapter API Errors

**Fixed in Release 0.0.6 Domain 8 (2026-05-20).** Source-adapter public
constructor argument validation should happen before SQL construction or DuckDB
registration. `CSVSource` rejects non-string `path`/`projection_sql` with
`TypeError` and empty required strings with `ValueError`; projection/view shape
errors still belong to `SchemaValidationError`.

**Fixed in Release 0.0.8 Domain 8 (2026-06-07).** `FileSystemSource` follows
the same public constructor boundary: non-string `path_pattern`/`format`
arguments raise `TypeError`, and empty strings raise `ValueError`, before
cloud-prefix checks, SQL literal quoting, or DuckDB registration.

### DQM Configuration API Contract

**Fixed in Release 0.0.8 Domain 8 (2026-06-07).** DQM run, HAPI
materialization, and Mongo materialization config loaders wrap malformed JSON
or YAML in `DQMConfigError` instead of leaking decoder internals. Nested
`libraries` and `terminology` sections must be objects before reading
`paths`/`valuesets`; malformed section shapes should raise `DQMConfigError`
with the field name, not `AttributeError`.

### DQM Audit Evidence Boundary

**Fixed in Release 0.0.6 Domain 9 (2026-05-20).** `AuditEngine.prune_evidence()`
is row-oriented: it expects a dict keyed by the population column name so it can
read the result/evidence for that population. Evaluator code that prunes one
cell at a time must wrap the cell as `{col_name: cell}`. Passing the raw audit
cell erases causal evidence and causes narratives/exports to report missing
detail incorrectly.

**Fixed in Release 0.0.8 Domain 9 (2026-06-07).** Multi-group DQM audit
pruning must run only against the current group. Passing each group DataFrame
through every `PopulationMap` group can compact evidence more than once and
erase resource targets in the final findings. Materialized compact result JSON
must also stay audit-free: HAPI and Mongo materialization should unwrap audit
structs to their `result` value and keep supporting evidence columns only in
the full audit JSON.

### Release Version Consistency

**Fixed in Release 0.0.6 Domain 10 (2026-05-20).** Public subpackage
`__version__` values in the unified namespace should match `fhir4ds.__version__`.
Keep `fhir4ds/tests/test_version.py` release-neutral by comparing against the
root package version rather than hardcoding the current version.

**Fixed in Release 0.0.8 Domain 10 (2026-06-07).** Release metadata and public
versions must also include `fhir4ds.cql.duckdb.__version__`, not only the root
and major feature packages. Keep `pyproject.toml`, public subpackage
`__version__` constants, notebook install snippets, wheel metadata, and the
bundled-extension wheel contents aligned with the release target.

**Fixed in Release 0.0.8 Hardening 14 (2026-06-07).** Conformance-facing
version metadata is part of the release surface. The CQL tests-runner facade
must emit `cqlTranslatorVersion` and `cqlEngineVersion` from
`fhir4ds.__version__`, not a hardcoded prior release.

**Fixed in Release 0.0.8 Hardening 17 (2026-06-07).** Website and WASM demo
assets are part of the release surface. The homepage version badge, website
tests, WASM integration docs, notebook docs, release notes, demo public wheel,
and `web/website/static/wasm-app/` snapshot must all be refreshed for the
target version. Keep `web/wasm-demo` build plus website typecheck/build in the
release gate.

### HEDIS Continuous Enrollment Primitives

**NOT A BUG (Release 0.0.6 Domain 11, 2026-05-20).** Continuous-enrollment
temporal primitives matched across forced Python fallback, native-loaded, and
no-Python C++ surfaces: overlapping/adjacent coverage intervals collapse,
one-day uncovered gaps remain separate, `successor of end` advances exactly one
day, and 45/46-day plus total-small-gap threshold comparisons evaluate
correctly. If adding a dedicated enrollment helper, keep these primitives
parity-tested together.

### HEDIS Age Boundary Semantics

**Fixed in Release 0.0.6 Domain 12 (2026-05-20).** CQL age helpers use complete
calendar periods, not raw day counts or simple month/day tuple comparison. Feb
29 birthdays use the last valid day in non-leap years, so
`CalculateAgeInYearsAt(@2000-02-29, @2021-02-28)` is `21`, and complete-month
calculation follows the same calendar-month add rule. Keep forced Python
fallback, native-loaded, no-Python C++ runtime, and patient-context translated
`AgeIn*At()` SQL parity-tested together.

### HEDIS Episode Dedup Aggregate Boundary

**Fixed in Release 0.0.6 Domain 13 (2026-05-20).** HEDIS-style episode
deduplication depends on CQL query `aggregate` with a typed empty list starting
value such as `({} as List<Date>)`. Typed empty lists must compile to typed
DuckDB arrays, list-accumulator aggregates must use the recursive fold path,
`Count(R)` inside the fold must count list elements rather than emitting a SQL
row aggregate, and `Count(<fold result>)` must treat the fold output as a list.
Keep sorting-before-fold, empty input, same-day collapse, exact 31-day collapse,
and 32-day new-episode cases parity-tested across forced Python fallback,
native-loaded, and no-Python C++ surfaces.

### HEDIS Hospice Extension Predicates

**Fixed in Release 0.0.6 Domain 14 (2026-05-20).** Nested extension predicates
such as `exists(Coverage.extension Ext where Ext.url = '<url>')` must be
existential over all repeated extensions. Do not lower extension URL equality
to scalar `fhirpath_text(resource, 'extension.url') = '<url>'`; that only sees
one projected value and can miss a later LTI/hospice extension. Route
`extension.url` equality through `fhirpath_bool(resource,
'extension.where(url=''<url>'').exists()')` and keep multi-source OR,
empty-source short-circuiting, temporal measurement-period bounding, and
multi-extension coverage cases parity-tested across forced Python fallback,
native-loaded, and no-Python C++ surfaces.

### HEDIS FHIR Choice Type Assertions

**NOT A BUG (Release 0.0.6 Domain 15, 2026-05-20).** Current translated
choice-type assertions handle the tested HEDIS effective[x] boundaries:
`effectivePeriod as FHIR.dateTime` returns NULL, `date from (effective as
FHIR.dateTime)` strips the date from an `effectiveDateTime`, and
`effectiveDate as FHIR.date` remains distinct from `FHIR.dateTime`. Keep these
assertion/extraction cases parity-tested across forced Python fallback,
native-loaded, and no-Python C++ surfaces when changing choice-type logic.

### HEDIS Interval Boundary Semantics

**NOT A BUG (Release 0.0.6 Domain 16, 2026-05-20).** Current translated CQL
interval boundaries match the HEDIS expectations tested in the release loop:
closed intervals sharing one endpoint overlap, equal closed intervals satisfy
`during`, `within 15 days of` is inclusive at 15 and false at 16,
`same day or after` includes equality, and `starts/ends during day of`
measurement-period endpoints include the first/last day. Keep these boundaries
parity-tested across forced Python fallback, native-loaded, and no-Python C++
surfaces when changing temporal interval operators.

### HEDIS Multi-Group Population Isolation

**NOT A BUG (Release 0.0.6 Domain 17, 2026-05-20).** Current DQM
`summary_report()` computes per-group summaries from each `_group_id` slice, so
denominator exclusions in one independent rate group do not remove numerator
or denominator membership from another group. The top-level summary over a
concatenated multi-group DataFrame is an aggregate convenience view; consumers
that need official rate-group counts should use `summary["groups"][group_id]`
or the generated MeasureReport groups.

### DQM Stratifier Propagation

**Fixed in Release 0.0.6 Domain 18 (2026-05-20).** DQM `Measure.group.stratifier`
entries are part of the reporting contract, including payer/reporting-line
strata. Parse simple criteria stratifiers and composite component stratifiers,
evaluate their CQL expressions as generated `stratifier_*` columns, and export
stratum population counts in `summary_report()` and generated MeasureReport
groups. For mutually exclusive reporting-line stratifiers, keep a total
validation that the sum of initial-population stratum counts equals the group
initial population.

### HEDIS Reference Resolution

**Fixed in Release 0.0.6 Domain 19 (2026-05-20).** CQL/FHIR reference
resolution must accept the same id-tail semantics used by QICoreCommon
`GetId()`/`getId()`/`references()`: `ResourceType/id`, bare ids, full URLs
ending in `ResourceType/id`, and JSON `Reference` objects containing those
forms all resolve to the target resource id. Keep `resolve()` macro behavior
aligned between `FHIRDataLoader` registration and the DuckDB clinical macro
module. `singleton from` may return NULL or raise for multi-item inputs
depending on the translated/direct surface, but it must never silently pick an
arbitrary element.

