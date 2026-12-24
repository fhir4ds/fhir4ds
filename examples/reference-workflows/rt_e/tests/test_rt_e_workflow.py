"""Tests of the RT-E reference workflow (AMUX-338). Run from ``examples/reference-workflows``.

Unit tests plant faults in the pure logic. The integration tests run both real routes on the
built-in OMOP demo (``integration`` marker). dbt-dependent tests need the isolated environment
named by ``RT_E_DBT_PYTHON``; without it they are skipped with the install command as the reason.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from rt_e import common, data_tests, dependencies, parity, routes, scenarios, stage_input

REPO = Path(__file__).parents[4]
DEMO = REPO / "fhir4ds/viewdef/resources/omop/demo"
DBT_PYTHON = Path(os.environ["RT_E_DBT_PYTHON"]) if os.environ.get("RT_E_DBT_PYTHON") else None
needs_demo = pytest.mark.skipif(not (DEMO / "resources.ndjson").exists(), reason="built-in OMOP demo missing")
needs_dbt = pytest.mark.skipif(DBT_PYTHON is None, reason="RT_E_DBT_PYTHON not set: install the [dbt] extra in an "
                                   "isolated environment (python -m venv .venv-dbt && .venv-dbt/bin/pip install -e '.[dbt]' "
                                   "'duckdb==<the slot under test>') and point RT_E_DBT_PYTHON at its python")


# -- the pure logic, each with a planted fault ---------------------------------------


def test_the_repository_root_is_resolved_once_and_validated(tmp_path):
    assert common.require_repo_root(REPO) == REPO.resolve()
    with pytest.raises(common.StageProblem, match="is not the fhir4ds repository root"):
        common.require_repo_root(tmp_path)


def test_normalize_cell_keeps_null_distinct_from_every_string():
    assert parity.normalize_cell(None) is None                             # JSON null: no string can spell it
    assert parity.normalize_cell("") == {"s": ""} and parity.normalize_cell("None") == {"s": "None"}
    assert parity.normalize_cell(True) == {"b": True} and parity.normalize_cell(1.5) == {"f": "1.5"}


def test_digest_keeps_multiplicity_and_nulls():
    assert parity.digest_rows([["a"], ["a"]]) != parity.digest_rows([["a"]])
    assert parity.digest_rows([[None]]) != parity.digest_rows([[""]])
    assert parity.digest_rows([["a"], ["b"]]) == parity.digest_rows([["b"], ["a"]])  # order-independent


def test_compare_names_every_difference():
    left = parity.fingerprint([["id", "INTEGER"], ["v", "VARCHAR"]], [[1, None]])
    same = parity.fingerprint([["id", "INTEGER"], ["v", "VARCHAR"]], [[1, None]])
    assert parity.compare(left, same, left_name="l", right_name="r")["equal"]
    renamed = parity.fingerprint([["id", "BIGINT"], ["v", "VARCHAR"]], [[1, None]])
    kinds = {p["kind"] for p in parity.compare(left, renamed, left_name="l", right_name="r")["problems"]}
    assert kinds == {"column-types"}
    lost = parity.fingerprint([["id", "INTEGER"], ["v", "VARCHAR"]], [])
    assert "row-count" in {p["kind"] for p in parity.compare(left, lost, left_name="l", right_name="r")["problems"]}
    changed = parity.fingerprint([["id", "INTEGER"], ["v", "VARCHAR"]], [[1, "x"]])
    assert "rows" in {p["kind"] for p in parity.compare(left, changed, left_name="l", right_name="r")["problems"]}


def test_parity_table_reports_a_relation_only_one_route_has():
    fp = parity.fingerprint([["id", "INTEGER"]], [[1]])
    table = parity.parity_table({"a": fp, "b": fp}, {"a": fp})
    assert table["all_equal"] is False and table["only_direct"] == ["b"]
    assert table["only_dbt"] == []
    extra = parity.parity_table({"a": fp}, {"a": fp, "extra": fp})
    assert extra["all_equal"] is False and extra["only_dbt"] == extra["unexpected_dbt"] == ["extra"]   # never "expected"
    named = parity.parity_table({"a": fp}, {"a": fp, "extra": fp}, named_steps=("extra",))
    assert named["all_equal"] is True and named["unexpected_dbt"] == [] and named["dbt_rows"] == {"extra": 1}


def test_model_identity_unwraps_the_generated_file_and_finds_the_first_differing_line():
    body = "SELECT 1 AS x\nFROM t"
    wrapped = "{{ fhir4ds_require_engine('omop', 'main', 'resources') }}\n-- depends_on: x\n{% raw %}\n" + body + "\n{% endraw %}\n"
    assert parity.model_identity(body, wrapped)["equal"] is True
    other = parity.model_identity(body, wrapped.replace("AS x", "AS y"))
    assert other["equal"] is False and other["first_differing_line"] == 0 and "AS y" in other["right_line"]


def test_tree_digest_ignores_staged_input_and_dbt_output(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "a.sql").write_text("x", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "r.ndjson").write_text("{}", encoding="utf-8")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "run.json").write_text("{}", encoding="utf-8")
    assert sorted(parity.tree_digest(tmp_path, generated_only=True)) == ["models/a.sql"]
    assert len(parity.tree_digest(tmp_path)) == 3


def test_iter_resources_flattens_bundles_counts_empty_entries_and_refuses_bad_documents():
    bundle = {"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "Patient", "id": "p"}},
                                                   {"fullUrl": "urn:no-resource"}]}
    found, empty = stage_input.iter_resources([bundle, {"resourceType": "Observation"}])
    assert [r["resourceType"] for r in found] == ["Patient", "Observation"] and empty == 1
    with pytest.raises(common.StageProblem, match="no resourceType"):
        stage_input.iter_resources([{"id": "x"}])
    nested = {"resourceType": "Bundle", "entry": [{"resource": dict(bundle)}]}
    with pytest.raises(common.StageProblem, match="nested in a Bundle"):
        stage_input.iter_resources([nested])


def test_staging_writes_through_a_temporary_file(tmp_path):

    source = tmp_path / "in"
    source.mkdir()
    (source / "p.json").write_text(json.dumps({"resourceType": "Patient", "id": "p"}), encoding="utf-8")
    staged = stage_input.stage(source, tmp_path / "out")
    assert staged["resources"] == 1 and staged["bundle_entries_without_resource"] == 0
    assert not list((tmp_path / "out").glob("*.tmp"))


def test_a_missing_cohort_is_blocked_with_the_command_not_an_empty_run(tmp_path):
    with pytest.raises(common.Blocked, match="--cohort"):
        stage_input.flatten_input(tmp_path / "missing")


def test_data_test_plan_follows_the_real_columns():
    plan = data_tests.plan_tests({"person": ["person_id", "gender_source_value"],
                                  "visit_occurrence": ["visit_occurrence_id", "person_id"],
                                  "death": ["person_id", "death_date"], "device_exposure": ["value"]})
    assert [t["type"] for t in plan["person"]] == ["unique", "not_null", "not_null"]  # key + person_id (no self-reference test)
    assert [t["type"] for t in plan["visit_occurrence"]] == ["unique", "not_null", "not_null", "relationships"]
    assert [t["type"] for t in plan["death"]] == ["not_null", "relationships"]
    assert "device_exposure" not in plan
    document = json.loads(data_tests.render_yaml(plan, "omop"))
    first = document["models"][1]["data_tests"][0]
    assert list(first) == ["unique"] and first["unique"]["column_name"] == "visit_occurrence_id"  # one key per test


def test_dependency_listing_and_cross_check():
    listing = dependencies.render_listing({"b": ["a"], "a": []}, "omop")
    assert listing["models"] == 2 and listing["edges"] == 1 and listing["roots"] == ["a"] and "a --> b" in listing["mermaid"]
    assert dependencies.cross_check({"b": ["a"], "a": []}, {"b": ["a"], "a": []})["equal"]
    diff = dependencies.cross_check({"b": ["a"]}, {"b": ["a", "c"]})
    assert diff["equal"] is False and list(diff["differences"]) == ["b"]


def test_closure_of_ancestors_is_transitive():
    assert scenarios.closure("c", {"c": ["b"], "b": ["a"], "a": []}) == {"a", "b", "c"}


def test_only_view_and_table_are_accepted(tmp_path):
    (tmp_path / "dbt_project.yml").write_text("models:\n  p:\n    +materialized: view\n", encoding="utf-8")
    routes.set_materialized(tmp_path, "table")
    assert "+materialized: table" in (tmp_path / "dbt_project.yml").read_text(encoding="utf-8")
    with pytest.raises(common.StageProblem, match="not supported"):
        routes.set_materialized(tmp_path, "incremental")


def test_require_product_refuses_a_second_copy_of_fhir4ds(tmp_path, monkeypatch):
    import fhir4ds

    monkeypatch.setattr(fhir4ds, "__file__", str(tmp_path / "fhir4ds" / "__init__.py"))
    with pytest.raises(common.StageProblem, match="PYTHONPATH"):
        common.require_product(REPO)


# -- both real routes on the built-in demo --------------------------------------------


@pytest.mark.integration
@needs_demo
def test_direct_route_matches_the_authored_demo_expectation(tmp_path):
    common.require_product(REPO)
    staged = stage_input.stage(DEMO / "resources.ndjson", tmp_path / "data")
    direct = routes.direct_route(Path(staged["ndjson"]))
    from rt_e.run import demo_expectation

    check = demo_expectation(REPO, direct)
    assert check["ok"], check["tables"]
    assert direct["relations"]["person"]["rows"] == 2 and direct["relations"]["drug_exposure"]["rows"] == 3


@pytest.mark.integration
@needs_demo
@needs_dbt
def test_dbt_init_is_reproducible_and_the_models_are_identical(tmp_path):
    common.require_product(REPO)
    a = routes.dbt_init(REPO, tmp_path / "a", project_name="rt_e_test")
    b = routes.dbt_init(REPO, tmp_path / "b", project_name="rt_e_test")
    assert a["files"] == b["files"] and len(a["files"]) >= 24
    report = routes.model_identity_report(tmp_path / "a", REPO)
    assert report["all_equal"], [n for n, r in report["per_model"].items() if not r["equal"]]


@pytest.mark.integration
@needs_demo
@needs_dbt
def test_both_routes_agree_and_every_scenario_holds_on_the_demo(tmp_path):
    from rt_e import run as runner

    common.require_product(REPO)
    out = tmp_path / "run"
    code = runner.main(["--repo-root", str(REPO), "--out", str(out), "--cohort", "demo", "--dbt-python", str(DBT_PYTHON)])
    manifest = common.read_json(out / "run_manifest.json")
    assert code == 0, manifest["problems"]
    steps = manifest["steps"]
    assert steps["parity_views"]["parity"]["all_equal"] and steps["table_materialization"]["parity"]["all_equal"]
    assert steps["data_tests"]["passed"] == steps["data_tests"]["expected"] == 33
    assert steps["dependencies_cross_check"]["equal"] and steps["git_status_of_generated_project"]["ok"]
    # parity.csv: each side's own count, an explicit status, and the dbt-only counts of EACH route's own warehouse
    lines = [line.split(",") for line in (out / "parity.csv").read_text().splitlines()]
    assert lines[0] == runner.PARITY_HEADER and all(len(r) == len(lines[0]) for r in lines)
    by_key = {(r[0], r[1]): r for r in lines[1:]}
    assert len([k for k in by_key if k[0] == "demo"]) == 24 and len([k for k in by_key if k[0] == "demo/table"]) == 24
    assert all(r[-1] == "equal" for (cohort, name), r in by_key.items() if name.startswith("direct:"))
    for cohort, warehouse in (("demo", out / "warehouse.duckdb"), ("demo/table", out / "warehouse_table.duckdb")):
        built = routes.warehouse_relations(warehouse, None)["relations"]
        for name in parity.DBT_ONLY_NAMED_STEPS:
            assert by_key[(cohort, f"dbt:{name}")][2] == "" and by_key[(cohort, f"dbt:{name}")][3] == str(built[name]["rows"])
            assert by_key[(cohort, f"dbt:{name}")][-1] == "dbt-only named step"
    # the source-preservation scenarios ran their checks on content, in both modes
    staging, replaced = steps["staging_failure"]["modes"], steps["replaced_good_file"]["checks"]
    for mode in ("view", "table"):
        for case in staging[mode]["cases"].values():
            assert set(case["checks"]) == {"dbt_failed", "direct_refused", "source_equal_after_refusal", "source_equal_after_restoration",
                                           "relations_equal_after_refusal", "relations_equal_after_restoration", "no_candidate_table",
                                           "staged_files_restored", "restoration_run_ok"}
            assert case["source_before"] == case["source_after_refusal"] and case["source_before"]["rows"] == 11
    assert replaced["staged_files_restored"] and replaced["restoration_run_ok"] and replaced["source_equal_after_restoration"]
    failure = steps["model_failure"]["cases"]
    assert failure["view"]["victim"] == "visit_occurrence_source" and failure["view"]["not_built"] == [
        "visit_occurrence", "visit_occurrence_source"]                           # a real dbt run: the dependent is skipped…
    assert failure["view"]["statuses"]["visit_occurrence"] == "skipped" and "visit_occurrence" not in routes.warehouse_relations(
        out / "warehouse_modelfail_view.duckdb", None)["relations"]               # …and absent from the fresh warehouse
    assert failure["table"]["victim"] == "visit_occurrence" and failure["table"]["not_built"] == ["visit_occurrence"]
    for case in failure.values():
        assert case["failed_models"] == [case["victim"]] and case["relations_not_equal_to_direct"] == []
    assert len(failure["view"]["comparable_survivors"]) == 16 and len(failure["table"]["comparable_survivors"]) == 17


@pytest.mark.integration
@needs_demo
def test_the_eob_view_definition_is_accepted_by_the_public_generator():

    from rt_e import examples_queries

    sql = examples_queries.eob_extract_sql("resources")
    assert "ExplanationOfBenefit" in sql and "total_submitted" in sql


@pytest.mark.integration
@needs_demo
def test_without_dbt_the_dbt_steps_are_blocked_not_skipped(tmp_path):
    from rt_e import run as runner

    common.require_product(REPO)
    out = tmp_path / "run"
    code = runner.main(["--repo-root", str(REPO), "--out", str(out), "--cohort", "demo"])
    manifest = common.read_json(out / "run_manifest.json")
    assert code == 3 and manifest["status"] == "BLOCKED"
    assert "install" in manifest["steps"]["dbt_environment"]["reason"] and manifest["problems"] == []


# -- every scenario predicate, each with a planted fault ---------------------------------


def _results(passed, failed=0):
    return {"passed": passed, "failed": failed, "total": passed + failed, "per_model": {}, "skipped": 0, "seconds": 0}


def test_run_counts_need_every_expected_model():
    assert scenarios.run_counts_ok(0, _results(24), 24)
    assert not scenarios.run_counts_ok(2, _results(24), 24)          # failed exit
    assert not scenarios.run_counts_ok(0, _results(23, 1), 24)       # one failure
    assert not scenarios.run_counts_ok(0, _results(20), 24)          # fewer ran than expected


def test_parity_ok_needs_relations_and_no_direct_only_relation():
    fp = parity.fingerprint([["id", "INTEGER"]], [[1]])
    assert scenarios.parity_ok(parity.parity_table({"a": fp}, {"a": fp}))
    assert not scenarios.parity_ok(parity.parity_table({}, {}))                    # nothing compared
    assert not scenarios.parity_ok(parity.parity_table({"a": fp, "b": fp}, {"a": fp}))  # b missing from dbt


def test_selection_variant_and_repeat_predicates():
    assert scenarios.selection_ok(0, {"a", "b"}, {"a", "b"}, True)
    assert not scenarios.selection_ok(0, {"b"}, {"a", "b"}, True) and not scenarios.selection_ok(0, {"a", "b"}, {"a", "b"}, False)
    fp = parity.fingerprint([["id", "INTEGER"]], [[1]])
    good = parity.parity_table({"a": fp}, {"a": fp})
    v = scenarios.variant_ok(0, _results(24), 24, good, "sha1", "sha2", 2, 3)
    assert v["ok"] and set(v["checks"]) == {"dbt_run", "parity", "input_hash_differs", "person_rows_changed"}
    assert not scenarios.variant_ok(0, _results(24), 24, good, "sha1", "sha1", 2, 3)["ok"]   # same input
    assert not scenarios.variant_ok(0, _results(24), 24, good, "sha1", "sha2", 2, 2)["ok"]  # nothing changed
    assert scenarios.repeat_ok(0, {"a": "d"}, {"a": "d"})
    assert not scenarios.repeat_ok(0, {"a": "d"}, {"a": "e"}) and not scenarios.repeat_ok(0, {}, {})
    # the staging-failure and model-failure predicates: test_external_review_pr135.py (PR135-R03, R05)


def test_direct_refusal_counts_only_the_loaders_own_content_error():
    assert scenarios.direct_refusal(ValueError("Malformed JSON at line 1 in data/bad.ndjson"))
    assert scenarios.direct_refusal(ValueError("missing resourceType"))
    assert not scenarios.direct_refusal(FileNotFoundError("gone"))          # a missing file is not a refusal of content
    assert not scenarios.direct_refusal(RuntimeError("Malformed JSON"))      # not the loader's error type


def test_failing_tests_are_named_from_the_dbt_log():
    log = "...\nFailure in test not_null_visit_occurrence_id (models/_rt_e_data_tests.yml)\n  Got 1 result\nFailure in test unique_x (y.yml)\n"
    assert data_tests.failing_tests_from_log(log) == ["not_null_visit_occurrence_id", "unique_x"]
    assert data_tests.failing_tests_from_log("Done. PASS=33") == []


def test_digest_rows_cannot_be_confused_by_a_cell_with_a_separator():
    assert parity.digest_rows([["a\x1fb"]]) != parity.digest_rows([["a", "b"]])


def test_a_blocked_early_step_gives_3_and_a_complete_manifest(tmp_path):
    from rt_e import run as runner

    common.require_product(REPO)
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "run"
    code = runner.main(["--repo-root", str(REPO), "--out", str(out), "--cohort", str(empty)])
    manifest = common.read_json(out / "run_manifest.json")
    assert code == 3 and manifest["status"] == "BLOCKED" and manifest["problems"] == []
    blocked = [v for v in manifest["steps"].values() if isinstance(v, dict) and v.get("status") == "BLOCKED"]
    assert blocked and any("--cohort demo" in b["reason"] for b in blocked)


def test_skipped_steps_make_a_run_blocked(tmp_path):
    from rt_e import run as runner

    common.require_product(REPO)
    out = tmp_path / "run"
    code = runner.main(["--repo-root", str(REPO), "--out", str(out), "--cohort", "demo", "--skip-scenarios", "--skip-data-tests"])
    manifest = common.read_json(out / "run_manifest.json")
    assert code == 3 and manifest["skipped_steps"] and manifest["steps"]["model_failure"]["status"] == "SKIPPED"


AUTHORED_EOBS = [
    {"resourceType": "Patient", "id": "p1", "gender": "female", "birthDate": "1970-01-01"},
    {"resourceType": "ExplanationOfBenefit", "id": "e1", "status": "active", "use": "claim", "outcome": "complete",
     "type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/claim-type", "code": "professional"}]},
     "patient": {"reference": "Patient/p1"}, "insurer": {"reference": "Organization/o1"}, "created": "2026-03-01",
     "total": [{"category": {"coding": [{"code": "submitted"}]}, "amount": {"value": 120.5, "currency": "USD"}},
               {"category": {"coding": [{"code": "paid"}]}, "amount": {"value": 100.0, "currency": "USD"}}]},
    {"resourceType": "ExplanationOfBenefit", "id": "e2", "status": "active", "use": "claim",
     "type": {"coding": [{"code": "institutional"}]}, "patient": {"reference": "Patient/p1"}, "created": "2026-04-01",
     "total": [{"category": {"coding": [{"code": "submitted"}]}, "amount": {"value": 10.0, "currency": "USD"}}]},
]


def test_the_eob_extract_returns_the_authored_values_when_executed():
    from rt_e import examples_queries

    import fhir4ds

    common.require_product(REPO)
    con = fhir4ds.create_connection()
    assert fhir4ds.FHIRDataLoader(con).load_resources(AUTHORED_EOBS) == 3
    try:
        cur = con.execute(examples_queries.eob_extract_sql("resources"))
        columns = [d[0] for d in cur.description]
        rows = sorted(cur.fetchall(), key=lambda r: r[0])
    finally:
        con.close()
    by_id = {r[columns.index("eob_id")]: dict(zip(columns, r, strict=True)) for r in rows}
    assert set(by_id) == {"e1", "e2"}
    e1 = by_id["e1"]
    assert e1["patient_ref"] == "Patient/p1" and e1["insurer_ref"] == "Organization/o1" and e1["claim_type"] == "professional"
    assert float(e1["total_submitted"]) == 120.5 and float(e1["total_paid"]) == 100.0 and e1["currency"] == "USD"
    assert by_id["e2"]["total_paid"] is None and by_id["e2"]["insurer_ref"] is None   # absent in the source: NULL
