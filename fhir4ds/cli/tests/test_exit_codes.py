"""One invalid-input classifier for every package CLI (CR2-P-003)."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.cli.exit_codes import exit_code_for


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bad config"),
        FileNotFoundError("no such mapping"),
        NotADirectoryError("a file where a directory was named"),
        IsADirectoryError("a directory where a file was named"),
    ],
)
def test_invalid_command_line_input_exits_2(exc):
    assert exit_code_for(exc) == 2


def test_an_existing_file_the_process_may_not_read_is_invalid_input(tmp_path):
    locked = tmp_path / "Locked.cql"
    locked.write_text("library", encoding="utf-8")
    locked.chmod(0)
    try:
        assert exit_code_for(PermissionError(13, "Permission denied", str(locked))) == 2
    finally:
        locked.chmod(0o600)


@pytest.mark.parametrize(
    "exc",
    [
        # A refused write: the output does not exist yet.
        PermissionError(13, "Permission denied", "/locked/out/report.json"),
        duckdb.IOException("IO Error: No space left on device"),
    ],
)
def test_a_failure_of_the_run_exits_1(exc):
    assert exit_code_for(exc) == 1
