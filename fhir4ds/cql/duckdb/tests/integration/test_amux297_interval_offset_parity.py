"""Interval relationships over DateTime bounds that carry a timezone offset (AMUX-297).

CQL 1.5 (2019May) Appendix B, After / Same As and every interval operator:
"As with all date and time calculations, comparisons are performed respecting
the timezone offset."  ToDateTime (and, with the same words, every conversion
that takes a DateTime string): "If no timezone offset is supplied, the
timezone offset of the evaluation request timestamp is assumed."  The format
it gives is ``hh:mm:ss.fff(Z | +/- hh:mm)``, so ``Z`` is an offset.

Both engines used to compare the WRITTEN components whenever the two bounds
had the same precision, which ignores the offset: a period ending
``20:00-04:00`` (midnight UTC) was "on or before" one ending ``00:00:00`` on
the same date.  With differing precisions both engines already compared the
instants.  A trailing ``Z`` was also stripped first, so ``Z`` behaved as "no
offset".

The evaluation-request offset is an explicit ``EvaluationRequest`` on the
Python engine and in the translator - the default is UTC on every host
(FHIR4-167; ``fhir4ds.evaluation``) - and, since stage 2a
(``extensions/common/evaluation_request.hpp``), the same explicit request
in the C++ extension.  ``utc_evaluation`` therefore pins nothing that the
engines do not already default to; it stays as belt and braces (a test that
ran after one setting a request in-process would otherwise see it).  Under
another evaluation offset the same operands answer differently BY SPEC; a
caller sets that offset with ``fhir4ds.set_evaluation_request``.
"""

from __future__ import annotations

import json
import os
import time

import duckdb
import pytest

from fhir4ds import register
from fhir4ds.cql.duckdb import udf as udf_package
from fhir4ds.cql.duckdb.extension import _register_python_supplements

from .wasm_runtime_helpers import no_python_connection


def _interval(low, high, low_closed=True, high_closed=True):
    return json.dumps({"low": low, "high": high, "lowClosed": low_closed, "highClosed": high_closed})


