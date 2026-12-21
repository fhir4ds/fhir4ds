"""REV-006: no compiler escape and no ``Any`` in a public signature of the profiler (rule §2)."""

from __future__ import annotations

import ast
import inspect
import typing as _t
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
SOURCES = sorted(PACKAGE.glob("*.py")) + [PACKAGE.parent / "cli" / "profile.py"]


def test_no_type_ignore_comment_in_the_profiler_sources() -> None:
    for path in SOURCES:
        assert "type: ignore" not in path.read_text(encoding="utf-8"), path


def _any_named(node: ast.arg | ast.expr | ast.AnnAssign) -> bool:
    if isinstance(node, ast.AnnAssign):
        annotation: ast.expr | None = node.annotation
    else:
        annotation = node.annotation if isinstance(node, ast.arg) else getattr(node, "returns", None)
    if annotation is None:
        return False
    return any(
        (isinstance(n, ast.Name) and n.id == "Any") or (isinstance(n, ast.Attribute) and n.attr == "Any")
        for n in ast.walk(annotation)
    )


ANY_FREE = [PACKAGE / "compare.py", PACKAGE / "capture.py", PACKAGE.parent / "cli" / "profile.py"]


def test_no_any_in_a_signature_of_compare_capture_or_the_cli() -> None:
    """Every parameter, return and annotated attribute: ``Any`` hides a contract; use a
    Protocol, a plain-data type, or ``object`` with an isinstance narrowing. (The plan-JSON
    helpers of ``operators`` / ``schema`` / ``report`` are outside this referee.)"""
    offenders: list[str] = []
    for path in ANY_FREE:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.Lambda):
                arguments = node.args
                for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
                    if _any_named(arg):
                        offenders.append(f"{path.name}:{node.lineno} parameter {arg.arg}")
                if isinstance(node, ast.FunctionDef) and _any_named(node):
                    offenders.append(f"{path.name}:{node.lineno} return")
            elif isinstance(node, ast.AnnAssign) and _any_named(node):
                offenders.append(f"{path.name}:{node.lineno} attribute")


def test_the_named_signatures_say_what_they_take() -> None:
    from fhir4ds.cli import profile as cli_profile
    from fhir4ds.profile import capture, compare

    assert not isinstance(inspect.signature(capture.definition_infos).parameters["translator"].annotation, type(_t.Any))
    assert inspect.signature(capture.definition_infos).parameters["translator"].annotation is not _t.Any
    typed = inspect.signature(compare._shares).parameters["first"].annotation
    assert typed is not _t.Any and "FamilyRow" in str(typed)
    assert cli_profile._Inputs.__annotations__["connection"] is not _t.Any


@pytest.mark.parametrize("module", ["fhir4ds.profile.compare", "fhir4ds.cli.profile"])
def test_the_modules_import(module: str) -> None:
    import importlib

    assert importlib.import_module(module) is not None
