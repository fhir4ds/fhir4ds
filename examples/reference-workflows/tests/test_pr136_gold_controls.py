"""PR136-R06: the seeded-error scenarios are unambiguous and the negative controls come from the source.

The review (and AMUX-352) found one scenario doing two jobs twice (a unit missing only in display, a duplicate
that is only a delivery collision) and every negative control derived as "a patient the seed did not target",
so a natural data defect counted as a false positive. Populations derive from the CLEAN source and must not
move: their digest is pinned here.
"""

from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest
from rt_a import crosswalk, digest, gold, variants
from rt_a.prepare import prepare

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
VOCABULARY = ROOT / "scenarios" / "defects.json"
GOLD = ROOT / "expected" / "gold" / "tutorial.json"
PATIENTS = ["1c9e9871-0e53-ad22-c565-427d0a3cacf8", "2153b6b7-d56d-5525-e894-8b6ba1b41720", "e979ca69-2e85-004f-158d-668967396093"]

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def tier():
    bundles = digest.load_bundles(FIXTURE / "fhir")
    defects = variants.load_defects(VOCABULARY)
    corrupted, log = variants.apply_defects(bundles, PATIENTS, defects)
    return bundles, defects, corrupted, log


def _by_id(defects):
    return {d["id"]: d for d in defects}


def _resource(bundles, kind, resource_id):
    return next(r["resource"] for b in bundles for r in b["bundle"]["entry"] if r["resource"].get("resourceType") == kind and r["resource"].get("id") == resource_id)


def test_the_vocabulary_separates_display_from_usable_unit_absence(tier):
    bundles, defects, corrupted, log = tier
    by_id = _by_id(defects)
    assert {"quantity_unit_absent", "quantity_usable_unit_absent", "duplicate_event", "duplicate_event_distinct_id"} <= set(by_id)
    assert "DISPLAY-unit" in by_id["quantity_unit_absent"]["semantics"] and "USABLE-unit" in by_id["quantity_usable_unit_absent"]["semantics"]
    displayed = log[2]["resource_ids"][0]
    usable = log[3]["resource_ids"][0]
    assert displayed != usable  # two resources, so both are visible in the combined variant
    quantity = _resource(corrupted, "Observation", displayed)["valueQuantity"]
    assert "unit" not in quantity and quantity.get("code")  # display gone, the quantity stays usable through its code
    quantity = _resource(corrupted, "Observation", usable)["valueQuantity"]
    assert "unit" not in quantity and "code" not in quantity  # nothing left to recover the unit from
    vocabulary = json.loads(VOCABULARY.read_text())
    assert "AMUX-352" in vocabulary["related_cards"] and "3 TP, 0 FP, 1 FN" in vocabulary["related_cards"]["AMUX-352"]


def test_the_same_id_duplicate_is_the_delivery_collision_and_the_distinct_id_one_the_semantic_case(tier):
    bundles, defects, corrupted, log = tier
    original = _resource(bundles, "Observation", log[4]["resource_ids"][0])
    same = [r for b in corrupted for r in b["bundle"]["entry"] if r["resource"]["resourceType"] == "Observation" and r["resource"]["id"] == original["id"]]
    assert len(same) == 2 and same[0] == same[1]  # a loader that upserts on (type, id) shows one
    copy_id = log[5]["resource_ids"][0]
    assert copy_id != log[5]["resource_ids"][0].replace("-rt-a-semantic-duplicate", "") and copy_id.endswith("-rt-a-semantic-duplicate")
    clone = _resource(corrupted, "Observation", copy_id)
    source = _resource(bundles, "Observation", copy_id.replace("-rt-a-semantic-duplicate", ""))
    assert {k: v for k, v in clone.items() if k != "id"} == {k: v for k, v in source.items() if k != "id"}  # same content, its own id
    repaired = variants.apply_repairs(corrupted, log)
    assert digest.resources_of(repaired) and len(digest.resources_of(repaired)) == 777
    operations = {o["defect_id"]: o for o in variants.repair_operations(log)}
    assert operations["duplicate_event_distinct_id"]["repair"] == "remove the added copy" and operations["quantity_usable_unit_absent"]["repair"] == "restore each removed element"


