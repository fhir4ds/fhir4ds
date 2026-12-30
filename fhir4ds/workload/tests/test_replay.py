"""Replay tests (plan §5.6, §8): hand-authored expected cases per state on
synthetic data, an edit outside the vocabulary, a failing evaluation, and the
original database file unchanged (by hash)."""

from __future__ import annotations

import hashlib
import json
import typing as _t
from pathlib import Path

import duckdb
import pytest

import fhir4ds.workload.replay as replay
from fhir4ds.workload.contract import WorkloadContract
from fhir4ds.workload.extract import extract_workload
from fhir4ds.workload.replay import (
    EDIT_OPS,
    REPLAY_STATES,
    PopulationRun,
    ReplayError,
    ReplayFinding,
    read_edits,
    run_baseline,
    run_replay,
)

CQL = """library Main version '1.0.0'
using FHIR version '4.0.1'
valueset "Office Visit": 'http://x/vs-office'
context Patient
define "Visits": [Encounter: type in "Office Visit"] E where E.status = 'finished'
define "Initial Population": Patient.active = true
define "Numerator": exists "Visits"
"""
POPULATIONS = {"Initial Population": "Initial Population", "Numerator": "Numerator"}
def loader(alias: str, version: str | None = None) -> None:
    return None


def contract_of(cql: str, populations=POPULATIONS, source_loader=loader) -> WorkloadContract:
    """The contract of ``cql``: what a baseline / replay of it is the evaluation of."""
    return extract_workload(cql, source_loader, workload_id="Main", workload_version="1.0.0",
                            populations=populations)


CONTRACT = contract_of(CQL)


def encounter(rid: str, status: str, code: str) -> dict:
    return {"resourceType": "Encounter", "id": rid, "status": status,
            "type": [{"coding": [{"system": "http://sn", "code": code}]}]}


def snapshot(path: Path) -> Path:
    rows = [
        ("p1", "Patient", {"resourceType": "Patient", "id": "p1", "active": True}, "p1"),
        ("p2", "Patient", {"resourceType": "Patient", "id": "p2", "active": True}, "p2"),
        ("p3", "Patient", {"resourceType": "Patient", "id": "p3"}, "p3"),
        ("e1", "Encounter", encounter("e1", "planned", "ov"), "p1"),
        ("e3", "Encounter", encounter("e3", "finished", "nope"), "p1"),
        ("e2", "Encounter", encounter("e2", "finished", "ov"), "p2"),
    ]
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
        db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?)",
                       [(rid, kind, json.dumps(resource), pat) for rid, kind, resource, pat in rows])
        db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
        db.execute("INSERT INTO valueset_codes VALUES ('http://x/vs-office', 'http://sn', 'ov', NULL)")
    return path


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return snapshot(tmp_path / "snapshot.duckdb")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(db: Path, findings: list[ReplayFinding], edits: dict, **kw: _t.Any) -> replay.ReplayResult:
    return run_replay(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                      findings=findings, edits=edits, **kw)


IP, NUM = "Initial Population", "Numerator"


def test_baseline_records_per_patient_flags_and_leaves_the_file_alone(db: Path):
    before = digest(db)
    run_ = run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS)
    assert run_.populations == (IP, NUM)
    assert run_.flags == {
        "p1": {IP: True, NUM: False}, "p2": {IP: True, NUM: True}, "p3": {IP: False, NUM: False},
    }
    assert digest(db) == before
    assert PopulationRun.from_dict(json.loads(json.dumps(run_.to_dict()))) == run_
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SHOW TABLES").fetchall() == [("resources",), ("valueset_codes",)]


