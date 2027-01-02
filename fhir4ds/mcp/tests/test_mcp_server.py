"""MCP server tool tests via in-process tool-manager calls (U6)."""

from __future__ import annotations

import asyncio
import contextlib
import io

import pytest

pytest.importorskip("mcp")

from fhir4ds.mcp.server import build_server
from fhir4ds.operations.tests.fixtures import (
    MATRIX_CASES,
    MATRIX_LIBRARY,
    MATRIX_OUTPUT_COLUMNS,
    MATRIX_RESOURCES,
)


def _call(server, tool, **arguments):
    async def run():
        return await server._tool_manager.call_tool(tool, arguments=arguments)

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        return asyncio.run(run())


@pytest.fixture()
def server():
    return build_server()


def test_parse_tool(server):
    r = _call(server, "parse_cql_tool", cql_text=MATRIX_LIBRARY)
    assert r["ok"] and r["library_name"] == "MatrixSimple"


def test_translate_tool_uses_bundled_fhirhelpers(server):
    r = _call(
        server, "translate_cql_tool",
        libraries=[{"name": "MatrixSimple", "text": MATRIX_LIBRARY}],
    )
    assert r["ok"] and r["sql"].upper().startswith("WITH")


def test_run_tests_tool_envelope(server):
    r = _call(
        server, "run_tests_tool",
        libraries=[{"name": "MatrixSimple", "text": MATRIX_LIBRARY}],
        dataset={"resources": MATRIX_RESOURCES},
        cases=MATRIX_CASES,
        output_columns=MATRIX_OUTPUT_COLUMNS,
    )
    assert r["schema"] == 1 and r["ok"] is True and r["passed"] is False
    assert r["tests"]["failures"][0]["patient"] == "pt-9"


def test_include_cache_session_continuity(server):
    """Libraries sent once are referenceable by name later (adapter cache)."""
    _call(server, "translate_cql_tool",
          libraries=[{"name": "MatrixSimple", "text": MATRIX_LIBRARY}])
    main_only = [{"name": "MatrixSimple2",
                  "text": MATRIX_LIBRARY.replace("MatrixSimple", "MatrixSimple2")}]
    r = _call(server, "translate_cql_tool", libraries=main_only, main="MatrixSimple2")
    assert r["ok"]  # FHIRHelpers still resolvable (bundled tier, not cache)


def test_missing_main_library_is_not_found(server):
    r = _call(server, "translate_cql_tool",
              libraries=[{"name": "A", "text": "library A"}], main="B")
    assert r["ok"] is False and r["diagnostics"][0]["code"] == "not_found"
    assert "main library" in r["diagnostics"][0]["message"]


def test_unknown_dataset_handle_is_not_found(server):
    r = _call(server, "evaluate_library_tool",
              libraries=[{"name": "MatrixSimple", "text": MATRIX_LIBRARY}],
              dataset={"handle": "ds-nope"})
    assert r["ok"] is False and r["diagnostics"][0]["code"] == "not_found"
    assert "ds-nope" in r["diagnostics"][0]["message"]


def test_load_dataset_then_handle_reference(server):
    r = _call(server, "load_dataset_tool", dataset={"resources": MATRIX_RESOURCES})
    assert r["ok"] and r["resource_counts"] == {"Patient": 3}
    handle = r["handle"]
    r2 = _call(
        server, "run_tests_tool",
        libraries=[{"name": "MatrixSimple", "text": MATRIX_LIBRARY}],
        dataset={"handle": handle},
        cases={"schema": 1, "cases": [
            {"patient": "pt-1", "population": "Initial Population", "expect": True}]},
    )
    assert r2["passed"] is True


def test_fhirpath_tool(server):
    r = _call(server, "fhirpath_eval_tool",
              expression="name.given", resource=MATRIX_RESOURCES[0])
    assert r["ok"] and r["results"] == ["Alice"]


def test_explain_tool(server):
    r = _call(
        server, "explain_patient_tool",
        libraries=[{"name": "MatrixSimple", "text": MATRIX_LIBRARY}],
        dataset={"resources": MATRIX_RESOURCES},
        patient_id="pt-1",
        output_columns=MATRIX_OUTPUT_COLUMNS,
    )
    assert r["ok"] and r["populations"]["IPP"] is True


def test_oversized_inline_payload_rejected(server, monkeypatch):
    import fhir4ds.mcp.server as srv

    monkeypatch.setattr(srv, "_MAX_INLINE_BYTES", 100)
    big = [{"resourceType": "Patient", "id": f"p{i}", "notes": "x" * 200}
           for i in range(2)]
    r = _call(server, "load_dataset_tool", dataset={"resources": big})
    assert r["ok"] is False and r["diagnostics"][0]["code"] == "input_error"
    assert "NDJSON" in r["diagnostics"][0]["message"] and "exceeds" in r["diagnostics"][0]["message"]


