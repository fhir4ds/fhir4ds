"""End-to-end: the generated dbt project runs under dbt-duckdb and equals the runner.

These tests shell out to ``dbt`` and need ``dbt-duckdb`` installed
(``pip install 'fhir4ds-v2[dbt]'``); they skip, and say so, when it is not.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

pytest.importorskip("dbt.adapters.duckdb", reason="dbt-duckdb is not installed (fhir4ds-v2[dbt])")

import duckdb

import fhir4ds
from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader
from fhir4ds.dbt import build_dbt_project, write_dbt_project
from fhir4ds.viewdef.omop_runner import MANIFEST, create_omop_views

OMOP_DIR = Path(MANIFEST).parent
DEMO = OMOP_DIR / "demo" / "resources.ndjson"


@pytest.fixture(scope="module")
def dbt() -> Path:
    binary = Path(sys.executable).parent / "dbt"
    if not binary.exists():  # pragma: no cover - environment
        pytest.skip("the dbt console script is not next to this Python")
    return binary


def _run(dbt: Path, project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "0"}
    return subprocess.run(
        [str(dbt), *args, "--project-dir", str(project_dir), "--profiles-dir", str(project_dir)],
        cwd=project_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _reference_connection():
    con = fhir4ds.create_connection()
    FHIRDataLoader(con, table_name="resources").load_ndjson(DEMO)
    create_omop_views(con, source_table="resources")
    return con


def _rows(con, table: str) -> list[tuple]:
    return sorted(map(repr, con.execute(f'select * from omop."{table}"').fetchall()))


def _generate(tmp_path: Path) -> tuple:
    project = build_dbt_project(MANIFEST)
    root = tmp_path / "omop"
    write_dbt_project(project, root)
    (root / "data").mkdir()
    shutil.copy(DEMO, root / "data" / "resources.ndjson")
    return project, root


@pytest.fixture(scope="module")
def view_run(tmp_path_factory, dbt) -> tuple:
    project, root = _generate(tmp_path_factory.mktemp("dbt-view"))
    done = _run(dbt, root, "run")
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
    return project, root


def test_dbt_builds_every_table_identically_to_the_composition_runner(view_run):
    _, root = view_run
    reference = _reference_connection()
    built = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    fhir4ds.register_fhirpath(built)  # views evaluate the engine when read
    expected = json.loads((OMOP_DIR / "demo" / "expected-rows.json").read_text(encoding="utf-8"))
    for table, spec in expected.items():
        assert len(_rows(built, table)) == spec["row_count"], table
        assert [
            d[0] for d in built.execute(f'select * from omop."{table}" limit 0').description
        ] == (spec["columns"])
    for table in expected:
        assert _rows(built, table) == _rows(reference, table), table


def test_the_dbt_dag_equals_the_composition_graph(view_run):
    project, root = view_run
    manifest = json.loads((root / "target" / "manifest.json").read_text(encoding="utf-8"))
    nodes = {k: v for k, v in manifest["nodes"].items() if k.startswith("model.")}
    assert len(nodes) == len(project.models)
    by_name = {model.name: model for model in project.models}
    for key, node in nodes.items():
        name = key.split(".")[-1]
        depends = node["depends_on"]["nodes"]
        parents = {p.split(".")[-1] for p in depends if p.startswith("model.")}
        assert parents == set(project.dependencies[name]), name
        reads_source = {p for p in depends if p.startswith("source.")}
        assert bool(reads_source) == (by_name[name].kind == "view"), name
    assert list(manifest["sources"]) == ["source.fhir4ds_omop.fhir4ds.resources"]


def test_table_materialization_is_repeatable_and_readable_without_the_engine(tmp_path, dbt):
    project, root = _generate(tmp_path)
    config = (root / "dbt_project.yml").read_text(encoding="utf-8")
    (root / "dbt_project.yml").write_text(
        config.replace("+materialized: view", "+materialized: table"), encoding="utf-8"
    )
    for _ in range(2):  # a second run must rebuild, never append
        done = _run(dbt, root, "run")
        assert done.returncode == 0, done.stdout[-3000:]
    built = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)  # no engine registered
    reference = _reference_connection()
    for model in project.models:
        kinds = built.execute(
            "select distinct table_type from information_schema.tables where table_name = ?",
            [model.name],
        ).fetchall()
        assert kinds == [("BASE TABLE",)], model.name
        assert _rows(built, model.name) == _rows(reference, model.name), model.name


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda text: text.split("      plugins:")[0],
            "fhir4ds is not registered on this dbt connection",
        ),
        (
            lambda text: text.replace("schema: omop", "schema: analytics"),
            "names the schema 'omop' literally",
        ),
    ],
    ids=["no-plugin", "wrong-schema"],
)
def test_misconfiguration_is_a_compilation_error_that_says_what_to_do(
    tmp_path, dbt, mutate: Callable, message
):
    _, root = _generate(tmp_path)
    profiles = root / "profiles.yml"
    profiles.write_text(mutate(profiles.read_text(encoding="utf-8")), encoding="utf-8")
    done = _run(dbt, root, "run")
    assert done.returncode != 0
    assert message in done.stdout + done.stderr
    assert "Compilation Error" in done.stdout + done.stderr
