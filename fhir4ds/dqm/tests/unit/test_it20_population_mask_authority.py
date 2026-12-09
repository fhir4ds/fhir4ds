"""Iteration 20 Domain 9 remediation — `_population_masks` is the single authority.

QA-20-001 (MEDIUM): a subject-list MeasureReport reported
``denominator-exception`` count=1 with no ``subjectResults``/contained List,
because the subject-list builder consumed the raw ``_population_masks`` dict and
that dict published ``false_mask`` as a placeholder for
``denominator_exception`` (only ``summary_report`` and
``_prune_population_evidence`` re-derived the real mask locally).

QA-20-002 (MEDIUM): ``measure_population`` was computed by
``_population_masks`` but never copied into the summary dict that
``to_measure_report`` reads, so the population was always published as 0.

Both are one root cause: the mask map published keys whose values were not the
masks the attribution actually used. The doctrine pinned here is that a
published count must never disagree with its own member list — a report that
says "1 exception" and names nobody is worse than an error.
"""

from __future__ import annotations

import pandas as pd
import pytest

from fhir4ds.dqm.audit import AuditEngine
from fhir4ds.dqm.errors import DQMError
from fhir4ds.dqm.evaluator import MeasureEvaluator
from fhir4ds.dqm.models import MeasureResult
from fhir4ds.dqm.types import (
    AuditPersona,
    GroupMap,
    PopulationEntry,
    PopulationMap,
)


def _two_patient_pop_map() -> PopulationMap:
    """Six populations, including denominator-exception and measure-population."""
    codes = [
        ("initial-population", AuditPersona.INCLUSION, "Initial Population"),
        ("denominator", AuditPersona.INCLUSION, "Denominator"),
        ("denominator-exclusion", AuditPersona.EXCLUSION, "Denominator Exclusion"),
        ("denominator-exception", AuditPersona.EXCLUSION, "Denominator Exception"),
        ("numerator", AuditPersona.NUMERATOR, "Numerator"),
        ("numerator-exclusion", AuditPersona.EXCLUSION, "Numerator Exclusion"),
        ("measure-population", AuditPersona.INCLUSION, "Measure Population"),
    ]
    return PopulationMap(
        measure_id="it20-measure",
        cql_library_ref="http://example.com/Library/It20",
        groups=[
            GroupMap(
                group_id="group-0",
                population_basis="boolean",
                populations=[
                    PopulationEntry(code, "group-0", expr, persona)
                    for code, persona, expr in codes
                ],
            )
        ],
    )


def _two_patient_frame() -> pd.DataFrame:
    """Two patients exercising every attribution branch.

    ``p-excep``     denominator/non-excluded, did NOT meet numerator -> the
                    exception APPLIES (counted, and its membership must be
                    reachable from a subject-list report).
    ``p-numer-excep`` meets the numerator AND carries the exception criterion
                    -> the exception does NOT apply (pinned doctrine).
    """
    return pd.DataFrame(
        {
            "patient_id": ["p-excep", "p-numer-excep"],
            "initial_population": [True, True],
            "denominator": [True, True],
            "denominator_exclusion": [False, False],
            "denominator_exception": [True, True],
            "numerator": [False, True],
            "numerator_exclusion": [False, False],
            "measure_population": [True, True],
        }
    )


def _measure_result(df: pd.DataFrame, pop_map: PopulationMap) -> MeasureResult:
    return MeasureResult(
        dataframe=df,
        populations={},
        parameters={"Measurement Period": ("2026-01-01", "2026-12-31")},
        measure_url="http://example.com/Measure/It20",
        pop_map=pop_map,
    )


def _report_populations(report: dict) -> dict[str, dict]:
    return {
        pop["code"]["coding"][0]["code"]: pop
        for group in report["group"]
        for pop in group["population"]
    }


def _report_members(report: dict, code: str) -> list[str]:
    """Members named by ``code``'s subjectResults (empty when count is 0).

    A zero-count population may omit ``subjectResults`` entirely (there is
    nobody to name); a NON-zero count without a reachable list is the
    QA-20-001 defect and asserts loudly.
    """
    pop = _report_populations(report)[code]
    ref = (pop.get("subjectResults") or {}).get("reference")
    if ref is None:
        assert pop["count"] == 0, (
            f"{code} reports count={pop['count']} but names no subjectResults"
        )
        return []
    contained = {c["id"]: c for c in report.get("contained", [])}
    assert ref[1:] in contained, (code, ref)
    return sorted(entry["item"]["reference"] for entry in contained[ref[1:]]["entry"])


def test_population_masks_are_the_authority_for_their_own_keys():
    """`_population_masks` must publish the EFFECTIVE masks, not placeholders.

    QA-20-001/002 root cause: `denominator_exception` was a `false_mask`
    placeholder and `denominator_final` its pre-exception value, so any consumer
    that did not re-derive them saw an empty exception population.
    """
    evaluator = MeasureEvaluator(conn=None)
    df = _two_patient_frame()
    # The documented `population_mask` contract (see `_population_masks`'s docstring): a column
    # the frame does not carry is an EMPTY population, not a KeyError — exactly what the real
    # caller in `summary_report` does. (v0.0.29 QA-D04-001 added the continuous-variable keys,
    # which this two-patient frame does not carry.)
    masks = evaluator._population_masks(
        lambda col: df[col].astype(bool) if col in df.columns
        else pd.Series(False, index=df.index, dtype=bool)
    )

    assert list(masks["denominator_exception"]) == [True, False], (
        "denominator_exception must exclude patients that met the numerator"
    )
    assert list(masks["denominator_final"]) == [False, True], (
        "denominator_final must have the applicable exception removed"
    )
    assert list(masks["measure_population"]) == [True, True]
    assert list(masks["measure_population_exclusion"]) == [False, False]
    # the observation populations are evaluated over the members the exclusion left: this frame
    # carries no observation column, so nothing was observed (an absent column is an EMPTY
    # population, per the contract above — never a fabricated member).
    assert list(masks["measure_observation"]) == [False, False]



