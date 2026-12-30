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
