"""RT-E runner: both routes, every scenario, one manifest, honest exit codes.

    python -m rt_e.run --repo-root ../.. --out OUT --cohort demo [--dbt-python VENV/bin/python]

Exit codes: 0 ok · 3 BLOCKED (dbt environment or input missing; the message carries the command) ·
1 PROBLEM (any parity mismatch, a scenario that did not behave as required, a failing data test,
or a dbt run whose counts do not match what was expected).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from . import common
from .routes import DEMO_EXPECTED, DEMO_NDJSON

PARITY_HEADER = ["cohort", "relation", "direct_rows", "dbt_rows", "columns_equal", "types_equal", "digest_equal", "equal"]


def vocabulary_gaps(warehouse: Path, schema: str = "omop") -> dict:
    """For each clinical relation: rows with a non-null *_concept_id against rows with a non-null *_source_value."""
    from .routes import read_warehouse

    out = {"relations": {}, "statement": "no OMOP vocabulary tables (concept, vocabulary, domain) are loaded by the "
                                          "composition; *_concept_id values come only from the ConceptMaps in the input"}
    for table in ("person", "visit_occurrence", "condition_occurrence", "procedure_occurrence", "drug_exposure",
                  "device_exposure", "measurement", "observation", "death"):
        try:
            columns = [r[0] for r in read_warehouse(warehouse, f"DESCRIBE {schema}.{table}")]
        except Exception as error:  # a relation the composition did not build: recorded, not hidden
            out["relations"][table] = {"absent": str(error)[:120]}
            continue
        concept = [c for c in columns if c.endswith("_concept_id")]
        source = [c for c in columns if c.endswith("_source_value")]
        if not concept and not source:
            out["relations"][table] = {"concept_id_columns": [], "source_value_columns": []}
            continue
        expr = " AND ".join(f"{c} IS NOT NULL" for c in concept) if concept else "FALSE"
        src = " OR ".join(f"{c} IS NOT NULL" for c in source) if source else "FALSE"
        rows, with_concept, with_source = read_warehouse(
            warehouse, f"SELECT count(*), count(*) FILTER (WHERE {expr}), count(*) FILTER (WHERE {src}) FROM {schema}.{table}")[0]
        out["relations"][table] = {"rows": rows, "rows_with_any_concept_id": with_concept,
                                   "rows_with_any_source_value": with_source,
                                   "concept_id_columns": concept, "source_value_columns": source}
    return out


def git_status_of_generated(project: Path, out: Path) -> dict:
    """What git would ignore in the generated project: a throw-away repository holding only the project."""
    check = out / "_gitcheck"
    if check.exists():
        shutil.rmtree(check)
    shutil.copytree(project, check, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
    (check / "data").mkdir(exist_ok=True)
    (check / "data" / "x.ndjson").write_text("{}\n", encoding="utf-8")
    (check / "probe.duckdb").write_bytes(b"")
    subprocess.run(["git", "init", "-q"], cwd=check, check=False)
    proc = subprocess.run(["git", "-C", str(check), "status", "--porcelain", "--ignored"], capture_output=True, text=True,
                          check=False)
    ignored = sorted(line[3:] for line in proc.stdout.splitlines() if line.startswith("!! "))
    tracked = sorted(line[3:] for line in proc.stdout.splitlines() if not line.startswith("!!"))
    shutil.rmtree(check)
    return {"ignored": ignored, "not_ignored": tracked,
            "ok": any(p.startswith("data/") for p in ignored) and any(p.endswith(".duckdb") for p in ignored)}


def _parity_rows(cohort: str, parity: dict) -> list[list]:
    rows = []
    for r in parity["relations"]:
        kinds = {p["kind"] for p in r["problems"]}
        rows.append([cohort, r["relation"], r["rows"], r["rows"], "column-names" not in kinds, "column-types" not in kinds,
                     "rows" not in kinds, r["equal"]])
    for name in parity["only_dbt"]:
        rows.append([cohort, f"dbt:{name}", "", "", "", "", "", "dbt-only named step"])
    return rows


def demo_expectation(direct: dict) -> dict:
    """The built-in demo's AUTHORED row counts against the direct route."""
    expected = common.read_json(DEMO_EXPECTED)
    rows = {t: {"expected": e.get("row_count"), "actual": direct["relations"].get(t, {}).get("rows")}
            for t, e in expected.items()}
    return {"tables": rows, "ok": all(r["expected"] == r["actual"] for r in rows.values())}


