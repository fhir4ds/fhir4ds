"""FHIR4-156: the stall banner must not cost a test the output it prints afterwards.

The watchdog prints its banner by suspending pytest's capture. It used to lift
only the GLOBAL capture; with an active ``capsys`` that replaced the test's
``sys.stdout`` with another object for good, so ``capsys.readouterr()`` lost
everything printed after the banner. Any test running past ``--stall-warn``
(default 120 s) was affected: ``test_five_clean_run_pairs_of_one_real_measure_agree``
saw 3 of its 5 attempts under load and failed on the count, while the CLI it
ran had in fact completed all five.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import textwrap

REPO = pathlib.Path(__file__).resolve().parents[2]

PROBE = textwrap.dedent(
    """
    import sys
    import time

    def test_output_printed_after_the_stall_banner_is_still_captured(capsys):
        print("BEFORE")
        first = sys.stdout
        time.sleep(3)  # past --stall-warn=1: the watchdog prints its banner meanwhile
        print("AFTER")
        out = capsys.readouterr().out
        with open(%r, "w") as handle:
            handle.write(
                f"same object: {first is sys.stdout}\\n"
                f"captured: {out!r}\\n"
            )
    """
)


def test_a_test_keeps_its_captured_output_after_the_stall_banner(tmp_path: pathlib.Path) -> None:
    result_file = tmp_path / "result.txt"
    # The watchdog is loaded by the repository's root conftest, so the probe must
    # run inside the tree; it is removed whatever happens.
    probe = pathlib.Path(__file__).parent / "test_zz_stall_capture_probe.py"
    try:
        probe.write_text(PROBE % str(result_file))
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", str(probe), "-q", "-p", "no:cacheprovider", "--stall-warn=1"],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        probe.unlink(missing_ok=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = result_file.read_text()
    assert "same object: True" in result, result
    assert "captured: 'BEFORE\\nAFTER\\n'" in result, result


def test_the_banner_is_written_with_the_capture_fully_suspended() -> None:
    """The source-level pin: the global-only pair is the defect, the full pair the fix."""
    source = (pathlib.Path(__file__).parent / "stall_watchdog.py").read_text()
    emit = source[source.index("def _emit("):]
    assert "manager.suspend()" in emit and "manager.resume()" in emit
    assert "suspend_global_capture(in_=True)" not in emit
    assert "resume_global_capture()" not in emit


def test_the_watchdog_does_not_change_the_buffered_stdout_of_this_process() -> None:
    """Belt and braces in-process: emit() hands the banner to fd 2 and leaves sys.stdout be."""
    import fhir4ds.tests.stall_watchdog as watchdog

    class _State:
        current = None
        started = 0.0
        last_finished: list[str] = []
        record_fd = -1
        record_path = None
        warned = False
        exit_code = 0

    before_out, before_err = sys.stdout, sys.stderr
    watchdog._emit(_State(), "probe banner\n")  # type: ignore[arg-type]
    assert sys.stdout is before_out and sys.stderr is before_err
    assert os.environ.get("PYTEST_CURRENT_TEST") is not None  # we are inside a pytest run
