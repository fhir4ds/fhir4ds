"""The scenarios the card asks for (RT-E).

Each scenario RUNS things (infrastructure) and then judges the outcome with a PURE predicate
(``*_ok``) that the unit tests exercise with planted faults. Nothing is asserted by a scenario
that did not run, and nothing that ran is merely recorded when the card asks for it to hold.

A. baseline parity (views)                    E. repeat run (view and table)
B. table materialization                      F1. staging failure: a bad file under data/
C. selected model plus ancestors              F2. a model fails after a successful swap
D. changed input snapshot (add / remove)

Parity is between two routes of one generator on one input; it is not correctness.
"""

from __future__ import annotations

import json

from .parity import parity_table
from .routes import (
    copy_project,
    dbt_command,
    direct_route,
    generated_models,
    read_warehouse,
    run_results,
    set_materialized,
    warehouse_relations,
)

CANDIDATE_PREFIX = "_fhir4ds_staging_"
SELECT_TARGET = "visit_occurrence"
# The six relations the dbt project NAMES as models and the direct composition inlines into
# ``drug_exposure``. Structural (it comes from the composition manifest), so it holds for any
# cohort; pinned against the built-in demo by the tests.
DBT_ONLY_NAMED_STEPS = ("drug_exposure__immunization", "drug_exposure__medication_administration",
                        "drug_exposure__medication_dispense", "drug_exposure__medication_request",
                        "drug_exposure__medication_statement", "omop_conceptmap")


# -- pure predicates ------------------------------------------------------------------


def run_counts_ok(exit_code: int, results: dict, expected: int) -> bool:
    return exit_code == 0 and results["passed"] == expected and results["failed"] == 0 and results["total"] == expected


def parity_ok(parity: dict) -> bool:
    """Every shared relation equal AND the direct route built exactly the relations the composition
    defines (a cohort that yields nothing on both routes is not a parity)."""
    return parity["all_equal"] and not parity["only_direct"] and len(parity["relations"]) > 0


def selection_ok(exit_code: int, built: set, expected: set, target_equal: bool) -> bool:
    return exit_code == 0 and built == expected and target_equal


def variant_ok(run_exit: int, results: dict, expected_models: int, parity: dict, staged_sha: str, variant_sha: str,
               rows_before, rows_after) -> dict:
    checks = {"dbt_run": run_counts_ok(run_exit, results, expected_models), "parity": parity_ok(parity),
              "input_hash_differs": staged_sha != variant_sha, "person_rows_changed": rows_before != rows_after}
    return {"ok": all(checks.values()), "checks": checks}


def repeat_ok(exit_code: int, before: dict, after: dict) -> bool:
    return exit_code == 0 and bool(before) and before == after


def staging_case_ok(dbt_exit: int, source_ids_equal: bool, no_candidate_table: bool, relations_equal: bool) -> dict:
    checks = {"dbt_failed": dbt_exit != 0, "source_ids_equal": source_ids_equal, "no_candidate_table": no_candidate_table,
              "relations_equal": relations_equal}
    return {"ok": all(checks.values()), "checks": checks}


def direct_refusal(error: Exception) -> bool:
    """The strict loader's OWN refusal of the content: a loader error that names the file's defect.
    A missing file is not a refusal of the content."""
    message = str(error)
    return isinstance(error, ValueError) and ("Malformed JSON" in message or "resourceType" in message)


def model_failure_ok(dbt_exit: int, failed_models: list, victim: str, relations_missing: list) -> dict:
    checks = {"dbt_failed": dbt_exit != 0, "victim_failed": victim in failed_models,
              "only_victim_missing": relations_missing == [victim]}
    return {"ok": all(checks.values()), "checks": checks}


def closure(name: str, dependencies: dict) -> set:
    seen, stack = set(), [name]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(dependencies.get(current, ()))
    return seen


# -- the scenarios (infrastructure) -----------------------------------------------------


def _relations(warehouse, names: list[str]) -> dict:
    return warehouse_relations(warehouse, names)["relations"]


def baseline(repo_root, project, dbt_python, warehouse, direct: dict, names: list[str]) -> dict:
    run = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    results = run_results(project)
    parity = parity_table(direct["relations"], _relations(warehouse, names))
    expected = len(generated_models(project, repo_root)["models"])
    return {"ok": run_counts_ok(run["exit"], results, expected) and parity_ok(parity),
            "run": {"exit": run["exit"], "done": run["done_line"]}, "results": results, "parity": parity,
            "materialization": "view"}


def table_materialization(repo_root, project, dbt_python, direct: dict, names: list[str], out) -> dict:
    copy = copy_project(project, out / "project_table")
    set_materialized(copy, "table")
    warehouse = out / "warehouse_table.duckdb"
    run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
    results = run_results(copy)
    parity = parity_table(direct["relations"], _relations(warehouse, names))
    types = dict(read_warehouse(warehouse, "SELECT table_name, table_type FROM information_schema.tables "
                                          "WHERE table_schema = 'omop'"))
    all_tables = bool(types) and all(v == "BASE TABLE" for v in types.values())
    expected = len(generated_models(project, repo_root)["models"])
    return {"ok": run_counts_ok(run["exit"], results, expected) and parity_ok(parity) and all_tables,
            "run": {"exit": run["exit"], "done": run["done_line"]}, "results": results, "parity": parity,
            "relation_types": types}


