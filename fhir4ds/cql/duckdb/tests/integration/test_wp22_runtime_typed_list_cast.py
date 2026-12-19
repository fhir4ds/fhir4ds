"""WP-22: ``as`` / ``is`` / ``cast`` with a LIST type over a navigation the schema cannot type.

``Patient.extension.value`` is a choice reached through a repeated element. The schema gives no
plain ``List<E>`` for it, so FHIR4-90's schema answer does not apply and the expression used to keep
a runtime probe of the FIRST element: it read ``'hello'`` as JSON and crashed the whole query. The
reference engine (cqframework ``IsEvaluator`` / ``AsEvaluator``) decides a ``List<T>`` target from
the ELEMENTS: every element must be ``T`` — an undecided element makes the answer null, a false one
false — and an empty list is only ``List<Any>``. ``as`` is the operand when ``is`` holds, else null.

The element types come from the FHIRPath engine itself (``P.type().name``, a parallel list), never
from the shape of the transported text: ``valueString '5'`` and ``valueInteger 5`` both travel as
``'5'``.

The answers are asserted per patient on both engines (Python supplements and C++-only), and no case
may raise.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_UCUM = "http://unitsofmeasure.org"
_HEADER = """library RuntimeTypedListCast version '1.0'
using FHIR version '4.0.1'
context Patient
define "ExtV": Patient.extension.value
define "Gen": Patient.gender
define "Givens": Patient.name.given
"""
_PATIENTS = ("p1", "p2", "p3", "p4")

#: p1: one string extension, two given names, female.
#: p2: a string extension whose text LOOKS numeric and a Quantity extension, male, deceasedBoolean.
#: p3: no extensions at all, deceasedDateTime.
#: p4: only a Quantity extension.
_RESOURCES = [
    ("p1", "Patient", "p1", {"resourceType": "Patient", "id": "p1", "gender": "female",
                             "name": [{"family": "Montavon", "given": ["Joel", "Jim"]}],
                             "extension": [{"url": "http://x", "valueString": "hello"}]}),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2", "gender": "male",
                             "deceasedBoolean": False,
                             "extension": [{"url": "http://x", "valueString": "5"},
                                           {"url": "http://y",
                                            "valueQuantity": {"value": 5, "unit": "mg", "system": _UCUM,
                                                              "code": "mg"}}]}),
    ("p3", "Patient", "p3", {"resourceType": "Patient", "id": "p3",
                             "deceasedDateTime": "2020-01-01T00:00:00Z"}),
    ("p4", "Patient", "p4", {"resourceType": "Patient", "id": "p4",
                             "extension": [{"url": "http://y",
                                            "valueQuantity": {"value": 7, "unit": "g", "system": _UCUM,
                                                              "code": "g"}}]}),
]


def _quantity(value: object, code: str) -> dict[str, object]:
    return {"value": value, "unit": code, "system": _UCUM, "code": code}


_Q5 = _quantity(5, "mg")
_Q7 = _quantity(7, "g")
_HELLO = ["hello"]
_MIXED = ["5", _Q5]
_GIVENS = ["Joel", "Jim"]
_NONE = (None,) * len(_PATIENTS)
_FALSE = (False,) * len(_PATIENTS)
_TRUE = (True,) * len(_PATIENTS)

#: label -> (expression, the answer per patient in ``_PATIENTS`` order)
_INLINE_CHOICE_LIST = {
    "as List<String>": ("Patient.extension.value as List<String>", (_HELLO, None, None, None)),
    "is List<String>": ("Patient.extension.value is List<String>", (True, False, False, False)),
    "as List<FHIR.string>": ("Patient.extension.value as List<FHIR.string>", (_HELLO, None, None, None)),
    "as List<Quantity>": ("Patient.extension.value as List<Quantity>", (None, None, None, [_Q7])),
    "is List<Quantity>": ("Patient.extension.value is List<Quantity>", (False, False, False, True)),
    "as List<Integer>": ("Patient.extension.value as List<Integer>", _NONE),
    "is List<Integer>": ("Patient.extension.value is List<Integer>", _FALSE),
    "as List<Any>": ("Patient.extension.value as List<Any>", (_HELLO, _MIXED, [], [_Q7])),
    "is List<Any>": ("Patient.extension.value is List<Any>", _TRUE),
    "as FHIR.string": ("Patient.extension.value as FHIR.string", _NONE),
    "is FHIR.string": ("Patient.extension.value is FHIR.string", _FALSE),
    "as Quantity (a list is never a Quantity)": ("Patient.extension.value as Quantity", _NONE),
    "is Quantity (a list is never a Quantity)": ("Patient.extension.value is Quantity", _FALSE),
    "as List<FHIR.Quantity>": ("Patient.extension.value as List<FHIR.Quantity>", (None, None, None, [_Q7])),
}

#: a navigation that holds ONE element is never a list, whatever the target element type
_SINGLE_VALUED = {
    "gender is List<String>": ("Patient.gender is List<String>", _FALSE),
    "gender as List<String>": ("Patient.gender as List<String>", _NONE),
    "gender is List<Any>": ("Patient.gender is List<Any>", _FALSE),
    "gender as List<Any>": ("Patient.gender as List<Any>", _NONE),
    "deceased is List<Boolean>": ("Patient.deceased is List<Boolean>", _FALSE),
    "deceased as List<Boolean>": ("Patient.deceased as List<Boolean>", _NONE),
    "deceased as List<DateTime>": ("Patient.deceased as List<DateTime>", _NONE),
    "deceased as List<Any>": ("Patient.deceased as List<Any>", _NONE),
}

_SINGLE_VALUED_CONTROLS = {
    "deceased as Boolean": ("Patient.deceased as Boolean", _FALSE),
    "deceased cast is null": ("(Patient.deceased as Boolean) is null", (True, False, True, True)),
    "deceased is Boolean": ("Patient.deceased is Boolean", (False, True, False, False)),
    "deceased is DateTime": ("Patient.deceased is DateTime", (False, False, True, False)),
    "a by-url .value is a scalar String": (
        "Patient.extension.where(url = 'http://x').value as String", ("hello", "5", None, None)),
}

#: a list is never a non-list type, for a schema-typed list as well
_TYPED_LIST_NON_LIST_TARGET = {
    "is Interval<Integer>": ("Patient.name.given is Interval<Integer>", _FALSE),
    "as Interval<Integer>": ("Patient.name.given as Interval<Integer>", _NONE),
    "is String": ("Patient.name.given is String", _FALSE),
    "as String": ("Patient.name.given as String", _NONE),
    "as Integer": ("Patient.name.given as Integer", _NONE),
    "is Tuple { a: String }": ("Patient.name.given is Tuple { a: String }", _FALSE),
}

_TYPED_LIST_CONTROLS = {
    "is List<String>": ("Patient.name.given is List<String>", _TRUE),
    "as List<String>": ("Patient.name.given as List<String>", (_GIVENS, [], [], [])),
    "cast as List<String>": ("cast Patient.name.given as List<String>", (_GIVENS, [], [], [])),
    "is List<Integer>": ("Patient.name.given is List<Integer>", _FALSE),
}

#: the same through a define reference: the define declares ``List<Any>``, the answer is the data's
_DEFINE_REFERENCE = {
    '"ExtV" as List<String>': ('"ExtV" as List<String>', (_HELLO, None, None, None)),
    '"ExtV" is List<String>': ('"ExtV" is List<String>', (True, False, False, False)),
    '"ExtV" as List<Quantity>': ('"ExtV" as List<Quantity>', (None, None, None, [_Q7])),
    '"ExtV" is List<Quantity>': ('"ExtV" is List<Quantity>', (False, False, False, True)),
    '"ExtV" as List<Any>': ('"ExtV" as List<Any>', (_HELLO, _MIXED, [], [_Q7])),
    '"ExtV" is List<Any>': ('"ExtV" is List<Any>', _TRUE),
    '"ExtV" as Quantity': ('"ExtV" as Quantity', _NONE),
    '"ExtV" as FHIR.string': ('"ExtV" as FHIR.string', _NONE),
    '"Gen" as List<String>': ('"Gen" as List<String>', _NONE),
    '"Gen" is List<String>': ('"Gen" is List<String>', _FALSE),
}

_DEFINE_REFERENCE_CONTROLS = {
    '"Gen" as String': ('"Gen" as String', ("female", "male", None, None)),
    '"Gen" is String': ('"Gen" is String', (True, True, False, False)),
    '"Givens" is List<String>': ('"Givens" is List<String>', _TRUE),
    '"Givens" as List<String>': ('"Givens" as List<String>', (_GIVENS, [], [], [])),
}

#: ``cast`` is the strict form: a false or null check is a run-time error
_STRICT_CAST_FAILS = {
    "choice list, mixed patients": "cast Patient.extension.value as List<String>",
    "single-valued navigation": "cast Patient.gender as List<String>",
}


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
    """The Python-supplement engine and the C++-only engine: the answers must hold on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            for resource_id, resource_type, patient_id, resource in _RESOURCES:
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [resource_id, resource_type, json.dumps(resource), patient_id],
                )
            yield label, con


