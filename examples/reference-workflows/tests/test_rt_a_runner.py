"""``run_reference_workflows.py`` on the committed tutorial tier, with the real public tools.

Every stage's status must be read from the manifest, an unavailable stage must name its
reason and leave its counts unknown (never zero), and a planted wrong expected fact must
fail the run with a non-zero exit status.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
SCRIPT = ROOT / "run_reference_workflows.py"
GOLD = ROOT / "expected" / "gold" / "tutorial.json"

pytestmark = pytest.mark.integration


def _load():
    spec = importlib.util.spec_from_file_location("run_reference_workflows", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return _load()


@pytest.fixture(scope="module")
def full_run(runner, tmp_path_factory):
    out = tmp_path_factory.mktemp("rt-a-run")
    code = runner.main(["--tier", "tutorial", "--out", str(out)])
    return code, out, json.loads((out / "run_manifest.json").read_text()), json.loads((out / "summary.json").read_text())


def test_the_full_run_exits_zero_and_every_requested_stage_has_a_status(full_run):
    code, out, manifest, _ = full_run
    assert manifest["ok"] is True  # nothing failed...
    verdict = manifest["verdict"]
    if verdict["verdict"] == "passed":  # ...and every requested stage ran: a complete verification
        assert code == 0 and verdict["complete"] is True and verdict["failed"] == [] and verdict["blocked"] == {}
    else:  # a requested stage could not run (no enrichment service here; the sandbox's address-space cap): executed, NOT accepted (PR136-R05)
        assert verdict["verdict"] == "blocked" and code == 2 and verdict["complete"] is False and verdict["failed"] == []
        assert set(verdict["blocked"]) <= {"workload", "enrichment"}  # the only stages whose tool can be absent here
        assert verdict["not_requested"] == [] and verdict["requested"] == [s["name"] for s in manifest["stages"]]
    summary = full_run[3]
    assert summary["verdict"] == verdict["verdict"] and summary["complete"] == verdict["complete"]
    assert [s["name"] for s in manifest["stages"]] == ["ingest", "identity", "quality", "measures", "workload", "enrichment"]
    assert {s["name"]: s["status"] for s in manifest["stages"]}.items() >= {"ingest": "ran", "identity": "ran", "quality": "ran", "measures": "ran"}.items()
    for stage in manifest["stages"]:
        assert stage["status"] in ("ran", "failed", "unavailable") and stage["command"] and stage["reason"]
        if stage["status"] == "ran":
            assert stage["checks"] and all(c["ok"] for c in stage["checks"]) and stage["elapsed_s"] >= 0
        if stage["status"] == "unavailable":
            # a stage that became unavailable half-way keeps the checks it did make; none failed
            assert stage["reason"] and all(c["ok"] for c in stage["checks"])
    assert manifest["input"]["fhir"]["resources"] == 777 and manifest["input"]["csv"]["rows"] == 301
    assert (out / "run_manifest.json").is_file() and (out / "summary.json").is_file()


def test_the_measures_engine_agrees_with_the_gold_populations(full_run):
    manifest = full_run[2]
    measured = next(s for s in manifest["stages"] if s["name"] == "measures")["counts"]
    gold = next(s for s in manifest["stages"] if s["name"] == "quality")["counts"]
    for measure in ("CMS125", "CMS50"):
        assert measured[f"{measure}_measured"] == {"initial_population": 0, "denominator": 0, "numerator": 0}
        assert gold[f"gold_{measure}"]["initial_population"] == 0


def test_a_stage_whose_tool_is_missing_is_unavailable_and_its_count_is_unknown(full_run):
    _, _, manifest, summary = full_run
    statuses = {s["name"]: s for s in manifest["stages"]}
    enrichment = statuses["enrichment"]
    assert enrichment["status"] == "unavailable" and enrichment["reason"]
    assert summary["row_counts"]["enriched"] is None and "enriched" in summary["row_count_reasons"] and "unavailable" in summary["row_count_reasons"]["enriched"]
    workload = statuses["workload"]
    if workload["status"] == "unavailable":  # under the sandbox's address-space cap only
        assert "address-space" in workload["reason"]
    else:
        assert workload["counts"].get("CMS125_requirements", 0) > 0


def test_a_requested_stage_whose_service_is_absent_blocks_the_run_instead_of_passing_it(full_run):
    """PR136-R05: the enrichment service is not installed here; asking for the stage and getting `unavailable` is not a complete run."""
    code, _, manifest, summary = full_run
    enrichment = next(s for s in manifest["stages"] if s["name"] == "enrichment")
    assert enrichment["status"] == "unavailable" and "enrichment" in manifest["verdict"]["blocked"]
    assert code != 0 and manifest["verdict"]["verdict"] == "blocked" and summary["complete"] is False


def test_summary_row_counts_are_independently_counted(full_run):
    summary = full_run[3]
    # 777 clean - 8 AllergyIntolerance + 2 duplicates (same id, distinct id) + 1 added referral = 772 (11 defects, PR136-R06)
    assert summary["row_counts"] == {"source": 301, "mapped": 170, "clean": 777, "corrupted": 772, "repaired": 777, "enriched": None}
    assert set(summary["row_count_reasons"]) == {"enriched"}
    assert summary["stage_status"]["quality"] == "ran"


def test_the_readme_command_run_from_the_examples_directory_measures(runner):
    """Review F-01: the README's first command is run FROM examples/reference-workflows."""
    import os
    import subprocess

    out = Path(tempfile.mkdtemp(prefix="rt-a-readme-"))
    environment = {**os.environ, "PYTHONPATH": str(ROOT.parents[1]), "TZ": "UTC"}
    proc = subprocess.run([sys.executable, str(SCRIPT), "--tier", "tutorial", "--out", str(out), "--stages", "quality,measures"], cwd=ROOT, capture_output=True, text=True, check=False, env=environment)
    stages = {s["name"]: s for s in json.loads((out / "run_manifest.json").read_text())["stages"]}
    assert proc.returncode == 0 and re.search(r"(?m)^measures\s+ran\b", proc.stdout), proc.stdout[-800:] + proc.stderr[-800:]
    assert stages["measures"]["status"] == "ran" and "not in this checkout" not in stages["measures"]["reason"]
    shutil.rmtree(out)


