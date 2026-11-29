"""WP-28: the capped.sh prelude keeps a crash diagnostic but stops the cores.

On this WSL kernel ``core_pattern`` pipes to ``/wsl-capture-crash``, and
``core(5)`` says ``RLIMIT_CORE`` "is not enforced for core dumps that are piped
to a program", so ``ulimit -c 0`` does not stop a native abort in a test process
from writing a multi-GB core to the Windows disk. ``scripts/nocore/
sitecustomize.py`` is what actually stops it, and ``scripts/capped.sh`` puts it
on ``PYTHONPATH`` so it reaches every ``python3`` the command starts.

These tests assert the OBSERVABLE property in a CHILD process — the kernel's own
``PR_GET_DUMPABLE`` — not that a module was imported. A prelude that imports and
does nothing would pass a weaker test.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_NOCORE_DIR = _REPO_ROOT / "scripts" / "nocore"
_PRELUDE = _NOCORE_DIR / "sitecustomize.py"
_CAPPED = _REPO_ROOT / "scripts" / "capped.sh"

# prctl(2): PR_GET_DUMPABLE returns the current dumpable flag.
_PR_GET_DUMPABLE = 3

_READ_FLAG = (
    "import ctypes;"
    "print(ctypes.CDLL('libc.so.6').prctl(%d, 0, 0, 0, 0))" % _PR_GET_DUMPABLE
)


def _dumpable(extra_env: dict[str, str] | None = None) -> int:
    """The kernel's dumpable flag in a CHILD process started with the prelude."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"FHIR4DS_KEEP_CORES"}
    }
    env["PYTHONPATH"] = str(_NOCORE_DIR)
    if extra_env:
        env.update(extra_env)
    completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", _READ_FLAG],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=True,
    )
    return int(completed.stdout.strip())


def _prctl_available() -> bool:
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0)
    except Exception:  # noqa: BLE001 - a non-glibc host cannot test this
        return False
    return True


pytestmark = pytest.mark.skipif(
    not _prctl_available(), reason="needs glibc prctl (Linux); the prelude is a no-op elsewhere"
)


class TestThePreludeStopsCores:
    def test_the_default_is_non_dumpable(self):
        assert _dumpable() == 0, (
            "the prelude did not clear the dumpable flag, so a crash would still "
            "write a multi-GB core to the Windows disk"
        )

    def test_without_the_prelude_the_process_is_dumpable(self):
        # The CONTROL: the same child, same interpreter, no PYTHONPATH. Without
        # this, a host that is non-dumpable by default would make the test above
        # pass for the wrong reason.
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"PYTHONPATH", "FHIR4DS_KEEP_CORES"}
        }
        completed = subprocess.run(  # noqa: S603
            [sys.executable, "-S", "-c", _READ_FLAG],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=True,
        )
        assert int(completed.stdout.strip()) == 1

    def test_keeping_cores_is_possible(self):
        assert _dumpable({"FHIR4DS_KEEP_CORES": "1"}) == 1, (
            "FHIR4DS_KEEP_CORES=1 must restore the BUGFIX-019 workflow"
        )

    def test_the_prelude_is_import_safe_twice(self):
        completed = subprocess.run(  # noqa: S603
            [sys.executable, "-c", "import importlib, sitecustomize; "
             "importlib.reload(sitecustomize); print('ok')"],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(_NOCORE_DIR)},
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        assert "ok" in completed.stdout


class TestTheWrapperWiresIt:
    def test_capped_sh_puts_the_prelude_on_pythonpath(self):
        text = _CAPPED.read_text()
        assert "nocore" in text and "PYTHONPATH" in text, (
            "capped.sh must put scripts/nocore on PYTHONPATH, otherwise the "
            "prelude only runs in processes that inherit it some other way"
        )

    def test_capped_sh_run_really_is_non_dumpable(self):
        """End to end: run the CHILD THROUGH capped.sh, not just beside it."""
        completed = subprocess.run(  # noqa: S603
            ["bash", str(_CAPPED), "64", "1", sys.executable, "-c", _READ_FLAG],
            capture_output=True,
            text=True,
            env={k: v for k, v in os.environ.items() if k != "FHIR4DS_KEEP_CORES"},
            timeout=120,
        )
        assert completed.returncode == 0, completed.stderr
        assert int(completed.stdout.strip()) == 0

    def test_capped_sh_run_keeps_cores_when_asked(self):
        completed = subprocess.run(  # noqa: S603
            ["bash", str(_CAPPED), "64", "1", sys.executable, "-c", _READ_FLAG],
            capture_output=True,
            text=True,
            env={**os.environ, "FHIR4DS_KEEP_CORES": "1"},
            timeout=120,
        )
        if completed.returncode != 0:
            pytest.skip(f"capped.sh unavailable here: {completed.stderr.strip()[:120]}")
        assert int(completed.stdout.strip()) == 1


class TestTheMLChildrenAreCovered:
    """The ML children are the biggest core producers, and they must be protected
    even when the parent was NOT started through capped.sh."""

    def test_the_child_environment_carries_the_prelude(self):
        from fhir4ds.cql.tests.integration import ml_isolation

        parts = ml_isolation._child_env().get("PYTHONPATH", "").split(os.pathsep)
        assert str(ml_isolation.NOCORE_DIR) in parts, (
            f"the ML child's PYTHONPATH is {parts!r}; without the prelude an "
            "aborting child writes a multi-GB core"
        )
        # ...and the prelude is really there, not just named.
        assert Path(ml_isolation.NOCORE_DIR, "sitecustomize.py").is_file()

    def test_the_prelude_is_a_no_op_on_a_host_without_prctl(self, tmp_path):
        """A non-glibc host must keep working: the prelude may not break Python.

        Simulated by shadowing ``ctypes`` with a module whose ``CDLL`` fails, which
        is what a host without ``libc.so.6`` (or with prctl removed) looks like to
        the prelude.
        """
        (tmp_path / "ctypes.py").write_text(
            "def CDLL(*a, **k):\n    raise OSError('no libc here')\n"
        )
        completed = subprocess.run(  # noqa: S603
            [sys.executable, "-c", "print('ok')"],
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(tmp_path), str(_NOCORE_DIR)]),
            },
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        assert "ok" in completed.stdout
