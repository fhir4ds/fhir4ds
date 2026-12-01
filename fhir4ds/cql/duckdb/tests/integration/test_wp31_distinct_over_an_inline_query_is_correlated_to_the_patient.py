"""WP-31 (correlation): `distinct` over an INLINE query reads the patient's own rows.

`distinct ([Observation] O return O.id)` lowered to a private rows-to-list wrap that copied the
query's FROM without its patient predicate, so EVERY patient was answered with EVERY patient's
elements — no error, on both engines. ``distinct`` now goes through the shared list materializer
the other list operators use (``_list_operator_full_list_source`` in ``expressions/_lists.py``).

This file asserts only what the correlation fix guarantees: the answer holds the patient's own
ids and nobody else's, whatever the nesting. The define's SHAPE (a flat list in its column) is
the next commit's — ``test_wp31_distinct_define_stores_its_list.py``.

Four patients with mutually disjoint values, one of them with no rows at all; the WHOLE answer is
asserted per patient, and another patient's values must be ABSENT. Both engines (Python
supplements and C++-only).
"""


from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_PATIENTS = ("p1", "p2", "p3", "p4")
#: three patients with mutually disjoint ids, and one (p3) with no rows at all
_OBSERVATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "p1": (("o1", "final"), ("o2", "final"), ("o3", "cancelled")),
    "p2": (("o9", "final"),),
    "p3": (),
    "p4": (("o7", "final"),),
}
_GIVEN = {"p1": ["Joel", "Jim", "Joel"], "p2": ["Ann"], "p3": None, "p4": ["Zoe", "Zoe"]}
_P1, _P2, _P4 = ("o1", "o2", "o3"), ("o9",), ("o7",)
_FINAL_ONLY = (("o1", "o2"), _P2, (), _P4)

#: the per-patient answers every spelling of "the patient's distinct ids" must give
_IDS = (_P1, _P2, (), _P4)
_GIVENS = (("Jim", "Joel"), ("Ann",), (), ("Zoe",))


def _resources() -> list[tuple[str, str, str, dict]]:
    rows = []
    for patient_id in _PATIENTS:
        patient: dict = {"resourceType": "Patient", "id": patient_id}
        if _GIVEN[patient_id]:
            patient["name"] = [{"family": patient_id.upper(), "given": _GIVEN[patient_id]}]
        rows.append((patient_id, "Patient", patient_id, patient))
    for patient_id, observations in _OBSERVATIONS.items():
        for observation_id, status in observations:
            rows.append((observation_id, "Observation", patient_id, {
                "resourceType": "Observation", "id": observation_id, "status": status,
                "subject": {"reference": f"Patient/{patient_id}"},
            }))
    return rows


_HEADER = """library DistinctStoresItsList version '1.0'
using FHIR version '4.0.1'
context Patient
define "Ids": [Observation] O return O.id
define "Givens": Patient.name.given
"""


