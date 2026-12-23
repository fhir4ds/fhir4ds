"""dbt data tests for the generated project (RT-E).

``fhir4ds dbt init`` generates no data tests (measured: ``templates.py`` writes none). These are
the reference workflow's own tests, written into the generated project as an ADDITIVE file; the
generated models are never edited. Which tests exist is decided from the columns the built
relations actually have, so nothing is asserted about a column that is not there.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import common
from .routes import read_warehouse, run_results

OMOP_TABLES = ("person", "visit_occurrence", "condition_occurrence", "procedure_occurrence", "drug_exposure",
               "device_exposure", "measurement", "observation", "death")
TEST_FILE = Path("models/_rt_e_data_tests.yml")
SINGULAR_DIR = Path("tests")


def plan_tests(columns_by_table: dict[str, list[str]]) -> dict:
    """Pure: the tests to write, from each relation's real columns.

    per relation: ``unique`` + ``not_null`` on ``<singular>_id`` when present; ``not_null`` on
    ``person_id`` when present; a ``relationships`` test ``person_id -> person.person_id`` for
    every relation other than person that has ``person_id``.
    """
    plan: dict[str, list[dict]] = {}
    for table in OMOP_TABLES:
        columns = columns_by_table.get(table)
        if columns is None:
            continue
        tests = []
        key = f"{table}_id"
        if key in columns:
            tests += [{"name": f"unique_{table}_id", "type": "unique", "column_name": key},
                      {"name": f"not_null_{table}_id", "type": "not_null", "column_name": key}]
        if "person_id" in columns:
            tests.append({"name": f"not_null_{table}_person_id", "type": "not_null", "column_name": "person_id"})
            if table != "person":
                tests.append({"name": f"{table}_person_in_person", "type": "relationships", "column_name": "person_id",
                              "to": "ref('person')", "field": "person_id"})
        if tests:
            plan[table] = tests
    return plan


def render_yaml(plan: dict, schema: str) -> str:
    """The tests as dbt ``data_tests`` YAML (written through JSON, which is valid YAML)."""
    models = []
    for table, tests in plan.items():
        blocks = []
        for test in tests:
            # dbt requires each test to be a one-key block whose value carries name and column
            body = {"name": test["name"], "column_name": test["column_name"]}
            if test["type"] == "relationships":
                body.update({"to": test["to"], "field": test["field"]})
            blocks.append({test["type"]: body})
        models.append({"name": table, "data_tests": blocks})  # the model name is the file stem
    return json.dumps({"version": 2, "models": models}, indent=2) + "\n"


def write_tests(project: Path, warehouse: Path, schema: str = "omop") -> dict:
    """Write the test file for the relations the warehouse actually has; return the plan and its size."""
    existing = dict(read_warehouse(warehouse, "SELECT table_name, table_type FROM information_schema.tables "
                                              f"WHERE table_schema = '{schema}'"))
    columns_by_table = {}
    for table in OMOP_TABLES:
        if table in existing:
            columns_by_table[table] = [r[0] for r in read_warehouse(warehouse, f"DESCRIBE {schema}.{table}")]
    plan = plan_tests(columns_by_table)
    (project / "models").mkdir(exist_ok=True)
    (project / TEST_FILE).write_text(render_yaml(plan, schema), encoding="utf-8")
    count = sum(len(t) for t in plan.values())
    return {"plan": plan, "tests": count, "relations": sorted(plan), "file": str(project / TEST_FILE)}


def run_tests(dbt_python: Path, project: Path, warehouse: Path, expected: int) -> dict:
    """``dbt test``. A non-zero exit is reported with the exit code and the log; stale results are never read as its own."""
    from .routes import dbt_command

    run = dbt_command(dbt_python, project, "test", warehouse=warehouse)
    if run["exit"] != 0:
        return {"ok": False, "exit": run["exit"], "passed": None, "failed": None, "total": None, "expected": expected,
                "failed_tests": [], "log_tail": run["log_tail"][-900:],
                "reading": "dbt test did not complete; no test result is claimed"}
    results = run_results(project)
    ok = results["passed"] == expected and results["failed"] == 0 and results["total"] == expected
    return {"ok": ok, "exit": run["exit"], "done": run["done_line"], "passed": results["passed"],
            "failed": results["failed"], "total": results["total"], "expected": expected,
            "failed_tests": sorted(n for n, r in results["per_model"].items() if r["status"] not in ("success", "pass")),
            "log_tail": run["log_tail"][-900:] if not ok else None}
