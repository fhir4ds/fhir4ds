"""WP-23: a reference to a single-valued navigation define answers what the navigation answers inline.

`define Gen: Patient.gender` is a String in CQL (`gender` is 0..1 in the FHIR schema), but like every
navigation define it is STORED as a one-row list. FHIR4-105 taught three positions to read such a reference
as the navigation it names — binary operands, unary operands and function arguments. Every other position
still received the stored list: `year from "B"` (``define "B": Patient.birthDate``) answered null, a tuple
element carried ``["female"]``, a `let` or a `sort by` key carried the list, and so did a plain reference.

THE REFEREE IS PARITY, NOT A HAND-WRITTEN EXPECTATION: for every template the expression is translated and
executed twice — through the define reference and through the inline navigation — and the per-patient answers
must be equal on both engines. An error counts as an answer (the same error class on both sides is parity;
two templates in this file fail identically in both spellings for reasons of their own, recorded below).
The card also asks that the define spelling's SQL equal the inline spelling's; that is asserted too.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEADER = """library ScalarNavigationReference version '1.0'
using FHIR version '4.0.1'
context Patient
define "Gen": Patient.gender
define "B": Patient.birthDate
define "B2": "B"
define "Givens": Patient.name.given
"""

#: p1 has every field and three observations, p2 the other values and one observation, p3 nothing.
_RESOURCES = [
    ("p1", "Patient", "p1", {"resourceType": "Patient", "id": "p1", "gender": "female",
                             "birthDate": "1980-02-29", "active": True,
                             "name": [{"family": "A", "given": ["Joel", "Jim"]}]}),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2", "gender": "male",
                             "birthDate": "1990-06-15", "active": False,
                             "name": [{"family": "B", "given": ["Ann"]}]}),
    ("p3", "Patient", "p3", {"resourceType": "Patient", "id": "p3"}),
    ("o1", "Observation", "p1", {"resourceType": "Observation", "id": "o1", "status": "final",
                                 "valueInteger": 30, "subject": {"reference": "Patient/p1"}}),
    ("o2", "Observation", "p1", {"resourceType": "Observation", "id": "o2", "status": "final",
                                 "valueInteger": 20, "subject": {"reference": "Patient/p1"}}),
    ("o3", "Observation", "p1", {"resourceType": "Observation", "id": "o3", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p1"}}),
    ("o9", "Observation", "p2", {"resourceType": "Observation", "id": "o9", "status": "final",
                                 "valueInteger": 5, "subject": {"reference": "Patient/p2"}}),
]
_PATIENTS = ("p1", "p2", "p3")

#: group -> [(label, template)]. `{g}` = the gender source, `{b}` = the birthDate source, `{b2}` = the alias
#: define of the birthDate source. CQL braces inside a template are doubled.
_CARD = [
    ("year from the source", "year from {b}"),
    ("month from the source", "month from {b}"),
    ("year from the alias define", "year from {b2}"),
    ("tuple at a define root", "Tuple {{ g: {g}, id: 'x' }}"),
    ("tuple element in a query return", "First([Patient] P return Tuple {{ g: {g}, id: P.id }})"),
    ("let in a query", "First([Patient] P let G: {g} return Tuple {{ g: G }})"),
    ("let + sort by the let", "First([Patient] P let G: {g} sort by G return Tuple {{ g: G }})"),
]
_OTHER_POSITIONS = [
    ("plain reference", "{g}"),
    ("plain reference to the alias define", "{b2}"),
    ("if result", "if Patient.active then {g} else 'none'"),
    ("case result", "(case when Patient.active then {g} else 'none' end)"),
    ("query return", "First([Patient] P return {g})"),
    ("query return tuple", "First([Patient] P return Tuple {{ b: {b} }})"),
    ("let temporal", "First([Patient] P let Y: year from {b} return Tuple {{ y: Y }})"),
    ("where component", "First([Patient] P where year from {b} = 1980 return P.id)"),
    ("interval bound start", "start of Interval[{b}, {b}]"),
    ("interval bound end", "end of Interval[@1900-01-01, {b}]"),
    ("list selector element", "First({{{g}}})"),
    ("list selector singleton", "singleton from ({{{g}}})"),
    ("list selector combine", "Combine({{{g}}}, '')"),
    ("list selector exists", "exists({{{g}}})"),
    ("Message source", "Message({g}, false, '100', 'Warning', 'm')"),
    ("aggregate body", "First([Patient] P aggregate R starting '': {g})"),
    ("sort by (multi-row)", "[Observation] O sort by {g} return O.id"),
    ("sort by a component (multi-row)", "[Observation] O sort by year from {b} return O.id"),
]
_LIST_CONSUMERS = [
    ("exists", "exists {g}"),
    ("not exists", "not exists {g}"),
    ("Count", "Count({g})"),
    ("First", "First({g})"),
    ("Last", "Last({g})"),
    ("indexer", "{g}[0]"),
    ("contains", "{g} contains 'emale'"),
    ("in", "'female' in {g}"),
    ("Length", "Length({g})"),
    ("is null", "{g} is null"),
    ("is not null", "{g} is not null"),
    ("empty", "empty({g})"),
    ("distinct", "distinct {g}"),
]
_FHIR4_105_SITES = [
    ("binary =", "{g} = 'female'"),
    ("binary &", "{g} & 'x'"),
    ("binary date =", "{b} = @1980-02-29"),
    ("alias define date =", "{b2} = @1980-02-29"),
    ("unary not is null", "not {g} is null"),
    ("function Upper", "Upper({g})"),
    ("function Coalesce", "Coalesce({g}, 'none')"),
    ("function ToDate", "ToDate({b})"),
    ("function age", "CalculateAgeInYearsAt({b}, @2020-01-01)"),
    ("as String", "({g}) as String"),
    ("is String", "{g} is String"),
]
_LIST_OPERATORS = [
    ("union R", "{g} union {{'x'}}"),
    ("union L", "{{'x'}} union {g}"),
    ("union both", "{g} union {g}"),
    ("intersect R", "{g} intersect {{'female'}}"),
    ("intersect L", "{{'female'}} intersect {g}"),
    ("except R", "{g} except {{'female'}}"),
    ("except L", "{{'x'}} except {g}"),
    ("included in R", "{{'female'}} included in {g}"),
    ("included in L", "{g} included in {{'female'}}"),
    ("includes R", "{g} includes {{'female'}}"),
    ("includes L", "{{'female'}} includes {g}"),
    ("properly included in R", "{{'female'}} properly included in {g}"),
    ("properly includes L", "{g} properly includes {{'female'}}"),
    ("Tail", "Tail({g})"),
    ("Take", "Take({g}, 1)"),
    ("Skip", "Skip({g}, 1)"),
    ("IndexOf", "IndexOf({g}, 'female')"),
    ("flatten of a list of it", "flatten({{{{ {g} }}}})"),
    ("is List<String>", "{g} is List<String>"),
    ("as List<String>", "{g} as List<String>"),
    ("~ a list", "{g} ~ {{'female'}}"),
    ("= a list", "{g} = {{'female'}}"),
    ("a list =", "{{'female'}} = {g}"),
    ("!= a list", "{g} != {{'x'}}"),
    ("in the date list", "@1980-02-29 in {b}"),
    ("Count of the date", "Count({b})"),
    ("exists of the date", "exists {b}"),
    ("indexer on the date", "{b}[0]"),
    ("distinct of the date", "distinct {b}"),
    ("First of the date", "First({b})"),
    ("Last of the date", "Last({b})"),
    ("Min of the date", "Min({b})"),
    ("component of a selected element", "year from First({{{b}}})"),
    ("component of the indexer", "year from {b}[0]"),
    ("Count >= 1", "Count({g}) >= 1"),
]
#: A MULTI-valued navigation define is a list in CQL; nothing here may change how it is read.
_MULTI_VALUED_CONTROLS = [
    ("First of a multi-valued define", "First(\"Givens\")"),
    ("Combine of a multi-valued define", "Combine(\"Givens\", '|')"),
    ("Count of a multi-valued define", "Count(\"Givens\")"),
    ("exists of a multi-valued define", "exists \"Givens\""),
]
_GROUPS = {
    "the card's cases": _CARD,
    "other positions": _OTHER_POSITIONS,
    "list consumers": _LIST_CONSUMERS,
    "the FHIR4-105 sites (controls)": _FHIR4_105_SITES,
    "list operators": _LIST_OPERATORS,
    "multi-valued defines (controls)": _MULTI_VALUED_CONTROLS,
}
#: `{g}`, `{b}`, `{b2}` through the define reference / through the inline navigation.
_THROUGH_THE_DEFINE = {"g": '"Gen"', "b": '"B"', "b2": '"B2"'}
_THROUGH_THE_NAVIGATION = {"g": "Patient.gender", "b": "Patient.birthDate", "b2": "Patient.birthDate"}

#: Templates whose two spellings both FAIL, for a reason of their own that this card does not touch:
#: an aggregate body over a context navigation is rewritten against a row alias the recursion cannot see
#: (`Referenced table "P" not found`), in the inline spelling as much as through the define.
_BOTH_SPELLINGS_RAISE = {
    "aggregate body": "BinderException",
}
#: The ONE template whose two spellings differ in SQL by a single token: the projected column is aliased
#: `resource` through the define and `value` inline. The reference itself lowers identically; the alias is
#: chosen from the DEFINE's declared type (`define Gen: Patient.gender` is still filed `List<Any>`), which
#: is the definition-typing layer's to change, not this card's. Pinned so the difference cannot hide.
_ALIAS_ONLY_DIFFERENCE = {"if result"}
_COLUMN_ALIAS = re.compile(r"\) AS (?:resource|value) FROM ")


@contextmanager
def _python_connection():
    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    con = duckdb.connect()
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    try:
        yield con
    finally:
        con.close()


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    for resource_id, resource_type, patient_id, resource in _RESOURCES:
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [resource_id, resource_type, json.dumps(resource), patient_id],
        )


def _engines() -> Iterator[tuple[str, object]]:
    """The Python-supplement engine and the C++-only engine: the parity must hold on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            _load(con)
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
    """(the answer per patient, the define's SQL, the error class) of ``define "R": <expression>``.

    An error is one of the results this file compares, so it is returned, never raised.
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
    except Exception as error:  # an error is one of the results this file compares
        return None, None, type(error).__name__


def _norm(value: object) -> object:
    """Compare a list as a multiset (a list's element order is not a CQL guarantee) and JSON by content."""
    if isinstance(value, list):
        return sorted((_norm(item) for item in value), key=repr)
    if isinstance(value, dict):
        return ("json", {key: _norm(item) for key, item in sorted(value.items())})
    if isinstance(value, str) and value[:1] in "{[":
        try:
            return _norm(json.loads(value))
        except ValueError:
            return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _answer(answers: dict[str, object]) -> tuple[object, ...]:
    assert sorted(answers) == sorted(_PATIENTS), f"patients {sorted(answers)}"
    return tuple(_norm(answers[patient_id]) for patient_id in _PATIENTS)


def _spellings(template: str) -> tuple[str, str]:
    return template.format(**_THROUGH_THE_DEFINE), template.format(**_THROUGH_THE_NAVIGATION)


def _templates(group: str) -> list[tuple[str, str]]:
    return _GROUPS[group]


_ALL_GROUPS = sorted(_GROUPS)
_PARITY_GROUPS = [group for group in _ALL_GROUPS if group != "multi-valued defines (controls)"]


@pytest.mark.parametrize("group", _PARITY_GROUPS)
def test_the_define_spelling_answers_what_the_navigation_answers_inline(group) -> None:
    templates = _templates(group)
    for engine, con in _engines():
        for label, template in templates:
            through_define, through_navigation = _spellings(template)
            define_answers, _, define_error = _run(con, through_define)
            inline_answers, _, inline_error = _run(con, through_navigation)
            context = f"[{engine}] {label}: {through_define!r} vs {through_navigation!r}"
            if label in _BOTH_SPELLINGS_RAISE:
                # parity here is that BOTH spellings fail the same way
                assert define_error == inline_error == _BOTH_SPELLINGS_RAISE[label], context
                continue
            assert define_error is None, f"{context}: the define spelling raised {define_error}"
            assert inline_error is None, f"{context}: the inline spelling raised {inline_error}"
            got, want = _answer(define_answers), _answer(inline_answers)
            assert got == want, f"{context}: through the define {got!r}, inline {want!r}"


@pytest.mark.parametrize("group", _PARITY_GROUPS)
def test_the_define_spelling_lowers_as_the_navigation_lowers_inline(group) -> None:
    """The card's second referee: the define spelling's SQL equals the inline spelling's SQL."""
    templates = _templates(group)
    for engine, con in _engines():
        for label, template in templates:
            if label in _BOTH_SPELLINGS_RAISE:
                continue
            through_define, through_navigation = _spellings(template)
            _, define_sql, define_error = _run(con, through_define)
            _, inline_sql, inline_error = _run(con, through_navigation)
            context = f"[{engine}] {label}: {through_define!r} vs {through_navigation!r}"
            assert define_error is None and inline_error is None, context
            if label in _ALIAS_ONLY_DIFFERENCE:
                # the reference lowers identically; the projected column is named after the DEFINE's
                # declared type, which this card does not change — pinned so the difference is seen
                assert define_sql != inline_sql, f"{context}: the two spellings now lower identically"
                assert _COLUMN_ALIAS.sub(") AS <column> FROM ", define_sql) == _COLUMN_ALIAS.sub(
                    ") AS <column> FROM ", inline_sql
                ), f"{context}:\n  define: {define_sql!r}\n  inline: {inline_sql!r}"
                continue
            assert define_sql == inline_sql, f"{context}:\n  define: {define_sql!r}\n  inline: {inline_sql!r}"


#: the card's own cases, by value (p1, p2, p3)
_CARD_VALUES = [
    ("year from {b}", (1980, 1990, None)),
    ("Tuple {{ g: {g}, id: 'x' }}",
     (("json", {"g": "female", "id": "x"}), ("json", {"g": "male", "id": "x"}),
      ("json", {"g": None, "id": "x"}))),
    ("First([Patient] P return Tuple {{ g: {g}, id: P.id }})",
     (("json", {"g": "female", "id": "p1"}), ("json", {"g": "male", "id": "p2"}),
      ("json", {"g": None, "id": "p3"}))),
    ("First([Patient] P let G: {g} return Tuple {{ g: G }})",
     (("json", {"g": "female"}), ("json", {"g": "male"}), ("json", {"g": None}))),
    ("First([Patient] P let G: {g} sort by G return Tuple {{ g: G }})",
     (("json", {"g": "female"}), ("json", {"g": "male"}), ("json", {"g": None}))),
    ("[Observation] O sort by {g} return O.id", (["o1", "o2", "o3"], ["o9"], [])),
    ("[Observation] O sort by year from {b} return O.id", (["o1", "o2", "o3"], ["o9"], [])),
]


@pytest.mark.parametrize(("template", "expected"), _CARD_VALUES, ids=[t[0] for t in _CARD_VALUES])
def test_the_card_cases_by_value(template: str, expected: tuple[object, ...]) -> None:
    for engine, con in _engines():
        through_define, _ = _spellings(template)
        answers, _, error = _run(con, through_define)
        assert error is None, f"[{engine}] {through_define!r}: raised {error}"
        got = _answer(answers)
        want = tuple(_norm(item) for item in expected)
        assert got == want, f"[{engine}] {through_define!r}: answered {got!r}, expected {want!r}"


def test_a_multi_valued_navigation_define_is_still_read_as_its_list() -> None:
    """`define "Givens": Patient.name.given` is a List<String> in CQL: the consumers keep the list."""
    for engine, con in _engines():
        for label, expression in _templates("multi-valued defines (controls)"):
            if label.endswith("First of a multi-valued define"):
                expected = ("Joel", "Ann", None)
            elif label.endswith("Combine of a multi-valued define"):
                expected = ("Joel|Jim", "Ann", None)
            elif label.endswith("Count of a multi-valued define"):
                expected = (2, 1, 0)
            else:
                expected = (True, True, False)
            answers, _, error = _run(con, expression)
            assert error is None, f"[{engine}] {label}: raised {error}"
            got = _answer(answers)
            assert got == expected, f"[{engine}] {label}: answered {got!r}, expected {expected!r}"
