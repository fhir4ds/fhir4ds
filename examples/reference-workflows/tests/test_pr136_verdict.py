"""PR136-R05: a run that executed is not thereby an accepted run.

On the PR head ``ok`` was "no stage failed": a workload stage with no database, a requested enrichment
with no service, and an identity stage that silently ran ingestion were all green, and measures ran on
a freshly derived gold right after the quality stage had failed (evidence/before.md).
"""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
SCRIPT = ROOT / "run_reference_workflows.py"
MANIFEST = ROOT / "datasets" / "manifest.json"

pytestmark = pytest.mark.integration


def _load():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load()


def _run(runner, tmp_path, name, stages, *extra, manifest=MANIFEST, data_root=None):
    out = tmp_path / f"out-{name}"
    code = runner.main(["--tier", "tutorial", "--out", str(out), "--stages", stages, "--manifest", str(manifest), "--data-root", str(data_root or tmp_path / "dr"), *extra])
    return code, json.loads((out / "run_manifest.json").read_text()), out


def _statuses(run_manifest):
    return {s["name"]: s["status"] for s in run_manifest["stages"]}


def test_a_workload_stage_without_a_database_is_blocked_and_the_run_is_not_complete(runner, tmp_path):
    code, run_manifest, out = _run(runner, tmp_path, "workload", "workload")
    workload = next(s for s in run_manifest["stages"] if s["name"] == "workload")
    assert workload["status"] == "unavailable" and "the measures stage did not run" in workload["reason"]
    assert run_manifest["ok"] is True and code == 2
    assert run_manifest["verdict"]["verdict"] == "blocked" and run_manifest["verdict"]["complete"] is False
    assert list(run_manifest["verdict"]["blocked"]) == ["workload"] and run_manifest["verdict"]["failed"] == []
    assert _statuses(run_manifest) == {"ingest": "not_requested", "identity": "not_requested", "quality": "not_requested", "measures": "not_requested", "workload": "unavailable", "enrichment": "not_requested"}
    assert not (out / "workload").exists()


def test_the_identity_stage_asks_for_ingest_and_says_so(runner, tmp_path):
    code, run_manifest, _ = _run(runner, tmp_path, "identity", "identity")
    ingest = next(s for s in run_manifest["stages"] if s["name"] == "ingest")
    assert ingest["status"] == "ran" and ingest["reason"].endswith("requested by the identity stage")
    assert _statuses(run_manifest)["identity"] == "ran" and _statuses(run_manifest)["quality"] == "not_requested"
    assert code == 0 and run_manifest["verdict"] == {"verdict": "passed", "complete": True, "mode": "verified", "requested": ["ingest", "identity"], "not_requested": ["quality", "measures", "workload", "enrichment"], "failed": [], "blocked": {}}


def test_a_failed_quality_stage_blocks_the_measures_stage(runner, tmp_path):
    """The gold is not verified when its anchor failed: measures must not evaluate, let alone on a fresh derivation."""
    source = tmp_path / "dr" / "tutorial" / "source"
    shutil.copytree(FIXTURE, source)
    shutil.rmtree(source / "variants" / "delivery_2")
    manifest = json.loads(MANIFEST.read_text())
    manifest["tiers"]["tutorial"]["location"] = "data_root"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    code, run_manifest, out = _run(runner, tmp_path, "quality", "quality,measures", manifest=path)
    quality, measures = (next(s for s in run_manifest["stages"] if s["name"] == name) for name in ("quality", "measures"))
    assert quality["status"] == "failed"
    assert measures["status"] == "unavailable" and "the quality stage is failed" in measures["reason"] and measures["checks"] == []
    assert not (out / "measures" / "tier.duckdb").exists()
    assert code == 1 and run_manifest["verdict"]["verdict"] == "failed" and run_manifest["verdict"]["failed"] == ["quality"]


def test_caller_order_does_not_decide_what_runs_on_what(runner, tmp_path):
    code, run_manifest, _ = _run(runner, tmp_path, "order", "measures,quality")
    assert code == 0 and _statuses(run_manifest)["quality"] == "ran" and _statuses(run_manifest)["measures"] == "ran"


def test_an_exploratory_or_unverified_run_is_never_passed(runner, tmp_path):
    document = json.loads(MANIFEST.read_text())
    document["tiers"]["tutorial"]["patient_count"] = 999
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(document))
    code, run_manifest, _ = _run(runner, tmp_path, "exploratory", "quality", "--allow-unverified-identity", manifest=path)
    assert _statuses(run_manifest)["quality"] == "ran" and code == 1  # it executes; a mismatch is still a failed identity
    assert run_manifest["verdict"]["verdict"] == "failed" and run_manifest["verdict"]["failed"] == ["identity"] and run_manifest["verdict"]["mode"] == "exploratory"
    document["tiers"]["tutorial"]["patient_count"] = 3
    document["tiers"]["tutorial"]["gold_digest"] = None
    document["tiers"]["tutorial"]["gold_digest_reason"] = "not prepared"
    path.write_text(json.dumps(document))
    code, run_manifest, _ = _run(runner, tmp_path, "unverified", "quality", manifest=path)
    assert code == 2 and list(run_manifest["verdict"]["blocked"]) == ["identity", "quality"] and _statuses(run_manifest)["quality"] == "unavailable"
    # the same unverified tier in exploratory mode: the stage runs, and the run is still not accepted
    code, run_manifest, _ = _run(runner, tmp_path, "exploratory-unverified", "quality", "--allow-unverified-identity", manifest=path)
    assert _statuses(run_manifest)["quality"] == "ran" and code == 2
    assert run_manifest["verdict"] == {"verdict": "blocked", "complete": False, "mode": "exploratory", "requested": ["quality"], "not_requested": ["ingest", "identity", "measures", "workload", "enrichment"], "failed": [], "blocked": {"identity": "the manifest declares no value for an identity field"}}


