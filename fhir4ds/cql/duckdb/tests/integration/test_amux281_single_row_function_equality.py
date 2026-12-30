"""AMUX-281 — a single-row function used under ``=`` leaked across patients (R3).

Found while reviewing AMUX-275 (independent review, R3, pre-existing): the expression
``[Observation].one().status = 'final'`` — where ``one`` is a query-bodied function
returning at most one row — was reported TRUE for EVERY patient, including patients
with no such observation. The left operand lowered to an UNCORRELATED scalar subquery
over the retrieve CTE, so every patient read whichever row the corpus happened to hold.

Same conventions as the AMUX-271/AMUX-275 referees (three patients with disjoint data,
``p3`` empty; both engines; per-patient ``R``). The fixture's Observations: ``p1`` has
``o1``/``o2`` with status ``final`` and ``o3`` with ``preliminary``; ``p2`` has ``o4``
``final``; ``p3`` none. ``one()`` filters to ``O.id = 'o4-p2'`` — only ``p2`` matches.

Spec lines (CQL 1.5, 2019May STU4):

1. §2.3 Retrieve Context: "Within the Patient context, the results of any given
   retrieve will always be scoped to a single patient." Every stage below inherits
   that scoping; NO patient may read another patient's row.
2. Developer's Guide 13.1 (Path Traversal): a property of a list is the list of that
   property — ``one().status`` is the patient's List<String> of matching statuses.
3. Developer's Guide 4.8 (Promotion and Demotion): "Whenever an operation that expects
   a singleton is passed a list, the list may be demoted to a singleton using
   singleton from." Singleton From (Appendix B, List Operators): 0 elements -> null,
   1 element -> the element, more than one -> run-time error (on this rows branch the
   repo's pinned adjudication keeps >1 as NULL: raising regressed DQM CMS1017/CMS832 —
   gate fixtures outrank prose; see the CQL-19 EXPLORER QA-003 note in
   ``_apply_singleton_from``).
4. Equal (Appendix B, Comparison Operators): "If either argument is null, the result
   is null." So the empty patient's answer is null at the CQL level; the
   Boolean-define population surface presence-encodes null as FALSE (pinned CQL-04
   doctrine).

Expected per patient for ``[Observation].one().status = 'final'``: p1 null -> FALSE,
p2 TRUE, p3 null -> FALSE. Never "TRUE for everyone".
"""

from __future__ import annotations

import pytest

from .test_wp59_list_resource_query_sources import (  # noqa: F401  (fixtures re-exported)
    _BASE_HEADER,
    _engine,
    _eval_r,
    engine_connections,
)

_ONE = (
    "define fluent function one(xs List<FHIR.Observation>): "
    "from xs O where O.id = 'o4-p2' return O\n"
)
_PICK = (
    "define fluent function pick(xs List<FHIR.Observation>): "
    "from xs O where O.status = 'final' return O\n"
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "functions", "expression", "expected"),
    [
        # The R3 repro: TRUE for every patient on the dev tip, including p3 (empty).
        (
            "the R3 repro",
            _ONE,
            "[Observation].one().status = 'final'",
            ["False", "True", "False"],
        ),
        # The same leak through the plain (non-fluent) spelling of the function.
        (
            "function form",
            _ONE.replace("fluent function", "function"),
            "one([Observation]).status = 'final'",
            ["False", "True", "False"],
        ),
        # Demotion makes the empty patient's CQL value null; Coalesce sees it.
        (
            "Coalesce over the demoted singleton",
            _ONE,
            "Coalesce([Observation].one().status, 'none')",
            ["none", "final", "none"],
        ),
        # >1 element: Singleton From is a run-time error; this rows branch keeps the
        # pinned NULL adjudication (p1 has TWO final observations -> null -> FALSE).
        (
            "multi-row demotion stays inside the patient",
            _PICK,
            "[Observation].pick().status = 'final'",
            ["False", "True", "False"],
        ),
        # Control (already correct on the dev tip): the aggregate path correlates.
        (
            "control: Count under the comparison",
            _ONE,
            "Count([Observation].one().status) = 1",
            ["False", "True", "False"],
        ),
        # Control (AMUX-281 review REV-004, pinned): the existential path correlates
        # too — `is not null` over a query-valued navigation is row presence per
        # patient (CQL-08 EXPLORER doctrine), never the demoted singleton.
        (
            "control: is not null is per-patient row presence",
            _ONE,
            "[Observation].one().status is not null",
            ["False", "True", "False"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_r3_single_row_function_under_equality(engine, engine_connections, label, functions, expression, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + functions + f'define "R": {expression}\n') == expected, label


# The CQL value of the empty patient's comparison is NULL, not FALSE: §5.2 Equal
# ("If either argument is null, the result is null") reached through the §4.8
# demotion (0 elements -> null). A Tuple projection preserves the null value where
# the Boolean-define population surface presence-encodes it.
@pytest.mark.parametrize("engine", ["python", "c++"])
def test_r3_empty_patient_value_is_null_not_false(engine, engine_connections):
    with _engine(engine, engine_connections) as con:
        got = _eval_r(
            con,
            _BASE_HEADER + _ONE + 'define "R": Tuple { v: [Observation].one().status = \'final\' }\n',
        )
        # The tuple projects the comparison's own value: null (JSON null) for the
        # empty patients, true only for the patient that owns the observation.
        assert got == ['{"v":null}', '{"v":true}', '{"v":null}'], "p1/p3 must be null at the value level"
