"""The two analytical routes (RT-E): the direct OMOP composition and the generated dbt project.

Both read the SAME staged NDJSON. Both are reached only through public names:

* direct — ``fhir4ds.create_connection``, ``fhir4ds.FHIRDataLoader.load_ndjson(strict=True)``,
  ``fhir4ds.viewdef.create_omop_views``;
* dbt — ``python -m fhir4ds.cli dbt init`` (subprocess) then ``dbt run|test`` from the isolated
  environment (subprocess). The built warehouse is opened with ``fhir4ds.create_connection`` because
  its views call the fhirpath UDF.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from . import common
from .parity import model_identity, tree_digest
from .stage_input import read_relation, relation_exists

MANIFEST = Path("fhir4ds/viewdef/resources/omop/manifest.json")
DEMO_DIR = Path("fhir4ds/viewdef/resources/omop/demo")
DEMO_NDJSON = DEMO_DIR / "resources.ndjson"      # the built-in cohort (11 resources)
DEMO_EXPECTED = DEMO_DIR / "expected-rows.json"      # authored expectations, never engine output


def omop_manifest(repo_root: Path) -> Path:
    path = repo_root / MANIFEST
    if not path.exists():
        raise common.Blocked(f"no composition manifest at {path}: this checkout is incomplete; run "
                             "'git submodule update --init' if fhir4ds/ is a submodule here, or re-checkout")
    return path


def direct_route(ndjson: Path) -> dict:
    """Load the NDJSON strictly and run the public OMOP composition. Returns fingerprints and timing."""
    import fhir4ds
    from fhir4ds.viewdef.omop_runner import (
        create_omop_views,  # the package module's public entry (its __all__)
    )

    con = fhir4ds.create_connection()
    loader = fhir4ds.FHIRDataLoader(con)
    started = time.perf_counter()
    loaded = loader.load_ndjson(str(ndjson), strict=True)
    load_s = time.perf_counter() - started
    started = time.perf_counter()
    views = create_omop_views(con, "resources")
    compose_s = time.perf_counter() - started
    # run_composition also returns a reserved "__join_targets__" entry (not a relation).
    tables = {t: v for t, v in views.items() if not t.startswith("__")}
    relations = {table: read_relation(con, view) for table, view in tables.items()}
    con.close()
    return {"loaded": loaded, "load_s": round(load_s, 3), "compose_s": round(compose_s, 3), "relations": relations,
            "relation_names": tables}


def dbt_init(repo_root: Path, out: Path, *, project_name: str, force: bool = False) -> dict:
    """``fhir4ds dbt init`` as a subprocess; refuses to overwrite unless ``force``."""
    if out.exists() and not force:
        raise common.StageProblem(f"{out} exists: pass force=True to regenerate it")
    args = common.run_command(
        [__import__("sys").executable, "-m", "fhir4ds.cli", "dbt", "init", "--manifest", str(repo_root / MANIFEST),
         "--out", str(out), "--project-name", project_name], cwd=repo_root)
    if args.returncode != 0:
        raise common.StageProblem(f"fhir4ds dbt init exited {args.returncode}: {args.stderr[-500:]}")
    (out / "data").mkdir(exist_ok=True)
    return {"exit": args.returncode, "files": tree_digest(out, generated_only=True), "stdout_tail": args.stdout[-300:]}


def dbt_command(dbt_python: Path, project: Path, *argv: str, warehouse: Path) -> dict:
    """Run ``dbt <argv>`` in the isolated environment against ``warehouse``. Exit code is real."""
    common.require_dbt(dbt_python)
    script = dbt_python.parent / "dbt"
    if not script.exists():
        raise common.Blocked(f"no dbt console script at {script}: install the [dbt] extra in that environment")
    env = {"FHIR4DS_DBT_PATH": str(warehouse)}
    proc = common.run_command([str(script), *argv, "--profiles-dir", ".", "--project-dir", "."], cwd=project, env=env)
    log = proc.stdout + proc.stderr
    return {"argv": list(argv), "exit": proc.returncode, "log_tail": log[-1500:], "done_line": _done_line(log)}


def _done_line(log: str) -> str | None:
    for line in reversed(log.splitlines()):
        if "Done." in line:
            return line.split("Done.", 1)[1].strip()
    return None


def run_results(project: Path) -> dict:
    """Per-model status and timing from dbt's own run_results.json (counts, never an exit code alone)."""
    path = project / "target" / "run_results" / "run_results.json"
    if not path.exists():
        path = project / "target" / "run_results.json"
    if not path.exists():
        raise common.StageProblem(f"dbt wrote no run_results.json under {project / 'target'}")
    results = common.read_json(path)["results"]
    per_model = {r["unique_id"].split(".")[-1]: {"status": r["status"], "execution_time": round(r["execution_time"], 3)}
                 for r in results}
    return {"per_model": per_model, "passed": sum(r["status"] in ("success", "pass") for r in results),
            "failed": sum(r["status"] in ("fail", "error", "runtime error") for r in results),
            "skipped": sum(r["status"] == "skipped" for r in results), "total": len(results),
            "seconds": round(sum(r["execution_time"] for r in results), 3)}


