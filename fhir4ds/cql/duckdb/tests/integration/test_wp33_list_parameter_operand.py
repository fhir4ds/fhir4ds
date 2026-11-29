"""WP-33 — a SUPPLIED list parameter is the list an author would have written.

A list parameter worked when its DEFAULT was used and broke when a value was SUPPLIED at
run time. Two causes, both in the lowering:

- `_parameter_binding_expression` (`expressions/_core.py`) lowered a default — the
  parameter's own CQL — to a typed list node, but a supplied Python list to RAW SQL TEXT
  (`[3]`, `[]`, `[Decimal('1.5')]`), which no list consumer recognises: `Count("Q List")` was
  `COUNT([3])` (a GROUP BY binder error), `"Q List" included in {1, 2, 3}` took the ELEMENT
  overload and answered False, `intersect`/`except` answered from the text.
- `_translate_aggregate_pre` (`expressions/_functions.py`) had no case for a reference to a
  list parameter, so `Sum`/`Min`/`Max`/`Avg` were wrong in EVERY binding: `Min` returned the
  list itself and `Sum`/`Avg` were binder errors.

A reference to a bound list parameter now resolves to ONE node — the default's own AST, or
the authored spelling of a supplied value — and both consumers translate that. The referee
is the fhir4ds lane's: per consumer, on both engines, the supplied spelling gives the same
SQL and the same per-patient answers as the default spelling, the empty list included; and
the answers are the spec's.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_PATIENTS = ("p1", "p2")

_HEADER = """library ListParameterOperand version '1.0'
using FHIR version '4.0.1'
context Patient
"""

_UCUM = "http://unitsofmeasure.org"


def _quantity(value: object, unit: str) -> dict[str, object]:
    return {"value": value, "unit": unit, "code": unit, "system": _UCUM}


def _answer(value: object, unit: str) -> tuple[str, float, str]:
    """The normalised form a Quantity answer takes (see _norm)."""
    return ("quantity", round(float(value), 6), unit)


#: parameter -> (declaration, the value supplied at run time: the default's own elements,
#: written as the Python values a caller would hand the API).
_PARAMETERS: dict[str, tuple[str, list[object]]] = {
    "N List": ("List<Integer> default {3, 4, 5}", [3, 4, 5]),
    "S List": ("List<String> default {'b', 'a', 'b'}", ["b", "a", "b"]),
    "D List": (
        "List<Decimal> default {1.5, 2.5, 0.5}",
        [Decimal("1.5"), Decimal("2.5"), Decimal("0.5")],
    ),
    "Q List": (
        "List<Quantity> default {2.5 'mg', 500 'mg', 1 'g'}",
        [_quantity(2.5, "mg"), _quantity(500, "mg"), _quantity(1, "g")],
    ),
    "E List": ("List<Integer> default {} as List<Integer>", []),
    "ES List": ("List<String> default {} as List<String>", []),
}

#: The answer is another card's defect: it is still compared default-vs-supplied, never to
#: an absolute value.
_SKIP = object()

#: consumer template (`{s}` is the parameter reference) -> parameter -> the spec's answer,
#: identical for every patient. A parameter missing from a template does not run it.
_CASES: dict[str, dict[str, object]] = {
    "Count({s})": {
        "N List": 3, "S List": 3, "D List": 3, "Q List": 3, "E List": 0, "ES List": 0,
    },
    "Sum({s})": {"N List": 12.0, "D List": 4.5, "Q List": _answer(1502.5, "mg"), "E List": None},
    "Min({s})": {
        "N List": 3, "S List": "a", "D List": 0.5, "Q List": _answer(2.5, "mg"),
        "E List": None, "ES List": None,
    },
    "Max({s})": {
        "N List": 5, "S List": "b", "D List": 2.5, "Q List": _answer(1, "g"),
        "E List": None, "ES List": None,
    },
    "Avg({s})": {
        "N List": 4.0, "D List": 1.5, "Q List": _answer(1502.5 / 3, "mg"), "E List": None,
    },
    "First({s})": {
        "N List": 3, "S List": "b", "D List": 1.5, "Q List": _answer(2.5, "mg"),
        "E List": None, "ES List": None,
    },
    "Last({s})": {
        "N List": 5, "S List": "b", "D List": 0.5, "Q List": _answer(1, "g"),
        "E List": None, "ES List": None,
    },
    # `exists` over an EMPTY list is WP-37 (it answers True in both spellings).
    "exists({s})": {
        "N List": True, "S List": True, "D List": True, "Q List": True,
        "E List": _SKIP, "ES List": _SKIP,
    },
    "{s} is null": dict.fromkeys(_PARAMETERS, False),
    "{s} is not null": dict.fromkeys(_PARAMETERS, True),
    "distinct({s})": {
        "N List": [3, 4, 5], "S List": ["b", "a"], "D List": [1.5, 2.5, 0.5],
        "Q List": [_answer(2.5, "mg"), _answer(500, "mg"), _answer(1, "g")],
        "E List": [], "ES List": [],
    },
    "{s} includes {{3}}": {"N List": True, "E List": False},
    "{s} included in {{1, 2, 3}}": {"N List": False, "E List": True},
    "IndexOf({s}, 3)": {"N List": 0, "E List": -1},
    "Take({s}, 1)": {
        "N List": [3], "S List": ["b"], "D List": [1.5], "Q List": [_answer(2.5, "mg")],
        "E List": [], "ES List": [],
    },
    "Skip({s}, 1)": {"N List": [4, 5], "S List": ["a", "b"], "E List": [], "ES List": []},
    "Tail({s})": {"N List": [4, 5], "S List": ["a", "b"], "E List": [], "ES List": []},
    "{s} union {{5}}": {"N List": [3, 4, 5], "E List": [5]},
    "{s} union {{'z'}}": {"S List": ["a", "b", "z"], "ES List": ["z"]},
    "{s} intersect {{3}}": {"N List": [3], "E List": []},
    "{s} intersect {{'a'}}": {"S List": ["a"], "ES List": []},
    "{s} except {{3}}": {"N List": [4, 5], "E List": []},
    # Except keeps each surviving element once (reference ExceptEvaluator).
    "{s} except {{'a'}}": {"S List": ["b"], "ES List": []},
    "flatten({{{s}}})": {"N List": [3, 4, 5], "E List": []},
    "{s}[0]": {
        "N List": 3, "S List": "b", "D List": 1.5, "Q List": _answer(2.5, "mg"),
        "E List": None, "ES List": None,
    },
    # A plain `return` eliminates duplicate results (CQL 1.5 §Query): {'b','a','b'} keeps two.
    # An EMPTY list parameter as a query source is the fhir4ds lane's card.
    "Count(from {s} X return X)": {"N List": 3, "S List": 2, "E List": _SKIP, "ES List": _SKIP},
}

#: A list union is a set: its order is not a contract, so these are compared sorted.
_SORTED = frozenset({"{s} union {{5}}", "{s} union {{'z'}}"})

#: a parameter with a non-empty default -> (its empty twin, the element type)
_EMPTY_TWIN = {"N List": ("E List", "List<Integer>"), "S List": ("ES List", "List<String>")}


def _cases() -> list[tuple[str, str]]:
    return [
        (template, name) for template, expected in _CASES.items() for name in expected
    ]


def _case_ids() -> list[str]:
    return [f"{name}: {template.format(s=name)}" for template, name in _cases()]


@contextmanager
def _python_connection():
    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    con = duckdb.connect()
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    try:
        yield con
    finally:
        con.close()


def _engines() -> Iterator[tuple[str, object]]:
    """The Python-supplement engine and the C++-only engine: the lowering must hold on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            for patient_id in _PATIENTS:
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [patient_id, "Patient",
                     json.dumps({"resourceType": "Patient", "id": patient_id}), patient_id],
                )
            yield label, con