@pytest.fixture
def utc_evaluation(monkeypatch):
    """Pin the evaluation-request offset to UTC for the test.  Both engines read
    the explicit ``EvaluationRequest`` / native request state (default UTC
    since FHIR4-167); the monkeypatch is belt and braces against a request
    another test left in the process.  The host zone is not read by either
    engine any more, but a request is process-wide, so restore what was set."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    monkeypatch.setattr(udf_package.datetime, "_evaluation_request_offset_minutes", lambda: 0)
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()


@pytest.fixture(params=["cpp_only", "desktop", "python_only"])
def connection(request):
    if request.param == "cpp_only":
        with no_python_connection() as con:
            yield con
        return
    with duckdb.connect(config={"allow_unsigned_extensions": True}) as con:
        if request.param == "desktop":
            assert register(con)["cql_cpp"]
        else:
            _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
        yield con


# (function, expected, (low, high, lowClosed, highClosed), (low, high, lowClosed, highClosed))
# Evaluation-request offset UTC.  Expected values are the reference engine's
# (cqframework/cql-engine Interval, OverlapsEvaluator, IncludedInEvaluator,
# MeetsEvaluator), transliterated.
CASES = [
    # The same instant, written with an offset and without: it is one instant.
    ("intervalOnOrBefore", False,
     ("2026-07-01T00:00:00", "2026-06-30T20:00:00-04:00", True, True),
     ("2026-06-30T23:59:59", "2026-07-01T00:00:00", True, True)),
    ("intervalOnOrAfter", False,
     ("2026-06-30T23:59:59", "2026-07-01T00:00:00", True, True),
     ("2026-07-01T00:00:00", "2026-06-30T20:00:00-04:00", True, True)),
    ("intervalOnOrBefore", True,
     ("2026-07-01T00:00:00", "2026-07-01T00:00:00", True, True),
     ("2026-06-30T20:00:00-04:00", "2026-06-30T20:00:00-04:00", True, True)),
    ("intervalMeets", False,
     ("2024-01-01T00:00:00", "2026-06-30T20:00:00-04:00", True, True),
     ("2026-07-01T00:00:00", "2026-12-31T00:00:00", True, True)),
    ("intervalMeetsBefore", False,
     ("2024-01-01T00:00:00", "2026-06-30T20:00:00-04:00", True, True),
     ("2026-07-01T00:00:00", "2026-12-31T00:00:00", True, True)),
    # Meets through an offset: the successor of ``20:00-04:00`` is one second
    # past midnight UTC, which is where the next interval starts.
    ("intervalMeets", True,
     ("2024-01-01T00:00:00", "2026-06-30T20:00:00-04:00", True, True),
     ("2026-07-01T00:00:01+00:00", "2026-12-31T00:00:00", True, True)),
    ("intervalMeetsBefore", True,
     ("2024-01-01T00:00:00", "2026-06-30T20:00:00-04:00", True, True),
     ("2026-07-01T00:00:01+00:00", "2026-12-31T00:00:00", True, True)),
    # An OPEN millisecond end written with an offset is stepped at its authored
    # precision: its predecessor is ``23:59:59.999+00:00``, not a finer value.
    # The second interval therefore covers the whole day, so the first
    # interval's point is INSIDE it: the two overlap and cannot meet.  That is
    # determined (false, not null) because a second-precision DateTime bound
    # compares as ``.000`` next to a millisecond one: "seconds and milliseconds
    # are combined as a single precision" (CQL 1.4; cql-tests a3cb48b,
    # DateTimeIncludedInNoMillisecondsTrue).
    ("intervalMeets", False,
     ("2026-07-01T00:00:00", "2026-07-01T00:00:00", True, True),
     ("2026-07-01T00:00:00.000", "2026-07-01T00:00:00.000+00:00", True, False)),
    ("intervalMeetsAfter", False,
     ("2026-07-01T00:00:00", "2026-07-01T00:00:00", True, True),
     ("2026-07-01T00:00:00.000", "2026-07-01T00:00:00.000+00:00", True, False)),
    # A point exactly on an open end is outside, whichever way it is written.
    ("intervalOverlaps", False,
     ("2026-06-30T20:00:00.000-04:00", "2026-06-30T20:00:00.000-04:00", True, True),
     ("2024-01-01T00:00:00.000", "2026-07-01T00:00:00.000", True, False)),
    ("intervalOverlaps", False,
     ("2026-06-30T20:00:00.000-04:00", "2026-06-30T20:00:00.000-04:00", True, True),
     ("2024-01-01T00:00:00.000+00:00", "2026-07-01T00:00:00.000+00:00", True, False)),
    ("intervalIncludedIn", False,
     ("2026-07-01T00:00+00:00", "2026-07-01T00:00+00:00", True, True),
     ("2024-01-01T00:00:00", "2026-07-01T00:00:00", True, False)),
    ("intervalIncludes", False,
     ("2024-01-01T00:00:00", "2026-07-01T00:00:00", True, False),
     ("2026-07-01T00:00+00:00", "2026-07-01T00:00+00:00", True, True)),
    # Seconds and milliseconds are ONE precision (CQL reference §Overlaps,
    # from 1.4; cql-tests DateTimeIncludedInNoMillisecondsTrue): the
    # millisecond point interval sits just before the open second-precision
    # high bound, so this is determined, offsets notwithstanding.
    ("intervalOverlaps", True,
     ("2026-06-30T23:59:59.000Z", "2026-06-30T23:59:59.000Z", True, True),
     ("2024-01-01T00:00:00+00:00", "2026-07-01T00:00:00+00:00", True, False)),
    # Z is an offset: it is UTC, not "no offset".
    ("intervalOverlaps", True,
     ("2026-06-30T23:59:59.000", "2026-06-30T23:59:59.000", True, True),
     ("2024-01-01T00:00:00.000Z", "2026-07-01T00:00:00.000Z", True, False)),
    ("intervalIncludes", True,
     ("2024-01-01T00:00:00.000+00:00", "2026-07-01T00:00:00.000+00:00", True, True),
     ("2026-06-30T23:59:59.000Z", "2026-06-30T23:59:59.000Z", True, True)),
    ("intervalOverlaps", True,
     ("2026-07-01T05:29:59.000+05:30", "2026-07-01T05:29:59.000+05:30", True, True),
     ("2024-01-01T00:00:00.000Z", "2026-07-01T00:00:00.000Z", True, False)),
    # Two real offsets: the same wall-clock hour is not the same instant.
    ("intervalOnOrBefore", False,
     ("2026-06-30T20:00:00-04:00", "2026-06-30T20:00:00-04:00", True, True),
     ("2026-07-01T05:29:59+05:30", "2026-07-01T05:29:59+05:30", True, True)),
    # Nothing to normalize: the written components decide, as before.
    ("intervalOverlaps", True,
     ("2024-01-01T00:00:00.000", "2026-07-01T00:00:00.000", True, False),
     ("2026-06-30T23:59:59.000", "2026-06-30T23:59:59.000", True, True)),
]


@pytest.mark.usefixtures("utc_evaluation")
@pytest.mark.parametrize(("function", "expected", "left", "right"), CASES,
                         ids=[f"{function}-{index}" for index, (function, *_rest) in enumerate(CASES)])
def test_offset_bearing_bounds_compare_as_instants(connection, function, expected, left, right):
    got = connection.execute(f"SELECT {function}(?, ?)", [_interval(*left), _interval(*right)]).fetchone()[0]
    assert got is expected, f"{function}({_interval(*left)}, {_interval(*right)}) -> {got!r}, expected {expected!r}"


@pytest.mark.usefixtures("utc_evaluation")
def test_a_naive_value_takes_the_evaluation_request_offset():
    """A naive value IS the evaluation-request offset: move it and the order moves.

    ``2026-07-01T00:00:00+05:00`` is 2026-06-30T19:00Z.  A naive midnight is
    after it under a UTC evaluation request and the same instant under a
    ``+05:00`` one.
    """
    import fhir4ds.cql.duckdb.udf.datetime as datetime_udf
    from fhir4ds.cql.duckdb.udf.interval import _t_compare_with_offsets

    naive = "2026-07-01T00:00:00"
    aware = "2026-07-01T00:00:00+05:00"
    assert _t_compare_with_offsets(naive, aware) == 1
    original = datetime_udf._evaluation_request_offset_minutes
    datetime_udf._evaluation_request_offset_minutes = lambda: 300
    try:
        assert _t_compare_with_offsets(naive, aware) == 0
        assert _t_compare_with_offsets("2026-07-01T00:00:00Z", aware) == 1, "Z is UTC, whatever the request offset"
        # The reference normalizes by the FINER precision: a day-precision bound
        # beside an hour-precision offset-bearing one is normalized, then
        # compared at day precision.  ``2012-01-04T23:00-05:00`` is
        # 2012-01-05T04:00Z, so the two share their day: uncertain, not ordered.
        # (evaluation offset +05:00 in this block)
        assert _t_compare_with_offsets("2012-01-05T", "2012-01-04T23:00-05:00") is None
        assert _t_compare_with_offsets("2012-01-05T", "2012-01-04T13:00-05:00") == 1
    finally:
        datetime_udf._evaluation_request_offset_minutes = original


@pytest.mark.usefixtures("utc_evaluation")
def test_no_offset_on_either_side_leaves_the_written_components_alone():
    """The offset rule does not apply when neither bound carries one, nor to a
    day-precision pair: those keep the comparison they had."""
    from fhir4ds.cql.duckdb.udf.interval import _NOT_WITH_OFFSET, _t_compare_with_offsets

    assert _t_compare_with_offsets("2026-07-01T00:00:00", "2026-07-01T00:00:00+00:00") == 0
    assert _t_compare_with_offsets("2024-01-01", "2024-01-01") is _NOT_WITH_OFFSET
    assert _t_compare_with_offsets("T12:00:00", "T12:00:00") is _NOT_WITH_OFFSET
