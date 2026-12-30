"""How ``fhir4ds testgen`` resolves includes (FHIR4-197).

A. Unreferenced files in an include directory are not read.
B. An include named by its QUALIFIED identifier resolves like one named unqualified.
C. A REFERENCED include that does not parse fails, naming the file.
D. A REFERENCED include that cannot be found fails, naming what was looked for.
E. The unqualified path is unchanged: exactly the include closure is loaded, from the same files.
"""

from __future__ import annotations

import json
from pathlib import Path

from fhir4ds.cli.main import main
from fhir4ds.testgen import cli

from .conftest import CQL, FHIRHELPERS, PARAMETERS, POPULATIONS, VALUESET, fixtures

QUALIFIED_CQL = CQL.replace(
    "include FHIRHelpers version '4.4.000' called FHIRHelpers",
    "include hl7.fhir.uv.cql.FHIRHelpers version '4.4.000' called FHIRHelpers",
)
assert QUALIFIED_CQL != CQL

EXTRA_LIBRARY = """library ZzzExtra version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Unused": true
"""


def _workspace(tmp_path: Path, *, cql: str = CQL, helper: str | None = None) -> list[str]:
    """The conftest measure on disk; returns the ``coverage`` arguments."""
    (tmp_path / "inc").mkdir()
    (tmp_path / "library.cql").write_text(cql, encoding="utf-8")
    (tmp_path / "inc" / "FHIRHelpers.cql").write_text(
        FHIRHELPERS.read_text(encoding="utf-8") if helper is None else helper, encoding="utf-8"
    )
    (tmp_path / "valuesets.json").write_text(json.dumps(VALUESET), encoding="utf-8")
    for patient_id, fixture in fixtures().items():
        for rid, resource in fixture.items():
            case = tmp_path / "data" / patient_id
            case.mkdir(parents=True, exist_ok=True)
            (case / f"{resource['resourceType']}-{rid}.json").write_text(
                json.dumps(resource), encoding="utf-8"
            )
    return [
        "testgen",
        "coverage",
        "--library",
        str(tmp_path / "library.cql"),
        "--include-dir",
        str(tmp_path / "inc"),
        "--data",
        str(tmp_path / "data"),
        "--valueset",
        str(tmp_path / "valuesets.json"),
        "--parameters",
        json.dumps(PARAMETERS),
        "--populations",
        json.dumps(POPULATIONS),
        "--out",
        str(tmp_path / "coverage.json"),
    ]


def _report(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))


# -- A. unreferenced files are not read ---------------------------------------


def test_unreferenced_unparsable_file_in_include_dir_is_ignored(tmp_path):
    """The us-core-2025 directory holds the negative fixture testE15Passing.cql."""
    args = _workspace(tmp_path)
    (tmp_path / "inc" / "testE15Passing.cql").write_text("/* unterminated", encoding="utf-8")
    assert main(args) == 0
    report = _report(tmp_path)
    assert report["header"]["patients_observed"] == 2
    assert report["errors"] == []


def test_unreferenced_file_is_never_opened_even_if_unreadable(tmp_path):
    """Mode 0: opening it would raise, so exit 0 proves it is not read."""
    args = _workspace(tmp_path)
    locked = tmp_path / "inc" / "Locked.cql"
    locked.write_text("library Locked version '1.0.0'\n", encoding="utf-8")
    locked.chmod(0)
    try:
        assert main(args) == 0
        assert _report(tmp_path)["header"]["patients_observed"] == 2
    finally:
        locked.chmod(0o600)


def test_unreadable_file_fails_when_it_is_the_referenced_include(tmp_path, capsys):
    """The control for the test above: the same mode-0 file, referenced, fails by name."""
    cql = CQL.replace(
        "context Patient", "include Locked version '1.0.0' called Locked\ncontext Patient"
    )
    args = _workspace(tmp_path, cql=cql)
    locked = tmp_path / "inc" / "Locked.cql"
    locked.write_text("library Locked version '1.0.0'\n", encoding="utf-8")
    locked.chmod(0)
    try:
        assert main(args) == 2
    finally:
        locked.chmod(0o600)
    assert str(locked) in capsys.readouterr().err
    assert not (tmp_path / "coverage.json").exists()


def test_only_the_include_closure_is_loaded_not_every_file(tmp_path, monkeypatch):
    """Control for the unqualified path: the includes handed to the evaluator."""
    args = _workspace(tmp_path)
    (tmp_path / "inc" / "ZzzExtra.cql").write_text(EXTRA_LIBRARY, encoding="utf-8")
    seen: list[list[str]] = []
    evaluator: type[cli.RunEvaluator] = cli.RunEvaluator

    class Recorder(evaluator):
        def __init__(self, points, main, includes, **kwargs):
            seen.append([lib.name for lib in includes])
            super().__init__(points, main, includes, **kwargs)

    monkeypatch.setattr(cli, "RunEvaluator", Recorder)
    assert main(args) == 0
    assert seen == [["FHIRHelpers"]]


