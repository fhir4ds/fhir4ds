"""Tests of the RT-D reference workflow (AMUX-337). Run from ``examples/reference-workflows``.

Pure functions are tested with planted faults; the integration tests run the real
public CLIs on the official fixtures (``integration`` marker; they need the
``tests/data`` submodules) and are skipped, with that reason, when the fixtures
are absent. Nothing here asserts a value the engine produced.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from rt_d import (
    assessment,
    benchmark,
    cohort,
    common,
    dqm_stage,
    expected,
    profile_stage,
    run,
    testgen_stage,
)

REPO = Path(__file__).parents[4]  # rt_d/tests/ -> rt_d -> reference-workflows -> examples -> repository
FIXTURES = REPO / "tests/data/ecqm-content-qicore-2025/input/tests/measure"
needs_fixtures = pytest.mark.skipif(not FIXTURES.exists(), reason="official eCQM fixture submodule not checked out")


# -- expected flags are independent of the engine -----------------------------------


def test_the_fixture_path_is_the_repository_and_the_clis_are_importable():
    assert (REPO / "pyproject.toml").exists(), REPO
    import fhir4ds  # noqa: F401 - the product copy under test
    assert Path(fhir4ds.__file__).resolve().is_relative_to(REPO.resolve()), fhir4ds.__file__


def test_flags_from_measure_report_counts_and_requires_one_group():
    report = {"resourceType": "MeasureReport", "group": [{"population": [
        {"code": {"coding": [{"code": "initial-population"}]}, "count": 1},
        {"code": {"coding": [{"code": "denominator"}]}, "count": 0},
        {"code": {"coding": [{"code": "numerator"}]}, "count": 2}]}]}
    assert expected.flags_from_measure_report(report) == {
        "Initial Population": True, "Denominator": False, "Numerator": True}


def test_an_unmapped_population_name_is_an_error_not_a_false():
    report = {"resourceType": "MeasureReport", "group": [{"population": [
        {"code": {"coding": [{"code": "measure-score"}]}, "count": 1}]}]}
    with pytest.raises(expected.ExpectedReportError, match="unmapped population code"):
        expected.flags_from_measure_report(report)


def test_two_groups_or_a_missing_count_are_errors():
    one = {"resourceType": "MeasureReport", "group": [{"population": []}]}
    with pytest.raises(expected.ExpectedReportError, match="exactly one group"):
        expected.flags_from_measure_report({**one, "group": [one["group"], one["group"]]})
    with pytest.raises(expected.ExpectedReportError, match="no count"):
        expected.flags_from_measure_report({"resourceType": "MeasureReport", "group": [
            {"population": [{"code": {"coding": [{"code": "denominator"}]}}]}]})


def test_patient_comes_from_subject_or_the_one_patient_file(tmp_path):
    report = {"subject": {"reference": "Patient/p-from-subject"}}
    assert expected.patient_id_of_case(report, tmp_path) == "p-from-subject"
    (tmp_path / "Patient-p-from-file.json").write_text("{}", encoding="utf-8")
    assert expected.patient_id_of_case({}, tmp_path) == "p-from-file"
    (tmp_path / "Patient-other.json").write_text("{}", encoding="utf-8")
    with pytest.raises(expected.ExpectedReportError, match="expected one Patient file"):
        expected.patient_id_of_case({}, tmp_path)


# -- the comparison can fail ---------------------------------------------------------


def test_compare_populations_reports_a_wrong_flag_and_an_unknown_patient():
    rows = [{"patient_id": "a", "Initial Population": "True", "Numerator": "False"},
            {"patient_id": "zzz", "Initial Population": "False", "Numerator": "False"}]
    want = {"a": {"Initial Population": True, "Numerator": True}}
    result = dqm_stage.compare_populations(rows, want)
    kinds = {(d.get("patient_id"), d["kind"]) for d in result["disagreements"]}
    assert kinds == {("a", "flag"), (None, "patient-count"), ("zzz", "patient-not-in-reports")}


def test_compare_populations_is_empty_on_agreement_and_counts_absent_flags():
    rows = [{"patient_id": "a", "Initial Population": "True", "Denominator": "False"}]
    want = {"a": {"Initial Population": True}}
    result = dqm_stage.compare_populations(rows, want)
    assert result["disagreements"] == [] and result["flags_absent_in_report"] == 1


def test_read_actual_drops_the_engine_match_column(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text("patient_id,Denominator,expected_Denominator,match\na,True,,True\n", encoding="utf-8")
    assert dqm_stage.read_actual(p) == [{"patient_id": "a", "Denominator": "True"}]


def test_parse_bool_refuses_anything_but_the_two_spellings():
    assert common.parse_bool("True") is True and common.parse_bool("False") is False
    with pytest.raises(common.StageProblem):
        common.parse_bool("")


# -- testgen: nothing observed becomes expected -------------------------------------


def test_check_candidates_rejects_any_label_and_any_other_status():
    good = {"candidates": [{"id": "c1", "status": "needs_review", "proposed_expected": None},
                           {"id": "c2", "status": "blocked", "proposed_expected": None}]}
    assert testgen_stage.check_candidates(good) == []
    bad = {"candidates": [{"id": "c3", "status": "needs_review", "proposed_expected": {"Numerator": True}},
                          {"id": "c4", "status": "accepted", "proposed_expected": None}]}
    assert [v["id"] for v in testgen_stage.check_candidates(bad)] == ["c3", "c4"]


def test_check_tests_document_lists_any_written_case():
    assert testgen_stage.check_tests_document({"schema": 1, "cases": []}) == []
    assert testgen_stage.check_tests_document({"cases": [{"id": "t1"}]}) == ["t1"]


def test_gold_states_unsigned_cases_are_never_asserted():
    cases = [{"id": "g1", "signoff": None}, {"id": "g2", "signoff": {"reviewer": "conductor", "date": "2026-12-24"}}]
    states = testgen_stage.gold_states(cases)
    assert states == {"signed": ["g2"], "pending_review": ["g1"]}
    # run_gold evaluates only signed cases: with no sign-offs it runs nothing and passes
    assert testgen_stage.run_gold(REPO, cases[:1], Path("/tmp/never-written-rt-d"))["cases"] == {}


def test_a_registered_defect_is_matched_by_measure_signature_and_duckdb_version(tmp_path, monkeypatch):
    any_measure = {"card": "X-1", "stage": "testgen", "measure": "*", "signature": "transaction is aborted"}
    one_measure = {**any_measure, "card": "X-2", "measure": "CMS50", "duckdb_major": [2]}
    assert testgen_stage.applies(any_measure, "CMS125", 1) and testgen_stage.applies(any_measure, "CMS50", 2)
    assert testgen_stage.applies(one_measure, "CMS50", 2)
    assert not testgen_stage.applies(one_measure, "CMS125", 2)   # another measure
    assert not testgen_stage.applies(one_measure, "CMS50", 1)    # another DuckDB major version
    assert not testgen_stage.applies({**any_measure, "stage": "profile"}, "CMS50", 2)  # another stage
    # the shipped registry: FHIR4-182 covers every measure on DuckDB 2.x only, and its signature is the one measured
    shipped = common.read_json(Path(testgen_stage.__file__).with_name("known_defects.json"))["defects"]
    assert [d["card"] for d in shipped] == ["FHIR4-182"] and shipped[0]["duckdb_major"] == [2]
    monkeypatch.setattr(testgen_stage, "_duckdb_major", lambda: 2)
    assert testgen_stage.registered_defect("CMS50", "x TransactionContext Error: Current transaction is aborted (please ROLLBACK)")["card"] == "FHIR4-182"
    assert testgen_stage.registered_defect("CMS50", "some other failure") is None


# -- benchmark and runner arithmetic -------------------------------------------------


def test_summarise_keeps_missing_values_absent():
    assert benchmark.summarise([None, None]) == {"n": 0}
    s = benchmark.summarise([10.0, 2.0, None, 4.0])
    assert s == {"n": 3, "cold": 10.0, "median": 4.0, "min": 2.0, "max": 10.0}


def test_table_separates_rows_with_different_input_hashes():
    def run_(h, t):
        return {"input": {"fhir": {"sha256_of_digests": h}}, "snapshot": {"resources": 5, "resources_by_type": {"Patient": 2}},
                "db_load_s": t, "evaluate_s": t, "evaluate_audit_s": None, "profile_s": None,
                "evaluate_rows": 2, "evaluate_content_sha256": "same", "audit_disagreements": ["p1"]}
    rows = benchmark.table([run_("aaaa" * 16, 1.0), run_("aaaa" * 16, 3.0), run_("bbbb" * 16, 9.0)])
    assert sorted(rows) == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]
    assert rows["aaaaaaaaaaaa"]["db_load"]["median"] == 2.0 and rows["bbbbbbbbbbbb"]["db_load"]["median"] == 9.0
    assert rows["aaaaaaaaaaaa"]["evaluate_content_equal"] is True
    assert rows["aaaaaaaaaaaa"]["audit_disagreements"] == 2  # one per run: the fixture below reports one patient


def test_classify_exit_codes():
    assert run.classify({"dqm": 0, "testgen": 0}) == ("ok", 0)
    assert run.classify({"dqm": 0, "profile": 3}) == ("BLOCKED", 3)
    assert run.classify({"dqm": 1, "profile": 3}) == ("PROBLEM", 1)
    assert run.classify({"dqm": 2}) == ("PROBLEM", 1)


def test_population_flags_read_both_cell_shapes_and_audit_agrees_lists_differences(tmp_path):
    plain, audited = tmp_path / "plain", tmp_path / "audit"
    plain.mkdir()
    audited.mkdir()
    (plain / "results.csv").write_text("patient_id,Denominator,Numerator\np1,True,False\np2,False,True\n", encoding="utf-8")
    (audited / "results.csv").write_text(
        'patient_id,Denominator,Numerator\np1,"{""result"": true, ""evidence"": []}",false\np2,"{""result"": true}",true\n',
        encoding="utf-8")
    a, b = benchmark.population_flags(plain), benchmark.population_flags(audited)
    assert a == {"p1": {"Denominator": True, "Numerator": False}, "p2": {"Denominator": False, "Numerator": True}}
    assert b["p1"] == a["p1"]
    assert benchmark.audit_agrees(a, b) == ["p2"]
    (audited / "results.csv").write_text("patient_id,Denominator\np1,maybe\n", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        benchmark.population_flags(audited)
    with pytest.raises(common.StageProblem):
        benchmark._flag('{"evidence": []}')


def test_check_refusal_and_untrusted_runs():
    assert profile_stage.check_refusal({"exit": 2}) == []
    assert profile_stage.check_refusal({"exit": 0}) == ["expected exit 2, got 0"]
    runs = [{"measure": "CMS130", "engine": "native", "exit": 0, "sha256": "x"},
            {"measure": "CMS130", "engine": "fallback", "exit": 1, "sha256": "y"}]
    assert profile_stage.check_runs(runs) == ["CMS130/fallback"]


def test_assessment_summary_keeps_unavailable_reasons_and_qualifies_by_rule():
    rows = [{"status": "assessed", "matching_records": 3, "resource_type": "Encounter", "kind": "retrieve"},
            {"status": "unavailable", "matching_records": 0, "resource_type": "Observation", "kind": "retrieve",
             "unavailable_inputs": [{"reason": "valueset_not_loaded"}]},
            {"status": "assessed", "matching_records": 0, "resource_type": "Procedure", "kind": "element"}]
    a = {"requirements": rows, "contract": {"coverage": {"retrieves_total": 2}}}
    s = assessment.summarise_assessment(a)
    assert s["status"] == {"assessed": 2, "unavailable": 1}
    assert s["unavailable_reasons"] == {"valueset_not_loaded": 1}
    assert s["resource_types_without_matching_records"] == ["Procedure"]
    assert assessment.qualifies(s, a) is False  # an unavailable retrieve, and only one assessed requirement with matches
    rows[1]["status"] = "assessed"
    rows[1]["matching_records"] = 5
    for _ in range(25):
        rows.append({"status": "assessed", "matching_records": 1, "resource_type": "Condition", "kind": "element"})
    assert assessment.qualifies(assessment.summarise_assessment(a), a) is True


def test_cohort_files_refuse_an_empty_cohort(tmp_path):
    (tmp_path / "fhir").mkdir()
    (tmp_path / "csv").mkdir()
    with pytest.raises(common.StageProblem):
        cohort.cohort_files(tmp_path)
    (tmp_path / "fhir" / "a.json").write_text("{}", encoding="utf-8")
    (tmp_path / "csv" / "c.csv").write_text("x", encoding="utf-8")
    assert cohort.cohort_files(tmp_path)["fhir"]["files"] == 1


# -- the real CLIs on the official fixtures -----------------------------------------


@pytest.mark.integration
@needs_fixtures
def test_dqm_stage_reproduces_the_official_populations(tmp_path):
    summary = dqm_stage.run_measures(REPO, tmp_path, ["CMS50"])
    assert summary["measures"]["CMS50"] == {
        "patients": 33, "disagreements": 0, "digest_normalised": "9a2d7f8ed089b892e6aec5a2e25d6df6",
        "gate_digest_equal": {"exact": True, "normalised": True} if summary["gate_record"] else None}


@pytest.mark.integration
@needs_fixtures
def test_dqm_stage_does_not_fail_when_the_conformance_cli_cannot_write(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise common.StageProblem("boom")
    monkeypatch.setattr(common, "run_command", broken)
    with pytest.raises(common.StageProblem, match="boom"):
        dqm_stage.run_measures(REPO, tmp_path, ["CMS50"])


@pytest.mark.integration
@needs_fixtures
def test_testgen_stage_never_labels_and_replays(tmp_path):
    import duckdb

    summary, blocker = testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path, max_total=6)
    if int(duckdb.__version__.split(".")[0]) >= 2:
        # FHIR4-182: the fixture load fails on DuckDB 2.x; the stage must say so, not pass or crash
        assert summary is None and blocker["card"] == "FHIR4-182"
        assert blocker["measure"] == "CMS50"
        return
    assert blocker is None
    assert summary["labelled_candidates"] == [] and summary["tests_json_cases"] == []
    assert summary["replay"] == {"ok": True, "replayed": summary["generated"] - _blocked(tmp_path), "mismatches": 0}


def _blocked(tmp_path: Path) -> int:
    document = json.loads((tmp_path / "generate/candidates.json").read_text(encoding="utf-8"))
    candidates = document["candidates"] if isinstance(document, dict) else document
    return sum(1 for c in candidates if c["status"] == "blocked")


def test_profile_stage_is_blocked_not_silent_when_the_profiler_is_absent(tmp_path):
    summary, code = profile_stage.run_stage(REPO, tmp_path)
    assert code == 3 and summary["status"] == "BLOCKED" and "PR #124" in summary["reason"]
    assert run.classify({"profile": code})[0] == "BLOCKED"


@pytest.mark.integration
@needs_fixtures
def test_benchmark_worker_separates_the_stages_on_three_official_cases(tmp_path):
    dataset = tmp_path / "cohort"
    (dataset / "fhir").mkdir(parents=True)
    (dataset / "csv").mkdir()
    (dataset / "csv" / "patients.csv").write_text("id\n", encoding="utf-8")
    bundles = sorted(REPO.glob("tests/data/ecqm-content-qicore-2025/bundles/measure/CMS125FHIRBreastCancerScreening/"
                               "CMS125FHIRBreastCancerScreening-files/tests-*-bundle.json"))[:3]
    for bundle in bundles:
        shutil.copy(bundle, dataset / "fhir" / bundle.name)
    log = benchmark.worker(REPO, dataset, "CMS125", tmp_path / "run")
    assert set(log) >= {"db_load_s", "evaluate_s", "evaluate_audit_s", "evaluate_rows", "evaluate_audit_rows"}
    assert log["evaluate_rows"] == 3 and log["evaluate_audit_rows"] == 3
    assert log["db_load_s"] > 0 and log["evaluate_s"] > 0
    assert log["snapshot"]["resources_by_type"]["Patient"] == 3
    assert log["evaluate_content_sha256"]
    assert log["audit_disagreements"] == []  # normal and audit mode agree on every flag
    assert log["environment"]["tz"] == "UTC" and "duckdb_threads" in log["environment"]