def selected_with_ancestors(repo_root, project, dbt_python, direct: dict, out) -> dict:
    copy = copy_project(project, out / "project_select")
    warehouse = out / "warehouse_select.duckdb"
    run = dbt_command(dbt_python, copy, "run", "--select", f"+{SELECT_TARGET}", warehouse=warehouse)
    results = run_results(copy)
    ancestors = closure(SELECT_TARGET, generated_models(project, repo_root)["dependencies"])
    built = set(results["per_model"])
    parity = parity_table({SELECT_TARGET: direct["relations"][SELECT_TARGET]}, _relations(warehouse, [SELECT_TARGET]))
    return {"ok": selection_ok(run["exit"], built, ancestors, parity_ok(parity)), "run": {"exit": run["exit"]},
            "built": sorted(built), "expected": sorted(ancestors), "target_parity": parity, "results": results}


def changed_input(repo_root, project, dbt_python, staged, direct: dict, names: list[str], out) -> dict:
    """Add one patient, then remove one patient's resources: each is a NEW input with its own hash."""
    documents = [json.loads(line) for line in staged.read_text(encoding="utf-8").splitlines() if line.strip()]
    patients = sorted(d["id"] for d in documents if d.get("resourceType") == "Patient")
    added = documents + [{"resourceType": "Patient", "id": "rt-e-added-patient", "gender": "female",
                          "birthDate": "1980-01-01"}]
    first = patients[0]
    removed = [d for d in documents if f"Patient/{first}" not in json.dumps(d) and d.get("id") != first]
    staged_sha = routes_sha256(staged)
    expected = len(generated_models(project, repo_root)["models"])
    rows = {}
    for label, docs in (("add_one_patient", added), ("remove_one_patient", removed)):
        variant_dir = out / label
        variant_dir.mkdir(parents=True, exist_ok=True)
        variant_ndjson = variant_dir / "resources.ndjson"
        with variant_ndjson.open("w", encoding="utf-8") as handle:
            for document in docs:
                handle.write(json.dumps(document, separators=(",", ":")) + "\n")
        copy = copy_project(project, variant_dir / "project")
        (copy / "data").mkdir(exist_ok=True)
        (copy / "data" / "resources.ndjson").write_bytes(variant_ndjson.read_bytes())
        warehouse = variant_dir / "warehouse.duckdb"
        run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
        results = run_results(copy)
        direct_variant = direct_route(variant_ndjson)
        parity = parity_table(direct_variant["relations"], _relations(warehouse, names))
        rows[label] = {
            **variant_ok(run["exit"], results, expected, parity, staged_sha, routes_sha256(variant_ndjson),
                         direct["relations"].get("person", {}).get("rows"),
                         direct_variant["relations"].get("person", {}).get("rows")),
            "run_exit": run["exit"], "input_sha256": routes_sha256(variant_ndjson), "resources": len(docs),
            "person_rows_before": direct["relations"].get("person", {}).get("rows"),
            "person_rows_after": direct_variant["relations"].get("person", {}).get("rows"), "parity": parity}
    return {"ok": all(r["ok"] for r in rows.values()), "variants": rows,
            "note": "an intentional data change with its own input hash; no speedup or equivalence is claimed across variants"}


