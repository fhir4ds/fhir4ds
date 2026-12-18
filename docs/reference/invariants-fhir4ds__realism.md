# Invariants and doctrine — fhir4ds/realism

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Not auto-loaded into any agent's context.

| id | title | status |
|---|---|---|---|
| S118 | PIQI auto-coding benchmark is single-pass + in-process (FHIR4-25, 2026-11-24) |  |

<a id="S118"></a>

## PIQI auto-coding benchmark is single-pass + in-process (FHIR4-25, 2026-11-24)

`fhir4ds/realism/piqi_autocoding.py` runs every leg — baseline, BEFORE,
CEILING, auto-coding, AFTER, recovery — in ONE call/process. The
`--phase piqi|autocode|after` split, its JSONL/partial-report artifacts
(`stripped.jsonl`, `gold.jsonl`, `augmented.jsonl`, `nostrip_slice.jsonl`,
`report.partial.json`), the `--phase` flag and the artifact loaders
(`_load_jsonl`, `_load_partial`, `_require_partial_leg`,
`_check_artifact_corpus`) are DELETED, not merely unused. The split existed
because torch/SapBERT and the DuckDB native extension were believed not to
coexist in one process; medterm4ds PR #24 / FHIR4-23 showed the historical
same-process segfaults were concurrent native inference (serialized in
medterm4ds 0.0.14 by `_infer_lock`), and phase isolation only ever worked
because it incidentally serialized inference. In-process is the SUPPORTED
embedding pattern; `pyproject.toml` pins `medterm4ds>=0.0.14,<0.0.15`.

**THREADING CONTRACT (medterm4ds `docs/threading-and-embedding.md`) — one
thread per DuckDB connection.** The DuckDB Python connection is not
thread-safe; sharing one across threads yields ROW-SHAPE errors
(`ValueError: not enough values to unpack`), not corruption. Consequences
encoded in the code:

- `InProcessTerminologyEndpoint` owns ONE medterm4ds engine = ONE DuckDB
  connection, so `expand`, `expand_intensional` and `search_text` all run
  under one re-entrant `_engine_lock` (the guide's "external lock around
  engine calls that share a connection", applied inside the adapter so no
  host has to remember it). The circuit-breaker counters ride the same
  lock. Do NOT "optimize" that lock away for throughput.
- Every `run_benchmark` leg runs on the CALLING thread and opens its own
  connection: `evaluate_slice` → `_fresh_connection` (one per PIQI leg) and
  `run_autocoder`'s AutoCoder cache connection. Parallelising augmentation
  requires per-worker cache connections AND per-worker endpoint instances —
  never share either.

**Host gotcha — reproduced, environment not code (2026-11-24).** On this
WSL2 box the in-process auto-coding leg segfaults with
`segfault at 0 ip 0000000000000000` (a call through a null pointer) when the
ML runtime and DuckDB run with their default thread pools. Facts measured:

- It hit the PRE-SWITCH `--phase autocode` invocation identically, in a
  fresh process with no native fhirpath extension registered — so phase
  isolation never protected against it, and it is NOT a single-pass
  regression.
- `MEDTERM4DS_DEVICE=cpu` alone was NOT enough (it crashed again).
- Stable with every native pool pinned to one thread:
  `OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1` plus
  `duckdb.connect(config={'threads': 1})` for the AutoCoder cache
  connection. 600 resources / ~350 codes, no crash; the same loop with
  default pools died before the first 100-resource batch finished.

**CORRECTED AND EXTENDED 2026-11-27 (FHIR4-51, with medterm4ds; all verified in
their source and measured here, not taken on trust):**

- **`MEDTERM4DS_NATIVE_THREADS=1` IS the full pin — do not export the three
  variables by hand.** In `src/medterm4ds/core/runtime.py` the explicit form
  exports `OMP_NUM_THREADS`/`MKL_NUM_THREADS`/`OPENBLAS_NUM_THREADS`
  (`_FORWARDED_VARS`, :42) and then calls `torch.set_num_threads` /
  `set_num_interop_threads` (:158-160), i.e. BOTH routes. `=0` disables it and
  exports nothing. Earlier notes in this file implied torch-only pinning; that
  was wrong.
- **A "pinned" process on this box still carries numpy's OpenBLAS pool.** That
  pool is built at `import numpy` — measured `openblas blas num_threads=32`
  with the three vars stripped from the environment — so the exported
  `OPENBLAS_NUM_THREADS` arrives too late to size it. Nothing inside a process
  that has already imported numpy can fix that; only an env var set BEFORE
  Python starts can. Whether it matters is unproven; do not read "pinned" as
  "no OpenMP pool above one thread".
