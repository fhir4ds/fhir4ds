# Every CI job that passes explicit paths can hide a red directory (FHIR4-153)

Moved verbatim from the repository root `AGENTS.md` (section S122).
Edit here when the rule changes; the root file links to this page.

<a id="S122"></a>

## Every CI job that passes explicit paths can hide a red directory (FHIR4-153)

`pyproject.toml` sets `testpaths = ["fhir4ds"]`, but every job in
`.github/workflows/ci.yml` passed an explicit path list, so the top-level files
of `fhir4ds/cql/duckdb/tests` and all of `fhir4ds/tests` ran in no job: two
tests there were red on dev for a week (`test_interval_udfs.py::
test_properly_contains_start/_end`, pinning the AMUX-168 bracket rule that
FHIR4-135 superseded — Appendix B Properly Includes and the merged
`TimeProperContainsStart` fixture make a CLOSED boundary point properly included).

The `testpaths-sweep` job runs `python -m pytest -n auto` with NO path argument,
so pytest collects `testpaths` in full. It overlaps the curated jobs on purpose:
nothing may depend on a hand-maintained list. When you add a test directory, it
is already covered; when a job is given a new explicit list, ask why the sweep
does not already cover it. The sweep installs the `terminology` extra (tests
binding the in-process medterm4ds adapter fail rather than skip without it) and
`hatchling` (one test imports the build hook), and it is long: roughly 18,000
tests, with `test_conformance_baseline.py` running the whole master conformance
inside pytest.

