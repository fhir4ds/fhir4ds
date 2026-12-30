"""Candidate relevance for a MISSING required field (FHIR4-191 tests T14-T19, T1a,
T21, T28 and the INV-11 / INV-13 pins).

Every expected value below is stated from the fixture's source (the CQL and
the hand-authored records), never read from an engine's output.
"""

from __future__ import annotations

import json

import duckdb
import pytest

import fhir4ds.workload as workload
from fhir4ds.workload import (
    CandidateBasis,
    CandidateRefusal,
    CandidateStatus,
    EvidenceCategory,
    Sufficiency,
    build_candidates,
    candidates_from_dict,
    run_baseline,
    run_replay,
)
from fhir4ds.workload.tests import _candidates_case as case

P1_OBS = {"initial_population": True, "denominator": True, "numerator": False}


def by_path(result, path: str):
    return [c for c in result.candidates if c.observed.element_path == path]


def proposed(result):
    return [c for c in result.candidates if c.status is CandidateStatus.PROPOSED]


# ---------------------------------------------------------------------------
# T14: the smoke workload names resource type, path, patient and proposes
# ---------------------------------------------------------------------------
def test_smoke_missing_status_names_resource_path_patient_and_proposes(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [
        case.patient("p1"), case.observation("o1"), case.patient("p2"),
        case.observation("o2", "p2", status="final"),
        case.patient("p3"), case.observation("o3", "p3", status="final"),  # satisfies: no absence
    ])
    result = case.candidates(db)
    statuses = [o for o in result.observed if o.element_path == "status"]
    assert [(o.resource_type, o.resource_id, o.patient_id, o.absent_as, o.absent_at) for o in statuses] == [
        ("Observation", "Observation/o1", "p1", "missing_key", "status"),
        ("Observation", "Observation/o1", "p1", "missing_key", "status"),  # the element requirement too
    ]
    assert all(o.category is EvidenceCategory.OBSERVED for o in result.observed)
    (candidate,) = proposed(result)
    observed = candidate.observed
    assert observed.resource_type == "Observation" and observed.element_path == "status"
    assert observed.patient_id == "p1"
    requirement = case.contract().requirement(observed.requirement_id)
    assert (requirement.kind.value, requirement.resource_type, requirement.element_path) == (
        "predicate", "Observation", "status")
    assert requirement.predicate.value.items[0].value == "final"  # the requirement the CQL states
    assert observed.patient_records_of_type == 1 and observed.records_satisfying_requirement == 0
    assert observed.records_present_not_satisfying == 0 and observed.membership is None
    assert candidate.category is EvidenceCategory.CANDIDATE and candidate.basis is CandidateBasis.ADDED_VALUE
    assert candidate.value == "final" and candidate.provenance.source == "literal"
    assert candidate.provenance.operator == "=" and candidate.provenance.admits == "exactly_this_value"
    assert candidate.sufficiency is Sufficiency.ALONE
    assert candidate.ops == ({"op": "add_field", "resource": "Observation/o1", "path": "status",
                              "value": "final"},)
    assert candidate.refusal is None and "witness" in candidate.detail
    for word in ("found", "recovered", "corrected", "should be", "caused"):
        assert word not in candidate.detail
    # the element requirement on the same path is observed and proposes nothing
    (element,) = [c for c in result.candidates if c.status is CandidateStatus.NOT_PROPOSED]
    assert element.refusal is CandidateRefusal.NO_EXPECTED_VALUE and element.ops == ()
    assert result.counts() == {"observed": {"absent_fields": 2, "patients": 1},
                               "candidate": {"proposed": 1, "not_proposed": 1}}
    assert result.to_dict()["counts"] == result.counts()


# ---------------------------------------------------------------------------
# T21 (candidates) + T28: the replay of a candidate
# ---------------------------------------------------------------------------
def replay(db, result, cql: str = case.SMOKE_CQL, populations=case.POPULATIONS, **extra):
    return run_replay(
        db, contract=case.contract(cql, populations), cql_text=cql, library_loader=None,
        populations=populations, findings=[], edits={}, candidates=result.candidates,
        candidates_identity=result.identity, **extra,
    )


