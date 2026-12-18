# Run all conformance tests (FHIRPath, CQL, ViewDef, DQM)

Moved verbatim from the repository root `AGENTS.md` (section S008).
Edit here when the rule changes; the root file links to this page.

> **Superseded in part on 2026-12-18 by the FHIR4-135 tree, commit `ce85eed5bce` (2026-12-10), and the upstream-pending ledger, commit `dfabeec68dc`: the master run is ViewDefinition 144 + FHIRPath R4 1038 + CQL 2226 + DQM qi-core-2025 47 + DQM us-core-2025 74 + OMOP 39 = 3568/3568, and `run_all.py` also runs IPS and the DQM bind-only sweeps. The pytest rules on this page are unchanged.**

<a id="S008"></a>

# Run all conformance tests (FHIRPath, CQL, ViewDef, DQM)
python3 conformance/scripts/run_all.py
```

Reports are generated in `conformance/reports/`.

### Pytest Plugin Note

`pyproject.toml` intentionally sets `-p no:benchmark` in pytest `addopts`.
The auto-loaded `pytest-benchmark` plugin can hang pytest startup/collection in
this workspace. Do not remove that option unless the plugin issue has been
verified fixed; benchmark runs are handled by the scripts in `benchmarks/`.

### Test Skip / XFail Policy

Do not use `pytest.skip(...)` to hide translator, parser, or generator behavior
that is expected to work. Tests for supported behavior should fail normally.

Use `pytest.mark.xfail(..., raises=ExpectedError)` or an equivalent explicit
expected-error assertion when a spec case is intentionally invalid or a known
gap must remain visible. This keeps XPASS behavior visible when support lands.

Skips are appropriate for environment or fixture availability only, such as a
missing optional DuckDB/C++ extension build, missing external FHIR datasets, or
benchmark/conformance fixture submodules that are not present.

CMS integration tests that need include resolution should use
`fhir4ds/cql/tests/integration/helpers.py::make_cql_library_loader` so included
libraries such as `FHIRHelpers`, `QICoreCommon`, `Status`, `Hospice`, `SDE`,
`AHA`, and `AdultOutpatientEncounters` are exercised instead of skipped.

### ML Tests Run in a Child Process (FHIR4-103, 2026-11-28)

A test module that imports the native ML stack (torch, faiss, spaCy, …) must carry
`pytest.mark.ml` at module level (`pytestmark = [pytest.mark.integration, pytest.mark.ml]`).
The plugin `fhir4ds/cql/tests/integration/ml_isolation.py` then runs that module in a CHILD
pytest process — one child to list its tests, one per run — so the parent process never imports
it. An ABI-broken stack in this workspace surfaces as a segfault or a `MemoryError` at some later
allocation, i.e. inside whichever unrelated test allocates next, which reads as a defect in code
that is merely nearby.

- A crash is reported, never swallowed. Tests the child did not report FAIL with the reason the
  child stopped (`Segmentation fault`, `Aborted`, `Fatal Python error`, exit status 139/134,
  "produced no results", timeout). An ML test can no longer end the session or raise
  `INTERNALERROR`.
- `--ml-in-process` turns the isolation off; `--ml-child-timeout` bounds one child (default
  1800 s). There are no retries. Under `--ml-in-process` exactly one test is skipped by design
  (the self-test that the parent never imports an ML module), so a whole-directory run reports
  271 passed / 6 skipped instead of 272 / 5.
- The abort in a shared process is intermittent: across two sessions the whole directory with the
  isolation off aborted once (exit 134) and passed once. The isolation is justified by the
  hazard, not by a rate; do not quote either run as one.
- `conftest.py` in that directory re-exports the plugin's hooks by name. pytest rejects
  `pytest_plugins` in a non-top-level conftest when the run starts from the repo root (what CI
  does) although it accepts it when the run starts inside the directory.
- `pytester` points `HOME` at its own temporary directory, so an inner Python loses a pytest that
  is installed in the user site; a test that uses `runpytest_subprocess` must put pytest's own
  directory on `PYTHONPATH`.
- Two test files with the same basename in directories that are not packages break bare
  `python -m pytest` collection (FHIR4-110): run `python3 -m pytest --collect-only -q` from the
  repo root before every push.

### Source Adapter SQL Safety

Source adapters must quote identifiers and string literals separately. Use
`quote_identifier()` for DuckDB identifiers and `quote_sql_literal()` for SQL
string literals; never interpolate paths, credentials, secret names, patient ids,
or connection strings directly into SQL. Cloud credential providers and option
keys are allowlisted in `fhir4ds/sources/filesystem.py`; extend that allowlist
deliberately with focused injection tests when adding provider options.

### FHIRDataLoader Ingestion Atomicity

Strict `FHIRDataLoader.load_ndjson(..., strict=True)` must be all-or-nothing for
both malformed JSON and valid-JSON invalid-FHIR records. Parse and validate the
full file before inserting through the batch loader so a later missing
`resourceType`, invalid `id`, non-dict line, or non-standard JSON number cannot
leave earlier rows partially committed. Non-strict NDJSON/directory loading may
skip invalid records with warnings, but strict mode must keep the resources
table unchanged on failure.

Release 0.0.7 Domain 6 fix (2026-05-24): `FHIRDataLoader` custom resource
table names and ValueSet code table names may be valid identifiers that are
also SQL keywords. Store/use the `quote_identifier()` form for all dynamic
table, temp table, and index SQL references; keep the `select`/`where` keyword
regression tests when touching loader SQL generation.

Release 0.0.7 Domain 8 fix (2026-05-24): public JSON-loading boundaries must
validate decoded JSON shape before reading `resourceType`. `FHIRDataLoader`
`load_file()`/`load_from_url()` raise actionable `TypeError` for list/string/null
JSON payloads, directory loading catches those as non-FHIR files, and DQM batch
ValueSet loading raises `DQMConfigError` for non-object ValueSet JSON instead of
leaking `AttributeError`.

---

