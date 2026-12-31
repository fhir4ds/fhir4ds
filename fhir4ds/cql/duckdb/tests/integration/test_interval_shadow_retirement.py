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
    ).fetchone() == (
        "2020-02",
        "2019-12",
        # Closed null low: the Long point-type minimum (bounds beyond int32).
        "-9223372036854775808",
        # Open null high: CQL §End returns an uncertainty from the Start of
        # the interval to the point-type maximum (cql-tests 2.0
        # EndOfOpenNullHighInterval), serialized as a closed interval in the
        # engine's interval text (the shape `intervalFromBounds` emits).
        '{"low": "2020-02-01", "high": "9999-12-31", "lowClosed": true, "highClosed": true}',
    )
    # Text-level parity: the uncertainty is an Interval VALUE, so its text is
    # exactly what the constructor emits for the same closed interval -- the
    # same serializer as every other interval emitter, on every engine.
    constructed = connection.execute(
        "SELECT intervalFromBounds(?, ?, true, true)", ["2020-02-01", "9999-12-31"]
    ).fetchone()[0]
    assert constructed == '{"low": "2020-02-01", "high": "9999-12-31", "lowClosed": true, "highClosed": true}'
    for function, operand in (("intervalStart", _interval(None, "2019-12-31", low_closed=False)),
                              ("intervalEnd", _interval("2020-02-01", None, high_closed=False))):
        (uncertainty,) = connection.execute(f"SELECT {function}(?)", [operand]).fetchone()
        bounds = json.loads(uncertainty)
        (as_constructed,) = connection.execute(
            "SELECT intervalFromBounds(?, ?, true, true)", [bounds["low"], bounds["high"]]
        ).fetchone()
        assert uncertainty == as_constructed
    # AMUX-287: the open partial bounds step at their OWN precision.  CQL 1.5
    # §9.28 Start: "If the low boundary of the interval is open, this operator
    # returns the successor of the low value of the interval"; §6.18
    # Successor: "For Date, DateTime and Time values, successor is equivalent
    # to adding a time-unit quantity for the lowest specified precision of the
    # value".  So start of Interval(@2020-01, ...) is @2020-02 (it was pinned
    # as @2020-01-02, one DAY on) and end of Interval[..., @2020-01) is
    # @2019-12.  The same spec text is why Interval(@2024-01, @2024-01-05]
    # does not overlap Interval[@2024-01-01, @2024-01-10]: it starts in
    # February.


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


def test_includes_second_precision_bound_reads_as_zero_milliseconds(connection):
    # "Seconds and milliseconds are combined as a single precision using a
    # decimal ... and this combination is performed before any comparisons used
    # in the operation" (every interval operator, CQL 1.4).  A second-precision
    # DateTime bound reads as ``.000`` next to a millisecond one, so the
    # inclusion is determined (cql-tests a3cb48b,
    # DateTimeIncludedInNoMillisecondsTrue, which supersedes the pre-1.4
    # DateTimeIncludedInNull).
    second = _interval("2017-09-01T00:00:00", "2017-09-01T00:00:00")
    millisecond = _interval("2017-09-01T00:00:00.000", "2017-12-30T23:59:59.999")
    assert connection.execute(
        "SELECT intervalIncludes(?, ?), intervalContains(?, ?), intervalIncludes(?, ?)",
        [millisecond, second, millisecond, second, _interval("1", "5"), _interval("2", "4")],
    ).fetchone() == (True, True, True)


def test_includes_keeps_uncertainty_at_other_mixed_precisions(connection):
    assert connection.execute(
        "SELECT intervalIncludes(?, ?)",
        [_interval("2017-09-01T00:00", "2017-12-30T23:59:59.999"),
         _interval("2017-09-01T00:00:00", "2017-09-01T00:00:00")],
    ).fetchone() == (None,)


# FHIR4-147: a precision-qualified inclusion must compare the other interval's
# EFFECTIVE bounds (CQL 1.5 9.14 Start / 9.15 End). The native
# contains_interval(other, prec) tested the raw bound, so an interval with an
# open bound did not include itself at any precision.


