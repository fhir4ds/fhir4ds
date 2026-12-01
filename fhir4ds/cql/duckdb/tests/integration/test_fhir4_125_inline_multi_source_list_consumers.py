"""FHIR4-125 — LIST consumers of an INLINE multi-source query read the ELEMENT, not the patient key.

A multi-source query whose sources are per-patient lists materializes its rows as
``(patient_id, <value>)`` (``expressions/_query.py``, ``_multi_return_sql``). That is a
row SHAPE, and every list consumer rebuilds its own element list out of it. Two of those
rebuilds assumed a single-column projection — ``columns[0]`` — and
``_utils._coerce_query_rows_to_list`` also DROPPED the columns it did not project, so the
value column disappeared:

* ``Count(from "G" Y, "Ids" Z return Y)`` projected ``Z.patient_id AS __cql_list_value``:
  the "list" was the patient's own (deduplicated) patient id, so ``Count`` answered **1**
  for a patient with two names. The pre-WP-35 tree answered 2 — by ACCIDENT (it read the
  primary's patient key, one distinct value per patient as well, but the row count happened
  to differ) — so the wrongness was invisible to both trees.
* ``First(...)`` rebuilt the select from the source's ``FROM``/``WHERE`` and dropped its
  JOIN list, leaving ``Z`` referenced but unreferenced: ``Binder Error: Referenced table
  "Z" not found``. Its resource-id tie-breaker also read ``<alias>.resource``, which an
  element row does not have.

WHY THIS FILE EXISTS: the FHIR4-96 referee covered two stored-list define sources built
from PATIENT-INDEPENDENT literals, so it could not disagree about a patient, and the WP-35
referee covers the query-as-a-DEFINE spelling (``define "Named": from … return Y``), which
takes a different lowering entirely (the define's CTE, not the inline rows-to-list
rebuild). Neither could see this. The referee here therefore:

* pairs a navigation define (a stored list) with an element-rows define (both per-patient);
* gives every patient DISJOINT values and asserts the whole answer per patient, the
  EXCLUDED values explicitly — a cross product over a one-patient fixture looks correct;
* asserts the INLINE spelling equals the NAMED spelling (the spelling that works) — the card's
  own gate;
* asserts ``First`` ANSWERS instead of binder-failing, and that a patient with no rows
  answers 0/``{}`` rather than another patient's values;
* keeps the WP-35 control that a list LITERAL source still gets no patient correlation.

Element ORDER is not a CQL contract (a query's row order is unspecified, and the list a
consumer aggregates is hash-ordered over a DISTINCT source), so ``First`` is asserted by
MEMBERSHIP: one of that patient's own values, never another patient's.
"""

from __future__ import annotations

import json
from collections import Counter
from contextlib import contextmanager

import duckdb

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEAD = """library Fhir4125 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": exists (Patient)
define "G": Patient.name.given
define "Ids": [Condition] C return C.id
"""

#: The spelling the card is about (inline source) and the one that works (a named define).
_INLINE = '(from "G" Y, "Ids" Z return Y)'

#: Every patient's values are DISJOINT from every other patient's, so any value that
#: appears for the wrong patient is a leak: p1 Ann/Jane, p2 Bob (NO Condition), p3 Zoe,
#: p4 Cid/Bo.
_PATIENTS = {
    "p1": {"given": ["Ann", "Jane"], "conditions": ["c1", "c2"]},
    "p2": {"given": ["Bob"], "conditions": []},
    "p3": {"given": ["Zoe"], "conditions": ["c3"]},
    "p4": {"given": ["Cid", "Bo"], "conditions": ["c4", "c5"]},
}

#: `Count`/`Length` of the inline query per patient: the patient's OWN distinct values.
_COUNT = {"p1": 2, "p2": 0, "p3": 1, "p4": 2}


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
                        "name": [{"given": spec["given"]}],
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


def _translate(con, query, extra_defines: str = ""):
    """The define's translated population SQL (nothing executed yet)."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEAD + extra_defines + f'define "D": {query}\n')
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library,
        output_columns={"Initial Population": "Initial Population", "D": "D"},
    )


def _result(con, query, extra_defines: str = ""):
    sql = _translate(con, query, extra_defines)
    _load(con)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return {str(row[0]): row[names.index("D")] for row in cursor.fetchall()}


def _elements(value) -> Counter:
    """A define's value as a multiset-ish set of texts (element order is not a contract)."""
    items = json.loads(value) if isinstance(value, str) else value
    if items is None:
        return Counter()
    if not isinstance(items, list):
        items = [items]
    # A list-typed define transports as a LIST of the list; unwrap one nesting level.
    if len(items) == 1 and isinstance(items[0], list):
        items = items[0]
    return Counter(str(item) for item in items)


