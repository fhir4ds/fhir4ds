"""PR #60 review regressions - four shapes the follow-up commit broke or got wrong.

An independent code review of PR #60 (`a88d82ad8fd`, merged as `624c1969e06`) found that the
commit fixed eleven cases and introduced four failures. Each was reproduced by hand on the
commit before it and on `dev` after it; the "before" column is what this file pins as correct.

1. HIGH, a regression from a CORRECT answer. The new where-site wrap iterates a list-valued
   source but did not record the source for the alias, so navigating a property of an OBJECT
   element could not be typed and did not bind:

       Count(from (Patient.name union Patient.name) N where N.family = 'Doe' return N.family)
       before: 1, 0      dev: Binder Error: Referenced table "N" not found

2. MEDIUM, a wrong answer. First/Last over a list source re-sorted the list by its SERIALIZED
   text although the SQL had already ordered it:

       First(from {1, 2, 3} N return Tuple { s: N * -1 } sort by s).s
       before: binder error     dev: ['-1']     right: -3

3. MEDIUM, a wrong shape. An element access on a tuple returned from a list source answered a
   one-element list instead of the element:

       First(from {1, 2, 3} N return Tuple { v: N, w: N + 1 }).w
       before: binder error     dev: ['2']      right: 2   (a one-element LIST, not the value)

4. MEDIUM, an invalid call accepted. The method-form redirect to `First`/`Last` dropped the
   call's arguments:

       (from {1, 2, 3} N return N).first(1)
       before: binder error     dev: [1], no error

THE REFEREE: each line answers what it answered before PR #60 (or the right answer where that
was an error too), per patient, on both engines. Four controls are marked "control"; they were
correct on `dev` before this fix and must stay so. (Two of them, the tuple's first field and the
method form without arguments, were NOT correct before PR #60 itself: they are controls for
this fix, not for every tree.)

A second review of the first version of this fix found two faults in it, both pinned below:
a sorted list source relied on DuckDB's `list()` keeping an ORDER BY, which it does not do for
large inputs (so the first row is now taken from the ordered select itself), and a library's
own fluent `first(n)` was rejected by the new error meant for the built-in `first()`.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.errors import TranslationError
from .wasm_runtime_helpers import no_python_connection

_HEADER = "library PR60R version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"

#: p1 has one name (Doe) and two final Observations; p2 has no name and one
_RESOURCES = [
    ("p1", "Patient", None, {"name": [{"family": ["Doe"]}]}),
    ("p2", "Patient", None, {}),
    ("o1", "Observation", "p1", {"status": "final"}),
    ("o2", "Observation", "p1", {"status": "final"}),
    ("o3", "Observation", "p2", {"status": "final"}),
]


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, patient_ref VARCHAR, "
        "resource VARCHAR)"
    )
    for rid, rtype, pid, extra in _RESOURCES:
        body = {"resourceType": rtype, "id": rid, **extra}
        con.execute("INSERT INTO resources VALUES (?, ?, ?, ?)", [rtype, rid, pid, json.dumps(body)])


@contextmanager
def _engine(engine: str):
    if engine == "python":
        import fhir4ds

        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        try:
            fhir4ds.register(con)
            _load(con)
            yield con
        finally:
            con.close()
    else:
        with no_python_connection() as con:
            _load(con)
            yield con


def _translate(con, expression: str) -> str:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_HEADER + 'define "R": ' + expression + "\n")
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
    )


def _values(con, sql: str) -> list:
    rows = con.execute(sql).df().sort_values("patient_id")
    out = []
    for value in rows["R"].tolist():
        if hasattr(value, "tolist"):  # a list cell: numpy prints it without commas
            value = value.tolist()
        out.append(str(value))
    return out


def _values_nullable(con, sql: str) -> list:
    """`_values`, but a NULL cell is spelled 'NULL'.

    `str()` alone is not a stable expectation for a null: pandas renders a nullable-typed
    cell as '<NA>' and an object-typed one as 'None', and the dtype depends on the column's
    other rows."""
    import pandas as pd

    rows = con.execute(sql).df().sort_values("patient_id")
    out = []
    for value in rows["R"].tolist():
        if hasattr(value, "tolist"):
            out.append(str(value.tolist()))
        elif value is None or pd.isna(value):
            out.append("NULL")
        else:
            out.append(str(value))
    return out


#: label -> (expression, expected per-patient value for p1, p2)
_VALUE_CASES = [
    ("object elements, where on a property",
     "Count(from (Patient.name union Patient.name) N where N.family = 'Doe' return N.family)",
     ["1", "0"]),
    ("control: one navigation source, the same where",
     "Count(from Patient.name N where N.family = 'Doe' return N.family)", ["1", "0"]),
    ("sorted list source: the sort is not undone",
     "First(from {1, 2, 3} N return Tuple { s: N * -1 } sort by s).s", ["-3", "-3"]),
    ("sorted list source, ascending",
     "First(from {3, 1, 2} N return Tuple { s: N * -1 } sort by s asc).s", ["-3", "-3"]),
    ("sorted list source, a scalar return",
     "First(from {3, 1, 2} N sort by N desc)", ["3", "3"]),
    ("element access on a returned tuple is the element",
     "First(from {1, 2, 3} N return Tuple { v: N, w: N + 1 }).w", ["2", "2"]),
    ("control: the tuple's first field",
     "First(from {1, 2, 3} N return Tuple { v: N, w: N + 1 }).v", ["1", "1"]),
    ("control: the method form without arguments",
     "(from {3, 1, 2} N sort by N).first()", ["1", "1"]),
]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(("label", "expression", "expected"), _VALUE_CASES, ids=[c[0] for c in _VALUE_CASES])
def test_the_answer(engine, label, expression, expected):
    with _engine(engine) as con:
        sql = _translate(con, expression)
        assert _values(con, sql) == expected


@pytest.mark.parametrize(
    ("label", "expression"),
    [
        ("method form, first with an argument", "(from {1, 2, 3} N return N).first(1)"),
        ("method form, last with an argument", "(from {1, 2, 3} N return N).last(1)"),
    ],
    ids=["first(1)", "last(1)"],
)
def test_first_and_last_take_no_arguments_in_the_method_form_either(label, expression):
    """Appendix B declares `First(source List<T>)` and `Last(source List<T>)` with one operand.
    The call is invalid CQL and must be a translation error, not silently `First(source)`."""
    con = duckdb.connect()
    with pytest.raises(TranslationError, match="(?i)argument"):
        _translate(con, expression)
    con.close()


#: the PR #58 HIGH finding of the same review round: a union of two resource-valued
#: stored-list defines. It was a Binder error on every tree before this fix.
_STORED_HEADER = (
    "library PR60RS version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"
    'define "A": distinct [Observation]\ndefine "B": distinct [Observation]\n\n'
)

_STORED_CASES = [
    ("union of two stored resource lists, where on N.status",
     'Count(from ("A" union "B") N where N.status = \'final\' return N.id)'),
    ("control: one stored resource list, the same where",
     'Count(from "A" N where N.status = \'final\' return N.id)'),
]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(("label", "expression"), _STORED_CASES, ids=["stored+stored", "one stored"])
def test_stored_resource_lists_as_a_query_source(engine, label, expression):
    """p1 has two final Observations and p2 one. A `where` on the element must bind, and
    the count must be per patient.

    NOT here, still broken (carded with the PR #58 family): a MIXED union of a stored
    resource list and a row retrieve (`"A" union [Observation]`) lowers operands of two
    different shapes and does not bind."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    with _engine(engine) as con:
        library = parse_cql(_STORED_HEADER + 'define "R": ' + expression + "\n")
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        translator.translate_library(library)
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
        )
        assert _values(con, sql) == ["2", "1"], label