def test_every_defect_names_a_source_predicate_or_says_why_none_can_decide_it():
    for defect in variants.load_defects(VOCABULARY):
        assert defect["source_predicate"] or defect["source_predicate_reason"], defect["id"]
        assert (defect["source_predicate"] is None) == bool(defect.get("source_predicate_reason")), defect["id"]
        if defect["source_predicate"]:
            assert defect["source_predicate"] in gold.SOURCE_PREDICATES, defect["id"]


def test_a_negative_control_is_asserted_only_where_the_patients_own_resources_show_nothing(tier):
    bundles, defects, _, log = tier
    clean = digest.resources_of(bundles)
    detections = gold.detections(defects, log, clean, PATIENTS)
    controls = detections["negative_controls"]
    assert detections["negative_control_model"] == "source-predicate"
    assert {c["expected"] for c in controls} == {"not detected", "unknown"}
    for control in controls:
        owned = [r for r in clean if crosswalk.patient_id_of(r) == control["patient_id"]]
        predicate = gold.SOURCE_PREDICATES[control["source_predicate"]] if control.get("source_predicate") else None
        if control["expected"] == "not detected":
            assert predicate is not None and predicate(owned) == 0 and control["basis"].startswith("the patient's clean resources show no natural instance")
        else:
            assert control["reason"]  # unknown is said with its reason, never counted as a negative
            if predicate is not None:
                assert predicate(owned) == control["natural_occurrences"] > 0
    by_rule = {(c["rule"], c["patient_id"]): c["expected"] for c in controls}
    # measured on this tier: one patient owns no AllergyIntolerance at all and two carry codeable concepts without a coding
    assert by_rule == {**by_rule, ("resource-type-missing", PATIENTS[2]): "unknown"}  # the one patient the seed did not target owns none at all
    assert by_rule[("codeable-concept-without-coding", PATIENTS[0])] == "unknown" and by_rule[("observation-status", PATIENTS[1])] == "not detected"
    assert all(value == "unknown" for (rule, _), value in by_rule.items() if rule in ("duplicate-event", "referral-unresolved", "code-system-mismatch", "code-version-unknown"))


def test_the_source_predicates_agree_with_the_independently_counted_facts(tier):
    bundles, _, _, _ = tier
    clean = digest.resources_of(bundles)
    facts = gold.facts(crosswalk.read_csv_dir(FIXTURE / "csv"), clean, PATIENTS)
    everything = [clean]  # one bucket holding every patient: the predicates are counts over whatever they are given
    assert gold.observation_without_status(clean) == facts["resources_by_type"]["Observation"] - facts["observations_with_status"]
    assert gold.quantity_without_display_unit(clean) == facts["observations_with_quantity"] - facts["quantities_with_unit"]
    assert gold.encounter_period_reversed(clean) == 0 and facts["encounters_with_period_start"] == facts["encounters_period_in_order"]
    assert gold.quantity_without_usable_unit([{"resourceType": "Observation", "valueQuantity": {"value": 1, "code": "mg"}}]) == 0
    assert gold.quantity_without_usable_unit([{"resourceType": "Observation", "valueQuantity": {"value": 1}}]) == 1
    assert gold.codeable_concept_without_coding([{"resourceType": "Condition", "code": {"text": "only text"}, "class": {"coding": []}}]) == 2
    assert gold.codeable_concept_without_coding([{"resourceType": "Condition", "code": {"coding": [{"system": "s", "code": "c"}]}}]) == 0
    assert gold.patient_lacks_resource_type([]) == 1 and everything  # a patient with nothing at all lacks every type


def _log_of(resources, patient):
    """The change log of seeding an observation-status defect on the Encounter e1 of ``patient``."""
    bundles = [{"file": "b.json", "bundle": {"entry": [{"resource": r} for r in resources]}}]
    defect = {"id": "x", "rule": "observation-status", "source_predicate": "observation_without_status", "target": {"resource_type": "Encounter", "patient_rank": 0}, "mutation": {"op": "set", "path": "/status", "value": "final"}}
    return variants.apply_defects(bundles, [patient], [defect])[1]