def test_replay_states_per_edit_op_and_the_original_is_unchanged(db: Path):
    before = digest(db)
    findings = [ReplayFinding(name, patient, potential) for name, patient, potential in [
        ("set", "p1", True), ("nochange", "p1", True), ("coding", "p1", True), ("delete", "p2", True),
        ("remove", "p2", True), ("add", "p1", True), ("outside", "p1", True), ("malformed", "p1", True),
        ("absent-resource", "p1", True), ("absent-field", "p1", True), ("foreign-patient", "p1", True),
        ("existing", "p1", True), ("no-owner", "p1", True),
        ("no-edit-potential", "p1", True), ("no-edit-not-potential", "p3", False),
        ("no-patient", None, False), ("unknown-patient", "p9", False), ("batched", "p2", True),
    ]]
    edits = {
        "set": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}],
        "nochange": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "arrived"}],
        "coding": [{"op": "add_coding", "resource": "Encounter/e3", "path": "type.0",
                    "coding": {"system": "http://sn", "code": "ov"}}],
        "delete": [{"op": "delete_field", "resource": "Encounter/e2", "path": "type"}],
        "remove": [{"op": "remove_resource", "resource": "Encounter/e2"}],
        # an added resource carries its own patient reference (the loader's
        # attribution doctrine); one without it, or for another patient, is refused
        "add": [{"op": "add_resource", "resource": encounter("e9", "finished", "ov")
                 | {"subject": {"reference": "Patient/p1"}}}],
        "no-owner": [{"op": "add_resource", "resource": encounter("e7", "finished", "ov")}],
        "outside": [{"op": "rename_coding", "resource": "Encounter/e1"}],
        "malformed": [{"op": "set_field", "resource": "Encounter/e1", "value": "finished"}],  # no path
        "absent-resource": [{"op": "set_field", "resource": "Encounter/zz", "path": "status", "value": "x"}],
        "absent-field": [{"op": "delete_field", "resource": "Encounter/e1", "path": "nope"}],
        "foreign-patient": [{"op": "add_resource", "resource": encounter("e8", "finished", "ov")
                             | {"subject": {"reference": "Patient/p2"}}}],
        "existing": [{"op": "add_resource", "resource": encounter("e1", "finished", "ov")}],
    }
    result = run(db, findings, edits)
    impacts = result.impacts
    assert set(impacts) == {f.finding_id for f in findings}
    assert {v["state"] for v in impacts.values()} <= set(REPLAY_STATES) == {
        "potential", "replay_confirmed", "no_change", "undetermined"}
    # each edit is applied on its own scratch copy of the ORIGINAL: none sees another's edit
    assert impacts["set"] == {"state": "replay_confirmed", "before": {IP: True, NUM: False},
                              "after": {IP: True, NUM: True}}
    assert impacts["nochange"] == {"state": "no_change", "before": {IP: True, NUM: False},
                                   "after": {IP: True, NUM: False}}
    assert impacts["coding"]["state"] == "replay_confirmed" and impacts["coding"]["after"][NUM] is True
    assert impacts["delete"]["state"] == "replay_confirmed" and impacts["delete"]["after"] == {IP: True, NUM: False}
    assert impacts["remove"]["state"] == "replay_confirmed" and impacts["remove"]["after"][NUM] is False
    assert impacts["add"]["state"] == "replay_confirmed" and impacts["add"]["after"][NUM] is True, impacts["add"]
    for name in ("outside", "malformed", "absent-resource", "absent-field", "foreign-patient",
                 "existing", "no-owner"):
        assert impacts[name]["state"] == "undetermined", name
        assert impacts[name]["after"] is None and impacts[name]["before"] == {IP: True, NUM: False}
        assert "edit outside the vocabulary" in impacts[name]["error"], name
    assert "rename_coding" in impacts["outside"]["error"]
    assert impacts["no-edit-potential"] == {"state": "potential", "before": {IP: True, NUM: False}, "after": None}
    assert impacts["no-edit-not-potential"]["state"] == "undetermined"
    assert "not potentially relevant" in impacts["no-edit-not-potential"]["error"]
    assert impacts["no-patient"]["state"] == impacts["unknown-patient"]["state"] == "undetermined"
    assert "no patient" in impacts["no-patient"]["error"]
    assert "no row in the baseline" in impacts["unknown-patient"]["error"]
    assert digest(db) == before  # the original file's bytes are unchanged
    # the baseline of a replay equals the baseline run
    assert result.baseline == run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS)


