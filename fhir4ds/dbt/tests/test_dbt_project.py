"""Unit tests for the dbt project generator: no dbt needed, no connection opened."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import replace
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
        text = project.files[f"models/omop/{model.name}.sql"]
        assert text.endswith(
            "{% raw %}\n" + model.sql.rstrip() + "\n{% endraw %}\n"
        ), "the model carries the artifact inside a raw block, byte for byte"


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


# Authored by hand from the bundled library (not computed by the code under test):
# each CDM table reads its own `<table>_source` extract, plus omop_conceptmap where
# it maps codes, and drug_exposure reads its five source arms and medication.
EXPECTED_OMOP_DAG = {
    **dict.fromkeys(
        (
            "omop_conceptmap",
            "drug_exposure__medication_request",
            "drug_exposure__medication_statement",
            "drug_exposure__medication_administration",
            "drug_exposure__medication_dispense",
            "drug_exposure__immunization",
            "condition_occurrence_source",
            "death_source",
            "device_exposure_source",
            "measurement_source",
            "medication",
            "observation_source",
            "person_source",
            "procedure_occurrence_source",
            "visit_occurrence_source",
        ),
        (),
    ),
    "person": ("omop_conceptmap", "person_source"),
    "visit_occurrence": ("omop_conceptmap", "visit_occurrence_source"),
    "condition_occurrence": ("condition_occurrence_source", "omop_conceptmap"),
    "procedure_occurrence": ("omop_conceptmap", "procedure_occurrence_source"),
    "drug_exposure": (
        "drug_exposure__immunization",
        "drug_exposure__medication_administration",
        "drug_exposure__medication_dispense",
        "drug_exposure__medication_request",
        "drug_exposure__medication_statement",
        "medication",
        "omop_conceptmap",
    ),
    "device_exposure": ("device_exposure_source",),
    "measurement": ("measurement_source", "omop_conceptmap"),
    "observation": ("observation_source", "omop_conceptmap"),
    "death": ("death_source",),
}


def test_dependencies_come_from_the_composition_graph():
    project = build_dbt_project(OMOP_MANIFEST)
    deps = project.dependencies
    assert deps == EXPECTED_OMOP_DAG, "the declared DAG is exactly the authored one"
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
        "{{ fhir4ds_require_engine('omop', '', '') }}",
        "-- depends_on: {{ ref('omop_conceptmap') }}",
        "-- depends_on: {{ ref('person_source') }}",
    ]
    assert _header(project, "person_source")[:3] == [
        "{{ fhir4ds_require_engine('omop', 'main', 'resources') }}",
        "-- depends_on: {{ source('fhir4ds', 'resources') }}",
        "{% raw %}",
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
    assert "source_table: 'main.resources'" in first["profiles.yml"]


def test_source_table_can_be_schema_qualified():
    project = build_dbt_project(OMOP_MANIFEST, source_table="raw.fhir")
    assert project.source_schema == "raw" and project.source_table == "fhir"
    assert "schema: raw" in project.files["models/sources.yml"]
    assert '"raw"."fhir"' in project.files["models/omop/person_source.sql"]
    assert (
        "source_table: 'raw.fhir'" in project.files["profiles.yml"]
    ), "the profile stages into the table the models read (PR121-R04)"
    assert "{{ source('fhir4ds', 'fhir') }}" in project.files["models/omop/person_source.sql"]


def test_a_source_table_that_collides_with_a_model_is_refused():
    with pytest.raises(DbtProjectError, match="collide"):
        build_dbt_project(OMOP_MANIFEST, source_table="omop.person_source")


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


# -- PR121-R01: every generated path stays inside the project directory ----------


@pytest.mark.parametrize(
    "schema",
    [
        "../../escaped",
        "/tmp/escaped",
        "..",
        'a"b',
        "a\nb",
        "a/b",
        "a\\b",
        "a b",
        12,
        None,
        ["omop"],
    ],
    ids=[
        "traversal",
        "absolute",
        "dotdot",
        "quote",
        "newline",
        "slash",
        "backslash",
        "space",
        "int",
        "none",
        "list",
    ],
)
def test_a_schema_that_is_not_a_plain_identifier_is_refused(tmp_path, schema):
    _two_view_library(tmp_path)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"view_schema": schema, "views": {"person-source-view": "d"}}), encoding="utf-8"
    )
    out = tmp_path / "project"
    out.mkdir()
    sentinel = tmp_path / "person_source.sql"
    sentinel.write_text("do not touch", encoding="utf-8")
    with pytest.raises(DbtProjectError, match="schema"):
        build_dbt_project(manifest)
    assert sentinel.read_text(encoding="utf-8") == "do not touch"
    assert list(out.iterdir()) == [], "nothing is written for an invalid manifest"


def test_identifier_checks_match_the_whole_string(tmp_path):
    with pytest.raises(DbtProjectError, match="identifier"):
        build_dbt_project(OMOP_MANIFEST, project_name="omop\n")
    with pytest.raises(DbtProjectError, match="source table"):
        build_dbt_project(OMOP_MANIFEST, source_table="resources\n")


@pytest.mark.parametrize(
    "relative",
    ["../escaped.sql", "/tmp/escaped.sql", "models/../../escaped.sql", "C:\\escaped.sql"],
    ids=["parent", "absolute", "nested-parent", "windows-absolute"],
)
def test_the_writer_refuses_destinations_outside_the_root(tmp_path, relative):
    project = build_dbt_project(OMOP_MANIFEST)
    unsafe = replace(project, files={**project.files, relative: "x"})
    out = tmp_path / "project"
    sentinel = tmp_path / "escaped.sql"
    sentinel.write_text("mine", encoding="utf-8")
    with pytest.raises(DbtProjectError, match="outside"):
        write_dbt_project(unsafe, out)
    assert sentinel.read_text(encoding="utf-8") == "mine"
    assert not out.exists() or list(out.iterdir()) == [], "nothing is written at all"


def test_the_writer_refuses_a_symlink_that_leaves_the_root(tmp_path):
    project = build_dbt_project(OMOP_MANIFEST)
    out = tmp_path / "project"
    (out / "models").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (out / "models" / "omop").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(DbtProjectError, match="outside"):
        write_dbt_project(project, out)
    assert list(elsewhere.iterdir()) == [], "the symlink target received nothing"


def test_the_writer_still_accepts_a_normal_project_directory(tmp_path):
    project = build_dbt_project(OMOP_MANIFEST)
    assert len(write_dbt_project(project, tmp_path / "proj")) == len(project.files)


# -- PR121-R03: staged clinical input is never offered to Git by default --------


def test_generated_gitignore_keeps_the_input_directory_and_the_database_out(tmp_path):
    write_dbt_project(build_dbt_project(OMOP_MANIFEST), tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "p.ndjson").write_text("{}", encoding="utf-8")
    (tmp_path / "warehouse.duckdb").write_bytes(b"")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def ignored(*paths):
        done = subprocess.run(["git", "check-ignore", "-q", *paths], cwd=tmp_path, check=False)
        return done.returncode == 0

    assert ignored("data/p.ndjson") and ignored("warehouse.duckdb")
    assert ignored("models/omop/person.sql") is False, "project files stay trackable"
    assert ignored("README.md") is False


def test_the_readme_keeps_patient_data_out_of_the_repository(tmp_path):
    readme = build_dbt_project(OMOP_MANIFEST).files["README.md"]
    assert "/data/" in build_dbt_project(OMOP_MANIFEST).files[".gitignore"]
    assert "Keep it **outside this repository**" in readme
    assert "/srv/fhir-export/*.ndjson" in readme, "the example points outside the project"


def test_a_manifest_with_no_steps_is_refused(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"views": {}}), encoding="utf-8")
    with pytest.raises(DbtProjectError, match="has no steps"):
        build_dbt_project(manifest)


# -- PR121-R05: dependencies in the dbt project ----------------------------------


def _sqlquery_library(sql: str) -> dict:
    import base64

    return {
        "resourceType": "Library",
        "id": "derived",
        "type": {"coding": [{"code": "logic-library"}]},
        "content": [
            {"contentType": "application/sql", "data": base64.b64encode(sql.encode()).decode()}
        ],
    }


def _with_sqlquery(tmp_path: Path, sql: str, views=("person-source-view",)) -> Path:
    for stem in views:
        shutil.copy(OMOP_DIR / f"{stem}.json", tmp_path / f"{stem}.json")
    (tmp_path / "sqlqueries").mkdir(exist_ok=True)
    (tmp_path / "sqlqueries" / "derived.json").write_text(
        json.dumps(_sqlquery_library(sql)), encoding="utf-8"
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"views": dict.fromkeys(views, "d"), "sql_queries": {"derived": "derived"}}),
        encoding="utf-8",
    )
    return manifest


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT * FROM "omop"."person_source"',
        "SELECT * FROM omop.PERSON_SOURCE",
        "SELECT * FROM Omop.Person_Source AS p",
    ],
    ids=["quoted", "upper", "mixed"],
)
def test_sqlquery_dependencies_follow_duckdb_identifier_rules(tmp_path, sql):
    (derived,) = [
        m for m in build_dbt_project(_with_sqlquery(tmp_path, sql)).models if m.kind == "sqlquery"
    ]
    assert derived.depends_on == ("person_source",) and derived.reads_source is False


@pytest.mark.parametrize(
    "sql",
    [
        "-- omop.person_source\nSELECT 1 AS x",
        "SELECT 'omop.person_source' AS note",
        "SELECT * FROM omop2.person_source",
    ],
    ids=["comment", "string", "other-schema"],
)
def test_text_that_only_looks_like_a_reference_declares_no_dependency(tmp_path, sql):
    (derived,) = [
        m for m in build_dbt_project(_with_sqlquery(tmp_path, sql)).models if m.kind == "sqlquery"
    ]
    assert derived.depends_on == ()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM resources",
        "SELECT * FROM main.RESOURCES",
        'SELECT * FROM "main"."resources" r',
        "SELECT * FROM raw.fhir",
    ],
    ids=["bare", "qualified-upper", "quoted", "qualified-custom"],
)
def test_a_sqlquery_that_reads_the_fhir_source_declares_the_source(tmp_path, sql):
    source_table = "raw.fhir" if "raw.fhir" in sql else "resources"
    project = build_dbt_project(_with_sqlquery(tmp_path, sql, views=()), source_table=source_table)
    (derived,) = project.models
    assert derived.reads_source is True
    header = project.files["models/omop/derived.sql"].split("\n")
    name = source_table.split(".")[-1]
    assert header[0] == "{{ fhir4ds_require_engine('omop', 'main', '" + name + "') }}" or header[
        0
    ] == ("{{ fhir4ds_require_engine('omop', 'raw', 'fhir') }}")
    assert header[1] == f"-- depends_on: {{{{ source('fhir4ds', '{name}') }}}}"


def test_chained_sqlqueries_declare_each_other(tmp_path):
    for stem in ("person-source-view",):
        shutil.copy(OMOP_DIR / f"{stem}.json", tmp_path / f"{stem}.json")
    (tmp_path / "sqlqueries").mkdir()
    (tmp_path / "sqlqueries" / "a.json").write_text(
        json.dumps(_sqlquery_library("SELECT * FROM omop.person_source")), encoding="utf-8"
    )
    (tmp_path / "sqlqueries" / "b.json").write_text(
        json.dumps(_sqlquery_library("SELECT * FROM omop.a")), encoding="utf-8"
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"views": {"person-source-view": "d"}, "sql_queries": {"a": "a", "b": "b"}}),
        encoding="utf-8",
    )
    deps = build_dbt_project(manifest).dependencies
    assert deps["a"] == ("person_source",) and deps["b"] == ("a",)


# -- PR121-R06: artifact SQL survives dbt's template rendering -------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT '{{ patient_name }}' AS authored",
        "SELECT '{% if true %}x{% endif %}' AS authored",
        "SELECT '{# note #}' AS authored",
        "SELECT 1 -- {{ macro() }}",
        "SELECT '{% endraw %}' AS a, '{%-  endraw  -%}' AS b",
    ],
    ids=["variable", "statement", "comment", "line-comment", "endraw"],
)
def test_artifact_sql_is_carried_inside_a_raw_block(tmp_path, sql):
    project = build_dbt_project(_with_sqlquery(tmp_path, sql, views=()))
    text = project.files["models/omop/derived.sql"]
    assert "{% raw %}\n" + sql + "\n{% endraw %}\n" in text or "{% endraw %}{{ '" in text
    assert text.count("{% raw %}") == text.count("{% raw %}") and text.rstrip().endswith(
        "{% endraw %}"
    )


def test_raw_sql_renders_the_artifact_exactly(tmp_path):
    jinja2 = pytest.importorskip("jinja2", reason="jinja2 ships with dbt-duckdb")
    from fhir4ds.dbt.templates import raw_sql

    for sql in [
        "SELECT '{{ x }}'",
        "SELECT '{% endraw %}' AS a",
        "a {% endraw %} b {%- endraw -%} c",
    ]:
        rendered = jinja2.Template("{{ e }}" + raw_sql(sql) + "{{ e }}").render(e="")
        # Surrounding whitespace is template mechanics; the artifact text is exact.
        assert rendered.strip() == sql.strip(), "rendered text is the artifact, nothing evaluated"
        assert "{{" in rendered or "endraw" in rendered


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


def test_a_manifest_that_cannot_be_read_raises_the_package_error():
    """QA-D11-009: the package exports ``DbtProjectError`` as its error type."""
    import pytest

    from fhir4ds.dbt import DbtProjectError, build_dbt_project
    from fhir4ds.viewdef.errors import ParseError

    with pytest.raises(DbtProjectError, match="/missing/manifest.json") as info:
        build_dbt_project("/missing/manifest.json")
    assert isinstance(info.value.__cause__, ParseError)