def dbt_manifest(project: Path) -> dict:
    """``model name -> parent model names`` from dbt's own manifest.json."""
    path = project / "target" / "manifest.json"
    if not path.exists():
        raise common.StageProblem(f"dbt wrote no manifest.json under {project / 'target'}")
    manifest = common.read_json(path)
    project_name = manifest["metadata"].get("project_name")
    parents: dict[str, list[str]] = {}
    for node in manifest["nodes"].values():
        if node.get("resource_type") == "model":
            parents[node["name"]] = sorted(
                uid.split(".")[-1] for uid in node.get("depends_on", {}).get("nodes", [])
                if uid.split(".")[0] == "model")
    return {"parents": parents, "project_name": project_name}


CANDIDATE_PREFIX = "_fhir4ds_staging_"      # the dbt plugin's staging candidate table (fhir4ds.dbt.plugin)
SOURCE_TABLE = "main.resources"


def warehouse_relations(warehouse: Path, names: list[str] | None, schema: str = "omop") -> dict:
    """Fingerprints of built relations read from the warehouse file through the product's connection.

    ``names=None`` reads every relation of ``schema`` (so a relation the other route does not have is
    seen), otherwise the named ones.
    """
    import fhir4ds

    con = fhir4ds.create_connection(database=str(warehouse))  # opened after dbt has closed it
    try:
        if names is None:
            names = [r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY 1", [schema]).fetchall()]
        found, missing = {}, []
        for name in names:
            qualified = f"{schema}.{name}"
            if relation_exists(con, qualified):
                found[name] = read_relation(con, qualified)
            else:
                missing.append(name)
    finally:
        con.close()
    return {"relations": found, "missing": missing}


def warehouse_state(warehouse: Path) -> dict:
    """The CONTENT of a built warehouse, for a before / after comparison: the source table under
    ``main.resources`` (identity, the full resource JSON and multiplicity - every column of every
    row), every relation in every schema (columns, types, rows, digest) and any leftover staging
    candidate table. Read through the product's connection because the views call its UDF."""
    import fhir4ds

    con = fhir4ds.create_connection(database=str(warehouse))
    try:
        listing = con.execute("SELECT table_schema, table_name FROM information_schema.tables ORDER BY 1, 2").fetchall()
        relations = {f"{schema_}.{name}": read_relation(con, f"{schema_}.{name}") for schema_, name in listing}
        return {"source": relations.get(SOURCE_TABLE), "relations": relations,
                "candidate_tables": sorted(name for _, name in listing if name.startswith(CANDIDATE_PREFIX))}
    finally:
        con.close()


def read_warehouse(warehouse: Path, sql: str) -> list[tuple]:
    import fhir4ds

    con = fhir4ds.create_connection(database=str(warehouse))
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def generated_models(project: Path, repo_root: Path) -> dict:
    """Public ``fhir4ds.dbt`` view of the project: models, their SQL and the declared DAG."""
    from fhir4ds.dbt import build_dbt_project

    built = build_dbt_project(repo_root / MANIFEST, project_name=project.name)
    return {"schema": built.schema, "models": {m.name: {"kind": m.kind, "sql": m.sql, "depends_on": list(m.depends_on)}
                                               for m in built.models},
            "dependencies": built.dependencies}


def model_sql_files(project: Path) -> dict[str, str]:
    """``model name -> SQL text`` of the generated ``models/<schema>/<model>.sql`` files."""
    files: dict[str, str] = {}
    for path in sorted((project / "models").rglob("*.sql")):
        files[path.stem] = path.read_text(encoding="utf-8")
    return files


def model_identity_report(project: Path, repo_root: Path) -> dict:
    """Model identity across the two generator paths: public DbtModel.sql vs the file dbt init wrote."""
    public = generated_models(project, repo_root)
    files = model_sql_files(project)
    rows = {}
    for name, model in public["models"].items():
        rows[name] = model_identity(model["sql"], files.get(name, ""))
    return {"per_model": rows, "all_equal": all(r["equal"] for r in rows.values())}


def copy_project(project: Path, target: Path) -> Path:
    """A copy of a generated project without dbt's output directories (a fresh project for a scenario)."""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(project, target, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages", "*.duckdb"))
    return target


def set_materialized(project: Path, value: str) -> None:
    """The documented single switch: ``+materialized`` in dbt_project.yml (view or table only)."""
    if value not in ("view", "table"):
        raise common.StageProblem(f"materialization {value!r} is not supported by the generated project")
    path = project / "dbt_project.yml"
    text = path.read_text(encoding="utf-8")
    if "+materialized: view" not in text:
        raise common.StageProblem("dbt_project.yml does not carry the '+materialized: view' switch this step replaces")
    path.write_text(text.replace("+materialized: view", f"+materialized: {value}"), encoding="utf-8")


def staged_input(project: Path) -> list[Path]:
    return sorted((project / "data").glob("*.ndjson"))


def write_json_lines(path: Path, documents: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for document in documents:
            handle.write(json.dumps(document, separators=(",", ":")) + "\n")
    return path
