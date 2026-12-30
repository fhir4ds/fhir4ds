"""Defects in existing tools that this workflow found and does not patch.

Each is pinned with a STRICT xfail: it fails now, and it starts failing loudly
the day the tool is fixed, so the pin gets removed. The card that owns the fix
is named in the marker.
"""

import tokenize

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.xfail(strict=True, raises=tokenize.TokenError, reason="quantityConvert raises TokenError for the UCUM annotation unit '{#}' (a count); found by the RT-B cohort run on 14 Synthea observations")
def test_quantity_convert_handles_an_annotation_count_unit():
    from fhir4ds.dedup.values import normalize_value

    observation = {"resourceType": "Observation", "status": "final", "code": {"coding": [{"system": "http://loinc.org", "code": "x"}]},
                   "valueQuantity": {"value": 3, "unit": "{#}", "code": "{#}", "system": "http://unitsofmeasure.org"}}
    # A unit the converter cannot handle must answer "not convertible", never raise.
    normalize_value(observation)
