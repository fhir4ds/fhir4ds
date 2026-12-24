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


def test_the_repository_path_is_the_one_under_test():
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
    with pytest.raises(expected.ExpectedReportError, match="integer count: None"):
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


def test_compare_populations_is_empty_on_agreement_and_refuses_a_column_no_report_defines():
    rows = [{"patient_id": "a", "Initial Population": "True"}]
    assert dqm_stage.compare_populations(rows, {"a": {"Initial Population": True}})["disagreements"] == []
    # a column no MeasureReport defines cannot be verified: reported once, never ignored
    extra = dqm_stage.compare_populations([{"patient_id": "a", "Initial Population": "True", "Denominator": "False"}],
                                          {"a": {"Initial Population": True}})
    assert extra["disagreements"] == [{"kind": "column-not-in-reports", "population": "Denominator"}]
    # a population the reports expect that the results do not hold at all was never evaluated
    gone = dqm_stage.compare_populations([{"patient_id": "a", "Denominator": "False"}],
                                         {"a": {"Initial Population": True, "Denominator": False}})
    assert gone["disagreements"] == [{"patient_id": "a", "population": "Initial Population", "kind": "not-evaluated"}]
    assert gone["flags_absent_in_report"] == 1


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
    any_measure = {"card": "X-1", "stage": "testgen", "step": "coverage", "measure": "*", "signature": "transaction is aborted"}
    one_measure = {**any_measure, "card": "X-2", "measure": "CMS50", "duckdb_major": [2]}
    assert testgen_stage.applies(any_measure, "CMS125", 1, "coverage") and testgen_stage.applies(any_measure, "CMS50", 2, "coverage")
    assert testgen_stage.applies(one_measure, "CMS50", 2, "coverage")
    assert not testgen_stage.applies(any_measure, "CMS50", 2, "generate")  # another step
    assert not testgen_stage.applies(one_measure, "CMS125", 2, "coverage")   # another measure
    assert not testgen_stage.applies(one_measure, "CMS50", 1, "coverage")    # another DuckDB major version
    assert not testgen_stage.applies({**any_measure, "stage": "profile"}, "CMS50", 2, "coverage")  # another stage
    # the shipped registry: FHIR4-182 covers every measure on DuckDB 2.x only, with a review date
    shipped = testgen_stage._registry()
    assert [d["card"] for d in shipped] == ["FHIR4-182"] and shipped[0]["duckdb_major"] == [2]
    assert testgen_stage.expired({**shipped[0], "review_by": "2027-01-31"}, today="2026-12-23") is False
    assert testgen_stage.expired({**shipped[0], "review_by": "2027-01-31"}, today="2027-02-01") is True  # past its review date
    assert testgen_stage.expired({k: v for k, v in shipped[0].items() if k != "review_by"}) is True  # no date: covers nothing
    monkeypatch.setattr(testgen_stage, "_duckdb_major", lambda: 2)
    assert shipped[0]["step"] == "coverage"  # the step that fails on 2.x (measured)
    assert testgen_stage.registered_defect(
        "CMS50", "x TransactionContext Error: Current transaction is aborted (please ROLLBACK)", "coverage")["card"] == "FHIR4-182"
    assert testgen_stage.registered_defect("CMS50", "some other failure", "coverage") is None


# -- benchmark and runner arithmetic -------------------------------------------------


def test_summarise_keeps_missing_values_absent():
    assert benchmark.summarise([None, None]) == {"n": 0}
    s = benchmark.summarise([10.0, 2.0, None, 4.0])
    assert s == {"n": 3, "cold": 10.0, "median": 4.0, "min": 2.0, "max": 10.0, "cold_measured": True}
    late = benchmark.summarise([None, 1.0, 3.0])
    assert late["cold"] is None and late["cold_measured"] is False and late["n"] == 2