def test_an_omitted_optional_stage_does_not_count_against_the_core_workflow(runner, tmp_path):
    code, run_manifest, _ = _run(runner, tmp_path, "core", "ingest,identity,quality,measures")
    assert code == 0 and run_manifest["verdict"]["verdict"] == "passed"
    assert run_manifest["verdict"]["not_requested"] == ["workload", "enrichment"]


def test_a_run_with_no_stage_requested_is_refused(runner, tmp_path):
    with pytest.raises(SystemExit, match="no stage was requested"):
        runner.main(["--tier", "tutorial", "--out", str(tmp_path / "none"), "--stages", "", "--data-root", str(tmp_path / "dr")])


def test_the_verdict_is_computed_over_the_requested_stages(runner):
    def record(status: str, reason: str = "r") -> object:
        stage = runner.Stage("x", "c")
        stage.status, stage.reason = status, reason
        return stage

    def stages(**by_name: str) -> dict:
        return {name: record(by_name.get(name, "not_requested")) for name in runner.ALL_STAGES}

    passed = runner.aggregate_verdict(stages(ingest="ran", quality="ran"), "verified", True, False)
    assert passed["verdict"] == "passed" and passed["complete"] is True and passed["not_requested"] == ["identity", "measures", "workload", "enrichment"]
    blocked = runner.aggregate_verdict(stages(ingest="ran", enrichment="unavailable"), "verified", True, False)
    assert blocked["verdict"] == "blocked" and list(blocked["blocked"]) == ["enrichment"] and blocked["failed"] == []
    failed = runner.aggregate_verdict(stages(quality="failed"), "verified", False, False)
    assert failed["verdict"] == "failed" and failed["failed"] == ["quality", "sources changed during the run"]
    assert runner.aggregate_verdict(stages(ingest="ran"), "mismatch", None, False)["failed"] == ["identity"]
    assert runner.aggregate_verdict(stages(ingest="ran"), "unverified", None, False)["blocked"] == {"identity": "the manifest declares no value for an identity field"}
    assert runner.aggregate_verdict(stages(ingest="ran"), "mismatch", True, True)["verdict"] == "failed"
    assert runner.aggregate_verdict(stages(ingest="ran"), "unverified", True, True)["verdict"] == "blocked"


def test_the_prerequisites_name_the_missing_upstream(runner):
    def at(status_by_name: dict) -> list:
        records = {name: runner.Stage(name, "c") for name in runner.ALL_STAGES}
        for name, status in status_by_name.items():
            records[name].status = status
        return records

    records = at({"quality": "failed"})
    assert runner.unmet_prerequisites("measures", records, ["quality", "measures"]) == ["the quality stage is failed, so the gold it anchors is not verified"]
    assert runner.unmet_prerequisites("measures", at({}), ["measures"]) == []  # no quality requested: the committed, digest-verified gold
    assert runner.unmet_prerequisites("workload", at({}), ["workload"]) == ["the measures stage did not run and leave a database"]
    assert runner.unmet_prerequisites("identity", at({"ingest": "unavailable"}), ["identity"]) == ["the ingest stage (its reference run) is unavailable"]


def test_a_tier_without_its_variants_directory_fails_the_quality_stage_and_the_run_records_it(runner, tmp_path):
    """Review N7: an absent input is a failed check of the stage that needs it, never a SystemExit with no verdict."""
    source = tmp_path / "dr" / "tutorial" / "source"
    (source).mkdir(parents=True)
    for name in ("csv", "fhir"):
        shutil.copytree(FIXTURE / name, source / name)
    manifest = json.loads(MANIFEST.read_text())
    manifest["tiers"]["tutorial"]["location"] = "data_root"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    code, run_manifest, _ = _run(runner, tmp_path, "novariants", "quality", manifest=path)
    quality = next(s for s in run_manifest["stages"] if s["name"] == "quality")
    assert code == 1 and quality["status"] == "failed" and "variants directory is present" in quality["reason"]
    assert run_manifest["verdict"]["verdict"] == "failed" and run_manifest["verdict"]["failed"] == ["quality"] and run_manifest["ok"] is False


def test_a_manifest_of_another_format_version_is_refused_with_a_plain_message_and_a_written_record(runner, tmp_path, capsys):
    """Review N11: no traceback; the file, both versions and the remedy are named; exit 1."""
    for found, text in ((1, "format version 1"), ("junk", "format version 'junk'"), (None, "not JSON")):
        path = tmp_path / f"manifest-{found}.json"
        document = json.loads(MANIFEST.read_text())
        document["format_version"] = found
        path.write_text("{" if found is None else json.dumps(document))
        out = tmp_path / f"out-{found}"
        code = runner.main(["--tier", "tutorial", "--out", str(out), "--stages", "quality", "--manifest", str(path), "--data-root", str(tmp_path / "dr")])
        err = capsys.readouterr().err
        assert code == 1 and text in err and "this code reads 2" in err and "python -m rt_a.prepare" in err and path.name in err, err
        run_manifest = json.loads((out / "run_manifest.json").read_text())
        assert run_manifest["ok"] is False and run_manifest["verdict"]["verdict"] == "failed" and run_manifest["verdict"]["failed"] == ["manifest"]
        assert run_manifest["manifest"] == {"path": path.name, "format_version": found, "supported_format_version": 2}
        assert json.loads((out / "summary.json").read_text())["verdict"] == "failed"