def _foreign_values(pid: str) -> set[str]:
    return {
        value
        for other, spec in _PATIENTS.items()
        if other != pid
        for value in spec["given"]
    }


# ── The card's repro: Count ───────────────────────────────────────────────────────────────


def test_count_of_the_inline_query_matches_the_named_spelling_per_patient():
    """Before the fix p1 answered 1: the element list was the patient's own patient id."""
    for con in _engines():
        inline = _result(con, f'Count{_INLINE}')
        named = _result(con, 'Count("Named")', extra_defines=f'define "Named": {_INLINE}\n')
        assert set(inline) == set(_PATIENTS), inline
        for pid, expected in _COUNT.items():
            assert inline[pid] == expected, (pid, inline[pid], "expected", expected)
            # The spelling that already worked, per patient — the card's own gate.
            assert inline[pid] == named[pid], (pid, "inline", inline[pid], "named", named[pid])


def test_a_patient_with_no_rows_counts_zero_not_another_patients_rows():
    """p2 has no Condition, so its cross product is empty: 0, never p1's or p3's values."""
    for con in _engines():
        inline = _result(con, f'Count{_INLINE}')
        assert inline["p2"] == 0, inline


# ── First / Last ─────────────────────────────────────────────────────────────────────────


def test_first_of_the_inline_query_answers_an_element_instead_of_binder_failing():
    """Before the fix: `Binder Error: Referenced table "Z" not found!` (the JOIN was dropped)."""
    for con in _engines():
        answered = _result(con, f'First{_INLINE}')
        assert set(answered) == set(_PATIENTS), answered
        for pid, spec in _PATIENTS.items():
            value = answered[pid]
            if not spec["conditions"] or not spec["given"]:
                # No rows → an empty list → First is null (CQL §First of {}).
                assert value is None, (pid, value)
                continue
            assert value is not None, (pid, "First answered NULL for a patient with rows")
            assert str(value) in spec["given"], (pid, value, "expected one of", spec["given"])
            assert str(value) not in _foreign_values(pid), (pid, value, "belongs to another patient")


def test_last_of_the_inline_query_answers_an_element_instead_of_binder_failing():
    """Same rebuild as First (the JOIN list and the element column are shared)."""
    for con in _engines():
        answered = _result(con, f'Last{_INLINE}')
        assert set(answered) == set(_PATIENTS), answered
        for pid, spec in _PATIENTS.items():
            value = answered[pid]
            if not spec["conditions"] or not spec["given"]:
                assert value is None, (pid, value)
                continue
            assert str(value) in spec["given"], (pid, value, "expected one of", spec["given"])
            assert str(value) not in _foreign_values(pid), (pid, value, "belongs to another patient")


# ── The SQL shapes that made the two answers wrong ────────────────────────────────────────


def test_the_element_list_never_projects_the_patient_key():
    """The shape pin: the list column is the ELEMENT, and the dropped JOIN is back."""
    for con in _engines():
        sql = " ".join(_translate(con, f'Count{_INLINE}').split())
        assert "AS __cql_list_value" in sql, sql
        assert "patient_id AS __cql_list_value" not in sql, sql
        # The multi-source CROSS JOIN whose alias the WHERE correlates must survive.
        assert 'CROSS JOIN (SELECT * FROM "Ids") AS Z' in sql, sql
        # ... and so must the WP-35 source-to-source tie.
        assert "Z.patient_id = Y.patient_id" in sql, sql

        first_sql = " ".join(_translate(con, f'First{_INLINE}').split())
        assert 'CROSS JOIN (SELECT * FROM "Ids") AS Z' in first_sql, first_sql
        # An element row has no `resource` column, so the tie-breaker cannot read one.
        assert "json_extract_string(Y.resource" not in first_sql, first_sql


# ── The WP-35 control must not regress ───────────────────────────────────────────────────


def test_a_list_literal_source_keeps_its_uncorrelated_lowering():
    """A PATIENT-INDEPENDENT list source is nobody's patient: it gets no patient tie.

    The control WP-35 added, re-asserted here because the same rebuild was touched: turning
    every source into a key-carrying party would make the literal answer from one patient's
    rows only.
    """
    expected = {"p1": ["1", "2"], "p2": [], "p3": ["1", "2"], "p4": ["1", "2"]}
    for con in _engines():
        answered = _result(con, 'from ({1, 2}) N, "Ids" Z return N')
        assert set(answered) == set(_PATIENTS), answered
        for pid, values in expected.items():
            assert _elements(answered[pid]) == Counter(values), (pid, _elements(answered[pid]))
        sql = " ".join(_translate(con, 'from ({1, 2}) N, "Ids" Z return N').split())
        assert "N.patient_id" not in sql, sql
