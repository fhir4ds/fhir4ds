"""WP-61 — residual defects found while closing WP-56 / WP-57 / WP-59.

Every item reproduced identically on ``origin/dev`` before this work. Referee conventions are
those of ``test_wp59_list_resource_query_sources.py`` (three patients with disjoint data,
``p3`` empty; both engines; per-patient ``R``):

8.  HIGH: an included function whose body references an included resource define
    (``Helper."Final": [Observation] O where O.status = 'final'``;
    ``define function FinalIds(): "Final" O return O.id``) must yield ONE ROW PER PATIENT.
    The population SQL tracked ``"Helper.Final"`` and appended an unused
    ``LEFT JOIN "Helper.Final" AS j1`` next to an already patient-correlated scalar subquery,
    so a patient with two matching resources was emitted twice.
2.  MEDIUM: ``exists``/``contains``/``in``/``IndexOf``/``Combine`` over an INCLUDED stored-list
    define answer by list content, like the local spelling (WP-37).
"""

from __future__ import annotations

import pytest

from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

from .test_wp59_list_resource_query_sources import (  # noqa: F401  (fixtures re-exported)
    _BASE_HEADER,
    _HELPER_HEADER,
    _INC_HEADER,
    _engine,
    _eval_r,
    engine_connections,
)

__all__ = ["engine_connections", "_engine", "_eval_r", "_eval_r_sorted"]


def _eval_r_sorted(con, cql: str, includes: dict[str, str] | None = None) -> list[str]:
    """``_eval_r`` with each list value compared as a set (for results with no ``sort by``)."""
    import json

    out = []
    for value in _eval_r(con, cql, includes):
        if value.startswith("["):
            out.append(str(sorted(set(json.loads(value.replace("'", '"'))))))
        else:
            out.append(value)
    return out

_HELPER_WITH_FINAL_DEFINE = (
    _HELPER_HEADER
    + "define \"Final\": [Observation] O where O.status = 'final'\n"
    + "define function FinalIds(): \"Final\" O return O.id\n"
)
_CALLER_COUNT = _INC_HEADER + 'define "R": Count(Helper.FinalIds())\n'


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_item8_included_function_over_included_define_is_one_row_per_patient_count(engine, engine_connections):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _CALLER_COUNT, {"Helper": _HELPER_WITH_FINAL_DEFINE}) == ["2", "1", "0"]


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_item8_included_function_over_included_define_does_not_duplicate_the_patient_row(engine, engine_connections):
    """A multi-valued result must hold each matching resource exactly once (p1 twice, not four times)."""
    with _engine(engine, engine_connections) as con:
        # CQL lists are unordered here (no `sort by`), so compare as sets per patient.
        assert _eval_r_sorted(
            con,
            _INC_HEADER + 'define "R": Helper.FinalIds()\n',
            {"Helper": _HELPER_WITH_FINAL_DEFINE},
        ) == ["['o1-p1', 'o2-p1']", "['o4-p2']", "[]"]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "expected"),
    [
        (
            "control: included function with its own query body",
            _INC_HEADER + 'define "R": Count(Helper.FinalIds())\n',
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item8_control_included_function_with_query_body(engine, engine_connections, label, cql, expected):
    helper = (
        _HELPER_HEADER
        + "define function FinalIds(): [Observation] O where O.status = 'final' return O.id\n"
    )
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql, {"Helper": helper}) == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_item8_control_local_function_over_local_define(engine, engine_connections):
    cql = (
        _BASE_HEADER
        + "define \"Final\": [Observation] O where O.status = 'final'\n"
        + "define function FinalIds(): \"Final\" O return O.id\n"
        + 'define "R": Count(FinalIds())\n'
    )
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql) == ["2", "1", "0"]


# ---------------------------------------------------------------------------
# Item 2 (MEDIUM): consumers of an INCLUDED stored-list define answer by list content
# ---------------------------------------------------------------------------