def test_planted_bogus_detections_fail_the_gold_check(runner, tmp_path):
    """Review F-02: the detections block is derived from what the defects did, never copied from the file."""
    planted = tmp_path / "gold.json"
    wrong = json.loads(GOLD.read_text())
    for detection in wrong["defects"]["expected_detections"]:
        detection["resource_ids"] = ["bogus-id"]
    planted.write_text(json.dumps(wrong))
    # a planted gold is an intentionally alternate expectation: without the labelled exploratory mode it is
    # refused at the identity gate (PR136-R01) and the quality check never sees it
    refused = tmp_path / "refused"
    assert runner.main(["--tier", "tutorial", "--out", str(refused), "--stages", "quality", "--gold", str(planted)]) == 1
    assert "gold digest" in json.loads((refused / "run_manifest.json").read_text())["identity"]["failing"]
    code = runner.main(["--tier", "tutorial", "--out", str(tmp_path / "out"), "--stages", "quality", "--gold", str(planted), "--allow-unverified-identity"])
    quality = next(s for s in json.loads((tmp_path / "out" / "run_manifest.json").read_text())["stages"] if s["name"] == "quality")
    assert code == 1 and quality["status"] == "failed"
    check = next(c for c in quality["checks"] if c["name"] == "the committed gold equals what the sources derive")
    assert check["detail"] and all(path.startswith("defects.expected_detections[") for path in check["detail"])


