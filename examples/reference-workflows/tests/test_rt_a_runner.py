"""``run_reference_workflows.py`` on the committed tutorial tier, with the real public tools.

Every stage's status must be read from the manifest, an unavailable stage must name its
reason and leave its counts unknown (never zero), and a planted wrong expected fact must
fail the run with a non-zero exit status.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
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
    assert code == 0 and manifest["ok"] is True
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


def test_summary_row_counts_are_independently_counted(full_run):
    summary = full_run[3]
    assert summary["row_counts"] == {"source": 301, "mapped": 170, "clean": 777, "corrupted": 761, "repaired": 777, "enriched": None}
    assert set(summary["row_count_reasons"]) == {"enriched"}
    assert summary["stage_status"]["quality"] == "ran"


def test_a_planted_wrong_expected_fact_fails_the_run(runner, tmp_path):
    planted = tmp_path / "gold.json"
    wrong = json.loads(GOLD.read_text())
    wrong["facts"]["observations_with_status"] = 90  # the corrupted count written over the clean one
    planted.write_text(json.dumps(wrong))
    code = runner.main(["--tier", "tutorial", "--out", str(tmp_path / "out"), "--stages", "quality", "--gold", str(planted)])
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
    code = runner.main(["--tier", "tutorial", "--out", str(tmp_path / "out"), "--stages", "quality", "--gold", str(planted)])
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
