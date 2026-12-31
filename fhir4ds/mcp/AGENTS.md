# fhir4ds/mcp — working notes

## Where things live

- `fhir4ds/mcp/__init__.py` — package marker.
- `fhir4ds/mcp/server.py` — the entire MCP surface: one file holding the FastMCP server construction (`build_server`), the stdio entry point (`main`, installed as the `fhir4ds-mcp` console entry point), all `*_tool` closures, and the per-process `state` dict (lazy DuckDB connection, single active dataset handle, session include cache, handle counter).
- `fhir4ds/mcp/tests/test_mcp_server.py` — in-process tests; the only caller of `main`. `build_server` is also exercised from `fhir4ds/operations/tests/test_capability_matrix.py` and `fhir4ds/operations/tests/test_compare_evidence.py`.

The package is a thin adapter over `fhir4ds/operations`: it registers tool closures, manages state, and converts errors to diagnostics — domain logic belongs in `fhir4ds/operations`, not here.

## Rules to keep

- Defer the FastMCP import through `_require_mcp` (`fhir4ds/mcp/server.py:18-26`); the package must work without the `mcp` extra installed. The error should name `pip install fhir4ds-v2[mcp]`.
- Never rebind `sys.stdout` in `main`: FastMCP wraps it as the JSON-RPC channel when `run_stdio_async` starts; an older swap sent protocol responses to stderr (QA-D10H-001). Engine output goes through logging/stderr only (`fhir4ds/mcp/server.py:441-448`).
- Keep dataset access routed through `_dataset`: it lazily creates the connection, applies `_check_inline_payload` (5 MB cap, `_MAX_INLINE_BYTES`), and enforces the single active handle, and refuses an all-empty spec (`fhir4ds/mcp/server.py:150-178`).
- Register tools with `_tool(mcp)`, never `mcp.tool()`: FastMCP reduces a raised
  exception to text, so the wrapper returns a `_ToolError` payload to the client as
  `{schema: 1, ok: false, diagnostics: [payload]}`.
- Unknown argument keys are a validation error (`_forbid_unknown_keys`, run at the end
  of `build_server`; every published schema carries `additionalProperties: false`).
  Adding an optional key means adding it to the tool signature.
- Preserve `_resolve_main`'s contract (`fhir4ds/mcp/server.py:130`): an empty `main`
  means the LAST library of `libraries[]`; an empty `libraries[]` is an input error,
  never "list index out of range". Preserve the include-cache merge order — explicit
  entries beat cached ones (`fhir4ds/mcp/server.py:180`, populated at
  `fhir4ds/mcp/server.py:127`).

## Traps

- Dataset handles are single-slot: only ONE active handle exists; any other raises not_found. `_dataset` returns `None` for the current handle, meaning "already loaded" (`fhir4ds/mcp/server.py:150-163`).
- `measure_roundtrip_tool` is an outlier: it does NOT route through `_maybe_cached`, returns envelopes non-uniformly (failures short-circuit with `return env.to_dict()`), and takes population codes verbatim from the caller's mapping order (`fhir4ds/mcp/server.py:374-406`).
- `measure_population_map_tool` builds its error envelope by hand (schema 1, diagnostics list) rather than calling a `to_dict` (`fhir4ds/mcp/server.py:335`).
- `load_dataset_tool` rejects a handle-only dict — loading requires a real spec (`fhir4ds/mcp/server.py:251-256`).

## Testing

Run the package tests with:

```
python3 -m pytest fhir4ds/mcp/tests -q
```

Tests drive `build_server` in-process; no subprocess or live stdio transport is needed.
Every registered tool has a `VALID_ARGUMENTS` entry and is called through
`_tool_manager.call_tool` by `test_every_registered_tool_is_callable`; a tool with no
entry fails that test (QA-D20-002: one shipped dead).

## See also

Architecture page: `docs/architecture/fhir4ds__mcp.md`.

