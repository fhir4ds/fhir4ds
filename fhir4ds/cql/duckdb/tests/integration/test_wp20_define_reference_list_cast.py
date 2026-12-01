"""WP-20 — ``as List<T>`` / ``is List<T>`` on a define reference answers from the define's type.

A define reference has one declared CQL type, so ``"G" is List<String>`` is a static question
and ``"G" as List<String>`` is the define's LIST — the value its CTE already holds. The lowering
this replaces re-translated the define's BODY as a scalar, i.e. its FIRST element, and tested
that:

- a navigation define for a patient without the element (``define "G": Patient.name.given``,
  no names): ``"G" is List<String>`` answered FALSE and ``"G" as List<String>`` NULL, although
  an empty list IS a ``List<String>`` — only null is not (CQL 1.5 §Is);
- an element-rows define (``define "Ids": [Observation] O return O.id``): "More than one row
  returned by a subquery", or silently the first row (``"Statuses" as List<String>`` → 'final');
- a resource define (``define "Obs": [Observation]``): a binder error.

The four libraries are separate so that each spelling fails on the old lowering for its own
reason (a runtime error in one define would otherwise hide every other answer). Values only,
both engines. Nothing about a define's TYPE is pinned here: typing is FHIR4-89/106's, this
file only reads what the reference answers.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_GIVEN = {"p1": ["Jane", "Ann"], "p3": ["Zoe"]}
_IDS = {"p1": ["o1", "o2"], "p3": ["o3"]}
_STATUSES = {"p1": ["amended", "final"], "p3": ["final"]}

_FIXTURE = (
    ("p1", "Patient", {
        "resourceType": "Patient", "id": "p1", "gender": "female", "active": True,
        "birthDate": "1980-02-29",
        "name": [{"family": "Doe", "given": _GIVEN["p1"], "prefix": ["Dr"]}],
    }, "p1"),
    ("p2", "Patient", {"resourceType": "Patient", "id": "p2"}, "p2"),
    ("p3", "Patient", {
        "resourceType": "Patient", "id": "p3", "gender": "male",
        "name": [{"family": "Roe", "given": _GIVEN["p3"]}],
    }, "p3"),
    ("o1", "Observation", {"resourceType": "Observation", "id": "o1", "status": "final"}, "p1"),
    ("o2", "Observation", {"resourceType": "Observation", "id": "o2", "status": "amended"}, "p1"),
    ("o3", "Observation", {"resourceType": "Observation", "id": "o3", "status": "final"}, "p3"),
)

_PATIENTS = ("p1", "p2", "p3")

#: Every library defines the same sources.
_SOURCES = """parameter "P List" List<Integer> default {1, 2}
parameter "Q List" List<Integer>
parameter "S List" List<String> default {'a'}
define "G": Patient.name.given
define "Alias": "G"
define "Names": Patient.name
define "Lit": {1, 2, 3}
define "NL": null as List<String>
define "EL": {} as List<Integer>
define "Ids": [Observation] O return O.id
define "Statuses": [Observation] O return O.status
define "IdList": [Observation] O return O.id as String
define "Obs": [Observation]
"""

# column -> patient -> answer. Lists are compared as sets (a list's order is not a CQL
# guarantee); JSON elements are compared after parsing.
_STORED = {
    # a navigation define, by reference and through a define alias
    "AsG": {"p1": ["Ann", "Jane"], "p2": [], "p3": ["Zoe"]},
    "IsG": {"p1": True, "p2": True, "p3": True},
    "AsGWrong": {"p1": None, "p2": None, "p3": None},
    "IsGWrong": {"p1": False, "p2": False, "p3": False},
    "AsAlias": {"p1": ["Ann", "Jane"], "p2": [], "p3": ["Zoe"]},
    "IsAlias": {"p1": True, "p2": True, "p3": True},
    # a navigation of a complex type
    "AsNames": {
        "p1": [{"family": "Doe", "given": ["Jane", "Ann"], "prefix": ["Dr"]}],
        "p2": [],
        "p3": [{"family": "Roe", "given": ["Zoe"]}],
    },
    "IsNames": {"p1": True, "p2": True, "p3": True},
    "AsNamesWrong": {"p1": None, "p2": None, "p3": None},
    "IsNamesWrong": {"p1": False, "p2": False, "p3": False},
    # a literal list, a typed null and a typed empty list keep their answers
    "AsLit": {"p1": [1, 2, 3], "p2": [1, 2, 3], "p3": [1, 2, 3]},
    "IsLit": {"p1": True, "p2": True, "p3": True},
    "AsLitWrong": {"p1": None, "p2": None, "p3": None},
    "IsLitWrong": {"p1": False, "p2": False, "p3": False},
    "AsLitAny": {"p1": [1, 2, 3], "p2": [1, 2, 3], "p3": [1, 2, 3]},
    "IsLitAny": {"p1": True, "p2": True, "p3": True},
    "AsNL": {"p1": None, "p2": None, "p3": None},
    "IsNL": {"p1": False, "p2": False, "p3": False},
    "IsNLInteger": {"p1": False, "p2": False, "p3": False},
    # null is not even `Any`; an empty list is.
    "IsNLAny": {"p1": False, "p2": False, "p3": False},
    "AsEL": {"p1": [], "p2": [], "p3": []},
    "IsEL": {"p1": True, "p2": True, "p3": True},
    "AsELWrong": {"p1": None, "p2": None, "p3": None},
    "IsELWrong": {"p1": False, "p2": False, "p3": False},
    "IsELAny": {"p1": True, "p2": True, "p3": True},
    # parameters carry a declared type too
    "AsP": {"p1": [1, 2], "p2": [1, 2], "p3": [1, 2]},
    "IsP": {"p1": True, "p2": True, "p3": True},
    "AsPWrong": {"p1": None, "p2": None, "p3": None},
    "IsPWrong": {"p1": False, "p2": False, "p3": False},
    "AsS": {"p1": ["a"], "p2": ["a"], "p3": ["a"]},
    "IsS": {"p1": True, "p2": True, "p3": True},
    # the inline spelling (FHIR4-90) and the typed literals (CQL-05) are the controls
    "InlineAsGiven": {"p1": ["Ann", "Jane"], "p2": [], "p3": ["Zoe"]},
    "InlineIsWrong": {"p1": False, "p2": False, "p3": False},
    "InlineEmptyIs": {"p1": True, "p2": True, "p3": True},
    "InlineNullIs": {"p1": False, "p2": False, "p3": False},
    "InlineEmptyAs": {"p1": [], "p2": [], "p3": []},
    "InlineNullAs": {"p1": None, "p2": None, "p3": None},
}
_STORED_EXPRESSIONS = {
    "AsG": '"G" as List<String>',
    "IsG": '"G" is List<String>',
    "AsGWrong": '"G" as List<Integer>',
    "IsGWrong": '"G" is List<Integer>',
    "AsAlias": '"Alias" as List<String>',
    "IsAlias": '"Alias" is List<String>',
    "AsNames": '"Names" as List<FHIR.HumanName>',
    "IsNames": '"Names" is List<FHIR.HumanName>',
    "AsNamesWrong": '"Names" as List<String>',
    "IsNamesWrong": '"Names" is List<String>',
    "AsLit": '"Lit" as List<Integer>',
    "IsLit": '"Lit" is List<Integer>',
    "AsLitWrong": '"Lit" as List<String>',
    "IsLitWrong": '"Lit" is List<String>',
    "AsLitAny": '"Lit" as List<Any>',
    "IsLitAny": '"Lit" is List<Any>',
    "AsNL": '"NL" as List<String>',
    "IsNL": '"NL" is List<String>',
    "IsNLInteger": '"NL" is List<Integer>',
    "IsNLAny": '"NL" is List<Any>',
    "AsEL": '"EL" as List<Integer>',
    "IsEL": '"EL" is List<Integer>',
    "AsELWrong": '"EL" as List<String>',
    "IsELWrong": '"EL" is List<String>',
    "IsELAny": '"EL" is List<Any>',
    "AsP": '"P List" as List<Integer>',
    "IsP": '"P List" is List<Integer>',
    "AsPWrong": '"P List" as List<String>',
    "IsPWrong": '"P List" is List<String>',
    "AsS": '"S List" as List<String>',
    "IsS": '"S List" is List<String>',
    "InlineAsGiven": 'Patient.name.given as List<String>',
    "InlineIsWrong": 'Patient.name.given is List<Integer>',
    # the typed empty list is a list. (An UNTYPED `{}` is `List<Any>`, so `{} is List<Integer>`
    # is FALSE — the same before and after this fix.)
    "InlineEmptyIs": '({} as List<Integer>) is List<Integer>',
    "InlineNullIs": '(null as List<Integer>) is List<Integer>',
    "InlineEmptyAs": '{} as List<Integer>',
    "InlineNullAs": '(null as List<Integer>) as List<Integer>',
}
assert set(_STORED) == set(_STORED_EXPRESSIONS)

#: consumers of the cast — a list wherever it is read
_CONSUMER_EXPRESSIONS = {
    "CountAsG": 'Count("G" as List<String>)',
    "AsGNotNull": '("G" as List<String>) is not null',
    "AsNLNull": '("NL" as List<String>) is null',
}
_CONSUMER = {
    "CountAsG": {"p1": 2, "p2": 0, "p3": 1},
    "AsGNotNull": {"p1": True, "p2": True, "p3": True},
    "AsNLNull": {"p1": True, "p2": True, "p3": True},
}

_ROWS = {
    "AsIds": {"p1": _IDS["p1"], "p2": [], "p3": _IDS["p3"]},
    "IsIds": {"p1": True, "p2": True, "p3": True},
    "AsIdsWrong": {"p1": None, "p2": None, "p3": None},
    "IsIdsWrong": {"p1": False, "p2": False, "p3": False},
    "AsStatuses": {"p1": _STATUSES["p1"], "p2": [], "p3": _STATUSES["p3"]},
    "IsStatuses": {"p1": True, "p2": True, "p3": True},
    "AsIdList": {"p1": _IDS["p1"], "p2": [], "p3": _IDS["p3"]},
    "IsIdList": {"p1": True, "p2": True, "p3": True},
}
_ROWS_EXPRESSIONS = {
    "AsIds": '"Ids" as List<String>',
    "IsIds": '"Ids" is List<String>',
    "AsIdsWrong": '"Ids" as List<Integer>',
    "IsIdsWrong": '"Ids" is List<Integer>',
    "AsStatuses": '"Statuses" as List<String>',
    "IsStatuses": '"Statuses" is List<String>',
    "AsIdList": '"IdList" as List<String>',
    "IsIdList": '"IdList" is List<String>',
    "Nested": 'exists([Observation] O where ("Ids" as List<String>) is not null)',
}
# the cast is the list wherever it is read
_ROWS["Nested"] = {"p1": True, "p2": False, "p3": True}
assert set(_ROWS) == set(_ROWS_EXPRESSIONS)

_RESOURCE_EXPRESSIONS = {
    "CountObs": 'Count("Obs" as List<FHIR.Observation>)',
    "IsObs": '"Obs" is List<FHIR.Observation>',
    "IsObsWrong": '"Obs" is List<String>',
    "ObsNotNull": '("Obs" as List<FHIR.Observation>) is not null',
}
_RESOURCE = {
    "CountObs": {"p1": 2, "p2": 0, "p3": 1},
    "IsObs": {"p1": True, "p2": True, "p3": True},
    "IsObsWrong": {"p1": False, "p2": False, "p3": False},
    # the same as the bare `"Obs" is not null`: for a RESOURCE define that test is existential
    # (the standing eCQM doctrine), and a consumer sees the cast as the reference
    "ObsNotNull": {"p1": True, "p2": False, "p3": True},
}

#: A strict cast never raises for a value that IS the type — null included.
_STRICT_OK_EXPRESSIONS = {
    "CastG": 'cast "G" as List<String>',
    "CastNL": 'cast "NL" as List<String>',
    "CastEL": 'cast "EL" as List<Integer>',
    "CastIds": 'cast "Ids" as List<String>',
}
_STRICT_OK = {
    "CastG": _STORED["AsG"],
    "CastNL": {"p1": None, "p2": None, "p3": None},
    "CastEL": {"p1": [], "p2": [], "p3": []},
    "CastIds": _ROWS["AsIds"],
}

#: A strict cast to a type the define does not have raises — by reference as inline.
_STRICT_BAD = (
    'cast "G" as List<Integer>',
    'cast "Lit" as List<String>',
    'cast "Ids" as List<Integer>',
    'cast Patient.name.given as List<Integer>',
)


def _library(defines: dict[str, str]) -> str:
    body = "\n".join(f'define "{name}": {expression}' for name, expression in defines.items())
    return (
        "library DefineReferenceListCast version '1.0'\nusing FHIR version '4.0.1'\n"
        "context Patient\n" + _SOURCES + body + "\n"
    )


def _as_sets(value: object) -> object:
    """A list as a sorted list of its elements; a JSON-text element after parsing."""
    if not isinstance(value, list):
        return value
    items: list[object] = []
    for element in value:
        if isinstance(element, str) and element[:1] in "{[":
            element = json.loads(element)
        items.append(json.dumps(element, sort_keys=True) if isinstance(element, dict) else element)
    return sorted(items, key=lambda item: (str(type(item)), str(item)))


def _expected_as_sets(expected: dict[str, object]) -> dict[str, object]:
    return {patient: _as_sets(value) for patient, value in expected.items()}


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
            for resource_id, resource_type, resource, patient_id in _FIXTURE:
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [resource_id, resource_type, json.dumps(resource), patient_id],
                )
            yield label, con


def _population(con, text: str, columns: dict[str, str]) -> tuple[dict[str, dict[str, object]], str]:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(text)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns=columns, parameters={"Q List": []}
    )
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers: dict[str, dict[str, object]] = {column: {} for column in columns}
    for row in cursor.fetchall():
        for column in columns:
            answers[column][str(row[0])] = _as_sets(row[names.index(column)])
    return answers, sql


def _run(con, defines: dict[str, str]) -> dict[str, dict[str, object]]:
    columns = {name: name for name in defines}
    answers, _ = _population(con, _library(defines), columns)
    return answers


@pytest.mark.parametrize("column", sorted(_STORED))
def test_a_stored_list_reference_answers_from_its_type(column: str) -> None:
    for label, con in _engines():
        got = _run(con, _STORED_EXPRESSIONS)[column]
        assert got == _expected_as_sets(_STORED[column]), f"[{label}] {column}: {got}"


@pytest.mark.parametrize("column", sorted(_CONSUMER))
def test_consumers_read_the_define_s_list(column: str) -> None:
    for label, con in _engines():
        got = _run(con, _CONSUMER_EXPRESSIONS)[column]
        assert got == _CONSUMER[column], f"[{label}] {column}: {got}"


@pytest.mark.parametrize("column", sorted(_ROWS))
def test_an_element_rows_reference_is_its_list(column: str) -> None:
    for label, con in _engines():
        got = _run(con, _ROWS_EXPRESSIONS)[column]
        assert got == _expected_as_sets(_ROWS[column]), f"[{label}] {column}: {got}"


@pytest.mark.parametrize("column", sorted(_RESOURCE))
def test_a_resource_reference_is_its_list(column: str) -> None:
    for label, con in _engines():
        got = _run(con, _RESOURCE_EXPRESSIONS)[column]
        assert got == _RESOURCE[column], f"[{label}] {column}: {got}"


@pytest.mark.parametrize("column", sorted(_STRICT_OK))
def test_a_strict_cast_to_the_define_s_own_type_never_raises(column: str) -> None:
    for label, con in _engines():
        got = _run(con, _STRICT_OK_EXPRESSIONS)[column]
        assert got == _expected_as_sets(_STRICT_OK[column]), f"[{label}] {column}: {got}"


@pytest.mark.parametrize("expression", _STRICT_BAD)
def test_a_strict_cast_to_a_type_the_define_does_not_have_raises(expression: str) -> None:
    for label, con in _engines():
        with pytest.raises(duckdb.InvalidInputException, match="CQL strict cast failed"):
            _run(con, {"Result": expression}), f"[{label}] {expression} did not raise"


def test_the_first_element_of_an_element_rows_list_is_one_of_its_rows() -> None:
    """A list's ORDER is not a CQL guarantee, so the first element is asserted by membership."""
    for label, con in _engines():
        got = _run(con, {"FirstId": 'First("Ids" as List<String>)'})["FirstId"]
        assert got["p1"] in _IDS["p1"], f"[{label}] p1: {got['p1']!r}"
        assert got["p2"] is None, f"[{label}] p2: {got['p2']!r}"
        assert got["p3"] == "o3", f"[{label}] p3: {got['p3']!r}"


