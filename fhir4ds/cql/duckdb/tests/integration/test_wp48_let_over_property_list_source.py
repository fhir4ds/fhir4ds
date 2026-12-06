"""WP-48 — over a property-list source, a `let` that reads the query alias binds the ELEMENT.

`from Patient.name.given N let m: N = 'Jim' where m return N`: the alias names each GIVEN NAME.
The let value was translated while the alias was still bound to the whole navigation, so the
filter became `fhirpath_text(<resource>, 'name.given') = 'Jim'` — a predicate constant per
patient (the FIRST given name) — while the where and the return in the SAME query correctly
read the element `_lt_N`. The card's lines: p1 0 where 1 is right.

Closed by the same change as WP-46 case c (the lets are translated again inside the
per-element lambda scope; see `fhir4ds/cql/AGENTS.md`, "A query source is not assumed to be a
RETRIEVE"). This file pins it in the card's own terms and guards the card's one warning:
`N.field` over element RECORDS must keep working.

THE REFEREE: per patient, four patients with disjoint names, both engines, the whole answer.
p1: given Joel, Jim; prefix Dr. p2: given Ann. p3 and p4: no name.
"""

from __future__ import annotations

import pytest

from fhir4ds.cql.duckdb.tests.integration import test_wp51_query_source_kind as epic
from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection


_ENGINES = {"python": epic._python_connection, "c++": no_python_connection}

#: case key -> (CQL expression, expected answer for p1..p4)
_CASES = {
    # the card's lines
    "where-control": ("Count(from Patient.name.given N where N = 'Jim' return N)", [1, 0, 0, 0]),
    "let-eq-where": (
        "Count(from Patient.name.given N let m: N = 'Jim' where m return N)",
        [1, 0, 0, 0],
    ),
    # a list-valued define projects as the ONE stored list (the population convention); the
    # inline spelling `from Patient.name.given N return N = 'Jim'` answers exactly this
    "let-returned": (
        "from Patient.name.given N let m: N = 'Jim' return m",
        [[[False, True]], [[False]], [[]], [[]]],
    ),
    # the let is per element, not the first element: Jim is the SECOND given name of p1
    "let-second-element": (
        "Count(from Patient.name.given N let m: N = 'Jim' where m return N)",
        [1, 0, 0, 0],
    ),
    "let-ordering": (
        "Count(from Patient.name.given N let m: N > 'Ann' where m return N)",
        [2, 0, 0, 0],
    ),
    # a let that reads an earlier let: `a` is already the per-element expression
    "let-chain": (
        "Count(from Patient.name.given N let a: N > 'A', b: a and N < 'K' where b return N)",
        [2, 1, 0, 0],
    ),
    # the contrast the card names: the same shape over a list literal was already right
    "list-literal-control": ("Count(from {1, 2, 3} N let m: N = 2 where m return N)", [1, 1, 1, 1]),
    # the card's warning: `N.field` over element RECORDS keeps working, with and without a let
    "record-field": ("Count(from Patient.name N return N.prefix)", [1, 0, 0, 0]),
    "record-field-let": ("Count(from Patient.name N let f: N.prefix return f)", [1, 0, 0, 0]),
    "record-list-field-let": ("Count(from Patient.name N let g: N.given return g)", [1, 1, 0, 0]),
}


def _run(engine: str, key: str) -> None:
    expression, expected = _CASES[key]
    with _ENGINES[engine]() as con:
        epic._load(con)
        got = epic._answer(con, expression)
    assert len(got) == 4
    assert got == expected, f"[{engine}] {expression}: {got}"


@pytest.mark.parametrize("engine", sorted(_ENGINES))
@pytest.mark.parametrize("key", sorted(_CASES), ids=sorted(_CASES))
def test_a_let_over_a_property_list_source_reads_the_element(engine, key):
    _run(engine, key)
