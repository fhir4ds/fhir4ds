# Development Workflow

Moved verbatim from the repository root `AGENTS.md` (section S009).
Edit here when the rule changes; the root file links to this page.

<a id="S009"></a>

## Development Workflow
...
- **Benchmarks:** `benchmarks/`
- **Official Tests:** `tests/data/` (Heavy datasets and submodules)

### Release Version Consistency

Release 0.0.7 Domain 10 fix (2026-05-24): package metadata and public
subpackage `__version__` constants must move together. Keep
`pyproject.toml`, `fhir4ds.__version__`, `fhir4ds.cql.__version__`,
`fhir4ds.dqm.__version__`, `fhir4ds.fhirpath.__version__`,
`fhir4ds.fhirpath.duckdb.__version__`, `fhir4ds.viewdef.__version__`, and
notebook install snippets aligned with the release target. Public conformance
facades that emit engine/translator version metadata, such as
`conformance/scripts/run_cql_tests_runner.py`, should read the package version
rather than hardcoding a release string. Guard this with
`fhir4ds/tests/test_version.py`, a generated-metadata smoke check, and a wheel
metadata/import check. Website and WASM release surfaces must move with the
same target: homepage `PRODUCT_VERSION`, website tests, public install
snippets, release notes, `web/wasm-demo/public/` wheel contents, and the copied
`web/website/static/wasm-app/` snapshot. Guard those with the `web/wasm-demo`
build and website typecheck/build.

Release 0.0.9 Domain 10 fix (2026-06-11): release-prep version drift must be
closed across package metadata, all public subpackage `__version__` constants,
notebook install snippets, website version assertions, WASM wheel filename
references, the bundled `web/wasm-demo/public/` wheel, and the copied
`web/website/static/wasm-app/` snapshot. Guard the fix with
`fhir4ds/tests/test_version.py`, wheel metadata/import checks,
`web/wasm-demo` build, and website typecheck/build before marking the release
surface clean.

Release 0.0.11 Domain 10 verification (2026-07-05, HISTORIAN iter-8): clean
install / clean import / binary health verified CLEAN. Candidate wheel
`fhir4ds_v2-0.0.11-py3-none-any.whl` (10,398,155 bytes) ships both native
extensions (`cql.duckdb_extension` 11,249,246 bytes;
`fhirpath.duckdb_extension` 11,567,614 bytes — ELF 64-bit LSB shared object,
x86-64, valid BuildID, linked against libstdc++/libm/libc). All 7 public
`__init__.py` files report `0.0.11` matching `pyproject.toml`. In a fresh
venv with bare `pip install fhir4ds-v2`, `import fhir4ds` succeeds and
`fhir4ds.__version__ == '0.0.11'`; `register(con)` returns
`{'fhirpath_cpp': True, 'cql_cpp': True}`; calling `register(con)` twice
is idempotent. `pip check` is clean. Native C++ path and forced Python
fallback path produce byte-identical output across 9 representative FHIRPath
cases (navigation, `where()`, missing path -> empty, boolean singleton,
equality true/false/empty). Fallback is *never* silent: when forced via
`duckdb.__version__="0.0.0-forced-python-fallback"`, `register()` correctly
returns `{'fhirpath_cpp': False, 'cql_cpp': False}`. Note (not a fhir4ds
bug): `import fhir4ds.dqm` requires `pandas`, which is in the optional
`[measures]` extra because `evaluate_measure` returns DataFrames; top-level
`import fhir4ds` is unaffected.

1. Implementation: `fhir4ds/fhirpath/engine/invocations/`
2. Tests: `fhir4ds/fhirpath/tests/unit/`
3. DuckDB Registration: `fhir4ds/fhirpath/duckdb/udf.py`

### Adding a New CQL Function
1. Translation: `fhir4ds/cql/translator/functions.py`
2. UDF Implementation: `fhir4ds/cql/duckdb/udf/`
3. Registration: `fhir4ds/cql/duckdb/extension.py`

---

