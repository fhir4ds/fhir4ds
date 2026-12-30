"""WP-30 — Combine over an inline query source reads the CURRENT patient's rows only.

``Combine([Patient] P return P.id, '|')`` wrapped its query source with a private
rows-to-list helper that copied the uncorrelated select verbatim. Nothing tied the
rows to the patient being answered, so every patient was answered from EVERY
patient's rows: all three patients read ``'p2|p1|p3'``, and
``Combine([Patient] P where P.gender = 'female' return P.id, '|')`` gave the female
patient's id to the male patient. No error — a wrong answer that looks right.

The query source is now materialised by the list operators' source helper, the same
correlated per-patient list ``Count``/``First``/``Length`` build. Values only, both
engines; list order is not asserted (it is not a CQL guarantee).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

PATIENTS: dict[str, dict] = {
    "p1": {"resourceType": "Patient", "id": "p1", "gender": "female"},
    "p2": {"resourceType": "Patient", "id": "p2"},
    "p3": {"resourceType": "Patient", "id": "p3", "gender": "male"},
    "p4": {"resourceType": "Patient", "id": "p4", "gender": "female"},
}
#: observation id -> patient
OBSERVATIONS = {"o1": "p1", "o2": "p1", "o4": "p3", "o5": "p3", "o6": "p4"}
_P = ("p1", "p2", "p3", "p4")

LIBRARY = """library CombineQuerySource version '1.0'
using FHIR version '4.0.1'
context Patient

define "OwnId": Combine((from [Patient] P return P.id), '|')
define "OwnIdNoFrom": Combine(([Patient] P return P.id), '|')
define "FemaleIds": Combine([Patient] P where P.gender = 'female' return P.id, '|')
define "ObsIds": Combine((from [Observation] O return O.id), '|')
define "LiteralQuery": Combine((from {'a', 'b'} X return X & '!'), '-')
define "NestedObsIds": from [Observation] O return Combine((from [Observation] X return X.id), '|')
define "NestedWhere": exists([Observation] O where Combine((from [Patient] P return P.id), '|') = 'p3')
"""

#: column -> patient -> answer. A string stands for "this exact string"; a set for
#: "exactly these elements, in any order" (the list's order is not a CQL guarantee);
#: a list for "exactly this list".
EXPECTED: dict[str, dict[str, object]] = {
    "OwnId": {"p1": "p1", "p2": "p2", "p3": "p3", "p4": "p4"},
    "OwnIdNoFrom": {"p1": "p1", "p2": "p2", "p3": "p3", "p4": "p4"},
    # The leak's worst case: each female patient answers with HER OWN id, nobody else's.
    "FemaleIds": {"p1": "p1", "p2": None, "p3": None, "p4": "p4"},
    "ObsIds": {"p1": {"o1", "o2"}, "p2": set(), "p3": {"o4", "o5"}, "p4": {"o6"}},
    # A patient-independent source gets no correlation at all.
    "LiteralQuery": {"p1": "a!-b!", "p2": "a!-b!", "p3": "a!-b!", "p4": "a!-b!"},
    # A plain `return` removes duplicate results (CQL §Query; FHIR4-112). Every row of a
    # patient yields the same joined string, so the patient's list holds it ONCE — and that
    # element names only the patient's own observations. (One element per ROW was the
    # unde-duplicated expectation this pin used to carry.)
    #
    # The elements of that one joined string are a SET, not a fixed spelling. The inner
    # query `(from [Observation] X return X.id)` has no sort clause, and the CQL 1.5
    # Author's Guide (Sorting) says: "If no sort clause is provided, the order of the
    # result is undefined and may vary by implementation." Measured (FHIR4-156): the same
    # population SQL on this data returns `o4|o5` about 11 runs in 12 and `o5|o4` the
    # rest, on both engines, because the list is an unordered scan under 32 threads. The
    # exact strings this pin used to carry made it fail about one run in twelve under
    # parallel load, which is the "order-dependent" whole-suite failure.
    "NestedObsIds": {
        "p1": {"o1", "o2"},
        "p2": set(),
        "p3": {"o4", "o5"},
        "p4": {"o6"},
    },
    "NestedWhere": {"p1": False, "p2": False, "p3": True, "p4": False},
}
COLUMNS = {name: name for name in EXPECTED}
assert set(COLUMNS) == set(re.findall(r'define "([A-Za-z]+)"', LIBRARY))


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
            for patient_id, resource in PATIENTS.items():
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [patient_id, "Patient", json.dumps(resource), patient_id],
                )
            for observation_id, patient_id in OBSERVATIONS.items():
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [observation_id, "Observation",
                     json.dumps({"resourceType": "Observation", "id": observation_id,
                                 "status": "final"}), patient_id],
                )
            yield label, con


def _population(con) -> tuple[dict[str, dict[str, object]], str]:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(LIBRARY)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(library=library, output_columns=COLUMNS)
    return _answers(con, sql), sql


def _answers(con, sql: str) -> dict[str, dict[str, object]]:
    """Patient -> value, per requested column, for one execution of the population SQL."""
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    answers: dict[str, dict[str, object]] = {column: {} for column in COLUMNS}
    for row in cursor.fetchall():
        for column in COLUMNS:
            answers[column][str(row[0])] = row[names.index(column)]
    return answers


def _as_set(value: object) -> set[str]:
    """A joined string as its set of elements; null as the empty set."""
    return set() if value is None else set(str(value).split("|"))


@pytest.mark.parametrize("column", ["OwnId", "OwnIdNoFrom", "FemaleIds", "LiteralQuery", "NestedWhere"])
def test_an_inline_query_source_is_read_for_the_current_patient_only(column: str) -> None:
    for label, con in _engines():
        answers, _ = _population(con)
        assert answers[column] == EXPECTED[column], f"[{label}] {column}: {answers[column]}"


@pytest.mark.parametrize("column", ["ObsIds"])
def test_the_joined_elements_are_exactly_the_patients_own_in_any_order(column: str) -> None:
    for label, con in _engines():
        answers, _ = _population(con)
        got = answers[column]
        for patient_id in _P:
            assert _as_set(got[patient_id]) == EXPECTED[column][patient_id], (
                f"[{label}] {column} for {patient_id}: {got[patient_id]!r}"
            )


def test_a_nested_query_source_names_only_the_enclosing_patients_rows() -> None:
    """One element per patient, and it names that patient's observations only.

    The inner ``Combine`` is evaluated per enclosing observation row and is correlated to
    that row's patient; because a plain ``return`` removes duplicate results, the patient's
    identical elements collapse to one. A leak would show as another patient's id inside
    the element; the old, unde-duplicated behaviour as one element per row.
    """
    for label, con in _engines():
        answers, _ = _population(con)
        assert_nested_obs_ids(label, answers["NestedObsIds"])


def assert_nested_obs_ids(label: str, got: dict[str, object]) -> None:
    """One element per patient, and its joined elements are exactly that patient's own."""
    for patient_id, expected in EXPECTED["NestedObsIds"].items():
        elements = got[patient_id]
        assert isinstance(elements, list) and len(elements) == (1 if expected else 0), (
            f"[{label}] NestedObsIds for {patient_id}: expected one element, got {elements!r}"
        )
        if expected:
            assert _as_set(elements[0]) == expected, (
                f"[{label}] NestedObsIds for {patient_id}: {elements[0]!r} does not name "
                f"exactly {sorted(expected)}"
            )


