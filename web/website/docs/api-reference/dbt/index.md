---
id: dbt-api
title: dbt
sidebar_label: dbt
description: "API reference for fhir4ds.dbt: render a composition manifest as a dbt-duckdb project whose SQL is exactly what fhir4ds generates (pilot)."
---

# `fhir4ds.dbt`

`fhir4ds.dbt` renders a composition manifest (ViewDefinitions plus the
SQLQuery tables that read them) as a [dbt](https://docs.getdbt.com/) project
for DuckDB. The SQL is exactly what fhir4ds generates; dbt contributes the
dependency DAG, materialization, data tests and the Git workflow around it.
It is a feasibility pilot, not a supported adapter.

```bash
pip install 'fhir4ds-v2[dbt]'
```

## 1. At a Glance

```python
from fhir4ds.dbt import build_dbt_project, write_dbt_project, DbtProjectError

project = build_dbt_project("composition/manifest.json", source_table="resources")
paths = write_dbt_project(project, "my-dbt-project")   # nothing written on refusal
```

## 2. Functions and data classes

| Name | Purpose |
|------|---------|
| `build_dbt_project(manifest_path, source_table='resources', project_name=None) -> DbtProject` | Build every file of the dbt project for `manifest_path` without writing it. `source_table` is a `[schema.]table`; `project_name` defaults to `fhir4ds_<manifest dir>`. Raises only `DbtProjectError`: an unreadable or malformed manifest, an invalid identifier, or a file path that would escape the output directory. |
| `write_dbt_project(project, out) -> list[Path]` | Write every file of `project` under `out` and return the paths written. The project's file names are validated while it is built, so a path that would escape the output directory raises `DbtProjectError` before anything is written. |
| `DbtProject(schema, project_name, source_schema, source_table, models, files)` | The project: its models and every other file (`dbt_project.yml`, the profile, `README.md`, tests). |
| `DbtModel(name, kind, stem, depends_on, sql, reads_source)` | One dbt model: a composition step kept verbatim plus its declared dependencies. |
| `DbtProjectError` | The manifest cannot be rendered as a dbt project. The only error the two functions raise. |

The connection plugin `fhir4ds.dbt.plugin` registers the fhir4ds engine when
the generated project runs (`dbt run --profiles-dir .`). On the bundled OMOP
library the dbt-built relations are identical, column for column and row for
row, to the direct views, for `view` and `table` materialization; incremental
materialization is not supported by the generated project.

## 3. Command line

```bash
fhir4ds dbt init --manifest <composition>/manifest.json --out <dir> \
                 [--source-table [schema.]table] [--project-name NAME] [--force]
```

`--force` writes into a non-empty output directory. A missing or malformed
manifest exits `2`.
