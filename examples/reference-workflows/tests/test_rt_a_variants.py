"""The defect vocabulary on the committed tutorial variant: target, mutation, repair.

Every defect is applied alone to the clean bundles. Its target must resolve, the
stated mutation must be visible on the corrupted copy and absent on the clean one,
and undoing all defects must give back the clean content digest.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rt_a import crosswalk, digest, variants
from rt_b import reconcile

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
COMMITTED = FIXTURE / "variants"

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def tier():
    bundles = digest.load_bundles(FIXTURE / "fhir")
    scope = sorted(r["id"] for r in digest.resources_of(bundles) if r["resourceType"] == "Patient")
    return bundles, scope, variants.load_defects(ROOT / "scenarios" / "defects.json")


def _by_id(resources):
    return {(r["resourceType"], r["id"]): r for r in resources}


def test_every_defect_of_the_plan_list_is_in_the_vocabulary(tier):
    defects = tier[2]
    assert [d["id"] for d in defects] == [
        "observation_status_missing",
        "encounter_period_invalid",
        "quantity_unit_absent",
        "duplicate_event",
        "referral_unresolved",
        "coding_missing",
        "system_mismatch",
        "version_mismatch",
        "resource_type_missing",
    ]
    rules = json.loads((ROOT / "scenarios" / "defects.json").read_text())["rules"]
    assert {d["rule"] for d in defects} == set(rules) and len(rules) == 9
    assert all(set(d["impact"]) >= {"CMS125", "CMS50"} for d in defects)


def _status(r):
    return "status" in r


def _ordered(r):
    return r["period"]["end"] >= r["period"]["start"]


def _unit(r):
    return "unit" in r["valueQuantity"]


def _coding(r):
    return bool(r["code"].get("coding"))


def _snomed(r):
    return r["code"]["coding"][0]["system"] == "http://snomed.info/sct"


def _no_version(r):
    return "version" not in r["code"]["coding"][0]


# (defect index, predicate TRUE on the clean resource and FALSE on the corrupted one)
CASES = [(0, _status), (1, _ordered), (2, _unit), (5, _coding), (6, _snomed), (7, _no_version)]


@pytest.mark.parametrize(("index", "holds_on_clean"), CASES)
def test_a_single_resource_defect_changes_exactly_its_target_and_nothing_else(tier, index, holds_on_clean):
    bundles, scope, defects = tier
    defect = defects[index]
    corrupted, log = variants.apply_defects(bundles, scope, [defect])
    clean_resources = _by_id(digest.resources_of(bundles))
    bad_resources = _by_id(digest.resources_of(corrupted))
    assert list(clean_resources) == list(bad_resources)
    changed = [key for key in clean_resources if clean_resources[key] != bad_resources[key]]
    target_id = variants.select_targets(bundles, scope, defect["target"])[0]["resource"]["id"]
    assert [k[1] for k in changed] == log[0]["resource_ids"] == [target_id]
    # stated mutation observed on the corrupted copy, absent on the clean one
    assert holds_on_clean(clean_resources[changed[0]]) and not holds_on_clean(bad_resources[changed[0]])
    repaired = variants.apply_repairs(corrupted, log)
    assert reconcile.normalized_digest(digest.resources_of(repaired)) == reconcile.normalized_digest(digest.resources_of(bundles))


def test_duplicate_adds_one_copy_of_the_target_event(tier):
    bundles, scope, defects = tier
    corrupted, log = variants.apply_defects(bundles, scope, [defects[3]])
    clean, bad = digest.resources_of(bundles), digest.resources_of(corrupted)
    assert len(bad) == len(clean) + 1
    target = log[0]["resource_ids"][0]
    assert sum(1 for r in bad if r["id"] == target) == 2 and sum(1 for r in clean if r["id"] == target) == 1
    assert variants.repair_operations(log)[0]["repair"] == "remove the added copy"


def test_unresolved_referral_adds_an_active_order_with_no_report(tier):
    bundles, scope, defects = tier
    corrupted, log = variants.apply_defects(bundles, scope, [defects[4]])
    added = [r for r in digest.resources_of(corrupted) if r["resourceType"] == "ServiceRequest"]
    assert len(added) == 1
    request = added[0]
    assert (request["status"], request["intent"], request["code"]["coding"][0]["code"]) == ("active", "order", "306354000")
    assert crosswalk.patient_id_of(request) == sorted(scope)[0] and request["id"].endswith(sorted(scope)[0])
    assert not [r for r in digest.resources_of(corrupted) if r["resourceType"] == "Task"]


def test_a_missing_resource_type_removes_every_resource_of_that_type(tier):
    bundles, scope, defects = tier
    corrupted, log = variants.apply_defects(bundles, scope, [defects[8]])
    assert not [r for r in digest.resources_of(corrupted) if r["resourceType"] == "Encounter"]
    assert len(log[0]["changes"]) == 18 and len(log[0]["resource_ids"]) == 18


def test_all_defects_together_change_only_what_they_name(tier):
    bundles, scope, defects = tier
    clean = digest.resources_of(bundles)
    bad = digest.resources_of(variants.apply_defects(bundles, scope, defects)[0])
    untouched = ("Encounter", "Observation", "ServiceRequest")
    assert {k: v for k, v in digest.counts_by_type(clean).items() if k not in untouched} == {k: v for k, v in digest.counts_by_type(bad).items() if k not in untouched}
    counts = digest.counts_by_type(bad)
    assert (counts.get("Encounter", 0), counts["Observation"], counts["ServiceRequest"]) == (0, 92, 1)
    # 18 encounters removed, one added referral, one repeated id (the named duplicate): 777 - 18 + 1
    assert len(bad) == 761 and len({(r["resourceType"], r["id"]) for r in bad}) == 760
    assert len({r["id"] for r in bad}) == len({r["id"] for r in clean}) - 18 + 1


def test_repairs_restore_the_clean_digest_and_each_maps_to_one_defect(tier):
    bundles, scope, defects = tier
    corrupted, log = variants.apply_defects(bundles, scope, defects)
    repaired = variants.apply_repairs(corrupted, log)
    clean_digest = reconcile.normalized_digest(digest.resources_of(bundles))
    assert reconcile.normalized_digest(digest.resources_of(repaired)) == clean_digest
    assert reconcile.normalized_digest(digest.resources_of(corrupted)) != clean_digest
    operations = variants.repair_operations(log)
    assert [o["defect_id"] for o in operations] == [d["id"] for d in defects]
    assert len({o["defect_id"] for o in operations}) == len(defects)
    committed = json.loads((COMMITTED / "repaired" / "repair_log.json").read_text())
    assert committed["operations"] == operations and committed["digest"] == clean_digest


def test_the_committed_corrupted_delta_is_what_the_defects_emit(tier, tmp_path):
    bundles, scope, defects = tier
    corrupted, _ = variants.apply_defects(bundles, scope, defects)
    descriptor = json.loads((COMMITTED / "corrupted" / "variant.json").read_text())
    assert sorted(p.name for p in (COMMITTED / "corrupted" / "fhir").glob("*.json")) == descriptor["changed_files"]
    for bundle in corrupted:
        if bundle["file"] in descriptor["changed_files"]:
            assert json.loads((COMMITTED / "corrupted" / "fhir" / bundle["file"]).read_text()) == bundle["bundle"]
    from rt_a.prepare import materialise_variant

    materialised = materialise_variant(FIXTURE / "fhir", COMMITTED / "corrupted", tmp_path / "corrupted")
    assert reconcile.normalized_digest(digest.resources_of(digest.load_bundles(materialised / "fhir"))) == descriptor["digests"]["corrupted"] == reconcile.normalized_digest(digest.resources_of(corrupted))


def test_a_target_that_does_not_exist_is_refused_not_guessed(tier):
    bundles, scope, defects = tier
    with pytest.raises(ValueError, match="does not exist"):
        variants.apply_defects(bundles, scope, [{**defects[0], "target": {"resource_type": "Observation", "rank": 10_000}}])
    with pytest.raises(ValueError, match="unknown mutation"):
        variants.apply_defects(bundles, scope, [{**defects[0], "mutation": {"op": "shuffle"}}])
