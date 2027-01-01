"""Timezone offsets and precision in the interval / temporal UDFs (v0.0.33 FIX round).

Every case runs the emitted SQL on all three surfaces (C++ only, desktop,
Python only; see ``connection`` in ``test_cql_tests_915af70_runtime_parity``)
under the default UTC evaluation request.

The rule (CQL 1.5, After / Before / Same As and every comparison):
"When comparing DateTime values with different timezone offsets, the values are
normalized to the timezone offset of the evaluation request timestamp, but only
when the comparison precision is hours, minutes, seconds, or milliseconds", and
§ToDateTime / §DateTime: "If no timezone offset is supplied, the timezone offset
of the evaluation request timestamp is assumed."  So an offset-less operand IS
written in the evaluation zone (it never moves) and a pair with an offset on
either side compares as INSTANTS; the three-valued precision rule is unchanged.

Issue ids: REV1A-001, QA-D22-004/005/007/008/009/012, QA-D03-004/006,
QA-D04-001, REV1B-003.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

_MS_YEAR = "Interval[@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999]"


def _sql(expression: str) -> str:
    return translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()


# ---------------------------------------------------------------------------
# REV1A-001 / QA-D04-001: a point beside a temporal bound
# ---------------------------------------------------------------------------
POINT_CASES = [
    # @2024-01-01T01:30:00-01:00 is 02:30Z: outside [00:00Z, 02:00Z].
    ("Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z] contains @2024-01-01T01:30:00-01:00", False),
    ("@2024-01-01T01:30:00-01:00 during Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z]", False),
    # @2024-01-01T01:30:00+01:00 is 00:30Z: inside.
    ("Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z] contains @2024-01-01T01:30:00+01:00", True),
    # An offset-less point is written in the evaluation zone (UTC): inside.
    ("@2024-01-01T01:30:00 in Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z]", True),
    # An offset-bearing point against offset-less bounds: instants.
    ("@2024-01-01T00:30:00Z in Interval[@2024-01-01T00:00:00, @2024-01-01T02:00:00]", True),
    ("@2024-01-01T02:30:00-01:00 in Interval[@2024-01-01T00:00:00, @2024-01-01T02:00:00]", False),
    ("@2024-01-01T01:30:00+02:00 in Interval[@2024-01-01T00:00:00, @2024-01-01T02:00:00]", False),
    # A precision the point lacks still stops the comparison.
    ("@2024-01-01T in Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z]", None),
    ("@2024-01-01T00:00 in Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z]", None),
    ("@2024-01-01T00:00:00 in Interval[@2024-01-01T00:00:00.000Z, @2024-01-01T02:00:00Z]", True),
    # A day-precision point decided away from the boundary.
    ("@2024-01-02T in Interval[@2024-01-01T00:00:00Z, @2024-01-01T02:00:00Z]", False),
    # QA-D04-001: a Date POINT keeps its day precision (CQL 1.5 §ToDateTime,
    # Date overload: "a DateTime with the time components unspecified"), so a
    # Date on the boundary day is null, like @2024-01-01T in
    # cql-tests DateTimeInDayPrecisionAtMillisecondStart; mid-interval it is
    # decided by its day.
    (f"{_MS_YEAR} contains @2024-01-01", None),
    (f"{_MS_YEAR} contains @2024-12-31", None),
    (f"{_MS_YEAR} contains @2024-06-15", True),
    (f"{_MS_YEAR} contains @2024-12-31T", None),
    ("Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999] contains @2026-06-15", True),
    ("Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999] contains @2027-01-01", False),
    # A Date bound beside an offset-bearing point keeps its day precision too.
    ("@2024-01-01T01:30:00Z in Interval[@2024-01-01, @2024-01-01T02:00:00]", None),
    ("@2024-01-01T03:30:00Z in Interval[@2024-01-01, @2024-01-01T02:00:00]", False),
    # includes / included in through an offset (the interval-interval
    # boundary path keeps the Date-boundary reading).
    ("Interval[@2024-01-01, @2024-01-01T02:00:00] includes Interval[@2024-01-01T01:30:00Z, @2024-01-01T01:45:00Z]", True),
    ("Interval[@2024-01-01T02:30:00Z, @2024-01-01T02:45:00Z] included in Interval[@2024-01-01, @2024-01-01T02:00:00]", False),
    ("Interval[@2024-01-01T00:00:00.000Z, @2024-01-01T02:00:00.000Z] includes Interval[@2024-01-01T01:30:00Z, @2024-01-01T01:45:00Z]", True),
    ("Interval[@2024-01-01T00:00:00.000Z, @2024-01-01T02:00:00.000Z] includes Interval[@2024-01-01T01:30:00-01:00, @2024-01-01T01:45:00-01:00]", False),
]


@pytest.mark.parametrize(("expression", "expected"), POINT_CASES,
                         ids=[f"point-{index}" for index in range(len(POINT_CASES))])
def test_point_beside_temporal_bound_compares_as_instant(connection, expression, expected):
    assert connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0] == expected


# QA-D04-001 at the UDF level: the parameter path (a FHIR `dateTime` written
# date-only reaches `intervalContains` as `'2026-01-01'`).
UDF_POINT_CASES = [
    ("2026-01-01", None),
    ("2026-12-31", None),
    ("2026-01-01T", None),
    ("2026-06-15", True),
    ("2026-06-15T", True),
]


@pytest.mark.parametrize(("point", "expected"), UDF_POINT_CASES,
                         ids=[f"udf-point-{index}" for index in range(len(UDF_POINT_CASES))])
def test_date_point_keeps_day_precision(connection, point, expected):
    sql = ("SELECT intervalContains(intervalFromBounds('2026-01-01T00:00:00.000', "
           "'2026-12-31T23:59:59.999', TRUE, TRUE), ?)")
    assert connection.execute(sql, [point]).fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D22-004 / QA-D22-005: duration and difference
# ---------------------------------------------------------------------------
DURATION_CASES = [
    # Day and week read the written wall clock (cql-tests DurationInDaysA).
    ("duration in days between @2024-01-15T10:30:00 and @2024-01-15T10:30:00Z", "0"),
    ("duration in weeks between @2024-01-15T10:30:00 and @2024-01-15T10:30:00Z", "0"),
    ("duration in weeks between @2024-01-15T10:30 and @2024-01-15T10:30:00.123-08:00", "0"),
    # Hours and finer: an offset-less operand is the evaluation zone (UTC).
    ("duration in hours between @2024-01-15T10:30:00 and @2024-01-15T10:30:00Z", "0"),
    ("duration in hours between @2024-01-15T10:30:00 and @2024-01-15T18:30:00-08:00", "16"),
    ("duration in hours between @2024-01-15T10:30:00-08:00 and @2024-01-15T10:30:00-05:00", "-3"),
    ("difference in days between @2024-01-15T10:30:00 and @2024-01-15T10:30:00Z", "0"),
    ("difference in hours between @2024-01-15T10:30:00 and @2024-01-15T10:30:00Z", "0"),
    ("duration in days between @2017-03-12T00:00:00-07:00 and @2017-03-13T00:00:00-06:00", "1"),
    ("hours between @2017-03-12T00:00:00-07:00 and @2017-03-13T00:00:00-06:00", "23"),
    # The uncertainty path applies both offsets: @10:30:00.123-08:00 is
    # 18:30:00.123Z, eight hours later than the wall clock.
    ("duration in milliseconds between @2024-01-15T10:30:00.123-08:00 and @2023-02-28",
     '{"start":-27801000123,"end":-27714600124,"lowClosed":true,"highClosed":true}'),
    ("duration in milliseconds between @2024-01-15T10:30:00.123-08:00 and @2024-01-15T18:30:00.123-08:00", "28800000"),
]


@pytest.mark.parametrize(("expression", "expected"), DURATION_CASES,
                         ids=[f"duration-{index}" for index in range(len(DURATION_CASES))])
def test_duration_and_difference_respect_offsets(connection, expression, expected):
    assert connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0] == expected


# ---------------------------------------------------------------------------
# QA-D22-007: expand over bounds written in different zones
# ---------------------------------------------------------------------------
def _lows(value: str) -> list:
    return json.loads(value)


def test_expand_mixed_zones_compares_instants(connection):
    # @10:30 is 10:30Z; @10:30:00.123-08:00 is 18:30:00.123Z: eight hours of
    # whole minutes, plus the last partition that starts on or before the
    # upper boundary and is clipped to it (the official reading of
    # `expand Interval[@T10:00, @T12:30) per hour -> {T10, T11, T12}`).  The
    # Python engine used to raise "can't compare offset-naive and
    # offset-aware datetimes".
    sql = _sql("expand Interval[@2024-01-15T10:30, @2024-01-15T10:30:00.123-08:00] per 1 minute")
    lows = _lows(connection.execute(f"SELECT ({sql})").fetchone()[0])
    assert len(lows) == 481
    assert lows[0] == "2024-01-15T10:30" and lows[-1] == "2024-01-15T18:30"


@pytest.mark.parametrize(("expression", "expected"), [
    ("expand Interval[@2024-01-15T10:30, @2024-01-15T10:30:00.123-08:00] per 1 day", ["2024-01-15"]),
    # Same written zone: unchanged, the zone kept on every boundary.
    ("expand Interval[@2024-01-15T10:30:00.000-08:00, @2024-01-15T10:30:00.123-08:00] per 1 minute",
     ["2024-01-15T10:30-08:00"]),
    ("expand Interval[@2024-01-15T10:30:00.000-08:00, @2024-01-15T12:30:00.000-08:00] per 1 hour",
     ["2024-01-15T10-08:00", "2024-01-15T11-08:00", "2024-01-15T12-08:00"]),
    # An offset-less bound keeps its spelling.
    ("expand Interval[@2024-01-15T10:30:00.000, @2024-01-15T12:30:00.000Z] per 1 hour",
     ["2024-01-15T10", "2024-01-15T11", "2024-01-15T12"]),
])
def test_expand_zones(connection, expression, expected):
    assert _lows(connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0]) == expected


# QA-D03-006: "the quantity value ... may be any valid positive decimal" - a
# zero per sizes no interval: null on both engines.
@pytest.mark.parametrize("expression", [
    "expand Interval[1, 3] per 0",
    "expand Interval[1, 3] per 0.0",
    "expand Interval[@2024-01-01, @2024-01-03] per 0 days",
])
def test_expand_per_zero_is_null(connection, expression):
    assert connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0] is None


# ---------------------------------------------------------------------------
# QA-D22-008 / QA-D03-004: collapse
# ---------------------------------------------------------------------------
COLLAPSE_CASES = [
    # Interval[null, null] is the whole point-type range: it is an interval
    # VALUE (not a null element), covers the other one, and is the result.
    ("collapse {Interval[null, null], Interval[1, 10]}",
     [{"low": None, "high": None, "lowClosed": True, "highClosed": True}]),
    ("collapse {Interval[1, 10], Interval[null, null]}",
     [{"low": None, "high": None, "lowClosed": True, "highClosed": True}]),
    ("collapse {null, Interval[1, 10]}", [{"low": "1", "high": "10", "lowClosed": True, "highClosed": True}]),
    ("collapse {Interval[null, 3], Interval[1, 5]}", [{"low": None, "high": "5", "lowClosed": True, "highClosed": True}]),
    # Offset bounds meet by instant: 11:30-08:00 is 19:30Z.
    ("collapse {Interval[@2024-01-15T10:30:00.000-08:00, @2024-01-15T11:30:00.000-08:00], "
     "Interval[@2024-01-15T19:30:00.000Z, @2024-01-15T20:30:00.000Z]}",
     [{"low": "2024-01-15T10:30:00.000-08:00", "high": "2024-01-15T20:30:00.000Z",
       "lowClosed": True, "highClosed": True}]),
    ("collapse {Interval[@2026-06-30T20:00:00.000-04:00, @2026-06-30T23:00:00.000-04:00], "
     "Interval[@2026-07-01T00:00:00, @2026-07-01T01:00:00]}",
     [{"low": "2026-06-30T20:00:00.000-04:00", "high": "2026-06-30T23:00:00.000-04:00",
       "lowClosed": True, "highClosed": True}]),
    # ... and they MEET by instant too (the successor of 20:00-04:00 is
    # 00:00:00.001Z): one interval.
    ("collapse {Interval[@2026-06-30T20:00:00.000-04:00, @2026-06-30T20:00:00.000-04:00], "
     "Interval[@2026-07-01T00:00:00.001Z, @2026-07-01T01:00:00Z]}",
     [{"low": "2026-06-30T20:00:00.000-04:00", "high": "2026-07-01T01:00:00Z",
       "lowClosed": True, "highClosed": True}]),
    ("collapse {Interval[@2026-06-30T20:00:00.000-04:00, @2026-06-30T20:00:00.000-04:00], "
     "Interval[@2026-07-01T00:00:00.002Z, @2026-07-01T01:00:00Z]}",
     [{"low": "2026-06-30T20:00:00.000-04:00", "high": "2026-06-30T20:00:00.000-04:00",
       "lowClosed": True, "highClosed": True},
      {"low": "2026-07-01T00:00:00.002Z", "high": "2026-07-01T01:00:00Z", "lowClosed": True, "highClosed": True}]),
    # A year-precision interval and the one it covers are one interval, not
    # two inputs with swapped bounds.
    ("collapse {Interval[@2024-01-01T01:30:00+01:00, @2024], Interval[@2024, @2024-01-01T01:30:00+01:00]}",
     [{"low": "2024-01-01T01:30:00+01:00", "high": "2024", "lowClosed": True, "highClosed": True}]),
    # QA-D03-004: boundaries keep their AUTHORED text and precision.
    ("collapse { Interval[@2024-05-01T23:59:59.000, @2024-05-01T23:59:59.500] }",
     [{"low": "2024-05-01T23:59:59.000", "high": "2024-05-01T23:59:59.500", "lowClosed": True, "highClosed": True}]),
    ("collapse { Interval[@2024-05-01T23:59:59.000, @2024-05-01T23:59:59.500] } per 1 hour",
     [{"low": "2024-05-01T23:59:59.000", "high": "2024-05-01T23:59:59.500", "lowClosed": True, "highClosed": True}]),
    ("collapse { Interval[@2024-01-01T10:30, @2024-01-01T11:30] }",
     [{"low": "2024-01-01T10:30", "high": "2024-01-01T11:30", "lowClosed": True, "highClosed": True}]),
    ("collapse { Interval[@T10:30, @T10:30:00.123] }",
     [{"low": "T10:30", "high": "T10:30:00.123", "lowClosed": True, "highClosed": True}]),
    ("collapse { Interval[@2024-01-15T10:30:00.000-08:00, @2024-01-15T11:30:00.000-08:00], "
     "Interval[@2024-01-15T11:30:00.000-08:00, @2024-01-15T12:30:00.000-08:00] }",
     [{"low": "2024-01-15T10:30:00.000-08:00", "high": "2024-01-15T12:30:00.000-08:00",
       "lowClosed": True, "highClosed": True}]),
    # The successor of the type maximum lies beyond every point: the window
    # reaches the range maximum and the intervals merge.
    ("collapse { Interval[@9999-12-31T23:00:00.000, @9999-12-31T23:59:59.999], "
     "Interval[@9999-12-31T23:59:59.999, @9999-12-31T23:59:59.999] } per 1 year",
     [{"low": "9999-12-31T23:00:00.000", "high": "9999-12-31T23:59:59.999", "lowClosed": True, "highClosed": True}]),
]


@pytest.mark.parametrize(("expression", "expected"), COLLAPSE_CASES,
                         ids=[f"collapse-{index}" for index in range(len(COLLAPSE_CASES))])
def test_collapse(connection, expression, expected):
    got = connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0]
    assert json.loads(got) == expected


# ---------------------------------------------------------------------------
# QA-D22-009 / QA-D22-012: boundaries at the Long limits, width of no bounds
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("expression", "expected"), [
    ("HighBoundary(9223372036854775807L)", Decimal("9223372036854775807.99999999")),
    ("HighBoundary(9223372036854775807L, 0)", Decimal("9223372036854775807.00000000")),
    ("HighBoundary(2147483647, 8)", Decimal("2147483647.99999999")),
    ("HighBoundary(5.0, 8)", Decimal("5.09999999")),
])
def test_high_boundary_long_is_exact(connection, expression, expected):
    assert connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0] == expected


def test_low_boundary_long_is_exact(connection):
    # The signature has no Long overload: the Long promotes to Decimal and the
    # boundary at precision 0 is the integer itself (never a DOUBLE).
    got = connection.execute(f"SELECT ({_sql('LowBoundary(-9223372036854775808L, 0)')})").fetchone()[0]
    assert str(got) == "-9223372036854775808"


@pytest.mark.parametrize("expression", [
    "width of Interval[null, null]",
    "width of Interval(null, null)",
])
def test_width_of_an_interval_without_bounds_is_null(connection, expression):
    assert connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0] is None


# ---------------------------------------------------------------------------
# REV1B-003: list `contains` uses `=` (§Contains on lists), `~contains` uses `~`
# ---------------------------------------------------------------------------
LIST_CASES = [
    ("{ @2017-09-01T00:00:00.000 } contains @2017-09-01T00:00:00", True),
    ("{ @2017-09-01T00:00:00 } contains @2017-09-01T00:00:00.000", True),
    ("@2017-09-01T00:00:00 in { @2017-09-01T00:00:00.000 }", True),
    ("{ @2017-09-01T00:00:00.000 } ~contains @2017-09-01T00:00:00", True),
    ("{ @T15:59:59 } contains @T15:59:59.000", True),
    # Every other precision mismatch: `=` is uncertain, `~` is false.
    ("{ @2017-09-01T00 } contains @2017-09-01T00:00:00", None),
    ("{ @2017-09-01T00 } ~contains @2017-09-01T00:00:00", False),
    ("{ @2017-09-01 } contains @2017-09-01T00:00:00", None),
    ("{ @T15:59 } contains @T15:59:59.999", None),
    # A value that differs is out, whichever precision.
    ("{ @2017-09-01T00:00:00.500 } contains @2017-09-01T00:00:00", False),
    ("{ @2017-09-01T00:00:00.500 } ~contains @2017-09-01T00:00:00", False),
]


@pytest.mark.parametrize(("expression", "expected"), LIST_CASES,
                         ids=[f"list-{index}" for index in range(len(LIST_CASES))])
def test_list_contains_uses_point_equality(connection, expression, expected):
    assert connection.execute(f"SELECT ({_sql(expression)})").fetchone()[0] == expected
