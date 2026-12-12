"""AMUX-123: the live translator must not depend on the legacy translator modules.

The legacy modules (``translator/functions.py``, ``operators.py``, ``queries.py``,
``library_resolver.py``, ``patterns/*``) generate SQL patterns that the live
translator replaced; several of those patterns are known to be wrong (DOUBLE
casts that lose Decimal exactness, unescaped-string sites). They stay importable
for one release, but nothing live may reach them again. These tests fail when a
live module re-acquires a dependency on them.

The import-isolation checks run in a fresh interpreter: other test modules in
the same pytest session import the legacy classes legitimately, so an in-process
look at ``sys.modules`` would measure those instead.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
PACKAGE_DIR = REPO_ROOT / "fhir4ds"
TRANSLATOR_PACKAGE = "fhir4ds.cql.translator"
LEGACY_PACKAGE = "fhir4ds.cql.translator.patterns"
LEGACY_MODULES = {
    f"{TRANSLATOR_PACKAGE}.{name}"
    for name in ("functions", "operators", "queries", "library_resolver", "code_resolver")
}
LEGACY_REEXPORTS = {
    "OperatorTranslator",
    "FunctionTranslator",
    "QueryTranslator",
    "LibraryResolver",
    "ResolvedFunction",
    "ResolvedExpressionDef",
    "ResolverLibraryInfo",
}
LEGACY_SUBMODULES = {m.rsplit(".", 1)[1] for m in LEGACY_MODULES} | {"patterns"}

# These may name the legacy modules: the lazy deprecation shim, the shim module
# itself, and the legacy modules (they import one another).
ALLOWED_REFERENCES = {
    "fhir4ds/cql/translator/__init__.py",
    "fhir4ds/cql/translator/code_resolver.py",
    *(f"{m.replace('.', '/')}.py" for m in LEGACY_MODULES),
    *(
        f"{LEGACY_PACKAGE.replace('.', '/')}/{name}.py"
        for name in ("__init__", "aggregation", "interval", "joins", "quantity", "retrieve", "temporal")
    ),
}


def _package_parts(rel: Path) -> list[str]:
    """Dotted package that owns the file at ``rel`` (its directory)."""
    return list(rel.parent.parts)


def _legacy_targets(node: ast.Import | ast.ImportFrom, parts: list[str]) -> list[str]:
    """Full names an import statement reaches that are legacy."""
    if not isinstance(node, (ast.Import, ast.ImportFrom)):
        return []
    if isinstance(node, ast.Import):
        return [a.name for a in node.names if a.name in LEGACY_MODULES or a.name == LEGACY_PACKAGE]
    if node.level == 0:
        if not node.module:
            return []
        base_parts = node.module.split(".")
    else:
        base_parts = parts[: len(parts) - (node.level - 1)] + (node.module.split(".") if node.module else [])
    base = ".".join(base_parts)
    if base in LEGACY_MODULES or base == LEGACY_PACKAGE or base.startswith(LEGACY_PACKAGE + "."):
        return [base]
    targets: list[str] = []
    if base == TRANSLATOR_PACKAGE:
        for alias in node.names:
            if alias.name == "*" or alias.name in LEGACY_REEXPORTS or alias.name in LEGACY_SUBMODULES:
                targets.append(f"{base}.{alias.name}")
    return targets


def test_no_live_module_imports_a_legacy_translator_module():
    assert (PACKAGE_DIR / "cql" / "translator" / "queries.py").is_file(), "REPO_ROOT is wrong"
    offenders: list[str] = []
    scanned = 0
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in ALLOWED_REFERENCES or "/tests/" in f"/{rel}" or "legacy_translator_isolation" in rel:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        scanned += 1
        parts = _package_parts(path.relative_to(REPO_ROOT))
        for node in ast.walk(tree):
            for target in _legacy_targets(node, parts):  # type: ignore[arg-type]
                offenders.append(f"{rel}:{node.lineno}: {target}")
    assert scanned > 100, f"the scan covered only {scanned} modules; PACKAGE_DIR is wrong"
    assert offenders == []


def test_the_guard_detects_each_import_spelling(tmp_path: Path):
    """The guard must see every way of reaching a legacy module (it must not pass vacuously)."""
    spelled = [
        "from fhir4ds.cql.translator.queries import SQLQueryBuilder",
        "import fhir4ds.cql.translator.patterns",
        "from fhir4ds.cql.translator import QueryTranslator",
        "from fhir4ds.cql.translator import *",
        "from fhir4ds.cql.translator import patterns",
        "from ...translator.operators import OperatorTranslator",
        "from ..patterns.retrieve import RetrieveTranslator",
    ]
    # Spelled from inside the translator package itself.
    translator_pkg = ["fhir4ds", "cql", "translator"]
    spelled += [("from .queries import X", translator_pkg), ("from . import patterns", translator_pkg)]
    for src in spelled:
        tree = ast.parse(textwrap.dedent(src if isinstance(src, str) else src[0]))
        parts = ["fhir4ds", "cql", "translator", "expressions"] if isinstance(src, str) else src[1]
        hits = [t for n in ast.walk(tree) for t in _legacy_targets(n, parts)]
        assert hits, src
    # A non-legacy import from the same package is not flagged.
    clean = ast.parse("from ..translator.types import SQLSelect")
    assert [t for n in ast.walk(clean) for t in _legacy_targets(n, parts)] == []  # type: ignore[arg-type]


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-W", "always", "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env={"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"},
        check=False,
    )


def test_importing_the_translator_does_not_load_legacy_modules():
    proc = _run(
        """
        import sys
        import fhir4ds.cql.translator
        legacy = {"functions", "operators", "queries", "library_resolver", "code_resolver"}
        loaded = sorted(
            m for m in sys.modules
            if (m or "").startswith("fhir4ds.cql.translator.")
            and (m.split(".")[3] in legacy or m.split(".")[3] == "patterns")
        )
        print(loaded)
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "[]"


