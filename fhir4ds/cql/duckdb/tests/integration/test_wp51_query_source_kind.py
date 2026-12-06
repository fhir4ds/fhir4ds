"""WP-51 (FHIR4-132) epic referee — a query source is not assumed to be a RETRIEVE.

Seven cards, one assumption (WP-41..47): the query lowering treated a source as retrieve-shaped
rows, and every other source kind lost clauses on the way. THE REFEREE IS THE EPIC'S: per
patient, at least two patients with disjoint values and one with no rows, asserting the whole
answer — and another patient's values ABSENT. p1 female (observations 10, 20, 5; given Joel, Jim;
prefix Dr), p2 male (10, 20; given Ann), p3 no gender (10), p4 female with no observations.

Cases still open are strict xfails: each turns red the day it is fixed, so it must be moved to a
plain case in the same change. ``engine == "c++"`` is the C++-only connection (no Python UDFs).
"""

from __future__ import annotations

import json

import duckdb
import pytest

from .wasm_runtime_helpers import no_python_connection
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

_PATIENTS = [
    ("p1", "female", [("o1", 10), ("o2", 20), ("o3", 5)], ["Joel", "Jim"], ["Dr"]),
    ("p2", "male", [("o4", 10), ("o5", 20)], ["Ann"], []),
    ("p3", None, [("o6", 10)], [], []),
    ("p4", "female", [], [], []),
]

#: case key -> (CQL expression, expected answer for p1..p4)
_CASES = {
    '41a': ("Count(from {1, 2, 3} N where N > 1 and Patient.gender = 'female' return N)", [2, 0, 0, 2]),
    '41b': ("Count(from (from [Observation] O where O.status = 'final' return O.valueInteger) N where N > 5 and Patient.gender = 'female' return N)", [2, 0, 0, 0]),
    '41c': ("Count(from Patient.name.given N where N > 'I' and Patient.gender = 'female' return N)", [2, 0, 0, 0]),
    '42a': ('Count(from ({1, 2} union {2, 3}) N where N > 2 return N)', [1, 1, 1, 1]),
    '42b': ('Count(from ({1, 2} union {2, 3}) N where N > 1 return N)', [2, 2, 2, 2]),
    '42c': ('Count(from ({1, 2} union {2, 3}) N where N > 1)', [2, 2, 2, 2]),
    '42d': ('Count(from ({1, 2} union {2, 3}) N where N > 2 return N + 10)', [1, 1, 1, 1]),
    '42e': ('First(from ({1, 2} union {2, 3}) N where N > 2 return N)', [3, 3, 3, 3]),
    '43a': ("Count(from (from [Observation] O where O.status = 'final' return O.valueInteger) N where N > 5 and exists ([Observation] X where X.valueInteger = 20) return N)", [2, 2, 0, 0]),
    '43b': ("Count(from (from [Observation] O where O.status = 'final' return O.valueInteger) N where N > 5 and exists ([Observation] X where X.valueInteger = 20) and Patient.gender = 'female' return N)", [2, 0, 0, 0]),
    '43c': ("Count(from (from [Observation] O where O.status = 'final' return O.valueInteger) N let h: exists ([Observation] X where X.valueInteger = 20) where N > 5 and h return N)", [2, 2, 0, 0]),
    '44a': ('First(from ({1, 2} union {2, 3}) N return N)', [1, 1, 1, 1]),
    '44b': ('Last(from ({1, 2} union {2, 3}) N return N)', [3, 3, 3, 3]),
    '45a': ('Count(from ("Givens" union "Prefixes") N where N > \'I\' return N)', [2, 0, 0, 0]),
    '45v': ('Count("Givens" union "Families")', [3, 2, 0, 0]),
    '46a': ('Count(from ({1, 2} union {2, 3}) N let m: N > 2 where m return N)', [1, 1, 1, 1]),
    '46b': ('Count(from ({1, 2, 3} intersect {2, 3, 4}) N let m: N > 2 where m return N)', [1, 1, 1, 1]),
    '46c': ("Count(from Patient.name.given N let m: N > 'B' where m return N)", [1, 1, 0, 0]),
    '47a': ('First(from {1, 2, 3} N sort by N desc return N)', [3, 3, 3, 3]),
    '47b': ('Last(from {1, 2, 3} N sort by N desc return N)', [1, 1, 1, 1]),
    '47c': ('First(from {1, 2, 3} N where N > 0 sort by N desc return N)', [3, 3, 3, 3]),
    '47d': ('First(from {1, 2, 3} N sort by N desc return N - 1)', [2, 2, 2, 2]),
    'ctl-list': ('Count(from {1, 2, 3} N where N > 2 return N)', [1, 1, 1, 1]),
    'ctl-set-value': ('Count({1, 2} union {2, 3})', [3, 3, 3, 3]),
}

_HEADER = """library E version '1.0'
using FHIR version '4.0.1'
context Patient
define "Givens": Patient.name.given
define "Prefixes": Patient.name.prefix
define "Families": Patient.name.family
"""

_STILL_OPEN = {
    "42e",
    "45a",
    "45v",
    "46c",
    "47a",
    "47b",
    "47c",
    "47d",
    "41a",
    "41c",
    "43a",
    "43b",
    "43c",
    "44a",
    "44b",
}

def _python_connection():
    import fhir4ds
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    fhir4ds.register(con)
    return con


def _load(con):
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, "
        "patient_ref VARCHAR)"
    )
    for pid, gender, observations, given, prefix in _PATIENTS:
        body = {"resourceType": "Patient", "id": pid}
        if gender:
            body["gender"] = gender
        if given or prefix:
            body["name"] = [{"given": given, "prefix": prefix}]
        con.execute("INSERT INTO resources VALUES (?,?,?::JSON,?)", [
            pid, "Patient", json.dumps(body), pid])
        for oid, value in observations:
            con.execute("INSERT INTO resources VALUES (?,?,?::JSON,?)", [
                oid, "Observation",
                json.dumps({"resourceType": "Observation", "id": oid, "status": "final",
                            "valueInteger": value, "subject": {"reference": f"Patient/{pid}"}}),
                pid])


def _answer(con, expression):
    library = parse_cql(_HEADER + f'define "R": {expression}\n')
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"})
    rows = dict(con.execute(sql).fetchall())
    return [rows.get(pid) for pid in ("p1", "p2", "p3", "p4")]


@pytest.mark.parametrize("engine", ["python", "c++"])
def _run(engine, key):
    expression, expected = _CASES[key]
    build = _python_connection if engine == "python" else no_python_connection
    with build() as con:
        _load(con)
        got = _answer(con, expression)
    # every patient is answered, and only from that patient's own data
    assert len(got) == 4
    assert got == expected, f"[{engine}] {expression}: {got}"


_CLOSED = sorted(set(_CASES) - _STILL_OPEN)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize("key", _CLOSED, ids=_CLOSED)
def test_the_closed_shapes(engine, key):
    _run(engine, key)


@pytest.mark.xfail(strict=True, reason="WP-51 epic: shape still open")
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize("key", sorted(_STILL_OPEN), ids=sorted(_STILL_OPEN))
def test_the_shapes_still_open(engine, key):
    _run(engine, key)
