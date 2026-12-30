"""R5-CLEANUP (v0.0.31): a failed restore of the process-wide thread stack
size must be visible, not swallowed (REV-A-006)."""
from __future__ import annotations

import logging
import sys
import threading

from fhir4ds.fhirpath.duckdb import udf
from fhir4ds.fhirpath.duckdb.udf import (
    _INLINE_RECURSION_LIMIT_MAX,
    _run_with_recursion_budget,
)


def test_failed_stack_size_restore_is_logged(caplog):
    real_stack_size = threading.stack_size
    sized_calls = {"n": 0}

    def stack_size(size=None):
        # The first sized call configures the worker; the next one restores.
        if size is not None:
            sized_calls["n"] += 1
            if sized_calls["n"] == 2:
                raise ValueError("injected: platform refused the previous stack size")
        return real_stack_size() if size is None else real_stack_size(size)

    budget = _INLINE_RECURSION_LIMIT_MAX + 100
    before = real_stack_size()

    def func():
        return sys.getrecursionlimit()

    original = udf.threading.stack_size
    udf.threading.stack_size = stack_size
    try:
        with caplog.at_level(logging.WARNING, logger="fhir4ds.fhirpath.duckdb.udf"):
            assert _run_with_recursion_budget(func, budget) >= budget
    finally:
        udf.threading.stack_size = original

    assert sized_calls["n"] == 2
    messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("stack size" in m and "ValueError" in m for m in messages), messages
    real_stack_size(before)
