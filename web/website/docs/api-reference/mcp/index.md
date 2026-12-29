---
id: mcp-api
title: mcp
sidebar_label: mcp
description: "API reference for fhir4ds.mcp: the stdio MCP server that exposes the operations layer as sixteen tools."
---

# `fhir4ds.mcp`

`fhir4ds.mcp.server` exposes the operations layer as sixteen MCP tools over
stdio. Install with `pip install fhir4ds-v2[mcp]` and run the `fhir4ds-mcp`
entry point; `build_server()` constructs the FastMCP server for in-process
use and `main()` runs it. One DuckDB connection per process; one **active**
dataset, referenced by a handle. Client configuration and the tool table are
on the [MCP Server page](/docs/user-guide/interfaces/mcp/).

```python
from fhir4ds.mcp.server import build_server
server = build_server()
```

## Tools and their arguments

Every tool returns the `.to_dict()` of the corresponding operations result.
`libraries` is a list of library objects (name, CQL text); the last one is the
main library unless `main` names another, which must be in the list.
`dataset` is either a dataset spec (inline `resources`, `ndjson_paths`,
`bundle_paths`, `valuesets`) or `{"handle": "..."}` for the already-loaded one.

| Tool | Arguments | Maps to |
|------|-----------|---------|
| `parse_cql_tool` | `cql_text: str` | `parse_cql` |
| `translate_cql_tool` | `libraries: list[dict], main: str = ""` | `translate_cql` |
| `evaluate_library_tool` | `libraries, dataset=None, main="", parameters=None, output_columns=None, emit_sql=False` | `evaluate_library` |
| `run_tests_tool` | `libraries, dataset=None, cases=None, main="", parameters=None, output_columns=None` | `run_tests` |
| `fhirpath_eval_tool` | `expression: str, resource: dict` | `fhirpath_eval` |
| `load_dataset_tool` | `dataset: dict` | `load_dataset` |
| `explain_patient_tool` | `libraries, patient_id: str, dataset=None, main="", parameters=None, output_columns=None` | `explain_patient` |
| `compare_evidence_tool` | `baseline: dict, current: dict, output_columns=None` | `compare_evidence` |
| `measure_from_definitions_tool` | `libraries, main="", mapping=None, measure_name=None, group_id=None` | `measure_from_definitions` |
| `measure_population_map_tool` | `measure: dict` | `measure_population_map` |
| `measure_report_from_rows_tool` | `measure: dict, rows: list[dict], columns: list[str], period_start=None, period_end=None` | `measure_report_from_rows` |
| `rows_from_measure_reports_tool` | `reports: dict \| list, population_codes=None` | `rows_from_measure_reports` |
| `measure_roundtrip_tool` | `libraries, mapping: list[dict], dataset=None, main=""` | composed |
| `validate_resource_tool` | `resource: dict` | `validate_resource` |
| `resource_schema_tool` | `resource_type: str` | `resource_schema` |
| `resource_schema_tree_tool` | `resource_type: str` | `resource_schema_tree` |

## Result and error shape

- Each tool returns **its own capability's envelope**, as the CLI does on the
  same input: every result carries `schema` and `ok`; `parse_cql_tool` adds
  `library_name`, `declarations`, `definition_names`, `parameter_names` and
  `diagnostics`; `translate_cql_tool` adds `sql`, `definitions` and
  `column_types`; the evaluating tools add `rows`/`columns` (or reports),
  `diagnostics` and timings. There is no single envelope with `passed` and
  `diagnostics` on every tool.
- A failure inside a tool (a diagnostic the server raised itself, an unknown
  dataset handle, a missing main library, a payload over the 5 MB inline cap)
  reaches the client as an MCP tool error carrying the message text; the
  structured `code` (`not_found`, `input_error`) is not transmitted.
- A wrong-typed argument is refused by the server library before the tool
  runs (a validation error naming the argument).
- stdout carries only the JSON-RPC channel; the server logs to stderr.
