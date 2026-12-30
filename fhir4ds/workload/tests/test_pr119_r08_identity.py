"""PR119-R08: every derived artifact is bound to the snapshot and the workload it
was computed from.

The review's reproduction: a baseline saved from an OLD snapshot (p1 in the
Initial Population) was accepted by ``assess_workload(..., population_flags=...)``
on a MODIFIED snapshot (p1 no longer in it) and kept the stale ``True``. Now a
baseline carries an identity envelope and the assessment refuses one that does
not share its workload, contract hash, snapshot and terminology."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import duckdb
import pytest

from fhir4ds.workload import (
    IdentityError,
    PopulationRun,
    PredicateInfo,
    PredicateValue,
    ReplayFinding,
    contract_from_dict,
    extract_workload,
    run_baseline,
    run_replay,
)
from fhir4ds.workload.identity import file_snapshot_identity, named_snapshot_identity

from .test_assess_workload import SNAPSHOT, assess_workload
from .test_replay import CQL, IP, NUM, POPULATIONS, contract_of, loader, snapshot

CONTRACT = contract_of(CQL)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def baseline_of(path: Path, **options) -> dict:
    run = run_baseline(path, contract=CONTRACT, cql_text=CQL, library_loader=loader,
                       populations=POPULATIONS, **options)
    return json.loads(json.dumps(run.to_dict()))


def assess(path: Path, flags: dict | None, **options) -> dict:
    """Assess ``CONTRACT`` on the file-backed ``path`` through a read-only
    connection, naming the snapshot by the file's own identity."""
    with duckdb.connect(str(path), read_only=True) as db:
        return json.loads(assess_workload(
            CONTRACT, db, population_flags=flags,
            snapshot_identity=file_snapshot_identity(path), **options,
        ).to_json())


@pytest.fixture()
def old(tmp_path: Path) -> Path:
    """The ORIGINAL snapshot: p1 and p2 active, p1 in the Initial Population."""
    return snapshot(tmp_path / "snapshot.duckdb")


def deactivate_p1(path: Path) -> Path:
    """The same snapshot after p1's ``active`` was corrected to false."""
    with duckdb.connect(str(path)) as db:
        db.execute("UPDATE resources SET resource = json_merge_patch(resource, '{\"active\":false}') "
                   "WHERE id = 'p1'")
    return path


# --- the review's reproduction ----------------------------------------------

def test_r08_the_stale_baseline_is_refused_and_the_stale_flag_never_survives(old):
    stale = baseline_of(old)                       # p1 Initial Population: True
    assert stale["flags"]["p1"] == {IP: True, NUM: False}
    modified = deactivate_p1(old)                  # a correction in what is now another snapshot
    current = baseline_of(modified)                # the same workload on the modified snapshot
    assert current["flags"]["p1"] == {IP: False, NUM: False}
    with pytest.raises(IdentityError, match="snapshot") as info:
        assess(modified, stale)
    assert stale["identity"]["snapshot"]["sha256"] in str(info.value)
    assert current["identity"]["snapshot"]["sha256"] in str(info.value)
    # the CURRENT baseline is accepted, and carries the current flag
    assert assess(modified, current)["population_flags"]["flags"]["p1"] == {IP: False, NUM: False}


# --- the envelope --------------------------------------------------------------

def test_the_contract_hash_addresses_the_contract_content(old):
    assert CONTRACT.contract_hash == contract_of(CQL).contract_hash
    assert CONTRACT.contract_hash == CONTRACT.to_dict()["contract_hash"]
    assert contract_from_dict(json.loads(CONTRACT.to_json())).contract_hash == CONTRACT.contract_hash
    assert baseline_of(old)["identity"]["contract_hash"] == CONTRACT.contract_hash
    # other populations are another contract; the same populations in another order are not
    other = extract_workload(CQL, loader, workload_id="Main", workload_version="1.0.0",
                             populations={NUM: NUM, IP: IP})
    assert other.contract_hash == CONTRACT.contract_hash
    only_num = extract_workload(CQL, loader, workload_id="Main", workload_version="1.0.0",
                                populations={NUM: NUM})
    assert only_num.contract_hash != CONTRACT.contract_hash
    # a file edited after extraction (a requirement dropped, a version rewritten) is refused
    document = json.loads(CONTRACT.to_json())
    document["workload"]["version"] = "9.9.9"
    with pytest.raises(ValueError, match="contract_hash mismatch"):
        contract_from_dict(document)
    del document["contract_hash"]
    with pytest.raises(ValueError, match="contract_hash mismatch"):
        contract_from_dict(document)


