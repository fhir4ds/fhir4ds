"""Point-in-interval comparisons at mixed precision for the cql-tests pin cbba01a.

`CqlIntervalOperatorsTest.xml` (upstream PR #225, commit 627d1f7) tests a
DateTime point that is LESS precise than the millisecond interval it is tested
against, on the interval's boundaries.  The cells reach three places that each
carried their own comparison:

* the translator's literal-``Interval`` branch of ``in`` lowered a closed
  Date/DateTime membership to a raw SQL ``BETWEEN`` over the VARCHAR spellings
  (lexicographic, no precision semantics);
* the Python point path of ``intervalContains`` parsed both operands to full
  datetimes before comparing (precision lost);
* the C++ ``Interval::contains_point_nullable`` compared through
  ``compare_interval_points`` (determined at every precision).

The rule (CQL reference, In): "Comparisons of values are performed with the
same semantics as specified for comparison of the point type", and Greater Or
Equal / Less Or Equal for Date/DateTime/Time: "the comparison is performed by
considering each precision in order ... if one input has a value for the
precision and the other does not, the comparison stops and the result is null
... for the purposes of comparison, seconds and milliseconds are combined as a
single precision using a decimal".  A three-valued AND decides: a point
definitely outside is not in, whatever the other boundary knows.

Each test runs the emitted SQL on all three surfaces (C++ only, desktop,
Python only).
"""

from __future__ import annotations

import pytest

from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

_MS_YEAR = "Interval[@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999]"

# (cql expression, expected) - the three corpus cells first, then the rule
# over both boundaries, each neighbouring precision, the open-bracket form,
# the mirror operators, Date and Time.
POINT_IN_CASES = [
    # DateTimeInSecondPrecisionAtMillisecondStart: seconds and milliseconds
    # are one decimal precision, so @2024-01-01T00:00:00 reads as .000.
    (f"@2024-01-01T00:00:00 in {_MS_YEAR}", True),
    # DateTimeInSecondPrecisionAtMillisecondEnd (already green).
    (f"@2024-12-31T23:59:59 in {_MS_YEAR}", True),
    # DateTimeInDayPrecisionAtMillisecondStart / ...End: equal to the
    # boundary at day precision, and the boundary has an hour the point does
    # not - "the comparison stops and the result is null".
    (f"@2024-01-01T in {_MS_YEAR}", None),
    (f"@2024-12-31T in {_MS_YEAR}", None),
    # The same day-precision point in the middle of the interval is decided
    # by the day component alone.
    (f"@2024-06-15T in {_MS_YEAR}", True),
    (f"@2023-12-31T in {_MS_YEAR}", False),
    # A definitely-outside point is out even when the other boundary is
    # uncertain (null AND false is false).
    (f"@2024-06-15T in Interval[@2024-06-15T00:00:00.000, @2024-12-31T23:59:59.999]", None),
    # Every neighbouring precision pair on the start boundary.
    (f"@2024-01-01T00 in {_MS_YEAR}", None),
    (f"@2024-01-01T00:00 in {_MS_YEAR}", None),
    # An open boundary compares exclusively, with the same precision rule.
    (f"@2024-01-01T00:00:00 in Interval(@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999]", False),
    (f"@2024-01-01T in Interval(@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999]", None),
    # The exclusive end is @2024-12-31T23:59:59.999; the point reads as .000.
    (f"@2024-12-31T23:59:59 in Interval[@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999)", True),
    (f"@2024-12-31T23:59:59.999 in Interval[@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999)", False),
    # Date points over Date bounds.
    ("@2024-01 in Interval[@2024-01-01, @2024-12-31]", None),
    ("@2024-06 in Interval[@2024-01-01, @2024-12-31]", True),
    ("@2024 in Interval[@2024-01-01, @2024-12-31]", None),
    ("@2024-01-01 in Interval[@2024-01-01, @2024-12-31]", True),
    # Time points: the same rule, hours and minutes included.
    ("@T00:00:00 in Interval[@T00:00:00.000, @T23:59:59.999]", True),
    ("@T10 in Interval[@T00:00:00.000, @T23:59:59.999]", True),
    ("@T10 in Interval[@T10:30:00.000, @T23:59:59.999]", None),
    # Controls at one precision are unchanged.
    ("@2024-01-01T00:00:00 in Interval[@2024-01-01T00:00:00, @2024-12-31T23:59:59]", True),
    ("@2024-01-01T00:00:00 in Interval[@2024-01-01T00:00:00.001, @2024-12-31T23:59:59.999]", False),
]


@pytest.mark.parametrize(("expression", "expected"), POINT_IN_CASES,
                         ids=[f"in-{index}" for index in range(len(POINT_IN_CASES))])
def test_point_in_interval_compares_at_the_point_type_semantics(connection, expression, expected):
    sql = translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()
    assert connection.execute(f"SELECT ({sql})").fetchone()[0] == expected


