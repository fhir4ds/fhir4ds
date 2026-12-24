"""Planted-fault tests of the external review of PR #133 (reference-review-remediation, 2026-12-24).

One group per finding (PR133-R01 .. R04). Everything here is a pure probe of a gate function
with fake documents; nothing runs the profiler, a measure or testgen, and nothing asserts a
value the engine produced.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from rt_d import benchmark, common, dqm_stage, expected, profile_stage, testgen_stage


def _kinds(result: dict) -> list[tuple]:
    return sorted(((d.get("patient_id"), d.get("population"), d["kind"]) for d in result["disagreements"]), key=str)


# -- PR133-R01: the comparison covers the whole patient/population matrix ----------------------


def test_r01_a_missing_patient_and_an_omitted_false_population_are_disagreements():
    # identical row counts, different patient sets: A twice stands in for B
    rows = [{"patient_id": "A", "Numerator": "True"}, {"patient_id": "A", "Numerator": "True"}]
    want = {"A": {"Numerator": True}, "B": {"Numerator": False}}
    # the counts are equal here (2 and 2): only the ids tell the rows apart
    assert _kinds(dqm_stage.compare_populations(rows, want)) == [("A", None, "patient-duplicate"), ("B", None, "patient-missing")]
    # a population the reports expect FALSE is verified as much as one they expect true
    omitted = dqm_stage.compare_populations([{"patient_id": "A", "Numerator": "True"}],
                                            {"A": {"Numerator": True, "Denominator Exclusions": False}})
    assert _kinds(omitted) == [("A", "Denominator Exclusions", "not-evaluated")]
    assert omitted["disagreements"]  # the gate fails on it


def test_r01_duplicate_missing_and_unexpected_ids_are_reported_independently():
    rows = [{"patient_id": "A", "Denominator": "True"}, {"patient_id": "A", "Denominator": "False"},
            {"patient_id": "C", "Denominator": "False"}, {"patient_id": "D", "Denominator": "True"}]
    want = {"A": {"Denominator": True}, "B": {"Denominator": False}, "D": {"Denominator": True}}
    kinds = _kinds(dqm_stage.compare_populations(rows, want))
    assert ("A", None, "patient-duplicate") in kinds
    assert ("B", None, "patient-missing") in kinds
    assert ("C", None, "patient-not-in-reports") in kinds
    assert ("A", "Denominator", "flag") in kinds  # the second A row is compared too, not dropped
    assert not any(k[0] == "D" for k in kinds)
    clean = dqm_stage.compare_populations([{"patient_id": "A", "Denominator": "True"}, {"patient_id": "B", "Denominator": "False"},
                                           {"patient_id": "D", "Denominator": "True"}], want)
    assert clean["disagreements"] == [] and clean["expected_patients"] == 3


def test_r01_a_column_outside_the_measure_populations_is_reported_not_ignored():
    # a column no MeasureReport defines cannot be verified against anything independent
    rows = [{"patient_id": "A", "Numerator": "True", "SDE Sex": "True"}]
    result = dqm_stage.compare_populations(rows, {"A": {"Numerator": True}})
    assert _kinds(result) == [(None, "SDE Sex", "column-not-in-reports")]  # reported once per column, for no patient
    # a population OTHER patients' reports define is verified for every patient
    rows = [{"patient_id": "A", "Numerator": "True"}, {"patient_id": "B", "Numerator": "True", "Denominator": "False"}]
    want = {"A": {"Numerator": True}, "B": {"Numerator": True, "Denominator": False}}
    assert _kinds(dqm_stage.compare_populations(rows, want)) == [("A", "Denominator", "not-evaluated")]


def test_r01_unavailable_values_are_rejected_never_read_as_false():
    want = {"A": {"Numerator": False}}
    for cell in ("", "None", "null", "unavailable", "maybe"):
        result = dqm_stage.compare_populations([{"patient_id": "A", "Numerator": cell}], want)
        assert _kinds(result) == [("A", "Numerator", "unavailable-value")], cell
    with pytest.raises(common.StageProblem, match="not a population flag"):
        common.parse_bool("")


def test_r01_a_gold_population_needs_an_integer_count_and_one_code(tmp_path):
    def report(*populations, groups=None):
        return {"resourceType": "MeasureReport", "group": groups if groups is not None else [{"population": list(populations)}]}

    numerator = {"code": {"coding": [{"code": "numerator"}]}, "count": 0}
    assert expected.flags_from_measure_report(report(numerator)) == {"Numerator": False}
    for bad_count in ("1", 1.0, -1, True, None):
        with pytest.raises(expected.ExpectedReportError, match="count"):
            expected.flags_from_measure_report(report({**numerator, "count": bad_count}))
    with pytest.raises(expected.ExpectedReportError, match="twice"):
        expected.flags_from_measure_report(report(numerator, {**numerator, "count": 1}))


# -- PR133-R02: normal/audit parity needs identity and multiplicity ----------------------------------


def _results(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def test_r02_one_expected_result_file_and_unique_patients(tmp_path):
    normal, audit = tmp_path / "normal", tmp_path / "audit"
    _results(normal, "results.csv", "patient_id,Denominator\nA,True\nA,False\n")
    with pytest.raises(common.StageProblem, match="duplicate patient"):
        benchmark.population_flags(normal)
    # two contradictory rows, the last false, against one false audit row: NOT equivalent
    _results(normal, "results.csv", "patient_id,Denominator\nA,True\nA,False\nB,False\n")
    _results(audit, "results.csv", "patient_id,Denominator\nA,False\nB,False\n")
    with pytest.raises(common.StageProblem, match="duplicate patient"):
        benchmark.audit_agrees(benchmark.population_flags(normal), benchmark.population_flags(audit))
    _results(audit, "results.csv", 'patient_id,Denominator\nA,false\nB,"{""result"": false}"\n')
    assert benchmark.audit_agrees({"A": {"Denominator": True}, "B": {"Denominator": False}},
                                  benchmark.population_flags(audit)) == ["A"]


def test_r02_extra_missing_and_stale_result_files_are_refused(tmp_path):
    (tmp_path / "run").mkdir()
    with pytest.raises(common.StageProblem, match="no results.csv"):
        benchmark.population_flags(tmp_path / "run")
    _results(tmp_path / "run", "results.csv", "patient_id,Denominator\nA,True\n")
    assert benchmark.population_flags(tmp_path / "run") == {"A": {"Denominator": True}}
    _results(tmp_path / "run" / "old", "results.csv", "patient_id,Denominator\nA,False\n")  # a stale file in a reused directory
    with pytest.raises(common.StageProblem, match="exactly one results.csv"):
        benchmark.population_flags(tmp_path / "run")


def test_r02_a_missing_or_inconsistent_column_is_refused_on_both_sides(tmp_path):
    normal, audit = tmp_path / "normal", tmp_path / "audit"
    _results(normal, "results.csv", "patient_id,Denominator,Numerator\nA,True,False\n")
    _results(audit, "results.csv", "patient_id,Denominator\nA,True\n")  # the audit run lost a population
    plain, audited = benchmark.population_flags(normal), benchmark.population_flags(audit)
    assert benchmark.audit_agrees(plain, audited) == ["A", "column 'Numerator' missing from the audit run"]
    assert benchmark.audit_agrees(audited, plain) == ["A", "column 'Numerator' missing from the normal run"]
    _results(audit, "results.csv", "patient_id,Denominator,Numerator\nA,True\nB,False,False\n")
    with pytest.raises(common.StageProblem, match="schema"):
        benchmark.population_flags(audit)  # row A has no Numerator cell
    _results(audit, "results.csv", "Denominator\nTrue\n")
    with pytest.raises(common.StageProblem, match="patient_id"):
        benchmark.population_flags(audit)


def test_r02_the_result_must_cover_the_source_patients():
    ids = {"A", "B"}
    assert benchmark.scope_problems({"A": {}, "B": {}}, ids) == []
    assert benchmark.scope_problems({"A": {}, "C": {}}, ids) == ["patient C is in the results but not in the source",
                                                                "patient B is in the source but not in the results"]


# -- PR133-R03: the profile gate reads the comparison it was given ----------------------------------


def _profile(mode="execute", completion="complete", completed=5, stable=True, requested_engine="native"):
    return {"error": None, "identity": {"run": {"mode": mode, "requested_engine": requested_engine},
                                        "engine": {"name": "x"}},
            "stages": {"execute_ms": {"completion": completion, "samples_completed": completed, "samples_requested": 5,
                                      "median": {"status": "measured", "value": 1}},
                       "execute_prepared_ms": {"completion": completion, "samples_completed": completed,
                                               "samples_requested": 5},
                       "plan_ms": {"value": 1}},
            "results": {"rows": [["A"]], "columns": ["patient_id"], "content": {"digest_exact": "d"},
                        "stable_across_samples": {"status": "measured", "value": stable}},
            "function_backends": [], "ctes": [], "sql": "select 1"}


def _run(measure="CMS130", engine="native", **kwargs):
    return {"measure": measure, "engine": engine, "exit": 0, "sha256": "x", "facts": profile_stage.profile_facts(_profile(**kwargs)),
            "translate_only": kwargs.get("mode") == "translate-only", "profile": "b.json" if engine == "native" else "a.json"}


def _comparable(**overrides):
    document = {"schema_version": "2", "before": "b.json", "after": "a.json", "refusal": None, "warnings": [],
                "settings_differ": False, "not_comparable": None, "input_refusals": [], "input_warnings": [],
                "inputs_unverified": False, "costs": {"stages": []},
                "equivalence": {"cls": "same", "statement": "results equivalent", "comparable": True}, "exit_code": 0}
    return {**document, **overrides}


def _compare(document=None, exit_code=0, refusal=None):
    record = {"exit": exit_code, "before": "b.json", "after": "a.json", "compare_fresh": document is not None}
    if document is not None:
        record["compare"] = document
    if refusal is not None:
        record["refusal"] = refusal
    return record


REFUSED_LINE = ("fhir4ds profile compare: REFUSED, input_identity.source_relation: the inputs that ran differ: "
                "table (5 rows, abcd…) vs table (3 rows, dcba…)")
#: What the product prints for the stage's deliberately mismatched comparison: two different
#: measures on one fixture differ in their contract, and in whatever else the stage varied.
CONTRACT_LINE = ("fhir4ds profile compare: REFUSED, contract_hash: the two profiles were not computed for the "
                 "same contract_hash: 3f2a… vs 9c71…")
MISMATCHED = CONTRACT_LINE + "\n" + REFUSED_LINE


def test_r03_the_engines_comparison_needs_a_comparable_verified_result():
    runs = [_run(), _run(engine="fallback", requested_engine="fallback")]
    assert profile_stage.stage_problems(runs, _compare(_comparable()), _compare(exit_code=2, refusal=MISMATCHED),
                                        {"exit": 0}, {"exit": 0}) == []
    bad = {
        "exit 0 without a document": _compare(),
        "not comparable": _compare(_comparable(not_comparable="unstable", equivalence=None, costs=None)),
        "refused by the product": _compare(_comparable(refusal={"field": "snapshot", "reason": "x"}, equivalence=None, costs=None), 2),
        "results differ": _compare(_comparable(equivalence={"cls": "content", "comparable": False}, costs=None), 1),
        "inputs unverified": _compare(_comparable(inputs_unverified=True, input_warnings=[{"field": "input_identity.fixture"}])),
        "document of another comparison": _compare(_comparable(before="other.json")),
        "document disagrees with the exit": _compare(_comparable(exit_code=1)),
        "wrong path": _compare(exit_code=2, refusal="Error: no such file: b.json"),
        "stale document": {**_compare(_comparable()), "compare_fresh": False},
    }
    for name, record in bad.items():
        problems = profile_stage.stage_problems(runs, record, _compare(exit_code=2, refusal=MISMATCHED),
                                                {"exit": 0}, {"exit": 0})
        assert problems, name
    # native against native again is not the engine comparison the stage claims
    assert profile_stage.stage_problems([_run(), _run(engine="fallback", requested_engine="native")], _compare(_comparable()),
                                        _compare(exit_code=2, refusal=MISMATCHED), {"exit": 0}, {"exit": 0})


def test_r03_the_refusal_must_be_the_products_input_identity_one():
    refused = lambda text, code=2: _compare(exit_code=code, refusal=text)  # noqa: E731
    assert profile_stage.check_refusal(refused(MISMATCHED)) == []
    for text, code in (("Error: cannot open input b.json", 2),
                       ("fhir4ds profile compare: REFUSED, identity: the profile contradicts itself", 2),
                       ("fhir4ds profile compare: REFUSED, engine: native vs fallback", 2),
                       (REFUSED_LINE, 1), (None, 2)):
        assert profile_stage.check_refusal(refused(text, code)), text
    # two different measures on one fixture are refused on contract_hash: a differing workload input
    for field in profile_stage.WORKLOAD_IDENTITY_FIELDS:
        text = MISMATCHED + f"\nfhir4ds profile compare: REFUSED, {field}: differ: a vs b"
        assert profile_stage.check_refusal(refused(text)) == [], field
    # a refused comparison writes no document: one that is there is stale
    stale = {**refused(MISMATCHED), "compare_fresh": True, "compare": _comparable()}
    assert any("stale" in p for p in profile_stage.check_refusal(stale))


def test_r03_the_mismatched_comparison_is_refused_on_the_measure_itself():
    """CR-004: two different measures differ in their contract. A refusal that names any other
    workload field is a refusal of something else, not the comparison the stage made."""
    line = lambda field: f"fhir4ds profile compare: REFUSED, {field}: differ: a vs b"  # noqa: E731
    assert profile_stage.check_refusal(_compare(exit_code=2, refusal=CONTRACT_LINE)) == []
    assert profile_stage.check_refusal(_compare(exit_code=2, refusal=REFUSED_LINE))  # input identity alone is not the measure mismatch
    for fields in (["terminology", "populations", "parameters"], ["input_identity.fixture"]):
        problems = profile_stage.check_refusal(_compare(exit_code=2, refusal="\n".join(map(line, fields))))
        assert problems == ["refused without 'contract_hash': two different measures have different contracts, "
                            "so this refusal is not the deliberately mismatched comparison"], fields


def test_r03_the_accepted_refusal_fields_are_the_products_own():
    # restated in the harness so the stage calls only the CLI; this tripwire keeps the two equal
    from fhir4ds.profile import compare as product_compare

    assert product_compare.REFUSED_FIELDS == profile_stage.WORKLOAD_IDENTITY_FIELDS


def test_r03_an_execution_profile_must_be_complete_and_stable():
    assert profile_stage.check_runs([_run(), _run(measure="CMS0334", mode="translate-only")]) == []
    for label, run in (("failed capture", _run(engine="fallback") | {"facts": _run()["facts"] | {"error": {"stage": "execute"}}}),
                       ("incomplete", _run(completion="incomplete", completed=3)),
                       ("unstable", _run(stable=False)),
                       ("zero samples", _run(completed=0)),
                       ("prepare only", _run(mode="plan-only")),
                       ("no profile written", {"measure": "CMS130", "engine": "native", "exit": 0}),
                       ("process failed", _run() | {"exit": 1})):
        assert profile_stage.check_runs([run]), label
    # translate-only is structural on its own terms: it claims no execution
    assert any("translate" in p for p in profile_stage.check_runs([_run(mode="translate-only") | {"translate_only": False}]))
    wrong_mode = _run() | {"translate_only": True}
    assert profile_stage.check_runs([wrong_mode]) == ["CMS130/native: a translate-only run whose artifact says mode 'execute'"]


def test_r03_the_refusal_line_is_the_one_the_product_prints():
    # the parser reads the product's own line; the format string is what pins it
    source = (Path(__file__).parents[4] / "fhir4ds/cli/profile.py").read_text(encoding="utf-8")
    assert 'print(f"fhir4ds profile compare: REFUSED, {refusal.field}: {refusal.reason}: "' in source
    assert "{refusal.before} vs {refusal.after}" in source


# -- PR133-R04: every generated candidate is accounted for in the replay --------------------------


def _candidates(*ids, status="needs_review"):
    return {"candidates": [{"id": i, "status": status, "proposed_expected": None} for i in ids]}


def _replay(*outcomes, ok=True, replayed=None, mismatches=0):
    results = {"ok": "ok", "skipped": "skipped", "error": "error", "mismatch": "mismatch"}
    return {"schema": 1, "ok": ok, "replayed": sum(r != "skipped" for _, r in outcomes) if replayed is None else replayed,
            "mismatches": mismatches, "outcomes": [{"id": i, "result": results[r]} for i, r in outcomes]}


def _coverage(patients=3):
    return {"schema": 1, "header": {"decision_points": 2, "patients_observed": patients}, "decision_points": [], "observations": []}


def test_r04_the_replay_accounts_for_every_candidate_and_ends_clean():
    candidates = _candidates("c1", "c2") | {"candidates": _candidates("c1", "c2")["candidates"] + [
        {"id": "c3", "status": "blocked", "proposed_expected": None}]}
    replay = _replay(("c1", "ok"), ("c2", "ok"), ("c3", "skipped"))
    assert testgen_stage.check_replay(candidates, replay, _coverage(), _coverage()) == []
    assert testgen_stage.replay_accounting(candidates, replay) == {
        "generated": 3, "replayed": 3, "ok": 2, "skipped": 1, "skipped_blocked": 1, "error": 0, "mismatch": 0}


def test_r04_zero_dropped_duplicate_and_false_verdicts_are_problems():
    coverage = _coverage()
    cases = {
        "zero candidates": (_candidates(), _replay()),
        "dropped candidate": (_candidates("c1", "c2"), _replay(("c1", "ok"))),
        "duplicate replay id": (_candidates("c1"), _replay(("c1", "ok"), ("c1", "ok"))),
        "duplicate generated id": ({"candidates": _candidates("c1")["candidates"] * 2}, _replay(("c1", "ok"), ("c1", "ok"))),
        "false verdict, zero mismatches": (_candidates("c1"), _replay(("c1", "ok"), ok=False)),
        "verdict missing": (_candidates("c1"), {k: v for k, v in _replay(("c1", "ok")).items() if k != "ok"}),
        "error outcome under ok": (_candidates("c1", "c2"), _replay(("c1", "ok"), ("c2", "error"))),
        "blocked candidate replayed": (_candidates("c1", status="blocked"), _replay(("c1", "ok"))),
        "mismatch count lies": (_candidates("c1"), _replay(("c1", "mismatch"))),
        "unknown candidate replayed": (_candidates("c1"), _replay(("c1", "ok"), ("zz", "ok"))),
        "no outcomes list": (_candidates("c1"), {k: v for k, v in _replay(("c1", "ok")).items() if k != "outcomes"}),
    }
    for name, (candidates, replay) in cases.items():
        assert testgen_stage.check_replay(candidates, replay, coverage, coverage), name
    # every candidate blocked: nothing was replayed, so the replay verified nothing (CR-005)
    all_blocked = {"candidates": [{"id": "c1", "status": "blocked", "proposed_expected": None},
                                  {"id": "c2", "status": "blocked", "proposed_expected": None}]}
    assert testgen_stage.check_replay(all_blocked, _replay(("c1", "skipped"), ("c2", "skipped")), coverage, coverage) == [
        "no candidate was replayed (ok + error + mismatch = 0): the replay verified nothing"]


def test_r04_coverage_must_be_clean_before_and_after():
    candidates, replay = _candidates("c1"), _replay(("c1", "ok"))
    assert testgen_stage.check_replay(candidates, replay, _coverage() | {"errors": []}, _coverage()) == []
    for before, after in ((_coverage() | {"errors": [{"patient_id": "p"}]}, _coverage()),
                          (_coverage(), None),
                          (_coverage(), {"header": {"decision_points": 2}}),
                          (_coverage(), _coverage(patients=0)),
                          (_coverage(), _coverage() | {"errors": [{"patient_id": "c9"}]})):
        assert testgen_stage.check_replay(candidates, replay, before, after), (before, after)