def test_the_baseline_carries_what_it_was_computed_from(old, tmp_path):
    value_sets = tmp_path / "vs.json"
    value_sets.write_text(json.dumps({
        "resourceType": "ValueSet", "id": "extra", "url": "http://x/extra",
        "expansion": {"contains": [{"system": "http://sn", "code": "x"}]},
    }))
    run = run_baseline(
        old, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
        value_set_paths=[value_sets], parameters={"Measurement Period": {"start": "2024-01-01", "end": "2024-12-31"}},
    )
    envelope = run.to_dict()["identity"]
    assert envelope == {
        "identity_version": "1",
        "workload_id": "Main",
        "workload_version": "1.0.0",
        "contract_hash": CONTRACT.contract_hash,
        "snapshot": {"kind": "file", "sha256": sha256(old)},
        "terminology": ["http://x/extra", "http://x/vs-office"],
        "populations": {IP: [IP], NUM: [NUM]},
        "parameters": {"Measurement Period": {"start": "2024-01-01", "end": "2024-12-31"}},
    }
    # the round trip through JSON is the same run
    assert PopulationRun.from_dict(json.loads(json.dumps(run.to_dict()))) == run
    assert run.identity.snapshot == file_snapshot_identity(old)
    assert file_snapshot_identity(old)["sha256"] == sha256(old)


def test_the_assessment_records_its_own_envelope(old):
    plain = assess(old, None)
    assert plain["schema_version"] == "2"
    assert plain["identity"] == {
        "identity_version": "1",
        "workload_id": "Main",
        "workload_version": "1.0.0",
        "contract_hash": CONTRACT.contract_hash,
        "snapshot": {"kind": "file", "sha256": sha256(old)},
        "terminology": ["http://x/vs-office"],
        "populations": None,
    }
    assert "population_flags" not in plain
    with_baseline = assess(old, baseline_of(old))
    assert with_baseline["identity"] == plain["identity"]
    assert with_baseline["population_flags"]["identity"]["populations"] == {IP: [IP], NUM: [NUM]}


# --- every boundary refuses what does not match ------------------------------------

def test_a_baseline_of_another_population_selection_is_refused(old):
    """Two measure versions, two period or population inputs: the contract hash
    differs, so the baseline does not describe this workload."""
    other = extract_workload(CQL, loader, workload_id="Main", workload_version="1.0.0",
                             populations={"Other Pop": NUM})
    foreign = run_baseline(old, contract=other, cql_text=CQL, library_loader=loader,
                           populations={"Other Pop": NUM})
    with pytest.raises(IdentityError, match="contract_hash") as info:
        assess(old, json.loads(json.dumps(foreign.to_dict())))
    assert other.contract_hash in str(info.value) and CONTRACT.contract_hash in str(info.value)


def test_a_baseline_of_another_workload_version_is_refused(old):
    other = extract_workload(CQL, loader, workload_id="Main", workload_version="2.0.0",
                             populations=POPULATIONS)
    foreign = run_baseline(old, contract=other, cql_text=CQL, library_loader=loader, populations=POPULATIONS)
    with pytest.raises(IdentityError, match="workload_version"):
        assess(old, json.loads(json.dumps(foreign.to_dict())))


def test_a_baseline_of_another_workload_id_is_refused(old):
    foreign = run_baseline(
        old, contract=extract_workload(CQL, loader, workload_id="Other", workload_version="1.0.0",
                                       populations=POPULATIONS),
        cql_text=CQL, library_loader=loader, populations=POPULATIONS)
    with pytest.raises(IdentityError, match="workload_id"):
        assess(old, json.loads(json.dumps(foreign.to_dict())))


def test_another_terminology_is_refused(old, tmp_path):
    """The baseline loaded an expansion the assessment does not have: its flags
    were computed under other membership, so they are not this snapshot's answer."""
    extra = tmp_path / "extra.json"
    extra.write_text(json.dumps({
        "resourceType": "ValueSet", "id": "extra", "url": "http://x/extra",
        "expansion": {"contains": [{"system": "http://sn", "code": "x"}]},
    }))
    flags = baseline_of(old, value_set_paths=[extra])
    with pytest.raises(IdentityError, match="terminology"):
        assess(old, flags)
    assert assess(old, flags, loaded_valuesets=["http://x/extra"])["population_flags"] == flags


def test_the_same_patients_in_another_export_are_another_snapshot(old, tmp_path):
    """Two exports with the same patient ids and the same flags are still two
    snapshots: a baseline is bound to the file it was computed on."""
    other = tmp_path / "export-2.duckdb"
    with duckdb.connect(str(other)) as target:
        target.execute(f"ATTACH '{old}' AS source (READ_ONLY)")
        target.execute("CREATE TABLE resources AS SELECT * FROM source.resources")
        target.execute("CREATE TABLE valueset_codes AS SELECT * FROM source.valueset_codes")
    stale = baseline_of(old)
    assert baseline_of(other)["flags"] == stale["flags"]
    with pytest.raises(IdentityError, match="snapshot"):
        assess(other, stale)
    assert assess(other, baseline_of(other))["population_flags"]["flags"] == stale["flags"]


