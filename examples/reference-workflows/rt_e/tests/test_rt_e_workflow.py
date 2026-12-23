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
    assert parity.normalize_cell(None) == parity.NULL
    assert parity.NULL not in (parity.normalize_cell(""), parity.normalize_cell("null"), parity.normalize_cell("None"))
    assert parity.normalize_cell(True) == "true" and parity.normalize_cell(1.5) == "1.5"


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
    assert parity.parity_table({"a": fp}, {"a": fp, "extra": fp})["all_equal"] is True and table["only_dbt"] == []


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


def test_iter_resources_flattens_bundles_and_refuses_a_document_without_a_type():
    bundle = {"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "Patient", "id": "p"}},
                                                   {"fullUrl": "urn:no-resource"}]}
    found = stage_input.iter_resources([bundle, {"resourceType": "Observation"}])
    assert [r["resourceType"] for r in found] == ["Patient", "Observation"]  # the entry without a resource is not a resource
    with pytest.raises(common.StageProblem, match="no resourceType"):
        stage_input.iter_resources([{"id": "x"}])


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
    assert scenarios._closure("c", {"c": ["b"], "b": ["a"], "a": []}) == {"a", "b", "c"}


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

    check = demo_expectation(direct)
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
    assert (out / "parity.csv").exists() and (out / "parity.csv").read_text().count("\n") > 18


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
