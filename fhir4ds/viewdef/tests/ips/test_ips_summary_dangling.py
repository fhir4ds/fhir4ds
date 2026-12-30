"""v0.0.31 Domain 5: what the composer cannot carry is reported (QA-D05-001), and a
contradictory period is refused rather than narrowed (QA-D05-004)."""

from __future__ import annotations

import logging

import pytest

from fhir4ds.viewdef.ips_summary import IPSSummaryError, compose, ips_valueset_cache
from fhir4ds.viewdef.ips_summary import _dangling_references

from .test_ips_summary import TIMESTAMP, _compose

PATIENT = {"resourceType": "Patient", "id": "p1"}


def _chain() -> list[dict]:
    """Immunization -> PractitionerRole -> Organization o1 -> partOf o2 -> partOf o3:
    the fourth hop is beyond the composer's three."""
    return [
        PATIENT,
        {"resourceType": "Immunization", "id": "i1", "patient": {"reference": "Patient/p1"},
         "status": "completed", "occurrenceDateTime": "2026-01-02",
         "vaccineCode": {"coding": [{"code": "flu"}]},
         "performer": [{"actor": {"reference": "PractitionerRole/pr1"}}]},
        {"resourceType": "PractitionerRole", "id": "pr1",
         "organization": {"reference": "Organization/o1"}},
        {"resourceType": "Organization", "id": "o1", "partOf": {"reference": "Organization/o2"}},
        {"resourceType": "Organization", "id": "o2", "partOf": {"reference": "Organization/o3"}},
        {"resourceType": "Organization", "id": "o3"},
    ]


def _keys(summary) -> set[str]:
    return {f"{e['resource']['resourceType']}/{e['resource']['id']}" for e in summary.bundle["entry"]}


def test_a_reference_beyond_three_hops_is_reported_not_dropped_silently(caplog):
    with caplog.at_level(logging.WARNING, logger="fhir4ds.viewdef.ips_summary"):
        summary = _compose(_chain(), patient_id="p1")[0]
    keys = _keys(summary)
    assert {"Organization/o1", "Organization/o2"} <= keys
    # The premise, asserted: the composer carries three hops, so the fourth
    # is not in the document. If the composer ever carries the whole chain
    # this fails loudly instead of skipping (CR2-P-002).
    assert "Organization/o3" not in keys, "the composer carried the whole chain; this test needs a longer one"
    assert summary.dangling_references == ("Organization/o3",)
    assert "Organization/o3" in caplog.text and "p1" in caplog.text


def test_a_reference_through_a_shared_resource_to_a_missing_one_is_reported():
    """A supporting resource without a patient travels into every document that cites it;
    whatever IT cites must resolve too, or be reported."""
    resources = [
        PATIENT,
        {"resourceType": "Immunization", "id": "i9", "patient": {"reference": "Patient/p1"},
         "status": "completed", "occurrenceDateTime": "2026-01-02",
         "vaccineCode": {"coding": [{"code": "flu"}]},
         "performer": [{"actor": {"reference": "PractitionerRole/other"}}]},
        {"resourceType": "PractitionerRole", "id": "other",
         "practitioner": {"reference": "Practitioner/x"}},
    ]
    summary = _compose(resources, patient_id="p1")[0]
    assert "PractitionerRole/other" in _keys(summary)
    assert summary.dangling_references == ("Practitioner/x",)


def test_a_complete_document_reports_nothing():
    summary = _compose([PATIENT])[0]
    assert summary.dangling_references == ()


def test_dangling_references_use_the_composer_grammar():
    bundle = {"entry": [
        {"fullUrl": "urn:uuid:a", "resource": {"resourceType": "Composition", "id": "c",
            "subject": {"reference": "urn:uuid:B"},
            "author": [{"reference": "Device/d"}]}},
        {"fullUrl": "urn:uuid:b", "resource": {"resourceType": "Patient", "id": "p"}},
        {"resource": {"resourceType": "Observation", "id": "o",
            "subject": {"reference": "Patient/p/_history/2"},
            "performer": [{"reference": "https://h/fhir/Practitioner/x"}],
            "valueString": "Practitioner/ghost"}},
    ]}
    assert _dangling_references(bundle) == ["Device/d", "Practitioner/x"]


def test_a_given_bound_beyond_the_derived_one_is_refused():
    with pytest.raises(IPSSummaryError, match="period_start.*must not be after period_end"):
        _compose([PATIENT], patient_id="p1", period_start="2030")
    # The derived start is 999 years back, so an early end is still consistent.
    assert _compose([PATIENT], patient_id="p1", period_end="1800")[0].bundle
    # A consistent single bound still derives the other one.
    assert _compose([PATIENT], patient_id="p1", period_start="2020")[0].bundle
