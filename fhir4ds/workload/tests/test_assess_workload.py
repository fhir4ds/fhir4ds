"""Assessment tests (FEATURE_WORKLOAD_AWARE_QUALITY_REPORTING §5.4, §8).

Synthetic rows per requirement kind; unavailable inputs; empty table; choice
paths; one grouped query per resource type; determinism; quoted SQL (INV-5).
"""

from __future__ import annotations

import dataclasses
import json
import typing as _t

import duckdb
import pytest

from fhir4ds.workload import (
    CoverageSummary,
    PredicateInfo,
    PredicateValue,
    ProfileInfo,
    Requirement,
    RequirementKind,
    RequirementStatus,
    Scalar,
    SourceRef,
    TerminologyInfo,
    TerminologyKind,
    WorkloadContract,
    WorkloadInfo,
)
from fhir4ds.workload.assess import AssessmentStatus
from fhir4ds.workload.assess import assess_workload as _assess_workload
from fhir4ds.workload.assess import build_grouped_query
from fhir4ds.workload.contract import requirement_id

from .test_extract_workload_contract import PREDICATE_VALUE_FORMS, _predicate_form_contract

ROWS: list[tuple[str, str, dict, str | None]] = [
    ("e1", "Encounter", {
        "resourceType": "Encounter", "id": "e1", "status": "finished",
        "meta": {"profile": ["http://p/inpatient"]},
        "class": {"code": "IMP"},
        "type": [{"coding": [{"system": "http://sn", "code": "ov"}]}],
        "period": {"start": "2024-05-01"},
        "participant": [{"individual": {"reference": "Practitioner/x"}}],
    }, "p1"),
    ("e2", "Encounter", {
        "resourceType": "Encounter", "id": "e2", "status": "planned",
        "type": [{"coding": [{"code": "ov"}]}],
        "period": {"start": "2025-01-01T08:00:00"},
        "participant": [{"individual": {"reference": "Practitioner/gone"}}],
    }, "p2"),
    ("p1", "Patient", {"resourceType": "Patient", "id": "p1", "birthDate": "1980-01-01"}, "p1"),
    ("p2", "Patient", {"resourceType": "Patient", "id": "p2"}, "p2"),
    ("t1", "Task", {"resourceType": "Task", "id": "t1", "focus": {"reference": "Encounter/e1"}}, "p1"),
    ("t2", "Task", {"resourceType": "Task", "id": "t2", "focus": {"reference": "Encounter/zz"}}, "p2"),
]


#: every assessment in these tests reads an IN-MEMORY connection: the caller
#: names that snapshot (PR119-R08); ``None`` is refused (tested below)
SNAPSHOT = "test-snapshot"


def assess_workload(contract: WorkloadContract, connection: _t.Any, **options: _t.Any) -> _t.Any:
    """``assess_workload`` on the in-memory test snapshot ``SNAPSHOT``."""
    options.setdefault("snapshot_identity", SNAPSHOT)
    return _assess_workload(contract, connection, **options)


def connect(rows: _t.Sequence[tuple[str, str, dict, str | None]] = ROWS, *, patient: str = "patient_id"):
    db = duckdb.connect()
    db.execute(
        f"CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, {patient} VARCHAR)"
    )
    parameters = [(rid, kind, json.dumps(resource), pat) for rid, kind, resource, pat in rows]
    if parameters:
        db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?)", parameters)
    db.execute(
        "CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)"
    )
    db.executemany(
        "INSERT INTO valueset_codes VALUES (?, ?, ?, NULL)",
        [("http://vs/ov", "http://sn", "ov"), ("http://vs/ov", None, "nocode-system")],
    )
    return db


def requirement(kind: RequirementKind, resource_type: str | None = "Encounter", **fields: _t.Any) -> Requirement:
    base: dict[str, _t.Any] = {
        "id": "", "kind": kind, "resource_type": resource_type, "profile": None, "terminology": None,
        "element_path": None, "predicate": None, "dependency": (), "source": SourceRef("L", "D", "root"),
        "status": RequirementStatus.SUPPORTED,
    }
    base.update(fields)
    req = Requirement(**base)
    return dataclasses.replace(req, id=requirement_id("w", "1", req.identity()))


