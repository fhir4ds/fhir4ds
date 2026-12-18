"""Name the test a stalled pytest run stopped on, and fail instead of hanging (FHIR4-121).

A broad parity sweep in this repository does not time out, it STALLS: one test
never returns, the process keeps a core busy, and SIGINT is not serviced. Two
sessions hit it at the same place (``test_[a-l]*``, ~85 % in, inside
``test_cql_interval_part1_unbounded_interval_equality_matches_no_python_cpp``,
after ~1060 preceding tests in one process) and both worked around it with
fresh-process chunks. Before this module a stalled run was indistinguishable
from a slow one: pytest prints a test's *verdict*, so the last printed line was
the last test that FINISHED, and nothing was printed at all until a human
re-ran with ``python3 -u`` or the pipe's 8 KB block filled. "Timed out with no
data" is the verdict nobody can act on.

Three mechanisms, in increasing weight:

1. **A current-test record, written as each test STARTS** — a small file in the
   temp directory (truncated in place, one write + one flush per test) and an
   optional append-only log. If the process is killed outright, the file still
   names the test that never finished. Cost: two syscalls per test.
2. **A stall banner on fd 2** (never on the buffered ``sys.stdout``) once a
   single test has been running longer than ``--stall-warn`` (default 120 s),
   printed ONCE per test: the node id, how long it has run, the tests that just
   finished, and every thread's stack (``faulthandler``). Nothing is printed
   when nothing stalls, so the default broad run looks exactly as it did.
3. **A hard stall timeout** (``--stall-timeout``, default 3600 s) after which
   the same banner is printed and the process exits with :data:`STALL_EXIT_CODE`
   — a deliberate non-verdict: the run FAILS and the log names the test. It
   cannot fire on slow-but-progressing work: the slowest legitimate test in this
   tree is two orders of magnitude below the default (see the module's
   ``MEASURED`` note), so it only converts an unbounded hang into a bounded,
   attributed failure. ``--stall-timeout=0`` disables it.

The timeout relies on the watchdog thread, NOT on a signal: the observed stall
does not service SIGINT, so a signal-based tester (``pytest-timeout``'s
``signal`` method) would wait forever. ``os._exit`` from the watchdog thread
works regardless of what the main thread is stuck in, which is why this module
does not delegate to ``pytest-timeout`` — that package is also not a declared
dependency of this project.

MEASURED on this tree (2026-11-30, ``test_[a-l]*`` = 89 files / 1274 tests):
the stall is accumulated process state, not one slow test — the median test
costs ~0.2 s, the run's address space is flat, and the test that stalls takes
4 s on its own and never finishes after ~1000 predecessors. The default banner
threshold is set well above the slowest legitimate single test measured across
the CQL/DQM trees so it cannot cry wolf; see the FHIR4-121 report for the
histogram.

Which knob changes timing for everyone: ``--stall-warn`` and ``--stall-timeout``
are ON by default (that is the point — "the DEFAULT broad run has one"). Neither
adds measurable time to a test: the watchdog sleeps 1 s per tick and the record
is two syscalls per test. A run that legitimately has a single test longer than
120 s prints one informational banner for it; nothing else changes.
"""

from __future__ import annotations

import faulthandler
import io
import os
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import pytest

#: Seconds a single test may run before the banner is printed. Informational only.
DEFAULT_WARN_S = 120.0

#: Seconds a single test may run before the run is aborted with a named failure.
#: 0 disables the abort. Every legitimate test in this tree is far below this.
DEFAULT_TIMEOUT_S = 3600.0

#: Exit status of a run the watchdog aborted. Distinct from pytest's own codes
#: (0 ok, 1 failures, 2 interrupted, 3 internal error, 4 usage error, 5 no tests)
#: so a wrapper can tell "stalled" from "failed" without parsing text.
STALL_EXIT_CODE = 66

#: How many finished tests the banner shows. The tail is what distinguishes
#: "one test hangs" from "everything after a point started failing to finish".
TAIL = 8

RECORD_ENV = "FHIR4DS_TEST_RECORD"

OPT_WARN = "--stall-warn"
OPT_TIMEOUT = "--stall-timeout"
OPT_LOG = "--stall-log"


