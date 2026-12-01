"""FHIR4-96 — a multi-source QUERY over LIST sources must iterate ELEMENTS.

``from ({1, 2, 3}) A, ({4, 5, 6}) B return A * 10 + B`` is the plainest multi-source query
there is, and it did not run at all: ``Binder Error: Table "A" does not have a column named
"patient_id"``. Three layers each assumed a source is a ROW table:

1. ``_query._translate_query``'s multi-source branch put the unnested source in the FROM as
   ``unnest([1, 2, 3]) AS A``. In DuckDB that makes ``A`` a STRUCT(unnest INTEGER), not the
   element — so even ``where A > 1`` failed with ``Cannot compare values of type STRUCT(unnest
   INTEGER)``. Its sibling (the no-return tuple branch) already wrapped the same source as
   ``(SELECT unnest AS A FROM unnest(...))``, which is the shape every alias reference needs.
2. the alias was registered WITHOUT its source AST, so ``A + B`` read ``B.resource`` (a row
   column) instead of the element; the PRIMARY source was registered with its AST and read
   ``A`` correctly, which is why the two aliases of one query disagreed.
3. ``CTEManager._add_patient_id`` took patient_id from ``<first source alias>.patient_id``. A
   list source has no such column, so the definition CTE must cross-join ``_patients`` and
   project ``_pt.patient_id`` — the doctrine already used for the ``_lt_unnest`` shape.

A LIST-valued DEFINE (``define "A2": {1, 2, 3}``) as a source had the mirror defect: its CTE
is ONE ROW holding the WHOLE list, so ``from "A2" A, "B2" B return A * 10 + B`` folded two
rows and answered the CONCATENATED list ``[1, 2, 3, 4, 5, 6]`` — a plausible number over the
wrong multiplicity, which is worse than a binder error (FHIR4-86/87 doctrine: the shape comes
from ``DefinitionMeta``, never from the SQL text).

The referee asserts the CROSS PRODUCT as a multiset and asserts it differs from the elementwise
and single-row answers, so the test cannot pass by luck. Lists are compared as multisets: a
multi-row define's list is materialised per consumer and ``list()`` over an unordered source
may return any permutation (FHIR4-109).

REPAIRED BY WP-35: the list sources here are patient-INDEPENDENT literals, so the list-vs-list
cases assert the ELEMENT SHAPE and are structurally blind to a patient-correlation defect —
`from "G" Y, "Ids" Z return Y` (a per-patient navigation define x a per-patient element-rows
define) was dropping the source-to-source tie while this file passed. The per-patient case below
now uses those two defines and asserts the EXCLUDED rows as well; the correlation itself is
refereed by ``test_wp35_multi_source_patient_correlation.py``.
"""

from __future__ import annotations

import json
from collections import Counter
from contextlib import contextmanager

import duckdb

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

#: p1 has two conditions, p2 one, p3 none — so a patient-correlated answer is distinguishable
#: from an uncorrelated one. Each patient also has its OWN name, and the values are mutually
#: disjoint in BOTH dimensions: `{1,2,3}`/`{4,5,6}` below are patient-INDEPENDENT literals, so
#: the list-vs-list tests in this file cannot see a missing patient correlation at all (both
#: sources answer the same list for every patient). WP-35 is the referee for that property —
#: `test_wp35_multi_source_patient_correlation.py` — and the per-patient case here uses the
#: navigation define below, not a literal.
_CONDITIONS = {"p1": ["c1", "c2"], "p2": ["c3"], "p3": []}
_GIVEN = {"p1": ["Ann", "Jane"], "p2": ["Bob"], "p3": []}

_HEAD = """library F96 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": exists (Patient)
define "Denominator": "Initial Population"
define "Numerator": "Initial Population"
define "G": Patient.name.given
define "Ids": [Condition] C return C.id
"""

#: SHAPE controls only: patient-independent literals, so a cross-patient correlation defect is
#: invisible here by construction (there is no patient for either source to belong to).
_LISTS = 'define "A2": {1, 2, 3}\ndefine "B2": {4, 5, 6}\n'

#: A*10+B over 1..3 x 4..6 — nine values, all distinct, and no value in the elementwise
#: (3) or single-row (1) answers.
_CROSS = [14, 15, 16, 24, 25, 26, 34, 35, 36]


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
    for build in (_python_connection, no_python_connection):
        with build() as con:
            yield con


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, "
        "patient_ref VARCHAR)"
    )
    for pid, conditions in _CONDITIONS.items():
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [
                pid,
                "Patient",
                json.dumps(
                    {
                        "resourceType": "Patient",
                        "id": pid,
                        "name": [{"given": _GIVEN[pid]}],
                    }
                ),
                pid,
            ],
        )
        for cid in conditions:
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


