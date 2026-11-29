"""WP-35 — two PER-PATIENT list sources in one multi-source query must be tied to one patient.

The defect, with its measured history. For

    define "G": Patient.name.given                       -- a stored-list navigation define
    define "Ids": ([Condition] C return C.id)            -- an element-rows define
    define "Bad": from "G" Y, "Ids" Z return Y

three lowers were measured on this tree's ancestors:

* ``be0dedff2c0`` (parent) — CORRECT: ``WHERE Z.patient_id = Y.patient_id AND Y.patient_id =
  _pt.patient_id``.
* ``496be0ee272`` (FHIR4-96, this lane) — DROPPED the source-to-source tie. ``_element_source_item``
  began lowering a stored-list primary through ``SELECT unnest(__src.value) AS Y,
  __src.patient_id FROM "G" AS __src``, and the correlation loop's "the primary alias supplies
  patient_id" assumption skipped the tie for every source it considered a LIST — including that
  one, whose element item carries the key. The consequence was LOUD there ("More than one row
  returned by a subquery").
* ``16b966fc64c`` (FHIR4-92) — made it SILENT: the define became ``PATIENT_MULTI_VALUE`` with a
  ``SELECT DISTINCT Z.patient_id, CAST(Y AS VARCHAR)`` projection, so instead of failing it
  answered every patient's rows for every patient. Measured: p1 and p3 both answered
  ``['Ann', 'Jane', 'Zoe']``.

WHY THIS FILE EXISTS AT ALL: ``test_fhir4_96_multi_source_list_query.py`` covers two stored-list
define sources and passed while the tie was gone — its lists are PATIENT-INDEPENDENT literals
(``{1, 2, 3}``), so the sources cannot disagree about which patient they belong to. That referee
was VACUOUS for this property: it covered the SHAPE and was blind to the CORRELATION. It has been
repaired (a per-patient navigation define and a per-patient element-rows define were added), and
this file is the referee that would have caught FHIR4-96:

* the PRIMARY is a navigation define and the SECONDARY an element-rows define (both per-patient);
* every patient's answer is asserted, the EXCLUDED rows explicitly — a cross product over a
  one-patient fixture looks correct, and a subset assertion cannot see a leak at all;
* the emitted SQL must tie the two source aliases.

Fixtures are chosen so a leak is visible: every patient's values are DISJOINT from every other's
(p1 Ann/Jane/Doe, p2 Bob/Poe, p3 Zoe/Roe), and p2 has no Condition, so a missing tie shows up as
another patient's value appearing where it cannot come from any other source.
"""

from __future__ import annotations

import json
from collections import Counter
from contextlib import contextmanager

import duckdb

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEAD = """library Wp35 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": exists (Patient)
define "G": Patient.name.given
define "G2": Patient.name.family
define "Ids": [Condition] C return C.id
"""

#: Per-patient, mutually disjoint values: p1 Ann/Jane/Doe (2 conditions), p2 Bob/Poe (none),
#: p3 Zoe/Roe (1 condition). Any value that appears for another patient is a leak.
_PATIENTS = {
    "p1": {"given": ["Ann", "Jane"], "family": "Doe", "conditions": ["c1", "c2"]},
    "p2": {"given": ["Bob"], "family": "Poe", "conditions": []},
    "p3": {"given": ["Zoe"], "family": "Roe", "conditions": ["c3"]},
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


def _engines():
    """Both execution surfaces: the Python UDF fallback and the no-Python (C++ + macros) one."""
    for build in (_python_connection, no_python_connection):
        with build() as con:
            yield con


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, "
        "patient_ref VARCHAR)"
    )
    for pid, spec in _PATIENTS.items():
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [
                pid,
                "Patient",
                json.dumps(
                    {
                        "resourceType": "Patient",
                        "id": pid,
                        "name": [{"family": spec["family"], "given": spec["given"]}],
                    }
                ),
                pid,
            ],
        )
        for cid in spec["conditions"]:
            con.execute(
                "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                [
                    cid,
                    "Condition",
                    json.dumps(
                        {
                            "resourceType": "Condition",
                            "id": cid,
                            "subject": {"reference": f"Patient/{pid}"},
                        }
                    ),
                    pid,
                ],
            )


def _translate(con, query: str):
    """The define's translated population SQL (nothing executed yet)."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEAD + f'define "D": {query}\n')
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library,
        output_columns={"Initial Population": "Initial Population", "D": "D"},
    )


def _result(con, query: str):
    sql = _translate(con, query)
    _load(con)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return {str(row[0]): row[names.index("D")] for row in cursor.fetchall()}


def _elements(value, pid: str) -> Counter:
    """The define's list as a multiset of elements (element order is not a contract)."""
    assert value is not None, f"{pid}: the define answered NULL, so the query did not run"
    items = json.loads(value) if isinstance(value, str) else value
    if not isinstance(items, list):
        items = [items]
    return Counter(str(item) for item in items)


