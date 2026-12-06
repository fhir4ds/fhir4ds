"""The Pyodide snippets the browser workers run (``web/shared/compose/composePython.ts``).

Each snippet is a Python program whose LAST statement must be a top-level
expression (the worker takes ``runPython``'s result as JSON). A ``try`` block
in tail position evaluates to None — that bug shipped once (the CREATE-failure
wrap answered ``"undefined" is not valid JSON`` and the Cleanroom never showed
why a view could not be created). This module runs the real snippets against
the real package.
"""

from __future__ import annotations

import ast
import base64
import json
import re
from pathlib import Path
from typing import Any

import pytest

SNIPPETS_TS = Path(__file__).resolve().parents[3] / "web" / "shared" / "compose" / "composePython.ts"


def _snippets() -> dict[str, str]:
    text = SNIPPETS_TS.read_text(encoding="utf-8")
    return dict(re.findall(r"export const (PY_[A-Z_]+) = `([\s\S]*?)`;", text))


@pytest.fixture(scope="module")
def snippets() -> dict[str, str]:
    return _snippets()


def test_every_snippet_ends_in_a_top_level_expression(snippets):
    assert set(snippets) == {"PY_PLAN_PARTS", "PY_PLAN_FULL", "PY_WRAP_CREATE_FAILURE", "PY_CAPABILITY_PROBE"}
    for name, code in snippets.items():
        last = ast.parse(code).body[-1]
        assert isinstance(last, ast.Expr), f"{name}: last statement is {type(last).__name__}, not an expression"


def _library(sql: str, related=None):
    lib = {
        "resourceType": "Library",
        "id": "snip",
        "url": "https://example.org/SQL/Snip",
        "name": "Snip",
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "meta": {"profile": ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]},
        "content": [{"contentType": "application/sql;dialect=duckdb", "data": base64.b64encode(sql.encode()).decode()}],
    }
    if related:
        lib["relatedArtifact"] = related
    return lib


def _run(code: str, globals_: dict[str, Any]) -> Any:
    """Run a snippet the way the worker does: its last (expression) statement is the JSON result."""
    ns: dict[str, Any] = dict(globals_)
    exec(code, ns)
    tail = compile(ast.Expression(ast.parse(code).body[-1].value), "<snippet tail>", "eval")
    return json.loads(eval(tail, ns))


def test_plan_parts_and_full_snippets_plan_the_fixture(snippets):
    fx = json.loads((Path(__file__).parent.parent.parent.parent / "web/shared/compose/__fixtures__/compose-fixture.json").resolve().read_text())
    tables = fx["sourceTables"]
    for name in ("PY_PLAN_PARTS", "PY_PLAN_FULL"):
        globals_ = {
            "__lib_json": json.dumps(fx["library"]),
            "__deps_json": json.dumps(fx["dependencies"]),
            "__tables_json": json.dumps(tables),
            "__parts_json": json.dumps([0, 1, "query"]),
        }
        out = _run(snippets[name], globals_)
        assert out["ok"] is True, out
        assert "sql" in out["plan"] and out["plan"]["sql"].startswith("SELECT")


def test_plan_snippets_report_a_planner_error_as_a_diagnostic(snippets):
    globals_ = {
        "__lib_json": json.dumps(_library("SELECT 1", [{"type": "depends-on", "label": "x", "resource": "https://example.org/vd/none"}])),
        "__deps_json": "{}",
        "__tables_json": "{}",
        "__parts_json": json.dumps([0]),
    }
    out = _run(snippets["PY_PLAN_PARTS"], globals_)
    assert out["ok"] is False
    assert out["error_type"] == "SQLQueryMaterializationError"
    assert "Resolver failed" in out["diagnostic"]["message"] and out["diagnostic"]["code"] == "evaluation_error"


def test_wrap_create_failure_snippet_is_the_desktop_error(snippets):
    out = _run(snippets["PY_WRAP_CREATE_FAILURE"], {"__label": "pt", "__resource": "https://example.org/vd/pt", "__message": "Catalog Error: boom"})
    assert out["error_type"] == "SQLQueryMaterializationError"
    assert out["diagnostic"]["message"] == "Failed to materialize relatedArtifact.label='pt' resource='https://example.org/vd/pt': Catalog Error: boom"
    assert out["diagnostic"]["detail"] == "sqlquery_compose_create: SQLQueryMaterializationError"


def test_capability_probe_snippet(snippets):
    out = _run(snippets["PY_CAPABILITY_PROBE"], {})
    assert out["ok"] is True and out["reason"] is None and out["version"]