def test_a_natural_defect_turns_the_control_unknown_instead_of_a_negative():
    """A patient whose own Observation has no status: an observation-status detector may fire without any seed."""
    patient = [{"resourceType": "Observation", "id": "o1", "status": "final", "subject": {"reference": "Patient/p"}}, {"resourceType": "Observation", "id": "o2", "subject": {"reference": "Patient/p"}}]
    healthy = [patient[0], {"resourceType": "Observation", "id": "o3", "status": "final", "subject": {"reference": "Patient/p"}}]
    seeded_elsewhere = [{"resourceType": "Encounter", "id": "e9", "subject": {"reference": "Patient/q"}}]
    defect = {"id": "x", "rule": "observation-status", "source_predicate": "observation_without_status"}
    for name, owned, expected in (("healthy", healthy, [("p", "not detected")]), ("with a natural defect", patient, [("p", "unknown")])):
        resources = [{"resourceType": "Patient", "id": "p"}, *owned, *seeded_elsewhere]
        found = gold.detections([defect], _log_of(resources, "q"), resources, ["p", "q"])["negative_controls"]
        # q is the seeded patient; p is the control: a negative only when its own resources show nothing
        assert [(c["patient_id"], c["expected"]) for c in found] == expected, name
    found = gold.detections([defect], _log_of([{"resourceType": "Patient", "id": "p"}, *patient, *seeded_elsewhere], "q"), [{"resourceType": "Patient", "id": "p"}, *patient, *seeded_elsewhere], ["p", "q"])["negative_controls"]
    assert found[0]["natural_occurrences"] == 1 and "already show 1 natural instance" in found[0]["reason"]


def test_the_older_seed_complement_model_is_kept_for_gold_files_that_state_it_and_nothing_else():
    with pytest.raises(ValueError, match="unknown negative-control model"):
        gold.detections([], [], [], ["p"], model="detector-output")
    defect = {"id": "x", "rule": "observation-status", "source_predicate": "observation_without_status"}
    resources = [{"resourceType": "Patient", "id": "p"}, {"resourceType": "Observation", "id": "o1", "status": "final", "subject": {"reference": "Patient/p"}}, {"resourceType": "Observation", "id": "o2", "subject": {"reference": "Patient/p"}}, {"resourceType": "Encounter", "id": "e9", "subject": {"reference": "Patient/q"}}]
    log = _log_of(resources, "q")
    legacy = gold.detections([defect], log, resources, ["p", "q"], model="seed-complement")["negative_controls"]
    assert [(c["patient_id"], c["expected"]) for c in legacy] == [("p", "not detected")]  # the old rule: not targeted, therefore negative
    assert [(c["patient_id"], c["expected"]) for c in gold.detections([defect], log, resources, ["p", "q"])["negative_controls"]] == [("p", "unknown")]


