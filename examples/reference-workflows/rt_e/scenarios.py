"""The scenarios the card asks for (RT-E).

Each scenario RUNS things (infrastructure) and then judges the outcome with a PURE predicate
(``*_ok``) that the unit tests exercise with planted faults. Nothing is asserted by a scenario
that did not run, and nothing that ran is merely recorded when the card asks for it to hold.

A. baseline parity (views)                    E. repeat run (view and table)
B. table materialization                      F1. staging failure: a bad file under data/
C. selected model plus ancestors              F2. a model fails after a successful swap
D. changed input snapshot (add / remove)

F1 is judged on CONTENT, in view and table mode: the source table (identity, full resource JSON
and multiplicity) and every relation's fingerprint must be the same before the bad delivery, after
dbt's refusal and again after the restoration run, with no staging candidate table left behind and
the staged file bytes restored. F2 is judged on the SURVIVORS: exactly the victim fails, the
relations the DAG puts below it are expected NOT to be built (skipped by dbt, absent from a fresh
warehouse), and every other relation must equal the direct route in full. Nothing is rolled back.

Parity is between two routes of one generator on one input; it is not correctness.
"""

from __future__ import annotations

import json

from . import common
from .parity import parity_table
from .routes import (
    copy_project,
    dbt_command,
    direct_route,
    generated_models,
    read_warehouse,
    run_results,
    set_materialized,
    staged_input,
    warehouse_relations,
    warehouse_state,
)

SELECT_TARGET = "visit_occurrence"                            # a leaf: nothing in the DAG reads it
SELECT_TARGET_WITH_DEPENDENT = "visit_occurrence_source"     # read by visit_occurrence
FAILED_STATUSES = ("fail", "error", "runtime error")      # what run_results counts as failed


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


def staged_file_digests(project) -> dict:
    """``{file name: sha256}`` of the staged input under ``data/``."""
    return {path.name: common.sha256_file(path) for path in staged_input(project)}


def preservation_ok(before: dict, after_refusal: dict, after_restoration: dict, *, staged_files_restored: bool,
                    restoration_run_ok: bool) -> dict:
    """The source-preservation gate, on warehouse CONTENT (``warehouse_state`` of the same file
    three times): the source table and every relation must be identical before the bad delivery,
    after dbt's refusal and again after the restoration run; no staging candidate table may exist
    at any of the three moments; the staged file bytes are restored; the restoration run itself
    succeeded. A change that keeps every id (an edited or extra resource) is a difference."""
    checks = {
        "source_equal_after_refusal": before["source"] is not None and before["source"] == after_refusal["source"],
        "source_equal_after_restoration": before["source"] == after_restoration["source"],
        "relations_equal_after_refusal": before["relations"] == after_refusal["relations"],
        "relations_equal_after_restoration": before["relations"] == after_restoration["relations"],
        "no_candidate_table": not any(state["candidate_tables"] for state in (before, after_refusal, after_restoration)),
        "staged_files_restored": staged_files_restored,
        "restoration_run_ok": restoration_run_ok,
    }
    return {"ok": all(checks.values()), "checks": checks}


def direct_refusal(error: Exception) -> bool:
    """The strict loader's OWN refusal of the content: a loader error that names the file's defect.
    A missing file is not a refusal of the content."""
    message = str(error)
    return isinstance(error, ValueError) and ("Malformed JSON" in message or "resourceType" in message)


def descendants(name: str, dependencies: dict) -> list[str]:
    """The models that (transitively) read ``name``, per the declared DAG (``model -> models it reads``)."""
    return sorted(n for n in dependencies if n != name and name in closure(n, dependencies))


def model_failure_ok(dbt_exit: int, results: dict, victim: str, relations: dict, direct: dict, dependencies: dict) -> dict:
    """The verdict of a run in which ``victim`` was made to fail. EXPECTED: exactly the victim
    failed; the models the DAG puts below it are skipped by dbt and NOT built (absent from the
    warehouse); every other model succeeded; the only relations missing are the victim's and its
    descendants'; and every surviving relation that the direct route also builds is EQUAL to it
    (full fingerprint: columns, types, rows, digest). A wrong survivor, an unrelated failure or
    skip, or a relation nobody declared fails the verdict. Nothing here claims a rollback."""
    statuses = {name: r["status"] for name, r in results["per_model"].items()}
    failed = sorted(n for n, s in statuses.items() if s in FAILED_STATUSES)
    below = [victim, *descendants(victim, dependencies)]
    survivors = sorted(n for n in dependencies if n not in below)
    comparable = [n for n in survivors if n in direct]
    checks = {
        "dbt_failed": dbt_exit != 0,
        "only_victim_failed": failed == [victim],
        "descendants_skipped": all(statuses.get(n) == "skipped" for n in below[1:]),
        "survivors_succeeded": all(statuses.get(n) == "success" for n in survivors),
        "only_expected_relations_missing": sorted(set(dependencies) - set(relations)) == sorted(below),
        "survivors_equal_to_direct": all(n in relations and relations[n] == direct[n] for n in comparable),
        "no_unexpected_relation": not (set(relations) - set(dependencies)),
    }
    return {"ok": all(checks.values()), "checks": checks, "failed_models": failed, "not_built": sorted(below),
            "comparable_survivors": comparable}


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


