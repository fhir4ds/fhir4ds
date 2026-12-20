"""Unit tests for the dbt project generator: no dbt needed, no connection opened."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from fhir4ds.cli.main import main
from fhir4ds.dbt import DbtProjectError, build_dbt_project, write_dbt_project
from fhir4ds.viewdef.ips_runner import MANIFEST as IPS_MANIFEST
from fhir4ds.viewdef.omop_runner import MANIFEST as OMOP_MANIFEST
from fhir4ds.viewdef.runner import build_composition_plan, render_view_sqls

OMOP_DIR = Path(OMOP_MANIFEST).parent


def _header(project, name):
    return project.files[f"models/{project.schema}/{name}.sql"].split("\n")


# -- rendering both bundled libraries ---------------------------------------


@pytest.mark.parametrize(
    ("manifest", "schema", "views", "queries"),
    [(OMOP_MANIFEST, "omop", 15, 9), (IPS_MANIFEST, "ips", 22, 4)],
    ids=["omop", "ips"],
)
def test_every_composition_step_becomes_one_model(manifest, schema, views, queries):
    project = build_dbt_project(manifest)
    plan = build_composition_plan(Path(manifest))
    kinds = [model.kind for model in project.models]
    assert project.schema == schema
    assert kinds.count("view") == views and kinds.count("sqlquery") == queries
    assert len(project.models) == len(plan["steps"]), "no step dropped, none invented"
    assert [m.name for m in project.models] == [
        s["name"] if s["type"] == "view" else s["table"] for s in plan["steps"]
    ], "models keep the composition's topological order"
    for model in project.models:
        assert f"models/{schema}/{model.name}.sql" in project.files


def test_view_bodies_are_the_generator_output_byte_for_byte():
    project = build_dbt_project(OMOP_MANIFEST)
    rendered = {
        row["name"]: row["sql"]
        for row in render_view_sqls(
            build_composition_plan(OMOP_DIR / "manifest.json"), OMOP_DIR, "resources"
        )
    }
    for model in project.models:
        if model.kind != "view":
            continue
        assert model.sql == rendered[model.name]
        assert project.files[f"models/omop/{model.name}.sql"].endswith(model.sql.rstrip() + "\n")


def test_sqlquery_bodies_are_the_artifact_byte_for_byte():
    project = build_dbt_project(OMOP_MANIFEST)
    steps = {
        s["table"]: s
        for s in build_composition_plan(Path(OMOP_MANIFEST))["steps"]
        if s["type"] == "sqlquery"
    }
    for model in project.models:
        if model.kind == "sqlquery":
            assert model.sql == steps[model.name]["sql"]
            assert "ref(" not in model.sql, "SQL is never rewritten to use ref()"


def test_dependencies_come_from_the_composition_graph():
    project = build_dbt_project(OMOP_MANIFEST)
    deps = project.dependencies
    assert deps["person"] == ("omop_conceptmap", "person_source")
    assert deps["death"] == ("death_source",)
    assert deps["drug_exposure"] == (
        "drug_exposure__immunization",
        "drug_exposure__medication_administration",
        "drug_exposure__medication_dispense",
        "drug_exposure__medication_request",
        "drug_exposure__medication_statement",
        "medication",
        "omop_conceptmap",
    )
    assert deps["person_source"] == (), "a plain extract depends on the source only"
    names = set(deps)
    assert all(d in names for ds in deps.values() for d in ds), "every dependency is a model"


def test_model_headers_declare_guards_sources_and_refs():
    project = build_dbt_project(OMOP_MANIFEST)
    assert _header(project, "person")[:3] == [
        "{{ fhir4ds_require_engine('omop') }}",
        "-- depends_on: {{ ref('omop_conceptmap') }}",
        "-- depends_on: {{ ref('person_source') }}",
    ]
    assert _header(project, "person_source")[:2] == [
        "{{ fhir4ds_require_engine('omop') }}",
        "-- depends_on: {{ source('fhir4ds', 'resources') }}",
    ]
    for model in project.models:
        text = project.files[f"models/omop/{model.name}.sql"]
        assert "config(" not in text, "materialization is a project-level switch"


def test_project_files_are_deterministic_and_location_free():
    first = build_dbt_project(OMOP_MANIFEST).files
    second = build_dbt_project(OMOP_MANIFEST).files
    assert first == second
    assert "profiles.yml" in first and "README.md" in first and "macros/fhir4ds_guard.sql" in first
    for relative, text in first.items():
        assert not re.search(r"/home/|/tmp/|/Users/", text), relative
    profile = first["profiles.yml"]
    assert "module: fhir4ds.dbt.plugin" in profile and "schema: omop" in profile
    assert "allow_unsigned_extensions: true" in profile
    assert "schema: omop" in first["dbt_project.yml"] or "fhir4ds_omop" in first["dbt_project.yml"]
    assert "source_ndjson" in first["profiles.yml"]


def test_source_table_can_be_schema_qualified():
    project = build_dbt_project(OMOP_MANIFEST, source_table="raw.fhir")
    assert project.source_schema == "raw" and project.source_table == "fhir"
    assert "schema: raw" in project.files["models/sources.yml"]
    assert '"raw"."fhir"' in project.files["models/omop/person_source.sql"]


# -- unsupported and invalid configurations -------------------------------


def _two_view_library(tmp_path: Path) -> Path:
    for stem in ("person-source-view", "medication-view"):
        shutil.copy(OMOP_DIR / f"{stem}.json", tmp_path / f"{stem}.json")
    return tmp_path


def test_union_steps_are_refused_by_name(tmp_path):
    _two_view_library(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "views": {"person-source-view": "d", "medication-view": "d"},
                "unions": {"all": ["person-source-view", "medication-view"]},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(DbtProjectError, match="(?s)all: a union step.*run_composition"):
        build_dbt_project(manifest)


def test_projected_steps_are_refused_by_name(tmp_path):
    _two_view_library(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "views": {"person-source-view": "d"},
                "projections": {"person_source": {"hash_keys": ["id"], "defaults": {}}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(DbtProjectError, match="(?s)person_source: a projected step needs"):
        build_dbt_project(manifest)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"project_name": "my project"}, "not a dbt project identifier"),
        ({"project_name": "1abc"}, "not a dbt project identifier"),
        ({"source_table": "a.b.c"}, "must be `\\[schema\\.\\]table`"),
        ({"source_table": "res;drop"}, "must be `\\[schema\\.\\]table`"),
    ],
    ids=["space", "digit-first", "three-parts", "not-identifier"],
)
def test_invalid_names_are_typed_errors(kwargs, message):
    with pytest.raises(DbtProjectError, match=message):
        build_dbt_project(OMOP_MANIFEST, **kwargs)


def test_a_manifest_with_no_steps_is_refused(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"views": {}}), encoding="utf-8")
    with pytest.raises(DbtProjectError, match="has no steps"):
        build_dbt_project(manifest)


def test_default_project_name_follows_the_manifest_directory():
    assert build_dbt_project(OMOP_MANIFEST).project_name == "fhir4ds_omop"
    assert build_dbt_project(IPS_MANIFEST).project_name == "fhir4ds_ips"


# -- writing and the CLI ------------------------------------------------------


def test_write_creates_every_file_under_the_output_directory(tmp_path):
    project = build_dbt_project(OMOP_MANIFEST)
    written = write_dbt_project(project, tmp_path / "proj")
    assert [str(w.relative_to(tmp_path / "proj")) for w in written] == sorted(project.files)
    assert (tmp_path / "proj" / "models" / "omop" / "person.sql").read_text(encoding="utf-8") == (
        project.files["models/omop/person.sql"]
    )


def test_cli_init_writes_the_project_and_exits_zero(tmp_path, capsys):
    out = tmp_path / "proj"
    assert main(["dbt", "init", "--manifest", str(OMOP_MANIFEST), "--out", str(out)]) == 0
    assert (out / "dbt_project.yml").exists() and len(
        list((out / "models" / "omop").glob("*.sql"))
    ) == 24
    assert "24 models (15 ViewDefinition, 9 SQLQuery)" in capsys.readouterr().out


def test_cli_refuses_a_non_empty_directory_unless_forced(tmp_path, capsys):
    out = tmp_path / "proj"
    out.mkdir()
    (out / "keep.txt").write_text("mine", encoding="utf-8")
    args = ["dbt", "init", "--manifest", str(OMOP_MANIFEST), "--out", str(out)]
    assert main(args) == 2
    assert "not empty" in capsys.readouterr().err
    assert main([*args, "--force"]) == 0
    assert (out / "keep.txt").read_text(encoding="utf-8") == "mine", "existing files untouched"


def test_cli_invalid_input_exits_2(tmp_path, capsys):
    assert (
        main(
            ["dbt", "init", "--manifest", str(tmp_path / "nope.json"), "--out", str(tmp_path / "o")]
        )
        == 2
    )
    assert "ERROR" in capsys.readouterr().err
    assert not (tmp_path / "o").exists(), "nothing is written for invalid input"


def test_dbt_command_is_registered():
    with pytest.raises(SystemExit):
        main(["dbt", "--help"])
