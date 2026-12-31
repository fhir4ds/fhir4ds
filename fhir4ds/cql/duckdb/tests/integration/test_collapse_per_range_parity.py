"""Collapse's merge window stops at the range maximum when `per` leaves it.

CQL 1.5 §9.1 Collapse merges intervals whose boundaries overlap or meet
within `per`; the window of an interval is ``[low, high + per]``. A high bound
near the end of its type (§1.6 Date ``@9999-12-31``, §1.7 DateTime
``@9999-12-31T23:59:59.999``) extended by `per` can leave the range. Every
point of the type lies within `per` of such a bound, so the window reaches the
range maximum: the intervals merge, the output keeps the ORIGINAL boundaries,
and nothing errors. Keeping the unextended bound instead keeps
``@9999-12-29`` and ``@9999-12-31`` apart under a 3-day `per`.

The three surfaces (C++ only, desktop, Python only) must answer alike.
"""

from __future__ import annotations

import json

import pytest

from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)


def _interval(low: str, high: str) -> str:
    return f"Interval[@{low}, @{high}]"


def _expected(low: str, high: str) -> list[dict]:
    return [{"low": low, "high": high, "lowClosed": True, "highClosed": True}]


# (intervals, per, expected intervals). The first five extensions leave the
# range; the next three stay inside it and must NOT merge (a window that merely
# meets the next low still merges, so the controls leave a gap); the last is the
# incompatible-per control.
CASES = [
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "3 days",
        _expected("9999-12-29", "9999-12-31"),  # 12-29 + 3 days = 10000-01-01
    ),
    (
        [_interval("9999-12-30T00", "9999-12-30T00"), _interval("9999-12-31T12", "9999-12-31T12")],
        "2 days",
        _expected("9999-12-30T00", "9999-12-31T12"),  # + 2 days leaves the range
    ),
    (
        [_interval("9999-12-31T23:59:58", "9999-12-31T23:59:58"),
         _interval("9999-12-31T23:59:59", "9999-12-31T23:59:59")],
        "2 seconds",
        _expected("9999-12-31T23:59:58", "9999-12-31T23:59:59"),  # + 2 s = 10000-01-01T00:00:00
    ),
    (
        [_interval("9998", "9998"), _interval("9999", "9999")],
        "2 years",
        _expected("9998", "9999"),  # 9998 + 2 years = 10000
    ),
    (
        [_interval("9999-10", "9999-10"), _interval("9999-12", "9999-12")],
        "3 months",
        _expected("9999-10", "9999-12"),  # 9999-10 + 3 months = 10000-01
    ),
    (
        [_interval("9999-07", "9999-07"), _interval("9999-11", "9999-11")],
        "2 months",
        _expected("9999-07", "9999-07")
        + _expected("9999-11", "9999-11"),  # 9999-09, successor 9999-10 < 9999-11
    ),
    (
        [_interval("9999-12-27", "9999-12-27"), _interval("9999-12-31", "9999-12-31")],
        "2 days",
        _expected("9999-12-27", "9999-12-27")
        + _expected("9999-12-31", "9999-12-31"),  # 12-29, successor 12-30 < 12-31: apart
    ),
    (
        [_interval("9999-12-29T00", "9999-12-29T00"), _interval("9999-12-31T12", "9999-12-31T12")],
        "2 days",
        _expected("9999-12-29T00", "9999-12-29T00")
        + _expected("9999-12-31T12", "9999-12-31T12"),  # 12-31T00 < 12-31T12
    ),
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "1 'cm'",
        None,  # an incompatible per is null
    ),
]


@pytest.mark.parametrize(("intervals", "per", "expected"), CASES,
                         ids=["days-overflow", "datetime-overflow", "seconds-overflow", "years-overflow",
                              "months-overflow", "days-in-range", "datetime-in-range", "months-in-range",
                              "incompatible-per"])
def test_collapse_per_window_stops_at_the_range_maximum(connection, intervals, per, expected):
    sql = translate_cql(
        f"library T\ncontext Patient\ndefine X: collapse {{ {', '.join(intervals)} }} per {per}")["X"].to_sql()
    value = connection.execute(f"SELECT ({sql})").fetchone()[0]
    assert (json.loads(value) if isinstance(value, str) else value) == expected


