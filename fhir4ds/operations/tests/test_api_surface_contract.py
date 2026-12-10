"""Domain 11 — public API surface contract freeze.

Pins, as executable contract:
1. every public package's ``__all__`` names are importable (``from pkg import *``
   never breaks) — including the v0.0.26 packages ``fhir4ds.piqi`` and
   ``fhir4ds.realism`` (QA-D11S-001: they were missing from the freeze, the
   same guard class that caught the shipped LOCATION_APPROVAL_THRESHOLD bug);
2. ``__version__`` is uniform across the public packages;
3. the cross-package import graph stays one-way (viewdef/fhirpath never import
   the layers above them);
4. PEP 562 lazy packages (serve, dqm) surface their lazy names in ``dir()``.

v0.0.29 QA-D11-002: the ``__all__`` walk was a hand-written list of 12 TOP-LEVEL
packages, so a subpackage could publish an unimportable name and the gate stayed
green — which is exactly how ``fhir4ds.cql.parser.__all__`` named a class it
never imported (QA-D11-001). The walk now ENUMERATES every package in the tree
from disk; ``test_the_all_walk_reaches_every_package`` refuses a scan that
finds fewer than the tree holds, and
``test_the_all_walk_catches_a_synthetic_bad_entry`` proves the check fails on a
broken entry.
"""
import ast
import importlib
import importlib.util
from pathlib import Path

import pytest


def _not_installed(*modules: str) -> list[str]:
    """Modules of an optional extra that this environment does not have."""
    return [name for name in modules if importlib.util.find_spec(name) is None]


# Two public packages resolve their names through an optional extra:
# ``fhir4ds.serve`` needs ``[serve]`` (``fhir4ds/serve/app.py`` guards the same
# imports) and ``fhir4ds.dqm`` needs ``[measures]`` (pandas). CI installs both
# extras, so the contract is enforced there; a local run without one skips with
# the reason instead of failing on the environment.
_SERVE_MISSING = _not_installed("fastapi", "uvicorn")
_MEASURES_MISSING = _not_installed("pandas")


def _needs(extra: str, missing: list[str]):
    return pytest.mark.skipif(
        bool(missing), reason=f"optional extra {extra!r} is not installed here"
    )


# package -> mark for the packages resolved through an optional extra
_OPTIONAL_EXTRA_MARKS = {
    "fhir4ds.dqm": _needs("measures", _MEASURES_MISSING),
    "fhir4ds.serve": _needs("serve", _SERVE_MISSING),
}

PUBLIC_PACKAGES = [
    "fhir4ds",
    "fhir4ds.cql",
    "fhir4ds.dqm",
    "fhir4ds.serve",
    "fhir4ds.sqlquery",
    "fhir4ds.operations",
    "fhir4ds.matching",
    "fhir4ds.dedup",
    "fhir4ds.piqi",
    "fhir4ds.realism",
    "fhir4ds.viewdef",
    "fhir4ds.fhirpath",
]

# Packages that are data directories, not Python surfaces: they carry an
# ``__init__.py`` (often empty, or a JSON loader) but publish no names.
_NOT_A_SURFACE = {
    "fhir4ds.fhirpath.models",
    "fhir4ds.fhirpath.models.dstu2",
    "fhir4ds.fhirpath.models.r5",
    "fhir4ds.fhirpath.models.stu3",
    "fhir4ds.fhirpath.parser.generated",
    "fhir4ds.operations.resources",
    "fhir4ds.operations.resources.schemas",
    "fhir4ds.operations.resources.schemas.datatypes",
    "fhir4ds.viewdef.resources",
}