def test_a_replayed_candidate_is_confirmed_only_as_predicted(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    result = case.candidates(db)
    (candidate,) = proposed(result)
    assert candidate.predicted == ()  # no baseline: nothing is predicted
    outcome = replay(db, result)
    item = outcome.to_dict()["impacts"][candidate.id]
    assert item["state"] == "replay_confirmed"
    assert item["before"] == {"Initial Population": True, "Numerator": False}
    assert item["after"] == {"Initial Population": True, "Numerator": True}
    assert item["edit_basis"] == "added_value" and item["source"] == "candidate"
    assert item["changed"] == [{"population": "Numerator", "before": False, "after": True}]
    # flags moved, but the candidate predicted nothing: not "as predicted"
    assert item["confirmation"] == "flags_changed_not_as_predicted"
    assert outcome.to_dict()["confirmed"] == []
    assert outcome.measure_impacts()[candidate.id] == {
        "state": "replay_confirmed", "before": {"Initial Population": True, "Numerator": False},
        "after": {"Initial Population": True, "Numerator": True}}
    # with a baseline the candidate predicts the flag that is False, and is confirmed
    baseline = run_baseline(db, contract=case.contract(), cql_text=case.SMOKE_CQL, library_loader=None,
                            populations=case.POPULATIONS)
    with_baseline = case.candidates(db, baseline=baseline.to_dict())
    (candidate,) = proposed(with_baseline)
    assert candidate.predicted == ("Numerator",)
    assert candidate.observed.membership == {"Initial Population": True, "Numerator": False}
    outcome = replay(db, with_baseline)
    item = outcome.to_dict()["impacts"][candidate.id]
    assert item["confirmation"] == "confirmed" and item["category"] == "confirmed"
    assert item["sufficiency"] == "alone"
    assert outcome.to_dict()["confirmed"] == [candidate.id]
    # the not_proposed candidate gets the no-edit answer and confirms nothing
    (element,) = [c for c in with_baseline.candidates if c.status is CandidateStatus.NOT_PROPOSED]
    assert outcome.to_dict()["impacts"][element.id]["state"] == "potential"
    assert outcome.to_dict()["impacts"][element.id]["confirmation"] == "not_applied"
    counts = outcome.to_dict()["counts"]
    assert counts == {"observed": {"findings_or_candidates": 0},
                      "candidate": {"proposed": 1, "not_proposed": 1},
                      "confirmed": {"as_predicted": 1, "no_change": 0, "undetermined": 0}}


def test_one_add_that_cannot_satisfy_the_requirement_is_not_confirmable(tmp_path):
    """Sufficiency says the add is not known to be enough; when nothing moves
    the replay answers ``not_confirmable_by_this_operation``, never confirmed."""
    cql = case.library('exists ([Observation] O where O.status = \'final\' and O.valueQuantity.value > 5)')
    db = case.snapshot(tmp_path / "s.duckdb", [
        case.patient("p1"), case.observation("o1", valueQuantity={"value": 3})])
    result = case.candidates(db, cql)
    (candidate,) = proposed(result)
    assert candidate.sufficiency is Sufficiency.UNKNOWN  # the quantity predicate is partial
    outcome = replay(db, result, cql)
    item = outcome.to_dict()["impacts"][candidate.id]
    assert item["state"] == "no_change"
    assert item["confirmation"] == "not_confirmable_by_this_operation"
    assert outcome.to_dict()["confirmed"] == [] and outcome.to_dict()["counts"]["confirmed"]["no_change"] == 1
    assert outcome.measure_impacts()[candidate.id] == {
        "state": "no_change", "before": {"Initial Population": True, "Numerator": False},
        "after": {"Initial Population": True, "Numerator": False}}


def test_a_refused_add_field_on_a_candidate_is_undetermined_with_the_reason(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1", status=None)])
    result = case.candidates(db)
    (candidate,) = proposed(result)
    assert candidate.observed.absent_as == "json_null"  # T28: the key is there
    assert candidate.ops[0]["op"] == "set_field" and candidate.basis is CandidateBasis.ADDED_VALUE
    outcome = replay(db, result)
    item = outcome.to_dict()["impacts"][candidate.id]
    assert item["state"] == "replay_confirmed" and item["edit_basis"] == "replaced_value"
    assert item["confirmation"] == "flags_changed_not_as_predicted"
    # an add_field on a key that IS there is refused, with the reason
    tampered = json.loads(json.dumps(candidate.to_dict()))
    tampered["ops"] = [{"op": "add_field", "resource": "Observation/o1", "path": "status", "value": "final"}]
    outcome = replay(db, result.__class__(result.identity, result.observed, (
        workload.MissingFieldCandidate.from_dict(tampered),)))
    item = outcome.to_dict()["impacts"][candidate.id]
    assert item["state"] == "undetermined" and item["confirmation"] == "not_applied"
    assert "is present on Observation/o1; use set_field to replace it" in item["error"]


# ---------------------------------------------------------------------------
# T16 / T17: what yields nothing
# ---------------------------------------------------------------------------
def test_partial_and_unevaluable_requirements_yield_nothing(tmp_path):
    cql = case.library(
        'exists ([Observation] O where O.status != \'final\' and O.valueInteger > 3 '
        'and not (O.status in "Panel") and O.effective during "Measurement Period")',
        declarations='valueset "Panel": \'http://x/panel\'\n',
    ) + 'define "Measurement Period": Interval[@2024-01-01, @2024-12-31]\n'
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")],
                       valuesets=[("http://x/panel", "http://sn", "x", None)])
    result = case.candidates(db, cql)
    observed_ids = {o.requirement_id for o in result.observed}
    contract = case.contract(cql)
    for requirement in contract.requirements:
        if requirement.element_path is None or requirement.resource_type != "Observation":
            continue
        if requirement.status.value == "partial":
            assert requirement.id not in observed_ids, requirement.element_path  # a temporal, a negated
        elif requirement.kind.value == "terminology":
            continue  # observed through nothing: a terminology requirement names no absence
        else:
            assert requirement.id in observed_ids, (requirement.kind.value, requirement.element_path)
    # an element path of a partial predicate is observed but proposes nothing
    assert all(c.status is CandidateStatus.NOT_PROPOSED for c in result.candidates)
    refusals = {(c.observed.element_path, c.refusal) for c in result.candidates}
    assert ("status", CandidateRefusal.NO_WITNESS_VALUE) in refusals       # ``!=``
    assert ("valueInteger", CandidateRefusal.NO_WITNESS_VALUE) in refusals  # ``>``
    assert ("effectivePeriod", CandidateRefusal.NO_EXPECTED_VALUE) in refusals
    assert proposed(result) == []


def test_a_patient_with_no_record_of_the_type_or_with_a_satisfying_record_gets_no_candidate(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [
        case.patient("p1"),  # no Observation at all: add_resource's territory
        case.patient("p2"), case.observation("o2", "p2", status="final"),  # a satisfying record
        case.patient("p3"), case.observation("o3a", "p3"), case.observation("o3b", "p3", status="final"),
    ])
    result = case.candidates(db)
    assert result.observed == () and result.candidates == ()
    assert result.counts() == {"observed": {"absent_fields": 0, "patients": 0},
                               "candidate": {"proposed": 0, "not_proposed": 0}}
    # p3's second record: one satisfying record is enough for the requirement not to fail
    db = case.snapshot(tmp_path / "t.duckdb", [
        case.patient("p3"), case.observation("o3a", "p3", status=None), case.patient("p4"),
        case.observation("o4", "p4", status="bogus"),
    ])
    result = case.candidates(db)
    assert {(o.resource_id, o.absent_as) for o in result.observed} == {("Observation/o3a", "json_null")}
    # p4's record HOLDS a wrong status: present, so not an absence (the existing-but-invalid case)
    # a record without a patient (no context) is never a candidate
    db = case.snapshot(tmp_path / "u.duckdb", [case.patient("p1"), ("o9", "Observation",
                                                                    {"resourceType": "Observation", "id": "o9"}, None)])
    assert case.candidates(db).observed == ()


# ---------------------------------------------------------------------------
# T18: every value source
# ---------------------------------------------------------------------------
TYPES_CQL = case.library(
    'exists ([Observation] O where O.valueInteger = 3 and O.valueDecimal = 1.5 '
    'and O.valueDateTime = @2024-01-01T10:00 and O.valueTime = @T12:00:00.000 and O.valueDate = @2024-02-29 '
    'and O.valueBoolean = true)')


def test_each_scalar_value_source(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    result = case.candidates(db, TYPES_CQL)
    values = {c.observed.element_path: (c.value, c.provenance.source) for c in proposed(result)}
    assert values == {
        "valueInteger": (3, "literal"), "valueDecimal": (1.5, "literal"),
        "valueDateTime": ("2024-01-01T10:00", "literal"), "valueTime": ("12:00:00.000", "literal"),
        "valueDate": ("2024-02-29", "literal"), "valueBoolean": (True, "literal"),
    }
    assert all(c.sufficiency is Sufficiency.WITH_OTHER_ABSENT_FIELDS for c in proposed(result))
    # each candidate carries the ops of every absent sibling whose value is derivable: merged, deduplicated
    for c in proposed(result):
        assert {(op["resource"], op["path"]) for op in c.ops} == {
            ("Observation/o1", path) for path in values}
        assert len(c.ops) == 6
    # a record with every sibling present holds no absence: nothing is observed
    db = case.snapshot(tmp_path / "b.duckdb", [case.patient("p1"), case.observation(
        "o1", valueInteger=4, valueDecimal=1.5, valueDateTime="2024-01-01T10:00", valueTime="12:00:00.000",
        valueDate="2024-02-29", valueBoolean=False)])
    assert case.candidates(db, TYPES_CQL).observed == ()
    # a decimal the parser keeps at the implementation's 8 fractional digits is carried: proposed
    (decimal,) = proposed(case.candidates(
        case.snapshot(tmp_path / "d.duckdb", [case.patient("p1"), case.observation("o1")]),
        case.library('exists ([Observation] O where O.valueDecimal = 0.333333333)')))
    assert decimal.value == 0.33333333 and decimal.sufficiency is Sufficiency.ALONE


CODE_CQL = case.library(
    'exists ([Observation] O where O.category ~ "Final") and '
    'exists ([Encounter] E where E.class ~ "Final")',
    declarations="codesystem \"SN\": 'http://sn'\ncode \"Final\": 'final' from \"SN\" display 'Final'\n")


def test_a_named_code_becomes_a_coding_or_a_codeable_concept(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [
        case.patient("p1"), case.observation("o1"), case.encounter("e1")])
    result = case.candidates(db, CODE_CQL)
    values = {c.observed.element_path: c.value for c in proposed(result)}
    assert values == {
        "category": {"coding": [{"code": "final", "system": "http://sn", "display": "Final"}]},
        "class": {"code": "final", "system": "http://sn", "display": "Final"},
    }
    (concept,) = [c for c in proposed(result) if c.observed.element_path == "category"]
    assert concept.ops == ({"op": "add_field", "resource": "Observation/o1", "path": "category",
                            "value": values["category"]},)
    assert concept.provenance.source == "named_code" and concept.provenance.admits == "exactly_this_value"
    assert concept.provenance.name == "Final" and concept.provenance.library == "S"
    (coding,) = [c for c in proposed(result) if c.observed.element_path == "class"]
    assert coding.ops[0]["path"] == "class" and coding.observed.resource_type == "Encounter"


VS_CQL = case.library('exists ([Observation] O where O.status in "Final Status")',
                      declarations="valueset \"Final Status\": 'http://x/final'\n")


def predicates(result, cql: str):
    """The candidates whose requirement is a predicate (an element requirement
    on the same path proposes nothing and is not what these tests read)."""
    contract = case.contract(cql)
    return [c for c in result.candidates
            if contract.requirement(c.observed.requirement_id).predicate is not None]


@pytest.mark.parametrize("rows", [
    [("http://x/final", "http://sn-b", "A", None), ("http://x/final", "http://sn-a", "Z", "zeta"),
     ("http://x/final", "http://sn-a", "A", "alpha")],
    [("http://x/final", "http://sn-a", "A", "alpha"), ("http://x/final", "http://sn-a", "Z", "zeta"),
     ("http://x/final", "http://sn-b", "A", None)],
])
def test_a_valueset_witness_is_the_sorted_first_member_whatever_the_file_order(tmp_path, rows):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")], valuesets=rows)
    (candidate,) = predicates(case.candidates(db, VS_CQL), VS_CQL)
    assert candidate.status is CandidateStatus.PROPOSED
    assert candidate.value == "A"  # a `code` field takes the member's code
    assert candidate.provenance.source == "valueset_expansion"
    assert candidate.provenance.admits == "any_member_of_value_set"
    assert candidate.provenance.url == "http://x/final"
    assert candidate.provenance.selected_index == 0 and candidate.provenance.expansion_size == 3


def test_an_empty_or_unloaded_valueset_proposes_nothing(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    result = case.candidates(db, VS_CQL)
    (candidate,) = predicates(result, VS_CQL)
    assert candidate.status is CandidateStatus.NOT_PROPOSED
    assert candidate.refusal is CandidateRefusal.VALUESET_NOT_LOADED and candidate.value is None
    assert "http://x/final" in candidate.detail and candidate.ops == ()
    assert "http://x/final" not in result.identity.terminology  # nothing was loaded for it
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"resourceType": "ValueSet", "id": "final", "url": "http://x/final",
                                 "expansion": {}}))
    result = case.candidates(db, VS_CQL, value_set_paths=[empty])  # loaded through the file: measured empty
    (candidate,) = predicates(result, VS_CQL)
    assert candidate.refusal is CandidateRefusal.VALUESET_EXPANSION_EMPTY and candidate.ops == ()
    assert "http://x/final" in result.identity.terminology  # loaded, and empty: its emptiness is measured
    # a name its own library does not declare is a partial requirement (never
    # searched in another library): nothing is observed for it at all
    other = case.library('exists ([Observation] O where O.status in "Nope")',
                         declarations="valueset \"Other\": 'http://x/other'\n")
    assert predicates(case.candidates(db, other), other) == []