def contract(*requirements: Requirement) -> WorkloadContract:
    return WorkloadContract(
        "1", WorkloadInfo("w", "1", None, "library", "L"), (), tuple(sorted(requirements, key=lambda r: r.id)),
        (), CoverageSummary(1, 1, 0, 0, 0, 0, 0),
    )


def by_id(assessment: _t.Any, req: Requirement) -> dict[str, _t.Any]:
    return assessment.to_dict()["requirements"][[r.id for r in assessment.contract.requirements].index(req.id)]


def values(assessment: _t.Any, req: Requirement) -> tuple[str, _t.Any, _t.Any, _t.Any]:
    row = by_id(assessment, req)
    return row["status"], row["matching_records"], row["distinct_patients"], [
        item["reason"] for item in row["unavailable_inputs"]
    ]


def test_each_kind_counts_records_and_patients():
    db = connect()
    reqs = [
        requirement(RequirementKind.RESOURCE),
        requirement(RequirementKind.PROFILE, profile=ProfileInfo("IP", None, "http://p/inpatient", "Encounter", True)),
        requirement(RequirementKind.PROFILE, profile=ProfileInfo("Info", None, "http://p/inpatient", "Encounter", False)),
        requirement(RequirementKind.ELEMENT, element_path="period.start"),
        requirement(RequirementKind.ELEMENT, element_path="participant.individual"),
        requirement(RequirementKind.PREDICATE, element_path="status",
                    predicate=PredicateInfo("status", "=", PredicateValue("string", "'finished'", (Scalar("string", "finished"),)))),
        requirement(RequirementKind.PREDICATE, element_path="status",
                    predicate=PredicateInfo("status", "!=", PredicateValue("string", "'finished'", (Scalar("string", "finished"),)))),
        requirement(RequirementKind.PREDICATE, element_path="period.start",
                    predicate=PredicateInfo("comparison", ">=", PredicateValue("datetime", "@2025-01-01", (Scalar("datetime", "2025-01-01"),)))),
        requirement(RequirementKind.TERMINOLOGY, element_path="type",
                    terminology=TerminologyInfo(TerminologyKind.VALUESET, "OV", "http://vs/ov")),
        requirement(RequirementKind.TERMINOLOGY, element_path="type",
                    terminology=TerminologyInfo(TerminologyKind.VALUESET, "Missing", "http://vs/none")),
        requirement(RequirementKind.TERMINOLOGY, element_path="type",
                    terminology=TerminologyInfo(TerminologyKind.VALUESET, "Undeclared", None)),
        requirement(RequirementKind.TERMINOLOGY, element_path="type",
                    terminology=TerminologyInfo(TerminologyKind.CODE, "C", None, code="ov", system="http://sn")),
        requirement(RequirementKind.PREDICATE, element_path="type",
                    predicate=PredicateInfo("category", "in", PredicateValue("valueset", '"OV"', (Scalar("symbol", "OV"),)))),
        requirement(RequirementKind.PREDICATE, element_path="period.start",
                    predicate=PredicateInfo("temporal", "during", PredicateValue("other", '"MP"'))),
    ]
    reqs = [dataclasses.replace(r, terminology=dataclasses.replace(r.terminology, id="OV"))
            if r.terminology is not None and r.terminology.id == "OV" else r for r in reqs]
    assessment = assess_workload(contract(*reqs), db)
    assert values(assessment, reqs[0]) == ("assessed", 2, 2, [])
    assert values(assessment, reqs[1]) == ("assessed", 1, 1, [])
    assert by_id(assessment, reqs[1])["informational"] is False
    assert values(assessment, reqs[2]) == ("assessed", 1, 1, [])
    assert by_id(assessment, reqs[2])["informational"] is True
    assert values(assessment, reqs[3]) == ("assessed", 2, 2, [])
    assert values(assessment, reqs[4]) == ("assessed", 2, 2, [])
    assert values(assessment, reqs[5]) == ("assessed", 1, 1, [])
    assert values(assessment, reqs[6]) == ("assessed", 1, 1, [])
    assert values(assessment, reqs[7]) == ("assessed", 1, 1, [])
    assert values(assessment, reqs[8]) == ("assessed", 1, 1, [])  # system must match when both carry one
    assert values(assessment, reqs[9]) == ("unavailable", None, None, ["valueset_not_loaded"])
    assert values(assessment, reqs[10]) == ("unavailable", None, None, ["valueset_without_url"])
    assert values(assessment, reqs[11]) == ("assessed", 1, 1, [])
    assert values(assessment, reqs[12]) == ("assessed", 1, 1, [])  # the value set filter, same as reqs[8]
    # the patients with a matching record: what the report's projection reads
    assert by_id(assessment, reqs[5])["matching_patients"] == ["p1"]
    assert by_id(assessment, reqs[0])["matching_patients"] == ["p1", "p2"]
    assert by_id(assessment, reqs[9])["matching_patients"] is None  # never a defaulted []
    assert values(assessment, reqs[13]) == ("unavailable", None, None, ["predicate_not_evaluable"])