class _Fd:
    """A text sink onto a raw fd: unbuffered, so a killed run keeps every byte."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def write(self, text: str) -> int:
        return os.write(self._fd, text.encode("utf-8", "replace"))

    def flush(self) -> None:  # faulthandler calls it
        return None

    def fileno(self) -> int:  # faulthandler needs it
        return self._fd

    def isatty(self) -> bool:
        return False


def _original_stderr() -> int:
    """Duplicate of whatever fd 2 was when this module was imported — a FALLBACK only.

    It is not the primary route: measured on this repository, the root conftest is
    imported while pytest's ``--capture=fd`` may already have pointed fd 2 at a
    per-test temp file, so this duplicate can itself be a capture file (the banner
    then vanishes with ``os._exit``). :func:`_emit` therefore suspends the capture
    manager first and only falls back to this descriptor when there is no capture
    plugin to ask.
    """
    try:
        return os.dup(2)
    except OSError:  # no fd 2 at all (a daemonised process): fall back to it anyway
        return 2


@dataclass
class _State:
    """What the watchdog needs to know; all of it is per-process."""

    warn_s: float
    timeout_s: float
    started: float | None = None
    nodeid: str = ""
    index: int = 0
    finished: deque[tuple[str, float]] = field(default_factory=lambda: deque(maxlen=TAIL))
    warned: str = ""
    stop: threading.Event = field(default_factory=threading.Event)
    record_fd: int = -1
    record_path: Path | None = None
    log: io.TextIOBase | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def elapsed(self) -> float:
        return 0.0 if self.started is None else time.monotonic() - self.started


_STATE: _State | None = None
_CONFIG: pytest.Config | None = None
_ERR = _Fd(_original_stderr())


# -- options ------------------------------------------------------------------------------------


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("fhir4ds", "fhir4ds test infrastructure")
    group.addoption(
        OPT_WARN,
        type=float,
        default=DEFAULT_WARN_S,
        metavar="SECONDS",
        help=(
            "print a stall banner (current test, recent tests, every thread's stack) once a "
            f"single test has run this long (default: {DEFAULT_WARN_S:g}; 0 disables)"
        ),
    )
    group.addoption(
        OPT_TIMEOUT,
        type=float,
        default=DEFAULT_TIMEOUT_S,
        metavar="SECONDS",
        help=(
            "abort the run with exit status "
            f"{STALL_EXIT_CODE} once a single test has run this long (default: "
            f"{DEFAULT_TIMEOUT_S:g}; 0 disables)"
        ),
    )
    group.addoption(
        OPT_LOG,
        default=None,
        metavar="PATH",
        help=(
            "append '<seconds> <nodeid>' per finished test to PATH, for a timing histogram "
            "(default: off)"
        ),
    )


# -- recording ----------------------------------------------------------------------------------


def _open_record(state: _State, path: Path) -> None:
    state.record_path = path
    state.record_fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)


def _record(state: _State, line: str) -> None:
    """Truncate-in-place + write: the file always holds the CURRENT test only."""
    if state.record_fd < 0:
        return
    try:
        os.ftruncate(state.record_fd, 0)
        os.lseek(state.record_fd, 0, os.SEEK_SET)
        os.write(state.record_fd, line.encode("utf-8", "replace"))
    except OSError:
        pass


def pytest_configure(config: pytest.Config) -> None:
    global _STATE, _CONFIG
    _CONFIG = config
    state = _State(
        warn_s=float(config.getoption(OPT_WARN)),
        timeout_s=float(config.getoption(OPT_TIMEOUT)),
    )
    log_path = config.getoption(OPT_LOG)
    if log_path:
        state.log = open(  # noqa: SIM115 - lives for the session
            log_path, "a", buffering=1, encoding="utf-8"
        )
    _STATE = state

    record = os.environ.get(RECORD_ENV)
    path = Path(record) if record else Path(tempfile.gettempdir()) / (
        f"fhir4ds-pytest-current-test.{os.getpid()}"
    )
    try:
        _open_record(state, path)
    except OSError:
        state.record_fd = -1  # a read-only /tmp must not break the run

    if state.warn_s > 0 or state.timeout_s > 0:
        threading.Thread(target=_watch, args=(state,), name="fhir4ds-stall-watchdog", daemon=True).start()


def pytest_unconfigure(config: pytest.Config) -> None:
    state = _STATE
    if state is None:
        return
    state.stop.set()
    if state.log is not None:
        state.log.close()
    if state.record_fd >= 0:
        try:
            os.close(state.record_fd)
        except OSError:
            pass
        # Leaving the file behind is the point when the process was killed, but a
        # clean exit should not litter the temp directory.
        if state.record_path is not None:
            try:
                state.record_path.unlink()
            except OSError:
                pass
    if _ERR.fileno() != 2:
        try:
            os.close(_ERR.fileno())
        except OSError:
            pass


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logstart(nodeid: str, location: tuple[str, int | None, str]) -> None:
    state = _STATE
    if state is None:
        return
    with state.lock:
        state.index += 1
        state.nodeid = nodeid
        state.started = time.monotonic()
        state.warned = ""
        _record(state, f"{state.index} {nodeid}\n")
        if state.log is not None:
            state.log.write(f"START {state.index} {nodeid}\n")


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logfinish(nodeid: str, location: tuple[str, int | None, str]) -> None:
    state = _STATE
    if state is None:
        return
    with state.lock:
        duration = state.elapsed()
        state.finished.append((nodeid, duration))
        state.started = None
        state.nodeid = ""
        if state.log is not None:
            state.log.write(f"DONE {duration:.3f} {nodeid}\n")


# -- the watchdog -------------------------------------------------------------------------------


def _banner(state: _State, reason: str, *, fatal: bool) -> str:
    lines = [
        "",
        "=" * 100,
        f"FHIR4-121 STALL WATCHDOG: {reason}",
        f"  current test : {state.nodeid}",
        f"  running for  : {state.elapsed():.1f} s (test #{state.index} of this run)",
    ]
    if state.finished:
        lines.append(f"  last {len(state.finished)} finished:")
        for nodeid, duration in state.finished:
            lines.append(f"    {duration:8.2f} s  {nodeid}")
    if state.record_path is not None:
        lines.append(f"  current-test record: {state.record_path}")
    if fatal:
        lines.append(
            "  The run is being ABORTED (exit status "
            f"{STALL_EXIT_CODE}) instead of hanging: one test never returned, so no verdict "
            "for it can be trusted."
        )
        lines.append("  The stack below is where it is stuck; this banner names the test.")
    else:
        lines.append(
            "  This is NOT a verdict and not an error: a test is simply still running. It is "
            "informational, unless this is"
        )
        lines.append(
            "  the last line for minutes — then the run is stalled, and the stack below is "
            "where it is stuck."
        )
    lines.append("  stacks of every thread follow")
    lines.append("=" * 100)
    return "\n".join(lines) + "\n"


def _emit(state: _State, text: str) -> None:
    """Write the banner where a human will see it, past pytest's capture.

    pytest's default ``--capture=fd`` points fd 1/2 at a temp file for the
    DURATION OF EACH TEST, so a plain ``os.write(2, ...)`` from inside a stalled
    test lands in that test's capture buffer and is discarded with ``os._exit``:
    the run ends with no data at all, which is the failure this module exists to
    prevent (measured — the banner vanished exactly that way before this fix).
    Suspending the capture manager restores the real descriptors for the write,
    and it is the supported way to print from inside a test. A ``dup(2)`` taken
    before capture was installed is the fallback, for a process with no capture
    plugin (or a capture manager that refuses).
    """
    config = _CONFIG
    manager = config.pluginmanager.getplugin("capturemanager") if config is not None else None
    if manager is not None:
        # FHIR4-156: suspend() / resume(), NOT suspend_global_capture(). The test
        # being watched may hold an active fixture capture (``capsys``). pytest's
        # capture manager says so itself: "Need to undo local capsys-et-al if it
        # exists before disabling global capture" - that is what the pair below
        # does. Lifting only the global capture with in_=True swapped the test's
        # ``sys.stdout`` for another object and never put it back, so everything
        # a test printed AFTER the banner was lost to its own capsys.readouterr().
        # Any test running past --stall-warn lost its tail: a 4-minute digest test
        # saw 3 of its 5 attempts and failed on the count.
        try:
            manager.suspend()
        except Exception:  # noqa: BLE001 - printing must never raise into the watchdog
            manager = None
        else:
            try:
                _Fd(2).write(text)
                try:
                    faulthandler.dump_traceback(file=_Fd(2), all_threads=True)  # type: ignore[arg-type]
                except (OSError, ValueError, RuntimeError):
                    pass
            finally:
                try:
                    manager.resume()
                except Exception:  # noqa: BLE001 - the run is being abandoned
                    pass
            return
    try:
        _ERR.write(text)
    except OSError:
        pass
    try:
        faulthandler.dump_traceback(file=_ERR, all_threads=True)  # type: ignore[arg-type]
    except (OSError, ValueError, RuntimeError):
        pass


def _dump(state: _State, reason: str, *, fatal: bool) -> None:
    _emit(state, _banner(state, reason, fatal=fatal))


def _watch(state: _State) -> None:
    while not state.stop.wait(1.0):
        with state.lock:
            elapsed = state.elapsed()
            nodeid = state.nodeid
            if state.started is None or not nodeid:
                continue
            if state.warn_s > 0 and elapsed >= state.warn_s and state.warned != nodeid:
                state.warned = nodeid
                _dump(state, f"a single test has been running for {elapsed:.1f} s", fatal=False)
            if state.timeout_s > 0 and elapsed >= state.timeout_s:
                _dump(
                    state,
                    f"a single test has been running for {elapsed:.1f} s "
                    f"(limit {state.timeout_s:g} s)",
                    fatal=True,
                )
                for stream in (sys.stdout, sys.stderr):
                    try:
                        stream.flush()
                    except (OSError, ValueError):
                        pass
                os._exit(STALL_EXIT_CODE)
