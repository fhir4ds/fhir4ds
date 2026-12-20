"""Shared fixtures for the testgen tests: a small, self-contained measure.

The library needs only FHIRHelpers, which ships in the package, so the tests
run without the external conformance corpora.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from fhir4ds.testgen.decisionpoints import extract_decision_points

FHIRHELPERS = (
    Path(__file__).resolve().parents[2] / "cql" / "resources" / "cql" / "FHIRHelpers-4.4.000.cql"
)

CQL = """library TestGenDemo version '1.0.0'
using FHIR version '4.0.1'
include FHIRHelpers version '4.4.000' called FHIRHelpers
valueset "Mammography": 'http://example.org/vs/mammography'
parameter "Measurement Period" Interval<DateTime>
context Patient
define "Mammo": [Observation: "Mammography"] O
  where O.status = 'final' and O.effective during "Measurement Period"
define "HasMammo": exists "Mammo"
define "IsFinal": First([Observation: "Mammography"]).status = 'final'
define "InPeriod": First([Observation: "Mammography"]).effective during "Measurement Period"
"""

VALUESET = {
    "resourceType": "ValueSet",
    "id": "mammography",
    "url": "http://example.org/vs/mammography",
    "version": "1",
    "status": "active",
    "compose": {"include": [{"system": "http://loinc.org", "concept": [{"code": "24777-6"}]}]},
}

PARAMETERS = {
    "Measurement Period": {
        "low": "2025-01-01T00:00:00.0",
        "high": "2025-12-31T00:00:00.0",
        "lowClosed": True,
        "highClosed": True,
    }
}

POPULATIONS = {"HasMammo": "HasMammo", "IsFinal": "IsFinal", "InPeriod": "InPeriod"}


def observation(
    obs_id: str, patient_id: str, status: str = "final", when: str = "2025-06-10", **extra
):
    resource = {
        "resourceType": "Observation",
        "id": obs_id,
        "status": status,
        "subject": {"reference": f"Patient/{patient_id}"},
        "effectiveDateTime": when,
        "code": {"coding": [{"system": "http://loinc.org", "code": "24777-6", "display": "mammo"}]},
        "valueQuantity": {
            "value": 3,
            "unit": "mg",
            "system": "http://unitsofmeasure.org",
            "code": "mg",
        },
    }
    resource.update(extra)
    return resource


def fixtures() -> dict[str, dict[str, dict]]:
    """Two seed patients: one qualifying, one without any observation."""
    return {
        "p1": {
            "p1": {"resourceType": "Patient", "id": "p1"},
            "o1": observation("o1", "p1"),
            "e1": {
                "resourceType": "Encounter",
                "id": "e1",
                "status": "finished",
                "subject": {"reference": "Patient/p1"},
            },
        },
        "p2": {"p2": {"resourceType": "Patient", "id": "p2"}},
    }


@pytest.fixture(scope="session")
def helpers_text() -> str:
    return FHIRHELPERS.read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def points():
    return extract_decision_points(CQL, library_name="TestGenDemo", populations=POPULATIONS)


@pytest.fixture(scope="session")
def period():
    return dt.date(2025, 1, 1), dt.date(2025, 12, 31)
