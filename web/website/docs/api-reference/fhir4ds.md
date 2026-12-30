---
id: fhir4ds
title: fhir4ds API Reference
sidebar_label: fhir4ds
slug: /api-reference/fhir4ds
description: "Unified entry point for the FHIR4DS toolkit: connect, register UDFs, load FHIR data and dispatch to CQL, FHIRPath, ViewDefinition and DQM."
---

# fhir4ds

The `fhir4ds` package is the unified entry point for the toolkit. It orchestrates sub-packages to provide a seamless high-level API for FHIR data science.

```mermaid
graph TD
    fhir4ds[fhir4ds] --> fhirpath[fhirpath]
    fhir4ds --> cql[cql]
    fhir4ds --> viewdef[viewdef]
    fhir4ds --> sqlquery[sqlquery]
    fhir4ds --> dqm[dqm]
    fhir4ds --> sources[sources]
    
    classDef default fill:#1e293b,stroke:#38bdf8,color:#cbd5e1,stroke-width:1px
    classDef primary fill:#38bdf8,stroke:#0ea5e9,color:#0f172a,stroke-width:2px
    
    class fhir4ds primary
    linkStyle default stroke:#fff,stroke-width:1px
```

## 1. At a Glance

The most common entry points are exposed directly at the package root:

```python
from fhir4ds import (
    create_connection,    # Get a pre-configured connection
    attach,               # Register a Zero-ETL data source
    detach,               # Unregister a data source
    evaluate_measure,     # End-to-end quality measure evaluation
    generate_view_sql,    # ViewDefinition → SQL
)
```

---

## 2. Function Reference

### `create_connection`
`create_connection(database=":memory:", *, allow_unsigned_extensions=True, register_udfs=True, valueset_cache=None, source=None, **kwargs) -> duckdb.DuckDBPyConnection`

The recommended way to start. Returns a DuckDB connection with all FHIRPath and CQL extensions pre-registered.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `database` | `str` | `":memory:"` | Path to the DuckDB file. |
| `allow_unsigned_extensions` | `bool` | `True` | Allow loading unsigned (dev-build) DuckDB extensions. |
| `register_udfs` | `bool` | `True` | Automatically register all UDFs on the connection. |
| `source` | `SourceAdapter` | `None` | A data source to attach during initialization. |
| `valueset_cache` | `dict` | `None` | Pre-expanded terminology map for `in_valueset`. Values may be sets of `(system, code)` tuples or sets of bare code strings. |
| `**kwargs` | `Any` | - | Additional DuckDB configuration options, merged into the `config=` argument of `duckdb.connect()` (e.g. `threads=4`, `memory_limit='8GB'`). |

---

### `attach`
`attach(con, adapter: SourceAdapter) -> None`

Registers a `SourceAdapter` against an active connection. This creates the virtual `resources` view required for clinical logic.

| Parameter | Type | Description |
|-----------|------|-------------|
| `con` | `duckdb.DuckDBPyConnection` | An active connection. |
| `adapter` | `SourceAdapter` | The adapter instance (e.g. `FileSystemSource`). |

---

### `detach`
`detach(con, adapter: SourceAdapter) -> None`

Unregisters a `SourceAdapter`, dropping the `resources` view and releasing any external connections held by the adapter.

| Parameter | Type | Description |
|-----------|------|-------------|
| `con` | `duckdb.DuckDBPyConnection` | An active connection. |
| `adapter` | `SourceAdapter` | The adapter to unregister. |

---

```python
import fhir4ds
con = fhir4ds.create_connection()
```

---

### `register`
`register(con, *, valueset_cache=None) -> dict`

Prepares an existing DuckDB connection for FHIR4DS tasks. It loads the
bundled C++ extensions (CQL and FHIRPath) for the DuckDB version in use.
Only the exact release of a bundled slot matches (`1.5.6`, `2.0.1`); any
other version raises `RuntimeError` naming the supported versions, unless
`FHIR4DS_ALLOW_PYTHON_FALLBACK=1` is set, in which case the Python UDFs are
registered and a warning is logged. The call is idempotent.