def test_a_failing_evaluation_is_undetermined_with_the_error_recorded(db: Path, monkeypatch):
    original = replay._Evaluator.evaluate
    calls: list[int] = []

    def flaky(self, patient_ids):  # the baseline (first call) works, the replay fails
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("boom: binder error 42")
        return original(self, patient_ids)

    monkeypatch.setattr(replay._Evaluator, "evaluate", flaky)
    result = run(db, [ReplayFinding("f", "p1", True)], {
        "f": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}]})
    impact = result.impacts["f"]
    assert impact["state"] == "undetermined" and impact["after"] is None
    assert impact["error"] == "evaluation failed: RuntimeError: boom: binder error 42"
    assert impact["before"] == {IP: True, NUM: False}
    # the failed replay left nothing behind: the scratch is back to the original for the next one
    monkeypatch.setattr(replay._Evaluator, "evaluate", original)
    again = run(db, [ReplayFinding("f", "p1", True)], {
        "f": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}]})
    assert again.impacts["f"]["state"] == "replay_confirmed"


def test_a_failing_baseline_raises_and_writes_nothing(db: Path):
    with pytest.raises(replay.ReplayError, match="Boolean"):
        run_baseline(db, contract=contract_of(CQL, {"Bad": "Visits"}), cql_text=CQL,
                     library_loader=loader, populations={"Bad": "Visits"})
    with pytest.raises(replay.ReplayError, match="nothing to record"):
        run_baseline(db, contract=contract_of(CQL, {}), cql_text=CQL, library_loader=loader,
                     populations={})
    broken = CQL.replace('exists "Visits"', 'exists "Nope"')
    with pytest.raises(ReplayError, match="baseline run failed"):  # never a silent empty baseline
        replay.run_replay(db, contract=contract_of(broken), cql_text=broken, library_loader=loader,
                          populations=POPULATIONS, findings=[], edits={})


def test_edits_for_unknown_findings_and_malformed_edit_files_are_rejected(db: Path):
    with pytest.raises(ValueError, match="not given"):
        run(db, [ReplayFinding("a", "p1", True)], {"b": []})
    assert read_edits([{"finding_id": "a", "ops": []}]) == {"a": []}
    for bad in ({}, [{"finding_id": "a"}], [{"finding_id": 1, "ops": []}],
                [{"finding_id": "a", "ops": []}, {"finding_id": "a", "ops": []}]):
        with pytest.raises(ValueError):
            read_edits(bad)
    # the existing order is untouched; ``add_field`` is appended LAST (FHIR4-191)
    assert EDIT_OPS == (
        "set_field", "add_coding", "delete_field", "add_resource", "remove_resource", "add_field")


def test_a_snapshot_table_with_patient_ref_and_a_read_only_file(db: Path):
    # the loader's table name for the patient column is accepted, and a file
    # the process cannot write is still replayable
    other = db.parent / "patient_ref.duckdb"
    with duckdb.connect(str(other)) as con:
        con.execute(f"ATTACH '{db}' AS s (READ_ONLY)")
        con.execute("CREATE TABLE resources AS SELECT id, resourceType, resource, patient_id AS patient_ref FROM s.main.resources")
        con.execute("CREATE TABLE valueset_codes AS SELECT * FROM s.main.valueset_codes")
    other.chmod(0o444)
    try:
        result = run(other, [ReplayFinding("f", "p2", True)],
                     {"f": [{"op": "remove_resource", "resource": "Encounter/e2"}]})
        assert result.impacts["f"]["state"] == "replay_confirmed"
        assert result.baseline.flags["p2"] == {IP: True, NUM: True}
    finally:
        other.chmod(0o644)


