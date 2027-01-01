"""The CLI input boundary (ARCH-003): entry point x bad input x (message, exit code).

One classifier (``fhir4ds/cli/exit_codes.py``) and one input reader
(``fhir4ds/cli/inputs.py``) serve every entry point; these tests go through
``fhir4ds.cli.main.main`` so the last boundary is exercised too. An exception that
escapes a command fails the test (it would be a traceback for the user), and every
message names the argument or file.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cli import dev, inputs, serve
from fhir4ds.cli.exit_codes import InvalidInputError, exit_code_for, run_phase
from fhir4ds.cli.main import main
from fhir4ds.operations.tests.fixtures import (
    MATRIX_LIBRARY,
    MATRIX_RESOURCES,
    write_matrix_fixture,
)


def _run(argv: list[str]) -> int:
    """``main(argv)``; argparse's own exit (an unknown option) is its code."""
    try:
        return main(argv)
    except SystemExit as exc:
        assert isinstance(exc.code, int)
        return exc.code


def _assert(capsys, code: int, expected: int, *needles: str) -> str:
    err = capsys.readouterr().err
    assert code == expected, err
    assert "Traceback" not in err, err
    for needle in needles:
        assert needle in err, (needle, err)
    return err


def _library(tmp_path: Path) -> Path:
    path = tmp_path / "MatrixSimple.cql"
    path.write_text(MATRIX_LIBRARY, encoding="utf-8")
    return path


# -- the classifier table (QA-D08-003) --------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        InvalidInputError("--x: bad"),
        ValueError("bad config"),
        TypeError("wrong type"),
        json.JSONDecodeError("Expecting value", "x", 0),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        FileNotFoundError("no such file"),
        NotADirectoryError("a file where a directory was named"),
        IsADirectoryError("a directory where a file was named"),
        FileExistsError(17, "File exists", "store"),
    ],
)
def test_input_phase_errors_exit_2(exc):
    assert exit_code_for(exc) == 2


@pytest.mark.parametrize(
    "exc",
    [
        duckdb.InternalException("INTERNAL Error"),
        duckdb.BinderException("Binder Error"),
        duckdb.InvalidInputException("Invalid Input Error"),
        duckdb.IOException("IO Error: No space left on device"),
        KeyError("column"),
        MemoryError(),
        ValueError("raised while the command ran"),
        RuntimeError("raised while the command ran"),
        PermissionError(13, "Permission denied", "/locked/out/report.json"),
        FileExistsError(17, "File exists", "out-dir"),
    ],
)
def test_run_phase_engine_and_code_errors_exit_1(exc):
    with run_phase():
        assert exit_code_for(exc) == 1


def test_run_phase_keeps_a_path_the_user_named_as_input():
    with run_phase():
        assert exit_code_for(FileNotFoundError("gone")) == 2
        assert exit_code_for(IsADirectoryError(21, "Is a directory", "x")) == 2
        assert exit_code_for(PermissionError(13, "Permission denied", __file__)) == 2


def test_run_phase_is_reset_on_the_way_out():
    with pytest.raises(RuntimeError), run_phase():
        raise RuntimeError("boom")
    assert exit_code_for(ValueError("input again")) == 2


# -- cql translate / evaluate (QA-D08-002, D20-008, D20-009, D20-011, D08-009) --


def test_translate_library_is_a_directory(capsys, tmp_path):
    _assert(capsys, _run(["cql", "translate", str(tmp_path)]), 2, "library", str(tmp_path),
            "is a directory")


def test_translate_library_unreadable(capsys, tmp_path):
    lib = _library(tmp_path)
    lib.chmod(0)
    try:
        _assert(capsys, _run(["cql", "translate", str(lib)]), 2, "library", str(lib))
    finally:
        lib.chmod(0o600)


def test_translate_library_not_utf8_names_the_file(capsys, tmp_path):
    lib = tmp_path / "bad.cql"
    lib.write_bytes(b"library \xff L")
    _assert(capsys, _run(["cql", "translate", str(lib)]), 2, "library", str(lib), "not UTF-8")