def test_summary_report_surfaces_measure_population():
    """QA-20-002: measure-population must be reported with its real count."""
    evaluator = MeasureEvaluator(conn=None)
    summary = evaluator.summary_report(_two_patient_frame())

    assert summary["measure_population"] == 2
    assert summary["denominator_exception"] == 1


def test_subject_list_exception_count_agrees_with_its_members():
    """QA-20-001: reported exception count must match the named members."""
    pop_map = _two_patient_pop_map()
    evaluator = MeasureEvaluator(conn=None)
    report = evaluator.to_measure_report(
        _measure_result(_two_patient_frame(), pop_map),
        period_start="2026-01-01",
        period_end="2026-12-31",
        report_type="subject-list",
    )

    populations = _report_populations(report)
    assert populations["denominator-exception"]["count"] == 1
    assert _report_members(report, "denominator-exception") == ["Patient/p-excep"]
    assert populations["denominator-exception"]["subjectResults"]["reference"].startswith(
        "#"
    )


@pytest.mark.parametrize(
    "code",
    [
        "initial-population",
        "denominator",
        "denominator-exclusion",
        "denominator-exception",
        "numerator",
        "numerator-exclusion",
        "measure-population",
    ],
)
def test_every_reported_count_equals_its_member_list(code: str):
    """A count that disagrees with its own subject list is the defect class."""
    pop_map = _two_patient_pop_map()
    evaluator = MeasureEvaluator(conn=None)
    report = evaluator.to_measure_report(
        _measure_result(_two_patient_frame(), pop_map),
        period_start="2026-01-01",
        period_end="2026-12-31",
        report_type="subject-list",
    )
    population = _report_populations(report)[code]
    members = _report_members(report, code)
    assert population["count"] == len(members), (code, population["count"], members)


def test_summary_and_report_counts_agree_for_every_population():
    """QA-20-002: no population may be computed and then lost between layers."""
    pop_map = _two_patient_pop_map()
    evaluator = MeasureEvaluator(conn=None)
    df = _two_patient_frame()
    summary = evaluator.summary_report(_measure_result(df, pop_map))
    report = evaluator.to_measure_report(
        _measure_result(df, pop_map),
        period_start="2026-01-01",
        period_end="2026-12-31",
    )

    for code, population in _report_populations(report).items():
        column = code.replace("-", "_")
        assert summary.get(column) is not None, (
            f"summary is missing {column!r} — a population must never degrade to 0"
        )
        assert population["count"] == summary[column], (code, population, summary)


def test_report_raises_when_a_summary_count_is_missing():
    """A population absent from the summary must fail, never publish 0."""
    pop_map = _two_patient_pop_map()
    evaluator = MeasureEvaluator(conn=None)
    df = _two_patient_frame()

    original = evaluator.summary_report

    def _summary_without_measure_population(result):
        summary = original(result)
        summary.pop("measure_population", None)
        return summary

    evaluator.summary_report = _summary_without_measure_population  # type: ignore[method-assign]
    with pytest.raises(DQMError, match="measure_population"):
        evaluator.to_measure_report(
            _measure_result(df, pop_map),
            period_start="2026-01-01",
            period_end="2026-12-31",
        )


def test_prune_evidence_rejects_a_raw_audit_cell():
    """QA-20-003: `prune_evidence` is row-oriented; a bare cell must raise."""
    engine = AuditEngine()
    cell = {
        "result": True,
        "evidence": [
            {"trace": ["Denominator Exclusion"], "attribute": "x",
             "operator": "exists", "target": "Condition/c1", "value": True}
        ],
    }

    with pytest.raises((TypeError, ValueError)) as excinfo:
        engine.prune_evidence(cell, "denominator-exclusion", AuditPersona.EXCLUSION)
    message = str(excinfo.value)
    assert "denominator_exclusion" in message or "population" in message

    # The documented row-dict contract keeps working.
    pruned = engine.prune_evidence(
        {"denominator_exclusion": cell}, "denominator-exclusion", AuditPersona.EXCLUSION
    )
    assert pruned and pruned[0]["findings"][0]["target"] == "Condition/c1"


def test_prune_population_evidence_warns_on_undeclared_group(caplog):
    """QA-20-004: an undeclared `_group_id` must not silently skip pruning."""
    pop_map = _two_patient_pop_map()
    evaluator = MeasureEvaluator(conn=None)
    df = _two_patient_frame()
    df["_group_id"] = "group-unknown"
    df["denominator_exclusion"] = [
        {"result": False, "evidence": [{"target": "Condition/c1"}]},
        {"result": False, "evidence": [{"target": "Condition/c2"}]},
    ]

    with caplog.at_level("WARNING"):
        out = evaluator._prune_population_evidence(df, pop_map)

    # Evidence is preserved (the doctrine forbids cross-group pruning), but the
    # skip is loud and names both sides of the mismatch.
    assert len(out["denominator_exclusion"]) == 2
    assert any(
        "group-unknown" in record.message and record.levelname == "WARNING"
        for record in caplog.records
    ), [record.message for record in caplog.records]
    assert any("group-0" in record.message for record in caplog.records)
