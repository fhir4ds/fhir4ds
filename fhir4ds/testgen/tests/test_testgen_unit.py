"""Unit tests: decision extraction, mutations, coverage matching, records."""

from __future__ import annotations

import copy
import datetime as dt
import random

import pytest

from fhir4ds.testgen import coverage as cov
from fhir4ds.testgen.coverage import (
    EVALUATED,
    EXERCISED,
    EXERCISED_FALSE,
    EXERCISED_TRUE,
    NOT_EVALUATED,
    UNSUPPORTED,
    compute,
    observe_patient,
)
from fhir4ds.testgen.decisionpoints import extract_decision_points
from fhir4ds.testgen.mutations import (
    MUTATION_NAMES,
    Edit,
    MutationContext,
    apply_edits,
    apply_mutation,
    inbound_references,
    pointer_get,
)
from fhir4ds.testgen.records import NEEDS_REVIEW, Candidate, candidate_id, edit_signature

from .conftest import CQL, fixtures, observation

# -- decision points ------------------------------------------------------


def test_extracts_exists_comparisons_and_connective_arms(points):
    kinds = {dp.kind for dp in points.points}
    assert {"exists", "comparison", "connective_arm"} <= kinds
    where = [dp for dp in points.points if dp.definition == "Mammo" and dp.kind == "comparison"]
    assert {dp.operator for dp in where} == {"=", "during"}
    assert all(dp.population is None for dp in where)
    assert {dp.population for dp in points.points if dp.definition == "HasMammo"} == {"HasMammo"}


def test_ids_are_stable_across_runs_and_encoding_free(points):
    again = extract_decision_points(
        CQL, library_name="TestGenDemo", populations={"HasMammo": "HasMammo"}
    )
    assert [dp.id for dp in again.points] == [dp.id for dp in points.points]
    assert all(dp.id.startswith("dp-") and len(dp.id) == 19 for dp in points.points)


def test_definition_types_are_collected_statically(points):
    assert points.definition_types["TestGenDemo::Mammo"] == ("Observation",)
    assert (
        "TestGenDemo::HasMammo" not in points.definition_types
    )  # exists over a define: no retrieve


def test_conditional_marker_needs_no_operator():
    """Regression: real libraries contain ``if`` expressions; the unsupported
    marker used to crash on the required ``operator`` argument."""
    source = CQL + 'define "Maybe": if "IsFinal" then true else false\n'
    points = extract_decision_points(source, library_name="TestGenDemo")
    markers = [dp for dp in points.points if dp.kind == "unsupported"]
    assert len(markers) == 1 and markers[0].supported is False and markers[0].operator is None


# -- mutations ------------------------------------------------------------


def _ctx(seed=7, **kwargs):
    fields = {
        "rng": random.Random(seed),
        "resource_type": "Observation",
        "element": "/effectiveDateTime",
        "period_start": dt.date(2025, 1, 1),
        "period_end": dt.date(2025, 12, 31),
        "code_pool": (
            ("http://loinc.org", "24777-6", "mammo"),
            ("http://loinc.org", "99999-9", "other"),
        ),
    }
    fields.update(kwargs)
    return MutationContext(**fields)


def test_every_catalogue_mutation_applies_blocks_or_declines():
    fx = fixtures()["p1"]
    fx["r1"] = {
        "resourceType": "DiagnosticReport",
        "id": "r1",
        "status": "final",
        "subject": {"reference": "Patient/p1"},
        "result": [{"reference": "Observation/o1"}],
    }
    fx["o2"] = observation("o2", "p1", status="preliminary")  # so both status flips apply
    expectations = {
        "observation_status_to_preliminary": "applied",
        "observation_status_to_final": "applied",
        "shift_across_period_start": "applied",
        "shift_across_period_end": "applied",
        "remove_optional_value": "applied",
        "delete_qualifying_event": "blocked",  # o1 is referenced by r1
        "add_qualifying_event": "applied",
        "change_coding": "applied",
        "add_exclusion_condition": "applied",
    }
    assert set(expectations) == set(MUTATION_NAMES)
    for name, expected in expectations.items():
        fixture = copy.deepcopy(fx)
        ctx = _ctx(
            element="/valueQuantity" if name == "remove_optional_value" else "/effectiveDateTime",
            template=(
                {"id": "hospice", "code": {"text": "Hospice care"}}
                if name == "add_exclusion_condition"
                else None
            ),
        )
        if name == "change_coding":
            ctx = _ctx(element="/code")
        if name == "delete_qualifying_event":
            ctx = _ctx(resource_id="o1")  # the referenced observation
        result = apply_mutation(name, fixture, ctx)
        assert result is not None, name
        if expected == "applied":
            assert result.applied, (name, result.blocked_reason)
            assert all(e.before != e.after for e in result.edits), name
        else:
            assert result.blocked_reason and "r1" in result.blocked_reason, name
            assert "o1" in fixture, "a blocked mutation must leave the fixture unchanged"