# Per values that must NOT be taken for a range stop, and the per-of-exactly-
# one-unit decision at the range end. The first three carry a per past the
# supported-value cap (year 10000, hour 1e8): the quantity cannot be applied at
# all, so no extension applies and the bounds stay apart (§9.1 gives the window
# size `per`; a value with no representable size widens nothing). The next four
# take the `per 1 unit` path (no extension, overlaps-or-meets at the per-unit
# precision) with the high bound at the type maximum: its successor lies beyond
# every representable point, so the window reaches the maximum and the intervals
# merge. Then two in-range controls that stay apart. The last three: a sub-day
# per on Date-precision bounds is restated in whole days (§9.1: a temporal per
# partitions the Date value-space in units of size `per`; 48 hours = 2 days), and
# one below a whole day extends nothing.
RANGE_CASES = [
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "20000 years",
        _expected("9999-12-29", "9999-12-29") + _expected("9999-12-31", "9999-12-31"),
    ),
    (
        [_interval("9999-12-30T00", "9999-12-30T00"), _interval("9999-12-31T12", "9999-12-31T12")],
        "200000000 hours",
        _expected("9999-12-30T00", "9999-12-30T00")
        + _expected("9999-12-31T12", "9999-12-31T12"),
    ),
    (
        [_interval("9999-12-29T00", "9999-12-29T00"), _interval("9999-12-31T12", "9999-12-31T12")],
        "5000000 days",
        _expected("9999-12-29T00", "9999-12-29T00")
        + _expected("9999-12-31T12", "9999-12-31T12"),
    ),
    (
        [_interval("9999-12-31", "9999-12-31"), _interval("9999-12-31", "9999-12-31")],
        "1 day",
        _expected("9999-12-31", "9999-12-31"),  # successor of the maximum: merge, no error
    ),
    (
        [_interval("9999-12-31T23", "9999-12-31T23"), _interval("9999-12-31T23", "9999-12-31T23")],
        "1 hour",
        _expected("9999-12-31T23", "9999-12-31T23"),
    ),
    (
        [_interval("9999-12-31T23:59", "9999-12-31T23:59"),
         _interval("9999-12-31T23:59", "9999-12-31T23:59")],
        "1 minute",
        _expected("9999-12-31T23:59", "9999-12-31T23:59"),
    ),
    (
        [_interval("9999-12-31T23:59:59", "9999-12-31T23:59:59"),
         _interval("9999-12-31T23:59:59", "9999-12-31T23:59:59")],
        "1 second",
        _expected("9999-12-31T23:59:59", "9999-12-31T23:59:59"),
    ),
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "1 day",
        _expected("9999-12-29", "9999-12-29") + _expected("9999-12-31", "9999-12-31"),
    ),
    (
        [_interval("9999-12-31T21", "9999-12-31T21"), _interval("9999-12-31T23", "9999-12-31T23")],
        "1 hour",
        _expected("9999-12-31T21", "9999-12-31T21")
        + _expected("9999-12-31T23", "9999-12-31T23"),
    ),
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "48 hours",
        _expected("9999-12-29", "9999-12-31"),  # 2 days: 12-29 + 2 days meets 12-31
    ),
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "24 hours",
        _expected("9999-12-29", "9999-12-31"),  # 1 day: meets
    ),
    (
        [_interval("9999-12-29", "9999-12-29"), _interval("9999-12-31", "9999-12-31")],
        "12 hours",
        _expected("9999-12-29", "9999-12-29") + _expected("9999-12-31", "9999-12-31"),  # 0 days
    ),
]


@pytest.mark.parametrize(("intervals", "per", "expected"), RANGE_CASES,
                         ids=["over-cap-years", "over-cap-hours", "over-cap-days", "one-day-at-maximum",
                              "one-hour-at-maximum", "one-minute-at-maximum", "one-second-at-maximum",
                              "one-day-in-range", "one-hour-in-range", "sub-day-per-date",
                              "whole-day-per-date", "sub-day-per-date-under-a-day"])
def test_collapse_per_value_decides_the_window(connection, intervals, per, expected):
    sql = translate_cql(
        f"library T\ncontext Patient\ndefine X: collapse {{ {', '.join(intervals)} }} per {per}")["X"].to_sql()
    value = connection.execute(f"SELECT ({sql})").fetchone()[0]
    assert (json.loads(value) if isinstance(value, str) else value) == expected
