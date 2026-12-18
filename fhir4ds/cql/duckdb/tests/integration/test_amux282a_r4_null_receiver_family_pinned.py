"""AMUX-282a — the `fhirpath(NULL, …)` family (AMUX-275 review R4) does NOT reproduce; pin it.

AMUX-275's independent review left R4 (MEDIUM, pre-existing, UNVERIFIED): "The
``fhirpath(NULL, …) family: a query-valued call whose receiver is not bound answers 0
for everyone. Not from this branch; partly the same root as the inliner fix, not
verified." The inliner fix landed in AMUX-275 (``expand_function`` binds the receiver
as the first positional argument of a non-fluent callee), and AMUX-281 added the
singleton demotion for scalar consumers of a navigation.

A ~30-shape hunt on dev ``87b39e99e90`` (both engines; probe history in the card's
``evidence/``) found NO silent wrong answer of that class left: every query-valued
call/navigation read as a value, a count, an existence test, a membership test, a
``let`` binding or a define reference answers per patient. This file PINS those shapes
so the class cannot return silently. The shapes that still fail fail LOUDLY (typed
TranslationError or a DuckDB binder error) and are carded separately (AMUX-282c).

Fixture (self-contained, Patients carry their own ``patient_ref`` — the WP-59 fixture
loads Patient rows with a NULL ``patient_ref``, which makes ANY ``from [Patient]``
query legitimately empty there):
- p1: o1, o2 final; o3 preliminary.  p2: o4 final.  p3: no Observations.
- ``one()`` filters to ``O.id = 'o4'`` (matches only p2); ``pick()`` filters to
  ``status = 'final'``.

Spec lines (CQL 1.5, 2019May STU4):
- Author's Guide 2.3 Retrieve Context: "Within the Patient context, the results of any
  given retrieve will always be scoped to a single patient." Every shape below must
  answer with ITS OWN patient's data.
- Developer's Guide 4.8 (Promotion and Demotion): a singleton-expecting operation
  passed a list demotes it "using singleton from" (0 elements -> null; >1 -> the pinned
  NULL adjudication on this rows branch).
- Appendix B 11.4 Count: null list -> 0.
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

_ONE = (
    "define fluent function one(xs List<FHIR.Observation>): "
    "from xs O where O.id = 'o4' return O\n"
)
_PICK = (
    "define fluent function pick(xs List<FHIR.Observation>): "
    "from xs O where O.status = 'final' return O\n"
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
def pin_connections():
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
    ("label", "functions", "expression", "expected"),
    [
        # A scalar read of the navigation (AMUX-281's demotion). "False" for p1/p3 is the
        # documented population-surface collapse of a null Boolean define (expression-level
        # 3VL is null there, pinned in test_amux281's Tuple case) — do not "fix" the pin.
        (
            "the demoted singleton under =",
            _ONE,
            "[Observation].one().status = 'final'",
            ["False", "True", "False"],
        ),
        # First of a bare retrieve, both spellings (Appendix B First).
        (
            "First(retrieve).id",
            "",
            "Count(First([Observation]).id)",
            ["1", "1", "0"],
        ),
        (
            "method-form first",
            "",
            "Count(([Observation]).first().id)",
            ["1", "1", "0"],
        ),
        # A query-valued call under exists / in / distinct.
        (
            "exists over the fluent call",
            _PICK,
            "exists([Observation].pick())",
            ["True", "True", "False"],
        ),
        (
            "membership over the fluent call",
            _PICK,
            "'o4' in [Observation].pick().id",
            ["False", "True", "False"],
        ),
        (
            "distinct over the fluent call",
            _PICK,
            "Count(distinct [Observation].pick().id)",
            ["2", "1", "0"],
        ),
        # A query-valued DEFINE as the fluent receiver.
        (
            "fluent over a retrieve define",
            'define "Q": [Observation]\n' + _ONE,
            'Count("Q".one().id)',
            ["0", "1", "0"],
        ),
        # Navigation over a query define (the AMUX-275 gap "pick(\"O2\").id", since fixed
        # for the query-define shape).
        (
            "navigation over a query define",
            'define "Q": from [Observation] O where O.status = \'final\' return O\n',
            'Count("Q".id)',
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_r4_family_pins_per_patient(engine, pin_connections, label, functions, expression, expected):
    with _engine(engine, pin_connections) as con:
        assert _eval_r(con, _BASE_HEADER + functions + f'define "R": {expression}\n') == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_r4_let_bound_to_a_query_valued_call(engine, pin_connections):
    """The AMUX-275 recorded gap `let bound to a query-valued call`: the let holds the
    per-row demoted value, so Count(x) is 1 only for the patient owning o4."""
    with _engine(engine, pin_connections) as con:
        got = _eval_r(
            con,
            _BASE_HEADER + _ONE
            + 'define "R": from [Patient] P let x: [Observation].one().id '
            + "return Tuple { a: P.id, n: Count(x) }\n",
        )
        # _eval_r renders each patient's list of tuples with repr() quoting.
        assert got == [
            str(['{"a":"p1","n":0}']),
            str(['{"a":"p2","n":1}']),
            str(['{"a":"p3","n":0}']),
        ]
