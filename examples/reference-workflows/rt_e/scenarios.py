"""The scenarios the card asks for (RT-E). Each returns ``{"ok": bool, ...}``; nothing is asserted
by a scenario that did not run.

A. baseline parity (views)                    E. repeat run (view and table)
B. table materialization                      F1. staging failure: bad input file
C. selected model plus ancestors              F2. a model fails after a successful swap
D. changed input snapshot (add / remove)

Parity is between two routes of one generator on one input; it is not correctness.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import common
from .parity import parity_table  # noqa: F401 - parity_table is the one comparison used everywhere
from .routes import (copy_project, dbt_command, dbt_init, direct_route, generated_models, model_sql_files,
                     read_warehouse, run_results, set_materialized, warehouse_relations)

CANDIDATE_PREFIX = "_fhir4ds_staging_"
SELECT_TARGET = "visit_occurrence"


def _relations(warehouse: Path, names: list[str]) -> dict:
    found = warehouse_relations(warehouse, names)
    return found["relations"]


def baseline(repo_root: Path, project: Path, dbt_python: Path, warehouse: Path, direct: dict, names: list[str]) -> dict:
    run = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    results = run_results(project)
    expected = len(generated_models(project, repo_root)["models"])
    parity = parity_table(direct["relations"], _relations(warehouse, names))
    ok = run["exit"] == 0 and results["passed"] == expected and results["failed"] == 0 and parity["all_equal"]
    return {"ok": ok, "run": {"exit": run["exit"], "done": run["done_line"]}, "results": results,
            "parity": parity, "materialization": "view"}


def table_materialization(repo_root: Path, project: Path, dbt_python: Path, direct: dict, names: list[str], out: Path) -> dict:
    copy = copy_project(project, out / "project_table")
    set_materialized(copy, "table")
    warehouse = out / "warehouse_table.duckdb"
    run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
    results = run_results(copy)
    parity = parity_table(direct["relations"], _relations(warehouse, names))
    types = dict(read_warehouse(warehouse, "SELECT table_name, table_type FROM information_schema.tables "
                                          "WHERE table_schema = 'omop'"))
    all_tables = bool(types) and all(v == "BASE TABLE" for v in types.values())
    return {"ok": run["exit"] == 0 and results["failed"] == 0 and parity["all_equal"] and all_tables,
            "run": {"exit": run["exit"], "done": run["done_line"]}, "results": results, "parity": parity,
            "relation_types": types}


def selected_with_ancestors(repo_root: Path, project: Path, dbt_python: Path, direct: dict, out: Path) -> dict:
    copy = copy_project(project, out / "project_select")
    warehouse = out / "warehouse_select.duckdb"
    run = dbt_command(dbt_python, copy, "run", "--select", f"+{SELECT_TARGET}", warehouse=warehouse)
    results = run_results(copy)
    ancestors = _closure(SELECT_TARGET, generated_models(project, repo_root)["dependencies"])
    built = set(results["per_model"])
    found = _relations(warehouse, [SELECT_TARGET])
    parity = parity_table({SELECT_TARGET: direct["relations"][SELECT_TARGET]}, found)
    ok = (run["exit"] == 0 and results["failed"] == 0 and built == ancestors and parity["all_equal"])
    return {"ok": ok, "run": {"exit": run["exit"]}, "built": sorted(built), "expected": sorted(ancestors),
            "target_parity": parity, "results": results}


def _closure(name: str, dependencies: dict) -> set:
    seen, stack = set(), [name]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(dependencies.get(current, ()))
    return seen


def changed_input(repo_root: Path, project: Path, dbt_python: Path, staged: Path, direct: dict, names: list[str],
                  out: Path) -> dict:
    """Add one patient, then remove one patient's resources: each is a NEW input with its own hash."""
    documents = [json.loads(line) for line in staged.read_text(encoding="utf-8").splitlines() if line.strip()]
    patients = sorted(d["id"] for d in documents if d.get("resourceType") == "Patient")
    added = documents + [{"resourceType": "Patient", "id": "rt-e-added-patient", "gender": "female",
                          "birthDate": "1980-01-01"}]
    first = patients[0]
    removed = [d for d in documents if f"Patient/{first}" not in json.dumps(d) and d.get("id") != first]
    rows = {}
    for label, docs in (("add_one_patient", added), ("remove_one_patient", removed)):
        variant_dir = out / label
        variant_dir.mkdir(parents=True, exist_ok=True)
        variant_ndjson = variant_dir / "resources.ndjson"
        with variant_ndjson.open("w", encoding="utf-8") as handle:
            for document in docs:
                handle.write(json.dumps(document, separators=(",", ":")) + "\n")
        copy = copy_project(project, variant_dir / "project")
        shutil.copy(variant_ndjson, copy / "data" / "resources.ndjson")
        warehouse = variant_dir / "warehouse.duckdb"
        run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
        direct_variant = direct_route(variant_ndjson)
        parity = parity_table(direct_variant["relations"], _relations(warehouse, names))
        rows[label] = {
            "ok": run["exit"] == 0 and parity["all_equal"], "run_exit": run["exit"],
            "input_sha256": common.sha256_file(variant_ndjson), "resources": len(docs),
            "person_rows_before": direct["relations"].get("person", {}).get("rows"),
            "person_rows_after": direct_variant["relations"].get("person", {}).get("rows"),
            "parity": parity,
        }
    return {"ok": all(r["ok"] for r in rows.values()), "variants": rows,
            "note": "an intentional data change with its own input hash; no speedup or equivalence is claimed across variants"}


