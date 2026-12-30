"""Text templates of the generated dbt project (AMUX-313 feasibility pilot).

Every string here is deterministic and free of absolute paths, so the same manifest
yields byte-identical projects.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # imported for types only: project.py imports this module
    from .project import DbtModel, DbtProject


def model_sql(project: DbtProject, model: DbtModel) -> str:
    """Guard + declared dependencies + the composition's SQL body, verbatim."""
    checks = (
        [project.schema, project.source_schema, project.source_table]
        if model.reads_source
        else [
            project.schema,
            "",
            "",
        ]
    )
    lines = [
        "{{ fhir4ds_require_engine(" + ", ".join("'" + value + "'" for value in checks) + ") }}"
    ]
    if model.reads_source:
        lines.append("-- depends_on: {{ source('fhir4ds', '" + project.source_table + "') }}")
    for dependency in model.depends_on:
        lines.append("-- depends_on: {{ ref('" + dependency + "') }}")
    return "\n".join(lines) + "\n" + raw_sql(model.sql)


_ENDRAW = re.compile(r"\{%-?\s*endraw\s*-?%\}")


def raw_sql(sql: str) -> str:
    """Wrap ``sql`` in a Jinja raw block so dbt renders it, never interprets it.

    dbt compiles a model file as a Jinja template, so ``{{ … }}`` inside an SQL
    string literal would silently become an empty value (PR121-R06). Inside
    ``{% raw %}`` nothing is evaluated; a literal ``{% endraw %}`` in the SQL
    would close the block early, so each one is re-emitted as a string literal
    between two raw blocks. The rendered text equals ``sql`` exactly.
    """
    body = sql.rstrip()
    pieces = _ENDRAW.split(body)
    seams = _ENDRAW.findall(body)
    out = pieces[:1]
    for seam, piece in zip(seams, pieces[1:], strict=True):
        out.append("{% endraw %}{{ '" + seam + "' }}{% raw %}")
        out.append(piece)
    return "{% raw %}\n" + "".join(out) + "\n{% endraw %}\n"


def guard_macro() -> str:
    """Compile-time checks that turn dbt's raw catalog errors into explicit ones."""
    return """{% macro fhir4ds_require_engine(schema, source_schema="", source_table="") %}
{%- if execute -%}
{%- set n = run_query(
      "select count(*) from duckdb_functions() where function_name = 'fhirpath'"
    ) -%}
{%- if n.columns[0].values()[0] == 0 -%}
{{ exceptions.raise_compiler_error(
     "fhir4ds is not registered on this dbt connection (the 'fhirpath' function is "
     ~ "missing). Add the plugin to this project's profile:\\n"
     ~ "  plugins:\\n    - module: fhir4ds.dbt.plugin\\n"
     ~ "and config_options: {allow_unsigned_extensions: true} for the bundled "
     ~ "(unsigned) extensions. See README.md."
   ) }}
{%- endif -%}
{%- if target.schema != schema -%}
{{ exceptions.raise_compiler_error(
     "The SQL of this project names the schema '" ~ schema ~ "' literally, so every "
     ~ "model must be built there; this profile targets schema '" ~ target.schema ~ "'. "
     ~ "Set schema: " ~ schema ~ " in profiles.yml."
   ) }}
{%- endif -%}
{%- if source_table != "" -%}
{#- both arguments are validated plain identifiers (no quotes possible) -#}
{%- set s = run_query(
      "select count(*) from information_schema.tables where table_schema = '"
      ~ source_schema ~ "' and table_name = '" ~ source_table ~ "'"
    ) -%}
{%- if s.columns[0].values()[0] == 0 -%}
{{ exceptions.raise_compiler_error(
     "The FHIR source table " ~ source_schema ~ "." ~ source_table ~ " does not exist. "
     ~ "It is staged by `dbt run` / `dbt build` when the profile plugin sets `source_ndjson`; "
     ~ "if you manage the table yourself, point `source_table` at it. See README.md."
   ) }}
{%- endif -%}
{%- endif -%}
{%- endif -%}
{% endmacro %}
"""


