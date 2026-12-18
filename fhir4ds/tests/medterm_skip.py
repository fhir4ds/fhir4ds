"""Skip helpers for tests that need the optional medterm4ds ENGINE.

Installing the ``terminology`` extra is not enough: ``InProcessTerminologyEndpoint``
opens a terminology database that medterm4ds builds from a UMLS licence the
CI runner does not have. Such a test must skip (an environment the fixture
cannot provide), not error at setup (FHIR4-153).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TypeVar

import pytest

_T = TypeVar("_T", bound=Callable)


def skip_unless_medterm4ds_engine() -> None:
    """Skip the current test unless the in-process medterm4ds engine can be built.

    Only the one condition a runner cannot satisfy makes the test skip:
    ``TerminologyDatabaseUnavailable`` (medterm4ds has no terminology database;
    building one needs a UMLS licence) and a missing ``medterm4ds`` package.
    Any OTHER failure while building the engine still raises: a broken engine is
    a failed test, not a skipped one.

    Building the engine is the check itself: it is exactly what the test is about
    to do. The engine built here is only probed and dropped.
    """
    pytest.importorskip("medterm4ds")
    from fhir4ds.cql.terminology.in_process_adapter import (
        InProcessTerminologyEndpoint,
        TerminologyDatabaseUnavailable,
    )

    try:
        InProcessTerminologyEndpoint()
    except TerminologyDatabaseUnavailable as exc:
        pytest.skip(f"the in-process medterm4ds engine cannot be built here: {exc}")
    except ImportError as exc:
        pytest.skip(f"medterm4ds cannot be imported here: {exc}")


def needs_medterm4ds_engine(fn: _T) -> _T:
    """Decorator form of :func:`skip_unless_medterm4ds_engine` for one test."""

    @functools.wraps(fn)
    def _wrapper(*args: object, **kwargs: object) -> object:
        skip_unless_medterm4ds_engine()
        return fn(*args, **kwargs)

    return _wrapper  # type: ignore[return-value]
