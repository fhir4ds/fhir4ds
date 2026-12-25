"""``rt_a.prepare`` twice into two directories: identical digests, and equal to what is committed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from rt_a import crosswalk, digest, gold, prepare, variants
from rt_b import reconcile, synthea

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]


def entry_point_env() -> dict[str, str]:
    """The environment of a spawned entry point: THIS checkout's ``fhir4ds`` first, then ``rt_a``.

    The examples directory alone (PR #136 before this fix) lets the subprocess import whichever
    ``fhir4ds`` is installed on the machine instead of the one under test - the WP-71 defect,
    which #141 closed for ``rt_b``. The inherited ``PYTHONPATH`` stays, after the checkout.
    """
    pythonpath = os.pathsep.join([str(REPO_ROOT), str(ROOT), os.environ.get("PYTHONPATH", "")])
    return {**os.environ, "PYTHONPATH": pythonpath.rstrip(os.pathsep), "TZ": "UTC"}


def prepare_command(out: Path) -> list[str]:
    """The entry point as the README runs it on the committed tutorial tier."""
    return [
        sys.executable, "-m", "rt_a.prepare", "--dataset-root", str(FIXTURE), "--tier", "tutorial",
        "--out", str(out), "--skip-claims", *[a for pid in PATIENTS for a in ("--patient", pid)],
    ]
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
    # the checkout's own expansions: a fact the sources decide is a value, not a null (review F-05)
    expansions = gold.checkout_valuesets(ROOT.parents[1])
    assert gold.valueset_status(expansions)["known"] == 35 and gold.valueset_status(expansions)["unknown"] == []  # every suite value set has an expansion here
    again = gold.derive(rows, resources, sorted(PATIENTS), expansions, committed["defects"], repo_root=ROOT.parents[1])
    assert again == committed and digest.digest_of(again) == prepared["gold_digest"]
    # the same derivation on the corrupted variant keeps the populations (every impact is none)
    corrupted = variants.apply_defects(digest.load_bundles(FIXTURE / "fhir"), sorted(PATIENTS), variants.load_defects(ROOT / "scenarios" / "defects.json"))[0]
    assert gold.populations(digest.resources_of(corrupted), sorted(PATIENTS), expansions)["CMS50"]["counts"] == committed["populations"]["CMS50"]["counts"]
    legs = committed["populations"]
    assert [r["qualifying_encounter"] for r in legs["CMS125"]["per_patient"]] == [False, False, False]
    assert [r["has_encounter_in_period"] for r in legs["CMS50"]["per_patient"]] == [False, False, False]
    assert [r["mammography_in_window"] for r in legs["CMS125"]["per_patient"]] == [False, False, False]
    for measure in ("CMS69", "CMS130", "CMS124"):  # three male patients aged 11 to 30: no qualifying encounter at 18 or more, under 46, the wrong sex
        assert legs[measure]["counts"] == {"initial_population": 0, "denominator": 0, "numerator": 0, "denominator_exclusions": None}
    assert committed["facts"]["top_level_service_requests"] == 0 and committed["facts"]["contained_service_requests"] == 23


def test_the_eligibility_delivery_removes_exactly_the_rows_its_rule_names():
    """Review F-04: the filter keys on START_DATE (Synthea v4), so the variant really differs."""
    full = digest.read_csv_rows(FIXTURE / "csv" / "payer_transitions.csv")
    kept = digest.read_csv_rows(FIXTURE / "variants" / "delivery_eligibility" / "csv" / "payer_transitions.csv")
    start = full[0].index("START_DATE")
    early = [r for r in full[1:] if r[start] < "2012-01-01"]
    assert full[0] == kept[0] == kept[0] and [r for r in full[1:] if r[start] >= "2012-01-01"] == kept[1:]
    assert len(early) == 16 and len(kept) - 1 == len(full) - 1 - len(early)
    tree = lambda name: digest.tree_digest(FIXTURE / "variants" / name / "csv")["sha256"]  # noqa: E731
    assert len({tree("delivery_1"), tree("delivery_2"), tree("delivery_eligibility"), tree("delivery_missing_table")}) == 4
    assert digest.tree_digest(FIXTURE / "variants" / "delivery_retry" / "retry" / "csv")["sha256"] == tree("delivery_1")  # the retry is the valid feed


def test_materialise_variant_refuses_to_touch_the_clean_tier(tmp_path):
    """Review F-14: a wrong destination must never delete the committed fixtures."""
    from rt_a.prepare import materialise_variant

    base = tmp_path / "tier" / "fhir"
    base.mkdir(parents=True)
    (base / "a.json").write_text("{}")
    for bad in (base, base.parent, tmp_path):
        with pytest.raises(ValueError, match="overlaps"):
            materialise_variant(base, FIXTURE / "variants" / "corrupted", bad)
    assert (base / "a.json").is_file()
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "mine.txt").write_text("x")
    with pytest.raises(ValueError, match="not a materialised variant"):
        materialise_variant(base, FIXTURE / "variants" / "corrupted", tmp_path / "busy")
    assert (tmp_path / "busy" / "mine.txt").is_file()


def test_a_generator_layout_root_resolves_to_its_output_directory(tmp_path):
    """`rt_a.generate` writes <root>/output/{csv,fhir}; prepare and the runner accept that and a direct layout."""
    from rt_a.prepare import resolve_dataset_root

    for layout in ((tmp_path / "generated", "output"), (tmp_path / "prepared" / "source", "")):
        base = tmp_path / layout[0]
        ((base / layout[1]) if layout[1] else base).mkdir(parents=True)
        for name in ("csv", "fhir"):
            ((base / layout[1]) / name if layout[1] else base / name).mkdir()
        assert resolve_dataset_root(base) == (base / layout[1] if layout[1] else base)
    (tmp_path / "empty").mkdir()
    with pytest.raises(FileNotFoundError, match="output/csv/"):
        resolve_dataset_root(tmp_path / "empty")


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
        prepare_command(tmp_path / "out"),
        capture_output=True,
        text=True,
        check=False,
        env=entry_point_env(),
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    prepared = json.loads((tmp_path / "out" / "prepared.json").read_text())
    assert prepared["crosswalk"]["skipped"] and prepared["gold_digest"] == digest.digest_of(json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text()))


def test_the_entry_point_subprocess_imports_the_fhir4ds_the_tests_import(tmp_path, monkeypatch):
    """With another copy of ``fhir4ds`` on the inherited PYTHONPATH, the checkout under test wins.

    Fails if ``entry_point_env`` ever drops the repository root again: the shadow copy, or an
    installed one, would then answer instead.
    """
    import fhir4ds

    shadow = tmp_path / "shadow" / "fhir4ds"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("__version__ = '0.0.0-shadow'\n")
    monkeypatch.setenv("PYTHONPATH", str(shadow.parent))
    proc = subprocess.run(
        [sys.executable, "-c", "import fhir4ds, rt_a.prepare; print(fhir4ds.__file__)"],
        capture_output=True, text=True, check=True, env=entry_point_env(), cwd=tmp_path,
    )
    assert Path(proc.stdout.strip()).resolve() == Path(fhir4ds.__file__).resolve()
    # and the entry point itself still runs under that environment, from any working directory
    run = subprocess.run(
        prepare_command(tmp_path / "out"),
        capture_output=True, text=True, check=False, env=entry_point_env(), cwd=tmp_path,
    )
    assert run.returncode == 0, run.stderr[-800:]
