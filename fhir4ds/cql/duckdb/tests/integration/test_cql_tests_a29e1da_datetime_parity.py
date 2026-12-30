"""Date/DateTime arithmetic range and ToTime for the cql-tests corpus pin a29e1da.

Two corpus groups reach code that exists twice - the Python fallback
(``fhir4ds/cql/duckdb/udf/datetime.py``, ``udf/conversion.py``) and the C++
extension (``extensions/cql/src``).  Each test here runs on all three surfaces
(C++ only, desktop, Python only), so the two engines must answer alike.

The rules, each pinned by its spec text (CQL 1.5 reference):

* Date range "@0001-01-01 to @9999-12-31" (1.6 Date); DateTime range
  "@0001-01-01T00:00:00.0 to @9999-12-31T23:59:59.999" (1.7 DateTime); the
  Arithmetic Operators header: operations that "cause arithmetic overflow or
  underflow, or otherwise cannot be performed ... will result in null, rather
  than a run-time error" (cql-tests a29e1da CqlDateTimeOperatorsTest, PR #219).
* ToTime "expects the string to be formatted using ISO-8601 time
  representation hh:mm:ss.fff"; "If the input string is not formatted correctly
  ... the result is null" (3.26 ToTime).  A Time carries no timezone offset, so
  an offset-bearing string is null, and ConvertsToTime (3.16) agrees
  (cql-tests a29e1da CqlTypeOperatorsTest ToTime2/3/4, PR #222).
"""

from __future__ import annotations

import json

import pytest

from fhir4ds.cql.translator import translate_cql

from .wasm_runtime_helpers import no_python_connection
from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)


def _q(value: int, unit: str) -> str:
    return json.dumps({"value": value, "unit": unit, "system": "http://unitsofmeasure.org"})


def _translated(expression: str):
    return translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()


# (cql expression, expected) - the eight corpus cells, then in-range controls
# (including the corpus cells that share the same boundary operands).
CQL_RANGE_CASES = [
    ("DateTime(2005, 10, 10) + 8000 years", None),  # DateTimeAddInvalidYears
    ("maximum DateTime + 1 day", None),  # DateTimeAddDaysToMaximumOverflow
    ("DateTime(9999, 12, 31, 23, 59, 59, 999) + 1 millisecond", None),  # DateTimeAddMillisecondToMaximumOverflow
    ("@9999-12-31 + 1 day", None),  # DateAddDayToMaximumOverflow
    ("DateTime(2005, 10, 10) - 2005 years", None),  # DateTimeSubtractInvalidYears
    ("minimum DateTime - 1 day", None),  # DateTimeSubtractDayFromMinimumUnderflow
    ("DateTime(0001, 1, 1, 0, 0, 0, 0) - 1 millisecond", None),  # DateTimeSubtractMillisecondFromMinimumUnderflow
    ("@0001-01-01 - 1 day", None),  # DateSubtractDayFromMinimumUnderflow
    ("DateTime(2005, 10, 10) + 7994 years", "9999-10-10T"),
    ("maximum DateTime + 0 days", "9999-12-31T23:59:59.999Z"),
    ("minimum DateTime - 0 days", "0001-01-01T00:00:00.000Z"),
    ("@9999-12-31 - 1 day", "9999-12-30"),
    ("@0001-01-01 + 1 day", "0001-01-02"),
    ("@9999-12-31T23:59:59.999 + 1 second", None),
    ("@0001-01-01T00:00:00.000 - 1 second", None),
]


@pytest.mark.parametrize(("expression", "expected"), CQL_RANGE_CASES,
                         ids=[f"range-{index}" for index in range(len(CQL_RANGE_CASES))])
def test_date_datetime_arithmetic_outside_the_range_is_null(connection, expression, expected):
    assert connection.execute(f"SELECT ({_translated(expression)})").fetchone()[0] == expected