def test_an_integer_predicate_compares_numerically_and_an_empty_list_is_not_evaluable():
    rows = [
        ("p1", "Patient", {"resourceType": "Patient", "id": "p1", "multipleBirthInteger": 3}, "p1"),
        ("p2", "Patient", {"resourceType": "Patient", "id": "p2", "multipleBirthInteger": 3.0}, "p2"),
        ("p3", "Patient", {"resourceType": "Patient", "id": "p3", "multipleBirthInteger": 2}, "p3"),
    ]
    three = requirement(RequirementKind.PREDICATE, "Patient", element_path="multipleBirthInteger",
                        predicate=PredicateInfo("comparison", "=", PredicateValue("integer", "3", (Scalar("integer", 3),))))
    greater = requirement(RequirementKind.PREDICATE, "Patient", element_path="multipleBirthInteger",
                          predicate=PredicateInfo("comparison", ">=", PredicateValue(
                              "integer", "3", (Scalar("integer", 3),))))
    empty = requirement(RequirementKind.PREDICATE, "Patient", element_path="multipleBirthInteger",
                        predicate=PredicateInfo("comparison", "in", PredicateValue("list", "{}")))
    assessment = assess_workload(contract(three, greater, empty), connect(rows))
    # a number, not the text '3': the JSON number 3.0 equals the literal 3
    assert values(assessment, three) == ("assessed", 2, 2, [])
    assert values(assessment, greater) == ("assessed", 2, 2, [])
    # `{}` has no element to compare with: not evaluated, never a binder error
    assert values(assessment, empty) == ("unavailable", None, None, ["predicate_not_evaluable"])


def test_loaded_valuesets_without_codes_are_measured_not_unavailable():
    db = connect()
    req = requirement(RequirementKind.TERMINOLOGY, element_path="type",
                      terminology=TerminologyInfo(TerminologyKind.VALUESET, "E", "http://vs/empty"))
    assert values(assess_workload(contract(req), db), req)[0] == "unavailable"
    assert values(assess_workload(contract(req), db, loaded_valuesets=["http://vs/empty"]), req) == (
        "assessed", 0, 0, []
    )


def test_reference_present_and_resolved_separately():
    db = connect()
    req = requirement(RequirementKind.REFERENCE, "Task", element_path="focus")
    row = by_id(assess_workload(contract(req), db), req)
    assert (row["matching_records"], row["distinct_patients"]) == (2, 2)
    assert (row["resolved_records"], row["resolved_distinct_patients"]) == (1, 1)


def test_empty_table_and_missing_types_are_measured_zeros():
    db = connect(())
    req = requirement(RequirementKind.RESOURCE)
    assert values(assess_workload(contract(req), db), req) == ("assessed", 0, 0, [])


def test_context_and_absent_parts_are_not_applicable_or_unavailable():
    db = connect()
    ctx = requirement(RequirementKind.CONTEXT, "Patient")
    ctx = dataclasses.replace(ctx, resource_type=None)
    nop = requirement(RequirementKind.ELEMENT)
    unt = requirement(RequirementKind.TERMINOLOGY,
                      terminology=TerminologyInfo(TerminologyKind.CODESYSTEM, "SN", "http://sn"))
    nopred = requirement(RequirementKind.PREDICATE, element_path="status",
                         predicate=PredicateInfo("status", "=", PredicateValue("call", "F()")))
    assessment = assess_workload(contract(ctx, nop, unt, nopred), db)
    assert values(assessment, ctx) == ("not_applicable", None, None, ["no_resource_type"])
    assert values(assessment, nop) == ("unavailable", None, None, ["no_element_path"])
    assert values(assessment, unt) == ("unavailable", None, None, ["codesystem_not_assessed"])
    assert values(assessment, nopred) == ("unavailable", None, None, ["predicate_not_evaluable"])
    rows = assessment.to_dict()["requirements"]
    assert all(row["matching_records"] is not None for row in rows if row["status"] == "assessed")
    assert all(row["matching_records"] is None for row in rows if row["status"] != "assessed")


