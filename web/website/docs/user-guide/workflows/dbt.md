---
id: dbt
title: dbt Project (Pilot)
sidebar_label: dbt project (pilot)
description: "Render a fhir4ds composition manifest as a dbt-duckdb project whose SQL is exactly what fhir4ds generates, with fhir4ds dbt init."
---

# dbt Project (Pilot)

`fhir4ds dbt init` renders a composition manifest — ViewDefinitions plus the
SQLQuery tables that read them — as a [dbt](https://docs.getdbt.com/) project
for DuckDB. The SQL is exactly what fhir4ds generates; dbt contributes the
dependency DAG, materialization, data tests and the Git workflow around it.
It is a feasibility pilot, not a supported adapter.

```bash
pip install 'fhir4ds-v2[dbt]'
fhir4ds dbt init --manifest <composition>/manifest.json --out my-dbt-project \
                 [--source-table [schema.]table] [--project-name NAME] [--force]
cd my-dbt-project && mkdir data && cp /path/to/resources.ndjson data/
dbt run --profiles-dir .
```

`--source-table` defaults to `resources`; `--project-name` to
`fhir4ds_<manifest dir>`; `--force` writes into a non-empty output directory.
A missing or malformed manifest exits `2`, and nothing is written when the
manifest cannot be rendered.

## What the generated project does

- **Engine registration.** The connection plugin `fhir4ds.dbt.plugin` registers
  the fhir4ds engine when dbt opens DuckDB; engine registration takes about
  five seconds of a run.
- **Models.** One model per ViewDefinition and per SQLQuery table, with the
  dependency DAG dbt runs in order.
- **Materialization.** `view` and `table` are supported. `incremental` is not:
  the models have no unique key and rows would duplicate on every run.
- **Tests.** Data tests are generated from the manifest; the project's own
  `README.md` lists them, the materialization rules and the failure messages.

On the bundled OMOP library (15 ViewDefinitions, 9 SQLQuery tables) the
dbt-built relations are identical, column for column and row for row, to the
direct views `fhir4ds.viewdef.omop_runner.create_omop_views` builds on the
demo corpus, for `view` and `table` materialization.

Patient data has no place in Git: the generated `.gitignore` keeps the data
directory out.

## Python API

`build_dbt_project` and `write_dbt_project` in
[`fhir4ds.dbt`](/docs/api-reference/dbt/).
