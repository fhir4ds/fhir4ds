"""AMUX-123: the live translator must not depend on the legacy translator modules.

The legacy modules (``translator/functions.py``, ``operators.py``, ``queries.py``,
``library_resolver.py``, ``patterns/*``) generate SQL patterns that the live
translator replaced; several of those patterns are known to be wrong (DOUBLE
casts that lose Decimal exactness, unescaped-string sites). They stay importable
for one release, but nothing live may reach them again. These tests fail when a
live module re-acquires a dependency on them.
"""

from __future__ import annotations

import ast
import sys
import warnings
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[4]

# Modules that are themselves legacy (or the shims that keep them importable).
LEGACY_MODULES = {
    "fhir4ds.cql.translator.functions",
    "fhir4ds.cql.translator.operators",
    "fhir4ds.cql.translator.queries",
    "fhir4ds.cql.translator.library_resolver",
    "fhir4ds.cql.translator.code_resolver",
}
LEGACY_PACKAGE = "fhir4ds.cql.translator.patterns"
TRANSLATOR_PACKAGE = "fhir4ds.cql.translator"
LEGACY_REEXPORTS = {
    "OperatorTranslator",
    "FunctionTranslator",
    "QueryTranslator",
    "LibraryResolver",
    "ResolvedFunction",
    "ResolvedExpressionDef",
    "ResolverLibraryInfo",
}

# These may name the legacy modules: the lazy deprecation shim, the shim module
# itself, and the legacy modules (they import one another).
ALLOWED_REFERENCES = {
    "fhir4ds/cql/translator/__init__.py",
    "fhir4ds/cql/translator/code_resolver.py",
    "fhir4ds/cql/translator/functions.py",
    "fhir4ds/cql/translator/operators.py",
    "fhir4ds/cql/translator/queries.py",
    "fhir4ds/cql/translator/library_resolver.py",
    "fhir4ds/cql/translator/patterns/__init__.py",
    "fhir4ds/cql/translator/patterns/aggregation.py",
    "fhir4ds/cql/translator/patterns/interval.py",
    "fhir4ds/cql/translator/patterns/joins.py",
    "fhir4ds/cql/translator/patterns/quantity.py",
    "fhir4ds/cql/translator/patterns/retrieve.py",
    "fhir4ds/cql/translator/patterns/temporal.py",
}


def _is_legacy_target(module: str, package: str | None, level: int, names: list[str]) -> str | None:
    """Return the legacy module an import statement resolves to, else None."""
    if module is None:
        return None
    base = module
    if level:
        parts = package.split(".")
        prefix = parts[: len(parts) - level]
        base = ".".join([*prefix, module])
    if base in LEGACY_MODULES or base == LEGACY_PACKAGE or base.startswith(LEGACY_PACKAGE + "."):
        return base
    # `from fhir4ds.cql.translator import QueryTranslator` takes the deprecated
    # re-export: importable, but a live module must not do it.
    if base == TRANSLATOR_PACKAGE and LEGACY_REEXPORTS.intersection(names):
        return TRANSLATOR_PACKAGE
    return None


def test_no_live_module_imports_a_legacy_translator_module():
    offenders: list[str] = []
    scanned = 0
    for path in PACKAGE_ROOT.rglob("*.py"):
        rel = path.relative_to(PACKAGE_ROOT).as_posix()
        if rel in ALLOWED_REFERENCES or "/tests/" in f"/{rel}" or "legacy_translator_isolation" in rel:
            continue
        if "fhir4ds" not in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        scanned += 1
        package = ".".join(Path(rel).with_suffix("").parts)
        if package.endswith(".__init__"):
            package = package[: -len(".__init__")]
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                target = _is_legacy_target(node.module, package, node.level, [a.name for a in node.names])
                if target:
                    offenders.append(f"{rel}:{node.lineno}: from {node.module} import ...")
    assert scanned > 100, "the scan found no modules; PACKAGE_ROOT is wrong"
    assert offenders == []


def test_importing_the_translator_does_not_load_legacy_modules():
    import fhir4ds.cql.translator  # noqa: F401

    loaded = sorted(
        m
        for m in sys.modules
        if m in LEGACY_MODULES
        or m == LEGACY_PACKAGE
        or (m or "").startswith(LEGACY_PACKAGE + ".")
    )
    assert loaded == []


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


@pytest.mark.parametrize(
    "name",
    [
        "OperatorTranslator",
        "FunctionTranslator",
        "QueryTranslator",
        "LibraryResolver",
        "ResolvedFunction",
        "ResolvedExpressionDef",
        "ResolverLibraryInfo",
    ],
)
def test_legacy_reexports_still_resolve_and_warn(name):
    import fhir4ds.cql.translator as translator

    assert name in translator.__all__
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        value = getattr(translator, name)
    assert value is not None
    assert [w.category for w in caught] == [DeprecationWarning]
    assert "will be removed" in str(caught[0].message)


def test_unknown_translator_attribute_is_an_attribute_error():
    import fhir4ds.cql.translator as translator

    with pytest.raises(AttributeError, match="NotAThing"):
        translator.NotAThing