def _published_names(init: Path) -> list[str] | None:
    """The literal names this ``__init__`` publishes in ``__all__``, or None.

    None means the package publishes nothing (no ``__all__``, or an empty one):
    there is no export contract that ``from pkg import *`` could break.
    """
    try:
        tree = ast.parse(init.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    names: list[str] = []
    for node in ast.walk(tree):
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.AugAssign):
            targets, value = [node.target], node.value
        if not any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
            continue
        if isinstance(value, (ast.List, ast.Tuple)):
            names.extend(
                e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    return names or None


def _declares_all(init: Path) -> bool:
    """True when this ``__init__.py`` publishes a non-empty ``__all__``."""
    return _published_names(init) is not None


def packages_with_all() -> list[str]:
    """Every package in the tree that publishes an ``__all__``, from disk.

    Enumerated (never hand-listed): the 12-name list this replaces is how a
    broken subpackage ``__all__`` shipped through a green gate.
    """
    import fhir4ds

    root = Path(fhir4ds.__file__).parent
    found: list[str] = []
    for init in sorted(root.rglob("__init__.py")):
        parts = init.parts
        if "__pycache__" in parts or "tests" in parts or "conformance" in parts:
            continue
        name = ".".join(init.parent.relative_to(root.parent).parts)
        if name in _NOT_A_SURFACE or not _declares_all(init):
            continue
        found.append(name)
    return found


# Top-level names that must always be in the walk, so a broken enumeration
# cannot shrink the gate back to "nothing to check".
_ALWAYS_GUARDED = {
    "fhir4ds",
    "fhir4ds.cql.parser",
    "fhir4ds.fhirpath",
    "fhir4ds.viewdef",
    "fhir4ds.sqlquery",
    "fhir4ds.serve",
    "fhir4ds.dqm",
}

ALL_PACKAGES = packages_with_all()

# (subpackage dir, modules it must never import)
ONE_WAY_RULES = [
    ("viewdef", ["fhir4ds.sqlquery", "fhir4ds.cql", "fhir4ds.dqm", "fhir4ds.serve"]),
    ("fhirpath", ["fhir4ds.cql", "fhir4ds.dqm", "fhir4ds.serve", "fhir4ds.viewdef"]),
    ("sqlquery", ["fhir4ds.dqm", "fhir4ds.serve"]),
    ("operations", ["fhir4ds.serve"]),
]


@pytest.mark.parametrize(
    "pkg",
    [
        pytest.param(p, marks=_OPTIONAL_EXTRA_MARKS[p]) if p in _OPTIONAL_EXTRA_MARKS else p
        for p in ALL_PACKAGES
    ],
)
def test_all_names_importable(pkg):
    m = importlib.import_module(pkg)
    names = getattr(m, "__all__", None)
    assert names, f"{pkg} has no __all__"
    missing = [n for n in names if not hasattr(m, n)]
    assert not missing, f"{pkg}.__all__ has unimportable names: {missing}"


def test_the_all_walk_reaches_every_package():
    """The walk must cover the tree, not a list of favourites (QA-D11-002)."""
    assert _ALWAYS_GUARDED <= set(ALL_PACKAGES), sorted(_ALWAYS_GUARDED - set(ALL_PACKAGES))
    assert set(PUBLIC_PACKAGES) <= set(ALL_PACKAGES), sorted(set(PUBLIC_PACKAGES) - set(ALL_PACKAGES))
    # 35 packages in the tree publish a non-empty ``__all__``; a scan that
    # finds a handful has silently narrowed the gate back to decoration.
    assert len(ALL_PACKAGES) >= 30, len(ALL_PACKAGES)


def test_the_all_walk_catches_a_synthetic_bad_entry(monkeypatch):
    """Prove the walk fails on a broken entry — the red half of QA-D11-002.

    ``fhir4ds.cql.parser`` shipped ``RetrieveFilter`` in ``__all__`` without
    importing it while this file passed 16/16. Recreate that shape: hide one
    exported name and require the check to name it.
    """
    import fhir4ds.cql.parser as cql_parser

    monkeypatch.delattr(cql_parser, "RetrieveFilter", raising=False)
    with pytest.raises(AssertionError) as excinfo:
        test_all_names_importable("fhir4ds.cql.parser")
    assert "RetrieveFilter" in str(excinfo.value)


def test_version_uniform_across_public_packages():
    versions = {
        pkg: getattr(importlib.import_module(pkg), "__version__", None)
        for pkg in PUBLIC_PACKAGES
    }
    assert len(set(versions.values())) == 1, versions


def _module_imports(path: Path):
    tree = ast.parse(path.read_text())
    mods = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mods.append(node.module)
        elif isinstance(node, ast.Import):
            mods.extend(a.name for a in node.names)
    return mods


def test_import_graph_one_way():
    import fhir4ds

    root = Path(fhir4ds.__file__).parent
    violations = []
    for subdir, forbidden in ONE_WAY_RULES:
        for path in (root / subdir).rglob("*.py"):
            mods = _module_imports(path)
            for forb in forbidden:
                if any(m == forb or m.startswith(forb + ".") for m in mods):
                    violations.append((path.relative_to(root), forb))
    assert not violations, f"one-way import rules broken: {violations}"


@pytest.mark.parametrize("pkg", ["fhir4ds.serve", "fhir4ds.dqm"])
def test_lazy_dir_surfaces_all(pkg):
    m = importlib.import_module(pkg)
    d = dir(m)
    missing = [n for n in getattr(m, "__all__", []) if n not in d]
    assert not missing, f"dir({pkg}) is missing lazy names: {missing}"
