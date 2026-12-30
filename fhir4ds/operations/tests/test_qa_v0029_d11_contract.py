"""v0.0.29 Domain 11 QA findings — published-contract drift.

QA-D11-004 (LOW) the API reference documented ``generate_view_sql(view_definition=…)``;
    the real parameter is ``view_definition_or_json``, so the documented keyword
    call was a ``TypeError``. Fixed in the docs (the honest change: the
    signature already says which shapes it takes, and a second alias would add
    public surface for a page-only typo) and pinned by parsing the page.
QA-D11-005 (LOW) ``FHIRPathSyntaxError`` was documented against
    ``fhir4ds.fhirpath`` but importable only from ``…engine.errors``.
QA-D11-006 (LOW) ``SQLGenerator.generate(dict)`` raised a bare ``AttributeError``.
QA-D11-007 (LOW) ``bulk_publish.collect_parts()`` returned CWD-relative paths its
    own consumers cannot use.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.fhirpath import FHIRPathError, FHIRPathSyntaxError

REPO_ROOT = Path(__file__).resolve().parents[3]
API_REFERENCE = REPO_ROOT / "web" / "website" / "docs" / "api-reference" / "fhir4ds.md"


# ---------------------------------------------------------------------------
# QA-D11-004 — every documented keyword must exist on the real signature
# ---------------------------------------------------------------------------


def _documented_signatures() -> dict[str, list[str]]:
    """``{function name: [parameter names]}`` parsed from the reference page.

    Each section is ``### `name``` followed by a `` `name(params) -> ret` ``
    fence. Only names/positions are read; types and defaults are left alone.
    """
    text = API_REFERENCE.read_text(encoding="utf-8")
    # No re.S: a signature is ONE line, so a fence that lost its `-> return`
    # cannot run on into the next section and blame that one's parameters.
    sections = re.findall(r"^### `([A-Za-z_][A-Za-z0-9_]*)`\s*\n+`\1\((.*?)\)\s*->", text, re.M)
    headings = set(re.findall(r"^### `([A-Za-z_][A-Za-z0-9_]*)`\s*\n+`\1\(", text, re.M))
    unparsed = sorted(headings - {name for name, _ in sections})
    assert not unparsed, f"reference signatures without a `-> return` part: {unparsed}"
    documented: dict[str, list[str]] = {}
    for name, params in sections:
        names = []
        depth = 0
        current = ""
        for char in params + ",":
            if char in "[({":
                depth += 1
            elif char in "])}":
                depth -= 1
            if char == "," and depth == 0:
                token = current.strip()
                current = ""
                if token and not token.startswith(("*", "/")):
                    names.append(re.split(r"[:\s=]", token, maxsplit=1)[0])
            else:
                current += char
        documented[name] = names
    return documented


def test_the_api_reference_signatures_parse() -> None:
    documented = _documented_signatures()
    assert {"create_connection", "attach", "detach", "register", "evaluate_measure", "generate_view_sql"} <= set(
        documented
    ), sorted(documented)


@pytest.mark.parametrize(
    "name",
    sorted(_documented_signatures()) or ["<none>"],
)
def test_every_documented_parameter_exists(name: str) -> None:
    """A documented parameter nobody accepts is a ``TypeError`` waiting to happen."""
    documented = _documented_signatures()[name]
    function = getattr(fhir4ds, name, None)
    assert function is not None, f"the reference documents fhir4ds.{name}, which does not exist"
    accepted = set()
    var_keyword = False
    for parameter in inspect.signature(function).parameters.values():
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            var_keyword = True
        accepted.add(parameter.name)
    missing = [param for param in documented if param not in accepted]
    assert var_keyword or not missing, f"{name}() does not accept the documented parameter(s) {missing}"


def test_generate_view_sql_accepts_its_documented_keyword() -> None:
    """The exact call the page showed used to raise TypeError (QA-D11-004)."""
    view = {
        "resource": "Patient",
        "select": [{"column": [{"path": "id", "name": "id"}]}],
    }
    documented = _documented_signatures()["generate_view_sql"]
    kwargs = {param: view for param in documented if param != "source_table"}
    assert "view_definition_or_json" in kwargs
    sql = fhir4ds.generate_view_sql(source_table="resources", **kwargs)
    assert "SELECT" in sql.upper()
    # And the OLD documented name is gone rather than silently accepted.
    with pytest.raises(TypeError):
        fhir4ds.generate_view_sql(view_definition=view)


# ---------------------------------------------------------------------------
# QA-D11-005 — the documented error class is importable where it is documented
# ---------------------------------------------------------------------------


def test_fhirpath_syntax_error_is_importable_from_the_package() -> None:
    assert issubclass(FHIRPathSyntaxError, FHIRPathError)
    assert "FHIRPathSyntaxError" in getattr(fhir4ds.fhirpath, "__all__", [])


def test_the_imported_class_is_the_one_strict_mode_raises() -> None:
    resource = {"resourceType": "Patient", "id": "p1"}
    with pytest.raises(FHIRPathSyntaxError):
        fhir4ds.fhirpath.evaluate(resource, "Patient.name.", options={"strict_mode": True})


# ---------------------------------------------------------------------------
# QA-D11-006 — the generator names the argument it needs
# ---------------------------------------------------------------------------


def test_generate_names_the_argument_instead_of_dereferencing_a_dict() -> None:
    from fhir4ds.viewdef.generator import SQLGenerator
    from fhir4ds.viewdef.parser import parse_view_definition

    view = {"resource": "Patient", "select": [{"column": [{"path": "id", "name": "id"}]}]}
    with pytest.raises(TypeError) as excinfo:
        SQLGenerator().generate(view)
    message = str(excinfo.value)
    assert "view_definition" in message
    assert "dict" in message
    assert "parse_view_definition" in message, message

    # The parsed shape still works, and a wrong non-JSON type is typed too.
    assert "SELECT" in SQLGenerator().generate(parse_view_definition(view)).upper()
    with pytest.raises(TypeError):
        SQLGenerator().generate(42)