def test_patient_ref_column_is_read_when_patient_id_is_absent():
    db = connect(patient="patient_ref")
    req = requirement(RequirementKind.RESOURCE)
    assert values(assess_workload(contract(req), db), req) == ("assessed", 2, 2, [])


def test_choice_paths_and_predicate_value_lists():
    db = connect([("o1", "Observation", {
        "resourceType": "Observation", "id": "o1", "status": "final",
        "valueQuantity": {"value": 5, "unit": "%"},
    }, "p1"), ("o2", "Observation", {"resourceType": "Observation", "id": "o2",
                                      "status": "amended", "valueString": "low"}, "p1")])
    qty = requirement(RequirementKind.ELEMENT, "Observation", element_path="valueQuantity.value")
    cls = requirement(RequirementKind.PREDICATE, "Observation", element_path="status",
                      predicate=PredicateInfo("status", "in",
                                              PredicateValue("list", "{'final', 'corrected'}", (Scalar("string", "final"), Scalar("string", "corrected")))))
    eq = requirement(RequirementKind.PREDICATE, "Observation", element_path="status",
                     predicate=PredicateInfo("status", "~", PredicateValue("string", "' Final '", (Scalar("string", " Final "),))))
    num = requirement(RequirementKind.PREDICATE, "Observation", element_path="valueQuantity.value",
                      predicate=PredicateInfo("comparison", ">=", PredicateValue("decimal", "5.0", (Scalar("decimal", "5.0"),))))
    bad = requirement(RequirementKind.PREDICATE, "Observation", element_path="valueQuantity.value",
                      predicate=PredicateKindHelper())
    assessment = assess_workload(contract(qty, cls, eq, num, bad), db)
    assert values(assessment, qty) == ("assessed", 1, 1, [])
    assert values(assessment, cls) == ("assessed", 1, 1, [])
    assert values(assessment, eq) == ("assessed", 1, 1, [])
    assert values(assessment, num) == ("assessed", 1, 1, [])
    assert values(assessment, bad) == ("unavailable", None, None, ["predicate_not_evaluable"])


def PredicateKindHelper() -> PredicateInfo:
    return PredicateInfo("comparison", "=", PredicateValue("quantity", "5 '%'"))


def test_one_grouped_query_per_resource_type_and_determinism():
    db = connect()
    reqs = [requirement(RequirementKind.RESOURCE), requirement(RequirementKind.ELEMENT, element_path="status"),
            requirement(RequirementKind.RESOURCE, "Task"), requirement(RequirementKind.RESOURCE, "Patient")]
    seen: list[str] = []

    class Spy:
        def __init__(self, inner): self._inner = inner

        def execute(self, sql, *args, **kw):
            seen.append(sql)
            return self._inner.execute(sql, *args, **kw)

    first = assess_workload(contract(*reqs), Spy(db))
    grouped = [sql for sql in seen if "count(*) FILTER" in sql]
    assert len(grouped) == 3
    assert sum("FROM \"resources\" AS \"fhir4ds_workload_rows\" WHERE \"fhir4ds_workload_rows\".\"resourceType\" = 'Encounter'"
               in sql for sql in grouped) == 1
    encounters = next(sql for sql in grouped if "\"resourceType\" = 'Encounter'" in sql)
    assert encounters.count("count(*) FILTER") == 2  # resource + status element
    second = assess_workload(contract(*reversed(reqs)), db)
    assert first.to_json() == second.to_json()
    assert [r.requirement_id for r in first.requirements] == sorted(r.id for r in reqs)