# --- every tool callable through the dispatch path (QA-D20-002) ---

_LIB = {"name": "MatrixSimple", "text": MATRIX_LIBRARY}
# Valid arguments for EVERY registered tool. A tool missing here fails the
# test below: measure_from_definitions_tool shipped dead (TypeError on every
# call) because no test called it.
VALID_ARGUMENTS: dict[str, dict] = {
    "parse_cql_tool": {"cql_text": MATRIX_LIBRARY},
    "translate_cql_tool": {"libraries": [_LIB]},
    "evaluate_library_tool": {"libraries": [_LIB], "dataset": {"resources": MATRIX_RESOURCES}},
    "run_tests_tool": {"libraries": [_LIB], "dataset": {"resources": MATRIX_RESOURCES},
                       "cases": MATRIX_CASES, "output_columns": MATRIX_OUTPUT_COLUMNS},
    "fhirpath_eval_tool": {"expression": "name.given", "resource": MATRIX_RESOURCES[0]},
    "load_dataset_tool": {"dataset": {"resources": MATRIX_RESOURCES}},
    "explain_patient_tool": {"libraries": [_LIB], "patient_id": "pt-1",
                             "dataset": {"resources": MATRIX_RESOURCES},
                             "output_columns": MATRIX_OUTPUT_COLUMNS},
    "compare_evidence_tool": {
        "baseline": {"patients": {"pt-1": {"populations": {"IPP": True}}}},
        "current": {"patients": {"pt-1": {"populations": {"IPP": False}}}},
        "output_columns": MATRIX_OUTPUT_COLUMNS,
    },
    "measure_from_definitions_tool": {
        "libraries": [_LIB],
        "mapping": [{"define": "Initial Population", "code": "initial-population"}],
    },
    "measure_population_map_tool": {"measure": {
        "resourceType": "Measure", "id": "m1", "status": "draft",
        "group": [{"population": [{"code": {"coding": [{"code": "initial-population"}]},
                                  "criteria": {"language": "text/cql-identifier",
                                               "expression": "Initial Population"}}]}]}},
    "measure_report_from_rows_tool": {
        "measure": {"resourceType": "Measure", "id": "m1", "status": "draft",
                    "group": [{"population": [{"code": {"coding": [{"code": "initial-population"}]},
                                              "criteria": {"language": "text/cql-identifier",
                                                           "expression": "Initial Population"}}]}]},
        "rows": [{"patient_id": "pt-1", "IPP": True}], "columns": ["patient_id", "IPP"],
    },
    "rows_from_measure_reports_tool": {"reports": {"resourceType": "Bundle", "entry": []}},
    "measure_roundtrip_tool": {
        "libraries": [_LIB],
        "mapping": [{"define": "Initial Population", "code": "initial-population"}],
        "dataset": {"resources": MATRIX_RESOURCES},
    },
    "validate_resource_tool": {"resource": {"resourceType": "Patient", "id": "p1"}},
    "resource_schema_tool": {"resource_type": "Patient"},
    "resource_schema_tree_tool": {"resource_type": "Patient"},
}


def test_every_registered_tool_is_callable(server):
    """QA-D20-002: every tool in tools/list runs through the dispatch path
    (argument validation -> closure -> result) without a transport error."""
    from mcp.server.fastmcp.exceptions import ToolError

    registered = sorted(t.name for t in server._tool_manager.list_tools())
    assert registered == sorted(VALID_ARGUMENTS), (
        "a registered tool has no valid-arguments entry (or vice versa): "
        f"registered={registered}"
    )
    for name, arguments in VALID_ARGUMENTS.items():
        try:
            r = _call(server, name, **arguments)
        except ToolError as exc:
            raise AssertionError(f"{name} is not callable: {exc}") from exc
        assert isinstance(r, dict), name
        assert "ok" in r, f"{name}: {r!r}"
    assert True


def test_measure_from_definitions_builds_a_measure(server):
    r = _call(server, "measure_from_definitions_tool", **VALID_ARGUMENTS["measure_from_definitions_tool"])
    assert r["ok"] is True and r["measure"]["resourceType"] == "Measure"


def test_error_payload_reaches_the_client(server):
    """QA-D20-014: a _ToolError returns the full diagnostics dict, code included."""
    assert _call(server, "load_dataset_tool", dataset={"resources": MATRIX_RESOURCES})["ok"]
    r = _call(server, "load_dataset_tool", dataset={"handle": "ds-1"})
    assert r == {"schema": 1, "ok": False, "diagnostics": [{
        "code": "input_error", "severity": "error",
        "message": "load_dataset requires a dataset spec, not a handle"}]}


