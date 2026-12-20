"""PR119-R03: the assessment reads the elements a path actually holds.

One path traversal answers every shape FHIR data takes at each level (an
array or a single value), codings come from a ``CodeableConcept`` and from a
direct ``Coding``, and a reference path may be repeated. Each case is a
synthetic row set and the count a careful reader would give by hand.
"""

from __future__ import annotations

import typing as _t

import pytest

from fhir4ds.workload import (
    RequirementKind,
    TerminologyInfo,
    TerminologyKind,
    assess_workload,
)
from fhir4ds.workload.assess import AssessmentStatus

from .test_assess_workload import connect, contract, requirement


def obs(rid: str, patient: str | None, **resource: _t.Any) -> tuple[str, str, dict, str | None]:
    return rid, "Observation", {"resourceType": "Observation", "id": rid, **resource}, patient


def enc(rid: str, patient: str | None, **resource: _t.Any) -> tuple[str, str, dict, str | None]:
    return rid, "Encounter", {"resourceType": "Encounter", "id": rid, **resource}, patient


def one(rows: list[tuple[str, str, dict, str | None]], **fields: _t.Any) -> _t.Any:
    """Assess ONE requirement against ``rows`` and answer its row."""
    return assess_workload(contract(requirement(fields.pop("kind"), fields.pop("resource_type"), **fields)),
                           connect(rows)).requirements[0]


def code(code: str, system: str | None = "http://s") -> TerminologyInfo:
    return TerminologyInfo(TerminologyKind.CODE, code, None, None, code, system)


# --- elements -----------------------------------------------------------------
CASES: dict[str, tuple[dict, str, int]] = {
    # (resource, element path, records populated)
    "reviewer: component array, code and coding objects, code array": (
        {"component": [{"code": {"coding": [{"system": "http://s", "code": "C"}]}}]},
        "component.code.coding.code", 1),
    "object then array": ({"name": [{"given": ["A", "B"], "family": "Smith"}]}, "name.given", 1),
    "array at two levels": (
        {"component": [{"code": {"coding": [{"code": "C"}]}}, {"code": {"coding": [{"code": "D"}]}}]},
        "component.code.coding.code", 1),
    "single object where FHIR says array": (
        {"component": {"code": {"coding": {"system": "http://s", "code": "C"}}}}, "component.code.coding.code", 1),
    "multi-valued primitive array": ({"name": [{"given": ["A", "B"]}]}, "name.given", 1),
    "a missing sibling path is not populated": (
        {"component": [{"code": {"coding": [{"code": "C"}]}}]}, "component.valueQuantity.value", 0),
    "missing intermediate level": ({"status": "final"}, "component.code.coding.code", 0),
    "empty array": ({"component": []}, "component.code", 0),
    "explicit null value": ({"valueString": None}, "valueString", 0),
    "explicit null inside an array": ({"name": [{"family": None}, {"family": "Doe"}]}, "name.family", 1),
    "null array element": ({"name": [None, {"family": "Doe"}]}, "name.family", 1),
    "empty object": ({"valueQuantity": {}}, "valueQuantity.value", 0),
    "choice path is one concrete path": ({"valueQuantity": {"value": 5, "unit": "mg"}}, "valueQuantity.value", 1),
    "the other choice arm is not": ({"valueQuantity": {"value": 5}}, "valueString", 0),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_element_paths_over_mixed_array_and_object_levels(name: str):
    resource, path, expected = CASES[name]
    row = one([obs("o1", "p1", **resource)], kind=RequirementKind.ELEMENT, resource_type="Observation",
              element_path=path)
    assert row.status is AssessmentStatus.ASSESSED
    assert (row.matching_records, row.distinct_patients) == (expected, expected), name


def test_element_counts_every_record_and_patient_once():
    rows = [obs("o1", "p1", component=[{"code": {"coding": [{"code": "C"}]}}]),
            obs("o2", "p1", component=[{"code": {"coding": [{"code": "C"}]}}, {"code": {}}]),
            obs("o3", "p2", status="final"), obs("o4", "p3", component=[])]
    row = one(rows, kind=RequirementKind.ELEMENT, resource_type="Observation",
              element_path="component.code.coding.code")
    assert (row.assessed_records, row.matching_records, row.distinct_patients, row.matching_patients) == (
        4, 2, 1, ("p1",))


# --- codings ------------------------------------------------------------------
def test_a_direct_coding_element_is_a_coding():
    rows = [enc("e1", "p1", **{"class": {"system": "http://s", "code": "IMP"}}),
            enc("e2", "p1", **{"class": {"system": "http://s", "code": "AMB"}}),
            enc("e3", "p2")]
    term = requirement(RequirementKind.TERMINOLOGY, "Encounter", element_path="class", terminology=code("IMP"))
    row = assess_workload(contract(term), connect(rows)).requirements[0]
    assert (row.status, row.matching_records, row.matching_patients) == (AssessmentStatus.ASSESSED, 1, ("p1",))


def test_codings_from_several_codeable_concepts_and_a_single_coding_object():
    rows = [
        enc("e1", "p1", type=[{"coding": [{"code": "A"}]}, {"coding": [{"code": "B"}, {"code": "C"}]}]),
        enc("e2", "p2", type=[{"coding": {"code": "C"}}]),          # coding as one object
        enc("e3", "p3", type=[{"text": "no coding"}, {"coding": []}]),
        enc("e4", "p4", type={"coding": [{"code": "C"}]}),            # type as one object
        enc("e5", "p5"),
    ]
    for path in ("type", "type.coding"):
        row = one(rows, kind=RequirementKind.TERMINOLOGY, resource_type="Encounter", element_path=path,
                  terminology=code("C", system=None))
        assert (row.matching_records, row.matching_patients) == (3, ("p1", "p2", "p4")), path
    element = one(rows, kind=RequirementKind.ELEMENT, resource_type="Encounter", element_path="type.coding.code")
    assert (element.matching_records, element.matching_patients) == (3, ("p1", "p2", "p4")), (
        "e1 A,B,C; e2 C; e4 C")


def test_a_coding_without_a_code_never_matches():
    rows = [enc("e1", "p1", **{"class": {"system": "http://s"}})]
    row = one(rows, kind=RequirementKind.TERMINOLOGY, resource_type="Encounter", element_path="class",
              terminology=code("IMP", system=None))
    assert (row.status, row.matching_records) == (AssessmentStatus.ASSESSED, 0)


# --- references ---------------------------------------------------------------
def pract(*ids: str) -> tuple[str, str, dict, str | None]:
    return "x", "Practitioner", {"resourceType": "Practitioner", "id": ids[0]}, None


def test_a_repeated_reference_resolves_when_at_least_one_target_is_present():
    rows = [
        pract("x"),
        enc("e1", "p1", participant=[{"individual": {"reference": "Practitioner/x"}}]),
        enc("e2", "p1", participant=[{"individual": {"reference": "Practitioner/gone"}},
                                    {"individual": {"reference": "Practitioner/x"}}]),
        enc("e3", "p2", participant=[{"individual": {"reference": "Practitioner/gone"}}]),
        enc("e4", "p2", participant=[{"individual": None}, {"type": {"coding": [{"code": "admitter"}]}}]),
        enc("e5", "p3", participant={"individual": {"reference": "Practitioner/x"}}),  # one object
        enc("e6", "p4"),
    ]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter",
              element_path="participant.individual")
    assert (row.assessed_records, row.matching_records, row.distinct_patients) == (6, 4, 3), (
        "present: e1, e2, e3, e5")
    assert (row.resolved_records, row.resolved_distinct_patients) == (3, 2), "resolved: e1, e2, e5"


