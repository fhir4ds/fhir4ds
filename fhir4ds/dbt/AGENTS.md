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
- `tests/test_dbt_plugin.py` — the plugin on a real DuckDB connection (staging lifecycle,
  atomic refresh, source identity).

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
- Every generated path stays inside the project directory: the manifest schema, model
  names and the source table must be plain identifiers (whole-string match), and
  `write_dbt_project` validates every destination — absolute paths, `..`, symlinks that
  leave the root — before creating anything (PR121-R01).
- Artifact SQL is written inside a Jinja `{% raw %}` block: dbt renders model files as
  templates, and `{{ … }}` in an SQL literal would otherwise be evaluated (PR121-R06).
  `templates.raw_sql` neutralises a literal `{% endraw %}` in the SQL.
- Engine registration and source staging are separate: the plugin registers on every dbt
  command and stages NDJSON only for build/test commands (`REFRESH_COMMANDS`), loading
  into a candidate table and swapping inside one transaction (PR121-R02).
- One source identity (`[schema.]table`) flows through the model SQL, `sources.yml`, the
  profile (`source_table`) and staging; a source that would collide with a model in the
  same schema is refused (PR121-R04).
- Clinical input is never offered to Git by default: `/data/` is in the generated
  `.gitignore` and the README tells users to keep NDJSON outside the repository
  (PR121-R03).
- The bundled extensions are unsigned: the plugin only works with
  `config_options: {allow_unsigned_extensions: true}` in the profile, and the model schema must
  equal the manifest's `view_schema` because SQLQuery bodies name `<schema>.<table>` literally.

## Traps

- dbt's `run_query` macro takes no `bindings` argument; build the SQL text from
  validated plain identifiers instead.
- `dbt.flags.get_flags().WHICH` names the running command inside a plugin; outside dbt
  it is `None` (stage) — never an exception.
- A relation name inside an SQL string or comment is not a dependency: the dependency
  scan runs on `viewdef.runner.sql_without_literals`. Quoted identifiers match
  case-sensitively, unquoted ones fold (DuckDB's rule).
- `ruff --fix` on `viewdef/runner.py` rewrites ~70 unrelated annotation lines: never run
  it on that file; the 47 pre-existing findings are not this package's.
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
python3 -m pytest fhir4ds/dbt/tests -q          # generator tests run without dbt; the plugin
                                                 # and dbt-run tests skip until fhir4ds-v2[dbt]
                                                 # is installed (CI job `dbt-pilot` installs it)
```

## v0.0.31 rules

- `build_dbt_project` raises only `DbtProjectError` for a manifest that cannot be read
  or rendered (a viewdef `ParseError` is wrapped, with its cause).
- The plugin's staging candidate is created unqualified, so it lands in the connection's
  CURRENT schema: the prefix collision guard compares `source_table`'s schema with
  `current_schema()`, not with a hardcoded `main`.