# ---------------------------------------------------------------------------
# T19: the sufficiency matrix and T1a: determinism
# ---------------------------------------------------------------------------
def test_two_runs_are_byte_identical(tmp_path):
    rows = [case.patient("p1"), case.observation("o1"), case.patient("p2"), case.observation("o2", "p2"),
            case.encounter("e1"), case.encounter("e2", "p2", status="planned")]
    first = case.candidates(case.snapshot(tmp_path / "a.duckdb", rows), CODE_CQL)
    second = case.candidates(case.snapshot(tmp_path / "b.duckdb", list(reversed(rows))), CODE_CQL)
    assert first.to_json() != "{}"
    assert first.to_dict()["observed"] == second.to_dict()["observed"]
    assert first.to_dict()["candidates"] == second.to_dict()["candidates"]
    assert [c.id for c in first.candidates] == [c.id for c in second.candidates]
    # round trip
    again = candidates_from_dict(json.loads(first.to_json()))
    assert again.to_dict() == first.to_dict()
    assert again.candidate(first.candidates[0].id) == first.candidates[0]


def test_sufficiency_matrix(tmp_path):
    cql = case.library('exists ([Observation] O where O.status = \'final\' and O.valueBoolean = true '
                       'and O.valueQuantity.value > 5)')
    alone = case.library('exists ([Observation] O where O.status = \'final\')')
    # alone: nothing else on the path
    (c,) = proposed(case.candidates(case.snapshot(tmp_path / "a.duckdb", [
        case.patient("p1"), case.observation("o1")]), alone))
    assert c.sufficiency is Sufficiency.ALONE and len(c.ops) == 1
    # with_other_absent_fields: both absent, both derivable: one candidate each, merged ops
    result = case.candidates(case.snapshot(tmp_path / "b.duckdb", [
        case.patient("p1"), case.observation("o1")]), cql)
    status = next(c for c in proposed(result) if c.observed.element_path == "status")
    boolean = next(c for c in proposed(result) if c.observed.element_path == "valueBoolean")
    assert {status.sufficiency, boolean.sufficiency} == {Sufficiency.WITH_OTHER_ABSENT_FIELDS}
    assert boolean.observed.requirement_id in status.siblings.absent
    assert status.observed.requirement_id in boolean.siblings.absent
    assert [op["path"] for op in status.ops] == ["status", "valueBoolean"]
    assert [op["path"] for op in boolean.ops] == ["valueBoolean", "status"]  # own op first
    assert status.siblings.unresolved == ()  # the element requirements share the supplied paths
    # blocked_by_present_values: the sibling is present and wrong
    result = case.candidates(case.snapshot(tmp_path / "c.duckdb", [
        case.patient("p1"), case.observation("o1", valueBoolean=False)]), cql)
    (c,) = proposed(result)
    assert c.sufficiency is Sufficiency.BLOCKED_BY_PRESENT_VALUES
    assert c.siblings.present_not_satisfying and c.ops[0]["path"] == "status"
    # unknown: the sibling is partial and its path present
    result = case.candidates(case.snapshot(tmp_path / "d.duckdb", [
        case.patient("p1"), case.observation("o1", valueBoolean=True, valueQuantity={"value": 3})]), cql)
    (c,) = proposed(result)
    assert c.sufficiency is Sufficiency.UNKNOWN and c.siblings.unevaluated
    assert [op["path"] for op in c.ops] == ["status"]  # the sibling is present: nothing is merged


