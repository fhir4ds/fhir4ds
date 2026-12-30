# 2) run the suite under it; a captured crash prints the signal then the stack

Moved verbatim from the repository root `AGENTS.md` (section S112).
Edit here when the rule changes; the root file links to this page.

<a id="S112"></a>

# 2) run the suite under it; a captured crash prints the signal then the stack
gdb -batch -nx -ex "set pagination off" -ex run \
    -ex "echo \n=== CRASH BACKTRACE ===\n" -ex "bt 40" \
    --args python3 -u -m fhir4ds.dqm.tests.conformance.cli --suite qi-core --skip-errors
```

`bt` on a NORMAL exit prints "No stack." and gdb exits 1 — treat exit 1 as
"no crash" and grep the log for `Program received signal`.

An `LD_PRELOAD` alternative was also built (`crashtrace.c` → `crashtrace.so`):
a SIGSEGV handler that writes the fault address and up to 40 frames resolved
with `dladdr` (module + nearest exported symbol), avoiding gdb's overhead when
you need to run the suite many times:

```bash
gcc -shared -fPIC -O1 -g -o crashtrace.so crashtrace.c -ldl
LD_PRELOAD=$PWD/crashtrace.so python3 -m fhir4ds.dqm.tests.conformance.cli --suite qi-core
```

Both harnesses are in `/tmp/jm/` for this session only; re-create from these
commands. `ulimit -c 0` does NOT suppress the dump on this host (see the note below) and `ulimit -s 65536`.