@pytest.mark.parametrize("precision", ["year", "month", "day", "hour", "minute", "second", "millisecond"])
def test_precise_inclusion_of_an_interval_with_an_open_bound(connection, precision):
    open_low = _interval(1, 5, low_closed=False)
    open_high = _interval(1, 5, high_closed=False)
    open_both = _interval(1, 5, False, False)
    assert connection.execute(
        "SELECT intervalIncludesPrecise(?, ?, ?), intervalContainsPrecise(?, ?, ?), "
        "intervalIncludedInPrecise(?, ?, ?), "
        "intervalIncludesPrecise(?, ?, ?), intervalIncludedInPrecise(?, ?, ?), "
        "intervalIncludesPrecise(?, ?, ?), intervalIncludedInPrecise(?, ?, ?)",
        [open_low, open_low, precision, open_low, open_low, precision, open_low, open_low, precision,
         open_high, open_high, precision, open_high, open_high, precision,
         open_both, open_both, precision, open_both, open_both, precision],
    ).fetchone() == (True,) * 7


def test_precise_inclusion_applies_the_open_bound_not_the_raw_bound(connection):
    # (1, 5] does not contain the point 1, so it does not include [1, 4]; it does include [2, 4].
    open_low = _interval(1, 5, low_closed=False)
    assert connection.execute(
        "SELECT intervalIncludesPrecise(?, ?, 'day'), intervalIncludesPrecise(?, ?, 'day'), "
        "intervalIncludedInPrecise(?, ?, 'day'), intervalContainsPrecise(?, ?, 'day')",
        [open_low, _interval(1, 4), open_low, _interval(2, 4), _interval(1, 4), open_low, open_low, _interval(1, 4)],
    ).fetchone() == (False, True, False, False)


def test_precise_inclusion_of_an_interval_with_an_open_temporal_bound(connection):
    # The same defect on DateTime operands, at a precision COARSER than the
    # successor step. The raw open bound 08:00:00.000 and the effective start
    # 08:00:00.001 both truncate to 08:00:00 at `second`, so comparing the raw
    # bound rejected the interval for being open. Both sides are normalised.
    def t(seconds, low_closed=True, high_closed=True):
        return _interval(f"2024-01-01T08:00:{seconds}", "2024-01-01T08:00:02.000", low_closed, high_closed)

    open_low = t("00.000", low_closed=False)
    open_high = t("00.000", high_closed=False)
    open_both = t("00.000", False, False)
    assert connection.execute(
        "SELECT intervalIncludesPrecise(?, ?, 'second'), intervalIncludedInPrecise(?, ?, 'minute'), "
        "intervalIncludesPrecise(?, ?, 'hour'), intervalIncludesPrecise(?, ?, 'day'), "
        "intervalContainsPrecise(?, ?, 'second')",
        [open_low, open_low, open_low, open_low, open_high, open_high, open_both, open_both, open_low, open_low],
    ).fetchone() == (True,) * 5


# Expected values are the Python authority's answers (udf/interval.py), which
# is what desktop shipped. An open bound stands for its successor / predecessor
# (CQL 1.5 9.14 Start / 9.15 End), so (0, 4] has the effective start 1 and IS
# included in [1, 5].
@pytest.mark.parametrize(
    "container, other, expected",
    [
        (_interval(1, 5), _interval(1, 4, low_closed=False), True),
        (_interval(1, 5), _interval(0, 4, low_closed=False), True),
        (_interval(1, 5), _interval(1, 6, high_closed=False), True),
        (_interval(1, 5), _interval(0, 6, False, False), True),
        (_interval(1, 5, low_closed=False), _interval(2, 4), True),
        (_interval(1, 5, low_closed=False), _interval(1, 4), False),
        (_interval(1, 5, low_closed=False), _interval(5, 5), True),
        (_interval(1, 5, high_closed=False), _interval(4, 5), False),
        (_interval(1, None), _interval(2, 5), True),
        (_interval(None, 5), _interval(2, 5), True),
        (_interval(1, 5), _interval(2, None), False),
        (_interval(1, 5), _interval(None, None), False),
        (_interval(None, None), _interval(1, 5), True),
    ],
)
def test_precise_inclusion_follows_effective_bounds_on_both_sides(connection, container, other, expected):
    assert connection.execute(
        "SELECT intervalIncludesPrecise(?, ?, 'day')", [container, other]
    ).fetchone() == (expected,)
