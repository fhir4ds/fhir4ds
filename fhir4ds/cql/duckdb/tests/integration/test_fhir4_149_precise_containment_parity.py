"""FHIR4-149 - the precise containment family answers alike on every engine.

``intervalContainsPrecise`` / ``intervalIncludesPrecise`` /
``intervalIncludedInPrecise`` are compared on three surfaces:

* ``py``    - Python supplements only (the desktop authority today)
* ``desk``  - ``fhir4ds.register()`` (native + Python supplements)
* ``cpp``   - the C++ extension alone (the browser / WASM surface)

Spec: CQL 1.5.3 (HL7 CQL STU4, May 2019), Appendix B
https://cql.hl7.org/2019May/09-b-cqlreference.html

* Contains / Includes (interval overload) are defined through the starting
  and ending points, so a closed boundary point is contained and
  self-inclusion is ``true``.
* Integer and Decimal point types compare numerically (Developer's Guide,
  implicit conversions).
* Date and time comparisons respect the timezone offset at hour-or-finer
  precision; an offset-less operand takes the evaluation-request offset
  (ToDateTime / DateTime() / After).

An interval argument is its CQL JSON; a point argument to the Contains form
is VARCHAR (the UDF signature). Every call carries an explicit precision,
which is the only spelling the translator emits.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

import fhir4ds
from fhir4ds import evaluation as evaluation_module

from fhir4ds.cql.duckdb.tests.integration.test_interval_part2_parity import (
    _cpp_connection,
    _python_only_connection,
)
from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import (
    no_python_connection,
)

pytestmark = pytest.mark.integration

SURFACES = ["py", "desk", "cpp"]


#: The translator's encoding of a typed-null interval bound.
_NULL = "__null__"


def _iv(low, high, low_closed: bool = True, high_closed: bool = True) -> str:
    return json.dumps(
        {
            "low": low,
            "high": high,
            "lowClosed": low_closed,
            "highClosed": high_closed,
        }
    )


def _q(value, unit: str) -> dict:
    return {"value": value, "unit": unit}


@contextmanager
def _surface(name: str) -> Iterator[duckdb.DuckDBPyConnection]:
    if name == "py":
        con = _python_only_connection()
        try:
            yield con
        finally:
            con.close()
    elif name == "desk":
        con = _cpp_connection()
        try:
            yield con
        finally:
            con.close()
    else:
        with no_python_connection() as con:
            yield con


def _run(con, fn: str, args: list, precision: str) -> object:
    params = list(args) + [precision]
    marks = ", ".join(["?"] * len(params))
    return con.execute(f"SELECT {fn}({marks})", params).fetchone()[0]


_G1, _G2 = _q(1, "g"), _q(2, "g")
_G_UNIT = _iv(_G1, _G1)
_G_SPAN = _iv(_G1, _G2)

# (case id, args, precision, expected)
CONTAINS = [
    # B - Quantity bounds keep their Quantity shape
    ("B3", [_G_SPAN, json.dumps(_G1)], "year", True),
    ("B5", [_G_SPAN, json.dumps(_q(3, "g"))], "year", False),
    ("B6", [_iv(_G1, _G2, False, True), json.dumps(_G1)], "year", False),
    # C - Integer and Decimal points compare numerically
    ("C1", [_iv(1, 2), "1.5"], "year", True),
    ("C2", [_iv(1, 3), "3.0"], "millisecond", True),
    ("C3", [_iv(1.0, 2.0), "1"], "millisecond", True),
    ("C4", [_iv(1, 2), "2.5"], "millisecond", False),
    # A - timezone offsets at hour-or-finer precision
    (
        "A1",
        [_iv("2024-01-01T01:00+01:00", "2024-01-01T02:00+01:00"), "2024-01-01T00:00Z"],
        "hour",
        True,
    ),
    (
        "A2",
        [_iv("2024-01-01T00:00Z", "2024-01-01T01:00Z"), "2024-01-01T03:00+01:00"],
        "hour",
        False,
    ),
    (
        "A2b",
        [_iv("2024-01-01T00:00Z", "2024-01-01T01:00Z"), "2024-01-01T02:00+01:00"],
        "hour",
        True,
    ),
    (
        "A3",
        [_iv("2024-01-02T00:00+01:00", "2024-01-02T23:00+01:00"), "2024-01-01T23:00Z"],
        "day",
        False,
    ),
    (
        "A4",
        [_iv("2024-01-02T00:00+01:00", "2024-01-02T23:00+01:00"), "2024-01-01T23:00Z"],
        "hour",
        True,
    ),
    (
        "A6",
        [_iv("2023-12-31T19:00-05:00", "2023-12-31T20:00-05:00"), "2024-01-01T00:30Z"],
        "minute",
        True,
    ),
    (
        "A7",
        [_iv("2023-12-31T19:00-05:00", "2023-12-31T20:00-05:00"), "2023-12-31T00:30-05:00"],
        "minute",
        False,
    ),
]

INCLUDES = [
    ("B1", [_G_SPAN, _G_UNIT], "year", True),
    ("B4", [_G_SPAN, _iv(_q(1000, "mg"), _q(1.5, "g"))], "year", True),
    ("C5", [_iv(1, 3), _iv(1.5, 2.5)], "millisecond", True),
    (
        "A5",
        [
            _iv("2024-01-01T00:00Z", "2024-01-02T00:00Z"),
            _iv("2024-01-01T01:00+01:00", "2024-01-01T23:00+01:00"),
        ],
        "hour",
        True,
    ),
    # V - both bounds are equal at their shared precision with unknown finer
    # components, so the answer is UNKNOWN on every engine
    ("V2", [_iv("T08:00:00", "T09:30:00"), _iv("T09:30:00", "T09:30:00")], "millisecond", None),
    ("V4", [_iv("2024-01-01", "2024-12-31"), _iv("2024-01-06", "2024-12-31")], "hour", None),
    # V - a definitely-false bound decides; FALSE AND UNKNOWN is FALSE
    ("V1c", [_iv("T08:00:00", "T09:30:00"), _iv("T09:30:00", "T10:30:00")], "millisecond", False),
    ("V1d", [_iv("T08:00:00", "T09:30:00"), _iv("T09:30:00.500", "T10:30:00")], "millisecond", False),
    ("V4c", [_iv("2024-01-01", "2024-12-31"), _iv("2024-01-06", "2027-12-31")], "hour", False),
    ("V4d", [_iv("2024-01-01", "2024-12-31"), _iv("2025-01-06", "2024-12-31")], "hour", False),
    ("V6", [_iv("T00", "T12"), _iv("T01", "T11")], "hour", True),
]

INCLUDED_IN = [
    ("B2", [_G_UNIT, _G_SPAN], "year", True),
    ("C6", [_iv(1.5, 2.5), _iv(1, 3)], "millisecond", True),
    (
        "V1",
        [_iv("T09:30:00", "T09:30:00"), _iv("T08:00:00", "T09:30:00")],
        "millisecond",
        None,
    ),
    ("V3", [_iv("2024-01-06", "2024-12-31"), _iv("2024-01-01", "2024-12-31")], "hour", None),
    # An OPEN null bound of the OUTER interval is an unknown boundary
    # (FHIR4-42), so including the inner interval's typed-null extremum is
    # unknown too - on every precision, and symmetrically.
    # Argument order is (inner, outer) here.
    ("N1", [_iv(_NULL, _NULL), _iv(_NULL, _NULL, True, False)], "day", None),
    ("N2", [_iv(_NULL, _NULL), _iv(_NULL, _NULL, False, True)], "day", None),
    ("N3", [_iv(_NULL, _NULL), _iv(_NULL, _NULL, False, False)], "day", None),
    # A CLOSED null outer bound is the point-type extremum: it includes itself.
    ("N4", [_iv(_NULL, _NULL), _iv(_NULL, _NULL)], "day", True),
    # The unknown side must not hide a definitely-false other side.
    ("N5", [_iv(_NULL, _NULL), _iv(_NULL, "2024-01-01", False, True)], "day", False),
    ("N6", [_iv(_NULL, _NULL), _iv("2024-01-01", _NULL, True, False)], "day", False),
]

# The precise predicates must agree with the plain ones on an open-null container:
# that agreement is the whole content of the FHIR4-42 doctrine.
OPEN_NULL_CONTAINERS = [
    _iv(_NULL, _NULL, True, False),
    _iv(_NULL, _NULL, False, True),
    _iv(_NULL, _NULL, False, False),
    _iv(_NULL, "2024-06-15", False, True),
    _iv("2024-01-15", _NULL, True, False),
]

# Only unknown pairs: the result stays SQL NULL
ALL_UNKNOWN = [
    (
        "V5",
        "intervalIncludesPrecise",
        [_iv("2024-01-01", "2024-01-01T12"), _iv("2024-01-01", "2024-01-01T12")],
        "minute",
    ),
]


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    "fn,rows",
    [
        ("intervalContainsPrecise", CONTAINS),
        ("intervalIncludesPrecise", INCLUDES),
        ("intervalIncludedInPrecise", INCLUDED_IN),
    ],
)
def test_precise_containment_answers_alike(surface, fn, rows):
    with _surface(surface) as con:
        for case_id, args, precision, expected in rows:
            got = _run(con, fn, args, precision)
            assert got == expected, (
                f"[{surface}] {case_id} {fn}({args}, {precision}): "
                f"{got!r} != {expected!r}"
            )


@pytest.mark.parametrize("surface", SURFACES)
def test_only_unknown_pairs_stay_null(surface):
    with _surface(surface) as con:
        for case_id, fn, args, precision in ALL_UNKNOWN:
            got = _run(con, fn, args, precision)
            assert got is None, f"[{surface}] {case_id}: {got!r} is not NULL"


@pytest.mark.parametrize("surface", SURFACES)
def test_open_null_container_agrees_with_the_plain_predicates(surface):
    """The precise predicates inherit the FHIR4-42 open-null-bound rule.

    Before FHIR4-149 the Python ``intervalIncludesPrecise`` treated a typed-null
    inner bound as vacuously included whenever the outer bound was null - open
    or closed - and answered TRUE where the plain predicate answers NULL.
    """
    with _surface(surface) as con:
        for outer in OPEN_NULL_CONTAINERS:
            for inner in (_iv(_NULL, _NULL), _iv("2024-02-01", "2024-03-01")):
                plain = con.execute("SELECT intervalIncludes(?, ?)", [outer, inner]).fetchone()[0]
                precise = _run(con, "intervalIncludesPrecise", [outer, inner], "day")
                back = _run(con, "intervalIncludedInPrecise", [inner, outer], "day")
                # Never a definite TRUE through an unknown boundary; FALSE is
                # legitimate when the other side is definitely false.
                assert precise is not True, f"[{surface}] {outer} includes {inner}: {precise!r}"
                assert precise == back, f"[{surface}] {outer} / {inner}: {precise!r} != {back!r}"
                assert plain is None, f"[{surface}] plain predicate moved: {plain!r}"


@pytest.mark.parametrize("surface", ["desk", "cpp"])
def test_assumed_request_offset_is_utc_unless_a_request_sets_one(surface):
    """Both engines assume the SAME evaluation-request offset for offset-less operands.

    Since FHIR4-167 the evaluation request is explicit and the default evaluation
    is UTC: nothing in ``fhir4ds/cql`` reads the host clock for the offset, so the
    answer is ``0.0`` on any host, whatever its local zone.  A request that names
    an offset moves both engines to that offset.  Probed through
    ``cqlTimezoneOffset``, which exposes the assumed offset for an offset-less
    DateTime.
    """
    previous = evaluation_module.current_evaluation_request()
    try:
        with _surface(surface) as con:
            got = con.execute(
                "SELECT cqlTimezoneOffset('2024-01-01T10:00:00')"
            ).fetchone()[0]
            assert got == 0.0, f"[{surface}] default offset {got!r} is not UTC"
            fhir4ds.set_evaluation_request(con, None, offset_minutes=-300)
            got = con.execute(
                "SELECT cqlTimezoneOffset('2024-01-01T10:00:00')"
            ).fetchone()[0]
            assert got == -5.0, f"[{surface}] request offset {got!r} != -5.0"
            # The native request state is process-wide too: put it back before
            # the connection goes away.
            fhir4ds.set_evaluation_request(con, None, offset_minutes=previous.offset_minutes)
    finally:
        evaluation_module.set_evaluation_request(previous)