def test_the_nested_joined_elements_do_not_depend_on_scan_order() -> None:
    """FHIR4-156 regression for the cause. The unsorted inner query may return its rows
    in either order from run to run (CQL 1.5 Author's Guide: undefined without a sort
    clause), so the answer is asserted as elements, not as a spelling, and must hold on
    EVERY run. With the old exact-string expectation this fails within a few dozen runs
    (about 1 in 12 on a 32-thread box). The spellings seen are reported for the record."""
    spellings: set[str] = set()
    # 24 runs per engine: with about one run in twelve deviating from the common
    # spelling, the old exact-string expectation fails this about 96 times in 100.
    runs = 24
    for label, con in _engines():
        # Translate once; the nondeterminism is in EXECUTING the same SQL again.
        _, sql = _population(con)
        for _ in range(runs):
            answers = _answers(con, sql)
            assert_nested_obs_ids(label, answers["NestedObsIds"])
            spellings.add(f"{label}:{answers['NestedObsIds']['p3'][0]}")
    print(f"\nNestedObsIds spellings for p3 over {runs} runs: {sorted(spellings)}")


def test_the_query_source_is_correlated_to_the_patient_it_is_answered_for() -> None:
    """The list subquery carries the patient predicate; no private uncorrelated wrap is left."""
    for label, con in _engines():
        _, sql = _population(con)
        start = sql.index('"OwnId" AS ')
        own = sql[start : start + 600]
        assert "WHERE P.patient_id = _pt.patient_id) AS _agg" in own, (
            f"[{label}] the query source is not correlated to the patient:\n{own}"
        )
        assert "_cql_combine_source" not in sql, (
            f"[{label}] a query source still goes through the uncorrelated private wrap"
        )
        nested_at = sql.index('"NestedObsIds" AS ')
        assert "X.patient_id = O.patient_id" in sql[nested_at : nested_at + 900], (
            f"[{label}] the nested query source is not correlated to its enclosing row"
        )