#: (b) the inline-query spellings -> the answer per patient
_QUERY = "[Observation] O return O.id"
_LEAK_CASES: dict[str, tuple[str, tuple[object, ...]]] = {
    "bare": (f"distinct ({_QUERY})", _IDS),
    "parenthesized": (f"distinct (({_QUERY}))", _IDS),
    "with a where": ("distinct ([Observation] O where O.status = 'final' return O.id)", _FINAL_ONLY),
    "tuple projection": ("distinct (from [Observation] O return Tuple { id: O.id, s: O.status } T return T.id)",
                         _IDS),
    "lifted into a list": (f"{{ distinct ({_QUERY}) }}", ((_P1,), (_P2,), ((),), (_P4,))),
    "Count": (f"Count(distinct ({_QUERY}))", (3, 1, 0, 1)),
    "exists": (f"exists(distinct ({_QUERY}))", (True, True, False, True)),
    "Length": (f"Length(distinct ({_QUERY}))", (3, 1, 0, 1)),
    "contains own": (f"distinct ({_QUERY}) contains 'o2'", (True, False, False, False)),
    "contains other": (f"distinct ({_QUERY}) contains 'o9'", (False, True, False, False)),
}
_LIST_ANSWERS = frozenset({"bare", "parenthesized", "with a where", "tuple projection", "lifted into a list"})
_LEAK_ELEMENT_CASES: dict[str, tuple[str, tuple[tuple[str, ...] | None, ...]]] = {
    "First": (f"First(distinct ({_QUERY}))", (_P1, _P2, None, _P4)),
    "indexer": (f"(distinct ({_QUERY}))[0]", (_P1, _P2, None, _P4)),
    "singleton of Take 1": (f"singleton from Take(distinct ({_QUERY}), 1)", (_P1, _P2, None, _P4)),
}
#: controls that were already right over the SAME inline query and must not move
_QUERY_CONTROLS: dict[str, tuple[str, tuple[object, ...]]] = {
    "Count": (f"Count({_QUERY})", (3, 1, 0, 1)),
    "exists": (f"exists({_QUERY})", (True, True, False, True)),
}
_QUERY_ELEMENT_CONTROLS: dict[str, tuple[str, tuple[tuple[str, ...] | None, ...]]] = {
    "First": (f"First({_QUERY})", (_P1, _P2, None, _P4)),
    "indexer": (f"({_QUERY})[0]", (_P1, _P2, None, _P4)),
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


def _load(con, rows: list[tuple[str, str, str, dict]]) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    for resource_id, resource_type, patient_id, resource in rows:
        con.execute("INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [resource_id, resource_type, json.dumps(resource), patient_id])


def _engines(rows: list[tuple[str, str, str, dict]] | None = None) -> Iterator[tuple[str, object]]:
    """The Python-supplement engine and the C++-only engine: the answers must hold on both."""
    rows = _resources() if rows is None else rows
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            _load(con, rows)
            yield label, con


def _translate(con, library_text: str, columns: dict[str, str]):
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(library_text)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns=columns, parameters={}
    )
    return translator, sql


def _answers(con, sql: str, columns: dict[str, str]) -> dict[str, dict[str, object]]:
    """``{column: {patient: answer}}`` of one execution of a population SQL."""
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    table: dict[str, dict[str, object]] = {name: {} for name in columns}
    for row in cursor.fetchall():
        for name in columns:
            table[name][str(row[0])] = row[names.index(name)]
    return table


def _run(con, library_text: str, columns: dict[str, str]) -> dict[str, dict[str, object]]:
    """Translate, then execute — a translation or execution error fails the test."""
    return _answers(con, _translate(con, library_text, columns)[1], columns)


def _define_sql(sql: str, name: str) -> str:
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


def _norm(value: object) -> object:
    """A list as a sorted tuple of its normalised elements (a query's row order is not a contract)."""
    if isinstance(value, list):
        return tuple(sorted((_norm(item) for item in value), key=repr))
    return value


def _patients(engine: str, label: str, column: dict[str, object]) -> None:
    assert sorted(column) == sorted(_PATIENTS), f"[{engine}] {label}: patients {sorted(column)}"


def _assert_whole(engine: str, label: str, column: dict[str, object], expected: tuple[object, ...]) -> None:
    _patients(engine, label, column)
    for patient_id, want in zip(_PATIENTS, expected, strict=True):
        got = _norm(column[patient_id])
        context = f"[{engine}] {label}: {patient_id} answered {column[patient_id]!r}, expected {want!r}"
        if isinstance(want, tuple):
            assert isinstance(column[patient_id], list), context
        assert got == want, context


def _assert_element(engine: str, label: str, column: dict[str, object],
                    expected: tuple[tuple[str, ...] | None, ...]) -> None:
    """One element, and it is one of the patient's OWN ids (never another patient's)."""
    _patients(engine, label, column)
    for patient_id, own in zip(_PATIENTS, expected, strict=True):
        got = column[patient_id]
        context = f"[{engine}] {label}: {patient_id} answered {got!r}"
        if own is None:
            assert got is None or _norm(got) == (), context + ", expected null"
        else:
            assert not isinstance(got, list), context + f", expected ONE element of {own!r}"
            assert got in own, context + f", expected one of {own!r}"


def _assert_absent(engine: str, label: str, column: dict[str, object]) -> None:
    """Another patient's values are ABSENT from every answer — the leak's own assertion."""
    own = {"p1": set(_P1), "p2": set(_P2), "p3": set(), "p4": set(_P4)}

    def leaves(value: object) -> set:
        if isinstance(value, list):
            return set().union(*(leaves(item) for item in value)) if value else set()
        return {value}

    for patient_id in _PATIENTS:
        foreign = sorted(leaves(column[patient_id]) - own[patient_id])
        assert not foreign, f"[{engine}] {label}: {patient_id} carries other patients' values {foreign}"


def _one(expression: str) -> str:
    return _HEADER + f'define "R": {expression}\n'


def _leaves(value: object) -> tuple[object, ...]:
    """Every non-list leaf below ``value``; a null is nothing."""
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(leaf for item in value for leaf in _leaves(item))
    return (value,)


def _one(expression: str) -> str:
    return _HEADER + f'define "R": {expression}\n'


# --------------------------------------------------------------------------- the correlation
@pytest.mark.parametrize("label", sorted(_LEAK_CASES))
def test_distinct_over_an_inline_query_holds_only_the_patients_own_ids(label: str) -> None:
    expression, expected = _LEAK_CASES[label]
    for engine, con in _engines():
        column = _run(con, _one(expression), {"R": "R"})["R"]
        if label in _LIST_ANSWERS:
            # a LIST answer: until the define's shape is fixed it may sit at any nesting, but its
            # id leaves are exactly this patient's own — and never another patient's
            for patient_id, want, own in zip(_PATIENTS, expected, _IDS, strict=True):
                leaves = set(_leaves(column[patient_id]))
                assert leaves == set(_leaves(want)), f"[{engine}] {label}: {patient_id} answered {leaves!r}"
                assert leaves <= set(own), f"[{engine}] {label}: {patient_id} carries {leaves - set(own)}"
        else:
            _assert_whole(engine, label, column, expected)
        if label == "bare":
            body = _define_sql(_translate(con, _one(expression), {"R": "R"})[1], "R")
            assert "patient_id = _pt.patient_id" in body, f"[{engine}] no patient correlation in {body!r}"


@pytest.mark.parametrize("label", sorted(_LEAK_ELEMENT_CASES))
def test_an_element_of_the_distinct_list_is_the_patients_own(label: str) -> None:
    expression, expected = _LEAK_ELEMENT_CASES[label]
    for engine, con in _engines():
        table = _run(con, _one(expression), {"R": "R"})
        _assert_element(engine, label, table["R"], expected)


@pytest.mark.parametrize("label", sorted(_QUERY_CONTROLS))
def test_the_other_list_operators_over_the_same_query_stay_right(label: str) -> None:
    expression, expected = _QUERY_CONTROLS[label]
    for engine, con in _engines():
        table = _run(con, _one(expression), {"R": "R"})
        _assert_whole(engine, label, table["R"], expected)


@pytest.mark.parametrize("label", sorted(_QUERY_ELEMENT_CONTROLS))
def test_the_other_element_operators_over_the_same_query_stay_right(label: str) -> None:
    expression, expected = _QUERY_ELEMENT_CONTROLS[label]
    for engine, con in _engines():
        table = _run(con, _one(expression), {"R": "R"})
        _assert_element(engine, label, table["R"], expected)


def test_tail_of_the_same_query_drops_one_of_the_patients_own_elements() -> None:
    expression = f"Tail({_QUERY})"
    for engine, con in _engines():
        table = _run(con, _one(expression), {"R": "R"})
        _patients(engine, "Tail", table["R"])
        for patient_id, own in zip(_PATIENTS, (_P1, _P2, (), _P4), strict=True):
            got = set(table["R"][patient_id] or ())
            assert got <= set(own), f"[{engine}] Tail: {patient_id} carries {got - set(own)}"
            assert len(got) == max(len(own) - 1, 0), f"[{engine}] Tail: {patient_id} answered {got!r}"