def sources_yml(project: DbtProject) -> str:
    return f"""version: 2

sources:
  - name: fhir4ds
    description: >
      The FHIR resources table the composition reads. It is staged by the
      fhir4ds.dbt.plugin dbt-duckdb plugin (source_ndjson), not by dbt.
    schema: {project.source_schema}
    tables:
      - name: {project.source_table}
"""


def dbt_project_yml(project: DbtProject) -> str:
    return f"""name: '{project.project_name}'
version: '1.0.0'
config-version: 2

profile: '{project.project_name}'

model-paths: ["models"]
macro-paths: ["macros"]
target-path: "target"
clean-targets: ["target", "dbt_packages"]

models:
  {project.project_name}:
    # One switch for the whole composition. `view` mirrors the fhir4ds
    # composition runner; `table` snapshots the result for readers that do not
    # have fhir4ds registered. Do NOT use `incremental` here: these models have
    # no unique key, and dbt's default append strategy duplicates rows on every
    # run (measured).
    +materialized: view
"""


def profiles_yml(project: DbtProject) -> str:
    return f"""# dbt-duckdb profile of the project generated from the fhir4ds composition
# in schema '{project.schema}'. dbt reads it with:  dbt run --profiles-dir .
{project.project_name}:
  target: dev
  outputs:
    dev:
      type: duckdb
      path: "{{{{ env_var('FHIR4DS_DBT_PATH', 'warehouse.duckdb') }}}}"
      schema: {project.schema}
      threads: 4
      # The bundled fhir4ds extensions are unsigned: DuckDB must be told to
      # accept them, or fhir4ds falls back to (slower) Python UDFs.
      config_options:
        allow_unsigned_extensions: true
      plugins:
        # Registers the fhir4ds engine on the connection dbt opens, and stages
        # the source data. Point source_ndjson at your FHIR NDJSON (glob).
        - module: fhir4ds.dbt.plugin
          config:
            source_ndjson: 'data/*.ndjson'
            source_table: '{project.source_schema}.{project.source_table}'
"""


def gitignore() -> str:
    return (
        "target/\n"
        "dbt_packages/\n"
        "logs/\n"
        ".user.yml\n"
        "# The database and the staged clinical input are never committed (PR121-R03).\n"
        "*.duckdb\n"
        "*.duckdb.wal\n"
        "/data/\n"
    )


