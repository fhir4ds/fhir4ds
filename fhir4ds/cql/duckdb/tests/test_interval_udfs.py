"""
Unit tests for CQL Interval UDFs.

Tests for interval operations:
- intervalStart, intervalEnd, intervalWidth
- intervalContains, intervalProperlyContains
- intervalOverlaps, intervalBefore, intervalAfter
- intervalMeets
"""

import pytest
import duckdb

from ..udf.interval import (
    intervalStart,
    intervalEnd,
    intervalWidth,
    intervalContains,
    intervalProperlyContains,
    intervalOverlaps,
    intervalBefore,
    intervalAfter,
    intervalMeets,
    registerIntervalUdfs,
)


@pytest.fixture
def closed_interval():
    """A closed interval [2024-01-01, 2024-12-31]."""
    return '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'


@pytest.fixture
def open_interval():
    """An open interval (2024-01-01, 2024-12-31)."""
    return '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": false, "highClosed": false}'


@pytest.fixture
def left_closed_interval():
    """A left-closed interval [2024-01-01, 2024-12-31)."""
    return '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": true, "highClosed": false}'


@pytest.fixture
def datetime_interval():
    """A datetime interval."""
    return '{"low": "2024-01-01T00:00:00Z", "high": "2024-01-01T23:59:59Z", "lowClosed": true, "highClosed": true}'


# ========================================
# intervalStart tests
# ========================================

def test_interval_start_closed(closed_interval):
    """Test getting start of closed interval."""
    result = intervalStart(closed_interval)
    assert result == "2024-01-01"


def test_interval_start_datetime(datetime_interval):
    """Test getting start of datetime interval."""
    result = intervalStart(datetime_interval)
    assert "2024-01-01" in result


def test_interval_start_null():
    """Test interval start with null input."""
    assert intervalStart(None) is None


def test_interval_start_empty_string():
    """Test interval start with empty string."""
    assert intervalStart("") is None


def test_interval_start_invalid_json():
    """Test interval start with invalid JSON."""
    assert intervalStart("not json") is None


def test_interval_start_fhir_period_keys_default_closed():
    """Test getting start from FHIR Period-style interval JSON."""
    interval = '{"start": "2024-01-01", "end": "2024-12-31"}'
    assert intervalStart(interval) == "2024-01-01"


def test_interval_start_open_bound_returns_effective_start():
    """Test explicit open bounds return the successor effective start."""
    interval = '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": false, "highClosed": true}'
    assert intervalStart(interval) == "2024-01-02"


# ========================================
# intervalEnd tests
# ========================================

def test_interval_end_closed(closed_interval):
    """Test getting end of closed interval."""
    result = intervalEnd(closed_interval)
    assert result == "2024-12-31"


def test_interval_end_datetime(datetime_interval):
    """Test getting end of datetime interval."""
    result = intervalEnd(datetime_interval)
    assert "2024-01-01" in result


def test_interval_end_null():
    """Test interval end with null input."""
    assert intervalEnd(None) is None


def test_interval_end_empty_string():
    """Test interval end with empty string."""
    assert intervalEnd("") is None


def test_interval_end_fhir_period_keys_default_closed():
    """Test getting end from FHIR Period-style interval JSON."""
    interval = '{"start": "2024-01-01", "end": "2024-12-31"}'
    assert intervalEnd(interval) == "2024-12-31"


def test_interval_end_open_bound_returns_effective_end():
    """Test explicit open bounds return the predecessor effective end."""
    interval = '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": true, "highClosed": false}'
    assert intervalEnd(interval) == "2024-12-30"


# ========================================
# intervalWidth tests
# ========================================

def test_interval_width_year(closed_interval):
    """Test width of date/time interval raises per CQL §19.25."""
    with pytest.raises(ValueError, match="not defined for date/time"):
        intervalWidth(closed_interval)


def test_interval_width_month():
    """Test width of date/time interval raises per CQL §19.25."""
    interval = '{"low": "2024-01-01", "high": "2024-01-31", "lowClosed": true, "highClosed": true}'
    with pytest.raises(ValueError, match="not defined for date/time"):
        intervalWidth(interval)