# --- a sorted list source: the first/last element by the CQL sort ----------------------------

_SORTED_CASES = [
    ("descending", "First(from {1, 2, 3} N sort by N desc)", ["3", "3"]),
    ("descending, Last", "Last(from {1, 2, 3} N sort by N desc)", ["1", "1"]),
    ("two keys: even first, then largest", "First(from {1, 2, 3, 4} N sort by N mod 2 asc, N desc)",
     ["4", "4"]),
    ("two keys, Last: odd, then smallest", "Last(from {1, 2, 3, 4} N sort by N mod 2 asc, N desc)",
     ["1", "1"]),
    ("a large list (list() does not keep ORDER BY at scale)",
     "First(from {" + ", ".join(str(n) for n in range(6000, 0, -1)) + "} N sort by N desc)",
     ["6000", "6000"]),
]

#: REV-001: First and Last are the two ENDS of the CQL `sort by` order, and that order is
#: `ASC NULLS LAST` / `DESC NULLS FIRST` (design doc §9.4). So all four quadrants over a
#: null-bearing key have a definite answer, and the answer for a Given direction is NOT
#: symmetric: `sort by N asc` is [1, 3, null] and `sort by N desc` is [null, 3, 1].
#:
#: The Last-of-ascending answer was WRONG (3): reversing only the direction word dropped the
#: explicit NULLS clause, and DuckDB's `default_null_order` is NULLS LAST for BOTH
#: directions, so the mirror query `ORDER BY N DESC` reads [3, 1, null] and takes 3 where the
#: CQL tail is the null. The mirror is the reversed direction with the null ordering
#: RE-DERIVED from it (`DESC NULLS FIRST`), which the sibling ROW_NUMBER path already did.
_SORTED_NULL_QUADRANTS = [
    ("first, ascending: head of [1, 3, null]", "First(from {1, null, 3} N sort by N asc)", ["1", "1"]),
    ("last, ascending: tail of [1, 3, null] is the NULL", "Last(from {1, null, 3} N sort by N asc)",
     ["NULL", "NULL"]),
    ("first, descending: head of [null, 3, 1] is the NULL", "First(from {1, null, 3} N sort by N desc)",
     ["NULL", "NULL"]),
    ("last, descending: tail of [null, 3, 1]", "Last(from {1, null, 3} N sort by N desc)", ["1", "1"]),
    # control: the DESC mirror is plain ASC, and DuckDB's ASC default IS NULLS LAST, so the
    # descending half was right before the fix and must stay right (both ends pinned).
    ("control, descending with a null: head", "First(from {1, 2, 3} N sort by (if N = 3 then null else N) desc)",
     ["3", "3"]),
    ("control, descending with a null: tail", "Last(from {1, 2, 3} N sort by (if N = 3 then null else N) desc)",
     ["1", "1"]),
    # two keys where only the SECOND can be null: key1 = [0, 1, 1] for N = 1, 2, 3 so it ties
    # N = 2 and N = 3, and key2 = [1, null, 3] puts the null after 3 (`NULLS LAST`). The order
    # is [1, 3, 2], so Last is 2 — the direction-word-only mirror answered 3.
    ("two keys, the null in the SECOND key",
     "Last(from {1, 2, 3} N sort by (if N = 1 then 0 else 1) asc, (if N = 2 then null else N) asc)",
     ["2", "2"]),
]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"), _SORTED_NULL_QUADRANTS, ids=[c[0] for c in _SORTED_NULL_QUADRANTS]
)
def test_the_quadrants_of_first_and_last_over_a_null_keyed_sorted_list(engine, label, expression, expected):
    """Every end of every direction, over a key that can be null. Only `Last(sort asc)` was
    wrong (REV-001); the other five rows are controls."""
    with _engine(engine) as con:
        sql = _translate(con, expression)
        assert _values_nullable(con, sql) == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(("label", "expression", "expected"), _SORTED_CASES, ids=[c[0] for c in _SORTED_CASES])