# (function, date, quantity, expected) at the UDF level: every calendar and
# fixed unit on both boundaries, plus the Time wrap (unchanged: a Time is a
# time of day, its range is the day).
UDF_RANGE_CASES = [
    ("dateAddQuantity", "9999-06-15", _q(1, "year"), None),
    ("dateAddQuantity", "9999-12", _q(1, "month"), None),
    ("dateAddQuantity", "9999-12-25", _q(1, "week"), None),
    ("dateAddQuantity", "9999-12-31", _q(1, "day"), None),
    ("dateAddQuantity", "9999-12-31T23", _q(1, "hour"), None),
    ("dateAddQuantity", "9999-12-31T23:59", _q(1, "minute"), None),
    ("dateAddQuantity", "9999-12-31T23:59:59", _q(1, "second"), None),
    ("dateAddQuantity", "9999-12-31T23:59:59.999+05:30", _q(1, "millisecond"), None),
    ("dateSubtractQuantity", "0001-06-15", _q(1, "year"), None),
    ("dateSubtractQuantity", "0001-01-31", _q(2, "months"), None),
    ("dateSubtractQuantity", "0001-01-03", _q(1, "week"), None),
    ("dateSubtractQuantity", "0001-01-01", _q(1, "day"), None),
    ("dateSubtractQuantity", "0001-01-01T00:30", _q(1, "hour"), None),
    ("dateSubtractQuantity", "0001-01-01T00:00:30", _q(1, "minute"), None),
    ("dateSubtractQuantity", "0001-01-01T00:00:00.500", _q(1, "second"), None),
    ("dateSubtractQuantity", "0001-01-01T00:00:00.000", _q(1, "millisecond"), None),
    ("dateAddQuantity", "0001-05-15T10:00", _q(-1, "months"), "0001-04-15T10:00"),
    ("dateSubtractQuantity", "9999-05-31", _q(1, "months"), "9999-04-30"),
    ("dateAddQuantity", "T23:59:59.999", _q(1, "hours"), "T00:59:59.999"),
    ("dateSubtractQuantity", "T00:00", _q(5, "minutes"), "T23:55"),
]


@pytest.mark.parametrize(("function", "date", "quantity", "expected"), UDF_RANGE_CASES,
                         ids=[f"udf-range-{index}" for index in range(len(UDF_RANGE_CASES))])
def test_date_datetime_udf_range_is_derived_from_the_point_type(connection, function, date,
                                                                 quantity, expected):
    assert connection.execute(f"SELECT {function}(?, ?)", [date, quantity]).fetchone()[0] == expected


# (CQL expression, expected)
TO_TIME_CASES = [
    ("ToTime('T14:30:00.0+05:30')", None),  # ToTime2
    ("ToTime('T14:30:00.0-05:45')", None),  # ToTime3
    ("ToTime('T14:30:00.0Z')", None),  # ToTime4
    ("ToTime('12:00:00+05:00')", None),
    ("ConvertsToTime('T14:30:00.0Z')", False),
    ("ConvertsToTime('12:00:00+05:00')", False),
    ("ToTime('T14:30:00.0')", "T14:30:00.0"),  # ToTime1
    ("ToTime('T14:30')", "T14:30"),
    ("ToTime('12:00:00')", "T12:00:00"),
    ("ToTime('T14-30-00.0')", None),  # ToTimeMalformed
    ("ConvertsToTime('12:00:00')", True),
    ("ConvertsToTime('T12:00:00.123')", True),
    ("ConvertsToTime('T25:00:00')", False),
]


@pytest.mark.parametrize(("expression", "expected"), TO_TIME_CASES,
                         ids=[f"totime-{index}" for index in range(len(TO_TIME_CASES))])
def test_to_time_rejects_a_timezone_offset(connection, expression, expected):
    sql = _translated(expression)
    assert connection.execute(f"SELECT ({sql})").fetchone()[0] == expected


def test_to_time_macro_is_emitted_as_the_native_scalar() -> None:
    """The translator lowers ``ToTime`` to the scalar of that name (the browser
    surface loads it from the WASM extension): no Python call in the SQL."""
    assert "ToTime('T14:30:00.0+05:30')" in _translated("ToTime('T14:30:00.0+05:30')")

