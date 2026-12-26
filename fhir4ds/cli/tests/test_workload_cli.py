"""Tests for ``fhir4ds workload`` (extract, assess) and the reporting ``--workload``."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

import fhir4ds.cli.main as cli_main
from fhir4ds.cli.workload import main as workload_main

REPO_ROOT = Path(__file__).resolve().parents[3]

MAIN = """library Main version '1.0.0'
using FHIR version '4.0.1'
include Common version '2.0.0' called Common
valueset "Office Visit": 'http://x/vs-office'
context Patient
define "Visits": [Encounter: type in "Office Visit"] E
  where Common.IsFinished(E) and E.status = 'finished'
define "Population": exists "Visits"
"""

COMMON = """library Common version '2.0.0'
using FHIR version '4.0.1'
context Patient
define function IsFinished(encounter Encounter): encounter.status is not null
"""


def _snapshot(path: Path) -> None:
    rows = [
        ("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": "finished",
                             "type": [{"coding": [{"system": "http://sn", "code": "ov"}]}]}, "p1"),
        ("e2", "Encounter", {"resourceType": "Encounter", "id": "e2", "status": "planned"}, "p2"),
        # the population SQL counts a patient per Patient resource
        ("p1", "Patient", {"resourceType": "Patient", "id": "p1"}, "p1"),
        ("p2", "Patient", {"resourceType": "Patient", "id": "p2"}, "p2"),
    ]
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
        db.executemany(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [(rid, kind, json.dumps(resource), pat) for rid, kind, resource, pat in rows],
        )


def _sources(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "libs").mkdir()
    (tmp_path / "libs" / "Common.cql").write_text(COMMON)
    main_cql = tmp_path / "Main.cql"
    main_cql.write_text(MAIN)
    return main_cql, (tmp_path / "libs").resolve()


def test_extract_then_assess_then_report_in_a_temporary_directory(tmp_path, monkeypatch):
    main_cql, libs = _sources(tmp_path)
    contract_file = tmp_path / "out" / "contract.json"
    assert cli_main.main([
        "workload", "extract", str(main_cql), "--id", "measure-x", "--kind", "measure",
        "--population", "IP=Population", "--include-dir", str(libs), "--output", str(contract_file),
        "--listing", str(tmp_path / "out" / "requirements.md"),
    ]) == 0
    listing = (tmp_path / "out" / "requirements.md").read_text()
    assert "## IP" in listing and 'valueset "Office Visit" (http://x/vs-office)' in listing
    contract = json.loads(contract_file.read_text())
    assert all(f"requirement `{r['id']}`" in listing for r in contract["requirements"])
    assert contract["schema_version"] == "3"
    assert contract["workload"] == {
        "id": "measure-x", "version": "1.0.0", "canonical": None, "kind": "measure",
        "library_name": "Main",
    }
    kinds = {(r["kind"], r["resource_type"]) for r in contract["requirements"]}
    assert ("resource", "Encounter") in kinds and ("predicate", "Encounter") in kinds
    assert all(dep["population"] in (None, "IP") for r in contract["requirements"] for dep in r["dependency"])
    assert contract_file.read_text() == contract_file.read_text().strip("\n") + "\n"

    snapshot = tmp_path / "snapshot.duckdb"
    _snapshot(snapshot)
    valuesets = tmp_path / "valuesets"
    valuesets.mkdir()
    (valuesets / "ValueSet-office.json").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "office", "url": "http://x/vs-office", "version": "1",
        "expansion": {"contains": [{"system": "http://sn", "code": "ov"}]},
    }))
    assessment_file = tmp_path / "out" / "assessment.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot),
        "--valuesets", str(valuesets), "--output", str(assessment_file),
    ]) == 0
    assessment = json.loads(assessment_file.read_text())
    assert assessment["contract"] == contract
    statuses = {row["status"] for row in assessment["requirements"]}
    assert "unavailable" not in statuses
    valueset_rows = [row for row in assessment["requirements"] if row["requirement"]["kind"] == "terminology"]
    assert valueset_rows[0]["matching_records"] == 1 and valueset_rows[0]["matching_patients"] == ["p1"]
    status_rows = [row for row in assessment["requirements"]
                   if row["requirement"]["kind"] == "predicate"
                   and row["requirement"]["element_path"] == "status"]
    assert status_rows and status_rows[0]["matching_records"] == 1

    output = tmp_path / "report"
    from fhir4ds.piqi.reporting import main as reporting_main

    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps([
        {"rule": "encounter-status", "resource_type": "Encounter", "field": "$.status",
         "owner": "registry", "action": "Verify", "allowed": ["planned"]},
    ]))  # e1 (finished) is the finding
    monkeypatch.setattr(sys, "argv", [
        "reporting", str(snapshot), str(output), "--feed", "f", "--export-id", "1",
        "--checks", str(checks), "--workload", str(assessment_file),
    ])
    reporting_main()
    assert (output / "workload_coverage.csv").exists()
    with (output / "findings.csv").open() as file:
        findings = list(csv.DictReader(file))
    assert [row["resource"] for row in findings] == ["Encounter/e1"]
    relevance = {item["requirement_id"]: item["relevance"] for item in json.loads(findings[0]["workloads"])}
    status_requirement = status_rows[0]["requirement"]["id"]
    assert relevance[status_requirement] == "potential"  # e1 satisfies the status requirement
    with duckdb.connect(str(snapshot), read_only=True) as db:
        assert db.execute("SHOW TABLES").fetchall() == [("resources",)]  # the snapshot is untouched


def test_assess_reports_unavailable_inputs_with_exit_code_1(tmp_path, capsys):
    main_cql, libs = _sources(tmp_path)
    contract_file = tmp_path / "contract.json"
    assert workload_main([
        "extract", str(main_cql), "--id", "w", "--include-dir", str(libs), "--output", str(contract_file),
    ]) == 0
    assessment_file = tmp_path / "assessment.json"
    assert workload_main([
        "assess", "--contract", str(contract_file), "--db", str(tmp_path / "missing.duckdb"),
        "--output", str(assessment_file),
    ]) == 2  # the snapshot must exist
    assert "fhir4ds workload:" in capsys.readouterr().err

    snapshot = tmp_path / "snapshot.duckdb"
    _snapshot(snapshot)
    assert workload_main([
        "assess", "--contract", str(contract_file), "--db", str(snapshot), "--output", str(assessment_file),
    ]) == 1  # the value set is not loaded
    assessment = json.loads(assessment_file.read_text())
    reasons = {item["reason"] for row in assessment["requirements"] for item in row["unavailable_inputs"]}
    assert "valueset_not_loaded" in reasons
    assert "unavailable" in capsys.readouterr().out
    assert workload_main([
        "extract", str(main_cql), "--id", "w", "--include-dir", str(libs),
        "--population", "IP", "--output", str(tmp_path / "c2.json"),
    ]) == 2
    assert "LABEL=DEFINITION" in capsys.readouterr().err
    assert not (tmp_path / "c2.json").exists()


def test_module_form_and_top_level_import_stay_cheap():
    env = {"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"}
    # ``import fhir4ds`` must not pay for the workload package (the root
    # AGENTS.md rule: lazy imports for heavy subpackages); it is a separate
    # assertion that the package itself imports from the top level
    code = "import sys; import fhir4ds; print('fhir4ds.workload' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    assert out.stdout.strip() == "False"
    code = "import fhir4ds; print(fhir4ds.__version__); import fhir4ds.workload as w; print(sorted(w.__all__))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    exported = out.stdout.splitlines()[-1]
    assert "assess_workload" in exported and "extract_workload" in exported and "contract_from_dict" in exported
    out = subprocess.run(
        [sys.executable, "-m", "fhir4ds.workload", "--help"], capture_output=True, text=True, check=True, env=env,
    )
    assert "extract" in out.stdout and "assess" in out.stdout
    out = subprocess.run(
        [sys.executable, "-m", "fhir4ds.cli", "workload", "extract", "--help"],
        capture_output=True, text=True, check=True, env=env,
    )
    assert "--include-dir" in out.stdout


def test_baseline_assess_report_and_replay_end_to_end(tmp_path, capsys, monkeypatch):
    import hashlib

    main_cql, libs = _sources(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _snapshot(snapshot)
    before = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    valuesets = tmp_path / "valuesets"
    valuesets.mkdir()
    (valuesets / "ValueSet-office.json").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "office", "url": "http://x/vs-office", "version": "1",
        "expansion": {"contains": [{"system": "http://sn", "code": "ov"}]},
    }))
    measure = [
        "workload", "baseline", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
        "--population", "IP=Population", "--workload-id", "measure-x", "--valuesets", str(valuesets),
        "--output", str(tmp_path / "baseline.json"),
    ]
    assert cli_main.main(measure) == 0
    baseline = json.loads((tmp_path / "baseline.json").read_text())
    assert {key: baseline[key] for key in ("populations", "flags")} == {
        "populations": ["IP"], "flags": {"p1": {"IP": True}, "p2": {"IP": False}}}
    assert cli_main.main(["workload", "baseline", str(main_cql), "--db", str(snapshot),
                         "--population", "IP", "--workload-id", "measure-x",
                         "--output", str(tmp_path / "b2.json")]) == 2
    assert "LABEL=DEFINITION" in capsys.readouterr().err
    # a referenced value set nobody loaded is unknown membership: exit 2, the URL named
    unloaded = ["workload", "baseline", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
                "--population", "IP=Population", "--workload-id", "measure-x",
                "--output", str(tmp_path / "b3.json")]
    assert cli_main.main(unloaded) == 2
    assert "http://x/vs-office" in capsys.readouterr().err
    assert not (tmp_path / "b3.json").exists()
    assert cli_main.main([*unloaded, "--allow-unloaded-valuesets"]) == 0
    accepted = json.loads((tmp_path / "b3.json").read_text())
    assert set(accepted["flags"]) == {"p1", "p2"}  # accepted, so the baseline is written

    # the assessment carries the baseline; the report says who is in the population
    contract_file = tmp_path / "contract.json"
    # the contract the baseline evaluated: same CQL, includes and populations (its
    # hash is in the baseline's identity envelope), same value-set files
    assert cli_main.main([
        "workload", "extract", str(main_cql), "--id", "measure-x", "--include-dir", str(libs),
        "--population", "IP=Population", "--output", str(contract_file),
    ]) == 0
    assert json.loads(contract_file.read_text())["contract_hash"] == baseline["identity"]["contract_hash"]
    assessment_file = tmp_path / "assessment.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot),
        "--valuesets", str(valuesets), "--baseline", str(tmp_path / "baseline.json"),
        "--output", str(assessment_file),
    ]) == 0  # the same value-set files as the baseline: nothing is unavailable
    assessment = json.loads(assessment_file.read_text())
    assert assessment["population_flags"] == baseline
    assert assessment["identity"] == {**baseline["identity"], "populations": None}
    assert json.loads(assessment_file.read_text())["schema_version"] == "2"
    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps([
        {"rule": "encounter-status", "resource_type": "Encounter", "field": "$.status",
         "owner": "registry", "action": "Verify", "allowed": ["planned"]},
    ]))  # e1 (finished, patient p1, in the population) is the finding
    output = tmp_path / "report"
    from fhir4ds.piqi.reporting import main as reporting_main

    def report(*extra: str) -> None:
        monkeypatch.setattr(sys, "argv", [
            "reporting", str(snapshot), str(output), "--feed", "f", "--export-id", "1",
            "--checks", str(checks), "--workload", str(assessment_file), *extra,
        ])
        reporting_main()

    report()
    document = json.loads((output / "findings.json").read_text())
    assert document["input"] == {
        "feed": "f", "export_id": "1",
        "snapshot": {**assessment["identity"]["snapshot"]},
    }  # the report names the input the assessment was bound to (PR119-CR-005)
    (finding,) = document["findings"]
    assert finding["patient_id"] == "p1" and finding["measure_impact"] == "undetermined"
    items = json.loads(finding["workloads"])
    status_item = next(i for i in items if i["kind"] == "predicate")
    assert status_item["membership"] == {"IP": "in_population"}
    assert "membership" in (output / "index.html").read_text()

    # replay: the finding's edit moves the population flag; a second finding-less
    # edit outside the vocabulary is undetermined and makes the exit code 1
    edits = tmp_path / "edits.json"
    impacts = tmp_path / "impacts.json"
    replay = [
        "workload", "replay", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
        "--population", "IP=Population", "--workload-id", "measure-x", "--valuesets", str(valuesets),
        "--findings", str(output / "findings.json"),
        "--edits", str(edits), "--workload-id", "measure-x", "--output", str(impacts),
        "--baseline-out", str(tmp_path / "baseline-again.json"),
    ]
    edits.write_text(json.dumps([{"finding_id": finding["finding_id"], "ops": [
        {"op": "remove_resource", "resource": "Encounter/e1"}]}]))
    assert cli_main.main(replay) == 0
    document = json.loads(impacts.read_text())
    assert document["schema_version"] == "2"  # IMPACTS.json is the version-2 file (FHIR4-191)
    result = document["impacts"]
    assert result == {finding["finding_id"]: {
        "state": "replay_confirmed", "before": {"IP": True}, "after": {"IP": False},
        # the keys schema 2 adds beside the four legacy ones
        "source": "finding", "category": "confirmed", "edit_basis": "replaced_value",
        "replayed": True, "predicted": [], "confirmation": "confirmed",
        "changed": [{"population": "IP", "before": True, "after": False}]}}
    assert document["confirmed"] == [finding["finding_id"]]
    assert document["counts"] == {"observed": {"findings_or_candidates": 1},
                                 "candidate": {"proposed": 0, "not_proposed": 0},
                                 "confirmed": {"as_predicted": 1, "no_change": 0, "undetermined": 0}}
    assert document["identity"] == baseline["identity"]
    assert json.loads((tmp_path / "baseline-again.json").read_text()) == baseline
    report("--measure-impacts", str(impacts))
    (after,) = json.loads((output / "findings.json").read_text())["findings"]
    assert after["finding_id"] == finding["finding_id"]  # INV-4: the identity does not move
    # the column stays the LEGACY mapping (four keys) although the file is schema 2
    assert json.loads(after["measure_impact"]) == {
        key: result[finding["finding_id"]][key] for key in ("state", "before", "after")}
    # --workload-id naming no finding's workload is a typo, not "not potentially relevant"
    assert cli_main.main([*replay, "--workload-id", "no-such-workload"]) == 2
    assert "no-such-workload" in capsys.readouterr().err

    edits.write_text(json.dumps([{"finding_id": finding["finding_id"], "ops": [
        {"op": "guess", "resource": "Encounter/e1"}]}]))
    assert cli_main.main(replay) == 1
    (impact,) = json.loads(impacts.read_text())["impacts"].values()
    assert impact["state"] == "undetermined" and "edit outside the vocabulary" in impact["error"]
    assert impact["confirmation"] == "not_applied" and json.loads(impacts.read_text())["confirmed"] == []
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == before


def test_populations_append_and_come_from_the_measure_resource(tmp_path, capsys):
    from fhir4ds.cli.workload import _populations

    measure = tmp_path / "Measure.json"
    measure.write_text(json.dumps({
        "resourceType": "Measure", "id": "M", "group": [{
            "id": "g1",
            "population": [
                {"code": {"coding": [{"code": "initial-population", "display": "Initial Population"}]},
                 "criteria": {"expression": "Initial Population"}},
                {"code": {"coding": [{"code": "numerator"}]}, "criteria": {"expression": "Numerator"}},
            ],
            "stratifier": [{"id": "by-payer", "criteria": {"expression": "Payer"}}],
        }],
        "supplementalData": [
            {"id": "sde-sex", "description": "SDO Sex", "usage": [], "criteria": {"expression": "SDO Sex"}},
        ],
    }))
    assert _populations([], [measure]) == {
        "Initial Population": ["Initial Population"], "numerator": ["Numerator"],
        "stratifier:by-payer": ["Payer"], "SDO Sex": ["SDO Sex"],
    }
    # a label given twice keeps both definitions (supplemental data shares one label)
    assert _populations(["sde=A", "sde=B"], []) == {"sde": ["A", "B"]}
    assert _populations(["Initial Population=A"], [measure])["Initial Population"] == [
        "A", "Initial Population"]
    with pytest.raises(ValueError, match="no populations"):
        _populations([], [])
    not_measure = tmp_path / "Patient.json"
    not_measure.write_text(json.dumps({"resourceType": "Patient"}))
    with pytest.raises(ValueError, match="not a Measure resource"):
        _populations([], [not_measure])

    main_cql, libs = _sources(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _snapshot(snapshot)
    (tmp_path / "Extra.cql").write_text(MAIN + (
        'define "Initial Population": Patient.active\ndefine "Numerator": exists "Visits"\n'
        'define "Payer": Patient.active\ndefine "SDO Sex": Patient.active\n'))
    assert cli_main.main([
        "workload", "baseline", str(tmp_path / "Extra.cql"), "--db", str(snapshot), "--include-dir", str(libs),
        "--measure", str(measure), "--workload-id", "measure-x", "--allow-unloaded-valuesets",
        "--output", str(tmp_path / "b.json"),
    ]) == 0
    flags = json.loads((tmp_path / "b.json").read_text())["flags"]
    assert set(flags["p1"]) == {"Initial Population", "numerator", "stratifier:by-payer", "SDO Sex"}


@pytest.mark.parametrize("test", [
    test_extract_then_assess_then_report_in_a_temporary_directory,
    test_baseline_assess_report_and_replay_end_to_end,
])
def test_the_reporting_calls_leave_sys_argv_as_they_found_it(test, tmp_path, capsys):
    """CR-020: these tests used to replace ``sys.argv`` and then empty it, so the next test in the
    worker saw ``argparse`` fail on ``sys.argv[0]``."""
    import inspect

    original = sys.argv
    content = list(original)
    with pytest.MonkeyPatch.context() as inner_monkeypatch:  # the inner test's own fixture lifecycle
        arguments = {"tmp_path": tmp_path, "capsys": capsys, "monkeypatch": inner_monkeypatch}
        test(**{name: arguments[name] for name in inspect.signature(test).parameters})
    assert sys.argv is original and sys.argv == content


# --- PR119-R09: an output path may never alias a protected input ----------------

def _pr119_inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """A snapshot, the main library with its include dir, and a contract."""
    main_cql, libs = _sources(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _snapshot(snapshot)
    contract_file = tmp_path / "contract.json"
    assert workload_main([
        "extract", str(main_cql), "--id", "measure-x", "--include-dir", str(libs),
        "--output", str(contract_file),
    ]) == 0
    return snapshot, main_cql, libs, contract_file


def _replay_files(tmp_path: Path, contract_file: Path) -> tuple[Path, Path]:
    # a finding whose `workloads` item names THIS workload: id, version and a
    # requirement of its contract (what the replay checks, PR119-R08)
    import hashlib

    # the input the report was computed from: this snapshot (PR119-CR-005)
    input_identity = {"feed": "f", "export_id": "1", "snapshot": {
        "kind": "file", "sha256": hashlib.sha256(contract_file.parent.joinpath("snapshot.duckdb").read_bytes()).hexdigest()}}
    (tmp_path / "findings.json").write_text(json.dumps({"input": input_identity, "findings": [
        {"finding_id": "f", "patient_id": "p1", "workloads": json.dumps([
            {"workload": "measure-x", "version": "1.0.0",
             "requirement_id": json.loads(contract_file.read_text())["requirements"][0]["id"],
             "relevance": "potential"}])},
    ]}))
    edits = tmp_path / "edits.json"
    edits.write_text(json.dumps([{"finding_id": "f", "ops": [
        {"op": "remove_resource", "resource": "Encounter/e1"}]}]))
    return tmp_path / "findings.json", edits


def test_pr119_r09_path_validation_covers_every_alias_of_a_file(tmp_path, monkeypatch):
    from fhir4ds.cli.workload import OutputPathError, validate_output_paths

    snapshot = tmp_path / "snapshot.duckdb"
    snapshot.write_bytes(b"db")
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path)
    relative = Path("sub") / ".." / "snapshot.duckdb"  # a relative spelling of it
    link = tmp_path / "link.duckdb"
    link.symlink_to(snapshot)
    hard = tmp_path / "hard.duckdb"
    os.link(snapshot, hard)
    for alias in (snapshot, relative, link, hard):
        with pytest.raises(OutputPathError, match="is also an input"):
            validate_output_paths([alias], [snapshot])
    # case: an input that does not exist is still protected by its resolved path
    missing_input = tmp_path / "findings.json"
    with pytest.raises(OutputPathError, match="is also an input"):
        validate_output_paths([missing_input], [missing_input])
    # two outputs naming one file
    with pytest.raises(OutputPathError, match="two outputs"):
        validate_output_paths([tmp_path / "a.json", Path("sub") / ".." / "a.json"], [snapshot])
    # a distinct path, existing or not, is fine: replacing a previous artifact is allowed
    assert validate_output_paths([tmp_path / "a.json", tmp_path / "new" / "b.json"], [snapshot]) == [
        tmp_path / "a.json", tmp_path / "new" / "b.json",
    ]


@pytest.mark.parametrize("alias", ["same", "relative", "symlink"])
@pytest.mark.parametrize("command", ["baseline", "replay-output", "replay-baseline-out", "assess", "extract"])
def test_pr119_r09_outputs_never_overwrite_a_protected_input(tmp_path, capsys, monkeypatch, command, alias):
    import hashlib

    snapshot, main_cql, libs, contract_file = _pr119_inputs(tmp_path)
    findings, edits = _replay_files(tmp_path, contract_file)
    digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    # each command's protected set: the snapshot is protected by every command
    # that takes it; the other inputs are protected by their own command
    inputs = {
        "baseline": [main_cql, libs / "Common.cql"],
        "replay-output": [main_cql, findings, edits],
        "replay-baseline-out": [main_cql, findings, edits],
        "assess": [contract_file],
        "extract": [main_cql],
    }[command]

    def aliased(path: Path) -> Path:
        if alias == "same":
            return path
        if alias == "relative":
            monkeypatch.chdir(tmp_path)
            return Path(".") / path.name
        shadow = tmp_path / f"{path.name}.{command}.alias"
        shadow.symlink_to(path)
        return shadow

    victim = inputs[0]
    good = tmp_path / "fine.json"
    victim_digest = hashlib.sha256(victim.read_bytes()).hexdigest()
    common = ["--db", str(snapshot), "--include-dir", str(libs), "--population", "IP=Population",
              "--workload-id", "measure-x"]
    if command == "baseline":
        argv = ["workload", "baseline", str(main_cql), *common, "--output", str(aliased(victim))]
    elif command == "replay-output":
        argv = ["workload", "replay", str(main_cql), *common, "--findings", str(findings),
                "--edits", str(edits), "--output", str(aliased(victim))]
    elif command == "replay-baseline-out":
        argv = ["workload", "replay", str(main_cql), *common, "--findings", str(findings),
                "--edits", str(edits), "--output", str(good), "--baseline-out", str(aliased(victim))]
    elif command == "assess":
        argv = ["workload", "assess", "--contract", str(contract_file), "--db", str(snapshot),
                "--output", str(aliased(victim))]
    else:
        argv = ["workload", "extract", str(main_cql), "--id", "measure-x", "--include-dir", str(libs),
                "--output", str(aliased(victim))]
    assert cli_main.main(argv) == 2, command
    assert "is also an input" in capsys.readouterr().err
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == digest
    assert hashlib.sha256(victim.read_bytes()).hexdigest() == victim_digest
    assert not good.exists()  # nothing is evaluated or written before the check


def test_pr119_r09_output_may_be_the_db_and_the_outputs_are_written_atomically(tmp_path):
    """A user who names the snapshot as ``--output`` gets exit 2 and an intact
    snapshot; distinct outputs are written, replacing a previous artifact."""
    import hashlib

    snapshot, main_cql, libs, contract_file = _pr119_inputs(tmp_path)
    before = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    assert cli_main.main(["workload", "baseline", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
                          "--population", "IP=Population", "--workload-id", "measure-x",
                          "--output", str(snapshot)]) == 2
    out = tmp_path / "baseline.json"
    out.write_text("previous artifact")
    assert cli_main.main(["workload", "baseline", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
                          "--population", "IP=Population", "--workload-id", "measure-x",
                          "--allow-unloaded-valuesets", "--output", str(out)]) == 0
    assert json.loads(out.read_text())["populations"] == ["IP"]
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == before


# --- PR119-R07: the snapshot's own ValueSet table, and only that one ----------

OFFICE_SNAPSHOT_CQL = """library Main version '1.0.0'
using FHIR version '4.0.1'
valueset "Office Visit": 'http://x/vs-office'
valueset "Other": 'http://x/vs-other'
context Patient
define "Visits": [Encounter: type in "Office Visit"] E where E.status = 'finished'
define "Others": [Encounter: type in "Other"]
define "Population": exists "Visits" and exists "Others"
"""


def _office_snapshot(path: Path, *, valueset_rows: list[tuple[str, str, str]] | None) -> None:
    """A snapshot whose ``valueset_codes`` is a real table of the file (None: absent)."""
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
        db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?)", [
            ("p1", "Patient", json.dumps({"resourceType": "Patient", "id": "p1"}), "p1"),
            ("e1", "Encounter", json.dumps({"resourceType": "Encounter", "id": "e1", "status": "finished",
                                            "type": [{"coding": [{"system": "http://sn", "code": "ov"}]}]}), "p1"),
            ("e2", "Encounter", json.dumps({"resourceType": "Encounter", "id": "e2", "status": "finished",
                                            "type": [{"coding": [{"system": "http://sn", "code": "other"}]}]}), "p1"),
        ])
        if valueset_rows is not None:
            db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
            db.executemany("INSERT INTO valueset_codes VALUES (?, ?, ?, NULL)", valueset_rows)


def _office_contract(tmp_path: Path) -> Path:
    main_cql = tmp_path / "Office.cql"
    main_cql.write_text(OFFICE_SNAPSHOT_CQL)
    contract_file = tmp_path / "office-contract.json"
    assert workload_main([
        "extract", str(main_cql), "--id", "office", "--population", "IP=Population",
        "--output", str(contract_file),
    ]) == 0
    return contract_file


def _terminology_rows(assessment: dict, url: str) -> dict:
    (row,) = [r for r in assessment["requirements"]
              if (r["requirement"].get("terminology") or {}).get("url") == url]
    return row


def test_pr119_r07_snapshot_resident_terminology_is_read_by_the_cli(tmp_path, capsys):
    import hashlib

    contract_file = _office_contract(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _office_snapshot(snapshot, valueset_rows=[
        ("http://x/vs-office", "http://sn", "ov"),
        ("http://x/vs-other", "http://sn", "other"),
    ])
    before = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    out = tmp_path / "assessment.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot), "--output", str(out),
    ]) == 0, capsys.readouterr().err
    assessment = json.loads(out.read_text())
    assert _terminology_rows(assessment, "http://x/vs-office")["matching_records"] == 1
    assert _terminology_rows(assessment, "http://x/vs-other")["matching_records"] == 1
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == before


def test_pr119_r07_a_same_named_table_in_another_catalog_is_never_taken(tmp_path, capsys):
    """The connection's default catalog holds a ``valueset_codes`` with the right
    code, the snapshot holds none: the snapshot is the only source, so the
    requirement is ``valueset_not_loaded``."""
    contract_file = _office_contract(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _office_snapshot(snapshot, valueset_rows=None)
    out = tmp_path / "assessment.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot), "--output", str(out),
    ]) == 1
    assessment = json.loads(out.read_text())
    row = _terminology_rows(assessment, "http://x/vs-office")
    assert row["status"] == "unavailable"
    assert [u["reason"] for u in row["unavailable_inputs"]] == ["valueset_not_loaded"]


def test_pr119_r07_explicit_files_overlay_the_snapshot(tmp_path):
    contract_file = _office_contract(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _office_snapshot(snapshot, valueset_rows=[("http://x/vs-office", "http://sn", "ov")])
    files = tmp_path / "valuesets"
    files.mkdir()
    (files / "other.json").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "other", "url": "http://x/vs-other",
        "expansion": {"contains": [{"system": "http://sn", "code": "other"}]},
    }))
    out = tmp_path / "assessment.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot),
        "--valuesets", str(files), "--output", str(out),
    ]) == 0
    assessment = json.loads(out.read_text())
    assert _terminology_rows(assessment, "http://x/vs-office")["matching_records"] == 1  # snapshot
    assert _terminology_rows(assessment, "http://x/vs-other")["matching_records"] == 1  # file


def test_pr119_r07_file_only_and_missing_versus_empty(tmp_path):
    contract_file = _office_contract(tmp_path)
    # file-only: the snapshot has no ValueSet table at all
    snapshot = tmp_path / "snapshot.duckdb"
    _office_snapshot(snapshot, valueset_rows=None)
    files = tmp_path / "valuesets"
    files.mkdir()
    for url, code in (("http://x/vs-office", "ov"), ("http://x/vs-other", "other")):
        (files / f"{code}.json").write_text(json.dumps({
            "resourceType": "ValueSet", "id": code, "url": url,
            "expansion": {"contains": [{"system": "http://sn", "code": code}]},
        }))
    out = tmp_path / "file-only.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot),
        "--valuesets", str(files), "--output", str(out),
    ]) == 0
    assessment = json.loads(out.read_text())
    assert _terminology_rows(assessment, "http://x/vs-office")["matching_records"] == 1
    # loaded with an EMPTY expansion: measured zero, never valueset_not_loaded
    (files / "empty.json").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "empty", "url": "http://x/vs-empty", "version": "1",
        "expansion": {"contains": []},
    }))
    (tmp_path / "Empty.cql").write_text(OFFICE_SNAPSHOT_CQL.replace(
        "valueset \"Other\": 'http://x/vs-other'", "valueset \"Other\": 'http://x/vs-empty'"))
    empty_contract = tmp_path / "empty-contract.json"
    assert workload_main(["extract", str(tmp_path / "Empty.cql"), "--id", "office", "--output", str(empty_contract)]) == 0
    out = tmp_path / "empty.json"
    assert cli_main.main([
        "workload", "assess", "--contract", str(empty_contract), "--db", str(snapshot),
        "--valuesets", str(files), "--output", str(out),
    ]) == 0
    assessment = json.loads(out.read_text())
    empty = _terminology_rows(assessment, "http://x/vs-empty")
    assert empty["status"] == "assessed" and empty["matching_records"] == 0


def test_pr119_r07_an_unreadable_snapshot_table_is_a_typed_error(tmp_path, capsys):
    contract_file = _office_contract(tmp_path)
    # a snapshot whose source table exists but whose ValueSet table is a VIEW over
    # nothing would be a binder error today; the helper must name the table instead
    snapshot = tmp_path / "snapshot.duckdb"
    _office_snapshot(snapshot, valueset_rows=None)
    assert cli_main.main([
        "workload", "assess", "--contract", str(contract_file), "--db", str(snapshot),
        "--source-table", "no_such_table", "--output", str(tmp_path / "a.json"),
    ]) == 2
    assert "no_such_table" in capsys.readouterr().err


@pytest.mark.parametrize("table", ["custom_resources", "order"])
def test_pr119_r05_the_cli_reads_the_configured_source_table(tmp_path, capsys, table):
    """`--source-table` names the table the population SQL reads, whatever it is
    called (a renamed table, a SQL keyword); the snapshot file is not written."""
    import hashlib

    main_cql, libs = _sources(tmp_path)
    snapshot = tmp_path / "snapshot.duckdb"
    _snapshot(snapshot)
    with duckdb.connect(str(snapshot)) as db:
        db.execute(f'ALTER TABLE resources RENAME TO "{table}"')
        db.execute("CREATE TABLE resources AS SELECT * FROM " + f'"{table}" WHERE false')
    before = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    valuesets = tmp_path / "valuesets"
    valuesets.mkdir()
    (valuesets / "ValueSet-office.json").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "office", "url": "http://x/vs-office", "version": "1",
        "expansion": {"contains": [{"system": "http://sn", "code": "ov"}]},
    }))
    out = tmp_path / "baseline.json"
    assert cli_main.main([
        "workload", "baseline", str(main_cql), "--db", str(snapshot), "--include-dir", str(libs),
        "--population", "IP=Population", "--workload-id", "measure-x", "--source-table", table,
        "--valuesets", str(valuesets), "--output", str(out),
    ]) == 0, capsys.readouterr().err
    assert json.loads(out.read_text())["flags"] == {"p1": {"IP": True}, "p2": {"IP": False}}
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == before


# ---------------------------------------------------------------------------
# FHIR4-191: `workload candidates` and `replay --candidates` (T31, T32)
# ---------------------------------------------------------------------------
SMOKE = """library RTCSmoke version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": Patient.active = true
define "Denominator": "Initial Population"
define "Numerator": exists ([Observation] O where O.status = 'final')
"""
#: ``--population LABEL=DEFINITION`` for each population of the smoke workload
SMOKE_POP_FLAGS = ("--population", "initial_population=Initial Population", "--population",
                   "denominator=Denominator", "--population", "numerator=Numerator")


def _missing_status_snapshot(path: Path) -> None:
    rows = [
        ("case-positive", "Patient", {"resourceType": "Patient", "id": "case-positive", "active": True},
         "case-positive"),
        ("obs-missing-status", "Observation",
         {"resourceType": "Observation", "id": "obs-missing-status",
          "subject": {"reference": "Patient/case-positive"}, "code": {"text": "synthetic"}},
         "case-positive"),
        ("case-negative", "Patient", {"resourceType": "Patient", "id": "case-negative", "active": False},
         "case-negative"),
    ]
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
        db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?)",
                       [(rid, kind, json.dumps(resource), pat) for rid, kind, resource, pat in rows])


def _smoke_sources(tmp_path: Path) -> tuple[Path, Path]:
    cql = tmp_path / "RTCSmoke.cql"
    cql.write_text(SMOKE)
    snapshot = tmp_path / "snapshot.duckdb"
    _missing_status_snapshot(snapshot)
    return cql, snapshot


def _measure(command: str, cql: Path, snapshot: Path, *extra: str) -> list[str]:
    return ["workload", command, str(cql), "--db", str(snapshot), *SMOKE_POP_FLAGS,
            "--workload-id", "RTCSmoke", *extra]


def test_candidates_writes_a_v1_file_and_replay_candidates_a_v2_file(tmp_path, capsys):
    cql, snapshot = _smoke_sources(tmp_path)
    contract = tmp_path / "contract.json"
    assert cli_main.main([
        "workload", "extract", str(cql), "--id", "RTCSmoke", *SMOKE_POP_FLAGS,
        "--output", str(contract)]) == 0
    # the baseline the candidates predict from (same CQL, same populations: same contract hash)
    baseline = tmp_path / "baseline.json"
    assert cli_main.main(_measure("baseline", cql, snapshot, "--output", str(baseline))) == 0
    candidates = tmp_path / "CANDIDATES.json"
    assert cli_main.main([
        "workload", "candidates", "--contract", str(contract), "--db", str(snapshot),
        "--baseline", str(baseline), "--output", str(candidates)]) == 0
    assert "absent fields on 1 patients" in capsys.readouterr().out
    document = json.loads(candidates.read_text(encoding="utf-8"))
    assert document["schema_version"] == "1" and "confirmed" not in document
    assert document["identity"]["workload_id"] == "RTCSmoke"
    assert document["identity"]["snapshot"]["sha256"] == baseline_file_sha(snapshot)
    assert document["counts"] == {"observed": {"absent_fields": 2, "patients": 1},
                                  "candidate": {"proposed": 1, "not_proposed": 1}}
    (proposed,) = [c for c in document["candidates"] if c["status"] == "proposed"]
    assert proposed["basis"] == "added_value" and proposed["value"] == "final"
    assert proposed["predicted"] == ["numerator"]
    assert proposed["ops"] == [{"op": "add_field", "resource": "Observation/obs-missing-status",
                                "path": "status", "value": "final"}]
    # T31: --output aliasing an input is refused before anything is written
    for alias in (str(contract), str(snapshot), str(baseline)):
        assert cli_main.main([
            "workload", "candidates", "--contract", str(contract), "--db", str(snapshot),
            "--baseline", str(baseline), "--output", alias]) == 2
        assert "is also an input" in capsys.readouterr().err
    # T32: replay --candidates writes the v2 file; no findings needed
    impacts = tmp_path / "IMPACTS.json"
    assert cli_main.main(_measure(
        "replay", cql, snapshot, "--candidates", str(candidates), "--output", str(impacts))) == 0
    assert "observed: 0 · candidate: proposed 1, not_proposed 1 · confirmed: 1, no_change 0, undetermined 0" \
        in capsys.readouterr().out  # built WITH --baseline: no warning
    document = json.loads(impacts.read_text(encoding="utf-8"))
    assert document["schema_version"] == "2" and set(document["impacts"]) == {
        c["id"] for c in json.loads(candidates.read_text(encoding="utf-8"))["candidates"]}
    item = document["impacts"][proposed["id"]]
    assert item["state"] == "replay_confirmed" and item["confirmation"] == "confirmed"
    assert item["before"] == {"initial_population": True, "denominator": True, "numerator": False}
    assert item["after"] == {"initial_population": True, "denominator": True, "numerator": True}
    assert item["edit_basis"] == "added_value" and item["source"] == "candidate"
    assert document["confirmed"] == [proposed["id"]]
    # an output aliasing the candidates input is refused too
    assert cli_main.main(_measure(
        "replay", cql, snapshot, "--candidates", str(candidates), "--output", str(candidates))) == 2
    assert candidates.read_text(encoding="utf-8")  # untouched
    # a candidates file built WITHOUT --baseline predicts no label: the replay warns,
    # and a flag that moves is not "confirmed as predicted"
    without = tmp_path / "CANDIDATES-no-baseline.json"
    assert cli_main.main([
        "workload", "candidates", "--contract", str(contract), "--db", str(snapshot),
        "--output", str(without)]) == 0
    bare = json.loads(without.read_text(encoding="utf-8"))
    assert all(c["predicted"] == [] for c in bare["candidates"])
    assert cli_main.main(_measure(
        "replay", cql, snapshot, "--candidates", str(without), "--output", str(impacts))) == 0
    err = capsys.readouterr().err
    assert "warning: 2 of 2 candidates carry no predicted label" in err and "without --baseline" in err
    document = json.loads(impacts.read_text(encoding="utf-8"))
    (moved,) = [i for i in document["impacts"].values() if i["state"] == "replay_confirmed"]
    assert moved["after"]["numerator"] is True
    assert moved["confirmation"] == "flags_changed_not_as_predicted" and document["confirmed"] == []


def baseline_file_sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_replay_refuses_a_mismatched_candidates_envelope_by_field_name(tmp_path, capsys):
    cql, snapshot = _smoke_sources(tmp_path)
    contract = tmp_path / "contract.json"
    cli_main.main(["workload", "extract", str(cql), "--id", "RTCSmoke", *SMOKE_POP_FLAGS,
                   "--output", str(contract)])
    candidates = tmp_path / "CANDIDATES.json"
    cli_main.main(["workload", "candidates", "--contract", str(contract), "--db", str(snapshot),
                   "--output", str(candidates)])
    document = json.loads(candidates.read_text(encoding="utf-8"))
    impacts = tmp_path / "IMPACTS.json"
    replay = _measure("replay", cql, snapshot, "--candidates", str(candidates), "--output", str(impacts))
    assert cli_main.main(replay) == 0  # the untouched file replays
    impacts.unlink()
    for field, value, named in (
        ("contract_hash", "0" * 64, "contract_hash"),
        ("snapshot", {"kind": "file", "sha256": "1" * 64}, "snapshot"),
        ("terminology", ["http://x/none"], "terminology"),
        ("workload_id", "Other", "workload_id"),
    ):
        tampered = json.loads(json.dumps(document))
        tampered["identity"][field] = value
        bad = tmp_path / f"bad-{field}.json"
        bad.write_text(json.dumps(tampered))
        assert cli_main.main(_measure(
            "replay", cql, snapshot, "--candidates", str(bad), "--output", str(impacts))) == 2
        assert named in capsys.readouterr().err
    assert not impacts.exists()
    # a file that carries a confirmation is refused; so is an unknown schema
    bad = tmp_path / "confirmed.json"
    bad.write_text(json.dumps(document | {"confirmed": []}))
    assert cli_main.main(_measure("replay", cql, snapshot, "--candidates", str(bad),
                                  "--output", str(impacts))) == 2
    assert "cannot contain a confirmation" in capsys.readouterr().err
    bad.write_text(json.dumps(document | {"schema_version": "9"}))
    assert cli_main.main(_measure("replay", cql, snapshot, "--candidates", str(bad),
                                  "--output", str(impacts))) == 2
    assert "schema_version" in capsys.readouterr().err
    assert cli_main.main(_measure("replay", cql, snapshot, "--output", str(impacts))) == 2
    assert "replay needs --edits" in capsys.readouterr().err
    assert cli_main.main(_measure("replay", cql, snapshot, "--edits", str(contract),
                                  "--output", str(impacts))) == 2
    assert "--edits needs --findings" in capsys.readouterr().err