- **The device and the pin are separate axes, and pinning is not sufficient on
  cuda.** Every FHIR4-51 rate leg that faulted (`f51_rate4/5/5b.sh`,
  `f51_idle15.sh` — 1/10, 4/34, 0/15) ran with `MEDTERM4DS_NATIVE_THREADS=1`
  explicitly AND the device unset, which resolves to **cuda** on this host
  (`env.py`: "auto" picks cuda when available). So those cells were
  **cuda + pinned**: the pin was already on and they still faulted. The cpu
  evidence is one 11-24 **cpu + unpinned** smoke test that crashed (no
  denominator recorded) against cpu + pinned running 600 resources clean once.
  The 2x2 that actually settles it is medterm4ds's F1/F3 (pinned, cuda/cpu) and
  F4/F5 (unpinned, cuda/cpu).
- Shared-scratch hazard, learned twice in one thread: `/tmp/opencode` holds both
  lanes' artifacts (`f51_farm/` is medterm4ds's; `f51_rate*.sh`/`f51_idle15.sh`
  are ours). Check owner and mtime before quoting anything from a shared path.


So the medterm4ds guidance ("one thread per DuckDB connection") is
NECESSARY BUT NOT SUFFICIENT here: also pin the torch/faiss OpenMP pools and
DuckDB's executor. Consequence for pipeline design: the single-pass run
evaluates the AFTER PIQI leg with torch already loaded, so long-term the
safer default is to pin those pools for the whole run on such hosts.

SECOND, still-open observation (medterm4ds-side, degrades gracefully): long
hybrid-search loops intermittently raise pure-Python errors from the search
path — `unicodedata.combining() argument must be a unicode character, not
str_iterator`, `string index out of range`, `'int' object is not callable`.
`InProcessTerminologyEndpoint` catches them and returns `[]`, so those texts
simply stay uncoded (visible as coverage loss). The archived 2026-11-20
sidecar run recorded the same class, so it is not new; it needs an upstream
medterm4ds card.

The HTTP adapter stays available behind `--http-base-url` as an explicit
escape hatch for a remote/isolated terminology server; NOTHING in the
default or tested path requires it.

### A benchmark leg that codes NOTHING must fail, not report (FHIR4-54, 2026-11-26)

The swallowed-error behaviour above is what makes a *false clean* possible: a
run finished exit 0 with a complete report whose `gold_accuracy` was 0.0% on
every axis, whose last pass `uncoded_after_pass` equalled the stripped count,
and whose `match_grades_written` was `{}` — because every search raised and the
adapter degraded each to `[]`. That report is indistinguishable from "the
corpus scored badly", so a broken harness can silently invalidate a whole
benchmark (same class as FHIR4-45: a gate that cannot see its own failure).

The guard is two-sided, and both halves are load-bearing:

- `piqi_autocoding.assert_autocoding_coded_something()` runs immediately after
  the auto-coding leg in `run_benchmark` (both the strip and no-strip paths)
  and raises `AutocodingCoverageError` when the stripped corpus is non-empty
  and ZERO codings landed. No report is written; the CLI exits 2 with the
  endpoint coordinates. A zero-resource corpus is not a failure.
- `InProcessTerminologyEndpoint` keeps CUMULATIVE swallowed-failure counters
  (`swallowed_failure_count` / `first_swallowed_error` /
  `degradation_report()`). The breaker's `_consecutive_failures` resets on
  success and therefore cannot answer "did this run degrade?" — every
  `self._on_call_failure(...)` call site now passes its reason, and the first
  one is retained because one representative cause is what explains a leg.
  A leg that coded SOME resources while swallowing errors still succeeds but
  is flagged (`autocoding.degraded`, `endpoint_errors`,
  `first_endpoint_error`) so "clean" and "half-broken" stay distinguishable.

Consequence for future harness work: any row-resilient adapter that converts
errors into empty results needs a cumulative counter alongside its circuit
breaker, and any benchmark that writes a report needs a non-zero-work
tripwire. `run_autocoder` deliberately stays tripwire-free (it is a library
function; only the report-writing path fails). Tests:
`fhir4ds/realism/tests/test_piqi_autocoding_fhir4_54.py` — including one that
bypasses the tripwire to pin the pre-fix false-clean shape as a regression.

