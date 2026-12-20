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
from fhir4ds.viewdef.ips_runner import MANIFEST as IPS_MANIFEST
from fhir4ds.viewdef.ips_runner import create_ips_views
from fhir4ds.viewdef.omop_runner import MANIFEST, create_omop_views
from fhir4ds.viewdef.runner import run_composition

from .test_dbt_project import EXPECTED_OMOP_DAG

OMOP_DIR = Path(MANIFEST).parent
DEMO = OMOP_DIR / "demo" / "resources.ndjson"
PATIENT = '{"resourceType":"Patient","id":"%s","gender":"%s"}\n'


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


def test_the_dbt_dag_equals_the_authored_composition_graph(view_run):
    """The DAG dbt recorded is the one authored by hand for the bundled library
    (PR121-R05: not a comparison against the same computation)."""
    project, root = view_run
    assert project.dependencies == EXPECTED_OMOP_DAG
    manifest = json.loads((root / "target" / "manifest.json").read_text(encoding="utf-8"))
    nodes = {k: v for k, v in manifest["nodes"].items() if k.startswith("model.")}
    assert len(nodes) == len(project.models)
    by_name = {model.name: model for model in project.models}
    for key, node in nodes.items():
        name = key.split(".")[-1]
        depends = node["depends_on"]["nodes"]
        parents = {p.split(".")[-1] for p in depends if p.startswith("model.")}
        assert parents == set(EXPECTED_OMOP_DAG[name]), name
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


# -- small single-view project: source identity, staging lifecycle, selection ----


