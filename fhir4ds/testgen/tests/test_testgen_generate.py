"""Integration tests for the generation loop against the real engine.

Each test opens one DuckDB connection through ``RunEvaluator``; these are the
slow tests of the package (seconds each) and there are deliberately few.
"""

from __future__ import annotations

import copy

import pytest

from fhir4ds.operations.envelopes import LibraryText
from fhir4ds.testgen import coverage as cov
from fhir4ds.testgen.generate import GenerateOptions, generate_candidates
from fhir4ds.testgen.records import NEEDS_REVIEW

from .conftest import PARAMETERS, POPULATIONS, VALUESET, fixtures


def _main():
    from .conftest import CQL

    return LibraryText("TestGenDemo", CQL)


def _includes(helpers_text):
    return [LibraryText("FHIRHelpers", helpers_text, "4.4.000")]


def _options(period, **overrides):
    start, end = period
    fields = {
        "period_start": start,
        "period_end": end,
        "parameters": PARAMETERS,
        "max_total": 12,
        "max_attempts": 60,
    }
    fields.update(overrides)
    return GenerateOptions(**fields)


def test_seeds_are_observed_and_never_modified(points, helpers_text, period):
    seeds = fixtures()
    snapshot = copy.deepcopy(seeds)
    result = generate_candidates(
        points,
        seeds,
        _main(),
        _includes(helpers_text),
        populations=POPULATIONS,
        valuesets=[VALUESET],
        options=_options(period),
    )
    assert seeds == snapshot, "seed fixtures are read-only (evaluation purity)"
    assert result.errors == ()
    assert len(result.coverage_before.observations) == 2


def test_gap_leads_to_bounded_minimal_pair_candidates(points, helpers_text, period):
    result = generate_candidates(
        points,
        fixtures(),
        _main(),
        _includes(helpers_text),
        populations=POPULATIONS,
        valuesets=[VALUESET],
        options=_options(period),
    )
    applied = [c for c in result.candidates if c.status == NEEDS_REVIEW]
    assert applied, "the unexercised temporal decision must attract candidates"
    assert all(len(c.edits) == 1 for c in applied), "candidates are minimal pairs"
    assert all(
        c.mutation
        in {"shift_across_period_start", "shift_across_period_end", "remove_optional_value"}
        for c in applied
    )
    # shifting the only observation out of the period turns the population off
    shifted = [c for c in applied if c.mutation.startswith("shift_")]
    assert shifted and all(
        c.observed["HasMammo"] is False and c.seed_observed["HasMammo"] is True for c in shifted
    )
    assert all(c.status == NEEDS_REVIEW and c.proposed_expected is None for c in applied)
    assert result.stats.useful == len(applied)
    # the candidate is a distinct synthetic identity: no id is shared with its
    # seed and every internal reference follows the rename (REV-001)
    seeds = fixtures()
    for candidate in applied:
        fixture = result.fixtures[candidate.patient_id]
        assert set(fixture).isdisjoint(
            seeds[candidate.seed_patient_id]
        ), "ids collide with the seed"
        assert fixture[candidate.patient_id]["resourceType"] == "Patient"
        for rid, resource in fixture.items():
            assert rid.endswith(candidate.patient_id[len(candidate.seed_patient_id) :])
            assert resource["id"] == rid
            subject = (resource.get("subject") or {}).get("reference")
            if subject is not None:
                assert subject == f"Patient/{candidate.patient_id}"


def test_generation_is_deterministic(points, helpers_text, period):
    runs = [
        generate_candidates(
            points,
            fixtures(),
            _main(),
            _includes(helpers_text),
            populations=POPULATIONS,
            valuesets=[VALUESET],
            options=_options(period),
        )
        for _ in range(2)
    ]
    first, second = runs
    assert [c.to_dict() for c in first.candidates] == [c.to_dict() for c in second.candidates]
    assert first.coverage_after.to_dict() == second.coverage_after.to_dict()
    assert first.stats.to_dict() == second.stats.to_dict()


def test_bounds_are_respected(points, helpers_text, period):
    result = generate_candidates(
        points,
        fixtures(),
        _main(),
        _includes(helpers_text),
        populations=POPULATIONS,
        valuesets=[VALUESET],
        options=_options(period, max_per_gap=1, max_total=1),
    )
    assert result.stats.applied <= 1
    assert result.stats.attempts <= 60


def test_absence_branch_is_exercised_and_never_invented(points, helpers_text, period):
    """A patient with no observation exercises the *absence* branch of ``exists``;
    adding a qualifying event for them is not applicable, because there is no
    resource to clone and resources are never invented."""
    result = generate_candidates(
        points,
        fixtures(),
        _main(),
        _includes(helpers_text),
        populations=POPULATIONS,
        valuesets=[VALUESET],
        options=_options(period),
    )
    exists_dp = next(
        dp for dp in points.points if dp.definition == "HasMammo" and dp.kind == "exists"
    )
    by_patient = {o.patient_id: o for o in result.coverage_before.observations}
    assert by_patient["p1"].statuses[exists_dp.id] == cov.EXERCISED_TRUE
    assert by_patient["p2"].statuses[exists_dp.id] == cov.EXERCISED_FALSE
    assert not any(s == cov.EXERCISED_TRUE for s in by_patient["p2"].statuses.values())
    assert [c for c in result.candidates if c.seed_patient_id == "p2"] == []


def test_unknown_population_define_fails_fast(points, helpers_text, period):
    """Regression: a population naming a missing define used to be observed as
    None in silence; it is a misconfiguration and must raise."""
    with pytest.raises(ValueError, match="does not define: \\['No Such Define'\\]"):
        generate_candidates(
            points,
            fixtures(),
            _main(),
            _includes(helpers_text),
            populations={"Denominator": "No Such Define"},
            valuesets=[VALUESET],
            options=_options(period),
        )
