"""The single entry point on the committed fixture: ingestion, identity, snapshot."""

import json
from pathlib import Path

import pytest
from rt_b import reference_run

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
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
    # Every miss names two ids, and one of them is a seeded duplicate of the stated kind.
    seeded_by_id = {s["duplicate"]: s for s in seeds}
    for miss in report["matching"]["misses"]:
        hit = [seeded_by_id[i] for i in miss["pair"] if i in seeded_by_id]
        assert len(hit) == 1 and hit[0]["kind"] == miss["kind"] and hit[0]["original"] in miss["pair"]
    assert {m["kind"] for m in report["matching"]["misses"]} < {s["kind"] for s in seeds}
    record_seeds = json.loads((runs[0][1] / "linkage" / "linkage" / "seeds.json").read_text())["records"]
    record_ids = {s["duplicate"] for s in record_seeds}
    for miss in report["dedup"]["misses"]:
        assert any(i in record_ids for i in miss["pair"])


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
    # One Linkage per crosswalk row, and nothing about the benchmark's seeded patients.
    assert len(linkage) == EXPECTED["beneficiaries"]["value"]
    seeds = json.loads((snapshot / "linkage" / "seeds.json").read_text())["patients"]
    assert not any(s["duplicate"] in json.dumps(linkage) for s in seeds)
    assert manifest["verified"] is True


def entry_point_env() -> dict[str, str]:
    """A subprocess environment: the checkout under test first, then the workflows package.

    ``rt_b`` alone would let the subprocess import whichever ``fhir4ds`` is
    installed instead of the one the tests import.
    """
    import os

    pythonpath = os.pathsep.join([str(REPO_ROOT), str(ROOT), os.environ.get("PYTHONPATH", "")])
    return {**os.environ, "PYTHONPATH": pythonpath.rstrip(os.pathsep)}


def test_an_entry_point_subprocess_imports_the_fhir4ds_the_tests_import(tmp_path, monkeypatch):
    """From any working directory, with another copy ahead in the inherited PYTHONPATH:
    the checkout wins."""
    import subprocess
    import sys

    import fhir4ds

    shadow = tmp_path / "shadow" / "fhir4ds"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("__version__ = '0.0.0-shadow'\n")
    monkeypatch.setenv("PYTHONPATH", str(shadow.parent))
    proc = subprocess.run(
        [sys.executable, "-c", "import fhir4ds; print(fhir4ds.__file__)"],
        capture_output=True, text=True, check=True, env=entry_point_env(), cwd=tmp_path,
    )
    assert Path(proc.stdout.strip()).resolve() == Path(fhir4ds.__file__).resolve()


@pytest.mark.parametrize(
    ("module", "extra"),
    [
        ("rt_b.reference_run", ["--dataset-root", str(FIXTURE), "--out", "{out}"]),
        ("rt_b.run", ["--dataset-root", str(FIXTURE), "--out", "{out}", "--scenario", "first_delivery"]),
        ("rt_b.derive_expected", ["--dataset-root", str(FIXTURE), "--out", "{out}/expected.json"]),
    ],
)
def test_the_command_line_entry_points_run_and_exit_zero(module, extra, tmp_path):
    """The documented commands, run the way the README says: as a module in a subprocess."""
    import subprocess
    import sys

    args = [a.format(out=str(tmp_path)) for a in extra]
    env = entry_point_env()
    proc = subprocess.run([sys.executable, "-m", module, *args], capture_output=True, text=True, check=False, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_entry_point_exits_non_zero_and_names_each_problem(tmp_path):
    """A dataset with one claim removed from the expected facts is not detectable by the
    entry point (it derives nothing), but a broken feed is: a claim row whose patient has
    no beneficiary row leaves the count of patients short, which the reconciliation reports."""
    import shutil
    import subprocess
    import sys

    broken_root = tmp_path / "broken"
    shutil.copytree(FIXTURE, broken_root)
    lines = (broken_root / "csv" / "patients.csv").read_text().splitlines()
    (broken_root / "csv" / "patients.csv").write_text("\n".join(lines[:-1]) + "\n")
    proc = subprocess.run(
        [sys.executable, "-m", "rt_b.run", "--dataset-root", str(broken_root), "--out", str(tmp_path / "o"), "--scenario", "first_delivery"],
        capture_output=True, text=True, check=False, env=entry_point_env(),
    )
    assert proc.returncode == 1
    assert "PROBLEM first_delivery/delivery-1" in proc.stdout and "unaccounted" in proc.stdout
