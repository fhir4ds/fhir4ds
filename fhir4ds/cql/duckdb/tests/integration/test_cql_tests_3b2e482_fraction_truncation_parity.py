"""Fractional seconds past milliseconds are truncated for the cql-tests pin 3b2e482.

The string gates of ``ToDateTime`` / ``ToTime`` / ``ConvertsToDateTime`` /
``ConvertsToTime`` (and ``convert ... to DateTime / Time``, which lowers to
them) exist twice - the Python fallback (``fhir4ds/cql/duckdb/udf/conversion.py``)
and the C++ extension (``extensions/cql/src/cql_extension.cpp``).  Each test
here runs on all three surfaces (C++ only, desktop, Python only), so the two
engines must answer alike.

The rule, pinned by its text (CQL 1.5 reference): the DateTime and Time
literals take any number of fractional second digits and are "quantized to the
millisecond by truncating any additional digits, not by rounding"; ToDateTime
(§3.1.5) and ToTime (§3.26) "expect the string to be formatted as a CQL DateTime
/ Time literal" and return null only when it is "not formatted correctly", so
"additional digits are treated in the same way as they are in a literal, and do
not cause the result to be null" (cql-tests issue #199, FHIR-60573; corpus
CqlTypeOperatorsTest, PR #224).
"""

from __future__ import annotations

import pytest

from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)


def _translated(expression: str) -> str:
    return translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()


# (CQL expression, expected) - the sixteen corpus cells.
CQL_CASES = [
    ("millisecond from (convert '2020-12-31T23:59:59.9996Z' to DateTime)", 999),  # StringToDateTimeFractionTruncated
    ("millisecond from (convert '10:30:00.1239' to Time)", 123),  # StringToTimeFractionTruncated
    ("ToDateTime('2020-12-31T23:59:59.9996Z') is null", False),  # ToDateTimeFractionNotNull
    ("millisecond from ToDateTime('2017-12-21T02:00:00.1239')", 123),  # ToDateTimeFractionTruncatedNotRounded
    ("millisecond from ToDateTime('2020-12-31T23:59:59.9996Z')", 999),  # ToDateTimeFractionTruncatedMillisecond
    ("second from ToDateTime('2020-12-31T23:59:59.9996Z')", 59),  # ToDateTimeFractionTruncatedKeepsSecond
    ("year from ToDateTime('2020-12-31T23:59:59.9996Z')", 2020),  # ToDateTimeFractionTruncatedKeepsYear
    ("millisecond from ToDateTime('9999-12-31T23:59:59.9996Z')", 999),  # ToDateTimeFractionTruncatedAtMaximum
    ("ConvertsToDateTime('2020-12-31T23:59:59.9996Z')", True),  # ConvertsToDateTimeFraction
    ("ConvertsToDateTime('9999-12-31T23:59:59.9996Z')", True),  # ConvertsToDateTimeFractionAtMaximum
    ("ToTime('10:30:00.1239') is null", False),  # ToTimeFractionNotNull
    ("millisecond from ToTime('10:30:00.1239')", 123),  # ToTimeFractionTruncatedNotRounded
    ("millisecond from ToTime('23:59:59.9996')", 999),  # ToTimeFractionTruncatedMillisecond
    ("second from ToTime('23:59:59.9996')", 59),  # ToTimeFractionTruncatedKeepsSecond
    ("ConvertsToTime('10:30:00.1239')", True),  # ConvertsToTimeFraction
    ("ConvertsToTime('23:59:59.9996')", True),  # ConvertsToTimeFractionAtEndOfDay
]