def test_table_separates_rows_with_different_input_hashes():
    def run_(h, t):
        return {"input": {"fhir": {"sha256_of_digests": h}}, "snapshot": {"resources": 5, "resources_by_type": {"Patient": 2}},
                "db_load_s": t, "evaluate_s": t, "evaluate_audit_s": None, "profile_s": None,
                "evaluate_rows": 2, "evaluate_content_sha256": "same", "audit_disagreements": ["p1"]}
    rows = benchmark.table([run_("aaaa" * 16, 1.0), run_("aaaa" * 16, 3.0), run_("bbbb" * 16, 9.0)])
    assert sorted(rows) == ["aaaaaaaaaaaa", "bbbbbbbbbbbb"]
    assert rows["aaaaaaaaaaaa"]["db_load"]["median"] == 2.0 and rows["bbbbbbbbbbbb"]["db_load"]["median"] == 9.0
    assert rows["aaaaaaaaaaaa"]["evaluate_content_equal"] is True
    assert rows["aaaaaaaaaaaa"]["audit_disagreements"] == 2  # one per run
    assert "profile" not in rows["aaaaaaaaaaaa"]  # not measured by this stage, so not in the table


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
    assert benchmark.audit_agrees(a, {k: v for k, v in b.items() if k != "p1"}) == ["p1", "p2"]  # a missing patient differs
    (audited / "results.csv").write_text("patient_id,Denominator\np1,maybe\n", encoding="utf-8")
    with pytest.raises(common.StageProblem, match="not a population flag"):
        benchmark.population_flags(audited)
    with pytest.raises(common.StageProblem):
        benchmark._flag('{"evidence": []}')


def test_check_refusal_and_untrusted_runs():
    # the mismatched comparison of two measures: refused on the contract, and nothing but input identity
    refused = ("fhir4ds profile compare: REFUSED, contract_hash: the two profiles were not computed for the same contract_hash: a vs b\n"
               "fhir4ds profile compare: REFUSED, input_identity.libraries QICore: the two profiles ran on a different library text: a vs b")
    assert profile_stage.check_refusal({"exit": 2, "refusal": refused}) == []
    without_contract = refused.split("\n", 1)[1]
    assert profile_stage.check_refusal({"exit": 2, "refusal": without_contract}) == [
        "refused without 'contract_hash': two different measures have different contracts, "
        "so this refusal is not the deliberately mismatched comparison"]
    assert profile_stage.check_refusal({"exit": 0}) == ["expected exit 2, got 0",
                                                        "the product printed no REFUSED line (exit 2 also covers a missing or malformed input)"]
    runs = [{"measure": "CMS130", "engine": "native", "exit": 0, "sha256": "x"},
            {"measure": "CMS130", "engine": "fallback", "exit": 1, "sha256": "y"}]
    # a run without a profile (no facts) is untrusted too, not only one that exited non-zero
    assert profile_stage.check_runs(runs) == ["CMS130/native: no profile artifact was written",
                                              "CMS130/fallback: the process exited 1"]


def test_assessment_summary_keeps_unavailable_reasons_and_qualifies_by_rule():
    rows = [{"status": "assessed", "matching_records": 3, "resource_type": "Encounter", "kind": "retrieve"},
            {"status": "unavailable", "matching_records": 0, "resource_type": "Observation", "kind": "retrieve",
             "unavailable_inputs": [{"reason": "valueset_not_loaded"}]},
            {"status": "assessed", "matching_records": 0, "resource_type": "Procedure", "kind": "element"}]
    a = {"requirements": rows, "contract": {"coverage": {"retrieves_total": 2}}}
    s = assessment.summarise_assessment(a)
    assert s["status"] == {"assessed": 2, "unavailable": 1}
    assert s["assessed_without_match_count"] == 0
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
        "patients": 33, "expected_patients": 33, "disagreements": 0, "digest_normalised": "9a2d7f8ed089b892e6aec5a2e25d6df6",
        "gate_digest_equal": {"exact": True, "normalised": True} if summary["gate_record"] else None}


