# fhir4ds.dbt — working rules

Feasibility pilot for dbt integration and warehouse-oriented project templates (AMUX-313).
Design and measured findings: `fhir4ds-private/docs/architecture/plans/FEATURE_DBT_INTEGRATION_PILOT.md`.

## Where things are

- `project.py` — pure render of a composition manifest (`build_composition_plan`) to a dbt
  project: `DbtModel`, `DbtProject`, `build_dbt_project`, `write_dbt_project`, `DbtProjectError`.
- `templates.py` — every generated file as text (model header, guard macro, `dbt_project.yml`,
  `profiles.yml`, `sources.yml`, README).
- `plugin.py` — the dbt-duckdb connection plugin (`fhir4ds.dbt.plugin`): registers the engine
  and stages the source NDJSON.
- `cli.py` — `fhir4ds dbt init`.

## Rules to keep

- Generated SQL is never rewritten: model bodies are the composition's artifacts byte for
  byte, and dependencies are declared only in `-- depends_on` headers (`templates.model_sql`).
- `project.py` and `templates.py` never import dbt; `plugin.py` is the one module that does.
  `__init__.py` resolves names lazily so `fhir4ds --help` stays cheap.
- Materialization is a project-level switch in `dbt_project.yml`, never a per-model `config()`.
- Anything the template cannot render verbatim (union steps, projections) fails fast in
  `build_dbt_project` with the step named — never a partially rendered project.
- Output is deterministic and free of absolute paths; two builds of one manifest are identical
  (`test_dbt_project.py`).
- The bundled extensions are unsigned: the plugin only works with
  `config_options: {allow_unsigned_extensions: true}` in the profile, and the model schema must
  equal the manifest's `view_schema` because SQLQuery bodies name `<schema>.<table>` literally.

## Traps

- `incremental` materialization duplicates rows (append strategy, no unique key): measured
  2 → 6 rows on a second run. Do not recommend it.
- A dbt-built `view` needs the engine on every reader connection; `fhir4ds.register` also
  creates tables and fails on a read-only connection — use `register_fhirpath` to read.
- dbt-duckdb's `extensions:` profile key loads extensions by name from a repository; it cannot
  load fhir4ds's bundled files. The plugin is the supported route.
- A plugin's config is passed to `initialize(plugin_config)`; `BasePlugin` stores nothing for you.
- Dropping the source table after constructing `FHIRDataLoader` leaves the loader pointing at a
  missing table (the first statement then fails with a confusing "Python Object … of type list"
  error from DuckDB's replacement scan). Drop first, then construct.
- Python 3.10 f-strings cannot nest the same quote inside `{{ }}` Jinja text; build model
  headers by concatenation.
- dbt resolves `path:` relative to the working directory; run it from the project directory
  (`dbt run --profiles-dir .`).

## Tests

```
python3 -m pytest fhir4ds/dbt/tests -q          # unit tests run without dbt; the dbt run
                                                 # tests skip until fhir4ds-v2[dbt] is installed
```
