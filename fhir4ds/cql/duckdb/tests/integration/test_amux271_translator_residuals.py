"""AMUX-271 — CQL translator residuals left by WP-61 / PR #93.

Same conventions as the WP-59/WP-61 referees (three patients with disjoint data, ``p3``
empty; both engines; per-patient ``R``).

6. A query over a stored-list define must stay inside the patient. `("Names") N return
   N.family` answered with the WHOLE CORPUS's families for every patient; a Tuple return was
   projected as a FHIR resource and answered NULL.
"""

from __future__ import annotations

import pytest

from .test_wp59_list_resource_query_sources import (  # noqa: F401  (fixtures re-exported)
    _BASE_HEADER,
    _engine,
    _eval_r,
    _HELPER_HEADER,
    _INC_HEADER,
    engine_connections,
)
from .test_wp61_residual_list_source_defects import _eval_r_sorted

_NAMES = 'define "Names": Patient.name\n'


def _sorted(value: str) -> str:
    """A list value compared as a set: ``"['a', 'b']"`` -> ``"['a', 'b']"`` sorted."""
    import ast

    if value.startswith("["):
        return str(sorted(set(ast.literal_eval(value))))
    return value


def _tuples(*rows: str) -> str:
    return str(sorted(rows))


_FAMILIES = ["['Doe', 'Roe']", "['Smith']", "[]"]
_TUPLES = [_tuples('{"f":"Doe"}', '{"f":"Roe"}'), _tuples('{"f":"Smith"}'), "[]"]
_ELEMENTS = [
    _tuples('{"family":"Roe","given":["Carl"]}', '{"family":"Doe","given":["Alice","Zara"]}'),
    _tuples('{"family":"Smith","given":["Bob"]}'),
    "[]",
]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("parenthesized source, plain return", '("Names") N return N.family', _FAMILIES),
        ("parenthesized source, tuple return", '("Names") N return Tuple { f: N.family }', _TUPLES),
        ("from-source, plain return", 'from "Names" N return N.family', _FAMILIES),
        ("from-source, tuple return", 'from "Names" N return Tuple { f: N.family }', _TUPLES),
        ("the element itself", 'from "Names" N return N', _ELEMENTS),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item6_query_over_a_stored_list_define_stays_inside_the_patient(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        actual = [_sorted(v) for v in _eval_r(con, _BASE_HEADER + _NAMES + f'define "R": {expression}\n')]
        assert actual == expected, (label, actual)


# 3. Count over a navigation of an indexed element. The CQL indexer answers null for an
# element that does not exist, a navigation of null is null, and Count of that single
# value is the null test of the list promotion (CQL 1.5 §5.5.1): 0. It answered NULL.
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        ("navigation of an indexed element", 'Count("Names"[0].family)', ["1", "1", "0"]),
        ("the indexed element itself", 'Count("Names"[0])', ["1", "1", "0"]),
        ("index past the end", 'Count("Names"[3].family)', ["0", "0", "0"]),
        ("control: the whole navigation", "Count(Patient.name.family)", ["2", "1", "0"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item3_count_of_a_navigation_of_an_indexed_element(engine, engine_connections, label, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + _NAMES + f'define "R": {expression}\n') == expected, label


_HELPER_ELEM_AT = _HELPER_HEADER + (
    "define fluent function elemAt(xs List<FHIR.Observation>, n Integer): xs[n]\n"
)


# 1. A fluent function called on a BARE retrieve is the function form `f([..])` (CQL 1.5:
# (An unsorted retrieve has no defined first element, so these assert the element EXISTS, not
# WHICH element it is. Two pre-existing defects on the same shape are NOT pinned here as
# correct: `Count(First([Observation]))` is a GROUP BY binder error, and the NULL below for the
# empty patient should be 0 (CQL: First of an empty list is null, Count of that is 0).
# `X.f(a)` is `f(X)`). The receiver was translated on its own — the resource-type name —
# and every call ended in `Referenced column "Observation" not found`.
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "includes", "expected"),
    [
        ("included library, element selection", 'define "R": Count([Observation].elemAt(0).id)\n', {"Helper": _HELPER_ELEM_AT}, ["1", "1", "0"]),
        ("included library, parenthesized receiver", 'define "R": Count(([Observation]).elemAt(0).id)\n', {"Helper": _HELPER_ELEM_AT}, ["1", "1", "0"]),
        (
            "body calls a built-in method on the receiver",
            "define fluent function firstObs(xs List<FHIR.Observation>): xs.first()\n" + 'define "R": Count([Observation].firstObs().id)\n',
            None,
            ["1", "1", "NULL"],
        ),
        ("built-in method directly on a bare retrieve", 'define "R": Count(([Observation]).first().id)\n', None, ["1", "1", "NULL"]),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item1_fluent_call_on_a_bare_retrieve(engine, engine_connections, label, cql, includes, expected):
    with _engine(engine, engine_connections) as con:
        header = _INC_HEADER if includes else _BASE_HEADER
        assert _eval_r(con, header + cql, includes) == expected, label


# 7 and 5: reported as failing after WP-61; they answer correctly on this tree (and did on
# `dev` 36cc108ca1c1). Pinned so a change that breaks them is seen.
_ELEM_AT = "define function elemAt(xs List<FHIR.Observation>, n Integer): xs[n]\n"


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "functions", "expression"),
    [
        ("7: inline sorted query as a function argument", _ELEM_AT, "elemAt([Observation] O sort by O.id asc return O, 1).id"),
        ("7: parenthesized", _ELEM_AT, "elemAt((from [Observation] O sort by O.id asc return O), 1).id"),
        ("5: inner let alias named like an outer let", "", 'from [Observation] O let L: exists (from {1} L where L = 1) return O.id'),
        ("5: inner alias named like the outer alias", "", "from [Observation] O where exists (from {1} O let O2: 1 where O = 1 return O) return O.id"),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_items7_and5_no_longer_reproduce(engine, engine_connections, label, functions, expression):
    with _engine(engine, engine_connections) as con:
        assert _eval_r_sorted(con, _BASE_HEADER + functions + f'define "R": {expression}\n') == (["['o2-p1']", "NULL", "NULL"] if label.startswith("7") else ["['o1-p1', 'o2-p1', 'o3-p1']", "['o4-p2']", "[]"]), label


# 4. A `with` alias is in scope only inside its own `such that`; the same name elsewhere in
# the query is the ENCLOSING query's alias (CQL 1.5 Query). Renaming it everywhere made
# `return O.id` / `sort by O.id` reference an alias no FROM table has.
@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "tail"),
    [
        ("read in return", "return O.id) return O.id"),
        ("read in sort", "return 1) sort by O.id return O.id"),
        ("read in both", "return O.id) sort by O.id return O.id"),
        ("control: distinct names", "such that W.valueInteger = 10 return O.id) return O.id"),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item4_with_alias_is_the_outer_alias_outside_its_such_that(engine, engine_connections, label, tail):
    head = 'define "R": from [Observation] O where exists (from [Observation] Q with [Observation] '
    cql = _BASE_HEADER + (head + "W " + tail if "control" in label else head + "O such that O.valueInteger = 10 " + tail) + "\n"
    with _engine(engine, engine_connections) as con:
        assert _eval_r_sorted(con, cql) == ["['o1-p1', 'o2-p1', 'o3-p1']", "[]", "[]"], label


# Independent review of this branch: a QUERY-valued fluent body on a bare retrieve, inside
# Count(...), was lowered to the row select of the expanded query, which Count's row-count
# branch read WITHOUT the patient predicate (every patient: the whole corpus's count).
_BIG = "define fluent function big(xs List<FHIR.Observation>): xs O where O.valueInteger > 4 return O\n"
_HPD = _HELPER_HEADER + (
    "define fluent function hasPrincipalDiagnosisOf(enc List<FHIR.Observation>, x String): "
    "enc E where E.status = x return E\n"
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "functions", "expression", "expected"),
    [
        ("filter-query body, bare retrieve", _BIG, "Count([Observation].big())", ["3", "1", "0"]),
        ("filter-query body, query receiver", _BIG, "Count(([Observation] O return O).big())", ["3", "1", "0"]),
        ("control: the same query inline", "", "Count(from [Observation] O where O.valueInteger > 4 return O)", ["3", "1", "0"]),
        (
            "status-filter name, included library",
            "",
            "Count([Observation].hasPrincipalDiagnosisOf('final'))",
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_review_query_valued_fluent_call_on_a_bare_retrieve_stays_inside_the_patient(engine, engine_connections, label, functions, expression, expected):
    includes = {"Helper": _HPD} if "included" in label else None
    header = _INC_HEADER if includes else _BASE_HEADER
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, header + functions + f'define "R": {expression}\n', includes) == expected, label