def _small_project(
    tmp_path: Path, source_table: str = "resources", extra_sqlquery: str | None = None
):
    """A one-view composition (person_source) in its own directory, plus optional SQLQuery."""
    home = tmp_path / "composition"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copy(OMOP_DIR / "person-source-view.json", home / "person-source-view.json")
    manifest = {"views": {"person-source-view": "d"}}
    if extra_sqlquery is not None:
        import base64

        (home / "sqlqueries").mkdir(exist_ok=True)
        library = {
            "resourceType": "Library",
            "id": "derived",
            "type": {"coding": [{"code": "logic-library"}]},
            "content": [
                {
                    "contentType": "application/sql",
                    "data": base64.b64encode(extra_sqlquery.encode()).decode(),
                }
            ],
        }
        (home / "sqlqueries" / "derived.json").write_text(json.dumps(library), encoding="utf-8")
        manifest["sql_queries"] = {"derived": "derived"}
    (home / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    project = build_dbt_project(home / "manifest.json", source_table=source_table)
    root = tmp_path / "dbt"
    write_dbt_project(project, root)
    (root / "data").mkdir()
    _data(root, [("a", "male")])
    return project, root, home


def _data(root: Path, patients) -> None:
    (root / "data" / "p.ndjson").write_text(
        "".join(PATIENT % (pid, gender) for pid, gender in patients), encoding="utf-8"
    )


def _source_ids(root: Path, table: str = "main.resources") -> list:
    con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    return sorted(r[0] for r in con.execute(f"select id from {table}").fetchall())


def _model_rows(root: Path, model: str = "person_source") -> list:
    con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    fhir4ds.register_fhirpath(con)
    return sorted(map(repr, con.execute(f'select * from omop."{model}"').fetchall()))


@pytest.mark.parametrize("source_table", ["resources", "fhir_input", "raw.fhir"])
def test_a_custom_source_table_runs_end_to_end_and_leaves_main_resources_alone(
    tmp_path, dbt, source_table
):
    _, root, home = _small_project(tmp_path, source_table)
    done = _run(dbt, root, "run")
    assert done.returncode == 0, done.stdout[-3000:]
    schema, table = (
        (source_table.split(".") + ["main"])[:2] if "." in source_table else ("main", source_table)
    )
    assert _source_ids(root, f"{schema}.{table}") == ["a"]
    reference = fhir4ds.create_connection()
    FHIRDataLoader(reference, table_name="staging").load_ndjson(root / "data" / "p.ndjson")
    qualified = f"{schema}.{table}"
    if schema != "main":
        reference.execute(f'CREATE SCHEMA "{schema}"')
    reference.execute(f"CREATE TABLE {qualified} AS SELECT * FROM staging")
    run_composition(reference, home / "manifest.json", qualified)
    built = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    fhir4ds.register_fhirpath(built)
    assert sorted(
        map(repr, built.execute('select * from omop."person_source"').fetchall())
    ) == sorted(map(repr, reference.execute('select * from omop."person_source"').fetchall()))
    if source_table != "resources":
        tables = {
            r[1]
            for r in built.execute(
                "select table_schema, table_name from information_schema.tables where table_schema = 'main'"
            ).fetchall()
        }
        assert "resources" not in tables, "the default table is never touched for a custom source"
    manifest = json.loads((root / "target" / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest["sources"]) == [
        f"source.{manifest['metadata']['project_name']}.fhir4ds.{table}"
    ]


def test_the_source_is_refreshed_by_run_only_and_never_by_a_failed_refresh(tmp_path, dbt):
    _, root, _ = _small_project(tmp_path)
    assert _run(dbt, root, "run").returncode == 0
    assert _source_ids(root) == ["a"]
    _data(root, [("b", "female")])

    assert _run(dbt, root, "debug").returncode == 0
    assert _source_ids(root) == ["a"], "dbt debug must not touch the staged source"

    assert _run(dbt, root, "compile").returncode == 0
    assert _source_ids(root) == ["a"]

    assert _run(dbt, root, "run").returncode == 0
    assert _source_ids(root) == ["b"]

    (root / "data" / "q.ndjson").write_text("not json", encoding="utf-8")
    failed = _run(dbt, root, "run")
    assert failed.returncode != 0 and "Malformed JSON" in failed.stdout + failed.stderr
    assert _source_ids(root) == ["b"], "a failed refresh keeps the previous snapshot"
    con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    assert not [
        r
        for r in con.execute("select table_name from information_schema.tables").fetchall()
        if r[0].startswith("_fhir4ds_staging_")
    ]


def test_selecting_a_sqlquery_builds_its_parents_and_reads_the_source(tmp_path, dbt):
    sql = 'SELECT * FROM "omop"."person_source"'
    project, root, _ = _small_project(tmp_path, extra_sqlquery=sql)
    done = _run(dbt, root, "run", "--select", "+derived")
    assert done.returncode == 0, done.stdout[-3000:]
    ran = [
        line.split("model ")[1].split(" ")[0].split(".")[-1]
        for line in done.stdout.splitlines()
        if "OK created" in line
    ]
    assert ran == ["person_source", "derived"], "the parent is built first, the child after it"
    direct = _model_rows(root, "person_source")
    con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    fhir4ds.register_fhirpath(con)
    assert sorted(map(repr, con.execute('select * from omop."derived"').fetchall())) == direct

    root2 = tmp_path / "direct"
    project2, root2, _ = _small_project(
        tmp_path / "second", extra_sqlquery="SELECT id, resourceType FROM resources"
    )
    assert _run(dbt, root2, "run").returncode == 0
    manifest = json.loads((root2 / "target" / "manifest.json").read_text(encoding="utf-8"))
    node = next(v for k, v in manifest["nodes"].items() if k.endswith(".derived"))
    assert any(
        p.startswith("source.") for p in node["depends_on"]["nodes"]
    ), "the source edge is in the DAG"
    con = duckdb.connect(str(root2 / "warehouse.duckdb"), read_only=True)
    assert con.execute('select * from omop."derived"').fetchall() == [("a", "Patient")]


def test_template_syntax_in_artifact_sql_is_rendered_literally(tmp_path, dbt):
    sql = "SELECT '{{ patient_name }}' AS authored, '{% if true %}x{% endif %}' AS stmt, '{% endraw %}' AS raw_tag"
    _, root, _ = _small_project(tmp_path, extra_sqlquery=sql)
    done = _run(dbt, root, "run")
    assert done.returncode == 0, done.stdout[-3000:]
    con = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    assert con.execute('select * from omop."derived"').fetchall() == [
        ("{{ patient_name }}", "{% if true %}x{% endif %}", "{% endraw %}")
    ]


def test_a_missing_source_table_is_an_explicit_error(tmp_path, dbt):
    project, root, _ = _small_project(tmp_path)
    profiles = root / "profiles.yml"
    profiles.write_text(
        "\n".join(
            line
            for line in profiles.read_text(encoding="utf-8").splitlines()
            if "source_ndjson" not in line
        ),
        encoding="utf-8",
    )
    done = _run(dbt, root, "run")
    assert done.returncode != 0
    assert "The FHIR source table main.resources does not exist" in done.stdout + done.stderr


def test_the_ips_library_builds_identically_to_its_runner(tmp_path, dbt):
    demo = Path(IPS_MANIFEST).parent / "demo" / "resources.ndjson"
    project = build_dbt_project(IPS_MANIFEST)
    root = tmp_path / "ips"
    write_dbt_project(project, root)
    (root / "data").mkdir()
    shutil.copy(demo, root / "data" / "resources.ndjson")
    done = _run(dbt, root, "run")
    assert done.returncode == 0, done.stdout[-3000:]
    reference = fhir4ds.create_connection()
    FHIRDataLoader(reference, table_name="resources").load_ndjson(demo)
    create_ips_views(reference, source_table="resources")
    built = duckdb.connect(str(root / "warehouse.duckdb"), read_only=True)
    fhir4ds.register_fhirpath(built)
    for model in project.models:
        rows = sorted(map(repr, built.execute(f'select * from ips."{model.name}"').fetchall()))
        expected = sorted(
            map(repr, reference.execute(f'select * from ips."{model.name}"').fetchall())
        )
        assert rows == expected, model.name
