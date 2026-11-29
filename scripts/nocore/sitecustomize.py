"""Disable core dumps for Python processes launched under ``scripts/capped.sh`` (WP-28).

NOT PART OF THE LIBRARY. This is a ``sitecustomize`` module: Python imports it
automatically when its directory is on ``PYTHONPATH``, and ``capped.sh`` puts it
there. Copying this file onto a global path would change core-dump behaviour for
every Python process on the machine, which is not the intent.

WHY IT EXISTS. On this WSL kernel ``core_pattern`` pipes to
``/wsl-capture-crash``, and ``core(5)`` says ``RLIMIT_CORE`` "is not enforced for
core dumps that are piped to a program". So ``ulimit -c 0`` — and
``resource.setrlimit(RLIMIT_CORE, 0)`` — does NOT stop a native abort in a test
process from writing a multi-GB core to ``C:\\...\\wsl-crashes\\``. Measured
2026-11-28: 16.6 GB from a single address-space abort, and 34 GB of dumps that
had to be deleted by hand from the FHIR4-103 runs.

WHAT IT DOES, unless ``FHIR4DS_KEEP_CORES=1``:

* ``prctl(PR_SET_DUMPABLE, 0)`` — the process cannot dump at all. This must run
  in the process that dies, AFTER exec: the flag is reset to 1 by every exec, so
  a wrapper parent or a ``preexec_fn`` cannot do it for the child.
* ``faulthandler.enable()`` — a SIGSEGV/SIGABRT still prints a Python stack to
  stderr. That stack is the only thing the cores were ever used for.

Set ``FHIR4DS_KEEP_CORES=1`` to keep cores, for the BUGFIX-019 workflow where
the contents of memory matter and the crash reproduces on demand.

Every step is guarded: a host without prctl, a closed stderr, or an interpreter
started with ``-S`` (which never imports this) must behave exactly as before.
"""

from __future__ import annotations

import os

_PR_SET_DUMPABLE = 4


def _configure() -> None:
    if os.environ.get("FHIR4DS_KEEP_CORES") == "1":
        return
    try:
        import faulthandler

        faulthandler.enable()
    except Exception:  # noqa: BLE001 - a prelude must never break the interpreter
        pass
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
    except Exception:  # noqa: BLE001 - non-glibc hosts keep their old behaviour
        pass


_configure()
