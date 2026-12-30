"""v0.0.31 Domain 8: a named fixture path that cannot be read is invalid input
(QA-D08-002); the exclusion template is validated and named (QA-D08-003)."""

from __future__ import annotations

import json

from fhir4ds.cli.main import main

from .conftest import POPULATIONS
from .test_testgen_cli import _common, _write, workspace  # noqa: F401 - fixture


def test_a_data_path_that_does_not_exist_is_invalid_input(workspace, capsys):
    code = main(
        [
            "testgen",
            "coverage",
            *_common(workspace),
            "--data",
            str(workspace / "data"),
            "--data",
            str(workspace / "nope"),
        ]
    )
    assert code == 2
    assert f"fixture path not found: {workspace / 'nope'}" in capsys.readouterr().err


def test_a_seed_that_cannot_be_read_is_reported_on_stderr(workspace, capsys):
    broken = next((workspace / "data").glob("*/Observation-*.json"))
    broken.write_text('{"resourceType": "Observation", "id": ', encoding="utf-8")
    code = main(["testgen", "coverage", *_common(workspace)])
    assert code == 0
    error = capsys.readouterr().err
    assert f"skipping unreadable fixture {broken}" in error


def test_an_exclusion_template_that_is_not_an_object_is_invalid_input(workspace, capsys):
    template = workspace / "tpl.json"
    template.write_text('["a"]', encoding="utf-8")
    code = main(
        [
            "testgen",
            "generate",
            *_common(workspace),
            "--out",
            str(workspace / "out"),
            "--exclusion-template",
            str(template),
        ]
    )
    assert code == 2
    error = capsys.readouterr().err
    assert str(template) in error and "must be a FHIR resource object" in error


def test_an_exclusion_template_that_is_not_json_names_the_file(workspace, capsys):
    template = workspace / "tpl.json"
    template.write_text("{not json", encoding="utf-8")
    code = main(
        [
            "testgen",
            "generate",
            *_common(workspace),
            "--out",
            str(workspace / "out"),
            "--exclusion-template",
            str(template),
        ]
    )
    assert code == 2
    assert str(template) in capsys.readouterr().err


def test_an_exclusion_condition_is_accepted(workspace):
    template = workspace / "tpl.json"
    _write(
        template,
        {"resourceType": "Condition", "id": "x", "code": {"text": "excluded"}},
    )
    code = main(
        [
            "testgen",
            "generate",
            *_common(workspace),
            "--out",
            str(workspace / "out"),
            "--exclusion-template",
            str(template),
        ]
    )
    assert code in (0, 1)  # never a traceback; the outcome depends on the seeds


def test_an_output_location_that_cannot_be_written_is_a_run_failure(workspace, capsys):
    """CR2-P-003: exit 2 is for what the user typed on the command line; an I/O
    failure of the run itself is exit 1 in every CLI (ARCH-003)."""
    locked = workspace / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        code = main(["testgen", "coverage", *_common(workspace), "--out", str(locked / "r.json")])
    finally:
        locked.chmod(0o700)
    assert code == 1, capsys.readouterr()
    assert "Permission denied" in capsys.readouterr().err
