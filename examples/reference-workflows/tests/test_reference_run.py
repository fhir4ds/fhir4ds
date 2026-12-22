"""The single entry point on the committed fixture: ingestion, identity, snapshot."""

import json
from pathlib import Path

import pytest
from rt_b import reference_run

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
EXPECTED = json.loads((ROOT / "expected" / "synthea_v4_tutorial.json").read_text())

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """Two independent runs of the same input, each in its own directory."""
    summaries = []
    for index in (1, 2):
        out = tmp_path_factory.mktemp(f"ref{index}")
        summaries.append((reference_run.reference_run(FIXTURE, out), out))
    return summaries


@pytest.fixture(scope="module")
def summary(runs):
    return runs[0][0]


def test_the_run_passes_every_check(summary):
    assert summary["ok"] is True, summary["problems"]


def test_crosswalk_links_every_claims_patient_to_a_clinical_patient(summary):
    assert summary["identity"]["crosswalk_linked"] == EXPECTED["beneficiaries"]["value"]
    assert not any(p.startswith("linkage/crosswalk") for p in summary["problems"])


def test_no_pair_that_is_not_a_duplicate_is_linked(summary):
    for step in ("matching", "dedup"):
        assert summary["identity"][step]["precision"] == 1.0, step


def test_recall_is_reported_with_its_denominators(summary):
    """Recall is a measurement of the tools, reported rather than promised."""
    matching, dedup = summary["identity"]["matching"], summary["identity"]["dedup"]
    assert matching["duplicate_pairs"] > 0 and matching["non_duplicate_pairs"] > 0
    assert 0.0 < matching["recall"] <= 1.0 and 0.0 < dedup["recall"] <= 1.0
    assert dedup["labeled_clusters"] > 0 and dedup["labeled_negatives"] > 0


def test_every_miss_is_explained_by_its_seed_kind(runs):
    from rt_b import identity, synthea

    clinical = [r for r in synthea.read_fhir_directory(FIXTURE / "fhir") if r.get("resourceType") == "Patient"]
    _, seeds = identity.seed_duplicates(clinical)
    report = json.loads((runs[0][1] / "linkage" / "linkage_report.json").read_text())
    assert {m["kind"] for m in report["matching"]["misses"]} <= {s["kind"] for s in seeds}
    assert report["dedup"]["misses"] == [] or all("kind" in m for m in report["dedup"]["misses"])


def test_two_independent_runs_produce_the_same_snapshot_digests(runs):
    first, second = runs[0][0], runs[1][0]
    assert first["snapshot_digests"] == second["snapshot_digests"]
    assert first["identity"] == second["identity"]


def test_snapshot_contains_clinical_claims_and_linkage_with_file_hashes(runs):
    snapshot = runs[1][1] / "snapshot"
    manifest = json.loads((snapshot / "manifest.json").read_text())
    groups = {name.split("/")[0] for name in manifest["files"]}
    assert groups == {"clinical", "claims", "linkage"}
    assert all(len(entry["sha256"]) == 64 for entry in manifest["files"].values())
    assert (snapshot / "linkage" / "Linkage.ndjson").is_file()
    lines = (snapshot / "linkage" / "Linkage.ndjson").read_text().splitlines()
    linkage = [json.loads(line) for line in lines if line.strip()]
    assert linkage and all(r["resourceType"] == "Linkage" and len(r["item"]) == 2 for r in linkage)
    # One Linkage per crosswalk row, plus whatever the matcher linked.
    assert len(linkage) >= EXPECTED["beneficiaries"]["value"]
