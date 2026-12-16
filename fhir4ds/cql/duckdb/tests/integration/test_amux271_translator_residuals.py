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
    engine_connections,
)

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