def locate(resource: dict, path: str):
    from fhir4ds.workload.candidates import locate_absence

    return locate_absence(resource, path)


def test_a_parent_that_is_absent_or_a_repeated_element_with_several_items_is_refused():
    """``locate_absence`` reads the record as it is written. Through CQL a path
    inside a backbone element is ``partial`` today (nothing is observed), so
    the walk is pinned on the record JSON itself."""
    from fhir4ds.workload.candidates import _Named

    parent = locate({"id": "e1"}, "hospitalization.dischargeDisposition")
    assert isinstance(parent, _Named) and parent.refusal is CandidateRefusal.PARENT_ABSENT
    deeper = locate({"id": "e1", "hospitalization": {"id": "h"}}, "hospitalization.dischargeDisposition")
    assert (deeper.absent_as, deeper.absent_at, deeper.field_path) == (
        "missing_key", "hospitalization.dischargeDisposition", "hospitalization.dischargeDisposition")
    null_parent = locate({"hospitalization": None}, "hospitalization.dischargeDisposition")
    assert isinstance(null_parent, _Named) and null_parent.refusal is CandidateRefusal.PARENT_ABSENT
    empty_parent = locate({"hospitalization": []}, "hospitalization.dischargeDisposition")
    assert isinstance(empty_parent, _Named) and empty_parent.refusal is CandidateRefusal.PARENT_ABSENT
    # a repeated level with several items: none is "the" one; with one, the field is named
    several = locate({"category": [{"text": "a"}, {"text": "b"}]}, "category.code")
    assert isinstance(several, _Named) and several.refusal is CandidateRefusal.AMBIGUOUS_ELEMENT
    one = locate({"name": [{"family": "x"}]}, "name.given")
    assert (one.absent_as, one.field_path) == ("missing_key", "name.0.given")
    one_null = locate({"name": [{"given": None}]}, "name.given")
    assert (one_null.absent_as, one_null.field_path) == ("json_null", "name.0.given")
    # the last level itself, repeated
    assert (locate({"o": 1}, "status").absent_as, locate({"o": 1}, "status").field_path) == (
        "missing_key", "status")
    assert locate({"status": None}, "status").absent_as == "json_null"
    assert locate({"status": ""}, "status").absent_as == "empty_value"
    empty_array = locate({"category": []}, "category")
    assert empty_array.absent_as == "empty_value" and empty_array.field_path is None
    holds = locate({"category": [{"text": "a"}]}, "category")
    assert isinstance(holds, _Named) and holds.refusal is CandidateRefusal.REPEATED_ELEMENT