def baseline(repo_root, project, dbt_python, warehouse, direct: dict) -> dict:
    run = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    results = run_results(project)
    parity = parity_table(direct["relations"], _relations(warehouse, None))
    expected = len(generated_models(project, repo_root)["models"])
    return {"ok": run_counts_ok(run["exit"], results, expected) and parity_ok(parity),
            "run": {"exit": run["exit"], "done": run["done_line"]}, "results": results, "parity": parity,
            "materialization": "view"}


def table_materialization(repo_root, project, dbt_python, direct: dict, out) -> dict:
    copy = copy_project(project, out / "project_table")
    set_materialized(copy, "table")
    warehouse = out / "warehouse_table.duckdb"
    run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
    results = run_results(copy)
    parity = parity_table(direct["relations"], _relations(warehouse, None))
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


def changed_input(repo_root, project, dbt_python, staged, direct: dict, out) -> dict:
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
        parity = parity_table(direct_variant["relations"], _relations(warehouse, None))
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


def repeat_run(project, dbt_python, warehouse, table_copy, table_warehouse) -> dict:
    """Every relation's WHOLE fingerprint (columns, types, rows, digest) before and after a repeat run."""
    rows = {}
    for label, proj, wh in (("view", project, warehouse), ("table", table_copy, table_warehouse)):
        before = _relations(wh, None)
        run = dbt_command(dbt_python, proj, "run", warehouse=wh)
        after = _relations(wh, None)
        rows[label] = {"ok": repeat_ok(run["exit"], before, after), "run_exit": run["exit"],
                       "equal_to_first_run": before == after, "relations": len(after)}
    return {"ok": all(r["ok"] for r in rows.values()), "runs": rows,
            "documented": "views are recomputed from the source on every read; tables are rebuilt in full on every run "
                          "(no incremental materialization is supported)"}


BAD_FILES = {"invalid_json": '{"resourceType": "Patient", "id": "x",\n',
             "no_resource_type": '{"id": "x", "gender": "female"}\n'}


def _source_digest(state: dict) -> dict:
    return {"rows": state["source"]["rows"] if state["source"] else None, "digest": state["source"]["digest"] if state["source"] else None}


def staging_failure(project, dbt_python, warehouse, table_copy, table_warehouse, expected_models: int) -> dict:
    """Case A: a bad file under data/. The previous SOURCE and every built relation must survive, in
    view AND table mode - by content, before the bad delivery, after dbt's refusal, and after the
    restoration run. The direct route's strict load must refuse the SAME file for its CONTENT
    (checked while the file exists)."""
    import fhir4ds

    modes = {}
    for mode, proj, wh in (("view", project, warehouse), ("table", table_copy, table_warehouse)):
        before, files_before = warehouse_state(wh), staged_file_digests(proj)
        cases = {}
        for label, text in BAD_FILES.items():
            bad = proj / "data" / "bad.ndjson"  # each project stages its own data/ directory
            bad.write_text(text, encoding="utf-8")
            run = dbt_command(dbt_python, proj, "run", warehouse=wh)
            after_refusal = warehouse_state(wh)
            direct_refused, refusal_message = None, None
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
            cases[label] = {"dbt_exit": run["exit"], "after_refusal": after_refusal, "direct_refused": direct_refused,
                            "direct_refusal_message": refusal_message}
        restored = dbt_command(dbt_python, proj, "run", warehouse=wh)
        restoration_ok_ = run_counts_ok(restored["exit"], run_results(proj), expected_models)
        after_restoration = warehouse_state(wh)
        rows = {}
        for label, case in cases.items():
            verdict = preservation_ok(before, case["after_refusal"], after_restoration,
                                      staged_files_restored=staged_file_digests(proj) == files_before,
                                      restoration_run_ok=restoration_ok_)
            checks = {"dbt_failed": case["dbt_exit"] != 0, "direct_refused": case["direct_refused"] is not False,
                     **verdict["checks"]}
            rows[label] = {"ok": all(checks.values()), "checks": checks,
                           "direct_refused": case["direct_refused"], "direct_refusal_message": case["direct_refusal_message"],
                           "source_before": _source_digest(before), "source_after_refusal": _source_digest(case["after_refusal"]),
                           "relations_read": len(case["after_refusal"]["relations"])}
        modes[mode] = {"ok": all(r["ok"] for r in rows.values()), "cases": rows, "restored_run_exit": restored["exit"]}
    return {"ok": all(m["ok"] for m in modes.values()), "modes": modes}


