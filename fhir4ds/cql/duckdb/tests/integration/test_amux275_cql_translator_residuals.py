"""AMUX-275 — CQL translator residuals found while closing AMUX-271 (3 groups).

Same conventions as the AMUX-271 referee (three patients with disjoint data, ``p3`` empty;
both engines; per-patient ``R``). The fixture's Observations: ``p1`` has ``o1``/``o2`` with
status ``final`` and ``o3`` with ``preliminary``; ``p2`` has ``o4`` ``final``; ``p3`` none.

1. ``Count`` of an element selected from a bare retrieve.
   CQL 1.5 Appendix B 10.8 First: "The First operator returns the first element in a list. The
   operator is equivalent to invoking the indexer with an index of 0. If the argument is null,
   the result is null." — one element. 11.4 Count: "The Count operator returns the number of
   non-null elements in the source. If the list contains no non-null elements, the result is
   0. If the list is null, the result is 0." So the Count of a selected element is 1, or 0 for
   the empty patient. An unsorted retrieve has no defined FIRST element, so these assert the
   count, never which element.
2. A navigation over a query-valued source (a query-bodied function called on a bare retrieve).
   CQL 1.5 Developer's Guide 13.1 (Path Traversal): a property of a list is the list of that
   property — "Patient.children().name … returns a list of the name elements of all the
   children". And 2.3 Function Resolution: the dotted form ``X.f(a)`` is ``f(X, a)``.
3. An unknown function. CQL 1.5 Developer's Guide 2.3 Function Resolution: "if a library name
   is not provided, the invocation must refer to a locally defined function, or a CQL system
   function." On a registered fhir4ds connection an unresolved name is a translation error,
   not a raw SQL call.
"""

from __future__ import annotations

import pytest

from .test_wp61_residual_list_source_defects import _eval_r_sorted
from .test_wp59_list_resource_query_sources import (  # noqa: F401  (fixtures re-exported)
    _BASE_HEADER,
    _HELPER_HEADER,
    _INC_HEADER,
    _engine,
    _eval_r,
    engine_connections,
)