# (expression, expected): a converted value IS the millisecond-precision value
# (the literal is its transport form), and the string stays strict everywhere
# else: two-digit fields, ranges, the ToTime offset refusal, an hour-only 'T'.
VALUE_CASES = [
    ("ToDateTime('2020-12-31T23:59:59.9996Z')", "2020-12-31T23:59:59.999+00:00"),
    ("ToDateTime('2017-12-21T02:00:00.1239')", "2017-12-21T02:00:00.123"),
    ("ToDateTime('2017-12-21T02:00:00.99999+05:30')", "2017-12-21T02:00:00.999+05:30"),
    ("ToDateTime('2017-12-21T02:00:00.12345678901234567890')", "2017-12-21T02:00:00.123"),
    ("ToString(ToDateTime('2020-12-31T23:59:59.9996Z'))", "2020-12-31T23:59:59.999+00:00"),
    ("ToTime('23:59:59.9996')", "T23:59:59.999"),
    ("ToTime('T10:30:00.1239')", "T10:30:00.123"),
    ("ToTime('10:30:00.1239') = ToTime('T10:30:00.123')", True),
    ("ToDateTime('2017-12-21T02:00:00.1239') = ToDateTime('2017-12-21T02:00:00.124')", False),
    ("ToString(ToTime('10:30:00.1239'))", "10:30:00.123"),
    ("ToDate('2020-12-31T23:59:59.9996Z')", "2020-12-31"),
    ("ConvertsToDate('2020-12-31T23:59:59.9996Z')", True),
    ("ToDateTime('2020-12-31T23:59:60.9996Z')", None),
    ("ToDateTime('2020-13-31T23:59:59.9996Z')", None),
    ("ToDateTime('2020-12-31T24:59:59.9996Z')", None),
    ("ToDateTime('2020-12-31T23:59:59.')", None),
    ("ToDateTime('2020-12-31T23:59:59.9996+15:00')", None),
    ("ToDateTime('2014-01-01T')", None),
    ("ToDateTime('2020-12-31T23:59:59.9996Z ') is null", True),
    ("ToTime('T14:30:00.0+05:30')", None),
    ("ToTime('T14:30:00.0-05:45')", None),
    ("ToTime('T14:30:00.0Z')", None),
    ("ConvertsToTime('T14:30:00.9996Z')", False),
    ("ToTime('23:59:60.9996')", None),
    ("ToTime('24:30:00.9996')", None),
    ("ToTime('T14-30-00.9996')", None),
    ("millisecond from ToTime('10:30:00.0001')", 0),
    ("millisecond from ToTime('10:30:00.12')", 120),
    ("millisecond from ToTime('10:30:00.5')", 500),
    ("ToTime('10:30')", "T10:30"),
    ("minute from ToTime('10:30:00.1239')", 30),
    ("ToDateTime('10:30:00.1239')", None),
]


@pytest.mark.parametrize(("expression", "expected"), CQL_CASES,
                         ids=[f"cql-{index}" for index in range(len(CQL_CASES))])
def test_corpus_fraction_cells(connection, expression, expected):
    assert connection.execute(f"SELECT ({_translated(expression)})").fetchone()[0] == expected


@pytest.mark.parametrize(("expression", "expected"), VALUE_CASES,
                         ids=[f"value-{index}" for index in range(len(VALUE_CASES))])
def test_converted_value_is_the_truncated_millisecond_value(connection, expression, expected):
    assert connection.execute(f"SELECT ({_translated(expression)})").fetchone()[0] == expected


# (function, text, expected) at the UDF level: the four string gates.
UDF_CASES = [
    ("ToDateTime", "2020-12-31T23:59:59.9996Z", "2020-12-31T23:59:59.999+00:00"),
    ("ToDateTime", "9999-12-31T23:59:59.9996Z", "9999-12-31T23:59:59.999+00:00"),
    ("ToDateTime", "2014-01-01T", None),
    ("ToDateTime", "2020-12-31", "2020-12-31"),
    ("ConvertsToDateTime", "2020-12-31T23:59:59.9996Z", True),
    ("ConvertsToDateTime", "2014-01-01T", False),
    ("ToTime", "23:59:59.9996", "T23:59:59.999"),
    ("ToTime", "T14:30:00.0Z", None),
    ("ConvertsToTime", "23:59:59.9996", True),
    ("ConvertsToTime", "T14:30:00.0Z", False),
    # Truncation drops fractional digits, never the suffix after them: the
    # timezone offset survives with exactly three digits, with more, and as Z.
    ("ToDateTime", "2014-01-01T12:05:05.955+01:30", "2014-01-01T12:05:05.955+01:30"),
    ("ToDateTime", "2014-01-01T12:05:05.955-01:15", "2014-01-01T12:05:05.955-01:15"),
    ("ToDateTime", "2014-01-01T12:05:05.955Z", "2014-01-01T12:05:05.955+00:00"),
    ("ToDateTime", "2017-12-21T02:00:00.99999+05:30", "2017-12-21T02:00:00.999+05:30"),
    ("ToDateTime", "2017-12-21T02:00:00.123456789Z", "2017-12-21T02:00:00.123+00:00"),
]


@pytest.mark.parametrize(("function", "text", "expected"), UDF_CASES,
                         ids=[f"udf-{index}" for index in range(len(UDF_CASES))])
def test_string_gates_accept_and_truncate(connection, function, text, expected):
    assert connection.execute(f"SELECT {function}(?)", [text]).fetchone()[0] == expected


def test_the_to_functions_are_emitted_as_the_native_scalars() -> None:
    """The translator lowers them to the scalars of that name (the browser
    surface loads them from the WASM extension): no Python call in the SQL."""
    sql = _translated("millisecond from ToTime('10:30:00.1239')")
    assert "ToTime('10:30:00.1239')" in sql and "__cql_" not in sql
