---
id: mcp
title: MCP Server
sidebar_label: MCP Server
description: "Run the fhir4ds MCP stdio server so Claude and other MCP clients can call FHIR4DS capabilities as typed tools."
---

# MCP Server (`fhir4ds-mcp`)

fhir4ds ships an [Model Context Protocol](https://modelcontextprotocol.io)
stdio server exposing the [operations layer](/docs/user-guide/interfaces/operations/) as MCP tools, so
any MCP client — Claude Desktop, opencode, Cursor — gets a closed
draft → evaluate → fix loop for CQL authoring.

## Install

The server is an optional extra (`mcp`); the core install adds no dependency for it:

```bash
pip install fhir4ds-v2[mcp]
fhir4ds-mcp   # stdio server; the MCP client manages the process
```

## Tools

| Tool | Maps to | Purpose |
|------|---------|---------|
| `parse_cql_tool` | `parse_cql` | Parse/validate CQL text; declaration metadata |
| `translate_cql_tool` | `translate_cql` | Emit generated SQL |
| `evaluate_library_tool` | `evaluate_library` | Evaluate populations (rows + summary) |
| `run_tests_tool` | `run_tests` | Run declarative cases; verify envelope |
| `fhirpath_eval_tool` | `fhirpath_eval` | Evaluate a FHIRPath expression on one resource |
| `load_dataset_tool` | `load_dataset` | Load a dataset; returns a handle + counts |
| `explain_patient_tool` | `explain_patient` | Per-patient audit evidence drill-in |
| `compare_evidence_tool` | `compare_evidence` | Baseline vs current evidence delta |
| `measure_from_definitions_tool` | `measure_from_definitions` | Build a Measure from CQL definitions |
| `measure_population_map_tool` | `measure_population_map` | Measure population criteria map |
| `measure_report_from_rows_tool` | `measure_report_from_rows` | Rows → per-patient MeasureReports |
| `rows_from_measure_reports_tool` | `rows_from_measure_reports` | MeasureReports → rows (inverse) |
| `measure_roundtrip_tool` | (composed) | Build→evaluate→report→invert roundtrip |
| `validate_resource_tool` | `validate_resource` | Validate one FHIR resource (loader invariants) |
| `resource_schema_tool` | `resource_schema` | Column/schema info for a resource type |
| `resource_schema_tree_tool` | `resource_schema_tree` | Recursive schema tree for a resource type |

Each tool returns its own capability's result as JSON, the same shape the
[CLI](/docs/user-guide/interfaces/cli/) prints on the same input: every result
carries `schema: 1` and `ok`; parse results add `declarations` and
`diagnostics`, a translation adds the `sql`, an evaluation adds `rows`,
`columns` and `diagnostics`. The full argument list of every tool is in the
[MCP API reference](/docs/api-reference/mcp/).

## Datasets

`load_dataset_tool` takes one `dataset` object: inline `resources` (capped at
5 MB — use `ndjson_paths`/`bundle_paths` files for larger data) or file
paths, plus value sets. It loads the data on the server's one connection and
returns a `handle` (`ds-1`, `ds-2`, …) with counts. One server process hosts
one **active** dataset: loading a new dataset replaces it. Later calls pass
`{"handle": "ds-1"}` to reuse the loaded data; a handle that is not the
active one is an error naming the active handle.

## Errors

A failure inside a tool reaches the MCP client as a tool error carrying the
message text (an unknown handle, a `main` library not in `libraries`, a
payload over the 5 MB inline cap, an invalid test-case file). The structured
diagnostic `code` behind it is not transmitted to the client. A wrong-typed
argument is refused by the MCP library's validation before the tool runs.

Libraries sent once in a session are cached, so subsequent calls can be
shorter — includes also resolve automatically from the bundled standard
libraries (`FHIRHelpers`, `QICoreCommon`, `Status`) without sending them.

## Client configuration

### Claude Desktop

```json
{
  "mcpServers": {
    "fhir4ds": {
      "command": "fhir4ds-mcp"
    }
  }
}
```

### opencode

```json
{
  "mcp": {
    "fhir4ds": {
      "type": "local",
      "command": ["fhir4ds-mcp"]
    }
  }
}
```

### Cursor

```json
{
  "mcpServers": {
    "fhir4ds": {
      "command": "fhir4ds-mcp"
    }
  }
}
```

The server runs locally with the same trust model as the CLI (local files,
local DuckDB); it is not a multi-tenant service.