def test_a_repeated_element_in_cql(tmp_path):
    category = case.library('exists ([Observation] O where O.category ~ "Final")',
                            declarations='codesystem "SN": \'http://sn\'\ncode "Final": \'final\' from "SN"\n')
    db = case.snapshot(tmp_path / "x.duckdb", [case.patient("p1"), case.observation("o1")])
    (c,) = proposed(case.candidates(db, category))
    assert c.ops[0]["op"] == "add_field" and c.ops[0]["path"] == "category"
    assert c.value == {"coding": [{"code": "final", "system": "http://sn"}]}
    db = case.snapshot(tmp_path / "v.duckdb", [case.patient("p1"), case.observation("o1", category=[])])
    (c,) = predicates(case.candidates(db, category), category)
    assert c.observed.absent_as == "empty_value" and c.refusal is CandidateRefusal.REPEATED_ELEMENT
    # a category that is there with a value the requirement does not accept is
    # PRESENT: the existing-but-invalid case, not an absence, with one item or several
    for items in ([{"text": "a"}], [{"text": "a"}, {"text": "b"}]):
        db = case.snapshot(tmp_path / f"w{len(items)}.duckdb", [
            case.patient("p1"), case.observation("o1", category=items)])
        assert case.candidates(db, category).observed == ()
    # a path inside a backbone element is partial today: nothing is observed for it
    inside = case.library('exists ([Encounter] E where E.hospitalization.dischargeDisposition ~ "Final")',
                          declarations='codesystem "SN": \'http://sn\'\ncode "Final": \'final\' from "SN"\n')
    contract = case.contract(inside)
    assert all(r.status.value == "partial" for r in contract.requirements
               if r.element_path and r.resource_type == "Encounter"
               and r.kind.value != "terminology")  # a path inside a backbone element
    assert case.candidates(case.snapshot(tmp_path / "z.duckdb", [
        case.patient("p1"), case.encounter("e1")]), inside).observed == ()