def _define_sql(sql: str, name: str = "R") -> str:
    """The body of a definition's CTE, whitespace-normalised."""
    start = sql.index(f'"{name}" AS')
    open_paren = sql.index("(", start)
    depth = 0
    for position in range(open_paren, len(sql)):
        if sql[position] == "(":
            depth += 1
        elif sql[position] == ")":
            depth -= 1
            if depth == 0:
                return " ".join(sql[start:position + 1].split())
    raise AssertionError(f"unbalanced CTE for {name!r}")


def _run(con, expression: str) -> tuple[dict[str, object] | None, str | None, str | None]:
    """(the answer per patient, the define's SQL, the error text) of ``define "R": <expression>``.

    An error is a RESULT here: the strict-cast cases expect one. Every other test refuses it.
    """
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    try:
        library = parse_cql(_HEADER + f'define "R": {expression}\n')
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        translator.translate_library(library)
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={"R": "R"}, parameters={}
        )
        body = _define_sql(sql)
        cursor = con.execute(sql)
        names = [column[0] for column in cursor.description]
        answers = {str(row[0]): row[names.index("R")] for row in cursor.fetchall()}
        return answers, body, None
    except Exception as error:  # an error is one of the results this file asserts
        return None, None, f"{type(error).__name__}: {error}"