def test_translate_include_dir_missing_or_a_file(capsys, tmp_path):
    lib = _library(tmp_path)
    missing = tmp_path / "nope"
    _assert(capsys, _run(["cql", "translate", str(lib), "--include-dir", str(missing)]), 2,
            "--include-dir", str(missing), "not a directory")
    _assert(capsys, _run(["cql", "translate", str(lib), "--include-dir", str(lib)]), 2,
            "--include-dir", str(lib), "not a directory")


def test_translate_sql_out_refuses_the_library(capsys, tmp_path):
    lib = _library(tmp_path)
    before = lib.read_bytes()
    _assert(capsys, _run(["cql", "translate", str(lib), "--sql-out", str(lib)]), 2,
            "--sql-out", str(lib), "is also an input")
    assert lib.read_bytes() == before


def test_translate_sql_out_refuses_an_include(capsys, tmp_path):
    lib = _library(tmp_path)
    includes = tmp_path / "inc"
    includes.mkdir()
    (includes / "Other.cql").write_text("library Other version '1'\n")
    target = includes / "Other.cql"
    _assert(capsys, _run(["cql", "translate", str(lib), "--include-dir", str(includes),
                          "--sql-out", str(target)]), 2, "--sql-out", "is also an input")


def test_translate_sql_out_directory_and_unwritable(capsys, tmp_path):
    lib = _library(tmp_path)
    _assert(capsys, _run(["cql", "translate", str(lib), "--sql-out", str(tmp_path)]), 2,
            "--sql-out", str(tmp_path))
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        target = locked / "out.sql"
        _assert(capsys, _run(["cql", "translate", str(lib), "--sql-out", str(target)]), 1)
    finally:
        locked.chmod(0o700)


# -- the dataset (QA-D08-005, D20-014, D08-009) ------------------------------


def _evaluate(capsys, library: str, argv: list[str]) -> tuple[int, dict, str]:
    code = _run(["cql", "evaluate", library, *argv])
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err, captured.err
    payload = json.loads(captured.out) if captured.out.strip() else {}
    return code, payload, captured.err


def test_evaluate_directory_of_json_resources(capsys, tmp_path):
    directory = tmp_path / "patients"
    directory.mkdir()
    for resource in MATRIX_RESOURCES:
        (directory / f"{resource['id']}.json").write_text(json.dumps(resource))
    fixture = write_matrix_fixture(tmp_path / "fx")
    code, payload, _ = _evaluate(capsys, fixture["library"], ["--data", str(directory)])
    assert code == 0, payload
    assert payload["ok"] is True and payload["patient_count"] == 3, payload
    assert sorted(r["Initial Population"] for r in payload["rows"]) == [False, True, True]


def test_evaluate_directory_of_bundles(capsys, tmp_path):
    directory = tmp_path / "bundles"
    directory.mkdir()
    bundle = {"resourceType": "Bundle", "type": "collection",
              "entry": [{"resource": r} for r in MATRIX_RESOURCES]}
    (directory / "all.json").write_text(json.dumps(bundle))
    fixture = write_matrix_fixture(tmp_path / "fx")
    code, payload, _ = _evaluate(capsys, fixture["library"], ["--data", str(directory)])
    assert code == 0, payload
    assert payload["ok"] is True and payload["patient_count"] == 3, payload
    assert sorted(r["Initial Population"] for r in payload["rows"]) == [False, True, True]


def test_evaluate_empty_directory_is_invalid_input(capsys, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    fixture = write_matrix_fixture(tmp_path / "fx")
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", str(empty)])
    assert code == 2 and "--data" in err and str(empty) in err and "no resource files found" in err


def test_evaluate_missing_data_path_is_invalid_input(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    missing = tmp_path / "nope.ndjson"
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", str(missing)])
    assert code == 2 and f"--data {missing}: not found" in err, err


def test_evaluate_mixed_kinds_are_refused_with_both_named(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    single = tmp_path / "one.json"
    single.write_text(json.dumps(MATRIX_RESOURCES[0]))
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", fixture["ndjson"],
                                                         "--data", str(single)])
    assert code == 2 and "--data cannot mix" in err and "NDJSON" in err and "resource" in err, err


def test_evaluate_bad_data_and_valueset_files_are_named(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", str(bad)])
    assert code == 2 and f"--data file {bad}: not valid JSON" in err, err
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", fixture["ndjson"],
                                                         "--valueset", str(bad)])
    assert code == 2 and f"--valueset {bad}: not valid JSON" in err, err