def main(argv: list[str] | None = None) -> int:
    import argparse

    from . import data_tests, dependencies, examples_queries, parity, routes, scenarios, stage_input

    parser = argparse.ArgumentParser(description="RT-E: direct OMOP composition versus the generated dbt project")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cohort", default="demo", help="'demo' (built-in OMOP demo) or a directory / NDJSON file")
    parser.add_argument("--dbt-python", type=Path, default=None, help="python of the isolated dbt environment")
    parser.add_argument("--cap", default="", help="the scripts/capped.sh values, recorded (e.g. '100 6')")
    parser.add_argument("--skip-scenarios", action="store_true", help="only the baseline parity and data tests")
    parser.add_argument("--skip-data-tests", action="store_true")
    args = parser.parse_args(argv)
    out = common.absolute(args.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"cohort": args.cohort, "cap": args.cap, "environment": {}, "steps": {}, "problems": []}
    problems: list[str] = []

    def step(name, function):
        try:
            result = function()
        except common.Blocked as error:
            manifest["steps"][name] = {"status": "BLOCKED", "reason": str(error)}
            return None
        except (common.StageProblem, Exception) as error:  # an unexpected error is a PROBLEM, never a pass
            import traceback

            problems.append(f"{name}: {type(error).__name__}: {error}")
            manifest["steps"][name] = {"status": "PROBLEM", "reason": f"{type(error).__name__}: {error}",
                                       "traceback": traceback.format_exc()[-1500:]}
            return None
        manifest["steps"][name] = result
        return result

    def fail(name, condition, detail):
        if not condition:
            problems.append(f"{name}: {detail}")

    try:
        root = common.require_repo_root(args.repo_root)
        manifest["environment"]["harness"] = common.require_product(root)
        manifest["environment"]["host"] = common.host_environment()
        source = root / DEMO_NDJSON if args.cohort == "demo" else common.absolute(Path(args.cohort))
        if not source.exists():
            raise common.Blocked(f"cohort {source} does not exist. The 42-patient linked cohort is machine-local "
                                 "(RT-B's Synthea v4.0.0 run at /tmp/opencode/amux-335/synthea-run/output/fhir); RT-A's "
                                 "tiers arrive with AMUX-334. Use --cohort demo for the built-in fixture.")
        project = out / "project"
        if project.exists():
            raise common.StageProblem(f"{project} exists: use a new --out directory (a run never reuses a project)")
        routes.omop_manifest(root)
    except (common.Blocked, common.StageProblem) as error:
        print(f"{'BLOCKED' if isinstance(error, common.Blocked) else 'PROBLEM'}: {error}")
        common.write_json(out / "run_manifest.json", {"status": type(error).__name__, "reason": str(error)})
        return 3 if isinstance(error, common.Blocked) else 1

    dbt_python = args.dbt_python
    if dbt_python is not None:
        try:
            common.require_dbt(dbt_python)
            manifest["environment"]["dbt"] = common.dbt_versions(dbt_python)
            if manifest["environment"]["dbt"]["duckdb"] != manifest["environment"]["host"]["duckdb"]:
                problems.append("the dbt environment's DuckDB differs from the harness interpreter's; pin both to the slot under test")
        except common.Blocked as error:
            manifest["steps"]["dbt_environment"] = {"status": "BLOCKED", "reason": str(error)}
            dbt_python = None

    init = step("dbt_init", lambda: routes.dbt_init(root, project, project_name="rt_e_reference"))
    repro = step("dbt_init_reproducible", lambda: {
        "equal": routes.dbt_init(root, out / "project_repro", project_name="rt_e_reference")["files"] == init["files"]})
    if repro is not None:
        fail("dbt_init_reproducible", repro["equal"], "two dbt init runs from one manifest differ")
    staged = step("stage_input", lambda: stage_input.stage(source, project / "data"))
    direct = step("direct_route", lambda: routes.direct_route(Path(staged["ndjson"])))
    names = step("models", lambda: sorted(routes.generated_models(project, root)["models"]))
    identity = step("model_identity", lambda: routes.model_identity_report(project, root))
    if identity is not None:
        fail("model_identity", identity["all_equal"], "a generated model file differs from the public DbtModel.sql")
    if args.cohort == "demo" and direct is not None:
        check = step("demo_expectation", lambda: demo_expectation(direct))
        fail("demo_expectation", check["ok"], "the direct route's row counts differ from the authored expected-rows.json")

    parity_rows: list[list] = []
    base = None
    if dbt_python and direct is not None:
        base = step("parity_views", lambda: scenarios.baseline(root, project, dbt_python, out / "warehouse.duckdb", direct, names))
    if base is not None:
        parity_rows += _parity_rows(args.cohort, base["parity"])
        fail("parity_views", base["ok"], "view-mode parity or dbt run counts failed")
        common.write_json(out / "parity_views.json", base["parity"])

    if dbt_python and base is not None:
        table = step("table_materialization", lambda: scenarios.table_materialization(
            root, project, dbt_python, direct, names, out))
        if table is not None:
            parity_rows += _parity_rows(args.cohort + "/table", table["parity"])
            fail("table_materialization", table["ok"], "table-mode parity or relation types failed")
        sel = step("selected_with_ancestors", lambda: scenarios.selected_with_ancestors(root, project, dbt_python, direct, out))
        if sel is not None:
            fail("selected_with_ancestors", sel["ok"], "the selected model's build set or parity is wrong")
        if not args.skip_scenarios:
            changed = step("changed_input", lambda: scenarios.changed_input(root, project, dbt_python, Path(staged["ndjson"]), direct, names, out))
            if changed is not None:
                fail("changed_input", changed["ok"], "parity failed on a changed input variant")
            repeat = step("repeat_run", lambda: scenarios.repeat_run(
                root, project, dbt_python, out / "warehouse.duckdb", direct, names, out / "project_table",
                out / "warehouse_table.duckdb", out))
            if repeat is not None:
                fail("repeat_run", repeat["ok"], "a repeat run changed a relation's digest")
            sfail = step("staging_failure", lambda: scenarios.staging_failure(
                root, project, dbt_python, out / "warehouse.duckdb", names, out / "project_table", out / "warehouse_table.duckdb", out))
            if sfail is not None:
                fail("staging_failure", sfail["ok"], "a staging failure did not leave the previous source intact, or was not refused")
            mfail = step("model_failure", lambda: scenarios.model_failure(root, project, dbt_python, direct, names, out))
            if mfail is not None:
                fail("model_failure", mfail["ok"], "the broken model did not fail the run")
        if not args.skip_data_tests:
            tests_written = step("data_tests_written", lambda: data_tests.write_tests(project, out / "warehouse.duckdb"))
            if tests_written is not None:
                tests = step("data_tests", lambda: data_tests.run_tests(dbt_python, project, out / "warehouse.duckdb", tests_written["tests"]))
                if tests is not None:
                    fail("data_tests", tests["ok"], f"dbt test: {tests['passed']}/{tests['expected']} passed; failed: {tests['failed_tests']}")
        listing = step("dependencies", lambda: dependencies.render_listing(routes.generated_models(project, root)["dependencies"], "omop"))
        cross = step("dependencies_cross_check", lambda: dependencies.cross_check(
            routes.generated_models(project, root)["dependencies"], routes.dbt_manifest(project)["parents"]))
        if cross is not None:
            fail("dependencies_cross_check", cross["equal"], "the declared DAG differs from dbt's manifest")
            common.write_json(out / "dependencies.json", {"listing": listing, "cross_check": cross})
        queries = step("example_queries", lambda: examples_queries.run_queries(out / "warehouse.duckdb"))
        common.write_json(out / "example_queries.json", queries)
        step("vocabulary_gaps", lambda: vocabulary_gaps(out / "warehouse.duckdb"))
        step("git_status_of_generated_project", lambda: git_status_of_generated(project, out))

    if parity_rows:
        common.write_csv(out / "parity.csv", PARITY_HEADER, parity_rows)
    blocked = any(isinstance(s, dict) and s.get("status") == "BLOCKED" for s in manifest["steps"].values())
    status = "PROBLEM" if problems else ("BLOCKED" if blocked else "ok")
    manifest["status"] = status
    manifest["problems"] = problems
    common.write_json(out / "run_manifest.json", manifest)
    print(json.dumps({"status": status, "problems": problems,
                      "steps": {k: (v.get("ok", v.get("status", "recorded")) if isinstance(v, dict) else v)
                                for k, v in manifest["steps"].items()}}, indent=2, sort_keys=True, default=str))
    return 1 if problems else (3 if status == "BLOCKED" else 0)


if __name__ == "__main__":
    raise SystemExit(main())
