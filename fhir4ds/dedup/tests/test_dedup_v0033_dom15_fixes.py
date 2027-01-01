"""v0.0.33 D15 remediation pins (QA-D15-001..006).

Every test here reproduces a QA finding at its root level (false merge,
silent Linkage loss, corpus-killing crash) and pins the corrected behaviour.
"""

import hashlib
import json

import pytest

from fhir4ds.dedup import dedup_pass, run_dedup
from fhir4ds.dedup.survivorship import survivor_dedup_id
from fhir4ds.dedup.temporal import normalize_temporal
from fhir4ds.dedup.values import normalize_value

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
LAB_CAT = "http://terminology.hl7.org/CodeSystem/observation-category"


def obs(rid, value=None, t="2024-03-10T08:00:00Z", **extra):
    resource = {"resourceType": "Observation", "id": rid,
                "subject": {"reference": "Patient/p1"}, "status": "final",
                "category": [{"coding": [{"system": LAB_CAT,
                                          "code": "laboratory"}]}],
                "code": {"coding": [{"system": LOINC, "code": "2990-2"}]},
                "effectiveDateTime": t}
    if value is not None:
        resource["valueQuantity"] = value
    resource.update(extra)
    return resource


def cond(rid, onset, code="44054006"):
    return {"resourceType": "Condition", "id": rid,
            "subject": {"reference": "Patient/p1"},
            "code": {"coding": [{"system": SNOMED, "code": code}]},
            "onsetDateTime": onset}


def clusters(result):
    return sorted(sorted(r.rid for r in c) for c in result.clusters)


def qty(value, unit, **extra):
    return {"value": value, "code": unit, "system": "http://unitsofmeasure.org",
            **extra}


# ---------------------------------------------------------------------------
# QA-D15-001 — value keys at exact scale 8 (no 2dp-after-conversion collapse)
# ---------------------------------------------------------------------------


class TestQuantityKeyScale8:
    @pytest.mark.parametrize("unit", ["mg", "ug", "ng", "g", "kg", "mL", "L"])
    def test_values_differing_by_0_001_never_share_a_key(self, unit):
        # 0.001 <unit> apart: collapsed to one key before the fix.
        low = normalize_value(obs("x", qty(1, unit)))
        high = normalize_value(obs("x", qty(1.001, unit)))
        assert low != high

    def test_pair_differing_by_0_001_does_not_merge(self):
        result = dedup_pass([obs("a", qty(1, "mg")),
                             obs("b", qty(1.001, "mg"))])
        assert clusters(result) == []

    @pytest.mark.parametrize("unit", ["mg", "ug", "ng", "g"])
    def test_values_differing_by_0_0_share_a_key(self, unit):
        assert normalize_value(obs("x", qty(7.5, unit))) == \
            normalize_value(obs("x", qty(7.5, unit)))

    def test_equal_quantities_authored_in_different_units_share_a_key(self):
        assert normalize_value(obs("x", qty(500, "mg"))) == \
            normalize_value(obs("x", qty(0.5, "g")))
        assert normalize_value(obs("x", qty(5, "ug"))) == \
            normalize_value(obs("x", qty(0.005, "mg")))

    def test_exact_duplicates_still_merge(self):
        result = dedup_pass([obs("a", qty(1, "mg")),
                             obs("b", qty(1, "mg"))])
        assert clusters(result) == [["a", "b"]]

    @pytest.mark.parametrize("value,unit", [(1, "mg"), (4, "mg"), (5, "ug"),
                                            (14, "ug"), (0.1, "%"), (3, "ms")])
    def test_small_values_have_a_nonzero_scale8_key(self, value, unit):
        key = normalize_value(obs("x", qty(value, unit)))
        assert key.split("|")[0].strip("0.") != ""

    def test_key_is_rendered_at_exactly_scale_8(self):
        assert normalize_value(obs("x", qty(120, "mm[Hg]"))) == \
            "120.00000000|mm[Hg]"
        assert normalize_value(obs("x", qty(5, "Cel"))) == "5.00000000|cel"

    def test_huge_magnitude_does_not_fall_into_the_absent_partition(self):
        from decimal import Decimal
        big = 1.2345678901234568e20
        key = normalize_value(obs("x", qty(big, "g")))
        assert key != "DAR:null"
        assert key == f"{Decimal(str(big)):.8f}|g"
