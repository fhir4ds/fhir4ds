"""Two native gaps the browser surfaced at the cql-tests corpus pin a29e1da.

The browser runs only the native scalars (duckdb-wasm has no Python UDFs), while
desktop routes the same names to the Python UDFs.  Each test here runs on all
three surfaces (C++ only, desktop, Python only), so the two engines must answer
alike.

The rules, each pinned by its spec text (CQL 1.5 / 2.0 reference):

* ConvertsToDate (3.16) is true when ToDate of the argument is not null, and
  ToDate(String) (3.25) "expects the string to be formatted using ISO-8601
  date representation YYYY-MM-DDThh:mm:ss.sss+hh:mm" and ignores the time
  portion.  ``ConvertsToDate('2014-01-01T12:30:00')`` is true, an invalid time
  is false (cql-tests a29e1da CqlTypeOperatorsTest ConvertsToDateFromDateTime /
  ConvertsToDateIgnoresTime / ConvertsToDateInvalidTime, upstream PR #207).
* Predecessor / Successor (2.0 22.25 / 22.26): "equivalent to subtracting
  [adding] 1 * the precision of the argument" - the AUTHORED decimal scale, so
  ``predecessor of 1.00000000`` is 0.99999999 (cql-tests a29e1da
  CqlArithmeticFunctionsTest DecimalMostPrecisePredecessor / Successor).  The
  translator emits ``predecessorOf(1.00000000)``, a DECIMAL(9,8) literal; the
  native DOUBLE overload read it as ``1`` and stepped by 0.1.  HighBoundary /
  LowBoundary (6.7 / 6.9) take the same operand: the boundary of
  DECIMAL(9,8) 1.00000000 at precision 8 is 1.00000000, not 1.99999999.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)


def _translated(expression: str) -> str:
    return translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()


def _number(value: object) -> Decimal | None:
    """A CQL Decimal as an exact Decimal, whatever the surface transports it as."""
    return None if value is None else Decimal(str(value))


# (CQL expression, expected Decimal or None) - the two corpus cells, then the
# authored-scale rule at other scales, the CQL Decimal range, and controls for
# the other operand types (they keep their own overload).
ORDINAL_CASES = [
    ("predecessor of 1.00000000", "0.99999999"),  # DecimalMostPrecisePredecessor
    ("successor of 1.00000000", "1.00000001"),  # DecimalMostPreciseSuccessor
    ("predecessor of 1.0", "0.9"),  # PredecessorOf1DPrecision
    ("successor of 1.0", "1.1"),  # SuccessorOf1DPrecision
    ("predecessor of 1.587012345", "1.58701234"),  # the translator keeps 8 fractional digits
    ("successor of -0.00000001", "0"),
    ("successor of 99999999999999999999.99999999", None),  # at the Decimal maximum
    ("predecessor of -99999999999999999999.99999999", None),  # at the Decimal minimum
    ("predecessor of 5", "4"),  # Integer keeps the BIGINT overload
    ("successor of -5", "-4"),
]

BOUNDARY_CASES = [
    ("HighBoundary(1.00000000, 8)", "1.00000000"),
    ("LowBoundary(1.00000000, 8)", "1.00000000"),
    ("HighBoundary(1.00000000)", "1.00000000"),
    ("LowBoundary(1.00000000)", "1.00000000"),
    ("HighBoundary(2.0, 8)", "2.09999999"),
    ("HighBoundary(1.0)", "1.09999999"),
    ("LowBoundary(1.50, 8)", "1.50000000"),
    ("HighBoundary(1.587, 8)", "1.58799999"),  # HighBoundaryNullPrecision
    ("LowBoundary(1.587, 8)", "1.58700000"),
]

CONVERTS_TO_DATE_CASES = [
    ("ConvertsToDate('2014-01-01T12:30:00')", True),  # ConvertsToDateIgnoresTime
    ("ConvertsToDate('2014-01-01T12:30:00.000')", True),  # ConvertsToDateFromDateTime
    ("ConvertsToDate('2014-01-01T25:00:00')", False),  # ConvertsToDateInvalidTime
    ("ConvertsToDate('2014-01-01')", True),  # ConvertsToDateFromDateString
    ("ConvertsToDate('2014-01-01T12')", True),
    ("ConvertsToDate('2014-01-01T12:30:00+05:30')", True),
    ("ConvertsToDate('2014-01-01T12:30:00Z')", True),
    ("ConvertsToDate('2014-01-01T12:30:00-14:00')", True),
    ("ConvertsToDate('2014-01-01T')", False),
    ("ConvertsToDate('2014-01-01T12:30:60')", False),
    ("ConvertsToDate('2014-02-30T12:30:00')", False),
    ("ConvertsToDate('2014-01-01T12:30:00+14:01')", False),
    # The other two string predicates are unchanged: the DateTime one is the
    # model the Date one now follows; ToTime (3.26) takes a time only.
    ("ConvertsToDateTime('2014-01-01T12:30:00')", True),
    ("ConvertsToDateTime('2014-01-01T25:00:00')", False),
    ("ConvertsToDateTime('2014-01-01')", True),
    ("ConvertsToTime('2014-01-01T12:30:00')", False),
    ("ConvertsToTime('12:30:00')", True),
    ("ConvertsToTime('T25:00:00')", False),
]

# (SQL, expected) at the UDF level: the typed dispatch itself.  A DECIMAL
# literal must reach the declared-scale path; the VARCHAR, BIGINT and DOUBLE
# overloads and the temporal / Quantity operands answer as before.
UDF_CASES = [
    ("SELECT successorOf(99999999999999999999.99999999)", None),
    ("SELECT predecessorOf(1.00000000)", Decimal("0.99999999")),
    ("SELECT predecessorOf(5.0)", Decimal("4.9")),
    ("SELECT predecessorOf(5)", 4),
    ("SELECT successorOf(5::BIGINT)", 6),
    ("SELECT predecessorOf(CAST(5 AS DOUBLE))", Decimal("4.9")),
    ("SELECT predecessorOf(NULL::DECIMAL(9,8))", None),
    ("SELECT predecessorOf('1.00000000')", Decimal("0.99999999")),
    ("SELECT predecessorOf('2014-01-01')", "2013-12-31"),
    ("SELECT successorOf('T12:30:00')", "T12:30:01"),
    ("SELECT predecessorOf('-9.99999999'::DECIMAL(10,8))", Decimal("-10.00000000")),
    ("SELECT HighBoundary(1.00000000, 8)::VARCHAR", "1.00000000"),
    ("SELECT LowBoundary(1.00000000, 8)::VARCHAR", "1.00000000"),
    ("SELECT HighBoundary(2.0, 8)::VARCHAR", "2.09999999"),
    ("SELECT LowBoundary(1.50, 8)::VARCHAR", "1.50000000"),
    ("SELECT HighBoundary(1.00000000)::VARCHAR", "1.00000000"),
    ("SELECT HighBoundary(1.587, 8)::VARCHAR", "1.58799999"),
    ("SELECT LowBoundary(5, 8)", Decimal("5.00000000")),
    ("SELECT HighBoundary('2014-01-01', 8)", "2014-01-01"),
]


@pytest.mark.parametrize(("expression", "expected"), ORDINAL_CASES,
                         ids=[f"ordinal-{index}" for index in range(len(ORDINAL_CASES))])
def test_decimal_predecessor_successor_step_by_the_authored_scale(connection, expression, expected):
    value = connection.execute(f"SELECT ({_translated(expression)})").fetchone()[0]
    assert _number(value) == (None if expected is None else Decimal(expected))


@pytest.mark.parametrize(("expression", "expected"), BOUNDARY_CASES,
                         ids=[f"boundary-{index}" for index in range(len(BOUNDARY_CASES))])
def test_decimal_boundary_keeps_the_authored_scale(connection, expression, expected):
    value = connection.execute(f"SELECT ({_translated(expression)})").fetchone()[0]
    assert _number(value) == Decimal(expected)


@pytest.mark.parametrize(("expression", "expected"), CONVERTS_TO_DATE_CASES,
                         ids=[f"converts-{index}" for index in range(len(CONVERTS_TO_DATE_CASES))])
def test_converts_to_date_accepts_a_datetime_string(connection, expression, expected):
    assert connection.execute(f"SELECT ({_translated(expression)})").fetchone()[0] == expected


@pytest.mark.parametrize(("sql", "expected"), UDF_CASES,
                         ids=[f"udf-{index}" for index in range(len(UDF_CASES))])
def test_ordinal_udf_dispatches_a_decimal_by_its_declared_scale(connection, sql, expected):
    value = connection.execute(sql).fetchone()[0]
    if isinstance(expected, Decimal):
        assert _number(value) == expected
    else:
        assert value == expected


def test_the_translator_hands_the_native_scalars_a_decimal_literal() -> None:
    """The DECIMAL literal, not its text, is what the native name receives, and
    a DateTime argument reaches ConvertsToDate as a datetime string."""
    assert _translated("predecessor of 1.00000000") == "predecessorOf(1.00000000)"
    assert _translated("successor of 1.00000000") == "successorOf(1.00000000)"
    assert "ConvertsToDate('2014-01-01T12:30:00.000')" in _translated(
        "ConvertsToDate(DateTime(2014, 1, 1, 12, 30, 0, 0))")
