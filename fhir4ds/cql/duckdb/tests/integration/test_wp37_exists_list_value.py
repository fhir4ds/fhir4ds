"""WP-37 — `exists` reads a list VALUE by its content, whatever produces the list.

CQL 1.5 Appendix B Exists: true when the list has any non-null element — an empty list is
false, a list of only nulls is false, a null list is false. `empty` is the mirror (and a null
list stays null, FHIR4-75).

The `exists` lowering (`expressions/_lists.py::_translate_exists_expression`) knew a list by
its AST shape — a literal, an `as List<T>` cast, a define whose metadata says stored-list — and
by four function names. Every other list fell through to the scalar default `<source> IS NOT
NULL`, which is TRUE for an empty list. So each list that arrived through a function was wrong
in all three spellings (`exists(X)`, `exists X`, `X.exists()`), and so were `not exists(X)` and
`X.empty()`:

    exists(distinct ({} as List<Integer>))            True    (false)
    exists(Take({null}, 1))                           True    (false)
    exists(Take({1, 2}, 0))                           True    (false)
    exists(({1, 2}) intersect {3})                    True    (false)
    exists(collapse ({} as List<Interval<Integer>>))  True    (false)
    exists("E List")  — an empty list parameter       True    (false)

and a non-empty list was TRUE only by accident. The shape of the source decides the reading:
a list VALUE is `list_count`, a row-shaped source (a retrieve, a query's rows) is `EXISTS`, a
scalar keeps `IS NOT NULL`. Values on both engines.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_PATIENTS = ("p1", "p2")

_HEADER = """library ExistsListValue version '1.0'
using FHIR version '4.0.1'
context Patient
parameter "E List" List<Integer> default {} as List<Integer>
parameter "N List" List<Integer> default {3, 4, 5}
define "Empty": {} as List<Integer>
define "Nums": {1, 2}
define "Ids": ([Condition] C return C.id) X
define "NoIds": ([Condition] C where C.id = 'nope' return C.id) X
define "Obs": [Observation]
define "Givens": Patient.name.given
"""

#: p1 carries the data (names, one Condition, one Observation); p2 is a bare patient.
_RESOURCES: tuple[tuple[str, str, dict[str, object]], ...] = (
    ("p1", "Patient", {
        "resourceType": "Patient", "id": "p1",
        "name": [{"family": "Montavon", "given": ["Joel", "Jim"]}],
    }),
    ("p2", "Patient", {"resourceType": "Patient", "id": "p2"}),
    ("c1", "Condition", {
        "resourceType": "Condition", "id": "c1",
        "subject": {"reference": "Patient/p1"}, "clinicalStatus": {
            "coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                        "code": "active"}],
        },
    }),
    ("c2", "Condition", {
        "resourceType": "Condition", "id": "c2", "subject": {"reference": "Patient/p1"},
    }),
    ("c3", "Condition", {
        "resourceType": "Condition", "id": "c3", "subject": {"reference": "Patient/p1"},
    }),
    ("o1", "Observation", {
        "resourceType": "Observation", "id": "o1", "status": "final",
        "code": {"text": "a code"}, "subject": {"reference": "Patient/p1"},
    }),
)

#: A list VALUE -> its source -> `exists` for (p1, p2). Read by content: `list_count`.
_LIST_VALUES: dict[str, tuple[str, bool, bool]] = {
    # literals — the spellings the official fixtures pin; unchanged controls
    "a non-empty literal": ("{1, 2}", True, True),
    "an empty literal": ("{}", False, False),
    "a literal of nulls": ("{null}", False, False),
    "a typed empty list": ("({} as List<Integer>)", False, False),
    "a null list": ("(null as List<Integer>)", False, False),
    # the defect: a list VALUE that arrives through a function
    "distinct of a typed empty list": ("distinct ({} as List<Integer>)", False, False),
    "distinct of a non-empty list": ("distinct {1, 2}", True, True),
    "distinct of a null list": ("distinct (null as List<Integer>)", False, False),
    "Take keeping nothing": ("Take({1, 2}, 0)", False, False),
    "Take keeping one": ("Take({1, 2}, 1)", True, True),
    "Take keeping only a null": ("Take({null}, 1)", False, False),
    "Tail of one element": ("Tail({1})", False, False),
    "Skip past the end": ("Skip({1, 2}, 2)", False, False),
    "intersect with nothing in common": ("({1, 2}) intersect {3}", False, False),
    "union of two empty lists": (
        "({} as List<Integer>) union ({} as List<Integer>)", False, False,
    ),
    "except removing everything": ("({1, 2}) except {1, 2}", False, False),
    "flatten of empty lists": ("flatten({{}, {}})", False, False),
    "flatten of nested lists": ("flatten({{1}, {2}})", True, True),
    "collapse of an empty list": ("collapse ({} as List<Interval<Integer>>)", False, False),
    "collapse of an interval": ("collapse {Interval[1, 3]}", True, True),
    # a JSON-array TEXT source: parsed to a list before it is counted
    "expand of an interval": ("expand Interval[@2024-01-01, @2024-01-02] per day", True, True),
    # a list parameter (WP-33: a reference is its list, in every binding)
    "an empty list parameter": ('"E List"', False, False),
    "a non-empty list parameter": ('"N List"', True, True),
    # list-valued defines — unchanged controls
    "a stored-list define, empty": ('"Empty"', False, False),
    "a stored-list define, non-empty": ('"Nums"', True, True),
    "a navigation with data": ("Patient.name.given", True, False),
}

#: A ROW-shaped source -> its source -> `exists` for (p1, p2). Read by row presence: `EXISTS`.
_ROW_SOURCES: dict[str, tuple[str, bool, bool]] = {
    "an element-rows define with rows": ('"Ids"', True, False),
    "an element-rows define without rows": ('"NoIds"', False, False),
    "a resource define": ('"Obs"', True, False),
    "a retrieve": ("[Condition]", True, False),
    "a retrieve matching nothing": ("[Condition] C where C.id = 'nope'", False, False),
    "a query with rows": ("(from ({1, 2, 3}) X where X > 2 return X)", True, True),
    "a query without rows": ("(from ({1, 2, 3}) X where X > 9 return X)", False, False),
}

#: A scalar is implicitly promoted to a one-element list: `IS NOT NULL` stays the right reading.
_SCALARS: dict[str, tuple[str, bool, bool]] = {
    "a scalar": ("5", True, True),
}

#: A source that is NULL once it is translated (`distinct` folds a null list away, a null cast is
#: null) has nothing to count: `exists` is the literal FALSE — "if the argument is null, the result
#: is false" — with no runtime test at all.
_FOLDS_TO_NULL_SCALAR: dict[str, tuple[str, bool, bool]] = {
    "a null scalar": ("(null as Integer)", False, False),
}

_EVERY_SOURCE = {**_LIST_VALUES, **_ROW_SOURCES, **_SCALARS, **_FOLDS_TO_NULL_SCALAR}

#: The list values among the sources that fold to NULL when translated.
_FOLDS_TO_NULL_LIST = frozenset({"distinct of a null list"})

#: `empty` of a null list is null (FHIR4-75), which a Boolean define reports as FALSE.
_NULL_LISTS = frozenset({"a null list", "distinct of a null list"})

#: `X.exists()` is typed by its SOURCE's row shape (`inference.py`, fhir4ds lane), so over a
#: set operation — and over any row-shaped source — the method spelling reports a one-element
#: LIST `[true]`. Pinned below as a strict xfail; the other spellings are not affected.
_METHOD_FORM_TYPED_BY_SOURCE = frozenset({"union of two empty lists"})

_SPELLINGS = {
    "exists(X)": lambda source: f"exists({source})",
    "exists X": lambda source: f"exists ({source})",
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
    """The Python-supplement engine and the C++-only engine: the lowering must hold on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            for resource_id, resource_type, resource in _RESOURCES:
                patient_id = "p2" if resource_id == "p2" else "p1"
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