_HELPER_LIST_DEFINES = (
    _HELPER_HEADER
    + 'define "Names": Patient.name\n'
    + 'define "Givens": Patient.name.given\n'
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("exists(Helper.Names) is false for the patient with no names", 'exists(Helper."Names")', ["True", "True", "False"]),
        ("Helper.Names is empty answers by content", 'Helper."Names" is empty', ["False", "False", "True"]),
        ("contains", 'Helper."Givens" contains \'Zara\'', ["True", "False", "False"]),
        ("in", "'Zara' in Helper.\"Givens\"", ["True", "False", "False"]),
        ("in: absent element", "'Nope' in Helper.\"Givens\"", ["False", "False", "False"]),
        ("IndexOf", 'IndexOf(Helper."Givens", \'Zara\')', ["1", "-1", "-1"]),
        ("Combine", 'Combine(Helper."Givens", \',\')', ["Alice,Zara,Carl", "Bob", "NULL"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item2_included_stored_list_define_consumers_read_the_list(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _INC_HEADER + f'define "R": {expression}\n', {"Helper": _HELPER_LIST_DEFINES}) == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("exists", 'exists("Names")', ["True", "True", "False"]),
        ("contains", '"Givens" contains \'Zara\'', ["True", "False", "False"]),
        ("IndexOf", 'IndexOf("Givens", \'Zara\')', ["1", "-1", "-1"]),
        ("Combine", 'Combine("Givens", \',\')', ["Alice,Zara,Carl", "Bob", "NULL"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item2_control_local_stored_list_define(engine, engine_connections, label, expression, expected):
    cql = _BASE_HEADER + 'define "Names": Patient.name\ndefine "Givens": Patient.name.given\n' + f'define "R": {expression}\n'
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql) == expected, label


# ---------------------------------------------------------------------------
# Item 1 (MEDIUM): Count of ONE element of a stored-list define (local and included)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "header", "expression", "includes", "expected"),
    [
        ("local: Count(Names[0])", _BASE_HEADER, 'Count("Names"[0])', None, ["1", "1", "0"]),
        ("local: Count(Names[1])", _BASE_HEADER, 'Count("Names"[1])', None, ["1", "0", "0"]),
        ("included: Count(Helper.Names[0])", _INC_HEADER, 'Count(Helper."Names"[0])', {"Helper": _HELPER_LIST_DEFINES}, ["1", "1", "0"]),
        ("control: the bare element", _BASE_HEADER, '"Names"[0].family', None, ["Doe", "Smith", "NULL"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item1_count_of_one_element_of_a_stored_list_define(engine, engine_connections, label, header, expression, includes, expected):
    defines = "" if includes else 'define "Names": Patient.name\n'
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, header + defines + f'define "R": {expression}\n', includes) == expected, label


# ---------------------------------------------------------------------------
# Item 3 (MEDIUM): navigation directly off a stored-list define of complex elements
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "header", "reference", "includes", "expected"),
    [
        ("local: Count(Names.family)", _BASE_HEADER, 'Count("Names".family)', None, ["2", "1", "0"]),
        ("local: Names.family", _BASE_HEADER, '"Names".family', None, ["['Doe', 'Roe']", "['Smith']", "[]"]),
        ("local: First(Names.family)", _BASE_HEADER, 'First("Names".family)', None, ["Doe", "Smith", "NULL"]),
        ("local: exists(Names.family)", _BASE_HEADER, 'exists("Names".family)', None, ["True", "True", "False"]),
        ("local: Count(distinct Names.family)", _BASE_HEADER, 'Count(distinct "Names".family)', None, ["2", "1", "0"]),
        ("local: Names[0].family stays a scalar", _BASE_HEADER, '"Names"[0].family', None, ["Doe", "Smith", "NULL"]),
        ("included: Count(Helper.Names.family)", _INC_HEADER, 'Count(Helper."Names".family)', {"Helper": _HELPER_LIST_DEFINES}, ["2", "1", "0"]),
        ("included: Helper.Names.family", _INC_HEADER, 'Helper."Names".family', {"Helper": _HELPER_LIST_DEFINES}, ["['Doe', 'Roe']", "['Smith']", "[]"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item3_navigation_off_a_stored_list_define(engine, engine_connections, label, header, reference, includes, expected):
    defines = "" if includes else 'define "Names": Patient.name\n'
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, header + defines + f'define "R": {reference}\n', includes) == expected, label


# ---------------------------------------------------------------------------
# Item 7 (MEDIUM): a nested query rebinding an outer alias keeps the outer alias
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        (
            "same alias, list source",
            'from [Observation] X where exists(from {1, 2} X where X = 2) return X.id',
            ["['o1-p1', 'o2-p1', 'o3-p1']", "['o4-p2']", "[]"],
        ),
        ("same alias, list source, Count", 'Count(from [Observation] X where exists(from {1, 2} X where X = 2) return X.id)', ["3", "1", "0"]),
        ("same alias, the inner where keeps no row", 'Count(from [Observation] X where exists(from {1, 2} X where X = 5) return X.id)', ["0", "0", "0"]),
        ("control: distinct aliases", 'from [Observation] X where exists(from {1, 2} Y where Y = 2) return X.id', ["['o1-p1', 'o2-p1', 'o3-p1']", "['o4-p2']", "[]"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item7_nested_query_rebinding_an_outer_alias(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r_sorted(con, _BASE_HEADER + f'define "R": {expression}\n') == expected, label


# ---------------------------------------------------------------------------
# Item 4 (MEDIUM): indexer over a query receiver inside a library function
# (no longer reproduces on dev — pinned so it stays fixed)
# ---------------------------------------------------------------------------

_NTH_HELPER = _HELPER_HEADER + "define function Nth(xs List<String>, n Integer): xs[n]\n"
_SORTED_IDS = '(from [Observation] O sort by O.id asc return O.id)'


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "header", "expression", "includes", "expected"),
    [
        ("included: inline query argument", _INC_HEADER, f'Helper.Nth({_SORTED_IDS}, 0)', {"Helper": _NTH_HELPER}, ["o1-p1", "o4-p2", "NULL"]),
        ("included: query-bodied function argument", _INC_HEADER, 'Helper.Nth(Helper.Ids(), 1)', {"Helper": _NTH_HELPER + f"define function Ids(): {_SORTED_IDS}\n"}, ["o2-p1", "NULL", "NULL"]),
        ("local: inline query argument", _BASE_HEADER, f'Nth({_SORTED_IDS}, 2)', None, ["o3-p1", "NULL", "NULL"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item4_indexer_over_a_query_receiver_inside_a_library_function(engine, engine_connections, label, header, expression, includes, expected):
    defines = "" if includes else _NTH_HELPER.split("\n\n", 1)[1]
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, header + defines + f'define "R": {expression}\n', includes) == expected, label


# ---------------------------------------------------------------------------
# Item 6 (LOW): a typed-EMPTY tuple query source binds its alias to ELEMENTS too
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("typed-empty source", '(singleton from (from ({} as List<Integer>) N return Tuple { v: N, w: N + 1 })).w', ["NULL", "NULL", "NULL"]),
        ("control: one-element source", '(singleton from (from {1} N return Tuple { v: N, w: N + 1 })).w', ["2", "2", "2"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item6_typed_empty_tuple_query_source_binds_the_alias_to_elements(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + f'define "R": {expression}\n') == expected, label


# ---------------------------------------------------------------------------
# Item 5 (LOW): a CQL-defined fluent function called on a BARE retrieve
# ---------------------------------------------------------------------------

_FLUENT_ELEMENT_AT = "define fluent function elemAt(xs List<FHIR.Observation>, n Integer): xs[n]\n"


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        # An unordered retrieve: p1 holds two final and one preliminary Observation.
        ("bare retrieve receiver", "([Observation]).elemAt(0).status", ["{'final', 'preliminary'}", "{'final'}", "NULL"]),
        ("unparenthesized bare retrieve receiver", "[Observation].elemAt(0).status", ["{'final', 'preliminary'}", "{'final'}", "NULL"]),
        ("control: sorted query receiver", "(from [Observation] O sort by O.id asc return O).elemAt(1).id", ["['o2-p1']", "NULL", "NULL"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item5_fluent_function_on_a_bare_retrieve(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        actual = _eval_r(con, _BASE_HEADER + _FLUENT_ELEMENT_AT + f'define "R": {expression}\n')
    for got, want, patient in zip(actual, expected, ("p1", "p2", "p3")):
        if want.startswith("{"):
            # one element of an unordered retrieve: any member of the patient's statuses
            assert got.strip("[]'") in want.strip("{}").replace("'", "").split(", "), (label, patient, got)
        else:
            assert got == want, (label, patient, got)


# ---------------------------------------------------------------------------
# Item 9 (MEDIUM): a cycle is the same NAME and the same OVERLOAD
# ---------------------------------------------------------------------------

_F_INTEGER_DELEGATES = "define function F(x Integer): G(x)\ndefine function G(x Integer): F(ToString(x))\n"
_F_STRING_IS_LEAF = "define function F(s String): Length(s)\n"


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "functions", "expected"),
    [
        ("String overload declared last", _F_INTEGER_DELEGATES + _F_STRING_IS_LEAF, ["2", "2", "2"]),
        ("String overload declared first", _F_STRING_IS_LEAF + _F_INTEGER_DELEGATES, ["2", "2", "2"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item9_cross_overload_delegation_is_not_a_cycle(engine, engine_connections, label, functions, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + functions + 'define "R": F(12)\n') == expected, label


@pytest.mark.parametrize(
    ("label", "functions", "call"),
    [
        ("same overload recursion", "define function F(s String): F(s)\n", "F(ToString(12))"),
        ("self recursion with a changed argument", "define function F(x Integer): F(x + 1)\n", "F(12)"),
        ("mutual recursion through the only overload", _F_INTEGER_DELEGATES, "F(12)"),
        ("cross-overload mutual recursion", "define function F(x Integer): F(ToString(x))\ndefine function F(s String): F(12)\n", "F(12)"),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item9_real_cycles_are_still_rejected(label, functions, call):
    def _loader(name, version=None):
        return None

    with _engine("python") as con:
        translator = CQLToSQLTranslator(connection=con, library_loader=_loader)
        with pytest.raises(TranslationError):
            translator.translate_library(parse_cql(_BASE_HEADER + functions + f'define "R": {call}\n'))


# ---------------------------------------------------------------------------
# Independent review of this PR (PR #93): three findings, each a failing test first
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        (
            "R1: the inner `with ... such that` keeps ITS alias (same alias as the outer query)",
            "from [Observation] O where exists (from [Observation] Q with [Observation] O such that O.valueInteger = 10 return 1) return O.id",
            ["['o1-p1', 'o2-p1', 'o3-p1']", "[]", "[]"],
        ),
        (
            "R1 control: no collision",
            "from [Observation] O where exists (from [Observation] Q with [Observation] W such that W.valueInteger = 10 return 1) return O.id",
            ["['o1-p1', 'o2-p1', 'o3-p1']", "[]", "[]"],
        ),
        (
            "R3: Count of an if whose branches are lists",
            "Count(if Patient.active then Patient.name.given else Patient.name.given)",
            ["3", "1", "0"],
        ),
        ("R3: Count of an if over list literals", "Count(if true then {1, 2} else {3})", ["2", "2", "2"]),
        ("R3: Count of a case over list literals", "Count(case when Patient.active then {1, 2} else {3, 4} end)", ["2", "2", "2"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_review_f1_f3(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r_sorted(con, _BASE_HEADER + f'define "R": {expression}\n') == expected, label


_REVIEW_F2_HELPER = (
    _HELPER_HEADER
    + "define function F(s String): 9\n"
    + "define function F(x Integer): 8\n"
    # 'a' is a String literal; "a" would be a (nonexistent) define reference.
    + "define function G(): F('a') + F(1)\n"
)
_REVIEW_F2_CALLER_OVERLOADS = "define function F(s String): 1\ndefine function F(x Integer): 2\n"


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "caller_functions", "expected"),
    [
        ("R2: the caller declares its own F overloads", _REVIEW_F2_CALLER_OVERLOADS, ["17", "17", "17"]),
        ("R2 control: the caller declares no F", "", ["17", "17", "17"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_review_f2_nested_call_resolves_in_its_own_library(engine, engine_connections, label, caller_functions, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _INC_HEADER + caller_functions + 'define "R": Helper.G()\n', {"Helper": _REVIEW_F2_HELPER}) == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_review_f1_with_alias_read_outside_its_such_that_is_loud(engine, engine_connections):
    """Known limit (PR #93 review, F1 Trigger B): a `with` alias that is READ outside its
    `such that` (here in `return O.id`) cannot be renamed to anything that exists — the
    translator never materialises a `with` alias as a FROM table. Before this PR the
    reference silently read the ENCLOSING query's alias (wrong per CQL scoping); it is now a
    loud binder error. Reading a `with` alias outside its own `such that` is unsupported
    either way."""
    import duckdb

    with _engine(engine, engine_connections) as con:
        with pytest.raises(duckdb.BinderException, match="O__2"):
            _eval_r(
                con,
                _BASE_HEADER
                + 'define "R": from [Observation] O where exists (from [Observation] Q with [Observation] O '
                + "such that O.valueInteger = 10 return O.id) sort by O.id return O.id\n",
            )
