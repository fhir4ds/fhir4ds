"""The five findings of the external review of PR #128, each as a failing-first test.

PR128-R01 seeded matcher Linkages in the published snapshot, R02 the import gate
left out of the combined verdict, R03 a previous snapshot destroyed before the
replacement is validated, R04 a scenario subset certifying an empty import,
R05 silently accepted crosswalk ambiguities. Expected values are read from the
source files (``expected/``) or built from the test's own inputs, never from
engine output.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path

import pytest
from rt_b import identity, reconcile, reference_run, synthea
from rt_b import linkage as linkage_step
from rt_b import run as runner

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
EXPECTED = json.loads((ROOT / "expected" / "synthea_v4_tutorial.json").read_text())

pytestmark = pytest.mark.integration


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _patients(resources: list[dict]) -> list[dict]:
    return [r for r in resources if r.get("resourceType") == "Patient"]


def _references(linkage: dict) -> list[str]:
    return [item["resource"]["reference"] for item in linkage["item"]]


@pytest.fixture(scope="module")
def first_run(tmp_path_factory):
    """One real first delivery on the fixture: its lifecycle report, output and patients."""
    out = tmp_path_factory.mktemp("review")
    report = runner.run_all(FIXTURE, out, ["revision"])
    return report, out


def _clinical_patients() -> list[dict]:
    return _patients(synthea.read_fhir_directory(FIXTURE / "fhir"))


def _claims_patients(out: Path) -> list[dict]:
    return _patients(runner.load_ndjson_dir(runner.first_delivery_dir(out / "work")))


def _lifecycle_from(report: dict, source_out: Path):
    """A stand-in for ``run_all``: the given lifecycle report, and its first delivery copied into
    the new output directory where the later stages read it."""
    def run_all(dataset_root, out, only=None):
        shutil.copytree(
            runner.first_delivery_dir(source_out / "work"), runner.first_delivery_dir(Path(out) / "work"), dirs_exist_ok=True
        )
        return copy.deepcopy(report)

    return run_all


# ---------------------------------------------------------------- PR128-R01


def test_the_published_linkage_file_asserts_only_this_datasets_own_identities(first_run, tmp_path):
    """100 on the smoke100 snapshot were real and 50 were seeds; here the published file
    holds exactly one Linkage per crosswalk row and every reference is a patient of the dataset."""
    _, out = first_run
    linkage_step.run_linkage(FIXTURE, runner.first_delivery_dir(out / "work"), tmp_path / "linkage")
    directory = tmp_path / "linkage" / "linkage"
    published = _rows(directory / "Linkage.ndjson")
    crosswalk = json.loads((directory / "crosswalk.json").read_text())
    assert len(published) == len(crosswalk["linked"]) == EXPECTED["beneficiaries"]["value"]
    clinical = {p["id"] for p in _clinical_patients()}
    claims = {p["id"] for p in _claims_patients(out)}
    assert {
        tuple(sorted(_references(line_))) for line_ in published
    } == {tuple(sorted((f"Patient/{r['clinical_patient_id']}", f"Patient/{r['claims_patient_id']}"))) for r in crosswalk["linked"]}
    assert clinical and claims and not clinical & claims
    assert reference_run.unresolved_linkage_references(published, _clinical_patients() + _claims_patients(out)) == []


def test_the_seeded_match_evidence_stays_in_its_own_test_only_artifact(first_run, tmp_path):
    """The benchmark keeps its Linkage evidence and its metrics; none of it speaks about the snapshot."""
    _, out = first_run
    link = linkage_step.run_linkage(FIXTURE, runner.first_delivery_dir(out / "work"), tmp_path / "linkage")
    directory = tmp_path / "linkage" / "linkage"
    seeds = json.loads((directory / "seeds.json").read_text())
    seeded_ids = {s["duplicate"] for s in seeds["patients"]}
    assert len(seeded_ids) == EXPECTED["beneficiaries"]["value"]
    published = _rows(directory / "Linkage.ndjson")
    assert not any(ref.split("/")[-1] in seeded_ids for line_ in published for ref in _references(line_))
    assert not any("seeded" in line_.get("id", "") for line_ in published)
    matcher_file = directory / linkage_step.SEED_MATCHER_FILE
    assert "test-only" in matcher_file.name
    matcher = _rows(matcher_file)
    assert len(matcher) == link["linkage_resources"]["from_matcher"]
    assert all(line_["resourceType"] == "Linkage" for line_ in matcher)
    # every matcher Linkage is about the benchmark's seeded patients
    assert all(any(ref.split("/")[-1] in seeded_ids for ref in _references(line_)) for line_ in matcher)
    assert link["linkage_resources"]["digest"] == reference_run.reconcile.normalized_digest(published)
    assert 0.0 <= link["matching"]["recall"] <= 1.0 and link["matching"]["duplicate_pairs"] == len(seeds["patients"])


def test_unresolved_item_references_are_found_by_typed_identity():
    resources = [{"resourceType": "Patient", "id": "p1"}, {"resourceType": "Patient", "id": "c1"}]

    def linkage(*refs):
        return {"resourceType": "Linkage", "item": [{"resource": {"reference": r}} for r in refs]}

    ok = linkage("Patient/p1", "Patient/c1")
    assert reference_run.unresolved_linkage_references([ok], resources) == []
    assert reference_run.unresolved_linkage_references([linkage("Patient/p1", "https://h/fhir/Patient/c1")], resources) == []
    bad = [
        linkage("Patient/p1", "Patient/seeded-exact-copy-p1"),
        linkage("Patient/p1", "Condition/c1"),  # right id, wrong type
        linkage("Patient/p1", "Patient/c1/_history/2"),
        linkage("Patient/p1", "c1"),
        {"resourceType": "Linkage", "item": [{"resource": {}}]},
    ]
    found = reference_run.unresolved_linkage_references(bad, resources)
    assert [f["reference"] for f in found] == [
        "Patient/seeded-exact-copy-p1", "Condition/c1", "Patient/c1/_history/2", "c1", None,
    ]
    assert found[0] == {"linkage": 0, "item": 1, "reference": "Patient/seeded-exact-copy-p1"}


def test_a_linkage_item_that_does_not_resolve_fails_the_verdict_and_publishes_nothing(first_run, tmp_path, monkeypatch):
    report, out0 = first_run
    out = tmp_path / "o"
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(report, out0))
    assert reference_run.reference_run(FIXTURE, out)["ok"] is True
    manifest = out / "snapshot" / "manifest.json"
    good = manifest.read_bytes()

    real = linkage_step.crosswalk_linkages
    leaked = lambda crosswalk: [*real(crosswalk), {  # noqa: E731
        "resourceType": "Linkage",
        "item": [{"resource": {"reference": "Patient/seeded-exact-copy-x"}}, {"resource": {"reference": "Patient/p1"}}],
    }]
    monkeypatch.setattr(linkage_step, "crosswalk_linkages", leaked)
    summary = reference_run.reference_run(FIXTURE, out)
    assert summary["ok"] is False
    assert any(p.startswith("snapshot: not published") and "Patient/seeded-exact-copy-x" in p for p in summary["problems"]), summary["problems"]
    assert manifest.read_bytes() == good
    assert not list(out.glob(".snapshot.*"))


# ---------------------------------------------------------------- PR128-R02


@pytest.mark.parametrize(
    ("failure", "named"),
    [("digest", "differs from the files"), ("ids", "other resource ids"), ("unavailable", "unavailable")],
)
def test_a_failed_import_gate_fails_the_combined_verdict(first_run, tmp_path, monkeypatch, failure, named):
    report, out0 = first_run
    lifecycle = copy.deepcopy(report)
    if failure == "unavailable":
        lifecycle["ndjson_import"] = {**lifecycle["ndjson_import"], "unavailable": "the NDJSON files hold no resources"}
    else:
        lifecycle["ndjson_import"][f"{failure}_equal"] = False
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(lifecycle, out0))
    out = tmp_path / "o"
    summary = reference_run.reference_run(FIXTURE, out)
    assert summary["ok"] is False
    # the same problems the standalone entry point exits on, neither more nor fewer for this check
    assert [p for p in summary["problems"] if p.startswith("ndjson_import")] == [
        p for p in runner.lifecycle_problems(lifecycle) if p.startswith("ndjson_import")
    ]
    assert named in " ".join(summary["problems"])
    if failure == "unavailable":
        # nothing was verified, so nothing downstream of it is run or published
        assert summary["reports"]["snapshot"] is None and summary["identity"] is None
        assert [p for p in summary["problems"] if p.startswith("ndjson_import")] == [
            f"ndjson_import: unavailable, {lifecycle['ndjson_import']['unavailable']}"
        ]
        assert any(p.startswith("linkage, snapshot: not run") for p in summary["problems"])
    else:
        # produced, but not certified
        assert summary["reports"]["snapshot"] == "snapshot/manifest.json"
        assert json.loads((out / "snapshot" / "manifest.json").read_text())["verified"] is False
    assert summary["ndjson_import"] == lifecycle["ndjson_import"]


def test_each_import_failure_is_its_own_problem(first_run):
    nominal = copy.deepcopy(first_run[0]["ndjson_import"])
    assert runner.import_problems(nominal) == []
    for field, expected in (
        ("digest_equal", ["ndjson_import: a fresh database loaded from the NDJSON differs from the files"]),
        ("ids_equal", ["ndjson_import: a fresh database loaded from the NDJSON holds other resource ids than the files"]),
    ):
        broken = {**nominal, field: False}
        assert runner.import_problems(broken) == expected


def test_the_combined_entry_point_exits_non_zero_and_names_a_failed_import_gate(first_run, tmp_path, monkeypatch, capsys):
    lifecycle, out0 = copy.deepcopy(first_run[0]), first_run[1]
    lifecycle["ndjson_import"]["digest_equal"] = False
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(lifecycle, out0))
    out = tmp_path / "o"
    assert reference_run.main(["--dataset-root", str(FIXTURE), "--out", str(out)]) == 1
    assert "PROBLEM ndjson_import" in capsys.readouterr().out
    assert json.loads((out / "summary.json").read_text())["ok"] is False


def test_an_absent_or_empty_import_artifact_is_unavailable_never_equal(tmp_path):
    missing = runner.import_isolation(tmp_path / "absent", tmp_path)
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty_file = tmp_path / "blank"
    empty_file.mkdir()
    (empty_file / "Patient.ndjson").write_text("\n")
    for state, reason in (
        (missing, "no NDJSON directory"),
        (runner.import_isolation(empty_dir, tmp_path), "no NDJSON files"),
        (runner.import_isolation(empty_file, tmp_path), "hold no resources"),
    ):
        assert state["unavailable"] and reason in state["unavailable"]
        assert state["ids_equal"] is False and state["digest_equal"] is False
        assert any(reason in p for p in runner.import_problems(state))
    assert runner.import_problems(missing)[0].startswith("ndjson_import: unavailable")


# ---------------------------------------------------------------- PR128-R03


def _dataset(tmp_path: Path) -> dict[str, Path]:
    """One clinical Patient, one claims Patient, one Linkage between them."""
    ds = tmp_path / "ds"
    (ds / "fhir").mkdir(parents=True)
    (ds / "fhir" / "p.json").write_text(json.dumps({"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "Patient", "id": "p1"}}]}))
    claims = tmp_path / "claims"
    claims.mkdir()
    (claims / "Patient.ndjson").write_text(json.dumps({"resourceType": "Patient", "id": "c1"}) + "\n")
    linkage = tmp_path / "linkage" / "linkage"
    linkage.mkdir(parents=True)
    (linkage / "Linkage.ndjson").write_text(json.dumps(
        {"resourceType": "Linkage", "item": [{"resource": {"reference": "Patient/c1"}}, {"resource": {"reference": "Patient/p1"}}]}
    ) + "\n")
    (linkage / "crosswalk.json").write_text(json.dumps({"linked": [{"claims_patient_id": "c1", "beneficiary_id": "p1", "clinical_patient_id": "p1"}]}) + "\n")
    (linkage / "seeds.json").write_text('{"patients": [], "records": []}\n')
    return {"dataset_root": ds, "claims_ndjson": claims, "linkage_out": tmp_path / "linkage", "dest": tmp_path / "snapshot"}


def _listing(directory: Path) -> dict[str, bytes]:
    return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


def test_a_good_snapshot_is_complete_and_verified(tmp_path):
    paths = _dataset(tmp_path)
    manifest = reference_run.build_snapshot(verified=True, **paths)
    assert manifest["verified"] is True
    assert manifest["counts"] == {
        "clinical_resources": 1, "clinical_patients": 1, "claims_resources": 1,
        "claims_explanation_of_benefits": 0, "linkages": 1,
    }
    assert manifest["linkage"] == {"available": True, "crosswalk_linked": 1, "unresolved_item_references": 0}
    assert set(manifest["files"]) == {"clinical/p.json", "claims/Patient.ndjson", "linkage/Linkage.ndjson", "linkage/crosswalk.json", "linkage/seeds.json"}
    assert manifest["files"]["clinical/p.json"]["sha256"] == reference_run._sha256(tmp_path / "snapshot" / "clinical" / "p.json")
    assert not list(tmp_path.glob(".snapshot.*"))


@pytest.mark.parametrize("failure", ["missing_linkage", "malformed_bundle", "copy_failure", "empty_claims", "dangling_reference"])
def test_a_failed_replacement_leaves_the_previous_complete_snapshot(tmp_path, monkeypatch, failure):
    paths = _dataset(tmp_path)
    reference_run.build_snapshot(verified=True, **paths)
    before = _listing(paths["dest"])
    assert "manifest.json" in before
    linkage = paths["linkage_out"] / "linkage"
    if failure == "missing_linkage":
        (linkage / "Linkage.ndjson").unlink()
    elif failure == "malformed_bundle":
        (paths["dataset_root"] / "fhir" / "p.json").write_text('{"entry": [{"resource": {"resourceType": "Pat')
    elif failure == "copy_failure":
        real = shutil.copyfile

        def failing(source, target, *a, **k):
            if Path(target).parent.name == "claims":
                raise OSError("No space left on device")
            return real(source, target, *a, **k)

        monkeypatch.setattr(reference_run.shutil, "copyfile", failing)
    elif failure == "empty_claims":
        (paths["claims_ndjson"] / "Patient.ndjson").write_text("")
    else:
        (linkage / "Linkage.ndjson").write_text(json.dumps(
            {"resourceType": "Linkage", "item": [{"resource": {"reference": "Patient/seeded-exact-copy-p1"}}, {"resource": {"reference": "Patient/p1"}}]}
        ) + "\n")

    with pytest.raises(reference_run.SnapshotError) as raised:
        reference_run.build_snapshot(verified=True, **paths)
    message = {
        "missing_linkage": "left no Linkage.ndjson",
        "malformed_bundle": "could not be staged",
        "copy_failure": "could not be staged",
        "empty_claims": "no claims resources",
        "dangling_reference": "not resources of this snapshot",
    }[failure]
    assert message in str(raised.value)
    assert _listing(paths["dest"]) == before
    assert not list(tmp_path.glob(".snapshot.*"))


def test_a_repeat_run_replaces_the_snapshot_whole(tmp_path):
    paths = _dataset(tmp_path)
    first = reference_run.build_snapshot(**paths)
    (paths["dest"] / "leftover-from-an-interrupted-run").write_text("x")
    again = reference_run.build_snapshot(**paths)
    assert again == first
    assert set(_listing(paths["dest"])) == {"manifest.json", "clinical/p.json", "claims/Patient.ndjson", "linkage/Linkage.ndjson", "linkage/crosswalk.json", "linkage/seeds.json"}
    assert not list(tmp_path.glob(".snapshot.*"))


def test_a_failed_swap_puts_the_previous_snapshot_back(tmp_path, monkeypatch):
    paths = _dataset(tmp_path)
    reference_run.build_snapshot(**paths)
    before = _listing(paths["dest"])
    real = Path.rename

    def failing(self, target):
        if self.name == ".snapshot.staging":
            raise OSError("disk full")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", failing)
    with pytest.raises(OSError, match="disk full"):
        reference_run.build_snapshot(**paths)
    assert _listing(paths["dest"]) == before
    assert not list(tmp_path.glob(".snapshot.*"))


def test_an_interrupted_swap_restores_the_last_good_snapshot_before_building(tmp_path, monkeypatch):
    paths = _dataset(tmp_path)
    reference_run.build_snapshot(**paths)
    before = _listing(paths["dest"])
    # A process died after moving the old snapshot aside and before the new one arrived.
    paths["dest"].rename(tmp_path / ".snapshot.previous")
    assert not paths["dest"].exists()
    reference_run.build_snapshot(**paths)
    assert _listing(paths["dest"]) == before


def test_unsafe_destinations_are_refused_before_anything_is_touched(tmp_path):
    paths = _dataset(tmp_path)
    reference_run.build_snapshot(**paths)
    before = _listing(paths["dest"])
    link = tmp_path / "elsewhere"
    link.symlink_to(paths["dest"])
    for dest, reason in (
        (link, "is a symlink"),
        (paths["claims_ndjson"], "overlaps its input"),
        (paths["dataset_root"] / "fhir" / "snapshot", "overlaps its input"),
        (paths["linkage_out"] / "linkage", "overlaps its input"),
        (tmp_path / "file", "is not a directory"),
        (Path(""), "is not a directory that can hold"),
    ):
        (tmp_path / "file").write_text("x")
        with pytest.raises(reference_run.SnapshotError, match=reason):
            reference_run.build_snapshot(**{**paths, "dest": dest})
        assert not list(tmp_path.glob(".snapshot.*"))
    assert _listing(paths["dest"]) == before
    assert (tmp_path / "file").read_text() == "x"
    assert len(_rows(paths["claims_ndjson"] / "Patient.ndjson")) == 1


def _verified_run_then_failure(report, out0, out, monkeypatch, failure):
    """A verified snapshot in ``out``, then the patch that makes the next run fail."""
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(report, out0))
    assert reference_run.reference_run(FIXTURE, out)["ok"] is True
    if failure == "identity_raises":
        def raising(*a, **k):
            raise ValueError("the identity stage failed")

        monkeypatch.setattr(linkage_step, "run_linkage", raising)
    else:
        lifecycle = copy.deepcopy(report)
        if failure in ("ids_equal", "digest_equal"):
            lifecycle["ndjson_import"][failure] = False
        else:
            lifecycle["scenarios"][0]["problems"].append("first_delivery/delivery-1: a planted failed check")
        monkeypatch.setattr(runner, "run_all", _lifecycle_from(lifecycle, out0))


@pytest.mark.parametrize("failure", ["identity_raises", "ids_equal", "digest_equal", "scenario_check"])
def test_a_failed_rerun_keeps_the_last_verified_snapshot(first_run, tmp_path, monkeypatch, failure):
    """Whatever the failed check - lifecycle, import equality or a raising identity stage - the
    snapshot that was verified stays on disk, and the summary and manifest say where."""
    report, out0 = first_run
    real_linkage = linkage_step.run_linkage
    out = tmp_path / "o"
    _verified_run_then_failure(report, out0, out, monkeypatch, failure)
    good = (out / "snapshot" / "manifest.json").read_bytes()
    kept = out / ".snapshot.previous"
    for _ in (1, 2):  # a second failed rerun replaces only the unverified snapshot
        summary = reference_run.reference_run(FIXTURE, out)
        assert summary["ok"] is False, failure
        assert summary["reports"]["snapshot"] == "snapshot/manifest.json"
        assert summary["previous_snapshot"] == str(kept)
        published = json.loads((out / "snapshot" / "manifest.json").read_text())
        assert published["verified"] is False and published["previous_snapshot"] == str(kept)
        assert (kept / "manifest.json").read_bytes() == good
        assert json.loads(good)["verified"] is True

    with monkeypatch.context() as patched:  # a clean rerun retires the kept one
        patched.setattr(runner, "run_all", _lifecycle_from(report, out0))
        patched.setattr(linkage_step, "run_linkage", real_linkage)
        summary = reference_run.reference_run(FIXTURE, out)
    assert summary["ok"] is True and summary["previous_snapshot"] is None
    assert json.loads((out / "snapshot" / "manifest.json").read_text())["verified"] is True
    assert not kept.exists() and not list(out.glob(".snapshot.*"))


def test_an_interrupted_publish_is_repaired_before_the_lifecycle_is_read(first_run, tmp_path, monkeypatch):
    """A run that never reaches the snapshot (its import is unavailable) still puts the last good
    snapshot back, so the run names a snapshot directory that holds one."""
    report, out0 = first_run
    out = tmp_path / "o"
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(report, out0))
    assert reference_run.reference_run(FIXTURE, out)["ok"] is True
    good = (out / "snapshot" / "manifest.json").read_bytes()
    (out / "snapshot").rename(out / ".snapshot.previous")  # a process died between the two renames

    lifecycle = copy.deepcopy(report)
    lifecycle["ndjson_import"]["unavailable"] = "the NDJSON files hold no resources"
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(lifecycle, out0))
    summary = reference_run.reference_run(FIXTURE, out)
    assert summary["ok"] is False and summary["reports"]["snapshot"] is None and summary["previous_snapshot"] is None
    assert summary["snapshot_restored"] is True
    assert (out / "snapshot" / "manifest.json").read_bytes() == good and not list(out.glob(".snapshot.*"))

    monkeypatch.setattr(runner, "run_all", _lifecycle_from(report, out0))
    assert reference_run.reference_run(FIXTURE, out)["snapshot_restored"] is False


@pytest.mark.parametrize("items", [0, 1])
def test_a_linkage_with_fewer_than_two_items_is_not_published(tmp_path, items):
    paths = _dataset(tmp_path)
    linkage = {"resourceType": "Linkage", "item": [
        {"resource": {"reference": "Patient/c1"}}, {"resource": {"reference": "Patient/p1"}},
    ][:items]}
    (paths["linkage_out"] / "linkage" / "Linkage.ndjson").write_text(json.dumps(linkage) + "\n")
    with pytest.raises(reference_run.SnapshotError, match="fewer than two items"):
        reference_run.build_snapshot(**paths)
    assert not paths["dest"].exists() and not list(tmp_path.glob(".snapshot.*"))


def test_an_unavailable_import_is_one_problem_not_three(first_run):
    """No NDJSON to compare makes both equalities false as well: one cause, one line."""
    state = {**first_run[0]["ndjson_import"], "unavailable": "the NDJSON files in x hold no resources",
             "ids_equal": False, "digest_equal": False}
    assert runner.import_problems(state) == ["ndjson_import: unavailable, the NDJSON files in x hold no resources"]


def test_unavailable_linkage_is_an_explicit_empty_artifact_of_this_run(tmp_path):
    paths = _dataset(tmp_path)
    linkage_dir = paths["linkage_out"] / "linkage"
    (linkage_dir / linkage_step.SEED_MATCHER_FILE).write_text('{"resourceType": "Linkage"}\n')  # stale output of an earlier, complete run
    stale_report = paths["linkage_out"] / "linkage_report.json"
    stale_report.write_text('{"matching": {"precision": 1.0}}\n')
    reference_run._empty_linkage(paths["linkage_out"], "ValueError: boom")
    assert not stale_report.exists()  # the earlier run's report is not reused either
    assert (linkage_dir / "Linkage.ndjson").read_text() == ""
    crosswalk = json.loads((linkage_dir / "crosswalk.json").read_text())
    assert crosswalk["unavailable"] is True and crosswalk["error"] == "ValueError: boom" and crosswalk["linked"] == []
    assert json.loads((linkage_dir / "seeds.json").read_text())["unavailable"] is True
    assert not (linkage_dir / linkage_step.SEED_MATCHER_FILE).exists()
    manifest = reference_run.build_snapshot(**paths)
    assert manifest["linkage"] == {"available": False, "error": "ValueError: boom"}
    assert manifest["verified"] is False


# ---------------------------------------------------------------- PR128-R04


def test_a_scenario_subset_never_omits_the_first_delivery(first_run):
    report, out = first_run
    assert [s["scenario"] for s in report["scenarios"]] == ["first_delivery", "revision"]
    assert report["scenarios_requested"] == ["revision"] and report["required_scenarios"] == ["first_delivery"]
    state = report["ndjson_import"]
    assert state["scenario"] == "first_delivery" and state["delivery_id"] == "delivery-1"
    assert state["unavailable"] is None and state["files"] > 0 and state["loaded"] == state["on_disk"] > 0
    emitted = sum(r["emitted"] for r in report["scenarios"][0]["deliveries"][0]["reconciliation"] if r["table"] in {"beneficiary", "medical_header", "payer", "eligibility"})
    assert state["loaded"] == emitted


def test_an_unknown_scenario_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="unknown scenario"):
        runner.run_all(FIXTURE, tmp_path / "o", ["no_such_scenario"])


def test_a_failed_run_keeps_the_previous_work_and_a_clean_run_retires_it(tmp_path, monkeypatch):
    out = tmp_path / "o"
    runner.run_all(FIXTURE, out, ["first_delivery"])
    good = _listing(runner.first_delivery_dir(out / "work"))
    assert good and not (out / ".work.previous").exists()

    with monkeypatch.context() as patched:
        patched.setattr(runner, "run_cli", lambda args: (2, "", "claims.required-field-nulls"))
        failed = runner.run_all(FIXTURE, out, ["first_delivery"])
    assert runner.lifecycle_problems(failed)
    assert failed["previous_work"] == str(out / ".work.previous")
    assert _listing(runner.first_delivery_dir(out / ".work.previous")) == good  # the earlier evidence survived

    clean = runner.run_all(FIXTURE, out, ["first_delivery"])  # the real CLI again
    assert runner.lifecycle_problems(clean) == []
    assert clean["previous_work"] is None and not (out / ".work.previous").exists()


def test_a_subset_run_produces_a_non_empty_import_and_snapshot(tmp_path, monkeypatch, first_run):
    report, out0 = first_run
    seen = []
    real = _lifecycle_from(report, out0)

    def run_all(dataset_root, out, only=None):
        seen.append(only)
        return real(dataset_root, out, only)

    monkeypatch.setattr(runner, "run_all", run_all)
    out = tmp_path / "o"
    summary = reference_run.reference_run(FIXTURE, out, ["revision"])
    assert seen == [["revision"]]
    assert summary["ok"] is True, summary["problems"]
    claims = runner.load_ndjson_dir(out / "snapshot" / "claims")
    assert len(claims) == summary["snapshot_counts"]["claims_resources"] > 0
    assert {r["resourceType"] for r in claims} == {"ExplanationOfBenefit", "Patient", "Coverage", "Organization"}
    assert json.loads((out / "snapshot" / "manifest.json").read_text())["verified"] is True


def test_a_refused_first_delivery_gates_linkage_and_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "run_cli", lambda args: (2, "", "claims.required-field-nulls"))
    out = tmp_path / "o"
    lifecycle = runner.run_all(FIXTURE, out)
    assert "was refused" in lifecycle["ndjson_import"]["unavailable"]
    assert any(p.startswith("ndjson_import: unavailable") for p in runner.lifecycle_problems(lifecycle))
    assert runner.main(["--dataset-root", str(FIXTURE), "--out", str(out)]) == 1

    monkeypatch.setattr(linkage_step, "run_linkage", lambda *a: pytest.fail("the identity stage must not run on an unverified import"))
    monkeypatch.setattr(reference_run, "build_snapshot", lambda *a, **k: pytest.fail("no snapshot may be built on an unverified import"))
    summary = reference_run.reference_run(FIXTURE, tmp_path / "combined")
    assert summary["ok"] is False and summary["identity"] is None and summary["reports"]["snapshot"] is None
    assert summary["snapshot_counts"] is None and not (tmp_path / "combined" / "snapshot").exists()
    assert any(p.startswith("linkage, snapshot: not run") for p in summary["problems"])


# ---------------------------------------------------------------- PR128-R05


def clinical(pid, birth="1980-01-01"):
    return {"resourceType": "Patient", "id": pid, "birthDate": birth, "gender": "female"}


def claims(beneficiaries, pid="pat-x"):
    return {"resourceType": "Patient", "id": pid, "identifier": [{"value": b} for b in beneficiaries]}


FOREIGN = {"system": "http://hl7.org/fhir/sid/us-mbi", "value": "1S00E00AA14"}


def test_the_crosswalk_declares_its_identifier_system_and_policy():
    x = identity.build_crosswalk([clinical("p1")], [claims(["p1"])])
    assert x["identifier_system"] == identity.CROSSWALK_IDENTIFIER_SYSTEM and "no system" in x["identifier_system"]
    assert len(x["policy"]) == 3 and x["ambiguous"] == []
    assert x["linked"] == [{"claims_patient_id": "pat-x", "beneficiary_id": "p1", "clinical_patient_id": "p1"}]


def test_a_duplicated_clinical_id_links_to_nobody_and_is_counted():
    x = identity.build_crosswalk([clinical("p1", "1980-01-01"), clinical("p1", "1990-02-02")], [claims(["p1"])])
    assert x["linked"] == [] and x["claims_patients_unmatched"] == []
    assert [(a["claims_patient_id"], a["reason"]) for a in x["ambiguous"]] == [("pat-x", "several clinical Patients share the id")]


def test_a_claims_patient_with_several_beneficiary_identifiers_is_ambiguous():
    x = identity.build_crosswalk([clinical("a"), clinical("b")], [claims(["a", "b"])])
    assert x["linked"] == []
    assert x["ambiguous"] == [{"claims_patient_id": "pat-x", "beneficiary_id": "", "clinical_patient_id": "", "beneficiary_ids": ["a", "b"], "reason": "several beneficiary identifiers"}]


def test_identifier_order_and_a_foreign_namespace_do_not_change_the_key():
    ordered = [{"system": FOREIGN["system"], "value": "1S00E00AA14"}, {"value": "p1"}]
    swapped = list(reversed(ordered))
    for identifiers in (ordered, swapped, [{"value": "p1"}, {"value": "p1"}]):
        assert identity.build_crosswalk([clinical("p1")], [{"resourceType": "Patient", "id": "pat-x", "identifier": identifiers}])["linked"][0]["clinical_patient_id"] == "p1"
    only_foreign = identity.build_crosswalk([clinical("1S00E00AA14")], [{"resourceType": "Patient", "id": "pat-x", "identifier": [FOREIGN]}])
    assert only_foreign["linked"] == [] and only_foreign["ambiguous"] == []
    assert only_foreign["claims_patients_unmatched"] == [{"claims_patient_id": "pat-x", "beneficiary_id": "", "clinical_patient_id": ""}]


def test_a_missing_identity_is_unmatched_not_linked():
    x = identity.build_crosswalk([clinical("p1")], [{"resourceType": "Patient", "id": "pat-x"}])
    assert x["linked"] == [] and x["claims_patients_unmatched"] == [{"claims_patient_id": "pat-x", "beneficiary_id": "", "clinical_patient_id": ""}]
    assert reconcile.beneficiary_id({"identifier": [FOREIGN]}) is None


def test_two_claims_patients_of_one_beneficiary_are_counted_and_never_merged():
    x = identity.build_crosswalk([clinical("p1"), clinical("p2")], [claims(["p1"], "pat-a"), claims(["p1"], "pat-b")])
    assert [r["claims_patient_id"] for r in x["linked"]] == ["pat-a", "pat-b"]
    assert x["ambiguous"] == [] and x["claims_patients_sharing_a_beneficiary"] == 1
    assert x["clinical_patients_without_claims"] == ["p2"]


def test_an_ambiguous_claims_patient_fails_the_verdict_and_gets_no_linkage(first_run, tmp_path, monkeypatch):
    report, out0 = first_run
    monkeypatch.setattr(runner, "run_all", _lifecycle_from(report, out0))
    real = identity.build_crosswalk

    def ambiguous(clinical_patients, claims_patients):
        return real(clinical_patients, [{**p, "identifier": [*p["identifier"], {"value": f"other-{p['identifier'][0]['value']}"}]} for p in claims_patients])

    monkeypatch.setattr(identity, "build_crosswalk", ambiguous)
    out = tmp_path / "o"
    summary = reference_run.reference_run(FIXTURE, out)
    assert summary["ok"] is False
    assert summary["identity"]["crosswalk_linked"] == 0 and summary["identity"]["crosswalk_ambiguous"] == EXPECTED["beneficiaries"]["value"]
    assert (out / "snapshot" / "linkage" / "Linkage.ndjson").read_text() == ""
    crosswalk = json.loads((out / "linkage" / "linkage" / "crosswalk.json").read_text())
    assert len(crosswalk["ambiguous"]) == EXPECTED["beneficiaries"]["value"] and crosswalk["linked"] == []
    assert {p["id"] for p in _clinical_patients()} - {r["clinical_patient_id"] for r in crosswalk["linked"]} == set(crosswalk["clinical_patients_without_claims"])


def test_the_subprocess_environment_puts_the_checkout_under_test_first(monkeypatch, tmp_path):
    import subprocess
    import sys

    import fhir4ds

    shadow = tmp_path / "shadow" / "fhir4ds"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("__version__ = '0.0.0-shadow'\n__file__ = __file__\n")
    monkeypatch.setenv("PYTHONPATH", str(shadow.parent))
    monkeypatch.chdir(tmp_path)
    here = str(Path(fhir4ds.__file__).resolve().parent)
    assert runner.child_env()["PYTHONPATH"].split(os.pathsep)[0] == str(Path(here).parent)
    assert runner._cli_product()[1] == here
    proc = subprocess.run(
        [sys.executable, "-c", "import fhir4ds; print(fhir4ds.__file__)"], env=runner.child_env(), capture_output=True, text=True, check=True,
    )
    assert str(Path(proc.stdout.strip()).resolve().parent) == here