| Parameter | Type | Description |
|-----------|------|-------------|
| `con` | `duckdb.DuckDBPyConnection` | The connection to prepare. |
| `valueset_cache` | `dict` | (Optional) Pre-expanded terminology map (sets of `(system, code)` tuples or bare code strings). |

**Returns**: `{'fhirpath_cpp': bool, 'cql_cpp': bool}` — which C++ extensions are active on the connection.

---

### `register_fhirpath`
`register_fhirpath(con) -> bool`

Registers the FHIRPath UDFs only (C++ when the bundled slot matches, else the same error or override as `register`). On DuckDB 2.x it also applies the planner tuning fhir4ds expects; on 1.5.x that is a no-op.

---

### `register_cql`
`register_cql(con, *, valueset_cache=None) -> bool`

Registers the CQL UDFs and macros, FHIRPath first. Returns `True` when the CQL C++ extension is active.

---

### `set_evaluation_request`
`set_evaluation_request(connection, timestamp=None, *, offset_minutes=None) -> EvaluationRequest`

Fixes the evaluation request for one evaluation: the offset that offset-less DateTime values and `Now()` assume (`offset_minutes`; `0` is UTC, the default on every host), and optionally a fixed timezone-aware `timestamp` that makes `Now()`, `Today()` and `TimeOfDay()` repeatable. Call it before the translator is built; `evaluate_measure` accepts the same two values as `evaluation_offset_minutes=` and `evaluation_timestamp=`.

```python
from datetime import datetime, timezone
fhir4ds.set_evaluation_request(con, offset_minutes=-360)   # America/Chicago, fixed offset
fhir4ds.set_evaluation_request(con, datetime(2025, 6, 1, tzinfo=timezone.utc))  # repeatable run
```

---

### `evaluate_measure`
`evaluate_measure(library_path, conn, *, output_columns=None, parameters=None, audit_mode='none', terminology_endpoint=None, closure_loaded=False, evaluation_timestamp=None, evaluation_offset_minutes=None, **kwargs) -> pandas.DataFrame`

The primary API for quality measure evaluation. Translates CQL to SQL and executes it in one step. Returns a `pandas.DataFrame` with one row per patient and one column per requested definition.

| Parameter | Type | Description |
|-----------|------|-------------|
| `library_path` | `str` | Path to the CQL library file. |
| `conn` | `duckdb.DuckDBPyConnection` | The database connection (UDFs must be registered, e.g. via `fhir4ds.register(con)` or `fhir4ds.create_connection()`). |
| `output_columns` | `dict` | (Optional) Mapping of SQL column names to CQL definition names. |
| `parameters` | `dict` | (Optional) Key-value pairs for CQL parameters (e.g. Measurement Period). |
| `audit_mode` | `str` | `'none'` (default), `'population'`, or `'full'` — controls population evidence collection. |
| `terminology_endpoint` | `TerminologyEndpoint` | (Optional) terminology server for ValueSet expansion. |
| `closure_loaded` | `bool` | Whether the terminology closure table has already been loaded. |
| `evaluation_timestamp` | `datetime` | (Optional) timezone-aware instant for `Now()`/`Today()`; makes the run repeatable. A naive datetime raises `ValueError`. |
| `evaluation_offset_minutes` | `int` | (Optional) offset for offset-less DateTimes and `Now()`; `0` is UTC. |

Boolean `True`/`False` is rejected for Integer and Decimal parameters (`TypeError`); a `decimal.Decimal` is accepted for a Decimal parameter.

```python
result = fhir4ds.evaluate_measure(
    "CMS165.cql", 
    con, 
    parameters={"Measurement Period": ("2025-01-01", "2025-12-31")}
)
df = result  # a pandas.DataFrame
```

---

### `generate_view_sql`
`generate_view_sql(view_definition_or_json, *, source_table="resources") -> str`

Generates optimized DuckDB SQL from a declarative SQL-on-FHIR v2 ViewDefinition.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `view_definition_or_json` | `ViewDefinition | dict | str` | - | The ViewDefinition: the parsed object, its JSON form as a dict, or a JSON string. |
| `source_table` | `str | None` | `"resources"` | Source table name, matching the `FHIRDataLoader` schema (the generated SQL adds a `resource_type` filter). `None` uses per-type pluralized tables instead (e.g. `patients`). |