_PICK = (
    "define fluent function pick(xs List<FHIR.Observation>): "
    "from xs O where O.status = 'final' return O\n"
)
_PICK_PLAIN = _PICK.replace("fluent function", "function")
_FINAL_IDS = ["['o1-p1', 'o2-p1']", "['o4-p2']", "[]"]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("function form", "Count(First([Observation]))", ["1", "1", "0"]),
        ("method form", "Count(([Observation]).first())", ["1", "1", "0"]),
        ("navigation of the selected element", "Count(First([Observation]).id)", ["1", "1", "0"]),
        ("navigation, method form", "Count(([Observation]).first().id)", ["1", "1", "0"]),
        ("control: the retrieve itself is still its row count", "Count([Observation])", ["3", "1", "0"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item1_count_of_an_element_selected_from_a_bare_retrieve(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + f'define "R": {expression}\n') == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "header", "functions", "expression"),
    [
        ("control: the inline query", _BASE_HEADER, "", "(from [Observation] O where O.status = 'final' return O).id"),
        ("control: the same, as a define", _BASE_HEADER, 'define "Q": from [Observation] O where O.status = \'final\' return O\n', 'from "Q" O return O.id'),
        ("fluent function, local", _BASE_HEADER, _PICK, "[Observation].pick().id"),
        ("fluent function, included library", _INC_HEADER, "", "[Observation].pick().id"),
        ("function form, bare retrieve", _BASE_HEADER, _PICK_PLAIN, "pick([Observation]).id"),
        ("fluent function, parenthesized receiver", _BASE_HEADER, _PICK, "([Observation]).pick().id"),
        ("fluent function, another property", _BASE_HEADER, _PICK, "[Observation].pick().status"),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item2_navigation_over_a_query_valued_source(engine, engine_connections, label, header, functions, expression):
    includes = {"Helper": _HELPER_HEADER + _PICK} if "included" in label else None
    # (`_eval_r_sorted` compares a list as a set; the `.status` case therefore shows one value.)
    expected = ["['final']", "['final']", "[]"] if expression.endswith(".status") else _FINAL_IDS
    with _engine(engine, engine_connections) as con:
        # An unsorted query has no defined order: compare each patient's list as a set.
        assert _eval_r_sorted(con, header + functions + f'define "R": {expression}\n', includes) == expected, label


@pytest.mark.parametrize(
    ("label", "expression"),
    [
        ("fluent form on a retrieve", "[Observation].elemAt(1)"),
        ("fluent form on a navigation", "First([Observation]).nosuch()"),
        ("function form", "elemAt([Observation], 1)"),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item3_unknown_function_is_a_translation_error(label, expression):
    from fhir4ds.cql.errors import TranslationError
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    import duckdb

    # The name is looked up among the functions and macros a REGISTERED fhir4ds connection
    # provides. Without a connection, or on a bare one, the translator cannot tell a
    # UDF-layer name from a typo and passes the name through, as it always did.
    library = parse_cql(_BASE_HEADER + f'define "R": {expression}\n')
    connection = duckdb.connect()
    import fhir4ds

    fhir4ds.register(connection)
    try:
        translator = CQLToSQLTranslator(connection=connection, library_loader=lambda name, version=None: None)
        with pytest.raises(TranslationError, match="Unknown CQL function"):
            translator.translate_library(library)
    finally:
        connection.close()


# ---------------------------------------------------------------------------------------------
# Independent review of this branch
# ---------------------------------------------------------------------------------------------

# H1 (HIGH): the item 1 change must not touch a selected element of a QUERY. That case was
# already answered by the row aggregate over the query's `LIMIT 1` subquery, and skipping it
# counted every row of the source (3 instead of 1).
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("First of a query returning a value", "Count(First(from [Observation] O return O.id))", ["1", "1", "0"]),
        ("Last of a query returning a value", "Count(Last(from [Observation] O return O.id))", ["1", "1", "0"]),
        ("First of a filtered retrieve query", "Count(First([Observation] O where O.status = 'final' return O))", ["1", "1", "0"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_review_h1_count_of_a_selected_element_of_a_query(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + f'define "R": {expression}\n') == expected, label


# H2 (HIGH): a navigation over a query-valued call read the WHOLE CORPUS whenever the caller
# asked for a scalar (Count, First, distinct, a comparison): 3/3/3 where the answer is 2/1/0.
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "functions", "expression", "expected"),
    [
        ("Count, function form", _PICK_PLAIN, "Count(pick([Observation]).id)", ["2", "1", "0"]),
        ("Count, fluent form", _PICK, "Count([Observation].pick().id)", ["2", "1", "0"]),
        ("First", _PICK, "First([Observation].pick().id) is not null", ["True", "True", "False"]),
        ("distinct", _PICK, "Length(distinct [Observation].pick().id)", ["2", "1", "0"]),
        ("contains", _PICK, "[Observation].pick().id contains 'o4-p2'", ["False", "True", "False"]),
        ("comparison", _PICK, "Count([Observation].pick().id) > 1", ["True", "False", "False"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_review_h2_navigation_under_a_scalar_caller_stays_inside_the_patient(engine, engine_connections, label, functions, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + functions + f'define "R": {expression}\n') == expected, label


# M1 (MEDIUM): the unknown-function check must not reject a CQL function the translator
# deliberately passes to the UDF layer. On a connection WITHOUT the fhir4ds UDF layer that
# name is passed through as before; only a registered connection can say a name is unknown.
def test_review_m1_udf_pass_through_translates_on_a_bare_connection():
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    import duckdb

    library = parse_cql(_BASE_HEADER + 'define "R": CalculateAgeInYearsAt(Patient.birthDate, Today())\n')
    connection = duckdb.connect()
    try:
        CQLToSQLTranslator(connection=connection, library_loader=lambda name, version=None: None).translate_library(library)
    finally:
        connection.close()


# Second review pass: the define's SHAPE must be decided by the same question the lowering
# asks (one gate), or a define is shaped as rows and read through a column it does not have.
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "header", "functions", "expression", "expected"),
    [
        (
            "function form from an included library",
            _INC_HEADER,
            "",
            "Helper.pick([Observation]).id",
            _FINAL_IDS,
        ),
        (
            "body with a parameter other than the receiver",
            _BASE_HEADER,
            "define function ofStatus(s String): from [Observation] O where O.status = s return O\n",
            "ofStatus('final').id",
            _FINAL_IDS,
        ),
        (
            "the same, as a define alias",
            _BASE_HEADER,
            "define function ofStatus(s String): from [Observation] O where O.status = s return O\n"
            'define "Q": ofStatus(\'final\').id\n',
            'Count("Q")',
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_review2_shape_and_lowering_agree(engine, engine_connections, label, header, functions, expression, expected):
    includes = {"Helper": _HELPER_HEADER + _PICK} if "included" in label else None
    with _engine(engine, engine_connections) as con:
        assert _eval_r_sorted(con, header + functions + f'define "R": {expression}\n', includes) == expected, label
