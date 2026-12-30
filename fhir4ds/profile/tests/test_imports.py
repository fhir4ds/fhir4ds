"""INV-7: the analysis modules import neither DuckDB nor the translator.

``import fhir4ds`` alone already loads both, so "not in ``sys.modules``" after a
plain import proves nothing. The modules are loaded under a stub
``fhir4ds.profile`` package whose parent is never imported: an ``import duckdb``
or ``fhir4ds.cql...`` anywhere on their import path then fails here.
"""

from __future__ import annotations

import importlib
import re
import subprocess
import sys

PURE_MODULES = (
    "fhir4ds.profile.schema",
    "fhir4ds.profile.operators",
    "fhir4ds.profile._sqlscan",
    "fhir4ds.profile.backends",
    "fhir4ds.profile.ctemap",
    "fhir4ds.profile.report",
    "fhir4ds.profile.compare",
    "fhir4ds.profile",
)

_STUB_LOAD = """
import importlib, sys, types
profile = types.ModuleType("fhir4ds.profile")
profile.__path__ = [{path!r}]
sys.modules["fhir4ds.profile"] = profile
for name in {modules!r}:
    importlib.import_module(name)
print(sorted(m for m in sys.modules if m == "fhir4ds" or m == "duckdb" or m.startswith(("duckdb.", "fhir4ds.cql", "fhir4ds.dqm", "fhir4ds.workload"))))
"""


def test_analysis_modules_import_neither_duckdb_nor_the_translator() -> None:
    import fhir4ds.profile

    path = list(fhir4ds.profile.__path__)[0]
    done = subprocess.run(
        [sys.executable, "-c", _STUB_LOAD.format(path=path, modules=PURE_MODULES)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == "[]"


def test_only_capture_names_the_engine_modules_in_source() -> None:
    """A text check beside the import test: no pure module has an import statement
    for them (a docstring or a string constant may name the constant's module)."""
    pattern = re.compile(r"^\s*(?:import|from)\s+(?:duckdb\b|fhir4ds\.(?:cql|dqm)\b)", re.MULTILINE)
    for module in PURE_MODULES:
        path = importlib.import_module(module).__file__
        assert path is not None
        assert pattern.search(open(path, encoding="utf-8").read()) is None, module