def test_first_and_last_over_a_sorted_list_source(engine, label, expression, expected):
    with _engine(engine) as con:
        sql = _translate(con, expression)
        assert _values(con, sql) == expected, label


def test_a_sorted_list_source_is_not_read_through_the_list_aggregate():
    """The ordered select itself supplies the row (`ORDER BY … LIMIT 1`); the list is never
    built and re-sorted. A shape assertion on purpose: the behavioural failure only shows
    at 150k+ elements and is run-dependent."""
    con = duckdb.connect()
    sql = " ".join(_translate(con, "First(from {1, 2, 3} N sort by N desc)").split())
    con.close()
    defining = sql[sql.index('"R" AS MATERIALIZED'):]
    defining = defining[: defining.index(") SELECT _pt.patient_id, ") + 1]
    assert "ORDER BY" in defining and "LIMIT 1" in defining, defining[:400]
    assert "list_extract(" not in defining, defining[:400]


def test_an_unsorted_list_source_keeps_the_list_order():
    con = duckdb.connect()
    with _engine("python") as engine_con:
        assert _values(engine_con, _translate(engine_con, "Last(from {3, 1, 2} N)")) == ["2", "2"]
    con.close()


def test_a_librarys_own_fluent_first_with_an_argument_is_not_the_builtin():
    """The new error is for the built-in `First`, which takes one operand. A library may
    declare its own fluent `first(n)`; that is a different operator. It must translate,
    and the lowered SQL must be the LIBRARY function's (the indexer), not the built-in
    First's (`list_extract(<list>, 1)` over the receiver with the argument dropped).

    NOT asserted: the answer. An indexer over a query receiver inside an inlined library
    function lowers to `list_extract(<a scalar subquery>, …)`, which does not bind — a
    pre-existing lowering defect, carded on WP-59."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    cql = (
        _HEADER
        + "define fluent function first(source List<Integer>, n Integer):\n"
        + "  source[n]\n"
        + 'define "R": (from {5, 6, 7} N return N).first(1)\n'
    )
    library = parse_cql(cql)
    translator = CQLToSQLTranslator(library_loader=lambda *args, **kwargs: None)
    translator.translate_library(library)  # must not raise
    sql = " ".join(
        translator.translate_library_to_population_sql(
            library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
        ).split()
    )
    defining = sql[sql.index('"R" AS MATERIALIZED'):]
    defining = defining[: defining.index(") SELECT _pt.patient_id, ") + 1]
    # the built-in redirect would read the receiver as a LIST and take index 1
    assert "list_extract((SELECT COALESCE(list(" not in defining, defining[:300]


#: REV-002: a library that declares its OWN `first`/`last` must have it CALLED. The arity
#: guard steps aside for it (correct), but the built-in dispatch below it answered
#: `list_extract(<receiver>, 1)` with the arguments dropped, so the body was never reached:
#: both spellings below answered 5 (the built-in's answer) instead of the library's. The
#: answer is the assertion, not a SQL substring — a substring both shapes satisfy is what
#: let this regress (the old referee asserted only the absence of `list_extract((SELECT
#: COALESCE(list(`).
_LIBRARY_FIRST_CASES = [
    # non-fluent `first(xs, n)` returns its receiver: the WHOLE list. The built-in answers 5.
    ("non-fluent first(xs, n): xs", "define function first(xs List<Integer>, n Integer):\n  xs\n\n",
     "{5, 6, 7}.first(2)", ["[5, 6, 7]", "[5, 6, 7]"]),
    # fluent `first(source, n)` indexes: the CQL indexer is 0-based, so `source[1]` is 6.
    # The built-in answers 5.
    ("fluent first(source, n): source[n]",
     "define fluent function first(source List<Integer>, n Integer):\n  source[n]\n\n",
     "{5, 6, 7}.first(1)", ["6", "6"]),
    # the same for `last`: the built-in would answer 7.
    ("non-fluent last(xs, n): xs", "define function last(xs List<Integer>, n Integer):\n  xs\n\n",
     "{5, 6, 7}.last(2)", ["[5, 6, 7]", "[5, 6, 7]"]),
]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "definitions", "expression", "expected"),
    _LIBRARY_FIRST_CASES,
    ids=[c[0] for c in _LIBRARY_FIRST_CASES],
)
def test_a_librarys_own_first_answers_the_library_function(engine, label, definitions, expression, expected):
    """Both spellings, both operators: the answer must come from the library's body."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    with _engine(engine) as con:
        library = parse_cql(_HEADER + definitions + 'define "R": ' + expression + "\n")
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        translator.translate_library(library)
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
        )
        assert _values(con, sql) == expected, label


def test_the_no_arguments_error_is_only_for_first_and_last():
    """The "takes no arguments" error is for the built-in `first`/`last`. A draft of this
    fix raised it for EVERY method called with arguments that the inliner could not expand,
    which made twenty gated measures fail to translate (`'hasprincipaldiagnosisof' takes no
    arguments ...`). Caught by the full gate run, not by this file's other tests."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    cql = (
        _HEADER
        + "define fluent function nth(source List<Integer>, n Integer):\n"
        + "  n\n"
        + 'define "A": (from {1, 2} N return N).nth(3)\n'
        + 'define "B": Patient.name.given.intersect({\'x\'})\n'
    )
    library = parse_cql(cql)
    CQLToSQLTranslator(library_loader=lambda *args, **kwargs: None).translate_library(library)