def _library(declaration: str, template: str) -> str:
    """One library, one define: a failing define cannot hide another."""
    reference = '"P"'
    return _HEADER + f'parameter "P" {declaration}\ndefine "R": {template.format(s=reference)}\n'


def _run(
    con, text: str, parameters: dict[str, object] | None
) -> tuple[dict[str, object], str | None, str | None]:
    """(per-patient answer of "R", the SQL, the failure). A failure is reported, not raised,
    so the default and the supplied spelling can still be compared when both fail alike."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    sql: str | None = None
    try:
        library = parse_cql(text)
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        translator.translate_library(library)
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={"R": "R"}, parameters=parameters or {}
        )
        answers = {str(row[0]): row[1] for row in con.execute(sql).fetchall()}
        return answers, sql, None
    except Exception as error:  # noqa: BLE001 - the probe reports every failure by its kind
        return {}, sql, f"{type(error).__name__}: {str(error).splitlines()[0][:200]}"


def _norm(value: object, sort: bool = False) -> object:
    """One comparable form for an answer, whatever the engine or the column type."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), 6)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{"):
            quantity = json.loads(text)
            return (
                "quantity",
                round(float(quantity["value"]), 6),
                quantity.get("code") or quantity.get("unit"),
            )
        return text
    if isinstance(value, (list, tuple)):
        items = [_norm(item) for item in value]
        return tuple(sorted(items, key=repr)) if sort else tuple(items)
    return value