def _cte(sql: str, name: str) -> str:
    """The text of one definition's CTE, from its name to the matching bracket."""
    start = sql.index(f'"{name}" AS ')
    open_at = sql.index("(", start)
    depth = 0
    for position in range(open_at, len(sql)):
        if sql[position] == "(":
            depth += 1
        elif sql[position] == ")":
            depth -= 1
            if depth == 0:
                return sql[start : position + 1]
    raise AssertionError(f"unbalanced CTE {name}")


def test_a_reference_reads_the_define_s_list_not_its_first_element() -> None:
    """No reference is lowered to a scalar of the define's body any more."""
    defines = {"AsG": _STORED_EXPRESSIONS["AsG"], "IsG": _STORED_EXPRESSIONS["IsG"],
               "AsIds": _ROWS_EXPRESSIONS["AsIds"], "IsIds": _ROWS_EXPRESSIONS["IsIds"]}
    for label, con in _engines():
        _, sql = _population(con, _library(defines), {name: name for name in defines})
        for name, source in (("AsG", '"G"'), ("IsG", '"G"'), ("AsIds", '"Ids"'), ("IsIds", '"Ids"')):
            own = _cte(sql, name)
            # an element-rows list is read through its one shared evaluation (FHIR4-109)
            reads = (f"FROM {source} AS ", 'FROM "_cse_deflist_' + source.strip('"') + '_')
            assert any(read in own for read in reads), f"[{label}] {name} does not read {source}:\n{own}"
            assert "resourceType" not in own, f"[{label}] {name} tests an element's JSON:\n{own}"
        assert "IS NOT NULL" in _cte(sql, "IsG"), f"[{label}] IsG is not a null test"
        assert "IS NOT NULL" in _cte(sql, "IsIds"), f"[{label}] IsIds is not a null test"


