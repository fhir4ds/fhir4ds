"""Runtime UDF fixes for the cql-tests corpus pin 915af70 (dual-engine lockstep).

Five corpus cells groups lower to the interval / datetime UDFs that exist
twice - the Python fallback (``fhir4ds/cql/duckdb/udf/interval.py``,
``udf/datetime.py``) and the C++ extension (``extensions/cql/src``).  Each
test here runs the emitted SQL on all three surfaces (C++ only, desktop,
Python only), so the two engines must answer alike.

The rules, each pinned by its spec text:

* Duration (CQL reference, Duration): operands with different offsets are
  normalized "only when the comparison precision is hours, minutes, seconds,
  or milliseconds" - day and week read the written components.
* Expand (CQL reference, Expand): contribute "all the intervals of size per
  that start on or after the lower boundary and end on or before the upper
  boundary".  A Time plus a step that leaves the day is null, so a step that
  would cross midnight contributes nothing; the partition is a whole number
  of per-units.
* Start / End (CQL reference, Start / End): an OPEN null boundary is an
  uncertainty from the point-type extremum to the other boundary.
* Every interval operator: "seconds and milliseconds are combined as a single
  precision using a decimal" (CQL 1.4).
* Meets (CQL reference, Meets) over the uncertainties an open null boundary
  makes of Start/End: false when no possible pair can meet, true when every
  pair must, otherwise unknown.
"""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.translator import translate_cql

from .wasm_runtime_helpers import no_python_connection

HOUR = "parse_quantity('{\"value\": 1.0, \"unit\": \"hour\", \"system\": \"http://unitsofmeasure.org\"}')"
HOURS3 = "parse_quantity('{\"value\": 3.0, \"unit\": \"hour\", \"system\": \"http://unitsofmeasure.org\"}')"
HOURS25 = "parse_quantity('{\"value\": 25.0, \"unit\": \"hour\", \"system\": \"http://unitsofmeasure.org\"}')"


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


def _one(con, sql: str, params=None) -> object:
    return con.execute(sql, params or []).fetchone()[0]


def _iv(low, high, low_closed=True, high_closed=True) -> str:
    return json.dumps({"low": low, "high": high, "lowClosed": low_closed, "highClosed": high_closed})