def test_an_unsupported_or_unknown_field_type_proposes_nothing(tmp_path):
    cql = case.library('exists ([Encounter] E where E.period ~ "Final")',
                       declarations="codesystem \"SN\": 'http://sn'\ncode \"Final\": 'final' from \"SN\"\n")
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.encounter("e1")])
    result = case.candidates(db, cql)
    assert all(c.status is CandidateStatus.NOT_PROPOSED for c in result.candidates)  # partial: no witness
    assert result.observed and all(o.absent_at == "period" for o in result.observed)  # the element is seen
    # an element requirement on a path whose type the registry cannot give (inside a datatype)
    cql = case.library('exists ([Encounter] E where E.hospitalization.dischargeDisposition.coding ~ "Final")')
    result = case.candidates(case.snapshot(tmp_path / "u.duckdb", [
        case.patient("p1"), case.encounter("e1")]), cql)
    assert proposed(result) == []


def test_a_predicate_value_that_does_not_fit_the_field_is_a_type_mismatch(tmp_path):
    """A Boolean literal for a ``code`` field: the value is checked against the
    field's FHIR type before anything is proposed (workload INV-12). The CQL
    the extractor evaluates today never produces the pair, so the requirement is
    built by hand: the Boolean predicate requirement, moved onto ``status``."""
    import dataclasses

    from fhir4ds.workload.assess import record_evidence
    from fhir4ds.workload.candidates import propose_missing_fields
    from fhir4ds.workload.contract import RequirementStatus

    contract = case.contract(TYPES_CQL)
    boolean = next(r for r in contract.requirements
                   if r.element_path == "valueBoolean" and r.predicate is not None)
    moved = dataclasses.replace(boolean, element_path="status")
    contract = dataclasses.replace(
        contract, requirements=tuple(moved if r is boolean else r for r in contract.requirements))
    assert moved.status is RequirementStatus.SUPPORTED and moved.predicate.value.items[0].value is True
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    with duckdb.connect(str(db), read_only=True) as connection:
        evidence = record_evidence(contract, connection)
    observed = workload.observe_absent_fields(
        contract, evidence, matching_patients={}, patients_of_type={("Observation", "p1"): 1})
    (item,) = [o for o in observed if o.requirement_id == moved.id]
    assert item.element_path == "status" and item.absent_as == "missing_key"
    (candidate,) = propose_missing_fields(contract, (item,), evidence)
    assert candidate.status is CandidateStatus.NOT_PROPOSED
    assert candidate.refusal is CandidateRefusal.VALUE_TYPE_MISMATCH
    assert candidate.value is None and candidate.ops == ()
    assert "Observation.status" in candidate.detail