def test_valueset_resources_are_loaded_from_a_directory_for_the_baseline(tmp_path: Path):
    db = snapshot(tmp_path / "snapshot.duckdb")
    with duckdb.connect(str(db)) as con:
        con.execute("DELETE FROM valueset_codes")  # the snapshot has no value set data
    dirs = tmp_path / "vs"
    dirs.mkdir()
    (dirs / "vs.ndjson").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "office", "url": "http://x/vs-office",
        "expansion": {"contains": [{"system": "http://sn", "code": "ov"}]},
    }) + "\n")
    # a value set the CQL references and nobody loaded is unknown membership:
    # the baseline is the ground truth, so it raises instead of recording False
    with pytest.raises(ReplayError, match=r"http://x/vs-office") as info:
        run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS)
    assert "http://x/vs-office" in str(info.value) and "http://x/vs-unreferenced" not in str(info.value)
    allowed = run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                           allow_unloaded_valuesets=True)
    assert allowed.flags["p2"][NUM] is False  # the caller accepted unknown membership
    # a value set loaded with an empty expansion is loaded: its zero is measured
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "vs.ndjson").write_text(json.dumps({
        "resourceType": "ValueSet", "id": "office", "url": "http://x/vs-office", "expansion": {},
    }) + "\n")
    with_empty = run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                              value_set_paths=[empty])
    assert with_empty.flags == {"p1": {IP: True, NUM: False}, "p2": {IP: True, NUM: False},
                                "p3": {IP: False, NUM: False}}
    with_vs = run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                           value_set_paths=[dirs])
    assert with_vs.flags["p2"][NUM] is True


# Every CQL form that names a value set must reach the unloaded-value-set guard
# (CR-014): a bare identifier, a property over a library alias, the argument of
# ExpandValueSet, either operand of contains / ~contains, a retrieve's
# terminology, and the same forms inside an included library and ITS include.
FORM_CQL = """library Main version '1.0.0'
using FHIR version '4.0.1'
include Helper called HH
valueset "Bare": 'http://x/bare'
valueset "Expanded": 'http://x/expanded'
valueset "Left": 'http://x/left'
valueset "Qualified": 'http://x/qualified'
valueset "Retrieve": 'http://x/retrieve'
valueset "Unused": 'http://x/unused'
context Patient
define "Initial Population": Patient.active = true
define "Numerator": O.code in "Bare" and O.code in ExpandValueSet("Expanded")
  and "Left" contains O.code and HH."Qualified" contains O.status
  and HH."Deep" and exists ([Observation: code in "Retrieve"])
define O: [Observation]
"""
HELPER_CQL = """library Helper version '1.0.0'
using FHIR version '4.0.1'
include Deeper called DD
valueset "Qualified": 'http://x/qualified'
context Patient
define "Deep": DD."Nested" contains Patient.active
"""
DEEPER_CQL = """library Deeper version '1.0.0'
using FHIR version '4.0.1'
valueset "Nested": 'http://x/nested'
context Patient
define "On": true
"""


def parsed_loader(alias: str, version: str | None = None) -> str | None:
    """A text loader (the shape extract, baseline and replay all take)."""
    sources = {"Main": FORM_CQL, "Helper": HELPER_CQL, "Deeper": DEEPER_CQL}
    return sources[alias] if alias in sources else None


def test_every_valueset_reference_form_reaches_the_unloaded_guard(db: Path):
    with duckdb.connect(str(db)) as con:
        con.execute("DELETE FROM valueset_codes")
    with pytest.raises(ReplayError, match="unknown membership") as info:
        run_baseline(db, contract=contract_of(FORM_CQL, source_loader=parsed_loader), cql_text=FORM_CQL,
                     library_loader=parsed_loader, populations=POPULATIONS)
    message = str(info.value)
    for url in ("http://x/bare", "http://x/expanded", "http://x/left", "http://x/qualified",
                "http://x/retrieve", "http://x/nested"):
        assert repr(url) in message, url
    assert "http://x/unused" not in message  # declared, never referenced