def test_an_allocation_failure_is_blamed_on_the_sandbox_only_under_a_finite_limit(runner):
    """Review F-06: both branches."""
    assert runner.allocation_failure_is_limit(64 * 2**30) is True
    assert runner.allocation_failure_is_limit(None) is False


def test_a_valid_retry_whose_report_cannot_be_read_fails(runner, tmp_path, monkeypatch):
    """Review F-08."""
    stage = runner.Stage("ingest", "test")
    unreadable = {"exit_code": 0, "accepted": True, "report_read": False, "rules": [], "findings": [], "stderr_tail": []}
    monkeypatch.setattr(runner, "_convert_once", lambda csv_dir, work: dict(unreadable))
    runner._check_retry_delivery(FIXTURE / "variants" / "delivery_retry", tmp_path, stage)
    names = [c["name"] for c in stage.checks if not c["ok"]]
    assert "delivery_retry/retry is accepted and its report was read" in names and stage.status == "failed"


def test_a_measure_with_unknown_gold_is_never_reported_as_checked(runner, tmp_path):
    """Review F-09: a population whose gold is unknown is not compared and is named; a measure with
    no known population makes the reason say 'compared n of m'; none at all is unavailable."""
    def unknown(measure, populations):
        """A gold whose ``populations`` of ``measure`` are unknown: the count is null, the unknown list names it, and no per-patient flag remains."""
        wrong = json.loads(GOLD.read_text())
        for name in populations:
            wrong["populations"][measure]["counts"][name] = None
            wrong["populations"][measure]["unknown"] = [{"population": name, "patients": [row["patient_id"] for row in wrong["populations"][measure]["per_patient"]]} for name in populations]
            for row in wrong["populations"][measure]["per_patient"]:
                row[name] = None
        return wrong

    def run_with(document, name):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(document))
        out = tmp_path / f"out-{name}"
        # an altered gold file is an alternate expectation: exploratory mode, so the run is never green (PR136-R01)
        assert runner.main(["--tier", "tutorial", "--out", str(out), "--stages", "measures", "--gold", str(path), "--allow-unverified-identity"]) != 0
        return out, next(s for s in json.loads((out / "run_manifest.json").read_text())["stages"] if s["name"] == "measures")

    # one population unknown: its three cells are not judged, the other six still are (PR136-R03: cell by cell)
    out, stage = run_with(unknown("CMS50", ["initial_population"]), "one")
    assert stage["status"] == "ran" and stage["counts"]["CMS50_compared_cells"] == 6 and stage["counts"]["CMS50_per_patient"]["unknown_gold_cells"] == {"initial_population": 3}
    assert stage["counts"]["CMS50_not_compared"]["populations"] == ["initial_population"]
    assert not [c for c in stage["checks"] if not c["ok"]] and "some gold cells are unknown" in stage["reason"]
    assert stage["counts"]["CMS50_measured"]["initial_population"] == 0  # recorded, not judged
    # every population of one measure unknown: nothing of it is compared; the other measure is
    all_three = ["initial_population", "denominator", "numerator"]
    out, stage = run_with(unknown("CMS50", all_three), "measure")
    assert stage["status"] == "ran" and stage["counts"]["CMS50_compared_cells"] == 0 and stage["counts"]["CMS125_compared_cells"] == 9
    assert "some gold cells are unknown" in stage["reason"]
    # both qi-core measures entirely unknown: the three us-core measures are still compared, so the stage ran
    # and says exactly what it did not compare
    document = unknown("CMS50", all_three)
    out, stage = run_with(_unknown_all(document, "CMS125", all_three), "qi-core")
    assert stage["status"] == "ran" and stage["reason"].startswith("compared CMS69")
    assert stage["counts"]["CMS130_compared_cells"] == 9
    # nothing can be compared: unavailable, never 'every check passed'
    everything = _unknown_all(document, "CMS125", all_three)
    for measure in ("CMS69", "CMS130", "CMS124"):
        everything = _unknown_all(everything, measure, all_three)
    out, stage = run_with(everything, "everything")
    assert stage["status"] == "unavailable" and "no measure was compared" in stage["reason"] and not [c for c in stage["checks"] if not c["ok"]]