def test_dqm_stage_fails_when_the_conformance_cli_cannot_run(tmp_path, monkeypatch):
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


def test_profile_stage_is_blocked_not_silent_when_the_profiler_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(profile_stage, "profiler_available", lambda root: False)
    summary, code = profile_stage.run_stage(REPO, tmp_path)
    assert code == 3 and summary["status"] == "BLOCKED" and "PR #124" in summary["reason"]
    assert run.classify({"profile": code})[0] == "BLOCKED"


def _comparable():
    return {"schema_version": "2", "before": "b", "after": "a", "refusal": None, "warnings": [], "not_comparable": None,
            "input_warnings": [], "input_refusals": [], "inputs_unverified": False, "costs": {"stages": []},
            "equivalence": {"cls": "same", "comparable": True}, "exit_code": 0}


def _executed(requested_engine):
    return {"error": None, "identity": {"run": {"mode": "execute", "requested_engine": requested_engine}},
            "stages": {"execute_ms": {"completion": "complete", "samples_completed": 5, "samples_requested": 5},
                       "execute_prepared_ms": {"completion": "complete"}},
            "results": {"stable_across_samples": True}, "sql": "select 1"}


def test_profile_stage_exit_code_follows_everything_it_records(tmp_path, monkeypatch):
    runs = []
    monkeypatch.setattr(profile_stage, "profiler_available", lambda root: True)
    monkeypatch.setattr(profile_stage, "_tree_commit", lambda root: "deadbeef")
    state = {"run_error": None, "compare_exit": 0, "refusal": None, "report_exit": 0, "plain_exit": 0}

    def fake_run(root, measure_id, out, *, engine="native", translate_only=False, **kwargs):
        runs.append(measure_id)
        out.write_text("{}", encoding="utf-8")
        if translate_only:
            document = {"identity": {"run": {"mode": "translate-only"}}}
        else:
            document = _executed(engine) | {"error": state["run_error"]}
        return {"measure": measure_id, "engine": None if translate_only else engine, "translate_only": translate_only,
                "exit": 0, "sha256": "x", "profile": str(out), "facts": profile_stage.profile_facts(document),
                "sql_file": None, "sql_bytes": 0}

    def fake_compare(root, before, after, out):
        out.mkdir(parents=True, exist_ok=True)
        (out / "compare.json").unlink(missing_ok=True)
        if state["refusal"] is not None or "fallback" not in str(after):  # the mismatched-input comparison
            return {"exit": 2, "before": str(before), "after": str(after), "compare_fresh": False,
                    "refusal": state["refusal"] or ("fhir4ds profile compare: REFUSED, contract_hash: the two profiles were not computed for the same contract_hash: x vs y\n"
                                    "fhir4ds profile compare: REFUSED, input_identity.fixture: the inputs that ran differ: x vs y")}
        if state["compare_exit"] == 0:
            common.write_json(out / "compare.json", _comparable() | {"before": str(before), "after": str(after)})
        return {"exit": state["compare_exit"], "before": str(before), "after": str(after),
                "compare_fresh": state["compare_exit"] == 0,
                "compare": common.read_json(out / "compare.json") if state["compare_exit"] == 0 else None}

    monkeypatch.setattr(profile_stage, "profile_run", fake_run)
    monkeypatch.setattr(profile_stage, "compare", fake_compare)
    monkeypatch.setattr(profile_stage, "plain_run", lambda root, measure, out: {"exit": state["plain_exit"], "timings_ms": {}})

    def fake_report(*args, **kwargs):
        import subprocess
        return subprocess.CompletedProcess(args[0], state["report_exit"], "", "")

    monkeypatch.setattr(common, "run_command", fake_report)
    summary, code = profile_stage.run_stage(REPO, tmp_path)
    assert code == 0 and summary["status"] == "ok" and sorted(runs) == sorted(["CMS130", "CMS130", "CMS133", "CMS0334"])
    assert summary["refused_fields"] == [
        ("contract_hash", "the two profiles were not computed for the same contract_hash"),
        ("input_identity.fixture", "the inputs that ran differ")]
    for key, bad in (("run_error", "evaluation failed"), ("compare_exit", 1), ("refusal", "cannot open input"),
                     ("report_exit", 1), ("plain_exit", 1)):
        before = state[key]
        state[key] = bad
        summary, code = profile_stage.run_stage(REPO, tmp_path)
        assert code == 1 and summary["status"] == "PROBLEM" and summary["problems"], key
        state[key] = before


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


