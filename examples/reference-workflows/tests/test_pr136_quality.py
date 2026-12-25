"""PR136-R02: the quality stage verifies the PUBLISHED overlay and repair log, not their description.

Each case reproduces on a scratch copy of the committed tutorial what the review found on the PR head
(evidence/before.md): a mutated overlay file behind unchanged metadata, a changed repair operation, an
omitted delivery variant, an unexpected overlay file — all four used to pass.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
GOLD = ROOT / "expected" / "gold" / "tutorial.json"

pytestmark = pytest.mark.integration


def _load():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", ROOT / "run_reference_workflows.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load()


def _failed(runner, copy, out, name, *substrings):
    stage = runner.Stage("quality", "test")
    runner.run_quality(copy, "tutorial", GOLD, out, stage)
    stage.finish()
    failed = [c["name"] for c in stage.checks if not c["ok"]]
    assert stage.status == "failed", failed
    for substring in substrings:
        assert any(substring in check for check in failed), (substring, failed)
    return failed


def _overlay_file(copy, index=0):
    return sorted((copy / "variants" / "corrupted" / "fhir").glob("*.json"))[index]


def test_the_unmodified_tutorial_passes_the_published_variant_checks(runner, tmp_path):
    stage = runner.Stage("quality", "test")
    runner.run_quality(FIXTURE, "tutorial", GOLD, tmp_path, stage)
    stage.finish()
    assert stage.status == "ran", [c["name"] for c in stage.checks if not c["ok"]]
    names = [c["name"] for c in stage.checks]
    assert {"the published corrupted overlay IS what the defects produce", "...and has the digest its variant.json declares", "applying the repairs to the PUBLISHED overlay restores the clean content", "every required variant is present (corrupted, repaired, delivery_1, delivery_2, delivery_retry, delivery_out_of_order, delivery_eligibility, delivery_missing_table)"} <= set(names)


def test_an_overlay_file_mutated_behind_unchanged_metadata_fails(runner, tmp_path):
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    path = _overlay_file(copy)
    document = json.loads(path.read_text())
    document["entry"][0]["resource"]["id"] = "tampered-id"
    path.write_text(json.dumps(document))
    _failed(runner, copy, tmp_path / "out", "tampered", "the published corrupted overlay IS what the defects produce", "...and has the digest its variant.json declares", "applying the repairs to the PUBLISHED overlay")


def test_an_overlay_file_reverted_to_the_clean_content_fails(runner, tmp_path):
    """A file listed as changed whose content is the clean one: the overlay no longer differs where it says it does."""
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    shutil.copyfile(copy / "fhir" / _overlay_file(copy).name, _overlay_file(copy))
    _failed(runner, copy, tmp_path / "out", "reverted", "every overlay file differs from the clean file it replaces", "the published corrupted overlay IS what the defects produce")


def test_a_changed_repair_operation_fails(runner, tmp_path):
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    path = copy / "variants" / "repaired" / "repair_log.json"
    document = json.loads(path.read_text())
    document["operations"][0]["repair"] = "do nothing"
    path.write_text(json.dumps(document))
    _failed(runner, copy, tmp_path / "out", "repair", "the published repair operations are the inverse of each defect")


def test_a_repair_log_naming_another_digest_fails(runner, tmp_path):
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    path = copy / "variants" / "repaired" / "repair_log.json"
    document = json.loads(path.read_text())
    document["digest"] = "0" * 64
    path.write_text(json.dumps(document))
    _failed(runner, copy, tmp_path / "out", "digest", "the published repair log names the clean digest")


def test_an_omitted_delivery_variant_fails_instead_of_being_skipped(runner, tmp_path):
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    shutil.rmtree(copy / "variants" / "delivery_1")
    failed = _failed(runner, copy, tmp_path / "out", "delivery", "every required variant is present")
    assert all("delivery_1 is the tier's CSV" not in name for name in failed)  # its dependent checks do not run


def test_an_omitted_delivery_variant_fails_the_whole_run(runner, tmp_path):
    copy = tmp_path / "dr" / "tutorial" / "source"
    shutil.copytree(FIXTURE, copy)
    shutil.rmtree(copy / "variants" / "delivery_2")
    # the scratch copy stands where the manifest's data-root tiers live (the committed tutorial is read from the repository)
    manifest = json.loads((ROOT / "datasets" / "manifest.json").read_text())
    manifest["tiers"]["tutorial"]["location"] = "data_root"
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest))
    out = tmp_path / "out"
    code = runner.main(["--tier", "tutorial", "--out", str(out), "--stages", "quality", "--data-root", str(tmp_path / "dr"), "--manifest", str(manifest_path)])
    quality = next(s for s in json.loads((out / "run_manifest.json").read_text())["stages"] if s["name"] == "quality")
    assert code == 1 and quality["status"] == "failed" and "every required variant is present" in quality["reason"]


def test_an_unexpected_overlay_file_fails(runner, tmp_path):
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    shutil.copyfile(_overlay_file(copy), copy / "variants" / "corrupted" / "fhir" / "extra.json")
    _failed(runner, copy, tmp_path / "out", "extra", "the overlay holds exactly the files its variant.json says changed", "no overlay file is unexpected")


def test_a_missing_overlay_is_a_failed_check_not_a_fall_through_to_gold(runner, tmp_path):
    copy = tmp_path / "tier"
    shutil.copytree(FIXTURE, copy)
    shutil.rmtree(copy / "variants" / "corrupted")
    stage = runner.Stage("quality", "test")
    runner.run_quality(copy, "tutorial", GOLD, tmp_path / "out", stage)
    stage.finish()
    assert stage.status == "failed" and "the published corrupted overlay exists" in [c["name"] for c in stage.checks if not c["ok"]]
    assert any(c["name"] == "the committed gold equals what the sources derive" for c in stage.checks)