def test_unknown_argument_key_is_a_validation_error(server):
    """QA-D20-013: an optional-key typo is not silently ignored."""
    from mcp.server.fastmcp.exceptions import ToolError

    for tool in server._tool_manager.list_tools():
        assert tool.parameters["additionalProperties"] is False, tool.name
    with pytest.raises(ToolError) as excinfo:
        _call(server, "evaluate_library_tool", libraries=[_LIB], emit_sq=True)
    assert "emit_sq" in str(excinfo.value) and "Extra inputs are not permitted" in str(excinfo.value)


def test_empty_libraries_is_an_input_error(server):
    """QA-D20-013: `libraries: []` is not 'list index out of range'."""
    for tool in ("translate_cql_tool", "evaluate_library_tool", "run_tests_tool", "explain_patient_tool"):
        r = _call(server, tool, **VALID_ARGUMENTS[tool] | {"libraries": []})
        assert r["ok"] is False and r["diagnostics"][0]["code"] == "input_error", tool
        assert "libraries[]" in r["diagnostics"][0]["message"]


def test_empty_dataset_spec_does_not_report_the_previous_dataset(server):
    """QA-D20-013: `load_dataset {}` is an error, not the old counts."""
    first = _call(server, "load_dataset_tool", dataset={"resources": MATRIX_RESOURCES})
    assert first["ok"] is True and first["handle"] == "ds-1"
    r = _call(server, "load_dataset_tool", dataset={})
    assert r["ok"] is False and r["diagnostics"][0]["code"] == "input_error"
    assert "dataset is empty" in r["diagnostics"][0]["message"]
    again = _call(server, "load_dataset_tool", dataset={"resources": MATRIX_RESOURCES})
    assert again["handle"] == "ds-2"  # the rejected call consumed no handle


def test_explain_without_any_dataset_is_an_input_error(server):
    """QA-D20-013: explain with nothing loaded is not `ok: true, populations: {}`."""
    r = _call(server, "explain_patient_tool", libraries=[_LIB], patient_id="pt-1")
    assert r["ok"] is False and r["diagnostics"][0]["code"] == "input_error"
    assert "no dataset loaded" in r["diagnostics"][0]["message"]


# --- WASM-alignment tools (validate_resource / resource_schema[_tree]) ---


def test_validate_resource_tool_ok(server):
    r = _call(
        server,
        "validate_resource_tool",
        resource={"resourceType": "Patient", "id": "p1", "gender": "male"},
    )
    assert r["ok"] is True
    assert r["passed"] is True
    assert r["resource_type"] == "Patient"


def test_validate_resource_tool_bad_id(server):
    r = _call(
        server,
        "validate_resource_tool",
        resource={"resourceType": "Patient", "id": "under_score"},
    )
    assert r["valid"] is False
    assert r["diagnostics"][0]["code"] == "input_error"


def test_resource_schema_tool(server):
    r = _call(server, "resource_schema_tool", resource_type="Patient")
    assert r["ok"] is True
    assert any(f["name"] == "gender" for f in r["fields"])


def test_resource_schema_tool_unknown_type(server):
    r = _call(server, "resource_schema_tool", resource_type="NotAResource")
    assert r["ok"] is False


def test_resource_schema_tree_tool(server):
    r = _call(server, "resource_schema_tree_tool", resource_type="Patient")
    assert r["ok"] is True
    assert r["root"]["name"] == "Patient"


def test_entry_point_stdio_responses_arrive_on_stdout():
    """QA-D10H-001 (2026-11-22): the JSON-RPC channel is STDOUT.

    ``main()`` used to swap ``sys.stdout = sys.stderr`` for print hygiene,
    which made FastMCP's stdio transport (it wraps ``sys.stdout`` at call
    time) write protocol responses to STDERR — invisible to every real
    MCP client. A spawned entry-point process must answer ``initialize``
    with a JSON line on stdout.
    """
    import json
    import os
    import selectors
    import subprocess
    import sys
    import time

    exe = os.path.join(sys.prefix, "bin", "fhir4ds-mcp")
    # Prefer the installed entry point; fall back to invoking main()
    # directly (same code path incl. the stdout wiring under test).
    cmd = [exe] if os.path.exists(exe) else [
        sys.executable,
        "-c",
        "import sys; from fhir4ds.mcp.server import main; sys.exit(main())",
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest-d10h", "version": "0"},
        },
    }
    try:
        proc.stdin.write((json.dumps(init) + "\n").encode())
        proc.stdin.flush()
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ)
        deadline = time.time() + 30
        line = b""
        while time.time() < deadline:
            if sel.select(timeout=1.0):
                line = proc.stdout.readline()
                if line:
                    break
            if proc.poll() is not None:
                break
        assert line, (
            "no initialize response on STDOUT; stderr was: "
            + proc.stderr.read1(4000).decode(errors="replace")
            if hasattr(proc.stderr, "read1")
            else "no initialize response on STDOUT"
        )
        resp = json.loads(line.decode())
        assert resp["result"]["serverInfo"]["name"] == "fhir4ds", resp
    finally:
        proc.kill()
