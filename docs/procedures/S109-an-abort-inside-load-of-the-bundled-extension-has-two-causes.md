# An abort inside LOAD of the bundled extension has TWO causes — check the cap first (2026-11-28)

Moved verbatim from the repository root `AGENTS.md` (section S109).
Edit here when the rule changes; the root file links to this page.

<a id="S109"></a>

## An abort inside LOAD of the bundled extension has TWO causes — check the cap first (2026-11-28)

`Fatal Python error: Aborted` raised inside `LOAD` of a bundled extension
(`fhir4ds/fhirpath/duckdb/extension.py:256`) is the BUGFIX-019 signature, and it has a second,
far more common cause: **`scripts/capped.sh`'s address-space limit**, not a native crash.

Measured (wasm-parity lane): a 69-file focused list crossed **40 GB of ADDRESS SPACE at 1797 s**
and peaked at 41.7 GB while its **RSS never passed 2.9 GB**; two runs under the old 40 GB floor
died at 1894 s and 1933 s with exactly that abort, and the identical list on the identical tree
under a 100 GB cap passed (1262 passed, 2 xfailed). `capped.sh` now floors the cap at 64 GB and
takes a larger first argument; pass `100` for a list of more than a few dozen files.

The rule: an abort at that site **late in a long run** means the CAP; an abort **early**, or with
low address space, means the BUGFIX-019 native crash. Address space, not resident memory, is the
thing to look at — a Python process holding extension bundles plus caches can reserve tens of GB
while touching a few.

### `ulimit -c 0` does not stop WSL's core dumps, and they are not free (WP-28, 2026-11-28)

Corrected: an earlier line here claimed `ulimit -c 0` meant "no usable core file is produced". That
is FALSE on this host. `core_pattern` pipes to `/wsl-capture-crash`, and `core(5)` says
`RLIMIT_CORE` is not enforced for piped dumps — so a native abort in a test process writes a
**multi-GB** core to `/mnt/c/Users/joelm/AppData/Local/Temp/wsl-crashes/` regardless of the limit.
Observed: 16.6 GB from one address-space abort, and 34 GB of dumps deleted from FHIR4-103 runs
(C: free 565 -> 598 GB after). The directory keeps only the ten newest, so it is bounded, but
individually large.

The only guard that works is `prctl(PR_SET_DUMPABLE, 0)` **in the process that will die**, and it
must be set AFTER exec (the flag is reset to 1 by every exec, so a wrapper parent or a `preexec_fn`
does nothing).

**DECIDED 2026-11-28: backtrace by default, cores opt-in.** `scripts/nocore/sitecustomize.py` is a
`sitecustomize` prelude — `scripts/capped.sh` puts its directory on `PYTHONPATH`, and
`ml_isolation.py` adds it to every ML child's environment — that sets `PR_SET_DUMPABLE = 0` **and**
enables `faulthandler`, so a crash still prints the Python stack that made FHIR4-103 diagnosable
and writes nothing. `FHIR4DS_KEEP_CORES=1` restores the BUGFIX-019 workflow when the contents of
memory matter. A compiler-free design on purpose: the LD_PRELOAD SIGABRT tracer would need a build
step and a graceful absence path on hosts without gcc. Every step of the prelude is guarded, and a
test simulates a host with no `libc.so.6` to prove the prelude cannot break the interpreter.
`fhir4ds/tests/test_wp28_nocore.py` asserts the kernel's own `PR_GET_DUMPABLE` in a CHILD process —
including a child run THROUGH `capped.sh` — and the control that the same child without the prelude
is still dumpable.

### Never `git stash` in this repo (2026-11-28)

**The stash stack is shared by every worktree of the clone.** A helper in one session popped
another session's stash into its own scratch tree (nothing was lost, and it was cleaned up), and
nothing in `git stash list` tells you whose entry is whose. Multiple agents work this clone from
separate worktrees; a stash is the one piece of state that ignores that isolation. Restore files
in place instead, and prove it with `git diff`.

