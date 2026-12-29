"""The exit-code rule shared by the package CLIs.

Exit 2 is for invalid command-line or config input: what the user typed
names something that cannot be what the command needs (a missing file, a
directory where a file was named, a file the process may not read, a value
that does not parse). Exit 1 is a failure of the run itself: a refused
write (permissions on an output location), a full disk, a database I/O
error, or any other error while the command ran. The rule was first written
down for ``claims`` (ARCH-003); the other CLIs call the same classifier so
one failure has one code everywhere.
"""

from __future__ import annotations

import os

import duckdb

#: A path the user named that cannot be what the command needs.
INPUT_PATH_ERRORS = (FileNotFoundError, NotADirectoryError, IsADirectoryError)

EXIT_INVALID_INPUT = 2
EXIT_RUN_FAILED = 1


def _is_an_unreadable_input(exc: PermissionError) -> bool:
    """An existing file the process may not read is input the user named;
    a refused write (the path does not exist yet, or it is a directory)
    is a failure of the run."""
    path = exc.filename
    return isinstance(path, (str, bytes, os.PathLike)) and os.path.isfile(path)


def is_invalid_input(exc: BaseException) -> bool:
    """True when ``exc`` reports invalid command-line or config input."""
    if isinstance(exc, PermissionError):
        return _is_an_unreadable_input(exc)
    if isinstance(exc, OSError) and not isinstance(exc, INPUT_PATH_ERRORS):
        return False
    if isinstance(exc, duckdb.IOException):
        # A read or write that failed while the command ran (a full disk, an
        # unreadable database) is a run failure, not something the user typed.
        return False
    return True


def exit_code_for(exc: BaseException) -> int:
    return EXIT_INVALID_INPUT if is_invalid_input(exc) else EXIT_RUN_FAILED