def _assert_same(
    context: str,
    default: tuple[dict[str, object], str | None, str | None],
    given: tuple[dict[str, object], str | None, str | None],
) -> None:
    """The referee: the two spellings fail alike, lower to the same SQL, answer the same."""
    default_answers, default_sql, default_error = default
    given_answers, given_sql, given_error = given
    assert given_error == default_error, (
        f"{context}: the failures differ\n  {default_error}\n  {given_error}"
    )
    assert given_sql == default_sql, (
        f"{context}: not lowered as the default's node\n"
        f"  default:  {default_sql}\n  supplied: {given_sql}"
    )
    assert given_answers == default_answers, (
        f"{context}: the answers differ\n  {default_answers}\n  {given_answers}"
    )


def _assert_answer(
    context: str, answers: dict[str, object], error: str | None, expected: object, template: str
) -> None:
    assert error is None, f"{context}: {error}"
    assert set(answers) == set(_PATIENTS), f"{context}: patients {sorted(answers)}"
    for patient_id in _PATIENTS:
        got = _norm(answers[patient_id], sort=template in _SORTED)
        want = _norm(expected, sort=template in _SORTED)
        assert got == want, f"{context} for {patient_id}: {got!r}, expected {want!r}"


@pytest.mark.parametrize(("template", "name"), _cases(), ids=_case_ids())
def test_a_supplied_list_parameter_lowers_as_the_default_list(
    template: str, name: str
) -> None:
    """Same SQL and same answers as the default spelling — and the answers are the spec's."""
    declaration, supplied = _PARAMETERS[name]
    text = _library(declaration, template)
    expected = _CASES[template][name]
    for label, con in _engines():
        context = f"[{label}] {template.format(s=name)}"
        default = _run(con, text, None)
        _assert_same(context, default, _run(con, text, {"P": supplied}))
        if expected is not _SKIP:
            _assert_answer(context, default[0], default[2], expected, template)


@pytest.mark.parametrize("name", sorted(_EMPTY_TWIN))
def test_a_supplied_empty_list_is_the_authored_empty_list(name: str) -> None:
    """`[]` supplied to a parameter whose default is not empty is the authored `{} as List<T>`
    with nothing supplied: same SQL, same answers."""
    declaration, _ = _PARAMETERS[name]
    twin, list_type = _EMPTY_TWIN[name]
    empty_declaration = f"{list_type} default {{}} as {list_type}"
    for template, expected in _CASES.items():
        if name not in expected or twin not in expected:
            continue
        for label, con in _engines():
            context = f"[{label}] {name} supplied []: {template.format(s=name)}"
            authored = _run(con, _library(empty_declaration, template), None)
            _assert_same(context, authored, _run(con, _library(declaration, template), {"P": []}))
            if expected[twin] is not _SKIP:
                _assert_answer(context, authored[0], authored[2], expected[twin], template)