@pytest.mark.parametrize("corrupt, message", [
    (lambda run: run.pop("identity"), "no identity envelope"),
    (lambda run: run["identity"].pop("contract_hash"), "contract_hash"),
    (lambda run: run["identity"].pop("snapshot"), "snapshot"),
    (lambda run: run["populations"].__setitem__(0, "Denominator"), "labels"),
    (lambda run: run["flags"]["p1"].__setitem__("Denominator", True), "Denominator"),
    (lambda run: run["flags"]["p1"].pop(IP), "not exactly"),
    (lambda run: run["flags"]["p1"].__setitem__(IP, None), "not a Boolean"),
])
def test_a_baseline_with_a_missing_or_wrong_field_names_the_field(old, corrupt, message):
    run = baseline_of(old)
    corrupt(run)
    with pytest.raises((IdentityError, ValueError), match=message):
        assess(old, run)


def test_a_schema_one_baseline_without_an_envelope_is_refused_by_name(old):
    legacy = {"populations": [IP, NUM], "flags": {"p1": {IP: True, NUM: False}}}
    with pytest.raises(IdentityError, match="no identity envelope.*PR119-R08"):
        assess(old, legacy)
    with pytest.raises(IdentityError, match="identity"):
        PopulationRun.from_dict(legacy)


@pytest.mark.parametrize("identity", [None, "", "   "])
def test_an_assessment_needs_a_snapshot_identity(identity):
    from fhir4ds.workload import RequirementKind

    from .test_assess_workload import connect, contract, requirement

    with connect() as db:
        with pytest.raises(IdentityError, match="snapshot_identity is required"):
            assess_workload(contract(requirement(RequirementKind.RESOURCE)), db, snapshot_identity=identity)


def test_an_in_memory_snapshot_is_what_the_caller_names_it():
    from fhir4ds.workload import RequirementKind

    from .test_assess_workload import connect, contract, requirement

    contract_ = contract(requirement(RequirementKind.RESOURCE))
    with connect() as db:
        named = assess_workload(contract_, db, snapshot_identity=" export-2026-12 ")
        assert named.identity.snapshot == {"kind": "named", "name": "export-2026-12"}
        assert named.identity.snapshot == named_snapshot_identity("export-2026-12")
        file_backed = assess_workload(contract_, db, snapshot_identity={
            "kind": "file", "sha256": "0" * 64})
        assert file_backed.identity.snapshot["kind"] == "file"
        with pytest.raises(IdentityError, match="not a file"):
            assess_workload(contract_, db, snapshot_identity={"kind": "file", "sha256": "nope"})
        with pytest.raises(IdentityError, match="not a file"):
            assess_workload(contract_, db, snapshot_identity={"kind": "named"})
    # the test helper names its own snapshot: another name is another snapshot
    with connect() as db:
        assert assess_workload(contract_, db).identity.snapshot == {"kind": "named", "name": SNAPSHOT}


def test_the_baseline_refuses_a_contract_that_is_not_the_one_of_its_cql(old):
    """``run_baseline`` evaluates CQL; the contract must be THAT CQL's contract,
    or the envelope would bind the flags to a workload they do not evaluate."""
    other = extract_workload(CQL.replace('E.status = \'finished\'', 'E.status = \'arrived\''),
                             loader, workload_id="Main", workload_version="1.0.0", populations=POPULATIONS)
    with pytest.raises(IdentityError, match="contract_hash"):
        run_baseline(old, contract=other, cql_text=CQL, library_loader=loader, populations=POPULATIONS)
    with pytest.raises(IdentityError, match="contract_hash"):
        run_replay(old, contract=other, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                   findings=[ReplayFinding("f", "p1", True)],
                   edits={"f": [{"op": "remove_resource", "resource": "Encounter/e1"}]})
    # a contract of other populations is refused the same way
    with pytest.raises(IdentityError, match="contract_hash"):
        run_baseline(old, contract=CONTRACT, cql_text=CQL, library_loader=loader,
                     populations={NUM: NUM})


