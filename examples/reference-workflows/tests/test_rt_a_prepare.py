"""``rt_a.prepare`` twice into two directories: identical digests, and equal to what is committed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from rt_a import crosswalk, digest, gold, prepare, variants
from rt_b import reconcile, synthea

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
PATIENTS = json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text())["facts"]["birth_dates"]

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def two_runs(tmp_path_factory):
    outs = [tmp_path_factory.mktemp(f"rt-a-{n}") for n in (1, 2)]
    return [prepare.prepare(FIXTURE, "tutorial", out, patient_ids=list(PATIENTS)) for out in outs], outs


def _digests(prepared):
    return {
        "patients": prepared["patient_ids_digest"],
        "csv": prepared["csv"]["sha256"],
        "fhir": prepared["fhir"]["normalized"],
        "clean": prepared["variants"]["clean"]["digest"],
        "corrupted": prepared["variants"]["corrupted"]["digest"],
        "repaired": prepared["variants"]["repaired"]["digest"],
        "crosswalk": prepared["crosswalk_digest"],
        "gold": prepared["gold_digest"],
    }


def test_two_preparations_have_identical_digests(two_runs):
    (first, second), outs = two_runs
    assert _digests(first) == _digests(second)
    assert json.loads((outs[0] / "gold.json").read_text()) == json.loads((outs[1] / "gold.json").read_text())
    for directory in ("variants/corrupted", "variants/repaired"):
        assert digest.tree_digest(outs[0] / directory)["sha256"] == digest.tree_digest(outs[1] / directory)["sha256"]
    # hash order never leaks: the same text is written twice
    assert (outs[0] / "prepared.json").read_bytes() == (outs[1] / "prepared.json").read_bytes()


def test_what_is_committed_is_what_a_fresh_preparation_emits(two_runs):
    (first, _), outs = two_runs
    assert json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text()) == json.loads((outs[0] / "gold.json").read_text())
    for name in ("delivery_1", "delivery_2", "delivery_retry", "delivery_out_of_order", "delivery_eligibility", "delivery_missing_table", "enrichment_off", "enrichment_on", "enrichment_candidate_only"):
        assert digest.tree_digest(outs[0] / "variants" / name)["sha256"] == digest.tree_digest(FIXTURE / "variants" / name)["sha256"], name
    assert digest.tree_digest(outs[0] / "variants" / "corrupted")["sha256"] == digest.tree_digest(FIXTURE / "variants" / "corrupted")["sha256"]


def test_clean_is_the_tier_repaired_is_clean_and_the_crosswalk_links_every_patient(two_runs):
    (prepared, _) = two_runs[0]
    assert prepared["variants"]["clean"]["digest"] == prepared["fhir"]["normalized"] == reconcile.normalized_digest(synthea.read_fhir_directory(FIXTURE / "fhir"))
    assert prepared["variants"]["repaired"]["digest"] == prepared["variants"]["clean"]["digest"] != prepared["variants"]["corrupted"]["digest"]
    linked = prepared["crosswalk"]["linked"]
    assert [r["csv_patient_id"] for r in linked] == sorted(PATIENTS)
    assert all(r["csv_patient_id"] == r["clinical_patient_id"] for r in linked) and prepared["demographics"]["disagreements"] == []
    assert prepared["closure"]["by_type"]["Organization"]["referenced"] == 6


def test_gold_populations_are_the_independent_derivation_with_their_numbers(two_runs):
    (prepared, _) = two_runs[0]
    committed = json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text())
    for measure in ("CMS125", "CMS50"):
        populations = committed["populations"][measure]
        assert populations["counts"] == {"initial_population": 0, "denominator": 0, "numerator": 0, "denominator_exclusions": None}
        assert [u["population"] for u in populations["unknown"]] == ["denominator_exclusions"]
        assert populations["rule"]
    rows = crosswalk.read_csv_dir(FIXTURE / "csv")
    resources = synthea.read_fhir_directory(FIXTURE / "fhir")
    again = gold.derive(rows, resources, sorted(PATIENTS), gold.load_valuesets(None), committed["defects"])
    assert again == committed and digest.digest_of(again) == prepared["gold_digest"]
    # the same derivation on the corrupted variant keeps the populations (every impact is none)
    corrupted = variants.apply_defects(digest.load_bundles(FIXTURE / "fhir"), sorted(PATIENTS), variants.load_defects(ROOT / "scenarios" / "defects.json"))[0]
    assert gold.populations(digest.resources_of(corrupted), sorted(PATIENTS), gold.load_valuesets(None))["CMS50"]["counts"] == committed["populations"]["CMS50"]["counts"]


def test_a_planted_wrong_expected_fact_is_reported_not_absorbed():
    committed = json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text())
    planted = json.loads(json.dumps(committed))
    planted["facts"]["observations_with_status"] -= 1
    assert gold.differences(committed, planted) == ["facts.observations_with_status"]
    planted = json.loads(json.dumps(committed))
    planted["populations"]["CMS50"]["counts"]["initial_population"] = None  # an unknown written over a decided zero
    assert gold.differences(committed, planted) == ["populations.CMS50.counts.initial_population"]


def test_the_command_line_entry_point_runs(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "rt_a.prepare", "--dataset-root", str(FIXTURE), "--tier", "tutorial", "--out", str(tmp_path / "out"), "--skip-claims", *[a for pid in PATIENTS for a in ("--patient", pid)]],
        capture_output=True,
        text=True,
        check=False,
        env={"PYTHONPATH": str(ROOT), "TZ": "UTC", "PATH": "/usr/bin:/bin"},
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    prepared = json.loads((tmp_path / "out" / "prepared.json").read_text())
    assert prepared["crosswalk"]["skipped"] and prepared["gold_digest"] == digest.digest_of(json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text()))