# -- review findings CR-001, CR-002, CR-003, CR-012, CR-013, CR-015, CR-016 ----------------------


def test_a_gold_case_needs_every_expected_population_as_a_boolean():
    case = {"id": "g", "expected": {"Numerator": False}}
    assert testgen_stage.gold_disagreements(case, {"Numerator": False}) == {}
    with pytest.raises(common.StageProblem, match="no flag for"):
        testgen_stage.gold_disagreements(case, {})  # all-false expectation must not pass on an empty answer
    with pytest.raises(common.StageProblem, match="not a Boolean flag"):
        testgen_stage.gold_disagreements(case, {"Numerator": "false"})
    assert testgen_stage.gold_disagreements(case, {"Numerator": True}) == {"Numerator": {"expected": False, "actual": True}}


def test_the_signoff_gate_needs_another_reviewer_and_a_date():
    unsigned = {"id": "u", "author": "wasm-parity", "signoff": None}
    assert testgen_stage.gold_states([unsigned]) == {"signed": [], "pending_review": ["u"]}
    for bad in ("self", {"reviewer": "wasm-parity", "date": "2026-12-24"}, {"reviewer": "conductor"}):
        assert testgen_stage.gold_states([{**unsigned, "signoff": bad}])["signed"] == [], bad
    good = {**unsigned, "signoff": {"reviewer": "conductor", "date": "2026-12-24"}}
    assert testgen_stage.gold_states([good]) == {"signed": ["u"], "pending_review": []}
    # an unsigned case is never evaluated: run_gold runs nothing and reports no case results
    assert testgen_stage.run_gold(REPO, [unsigned], Path("/tmp/never-written-rt-d-2"))["cases"] == {}


def _registry(monkeypatch, defect):
    monkeypatch.setattr(testgen_stage, "_duckdb_major", lambda: 2)
    monkeypatch.setattr(testgen_stage, "_registry", lambda: [defect])


def test_the_registry_covers_only_a_failed_generate_process(tmp_path, monkeypatch):
    signature = "TransactionContext Error: Current transaction is aborted"
    _registry(monkeypatch, {"card": "X-1", "stage": "testgen", "step": "coverage", "measure": "*", "signature": signature,
                            "review_by": "2999-01-01"})
    (tmp_path / "CMS50").mkdir()
    (tmp_path / "CMS50" / "coverage.log").write_text(f"Traceback: {signature}\n", encoding="utf-8")

    # a failed process of a step the entry does not name is NOT covered
    def generate_failed_other(root, measure_id, out_dir, **kwargs):
        raise testgen_stage.StepFailure("generate", 1, signature)
    monkeypatch.setattr(testgen_stage, "run_measure", generate_failed_other)
    with pytest.raises(testgen_stage.StepFailure):
        testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path)

    # an invariant violation whose log happens to contain the signature is NOT covered
    def labelled(root, measure_id, out_dir, **kwargs):
        raise common.StageProblem(f"{measure_id}: testgen labelled an expectation; log said {signature}")
    monkeypatch.setattr(testgen_stage, "run_measure", labelled)
    with pytest.raises(common.StageProblem, match="labelled"):
        testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path)

    # a failed process of another step is NOT covered
    def replay_failed(root, measure_id, out_dir, **kwargs):
        raise testgen_stage.StepFailure("replay", 1, signature)
    monkeypatch.setattr(testgen_stage, "run_measure", replay_failed)
    with pytest.raises(testgen_stage.StepFailure):
        testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path)

    # a failed process of the step the entry names IS covered, and reported as BLOCKED
    def coverage_failed(root, measure_id, out_dir, **kwargs):
        raise testgen_stage.StepFailure("coverage", 2, "see log")
    monkeypatch.setattr(testgen_stage, "run_measure", coverage_failed)
    summary, blocker = testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path)
    assert summary is None and blocker["card"] == "X-1" and blocker["step"] == "coverage"


