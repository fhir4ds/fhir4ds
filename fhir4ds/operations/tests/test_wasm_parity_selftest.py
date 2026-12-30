"""Mutation tests of the ratchet: each way of silencing a gap must go red.

The gates are only useful if they cannot be quieted by accident. These tests
feed synthetic gaps to the ledger and the Tier A judge -- no DuckDB, no corpus.

Plan: FEATURE_WASM_PARITY_TEST_INFRA.md step 8 and section 6.
"""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from itertools import count

import pytest

from fhir4ds.operations.tests.wasm_parity import contract, evaluators, ledger
from fhir4ds.operations.tests.wasm_parity.evaluators import CaseOutcome, SuiteResult

TODAY = date(2026, 11, 24)
_IDS = count()


def entry(kind, target, *, suite=None, days=10, **extra):
    """A valid ledger entry; ``days`` negative gives an already-expired one."""
    since = TODAY if days >= 0 else TODAY - timedelta(days=40, seconds=0)
    data = {
        "id": f"{kind.lower()}-{next(_IDS)}",
        "kind": kind,
        "target": target,
        "reason": "test",
        "owner": "test",
        "since": since.isoformat(),
        "expires": (TODAY + timedelta(days=days)).isoformat(),
        **extra,
    }
    if suite:
        data["suite"] = suite
    if kind == "WASM_ONLY_MACRO":
        data["approved_by"] = "tester"
    return ledger.Entry.from_dict(data)


def case(outcome, *, suspects=(), name="CqlX.xml::Case"):
    return CaseOutcome(name, outcome, "pass", "fail", "", tuple(suspects), tuple(suspects))


def result(*cases):
    return SuiteResult("cql", tuple(cases))


def codes(violations):
    return sorted(v.code for v in violations)


# ------------------------------------------------------------------ ledger


def test_reconcile_reports_unregistered_stale_and_expired():
    live = entry("MISSING_IN_BROWSER", "ported_long_ago")
    rec = ledger.reconcile([live], ["brand_new"], today=TODAY)
    assert rec.unregistered == ["brand_new"]
    assert rec.stale == ["ported_long_ago"]
    assert not rec.ok


def test_reconcile_accepts_a_live_registration():
    rec = ledger.reconcile([entry("MISSING_IN_BROWSER", ["a", "b"])], ["a", "b"], today=TODAY)
    assert rec.ok and set(rec.covered) == {"a", "b"}


def test_expired_registration_that_still_covers_a_gap_fails():
    stale_dated = entry("TS_BODY_DRIFT", "round", days=-1)
    rec = ledger.reconcile([stale_dated], ["round"], today=TODAY)
    assert rec.expired == {"round": stale_dated.id} and not rec.ok
    # the day before expiry it is still live
    assert ledger.reconcile([entry("TS_BODY_DRIFT", "round", days=0)], ["round"], today=TODAY).ok


@pytest.mark.parametrize(
    "mutation",
    [
        {"kind": "NOT_A_KIND"},
        {"approved_by": None},  # WASM_ONLY_MACRO needs an approver
        {"suite": "cql"},  # a name-level kind does not take a suite
        {"expires": "yesterday"},
    ],
)
def test_ledger_rejects_malformed_entries(mutation):
    data = entry("WASM_ONLY_MACRO", "coalesce").__dict__
    data = {**data, "since": TODAY.isoformat(), "expires": (TODAY + timedelta(days=30)).isoformat()}
    data.update(mutation)
    with pytest.raises(ledger.LedgerError):
        ledger.Entry.from_dict(data)


def test_case_kinds_need_a_suite_and_principle_kinds_expire_sooner():
    with pytest.raises(ledger.LedgerError):
        entry("PARITY_GAP", ["a"], suite=None)
    assert ledger.expiry_days("TS_BODY_DRIFT") == ledger.SHORT_EXPIRY_DAYS
    assert ledger.expiry_days("MISSING_IN_BROWSER") == ledger.DEFAULT_EXPIRY_DAYS
    assert ledger.expiry_days("DESKTOP_DEFECT") == ledger.SHORT_EXPIRY_DAYS