def _unknown_all(document, measure, populations):
    for name in populations:
        document["populations"][measure]["counts"][name] = None
        document["populations"][measure]["unknown"] = [{"population": name, "patients": [row["patient_id"] for row in document["populations"][measure]["per_patient"]]} for name in populations]
        for row in document["populations"][measure]["per_patient"]:
            row[name] = None
    return document


def test_every_declared_measure_is_evaluated_by_the_engine_and_agrees_with_the_gold(runner, tmp_path):
    """Five measures, two suites: each library loads with the include paths the manifest records and every known
    per-patient flag equals the gold (CMS130 is the tutorial measure)."""
    out = tmp_path / "out"
    assert runner.main(["--tier", "tutorial", "--out", str(out), "--stages", "measures"]) == 0
    manifest = json.loads((out / "run_manifest.json").read_text())
    stage = next(s for s in manifest["stages"] if s["name"] == "measures")
    assert stage["status"] == "ran" and stage["reason"] == "every check passed"
    assert stage["counts"]["evaluation_order"] == ["CMS69", "CMS130", "CMS124", "CMS125", "CMS50"]
    for measure in ("CMS125", "CMS50", "CMS69", "CMS130", "CMS124"):
        assert stage["counts"][f"{measure}_bound"] is True
        assert stage["counts"][f"{measure}_measured"] == {"initial_population": 0, "denominator": 0, "numerator": 0}
        assert stage["counts"][f"{measure}_per_patient"]["wrong_known_cells"] == [] and stage["counts"][f"{measure}_compared_cells"] == 9
        assert (out / "measures" / f"{measure}.rows.json").is_file()
    assert sorted(stage["counts"]["value_set_directories"]) == [
        "tests/data/dqm-content-cms-2025/input/vocabulary/valueset/external",
        "tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset/external",
    ]


def test_a_planted_wrong_expected_fact_fails_the_run(runner, tmp_path):
    planted = tmp_path / "gold.json"
    wrong = json.loads(GOLD.read_text())
    wrong["facts"]["observations_with_status"] = 90  # the corrupted count written over the clean one
    planted.write_text(json.dumps(wrong))
    # a planted gold is an intentionally alternate expectation: without the labelled exploratory mode it is
    # refused at the identity gate (PR136-R01) and the quality check never sees it
    refused = tmp_path / "refused"
    assert runner.main(["--tier", "tutorial", "--out", str(refused), "--stages", "quality", "--gold", str(planted)]) == 1
    assert "gold digest" in json.loads((refused / "run_manifest.json").read_text())["identity"]["failing"]
    code = runner.main(["--tier", "tutorial", "--out", str(tmp_path / "out"), "--stages", "quality", "--gold", str(planted), "--allow-unverified-identity"])
    manifest = json.loads((tmp_path / "out" / "run_manifest.json").read_text())
    quality = next(s for s in manifest["stages"] if s["name"] == "quality")
    assert code == 1 and manifest["ok"] is False and quality["status"] == "failed"
    failed = [c["name"] for c in quality["checks"] if not c["ok"]]
    assert failed == ["the committed gold equals what the sources derive"]
    assert "the committed gold" in quality["reason"]
    assert json.loads((tmp_path / "out" / "summary.json").read_text())["ok"] is False