def test_contract_text_cannot_inject_sql():
    """INV-5: contract text is data. Every literal is quoted, every path segment
    is an element name, so nothing from a contract reaches SQL as syntax."""
    db = connect()
    hostile_profile = "x') OR 1=1 --"
    profile = requirement(RequirementKind.PROFILE,
                          profile=ProfileInfo("P", None, hostile_profile, "Encounter", True))
    assert by_id(assess_workload(contract(profile), db), profile)["matching_records"] == 0
    value = requirement(RequirementKind.PREDICATE, element_path="status",
                        predicate=PredicateInfo("status", "=", PredicateValue("string", "'x'' OR 1=1 --'", (Scalar("string", "x' OR 1=1 --"),))))
    assert by_id(assess_workload(contract(value), db), value)["matching_records"] == 0
    vs = requirement(RequirementKind.TERMINOLOGY, element_path="type",
                     terminology=TerminologyInfo(TerminologyKind.VALUESET, "V", "x' OR 1=1 --"))
    assert values(assess_workload(contract(vs), db), vs) == ("unavailable", None, None, ["valueset_not_loaded"])
    for bad_path in ("status') OR 1=1 --", 'a"; DROP TABLE resources; --', "$.status", "status; --"):
        with pytest.raises(ValueError, match="not an element name"):
            assess_workload(contract(requirement(RequirementKind.ELEMENT, element_path=bad_path)), db)
    with pytest.raises(duckdb.CatalogException, match='resources"" OR 1=1 --'):
        assess_workload(contract(profile), db, source_table='resources" OR 1=1 --')
    sql, = [build_grouped_query('res"ources', 'patient"_id', "Enc'ounter", ["TRUE"])]
    assert '"res""ources"' in sql and '"patient""_id"' in sql and "'Enc''ounter'" in sql
    assert db.execute("SELECT count(*) FROM resources").fetchone() == (len(ROWS),)


def test_an_extracted_predicate_is_assessed_from_its_typed_value():
    """The extractor hands the assessment the value, not CQL text to re-parse
    (a comma or a doubled quote inside a string literal must not change the
    answer)."""
    from .test_extract_workload_contract import extract

    cql = extract(
        "define \"Pop\": [Encounter] E where E.status in {'a,b', 'it''s'}\n"
        "define \"One\": [Encounter] E where E.status = 'it''s'\n",
        kind="measure", populations={"pop": "Pop", "one": "One"},
    )
    db = connect([
        ("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": "a,b"}, "p1"),
        ("e2", "Encounter", {"resourceType": "Encounter", "id": "e2", "status": "it's"}, "p2"),
        ("e3", "Encounter", {"resourceType": "Encounter", "id": "e3", "status": "finished"}, "p3"),
    ])
    rows = {r.requirement_id: r for r in assess_workload(cql, db).requirements}
    predicates = [r for r in rows.values() if r.kind == "predicate"]
    assert len(predicates) == 2
    assert all(r.status.value == "assessed" for r in predicates)
    # the list predicate matches both rows (the old text parser split 'a,b' in two)
    assert sorted((r.matching_records, r.matching_patients) for r in predicates) == [
        (1, ("p2",)), (2, ("p1", "p2"))]
    # the contract carries the values typed; the text is only the rendering
    values = [r.predicate.value for r in cql.requirements if r.predicate is not None]
    assert sorted(tuple((i.kind, i.value) for i in v.items) for v in values) == [
        (("string", "a,b"), ("string", "it's")), (("string", "it's"),)]


# ---------------------------------------------------------------------------
# CR-019: the extractor's status and the assessment's evaluability agree
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(PREDICATE_VALUE_FORMS))
def test_the_extractors_status_follows_the_assessments_evaluability(name: str):
    """For every predicate the extractor emits, the assessment's own answer
    decides: ``predicate_not_evaluable`` means ``partial``; an evaluable value
    form is ``supported``. The rule the extractor cites is the one this
    module's planner consults first."""
    from fhir4ds.workload.contract import predicate_is_evaluable

    contract = _predicate_form_contract(name)
    predicates = [r for r in contract.requirements if r.predicate is not None]
    assert predicates
    rows = {r.requirement_id: r for r in assess_workload(contract, connect()).requirements}
    for requirement in predicates:
        row = rows[requirement.id]
        reasons = [u.reason for u in (row.unavailable_inputs or ())]
        if "predicate_not_evaluable" in reasons:
            assert requirement.status is RequirementStatus.PARTIAL, name
            assert not predicate_is_evaluable(requirement.predicate)
        elif row.status.value == "assessed":
            # the element path may itself be beyond the schema registry: only
            # the value form is under test here
            assert predicate_is_evaluable(requirement.predicate), name
            if not any(r.status is RequirementStatus.PARTIAL and r.predicate is None
                       and r.element_path == requirement.element_path
                       for r in contract.requirements):
                assert requirement.status is RequirementStatus.SUPPORTED, name


