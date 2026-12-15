"""v0.0.30 Track 5 CQL regression suite (Domain 3 & Code Review).

Covers all Track 5 CQL fixes across Python fallback, desktop (native + Python
supplements), and no-Python C++ (WASM-equivalent) registrations:
- QA-D03-002 (HIGH): open-bound unit intervals in `properly includes` /
  `properly included in` across Integer, Decimal, Date, DateTime, Time, and
  Quantity (`Interval(4, 6)`, `(4, 5]`, `[5, 6)`, `(@2024-01-01, @2024-01-03)`,
  `(1.0, 1.00000002)`, `(1.0 'mg', 1.00000002 'mg')`) return `False` on all
  three engines, while non-unit open-bound intervals stay `True`.
- QA-D03-006 / REV-008 (MEDIUM): `quantityAdd` / `quantitySubtract` preserve
  exact large magnitudes (`1e15 'mg' + 0.0 'mg' = 1e15 'mg'`, `1e17 'mg' + 0.0
  'mg' = 1e17 'mg'`) without 53-bit `value * 1e8` overflow, while still fixing
  `0.1 'mg' + 0.2 'mg' = 0.3 'mg'`.
- REV-011 (LOW): `accessor_bound_text` safely formats open DateTime boundaries
  with and without fractional seconds (guarded `text.size() >= 23 && text[19] == '.'`).
"""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds.cql.duckdb import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.translator import translate_cql

from .wasm_runtime_helpers import no_python_connection


def _eval_expr(con: duckdb.DuckDBPyConnection, expr: str):
    sql_map = translate_cql(f"library Track5Test\ndefine R: {expr}")
    sql = sql_map["R"].to_sql()
    return con.execute(f"SELECT {sql}").fetchone()[0]


@pytest.fixture(params=["python", "desktop", "nopy"])
def cql_conn(request: pytest.FixtureRequest):
    backend = request.param
    if backend == "python":
        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
        try:
            yield backend, con
        finally:
            con.close()
    elif backend == "desktop":
        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        register(con, include_fhirpath=True)
        try:
            yield backend, con
        finally:
            con.close()
    else:
        with no_python_connection() as con:
            yield backend, con


# ---------------------------------------------------------------------------
# QA-D03-002: Open-bound unit intervals are NOT properly included
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        # Open-bound unit intervals -> False (effective start == effective end == point)
        ("Interval(4, 6) properly includes 5", False),
        ("5 properly included in Interval(4, 6)", False),
        ("Interval(4, 5] properly includes 5", False),
        ("Interval[5, 6) properly includes 5", False),
        ("Interval(@2024-01-01, @2024-01-03) properly includes @2024-01-02", False),
        ("Interval(1.0, 1.00000002) properly includes 1.00000001", False),
        (
            "Interval(@2024-01-01T10:00:00.000, @2024-01-01T10:00:00.002) properly includes @2024-01-01T10:00:00.001",
            False,
        ),
        ("Interval(@T10:00:00.000, @T10:00:00.002) properly includes @T10:00:00.001", False),
        ("Interval(1.0 'mg', 1.00000002 'mg') properly includes 1.00000001 'mg'", False),
        # Controls: non-unit open-bound and closed-boundary points stay True (FHIR4-135)
        ("Interval(1, 5] properly includes 2", True),
        ("Interval[1, 5] properly includes 1", True),
        ("Interval[1, 5] properly includes 5", True),
        ("Interval[5, 5] properly includes 5", False),
        ("Interval(4, 6) properly includes 4", False),
        ("Interval(4, 6) properly includes 6", False),
    ],
)
def test_qa_d03_002_open_unit_interval_properly_includes(cql_conn, expr, expected):
    _, con = cql_conn
    assert _eval_expr(con, expr) is expected


# ---------------------------------------------------------------------------
# QA-D03-006 / REV-008: Quantity add/subtract identity at large magnitudes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("1000000000000000.0 'mg' + 0.0 'mg' = 1000000000000000.0 'mg'", True),
        ("100000000000000000.0 'mg' + 0.0 'mg' = 100000000000000000.0 'mg'", True),
        ("1000000000000000.0 'mg' - 0.0 'mg' = 1000000000000000.0 'mg'", True),
        # Scale-8 decimal precision still holds within <= 9e7
        ("0.1 'mg' + 0.2 'mg' = 0.3 'mg'", True),
        ("0.3 'mg' - 0.1 'mg' = 0.2 'mg'", True),
        # The 9e7..1e15 band: `value * 1e8` overflows the binary64 significand,
        # so the sum is built from decimal text (second code review, M-2).
        ("200000000.0 'mg' + 0.1 'mg' + 0.2 'mg' = 200000000.3 'mg'", True),
        ("200000000.0 'mg' - 0.1 'mg' = 199999999.9 'mg'", True),
        # Exact half-way ties round AWAY FROM ZERO, matching the Python
        # authority's ROUND_HALF_UP (second code review, M-1). A half-even
        # implementation answers 2e-8 for the first and -2e-8 for the second.
        ("0.0 'mg' + 0.000000025 'mg' = 0.00000003 'mg'", True),
        ("0.0 'mg' - 0.000000025 'mg' = -0.00000003 'mg'", True),
        ("0.0 'mg' + 0.000000015 'mg' = 0.00000002 'mg'", True),
        ("30000000.0 'mg' + 0.123456785 'mg' = 30000000.12345679 'mg'", True),
    ],
)
def test_qa_d03_006_quantity_add_subtract_large_magnitude_and_scale8(cql_conn, expr, expected):
    _, con = cql_conn
    assert _eval_expr(con, expr) is expected


def test_qa_d03_006_direct_quantity_add_large_magnitude_value(cql_conn):
    _, con = cql_conn
    q1 = json.dumps({"value": 1e15, "unit": "mg"})
    q0 = json.dumps({"value": 0.0, "unit": "mg"})
    raw = con.execute("SELECT quantityAdd(?, ?)", [q1, q0]).fetchone()[0]
    assert raw is not None
    parsed = json.loads(raw)
    assert parsed["value"] == 1e15


# ---------------------------------------------------------------------------
# REV-011: Open DateTime boundary accessor_bound_text safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "expr",
    [
        "start of Interval(@2024-01-01T10:00:00.000, @2024-01-01T12:00:00.000]",
        "end of Interval[@2024-01-01T10:00:00.000, @2024-01-01T12:00:00.000)",
        "start of Interval(@2024-01-01T10:00:00.000Z, @2024-01-01T12:00:00.000Z]",
        "start of Interval(@2024-01-01T10, @2024-01-01T12]",
    ],
)
def test_rev_011_open_datetime_accessor_safe(cql_conn, expr):
    _, con = cql_conn
    val = _eval_expr(con, expr)
    assert isinstance(val, str) and len(val) >= 13