def _assert_answers(answered, expected: dict[str, list[str]]) -> None:
    """Every patient's WHOLE answer, and no value belonging to any other patient."""
    assert set(answered) == set(_PATIENTS), answered
    for pid, values in expected.items():
        got = _elements(answered[pid], pid)
        assert got == Counter(values), (pid, got, "expected", Counter(values))
    # The excluded rows, asserted directly: values that CANNOT come from this patient's own
    # sources. A cross product over a one-patient fixture (or a subset assertion) misses these.
    foreign = {
        pid: {v for other, spec in _PATIENTS.items() if other != pid
              for v in spec["given"] + [spec["family"]] + spec["conditions"]}
        for pid in _PATIENTS
    }
    for pid, values in expected.items():
        got = _elements(answered[pid], pid)
        leaked = set(got) & foreign[pid]
        assert not leaked, f"{pid}: rows belonging to another patient appeared: {sorted(leaked)}"


def test_a_navigation_define_and_an_element_rows_define_do_not_cross_patients():
    """The card's repro. Before the fix p1 and p3 both answered ['Ann', 'Jane', 'Zoe']."""
    #: p2 has NO condition, so its row set is empty; p1 and p3 see only their own names.
    expected = {"p1": ["Ann", "Jane"], "p2": [], "p3": ["Zoe"]}
    for con in _engines():
        answered = _result(con, 'from "G" Y, "Ids" Z return Y')
        _assert_answers(answered, expected)


def test_the_mirrored_source_order_is_tied_as_well():
    """A per-patient list source in the SECONDARY position needs the tie just as much."""
    expected = {"p1": ["Doe"], "p2": [], "p3": ["Roe"]}
    for con in _engines():
        answered = _result(con, 'from "Ids" Z, "G2" W return W')
        _assert_answers(answered, expected)


def test_two_navigation_defines_are_tied_to_one_patient():
    """Two per-patient stored-list sources: one patient's names, never two patients' crossed.

    The projection reads BOTH aliases on purpose. Returning only the primary cannot see the
    defect at all: its values are the primary's own either way (the untied cross product just
    repeats them), which is why a one-sided projection is not a referee for this property.
    """
    expected = {
        "p1": ["Ann-Doe", "Jane-Doe"],
        "p2": ["Bob-Poe"],
        "p3": ["Zoe-Roe"],
    }
    for con in _engines():
        answered = _result(con, 'from "G" Y, "G2" W return Y & \'-\' & W')
        assert set(answered) == set(_PATIENTS), answered
        for pid, values in expected.items():
            got = _elements(answered[pid], pid)
            assert got == Counter(values), (pid, got, "expected", Counter(values))


def test_the_where_clause_and_the_tie_are_both_emitted():
    """A where clause filters the elements; the tie still has to be there."""
    expected = {"p1": ["Jane"], "p2": [], "p3": []}
    for con in _engines():
        answered = _result(con, 'from "G" Y, "Ids" Z where Y = \'Jane\' return Y')
        _assert_answers(answered, expected)


def test_the_emitted_sql_ties_the_two_source_aliases():
    """The shape pin: `Z.patient_id = Y.patient_id` (either direction) plus the rows party."""
    for con in _engines():
        sql = " ".join(_translate(con, 'from "G" Y, "Ids" Z return Y').split())
        ties = (
            "Z.patient_id = Y.patient_id" in sql
            or "Y.patient_id = Z.patient_id" in sql
        )
        assert ties, sql
        # The secondary must not be left correlated to the OUTER query only: that is the
        # FHIR4-96 shape, which crossed every patient's rows into every patient's answer.
        assert "WHERE Z.patient_id = _pt.patient_id" not in sql, sql


def test_a_list_literal_source_keeps_its_uncorrelated_lowering():
    """The control: a PATIENT-INDEPENDENT list source is nobody's patient, so it gets no tie.

    It also proves the fix did not turn every list source into a key party: the literal is
    CROSS joined and `Ids` still restricts the rows to the patient.
    """
    expected = {"p1": ["1", "2"], "p2": [], "p3": ["1", "2"]}
    for con in _engines():
        answered = _result(con, 'from ({1, 2}) N, "Ids" Z return N')
        _assert_answers(answered, expected)
        sql = " ".join(_translate(con, 'from ({1, 2}) N, "Ids" Z return N').split())
        assert "N.patient_id" not in sql.replace("__src.patient_id", ""), sql