# A value set reached through a DEFINITION ALIAS is referenced too: `define A:
# "W"`, then `in A`; an alias of that alias; and the same in an included
# library, used through the include alias (`L."AliasInLib"`). A definition that
# is not a value-set reference (a retrieve) names nothing.
ALIAS_CQL = """library Main version '1.0.0'
using FHIR version '4.0.1'
include Lib version '1.0.0' called L
valueset "W1": 'http://x/W1'
context Patient
define A: "W1"
define B: A
define C: L."AliasInLib"
define R: [Observation]
define "Initial Population": Patient.active = true
define "Numerator": exists ([Observation] O where O.code in B and O.code in C and O.code in L.AliasOfAlias)
  and exists (R R where R.status = 'final')
"""
ALIAS_LIB_CQL = """library Lib version '1.0.0'
using FHIR version '4.0.1'
valueset "W2": 'http://x/W2'
valueset "W3": 'http://x/W3'
context Patient
define "AliasInLib": "W2"
define "Second": "W3"
define AliasOfAlias: "Second"
"""


def test_a_valueset_reached_through_a_definition_alias_is_referenced(db: Path):
    sources = {"Main": ALIAS_CQL, "Lib": ALIAS_LIB_CQL}

    def alias_loader(alias: str, version: str | None = None) -> str | None:
        return sources.get(alias)  # CQL text: the loader shape extract, baseline and replay take
    with duckdb.connect(str(db)) as con:
        con.execute("DELETE FROM valueset_codes")
    with pytest.raises(ReplayError, match="unknown membership") as info:
        run_baseline(db, contract=contract_of(ALIAS_CQL, source_loader=alias_loader), cql_text=ALIAS_CQL,
                     library_loader=alias_loader, populations=POPULATIONS)
    message = str(info.value)
    for url in ("http://x/W1", "http://x/W2", "http://x/W3"):
        assert repr(url) in message, url


def test_an_alias_chain_that_loops_or_exceeds_its_depth_is_an_error_not_a_skip():
    from fhir4ds.cql import parse_cql
    sources = {
        "Main": """library Main version '1.0.0'
using FHIR version '4.0.1'
context Patient
define A: B
define B: A
define P: true and A
""",
        "Deep": "library Deep version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        + "".join(f"define D{i}: D{i + 1}\n" for i in range(40)) + "define D40: true\n",
    }
    def loader(alias: str, version: str | None = None):
        return parse_cql(sources[alias]) if alias in sources else None
    for name in ("Main", "Deep"):
        library = parse_cql(sources[name])
        with pytest.raises(ReplayError, match="definition") as info:
            replay.referenced_valueset_urls(library, {}, library_loader=loader)
        assert name in str(info.value), name


def test_a_definition_that_is_not_a_valueset_reference_is_ignored():
    from fhir4ds.cql import parse_cql
    library = parse_cql("""library Main version '1.0.0'
using FHIR version '4.0.1'
valueset "W": 'http://x/W'
context Patient
define R: [Observation]
define "Statuses": { 'final', 'amended' }
define P: exists ([Observation] O where O.status in "Statuses") and exists (R)
""")
    assert replay.referenced_valueset_urls(library, {}) == set()


# ---------------------------------------------------------------------------
# PR119-R05: the selected snapshot table is what the population SQL reads
# ---------------------------------------------------------------------------
def renamed_snapshot(path: Path, table: str, patient_column: str = "patient_id") -> Path:
    """The fixture under another table name (any SQL identifier) and patient
    column; a DIFFERENT ``resources`` table sits beside it as a sentinel."""
    snapshot(path)
    with duckdb.connect(str(path)) as con:
        quoted = f'"{table}"'
        con.execute("ALTER TABLE resources RENAME TO sentinel_rows")
        con.execute(f"CREATE TABLE {quoted} AS SELECT * FROM sentinel_rows")
        if patient_column != "patient_id":
            con.execute(f"ALTER TABLE {quoted} RENAME COLUMN patient_id TO {patient_column}")
        con.execute("DROP TABLE sentinel_rows")
        con.execute("CREATE TABLE resources AS SELECT * FROM " + quoted + " WHERE false")
        con.execute("INSERT INTO resources VALUES ('zz', 'Patient', "
                    "'{\"resourceType\":\"Patient\",\"id\":\"zz\",\"active\":true}', 'zz')")
    return path


