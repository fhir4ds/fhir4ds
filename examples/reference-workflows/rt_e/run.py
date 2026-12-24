"""RT-E runner: both routes, every scenario, one manifest, honest exit codes.

From ``examples/reference-workflows`` (the repository root is two levels up):

    PYTHONPATH=. python -m rt_e.run --repo-root ../.. --out OUT --cohort demo [--dbt-python VENV/bin/python]

Exit codes: 0 ok (every step ran and holds) · 3 BLOCKED (the dbt environment or the input is
missing, or a step was skipped with --skip-...: the manifest says which and carries the command) ·
1 PROBLEM (any parity mismatch, a scenario that did not behave as required, a failing data test,
or a dbt run whose counts do not match what was expected).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import common
from .data_tests import OMOP_TABLES
from .parity import DBT_ONLY_NAMED_STEPS
from .routes import DEMO_EXPECTED, DEMO_NDJSON

PARITY_HEADER = ["cohort", "relation", "direct_rows", "dbt_rows", "columns_equal", "types_equal", "row_counts_equal",
                 "digest_equal", "status"]


def vocabulary_gaps(warehouse: Path, schema: str = "omop") -> dict:
    """Per relation and column: rows with a MAPPED (non-zero) ``*_concept_id``, rows with ``0``
    (OMOP's "no matching concept"), and for every ``X_concept_id`` / ``X_source_value`` pair the
    rows that carry a source value but an unmapped (NULL or 0) concept. ``*_type_concept_id``
    columns are constants the composition fills in and are listed separately."""
    import duckdb

    from .routes import read_warehouse

    out = {"relations": {}, "statement": "no OMOP vocabulary tables (concept, vocabulary, domain) are loaded by the "
                                          "composition; *_concept_id values come only from ConceptMaps in the input"}
    for table in OMOP_TABLES:
        try:
            columns = [r[0] for r in read_warehouse(warehouse, f"DESCRIBE {schema}.{table}")]
        except duckdb.CatalogException as error:  # the relation was not built: recorded, not hidden
            out["relations"][table] = {"absent": str(error)[:120]}
            continue
        mapped = sorted({c for c in columns if c.endswith("_concept_id") and not c.endswith("_type_concept_id")} |
                        {c for c in columns if c == "visit_concept_id"})
        constants = sorted(c for c in columns if c.endswith("_type_concept_id"))
        pairs = [(c, c[: -len("_concept_id")] + "_source_value") for c in mapped
                 if c[: -len("_concept_id")] + "_source_value" in columns]
        selects = ["count(*)"]
        selects += [f"count(*) FILTER (WHERE {c} IS NOT NULL AND {c} <> 0)" for c in mapped]
        selects += [f"count(*) FILTER (WHERE {c} = 0)" for c in mapped]
        selects += [f"count(*) FILTER (WHERE {s} IS NOT NULL AND ({c} IS NULL OR {c} = 0))" for c, s in pairs]
        row = read_warehouse(warehouse, f"SELECT {', '.join(selects)} FROM {schema}.{table}")[0]
        n = len(mapped)
        entry = {"rows": row[0], "rows_with_mapped_concept_id": dict(zip(mapped, row[1:1 + n], strict=True)),
                 "rows_with_concept_id_zero": dict(zip(mapped, row[1 + n:1 + 2 * n], strict=True)),
                 "type_concept_id_constants": constants,
                 "source_value_without_mapped_concept_id": {f"{s} with unmapped {c}": v for (c, s), v in
                                                            zip(pairs, row[1 + 2 * n:], strict=True)}}
        out["relations"][table] = entry
    return out


def git_status_of_generated(project: Path, out: Path) -> dict:
    """What git would ignore in the generated project: a throw-away repository holding only the project."""
    import shutil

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
    tracked = sorted(line[3:] for line in proc.stdout.splitlines() if not line.startswith("!! "))
    shutil.rmtree(check)
    return {"ignored": ignored, "not_ignored": tracked,
            "ok": any(p.startswith("data/") for p in ignored) and any(p.endswith(".duckdb") for p in ignored)}


ABSENT = ""       # an axis that was not compared (a relation one route does not have)
EQUAL, DIFFERENT = "equal", "different"


def parity_rows(cohort: str, parity: dict) -> list[list]:
    """``parity.csv`` rows: one per shared relation with EACH side's own row count and every axis
    reported separately, one per relation missing on the dbt side, one per dbt-only relation. Only
    the documented named steps are expected; any other dbt-only relation says so. The dbt-only
    counts are those of the parity table handed in (the table route's come from its own warehouse)."""
    rows = []
    for r in parity["relations"]:
        kinds = {p["kind"] for p in r["problems"]}
        rows.append([cohort, r["relation"], r["left_rows"], r["right_rows"], "column-names" not in kinds, "column-types" not in kinds,
                     "row-count" not in kinds, "rows" not in kinds, EQUAL if r["equal"] else DIFFERENT])
    for name in parity["only_direct"]:
        rows.append([cohort, f"direct:{name}", parity["direct_rows"][name], ABSENT, ABSENT, ABSENT, ABSENT, ABSENT, "missing on dbt"])
    for name in parity["only_dbt"]:
        named = name in DBT_ONLY_NAMED_STEPS
        rows.append([cohort, f"dbt:{name}", ABSENT, parity["dbt_rows"][name], ABSENT, ABSENT, ABSENT, ABSENT,
                     "dbt-only named step" if named else "unexpected dbt-only relation"])
    return rows


def _failed(checks: dict) -> list:
    return sorted(k for k, v in checks.items() if v is not True)


def _failed_checks(cases: dict) -> dict:
    """``{case: failing checks}``; a case holding one sub-case per bad file is listed per sub-case."""
    failed = {}
    for name, case in cases.items():
        nested = case["cases"].items() if "cases" in case else [(None, case)]
        for sub, sub_case in nested:
            failed[name if sub is None else f"{name}/{sub}"] = _failed(sub_case["checks"])
    return failed


def demo_expectation(root: Path, direct: dict) -> dict:
    """The built-in demo's AUTHORED row counts against the direct route."""
    expected = common.read_json(root / DEMO_EXPECTED)
    rows = {t: {"expected": e.get("row_count"), "actual": direct["relations"].get(t, {}).get("rows")}
            for t, e in expected.items()}
    return {"tables": rows, "ok": all(r["expected"] == r["actual"] for r in rows.values())}


def main(argv: list[str] | None = None) -> int:
    import argparse
    import shutil

    from . import data_tests, dependencies, examples_queries, routes, scenarios, stage_input

    parser = argparse.ArgumentParser(description="RT-E: direct OMOP composition versus the generated dbt project")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="the repository root (two levels up from here)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cohort", default="demo", help="'demo' (built-in OMOP demo) or a directory / NDJSON file")
    parser.add_argument("--dbt-python", type=Path, default=None, help="python of the isolated dbt environment")
    parser.add_argument("--cap", default="", help="the scripts/capped.sh values, recorded (e.g. '100 6')")
    parser.add_argument("--skip-scenarios", action="store_true", help="leave out the scenarios; the run is then BLOCKED")
    parser.add_argument("--skip-data-tests", action="store_true", help="leave out the data tests; the run is then BLOCKED")
    args = parser.parse_args(argv)
    out = common.absolute(args.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest: dict = {"cohort": args.cohort, "cap": args.cap, "environment": {}, "steps": {}, "skipped_steps": []}
    problems: list[str] = []
    csv_rows: list[list] = []

    def finish() -> int:
        status = "PROBLEM" if problems else (
            "BLOCKED" if manifest["skipped_steps"] or any(isinstance(s, dict) and s.get("status") == "BLOCKED"
                                                          for s in manifest["steps"].values()) else "ok")
        manifest["status"] = status
        manifest["problems"] = problems
        common.write_json(out / "run_manifest.json", manifest)
        if csv_rows:
            common.write_csv(out / "parity.csv", PARITY_HEADER, csv_rows)
        print(common.json.dumps({"status": status, "problems": problems, "skipped_steps": manifest["skipped_steps"],
                                 "steps": {k: (v.get("ok", v.get("status", "recorded")) if isinstance(v, dict) else v)
                                           for k, v in manifest["steps"].items()}}, indent=2, sort_keys=True, default=str))
        return 1 if problems else (3 if status == "BLOCKED" else 0)

    def step(name, function):
        """Run one step. A BLOCKED or PROBLEM step is recorded and returns None; the caller must stop
        when it needs that result (``if x is None: return finish()``)."""
        try:
            result = function()
        except Exception as error:  # an unexpected error is a PROBLEM, never a pass
            import traceback

            blocked = isinstance(error, common.Blocked)
            problems.extend([] if blocked else [f"{name}: {type(error).__name__}: {error}"])
            manifest["steps"][name] = {"status": "BLOCKED" if blocked else "PROBLEM", "reason": f"{type(error).__name__}: {error}",
                                       **({} if blocked else {"traceback": traceback.format_exc()[-1500:]})}
            return None
        manifest["steps"][name] = result
        return result

    def fail(name, condition, detail):
        if not condition:
            problems.append(f"{name}: {detail}")

    try:
        root = common.require_repo_root(args.repo_root)
        manifest["environment"]["harness"] = common.require_product(root)
        manifest["environment"]["host"] = {**common.host_environment(), "cap": args.cap or None}
        source = root / DEMO_NDJSON if args.cohort == "demo" else common.absolute(Path(args.cohort))
        if not source.exists():
            raise common.Blocked(f"cohort {source} does not exist. The 42-patient linked cohort is machine-local (it is "
                                 "made by the RT-B Synthea run and is not in the repository); RT-A's tiers arrive with "
                                 "AMUX-334. Use --cohort demo for the built-in fixture.")
        project = out / "project"
        if project.exists():
            raise common.StageProblem(f"{project} exists: use a new --out directory (a run never reuses a project)")
        routes.omop_manifest(root)
    except (common.Blocked, common.StageProblem) as error:
        manifest["steps"]["setup"] = {"status": "BLOCKED" if isinstance(error, common.Blocked) else "PROBLEM",
                                      "reason": str(error)}
        if not isinstance(error, common.Blocked):
            problems.append(f"setup: {error}")
        return finish()

    if args.skip_scenarios:
        manifest["skipped_steps"].append("scenarios: changed_input, repeat_run, staging_failure, replaced_good_file, "
                                         "model_failure (--skip-scenarios)")
        for name in ("changed_input", "repeat_run", "staging_failure", "replaced_good_file", "model_failure"):
            manifest["steps"][name] = {"status": "SKIPPED", "reason": "--skip-scenarios"}
    if args.skip_data_tests:
        manifest["skipped_steps"].append("data_tests (--skip-data-tests)")
        manifest["steps"]["data_tests"] = {"status": "SKIPPED", "reason": "--skip-data-tests"}
    dbt_python = args.dbt_python
    if dbt_python is None:
        manifest["steps"]["dbt_environment"] = {"status": "BLOCKED", "reason": (
            "no --dbt-python given: the dbt route was not run. Create the isolated environment with the README's "
            "install step (python -m venv .venv-dbt && .venv-dbt/bin/pip install -e '.[dbt]' "
            "'duckdb==<the slot under test>') and pass --dbt-python .venv-dbt/bin/python")}
    else:
        try:
            common.require_dbt(dbt_python)
            dbt_env = common.dbt_versions(dbt_python)
            manifest["environment"]["dbt"] = dbt_env
            host = manifest["environment"]["host"]
            if dbt_env["duckdb"] != host["duckdb"]:
                problems.append("dbt_environment: its DuckDB differs from the harness interpreter's; pin both to the slot under test")
            if dbt_env["fhir4ds"] != host["fhir4ds"]:
                problems.append("dbt_environment: its fhir4ds version differs from the harness interpreter's")
            if not Path(dbt_env["fhir4ds_file"]).resolve().is_relative_to(root):
                problems.append(f"dbt_environment: it imports fhir4ds from {dbt_env['fhir4ds_file']}, not the checkout "
                                f"under test {root}: install this checkout editable there")
        except common.Blocked as error:
            manifest["steps"]["dbt_environment"] = {"status": "BLOCKED", "reason": str(error)}
            dbt_python = None

    init = step("dbt_init", lambda: routes.dbt_init(root, project, project_name="rt_e_reference"))
    if init is None:
        return finish()
    repro = step("dbt_init_reproducible", lambda: {
        "equal": routes.dbt_init(root, out / "project_repro", project_name="rt_e_reference")["files"] == init["files"]})
    if repro is None:
        return finish()
    fail("dbt_init_reproducible", repro["equal"], "two dbt init runs from one manifest differ")
    shutil.rmtree(out / "project_repro", ignore_errors=True)
    staged = step("stage_input", lambda: stage_input.stage(source, project / "data"))
    if staged is None:
        return finish()
    direct = step("direct_route", lambda: routes.direct_route(Path(staged["ndjson"])))
    if direct is None:
        return finish()
    expected_direct = step("expected_relation_set", lambda: sorted(
        set(routes.generated_models(project, root)["models"]) - set(DBT_ONLY_NAMED_STEPS)))
    if expected_direct is None:
        return finish()
    fail("direct_route_relation_set", sorted(direct["relations"]) == expected_direct,
         f"the direct route built {sorted(direct['relations'])}, the composition defines {expected_direct}")
    identity = step("model_identity", lambda: routes.model_identity_report(project, root))
    if identity is None:
        return finish()
    fail("model_identity", identity["all_equal"], "a generated model file differs from the public DbtModel.sql")
    if args.cohort == "demo":
        check = step("demo_expectation", lambda: demo_expectation(root, direct))
        if check is None:
            return finish()
        fail("demo_expectation", check["ok"], "the direct route's row counts differ from the authored expected-rows.json")
    if dbt_python is None:
        return finish()

    base = step("parity_views", lambda: scenarios.baseline(root, project, dbt_python, out / "warehouse.duckdb", direct))
    if base is None:
        return finish()
    csv_rows += parity_rows(args.cohort, base["parity"])
    fail("parity_views", base["ok"], "view-mode parity or dbt run counts failed")
    common.write_json(out / "parity_views.json", base["parity"])

    table = step("table_materialization", lambda: scenarios.table_materialization(root, project, dbt_python, direct, out))
    if table is None:
        return finish()
    csv_rows += parity_rows(args.cohort + "/table", table["parity"])       # dbt-only counts read from the TABLE warehouse
    fail("table_materialization", table["ok"], "table-mode parity, run counts or relation types failed")
    sel = step("selected_with_ancestors", lambda: scenarios.selected_with_ancestors(root, project, dbt_python, direct, out))
    if sel is None:
        return finish()
    fail("selected_with_ancestors", sel["ok"], "the selected model's build set or parity is wrong")

    if not args.skip_scenarios:
        changed = step("changed_input", lambda: scenarios.changed_input(root, project, dbt_python, Path(staged["ndjson"]), direct, out))
        if changed is None:
            return finish()
        fail("changed_input", changed["ok"], "a changed-input variant failed its checks: " + "; ".join(
            f"{k}: {[c for c, v in r['checks'].items() if not v]}" for k, r in changed["variants"].items() if not r["ok"]))
        repeat = step("repeat_run", lambda: scenarios.repeat_run(project, dbt_python, out / "warehouse.duckdb", expected_direct,
                                                                 out / "project_table", out / "warehouse_table.duckdb"))
        if repeat is None:
            return finish()
        fail("repeat_run", repeat["ok"], "a repeat run changed a relation's digest")
        models = len(routes.generated_models(project, root)["models"])
        sfail = step("staging_failure", lambda: scenarios.staging_failure(
            project, dbt_python, out / "warehouse.duckdb", out / "project_table", out / "warehouse_table.duckdb", models))
        if sfail is None:
            return finish()
        fail("staging_failure", sfail["ok"], "a staging failure changed the source or a relation, left a candidate table, "
             "was not refused, or the restoration did not bring the content back: " + str(_failed_checks(sfail["modes"])))
        replaced = step("replaced_good_file", lambda: scenarios.replaced_good_file(
            project, dbt_python, out / "warehouse.duckdb", models, Path(staged["ndjson"]).read_bytes()))
        if replaced is None:
            return finish()
        fail("replaced_good_file", replaced["ok"], "replacing the staged file with a bad one changed the warehouse, was not "
             "refused, or the staged bytes did not come back: " + str(_failed_checks({"replaced": replaced})))
        mfail = step("model_failure", lambda: scenarios.model_failure(root, project, dbt_python, direct, out))
        if mfail is None:
            return finish()
        fail("model_failure", mfail["ok"], "the broken model did not fail the run as required: " + str(_failed_checks(mfail["cases"])))

    if not args.skip_data_tests:
        written = step("data_tests_written", lambda: data_tests.write_tests(project, out / "warehouse.duckdb"))
        if written is None:
            return finish()
        tests = step("data_tests", lambda: data_tests.run_tests(dbt_python, project, out / "warehouse.duckdb", written["tests"]))
        if tests is None:
            return finish()
        fail("data_tests", tests["ok"], f"dbt test: completed={tests['completed']}, passed {tests['passed']}/{tests['expected']}; "
                                        f"failed tests: {tests['failed_tests']}")
    listing = step("dependencies", lambda: dependencies.render_listing(routes.generated_models(project, root)["dependencies"], "omop"))
    if listing is None:
        return finish()
    cross = step("dependencies_cross_check", lambda: dependencies.cross_check(
        routes.generated_models(project, root)["dependencies"], routes.dbt_manifest(project)["parents"]))
    if cross is None:
        return finish()
    fail("dependencies_cross_check", cross["equal"], "the declared DAG differs from dbt's manifest")
    common.write_json(out / "dependencies.json", {"listing": listing, "cross_check": cross})
    queries = step("example_queries", lambda: examples_queries.run_queries(out / "warehouse.duckdb"))
    if queries is None:
        return finish()
    fail("example_queries", all(queries[name]["rows"] for name in ("patients_by_gender_and_age_band", "encounters_per_patient_and_class")),
         "a cohort/encounter summary query returned no rows")
    common.write_json(out / "example_queries.json", queries)
    gaps = step("vocabulary_gaps", lambda: vocabulary_gaps(out / "warehouse.duckdb"))
    if gaps is None:
        return finish()
    fail("vocabulary_gaps", "person" in gaps["relations"] and "absent" not in gaps["relations"]["person"],
         "the gap table could not read the person relation")
    ignored = step("git_status_of_generated_project", lambda: git_status_of_generated(project, out))
    if ignored is None:
        return finish()
    fail("git_status_of_generated_project", ignored["ok"], "the generated project does not ignore data/ and *.duckdb: "
         + str(ignored["ignored"]))
    return finish()


if __name__ == "__main__":
    raise SystemExit(main())