_SPELLING_TEMPLATES = ("Count({s})", "Sum({s})", "Min({s})", "First({s})", "Take({s}, 1)")


@pytest.mark.parametrize(
    ("name", "supplied"),
    [
        ("Q List", [(2.5, "mg"), (500, "mg"), (1, "g")]),
        (
            "Q List",
            [
                {"value": 2.5, "unit": "milligram", "code": "mg"},
                {"value": 500, "unit": "milligram", "code": "mg"},
                {"value": 1, "unit": "gram", "code": "g"},
            ],
        ),
        ("D List", [1.5, 2.5, 0.5]),
    ],
    ids=["quantity pairs", "quantity by UCUM code", "float decimals"],
)
def test_other_python_spellings_of_the_same_elements_lower_as_the_default_list(
    name: str, supplied: list[object]
) -> None:
    """A Quantity is its UCUM code whatever display unit the caller sent; a pair is a
    Quantity; a float is a Decimal. Each is the node the authored default produces."""
    declaration, _ = _PARAMETERS[name]
    for template in _SPELLING_TEMPLATES:
        expected = _CASES[template][name]
        for label, con in _engines():
            context = f"[{label}] {template.format(s=name)}"
            default = _run(con, _library(declaration, template), None)
            _assert_same(
                context, default, _run(con, _library(declaration, template), {"P": supplied})
            )
            _assert_answer(context, default[0], default[2], expected, template)


@pytest.mark.parametrize(
    ("template", "expected"),
    [("Sum({s})", "6.0"), ("Min({s})", "1.0"), ("Avg({s})", "2.00000000"), ("{s}[0]", "1.0")],
)
def test_integers_supplied_to_a_decimal_list_are_decimals(
    template: str, expected: str
) -> None:
    """`[1, 2, 3]` for a `List<Decimal>` is `{1.0, 2.0, 3.0}`: the elements keep their type."""
    declaration, _ = _PARAMETERS["D List"]
    for label, con in _engines():
        answers, _, error = _run(con, _library(declaration, template), {"P": [1, 2, 3]})
        assert error is None, f"[{label}] {template}: {error}"
        for patient_id in _PATIENTS:
            value = answers[patient_id]
            assert isinstance(value, Decimal) and str(value) == expected, (
                f"[{label}] {template} for {patient_id}: {value!r}, expected Decimal('{expected}')"
            )


@pytest.mark.parametrize(
    ("declaration", "supplied"),
    [
        ("List<Integer>", ["a"]),
        ("List<Integer>", [True]),
        ("List<Code>", [{"code": "x", "system": "http://example.org"}]),
        ("List<Quantity>", [{"value": "5", "unit": "mg"}]),
    ],
    ids=["a string", "a Boolean", "a Code", "a string-valued Quantity"],
)
def test_a_supplied_element_without_an_authored_spelling_is_a_typed_error(
    declaration: str, supplied: list[object]
) -> None:
    """Never raw SQL text again: what has no CQL spelling is a typed error naming the
    parameter and its declared type."""
    for label, con in _engines():
        _, _, error = _run(con, _library(declaration, "Count({s})"), {"P": supplied})
        assert error is not None and error.startswith("TranslationError:"), f"[{label}]: {error}"
        assert f"Parameter {'P'!r} is {declaration}" in error, f"[{label}]: {error}"


@pytest.mark.xfail(strict=True, reason="WP-37: exists(<empty list>) lowers to <list> IS NOT NULL")
@pytest.mark.parametrize("name", ["E List", "ES List"])
def test_exists_over_an_empty_list_parameter_is_false(name: str) -> None:
    """CQL 1.5 Appendix B Exists: an empty list has no non-null element."""
    declaration, _ = _PARAMETERS[name]
    for label, con in _engines():
        answers, _, error = _run(con, _library(declaration, "exists({s})"), None)
        assert error is None, f"[{label}]: {error}"
        for patient_id in _PATIENTS:
            assert answers[patient_id] is False, (
                f"[{label}] exists({name}) for {patient_id}: {answers[patient_id]!r}"
            )