def test_shipped_ledger_is_valid():
    assert ledger.load(), "the ledger must carry the triaged baseline"


# ------------------------------------------------------------------ Tier A judge


def test_unregistered_gap_fails_with_a_ready_to_paste_entry():
    violations = evaluators.judge(result(case("PARITY_GAP")), [], today=TODAY)
    assert codes(violations) == ["UNREGISTERED_GAP"]
    proposal = violations[0].proposal
    assert proposal["kind"] == "PARITY_GAP" and proposal["suite"] == "cql"


def test_registered_gap_passes_and_stale_registration_fails():
    gap = result(case("PARITY_GAP"))
    registered = entry("PARITY_GAP", ["CqlX.xml::Case"], suite="cql")
    assert evaluators.judge(gap, [registered], today=TODAY) == []
    stale = evaluators.judge(result(), [registered], today=TODAY)
    assert codes(stale) == ["STALE_REGISTRATION"]


def test_expired_case_registration_does_not_cover_the_gap():
    expired = entry("PARITY_GAP", ["CqlX.xml::Case"], suite="cql", days=-1)
    assert codes(evaluators.judge(result(case("PARITY_GAP")), [expired], today=TODAY)) == [
        "EXPIRED_REGISTRATION"
    ]


def test_root_cause_name_registration_explains_a_wrong_result():
    gap = result(case("PARITY_GAP", suspects=["cqllistequaleq"]))
    ported = entry("MISSING_IN_BROWSER", "cqllistequaleq")
    assert evaluators.judge(gap, [ported], today=TODAY) == []
    expired = entry("MISSING_IN_BROWSER", "cqllistequaleq", days=-1)
    assert codes(evaluators.judge(gap, [expired], today=TODAY)) == [
        "EXPIRED_REGISTRATION",
        "UNREGISTERED_GAP",
    ]


def test_representation_registration_never_covers_a_wrong_result():
    """MACRO_VS_NATIVE accepts a type/serialisation difference, not a wrong value."""
    context = entry("MACRO_VS_NATIVE", "highboundary")
    diff = result(case("ENGINE_DIFF", suspects=["highboundary"]))
    assert evaluators.judge(diff, [context], today=TODAY) == []
    wrong = result(case("PARITY_GAP", suspects=["highboundary"]))
    assert codes(evaluators.judge(wrong, [context], today=TODAY)) == ["UNREGISTERED_GAP"]


def test_a_wrong_result_with_two_causes_needs_both_registered():
    gap = result(case("PARITY_GAP", suspects=["slice", "round"]))
    only_one = entry("MISSING_IN_BROWSER", "slice")
    assert codes(evaluators.judge(gap, [only_one], today=TODAY)) == ["UNREGISTERED_GAP"]
    both = [only_one, entry("TS_BODY_DRIFT", "round")]
    assert evaluators.judge(gap, both, today=TODAY) == []


def test_both_fail_is_a_desktop_defect_even_when_a_name_is_registered():
    desktop_defect = result(case("BOTH_FAIL", suspects=["round"]))
    registered_name = entry("TS_BODY_DRIFT", "round")
    violations = evaluators.judge(desktop_defect, [registered_name], today=TODAY)
    assert codes(violations) == ["UNREGISTERED_GAP"]
    fixed = entry("DESKTOP_DEFECT", ["CqlX.xml::Case"], suite="cql")
    assert evaluators.judge(desktop_defect, [registered_name, fixed], today=TODAY) == []


def test_translation_diff_cannot_be_registered():
    diff = result(CaseOutcome("CqlX.xml::T", "TRANSLATE_DIFF", "translated", "translated"))
    violation = evaluators.judge(diff, [], today=TODAY)[0]
    assert violation.code == "TRANSLATE_DIFF" and violation.proposal is None


