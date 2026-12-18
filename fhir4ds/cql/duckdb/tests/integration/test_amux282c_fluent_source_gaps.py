"""AMUX-282c — fluent-call source gaps: one silent overload defect FIXED, the rest triaged and pinned.

Triage of the gaps AMUX-275 recorded plus the ones the AMUX-282a hunt surfaced, on dev
``87b39e99e90`` (both engines; probes in the card's ``evidence/``):

FIXED here — S2, a silent wrong answer: the fluent overload of a navigation was resolved
with ``resource_type=None`` (``_query_valued_source`` / ``_query_valued_navigable_call``),
so ``get_function`` skipped overload matching entirely and the LAST-DECLARED overload's
body won: ``[Observation].len().id`` — with ``len`` overloaded for ``List<FHIR.Observation>``
(where status = 'final') and ``List<FHIR.Patient>`` — ran the PATIENT body over the
observations and DROPPED the where clause (``['o1','o2','o3']`` where the answer is the
final observations only). CQL 1.5 Developer's Guide 2.3 (Function Resolution): resolution
proceeds "by attempting to match the signature of the invocation … to a defined signature";
Author's Guide 2.3 keeps the retrieve inside one patient. The fix passes the receiver's
resource type (Retrieve, or a simple query over one) to the same ``_match_overload`` pass
the main method path already uses.

PINNED AS KNOWN GAPS (``xfail`` — spec-correct expectations the translator does not meet
yet; each names its root cause; do not delete without fixing):

- S1 — a fluent call whose receiver is an inline QUERY or another fluent call is
  uncorrelated: ``[Observation].pick().one().id`` and
  ``(from [Observation] O where O.status = 'final' return O).one()`` read the whole
  corpus (the receiver lowers to a scalar subquery with no patient predicate).
- C1 — a query whose SOURCE is a fluent call: ``([Observation].pick()) X return X.id``
  fails with ``Referenced table "X" not found`` (the AMUX-275 "query over a query
  source" family).
- C2 — the method-form element selection ``([Observation].pick()).first()`` fails with
  the multi-row scalar subquery error (the function form ``First(...)`` is correct).
- C5 — ``([Observation].pick()) union ({}, {})`` fails with a ``list_concat`` type error.
- G1 — a multi-level navigation in a query return truncates to the first element:
  ``pick([Observation]).component.valueQuantity.value`` yields ``['100']`` where o4 has
  TWO component values (the scalar ``fhirpath_text`` lowering; the AMUX-275 recorded
  "multi-level paths" gap — needs the multiplicity-aware property typing layer).

Also triaged, recorded in the card handoff only (not pinned): the function form
``pick("Q")`` over a define (loud multi-row error), a fluent call over ``First(...)``
(loud aggregate binder error), and the ``[Resource].field`` typed guard (documented
QA-004 behaviour).
"""

from __future__ import annotations

import json

import pytest

from .test_wp61_residual_list_source_defects import _eval_r_sorted
from .test_wp59_list_resource_query_sources import (  # noqa: F401  (re-exported harness)
    _BASE_HEADER,
    _engine,
    _eval_r,
)
from .wasm_runtime_helpers import no_python_connection

_PICK = (
    "define fluent function pick(xs List<FHIR.Observation>): "
    "from xs O where O.status = 'final' return O\n"
)
_ONE = (
    "define fluent function one(xs List<FHIR.Observation>): "
    "from xs O where O.id = 'o4' return O\n"
)
_OVERLOADED = (
    "define fluent function len(xs List<FHIR.Observation>): "
    "from xs O where O.status = 'final' return O\n"
    "define fluent function len(xs List<FHIR.Patient>): from xs P return P\n"
)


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
        component = (
            [{"valueQuantity": {"value": 100}}, {"valueQuantity": {"value": 20}}]
            if oid == "o4"
            else []
        )
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [
                "Observation",
                oid,
                pid,
                json.dumps(
                    {
                        "resourceType": "Observation",
                        "id": oid,
                        "status": status,
                        "component": component,
                    }
                ),
            ],
        )


@pytest.fixture(scope="module")
def gap_connections():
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