```python
sql = fhir4ds.generate_view_sql(my_view_json)
df = con.execute(sql).df()
```

---

### `parse_view_definition`
`parse_view_definition(json_or_dict) -> ViewDefinition`

Parses a SQL-on-FHIR v2 ViewDefinition from a JSON string or a dict into the `ViewDefinition` dataclass.

---

### `run_sql`
`run_sql(con, artifact, *, parameters=None, resolver=None, source_table='resources', lint=True) -> list[tuple] | dict[str, str]`

Runs any SQL-on-FHIR artifact against a connection: a `SQLQuery`/`SQLView` Library (instance, dict, JSON string or JSON path), an exported Library or ViewDefinition Bundle (dependency resolution and cycle detection included), a ViewDefinition, or a composition manifest such as the OMOP mapping. Returns the rows for a Library or ViewDefinition, or a table → view-name map for a manifest composition. See the [SQL-on-FHIR reference](/docs/api-reference/sqlquery/) for the routing table.

---

### `handle_cql_operation`
`handle_cql_operation(body, config=None) -> tuple[int, dict]`

Handles a FHIR `$cql` operation request and returns `(status_code, response_body)`; the HTTP server and the tests share this function. A body that is not an object answers `400` with an OperationOutcome.

---

### `create_cql_http_server`
`create_cql_http_server(config=None) -> CQLHTTPServer`

Creates the local `$cql` facade server (`fhir4ds cql-server`). `CQLServerConfig(host='127.0.0.1', port=8080, base_path='/fhir', use_cpp_extensions=True, debug=False, ...)` configures it.

---

### `FHIRDataLoader`
`FHIRDataLoader(con, table_name='resources', create_table=True, auto_coder=None, notes_pipeline=None) -> FHIRDataLoader`

Loads FHIR resources into a table; `load_resources` replaces versions in one transaction and validates `Bundle.type` in every ingestion mode. See [Data Sources](/docs/user-guide/data-sources/).

---

### `sources`

`fhir4ds.sources` exports the `SourceAdapter` protocol (runtime-checkable: any object with `register()` and `unregister()` is accepted by `attach`) and the adapters `FileSystemSource`, `CloudCredentials`, `PostgresSource`, `HapiPostgresSource`, `MongoFhirServerSource`, `ExistingTableSource`, `CSVSource`, `BCDASource`.

---

## 3. Sub-Package Access

Advanced users can access the underlying specialized modules directly:

- **`fhir4ds.fhirpath`**: Low-level expression evaluation.
- **`fhir4ds.cql`**: Advanced translator and ELM handling.
- **`fhir4ds.viewdef`**: ViewDefinition parser and AST access.
- **`fhir4ds.sqlquery`**: `SQLQuery`/`SQLView` Libraries and composition manifests.
- **`fhir4ds.dqm`**: Detailed audit evidence orchestration.
- **`fhir4ds.sources`**: Zero-ETL source adapters.
- **`fhir4ds.workload`**: Workload contract, assessment, baseline and replay ([reference](/docs/api-reference/workload/)).
- **`fhir4ds.enrichment`**: Terminology enrichment through medterm4ds ([reference](/docs/api-reference/enrichment/)).
- **`fhir4ds.profile`**: Workload profiler ([reference](/docs/api-reference/profile/)).
- **`fhir4ds.testgen`**: Decision coverage and candidate fixtures ([reference](/docs/api-reference/testgen/)).
- **`fhir4ds.dbt`**: dbt pipeline (opt-in pilot; [reference](/docs/api-reference/dbt/)).
- **`fhir4ds.claims`**: Claims-to-FHIR conversion ([reference](/docs/api-reference/claims/)).
- **`fhir4ds.devserver`**: The `fhir4ds dev` server ([reference](/docs/api-reference/devserver/)).
- **`fhir4ds.mcp`**: The stdio MCP server ([reference](/docs/api-reference/mcp/)).