def test_a_planted_wrong_population_is_caught_too(runner, tmp_path):
    planted = tmp_path / "gold.json"
    wrong = json.loads(GOLD.read_text())
    wrong["populations"]["CMS125"]["counts"]["initial_population"] = 1
    wrong["populations"]["CMS125"]["per_patient"][0]["initial_population"] = True
    planted.write_text(json.dumps(wrong))
    # a planted gold is an intentionally alternate expectation: without the labelled exploratory mode it is
    # refused at the identity gate (PR136-R01) and the quality check never sees it
    refused = tmp_path / "refused"
    assert runner.main(["--tier", "tutorial", "--out", str(refused), "--stages", "quality", "--gold", str(planted)]) == 1
    assert "gold digest" in json.loads((refused / "run_manifest.json").read_text())["identity"]["failing"]
    code = runner.main(["--tier", "tutorial", "--out", str(tmp_path / "out"), "--stages", "quality", "--gold", str(planted), "--allow-unverified-identity"])
    assert code == 1
    quality = next(s for s in json.loads((tmp_path / "out" / "run_manifest.json").read_text())["stages"] if s["name"] == "quality")
    gold_check = next(c for c in quality["checks"] if c["name"] == "the committed gold equals what the sources derive")
    assert gold_check["detail"] == ["populations.CMS125.counts.initial_population", "populations.CMS125.per_patient[0].initial_population"]


def test_an_unknown_stage_or_tier_is_refused(runner, tmp_path):
    with pytest.raises(SystemExit, match="unknown stage"):
        runner.main(["--tier", "tutorial", "--out", str(tmp_path / "a"), "--stages", "ingest,teleport"])
    with pytest.raises(SystemExit, match="no tier 'smoke1000'"):
        runner.main(["--tier", "smoke1000", "--out", str(tmp_path / "b"), "--stages", "quality"])


