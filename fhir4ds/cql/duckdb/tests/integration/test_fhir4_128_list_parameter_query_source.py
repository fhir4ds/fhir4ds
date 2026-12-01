"""FHIR4-128 — a list-typed PARAMETER as a query source binds its alias to each ELEMENT.

A **list-typed parameter** used where a **stored-list define** already worked answered nothing.
Both spellings failed, each through its own symptom, from ONE mechanism:

    parameter "P" List<Integer> default {1, 2, 3}
    define "R1": from "P" X where X > 3 return X   -- Binder Error: Referenced table "X" not found
    define "R2": ("P") X return X                  -- More than one row returned by a subquery

FHIR4-96/WP-35 built the machinery for a DEFINE source (`expressions/_query.py`:
`_element_source_item` binds the alias to `unnest(<cte>.value)`, `_source_has_patient_key` gates
the correlation). A parameter is neither a retrieve nor a define, so it fell through to the
generic ROW path in THREE layers that each assumed "a query source is a row table":

* the ALIAS CLASSIFIERS (`_core._translate_identifier`'s bare-alias branch,
  `_query._alias_is_element_value`) recognised an element source only by AST shape —
  a `ListExpression` or a nested `Query` — so a parameter reference was qualified
  `X.resource`, a column an element row does not have (the loud Binder Error);
* the SHAPE INFERENCE (`inference._query_source_contributes_elements`) knew a list only as a
  literal or as a define whose `DefinitionMeta.stores_list_value` is set, so the query stayed
  `UNKNOWN` and `cte_manager` wrapped it as a per-patient SCALAR — one row, hence
  "More than one row returned by a subquery" for any list with two or more elements (the loud
  InvalidInputException);
* the typed-EMPTY list (``{} as List<T>``, the node an authored empty default lowers to) put a
  bare ``FROM (CAST([] AS INTEGER[]))`` in the select (``Parser Error``).

A parameter has no `DefinitionMeta`, so there is nothing to ask: the answer is its DECLARED type
(`context.is_list_typed_parameter` — `List<T>`), which is also what the WP-33 resolver
(`_core._parameter_list_reference_ast`) uses to lower the reference to the list it stands for.

THE REFEREE. Four silent cross-patient defects were found in this area in one day, every one of
them missed by a one-patient fixture, so this file asserts, on both engines:

* the parameter spelling and the equivalent DEFINE spelling answer the SAME thing per patient;
* a PER-PATIENT source beside a parameter source stays on its own patient — every patient's
  values are disjoint, one patient has no rows at all, and the other patients' values are
  asserted ABSENT (a cross product over one patient looks correct);
* the parameter is patient-INDEPENDENT: it answers for the patient with no rows, and no
  per-patient value ever appears in a parameter-only answer;
* a supplied list behaves like the default (both spellings); a supplied EMPTY list and an
  empty default answer EMPTY, not NULL and not an error; and a one-element list still works
  (the cardinality regression a change like this can introduce).
"""

from __future__ import annotations

import json
from collections import Counter
from contextlib import contextmanager
from typing import Iterator

import duckdb

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_HEAD = """library Fhir4128 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": exists (Patient)
parameter "P" List<Integer> default {1, 2, 3}
parameter "P1" List<Integer> default {7}
parameter "PE" List<Integer> default {} as List<Integer>
define "G": {1, 2, 3}
define "AL": "P"
define "Names": Patient.name.given
define "Ids": ([Condition] C return C.id)
"""

#: Mutually disjoint per-patient values. p2 has NO names and NO Conditions, so a source that
#: quietly reads a row column (or crosses patients) has nowhere to hide.
_PATIENTS = {
    "p1": {"given": ["Ann", "Jane"], "conditions": ["c1", "c2"]},
    "p2": {"given": [], "conditions": []},
    "p3": {"given": ["Zoe"], "conditions": ["c3"]},
}

