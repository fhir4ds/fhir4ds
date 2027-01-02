---
id: sqlquery
title: sqlquery
sidebar_label: sqlquery
description: "API reference for the SQL-on-FHIR v2 analytics layer: SQLQuery and SQLView Library resources, parameter binding and materialization."
---

# `fhir4ds.sqlquery`

The SQL-on-FHIR v2 **Analytics Layer**: FHIR `Library` resources that
conform to the [SQLQuery](https://build.fhir.org/ig/HL7/sql-on-fhir/StructureDefinition-SQLQuery.html)
and [SQLView](https://build.fhir.org/ig/HL7/sql-on-fhir/StructureDefinition-SQLView.html)
profiles. A SQLQuery carries typed, FHIR-declared parameters plus SQL
content, so reusable analytics queries can travel as FHIR resources —
stored in repositories, referenced by canonical URL, and executed
anywhere the FHIR4DS engine runs.

## 1. At a Glance

```python
from fhir4ds.sqlquery import (
    parse_library,      # Library dict/JSON -> SQLQuery or SQLView
    parse_sqlquery,     # Strict parse against the SQLQuery profile
    parse_sqlview,      # Strict parse against the SQLView profile
    SQLQueryRunner,     # Execute against a DuckDB connection
)
```

A SQLQuery is a FHIR `Library` whose `content` entry holds SQL (base64
`data`, `contentType` `application/sql`). Queries may declare
`parameter`s — referenced in the SQL as `$name` — and reference other
queries or ViewDefinitions through `relatedArtifact` canonical URLs. Each
`depends-on` label becomes a virtual table in the SQL: the runner
resolves the dependency graph, materializes each dependency as a view,
and executes the query against them.

A **SQLView** is the parameter-free variant (`parameter 0..0`) — a
reusable named query that other queries can depend on.

## 2. Function Reference

### `parse_library`
`parse_library(input_) -> SQLQuery | SQLView`

Parse a Library dict or JSON string into its profiled form. The profile
is detected from `meta.profile`; a Library that declares neither the
SQLQuery nor the SQLView canonical profile is rejected with a typed
`SQLQueryParseError` (it does not silently fall back).

| Parameter | Type | Description |
|-----------|------|-------------|
| `input_` | `dict \| str` | A Library object or its JSON text. |

### `parse_sqlquery`
`parse_sqlquery(input_) -> SQLQuery`

Strict parse against the SQLQuery profile — validates the canonical,
required fields (`status` against the PublicationStatus value set,
`type`, content dialect), and parameter declarations (`parameter.type`
is any **FHIR type** per the FHIRTypes binding across resources and data
types; a type this runtime cannot bind is refused at bind time with a
`SQLQueryTypeError` naming it).

### `parse_sqlview`
`parse_sqlview(input_) -> SQLView`

Strict parse against the SQLView profile; rejects any `parameter`
declaration.

---

### `run_sql`
`run_sql(con, artifact, *, parameters=None, resolver=None, source_table='resources', lint=True)`
Plans and executes one artifact in one call: an `SQLQuery`, `SQLView`,
`ViewDefinition`, a dict or a path to one. Returns the result rows, or the
plan dict when `artifact` is an `SQLView`. A `:name` placeholder in the SQL
body is matched to the declared parameters case-insensitively and rewritten to
the declared spelling (`runner._rewrite_named_placeholders`), the way DuckDB
itself binds named parameters.

### `lint_sql_body`
`lint_sql_body(sql) -> list[LintWarning]`: statically checks a SQL body for
common non-DuckDB dialect syntax. Advisory only; empty when the body looks
like valid DuckDB SQL.

### `validate_sql_library`
`validate_sql_library(library, *, strict=True) -> list[str]`: validates a
parsed `SQLQuery` or `SQLView` against its profile and returns the problems.

A multi-view plan registers every `relatedArtifact` name before it generates
any SQL, so a view may join a target declared later in the same library and
both declaration orders answer identical rows (`runner.plan_sqlquery`).

## 3. Class Reference

### `SQLQueryRunner`
`SQLQueryRunner(connection, resolver, *, source_table="resources")`

Executes SQLQuery / SQLView resources against a DuckDB connection. Each
dependency is materialized with `CREATE OR REPLACE VIEW`, so re-running
the same query is idempotent.

| Parameter | Type | Description |
|-----------|------|-------------|
| `connection` | `duckdb.DuckDBPyConnection` | Caller-supplied connection. |
| `resolver` | `DependencyResolver` | Callable mapping a canonical URL to the referenced resource — a parsed ViewDefinition/SQLQuery/SQLView, a ViewDefinition dict, or a Library dict. May raise to signal "not found". |
| `source_table` | `str` | The physical table that ViewDefinition dependencies read from (default `"resources"`). |

#### Methods

- **`execute(library, parameters=None) -> list[tuple]`**: Execute a
  parsed SQLQuery/SQLView (or a Library dict). `parameters` is a name →
  value dict, coerced to the declared FHIR types; required parameters
  must be present. Raises typed errors for unresolvable
  `relatedArtifact` (`SQLQueryMaterializationError`), dependency cycles
  (`SQLQueryCycleError`), parameter type mismatches or missing
  parameters (`SQLQueryTypeError`), and unsupported content dialects
  (`UnsupportedDialectError`).

- **`plan(library) -> SQLQueryPlan`**: Resolve the query to SQL text
  **without executing it and without touching the connection**. The plan's
  `ddl` is the list of `CREATE OR REPLACE VIEW` statements in dependency
  order, one per view (each `relatedArtifact` label, plus the views a
  `SQLView` dependency declares); `sql` is the query's own body.
  Apply `ddl` on another engine (DuckDB-WASM in a browser, for example),
  then run `sql` there. Raises the same typed errors as `execute`.

Labels must be unique across the WHOLE plan: a repeated `relatedArtifact`
`label` is rejected with `SQLQueryValidationError` naming the label and
both indexes, and so is a label two different Libraries in one dependency
graph claim for different resources (the error names both Libraries, both
canonicals and the remedy). Each label is the table name the SQL references,
so two entries sharing one would silently replace each other's view. A
nested SQLView may reuse an outer label only when it names the SAME
canonical — the two entries then describe one view, and materialising it
twice is idempotent.

The comparison is case-insensitive, the way SQL resolves an identifier:
`Pats` and `pats` are one table, so they may not both be used. Parameter
names follow the same rule (they are named-parameter tokens, and the engine
folds those too), and a declared parameter the SQL body never names is
rejected rather than bound and then refused by the engine.

---

## Planning without a connection

Two module-level functions plan a Library when no DuckDB connection is
available at all — the resolver is a plain mapping from canonical URL to
the dependency (a parsed ViewDefinition / SQLQuery / SQLView, a
ViewDefinition dict, or a Library dict):

```python
from fhir4ds.sqlquery import plan_sqlquery, plan_sqlquery_parts

whole = plan_sqlquery(library, dependencies, source_table="resources")
part  = plan_sqlquery_parts(library, dependencies, parts=[1, "query"])
```

| Function | Returns |
|----------|---------|
| `plan_sqlquery(library, dependencies, *, source_table="resources")` | `{"ddl": [...], "sql": "...", "lint": [...], "views": [...]}`. Each entry of `views` is `{label, resource, sql, create_sql, drop_sql, columns_sql}`. |
| `plan_sqlquery_parts(library, dependencies, *, parts, source_table="resources")` | `{"views": [...], "sql"?, "lint"?}` — only the requested parts. `parts` holds top-level `relatedArtifact` indexes (`0..n-1`) and/or the string `"query"`; each view also carries `root_index`. `sql` and `lint` are present only when `"query"` was requested. |

`plan_sqlquery_parts` is for a caller that caches generated SQL: ask only
for the entries whose input changed. The concatenation of
`parts=[0, 1, ..., n-1]` equals `plan_sqlquery(...)["views"]`. It never
returns a partial result — the first failing part raises the same typed
error as the full call (`SQLQueryValidationError`, `SQLQueryMaterializationError`,
`SQLQueryCycleError`, `UnsupportedDialectError`) — and keeps no state
between calls. Both functions reject a Library that declares parameters:
binding them needs a connection, so use `SQLQueryRunner.execute` for those.
`lint` is advisory and never raises.

---

## 4. Example

```python
import base64
import fhir4ds
from fhir4ds.sqlquery import parse_sqlquery, SQLQueryRunner, SQLQUERY_PROFILE_CANONICAL

def b64(text):
    return base64.b64encode(text.encode()).decode()

vd_canonical = "https://example.org/ViewDefinition/PatientIds"
vd_dict = {
    # SQL-on-FHIR v2 typed resourceType (no "name" on the root select).
    "url": vd_canonical,
    "resource": "Patient",
    "select": [{"column": [{"path": "id", "name": "id", "type": "id"}]}],
}

query = {
    "resourceType": "Library",
    "url": "https://example.org/SQL/Seniors",
    "meta": {"profile": [SQLQUERY_PROFILE_CANONICAL]},
    "status": "active",
    "type": {"coding": [{"code": "sql-query"}]},
    # The label "pt" becomes a virtual table, resolved via the canonical.
    "relatedArtifact": [
        {"type": "depends-on", "label": "pt", "resource": vd_canonical},
    ],
    "parameter": [{"name": "min_year", "type": "integer", "use": "in"}],
    "content": [{
        "contentType": "application/sql",
        "data": b64("SELECT id FROM pt WHERE id LIKE $min_year || '%'"),
    }],
}

con = fhir4ds.create_connection()
runner = SQLQueryRunner(
    connection=con,
    resolver=lambda canonical: vd_dict if canonical == vd_canonical else None,
)
rows = runner.execute(parse_sqlquery(query), parameters={"min_year": 1970})
```