def _run(con, expression: str, parameters: dict[str, object] | None = None,
         extra: str = "") -> tuple[dict[str, object], str]:
    """(the answer per patient, the define's SQL) of `define "R": <expression>`."""
    sql = _population_sql(con, expression, parameters, extra)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers = {str(row[0]): row[names.index("R")] for row in cursor.fetchall()}
    return answers, _define_sql(sql)


def _population_sql(con, expression: str, parameters: dict[str, object] | None = None,
                    extra: str = "") -> str:
    """The population SQL of `define "R": <expression>`."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEADER + extra + f'define "R": {expression}\n')
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"}, parameters=parameters or {}
    )


def _assert_patients(answers: dict[str, object], expected: tuple[bool, bool], context: str):
    assert sorted(answers) == sorted(_PATIENTS), f"{context}: patients {sorted(answers)}"
    for patient_id, want in zip(_PATIENTS, expected, strict=True):
        assert answers[patient_id] is want, (
            f"{context}: {patient_id} answered {answers[patient_id]!r}, expected {want!r}"
        )


def _expected_exists(entry: tuple[str, bool, bool]) -> tuple[bool, bool]:
    return entry[1], entry[2]


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("case", sorted(_LIST_VALUES))
def test_exists_reads_a_list_value_by_its_content(case: str, spelling: str) -> None:
    """Empty, null-only and null lists are false; any non-null element is true — whatever
    function, parameter or define carries the list."""
    source, p1, p2 = _LIST_VALUES[case]
    expression = _SPELLINGS[spelling](source)
    for label, con in _engines():
        answers, define_sql = _run(con, expression)
        context = f"[{label}] {case}: {expression}"
        _assert_patients(answers, (p1, p2), context)
        assert "IS NOT NULL" not in define_sql, f"{context}: the list was tested for null"
        if case in _FOLDS_TO_NULL_LIST:
            # Nothing to count: the literal FALSE, with no runtime test.
            assert "TRY_CAST(FALSE AS BOOLEAN) AS value" in define_sql, f"{context}: {define_sql}"
            assert "list_count(" not in define_sql, f"{context}: {define_sql}"
        else:
            assert "list_count(" in define_sql, f"{context}: the list was not counted"


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("case", sorted(_ROW_SOURCES))
def test_exists_keeps_the_row_reading_for_row_sources(case: str, spelling: str) -> None:
    """A retrieve, a resource define, a query's rows: row presence, as before."""
    source, p1, p2 = _ROW_SOURCES[case]
    expression = _SPELLINGS[spelling](source)
    for label, con in _engines():
        answers, define_sql = _run(con, expression)
        context = f"[{label}] {case}: {expression}"
        _assert_patients(answers, (p1, p2), context)
        assert "EXISTS (" in define_sql, f"{context}: the rows were not read with EXISTS"
        assert "IS NOT NULL" not in define_sql, f"{context}: the rows were tested for null"


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("case", sorted(_SCALARS))
def test_exists_of_a_scalar_keeps_the_null_test(case: str, spelling: str) -> None:
    """A scalar is a one-element list: present is true."""
    source, p1, p2 = _SCALARS[case]
    expression = _SPELLINGS[spelling](source)
    for label, con in _engines():
        answers, define_sql = _run(con, expression)
        _assert_patients(answers, (p1, p2), f"[{label}] {case}: {expression}")
        assert "IS NOT" in define_sql, f"[{label}] {case}: {expression}: {define_sql}"


