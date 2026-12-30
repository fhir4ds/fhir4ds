"""v0.0.31 R1-FHIRPATH remediation pins (native vs Python fallback).

Every ``*_native`` test asserts the behaviour of the C++ SOURCE in
``extensions/fhirpath/src``; on a binary built before those edits it fails
until the release engineer rebuilds the bundled slots. The paired
``*_fallback`` tests pin the Python fallback and are green now.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import duckdb
import pytest

import fhir4ds
from fhir4ds.fhirpath.duckdb import register_fhirpath

PATIENT = json.dumps(
    {
        "resourceType": "Patient",
        "id": "p",
        "o1": {"v": True},
        "o2": {"v": 1},
        "o3": {"v": "1"},
        "o4": {"v": None},
    }
)


def _native_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    register_fhirpath(con)
    return con


def _fallback_connection() -> duckdb.DuckDBPyConnection:
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        assert register_fhirpath(con) is False
    finally:
        monkeypatch.undo()
    return con


def _text(con: duckdb.DuckDBPyConnection, resource: str, expression: str):
    return con.execute("SELECT fhirpath_text(?::JSON, ?)", [resource, expression]).fetchone()[0]


def _assert_texts(con, resource, cases) -> None:
    for expression, expected in cases:
        actual = _text(con, resource, expression)
        assert actual == expected, f"{expression}: {actual!r} != {expected!r}"


# --- QA-D01-002: root-less ofType() takes the implicit context (§5.2.2) ---


def test_rootless_oftype_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(
            con,
            PATIENT,
            [
                ("ofType(Patient).id", "p"),
                ("ofType(Patient).count()", "1"),
                ("ofType(Patient).select(id)", "p"),
                ("ofType(Observation).count()", "0"),
            ],
        )
    finally:
        con.close()


def test_rootless_oftype_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(
            con,
            PATIENT,
            [
                ("ofType(Patient).id", "p"),
                ("ofType(Patient).count()", "1"),
                ("ofType(Patient).select(id)", "p"),
                ("ofType(Observation).count()", "0"),
            ],
        )
    finally:
        con.close()


# --- QA-D01-001: an explicit-precision boundary keeps the input type (§5.2.8) ---

TYPED_BOUNDARY_CASES = [
    ("@2014.lowBoundary(6)", "2014-01"),
    ("@2014.lowBoundary(6).type().name", "Date"),
    ("@2014.lowBoundary(6) = @2014-01", "true"),
    ("@2014.lowBoundary(8).type().name", "Date"),
    ("@2014.highBoundary(6).type().name", "Date"),
    ("@2014.lowBoundary(9)", "2014-01-01T00"),
    ("@2014.lowBoundary(9).type().name", "DateTime"),
    ("@2014-01-01T08.lowBoundary(4)", "2014"),
    ("@2014-01-01T08.lowBoundary(8)", "2014-01-01"),
    ("@2014-01-01T08.lowBoundary(10).type().name", "DateTime"),
    ("@2014-01-01T08.lowBoundary(17)", "2014-01-01T08:00:00.000+14:00"),
    ("@2014-01-01T08.highBoundary(17)", "2014-01-01T08:00:59.999-12:00"),
    ("@2014-01-01T08:05+08:00.lowBoundary(17)", "2014-01-01T08:05:00.000+08:00"),
    ("@T10:30.lowBoundary(9)", "10:30:00.000"),
    ("@T10:30.lowBoundary(9).type().name", "Time"),
    ("@T10:30.lowBoundary(5)", "10:30:00"),
    ("@T10:30.highBoundary(9)", "10:30:59.999"),
    ("@T10:30:00.highBoundary(9)", "10:30:00.999"),
    # A Date widens to a DateTime beyond day precision at every finer step,
    # not only at hour (CR2-C-002).
    ("@2014.lowBoundary(10).type().name", "DateTime"),
    ("@2014.lowBoundary(17)", "2014-01-01T00:00:00.000+14:00"),
    ("@2014.highBoundary(17)", "2014-12-31T23:59:59.999-12:00"),
    ("@2014-01.lowBoundary(12)", "2014-01-01T00:00"),
]

# CR2-C-002: a `null` precision is an omitted one, and a precision beyond
# the finest unit of the input type is taken at that finest unit (the
# reference clamps; no official cell exists).  Both engines agree.
BOUNDARY_ARGUMENT_CASES = [
    ("@2014.lowBoundary(null)", "2014-01-01"),
    ("@2014.lowBoundary(null).type().name", "Date"),
    ("@T10:30.lowBoundary(null)", "10:30:00.000"),
    ("1.587.lowBoundary(null)", "1.58650000"),
    ("@2014.lowBoundary(99)", "2014-01-01T00:00:00.000+14:00"),
    ("@2014.highBoundary(99)", "2014-12-31T23:59:59.999-12:00"),
    ("@2014-01-01T08.lowBoundary(99)", "2014-01-01T08:00:00.000+14:00"),
    ("@T10:30.lowBoundary(99)", "10:30:00.000"),
    ("@T10:30.highBoundary(99)", "10:30:59.999"),
    # The precision-0 marker survives toString() (official cell renders `-2`).
    ("(-1.587).lowBoundary(0).toString()", "-2"),
    ("1.587.lowBoundary(0).toString()", "1"),
    ("(-9).highBoundary(0).toString()", "-8"),
    ("1.toDecimal().toString()", "1.0"),
]


def test_explicit_precision_boundary_is_typed_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(con, PATIENT, TYPED_BOUNDARY_CASES)
        # The typed value takes part in comparisons and arithmetic.
        _assert_texts(
            con,
            PATIENT,
            [
                ("@2014.lowBoundary(8) = @2014-01-01", "true"),
                ("@2014.lowBoundary(6) + 1 month = @2014-02", "true"),
                ("@2014.lowBoundary(6) is Date", "true"),
                ("@T10:30.lowBoundary(9) is Time", "true"),
            ],
        )
    finally:
        con.close()


def test_explicit_precision_boundary_is_typed_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(con, PATIENT, TYPED_BOUNDARY_CASES)
        _assert_texts(con, PATIENT, BOUNDARY_ARGUMENT_CASES)
    finally:
        con.close()


def test_boundary_argument_agrees_across_engines_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(con, PATIENT, BOUNDARY_ARGUMENT_CASES)
    finally:
        con.close()


def test_boundary_argument_agrees_across_engines_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(con, PATIENT, BOUNDARY_ARGUMENT_CASES)
    finally:
        con.close()


# --- QA-D01-003 / 004 / 011: boundary argument and input validation ---


INVALID_BOUNDARY_CASES = [
    # §5.2.8: multiple input items is an error
    ("(1.587 | 2.5).lowBoundary()", None),
    ("(1.587 | 2.5).lowBoundary(2)", None),
    ("(@2014 | @2015).lowBoundary()", None),
    # §5.2.8: Decimal | Date | DateTime | Time only
    ("true.lowBoundary()", None),
    ("true.highBoundary(2)", None),
    # signature: [precision: Integer]
    ("@2014.lowBoundary('x')", None),
    ("@2014.lowBoundary(1.5)", None),
    ("@2014.lowBoundary(2.0)", None),
    ("1.lowBoundary('x')", None),
]


def test_boundary_invalid_inputs_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(con, PATIENT, INVALID_BOUNDARY_CASES)
    finally:
        con.close()


def test_boundary_invalid_inputs_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(con, PATIENT, INVALID_BOUNDARY_CASES)
    finally:
        con.close()


# --- QA-D01-007: a precision-0 Decimal boundary renders without ".0" ---


def test_precision_zero_decimal_boundary_matches_official_cells_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(
            con,
            PATIENT,
            [
                ("1.587.lowBoundary(0)", "1"),
                ("(-1.587).lowBoundary(0)", "-2"),
                ("1.lowBoundary(0)", "0"),
                ("(-9).lowBoundary(0)", "-10"),
                ("10.lowBoundary(0)", "9"),
                ("1.highBoundary(0)", "2"),
                ("9.highBoundary(0)", "10"),
                ("1.toDecimal()", "1.0"),
            ],
        )
    finally:
        con.close()


def test_precision_zero_decimal_boundary_matches_official_cells_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(
            con,
            PATIENT,
            [
                ("1.587.lowBoundary(0)", "1"),
                ("(-1.587).lowBoundary(0)", "-2"),
                ("1.lowBoundary(0)", "0"),
                ("(-9).lowBoundary(0)", "-10"),
                ("10.lowBoundary(0)", "9"),
                ("1.highBoundary(0)", "2"),
                ("9.highBoundary(0)", "10"),
            ],
        )
    finally:
        con.close()


# --- QA-D02-001: multi-item `~` pairs order-independently (§6.1.2) ---


def test_multi_item_equivalence_is_order_independent_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(
            con,
            PATIENT,
            [
                ("(1.0 | 1.04) ~ (1.0 | 1.06)", "true"),
                ("(1.0 | 1.04) ~ (1.04 | 1.0)", "true"),
                ("(1.0 | 1.04 | 2) ~ (2.0 | 1.0 | 1.06)", "true"),
                ("(1.0 | 1.04 | 2) ~ (1.06 | 2.0 | 1.0)", "true"),
                ("(1 | 2 | 3) ~ (3 | 1 | 2)", "true"),
                ("(1 | 2) ~ (1 | 3)", "false"),
                ("(1.0 | 1.04) !~ (1.0 | 1.06)", "false"),
            ],
        )
    finally:
        con.close()


def test_multi_item_equivalence_is_order_independent_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(
            con,
            PATIENT,
            [
                ("(1.0 | 1.04) ~ (1.0 | 1.06)", "true"),
                ("(1.0 | 1.04 | 2) ~ (2.0 | 1.0 | 1.06)", "true"),
                ("(1.0 | 1.04 | 2) ~ (1.06 | 2.0 | 1.0)", "true"),
                ("(1 | 2) ~ (1 | 3)", "false"),
            ],
        )
    finally:
        con.close()


# --- QA-D02-002: cross-unit Quantity `~` is exact at the half-width boundary ---


def test_cross_unit_quantity_equivalence_boundary_fallback() -> None:
    con = _fallback_connection()
    try:
        _assert_texts(con, PATIENT, CROSS_UNIT_BOUNDARY_CASES)
    finally:
        con.close()


def test_cross_unit_quantity_equivalence_boundary_native() -> None:
    con = _native_connection()
    try:
        _assert_texts(con, PATIENT, CROSS_UNIT_BOUNDARY_CASES)
    finally:
        con.close()


CROSS_UNIT_BOUNDARY_CASES = [
    # exactly half a unit of the least precise operand apart: not equivalent
    ("1 'cm' ~ 15 'mm'", "false"),
    ("1 'cm' ~ 15.0 'mm'", "false"),
    ("15 'mm' ~ 1 'cm'", "false"),
    ("0.1 'm' ~ 15 'cm'", "false"),
    ("1 'm' ~ 150 'cm'", "false"),
    ("1 'min' ~ 90 's'", "false"),
    ("1 'h' ~ 30 'min'", "false"),
    ("1 'kg' ~ 1500 'g'", "false"),
    # inside the half-width: equivalent
    ("1 'cm' ~ 14 'mm'", "true"),
    ("1 'cm' ~ 16 'mm'", "false"),
    ("0 'kg' ~ 400 'g'", "true"),
    ("1 'lb' ~ 453.6 'g'", "true"),
    ("1.0 'lb' ~ 454 'g'", "true"),
    ("1 year ~ 12 months", "true"),
    ("1.01 years ~ 12.12 months", "true"),
]


# --- QA-D02-003: complex `=` with non-convertible leaves is false (§6.1.1) ---


def test_complex_equality_non_convertible_leaves_fallback() -> None:
    cases = [
        ("o1 = o2", "false"),
        ("o1 != o2", "true"),
        ("o2 = o3", "false"),
        ("o1 = o4", "false"),
        ("o1 = o1", "true"),
        ("true = 1", None),
    ]
    con = _fallback_connection()
    try:
        _assert_texts(con, PATIENT, cases)
    finally:
        con.close()
    native = _native_connection()
    try:
        _assert_texts(native, PATIENT, cases)
    finally:
        native.close()


# --- QA-D01-005: an evaluation instant before 1970 floors to its own second ---


def _pre_epoch_instant_answers(con: duckdb.DuckDBPyConnection) -> list[str | None]:
    fhir4ds.set_evaluation_request(
        con, datetime(1969, 12, 31, 23, 59, 59, 500000, tzinfo=timezone.utc)
    )
    try:
        return [
            _text(con, '{"resourceType":"Patient"}', expression)
            for expression in ("now()", "today()", "timeOfDay()")
        ]
    finally:
        fhir4ds.set_evaluation_request(con, None)


def test_pre_epoch_evaluation_request_fallback() -> None:
    con = _fallback_connection()
    try:
        assert _pre_epoch_instant_answers(con) == [
            "1969-12-31T23:59:59+00:00",
            "1969-12-31",
            "23:59:59.000",
        ]
    finally:
        con.close()


def test_pre_epoch_evaluation_request_native() -> None:
    con = _native_connection()
    try:
        assert _pre_epoch_instant_answers(con) == [
            "1969-12-31T23:59:59+00:00",
            "1969-12-31",
            "23:59:59.000",
        ]
    finally:
        con.close()