def _norm(value: object) -> object:
    """Compare lists element-wise; a Quantity travels as JSON text (or is written as a dict)."""
    if isinstance(value, list):
        return tuple(_norm(item) for item in value)
    if isinstance(value, dict):
        return ("json", value)
    if isinstance(value, str) and value.startswith("{"):
        return ("json", json.loads(value))
    return value


def _assert_patients(answers: dict[str, object], expected: tuple[object, ...], context: str) -> None:
    assert sorted(answers) == sorted(_PATIENTS), f"{context}: patients {sorted(answers)}"
    for patient_id, want in zip(_PATIENTS, expected, strict=True):
        got = _norm(answers[patient_id])
        assert got == _norm(want), f"{context}: {patient_id} answered {got!r}, expected {_norm(want)!r}"


def _check(engine: str, con, cases: dict[str, tuple[str, tuple[object, ...]]], *, names_from: str | None) -> None:
    for label, (expression, expected) in cases.items():
        answers, body, error = _run(con, expression)
        context = f"[{engine}] {label}: {expression}"
        assert error is None, f"{context}: raised {error}"
        if names_from is not None and "List<" in expression and "List<Any>" not in expression:
            # the element types are the FHIRPath engine's, taken from the same resource and path
            # (`List<Any>` needs no element types: any list is one; a non-list target needs
            # none either: a list is never that type)
            assert names_from in body, f"{context}: no element-type projection in {body!r}"
        _assert_patients(answers, expected, context)


@pytest.mark.parametrize(
    ("cases", "names_from"),
    [
        (_INLINE_CHOICE_LIST, "extension.value.type().name"),
        (_SINGLE_VALUED, None),
        (_SINGLE_VALUED_CONTROLS, None),
        (_TYPED_LIST_NON_LIST_TARGET, None),
        (_TYPED_LIST_CONTROLS, None),
    ],
    ids=["choice list", "single-valued", "single-valued controls", "typed list, non-list target",
         "typed list controls"],
)
def test_a_list_type_over_a_navigation_is_decided_by_the_elements(cases, names_from) -> None:
    for engine, con in _engines():
        _check(engine, con, cases, names_from=names_from)


def test_the_define_reference_of_a_choice_navigation_answers_like_the_inline_spelling() -> None:
    for engine, con in _engines():
        _check(engine, con, _DEFINE_REFERENCE, names_from=None)
        _check(engine, con, _DEFINE_REFERENCE_CONTROLS, names_from=None)


def test_the_define_spelling_lowers_as_the_navigation_it_names() -> None:
    """The element-type projection is built from the define's own navigation."""
    for engine, con in _engines():
        for expression in ('"ExtV" as List<String>', '"ExtV" is List<Quantity>'):
            _, body, error = _run(con, expression)
            assert error is None, f"[{engine}] {expression}: raised {error}"
            assert "extension.value.type().name" in body, f"[{engine}] {expression}: {body!r}"