def test_a_baseline_of_another_snapshot_or_a_missing_identity_is_refused_by_name(tmp_path):


    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    baseline = run_baseline(db, contract=case.contract(), cql_text=case.SMOKE_CQL, library_loader=None,
                            populations=case.POPULATIONS).to_dict()
    other = case.snapshot(tmp_path / "t.duckdb", [case.patient("p1"), case.observation("o1", status="x")])
    with pytest.raises(workload.IdentityError, match="snapshot"):
        case.candidates(other, baseline=baseline)
    with duckdb.connect() as connection, pytest.raises(workload.IdentityError, match="snapshot_identity"):
        build_candidates(case.contract(), connection, snapshot_identity=None)
    with duckdb.connect() as connection, pytest.raises(workload.IdentityError, match="snapshot"):
        build_candidates(case.contract(), connection, snapshot_identity="")


def test_a_same_path_sibling_is_satisfied_only_if_the_proposed_value_satisfies_it(tmp_path):
    """FHIR4-191 review CR-03. ``status = 'final' and status = 'amended'`` with the
    status absent: neither candidate alone can satisfy the requirement. Each
    must READ the other (not presume it satisfied), say so in its sufficiency,
    and the replay must answer not_confirmable rather than not_confirmed."""
    cql = case.library('exists ([Observation] O where O.status = \'final\' and O.status = \'amended\')')
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    document = case.candidates(db, cql)
    candidates = predicates(document, cql)
    assert len(candidates) == 2 and all(c.status is CandidateStatus.PROPOSED for c in candidates)
    assert {c.value for c in candidates} == {"final", "amended"}
    contract = case.contract(cql)
    for candidate in candidates:
        assert candidate.sufficiency is Sufficiency.BLOCKED_BY_PRESENT_VALUES, candidate.siblings
        other = next(c for c in candidates if c is not candidate)
        assert candidate.siblings.present_not_satisfying == (other.observed.requirement_id,)
        assert other.observed.requirement_id not in candidate.siblings.satisfied
        # the element requirement on the same path IS satisfied by any added value
        element = [r for r in contract.requirements if r.element_path == "status"
                   and r.predicate is None]
        assert element and all(r.id in candidate.siblings.satisfied for r in element)
    # the agreeing form: both requirements ask for the same value, so each is alone
    agreeing = case.library(
        'exists ([Observation] O where O.status = \'final\' and O.status in {\'final\', \'x\'})')
    document = case.candidates(case.snapshot(tmp_path / "a.duckdb", [
        case.patient("p1"), case.observation("o1")]), agreeing)
    agreeing_candidates = predicates(document, agreeing)
    assert len(agreeing_candidates) == 2
    for candidate in agreeing_candidates:
        assert candidate.sufficiency is Sufficiency.ALONE and candidate.siblings.present_not_satisfying == ()
    # a list the value is NOT a member of: not satisfied
    listed = case.library('exists ([Observation] O where O.status = \'final\' and O.status in {\'a\', \'b\'})')
    document = case.candidates(case.snapshot(tmp_path / "l.duckdb", [
        case.patient("p1"), case.observation("o1")]), listed)
    (final,) = [c for c in predicates(document, listed) if c.value == "final"]
    assert final.sufficiency is Sufficiency.BLOCKED_BY_PRESENT_VALUES
    # the replay: nothing moves, and the answer is "not confirmable", not "no change"
    with_baseline = case.candidates(db, cql, baseline=run_baseline(
        db, contract=contract, cql_text=cql, library_loader=None,
        populations=case.POPULATIONS).to_dict())
    outcome = replay(db, with_baseline, cql)
    items = [outcome.to_dict()["impacts"][c.id] for c in candidates]
    assert all(i["state"] == "no_change" for i in items)
    assert all(i["confirmation"] == "not_confirmable_by_this_operation" for i in items)
    assert outcome.to_dict()["counts"]["confirmed"]["no_change"] == 2
    assert outcome.to_dict()["confirmed"] == []
    # the agreeing form replays confirmed as predicted (with a baseline: each predicted the numerator)
    db = case.snapshot(tmp_path / "a2.duckdb", [case.patient("p1"), case.observation("o1")])
    with_baseline = case.candidates(db, agreeing, baseline=run_baseline(
        db, contract=case.contract(agreeing), cql_text=agreeing, library_loader=None,
        populations=case.POPULATIONS).to_dict())
    outcome = replay(db, with_baseline, agreeing)
    items = [outcome.to_dict()["impacts"][c.id] for c in agreeing_candidates]
    assert all(i["confirmation"] == "confirmed" and i["after"]["Numerator"] is True for i in items)


def test_an_absence_whose_record_the_evidence_lacks_is_an_error_not_a_candidate(tmp_path):
    """FHIR4-191 review CR-07: the typed refusal must say what the text says. A
    record the evidence does not hold is an inconsistent call, never a
    `parent_absent` proposal."""
    observed = case.candidates(case.snapshot(tmp_path / "s.duckdb", [
        case.patient("p1"), case.observation("o1")])).observed
    with pytest.raises(ValueError, match="the evidence holds no record 'Observation/o1'"):
        workload.propose_missing_fields(case.contract(), observed, {})
