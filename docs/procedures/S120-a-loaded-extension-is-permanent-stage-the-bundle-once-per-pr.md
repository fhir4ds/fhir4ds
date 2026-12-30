# A LOADed extension is permanent: stage the bundle ONCE per process (FHIR4-121, 2026-11-30)

Moved verbatim from the repository root `AGENTS.md` (section S120).
Edit here when the rule changes; the root file links to this page.

<a id="S120"></a>

## A LOADed extension is permanent: stage the bundle ONCE per process (FHIR4-121, 2026-11-30)

The broad parity sweep (`fhir4ds/cql/duckdb/tests/integration/test_[a-l]*.py`, 89 files /
1274 tests) did not time out, it STALLED: ~85 % in, on a test that is 4 s standalone, with no
output, one core busy and SIGINT not serviced. Two sessions reproduced it at the same test and
worked around it with fresh-process chunks. The cause is the test harness, not the test:

**`LOAD '<path>'` is permanent and is keyed on the resolved file path.** DuckDB keeps every
loaded extension for the life of the process, so loading the *same* path again is a no-op while
loading a **fresh copy** makes it `dlopen` another shared object and retain that object's
mappings forever. `no_python_connection()` copied both bundles into a per-call
`TemporaryDirectory` (and `load_cql_bundled_extension()`, `test_cpp_valueset_cache`,
`test_in_valueset_thread_scaling`, `test_cql20_functions`, `test_wasm_cpp_surface` did the same),
so every call leaked:

| measurement (duckdb 1.5.6) | before | after |
|---|---|---|
| mappings per `no_python_connection()` | +11 | 0 |
| `VmSize` per `no_python_connection()` | +40 MB | 0 |
| `VmSize` per test over a 647-test sweep | +18 MB | flat |
| a loop of that call, 500 iterations | never finishes (26 GB, 5511 mappings, >35 s/iteration by then) | 1200 iterations in 79 s, `VmSize` flat at 6.0 GB |

At ~1000 predecessors the sweep had ~20 GB of address space and ~2400 extension mappings, and it
degraded until a test never returned. THE RULE: **stage each bundle once per process**
(`fhir4ds/cql/duckdb/tests/extension_staging.py::staged_extension_path`, keyed on
(path, mtime, size); a canonically named bundle is loaded in place with no copy at all). The
`fhir4ds/operations/tests/wasm_parity/surfaces.py::staged_extension_paths` already did this —
copy that pattern, never a per-call `mkdtemp`/`TemporaryDirectory` handed down from the caller.
Pinned by `test_extension_staging_fhir4_121.py` (mapping count must not grow on reload), whose
red is the pre-fix loader at +33 mappings over 3 loads.

DIAGNOSIS METHOD worth reusing: the distinguishing measurement is NOT the per-test timing
histogram (a stalling test looks like a slow one) but the **`/proc/self/maps` count of
extension mappings and `VmSize`**, sampled per test — both grow monotonically here, and
`RSS` barely moves, so a resident-memory check sees nothing. A loop of the single suspicious
call reproduces the whole thing in 90 s.

### A stalled run must name its test (same card)

`fhir4ds/tests/stall_watchdog.py`, re-exported by the repository-root `conftest.py`, makes a
stall legible on every `python -m pytest` run started at the root, at no cost when nothing
stalls:

- the CURRENT node id is written+flushed (truncate in place) to
  `$TMPDIR/fhir4ds-pytest-current-test.<pid>` as each test starts, so a killed process still
  names the test it died in (`FHIR4DS_TEST_RECORD` overrides the path; the file is removed on a
  clean exit);
- after `--stall-warn` (default 120 s) a ONE-line-headed banner on the REAL stderr (a `dup(2)`
  taken before pytest installs fd capture — writing to fd 2 from inside a test lands in that
  test's capture buffer and is discarded) prints the test, its elapsed time, the last finished
  tests, and every thread's stack via `faulthandler`;
- after `--stall-timeout` (default 3600 s, `0` disables) it prints the same and exits **66**
  from the watchdog thread, so an unbounded hang becomes a bounded, attributed failure. It is a
  thread, not a signal, because the observed stall did not service SIGINT; pytest-timeout is
  NOT a declared dependency here.

Both defaults are ON everywhere (that is the point). If a single legitimate test ever exceeds
120 s it gets one informational banner; nothing else changes.

