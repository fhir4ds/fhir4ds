"""Parity cases for retiring Python shadows on the interval hot path."""

import json

import duckdb
import pytest

from fhir4ds import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements

from .wasm_runtime_helpers import no_python_connection


def _interval(low, high, low_closed=True, high_closed=True):
    return json.dumps({"low": low, "high": high, "lowClosed": low_closed, "highClosed": high_closed})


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


def test_start_end_with_partial_dates_and_null_bounds(connection):
    assert connection.execute(
        "SELECT intervalStart(?), intervalEnd(?), intervalStart(?), intervalEnd(?)",
        [
            _interval("2020-01", "2020-06-15", low_closed=False),
            _interval("2019-01-01", "2020-01", high_closed=False),
            _interval(None, "2147483648"),
            _interval("2020-02-01", None, high_closed=False),
        ],
    ).fetchone() == ("2020-01-02", "2019-12-31", "-9223372036854775808", None)


def test_start_end_preserve_open_bound_utc_and_peer_type(connection):
    utc = _interval("2020-01-01T08:00:00.000Z", "2020-01-01T08:00:00.002Z", False, False)
    unknown_type = _interval(None, None)
    peer = _interval("2147483648", "2147483649")
    assert connection.execute(
        "SELECT intervalStart(?), intervalEnd(?), intervalStartWithPeer(?, ?), intervalEndWithPeer(?, ?)",
        [utc, utc, unknown_type, peer, unknown_type, peer],
    ).fetchone() == (
        "2020-01-01T08:00:00.001000+00:00", "2020-01-01T08:00:00.001000+00:00",
        "-9223372036854775808", "9223372036854775807",
    )


def test_interval_from_bounds_accepts_equal_instants_with_different_offsets(connection):
    low, high = "2020-01-01T10:00:00.000+02:00", "2020-01-01T08:00:00.000Z"
    (interval,) = connection.execute("SELECT intervalFromBounds(?, ?, true, true)", [low, high]).fetchone()
    assert json.loads(interval) == json.loads(_interval(low, high))


def test_interval_constructor_distinguishes_json_and_timestamp_text(connection):
    (quantity, timestamp) = connection.execute(
        "SELECT intervalFromBounds(?, ?, true, true), intervalFromBounds(?, ?, true, true)",
        ['{"value": 1, "unit": "mg"}', '{"value": 2, "unit": "mg"}',
         "2020-01-01 10:00:00+02:00", "2020-01-01 11:00:00+02:00"],
    ).fetchone()
    assert json.loads(quantity)["low"] == {
        "value": 1, "unit": "mg", "code": "mg", "system": "http://unitsofmeasure.org",
    }
    assert json.loads(timestamp)["low"] == "2020-01-01T10:00:00.000+02:00"


def test_desktop_registration_uses_native_hot_interval_functions():
    with duckdb.connect(config={"allow_unsigned_extensions": True}) as con:
        assert register(con)["cql_cpp"]
        names = {"intervalstart", "intervalend", "intervalstartwithpeer", "intervalendwithpeer",
                 "intervalfrombounds", "intervalcontains", "intervalincludes"}
        shadows = con.execute(
            "SELECT lower(function_name) FROM duckdb_functions() WHERE function_type = 'macro'"
        ).fetchall()
        assert names.isdisjoint(name for (name,) in shadows)


def test_contains_respects_open_null_discrete_bound_and_unparseable_point(connection):
    assert connection.execute(
        "SELECT intervalContains(?, ?), intervalContains(?, ?), intervalContains(?, ?), intervalContains(?, ?)",
        [
            _interval(None, "5", low_closed=False), "6",
            _interval(None, "5", low_closed=False), "5",
            _interval("1", "5", low_closed=False), "1.5",
            _interval("1", "5"), "invalid",
        ],
    ).fetchone() == (False, None, False, None)


def test_includes_and_interval_contains_preserve_precision_uncertainty(connection):
    second = _interval("2017-09-01T00:00:00", "2017-09-01T00:00:00")
    millisecond = _interval("2017-09-01T00:00:00.000", "2017-12-30T23:59:59.999")
    assert connection.execute(
        "SELECT intervalIncludes(?, ?), intervalContains(?, ?), intervalIncludes(?, ?)",
        [millisecond, second, millisecond, second, _interval("1", "5"), _interval("2", "4")],
    ).fetchone() == (None, None, True)