def test_legacy_reexports_resolve_warn_and_import_the_legacy_module():
    proc = _run(
        f"""
        import warnings
        import fhir4ds.cql.translator as t
        assert not [m for m in __import__("sys").modules if m.endswith("translator.queries")]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            value = t.QueryTranslator
            again = t.QueryTranslator
        print([w.category.__name__ for w in caught], value.__name__, again is value)
        import sys
        print(sorted(m for m in sys.modules if m == "fhir4ds.cql.translator.queries"))
        print(sorted(n for n in dir(t) if n in {sorted(LEGACY_REEXPORTS)!r}))
        """
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().splitlines()
    # Warns once, on first access; the class is real; its module loaded on demand.
    assert lines[0] == "['DeprecationWarning'] QueryTranslator True"
    assert lines[1] == "['fhir4ds.cql.translator.queries']"
    assert lines[2] == repr(sorted(LEGACY_REEXPORTS))


def test_unknown_translator_attribute_is_an_attribute_error():
    proc = _run(
        """
        import fhir4ds.cql.translator as t
        try:
            t.NotAThing
        except AttributeError as e:
            print("AttributeError", "NotAThing" in str(e))
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "AttributeError True"


def test_code_resolver_shim_warns_and_resolves_the_shared_function():
    proc = _run(
        """
        import warnings
        from fhir4ds.cql.terminology import code_refs
        from importlib import import_module
        shim = import_module("fhir4ds.cql.translator.code_resolver")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            fn = shim.resolve_code_ref_for_library
        print([w.category.__name__ for w in caught], fn is code_refs.resolve_code_ref_for_library)
        print("resolve_code_ref_for_library" in dir(shim))
        try:
            shim.nope
        except AttributeError:
            print("AttributeError")
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == [
        "['DeprecationWarning']",
        "True",
        "True",
        "AttributeError",
    ]


def test_live_helpers_are_available_from_their_new_homes():
    from fhir4ds.cql.terminology.code_refs import resolve_code_ref_for_library
    from fhir4ds.cql.translator.query_builder import CTEReference, SQLQueryBuilder
    from fhir4ds.cql.translator.retrieve_config import (
        CODESYSTEM_PREFIXES,
        MEDICATION_REFERENCE_ALTERNATIVES,
        TERMINOLOGY_PROPERTY_DEFAULTS,
        VALUESET_PREFIX_CONFIG,
    )

    assert callable(resolve_code_ref_for_library)
    assert callable(SQLQueryBuilder)
    assert CTEReference.__dataclass_fields__["patient_correlated"].default is True
    assert TERMINOLOGY_PROPERTY_DEFAULTS[None]
    assert VALUESET_PREFIX_CONFIG["default_prefix"].startswith("http")
    assert MEDICATION_REFERENCE_ALTERNATIVES
    assert CODESYSTEM_PREFIXES["LOINC"] == "http://loinc.org"


def test_moved_annotations_resolve():
    """Postponed annotations must still resolve (dataclasses, typeguard, tools read them)."""
    import typing

    from fhir4ds.cql.translator.query_builder import CTEReference

    hints = typing.get_type_hints(CTEReference)
    assert hints["patient_correlated"] is bool


def test_legacy_modules_keep_their_compatibility_aliases():
    from fhir4ds.cql.translator.patterns import retrieve
    from fhir4ds.cql.translator import queries
    from fhir4ds.cql.translator.query_builder import CTEReference, SQLQueryBuilder
    from fhir4ds.cql.translator.retrieve_config import VALUESET_PREFIX_CONFIG

    assert queries.SQLQueryBuilder is SQLQueryBuilder
    assert queries.CTEReference is CTEReference
    assert retrieve._VALUESET_PREFIX_CONFIG is VALUESET_PREFIX_CONFIG
    assert retrieve._TERMINOLOGY_PROPERTY_DEFAULTS is not None


def test_legacy_reexports_are_not_star_imported():
    """Star-import stays clean (no legacy load, no warning); explicit access still works."""
    proc = _run(
        f"""
        import sys, warnings
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            ns = {{}}
            exec("from fhir4ds.cql.translator import *", ns)
        print(sorted(set(ns) & set({sorted(LEGACY_REEXPORTS)!r})))
        print(sorted(m for m in sys.modules if m.split(".")[-1] in {{"queries", "operators", "functions", "library_resolver", "patterns"}} and "translator" in m))
        print("CQLToSQLTranslator" in ns, len(ns))
        """
    )
    assert proc.returncode == 0, proc.stderr
    lines = proc.stdout.strip().splitlines()
    assert lines[0] == "[]"
    assert lines[1] == "[]"
    assert lines[2] == "True " + lines[2].split()[1]
    assert int(lines[2].split()[1]) > 30


def test_every_legacy_reexport_is_deliberately_out_of_all():
    import fhir4ds.cql.translator as translator

    assert not LEGACY_REEXPORTS & set(translator.__all__)
    assert LEGACY_REEXPORTS <= set(dir(translator))