@pytest.mark.parametrize("table", ["custom_resources", "select", "Mixed Case"])
def test_the_configured_source_table_is_what_the_population_sql_reads(tmp_path: Path, table: str):
    db = renamed_snapshot(tmp_path / "renamed.duckdb", table)
    before = digest(db)
    run_ = run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS, source_table=table)
    assert run_.flags == {
        "p1": {IP: True, NUM: False}, "p2": {IP: True, NUM: True}, "p3": {IP: False, NUM: False},
    }  # the sentinel's patient zz is not read: the baseline is the selected table's rows
    # an edit on the scratch copy reaches the population SQL (False -> True)
    result = run_replay(
        db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS, source_table=table,
        findings=[ReplayFinding("f", "p1", True)],
        edits={"f": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}]},
    )
    assert result.impacts["f"] == {"state": "replay_confirmed", "before": {IP: True, NUM: False},
                                   "after": {IP: True, NUM: True}}
    assert digest(db) == before


def test_a_patient_ref_layout_under_a_renamed_table_reads(tmp_path: Path):
    db = renamed_snapshot(tmp_path / "pref.duckdb", "loader_output", patient_column="patient_ref")
    run_ = run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                        source_table="loader_output")
    assert run_.flags["p2"] == {IP: True, NUM: True}


def test_a_baseline_that_returns_no_patient_row_is_a_failure_not_an_empty_baseline(db: Path, monkeypatch):
    def no_rows(self, patient_ids):  # population SQL that lost every subject row
        return {}

    monkeypatch.setattr(replay._Evaluator, "evaluate", no_rows)
    with pytest.raises(ReplayError, match="no row for any of its 3 patients"):
        run_baseline(db, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS)


# ---------------------------------------------------------------------------
# PR119-R06: an edit never changes a resource's identity or patient
# ---------------------------------------------------------------------------
def owned_snapshot(path: Path, **ownership: _t.Any) -> Path:
    """The fixture with ``ownership`` fields on Encounter/e1 (a patient of p1)."""
    snapshot(path)
    with duckdb.connect(str(path)) as con:
        con.execute("UPDATE resources SET resource = json_merge_patch(resource, ?::JSON) WHERE id = 'e1'",
                    [json.dumps(ownership)])
    return path