def test_pr119_r07_the_valueset_table_is_looked_up_by_identity_never_discovered(tmp_path):
    """The fixture connection's own ``valueset_codes`` holds ``http://vs/ov``; a
    second database with the SAME table name holds the office value set. The
    bare name is the connection's own table only: the other catalog is never
    discovered, and the office requirement says ``valueset_not_loaded``."""
    from fhir4ds.workload.assess import _valueset_urls
    from fhir4ds.workload.replay import load_terminology, table_exists

    other = tmp_path / "other.duckdb"
    with duckdb.connect(str(other)) as db:
        db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
        db.execute("INSERT INTO valueset_codes VALUES ('http://x/vs-office', 'http://sn', 'ov', NULL)")
    with connect([
        ("e1", "Encounter", {"resourceType": "Encounter", "id": "e1", "status": "finished",
                             "type": [{"coding": [{"system": "http://sn", "code": "ov"}]}]}, "p1"),
    ]) as db:
        db.execute(f"ATTACH '{other}' AS other_db (READ_ONLY)")
        assert _valueset_urls(db, "valueset_codes") == {"http://vs/ov"}  # own table only
        assert table_exists(db, '"valueset_codes"') is True
        assert table_exists(db, 'other_db.main."valueset_codes"') is True
        assert table_exists(db, 'no_such.main."valueset_codes"') is False
        (row,) = assess_workload(contract(requirement(
            RequirementKind.TERMINOLOGY, "Encounter", element_path="type",
            terminology=TerminologyInfo(TerminologyKind.VALUESET, "Office Visit", "http://x/vs-office", None, None, None, None),
        )), db).requirements
        assert row.status.value == "unavailable"
        assert [u.reason.value for u in row.unavailable_inputs] == ["valueset_not_loaded"]

        # the ONE helper replay uses loads the snapshot table by its qualified identity,
        # on top of what the connection already has (additive, disjoint URLs here)
        assert load_terminology(db, snapshot_valueset_table='other_db.main."valueset_codes"') == {
            "http://x/vs-office"}
        assert _valueset_urls(db, "valueset_codes") == {"http://vs/ov", "http://x/vs-office"}
        # a snapshot without the table, and no files: nothing loaded, no error
        with duckdb.connect() as empty:
            assert load_terminology(empty, snapshot_valueset_table=None) == set()
            assert load_terminology(empty, snapshot_valueset_table="no_such.main.valueset_codes") == set()


def test_assessment_sql_runs_on_a_registered_fhir4ds_connection_amux_353():
    """AMUX-353: the assessment's generated SQL uses builtin names — two-argument
    ``trim`` and ``lower`` — that the CQL macro package shadows on a connection
    registered through the public ``fhir4ds.register()``. The public assessment
    must answer identically on a normal registered connection and on plain
    DuckDB, while the CQL ``Trim`` macro keeps its one-argument semantics."""
    import fhir4ds
    from .test_pr119_r04_predicate_operators import S, named, obs

    # a named code with the CQL equivalence operator: the generated SQL compares
    # by the whitespace-collapsing key, which is where the builtin trim is used
    term, predicate = named("  c  ")
    rows = [obs("o1", [{"system": S, "code": "C"}], "p1")]
    plain = connect(rows)
    registered = connect(rows)
    assert fhir4ds.register(registered) is not None
    # the CQL Trim macro keeps its (one-argument) semantics on that connection
    assert registered.execute("SELECT Trim('  x  ')").fetchone()[0] == "x"

    contracts = contract(term, predicate("~"))
    unregistered_answer = assess_workload(contracts, plain)
    registered_answer = assess_workload(contracts, registered)
    for assessment in (unregistered_answer, registered_answer):
        row = by_id(assessment, predicate("~"))
        assert row["status"] == AssessmentStatus.ASSESSED and row["matching_records"] == 1
        assert row["distinct_patients"] == 1