def test_interval_width_single_day():
    """Test width of date/time interval raises per CQL §19.25."""
    interval = '{"low": "2024-01-01", "high": "2024-01-01", "lowClosed": true, "highClosed": true}'
    with pytest.raises(ValueError, match="not defined for date/time"):
        intervalWidth(interval)


def test_interval_width_integer():
    """Test width of integer interval."""
    interval = '{"low": 1, "high": 10, "lowClosed": true, "highClosed": true}'
    result = intervalWidth(interval)
    assert result == '9'


def test_interval_width_null():
    """Test interval width with null input."""
    assert intervalWidth(None) is None


def test_interval_width_missing_bounds():
    """Test interval width with missing bounds."""
    interval = '{"low": null, "high": "2024-01-31"}'
    assert intervalWidth(interval) is None


# ========================================
# intervalContains tests
# ========================================

def test_interval_contains_point_in_middle(closed_interval):
    """Test contains with point in middle of interval."""
    result = intervalContains(closed_interval, "2024-06-15")
    assert result is True


def test_interval_contains_start_point_closed(closed_interval):
    """Test contains with start point in closed interval.

    Closed interval (lowClosed=True) should include the start point.
    """
    result = intervalContains(closed_interval, "2024-01-01")
    # Closed bound is inclusive - start point should be contained
    assert result is True


def test_interval_contains_end_point_closed(closed_interval):
    """Test contains with end point in closed interval.

    Closed interval (highClosed=True) should include the end point.
    """
    result = intervalContains(closed_interval, "2024-12-31")
    # Closed bound is inclusive - end point should be contained
    assert result is True


def test_interval_contains_start_point_open(open_interval):
    """Test contains with start point in open interval.

    Open interval (lowClosed=False) should NOT include the start point.
    """
    result = intervalContains(open_interval, "2024-01-01")
    # Open bound is exclusive - start point should NOT be contained
    assert result is False


def test_interval_contains_end_point_open(open_interval):
    """Test contains with end point in open interval.

    Open interval (highClosed=False) should NOT include the end point.
    """
    result = intervalContains(open_interval, "2024-12-31")
    # Open bound is exclusive - end point should NOT be contained
    assert result is False


def test_interval_contains_before(closed_interval):
    """Test contains with point before interval."""
    result = intervalContains(closed_interval, "2023-12-31")
    assert result is False


def test_interval_contains_after(closed_interval):
    """Test contains with point after interval."""
    result = intervalContains(closed_interval, "2025-01-01")
    assert result is False


def test_interval_contains_null_interval():
    """CQL §19.3 Contains: "If the first argument is null, the result is false."

    Null first arg short-circuits to False BEFORE second-arg-null → null.
    """
    result = intervalContains(None, "2024-06-15")
    assert result is False


def test_interval_contains_null_point(closed_interval):
    """Test contains with null point — CQL 3VL: null input → null output."""
    result = intervalContains(closed_interval, None)
    assert result is None


def test_interval_contains_both_null():
    """CQL §19.3 Contains: first-arg-null short-circuits to False even when
    the second arg is also null.
    """
    result = intervalContains(None, None)
    assert result is False


# ========================================
# intervalProperlyContains tests
# ========================================

def test_properly_contains_middle(closed_interval):
    """Test properly contains with point in middle."""
    result = intervalProperlyContains(closed_interval, "2024-06-15")
    assert result is True


def test_properly_contains_start(closed_interval):
    """A CLOSED boundary point IS properly included (FHIR4-153).

    CQL 1.5 Appendix B, interval Properly Includes: "returns true if the first
    interval completely includes the second and the first interval is strictly
    larger than the second"; for a point operand the interval must contain the
    point and not be a unit interval containing only it. Containment owns the
    bracket rule, so the closed start is inside. The official fixture
    `TimeProperContainsStart` (cql-tests PR #159, merged 2026-12-08) pins
    `Interval[@T12:00:00.000, @T21:59:59.999] properly includes @T12:00:00.000`
    as true. This test used to expect False under the superseded AMUX-168
    bracket rule, which the renamed fixture removed the premise for."""
    result = intervalProperlyContains(closed_interval, "2024-01-01")
    assert result is True


def test_properly_contains_end(closed_interval):
    """The closed END is inside too — same rule as the start (FHIR4-153)."""
    result = intervalProperlyContains(closed_interval, "2024-12-31")
    assert result is True