def test_the_runner_imports_no_private_name_and_runs_offline(runner):
    import ast

    offenders = []
    for node in ast.walk(ast.parse(SCRIPT.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "fhir4ds":
            offenders += [a.name for a in node.names if a.name.startswith("_")]
    assert offenders == []
    assert "medterm4ds" not in __import__("sys").modules  # looked up by file, never imported


class _Relation:
    """What the public API returns on the DuckDB stack: ``description`` and ``fetchall``."""

    def __init__(self, rows):
        self.description = [(name,) for name in rows[0]]
        self._rows = [tuple(row[name] for name in row) for row in rows]

    def fetchall(self):
        return list(self._rows)


def _cms130_tier():
    """Three patients for CMS130: A in the population with a colonoscopy; B a colonoscopy but no qualifying
    encounter (Numerator definition true OUTSIDE the initial population); C neither."""
    def patient(pid, birth):
        return {"resourceType": "Patient", "id": pid, "birthDate": birth, "gender": "male"}

    def encounter(pid):
        return {"resourceType": "Encounter", "id": f"enc-{pid}", "status": "finished", "class": {"code": "AMB"}, "type": [{"coding": [{"system": "http://snomed.info/sct", "code": "185349003"}]}], "subject": {"reference": f"Patient/{pid}"}, "period": {"start": "2026-03-02T10:00:00Z", "end": "2026-03-02T11:00:00Z"}}

    def colonoscopy(pid):
        return {"resourceType": "Procedure", "id": f"proc-{pid}", "status": "completed", "code": {"coding": [{"system": "http://snomed.info/sct", "code": "73761001"}]}, "subject": {"reference": f"Patient/{pid}"}, "performedPeriod": {"start": "2024-06-01T10:00:00Z", "end": "2024-06-01T11:00:00Z"}}

    return [patient("a", "1976-05-01"), patient("b", "1976-05-01"), patient("c", "1990-05-01"), encounter("a"), colonoscopy("a"), colonoscopy("b")]


def test_the_two_comparisons_are_kept_apart(runner, tmp_path, monkeypatch):
    """A patient whose Numerator definition is true outside the initial population: the flag comparison judges
    the flag only, the scoring comparison never counts that patient in the numerator."""
    import fhir4ds

    resources = _cms130_tier()
    from rt_a import gold

    derived = {"populations": gold.populations(resources, ["a", "b", "c"], gold.checkout_valuesets(ROOT.parents[1]))}
    block = derived["populations"]["CMS130"]
    assert [r["initial_population"] for r in block["per_patient"]] == [True, False, False] and [r["numerator"] for r in block["per_patient"]] == [True, True, False]
    assert block["counts"]["numerator"] == 2 and block["attributed_bounds"]["numerator"] == {"min": 0, "max": 1}, "the flag counts both patients; the attributed count can never exceed 1"
    assert [d["patient_id"] for d in block["attribution_differences"]] == ["b"] and block["attribution_differences"][0]["reason"] == "Numerator definition true outside the initial population"
    manifest = json.loads((ROOT / "datasets" / "manifest.json").read_text())
    manifest["measures"] = [m for m in manifest["measures"] if m["id"] == "CMS130"]
    flags = {r["patient_id"]: {name: r[name] for name in runner.POPULATION_COLUMNS} for r in block["per_patient"]}

    def stage_with(scored, engine_flags=flags):
        monkeypatch.setattr(fhir4ds, "evaluate_measure", lambda library, con, **kwargs: _Relation([{"patient_id": pid, **engine_flags[pid]} for pid in ("a", "b", "c")]))
        monkeypatch.setattr(fhir4ds, "create_connection", lambda path: duckdb.connect())
        monkeypatch.setattr(runner, "_load_tier", lambda con, root: 6)
        monkeypatch.setattr(runner, "_load_valuesets", lambda loader, directory: {"value_sets": 0, "value_set_files": 0})
        monkeypatch.setattr(runner, "_loaded_patients", lambda con: ["a", "b", "c"])
        monkeypatch.setattr(runner, "scored_counts", lambda *args, **kwargs: scored)
        stage = runner.Stage("measures", "test")
        runner.run_measures(FIXTURE, derived, Path(tmp_path) / "unused", stage, manifest=manifest)
        stage.finish()
        return stage

    # the engine's flags equal the gold's flags (b's numerator is True on both sides): comparison (a) holds
    scoring = {"initial_population": 1, "denominator": 1, "numerator": 1, "denominator_exclusion": 0, "denominator_exception": 0, "denominator_final": 1, "numerator_final": 1}
    stage = stage_with(scoring)
    assert stage.status == "ran" and not [c for c in stage.checks if not c["ok"]]
    flag_check = next(c for c in stage.checks if c["name"] == "CMS130: every KNOWN per-patient population flag equals the gold")
    # the gold does not derive CMS130's exclusions, so its attributed numerator is open: at least 0 (every
    # patient could be excluded), at most 1 (b is outside the population and can never raise it to 2)
    assert block["attributed_counts"]["numerator"] is None and block["attributed_bounds"]["numerator"] == {"min": 0, "max": 1}
    scoring_check = next(c for c in stage.checks if c["name"] == "CMS130: scored numerator (engine) lies within the gold's attributed bounds")
    assert flag_check["ok"] and scoring_check["ok"] and scoring_check["detail"] == {"engine": 1, "gold_bounds": [0, 1], "gold_flag_count": 2}
    comparison = stage.counts["CMS130_scoring_comparison"]
    assert comparison["differences_recorded"] == 1 and comparison["within_bounds"]["numerator"] == [0, 1] and comparison["compared"] == ["initial_population", "denominator"]
    # an engine flag that differs on b IS a flag difference, reported by comparison (a) only
    moved = {**flags, "b": {**flags["b"], "numerator": False}}
    stage = stage_with(scoring, moved)
    assert [c["name"] for c in stage.checks if not c["ok"]] == ["CMS130: every KNOWN per-patient population flag equals the gold", "CMS130: where no cell is unknown the measured count equals the gold count"], "comparison (a) and its count reconciliation; the scoring comparison still holds"
    # a report that counted b in the numerator fails comparison (b) and nothing else
    stage = stage_with({**scoring, "numerator": 2, "numerator_final": 2})
    assert [c["name"] for c in stage.checks if not c["ok"]] == ["CMS130: scored numerator (engine) lies within the gold's attributed bounds"], "a report that counted b fails the scoring comparison only"
    assert stage.status == "failed"