def test_a_replay_of_the_modified_snapshot_is_the_modified_snapshot(old):
    """No wrong baseline becomes a replay state: the replay computes its own
    baseline on the file it is given and binds it to that file."""
    edit = {"f": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}]}
    before = run_replay(old, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                        findings=[ReplayFinding("f", "p1", True)], edits=edit)
    modified = deactivate_p1(old)
    after = run_replay(modified, contract=CONTRACT, cql_text=CQL, library_loader=loader,
                       populations=POPULATIONS, findings=[ReplayFinding("f", "p1", True)], edits=edit)
    assert before.baseline.flags["p1"] == {IP: True, NUM: False}
    assert after.baseline.flags["p1"] == {IP: False, NUM: False}
    assert before.baseline.identity.snapshot != after.baseline.identity.snapshot
    assert before.impacts["f"]["state"] == after.impacts["f"]["state"] == "replay_confirmed"
    assert after.impacts["f"]["before"] == {IP: False, NUM: False}
    # neither run wrote its snapshot: a second replay of the same file is the same run
    assert run_replay(modified, contract=CONTRACT, cql_text=CQL, library_loader=loader, populations=POPULATIONS,
                      findings=[ReplayFinding("f", "p1", True)], edits=edit).baseline == after.baseline


def test_a_loader_returning_a_parsed_library_is_refused_not_guessed(old, tmp_path):
    """The loader returns CQL text (the ``extract_workload`` shape); a parsed
    library is a typed error, never silently skipped."""
    from fhir4ds.cql import parse_cql

    include_cql = tmp_path / "Main.cql"
    include_cql.write_text(CQL + 'include Common version \'1.0.0\' called C\n')
    (tmp_path / "Common.cql").write_text("library Common version '1.0.0'\nusing FHIR version '4.0.1'\n")
    contract_ = extract_workload(include_cql.read_text(), lambda alias, version: (
        tmp_path / f"{alias}.cql").read_text(), workload_id="Main", workload_version="1.0.0",
        populations=POPULATIONS)
    def parsed_loader(alias: str, version: str | None = None) -> object:
        return parse_cql((tmp_path / f"{alias}.cql").read_text())

    with pytest.raises(IdentityError, match="CQL text"):
        run_baseline(old, contract=contract_, cql_text=include_cql.read_text(),
                     library_loader=parsed_loader, populations=POPULATIONS)


def test_the_library_and_include_identities_are_in_the_hash(tmp_path):
    main = tmp_path / "Main.cql"
    main.write_text(CQL + 'include Common version \'1.0.0\' called C\n')
    common = tmp_path / "Common.cql"
    common.write_text("library Common version '1.0.0'\nusing FHIR version '4.0.1'\n")
    loader_ = lambda alias, version: (tmp_path / f"{alias}.cql").read_text()  # noqa: E731
    with_include = extract_workload(main.read_text(), loader_, workload_id="Main",
                                    workload_version="1.0.0", populations=POPULATIONS)
    assert [lib["name"] for lib in with_include.to_dict()["libraries"]] == ["Main", "Common"]
    common.write_text(common.read_text().replace("version '1.0.0'", "version '2.0.0'"))
    bumped = extract_workload(main.read_text(), loader_, workload_id="Main",
                              workload_version="1.0.0", populations=POPULATIONS)
    assert bumped.libraries[1].version == "2.0.0" and bumped.libraries[1].declared_version == "1.0.0"
    assert bumped.contract_hash != with_include.contract_hash


def test_a_contract_read_from_a_file_decides_evaluability_by_its_own_digits():
    """The contract schema takes any ``-?d+(.d+)?`` decimal text, whoever
    wrote the file. A file that calls a predicate with a decimal the JSON
    store does not carry ``supported`` is still not evaluated: the assessment
    consults the same rule (CR-010)."""
    from fhir4ds.workload import RequirementKind, RequirementStatus, Scalar, contract_from_dict
    from fhir4ds.workload.assess import AssessmentStatus, InputReason
    from fhir4ds.workload.contract import SCHEMA_VERSION, contract_hash, predicate_is_evaluable

    from .test_assess_workload import assess_workload, connect, contract, requirement

    not_carried = "0.10000000000000001"
    predicate = requirement(RequirementKind.PREDICATE, "Observation", element_path="valueDecimal",
                            predicate=PredicateInfo("comparison", "=", PredicateValue(
                                "decimal", not_carried, (Scalar("decimal", not_carried),))))
    data = {**contract(predicate).to_dict(), "schema_version": SCHEMA_VERSION}  # the helper labels its contract "1"
    data["requirements"][0]["status"] = "supported"
    content = {k: v for k, v in data.items() if k != "contract_hash"}
    data = {"contract_hash": contract_hash(content), **content}  # re-addressed: the file was edited
    (read,) = contract_from_dict(data).requirements
    assert read.status is RequirementStatus.SUPPORTED
    assert predicate_is_evaluable(read.predicate) is False
    db = connect([("o1", "Observation", {"resourceType": "Observation", "id": "o1", "valueDecimal": 0.1}, "p1")])
    row = assess_workload(contract_from_dict(data), db).assessment(read.id)
    assert row.status is AssessmentStatus.UNAVAILABLE
    assert [item.reason for item in row.unavailable_inputs] == [InputReason.PREDICATE_NOT_EVALUABLE]
    assert row.matching_records is None