@pytest.mark.parametrize("spelling", sorted(_SPELLINGS))
@pytest.mark.parametrize("case", sorted(_FOLDS_TO_NULL_SCALAR))
def test_exists_of_a_source_that_folds_to_null_is_the_literal_false(case: str, spelling: str) -> None:
    """Null when translated: false without a runtime test (the old `NULL IS NOT NULL` answered
    the same false; the text is now the answer)."""
    source, p1, p2 = _FOLDS_TO_NULL_SCALAR[case]
    expression = _SPELLINGS[spelling](source)
    for label, con in _engines():
        answers, define_sql = _run(con, expression)
        context = f"[{label}] {case}: {expression}"
        _assert_patients(answers, (p1, p2), context)
        assert "TRY_CAST(FALSE AS BOOLEAN) AS value" in define_sql, f"{context}: {define_sql}"
        assert "IS NOT" not in define_sql, f"{context}: {define_sql}"


@pytest.mark.parametrize("case", sorted(set(_LIST_VALUES) - _METHOD_FORM_TYPED_BY_SOURCE))
def test_method_spelling_reads_the_content(case: str) -> None:
    """`X.exists()` is `exists (X)` (CQL 1.5 §10.1)."""
    source, p1, p2 = _LIST_VALUES[case]
    expression = f"({source}).exists()"
    for label, con in _engines():
        answers, define_sql = _run(con, expression)
        context = f"[{label}] {case}: {expression}"
        _assert_patients(answers, (p1, p2), context)
        assert "IS NOT NULL" not in define_sql, f"{context}: the list was tested for null"