SUBJECT = {"subject": {"reference": "Patient/p1"}}
EDIT = {"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}


@pytest.mark.parametrize("ownership, path, value", [
    (SUBJECT, "subject.reference", "Patient/p2"),
    ({"patient": {"reference": "Patient/p1"}}, "patient.reference", "Patient/p2"),
    ({"beneficiary": {"reference": "Patient/p1"}}, "beneficiary.reference", "Patient/p2"),
    (SUBJECT, "subject.reference", "Group/g7"),  # no longer a patient's resource
    (SUBJECT, "subject.reference", "p2"),  # a bare id attributes nobody
])
def test_an_edit_that_moves_a_resource_to_another_patient_is_undetermined(
    tmp_path: Path, ownership: dict, path: str, value: str,
):
    db = owned_snapshot(tmp_path / "owned.duckdb", **ownership)
    before = digest(db)
    result = run(db, [ReplayFinding("f", "p1", True)], {"f": [
        {"op": "set_field", "resource": "Encounter/e1", "path": path, "value": value}, EDIT,
        # a later op cannot put it back: every op's result must keep the patient
        {"op": "set_field", "resource": "Encounter/e1", "path": path, "value": "Patient/p1"},
    ]})
    impact = result.impacts["f"]
    assert impact["state"] == "undetermined", impact
    assert impact["after"] is None and impact["before"] == {IP: True, NUM: False}
    assert "moves Encounter/e1 to another patient" in impact["error"], impact["error"]
    assert digest(db) == before


@pytest.mark.parametrize("ops, reason", [
    ([{"op": "set_field", "resource": "Encounter/e1", "path": "id", "value": "e9"}], "changes the identity"),
    ([{"op": "set_field", "resource": "Encounter/e1", "path": "resourceType", "value": "Procedure"}],
     "changes the identity"),
    ([{"op": "delete_field", "resource": "Encounter/e1", "path": "id"}], "identity"),
    ([{"op": "delete_field", "resource": "Encounter/e1", "path": "resourceType"}], "identity"),
    # evasions across several ops: each op's result is checked, not only the last
    ([{"op": "delete_field", "resource": "Encounter/e1", "path": "resourceType"}, EDIT], "identity"),
    ([{"op": "set_field", "resource": "Encounter/e1", "path": "id", "value": "e9"},
      {"op": "set_field", "resource": "Encounter/e1", "path": "id", "value": "e1"}], "changes the identity"),
])
def test_an_edit_that_changes_or_removes_the_identity_is_undetermined(db: Path, ops: list, reason: str):
    before = digest(db)
    result = run(db, [ReplayFinding("f", "p1", True)], {"f": ops})
    impact = result.impacts["f"]
    assert impact["state"] == "undetermined" and impact["after"] is None, impact
    assert reason in impact["error"] and "Encounter/e1" in impact["error"], impact["error"]
    assert digest(db) == before


def test_deleting_the_ownership_field_is_undetermined(tmp_path: Path):
    db = owned_snapshot(tmp_path / "owned.duckdb", **SUBJECT)
    result = run(db, [ReplayFinding("f", "p1", True)], {
        "f": [{"op": "delete_field", "resource": "Encounter/e1", "path": "subject"}]})
    impact = result.impacts["f"]
    assert impact["state"] == "undetermined" and "moves Encounter/e1 to another patient" in impact["error"]


def test_an_edit_that_changes_the_ownership_path_but_keeps_the_patient_replays(tmp_path: Path):
    # subject -> an absolute, versioned reference to the SAME patient: fine
    db = owned_snapshot(tmp_path / "same.duckdb", **SUBJECT,
                        **{"patient": {"reference": "Patient/p1"}})
    result = run(db, [ReplayFinding("f", "p1", True)], {"f": [
        {"op": "set_field", "resource": "Encounter/e1", "path": "subject.reference",
         "value": "http://host/fhir/Patient/p1/_history/2"},
        {"op": "delete_field", "resource": "Encounter/e1", "path": "patient"}, EDIT,
    ]})
    assert result.impacts["f"] == {"state": "replay_confirmed", "before": {IP: True, NUM: False},
                                   "after": {IP: True, NUM: True}}, result.impacts["f"]
    # a status-only correction is replayed as before
    plain = run(db, [ReplayFinding("f", "p1", True)], {"f": [EDIT]})
    assert plain.impacts["f"]["state"] == "replay_confirmed"
    kept = run(db, [ReplayFinding("f", "p1", True)], {
        "f": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "arrived"}]})
    assert kept.impacts["f"]["state"] == "no_change"


def test_an_edit_may_make_a_resource_state_its_rows_patient_never_another(db: Path):
    """The fixture's Encounter/e1 row is p1's (``patient_ref``) though the resource
    has no subject. Adding the subject p1 is a correction; adding p2 is not."""
    with duckdb.connect(str(db)) as con:
        con.execute("ALTER TABLE resources ADD COLUMN extra VARCHAR")  # no-op: keep the file the test's own
        con.execute("ALTER TABLE resources DROP COLUMN extra")
    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE resources SET resource = json_merge_patch(resource, "
                    "'{\"subject\":{\"reference\":\"Patient/x\"}}') WHERE id = 'e1'")
    findings = [ReplayFinding("f", "p1", True)]

    def edit(reference: str) -> dict:
        return {"f": [{"op": "set_field", "resource": "Encounter/e1", "path": "subject.reference",
                       "value": reference}, EDIT]}

    assert run(db, findings, edit("Patient/p1")).impacts["f"]["state"] == "replay_confirmed"
    moved = run(db, findings, edit("Patient/p2")).impacts["f"]
    assert moved["state"] == "undetermined" and "another patient" in moved["error"]