def test_closure_library_text_is_the_directory_file(tmp_path, monkeypatch):
    """The directory's copy is what is loaded (explicit beats the bundled tier)."""
    args = _workspace(tmp_path)
    marker = FHIRHELPERS.read_text(encoding="utf-8") + "\n// directory-copy marker\n"
    (tmp_path / "inc" / "FHIRHelpers.cql").write_text(marker, encoding="utf-8")
    seen: list[list[str]] = []
    evaluator: type[cli.RunEvaluator] = cli.RunEvaluator

    class Recorder(evaluator):
        def __init__(self, points, main, includes, **kwargs):
            seen.append([lib.text for lib in includes])
            super().__init__(points, main, includes, **kwargs)

    monkeypatch.setattr(cli, "RunEvaluator", Recorder)
    assert main(args) == 0
    assert seen == [[marker]]


# -- B. qualified identifiers -------------------------------------------------


def test_include_named_by_qualified_identifier_resolves(tmp_path):
    """Every us-core-2025 measure: ``include hl7.fhir.uv.cql.FHIRHelpers ...``."""
    args = _workspace(tmp_path, cql=QUALIFIED_CQL)
    assert main(args) == 0
    report = _report(tmp_path)
    assert report["header"]["patients_observed"] == 2
    assert report["errors"] == []


def test_qualified_include_is_transitively_resolved_from_the_directory(tmp_path):
    """A transitive include named by qualified name is found and walked (CMS130: FHIRCommon -> ...)."""
    # FHIRHelpers declares no include, so give this FHIRHelpers copy one, named by qualified identifier.
    helper = FHIRHELPERS.read_text(encoding="utf-8").replace(
        "using FHIR version '4.0.1'",
        "using FHIR version '4.0.1'\ninclude example.Nested version '1.0.0' called Nested",
        1,
    )
    nested = "library Nested version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\ndefine \"N\": 1\n"
    args = _workspace(tmp_path, cql=QUALIFIED_CQL, helper=helper)
    (tmp_path / "inc" / "Nested.cql").write_text(nested, encoding="utf-8")
    assert main(args) == 0
    assert _report(tmp_path)["errors"] == []


# -- C. a referenced include that does not parse ------------------------------


def test_referenced_include_that_does_not_parse_fails_naming_the_file(tmp_path, capsys):
    args = _workspace(tmp_path, helper="/* unterminated block comment")
    assert main(args) == 2  # invalid input, like an unknown population define
    message = capsys.readouterr().err
    assert not (tmp_path / "coverage.json").exists()
    assert "FHIRHelpers.cql" in message
    assert str(tmp_path / "inc" / "FHIRHelpers.cql") in message
    assert "'library'" in message, "names the library whose include is broken"


def test_referenced_transitive_include_that_does_not_parse_fails_naming_its_file(tmp_path, capsys):
    helper = FHIRHELPERS.read_text(encoding="utf-8").replace(
        "using FHIR version '4.0.1'",
        "using FHIR version '4.0.1'\ninclude Broken version '1.0.0' called Broken",
        1,
    )
    args = _workspace(tmp_path, helper=helper)
    (tmp_path / "inc" / "Broken.cql").write_text(
        "library Broken version '1.0.0' /* open", encoding="utf-8"
    )
    assert main(args) == 2  # invalid input, like an unknown population define
    err = capsys.readouterr().err
    assert str(tmp_path / "inc" / "Broken.cql") in err
    assert "'FHIRHelpers'" in err


def test_qualified_reference_to_an_unparsable_file_names_the_file(tmp_path, capsys):
    args = _workspace(tmp_path, cql=QUALIFIED_CQL, helper="/* unterminated")
    assert main(args) == 2  # invalid input, like an unknown population define
    assert "FHIRHelpers.cql" in capsys.readouterr().err


# -- D. a referenced include that cannot be found -----------------------------


def test_referenced_include_that_cannot_be_found_fails_naming_it(tmp_path, capsys):
    cql = CQL.replace(
        "context Patient", "include MissingHelper version '1.0.0' called MH\ncontext Patient"
    )
    args = _workspace(tmp_path, cql=cql)
    assert main(args) == 2  # invalid input, like an unknown population define
    message = capsys.readouterr().err
    assert "MissingHelper" in message and "MissingHelper.cql" in message
    assert str(tmp_path / "inc") in message
    assert not (tmp_path / "coverage.json").exists()


def test_qualified_reference_that_cannot_be_found_names_what_was_looked_for(tmp_path, capsys):
    cql = QUALIFIED_CQL.replace(
        "context Patient", "include example.org.NoSuchLibrary called NoSuch\ncontext Patient"
    )
    args = _workspace(tmp_path, cql=cql)
    assert main(args) == 2  # invalid input, like an unknown population define
    message = capsys.readouterr().err
    assert "example.org.NoSuchLibrary" in message and "NoSuchLibrary.cql" in message
