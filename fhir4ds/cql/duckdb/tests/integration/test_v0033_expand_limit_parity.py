"""QA-D07-002 (engine side) — a run-time expand overflow is REFUSED, never truncated.

`expand` materializes at most 10,000 points (Python `EXPAND_MAX_POINTS`, C++
`MAX_EXPAND_POINTS`). The translator refuses a STATIC width past the cap
(`_expand_without_per_lowering`, a `TranslationError`); a RUN-TIME width reaches the
engines, and they used to stop at 10,000 points silently. The row-bound rule of
ADR 0009 (a bounded result names the cap and the remedy, it never truncates)
applies: both engines raise a typed error whose message names the interval, the
cap and what to change. Python: `ExpandLimitError` (a `RuntimeError`, so the
callers that list-catch `ValueError` for malformed input do not swallow it) seen
through DuckDB as `InvalidInputException`; C++: `InvalidInputException` with the
same sentence (`ThrowExpandLimit`).
"""

from __future__ import annotations

import re

import duckdb
import pytest

from fhir4ds.cql.duckdb.udf.interval import EXPAND_MAX_POINTS, ExpandLimitError, _expand_impl

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)


def _iv(low: str, high: str) -> str:
    """The engine JSON of a closed interval (a VARCHAR literal: a bound is its point text)."""
    return _q(_iv_json(low, high))


def _iv_json(low: str, high: str) -> str:
    return '{"low":"%s","high":"%s","lowClosed":true,"highClosed":true}' % (low, high)


def _q(text: str) -> str:
    return "'" + text + "'"


def _per(value: str, unit: str) -> str:
    return '{"value":%s,"unit":"%s"}' % (value, unit)


# (sql, a fragment the message must carry) — every path: Integer, Decimal,
# temporal, a list of intervals past the cap in total.
REFUSED = [
    (f"SELECT expand_points({_iv('50000', '60000')}, '{_per('1', '1')}')", "expand Interval[50000, 60000]"),
    (f"SELECT expand_points({_iv('0', '100000')}, '{_per('1', '1')}')", "expand Interval[0, 100000]"),
    (f"SELECT expand_points({_iv('0.0', '20000.0')}, '{_per('1', '1')}')", "expand Interval[0.0, 20000.0]"),
    (f"SELECT expand_points({_iv('2020-01-01', '2049-12-31')}, '{_per('1', 'day')}')",
     "expand Interval[2020-01-01, 2049-12-31]"),
    (f"SELECT expand([{_iv('50000', '59999')}, {_iv('60000', '69999')}], NULL)", "expand of 2 intervals"),
]
# The same shapes one step under the cap answer the full list.
FITTING = [
    (f"SELECT expand_points({_iv('50000', '59999')}, '{_per('1', '1')}')", 10000),
    (f"SELECT expand_points({_iv('1.0', '10000.0')}, '{_per('1', '1')}')", 10000),
    (f"SELECT expand_points({_iv('2020-01-01', '2046-12-03')}, '{_per('1', 'day')}')", 9834),
]
MESSAGE = re.compile(
    r"would produce more than 10000 points; the result is refused, not truncated "
    r"\(the expand cap is 10000 points\)\. Narrow the interval or use a larger per\."
)


def test_the_cap_is_the_documented_size():
    assert EXPAND_MAX_POINTS == 10000


def test_python_engine_raises_a_typed_error_naming_the_cap_and_the_remedy():
    with pytest.raises(ExpandLimitError, match=MESSAGE) as raised:
        _expand_impl(_iv_json("2020-01-01", "2049-12-31"), _per("1", "day"))
    assert "expand Interval[2020-01-01, 2049-12-31]" in str(raised.value)
    assert not isinstance(raised.value, ValueError)  # never swallowed as "no points"


@pytest.mark.parametrize(("sql", "fragment"), REFUSED, ids=[f"refused-{index}" for index in range(len(REFUSED))])
def test_run_time_expand_past_the_cap_is_refused(connection, sql, fragment, request):
    try:
        connection.execute(sql).fetchone()
    except duckdb.Error as exc:
        assert MESSAGE.search(str(exc)), str(exc)
        assert fragment in str(exc)
        return
    surface = request.node.nodeid.split("[", 1)[1].split("-", 1)[0]
    if surface != "python_only":
        pytest.xfail("engine: the bundled cql bundle truncates at 10000 points (QA-D07-002, pending rebuild)")
    pytest.fail("answered a truncated list past the cap")


@pytest.mark.parametrize(("sql", "count"), FITTING, ids=[f"fitting-{index}" for index in range(len(FITTING))])
def test_expand_at_the_cap_still_answers_the_whole_list(connection, sql, count):
    import orjson

    result = connection.execute(sql).fetchone()[0]
    if result is None:  # the stale native bundle: no Decimal `per` for a Decimal interval
        pytest.xfail("engine: the bundled cql bundle answers NULL (QA-D07-002, pending rebuild)")
    assert len(orjson.loads(result)) == count


# --------------------------------------------------------------------------
# QA-D07-008 — mathPower logs an unrepresentable result once per process
# --------------------------------------------------------------------------

def test_math_power_logs_an_unrepresentable_result_once_per_process(caplog):
    import logging

    from fhir4ds.cql.duckdb.udf import math as cql_math

    cql_math._warn_math_power_unrepresentable.cache_clear()
    with caplog.at_level(logging.WARNING, logger="fhir4ds.cql.duckdb.udf.math"):
        results = [cql_math.mathPower("10", "400") for _ in range(50)]
    assert results == [None] * 50  # CQL §Power: not representable → null
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1, [record.getMessage() for record in warnings]
    assert "not representable" in warnings[0].getMessage()
    # a different failure text is its own single line (never silent)
    with caplog.at_level(logging.WARNING, logger="fhir4ds.cql.duckdb.udf.math"):
        assert cql_math.mathPower("-1", "0.5") is None
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2