def test_an_expired_registry_entry_covers_nothing(tmp_path, monkeypatch):
    signature = "Current transaction is aborted"
    _registry(monkeypatch, {"card": "X-2", "stage": "testgen", "step": "coverage", "measure": "*", "signature": signature,
                            "review_by": "2020-01-01"})
    (tmp_path / "CMS50").mkdir()
    (tmp_path / "CMS50" / "coverage.log").write_text(signature, encoding="utf-8")

    def coverage_failed(root, measure_id, out_dir, **kwargs):
        raise testgen_stage.StepFailure("coverage", 2, "see log")
    monkeypatch.setattr(testgen_stage, "run_measure", coverage_failed)
    with pytest.raises(common.StageProblem, match="reviewed by 2020-01-01"):
        testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path)


def test_a_registry_entry_cannot_outlive_its_fix(tmp_path, monkeypatch):
    _registry(monkeypatch, {"card": "X-3", "stage": "testgen", "step": "coverage", "measure": "*", "signature": "anything",
                            "review_by": "2999-01-01"})
    (tmp_path / "CMS50").mkdir()
    monkeypatch.setattr(testgen_stage, "run_measure", lambda root, measure_id, out_dir, **kwargs: {"measure": measure_id})
    with pytest.raises(common.StageProblem, match=r"\['X-3'\].*the stage passed: remove the entry"):
        testgen_stage.run_measure_reported(REPO, "CMS50", tmp_path)


def test_assessment_failure_is_a_problem_only_in_strict_mode(tmp_path, monkeypatch):
    import subprocess

    def run(args, cwd=None, env=None):
        return subprocess.CompletedProcess(args, 1, "", "workload: boom")
    monkeypatch.setattr(common, "run_command", run)
    with pytest.raises(common.StageProblem, match="workload extract exited 1"):
        assessment.assess_measure(REPO, "CMS50", tmp_path / "snap.duckdb", tmp_path / "strict", tmp_path / "vs")
    record = assessment.assess_measure(REPO, "CMS50", tmp_path / "snap.duckdb", tmp_path / "loose", tmp_path / "vs", strict=False)
    assert record["qualifies"] is False and "boom" in record["assessment_error"]