# The mirror operators lower to ``intervalContains`` directly.
CONTAINS_CASES = [
    (f"{_MS_YEAR} contains @2024-01-01T00:00:00", True),
    (f"{_MS_YEAR} includes @2024-01-01T00:00:00", True),
    (f"@2024-01-01T00:00:00 during {_MS_YEAR}", True),
    (f"{_MS_YEAR} contains @2024-01-01T", None),
    (f"{_MS_YEAR} contains @2024-06-15T", True),
    (f"{_MS_YEAR} contains @2024-01-01T00:00:00.001", True),
    ("Interval[@2024-01-01T00:00:00.001, @2024-12-31T23:59:59.999] contains @2024-01-01T00:00:00", False),
    (f"{_MS_YEAR} properly includes @2024-01-01T00:00:00", True),
    (f"{_MS_YEAR} properly includes @2024-01-01T", None),
    ("Interval[@T00:00:00.000, @T23:59:59.999] contains @T00:00:00", True),
    ("Interval[@T00:00:00.000, @T23:59:59.999] contains @T12", True),
    ("Interval[@T00:00:00.000, @T12:30:00.000] contains @T12:30", None),
    ("Interval[@T12:30:00.000, @T23:59:59.999] contains @T12", None),
    ("Interval[@T00:00:00.000, @T23:59:59.999] contains @T12:30:00", True),
    ("Interval[@2024-01-01, @2024-12-31] contains @2024-06", True),
    ("Interval[@2024-01-01, @2024-12-31] contains @2024", None),
    ("Interval[@2024-06-01, @2024-12-31] contains @2024-06", None),
    ("Interval[@2024-01-01, @2024-12-31] contains @2024-06-15", True),
]


@pytest.mark.parametrize(("expression", "expected"), CONTAINS_CASES,
                         ids=[f"contains-{index}" for index in range(len(CONTAINS_CASES))])
def test_contains_point_compares_at_the_point_type_semantics(connection, expression, expected):
    sql = translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()
    assert connection.execute(f"SELECT ({sql})").fetchone()[0] == expected


# (low, high, point, expected) at the UDF level, including a bound written by
# a TIMESTAMP column (space separator, no fraction).
UDF_CASES = [
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-01-01T00:00:00", True),
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-01-01T", None),
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-06-15T", True),
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-01-01 00:00:00", True),
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-01-01T00:00:00.001", True),
    ("2024-01-01T00:00:00.001", "2024-12-31T23:59:59.999", "2024-01-01T00:00:00", False),
    ("T12:30:00.000", "T23:59:59.999", "T12", None),
    ("T00:00:00.000", "T23:59:59.999", "T12", True),
    ("T00:00:00.000", "T23:59:59.999", "T00:00:00", True),
    ("T00:00:00.000", "T23:59:59.999", "T00:00:00.001", True),
    # A Date POINT keeps its day precision beside a DateTime bound with time
    # components: CQL 1.5 §ToDateTime (Date overload) makes it "a DateTime
    # with the time components unspecified", so on the boundary day the hour
    # comparison stops and the result is null, exactly as for the
    # day-precision ``@2024-01-01T`` of cql-tests
    # ``DateTimeInDayPrecisionAtMillisecondStart`` (and
    # ``@2012-01-01 between @2012-01-01T12 and @2012-01-02T12`` is null,
    # CqlComparisonOperatorsTest.xml).  A Date in the middle of the interval
    # is still decided by its day (the next row).  QA-D04-001.
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-01-01", None),
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-06-15", True),
    ("2024-01-01T00:00:00.000", "2024-12-31T23:59:59.999", "2024-12-31", None),
]


@pytest.mark.parametrize(("low", "high", "point", "expected"), UDF_CASES,
                         ids=[f"udf-{index}" for index in range(len(UDF_CASES))])
def test_interval_contains_udf(connection, low, high, point, expected):
    sql = "SELECT intervalContains(intervalFromBounds(?, ?, TRUE, TRUE), ?)"
    assert connection.execute(sql, [low, high, point]).fetchone()[0] == expected


# The exact scalar call the translator emits (BUGFIX-305): the bounds as
# literals, the point as ``CAST(... AS VARCHAR)``. The UDF cases above pass
# parameters; this pins the literal path of ``IntervalContainsFunc`` itself,
# independent of lowering. Every cell was answered with a definite value by
# the native engine: a day-precision DateTime was promoted like a Date
# (``2024-01-01T`` parses to the Date ``2024-01-01``), and every Time whose
# precision differed from its bound was read at milliseconds.
EMITTED_SQL_CASES = [
    (f"@2024-01-01T in {_MS_YEAR}", None),
    (f"@2024-12-31T in {_MS_YEAR}", None),
    (f"@2024-06-15T in Interval[@2024-06-15T00:00:00.000, @2024-12-31T23:59:59.999]", None),
    (f"@2024-01-01T in Interval(@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999]", None),
    ("@T10 in Interval[@T10:30:00.000, @T23:59:59.999]", None),
    (f"{_MS_YEAR} contains @2024-01-01T", None),
    (f"{_MS_YEAR} properly includes @2024-01-01T", None),
    ("Interval[@T00:00:00.000, @T12:30:00.000] contains @T12:30", None),
    ("Interval[@T12:30:00.000, @T23:59:59.999] contains @T12", None),
    # Controls: seconds and milliseconds combine; an hour is still a precision.
    (f"@2024-01-01T00:00:00 in {_MS_YEAR}", True),
    (f"@2024-01-01T00:00 in {_MS_YEAR}", None),
]


@pytest.mark.parametrize(("expression", "expected"), EMITTED_SQL_CASES,
                         ids=[f"emitted-{index}" for index in range(len(EMITTED_SQL_CASES))])
def test_emitted_scalar_call(connection, expression, expected):
    sql = translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()
    # `properly includes` lowers to the same scalar with the exclusive flag.
    assert "Contains(intervalFromBounds(" in sql
    assert " CAST(" in sql and "?" not in sql
    assert connection.execute(f"SELECT ({sql})").fetchone()[0] == expected