def routes_sha256(path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def repeat_run(project, dbt_python, warehouse, names: list[str], table_copy, table_warehouse) -> dict:
    rows = {}
    for label, proj, wh in (("view", project, warehouse), ("table", table_copy, table_warehouse)):
        before = {n: f["digest"] for n, f in _relations(wh, names).items()}
        run = dbt_command(dbt_python, proj, "run", warehouse=wh)
        after = {n: f["digest"] for n, f in _relations(wh, names).items()}
        rows[label] = {"ok": repeat_ok(run["exit"], before, after), "run_exit": run["exit"],
                       "equal_to_first_run": before == after, "relations": len(after)}
    return {"ok": all(r["ok"] for r in rows.values()), "runs": rows,
            "documented": "views are recomputed from the source on every read; tables are rebuilt in full on every run "
                          "(no incremental materialization is supported)"}


BAD_FILES = {"invalid_json": '{"resourceType": "Patient", "id": "x",\n',
             "no_resource_type": '{"id": "x", "gender": "female"}\n'}


def staging_failure(project, dbt_python, warehouse, names: list[str], table_copy, table_warehouse) -> dict:
    """Case A: a bad file under data/. The previous SOURCE must survive, in view AND table mode.
    The direct route's strict load must refuse the SAME file for its CONTENT (checked while the file exists)."""
    import fhir4ds

    rows = {}
    for label, text in BAD_FILES.items():
        outcomes = {}
        direct_refused = None
        for mode, proj, wh in (("view", project, warehouse), ("table", table_copy, table_warehouse)):
            bad = proj / "data" / "bad.ndjson"  # each project stages its own data/ directory
            bad.write_text(text, encoding="utf-8")
            ids_before = _source_ids(wh)
            relations_before = {n: f["digest"] for n, f in _relations(wh, names).items()}
            run = dbt_command(dbt_python, proj, "run", warehouse=wh)
            ids_after = _source_ids(wh)
            relations_after = {n: f["digest"] for n, f in _relations(wh, names).items()}
            candidates = read_warehouse(wh, "SELECT table_name FROM information_schema.tables WHERE table_name LIKE "
                                            f"'{CANDIDATE_PREFIX}%'")
            outcomes[mode] = {**staging_case_ok(run["exit"], ids_before == ids_after, not candidates,
                                                relations_before == relations_after),
                              "dbt_exit": run["exit"], "relations_read": len(relations_after)}
            if mode == "view":  # the direct route refuses this same, still-present file
                con = fhir4ds.create_connection()
                try:
                    fhir4ds.FHIRDataLoader(con).load_ndjson(str(bad), strict=True)
                    direct_refused = False
                except Exception as error:  # judged by direct_refusal: only the loader's own content refusal counts
                    direct_refused = direct_refusal(error)
                    refusal_message = str(error)[:200]
                finally:
                    con.close()
            bad.unlink()
        ok = all(o["ok"] for o in outcomes.values()) and direct_refused is True
        rows[label] = {"ok": ok, "direct_refused": direct_refused, "direct_refusal_message": refusal_message, **outcomes}
    restored = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    return {"ok": all(r["ok"] for r in rows.values()) and restored["exit"] == 0, "cases": rows,
            "restored_run_exit": restored["exit"]}


def replaced_good_file(project, dbt_python, warehouse, names: list[str], good_text: str) -> dict:
    """Case A': the good ``resources.ndjson`` itself is replaced by a bad one. The WAREHOUSE source
    survives (what a reader of the warehouse sees); the staged FILE on disk is the broken one until
    it is restored - stated, not glossed."""
    good = project / "data" / "resources.ndjson"
    ids_before = _source_ids(warehouse)
    good.write_text(BAD_FILES["invalid_json"], encoding="utf-8")
    staged_file_is_broken = good.read_text(encoding="utf-8") == BAD_FILES["invalid_json"]
    run = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    checks = {"dbt_failed": run["exit"] != 0, "warehouse_source_equal": ids_before == _source_ids(warehouse),
              "staged_file_was_the_broken_one": staged_file_is_broken}
    good.write_text(good_text, encoding="utf-8")
    restored = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    return {"ok": all(checks.values()) and restored["exit"] == 0, "checks": checks, "restored_run_exit": restored["exit"],
            "reading": "the previous complete SOURCE in the warehouse is not replaced; the staged file on disk is "
                       "broken until the operator restores it"}


def _source_ids(warehouse) -> list:
    return [r[0] for r in read_warehouse(warehouse, "SELECT id || ':' || resourceType FROM main.resources ORDER BY 1")]


def model_failure(repo_root, project, dbt_python, direct: dict, names: list[str], out) -> dict:
    """Case B: valid input, one model made to fail. The state afterwards is REPORTED per materialization."""
    rows = {}
    for mode in ("view", "table"):
        copy = copy_project(project, out / f"project_modelfail_{mode}")
        if mode == "table":
            set_materialized(copy, "table")
        victim = SELECT_TARGET
        (copy / "models" / "omop" / f"{victim}.sql").write_text("SELECT * FROM table_that_does_not_exist_rt_e\n", encoding="utf-8")
        warehouse = out / f"warehouse_modelfail_{mode}.duckdb"
        run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
        results = run_results(copy)
        failed = sorted(n for n, r in results["per_model"].items() if r["status"] not in ("success",))
        found = _relations(warehouse, names)
        state = {}
        for name, fp in found.items():
            if name in direct["relations"]:  # dbt-only named steps have no direct counterpart
                state[name] = {"status": results["per_model"].get(name, {}).get("status"),
                               "equals_direct_on_same_input": fp["digest"] == direct["relations"][name]["digest"]}
        missing = sorted(set(names) - set(found))
        rows[mode] = {
            **model_failure_ok(run["exit"], failed, victim, missing),
            "failed_models": failed,
            "descendants_of_failed_model": sorted(n for n in results["per_model"]
                                                   if victim in closure(n, generated_models(project, repo_root)["dependencies"]) and n != victim),
            "relations_present": len(found), "relations_missing": missing,
            "relations_equal_to_direct": sorted(n for n, s in state.items() if s["equals_direct_on_same_input"]),
            "relations_not_equal_to_direct": sorted(n for n, s in state.items() if not s["equals_direct_on_same_input"])}
    return {"ok": all(r["ok"] for r in rows.values()), "cases": rows,
            "reading": "view: every surviving relation reads the new source at once (the failed model's own relation is "
                       "absent). table: ancestors are rebuilt; the failed model and its descendants are stale or absent - "
                       "a mixed snapshot when it has descendants, which the generated README warns about. Nothing is rolled back."}