def readme(project: DbtProject) -> str:
    views = sum(model.kind == "view" for model in project.models)
    queries = len(project.models) - views
    models_table = "\n".join(
        f"| `{model.name}` | {'ViewDefinition' if model.kind == 'view' else 'SQLQuery'} "
        f"`{model.stem}` | {', '.join(f'`{d}`' for d in model.depends_on) or '—'} |"
        for model in project.models
    )
    return f"""# {project.project_name}

A dbt project generated by `fhir4ds dbt init` from a fhir4ds composition manifest.
It builds the `{project.schema}` schema of a DuckDB database from FHIR resources:
{views} ViewDefinition models and {queries} SQLQuery models, with the SQL **exactly**
as fhir4ds generates it. Nothing here rewrites SQL; dbt supplies the dependency DAG,
materialization, tests and the Git workflow around it.

## Requirements

- `pip install 'fhir4ds-v2[dbt]'` (installs `dbt-duckdb`) — fhir4ds supports DuckDB
  1.5.6 and 2.0.1 only, because its native extensions are built for exactly those
  releases.
- Your FHIR data as NDJSON (one resource per line).

## Run it

```bash
mkdir data && cp /path/to/*.ndjson data/
dbt run --profiles-dir .          # builds {project.schema}.* into warehouse.duckdb
dbt run --profiles-dir . --select {project.models[0].name}+   # one model and everything downstream
dbt test --profiles-dir .         # once you add tests (see below)
```

The profile `dev` is the only target. `FHIR4DS_DBT_PATH` overrides the database file.

## How the engine is registered

The generated view SQL calls fhir4ds functions (`fhirpath`, `fhirpath_json`, ...), so
they must exist on the connection **dbt** opens. `dbt-duckdb` lets a *plugin module*
configure that connection; the project's `profiles.yml` names
`fhir4ds.dbt.plugin`, which

1. calls `fhir4ds.register_fhirpath` on the connection (`engine: cql` in the plugin
   config registers the CQL engine too), and
2. loads every file matched by `source_ndjson` into
   `{project.source_schema}.{project.source_table}` with `FHIRDataLoader` — atomically,
   and only for build and test commands (see "When the source is refreshed").

`allow_unsigned_extensions: true` is required because the bundled extensions are not
signed; without it fhir4ds silently falls back to Python UDFs (slower).

## When the source is refreshed

The plugin registers the engine on every dbt command but **reloads the NDJSON only
for commands that build or test models** (`run`, `build`, `test`, `seed`,
`snapshot`), never for `dbt debug`, `compile` or `docs`. A reload loads every
matched file into a candidate table first and swaps it in within one transaction, so
a malformed or missing file leaves the previous snapshot in place and fails the run.

The source table is `{project.source_schema}.{project.source_table}`. To use a table
you manage yourself, delete `source_ndjson` from the profile; nothing is then staged
or dropped, and the models fail with an explicit error if the table is missing.

With `table` materialization, `dbt run --select <model>` rebuilds only that model,
while the source is still refreshed: the other tables then show an older snapshot.
Rebuild everything (`dbt run`) after the source changes, or keep `view`.

## Materialization

| Setting | Result | Needs fhir4ds in the reader? |
|---|---|---|
| `view` (default) | same relations as `fhir4ds.viewdef.runner.run_composition` | yes |
| `table` | snapshotted tables | no |
| `incremental` | **not supported** — no unique key, rows duplicate on every run | — |

Change it in `dbt_project.yml` (`+materialized`), not per model. Keep models
non-`ephemeral`: SQLQuery bodies name `"{project.schema}"."<table>"` literally.

## Models

| Model | Source artifact | Depends on |
|---|---|---|
{models_table}

The same list with provenance is in `models/sources.yml` (the `fhir4ds` source) and
the headers of each model file.

## Tests

Generated SQL is trusted to the extent fhir4ds is; what a dbt project adds is *data*
tests. Add them to `models/schema.yml`, e.g.:

```yaml
version: 2
models:
  - name: {project.models[0].name}
    columns:
      - name: <a not-null key>
        tests: [not_null, unique]
```

fhir4ds's own test suite runs this generated project end to end and compares every
table with the composition runner (`fhir4ds/dbt/tests/test_dbt_run.py`).

## Patient data and Git

FHIR NDJSON is clinical data. Keep it **outside this repository** (for example a
customer-controlled storage path) and point the plugin at it:

```yaml
        - module: fhir4ds.dbt.plugin
          config:
            source_ndjson: '/srv/fhir-export/*.ndjson'
```

The local `data/` directory is a convenience for synthetic fixtures; it is ignored by
the generated `.gitignore`, as are the DuckDB database files. If you set
`FHIR4DS_DBT_PATH` to another location, make sure that location is not inside the
repository either: the ignore rules only match `*.duckdb` and `*.duckdb.wal`. Nothing
here rewrites Git history — data that was already committed must be removed by hand.

## If something fails

- `fhir4ds is not registered on this dbt connection` — the plugin is missing from the
  profile, or `fhir4ds` is not installed in the Python dbt runs with.
- `The SQL of this project names the schema '{project.schema}' literally` — the
  profile's `schema:` was changed; it must stay `{project.schema}`.
- `fhir4ds has no native engine for DuckDB <version>` — an unsupported DuckDB release.

## Scope of the pilot

DuckDB only, `view` and `sqlquery` composition steps only (unions and projections are
refused by `fhir4ds dbt init`), no parameter binding, no orchestration. This template
is the pilot's answer to "adapter, package or generated models?": generated models
were sufficient for everything measured; an adapter would only be worth building if
demand shows up for other warehouses.
"""
