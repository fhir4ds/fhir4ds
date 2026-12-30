"""PR119 CR-004 / CR-005 / CR-006 in the workload CLI: an include is looked up
by its declared version, a findings file is refused when it is not about the
replay's snapshot, and ``assess`` requires ``--db``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from fhir4ds.cli import workload as cli
from fhir4ds.cli.workload import main as workload_main
from fhir4ds.workload.identity import file_snapshot_identity

from .test_workload_cli import COMMON, MAIN, _pr119_inputs, _snapshot

OTHER_COMMON = COMMON.replace("version '2.0.0'", "version '1.0.0'").replace(
    "is not null", "= 'finished'")


def sources(tmp_path: Path) -> tuple[Path, Path]:
    """The main library and its include dir under a fresh subdirectory."""
    root = tmp_path / "src"
    libs = root / "libs"
    libs.mkdir(parents=True, exist_ok=True)
    (libs / "Common.cql").write_text(COMMON)
    main_cql = root / "Main.cql"
    main_cql.write_text(MAIN)
    return main_cql, libs.resolve()


def extract(libs: Path) -> tuple[int, dict]:
    main_cql = libs.parent / "Main.cql"
    contract_file = libs.parent / "contract.json"
    code = workload_main([
        "extract", str(main_cql), "--id", "measure-x", "--include-dir", str(libs),
        "--output", str(contract_file),
    ])
    return code, json.loads(contract_file.read_text())


def common(contract: dict) -> dict:
    (library,) = [lib for lib in contract["libraries"] if lib["name"] == "Common"]
    return library


# --- CR-004 ------------------------------------------------------------------------
@pytest.mark.parametrize("layout", ["<Name>-<version>.cql", "<version>/<Name>.cql"])
def test_an_include_is_loaded_by_its_declared_version(tmp_path, capsys, layout: str):
    """``include Common version '2.0.0'`` finds the 2.0.0 text, not the
    unversioned ``Common.cql`` of another version."""
    _, libs = sources(tmp_path)
    (libs / "Common.cql").write_text(OTHER_COMMON)  # version 1.0.0
    if layout == "<Name>-<version>.cql":
        (libs / "Common-2.0.0.cql").write_text(COMMON)
    else:
        (libs / "2.0.0").mkdir()
        (libs / "2.0.0" / "Common.cql").write_text(COMMON)
    code, contract = extract(libs)
    assert code == 0
    assert (common(contract)["version"], common(contract)["declared_version"]) == ("2.0.0", None)
    assert "warning" not in capsys.readouterr().err


def test_a_fallback_to_the_unversioned_file_warns_with_the_declared_version(tmp_path, capsys):
    _, libs = sources(tmp_path)
    (libs / "Common.cql").write_text(OTHER_COMMON)  # version 1.0.0, no 2.0.0 anywhere
    code, contract = extract(libs)
    assert code == 0, "loaded all the same: the engine evaluates it and warns"
    assert (common(contract)["version"], common(contract)["declared_version"]) == ("1.0.0", "2.0.0")
    err = capsys.readouterr().err
    assert "warning" in err and "Common" in err and "2.0.0" in err and str(libs / "Common.cql") in err


def test_an_include_whose_declared_version_names_another_library_is_not_taken(tmp_path):
    """``Common-1.0.0.cql`` is not the 2.0.0 the include asked for."""
    loader = cli._LibraryLoader([tmp_path])
    (tmp_path / "Common-1.0.0.cql").write_text(OTHER_COMMON)
    (tmp_path / "Common.cql").write_text(COMMON)
    assert loader("Common", "2.0.0") == COMMON


def test_the_same_file_for_two_versions_is_the_version_mismatch_the_contract_records(tmp_path):
    loader = cli._LibraryLoader([tmp_path])
    (tmp_path / "Common-1.0.0.cql").write_text(OTHER_COMMON)
    (tmp_path / "Common-2.0.0.cql").write_text(COMMON)
    assert loader("Common", "1.0.0") == OTHER_COMMON and loader("Common", "2.0.0") == COMMON
    assert loader.missing == [] and loader.fallbacks == []


# --- CR-006 ------------------------------------------------------------------------
def test_assess_requires_a_database():
    with pytest.raises(SystemExit) as stop:
        workload_main(["assess", "--contract", "c.json", "--output", "o.json"])
    assert stop.value.code == 2


def test_the_assess_help_no_longer_promises_an_in_memory_default():
    parser = argparse.ArgumentParser(prog="fhir4ds workload")
    cli.configure_parser(parser)
    assert "default: in-memory" not in parser.format_help()


# --- CR-005 ------------------------------------------------------------------------
def findings_file(path: Path, contract_file: Path, snapshot: Path | None, *, input_block: bool = True) -> Path:
    item = {"workload": "measure-x", "version": "1.0.0",
            "requirement_id": json.loads(contract_file.read_text())["requirements"][0]["id"],
            "relevance": "potential"}
    document: dict = {"findings": [
        {"finding_id": "f", "patient_id": "p1", "workloads": json.dumps([item])}]}
    if input_block:
        document["input"] = {"feed": "f", "export_id": "1",
                             "snapshot": file_snapshot_identity(snapshot) if snapshot else None}
    path.write_text(json.dumps(document))
    return path


def replay(tmp_path: Path, libs: Path, main_cql: Path, snapshot: Path, findings: Path) -> int:
    valuesets = tmp_path / "valuesets"
    valuesets.mkdir(exist_ok=True)
    (valuesets / "v.json").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "office", "url": "http://x/vs-office", "version": "1",
        "expansion": {"contains": [{"system": "http://sn", "code": "ov"}]}}))
    edits = tmp_path / "edits.json"
    edits.write_text(json.dumps([{"finding_id": "f", "ops": [
        {"op": "remove_resource", "resource": "Encounter/e1"}]}]))
    return workload_main([
        "replay", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
        "--population", "IP=Population", "--workload-id", "measure-x", "--findings", str(findings),
        "--valuesets", str(valuesets),
        "--edits", str(edits), "--output", str(tmp_path / "impacts.json"),
    ])


def test_replay_accepts_findings_of_its_own_snapshot(tmp_path, capsys):
    snapshot, main_cql, libs, contract_file = _pr119_inputs(tmp_path)
    assert replay(tmp_path, libs, main_cql, snapshot, findings_file(tmp_path / "findings.json", contract_file, snapshot)) == 0
    assert json.loads((tmp_path / "impacts.json").read_text())  # replayed: the impacts were written


def test_replay_refuses_findings_of_another_snapshot(tmp_path, capsys):
    snapshot, main_cql, libs, contract_file = _pr119_inputs(tmp_path)
    other = tmp_path / "other.duckdb"
    _snapshot(other)
    code = replay(tmp_path, libs, main_cql, snapshot,
                  findings_file(tmp_path / "findings.json", contract_file, other))
    assert code == 2
    err = capsys.readouterr().err
    assert "another snapshot" in err and file_snapshot_identity(other)["sha256"] in err
    assert not (tmp_path / "impacts.json").exists()


def test_replay_refuses_findings_that_record_no_input(tmp_path, capsys):
    snapshot, main_cql, libs, contract_file = _pr119_inputs(tmp_path)
    code = replay(tmp_path, libs, main_cql, snapshot,
                  findings_file(tmp_path / "findings.json", contract_file, None, input_block=False))
    assert code == 2
    assert "records no input" in capsys.readouterr().err
    assert not (tmp_path / "impacts.json").exists()


def test_replay_refuses_findings_whose_input_names_no_snapshot(tmp_path, capsys):
    snapshot, main_cql, libs, contract_file = _pr119_inputs(tmp_path)
    code = replay(tmp_path, libs, main_cql, snapshot,
                  findings_file(tmp_path / "findings.json", contract_file, None))
    assert code == 2
    assert "no snapshot" in capsys.readouterr().err