def test_the_committed_gold_states_the_model_and_its_populations_did_not_move(tier):
    bundles, defects, _, log = tier
    committed = json.loads(GOLD.read_text())
    assert committed["defects"]["negative_control_model"] == "source-predicate"
    assert committed["defects"] == gold.detections(defects, log, digest.resources_of(bundles), PATIENTS)
    assert Counter(c["expected"] for c in committed["defects"]["negative_controls"]) == {"unknown": 10, "not detected": 6}
    # CMS125 and CMS50 populations and the facts are derived from the CLEAN source: identical before and after PR136-R06
    # and across the merge with the measure derivation (3fcdf272b51 carries the same two blocks under this digest). The
    # remediation branch alone pinned 14222e9897cc…: the same flags except two mammography cells, which the us-core
    # suite's Mammography expansion turned from unknown to false, and other wording of the not-derived notes.
    two = {m: committed["populations"][m] for m in ("CMS125", "CMS50")}
    assert digest.digest_of(two) == "1ddb9284f70b0656af695bc60fef0b0592d15b452ee4af46aeaa6b444da97843"
    # and the same two blocks WITHOUT the attribution layer (added 2026-12-24: `attributed_*`, `attribution_*`,
    # `denominator_exception`, `denominator_final`) and without CMS50's `first_referral_id` fact (added with its
    # derivation fix) are exactly the blocks both sides of the merge carried: on this tier no Numerator definition
    # is true and there is no referral, so neither change moved a flag
    added = ("attribut", "denominator_exception", "denominator_final", "first_referral_id")

    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if not k.startswith(added)}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    without_layer = {m: strip(block) for m, block in two.items()}
    assert digest.digest_of(without_layer) == "ceb49b57a11fb121488b20b8565e7f0812fa094c50cac53f7d0855e6a21c68af"
    for measure in ("CMS125", "CMS50", "CMS69", "CMS130", "CMS124"):
        block = committed["populations"][measure]
        assert block["attributed_counts"]["initial_population"] == block["counts"]["initial_population"] and block["attribution_differences"] == []
    assert [row["mammography_in_window"] for row in committed["populations"]["CMS125"]["per_patient"]] == [False, False, False]
    # populations holds measures only; what they were derived with is stated beside it
    assert sorted(committed["populations"]) == ["CMS124", "CMS125", "CMS130", "CMS50", "CMS69"] and committed["inputs"]["measurement_period"] == gold.PERIOD
    assert digest.digest_of(committed["facts"]) == "0c4dc68dfd7cc180da323a740978ddc3cb736dd88e7b41be2cb6d97878f1dee8"
    assert {m: committed["populations"][m]["counts"] for m in ("CMS125", "CMS50")} == {"CMS125": {"initial_population": 0, "denominator": 0, "numerator": 0, "denominator_exclusions": None}, "CMS50": {"initial_population": 0, "denominator": 0, "numerator": 0, "denominator_exclusions": None}}


def test_a_tier_built_before_the_new_scenarios_is_verified_on_what_it_carries_and_says_so(tmp_path, monkeypatch):
    """smoke100 and scale1000 were prepared with 9 defects and the seed-complement gold: verified as such, disclosed."""
    import shutil

    real = variants.load_defects
    real_detections = gold.detections

    def older(path: Path):
        return [d for d in real(path) if "introduced" not in d]

    def older_gold(defects, log, resources, scope, model=gold.NEGATIVE_CONTROL_MODEL):
        found = real_detections(defects, log, resources, scope, model="seed-complement")
        assert "negative_control_model" not in found  # the shape of a gold file written before the model was named
        return found

    monkeypatch.setattr(variants, "load_defects", older)
    monkeypatch.setattr(gold, "detections", older_gold)
    out = tmp_path / "tutorial" / "prepared"
    prepared = prepare(FIXTURE, "tutorial", out, patient_ids=PATIENTS)
    assert len(prepared["variants"]["corrupted"]["defects"]) == 9
    for name in ("csv", "fhir"):  # where the runner looks for a data-root tier
        shutil.copytree(FIXTURE / name, out / "source" / name)
    monkeypatch.undo()
    runner = _runner()
    manifest = json.loads((ROOT / "datasets" / "manifest.json").read_text())
    tier = manifest["tiers"]["tutorial"]
    tier.update(location="data_root", defects=prepared["variants"]["corrupted"]["defects"], gold_digest=prepared["gold_digest"], digests={v: prepared["variants"][v]["digest"] for v in ("clean", "corrupted", "repaired")})
    manifest["variants"]["corrupted"]["digest"] = prepared["variants"]["corrupted"]["digest"]
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    run_out = tmp_path / "run"
    code = runner.main(["--tier", "tutorial", "--out", str(run_out), "--stages", "quality", "--manifest", str(path), "--data-root", str(tmp_path), "--gold", str(out / "gold.json")])
    quality = next(s for s in json.loads((run_out / "run_manifest.json").read_text())["stages"] if s["name"] == "quality")
    assert code == 0 and quality["status"] == "ran"
    assert "does not carry them (['quantity_usable_unit_absent', 'duplicate_event_distinct_id'])" in quality["reason"] and "seed complement" in quality["reason"]
    assert quality["counts"]["defects"] == 9 and quality["counts"]["resources_corrupted"] == 771


def _runner():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", ROOT / "run_reference_workflows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
