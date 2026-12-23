"""Import isolation: the pure claims modules stay pure (invariant I2)."""

from __future__ import annotations

import ast
from pathlib import Path

PURE_MODULES = [
    "contract.py",
    "mapping.py",
    "identity.py",
    "lifecycle.py",
    "registry.py",
    "convert.py",
    "report.py",
]

# Modules that receive a DuckDB connection but must never import duckdb or
# open connections themselves (providers/preflight take `con` as a parameter;
# only cli.py constructs connections, and only lazily inside `run()`).
CONNECTION_INJECTED_MODULES = ["sources.py", "preflight.py"]

FORBIDDEN_IMPORTS = {"duckdb", "pyarrow", "pandas", "urllib", "requests"}

CLAIMS_DIR = Path(__file__).resolve().parents[1]


def test_pure_modules_import_no_infrastructure():
    violations = []
    for name in PURE_MODULES + CONNECTION_INJECTED_MODULES:
        tree = ast.parse((CLAIMS_DIR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module.split(".")[0]]
            for module in modules:
                if module in FORBIDDEN_IMPORTS:
                    violations.append(f"{name} imports {module}")
    assert violations == []


def test_cli_module_constructs_connections_only_lazily():
    tree = ast.parse((CLAIMS_DIR / "cli.py").read_text(encoding="utf-8"))

    def _imports_duckdb(node: ast.AST) -> bool:
        if isinstance(node, ast.Import):
            return any(a.name.split(".")[0] == "duckdb" for a in node.names)
        if isinstance(node, ast.ImportFrom):
            return (node.module or "").split(".")[0] == "duckdb"
        return False

    # every duckdb import must live inside a function body, not at module level
    assert not [n for n in tree.body if _imports_duckdb(n)]
