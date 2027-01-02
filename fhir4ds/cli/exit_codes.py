"""The exit-code rule shared by the package CLIs.

Exit 2 is for invalid command-line or config input: what the user typed
names something that cannot be what the command needs (a missing file, a
directory where a file was named, a file the process may not read, a value
that does not parse, a CQL text that does not parse). Exit 1 is a failure of
the run itself: a refused write (permissions on an output location), a full
disk, a database I/O error, or any other error while the command ran. The rule
was first written down for ``claims`` (ARCH-003); the other CLIs call the same
classifier so one failure has one code everywhere.

The classifier is phase-aware (ARCH-003 "separate the run phase"): inside
:func:`run_phase` only a path shape or an unreadable file the user named is
still input; every other exception there, engine or code, is a failure of the
run. ``cli/main.py`` is the last boundary: an exception that escapes a command
is reported by :func:`report` when it is one of these classes, and a bug
(anything else) keeps its traceback.

Rule shape (a test pins each row):

======================================  ============  =====
exception                              input phase   run phase
======================================  ============  =====
``InvalidInputError``                   2             2
``FileNotFoundError`` / ``NotADirectoryError`` / ``IsADirectoryError``  2  2
``FileExistsError`` (input phase only)   2             1
``PermissionError`` on an existing file 2             2
``UnicodeDecodeError``                  2             1
``CQLError``                            2             1
``ValueError`` / ``TypeError`` / ``JSONDecodeError``  2             1
``RefusedWriteError`` (an output)    1             1
any other ``OSError`` (refused write)  1             1
``duckdb.Error`` / anything else        1             1
======================================  ============  =====

The JSON-envelope adapters (``cql``, ``verify``, ``fhirpath``) do not raise:
they catch everything and print ``{ok: false, diagnostics}``. The same rule
decides their code (:func:`exit_code_for_envelope`): a diagnostic that says
the user's text or files were wrong is 2, any other failure of the run is 1.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from typing import NoReturn

import duckdb

from fhir4ds.cql.errors import CQLError
from fhir4ds.operations.envelopes import Diagnostics
from fhir4ds.operations.errors import DiagnosticCode

#: A path the user named that cannot be what the command needs.
INPUT_PATH_ERRORS = (FileNotFoundError, NotADirectoryError, IsADirectoryError)

EXIT_INVALID_INPUT = 2
EXIT_RUN_FAILED = 1

#: Errors that ``cli/main.py`` reports instead of letting a traceback escape:
#: invalid input, I/O and the engine. Anything else is a bug and keeps its traceback.
REPORTABLE_ERRORS = (ValueError, OSError, duckdb.Error)


class InvalidInputError(ValueError):
    """What the user gave the command cannot be used: the message names the
    argument or file (``cli/inputs.py`` raises it at the input boundary)."""


class RefusedWriteError(OSError):
    """A write the process may not perform on an OUTPUT path (permissions,
    a full disk): a failure of the run whatever the exception the OS raised,
    so a ``PermissionError`` on an existing output file is never mistaken for
    an unreadable input (``cli/inputs.py`` raises it)."""


_PHASE: ContextVar[str] = ContextVar("fhir4ds_cli_phase", default="input")


@contextlib.contextmanager
def run_phase() -> Iterator[None]:
    """Mark the section of a command that evaluates: inside it, an exception
    that is not a path shape is a failure of the run (exit 1)."""
    token = _PHASE.set("run")
    try:
        yield
    finally:
        _PHASE.reset(token)


#: The diagnostic codes of the JSON envelopes that report what the user gave
#: the command (a text that does not parse or translate, a file, a dataset).
INPUT_DIAGNOSTIC_CODES = frozenset(
    {
        DiagnosticCode.PARSE_ERROR,
        DiagnosticCode.TRANSLATION_ERROR,
        DiagnosticCode.INPUT_ERROR,
        DiagnosticCode.DATASET_ERROR,
        DiagnosticCode.NOT_FOUND,
    }
)


def exit_code_for_envelope(diagnostics: Sequence[Diagnostics]) -> int:
    """The exit code of a ``ok: false`` JSON envelope (ARCH-003, the table in
    the module docstring): ``2`` when an error diagnostic names the user's
    input, ``1`` for a failure of the run."""
    for diagnostic in diagnostics:
        if diagnostic.severity == "error" and diagnostic.code in INPUT_DIAGNOSTIC_CODES:
            return EXIT_INVALID_INPUT
    return EXIT_RUN_FAILED


def _is_an_unreadable_input(exc: PermissionError) -> bool:
    """An existing file the process may not read is input the user named;
    a refused write (the path does not exist yet, or it is a directory)
    is a failure of the run. An output path never reaches this predicate:
    ``cli/inputs.py`` raises ``RefusedWriteError`` for it."""
    path = exc.filename
    return isinstance(path, (str, bytes, os.PathLike)) and os.path.isfile(path)


def is_invalid_input(exc: BaseException) -> bool:
    """True when ``exc`` reports invalid command-line or config input."""
    if isinstance(exc, InvalidInputError):
        return True
    if isinstance(exc, PermissionError):
        return _is_an_unreadable_input(exc)
    if isinstance(exc, INPUT_PATH_ERRORS):
        return True
    if _PHASE.get() == "input" and isinstance(exc, FileExistsError):
        # A file where a directory was named (a store, an output directory).
        return True
    if isinstance(exc, OSError):
        # A refused write or a full disk is a failure of the run, not something
        # the user typed.
        return False
    return _PHASE.get() == "input" and isinstance(exc, (ValueError, TypeError, CQLError))


def exit_code_for(exc: BaseException) -> int:
    """ARCH-003: ``2`` for what the user typed or gave us, ``1`` for I/O and
    engine failures, by the table in the module docstring."""
    return EXIT_INVALID_INPUT if is_invalid_input(exc) else EXIT_RUN_FAILED


def report(program: str, exc: BaseException) -> int:
    """Print one typed line for ``exc`` on stderr and return its exit code."""
    print(f"{program}: {describe(exc)}", file=sys.stderr)
    return exit_code_for(exc)


def report_and_exit(program: str, exc: BaseException) -> NoReturn:
    raise SystemExit(report(program, exc))


def describe(exc: BaseException) -> str:
    """``str(exc)``, with the exception class named where its message alone
    does not say what kind of thing broke (an ``OSError`` from the engine)."""
    text = str(exc)
    if isinstance(exc, (RefusedWriteError, INPUT_PATH_ERRORS)):
        # Already names the option and path, or is a path shape.
        return text
    if isinstance(exc, OSError) or isinstance(exc, duckdb.Error):
        return f"{type(exc).__name__}: {text}"
    return text