@pytest.mark.parametrize("case", sorted(_STRICT_CAST_FAILS))
def test_the_strict_cast_raises_where_the_check_does_not_hold(case: str) -> None:
    for engine, con in _engines():
        _, _, error = _run(con, _STRICT_CAST_FAILS[case])
        assert error is not None, f"[{engine}] {case}: the strict cast did not raise"
        assert "InvalidInputException" in error and "CQL strict cast failed" in error, (
            f"[{engine}] {case}: {error}"
        )


def _split(expression: str, source: str) -> tuple[str, str]:
    """(operator, target) of ``<source> <operator> <target>``."""
    rest = expression[len(source):].strip()
    operator, target = rest.split(" ", 1)
    return operator, target.strip()


def test_the_reference_and_the_inline_spelling_agree_for_every_list_target() -> None:
    source = "Patient.extension.value"
    for engine, con in _engines():
        for expression, expected in _INLINE_CHOICE_LIST.values():
            operator, target = _split(expression, source)
            reference = f'"ExtV" {operator} {target}'
            answers, _, error = _run(con, reference)
            assert error is None, f"[{engine}] {reference}: raised {error}"
            _assert_patients(answers, expected, f"[{engine}] {reference}")


#: The check evaluates its ``fhirpath()`` calls several times per row (the list, its length and the
#: element types), so the answer must not depend on which evaluation a parallel thread finishes
#: first — the hazard FHIR4-72 and FHIR4-123 found in other list lowerings. One translated library
#: over a population large enough to run on several threads, executed repeatedly at DuckDB's
#: DEFAULT thread count: every execution answers the same, and every patient answers as its data says.
_DETERMINISM_DEFINES = (
    ('define "AsStrings": Patient.extension.value as List<String>', 0),
    ('define "IsQuantity": Patient.extension.value is List<Quantity>', 1),
    ('define "Reference": "ExtV" as List<String>', 0),
)
#: shape -> (the patient's extensions, AsStrings, IsQuantity); the reference spelling is column 0's answer
_DETERMINISM_SHAPES = {
    "hello": ([{"url": "http://x", "valueString": "hello"}], ["hello"], False),
    "mixed": ([{"url": "http://x", "valueString": "5"},
               {"url": "http://y", "valueQuantity": _quantity(5, "mg")}], None, False),
    "empty": ([], None, False),
    "quantity": ([{"url": "http://y", "valueQuantity": _quantity(7, "g")}], None, True),
}
#: the four patients of `_RESOURCES`, by shape
_BASE_SHAPES = {"p1": "hello", "p2": "mixed", "p3": "empty", "p4": "quantity"}
_DETERMINISM_EXTRA_PATIENTS = 240
_DETERMINISM_EXECUTIONS = 25


def test_the_element_type_check_answers_the_same_every_time() -> None:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    shapes = sorted(_DETERMINISM_SHAPES)
    expected = {}
    library_text = _HEADER + "\n".join(definition for definition, _ in _DETERMINISM_DEFINES) + "\n"
    for engine, con in _engines():
        for number in range(_DETERMINISM_EXTRA_PATIENTS):
            shape = shapes[number % len(shapes)]
            expected[f"q{number:03d}"] = shape
            con.execute(
                "INSERT INTO resources VALUES (?,'Patient',?::JSON,?)",
                [f"q{number:03d}",
                 json.dumps({"resourceType": "Patient", "id": f"q{number:03d}",
                             "extension": _DETERMINISM_SHAPES[shape][0]}),
                 f"q{number:03d}"],
            )
        library = parse_cql(library_text)
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        translator.translate_library(library)
        names = [definition.split('"')[1] for definition, _ in _DETERMINISM_DEFINES]
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={name: name for name in names}, parameters={}
        )
        runs = []
        for _ in range(_DETERMINISM_EXECUTIONS):
            cursor = con.execute(sql)
            columns = [column[0] for column in cursor.description]
            runs.append({str(row[0]): tuple(_norm(row[columns.index(name)]) for name in names)
                         for row in cursor.fetchall()})
        assert all(run == runs[0] for run in runs[1:]), (
            f"[{engine}] {sum(run != runs[0] for run in runs[1:])} of {len(runs)} executions "
            "answered differently"
        )
        assert len(runs[0]) == len(_PATIENTS) + _DETERMINISM_EXTRA_PATIENTS
        for patient_id, answers in runs[0].items():
            shape = _DETERMINISM_SHAPES[expected[patient_id] if patient_id in expected
                                        else _BASE_SHAPES[patient_id]]
            assert answers == (_norm(shape[1]), shape[2], _norm(shape[1])), (
                f"[{engine}] {patient_id} answered {answers!r}"
            )
