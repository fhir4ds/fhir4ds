"""The two independent CMS sources, offline, on committed slices of the real files."""

import json
from collections import Counter
from pathlib import Path

import pytest
from rt_b import bcda, desynpuf

ROOT = Path(__file__).resolve().parents[1]
DESYNPUF = ROOT / "fixtures" / "desynpuf_inpatient_tutorial"
BCDA = ROOT / "fixtures" / "bcda_v3_tutorial"

pytestmark = pytest.mark.integration


def test_desynpuf_slice_agrees_with_the_independent_derivation(tmp_path):
    result = desynpuf.run_desynpuf(DESYNPUF, tmp_path)
    assert result["accepted"] and result["exit_code"] == 0
    assert result["unaccounted"] == 0
    assert all(c["agrees"] for c in result["independent_derivation_agrees"]), result["independent_derivation_agrees"]
    assert result["disagreements"] == [] and result["patient_isolation_violations"] == [] and result["version_isolation_violations"] == []
    # the count the loader reports against the lines actually on disk (review CR-006)
    assert result["loaded_resources"] == result["resources_on_disk"]
    assert all(result["reports_read"].values()) and result["preflight_exit_code"] == 0


def test_desynpuf_keeps_the_older_code_systems_and_dates(tmp_path):
    result = desynpuf.run_desynpuf(DESYNPUF, tmp_path)
    eobs = [json.loads(line) for line in (tmp_path / "ndjson" / "ExplanationOfBenefit.ndjson").read_text().splitlines() if line.strip()]
    systems = {c["system"] for e in eobs for d in e.get("diagnosis", []) for c in d["diagnosisCodeableConcept"]["coding"]}
    assert systems == {"http://hl7.org/fhir/sid/icd-9-cm"}
    codes = {c["code"] for e in eobs for d in e.get("diagnosis", []) for c in d["diagnosisCodeableConcept"]["coding"]}
    assert all("." not in code for code in codes)
    period = eobs[0]["billablePeriod"]
    assert len(period["start"]) == 10 and period["start"][4] == "-"
    assert eobs[0]["type"]["coding"][0]["code"] == "institutional"
    assert desynpuf.UNSUPPORTED_FIELDS and any(f["field"].startswith("total_submitted") for f in result["unsupported_fields"])


def test_desynpuf_records_the_profile_coverage_gaps_rather_than_claiming_them(tmp_path):
    result = desynpuf.run_desynpuf(DESYNPUF, tmp_path)
    statuses = {item["status"] for item in result["profile_coverage"]}
    assert statuses == {"mapped", "unsupported"}
    assert any(item["element"] == "profile-validation" and "was not performed" in item["note"] for item in result["profile_coverage"])


def test_desynpuf_expected_figures_match_a_second_count_made_with_the_csv_module():
    """A second, different count over the same files (review CR-011)."""
    expected = desynpuf.derive_expected(DESYNPUF)
    import csv

    with (DESYNPUF / desynpuf.INPATIENT).open(newline="") as handle:
        segment_one = [r for r in csv.DictReader(handle) if r["SEGMENT"] == "1"]
    assert expected["claims"]["value"] == len(segment_one) == 2 and expected["claims_with_several_segments"]["value"] == 1
    assert expected["claimants_missing_from_beneficiary_file"]["value"] == 0
    assert expected["claimants"]["value"] == expected["beneficiaries"]["value"] == 2


def test_desynpuf_slices_keep_every_column(tmp_path):
    written = desynpuf.slice_sample(DESYNPUF, tmp_path)
    assert written == {desynpuf.INPATIENT: 3, desynpuf.BENEFICIARY: 2}
    assert len(desynpuf.read_rows(tmp_path / desynpuf.INPATIENT)[0]) == 81
    assert len(desynpuf.read_rows(tmp_path / desynpuf.BENEFICIARY)[0]) == 32


def _on_disk(sample_dir: Path):
    lines = [json.loads(line) for name in bcda.STATIC_FILES for line in (sample_dir / name).read_text().splitlines() if line.strip()]
    return len(lines), dict(sorted(Counter(r["resourceType"] for r in lines).items()))


def test_bcda_static_sample_loads_exactly_through_the_public_loader(tmp_path):
    static = bcda.import_static(BCDA, tmp_path / "bcda.duckdb")
    assert bcda.static_ok(static)
    total, by_type = _on_disk(BCDA)
    assert static["by_type"] == by_type and sum(static["by_type"].values()) == total
    assert static["patients"] == by_type["Patient"] == 3
    assert all(p.startswith("http://hl7.org/fhir/us/carin-bb/StructureDefinition/C4BB-ExplanationOfBenefit-") for p in static["profiles_on_eob"])


def test_bcda_slice_keeps_only_resources_of_the_chosen_patients(tmp_path):
    written = bcda.slice_static(BCDA, tmp_path, patient_count=1)
    static = bcda.import_static(tmp_path, tmp_path / "s.duckdb")
    total, by_type = _on_disk(tmp_path)
    assert written["v3_Patient.ndjson"] == static["patients"] == 1 and bcda.static_ok(static)
    assert static["by_type"] == by_type and sum(static["by_type"].values()) == total


def test_the_sandbox_step_never_addresses_production_and_names_its_blocker(tmp_path, monkeypatch):
    monkeypatch.delenv(bcda.CLIENT_ID, raising=False)
    monkeypatch.delenv(bcda.CLIENT_SECRET, raising=False)
    blocked = bcda.sandbox(tmp_path)
    assert blocked == {"environment": "sandbox", "ran": False, "status": "blocked", "blocker": "not set in the environment: BCDA_CLIENT_ID, BCDA_CLIENT_SECRET"}
    # With credentials present the command it issues is pinned to the sandbox.
    seen: list[list[str]] = []
    monkeypatch.setenv(bcda.CLIENT_ID, "not-a-real-id")
    monkeypatch.setenv(bcda.CLIENT_SECRET, "not-a-real-secret")
    monkeypatch.setattr(bcda, "run_cli", lambda args: (seen.append(args), (2, "", "stub: no network in tests"))[1])
    report = bcda.sandbox(tmp_path)
    assert report["ran"] and report["exit_code"] == 2
    assert seen[0][:4] == ["bcda", "sync", "--environment", "sandbox"]
    assert seen[1][:5] == ["bcda", "jobs", "--environment", "sandbox", "--limit"]
    assert all("--environment" in args and args[args.index("--environment") + 1] == "sandbox" for args in seen)
    assert not any("production" in " ".join(args) for args in seen)
    assert "not-a-real-secret" not in json.dumps(report)