#: Every value that belongs to exactly one patient (used to assert ABSENCE).
_PER_PATIENT_VALUES = {
    pid: set(spec["given"]) | set(spec["conditions"]) for pid, spec in _PATIENTS.items()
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


def _engines() -> Iterator[duckdb.DuckDBPyConnection]:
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
                        "name": [{"family": f"F{pid}", "given": spec["given"]}],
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


def _translate(con, query: str, parameters: dict[str, object] | None = None) -> str:
    """The define's translated population SQL (nothing executed yet)."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEAD + f'define "D": {query}\n')
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library,
        output_columns={"Initial Population": "Initial Population", "D": "D"},
        parameters=parameters or {},
    )


def _result(con, query: str, parameters: dict[str, object] | None = None) -> dict[str, object]:
    sql = _translate(con, query, parameters)
    _load(con)
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    return {str(row[0]): row[names.index("D")] for row in cursor.fetchall()}


def _elements(value, pid: str) -> Counter:
    """The define's list as a multiset (element order is not a CQL contract)."""
    assert value is not None, f"{pid}: the define answered NULL, so the query did not run"
    items = json.loads(value) if isinstance(value, str) else value
    if not isinstance(items, list):
        items = [items]
    return Counter(str(item) for item in items)


def _assert_answers(
    answered: dict[str, object],
    expected: dict[str, list[str]],
    context: str = "",
) -> None:
    """Every patient's WHOLE answer, and no value that belongs to another patient."""
    assert set(answered) == set(_PATIENTS), (context, answered)
    for pid, values in expected.items():
        got = _elements(answered[pid], pid)
        assert got == Counter(values), (context, pid, got, "expected", Counter(values))
    for pid in expected:
        got = set(_elements(answered[pid], pid))
        foreign = set().union(
            *(values for other, values in _PER_PATIENT_VALUES.items() if other != pid)
        )
        leaked = got & foreign
        assert not leaked, f"{context} {pid}: another patient's values appeared: {sorted(leaked)}"


# ---------------------------------------------------------------------------
# The card's gate: the parameter spelling is the equivalent define's spelling.
# ---------------------------------------------------------------------------


def test_both_parameter_spellings_answer_like_the_equivalent_define() -> None:
    """`from "P" X …` and `("P") X …` answer what `"G"` (the same list, as a define) answers.

    The parameter's elements are patient-independent, so every patient answers {1, 2, 3};
    `where X > 3` filters to the EMPTY list for every patient (not NULL, not an error).
    """
    cases = [
        # (parameter spelling, the equivalent define spelling, the expected multiset)
        ('from "P" X where X > 3 return X', 'from "G" X where X > 3 return X', {"p1": [], "p2": [], "p3": []}),
        ('from "P" X return X', 'from "G" X return X', {"p1": ["1", "2", "3"], "p2": ["1", "2", "3"], "p3": ["1", "2", "3"]}),
        ('("P") X return X', '("G") X return X', {"p1": ["1", "2", "3"], "p2": ["1", "2", "3"], "p3": ["1", "2", "3"]}),
        ('from "P" X where X = 2 return X', 'from "G" X where X = 2 return X', {"p1": ["2"], "p2": ["2"], "p3": ["2"]}),
        ('("P") X where X > 1 return X', '("G") X where X > 1 return X', {"p1": ["2", "3"], "p2": ["2", "3"], "p3": ["2", "3"]}),
    ]
    for con in _engines():
        for parameter_spelling, define_spelling, expected in cases:
            _assert_answers(
                _result(con, parameter_spelling), expected, f"parameter: {parameter_spelling}"
            )
            _assert_answers(
                _result(con, define_spelling), expected, f"define: {define_spelling}"
            )


def test_a_parameter_source_is_patient_independent() -> None:
    """The parameter answers for a patient with NO chart data, and leaks nobody's values.

    `define "Names": Patient.name.given` is per patient (p1 Ann/Jane, p2 none, p3 Zoe) — an
    answer that read the patient's rows, joined the parameter to them, or crossed patients
    would show up here. The parameter's own elements are the WHOLE answer for everyone.
    """
    expected = {"p1": ["1", "2", "3"], "p2": ["1", "2", "3"], "p3": ["1", "2", "3"]}
    for con in _engines():
        # The control: the per-patient source does differ per patient.
        _assert_answers(
            _result(con, 'from "Names" N return N'),
            {"p1": ["Ann", "Jane"], "p2": [], "p3": ["Zoe"]},
            "names control",
        )
        answered = _result(con, 'from "P" X return X')
        _assert_answers(answered, expected, "parameter")
        # No patient's names appear in a parameter-only answer.
        for pid in _PATIENTS:
            assert not (set(_elements(answered[pid], pid)) & {"Ann", "Jane", "Zoe"})


def test_a_per_patient_source_beside_a_parameter_source_stays_on_its_own_patient() -> None:
    """A parameter source paired with a per-patient source crosses nothing.

    `return I & '-' & ToString(N)` reads BOTH aliases, so a tie that is missing (or one that
    reads a row column) cannot hide behind one side's own values: p1 answers its 2 Conditions
    x the parameter's 3 elements, p2 answers NOTHING (it has no Conditions, even though the
    parameter has three elements), p3 answers its 1 Condition x 3.
    """
    expected = {
        "p1": [f"c1-{n}" for n in (1, 2, 3)] + [f"c2-{n}" for n in (1, 2, 3)],
        "p2": [],
        "p3": [f"c3-{n}" for n in (1, 2, 3)],
    }
    for con in _engines():
        answered = _result(con, 'from "Ids" I, "P" N return I & \'-\' & ToString(N)')
        assert set(answered) == set(_PATIENTS), answered
        for pid, values in expected.items():
            got = _elements(answered[pid], pid)
            assert got == Counter(values), (pid, got, "expected", Counter(values))
        # The other patients' Condition ids must not appear anywhere.
        for pid in _PATIENTS:
            got = set(_elements(answered[pid], pid))
            foreign = {
                f"{cid}-{n}"
                for other, spec in _PATIENTS.items()
                if other != pid
                for cid in spec["conditions"]
                for n in (1, 2, 3)
            }
            assert not (got & foreign), f"{pid}: another patient's rows appeared: {sorted(got & foreign)}"
        # `return I` (implicitly de-duplicated) is the patient's own Conditions, once each.
        _assert_answers(
            _result(con, 'from "Ids" I, "P" N return I'),
            {"p1": ["c1", "c2"], "p2": [], "p3": ["c3"]},
            "deduplicated pairing",
        )


# ---------------------------------------------------------------------------
# Bindings: supplied, empty, single element.
# ---------------------------------------------------------------------------


def test_a_supplied_parameter_source_answers_the_supplied_list() -> None:
    """A supplied list behaves like the default — the same SQL for the same elements, and the
    supplied elements when they differ (3 elements: a two-element list is coerced to an
    interval pair BEFORE the translator sees it — WP-33's documented boundary)."""
    same_as_default = {"p1": ["1", "2", "3"], "p2": ["1", "2", "3"], "p3": ["1", "2", "3"]}
    supplied_other = {"p1": ["5", "6", "9"], "p2": ["5", "6", "9"], "p3": ["5", "6", "9"]}
    filtered = {"p1": ["6", "9"], "p2": ["6", "9"], "p3": ["6", "9"]}
    for con in _engines():
        for spelling in ('from "P" X return X', '("P") X return X'):
            _assert_answers(_result(con, spelling), same_as_default, f"default: {spelling}")
            _assert_answers(
                _result(con, spelling, {"P": [1, 2, 3]}),
                same_as_default,
                f"supplied same: {spelling}",
            )
            assert _translate(con, spelling) == _translate(con, spelling, {"P": [1, 2, 3]}), (
                f"{spelling}: a supplied list is not lowered as the default's node"
            )
            _assert_answers(
                _result(con, spelling, {"P": [5, 6, 9]}),
                supplied_other,
                f"supplied other: {spelling}",
            )
        _assert_answers(
            _result(con, 'from "P" X where X > 5 return X', {"P": [5, 6, 9]}),
            filtered,
            "supplied other + where",
        )


def test_an_empty_parameter_source_answers_empty() -> None:
    """An empty list is the EMPTY ANSWER for every patient — not NULL, not an error, and not
    another patient's values (the ``{} as List<T>`` cast is a source of zero elements)."""
    for con in _engines():
        for spelling in ('from "PE" X return X', '("PE") X return X'):
            answered = _result(con, spelling)
            _assert_answers(answered, {"p1": [], "p2": [], "p3": []}, f"empty default: {spelling}")
            for pid in _PATIENTS:
                assert answered[pid] is not None, f"{spelling}: {pid} answered NULL, not []"
        supplied_empty = _result(con, '("P") X return X', {"P": []})
        _assert_answers(supplied_empty, {"p1": [], "p2": [], "p3": []}, "supplied empty")
        for pid in _PATIENTS:
            assert supplied_empty[pid] is not None, f"supplied []: {pid} answered NULL, not []"


def test_a_single_element_parameter_source_still_answers_that_element() -> None:
    """Cardinality control: one element must not become a scalar (or vanish).

    The element-source treatment changes what a source's rows are, so a one-element list is
    where a mistaken "singleton means scalar" assumption would surface. It answers a
    ONE-ELEMENT LIST, exactly as `from ({7}) X return X` does.
    """
    for con in _engines():
        for spelling in ('from "P1" X return X', '("P1") X return X'):
            answered = _result(con, spelling)
            _assert_answers(answered, {"p1": ["7"], "p2": ["7"], "p3": ["7"]}, spelling)
            for pid in _PATIENTS:
                assert isinstance(
                    json.loads(answered[pid]) if isinstance(answered[pid], str) else answered[pid],
                    list,
                ), f"{spelling}: {pid} answered a scalar, not a one-element list"
        # The equivalent single-element define/literal spelling agrees.
        _assert_answers(
            _result(con, 'from ({7}) X return X'),
            {"p1": ["7"], "p2": ["7"], "p3": ["7"]},
            "literal control",
        )


# ---------------------------------------------------------------------------
# The shape pin: an element source, not a row source.
# ---------------------------------------------------------------------------


def test_the_parameter_source_reads_the_element_not_a_row_column() -> None:
    """The emitted SQL unnests the parameter's list and never reads `<alias>.resource` /
    `<alias>.patient_id` — those are ROW columns, and an element row has neither."""
    for con in _engines():
        sql = " ".join(_translate(con, 'from "P" X where X > 3 return X').split())
        assert "unnest(" in sql, sql
        assert "X.resource" not in sql, sql
        assert "X.patient_id" not in sql, sql
        # A parameter belongs to nobody, so its element source is never patient-keyed.
        assert "FROM _patients AS _pt" in sql or "FROM _patients" in sql, sql