def replaced_good_file(project, dbt_python, warehouse, expected_models: int, good_bytes: bytes) -> dict:
    """Case A': the good ``resources.ndjson`` itself is replaced by a bad one. The WAREHOUSE source
    and every relation survive (what a reader of the warehouse sees), by content; the staged FILE on
    disk is the broken one until it is restored, and its bytes are checked to come back."""
    good = project / "data" / "resources.ndjson"
    if good.read_bytes() != good_bytes:
        raise common.StageProblem(f"{good} is not the staged input this run wrote (its bytes differ from the staged file)")
    before, files_before = warehouse_state(warehouse), staged_file_digests(project)
    broken = BAD_FILES["invalid_json"].encode("utf-8")
    good.write_bytes(broken)
    staged_file_is_broken = good.read_bytes() == broken
    run = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    after_refusal = warehouse_state(warehouse)
    good.write_bytes(good_bytes)
    restored = dbt_command(dbt_python, project, "run", warehouse=warehouse)
    restoration_ok_ = run_counts_ok(restored["exit"], run_results(project), expected_models)
    verdict = preservation_ok(before, after_refusal, warehouse_state(warehouse),
                              staged_files_restored=staged_file_digests(project) == files_before,
                              restoration_run_ok=restoration_ok_)
    checks = {"dbt_failed": run["exit"] != 0, "staged_file_was_the_broken_one": staged_file_is_broken, **verdict["checks"]}
    return {"ok": all(checks.values()), "checks": checks, "restored_run_exit": restored["exit"],
            "source_before": _source_digest(before), "source_after_refusal": _source_digest(after_refusal),
            "relations_read": len(after_refusal["relations"]),
            "reading": "the previous complete SOURCE in the warehouse is not replaced; the staged file on disk is "
                       "broken until the operator restores it"}


def model_failure(repo_root, project, dbt_python, direct: dict, out) -> dict:
    """Case B: valid input, one model made to fail, in a FRESH warehouse per mode. Judged by
    ``model_failure_ok``: exactly the victim fails, its descendants are skipped by dbt and not built,
    every comparable surviving relation equals the direct route. The view-mode victim has a
    dependent (``visit_occurrence``), the table-mode victim is a leaf, so both rules run on real dbt."""
    rows = {}
    dependencies = generated_models(project, repo_root)["dependencies"]
    for mode in ("view", "table"):
        copy = copy_project(project, out / f"project_modelfail_{mode}")
        if mode == "table":
            set_materialized(copy, "table")
        victim = SELECT_TARGET_WITH_DEPENDENT if mode == "view" else SELECT_TARGET
        (copy / "models" / "omop" / f"{victim}.sql").write_text("SELECT * FROM table_that_does_not_exist_rt_e\n", encoding="utf-8")
        warehouse = out / f"warehouse_modelfail_{mode}.duckdb"
        run = dbt_command(dbt_python, copy, "run", warehouse=warehouse)
        results = run_results(copy)
        found = _relations(warehouse, None)
        verdict = model_failure_ok(run["exit"], results, victim, found, direct["relations"], dependencies)
        comparable = verdict["comparable_survivors"]
        rows[mode] = {
            **verdict, "relations_present": len(found),
            "relations_equal_to_direct": sorted(n for n in comparable if n in found and found[n] == direct["relations"][n]),
            "relations_not_equal_to_direct": sorted(n for n in comparable if n not in found or found[n] != direct["relations"][n]),
            "victim": victim, "statuses": {n: r["status"] for n, r in results["per_model"].items()},
            "expected": "descendants of a failed model are not built: dbt skips them and their relations are absent; "
                        "every comparable surviving relation equals the direct route; nothing is rolled back"}
    return {"ok": all(r["ok"] for r in rows.values()), "cases": rows,
            "reading": "both modes run on a fresh warehouse: the broken model fails, the models below it in the DAG are "
                       "skipped by dbt and their relations are absent, and every comparable surviving relation equals the "
                       "direct route. Nothing is rolled back; what a REPEAT run against an already built table warehouse "
                       "leaves behind is not measured here (the generated README warns that it can be a mixed snapshot)."}