# -- verify (QA-D08-002, D20-008, D20-009, D20-010) -------------------------


def test_verify_library_is_a_directory(capsys, tmp_path):
    _assert(capsys, _run(["verify", "--library", str(tmp_path)]), 2, "library", str(tmp_path),
            "is a directory")


def test_verify_missing_library_names_it(capsys, tmp_path):
    _assert(capsys, _run(["verify", "--library", str(tmp_path / "nope.cql")]), 2,
            "not found", "nope.cql")


def test_verify_tests_directory_is_invalid_input(capsys, tmp_path):
    lib = _library(tmp_path)
    _assert(capsys, _run(["verify", "--library", str(lib), "--tests", str(tmp_path)]), 2,
            "--tests", str(tmp_path))


def test_verify_evidence_cannot_be_the_library(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    before = Path(fixture["library"]).read_bytes()
    _assert(capsys, _run(["verify", "--library", fixture["library"], "--data", fixture["ndjson"],
                         "--evidence", fixture["library"]]), 2, "--evidence", "is also an input")
    assert Path(fixture["library"]).read_bytes() == before


def test_verify_evidence_cannot_be_the_baseline(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    same = tmp_path / "ev.json"
    same.write_text("{}", encoding="utf-8")
    _assert(capsys, _run(["verify", "--library", fixture["library"], "--data", fixture["ndjson"],
                         "--baseline", str(same), "--evidence", str(same)]), 2,
            "--evidence", "is also an input", "ev.json")
    assert same.read_text(encoding="utf-8") == "{}"


def test_verify_evidence_directory_is_invalid_input(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    _assert(capsys, _run(["verify", "--library", fixture["library"], "--data", fixture["ndjson"],
                         "--evidence", str(tmp_path)]), 2, "--evidence", str(tmp_path))


def test_verify_has_no_unenforced_timeout_option(capsys):
    """QA-D20-010: the option was echoed but never enforced; it is gone."""
    assert _run(["verify", "--help"]) == 0
    assert "--timeout-seconds" not in capsys.readouterr().out
    assert _run(["verify", "--library", "x", "--timeout-seconds", "5"]) == 2


# -- serve (QA-D08-004, D20-009) ---------------------------------------------


def _loaded(path: Path, expected: int) -> None:
    from fhir4ds.cql.loader import FHIRDataLoader

    connection = duckdb.connect()
    try:
        loader = FHIRDataLoader(connection)
        assert serve._load_path(loader, path) == expected
        count = connection.execute("SELECT count(*) FROM resources").fetchone()[0]
    finally:
        connection.close()
    assert count == expected


def test_serve_loads_a_two_line_ndjson_file(tmp_path):
    path = tmp_path / "pts.ndjson"
    path.write_text("".join(json.dumps(r) + "\n" for r in MATRIX_RESOURCES))
    _loaded(path, 3)


def test_serve_loads_a_jsonl_file_and_a_bundle(tmp_path):
    jsonl = tmp_path / "pts.jsonl"
    jsonl.write_text("".join(json.dumps(r) + "\n" for r in MATRIX_RESOURCES))
    _loaded(jsonl, 3)
    bundle = tmp_path / "b.json"
    bundle.write_text(json.dumps({"resourceType": "Bundle", "type": "collection",
                                  "entry": [{"resource": r} for r in MATRIX_RESOURCES]}))
    _loaded(bundle, 3)


def test_serve_loads_a_directory(tmp_path):
    directory = tmp_path / "dir"
    directory.mkdir()
    (directory / "a.json").write_text(json.dumps(MATRIX_RESOURCES[0]))
    (directory / "b.ndjson").write_text(json.dumps(MATRIX_RESOURCES[1]) + "\n")
    _loaded(directory, 2)


def test_serve_resources_and_log_config_that_are_not_there(capsys, tmp_path):
    missing = tmp_path / "nope.ndjson"
    _assert(capsys, _run(["serve", "--resources", str(missing), "--port", "0"]), 2,
            "--resources", str(missing), "not found")
    _assert(capsys, _run(["serve", "--log-config", str(tmp_path), "--port", "0"]), 2,
            "--log-config", str(tmp_path), "not a file")


def test_serve_database_that_is_not_a_database(capsys, tmp_path):
    not_db = tmp_path / "x.duckdb"
    not_db.write_bytes(b"this is not a duckdb file")
    _assert(capsys, _run(["serve", "--database", str(not_db), "--port", "0"]), 1, "fhir4ds serve")


# -- dev (QA-D20-006, QA-D20-007) --------------------------------------------


def _dev_args(path: Path, port: int):
    import argparse

    parser = argparse.ArgumentParser()
    dev.configure_parser(parser)
    return parser.parse_args([str(path), "--port", str(port), "--no-open"])


def test_dev_missing_or_file_workspace_exits_2(capsys, tmp_path):
    missing = tmp_path / "nope"
    assert dev.run(_dev_args(missing, 0)) == 2
    assert f"workspace {missing} is not a directory" in capsys.readouterr().err
    a_file = tmp_path / "f"
    a_file.write_text("x")
    assert dev.run(_dev_args(a_file, 0)) == 2
    assert f"workspace {a_file} is not a directory" in capsys.readouterr().err


def test_dev_busy_port_exits_2(capsys, tmp_path):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        assert dev.run(_dev_args(tmp_path, listener.getsockname()[1])) == 2
    finally:
        listener.close()
    err = capsys.readouterr().err
    assert "already in use" in err and "Traceback" not in err, err


# -- main (QA-D20-012, QA-D20-013) -------------------------------------------


def test_claims_without_a_subcommand_prints_its_usage(capsys):
    assert _run(["claims"]) == 2
    assert "usage:" in capsys.readouterr().err


def test_version_flag(capsys):
    import fhir4ds

    assert _run(["--version"]) == 0
    assert f"fhir4ds {fhir4ds.__version__}" in capsys.readouterr().out


def test_no_command_prints_help(capsys):
    assert _run([]) == 2
    assert "usage:" in capsys.readouterr().out


# -- dqm and package (QA-D08-002, D20-009) -----------------------------------


def test_dqm_config_that_is_a_directory(capsys, tmp_path):
    _assert(capsys, _run(["dqm", "run", "--config", str(tmp_path)]), 2, "--config", str(tmp_path))


def _dqm_run_args() -> list[str]:
    return ["dqm", "run", "--measure", "m.json", "--source", "pts.ndjson", "--output", "out"]


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError(13, "Permission denied", "/locked/out"),  # an unwritable output dir
        duckdb.InternalException("INTERNAL Error"),
        duckdb.BinderException("Binder Error"),
    ],
)
def test_dqm_run_phase_failures_exit_1_without_a_traceback(monkeypatch, capsys, exc):
    from fhir4ds.cli import dqm as dqm_cli

    def failing(config):
        raise exc

    monkeypatch.setattr(dqm_cli, "run_batch", failing, raising=False)
    _assert(capsys, _run(_dqm_run_args()), 1, "fhir4ds dqm")


def test_dqm_config_errors_stay_invalid_input(monkeypatch, capsys):
    from fhir4ds.cli import dqm as dqm_cli
    from fhir4ds.dqm.config import DQMConfigError

    def failing(config):
        raise DQMConfigError("period.end: not a date")

    monkeypatch.setattr(dqm_cli, "run_batch", failing, raising=False)
    _assert(capsys, _run(_dqm_run_args()), 2, "period.end: not a date")


def test_package_store_that_is_a_file(capsys, tmp_path):
    store = tmp_path / "store"
    store.write_text("not a store")
    _assert(capsys, _run(["package", "resolve", "Demo#1", "--offline", "--store", str(store)]),
            2, "fhir4ds package", str(store))


def test_workload_extract_cql_parse_error_is_input(capsys, tmp_path):
    bad = tmp_path / "bad.cql"
    bad.write_text("library Unterminated version '1\n")
    _assert(capsys, _run(["workload", "extract", str(bad), "--id", "W",
                         "--output", str(tmp_path / "o.json")]), 2, "fhir4ds workload")


# -- the JSON-envelope adapters (REV2C-004) ----------------------------------
#
# ARCH-003 has one rule for every entry point: a CQL text that does not parse
# is user input (2). `cql`, `verify` and `fhirpath` still answer with the JSON
# envelope on stdout; only the code follows the classifier.


def _broken_library(tmp_path: Path) -> Path:
    path = tmp_path / "Broken.cql"
    path.write_text("library Broken\ndefine :", encoding="utf-8")
    return path


def test_translate_cql_parse_error_is_input_and_keeps_the_envelope(capsys, tmp_path):
    code = _run(["cql", "translate", str(_broken_library(tmp_path))])
    captured = capsys.readouterr()
    assert code == 2
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["diagnostics"][0]["code"] == "parse_error"
    assert "Traceback" not in captured.err


def test_evaluate_cql_parse_error_is_input_and_keeps_the_envelope(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    code = _run(["cql", "evaluate", str(_broken_library(tmp_path)),
                 "--data", fixture["ndjson"]])
    captured = capsys.readouterr()
    assert code == 2
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["diagnostics"][0]["code"] == "parse_error"


def test_verify_cql_parse_error_is_input_and_keeps_the_envelope(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    code = _run(["verify", "--library", str(_broken_library(tmp_path)),
                 "--data", fixture["ndjson"]])
    captured = capsys.readouterr()
    assert code == 2
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["diagnostics"][0]["code"] == "parse_error"


def test_translate_missing_include_is_input(capsys, tmp_path):
    """A library the text includes and no `--include-dir` names is the user's input."""
    lib = tmp_path / "Needs.cql"
    lib.write_text("library Needs version '1'\ninclude Missing called M\n", encoding="utf-8")
    code = _run(["cql", "translate", str(lib)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2 and payload["ok"] is False


def test_translate_an_existing_unwritable_sql_out_exits_1(capsys, tmp_path):
    """A refused write is a failure of the run, whatever the target's existence."""
    lib = _library(tmp_path)
    target = tmp_path / "out.sql"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o444)
    try:
        _assert(capsys, _run(["cql", "translate", str(lib), "--sql-out", str(target)]), 1)
    finally:
        target.chmod(0o644)


# -- the dataset directory and document classification (REV2C-005) ------------


def test_a_directory_with_ndjson_and_json_contributes_the_ndjson(capsys, tmp_path):
    """A directory is one kind: its line-delimited files; a `.json` beside them
    is not read."""
    fixture = write_matrix_fixture(tmp_path / "fx")
    directory = tmp_path / "data"
    directory.mkdir()
    (directory / "q.ndjson").write_text(Path(fixture["ndjson"]).read_text(encoding="utf-8"), encoding="utf-8")
    (directory / "manifest.json").write_text('{"files": ["q.ndjson"]}', encoding="utf-8")
    code, payload, _ = _evaluate(capsys, fixture["library"], ["--data", str(directory)])
    assert code == 0, payload
    assert payload["ok"] is True and payload["patient_count"] == 3, payload
    assert payload["ok"] is True and payload["patient_count"] == 3, payload


def test_a_directory_of_json_files_classifies_each(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    directory = tmp_path / "patients"
    directory.mkdir()
    for i, resource in enumerate(MATRIX_RESOURCES):
        (directory / f"{i}.json").write_text(json.dumps(resource), encoding="utf-8")
    code, payload, _ = _evaluate(capsys, fixture["library"], ["--data", str(directory)])
    assert code == 0, payload
    assert payload["ok"] is True and payload["patient_count"] == 3, payload


def test_a_directory_of_json_files_names_the_one_that_is_not_a_resource(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    directory = tmp_path / "patients"
    directory.mkdir()
    (directory / "a.json").write_text(json.dumps(MATRIX_RESOURCES[0]), encoding="utf-8")
    (directory / "notes.json").write_text('{"note": "x"}', encoding="utf-8")
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", str(directory)])
    assert code == 2 and f"--data file {directory / 'notes.json'}: not a FHIR resource" in err, err


def test_a_directory_with_bad_json_names_the_file(capsys, tmp_path):
    fixture = write_matrix_fixture(tmp_path / "fx")
    directory = tmp_path / "patients"
    directory.mkdir()
    (directory / "bad.json").write_text("{not json", encoding="utf-8")
    code, _, err = _evaluate(capsys, fixture["library"], ["--data", str(directory)])
    assert code == 2 and f"--data file {directory / 'bad.json'}: not valid JSON" in err, err


def test_directory_help_states_the_rule():
    import argparse

    from fhir4ds.cli import cql

    parser = argparse.ArgumentParser()
    cql.configure_parser(parser)
    action = next(a for a in parser._actions if hasattr(a, "choices") and a.choices)
    evaluate = action.choices["evaluate"]
    action = next(a for a in evaluate._actions if a.dest == "data")
    assert "contributes its NDJSON" in action.help and "only when" in action.help


class TestDocumentHead:
    """``inputs._document_head`` reads the top-level keys from the head only."""

    @staticmethod
    def _kind(text: str, tmp_path: Path) -> str:
        path = tmp_path / "doc.json"
        path.write_text(text, encoding="utf-8")
        return inputs._document_kind(path)

    def test_bundle_is_not_parsed(self, tmp_path, monkeypatch):
        path = tmp_path / "b.json"
        path.write_text('{"resourceType": "Bundle", "entry": []}', encoding="utf-8")
        monkeypatch.setattr(inputs, "read_json", lambda *a: pytest.fail("whole-file parse"))
        assert inputs._document_kind(path) == "bundle"

    @pytest.mark.parametrize("text", [
        '\ufeff  {\n "resourceType": "Bundle", "entry": []}',
        '{"type": "collection", "resourceType": "Bundle"}',
        '{"meta": {"resourceType": "Patient"}, "entry": [{"resource": {}}]}',
        '{"id": "b", "resourceType": "Bundle", "entry": [{"resource": {"id": "x"}}]}',
        '{"resourceType":"Bundle","entry":[{"resource":{"resourceType":"Patient"}}]}',
    ])
    def test_bundle_shapes(self, tmp_path, text):
        assert self._kind(text, tmp_path) == "bundle"

    @pytest.mark.parametrize("text", [
        '{"resourceType": "Patient", "id": "p1"}',
        '{"id": "p1", "contained": [{"resourceType": "Observation"}], "resourceType": "Patient"}',
        '{"text": "a \\"quoted\\" } bracket", "resourceType": "Patient"}',
        '{"a": [1, {"b": null}], "b": true, "c": 1.5e3, "resourceType": "Patient"}',
    ])
    def test_resource_shapes(self, tmp_path, text):
        assert self._kind(text, tmp_path) == "resource"

    def test_head_exhausted_falls_back_to_the_whole_document(self, tmp_path):
        filler = json.dumps({"note": "x" * inputs._HEAD_BYTES})
        text = '{"meta": ' + filler + ', "resourceType": "Bundle"}'
        assert self._kind(text, tmp_path) == "bundle"

    @pytest.mark.parametrize("text", ["[1, 2]", '{"id": "p"}', "null"])
    def test_not_a_resource(self, tmp_path, text):
        with pytest.raises(InvalidInputError, match="not a FHIR resource"):
            self._kind(text, tmp_path)
