"""WP-25: a context-resource navigation in the outer `where` of a query over a nested query.

A query whose single source is a nested query that projects a VALUE is flattened onto the nested query's own
rows: ``from (from [Observation] O where O.status = 'final' return O.valueInteger) N where ...`` becomes a select
over ``"Observation" AS O`` in which ``N`` names the projected element. The alias ``N`` is not a table there, so
no row carries ``N.patient_id`` — but a navigation on the context resource in the OUTER ``where`` (or a ``let``)
was correlated through ``N.patient_id``, and DuckDB refused the query: ``Referenced table "N" not found``.
The same navigation in the INNER ``where`` and in a flat query was correlated through ``O`` and worked.

The referee is the per-patient VALUE, on both engines: p1 (female, active, named) and p2 (male, inactive,
named) have disjoint answers, p3 has no gender / active / name, and p4 is female but has NO observation at all,
so one patient contributes no row to the nested source and must still answer 0 rather than lose the define.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEADER = """library NestedSourceContextNavigation version '1.0'
using FHIR version '4.0.1'
context Patient
define "Gen": Patient.gender
"""

#: p1 has two final observations above 5, one final at 5 and one preliminary; p2 two final; p3 one final;
#: p4 none. p3 has no gender, no active flag and no name.
_RESOURCES = [
    ("p1", "Patient", "p1", {"resourceType": "Patient", "id": "p1", "gender": "female", "active": True,
                             "name": [{"family": "A", "given": ["Joel", "Jim"]}]}),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2", "gender": "male", "active": False,
                             "name": [{"family": "B", "given": ["Ann"]}]}),
    ("p3", "Patient", "p3", {"resourceType": "Patient", "id": "p3"}),
    ("p4", "Patient", "p4", {"resourceType": "Patient", "id": "p4", "gender": "female"}),
    ("o1", "Observation", "p1", {"resourceType": "Observation", "id": "o1", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p1"}}),
    ("o2", "Observation", "p1", {"resourceType": "Observation", "id": "o2", "status": "final",
                                 "valueInteger": 20, "subject": {"reference": "Patient/p1"}}),
    ("o6", "Observation", "p1", {"resourceType": "Observation", "id": "o6", "status": "final",
                                 "valueInteger": 5, "subject": {"reference": "Patient/p1"}}),
    ("o7", "Observation", "p1", {"resourceType": "Observation", "id": "o7", "status": "preliminary",
                                 "valueInteger": 30, "subject": {"reference": "Patient/p1"}}),
    ("o3", "Observation", "p2", {"resourceType": "Observation", "id": "o3", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p2"}}),
    ("o4", "Observation", "p2", {"resourceType": "Observation", "id": "o4", "status": "final",
                                 "valueInteger": 20, "subject": {"reference": "Patient/p2"}}),
    ("o5", "Observation", "p3", {"resourceType": "Observation", "id": "o5", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p3"}}),
]
_PATIENTS = ("p1", "p2", "p3", "p4")

_INNER = "from [Observation] O where O.status = 'final' return O.valueInteger"
_INNER_NO_WHERE = "from [Observation] O return O.valueInteger"

#: navigation label -> (the navigation, the patients for which it is true)
_NAVIGATIONS = {
    "gender": ("Patient.gender = 'female'", ("p1", "p4")),
    "define gender": ('"Gen" = \'female\'', ("p1", "p4")),
    "active": ("Patient.active", ("p1",)),
    "exists given": ("exists Patient.name.given", ("p1", "p2")),
}

#: How many elements each patient's nested source keeps, per shape. Written out by hand from the data above:
#: `N > 5` over the FINAL values keeps {10, 20} for p1 and p2 and {10} for p3; without the status filter p1 also
#: keeps the preliminary 30; without `N > 5` p1 keeps every final value (3).
_COUNTS = {
    "outer where": {"p1": 2, "p2": 2, "p3": 1, "p4": 0},
    "outer where, no inner where": {"p1": 3, "p2": 2, "p3": 1, "p4": 0},
    "outer where is only the navigation": {"p1": 3, "p2": 2, "p3": 1, "p4": 0},
    "outer let": {"p1": 2, "p2": 2, "p3": 1, "p4": 0},
    "nested twice": {"p1": 2, "p2": 2, "p3": 1, "p4": 0},
}
_SHAPES = {
    "outer where": f"Count(from ({_INNER}) N where N > 5 and {{nav}} return N)",
    "outer where, no inner where": f"Count(from ({_INNER_NO_WHERE}) N where N > 5 and {{nav}} return N)",
    "outer where is only the navigation": f"Count(from ({_INNER}) N where {{nav}} return N)",
    "outer where, negated": f"Count(from ({_INNER}) N where N > 5 and not ({{nav}}) return N)",
    "outer let": f"Count(from ({_INNER}) N let g: {{nav}} where N > 5 and g return N)",
    "nested twice": f"Count(from (from ({_INNER}) M where M > 0 return M) N where N > 5 and {{nav}} return N)",
}


def _expected(shape: str, navigation: str) -> tuple[int, ...]:
    counts = _COUNTS["outer where" if shape == "outer where, negated" else shape]
    true_for = set(_NAVIGATIONS[navigation][1])
    # p3 has NO value for `gender` and `active`: `not (null)` is null, so p3 keeps nothing there either.
    unknown_for_p3 = navigation in ("gender", "define gender", "active")
    cells = []
    for patient in _PATIENTS:
        if shape == "outer where, negated":
            keeps = patient not in true_for and not (patient == "p3" and unknown_for_p3)
        else:
            keeps = patient in true_for
        cells.append(counts[patient] if keeps else 0)
    return tuple(cells)


#: The shapes that worked before this card; they must keep their answers.
_CONTROLS = {
    "no navigation": (f"Count(from ({_INNER}) N where N > 5 return N)", (2, 2, 1, 0)),
    "inner where": (
        "Count(from (from [Observation] O where O.status = 'final' and Patient.gender = 'female' "
        "return O.valueInteger) N where N > 5 return N)",
        (2, 0, 0, 0),
    ),
    "flat query": (
        "Count([Observation] O where O.status = 'final' and Patient.gender = 'female' return O.valueInteger)",
        (3, 0, 0, 0),
    ),
}


@contextmanager
def _python_connection():
    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    con = duckdb.connect()
    try:
        _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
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
    """The Python-supplement engine and the C++-only engine: the answer must be right on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            _load(con)
            yield label, con