def _as_json(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


# (start, end, unit, expected)
DURATION_CASES = [
    # cql-tests c93dd1e DurationInDaysA / DurationInDaysAA: at day precision the
    # offsets are NOT normalized, so the two midnights are one written day apart.
    ("2017-03-12T00:00:00-07:00", "2017-03-13T00:00:00-06:00", "day", "1"),
    ("2017-03-12T00:00:00-07:00", "2017-03-13T00:00:00-06:00", "hours", "23"),
    ("2017-03-12T00:00:00-07:00", "2017-03-13T00:00:00-07:00", "day", "1"),
    # Week is not in the normalization list either: the written wall clock.
    ("2017-03-12T00:00:00-07:00", "2017-03-19T00:00:00-06:00", "week", "1"),
    # Controls: whole 24-hour periods truncated toward zero, and the
    # duration-uncertainty minimum (AMUX-169) is unchanged.
    ("2010-10-12T12:05", "2008-08-15T08:08", "day", "-788"),
    ("2014-01-15T", "2014-02", "day", '{"start":16,"end":44,"lowClosed":true,"highClosed":true}'),
    ("2012-03-10T22:05:09", "2012-03-24T07:19:33", "week", "1"),
    ("2012-03-10T06:05:09", "2012-03-24T07:19:33", "week", "2"),
]


@pytest.mark.parametrize(("start", "end", "unit", "expected"), DURATION_CASES,
                         ids=[f"duration-{index}" for index in range(len(DURATION_CASES))])
def test_duration_day_and_week_ignore_the_offset(connection, start, end, unit, expected):
    assert _one(connection, "SELECT cqlDurationBetween(?, ?, ?)", [start, end, unit]) == expected


# (function, interval list SQL, per SQL, expected list)
EXPAND_CASES = [
    # cql-tests #210/#211: the step that starts at @T23 would cross midnight.
    ("expand", ("'T20:00'", "'T23:00'"), "TRUE, TRUE", HOURS3,
     [{"low": "T20", "high": "T22", "lowClosed": True, "highClosed": True}]),
    ("expand", ("'T20:00'", "'T23:59'"), "TRUE, TRUE", HOURS3,
     [{"low": "T20", "high": "T22", "lowClosed": True, "highClosed": True}]),
    ("expand", ("'T01:00'", "'T23:00'"), "TRUE, TRUE", HOURS25, []),
    # Controls from the Reference (Expand) that were already green.
    ("expand", ("'T10:00'", "'T12:30'"), "TRUE, TRUE", HOUR,
     [{"low": "T10", "high": "T10", "lowClosed": True, "highClosed": True},
      {"low": "T11", "high": "T11", "lowClosed": True, "highClosed": True},
      {"low": "T12", "high": "T12", "lowClosed": True, "highClosed": True}]),
    ("expand", ("'T10:00'", "'T12:30'"), "TRUE, FALSE", HOUR,
     [{"low": "T10", "high": "T10", "lowClosed": True, "highClosed": True},
      {"low": "T11", "high": "T11", "lowClosed": True, "highClosed": True},
      {"low": "T12", "high": "T12", "lowClosed": True, "highClosed": True}]),
    ("expand", ("'T10'", "'T10'"), "TRUE, TRUE",
     "parse_quantity('{\"value\": 1.0, \"unit\": \"minute\"}')", []),
]


@pytest.mark.parametrize(("function", "bounds", "closed", "per", "expected"), EXPAND_CASES,
                         ids=[f"expand-{index}" for index in range(len(EXPAND_CASES))])
def test_expand_over_time_intervals(connection, function, bounds, closed, per, expected):
    sql = f"SELECT {function}([intervalFromBounds({bounds[0]}, {bounds[1]}, {closed})]::VARCHAR[], {per})"
    assert json.loads(_one(connection, sql)) == expected


# The interval overload returns the starting point of every contributed interval.
@pytest.mark.parametrize(("bounds", "closed", "per", "expected"), [
    (("'T20:00'", "'T23:00'"), "TRUE, TRUE", HOURS3, ["T20"]),
    (("'T01:00'", "'T23:00'"), "TRUE, TRUE", HOURS25, []),
    (("'T10:00'", "'T12:30'"), "TRUE, FALSE", HOUR, ["T10", "T11", "T12"]),
], ids=["past-midnight", "25-hours", "per-hour-open"])
def test_expand_points_over_time_intervals(connection, bounds, closed, per, expected):
    sql = f"SELECT expand_points(intervalFromBounds({bounds[0]}, {bounds[1]}, {closed}), {per})"
    assert json.loads(_one(connection, sql)) == expected


# (function, interval, expected as a JSON object)
START_END_CASES = [
    # CQL 2.0 fixtures: an open null boundary is an uncertainty.
    # Integer / Long / Decimal bounds are the QUOTED point text, exactly as
    # `intervalFromBounds` serializes them (REV-007).
    ("intervalStart", _iv(None, 5, low_closed=False),
     {"low": "-2147483648", "high": "5", "lowClosed": True, "highClosed": True}),
    ("intervalStart", _iv(None, 5, low_closed=False, high_closed=False),
     {"low": "-2147483648", "high": "4", "lowClosed": True, "highClosed": True}),
    ("intervalEnd", _iv(1, None, high_closed=False),
     {"low": "1", "high": "2147483647", "lowClosed": True, "highClosed": True}),
    ("intervalEnd", _iv(1, None, low_closed=False, high_closed=False),
     {"low": "2", "high": "2147483647", "lowClosed": True, "highClosed": True}),
    ("intervalEnd", _iv("3000000000", None, high_closed=False),
     {"low": "3000000000", "high": "9223372036854775807", "lowClosed": True, "highClosed": True}),
    # The extremum is the POINT TYPE's: Date, Time, Decimal.
    ("intervalStart", _iv(None, "2020-01-01", low_closed=False),
     {"low": "0001-01-01", "high": "2020-01-01", "lowClosed": True, "highClosed": True}),
    ("intervalStart", _iv(None, "2020-01-01", low_closed=False, high_closed=False),
     {"low": "0001-01-01", "high": "2019-12-31", "lowClosed": True, "highClosed": True}),
    ("intervalEnd", _iv("2020", None, high_closed=False),
     {"low": "2020", "high": "9999-12-31", "lowClosed": True, "highClosed": True}),
    ("intervalStart", _iv(None, "T10:00", low_closed=False),
     {"low": "T00:00:00.000", "high": "T10:00", "lowClosed": True, "highClosed": True}),
    ("intervalStart", _iv(None, "T10:00", low_closed=False, high_closed=False),
     {"low": "T00:00:00.000", "high": "T09:59", "lowClosed": True, "highClosed": True}),
    ("intervalEnd", _iv(1.5, None, high_closed=False),
     {"low": "1.5", "high": "99999999999999999999.99999999", "lowClosed": True, "highClosed": True}),
]

# A Quantity uncertainty (REV-002): the point-type extremum is a Quantity in
# the canonical shape (value/unit/code/system, CQL-17 QA-004), like the
# authored boundary beside it.  The VALUE is the engine's own Decimal
# extremum read as a number, so no float spelling is pinned.
QUANTITY_START_END_CASES = [
    ("intervalStart", ("_open_low_", "3 'mg'")),
    ("intervalEnd", ("3 'mg'", "_open_high_")),
    ("intervalStart", ("_open_low_", "2.5 'km'")),
    ("intervalEnd", ("2.5 'km'", "_open_high_")),
]


@pytest.mark.parametrize(("function", "interval", "expected"), START_END_CASES,
                         ids=[f"{case[0]}-{index}" for index, case in enumerate(START_END_CASES)])
def test_start_and_end_of_an_open_null_boundary_are_an_uncertainty(connection, function, interval, expected):
    assert _as_json(_one(connection, f"SELECT {function}(?)", [interval])) == expected


def _q(text: object) -> str:
    """A VARCHAR SQL literal."""
    return "CAST(%s AS VARCHAR)" % ("'" + str(text).replace("'", "''") + "'")


def _quantity_literal(cql: str) -> str:
    """SQL text of a CQL quantity literal, the way the translator emits it."""
    number, unit = cql.split(" ", 1)
    payload = json.dumps({"value": float(number), "unit": unit.strip("'\""), "system": "http://unitsofmeasure.org"})
    return "parse_quantity('%s')" % payload.replace("'", "''")


def test_start_and_end_uncertainty_text_is_the_engine_interval_text(connection):
    # The uncertainty is an interval VALUE: its text is the engine's interval
    # text (the spacing `intervalFromBounds` emits), not a compact variant,
    # and every bound is serialized the way `intervalFromBounds` serializes
    # a bound of that point type (REV-007: Integer/Long/Decimal quoted,
    # Date/Time strings; REV-002: a Quantity in the canonical object shape).
    # So the uncertainty equals, AS TEXT, what `intervalFromBounds` builds
    # from the engine's own point-type extremum and the authored boundary.
    for function, interval, expected in START_END_CASES:
        text = _one(connection, f"SELECT {function}(?)", [interval])
        assert text == json.dumps(expected), (function, interval)
        # The extremum is what the same interval answers for a CLOSED null
        # boundary; the other boundary is the other accessor on the authored
        # interval.  Both are points of this engine.
        closed = json.loads(interval)
        extremum_side = "low" if function == "intervalStart" else "high"
        closed[f"{extremum_side}Closed"] = True
        extremum_point = _one(connection, f"SELECT {function}(?)",
                              [_iv(closed["low"], closed["high"], closed["lowClosed"], closed["highClosed"])])
        other_point = _one(connection, f"SELECT {'intervalEnd' if extremum_side == 'low' else 'intervalStart'}(?)",
                           [interval])
        rebuilt = _one(connection, "SELECT intervalFromBounds(?, ?, TRUE, TRUE)",
                       [extremum_point, other_point] if extremum_side == "low" else [other_point, extremum_point])
        assert text == rebuilt, (function, interval)
    for function, (low, high) in QUANTITY_START_END_CASES:
        open_low, open_high = low == "_open_low_", high == "_open_high_"
        authored = high if open_low else low
        bound_sql = _quantity_literal(authored)
        low_sql = "NULL" if open_low else bound_sql
        high_sql = "NULL" if open_high else bound_sql
        text = _one(connection, f"SELECT {function}(intervalFromBounds({low_sql}, {high_sql}, "
                                f"{'TRUE' if not open_low else 'FALSE'}, {'TRUE' if not open_high else 'FALSE'}))")
        # The point-type extremum is the Quantity the engine returns for a
        # CLOSED null boundary of the same interval (minimum for start, maximum
        # for end), here read as a point ...
        closed_null_side = "low" if open_low else "high"
        point_of = "intervalStart" if open_low else "intervalEnd"
        closed_iv = (f"intervalFromBounds(NULL, {bound_sql}, TRUE, TRUE)" if open_low
                     else f"intervalFromBounds({bound_sql}, NULL, TRUE, TRUE)")
        extremum_point = _one(connection, f"SELECT {point_of}({closed_iv})")
        # ... and the uncertainty text is exactly what `intervalFromBounds`
        # emits for Interval[extremum, boundary] on this engine.
        rebuilt = _one(connection, f"SELECT intervalFromBounds({_q(extremum_point)}, {bound_sql}, TRUE, TRUE)" if open_low
                       else f"SELECT intervalFromBounds({bound_sql}, {_q(extremum_point)}, TRUE, TRUE)")
        assert text == rebuilt, (function, low, high)
        # Parsed: the extremum carries the canonical Quantity keys, and the
        # value and unit of the point-type extremum; the other bound is the
        # authored Quantity.
        parsed = json.loads(text)
        assert parsed == json.loads(rebuilt)
        extremum = json.loads(extremum_point)
        extremum_bound = parsed[closed_null_side]
        assert set(extremum_bound) == {"value", "unit", "code", "system"}
        assert extremum_bound["code"] == extremum_bound["unit"] == extremum["unit"]
        assert extremum_bound["value"] == extremum["value"]
        assert parsed["high" if open_low else "low"] == json.loads(_one(connection, f"SELECT {bound_sql}"))
        assert parsed["lowClosed"] is True and parsed["highClosed"] is True


@pytest.mark.parametrize(("function", "interval"), [
    ("intervalStart", _iv(None, None, low_closed=False, high_closed=False)),
    ("intervalEnd", _iv(None, None, low_closed=False, high_closed=False)),
    ("intervalStart", None),
], ids=["start-nested-uncertainty", "end-nested-uncertainty", "null-operand"])
def test_start_and_end_stay_unknown_when_the_uncertainty_is_not_representable(connection, function, interval):
    assert _one(connection, f"SELECT {function}(?)", [interval]) is None


SECOND = _iv("2017-09-01T00:00:00", "2017-09-01T00:00:00")
MILLISECOND = _iv("2017-09-01T00:00:00.000", "2017-12-30T23:59:59.999")


def test_included_in_reads_a_second_precision_bound_as_zero_milliseconds(connection):
    # cql-tests a3cb48b DateTimeIncludedInNoMillisecondsTrue.
    assert _one(connection, "SELECT intervalIncludedIn(?, ?)", [SECOND, MILLISECOND]) is True


def test_included_in_keeps_other_mixed_precisions_uncertain(connection):
    assert _one(connection, "SELECT intervalIncludedIn(?, ?)",
                [_iv("2017-09-01T00:00", "2017-09-01T00:00"), SECOND]) is None


# (left, right, function, expected)
MEETS_CASES = [
    # cql-tests b6c8df1 TestMeetsAfterOpenNullFalse.
    (_iv(None, 5, low_closed=False), _iv(11, None, high_closed=False), "intervalMeetsAfter", False),
    (_iv(None, 5, low_closed=False), _iv(11, None, high_closed=False), "intervalMeets", False),
    # The other direction, same operands: the second cannot end just before
    # a start that is at most 5 either.
    (_iv(None, 5, low_closed=False), _iv(11, None, high_closed=False), "intervalMeetsBefore", False),
    # A closed null low is the point-type minimum: no end has it as successor.
    (_iv(None, 5), _iv(11, None, high_closed=False), "intervalMeetsAfter", False),
    (_iv(None, 5), _iv(3, None, high_closed=False), "intervalMeetsAfter", False),
    # Possible but not certain: the first may start at 6 and the second may
    # end at 5 -> unknown.
    (_iv(None, 5, low_closed=False), _iv(None, 15, low_closed=False, high_closed=False), "intervalMeets", None),
    (_iv(None, 5, low_closed=False), _iv(None, 15, low_closed=False, high_closed=False), "intervalMeetsBefore", None),
    (_iv(1, None, high_closed=False), _iv(2, 20), "intervalMeetsBefore", None),
    (_iv(1, None, high_closed=False), _iv(12, 20), "intervalMeetsBefore", None),
    (_iv(1, 10), _iv(None, 11, low_closed=False), "intervalMeetsBefore", None),
    (_iv(1, 10), _iv(None, 9, low_closed=False), "intervalMeetsBefore", False),
    # Finite operands are unchanged.
    (_iv(11, 20), _iv(1, 10), "intervalMeetsAfter", True),
    (_iv(44, 50), _iv(1, 10), "intervalMeetsAfter", False),
    # A String point type has no computable maximum, so End of an open null
    # high is unbounded and the range itself is unknowable.  The relation is
    # still FALSE when the first interval starts after the second ends
    # (REV-001: the Python engine answered True here) and unknown otherwise.
    (_iv("z", None, high_closed=False), _iv("a", "b"), "intervalMeetsBefore", False),
    (_iv("z", None, high_closed=False), _iv("a", "b"), "intervalMeets", False),
    (_iv("a", "b"), _iv("z", None, high_closed=False), "intervalMeetsAfter", False),
    (_iv("m", None, high_closed=False), _iv("b", "c"), "intervalMeetsBefore", False),
    (_iv("a", None, high_closed=False), _iv("b", "c"), "intervalMeetsBefore", None),
]

# The native interval engine has no String point type (a non-numeric,
# non-temporal bound does not parse), so it answers NULL for the String
# interval relations whose answer is FALSE; these ids clear at the rebuild
# that models String bounds (REV-001, native half deferred). The gap is a
# STRICT claim (fhir4ds/cql/AGENTS.md Testing): the native run that answers
# the expected value fails here and asks for its id to be removed.
NATIVE_STRING_GAP = {"meets-13", "meets-14", "meets-15", "meets-16"}


@pytest.mark.parametrize(("left", "right", "function", "expected"), MEETS_CASES,
                         ids=[f"meets-{index}" for index in range(len(MEETS_CASES))])
def test_meets_over_open_null_boundaries(connection, left, right, function, expected, request):
    surface, case_id = request.node.nodeid.split("[", 1)[1][:-1].split("-", 1)
    if case_id in NATIVE_STRING_GAP and surface == "cpp_only":
        if _one(connection, f"SELECT {function}(?, ?)", [left, right]) is expected:
            pytest.fail(
                f"native engine answers meets case {case_id} as the corpus expects: the String "
                "interval gap closed, remove the id from NATIVE_STRING_GAP"
            )
        pytest.xfail("native engine: no String point type in interval bounds (REV-001 native half)")
    assert _one(connection, f"SELECT {function}(?, ?)", [left, right]) is expected


def test_interval_equal_and_equivalent_combine_seconds_and_milliseconds(connection):
    # CQL §Interval Equal / §Equivalent: "seconds and milliseconds are
    # combined as a single precision using a decimal ... performed before any
    # comparisons used in the operation" (cql-tests
    # DateTimeIncludedInNoMillisecondsTrue supersedes DateTimeIncludedInNull).
    assert _one(connection, "SELECT intervalEquals(?, ?)",
                [_iv("2020-01-01T00:00:00", "2020-01-01T00:00:00"), _iv("2020-01-01T00:00:00.000", "2020-01-01T00:00:00.000")]) is True
    assert _one(connection, "SELECT intervalEquivalent(?, ?)",
                [_iv("2020-01-01T00:00:00", "2020-01-01T00:00:00"), _iv("2020-01-01T00:00:00.000", "2020-01-01T00:00:00.000")]) is True
    # Control: every other mixed precision stays uncertain (equal) and
    # therefore not equivalent.
    minute = _iv("2017-09-01T00:00", "2017-09-01T00:00")
    assert _one(connection, "SELECT intervalEquals(?, ?)", [minute, SECOND]) is None
    assert _one(connection, "SELECT intervalEquivalent(?, ?)", [minute, SECOND]) is False
    # And a second-precision bound that differs stays unequal.
    assert _one(connection, "SELECT intervalEquals(?, ?)",
                [_iv("2020-01-01T00:00:01", "2020-01-01T00:00:01"), _iv("2020-01-01T00:00:00.000", "2020-01-01T00:00:00.000")]) is False


@pytest.mark.xfail(strict=True, raises=duckdb.ConversionException,
                   reason="REV-005 (deferred): `start of` / `end of` of an open null boundary is typed as "
                          "the point T but carries the §Start/§End uncertainty interval; point arithmetic "
                          "on it is not modelled and raises")
def test_arithmetic_on_a_start_end_uncertainty(connection):
    sql = translate_cql("library Conformance version '1.0'\ndefine \"R\": start of Interval(null, 5] + 1",
                        connection=connection)["R"].to_sql()
    assert connection.execute(f"SELECT {sql}").fetchone()[0] is None


# (expression, expected) - Properly Includes / Properly Included In with an
# explicit precision, point overload (cql-tests afa54db / issue #214).
PROPERLY_POINT_PRECISION_CASES = [
    # The two renamed cells.  At second precision the start @T12:00:00.001 and
    # the point are the same second, so the point is included, and the
    # interval is not a unit interval -> true.
    ("Interval[@T12:00:00.001, @T21:59:59.999] properly includes second of @T12:00:00", True),
    ("@T12:00:00 properly included in second of Interval[@T12:00:00.001, @T21:59:59.999]", True),
    # The same closed START boundary at an exact precision (the twin of the
    # no-precision TimeProperContainsStart, which is true).
    ("Interval[@T12:00:00.000, @T21:59:59.999] properly includes second of @T12:00:00", True),
    # The END boundary is the same rule.
    ("Interval[@T12:00:00.001, @T21:59:59.999] properly includes second of @T21:59:59", True),
    ("@T21:59:59 properly included in second of Interval[@T12:00:00.001, @T21:59:59.999]", True),
    # A point strictly inside stays true; outside stays false.
    ("Interval[@T12:00:00.000, @T21:59:59.999] properly includes second of @T12:00:01", True),
    ("@T12:00:01 properly included in second of Interval[@T12:00:00.000, @T21:59:59.999]", True),
    ("Interval[@T12:00:00.001, @T21:59:59.999] properly includes second of @T11:59:59", False),
    ("@T22:00:00 properly included in second of Interval[@T12:00:00.001, @T21:59:59.999]", False),
    # The excluded case is the UNIT interval (start and end are the point at
    # the precision).
    ("Interval[@T12:00:00, @T12:00:00] properly includes second of @T12:00:00", False),
    ("@T12:00:00 properly included in second of Interval[@T12:00:00, @T12:00:00]", False),
    ("Interval[@T12:00:00.500, @T12:00:00.900] properly includes second of @T12:00:00.700", False),
    # A point one second past the start is not on the boundary.
    ("Interval[@T12:00:00.001, @T21:59:59.999] properly includes second of @T12:00:01", True),
    # `includes` at the precision keeps its answer on the boundary.
    ("Interval[@T12:00:00.001, @T21:59:59.999] includes second of @T12:00:00", True),
    ("@T12:00:00 included in second of Interval[@T12:00:00.001, @T21:59:59.999]", True),
    ("Interval[@T12:00:00, @T12:00:00] includes second of @T12:00:00", True),
    # Millisecond precision with a second-precision point stays unknown
    # (TimeProperContainsPrecisionNull / TimeProperInPrecisionNull).
    ("Interval[@T12:00:00.001, @T21:59:59.999] properly includes millisecond of @T12:00:00", None),
    ("@T12:00:00 properly included in millisecond of Interval[@T12:00:00.001, @T21:59:59.999]", None),
    # Date and DateTime carry the same clause.
    ("Interval[@2024-01-01, @2024-01-31] properly includes day of @2024-01-01", True),
    ("@2024-01-31 properly included in day of Interval[@2024-01-01, @2024-01-31]", True),
    ("Interval[@2024-01-01, @2024-01-01] properly includes day of @2024-01-01", False),
    ("Interval[@2024-01-01T00, @2024-01-31T23:59] properly includes day of @2024-01-01T00:00", True),
    ("Interval[@2024-01-01T00:00:00.500, @2024-01-01T00:00:00.900] properly includes second of @2024-01-01T00:00:00.700", False),
]


@pytest.mark.parametrize(("expression", "expected"), PROPERLY_POINT_PRECISION_CASES,
                         ids=[f"proper-point-{index}" for index in range(len(PROPERLY_POINT_PRECISION_CASES))])
def test_properly_includes_a_point_at_a_precision_excludes_only_the_unit_interval(connection, expression, expected):
    # CQL §Properly Includes / §Properly Included In (Interval<T>, T): "true if
    # the interval contains (i.e. includes) the point, and the interval is not
    # a unit interval containing only the point", comparisons at the precision.
    sql = translate_cql("library Conformance version '1.0'\ndefine \"R\": " + expression,
                        connection=connection)["R"].to_sql()
    assert _one(connection, f"SELECT {sql}") is expected
