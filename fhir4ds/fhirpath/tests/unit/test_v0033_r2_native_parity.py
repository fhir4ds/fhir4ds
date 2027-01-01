"""v0.0.33 evolution FIX round 2, native FHIRPath engine (Engineer R1).

The native halves of the round-1 Python fixes, each pinned on the three
surfaces (``core`` = strict ``fhir4ds.fhirpath.evaluate``, ``python_only`` UDF,
``cpp_only`` UDF), as ``test_v0033_d02_python_engine_parity.py`` does:

* QA-D02-002: FHIR R4 §2.9.1.6 — for ``~`` a datatype ignores ``id``, a Coding is
  its ``system`` + ``code``, two CodeableConcepts are a non-empty intersection of
  equivalent codings. ``=`` is unchanged.
* QA-D02-005: §5.5.4 a String converts to a Date "using the format YYYY-MM-DD";
  a DateTime-shaped String is not truncated (a DateTime VALUE still is).
* QA-D01-005: §6.6.5 ``div`` is an Integer for Decimal operands (``5.5 div 0.7 // 7``);
  §4.4.1 an empty argument gives an empty result (``@2014.toDate({})``).
* QA-D01-003: §6.3.3 ``as`` returns the value for the type "or a subclass thereof";
  R4 primitives derive from Element, so ``id as Element`` is ``id``.
* QA-D22-010 (UCUM): ``a`` = 365.25 d and ``mo`` = a/12, the UCUM definitions.
* ``fhirpath_is_valid``: ``'ab'.round({})`` and ``(1|2) + {}`` are invalid (§4.5 and
  the official corpus: a String input to a String/number function is
  ``invalid="semantic"``; a multi-item operand is an error whatever the other
  operand holds).

The bundled binaries are rebuilt by the orchestrator, not here: every case the
old binary gets wrong carries a STRICT xfail on the native surface, so it is
red today and turns red again the day a rebuilt engine regresses.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import json

import duckdb
import pytest

from fhir4ds.fhirpath import evaluate
from fhir4ds.fhirpath.duckdb import register_fhirpath

SURFACES = ["core", "python_only", "cpp_only"]

_PATIENT = {
    "resourceType": "Patient",
    "id": "p",
    "active": True,
    "dt": "2015-02-04T10:30",
    "c1": {"system": "http://x", "code": "A", "display": "Alpha", "version": "1",
           "userSelected": True, "id": "i1"},
    "c2": {"system": "http://x", "code": "A", "display": "ALPHA!", "version": "2",
           "userSelected": False, "id": "i2"},
    "c3": {"system": "http://x", "code": "B", "id": "i1"},
    "c4": {"system": "http://y", "code": "A"},
    "c6": {"system": "http://x"},
    "cc1": {"coding": [{"system": "http://x", "code": "A"}, {"system": "http://y", "code": "B"}],
            "text": "t"},
    "cc2": {"coding": [{"system": "http://y", "code": "B", "version": "9"}], "id": "z"},
    "cc3": {"coding": [{"system": "http://y", "code": "C"}], "text": "t"},
    "cc4": {"coding": [], "text": "t"},
    "e1": {"id": "i1", "a": 1},
    "e2": {"id": "i2", "a": 1},
    "e3": {"id": "i1", "a": 2},
}

# (expression, expected) — [] is the empty collection.
EQUIVALENCE_CASES: list[tuple[str, object]] = [
    ("c1 ~ c2", True),  # system + code; display, version, userSelected, id ignored
    ("c1 ~ c3", False),  # different code
    ("c1 ~ c4", False),  # different system
    ("c1 ~ c6", False),  # a missing code on one side
    ("c1 = c2", False),  # §2.9.1.6 changes `~` only
    ("c1 !~ c3", True),
    ("cc1 ~ cc2", True),  # non-empty intersection {B}
    ("cc2 ~ cc1", True),
    ("cc1 ~ cc3", False),
    ("cc1 ~ cc4", False),  # empty coding list: no intersection
    ("cc4 ~ cc4", False),
    ("cc1 = cc2", False),
    ("e1 ~ e2", True),  # complex type: `id` is ignored
    ("e1 = e2", False),
    ("e1 ~ e3", False),
    ("(c1|cc1|e1) ~ (cc2|c2|e2)", True),
]

CONVERSION_CASES: list[tuple[str, object]] = [
    # QA-D02-005 — §5.5.4
    ("'2015-02-04T10:30'.toDate()", []),
    ("'2015-02-04T10'.toDate()", []),
    ("'2015-02-04T'.toDate()", []),
    ("'2015-02-04T10:30:00.000Z'.convertsToDate()", False),
    ("'2015-02-04\\n'.toDate()", []),
    ("'2015-13-04'.toDate()", []),
    ("'2015-02-04'.toDate()", "2015-02-04"),
    ("'2015-02'.toDate()", "2015-02"),
    ("'2015'.toDate()", "2015"),
    ("@2015-02-04T10:30:00.000Z.toDate()", "2015-02-04"),  # a DateTime VALUE truncates
    ("dt.toDate()", []),
    # QA-D01-005 — §6.6.5 / §6.6.6
    ("5.5 div 0.7", 7),
    ("(5.5 div 0.7).type().name", "Integer"),
    ("(5.5 div 0.7) * 3", 21),
    ("(-5.5) div 0.7", -7),
    ("7 div 2", 3),
    ("(7 div 2).type().name", "Integer"),
    ("5.5 mod 0.7", Decimal("0.6")),
    ("(5.5 mod 0.7).type().name", "Decimal"),
    ("5 div 0", []),
    # QA-D01-005 — §4.4.1 an empty argument gives an empty result
    ("@2014.toDate({})", []),
    ("@2014.toDateTime({})", []),
    ("@2014.convertsToDate({})", []),
    ("@2014.toDate(@2015)", "2014"),
    ("'2015-02-04'.toDateTime({})", []),
    ("1.round({})", []),
    ("1 + {}", []),
]

TYPE_CASES: list[tuple[str, object]] = [
    ("id as Element", "p"),
    ("active as Element", True),
    ("id as FHIR.Element", "p"),
    ("id.ofType(Element)", "p"),
    ("id.is(Element)", True),
    ("id as string", []),  # a primitive specifier stays exact
    ("id as id", "p"),
    ("id as uri", []),
]

UCUM_CASES: list[tuple[str, object]] = [
    ("1 'a' = 365.25 days", True),
    ("1 'a' = 365.2425 days", False),
    ("1 'a' ~ 365.25 days", True),
    ("1 'mo' = 30.4375 days", True),
    ("1 'a' = 12 'mo'", True),
    ("1 'a' = 365 days", False),
    ("1 'a' = 1 year", []),  # official testEquality36: not comparable
    ("1 year ~ 1 'a'", True),  # official testEquivalent24
    ("1 month ~ 1 'mo'", True),  # official testEquivalent26
]

VALIDITY_CASES: list[tuple[str, bool]] = [
    ("'ab'.round({})", False),
    ("'ab'.round(2)", False),
    ("(1|2) + {}", False),
    ("{} + (1|2)", False),
    ("(1|2) - {}", False),
    ("(1|2) + 2", False),
    ("1 + {}", True),  # §4.4.1
    ("1.round({})", True),
    ("(1|2) = {}", True),  # comparisons keep their empty propagation
    # The native engine is the right side: the official corpus marks a non-String
    # input to a String function `invalid="semantic"` (testStartsWithNonString1).
    ("1.encode('hex')", False),
    ("6.decode('hex')", False),
]

# The cases the bundled (pre-rebuild) binary gets wrong on the native surface.
NATIVE_PENDING = {
    "c1 ~ c2", "cc1 ~ cc2", "cc2 ~ cc1", "cc4 ~ cc4", "e1 ~ e2",
    "(c1|cc1|e1) ~ (cc2|c2|e2)",
    "'2015-02-04T10:30'.toDate()", "'2015-02-04T10'.toDate()", "'2015-02-04T'.toDate()",
    "'2015-02-04T10:30:00.000Z'.convertsToDate()", "dt.toDate()",
    "(5.5 div 0.7).type().name",
    "@2014.toDate({})", "@2014.toDateTime({})", "@2014.convertsToDate({})",
    "id as Element", "active as Element", "id as FHIR.Element",
    "1 'a' = 365.25 days", "1 'a' = 365.2425 days", "1 'mo' = 30.4375 days",
    "'ab'.round({})", "(1|2) + {}", "{} + (1|2)", "(1|2) - {}",
    "1.encode('hex')", "6.decode('hex')",
}
# The Python engine is the side to move (NEEDS_CONTEXT, Engineer G): its UCUM
# table still carries the mean-tropical year (`nodes.py`, 31556952 s) and its
# encode/decode return empty for a non-String input without signalling. The
# `core` surface is that engine too.
PYTHON_PENDING = {"1 'a' = 365.25 days", "1 'a' = 365.2425 days", "1 'mo' = 30.4375 days",
                  "1.encode('hex')", "6.decode('hex')"}
NATIVE_PENDING_XFAIL = pytest.mark.xfail(strict=True, reason="native half pending rebuild (round 2)")
PYTHON_PENDING_XFAIL = pytest.mark.xfail(strict=True, reason="Python engine pending (NEEDS_CONTEXT)")


def _params(cases: list[tuple[str, object]], surfaces: list[str]) -> list[object]:
    params = []
    for expression, _ in cases:
        for surface in surfaces:
            marks = ()
            if surface == "cpp_only" and expression in NATIVE_PENDING:
                marks = (NATIVE_PENDING_XFAIL,)
            elif surface in ("python_only", "core") and expression in PYTHON_PENDING:
                marks = (PYTHON_PENDING_XFAIL,)
            params.append(pytest.param(surface, expression, id=f"{expression}-{surface}", marks=marks))
    return params


def _core(resource: dict, expression: str) -> list[object]:
    result = evaluate(json.loads(json.dumps(resource)), expression, options={"strict_mode": True})
    return [_item(item) for item in result]


def _udf(con: duckdb.DuckDBPyConnection, resource: dict, expression: str) -> list[object]:
    row = con.execute("SELECT fhirpath_json(?::JSON, ?)", [json.dumps(resource), expression]).fetchone()
    if row is None or row[0] is None:
        return []
    return [_item(item) for item in json.loads(row[0], parse_float=Decimal, parse_int=Decimal)]


def _item(item: object) -> object:
    if isinstance(item, dict) and set(item) == {"name", "namespace"}:
        return item["name"]
    if isinstance(item, Decimal):
        return int(item) if item == item.to_integral_value() else item
    return item


class _Surface:
    """One evaluating surface: `run(resource, expression) -> list`; `connection` is the
    DuckDB connection behind a UDF surface (None for `core`)."""

    def __init__(self, run, connection):
        self.run = run
        self.connection = connection


@contextmanager
def _connection(surface: str, monkeypatch: pytest.MonkeyPatch):
    if surface == "core":
        yield _Surface(_core, None)
        return
    if surface == "python_only":
        monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
        expected = False
    else:
        expected = True
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is expected
    try:
        yield _Surface(lambda resource, expression: _udf(con, resource, expression), con)
    finally:
        con.close()


def _assert_expression(surface: str, monkeypatch: pytest.MonkeyPatch, expression: str,
                       expected: object) -> None:
    with _connection(surface, monkeypatch) as run:
        actual = run.run(_PATIENT, expression)
    if not isinstance(expected, list):
        expected = [expected]
    assert actual == expected, (expression, actual, expected)


def _assert_valid(surface: str, monkeypatch: pytest.MonkeyPatch, expression: str,
                  expected: bool) -> None:
    with _connection(surface, monkeypatch) as run:
        assert run.connection is not None
        assert run.connection.execute("SELECT fhirpath_is_valid(?)", [expression]).fetchone()[0] is expected


@pytest.mark.parametrize(("surface", "expression"), _params(EQUIVALENCE_CASES, SURFACES))
def test_fhir_r4_2916_equivalence_native(surface, expression, monkeypatch):
    _assert_expression(surface, monkeypatch, expression, dict(EQUIVALENCE_CASES)[expression])


@pytest.mark.parametrize(("surface", "expression"), _params(CONVERSION_CASES, SURFACES))
def test_conversion_and_math_native(surface, expression, monkeypatch):
    _assert_expression(surface, monkeypatch, expression, dict(CONVERSION_CASES)[expression])


@pytest.mark.parametrize(("surface", "expression"), _params(TYPE_CASES, SURFACES))
def test_as_element_native(surface, expression, monkeypatch):
    _assert_expression(surface, monkeypatch, expression, dict(TYPE_CASES)[expression])


@pytest.mark.parametrize(("surface", "expression"), _params(UCUM_CASES, SURFACES))
def test_ucum_year_and_month_are_365_25_days(surface, expression, monkeypatch):
    _assert_expression(surface, monkeypatch, expression, dict(UCUM_CASES)[expression])


# `fhirpath_is_valid` exists only as a UDF: no `core` surface.
@pytest.mark.parametrize(("surface", "expression"), _params(VALIDITY_CASES, SURFACES[1:]))
def test_is_valid_agrees_across_engines(surface, expression, monkeypatch):
    _assert_valid(surface, monkeypatch, expression, dict(VALIDITY_CASES)[expression])


def test_every_pending_entry_names_a_real_case() -> None:
    """A typo in a pending set would silently xfail nothing; a stale entry would hide a case."""
    expressions = {case[0] for case in EQUIVALENCE_CASES + CONVERSION_CASES + TYPE_CASES
                   + UCUM_CASES + VALIDITY_CASES}
    assert NATIVE_PENDING <= expressions
    assert PYTHON_PENDING <= expressions