def _result(con, definitions: str, query: str):
    """The define's own column, translated by this tree and executed."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEAD + definitions + f'define "D": {query}\n')
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library,
        output_columns={"Initial Population": "Initial Population", "D": "D"},
    )
    _load(con)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return {str(row[0]): row[names.index("D")] for row in cursor.fetchall()}


def _elements(value, pid: str) -> Counter:
    """The define's list as a multiset of elements (order is not part of the contract)."""
    assert value is not None, f"{pid}: the define answered NULL, so the query did not run"
    items = json.loads(value) if isinstance(value, str) else value
    if not isinstance(items, list):
        items = [items]
    return Counter(
        json.dumps(item, sort_keys=True) if isinstance(item, dict) else str(item)
        for item in items
    )


def test_a_multi_source_query_over_list_literals_runs_and_crosses():
    """The card's repro: it must run, and it must be a CROSS PRODUCT of elements."""
    for con in _engines():
        answered = _result(con, "", "from ({1, 2, 3}) A, ({4, 5, 6}) B return A * 10 + B")
        assert set(answered) == set(_CONDITIONS), answered
        for pid in _CONDITIONS:
            elements = _elements(answered[pid], pid)
            assert elements == Counter(str(value) for value in _CROSS), (pid, elements)
            assert len(elements) == 9, f"{pid}: {len(elements)} elements, not 9"


def test_the_where_clause_filters_the_elements_not_a_row_struct():
    """`where A > 1` compares the ELEMENT: it used to binder-fail on STRUCT(unnest INTEGER)."""
    for con in _engines():
        answered = _result(
            con, "", "from ({1, 2, 3}) A, ({4, 5, 6}) B where A > 1 return A * 10 + B"
        )
        for pid in _CONDITIONS:
            elements = _elements(answered[pid], pid)
            assert elements == Counter(["24", "25", "26", "34", "35", "36"]), (pid, elements)


def test_a_stored_list_define_contributes_its_elements():
    """A list define is N elements, not one row holding the list (FHIR4-87's doctrine)."""
    for con in _engines():
        answered = _result(con, _LISTS, 'from "A2" A, "B2" B return A * 10 + B')
        for pid in _CONDITIONS:
            elements = _elements(answered[pid], pid)
            assert elements == Counter(str(value) for value in _CROSS), (pid, elements)
            # The wrong-multiplicity answer was the two lists concatenated.
            assert elements != Counter(["1", "2", "3", "4", "5", "6"]), (
                pid,
                "the stored list was read as ONE row",
            )


def test_a_list_define_and_a_list_literal_agree():
    """Mixed sources take the same path; the inline literal is the control."""
    for con in _engines():
        mixed = _result(con, _LISTS, 'from "A2" A, ({4, 5, 6}) B return A * 10 + B')
        inline = _result(con, "", "from ({1, 2, 3}) A, ({4, 5, 6}) B return A * 10 + B")
        for pid in _CONDITIONS:
            assert _elements(mixed[pid], pid) == _elements(inline[pid], pid), pid


def test_a_list_source_pairs_with_a_rows_source_per_patient():
    """p1 (2 names x 2 conditions) = 4 pairs; p2 (1 name x 1 condition) = 1; p3 (no name) = none.

    ``return all`` keeps the tuples so the MULTIPLICITY is asserted; a plain ``return`` would
    de-duplicate the two elements and only emptiness would survive.

    WP-35 REPAIR: this case used to pair the patient-INDEPENDENT literal ``{10, 20}`` with a
    retrieve, so it could not see a missing patient correlation — the literal belongs to no
    patient, and the only per-patient source was the retrieve. It now pairs the per-patient
    NAVIGATION define ``G`` (``Patient.name.given``) with the per-patient element-rows define
    ``Ids`` (``[Condition] C return C.id``): two sources that CAN disagree about which patient
    they belong to. The values are asserted per patient and the leak is asserted ABSENT — before
    WP-35 the untied cross product put every patient's names into p1's answer.
    """
    for con in _engines():
        answered = _result(con, "", 'from "G" N, "Ids" Z return all N')
        assert _elements(answered["p1"], "p1") == Counter({"Ann": 2, "Jane": 2})
        assert _elements(answered["p2"], "p2") == Counter({"Bob": 1})
        assert _elements(answered["p3"], "p3") == Counter()
        # The excluded rows, named: p1 holds no other patient's name.
        assert "Bob" not in _elements(answered["p1"], "p1"), answered["p1"]


def test_a_multi_source_query_without_a_return_clause_still_yields_tuples():
    """The tuple branch was already correct — it is the CONTROL for the element shape."""
    for con in _engines():
        answered = _result(con, "", "from ({1, 2, 3}) A, ({4, 5, 6}) B")
        expected = Counter(
            json.dumps({"A": str(a), "B": str(b)}, sort_keys=True, separators=(",", ":"))
            for a in (1, 2, 3)
            for b in (4, 5, 6)
        )
        for pid in _CONDITIONS:
            assert _elements(answered[pid], pid) == expected, pid
