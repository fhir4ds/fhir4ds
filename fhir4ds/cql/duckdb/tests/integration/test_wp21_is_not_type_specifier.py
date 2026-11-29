"""WP-21: `X is not <Type>` is the negation of `X is <Type>`.

Before this card the parser accepted only `null`, `true`, `false` and `empty` after `is not`, so every
type specifier was a ParseError:

    1 is not String                               ParseError: ... Expected 'null', 'true', 'false', or
                                                  'empty' after 'is not', got STRING_TYPE 'String'
    Patient.name.given is not List<String>        ... got LIST_TYPE 'List'
    O.value is not FHIR.Quantity                  ... got IDENTIFIER 'FHIR'

The CQL 1.5 grammar is `expression 'is' 'not'? typeSpecifier`, and the form means `not (X is T)`. The
parser now builds exactly that, so the `is` lowering is untouched.

Referee, on both engines: the keyword spelling and the spelling that always parsed, `not (X is T)`, give
the SAME define SQL and the SAME per-patient answers for every kind of type specifier; the values; the
precedence (`A and B is not T` is `A and (not (B is T))`); and the spellings that already parsed are
unchanged.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection
from fhir4ds.cql.errors import ParseError
from fhir4ds.cql.parser import parse_expression
from fhir4ds.cql.parser.ast_nodes import (
    BinaryExpression,
    ChoiceTypeSpecifier,
    IntervalTypeSpecifier,
    ListTypeSpecifier,
    NamedTypeSpecifier,
    TupleTypeSpecifier,
    UnaryExpression,
)

_HEADER = """library IsNotType version '1.0'
using FHIR version '4.0.1'
context Patient
"""

_PATIENTS = ("p1", "p2", "p3")

#: p1 carries the data, p2 is a bare patient, p3 carries other values (so that "not T" is not
#: always decided by one patient). The Observations are p1's: every row names its patient.
_RESOURCES: tuple[tuple[str, str, str, dict[str, object]], ...] = (
    ("p1", "Patient", "p1", {
        "resourceType": "Patient", "id": "p1", "active": True, "gender": "female",
        "birthDate": "1980-02-29",
        "name": [{"family": "Montavon", "given": ["Joel", "Jim"]}, {"family": "Doe", "given": ["Ann"]}],
    }),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2"}),
    ("p3", "Patient", "p3", {
        "resourceType": "Patient", "id": "p3", "active": False, "gender": "male",
        "birthDate": "1990-06-15",
    }),
    ("o1", "Observation", "p1", {
        "resourceType": "Observation", "id": "o1", "status": "final",
        "valueQuantity": {"value": 5, "unit": "mg", "code": "mg",
                          "system": "http://unitsofmeasure.org"},
    }),
    ("o2", "Observation", "p1", {
        "resourceType": "Observation", "id": "o2", "status": "final", "valueString": "hello",
    }),
)

#: label -> (operand, type specifier). Every kind of type specifier is here: a named type, a
#: qualified one (`FHIR.`, `System.`), List, Interval, Tuple, Choice, and `Any`.
_CASES: dict[str, tuple[str, str]] = {
    "integer vs String": ("1", "String"),
    "integer vs Integer": ("1", "Integer"),
    "string vs String": ("'a'", "String"),
    "string vs Integer": ("'a'", "Integer"),
    "string vs System.String": ("'a'", "System.String"),
    "boolean vs Boolean": ("true", "Boolean"),
    "boolean vs Integer": ("true", "Integer"),
    "decimal vs Decimal": ("1.5", "Decimal"),
    "long vs Long": ("1L", "Long"),
    "date vs Date": ("@2020-01-01", "Date"),
    "datetime vs Date": ("@2020-01-01T10:00", "Date"),
    "time vs Time": ("@T10:00", "Time"),
    "quantity vs Quantity": ("5 'mg'", "Quantity"),
    "anything vs Any": ("1", "Any"),
    "Patient.active vs Boolean": ("Patient.active", "Boolean"),
    "Patient.active vs String": ("Patient.active", "String"),
    "Patient.gender vs String": ("Patient.gender", "String"),
    "Patient.gender vs Boolean": ("Patient.gender", "Boolean"),
    "Patient.birthDate vs Date": ("Patient.birthDate", "Date"),
    "given vs List<String>": ("Patient.name.given", "List<String>"),
    "given vs List<Integer>": ("Patient.name.given", "List<Integer>"),
    "given vs Interval<Integer>": ("Patient.name.given", "Interval<Integer>"),
    "gender vs List<String>": ("Patient.gender", "List<String>"),
    "valueQuantity vs FHIR.Quantity": (
        "First([Observation] O where O.id = 'o1').valueQuantity", "FHIR.Quantity",
    ),
    "valueString vs FHIR.string": (
        "First([Observation] O where O.id = 'o2').valueString", "FHIR.string",
    ),
    "tuple vs Tuple": ("Tuple { a: 1 }", "Tuple { a: Integer }"),
    "tuple vs another Tuple": ("Tuple { a: 1 }", "Tuple { a: String }"),
    "list vs Choice": ("{1, 'a'}", "Choice<Integer, String>"),
    "interval vs Interval<Integer>": ("Interval[1, 5]", "Interval<Integer>"),
    "interval vs Interval<Decimal>": ("Interval[1, 5]", "Interval<Decimal>"),
    "null vs String": ("(null as String)", "String"),
    "null vs Integer": ("(null as Integer)", "Integer"),
    "null list vs List<String>": ("({} as List<String>)", "List<String>"),
}

#: label -> the answer for p1, p2, p3. A value has the type it was written with and no other; a
#: patient without the element is null for `is` and so TRUE for `is not`; an EMPTY list still has
#: its element type (`Patient.name.given` of p2 is a `List<String>` and not a `List<Integer>`).
_EXPECTED: dict[str, tuple[bool, bool, bool]] = {
    "integer vs String": (True, True, True),
    "integer vs Integer": (False, False, False),
    "string vs String": (False, False, False),
    "string vs Integer": (True, True, True),
    "string vs System.String": (False, False, False),
    "boolean vs Boolean": (False, False, False),
    "boolean vs Integer": (True, True, True),
    "decimal vs Decimal": (False, False, False),
    "long vs Long": (False, False, False),
    "date vs Date": (False, False, False),
    "datetime vs Date": (True, True, True),
    "time vs Time": (False, False, False),
    "quantity vs Quantity": (False, False, False),
    "anything vs Any": (False, False, False),
    "Patient.active vs Boolean": (False, True, False),
    "Patient.active vs String": (True, True, True),
    "Patient.gender vs String": (False, True, False),
    "Patient.gender vs Boolean": (True, True, True),
    "Patient.birthDate vs Date": (False, True, False),
    "given vs List<String>": (False, False, False),
    "given vs List<Integer>": (True, True, True),
    "valueQuantity vs FHIR.Quantity": (False, True, True),
    "valueString vs FHIR.string": (False, True, True),
    "tuple vs Tuple": (False, False, False),
    "tuple vs another Tuple": (True, True, True),
    "list vs Choice": (True, True, True),
    "interval vs Interval<Integer>": (False, False, False),
    "interval vs Interval<Decimal>": (True, True, True),
    "null vs String": (True, True, True),
    "null vs Integer": (True, True, True),
    "null list vs List<String>": (False, False, False),
}

#: The `is` LOWERING raises for these two navigations, in the spelling that always parsed
#: (`not (X is T)`), on both engines, before this card: it reads the first element as JSON
#: ("Malformed JSON ... Input: 'female'"). That is the `as`/`is <structural type>` lowering over a
#: navigation (WP-22's family), not the parser. Here the two spellings are asserted to raise the
#: SAME exception; the value they will answer once that lowering is fixed is pinned by the strict
#: xfail at the end of this file.
_RAISES_IN_BOTH_SPELLINGS = frozenset({"given vs Interval<Integer>", "gender vs List<String>"})
_RAISED = "InvalidInputException"

#: kind -> (type specifier text, the node the bare `is` builds for it)
_SPECIFIER_KINDS: dict[str, tuple[str, type]] = {
    "named": ("String", NamedTypeSpecifier),
    "qualified": ("FHIR.Quantity", NamedTypeSpecifier),
    "list": ("List<String>", ListTypeSpecifier),
    "interval": ("Interval<Integer>", IntervalTypeSpecifier),
    "tuple": ("Tuple { a: Integer }", TupleTypeSpecifier),
    "choice": ("Choice<Integer, String>", ChoiceTypeSpecifier),
    "any": ("Any", NamedTypeSpecifier),
}

#: label -> (expression, the answer for p1, p2, p3). `is not T` binds like `is T`: tighter than `and`.
#: label -> (expression, the answer for p1, p2, p3, a fragment the lowered WHERE must contain).
#: The fragment shows WHERE the `not` sits: on the `is` check alone, inside the `and` chain — never on
#: the whole chain (that would turn `(A and B) is not T`, which is not what the grammar says).
_PRECEDENCE: dict[str, tuple[str, tuple[bool, bool, bool], str]] = {
    "A and B is not T": (
        "Patient.gender = 'female' and 1 is not String", (True, False, False), " AND NOT ",
    ),
    "X is not T and A": (
        "1 is not String and Patient.gender = 'female'", (True, False, False), "WHERE NOT ",
    ),
    "the false half decides": (
        "Patient.gender = 'female' and 1 is not Integer", (False, False, False), " AND NOT ",
    ),
    "double negation, false": ("not 1 is not String", (False, False, False), "NOT NOT "),
    "double negation, true": ("not 'a' is not String", (True, True, True), "NOT NOT "),
}

#: label -> (expression, the answer for p1, p2, p3). These parsed before this card and must not move.
_UNCHANGED: dict[str, tuple[str, tuple[bool, bool, bool]]] = {
    "is not null": ("Patient.active is not null", (True, False, True)),
    "is not true": ("Patient.active is not true", (False, True, True)),
    "is not false": ("Patient.active is not false", (True, True, False)),
    "is not empty": ("Patient.name.given is not empty", (True, False, False)),
    "is null": ("Patient.active is null", (False, True, False)),
    "bare is, literal": ("'a' is String", (True, True, True)),
    "bare is, other type": ("1 is String", (False, False, False)),
    "bare is, navigation": ("Patient.gender is String", (True, False, True)),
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
    """(the answer per patient, the define's SQL, the exception class) of `define "R": <expression>`.

    An error is a RESULT here, not a crash: the two spellings are compared when both raise. The
    tests refuse every exception except the one named in ``_RAISES_IN_BOTH_SPELLINGS``.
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
    except Exception as error:  # the comparison of the two spellings IS the test
        return None, None, type(error).__name__


def _assert_patients(answers: dict[str, object], expected: tuple[bool, ...], context: str) -> None:
    assert sorted(answers) == sorted(_PATIENTS), f"{context}: patients {sorted(answers)}"
    for patient_id, want in zip(_PATIENTS, expected, strict=True):
        assert answers[patient_id] is want, (
            f"{context}: {patient_id} answered {answers[patient_id]!r}, expected {want!r}"
        )


@pytest.mark.parametrize("kind", sorted(_SPECIFIER_KINDS))
def test_is_not_type_builds_the_negation_of_the_is_check(kind: str) -> None:
    """`X is not T` is `not (X is T)`: the ordinary `is` node, with the type specifier the bare
    `is` builds, wrapped in the ordinary `not`."""
    text, specifier_type = _SPECIFIER_KINDS[kind]
    node = parse_expression(f"Patient.active is not {text}")
    assert isinstance(node, UnaryExpression) and node.operator == "not"
    inner = node.operand
    assert isinstance(inner, BinaryExpression) and inner.operator == "is"
    bare = parse_expression(f"Patient.active is {text}")
    assert isinstance(bare, BinaryExpression)
    assert inner.left == bare.left
    assert isinstance(inner.right, specifier_type)
    assert inner.right == bare.right


@pytest.mark.parametrize("case", sorted(set(_CASES) - _RAISES_IN_BOTH_SPELLINGS))
def test_is_not_type_is_the_negation_of_is(case: str) -> None:
    """The keyword spelling and `not (X is T)` give the same SQL and the same answers, and the
    answers are the spec's."""
    operand, specifier = _CASES[case]
    for engine, con in _engines():
        context = f"[{engine}] {operand} is not {specifier}"
        negated = _run(con, f"not ({operand} is {specifier})")
        keyword = _run(con, f"{operand} is not {specifier}")
        assert negated[2] is None, f"{context}: not(X is T) raised {negated[2]}"
        assert keyword[2] is None, f"{context}: X is not T raised {keyword[2]}"
        assert keyword[1] == negated[1], (
            f"{context}: the SQL differs\n  not(X is T): {negated[1]}\n  X is not T:  {keyword[1]}"
        )
        assert keyword[0] == negated[0], (
            f"{context}: {keyword[0]} against {negated[0]} for not(X is T)"
        )
        _assert_patients(keyword[0], _EXPECTED[case], context)


@pytest.mark.parametrize("case", sorted(_RAISES_IN_BOTH_SPELLINGS))
def test_both_spellings_raise_the_same_error_where_the_is_lowering_raises(case: str) -> None:
    """Not this card: the `is` lowering reads the first element as JSON for these two navigations,
    in the spelling that ALWAYS parsed. The new spelling does exactly what that one does."""
    operand, specifier = _CASES[case]
    for engine, con in _engines():
        context = f"[{engine}] {operand} is not {specifier}"
        negated = _run(con, f"not ({operand} is {specifier})")
        keyword = _run(con, f"{operand} is not {specifier}")
        assert negated[2] == _RAISED, f"{context}: not(X is T) raised {negated[2]!r}"
        assert keyword[2] == negated[2], f"{context}: X is not T raised {keyword[2]!r}"


@pytest.mark.xfail(
    strict=True,
    reason="the `is <structural type>` lowering over a navigation reads the first element as JSON "
           "(WP-22 family); the parser side is this card and is done",
)
@pytest.mark.parametrize("case", sorted(_RAISES_IN_BOTH_SPELLINGS))
def test_is_not_type_over_these_navigations_answers_once_the_is_lowering_does(case: str) -> None:
    """A String is not a `List<String>`; a `List<String>` is not an `Interval<Integer>`."""
    operand, specifier = _CASES[case]
    for engine, con in _engines():
        context = f"[{engine}] {operand} is not {specifier}"
        answers, _, raised = _run(con, f"{operand} is not {specifier}")
        assert raised is None, f"{context}: raised {raised!r}"
        _assert_patients(answers, (True, True, True), context)


@pytest.mark.parametrize("case", sorted(_PRECEDENCE))
def test_is_not_binds_tighter_than_and(case: str) -> None:
    """`A and B is not T` is `A and (not (B is T))`, and `not X is not T` is a double negation."""
    expression, expected, fragment = _PRECEDENCE[case]
    for engine, con in _engines():
        context = f"[{engine}] {expression}"
        answers, sql, raised = _run(con, expression)
        assert raised is None, f"{context}: raised {raised!r}"
        _assert_patients(answers, expected, context)
        assert fragment in sql, f"{context}: SQL is {sql}"
        # An `and` chain keeps BOTH conjuncts at the top level of the WHERE.
        if " and " in expression and not expression.startswith("not "):
            assert " AND " in sql.split("WHERE ", 1)[1], f"{context}: SQL is {sql}"


@pytest.mark.parametrize("case", sorted(_UNCHANGED))
def test_the_spellings_that_already_parsed_are_unchanged(case: str) -> None:
    """`is not null / true / false / empty` and the bare `is <Type>` answer as before."""
    expression, expected = _UNCHANGED[case]
    for engine, con in _engines():
        context = f"[{engine}] {expression}"
        answers, _, raised = _run(con, expression)
        assert raised is None, f"{context}: raised {raised!r}"
        _assert_patients(answers, expected, context)


@pytest.mark.parametrize(
    "expression", ["1 is not 5", "1 is not +", "1 is not ,", "1 is not", "1 is not )"]
)
def test_anything_else_after_is_not_is_a_typed_parse_error(expression: str) -> None:
    """The error still names what may follow `is not` and points at the offending token."""
    with pytest.raises(ParseError) as raised:
        parse_expression(expression)
    message = str(raised.value)
    assert "after 'is not'" in message, message
    assert "type specifier" in message, message
