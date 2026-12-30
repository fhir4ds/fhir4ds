# Capturing a native crash without root (2026-11-12, BUGFIX-019)

Moved verbatim from the repository root `AGENTS.md` (section S110).
Edit here when the rule changes; the root file links to this page.

<a id="S110"></a>

## Capturing a native crash without root (2026-11-12, BUGFIX-019)

An intermittent SIGSEGV appeared in full QI-Core runs (kernel log:
`segfault at 0 ip 0000000000000000`, i.e. a call through a null function
pointer; a second one faulted inside python3.10). It has NOT reproduced since
the extensions were rebuilt (2 crashes in 9 runs before; 0 in ~15 after), and a
3-run control with the OLD binaries restored was also clean — so the rebuild
cannot be *proven* to be the fix. The capture recipe is recorded here because
nothing about it is obvious and `gdb` was not installed:

```bash

