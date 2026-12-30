# fhir4ds.dbt — architecture

Part of [fhir4ds](../../AGENTS.md). See the [package rules](../../fhir4ds/dbt/AGENTS.md).

## Purpose

The dbt integration pilot (AMUX-313): `fhir4ds dbt init` renders a composition manifest
(the artifact `fhir4ds.sqlquery` composes) as a complete dbt project, and a dbt-duckdb
connection plugin runs that project on the fhir4ds engine, staging the source NDJSON
itself. It is an opt-in extra (`pip install fhir4ds-v2[dbt]`).

## Module map

| Module | Responsibility | Key symbols |
|---|---|---|
| `project.py` | Pure render of a composition manifest to a dbt project; refuses what the template cannot render verbatim, naming the step | `build_dbt_project`, `write_dbt_project`, `DbtModel`, `DbtProject`, `DbtProjectError` |
| `templates.py` | Every generated file as text: model SQL, guard macro, `dbt_project.yml`, `profiles.yml`, `sources.yml`, `.gitignore`, README | `model_sql`, `raw_sql`, `guard_macro`, `sources_yml`, `dbt_project_yml`, `profiles_yml` |
| `plugin.py` | The dbt-duckdb connection plugin (`fhir4ds.dbt.plugin`): registers the engine and stages the source NDJSON | `Plugin`, `quoted_source`, `REFRESH_COMMANDS`, `ENGINES` |
| `cli.py` | `fhir4ds dbt init` | `configure_parser`, `run` |

## Invariants

- Generated SQL is never rewritten: model bodies are the composition's artifacts byte for
  byte, written inside a Jinja `{% raw %}` block; dependencies are declared only in
  `-- depends_on` headers.
- `project.py` and `templates.py` never import dbt; `plugin.py` is the one module that
  does. `__init__.py` resolves names lazily so `fhir4ds --help` stays cheap.
- Materialization is a project-level switch in `dbt_project.yml`, never a per-model
  `config()`.
- The output is deterministic and free of absolute paths: two builds of one manifest are
  identical.
- Every generated path stays inside the project directory; the manifest schema, model
  names and the source table must be plain identifiers.
- Engine registration and source staging are separate: the plugin registers on every dbt
  command and stages NDJSON only for build and test commands, loading into a candidate
  table and swapping inside one transaction.
- One source identity (`[schema.]table`) flows through the model SQL, `sources.yml`, the
  profile and staging; a source that would collide with a model in the same schema is
  refused.
- Clinical input is never offered to Git: `/data/` is in the generated `.gitignore`.
- The bundled extensions are unsigned, so the plugin works only with
  `allow_unsigned_extensions: true` in the profile, and the model schema must equal the
  manifest's `view_schema`.
