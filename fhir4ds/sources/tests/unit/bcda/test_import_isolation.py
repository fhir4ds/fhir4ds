"""The protocol layer must not depend on DuckDB or the rest of fhir4ds (FHIR4-138 §4.2).

Enforced by an AST scan rather than by an import assertion, so a function-level
import is caught too. This is what keeps the protocol testable with no database.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

BCDA = Path(__file__).resolve().parents[3] / "bcda"
REPO_ROOT = Path(__file__).resolve().parents[6]
PROTOCOL_MODULES = ("client.py", "types.py", "errors.py")
FORBIDDEN_ROOTS = ("duckdb", "fhir4ds", "pandas", "pyarrow")


@pytest.mark.parametrize("module", PROTOCOL_MODULES)
def test_protocol_modules_import_no_database_or_fhir4ds_module(module: str):
    tree = ast.parse((BCDA / module).read_text(encoding="utf-8"))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            offenders += [a.name for a in node.names if a.name.split(".")[0] in FORBIDDEN_ROOTS]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.split(".")[0] in FORBIDDEN_ROOTS:
                offenders.append(node.module)
        elif isinstance(node, ast.ImportFrom) and node.level > 1:
            # a relative import may only reach within the bcda package (level 1)
            offenders.append(
                f"relative import beyond the bcda package: {'.' * node.level}{node.module}"
            )
    assert offenders == [], f"{module} reaches outside the protocol layer: {offenders}"


def _run_isolated(code: str) -> str:
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_the_protocol_modules_load_with_neither_duckdb_nor_fhir4ds_cql():
    """The three protocol files, loaded on their own, need no database.

    The files are loaded DIRECTLY, by path under their real package name. The
    ordinary ``import fhir4ds.sources.bcda.client`` would first run
    ``fhir4ds/sources/__init__.py``, which eagerly imports all seven adapters and
    ``fhir4ds.cql`` — and so ``duckdb``. That is a property of the
    ``fhir4ds.sources`` package which predates this connector (pinned below).
    """
    code = (
        "import importlib.util, sys, types\n"
        f"base = {str(BCDA)!r}\n"
        "pkg = types.ModuleType('fhir4ds.sources.bcda')\n"
        "pkg.__path__ = [base]\n"
        "sys.modules['fhir4ds.sources.bcda'] = pkg\n"
        "for name in ('errors', 'types', 'client'):\n"
        "    spec = importlib.util.spec_from_file_location(f'fhir4ds.sources.bcda.{name}', f'{base}/{name}.py')\n"
        "    mod = importlib.util.module_from_spec(spec)\n"
        "    sys.modules[spec.name] = mod\n"
        "    spec.loader.exec_module(mod)\n"
        "print('duckdb' in sys.modules, 'fhir4ds.cql' in sys.modules)\n"
    )
    assert _run_isolated(code) == "False False", "the protocol modules must load with no database"


def test_the_ordinary_import_path_imports_duckdb_eagerly_pre_existing():
    """Documents, rather than hides, the pre-existing eager ``fhir4ds.sources`` init.

    ``import fhir4ds.sources.<anything>`` runs ``fhir4ds/sources/__init__.py``,
    which imports every adapter and therefore ``duckdb``. This is true on ``dev``
    for the EXISTING adapters (``fhir4ds.sources.csv`` here), not only for the
    new one. If the package ever becomes lazy this pin fails on purpose: retire
    it and the docstring in the test above together.
    """
    assert (
        _run_isolated("import sys, fhir4ds.sources.csv; print('duckdb' in sys.modules)") == "True"
    )


def test_the_source_module_is_the_duckdb_half_by_design():
    """``source.py`` lands through ``fhir4ds.cql.FHIRDataLoader`` — keep the split honest."""
    tree = ast.parse((BCDA / "source.py").read_text(encoding="utf-8"))
    relative = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level >= 1 and node.module
    ]
    assert any("cql" in m for m in relative)
    # and the protocol modules never import source.py
    for module in PROTOCOL_MODULES:
        text = (BCDA / module).read_text(encoding="utf-8")
        assert "source" not in [
            line.strip()
            for line in text.splitlines()
            if line.strip().startswith(("from .source", "import source", "from . import"))
        ]


def test_the_connector_loads_the_network_stack_only_when_it_connects():
    """``import fhir4ds`` loads this package, so this package must stay light.

    ``fhir4ds.sources`` imports every adapter and ``import fhir4ds`` imports
    ``fhir4ds.sources``, so an ``import urllib.request`` at the top of the client put the
    network stack on the import path of the whole library (FHIR4-139 pins that it is not).
    The transport imports it when a connection is opened, not before.
    """
    out = _run_isolated(
        "import sys\n"
        "import fhir4ds.sources.bcda as bcda\n"
        "bcda.UrllibTransport()\n"
        "print('urllib.request' in sys.modules)\n"
        "bcda.UrllibTransport().opener()\n"
        "print('urllib.request' in sys.modules)\n"
    )
    before_connect, after_connect = out.splitlines()
    assert before_connect == "False", "importing the connector loaded urllib.request"
    assert after_connect == "True", "opening a connection must load it"

