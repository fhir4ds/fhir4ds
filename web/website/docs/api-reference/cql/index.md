---
id: cql
title: cql
sidebar_label: cql
description: "Python API reference for the fhir4ds.cql CQL-to-SQL translator: library translation, measure evaluation and typed results."
---

# `fhir4ds.cql`

Clinical Quality Language (CQL) to SQL translator and measure evaluation engine.

## 1. At a Glance

The core components for CQL translation:

```python
from fhir4ds.cql import (
    CQLToSQLTranslator,   # The main translation engine
    FHIRDataLoader,       # Traditional data loading (ETL)
    translate_cql,         # Translate a CQL expression to SQL
    translate_library,     # Translate a CQL library
    register_udfs,         # Register clinical UDFs in DuckDB
)
```

### Distributing measures that `include` other libraries

A measure's include closure can be resolved from FHIR packages, pinned by content
hash and replayed offline, then dropped into the translator's existing seam:

```python
from fhir4ds.cql.artifacts import PackageRef, PackageLibraryLoader, resolve_closure
from fhir4ds.cql.translator import CQLToSQLTranslator

closure = resolve_closure(PackageRef("hl7.fhir.uv.cql", "2.0.0"))
translator = CQLToSQLTranslator(library_loader=PackageLibraryLoader(closure))
```

`fhir4ds package {resolve,lock,verify,readiness,build,feed}` exposes the same
surface from the CLI. See
[Distributing CQL Artifacts](/docs/user-guide/analytics/cql-artifacts/) for the
lock format, the verification verdicts, offline use and the readiness report.

---

## 2. Class Reference

### `FHIRDataLoader`
`FHIRDataLoader(con, table_name="resources", create_table=True)`

Automates the ingestion of FHIR resources into a SQL-native schema. While Zero-ETL is preferred for high performance, the loader is useful for small datasets or specialized preprocessing.

#### Methods
- **`load_file(path)`**: Load a single JSON file (Resource or Bundle).
- **`load_directory(path)`**: Recursively load all JSON/NDJSON files in a directory.
- **`load_ndjson(path)`**: Efficiently stream an NDJSON file into DuckDB.
- **`load_resource(resource_dict)`**: Insert a single FHIR resource dictionary.
- **`load_valuesets(valuesets)`**: Load expanded terminology for membership checks.

---

### `CQLToSQLTranslator`
`CQLToSQLTranslator(connection=None, audit_mode=False)`

The primary engine for converting clinical logic into vectorized database queries.

| Parameter | Type | Description |
|-----------|------|-------------|
| `connection` | `duckdb.DuckDBPyConnection` | (Optional) DuckDB connection for direct execution. |
| `audit_mode` | `bool` | (Optional) If True, emit audit structs wrapping boolean results. |

#### Methods

- **`translate_library_to_population_sql(library, output_columns=None, parameters=None, patient_ids=None) -> str`**: Converts a parsed CQL library into a single, multi-level DuckDB SQL statement.
- **`translate_library(library) -> dict`**: Translates all definitions in a CQL library. Returns a dict of definition names to SQL expressions.

---

### Module-level functions

| Name | Purpose |
|------|---------|
| `evaluate_measure(library_path, conn, output_columns=None, parameters=None, patient_ids=None, verbose=False, include_paths=None, audit_mode='none', terminology_endpoint=None, closure_loaded=False, strict_profiles=True, cql_version='2.0', evaluation_timestamp=None, evaluation_offset_minutes=None, *, membership_columns=None)` | The `fhir4ds.cql` entry point: translate a library and evaluate it against the `resources` table of `conn`. `fhir4ds.evaluate_measure` (the root function) is the façade most callers want. |
| `parse_cql(cql_text)` | Parse CQL text into a library AST; a syntax error raises a parse error with its line and column. |
| `translate_library_to_sql(library, final_definition=None, connection=None, strict_profiles=True, cql_version='2.0', evaluation_timestamp=None, evaluation_offset_minutes=None) -> str` | Translate a parsed library into one complete SQL statement with a CTE per definition. |
| `load_resources_from_ndjson(conn, ndjson_path, table_name='resources') -> int` | Load one NDJSON file of FHIR resources; returns the row count. |
| `load_resources_from_directory(conn, directory, recursive=True, table_name='resources') -> int` | Load every NDJSON file under a directory; returns the row count. |
| `ExpandLimitError` (`fhir4ds.cql.duckdb.udf.interval`) | Raised by the Python engine when an `expand` would produce more than `EXPAND_MAX_POINTS` (10,000) points; the native engine raises the matching DuckDB `Invalid Input Error`. The result is refused, never truncated. |

## 3. Translation Internals

### The Pipeline
1.  **Parse**: Source CQL → ANTLR AST.
2.  **Resolve**: Context, Library, and Terminology resolution.
3.  **Generate**: AST Node → DuckDB SQL fragment.
4.  **Optimize**: Final SQL formatting and query plan hint injection.

### Audit Mode
Enable per-expression evidence capture by setting the audit flag in the translator context:

```python
translator.context.set_audit_mode(True)
sql = translator.translate_library_to_population_sql(lib)
```

---

## 4. SQL Primitive Reference

The following clinical primitives are registered in DuckDB via `fhir4ds.register()`:

- **Dates**: `AgeInYears()`, `AgeInMonths()`, `AgeInDays()`.
- **Intervals**: `intervalContains()`, `intervalOverlaps()`, `intervalStart()`.
- **Terminology**: `in_valueset()`.

---

## 5. Compliance & Profiles

| Standard | Support |
|----------|---------|
| **CQL Grammar** | 2,226 / 2,226 conformance cells (100%; 4 cells excluded pending upstream fixture corrections) |
| **QI-Core** | v4.1.1 and v6.0.0 (2025) |
| **US Core** | v3.1.1 through v7.0.0 |
| **FHIR Version** | R4 (4.0.1) |
