"""Import isolation for the artifact layer (FDD §6, INV-1, INV-5, F-5).

Three separate promises, each with its own mechanism:

1. ``import fhir4ds`` performs no artifact work and pulls no network module of
   ours. (``socket`` arrives with ``duckdb`` — measured — so the assertion is
   about ``urllib.request``, which is OUR transport dependency, and about our
   package never being imported for free.)
2. The six DOMAIN modules import no I/O module and perform no file write and no
   clock read. Enforced by an AST scan, because an import-level assertion cannot
   see a call inside a function.
3. The gated-terminology data file is loaded LAZILY (F-5): importing the package
   must not read it.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
ARTIFACTS = REPO_ROOT / "fhir4ds" / "cql" / "artifacts"

#: The domain half of the package (FDD §4.2). Adding a module here is a
#: deliberate statement that it is pure; adding one to the exempt list is not.
DOMAIN_MODULES = ("types.py", "errors.py", "feed.py", "closure.py", "lock.py", "readiness.py")

FORBIDDEN_IMPORTS = ("urllib", "socket", "ssl", "http", "requests", "aiohttp", "httpx", "pathlib", "tempfile", "shutil")

FORBIDDEN_CALLS = (
    ("open", 1),          # a domain module never opens a file
    ("write_text", 0),
    ("write_bytes", 0),
    ("now", 0),           # no clock: timestamps are injected
    ("today", 0),
    ("utcnow", 0),
    ("time", 0),
)


def _run(script: str, *, env_extra: dict[str, str] | None = None) -> str:
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT), **(env_extra or {}))
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=120
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_importing_fhir4ds_neither_fetches_nor_loads_the_artifact_layer():
    out = _run(
        "import sys\n"
        "import fhir4ds\n"
        "print('urllib.request' in sys.modules)\n"
        "print('fhir4ds.cql.artifacts' in sys.modules)\n"
        "print(hasattr(fhir4ds, 'resolve_closure'))\n"
    )
    urllib_imported, artifacts_imported, exposed = out.splitlines()
    assert urllib_imported == "False", "importing fhir4ds must not import our transport"
    assert artifacts_imported == "False", "the artifact layer is opt-in"
    assert exposed == "False", "the public API lives on fhir4ds.cql.artifacts, not the top level"


def test_importing_the_package_does_not_read_the_gated_terms_file():
    out = _run(
        "import fhir4ds.cql.artifacts as a\n"
        "from fhir4ds.cql.artifacts import resources\n"
        "print(resources._cache is None)\n"
        "patterns = resources.gated_terminology_patterns()\n"
        "print(len(patterns) > 0)\n"
        "print(resources._cache is not None)\n"
    )
    unread, loaded_on_demand, cached = out.splitlines()
    assert unread == "True", "the data file must not be read at import (F-5)"
    assert loaded_on_demand == "True"
    assert cached == "True"


@pytest.mark.parametrize("module", DOMAIN_MODULES)
def test_domain_modules_import_no_io_module(module):
    tree = ast.parse((ARTIFACTS / module).read_text(encoding="utf-8"))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            offenders += [
                alias.name for alias in node.names if alias.name.split(".")[0] in FORBIDDEN_IMPORTS
            ]
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                offenders.append(node.module)
    assert offenders == [], f"{module} imports I/O modules: {offenders}"


@pytest.mark.parametrize("module", DOMAIN_MODULES)
def test_domain_modules_perform_no_file_write_and_no_clock_read(module):
    tree = ast.parse((ARTIFACTS / module).read_text(encoding="utf-8"))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        target = node.func
        name = getattr(target, "attr", None) or getattr(target, "id", None)
        if name is None:
            continue
        for forbidden, min_args in FORBIDDEN_CALLS:
            if name == forbidden and len(node.args) >= min_args:
                # ``time`` as a bare call is time.time(); ``x.time()`` is not a clock.
                if name == "time" and not isinstance(target, ast.Name):
                    continue
                offenders.append(f"{name}() at line {node.lineno}")
    assert offenders == [], f"{module} touches the clock or the filesystem: {offenders}"


def test_the_domain_modules_are_exactly_the_documented_six():
    assert sorted(DOMAIN_MODULES) == ["closure.py", "errors.py", "feed.py", "lock.py", "readiness.py", "types.py"]
    # The infra half is allowed to do I/O; if it stops being infra, this fails.
    infra = {"publisher.py", "registry.py", "resolve.py", "resources.py", "store.py", "transport.py", "loader.py", "__init__.py"}
    present = {p.name for p in ARTIFACTS.glob("*.py")}
    assert present == set(DOMAIN_MODULES) | infra, present - (set(DOMAIN_MODULES) | infra)