def test_a_gate_record_without_the_measure_is_a_problem(tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "repo"
    (repo / "tests/data/ecqm-content-qicore-2025/input/tests/measure/CMS50FHIRX/p1").mkdir(parents=True)
    (repo / "tests/data/ecqm-content-qicore-2025/input/tests/measure/CMS50FHIRX/p1/Patient-p1.json").write_text("{}", encoding="utf-8")
    (repo / "tests/data/ecqm-content-qicore-2025/input/tests/measure/CMS50FHIRX/p1/MeasureReport-r1.json").write_text(json.dumps(
        {"resourceType": "MeasureReport", "group": [{"population": [{"code": {"coding": [{"code": "denominator"}]}, "count": 1}]}]}),
        encoding="utf-8")
    (repo / "conformance/reports").mkdir(parents=True)
    (repo / "conformance/reports/dqm_report.json").write_text(json.dumps({"CMS125": {"content": {}}}), encoding="utf-8")

    def run(args, cwd=None, env=None):
        out = Path(args[args.index("--output") + 1])
        (out / "results").mkdir(parents=True)
        (out / "stats").mkdir(parents=True)
        (out / "results/CMS50.csv").write_text("patient_id,Denominator\np1,True\n", encoding="utf-8")
        (out / "stats/CMS50.json").write_text(json.dumps({"timings_ms": {}}), encoding="utf-8")
        (out / "content_digests.json").write_text(json.dumps({"measures": {"CMS50": {"digest_exact": "e", "digest_normalised": "n"}}}),
                                                  encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(common, "run_command", run)
    with pytest.raises(common.StageProblem, match="does not hold this measure"):
        dqm_stage.run_measures(repo, tmp_path / "out", ["CMS50"])


# -- the repository root is resolved and validated once (conductor review 2026-12-23) ------------------


def test_the_repository_root_is_resolved_and_refused_when_wrong(tmp_path, monkeypatch):
    assert common.require_repo_root(REPO) == REPO.resolve()
    # a relative root is resolved against the working directory, whatever it is
    monkeypatch.chdir(REPO / "examples/reference-workflows")
    assert common.require_repo_root(Path("../..")) == REPO.resolve()
    # `--repo-root .` from the examples directory is not the repository root
    with pytest.raises(common.StageProblem, match="not the fhir4ds repository root"):
        common.require_repo_root(Path("."))
    # a repository root without its official fixtures names the command that fetches them
    fake = tmp_path / "repo"
    fake.mkdir()
    (fake / "pyproject.toml").write_text("", encoding="utf-8")
    with pytest.raises(common.StageProblem, match=r"git submodule update --init tests/data/ecqm-content-qicore-2025"):
        common.require_repo_root(fake)


def test_a_missing_case_directory_names_the_real_cause(tmp_path):
    fake = tmp_path / "repo"
    (fake / "tests/data/ecqm-content-qicore-2025/input/tests/measure").mkdir(parents=True)
    with pytest.raises(common.StageProblem, match="found 0"):
        dqm_stage.measure_dir(fake, "CMS125")
    with pytest.raises(common.StageProblem, match="git submodule update --init"):
        dqm_stage.measure_dir(tmp_path / "elsewhere", "CMS125")


def test_run_refuses_a_wrong_root_with_exit_2(tmp_path, monkeypatch):
    monkeypatch.chdir(REPO / "examples/reference-workflows")
    with pytest.raises(SystemExit) as stopped:
        run.main(["--repo-root", ".", "--out", str(tmp_path / "o")])
    assert stopped.value.code == 2  # a usage error, not a stage problem


def test_a_stage_is_handed_absolute_paths_only(tmp_path, monkeypatch):
    # a stage runs from another directory than the caller: nothing it is given may depend on either cwd
    monkeypatch.chdir(REPO / "examples/reference-workflows")
    (tmp_path / "out").mkdir()
    command = run.stage_command("dqm", Path("out"), ["--repo-root", str(REPO)])
    # a relative output directory is resolved against the caller's directory once, before the stage is started
    assert command[command.index("--out") + 1] == str((REPO / "examples/reference-workflows/out").resolve() / "dqm")
    assert not command[command.index("--out") + 1].startswith(".")


def test_a_case_is_assigned_to_its_patient_and_every_rewrite_is_listed(tmp_path):
    case = tmp_path / "case"
    case.mkdir()

    def write(name, document):
        (case / name).write_text(json.dumps(document), encoding="utf-8")
    write("Patient-p1.json", {"resourceType": "Patient", "id": "p1"})
    write("Encounter-e.json", {"resourceType": "Encounter", "id": "e", "subject": {"reference": "Patient/other"}})
    write("Task-t.json", {"resourceType": "Task", "id": "t", "for": {"reference": "Patient/other"},
                          "basedOn": [{"reference": "ServiceRequest/s"}]})
    write("ServiceRequest-s.json", {"resourceType": "ServiceRequest", "id": "s", "subject": {"reference": "Patient/p1"}})
    write("Organization-o.json", {"resourceType": "Organization", "id": "o", "subject": {"reference": "Patient/other"}})
    result = testgen_stage.assign_to_case_patient(case)
    assert result["evaluated_patient_id"] == "p1"
    assert {(r["resource"], r["field"], r["was"]) for r in result["rewritten_references"]} == {
        ("Encounter/e", "subject", "Patient/other"), ("Task/t", "for", "Patient/other")}
    assert common.read_json(case / "Task-t.json")["for"]["reference"] == "Patient/p1"
    assert common.read_json(case / "Task-t.json")["basedOn"] == [{"reference": "ServiceRequest/s"}]  # untouched
    assert common.read_json(case / "Organization-o.json")["subject"]["reference"] == "Patient/other"  # not clinical
    assert testgen_stage.assign_to_case_patient(case)["rewritten_references"] == []  # a second pass rewrites nothing
    (case / "Patient-p2.json").write_text(json.dumps({"resourceType": "Patient", "id": "p2"}), encoding="utf-8")
    with pytest.raises(common.StageProblem, match="exactly one Patient"):
        testgen_stage.assign_to_case_patient(case)


def test_a_signed_case_that_disagrees_is_a_problem(tmp_path, monkeypatch):
    signed = {"id": "g", "measure": "CMS50", "author": "wasm-parity",
              "signoff": {"reviewer": "conductor", "date": "2026-12-23", "verdict": "agreed"}, "expected": {"Numerator": True}}

    def agreeing(root, case, out_dir, **kwargs):
        return {"expected": case["expected"], "actual": {"Numerator": True}, "disagreements": {}}
    monkeypatch.setattr(testgen_stage, "_run_signed_case", agreeing)
    assert testgen_stage.run_gold(REPO, [signed], tmp_path)["cases"]["g"]["disagreements"] == {}

    def disagreeing(root, case, out_dir, **kwargs):
        return {"expected": case["expected"], "actual": {"Numerator": False},
                "disagreements": {"Numerator": {"expected": True, "actual": False}}, "card": "FHIR4-000"}
    monkeypatch.setattr(testgen_stage, "_run_signed_case", disagreeing)
    with pytest.raises(common.StageProblem, match="card the defect"):
        testgen_stage.run_gold(REPO, [signed], tmp_path)


def test_the_shipped_gold_cases_are_signed_by_the_conductor_and_state_their_patient():
    cases = testgen_stage.load_gold(Path(testgen_stage.__file__).with_name("gold_cases.json"))
    assert len(cases) == 4
    assert testgen_stage.gold_states(cases) == {"signed": [c["id"] for c in cases], "pending_review": []}
    for case in cases:
        assert case["signoff"] == {"reviewer": "conductor (independent)", "date": "2026-12-23", "verdict": "agreed",
                                   "basis": case["signoff"]["basis"]}
        assert case["reviewer"] != case["author"]
        assert case["evaluated_patient_id"] == "2feec6c6-7250-4391-a4ee-0d5006cc70bc" and case["measure"] == "CMS50"


def test_an_intermittent_product_error_is_never_covered_but_its_card_is_named(tmp_path, monkeypatch):
    signature = "local variable '_bound_aliases' referenced before assignment"
    monkeypatch.setattr(testgen_stage, "_registry", lambda: [])
    (tmp_path / "CMS125").mkdir()

    def coverage_failed(root, measure_id, out_dir, **kwargs):
        (out_dir / measure_id / "coverage.log").write_text(f"Traceback: {signature}\n", encoding="utf-8")
        raise testgen_stage.StepFailure("coverage", 1, "1 of 66 patients failed to evaluate")
    monkeypatch.setattr(testgen_stage, "run_measure", coverage_failed)
    with pytest.raises(common.StageProblem, match=r"PROBLEM|failed to evaluate.*FHIR4-183") as stopped:
        testgen_stage.run_measure_reported(REPO, "CMS125", tmp_path)
    assert "FHIR4-183" in str(stopped.value) and not isinstance(stopped.value, testgen_stage.StepFailure)
    assert testgen_stage.cards_named_by("something else") == []