def test_mutations_are_seeded_and_never_touch_the_input_fixture():
    fx = fixtures()
    snapshot = copy.deepcopy(fx)
    outs = []
    for _ in range(2):
        clone = copy.deepcopy(fx)
        apply_mutation("add_qualifying_event", clone, _ctx())
        outs.append(clone)
    assert outs[0] == outs[1], "same seed, same candidate"
    assert fx == snapshot, "the caller's fixture must never be modified"


def test_added_event_lands_inside_the_period():
    clone = copy.deepcopy(fixtures()["p1"])
    result = apply_mutation("add_qualifying_event", clone, _ctx())
    assert result.edits[0].after["effectiveDateTime"] == "2025-01-01"
    assert result.edits[0].resource_id == "o1-tg1"


def test_shift_without_a_comparison_context_is_not_applicable():
    result = apply_mutation(
        "shift_across_period_start",
        copy.deepcopy(fixtures()),
        _ctx(period_start=None, period_end=None),
    )
    assert result is None


def test_unknown_mutation_name_is_a_typed_error():
    with pytest.raises(ValueError, match="unknown mutation"):
        apply_mutation("invent_clinical_facts", copy.deepcopy(fixtures()), _ctx())


def test_invalid_fixture_reverts_and_blocks():
    """The gate is the engine's structural ``validate_resource`` (it flags e.g. a
    resource without ``resourceType``); a fixture that fails it after the
    mutation is restored and the mutation is reported blocked."""
    clone = copy.deepcopy(fixtures()["p1"])
    clone["x9"] = {"id": "x9", "status": "final"}  # no resourceType: structurally invalid
    snapshot = copy.deepcopy(clone)
    result = apply_mutation("observation_status_to_preliminary", clone, _ctx())
    assert result is not None and result.blocked_reason
    assert "invalid after mutation" in result.blocked_reason and "x9" in result.blocked_reason
    assert clone == snapshot


def test_inbound_references_and_pointers():
    fx = fixtures()["p1"]
    fx["r1"] = {
        "resourceType": "DiagnosticReport",
        "id": "r1",
        "result": [{"reference": "Observation/o1"}],
    }
    assert inbound_references(fx, "o1") == ["r1"]
    assert inbound_references(fx, "p1") == ["e1", "o1"]
    assert pointer_get(fx["o1"], "/code/coding/0/code") == "24777-6"


def test_apply_edits_replays_a_recorded_mutation_exactly():
    seed = copy.deepcopy(fixtures()["p1"])
    clone = copy.deepcopy(seed)
    result = apply_mutation("observation_status_to_preliminary", clone, _ctx())
    replayed = copy.deepcopy(seed)
    apply_edits(replayed, tuple(result.edits))
    assert replayed == clone
    with pytest.raises(KeyError):
        apply_edits(replayed, (Edit("nope", "/status", None, "final"),))


# -- coverage -------------------------------------------------------------


def _leaf(operator, target=None, attribute=None, value=None, threshold=None):
    return {
        "target": target,
        "attribute": attribute,
        "value": value,
        "operator": operator,
        "threshold": threshold,
        "trace": [],
    }


def _by_definition(points, definition, kind=None):
    return [
        dp
        for dp in points.points
        if dp.definition == definition and (kind is None or dp.kind == kind)
    ]


def test_exists_over_a_define_matches_its_own_definition_leaf(points):
    definitions = [
        {"column": "HasMammo", "result": True, "evidence": [_leaf("exists", "Observation/o1")]}
    ]
    observation_ = observe_patient("p1", points, definitions)
    (exists_dp,) = _by_definition(points, "HasMammo", "exists")
    assert observation_.statuses[exists_dp.id] == EXERCISED_TRUE
    assert observation_.bases[exists_dp.id] == "evidence-leaf"


def test_scalar_comparison_leaf_is_decided_from_its_operands(points):
    definitions = [
        {
            "column": "IsFinal",
            "result": True,
            "evidence": [_leaf("=", None, "status", "final", "final")],
        }
    ]
    observation_ = observe_patient("p1", points, definitions)
    (dp,) = _by_definition(points, "IsFinal", "comparison")
    assert observation_.statuses[dp.id] == EXERCISED_TRUE
    definitions[0]["evidence"] = [_leaf("=", None, "status", "entered-in-error", "final")]
    assert observe_patient("p1", points, definitions).statuses[dp.id] == EXERCISED_FALSE