def test_translation_errors_and_green_cases_are_not_gated():
    outcome = CaseOutcome("CqlX.xml::E", "TRANSLATE_ERROR", "translate: boom", "-")
    assert evaluators.judge(result(case("GREEN"), outcome), [], today=TODAY) == []


# ------------------------------------------------------------------ Tier A, CQL: library-shaped cells


_LIBRARY_CELL = """<?xml version="1.0" encoding="UTF-8"?>
<tests xmlns="http://hl7.org/fhirpath/tests" name="SyntheticLib" version="1.0">
    <group name="Overloads">
        <test name="ScoresTheNamedDefine" version="1.0">
            <library>
                library ScoresTheNamedDefine version '1.0.0'
                define function A(foo Decimal): 'DecimalOverload'
                define other: 'not the scored define'
                define output: A(1)
            </library>
            <output name="output">'DecimalOverload'</output>
        </test>
        <test name="RejectsAmbiguousCall" version="1.5">
            <library invalid="semantic">
                library RejectsAmbiguousCall version '1.0.0'
                define function A(foo Long): 'LongOverload'
                define function A(foo Decimal): 'DecimalOverload'
                define output: A(1)
            </library>
        </test>
        <test name="SemanticTypoOutput" version="1.5">
            <library invalid="semantic">
                library SemanticTypoOutput version '1.0.0'
                define output: 1 + 1
            </library>
            <output name="No such define">2</output>
        </test>
    </group>
</tests>
"""


def test_cql_parity_reader_scores_a_library_cell_like_the_gate(wasm_desktop, tmp_path):
    """Lockstep with ``run_cql.run_test``: a ``<library>`` cell is translated as
    written and scored on the define its ``<output name>`` names (never wrapped
    in the dummy expression library); an ``invalid="semantic"`` library that the
    translator rejects is a translation-layer finding, not gated."""
    from fhir4ds.operations.tests.wasm_parity.evaluators import cql

    run_cql = cql.runner()
    (tmp_path / "SyntheticLib.xml").write_text(_LIBRARY_CELL, encoding="utf-8")
    cells = {t.name: t for t in run_cql.iter_corpus_tests(tmp_path)}

    sql, pre = cql._translate(run_cql, cells["ScoresTheNamedDefine"], wasm_desktop, wasm_desktop)
    assert pre is None and sql
    assert run_cql.assess_test(
        cells["ScoresTheNamedDefine"].test_elem,
        run_cql.execute_test_select(wasm_desktop, sql, with_type=True),
    ) == (True, "")

    sql, pre = cql._translate(run_cql, cells["RejectsAmbiguousCall"], wasm_desktop, wasm_desktop)
    assert sql is None and pre.outcome == evaluators.TRANSLATE_ERROR


def test_cql_parity_reader_reads_an_unresolved_output_name_like_the_gate(wasm_desktop, tmp_path):
    """Lockstep with ``run_cql.run_test`` (REV-003): an ``<output name>`` that names
    no define is a corpus-harness finding, never the expected-invalid translation
    error an ``invalid="semantic"`` library asks for."""
    from fhir4ds.operations.tests.wasm_parity.evaluators import cql

    run_cql = cql.runner()
    (tmp_path / "SyntheticLib.xml").write_text(_LIBRARY_CELL, encoding="utf-8")
    cells = {t.name: t for t in run_cql.iter_corpus_tests(tmp_path)}

    sql, pre = cql._translate(run_cql, cells["SemanticTypoOutput"], wasm_desktop, wasm_desktop)
    assert sql is None
    assert pre.outcome == evaluators.TRANSLATE_ERROR
    assert pre.browser == "-" and pre.detail == "corpus harness"
    assert "No such define" in pre.desktop and pre.desktop.startswith("corpus harness: ")


# ------------------------------------------------------------------ Step 0