@pytest.mark.xfail(
    strict=True,
    reason="`X.exists()` is typed by its source's row shape (inference.py, fhir4ds lane): the "
    "Boolean arrives as the one-element list [false]. NOT WP-37: the other spellings answer "
    "False (pinned above); the value inside the list is already right.",
)
@pytest.mark.parametrize("case", sorted(_METHOD_FORM_TYPED_BY_SOURCE))
def test_method_spelling_over_a_set_operation_is_a_scalar(case: str) -> None:
    """A known gap OUTSIDE this card, kept visible for its owner."""
    source, p1, p2 = _LIST_VALUES[case]
    for label, con in _engines():
        answers, _ = _run(con, f"({source}).exists()")
        _assert_patients(answers, (p1, p2), f"[{label}] {case}")


@pytest.mark.parametrize("case", sorted(_EVERY_SOURCE))
def test_not_exists_is_the_negation(case: str) -> None:
    source, p1, p2 = _EVERY_SOURCE[case]
    expression = f"not exists({source})"
    for label, con in _engines():
        answers, _ = _run(con, expression)
        _assert_patients(answers, (not p1, not p2), f"[{label}] {case}: {expression}")


@pytest.mark.parametrize("spelling", ("({source}).empty()", "empty({source})"))
@pytest.mark.parametrize("case", sorted(_EVERY_SOURCE))
def test_empty_is_the_mirror(case: str, spelling: str) -> None:
    """No non-null element is true. A null list is null (FHIR4-75), which the Boolean
    population surface reports as FALSE."""
    source, p1, p2 = _EVERY_SOURCE[case]
    expression = spelling.format(source=source)
    for label, con in _engines():
        answers, _ = _run(con, expression)
        if case in _NULL_LISTS:
            expected = (False, False)
        else:
            expected = (not p1, not p2)
        _assert_patients(answers, expected, f"[{label}] {case}: {expression}")


@pytest.mark.parametrize(
    ("case", "source"),
    [
        ("a list of only nulls", "Take({null}, 1)"),
        ("an empty list through a function", "Take({1, 2}, 0)"),
        ("a null list through a function", "distinct (null as List<Integer>)"),
        ("a null list", "(null as List<Integer>)"),
    ],
)
def test_exists_of_such_a_list_is_false_not_unknown(case: str, source: str) -> None:
    """CQL 1.5 Appendix B Exists: a null argument is FALSE. Lifted into a list, the answer
    must be the element `false`, never `null` (a Boolean define reports both as FALSE)."""
    expression = f"{{ exists({source}) }}"
    for label, con in _engines():
        answers, _ = _run(con, expression)
        for patient_id in _PATIENTS:
            assert answers[patient_id] == [False], (
                f"[{label}] {case}: {patient_id} answered {answers[patient_id]!r}"
            )


_SUPPLIED_LIBRARY = """
parameter "Q List" List<Integer>
"""


@pytest.mark.parametrize(
    ("value", "expected"), [([], False), ([3], True), ([3, 4, 5], True)]
)
def test_a_supplied_list_parameter_is_read_by_content(value: list[int], expected: bool) -> None:
    """Through the public API: whatever is supplied is the list."""
    for label, con in _engines():
        for expression in ('exists("Q List")', 'exists(distinct "Q List")', '("Q List").exists()'):
            answers, define_sql = _run(
                con, expression, {"Q List": value}, extra=_SUPPLIED_LIBRARY
            )
            _assert_patients(answers, (expected, expected), f"[{label}] {expression} <- {value}")
            assert "IS NOT NULL" not in define_sql, (
                f"[{label}] {expression} <- {value}: the list was tested for null"
            )


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('exists("Ids" intersect {\'zz\'})', (False, False)),
        ('exists("Ids" intersect {\'c2\'})', (True, False)),
        ('exists("Ids" union {\'zz\'})', (True, True)),
        ('exists(distinct "Ids")', (True, False)),
        ('exists(Take("Ids", 1))', (True, False)),
        ('exists(Skip("Ids", 5))', (False, False)),
    ],
)
def test_exists_over_a_list_built_from_a_rows_define_answers_the_same_every_time(
    expression: str, expected: tuple[bool, bool]
) -> None:
    """The list is built from the define's rows INSIDE the exists test — a correlated
    aggregate as a list argument (the FHIR4-72 hazard). ONE translated SQL, executed
    repeatedly at DuckDB's default thread count, must give the same answer every time."""
    for label, con in _engines():
        sql = _population_sql(con, expression)
        for _ in range(60):
            cursor = con.execute(sql)
            names = [column[0] for column in cursor.description]
            answers = {str(row[0]): row[names.index("R")] for row in cursor.fetchall()}
            _assert_patients(answers, expected, f"[{label}] {expression}")