def test_where_clause_predicates_are_never_labelled_false(points):
    """Regression: a matched retrieve proves a row passed the where clause; it
    says nothing about each predicate's operands, so the outcome stays unknown."""
    definitions = [
        {"column": "HasMammo", "result": True, "evidence": [_leaf("exists", "Observation/o1")]}
    ]
    observation_ = observe_patient("p1", points, definitions)
    report = compute(points, [observation_])
    for dp in _by_definition(points, "Mammo", "comparison"):
        assert observation_.statuses[dp.id] == EXERCISED
        assert observation_.bases[dp.id] == "qualifying-row"
        assert report.per_point[dp.id]["status"] not in (EXERCISED_FALSE, EXERCISED_TRUE)
    (arm,) = _by_definition(points, "Mammo", "connective_arm")
    assert observation_.statuses[arm.id] == EXERCISED and observation_.bases[arm.id] == "structural"


def test_evaluated_is_not_exercised(points):
    definitions = [{"column": "InPeriod", "result": True, "evidence": []}]
    observation_ = observe_patient("p1", points, definitions)
    (dp,) = _by_definition(points, "InPeriod", "comparison")
    assert observation_.statuses[dp.id] == EVALUATED
    report = compute(points, [observation_]).to_dict()
    assert report["decision_points"][0]["status"] in (EVALUATED, NOT_EVALUATED)
    assert report["header"]["exercised"] == 0
    assert report["header"]["evidence_match_rate"] == 0.0


def test_unsupported_points_are_reported_not_counted():
    source = CQL + 'define "Maybe": if "IsFinal" then true else false\n'
    points = extract_decision_points(source, library_name="TestGenDemo")
    observation_ = observe_patient(
        "p1", points, [{"column": "Maybe", "result": True, "evidence": []}]
    )
    marker = next(dp for dp in points.points if dp.kind == "unsupported")
    assert observation_.statuses[marker.id] == UNSUPPORTED
    header = compute(points, [observation_]).to_dict()["header"]
    assert header["unsupported"] == 1 and header["supported"] == header["decision_points"] - 1


def test_header_reports_the_evidence_match_rate(points):
    definitions = [
        {"column": "HasMammo", "result": True, "evidence": [_leaf("exists", "Observation/o1")]},
        {
            "column": "IsFinal",
            "result": True,
            "evidence": [_leaf("=", None, "status", "final", "final")],
        },
    ]
    report = compute(points, [observe_patient("p1", points, definitions)]).to_dict()
    assert report["header"]["evidence_leaves"] == 2 and report["header"]["matched_leaves"] == 2
    assert report["header"]["evidence_match_rate"] == 1.0
    assert cov._leaf_outcome(">", "3", "2") == EXERCISED_TRUE
    assert cov._leaf_outcome("=", "a", "b") == EXERCISED_FALSE
    assert cov._leaf_outcome("during", "x", "y") == EXERCISED


# -- records --------------------------------------------------------------


def test_candidate_serialises_and_exports_only_population_expectations():
    edits = (Edit("o1", "/status", "final", "preliminary"),)
    candidate = Candidate(
        id=candidate_id("seed", "observation_status_to_preliminary", edits),
        seed_patient_id="p1",
        patient_id="p1-tg1",
        mutation="observation_status_to_preliminary",
        intended_decision_ids=("dp-1",),
        edits=edits,
        observed={"HasMammo": False},
        seed_observed={"HasMammo": True},
        intended_exercised=False,
    )
    data = candidate.to_dict()
    assert data["id"].startswith("cand-") and data["status"] == NEEDS_REVIEW
    assert data["population_changes"] == {"HasMammo": [True, False]}
    assert data["proposed_expected"] is None, "v0 never labels an expectation"
    assert candidate.verify_cases({"HasMammo": "HasMammo"}) == []
    assert candidate.population_changes == {"HasMammo": (True, False)}


def test_edit_signature_ignores_order_and_ids_are_content_derived():
    a = (Edit("o1", "/status", "final", "preliminary"), Edit("o2", "/status", "final", "final"))
    b = tuple(reversed(a))
    assert edit_signature(a) == edit_signature(b)
    assert edit_signature(a) != edit_signature((a[0],))
    assert candidate_id("s", "m", a) == candidate_id("s", "m", b)
    assert candidate_id("s", "m", a) != candidate_id("t", "m", a)
