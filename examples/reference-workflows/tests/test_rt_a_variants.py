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
        "quantity_usable_unit_absent",
        "duplicate_event",
        "duplicate_event_distinct_id",
        "referral_unresolved",
        "coding_missing",
        "system_mismatch",
        "version_mismatch",
        "resource_type_missing",
    ]
    vocabulary = json.loads((ROOT / "scenarios" / "defects.json").read_text())
    rules, rule_status = vocabulary["rules"], vocabulary["rule_status"]
    assert {d["rule"] for d in defects} == set(rules) == set(rule_status) and len(rules) == 9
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


def _usable_unit(r):
    return _unit(r) and bool(r["valueQuantity"].get("code"))


# (defect id, predicate TRUE on the clean resource and FALSE on the corrupted one)
CASES = [
    ("observation_status_missing", _status),
    ("encounter_period_invalid", _ordered),
    ("quantity_unit_absent", _unit),
    ("quantity_usable_unit_absent", _usable_unit),
    ("coding_missing", _coding),
    ("system_mismatch", _snomed),
    ("version_mismatch", _no_version),
]


def _named(defects, defect_id):
    return next(d for d in defects if d["id"] == defect_id)


@pytest.mark.parametrize(("defect_id", "holds_on_clean"), CASES)
def test_a_single_resource_defect_changes_exactly_its_target_and_nothing_else(tier, defect_id, holds_on_clean):
    bundles, scope, defects = tier
    defect = _named(defects, defect_id)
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
    corrupted, log = variants.apply_defects(bundles, scope, [_named(defects, "duplicate_event")])
    clean, bad = digest.resources_of(bundles), digest.resources_of(corrupted)
    assert len(bad) == len(clean) + 1
    target = log[0]["resource_ids"][0]
    assert sum(1 for r in bad if r["id"] == target) == 2 and sum(1 for r in clean if r["id"] == target) == 1
    assert variants.repair_operations(log)[0]["repair"] == "remove the added copy"


def test_unresolved_referral_adds_an_active_order_with_no_report(tier):
    bundles, scope, defects = tier
    corrupted, log = variants.apply_defects(bundles, scope, [_named(defects, "referral_unresolved")])
    added = [r for r in digest.resources_of(corrupted) if r["resourceType"] == "ServiceRequest"]
    assert len(added) == 1
    request = added[0]
    assert (request["status"], request["intent"], request["code"]["coding"][0]["code"]) == ("active", "order", "306354000")
    assert crosswalk.patient_id_of(request) == sorted(scope)[0] and request["id"].endswith(sorted(scope)[0])
    assert not [r for r in digest.resources_of(corrupted) if r["resourceType"] == "Task"]


def test_a_missing_resource_type_removes_every_resource_of_that_type(tier):
    bundles, scope, defects = tier
    corrupted, log = variants.apply_defects(bundles, scope, [_named(defects, "resource_type_missing")])
    assert not [r for r in digest.resources_of(corrupted) if r["resourceType"] == "AllergyIntolerance"]
    assert len(log[0]["changes"]) == 8 and len(log[0]["resource_ids"]) == 8


def _product_check_ids() -> set[str]:
    """Check ids `fhir4ds/piqi` defines: `Check(...)` / `record(...)` ids and the SAM `rule` fields."""
    import re

    repo = ROOT.parents[1]
    ids: set[str] = set()
    for path in (repo / "fhir4ds" / "piqi").rglob("*.py"):
        if "/tests/" in path.as_posix():
            continue
        text = path.read_text()
        ids |= set(re.findall(r'Check\(\s*\n?\s*"([a-z0-9][a-z0-9-]+)"', text))
        ids |= set(re.findall(r'\brecord\(\s*"([a-z0-9][a-z0-9-]+)"', text))
    for path in (repo / "fhir4ds" / "piqi" / "resources" / "sams").glob("*.sqlquery.json"):
        ids.add(path.name[: -len(".sqlquery.json")])  # a SAM's rule id is its file stem
    assert {"observation-status", "encounter-period-order", "duplicate-event"} <= ids
    return ids


def test_every_rule_is_a_product_check_or_is_listed_as_planned():
    """Review F-07: a rule id is either a fhir4ds/piqi check or disclosed as planned (RT-C)."""
    vocabulary = json.loads((ROOT / "scenarios" / "defects.json").read_text())
    product = _product_check_ids()
    for rule, status in vocabulary["rule_status"].items():
        assert status["status"] in ("product check (fhir4ds/piqi/reporting.py)", "planned, no product check yet (RT-C)")
        if status["status"].startswith("product check"):
            assert rule in product and rule == status["product_check"]
        else:
            assert rule not in product and "product_check" not in status
            assert all(n in product for n in status["near_equivalents"])
    assert sum(1 for s in vocabulary["rule_status"].values() if s["status"].startswith("product check")) == 3


def test_every_defect_is_visible_in_the_combined_corrupted_variant(tier, tmp_path):
    """Review F-03: applied together, each defect's target still carries its mutation."""
    bundles, scope, defects = tier
    from rt_a.prepare import materialise_variant

    combined = materialise_variant(FIXTURE / "fhir", COMMITTED / "corrupted", tmp_path / "corrupted")
    bad_list = digest.resources_of(digest.load_bundles(combined / "fhir"))
    bad = _by_id(bad_list)
    clean = _by_id(digest.resources_of(bundles))
    _, log = variants.apply_defects(bundles, scope, defects)
    predicates = {
        "observation-status": _status,
        "encounter-period-order": _ordered,
        "quantity-unit-absent": _unit,
        "codeable-concept-without-coding": _coding,
        "code-system-mismatch": _snomed,
        "code-version-unknown": _no_version,
    }
    for defect, record in zip(defects, log, strict=True):
        for rid in record["resource_ids"]:
            keys = [k for k in bad if k[1] == rid]
            if defect["mutation"]["op"] == "remove_type":
                assert not keys, f"{defect['id']}: {rid} survived in the combined variant"
                continue
            assert keys, f"{defect['id']}: its target {rid} is not in the combined variant"
            if defect["rule"] in predicates:
                # the mutation is on the combined copy and absent on the clean one
                assert predicates[defect["rule"]](clean[keys[0]])
                assert not predicates[defect["rule"]](bad[keys[0]])
    by_defect = {record["defect_id"]: record for record in log}
    duplicate = by_defect["duplicate_event"]["resource_ids"][0]
    assert sum(1 for r in bad_list if r["resourceType"] == "Observation" and r["id"] == duplicate) == 2
    semantic = by_defect["duplicate_event_distinct_id"]["resource_ids"][0]
    assert bad[("Observation", semantic)] and ("Observation", semantic) not in clean  # its own id, kept by any loader
    assert bad[("ServiceRequest", f"rt-a-referral-unresolved-{sorted(scope)[0]}")]["status"] == "active"
    assert ("Encounter", by_defect["encounter_period_invalid"]["resource_ids"][0]) in bad  # not swallowed by a whole-set defect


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
