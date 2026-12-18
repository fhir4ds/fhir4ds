"""AMUX-282b — `IndexOf(<authored query>, x)` read the WHOLE CORPUS's list.

Found by the AMUX-281 code review (REV-003, pre-existing on dev): the first argument of
``IndexOf`` written as an INLINE query lowered to an UNCORRELATED rows subquery, was
wrapped into a list without any patient predicate, and every patient answered with the
index the element has in the WHOLE CORPUS's list — a silent cross-patient wrong answer
(measured: ``IndexOf((from [Observation] O where O.status = 'final' return O.id), 'o4')``
answered 2/2/2; 'o4' is p2's only final observation). The define spelling
(``define "Q": …`` then ``IndexOf("Q", 'o4')``) was already correct.

Spec lines (CQL 1.5, 2019May STU4):
- IndexOf (Appendix B, List Operators): "returns the 0-based index of the given element
  in the given list. If the element is not present, the result is -1. If the list is
  null, the result is null."
- Author's Guide 2.3 Retrieve Context: "Within the Patient context, the results of any
  given retrieve will always be scoped to a single patient." The query's list is the
  PATIENT's list; the index is the element's position in it.

Fixture: p1 has o1, o2 final (+o3 preliminary); p2 has o4 final; p3 none. The needle
'o4' is chosen so the answer does not depend on row order (p1's list never contains it;
p2's list is a singleton): expected [-1, 0, -1]. An unsorted retrieve has no defined
element order, so no order-dependent index is asserted.
"""

from __future__ import annotations

import json

import pytest

from .test_wp59_list_resource_query_sources import (  # noqa: F401  (re-exported harness)
    _BASE_HEADER,
    _engine,
    _eval_r,
)
from .wasm_runtime_helpers import no_python_connection

_FINAL_IDS = "from [Observation] O where O.status = 'final' return O.id"


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, "
        "patient_ref VARCHAR, resource VARCHAR)"
    )
    for pid in ("p1", "p2", "p3"):
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            ["Patient", pid, pid, json.dumps({"resourceType": "Patient", "id": pid})],
        )
    for oid, pid, status in (
        ("o1", "p1", "final"),
        ("o2", "p1", "final"),
        ("o3", "p1", "preliminary"),
        ("o4", "p2", "final"),
    ):
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [
                "Observation",
                oid,
                pid,
                json.dumps(
                    {"resourceType": "Observation", "id": oid, "status": status}
                ),
            ],
        )


@pytest.fixture(scope="module")
def indexof_connections():
    import duckdb

    import fhir4ds

    py_con = duckdb.connect(config={"allow_unsigned_extensions": True})
    fhir4ds.register(py_con)
    _load(py_con)
    try:
        with no_python_connection() as cpp_con:
            _load(cpp_con)
            yield {"python": py_con, "c++": cpp_con}
    finally:
        py_con.close()


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        # The defect: 2/2/2 on dev (the corpus-wide index of 'o4').
        (
            "authored inline query",
            f"IndexOf(({_FINAL_IDS}), 'o4')",
            ["-1", "0", "-1"],
        ),
        # An absent element is -1 for every patient (order-independent).
        (
            "authored inline query, absent element",
            f"IndexOf(({_FINAL_IDS}), 'zzz')",
            ["-1", "-1", "-1"],
        ),
        # Control: a literal list is order-deterministic.
        (
            "control: literal list",
            "IndexOf({'a', 'b', 'c'}, 'b')",
            ["1", "1", "1"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_indexof_over_an_authored_query_stays_inside_the_patient(
    engine, indexof_connections, label, expression, expected
):
    with _engine(engine, indexof_connections) as con:
        assert _eval_r(con, _BASE_HEADER + f'define "R": {expression}\n') == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_indexof_define_spelling_control(engine, indexof_connections):
    """The define spelling was already correct; pin it so the fix cannot regress it."""
    with _engine(engine, indexof_connections) as con:
        got = _eval_r(
            con,
            _BASE_HEADER + f'define "Q": {_FINAL_IDS}\n' + "define \"R\": IndexOf(\"Q\", 'o4')\n",
        )
        assert got == ["-1", "0", "-1"]
