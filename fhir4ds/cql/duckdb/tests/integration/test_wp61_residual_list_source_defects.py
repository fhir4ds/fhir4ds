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