def _answer_per_patient(con, expression: str) -> tuple[tuple[object, ...], str | None]:
    """(the value of ``define "R": <expression>`` per patient, the error class or None).

    An error is returned rather than raised so that a failing engine reports the binder error by name.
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
        cursor = con.execute(sql)
        names = [column[0] for column in cursor.description]
        rows = {str(row[0]): row[names.index("R")] for row in cursor.fetchall()}
        return tuple(rows.get(patient) for patient in _PATIENTS), None
    except Exception as error:  # reported by name, never swallowed
        return (), type(error).__name__


_CASES = [
    (shape, navigation, _expected(shape, navigation)) for shape in _SHAPES for navigation in _NAVIGATIONS
]
assert dict(zip(_PATIENTS, _expected("outer where", "gender"))) == {"p1": 2, "p2": 0, "p3": 0, "p4": 0}
assert dict(zip(_PATIENTS, _expected("outer where, negated", "exists given"))) == {"p1": 0, "p2": 0, "p3": 1, "p4": 0}


@pytest.mark.parametrize(("shape", "navigation", "expected"), _CASES, ids=[f"{s} | {n}" for s, n, _ in _CASES])
def test_a_context_navigation_in_the_outer_clause_of_a_nested_source_query(shape, navigation, expected) -> None:
    expression = _SHAPES[shape].format(nav=_NAVIGATIONS[navigation][0])
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        context = f"{engine}: {expression}"
        assert error is None, f"{context}\nraised {error}"
        assert got == expected, f"{context}\n{engine}: got {got}, expected {expected}"


@pytest.mark.parametrize("label", sorted(_CONTROLS), ids=sorted(_CONTROLS))
def test_the_shapes_that_worked_before_keep_their_answers(label) -> None:
    expression, expected = _CONTROLS[label]
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        assert error is None, f"{engine}: {expression}\nraised {error}"
        assert got == expected, f"{engine}: {expression}\n{engine}: got {got}, expected {expected}"


def test_one_patient_without_any_source_row_still_answers_zero_and_loses_nothing_of_the_others() -> None:
    """The lane's cross-patient standard: p4 contributes no row to the nested source; p1 and p2 have disjoint
    answers; every patient gets its own whole answer."""
    expression = _SHAPES["outer where"].format(nav=_NAVIGATIONS["gender"][0])
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        assert error is None, f"{engine}: raised {error}"
        assert got == (2, 0, 0, 0), f"{engine}: got {got}"
