"""WP-42: a query over a set-operation source applies its `where`, `let` and `return` to the ELEMENTS.

In CQL 1.5 the source `({1, 2} union {2, 3})` is the list `{1, 2, 3}` and the query iterates its ELEMENTS, exactly as
it does for a plain list literal. The translator lowers an element-list union to a function call
(`"Distinct"(list_concat(a, b))`), which the single-source hook did not recognise as a list VALUE: the query kept the
bare list as its result and lost its clauses — `Count(from ({1, 2} union {2, 3}) N where N > 2 return N)` answered 3
for every patient where 1 is right, with no WHERE in the SQL at all.

The fix sits where the clauses are applied: a source that is still a bare list VALUE when the `where` is about to
be applied was iterated by no path before that point, so it is iterated there (the wrap the list-literal hook builds,
with the alias bound to the element column). Every specialized path returns earlier, so their SQL does not move.

The referee is the per-patient VALUE on both engines. The list-only cases answer the same for every patient; the
navigation case has p1 with two given names and no prefix, p2 with one, p3 and p4 with none. The controls include the
shapes that were right before and must not move - among them the row-level UNION of two retrieves DQM measures rely
on, and `First` over a plain list literal.

NOT in this file, carded open with their measurements: `First` / `Last` over a set-operation source and a `let`
whose value the `where` reads (`let m: N > 2 where m`) (WP-44 - the First lowering and the let / list_transform
path each take the bare list again: `list_transform(<list>, lambda _lt_N: _lt_N)`, so `where m` is never applied),
and a union of two stored-list DEFINE references as a query source (WP-45 - the union lowering treats the operands
as rows).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEADER = """library SetOperationSourceQuery version '1.0'
using FHIR version '4.0.1'
context Patient
define "U": {1, 2} union {2, 3}
define "Givens": Patient.name.given
"""

_RESOURCES = [
    ("p1", "Patient", "p1", {"resourceType": "Patient", "id": "p1", "gender": "female",
                             "name": [{"family": "A", "given": ["Joel", "Jim"]}]}),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2", "gender": "male",
                             "name": [{"family": "B", "given": ["Ann"]}]}),
    ("p3", "Patient", "p3", {"resourceType": "Patient", "id": "p3"}),
    ("p4", "Patient", "p4", {"resourceType": "Patient", "id": "p4", "gender": "female"}),
    ("o1", "Observation", "p1", {"resourceType": "Observation", "id": "o1", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p1"}}),
    ("o2", "Observation", "p1", {"resourceType": "Observation", "id": "o2", "status": "final",
                                 "valueInteger": 20, "subject": {"reference": "Patient/p1"}}),
    ("o6", "Observation", "p1", {"resourceType": "Observation", "id": "o6", "status": "final",
                                 "valueInteger": 5, "subject": {"reference": "Patient/p1"}}),
    ("o3", "Observation", "p2", {"resourceType": "Observation", "id": "o3", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p2"}}),
    ("o4", "Observation", "p2", {"resourceType": "Observation", "id": "o4", "status": "final",
                                 "valueInteger": 20, "subject": {"reference": "Patient/p2"}}),
    ("o5", "Observation", "p3", {"resourceType": "Observation", "id": "o5", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p3"}}),
]
_PATIENTS = ("p1", "p2", "p3", "p4")

_UNION = "from ({1, 2} union {2, 3}) N"

#: (label, expression, the answer for p1, p2, p3, p4)
_CASES = [
    ("where", f"Count({_UNION} where N > 2 return N)", (1, 1, 1, 1)),
    ("where keeps two", f"Count({_UNION} where N > 1 return N)", (2, 2, 2, 2)),
    ("where without a return", f"Count({_UNION} where N > 1)", (2, 2, 2, 2)),
    ("where and an arithmetic return", f"Count({_UNION} where N > 2 return N + 10)", (1, 1, 1, 1)),
    ("where before Sum", f"Sum({_UNION} where N > 1 return N)", (5, 5, 5, 5)),
    ("where before exists, true", f"exists({_UNION} where N > 2)", (True, True, True, True)),
    ("intersect", "Count(from ({1, 2, 3} intersect {2, 3}) N where N > 2 return N)", (1, 1, 1, 1)),
    ("except", "Count(from ({1, 2, 3} except {1}) N where N > 1 return N)", (2, 2, 2, 2)),
    ("the symbolic union", "Count(from ({1, 2} | {2, 3}) N where N > 2 return N)", (1, 1, 1, 1)),
    ("a navigation union, per patient",
     "Count(from (Patient.name.given union Patient.name.prefix) N where N > 'I' return N)", (2, 0, 0, 0)),
    # First/Last read the query through their window path, which is built for resource ROWS (it partitions by
    # patient_id and orders by a resource column). A set-operation source is a list VALUE, so the element
    # comes from the list the where-site iterates — the where applied, not dropped.
    ("First after the where", f"First({_UNION} where N > 2 return N)", (3, 3, 3, 3)),
    ("Last after the where", f"Last({_UNION} where N > 2 return N)", (3, 3, 3, 3)),
    ("First after the where keeps two", f"First({_UNION} where N > 1 return N)", (2, 2, 2, 2)),
    ("Last after the where keeps two", f"Last({_UNION} where N > 1 return N)", (3, 3, 3, 3)),
    ("First after the where, an arithmetic return", f"First({_UNION} where N > 1 return N + 10)", (12, 12, 12, 12)),
    ("First after the where, intersect",
     "First(from ({1, 2, 3} intersect {2, 3}) N where N > 2 return N)", (3, 3, 3, 3)),
    ("First after the where, a navigation union per patient",
     "First(from (Patient.name.given union Patient.name.prefix) N where N > 'Jo' return N)", ("Joel", None, None, None)),
]

#: Shapes that were right before this card; they are the guard that the fix did not re-route them.
_CONTROLS = [
    ("a plain list literal", "Count(from {1, 2, 3} N where N > 2 return N)", (1, 1, 1, 1)),
    ("First over a plain list literal", "First(from {1, 2, 3} N where N > 2 return N)", (3, 3, 3, 3)),
    ("a row-level union of two retrieves",
     "Count(from ([Observation] union [Observation]) O where O.valueInteger > 5 return O.id)", (2, 2, 1, 0)),
    ("a union as a VALUE, not a query source", 'Count("U")', (3, 3, 3, 3)),
    ("a stored-list define reference as the source", 'Count(from "U" N where N > 2 return N)', (1, 1, 1, 1)),
    ("where before exists, false", f"exists({_UNION} where N > 5)", (False, False, False, False)),
    ("a navigation union as a VALUE", "Count(Patient.name.given union Patient.name.prefix)", (2, 1, 0, 0)),
]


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


@pytest.mark.parametrize(("label", "expression", "expected"), _CASES, ids=[case[0] for case in _CASES])
def test_the_clauses_of_a_query_over_a_set_operation_source_apply_to_the_elements(label, expression, expected) -> None:
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        context = f"{engine}: {expression}"
        assert error is None, f"{context}\nraised {error}"
        assert got == expected, f"{context}\n{engine}: got {got}, expected {expected}"


@pytest.mark.parametrize(("label", "expression", "expected"), _CONTROLS, ids=[case[0] for case in _CONTROLS])
def test_the_shapes_that_were_right_before_stay_right(label, expression, expected) -> None:
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        context = f"{engine}: {expression}"
        assert error is None, f"{context}\nraised {error}"
        assert got == expected, f"{context}\n{engine}: got {got}, expected {expected}"