def repeat_run(repo_root: Path, project: Path, dbt_python: Path, warehouse: Path, direct: dict, names: list[str],
               table_copy: Path, table_warehouse: Path, out: Path) -> dict:
    rows = {}
    for label, proj, wh in (("view", project, warehouse), ("table", table_copy, table_warehouse)):
        before = {n: f["digest"] for n, f in _relations(wh, names).items()}
        run = dbt_command(dbt_python, proj, "run", warehouse=wh)
        after = {n: f["digest"] for n, f in _relations(wh, names).items()}
        rows[label] = {"ok": run["exit"] == 0 and before == after, "run_exit": run["exit"],
                       "equal_to_first_run": before == after, "relations": len(after)}
    return {"ok": all(r["ok"] for r in rows.values()), "runs": rows,
            "documented": "views are recomputed from the source on every read; tables are rebuilt in full on every run "
                          "(no incremental materialization is supported)"}


def staging_failure(repo_root: Path, project: Path, dbt_python: Path, warehouse: Path, names: list[str],
                    table_copy: Path, table_warehouse: Path, out: Path) -> dict:
    """Case A: a second file under data/ that cannot be staged. The previous SOURCE must survive."""
    import fhir4ds

    bad_files = {
        "invalid_json": '{"resourceType": "Patient", "id": "x",\n',
        "no_resource_type": '{"id": "x", "gender": "female"}\n',
    }
    rows = {}
    for label, text in bad_files.items():
        bad_texts = text
        outcomes = {}
        for mode, proj, wh in (("view", project, warehouse), ("table", table_copy, table_warehouse)):
            bad = proj / "data" / "bad.ndjson"  # each project stages its own data/ directory
            bad.write_text(bad_texts, encoding="utf-8")
            ids_before = _source_ids(wh)
            relations_before = {n: f["digest"] for n, f in _relations(wh, names).items()}
            run = dbt_command(dbt_python, proj, "run", warehouse=wh)
            ids_after = _source_ids(wh)
            relations_after = {n: f["digest"] for n, f in _relations(wh, names).items()}
            candidates = read_warehouse(wh, "SELECT table_name FROM information_schema.tables WHERE table_name LIKE "
                                            f"'{CANDIDATE_PREFIX}%'")
            outcomes[mode] = {
                "dbt_exit": run["exit"], "dbt_failed": run["exit"] != 0, "source_ids_equal": ids_before == ids_after,
                "no_candidate_table": not candidates, "relations_equal": relations_before == relations_after,
                "relations_read": len(relations_after),
            }
            bad.unlink()
        # the direct route must refuse the same input
        con = fhir4ds.create_connection()
        try:
            fhir4ds.FHIRDataLoader(con).load_ndjson(str(bad), strict=True)
            direct_refused = False
        except Exception:  # the loader's refusal is the behaviour under test; any exception type counts
            direct_refused = True
        finally:
            con.close()
        ok = all(o["dbt_failed"] and o["source_ids_equal"] and o["no_candidate_table"] for o in outcomes.values())
        rows[label] = {"ok": ok and direct_refused, "direct_refused": direct_refused, **outcomes}
    restored = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    return {"ok": all(r["ok"] for r in rows.values()) and restored["exit"] == 0, "cases": rows,
            "restored_run_exit": restored["exit"]}


def _source_ids(warehouse: Path) -> list:
    return [r[0] for r in read_warehouse(warehouse, "SELECT id || ':' || resourceType FROM main.resources ORDER BY 1")]


def model_failure(repo_root: Path, project: Path, dbt_python: Path, direct: dict, names: list[str], out: Path) -> dict:
    """Case B: valid input, one model made to fail. The state afterwards is REPORTED per materialization."""
    rows = {}
    for mode in ("view", "table"):
        copy = copy_project(project, out / f"project_modelfail_{mode}")
        if mode == "table":
            set_materialized(copy, "table")
        victim = "visit_occurrence"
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
        descendants = sorted(n for n in results["per_model"]
                             if victim in _closure(n, generated_models(project, repo_root)["dependencies"]) and n != victim)
        rows[mode] = {
            "dbt_failed": run["exit"] != 0, "failed_models": failed, "descendants_of_failed_model": descendants,
            "relations_present": len(found), "relations_missing": sorted(set(names) - set(found)),
            "relations_equal_to_direct": sorted(n for n, s in state.items() if s["equals_direct_on_same_input"]),
            "relations_not_equal_to_direct": sorted(n for n, s in state.items() if not s["equals_direct_on_same_input"]),
        }
    ok = all(r["dbt_failed"] and r["failed_models"] for r in rows.values())
    return {"ok": ok, "cases": rows,
            "reading": "view: every surviving relation reads the new source at once (a failed model's own relation may be "
                       "absent). table: ancestors are rebuilt; the failed model and its descendants are stale or absent - "
                       "a mixed snapshot, which the generated README warns about. Nothing here is rolled back."}