def test_properly_contains_official_closed_start_fixture():
    """The official `TimeProperContainsStart` fixture, verbatim operands."""
    interval = '{"low": "T12:00:00.000", "high": "T21:59:59.999", "lowClosed": true, "highClosed": true}'
    assert intervalProperlyContains(interval, "T12:00:00.000") is True


def test_properly_contains_rejects_only_the_unit_interval():
    """The one thing Properly Includes excludes that Contains admits: an
    interval holding only the point. A wider interval properly includes it."""
    point = '{"low": "2024-06-15", "high": "2024-06-15", "lowClosed": true, "highClosed": true}'
    assert intervalProperlyContains(point, "2024-06-15") is False
    assert intervalContains(point, "2024-06-15") is True
    assert intervalProperlyContains(point, "2024-06-14") is False
    assert intervalProperlyContains(None, "2024-06-15") is None


def test_properly_contains_unit_interval_point():
    """A unit interval does not properly contain its only point."""
    interval = '{"low": "2024-01-01", "high": "2024-01-01", "lowClosed": true, "highClosed": true}'
    result = intervalProperlyContains(interval, "2024-01-01")
    assert result is False


def test_properly_contains_null():
    """Test properly contains with null — CQL 3VL: null input → null output."""
    result = intervalProperlyContains(None, "2024-06-15")
    assert result is None


# ========================================
# intervalOverlaps tests
# ========================================

def test_overlaps_partial():
    """Test overlapping intervals."""
    interval1 = '{"low": "2024-01-01", "high": "2024-06-30", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-06-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalOverlaps(interval1, interval2)
    assert result is True


def test_overlaps_contained():
    """Test when one interval contains the other."""
    interval1 = '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-03-01", "high": "2024-06-30", "lowClosed": true, "highClosed": true}'
    result = intervalOverlaps(interval1, interval2)
    assert result is True


def test_overlaps_not_overlapping():
    """Test non-overlapping intervals."""
    interval1 = '{"low": "2024-01-01", "high": "2024-03-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalOverlaps(interval1, interval2)
    assert result is False


def test_overlaps_identical(closed_interval):
    """Test identical intervals."""
    result = intervalOverlaps(closed_interval, closed_interval)
    assert result is True


def test_overlaps_null_first():
    """Test overlaps with null first interval — CQL 3VL: null input → null output."""
    interval2 = '{"low": "2024-01-01", "high": "2024-12-31"}'
    result = intervalOverlaps(None, interval2)
    assert result is None


def test_overlaps_null_second(closed_interval):
    """Test overlaps with null second interval — CQL 3VL: null input → null output."""
    result = intervalOverlaps(closed_interval, None)
    assert result is None


# ========================================
# intervalBefore tests
# ========================================

def test_before_true():
    """Test interval before another."""
    interval1 = '{"low": "2024-01-01", "high": "2024-03-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalBefore(interval1, interval2)
    assert result is True


def test_before_false_overlapping():
    """Test interval before with overlapping intervals."""
    interval1 = '{"low": "2024-01-01", "high": "2024-06-30", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-06-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalBefore(interval1, interval2)
    assert result is False


def test_before_false_after():
    """Test interval before when interval1 is after interval2."""
    interval1 = '{"low": "2024-06-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-01-01", "high": "2024-03-31", "lowClosed": true, "highClosed": true}'
    result = intervalBefore(interval1, interval2)
    assert result is False


def test_before_null_first():
    """Test before with null first interval — CQL 3VL: null input → null output."""
    interval2 = '{"low": "2024-01-01", "high": "2024-12-31"}'
    result = intervalBefore(None, interval2)
    assert result is None


# ========================================
# intervalAfter tests
# ========================================

def test_after_true():
    """Test interval after another."""
    interval1 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-01-01", "high": "2024-03-31", "lowClosed": true, "highClosed": true}'
    result = intervalAfter(interval1, interval2)
    assert result is True


def test_after_false_overlapping():
    """Test interval after with overlapping intervals."""
    interval1 = '{"low": "2024-06-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-01-01", "high": "2024-06-30", "lowClosed": true, "highClosed": true}'
    result = intervalAfter(interval1, interval2)
    assert result is False