REFERENCE_FORMS = ["Practitioner/x", "https://server.example/fhir/Practitioner/x",
                   "Practitioner/x/_history/2", "https://server.example/fhir/Practitioner/x/_history/2",
                   "x", "urn:uuid:x"]


@pytest.mark.parametrize("reference", REFERENCE_FORMS)
def test_the_engine_reference_forms_resolve_to_the_stored_resource(reference: str):
    """The forms ``resolve()`` in ``fhir_loader.py`` follows: relative, absolute,
    versioned (``/_history/`` stripped), a bare id and ``urn:uuid:`` (both by id)."""
    rows = [pract("x"), enc("e1", "p1", subject={"reference": reference})]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter", element_path="subject")
    assert (row.matching_records, row.resolved_records) == (1, 1), reference


@pytest.mark.parametrize("reference", ["Practitioner/gone", "#contained", "", "   ", "Group/g",
                                       "Practitioner/x/_history/", "Practitioner//x", "/Practitioner/x", "Practitioner/x/",
                                       "urn:uuid:nobody"])
def test_a_reference_that_names_no_stored_resource_is_present_and_unresolved(reference: str):
    rows = [pract("x"), enc("e1", "p1", subject={"reference": reference})]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter", element_path="subject")
    assert row.status is AssessmentStatus.ASSESSED
    assert (row.matching_records, row.resolved_records) == (1, 0), reference


def test_a_reference_with_only_an_identifier_is_present_and_unresolved():
    rows = [pract("x"), enc("e1", "p1", subject={"identifier": {"value": "abc"}, "display": "someone"})]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter", element_path="subject")
    assert (row.matching_records, row.resolved_records) == (1, 0)


def test_an_absent_target_type_is_present_and_unresolved():
    rows = [enc("e1", "p1", practitioner={"reference": "Practitioner/nobody"})]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter", element_path="practitioner")
    assert (row.matching_records, row.resolved_records) == (1, 0)


def test_a_reference_string_path_and_a_plain_string_are_both_read():
    rows = [enc("e1", "p1", basedOn=[{"reference": "Practitioner/x"}]), pract("x")]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter", element_path="basedOn.reference")
    assert (row.matching_records, row.resolved_records) == (1, 1)


def test_the_target_must_have_the_named_type():
    rows = [pract("same"), ("same", "Group", {"resourceType": "Group", "id": "same"}, None),
            enc("e1", "p1", subject={"reference": "Practitioner/same"}), enc("e2", "p2", subject={"reference": "Group/same"})]
    row = one(rows, kind=RequirementKind.REFERENCE, resource_type="Encounter", element_path="subject")
    assert (row.matching_records, row.resolved_records) == (2, 1)