def test_rows_that_each_carry_a_tuple_are_gathered_into_one_list() -> None:
    """The rows-to-list helper must not mistake "each row holds an array" for "already a list".

    A tuple selector (``return { L.id, L.status }``) lowers to one ARRAY per row. Those rows are
    still a row collection: the helper gathers them into ONE list element per row. A first draft
    of this card widened the helper's idempotence guard to any array projection; on the US-Core
    measure NHSNGLYCEMICCONTROL that turned the define "SDE Location" into a first-row-only
    scalar subquery (the measure SQL diff caught it; nothing reads that define, so no answer
    moved). The helper is not touched by this card - this test says why.
    """
    from fhir4ds.cql.translator.expressions._utils import _coerce_query_rows_to_list
    from fhir4ds.cql.translator.types import (
        SQLAlias,
        SQLArray,
        SQLFunctionCall,
        SQLIdentifier,
        SQLLiteral,
        SQLQualifiedIdentifier,
        SQLSelect,
        SQLSubquery,
    )

    def field(name: str) -> SQLFunctionCall:
        return SQLFunctionCall(
            name="fhirpath_text",
            args=[SQLQualifiedIdentifier(parts=["L", "value"]), SQLLiteral(value=name)],
        )

    rows = SQLSubquery(query=SQLSelect(
        columns=[SQLAlias(
            expr=SQLArray(elements=[field("id"), field("status")]), alias="__cql_list_value",
        )],
        from_clause=SQLAlias(expr=SQLIdentifier(name="Locs", quoted=True), alias="L"),
        distinct=True,
    ))

    gathered = _coerce_query_rows_to_list(rows)
    sql = gathered.to_sql()
    assert gathered is not rows, "rows that each carry a tuple were left as a first-row scalar subquery"
    assert "list(" in sql and "_cql_list_source" in sql, sql
    # Its own output IS a list value: applying it again changes nothing.
    assert _coerce_query_rows_to_list(gathered) is gathered
