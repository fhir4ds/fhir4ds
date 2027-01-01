"""v0.0.33 Domain 1/2 remediation, Python FHIRPath engine (QA-D02-001/002/003/005/007,
QA-D01-003/005/006).

Each case runs on three surfaces and must answer the same:

* ``core`` — ``fhir4ds.fhirpath.evaluate`` in strict mode (the R4 gate path, no model);
* ``python_only`` — the Python UDF fallback (``register_fhirpath`` returns ``False``);
* ``cpp_only`` — the native extension alone.

Rules, each pinned by its spec text (FHIRPath N1 unless stated):

* QA-D02-001: §5.5.7 converts with the UCUM factors, exactly: ``[lb_av]`` = 0.45359237 kg.
  The Python engine rounded up to a whole unit from a 6-digit table.
* QA-D02-003: §6.1.1 "Attempting to operate on quantities with invalid units will result
  in empty ({ })", whichever side the invalid unit is on.
* QA-D02-002: FHIR R4 §2.9.1.6 — for ``~`` a complex type ignores ``id``; a Coding is
  its ``system`` and ``code``; two CodeableConcepts are equivalent on a non-empty
  intersection of their codings. ``=`` is unchanged (the section is about ``~`` only).
* QA-D02-005: §5.5.4 a String converts to a Date "using the format YYYY-MM-DD".
* QA-D01-006: §8.1 Whitespace is tab, LF, CR and space.
* QA-D02-007: ``$this`` outside a criteria is the implicit context (the engine's
  ``AnyAtRoot`` convention and both UDF surfaces), never a bare ``KeyError``.
* QA-D01-003: §5.2.2/§6.3.1 — a datatype specifier keeps the subclass rule, a primitive
  specifier stays exact (official ``Patient.gender.ofType(string)`` is empty); the R4
  element tables decide a datatype, not the JSON shape.
* QA-D01-005: §4.4.2 an empty argument gives an empty result; §6.6.5 ``div`` of two
  Decimals is an Integer (``5.5 div 0.7 // 7``).
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import json

import duckdb
import pytest

from fhir4ds.fhirpath import evaluate
from fhir4ds.fhirpath.duckdb import register_fhirpath
from fhir4ds.fhirpath.engine import nodes

SURFACES = ["core", "python_only", "cpp_only"]
# The native half of QA-D02-002 is not written yet (round 2): it must FAIL
# today, and the strict xfail turns red the day it lands.
_PATIENT = {
    "resourceType": "Patient",
    "id": "p",
    "active": True,
    "gender": "male",
    "birthDate": "1990-06-15",
    "maritalStatus": {"text": "M"},
    "name": [
        {"use": "official", "family": "Doe", "given": ["John", "Q"], "prefix": ["Mr."]},
        {"family": "Smith", "given": ["Jane"]},
    ],
    "c1": {"system": "http://x", "code": "A", "display": "Alpha", "version": "1",
           "userSelected": True, "id": "i1"},
    "c2": {"system": "http://x", "code": "A", "display": "ALPHA!", "version": "2",
           "userSelected": False, "id": "i2"},
    "c3": {"system": "http://x", "code": "B", "id": "i1"},
    "c4": {"system": "http://y", "code": "A"},
    "c5": {"system": "http://x", "code": "A"},
    "cc1": {"coding": [{"system": "http://x", "code": "A"}, {"system": "http://y", "code": "B"}],
            "text": "t"},
    "cc2": {"coding": [{"system": "http://y", "code": "B", "version": "9"}]},
    "cc3": {"coding": [{"system": "http://y", "code": "C"}], "text": "t"},
    "cc4": {"text": "t"},
    "e1": {"id": "i1", "a": 1},
    "e2": {"id": "i2", "a": 1},
    "e3": {"id": "i1", "a": 2},
}
_CONDITION = {"resourceType": "Condition", "id": "c", "severity": {"text": "s"},
              "category": [{"text": "c"}]}
_MEDICATION_REQUEST = {
    "resourceType": "MedicationRequest", "id": "m", "status": "active", "intent": "order",
    "dosageInstruction": [{"doseAndRate": [{"doseQuantity": {"value": 1, "unit": "mg"}}]}],
}
_RESOURCES = {"P": _PATIENT, "C": _CONDITION, "M": _MEDICATION_REQUEST}


def _quantity(value: str, unit: str) -> dict[str, object]:
    return {"value": Decimal(value), "unit": unit}


# (resource key, expression, expected) — [] is the empty collection; otherwise a
# True/False, an int, a str, or a quantity dict.
CASES: list[tuple[str, str, object]] = [
    # QA-D02-001 — exact UCUM mass factors
    ("P", "(1 '[lb_av]').toQuantity('kg')", _quantity("0.45359237", "kg")),
    ("P", "(185 '[lb_av]').toQuantity('kg')", _quantity("83.91458845", "kg")),
    ("P", "(0.1 '[lb_av]').toQuantity('kg')", _quantity("0.045359237", "kg")),
    ("P", "(1 '[lb_av]').toQuantity('g')", _quantity("453.59237", "g")),
    ("P", "(1 '[lb_av]').toQuantity('mg')", _quantity("453592.37", "mg")),
    ("P", "(1 '[oz_av]').toQuantity('kg')", _quantity("0.028349523", "kg")),
    ("P", "(1 '[oz_av]').toQuantity('g')", _quantity("28.349523", "g")),
    ("P", "(0.028349523 'kg').toQuantity('[oz_av]')", _quantity("1", "[oz_av]")),
    ("P", "(1 '[in_i]').toQuantity('cm')", _quantity("2.54", "cm")),
    ("P", "(1 '[in_i]').toQuantity('m')", _quantity("0.0254", "m")),
    ("P", "(1 '[lb_av]').toQuantity('cm')", []),  # different dimension
    ("P", "(1 '[lb_av]').convertsToQuantity('kg')", True),
    ("P", "(1 '[lb_av]').convertsToQuantity('cm')", False),
    ("P", "2 '[lb_av]' > 0.91 'kg'", False),  # 2 lb = 0.907 kg
    ("P", "2 '[lb_av]' < 0.91 'kg'", True),
    ("P", "2 '[lb_av]' = 0.90718474 'kg'", True),
    ("P", "2 '[lb_av]' ~ 0.91 'kg'", True),
    ("P", "185 '[lb_av]' = 83.91458845 'kg'", True),
    ("P", "185 '[lb_av]' > 83.9 'kg'", True),
    # QA-D02-003 — invalid unit, either side
    ("P", "1 'x' = 1 year", []),
    ("P", "1 'x' != 1 year", []),
    ("P", "1 year = 1 'x'", []),
    ("P", "1 'x' = 1 day", []),
    ("P", "1 'x' = 1 second", []),
    ("P", "1 day = 1 'x'", []),
    ("P", "1 'x' ~ 1 year", False),  # official testEquivalent28
    ("P", "1 'x' = 1 'x'", True),
    ("P", "1 'wk' = 1 week", True),
    ("P", "1 month = 30 days", True),
    ("P", "1 year = 12 months", True),
    ("P", "1 'a' = 1 year", []),  # official testStringQuantityYearLiteralToQuantity
    # QA-D02-005 — §5.5.4
    ("P", "'2015-02-04T10:30'.toDate()", []),
    ("P", "'2015-02-04T10'.toDate()", []),
    ("P", "'2015-02-04T10:30:00.000Z'.convertsToDate()", False),
    ("P", "'2015-02-04\\n'.toDate()", []),
    ("P", "'2015-02-04T10:30\\n'.convertsToDateTime()", False),
    ("P", "'2015-02-04'.toDate()", "2015-02-04"),
    ("P", "'2015-02'.toDate()", "2015-02"),
    ("P", "'2015'.toDate()", "2015"),
    ("P", "'2015-02-04T10:30:00.000Z'.toDate()", []),
    ("P", "@2015-02-04T10:30:00.000Z.toDate()", "2015-02-04"),  # a DateTime VALUE truncates
    ("P", "'2015-02-04T10:30'.toDateTime()", "2015-02-04T10:30"),
    ("P", "'2015-02-04'.toDateTime()", "2015-02-04T"),
    ("P", "'10:30'.toTime()", "10:30"),
    ("P", "'10:30:00.000Z'.convertsToTime()", False),
    # QA-D01-006 — §8.1 whitespace
    ("P", "'\\u00a0a\\u3000'.trim()", "\u00a0a\u3000"),
    ("P", "'\\u2028a\\u0085'.trim()", "\u2028a\u0085"),
    ("P", "'\\u000ba\\u000c'.trim()", "\u000ba\u000c"),
    ("P", "'\\t a\\r\\n'.trim()", "a"),
    ("P", "'  a  '.trim()", "a"),
    # QA-D02-007 — $this outside a criteria
    ("P", "$this.id", "p"),
    ("P", "$this is Patient", True),
    ("P", "(1|2).select($this).count()", 2),
    ("P", "name.given.where($this = 'John').count()", 1),
    # QA-D01-005 — §4.4.2 empty argument; §6.6.5 div
    ("P", "('A'|'B').join('-')", "A-B"),
    ("P", "{}.join()", []),
    ("P", "(3.0 div 2).type().name", "Integer"),
    ("P", "(5.5 div 0.7)", 7),
    ("P", "(5.5 div 0.7).type().name", "Integer"),
    ("P", "(3.0 div 2)", 1),
    ("P", "@2014.toDate({})", []),
    ("P", "1.precision()", []),
]

# QA-D02-002 — FHIR R4 §2.9.1.6 (`~` only)
EQUIVALENCE_CASES: list[tuple[str, str, object]] = [
    ("P", "c1 ~ c2", True),  # system + code; display, version, userSelected, id ignored
    ("P", "c1 ~ c5", True),
    ("P", "c1 ~ c3", False),  # different code
    ("P", "c1 ~ c4", False),  # different system
    ("P", "c1 = c2", False),  # §2.9.1.6 changes `~` only
    ("P", "c1 !~ c3", True),
    ("P", "cc1 ~ cc2", True),  # non-empty intersection {B}
    ("P", "cc2 ~ cc1", True),
    ("P", "cc1 ~ cc3", False),
    ("P", "cc1 ~ cc4", False),  # no codings: empty intersection
    # a text-only object is not recognised as a CodeableConcept by its
    # element names, so it keeps the generic rule (every child equal).
    ("P", "cc4 ~ cc4", True),
    ("P", "cc1 = cc2", False),
    ("P", "e1 ~ e2", True),  # complex type: `id` is ignored
    ("P", "e1 = e2", False),
    ("P", "e1 ~ e3", False),
    ("P", "name[0] ~ name[0]", True),
    ("P", "(c1|cc1|e1) ~ (cc2|c5|e2)", True),
]

# QA-D01-003 — the R4 model decides the datatype (Engineer A's native pins)
TYPE_CASES: list[tuple[str, str, object]] = [
    ("P", "(id|active|birthDate).ofType(Element).count()", 3),
    ("P", "name.given.ofType(Element).count()", 3),
    ("P", "id.ofType(Element)", "p"),
    ("P", "id.ofType(FHIR.Element)", "p"),
    ("P", "id.as(Element)", "p"),
    ("P", "id.ofType(FHIR.string)", []),  # a primitive specifier stays exact
    ("P", "id.ofType(id)", "p"),
    ("P", "gender.ofType(string)", []),  # official testFHIRPathOfTypeFunction analogue
    ("P", "gender.ofType(code)", "male"),
    ("C", "severity.type().name", "CodeableConcept"),
    ("C", "severity is CodeableConcept", True),
    ("C", "severity.ofType(CodeableConcept).count()", 1),
    ("C", "severity.ofType(Element).count()", 1),
    ("C", "category.type().name", "CodeableConcept"),
    ("M", "dosageInstruction.doseAndRate.doseQuantity.ofType(Quantity).count()", 1),
    ("M", "dosageInstruction.doseAndRate.doseQuantity.type().name", "Quantity"),
    ("P", "maritalStatus.type().name", "CodeableConcept"),
    ("P", "id.type().name", "id"),
    ("P", "birthDate.type().name", "date"),
    ("P", "name.ofType(HumanName).count()", 2),
    ("P", "name[0].type().name", "HumanName"),
]


def _core(resource: dict, expression: str) -> list[object]:
    data = json.loads(json.dumps(resource))
    result = evaluate(data, expression, options={"strict_mode": True})
    return [_core_item(item) for item in result]


def _core_item(item: object) -> object:
    if isinstance(item, nodes.FP_Quantity):
        unit = item.unit[1:-1] if item.unit.startswith("'") and item.unit.endswith("'") else item.unit
        return {"value": Decimal(str(item.value)), "unit": unit}
    if isinstance(item, bool):
        return item
    if isinstance(item, Decimal):
        return int(item) if item == item.to_integral_value() else item
    if isinstance(item, int):
        return item
    return str(item)


def _udf(con: duckdb.DuckDBPyConnection, resource: dict, expression: str) -> list[object]:
    row = con.execute(
        "SELECT fhirpath_json(?::JSON, ?)", [json.dumps(resource), expression]
    ).fetchone()
    if row is None or row[0] is None:
        return []
    return [_udf_item(item) for item in json.loads(row[0], parse_float=Decimal, parse_int=Decimal)]


def _udf_item(item: object) -> object:
    if isinstance(item, dict):
        if set(item) == {"value", "unit"}:
            return {"value": Decimal(item["value"]), "unit": item["unit"]}
        if set(item) == {"name", "namespace"}:
            return item["name"]
        raise AssertionError(f"unexpected object result {item!r}")
    return item


@contextmanager
def _surface(name: str, monkeypatch: pytest.MonkeyPatch):
    if name == "core":
        yield _core
        return
    if name == "python_only":
        monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
        expected = False
    else:
        expected = True
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con) is expected
    try:
        yield lambda resource, expression: _udf(con, resource, expression)
    finally:
        con.close()


def _assert(run, key: str, expression: str, expected: object) -> None:
    actual = run(_RESOURCES[key], expression)
    if not isinstance(expected, list):
        expected = [expected]
    if expected and isinstance(expected[0], dict) and "value" in expected[0]:
        assert len(actual) == 1, (expression, actual)
        got = actual[0]
        assert got["unit"] == expected[0]["unit"], (expression, got)
        delta = abs(got["value"] - expected[0]["value"])
        assert delta <= abs(expected[0]["value"]) * Decimal("1e-12"), (expression, got)
        return
    assert actual == expected, (expression, actual, expected)


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(("key", "expression", "expected"), CASES, ids=[c[1] for c in CASES])
def test_python_engine_corner_cases(surface, monkeypatch, key, expression, expected):
    with _surface(surface, monkeypatch) as run:
        _assert(run, key, expression, expected)


# The bundled native binary still segfaults on an empty separator (QA-D01-001,
# fixed in ae65ee6c6b2, pending rebuild; its crash test runs in a child process
# in test_v0033_d01_native_function_parity.py), so these two stay on the
# Python surfaces here.
@pytest.mark.parametrize("surface", SURFACES[:2])
@pytest.mark.parametrize(
    ("key", "expression", "expected"),
    [("P", "('A'|'B').join({})", []), ("P", "('A'|'B').join(name[1].prefix)", [])],
)
def test_join_empty_separator_is_empty(surface, monkeypatch, key, expression, expected):
    with _surface(surface, monkeypatch) as run:
        _assert(run, key, expression, expected)


# The native half of QA-D02-002 is not written yet (round 2). Only the cases
# the old binary gets wrong carry a strict xfail on the native surface: it
# must FAIL today and turns red the day the native change lands.
_ROUND2_NATIVE = {
    "c1 ~ c2", "c1 ~ c5", "cc1 ~ cc2", "cc2 ~ cc1", "e1 ~ e2", "(c1|cc1|e1) ~ (cc2|c5|e2)",
}


def _equivalence_params() -> list[object]:
    params = []
    for case in EQUIVALENCE_CASES:
        for surface in SURFACES:
            marks = ()
            if surface == "cpp_only" and case[1] in _ROUND2_NATIVE:
                marks = (pytest.mark.xfail(
                    strict=True,
                    reason="QA-D02-002 native half pending: evaluator.cpp jsonValuesEquivalentState (round 2)",
                ),)
            params.append(pytest.param(surface, case, id=f"{case[1]}-{surface}", marks=marks))
    return params


@pytest.mark.parametrize(("surface", "case"), _equivalence_params())
def test_fhir_r4_2916_equivalence(surface, monkeypatch, case):
    key, expression, expected = case
    with _surface(surface, monkeypatch) as run:
        _assert(run, key, expression, expected)
    with _surface(surface, monkeypatch) as run:
        _assert(run, key, expression, expected)


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(("key", "expression", "expected"), TYPE_CASES, ids=[c[1] for c in TYPE_CASES])
def test_r4_model_decides_the_datatype(surface, monkeypatch, key, expression, expected):
    with _surface(surface, monkeypatch) as run:
        _assert(run, key, expression, expected)