def test_after_false_before():
    """Test interval after when interval1 is before interval2."""
    interval1 = '{"low": "2024-01-01", "high": "2024-03-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalAfter(interval1, interval2)
    assert result is False


def test_after_null():
    """Test after with null interval — CQL 3VL: null input → null output."""
    result = intervalAfter(None, '{"low": "2024-01-01", "high": "2024-12-31"}')
    assert result is None


# ========================================
# intervalMeets tests
# ========================================

def test_meets_true():
    """Test intervals that meet (successor of end1 = start of other)."""
    interval1 = '{"low": "2024-01-01", "high": "2024-03-31", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalMeets(interval1, interval2)
    assert result is True


def test_meets_false_gap():
    """Test intervals that don't meet (gap between)."""
    interval1 = '{"low": "2024-01-01", "high": "2024-03-30", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalMeets(interval1, interval2)
    assert result is False


def test_meets_false_overlapping():
    """Test intervals that overlap (don't meet)."""
    interval1 = '{"low": "2024-01-01", "high": "2024-06-30", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-06-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    result = intervalMeets(interval1, interval2)
    assert result is False


def test_meets_null():
    """Test meets with null interval — CQL 3VL: null input → null output."""
    result = intervalMeets(None, '{"low": "2024-01-01", "high": "2024-12-31"}')
    assert result is None


# ========================================
# DuckDB Registration tests
# ========================================

def test_registration():
    """Test that UDFs can be registered with DuckDB."""
    con = duckdb.connect()
    registerIntervalUdfs(con)

    interval = '{"low": "2024-01-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'

    # Test interval_start
    result = con.execute("SELECT intervalStart(?)", [interval]).fetchone()
    assert result[0] == "2024-01-01"

    # Test interval_end
    result = con.execute("SELECT intervalEnd(?)", [interval]).fetchone()
    assert result[0] == "2024-12-31"

    # Test interval_contains
    result = con.execute("SELECT intervalContains(?, ?)", [interval, "2024-06-15"]).fetchone()
    assert result[0] is True

    con.close()


def test_registration_all_functions():
    """Test that all interval functions are properly registered."""
    con = duckdb.connect()
    registerIntervalUdfs(con)

    interval1 = '{"low": "2024-01-01", "high": "2024-06-30", "lowClosed": true, "highClosed": true}'
    interval2 = '{"low": "2024-04-01", "high": "2024-12-31", "lowClosed": true, "highClosed": true}'
    int_interval = '{"low": 1, "high": 10, "lowClosed": true, "highClosed": true}'
    point = "2024-03-15"

    functions = [
        ("intervalStart", [interval1]),
        ("intervalEnd", [interval1]),
        ("intervalWidth", [int_interval]),
        ("intervalContains", [interval1, point]),
        ("intervalProperlyContains", [interval1, point]),
        ("intervalOverlaps", [interval1, interval2]),
        ("intervalBefore", [interval1, interval2]),
        ("intervalAfter", [interval1, interval2]),
        ("intervalMeets", [interval1, interval2]),
    ]

    for func_name, params in functions:
        result = con.execute(f"SELECT {func_name}({', '.join(['?'] * len(params))})", params).fetchone()
        # Should not raise an error
        assert result is not None

    con.close()


# ========================================
# Edge case tests
# ========================================

def test_interval_default_bounds():
    """Test interval with default bounds (should be closed).

    Default bounds are closed (inclusive), so endpoints should be contained.
    """
    interval = '{"low": "2024-01-01", "high": "2024-12-31"}'
    # Default is closed (inclusive) - endpoints should be contained
    result = intervalContains(interval, "2024-01-01")
    assert result is True  # Closed bound includes start
    result = intervalContains(interval, "2024-12-31")
    assert result is True  # Closed bound includes end


def test_interval_invalid_json():
    """Test interval functions with invalid JSON."""
    invalid = "not valid json"
    assert intervalStart(invalid) is None
    assert intervalEnd(invalid) is None
    assert intervalWidth(invalid) is None
    assert intervalContains(invalid, "2024-01-01") is None  # CQL 3VL: unparseable → null


def test_interval_missing_bounds():
    """Test interval with missing low/high."""
    interval = '{"lowClosed": true, "highClosed": true}'
    assert intervalStart(interval) is None
    assert intervalEnd(interval) is None
    assert intervalWidth(interval) is None
