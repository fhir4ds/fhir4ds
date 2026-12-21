"""REV-006: no compiler escape and no ``Any`` in a public signature of the profiler (rule §2)."""

from __future__ import annotations

import ast
import inspect
import re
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


def test_no_any_anywhere_in_the_profiler_sources() -> None:
    """The whole word ``Any`` (``typing.Any`` / ``_t.Any``, in an annotation or a
    ``is`` test): ``Any`` hides a contract; JSON-shaped data is ``JsonValue`` /
    ``JsonObject``, an arbitrary Python value is ``object`` with an isinstance
    narrowing, a metric value is ``MetricValue``."""
    for path in SOURCES:
        assert not re.search(r"\bAny\b", path.read_text(encoding="utf-8")), path


def test_the_sources_are_the_whole_profiler() -> None:
    """``SOURCES`` names every product module of the package (a new module is pinned
    without being listed here) and the command line."""
    assert sorted(SOURCES[: len(SOURCES) - 1]) == sorted(PACKAGE.glob("*.py"))
    assert SOURCES[-1] == PACKAGE.parent / "cli" / "profile.py"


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


def test_a_json_document_field_round_trips_through_from_dict() -> None:
    """``workload`` / ``parameters`` / ``content`` are ``JsonObject``: ``_from_plain`` must read
    them as they are (``get_type_hints`` hands it the alias as the module defines it; a
    recursive alias with forward references used to come back as another object, and
    ``Profile.from_dict`` refused ``identity.workload``)."""
    from typing import get_type_hints

    from fhir4ds.profile import schema
    from fhir4ds.profile.schema import JsonObject, JsonValue

    assert schema.JsonObject is JsonObject and schema.JsonValue is JsonValue
    document = {"kind": "named", "nested": {"a": [1, 1.5, True, None, "x"]}, "other": []}
    read = schema._from_plain(get_type_hints(schema.RunInfo)["parameters"], document, "p")
    assert read == document and isinstance(read, dict)
    assert schema._from_plain(get_type_hints(schema.Identity)["workload"], document, "w") == document
    with pytest.raises(schema.ProfileSchemaError):
        schema._from_plain(str | int, "x", "w")  # the other rules are unchanged
