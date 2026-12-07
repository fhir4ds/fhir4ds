"""WP-46: a `let` whose value the `where` reads, over a LIST-valued query source.

A query over a list VALUE (a set operation of lists, a navigation list) iterates its ELEMENTS through a lambda: the
early list-transform path opens a lambda scope, turns the source into the scalar parameter ``_lt_<alias>``, binds the
`let` clauses per element — and then built ``list_transform(<list>, lambda _lt_<alias>: <return body>)``, which has no
filter at all. The `where` reached the site as that scalar identifier, matched no SQL shape, and was DROPPED:

    Count(from ({1, 2} union {2, 3}) N let m: N > 2 where m return N)   was 3, right 1
    Count(from Patient.name.given N let m: N > 'B' where m return N)    was the whole list, right the filtered one

The same query WITHOUT the `let` worked (WP-42 iterates the elements where the `where` is applied), and a `let` over a
retrieve went down the rows path, so only a function-call list source was affected.

The fix translates the `where` INSIDE the lambda scope — where the `let` variables are bound — and applies it as
`list_filter(<list>, lambda _lt_<alias>: <where>)` before the projection (`where=` on the unnest variant when the
body carries a subquery). The list-literal path, which unnest's to rows and applies the `where` normally, is the
behaviour this matches.

The referee is the per-patient VALUE on both engines with disjoint patients: p1 has two given names, p2 exactly one
(`Ann` — a name p1 never has), p3 and p4 have none, and the retrieve control separates p1 (two Observations over the
threshold) from p3 (one, under it).

NOT in this file, carded: `sort by` over a plain list literal as a query source is still dropped (WP-47), and a `let`
whose value reads the ALIAS over a PROPERTY-LIST source (`from Patient.name.given N let m: N = 'Jim' where m ...`)
still binds the let body to the whole navigation (`fhirpath_text(patient, 'name.given') = 'Jim'`), so the predicate
is constant per patient - the `where` sees the element, the let's own value does not (WP-48; invisible until this
card made the `where` apply).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEADER = """library LetWhereOverAListSource version '1.0'
using FHIR version '4.0.1'
context Patient
define "U": {1, 2}
"""

_RESOURCES = [
    ("p1", "Patient", "p1", {"resourceType": "Patient", "id": "p1",
                             "name": [{"family": "A", "given": ["Joel", "Jim"]}]}),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2",
                             "name": [{"family": "B", "given": ["Ann"]}]}),
    ("p3", "Patient", "p3", {"resourceType": "Patient", "id": "p3"}),
    ("p4", "Patient", "p4", {"resourceType": "Patient", "id": "p4"}),
    ("o1", "Observation", "p1", {"resourceType": "Observation", "id": "o1", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p1"}}),
    ("o2", "Observation", "p1", {"resourceType": "Observation", "id": "o2", "status": "final",
                                 "valueInteger": 30, "subject": {"reference": "Patient/p1"}}),
    ("o3", "Observation", "p1", {"resourceType": "Observation", "id": "o3", "status": "final",
                                 "valueInteger": 20, "subject": {"reference": "Patient/p1"}}),
    ("o4", "Observation", "p2", {"resourceType": "Observation", "id": "o4", "status": "final",
                                 "valueInteger": 5, "subject": {"reference": "Patient/p2"}}),
    ("o5", "Observation", "p3", {"resourceType": "Observation", "id": "o5", "status": "final",
                                 "valueInteger": 10, "subject": {"reference": "Patient/p3"}}),
    ("o6", "Observation", "p4", {"resourceType": "Observation", "id": "o6", "status": "final",
                                 "valueInteger": 7, "subject": {"reference": "Patient/p4"}}),
]

_PATIENTS = ("p1", "p2", "p3", "p4")

_UNION = "from ({1, 2} union {2, 3}) N"

_CASES = [
    ("a let the where reads", f"Count({_UNION} let m: N > 2 where m return N)", (1, 1, 1, 1)),
    ("a let the where reads, two kept", f"Count({_UNION} let m: N > 1 where m return N)", (2, 2, 2, 2)),
    ("the let is read ONLY by the where", f"Count({_UNION} let m: N > 5 where N > 2 return N)", (1, 1, 1, 1)),
    ("a negated let in the where", f"Count({_UNION} let m: N > 2 where not (m) return N)", (2, 2, 2, 2)),
    ("a let in the where, an arithmetic return", f"Count({_UNION} let m: N > 2 where m return N + 10)", (1, 1, 1, 1)),
    ("two lets, the where reads the SECOND", f"Count({_UNION} let m: N > 2, k: m and N > 3 where k return N)",
     (0, 0, 0, 0)),
    ("two lets, the where reads the FIRST", f"Count({_UNION} let m: N > 2, k: m and N > 3 where m return N)",
     (1, 1, 1, 1)),
    ("a let the where reads, over an intersect",
     "Count(from ({1, 2, 3} intersect {2, 3, 4}) N let m: N > 2 where m return N)", (1, 1, 1, 1)),
    ("a let the where reads, over the symbolic union",
     "Count(from ({1, 2} | {2, 3}) N let m: N > 2 where m return N)", (1, 1, 1, 1)),
]

_CONTROLS = [
    ("a let the where reads, over a plain list literal",
     "Count(from {1, 2, 3} N let m: N > 2 where m return N)", (1, 1, 1, 1)),
    # a property-list source WITHOUT a let: the where reads the element (WP-42's path) - p1 has two names, p2 `Ann`
    ("a where over a navigation, NO let", "Count(from Patient.name.given N where N = 'Ann' return N)", (0, 1, 0, 0)),
    ("a let over a list source with NO where", f"Count({_UNION} let m: N > 2 return N)", (3, 3, 3, 3)),
    ("a where over a list source with NO let", f"Count({_UNION} where N > 2 return N)", (1, 1, 1, 1)),
    ("a let the where reads, over a RETRIEVE",
     "Count(from [Observation] O let m: O.valueInteger > 10 where m return O.id)", (2, 0, 0, 0)),
    ("a let the where does NOT read, over a list source",
     f"Count({_UNION} let m: N > 5 where N > 2 return N)", (1, 1, 1, 1)),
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
    """(the value of ``define "R": <expression>`` per patient, the error class or None)."""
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
def test_a_let_the_where_reads_filters_the_elements_of_a_list_source(label, expression, expected) -> None:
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