# ---------------------------------------------------------------------------------------------
# S2 — the fix (was: the Patient overload's body ran over the observations)

@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expression", "expected"),
    [
        # The where clause of the Observation overload survives (was ['o1','o2','o3']).
        (
            "value navigation",
            "Count([Observation].len().id)",
            ["2", "1", "0"],
        ),
        # The sibling overload still resolves its own way (Patient bodies, one per patient).
        (
            "the other overload is untouched",
            "Count([Patient].len().id)",
            ["1", "1", "1"],
        ),
        # Control: the single-declaration spelling was always correct.
        (
            "control: single declaration",
            "Count([Observation].pick().id)",
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_s2_fluent_overload_of_a_navigation_resolves_by_receiver_type(
    engine, gap_connections, label, expression, expected
):
    functions = _OVERLOADED if "overload" in label or "len" in expression else _PICK
    with _engine(engine, gap_connections) as con:
        assert _eval_r(con, _BASE_HEADER + functions + f'define "R": {expression}\n') == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_s2_value_level_list(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        got = _eval_r_sorted(
            con, _BASE_HEADER + _OVERLOADED + 'define "R": [Observation].len().id\n'
        )
        assert got == ["['o1', 'o2']", "['o4']", "[]"]


# ---------------------------------------------------------------------------------------------
# Known gaps — spec-correct expectations the translator does not meet yet (xfail pins)

_S1_CHAINED = _PICK + _ONE + 'define "R": [Observation].pick().one().id\n'
_S1_INLINE = (
    _ONE + "define \"R\": (from [Observation] O where O.status = 'final' return O).one() "
    "is not null\n"
)


@pytest.mark.xfail(
    reason="AMUX-282c S1: a fluent receiver that is an inline query or another fluent "
    "call lowers to an uncorrelated scalar subquery (cross-patient leak)",
    strict=False,
)
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_gap_s1_chained_fluent_call_stays_inside_the_patient(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        assert _eval_r(con, _BASE_HEADER + _S1_CHAINED) == ["[]", "['o4']", "[]"]


@pytest.mark.xfail(
    reason="AMUX-282c S1: fluent over an inline query receiver (same root)",
    strict=False,
)
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_gap_s1_fluent_over_an_inline_query(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        assert _eval_r(con, _BASE_HEADER + _S1_INLINE) == ["False", "True", "False"]


@pytest.mark.xfail(
    reason="AMUX-282c C1: a query whose source is a fluent call — 'Referenced table X "
    "not found' (the AMUX-275 query-over-a-query-source family)",
    strict=False,
)
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_gap_c1_query_source_is_a_fluent_call(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        assert _eval_r(
            con,
            _BASE_HEADER + _PICK + 'define "R": Count(([Observation].pick()) X return X.id)\n',
        ) == ["2", "1", "0"]


@pytest.mark.xfail(
    reason="AMUX-282c C2: the method-form (fluent).first() — multi-row scalar subquery "
    "error (the function form First(...) is correct)",
    strict=False,
)
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_gap_c2_method_form_first_over_a_fluent_call(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        assert _eval_r(
            con,
            _BASE_HEADER + _PICK + 'define "R": ([Observation].pick()).first() is not null\n',
        ) == ["True", "True", "False"]


@pytest.mark.xfail(
    reason="AMUX-282c C5: union over a fluent call — list_concat type error",
    strict=False,
)
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_gap_c5_union_over_a_fluent_call(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        assert _eval_r(
            con,
            _BASE_HEADER + _PICK + 'define "R": Count(([Observation].pick()) union ({}, {}))\n',
        ) == ["2", "1", "0"]


@pytest.mark.xfail(
    reason="AMUX-282c G1: a multi-level navigation in a query return truncates to the "
    "first element (scalar fhirpath_text lowering; needs the multiplicity-aware typing)",
    strict=False,
)
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_gap_g1_multi_level_navigation_keeps_every_element(engine, gap_connections):
    with _engine(engine, gap_connections) as con:
        got = _eval_r_sorted(
            con,
            _BASE_HEADER + _PICK
            + 'define "R": pick([Observation]).component.valueQuantity.value\n',
        )
        assert got == ["[]", "['100', '20']", "[]"]
