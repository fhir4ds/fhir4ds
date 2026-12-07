"""WP-44: `First` / `Last` over a QUERY — the `from` spelling and the method spelling.

Two spellings of the same CQL query reached a First/Last lowering that could not read them:

* `First(from Q …)` arrives as the PARSER's transparent wrapper (``Query(alias='', source=Q)``, FHIR4-115): every
  clause — the `sort` included — belongs to `Q`. The window path read the wrapper's own `sort` (None) and fell back
  to the resource id, so the sort was dropped: `First(from [Observation] O sort by O.valueInteger desc return
  O.valueInteger)` answered the lowest value, silently. The bare spelling `First([Observation] O sort by …)` was
  right, which is why nobody saw it.
* `(… ).first()` / `(… ).last()` translated the receiver as a LIST and applied `list_extract` to it. A QUERY receiver
  lowers to a bare select, and DuckDB read that as a SCALAR subquery: a binder error for an Integer result, and for a
  String result the VARCHAR overload — the first CHARACTER of one arbitrary row. In CQL `X.f()` IS `f(X)`, so a query
  receiver delegates to the function form.

The referee is the per-patient VALUE on both engines, with the patients deliberately disjoint: p1 has three final
Observations (10, 30, 20), p2 exactly one (5 — a value p1 never has), p3 has no Observation at all, and p4 has one
that the `where` filters out (status `preliminary`). A query that leaked across patients would answer p1's 30 for p2,
and a dropped sort would answer 10 where 30 is right.

NOT in this file, carded open with their measurements: a `let` whose value the `where` reads over a LIST-valued
source (`let m: N > 2 where m` — the early list-transform path applies no `where`), and `sort by` over a plain
list literal as a query source (the list-literal hook's projection carries no ORDER BY).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEADER = """library FirstLastOverAQuery version '1.0'
using FHIR version '4.0.1'
context Patient
define "U": {1, 2, 3}
"""

_RESOURCES = [
    ("p1", "Patient", "p1", {"resourceType": "Patient", "id": "p1"}),
    ("p2", "Patient", "p2", {"resourceType": "Patient", "id": "p2"}),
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
    ("o5", "Observation", "p4", {"resourceType": "Observation", "id": "o5", "status": "preliminary",
                                 "valueInteger": 7, "subject": {"reference": "Patient/p4"}}),
]

_PATIENTS = ("p1", "p2", "p3", "p4")

#: The final Observations as one query source, both spellings.
_SORTED_DESC = "sort by O.valueInteger desc return O.valueInteger"
_FILTERED = "where O.status = 'final'"

_CASES = [
    # the PARSER's wrapper (the `from` spelling) carried no sort, so the sort was dropped
    ("function, from-spelled sorted desc", f"First(from [Observation] O {_FILTERED} {_SORTED_DESC})",
     ("30", "5", None, None)),
    ("function, from-spelled sorted desc, Last", f"Last(from [Observation] O {_FILTERED} {_SORTED_DESC})",
     ("10", "5", None, None)),
    ("function, from-spelled sorted asc", f"First(from [Observation] O {_FILTERED} sort by O.valueInteger return O.valueInteger)",
     ("10", "5", None, None)),
    # the method spelling over a query was a SCALAR subquery under list_extract
    ("method, from-spelled sorted desc", f"(from [Observation] O {_FILTERED} {_SORTED_DESC}).first()",
     ("30", "5", None, None)),
    ("method, from-spelled sorted desc, Last", f"(from [Observation] O {_FILTERED} {_SORTED_DESC}).last()",
     ("10", "5", None, None)),
    ("method, a STRING result (the VARCHAR overload sliced one character)",
     f"(from [Observation] O {_FILTERED} sort by O.valueInteger desc return O.id).first()",
     ("o2", "o4", None, None)),
    # a list-valued source: the where-site iterates it (WP-42), and the method spelling must reach that lowering
    ("method, a set-operation source with a where",
     "(from ({1, 2} union {2, 3}) N where N > 2 return N).first()", (3, 3, 3, 3)),
    ("method, a set-operation source with a where, Last",
     "(from ({1, 2} union {2, 3}) N where N > 2 return N).last()", (3, 3, 3, 3)),
    ("method, a plain list literal with a where",
     "(from {1, 2, 3} N where N > 2 return N).first()", (3, 3, 3, 3)),
    ("method, a set-operation source, an arithmetic return",
     "(from ({1, 2} union {2, 3}) N where N > 2 return N + 10).first()", (13, 13, 13, 13)),
]

_CONTROLS = [
    # right before this card, and must not move
    ("function, the BARE sorted spelling", f"First([Observation] O {_FILTERED} {_SORTED_DESC})",
     ("30", "5", None, None)),
    ("function, the bare sorted spelling, Last", f"Last([Observation] O {_FILTERED} {_SORTED_DESC})",
     ("10", "5", None, None)),
    ("function, the bare sorted spelling, asc",
     f"First([Observation] O {_FILTERED} sort by O.valueInteger return O.valueInteger)", ("10", "5", None, None)),
    ("method, the bare sorted spelling", f"([Observation] O {_FILTERED} {_SORTED_DESC}).first()",
     ("30", "5", None, None)),
    ("function, a list-valued source with a where (WP-42)",
     "First(from ({1, 2} union {2, 3}) N where N > 2 return N)", (3, 3, 3, 3)),
    ("function, a plain list literal with a where", "First(from {1, 2, 3} N where N > 2 return N)", (3, 3, 3, 3)),
    ("First of a stored-list define", 'First(from "U" N where N > 2 return N)', (3, 3, 3, 3)),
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
def test_first_last_answers_a_query_the_way_the_query_reads(label, expression, expected) -> None:
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        context = f"{engine}: {expression}"
        assert error is None, f"{context}\nraised {error}"
        assert got == expected, f"{context}\n{engine}: got {got}, expected {expected}"


@pytest.mark.parametrize(("label", "expression", "expected"), _CONTROLS, ids=[case[0] for case in _CONTROLS])
def test_the_spellings_and_shapes_that_were_right_before_stay_right(label, expression, expected) -> None:
    for engine, con in _engines():
        got, error = _answer_per_patient(con, expression)
        context = f"{engine}: {expression}"
        assert error is None, f"{context}\nraised {error}"
        assert got == expected, f"{context}\n{engine}: got {got}, expected {expected}"