def fake_contract(**overrides):
    base = contract.Contract(
        reference_statement_count=1,
        reference_registration_mismatch=(),
        desktop_names=frozenset({"a"}),
        browser_names=frozenset({"a"}),
        wasm_only_macros=(),
        body_drift={},
        desktop_only_uncovered=(),
        signature_drift={},
        macro_vs_native=(),
        app_copies=(("web/app/src/lib/cql-macros.ts", "identical"),),
    )
    return dataclasses.replace(base, **overrides)


def test_contract_gates_demand_registration_per_kind():
    drift = fake_contract(
        wasm_only_macros=("coalesce",),
        body_drift={"round": ("a", "b")},
        desktop_only_uncovered=("slice",),
        app_copies=(("web/app/src/lib/cql-macros.ts", "differs"),),
    )
    violations = contract.evaluate(drift, [], today=TODAY)
    assert codes(violations) == ["UNREGISTERED_GAP"] * 4
    by_proposal = {v.proposal["kind"] for v in violations}
    assert by_proposal == {"WASM_ONLY_MACRO", "TS_BODY_DRIFT", "MISSING_IN_BROWSER", "BUNDLE_DRIFT"}
    entries = [
        entry("WASM_ONLY_MACRO", "coalesce"),
        entry("TS_BODY_DRIFT", "round"),
        entry("MISSING_IN_BROWSER", "slice"),
        entry("BUNDLE_DRIFT", "web/app/src/lib/cql-macros.ts"),
    ]
    assert contract.evaluate(drift, entries, today=TODAY) == []


def test_macro_vs_native_is_reported_but_not_required():
    native = fake_contract(macro_vs_native=("highboundary",))
    assert contract.evaluate(native, [], today=TODAY) == []
    stale = entry("MACRO_VS_NATIVE", "highboundary")
    assert codes(contract.evaluate(native, [stale], today=TODAY)) == []


def test_t1_t2_violations_name_the_problem():
    drifted = fake_contract(reference_registration_mismatch=("Ghost"))
    (violation,) = contract.check_reference(drifted)
    assert (violation.gate, violation.code) == ("T1", "REFERENCE_EXPORT_DRIFT")


# ------------------------------------------------------------------ surface scoping


def test_case_registration_applies_only_to_the_surface_it_names():
    real_only = entry("PARITY_GAP", "CqlX.xml::OnlyReal", suite="cql", surface="real")
    gap = case(evaluators.PARITY_GAP, name="CqlX.xml::OnlyReal")
    # on the real engine the registration explains the gap
    on_real = SuiteResult("cql", (gap,), surface="real")
    assert evaluators.judge(on_real, [real_only], today=TODAY) == []
    # on the simulator the same case is green: the real-only entry is out of scope, not stale
    green = case(evaluators.GREEN, name="CqlX.xml::OnlyReal")
    assert evaluators.judge(SuiteResult("cql", (green,)), [real_only], today=TODAY) == []
    # so the same gap on the simulator is NOT covered by a real-only registration
    assert codes(evaluators.judge(SuiteResult("cql", (gap,)), [real_only], today=TODAY)) == [
        "UNREGISTERED_GAP"
    ]


def test_a_registration_without_surface_covers_both_surfaces():
    anywhere = entry("PARITY_GAP", "CqlX.xml::Both", suite="cql")
    gap = case(evaluators.PARITY_GAP, name="CqlX.xml::Both")
    for surface in ledger.SURFACES:
        assert evaluators.judge(SuiteResult("cql", (gap,), surface=surface), [anywhere], today=TODAY) == []


def test_surface_is_validated():
    with pytest.raises(ledger.LedgerError):
        entry("PARITY_GAP", "x", suite="cql", surface="browserish")
    with pytest.raises(ledger.LedgerError):  # name-level kinds take no surface
        entry("TS_BODY_DRIFT", "x", surface="real")
