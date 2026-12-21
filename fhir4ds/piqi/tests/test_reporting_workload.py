"""Workload projections on the quality report (FEATURE_WORKLOAD_AWARE_QUALITY_REPORTING §5.5, §8).

Identity per INV-4 (against the baseline the dev code wrote), finding scope for
the three finding shapes, the relevance rules, the CSV guard, the HTML section,
the reporting CLI's ``--workload``. The assessments are built with synthetic
rows through ``fhir4ds.workload`` (tests may import it; ``piqi`` may not).
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import typing as _t
from pathlib import Path

import duckdb
import pytest

import fhir4ds.piqi.reporting as reporting
from fhir4ds.piqi.reporting import (
    DEFAULT_CHECKS,
    RELEVANCE_NO_MATCHING_RECORD,
    RELEVANCE_POTENTIAL,
    RELEVANCE_UNAVAILABLE,
    RELEVANCE_UNSCOPED,
    Check,
    SourceContext,
    build_quality_report,
    check_scope,
    rubric_scope,
    write_quality_report,
)

FIXTURES = Path(__file__).parent / "fixtures"
BASELINE = FIXTURES / "findings_baseline.csv"
ROW = tuple[str, str, dict, str]

ROWS: list[ROW] = [
    ("o1", "Observation", {}, "p"),
    ("o2", "Observation", {"status": "preliminary"}, "p"),
    ("e1", "Encounter", {"period": {"start": "2025-01-02", "end": "2025-01-01"}}, "p"),
    ("e2", "Encounter", {"period": {"start": "2025", "end": "2024"}}, "p"),
    ("r1", "ServiceRequest", {}, "p"),
    ("t1", "Task", {"focus": {"reference": "ServiceRequest/r1"}}, "p"),
    ("t2", "Task", {"focus": {"reference": "ServiceRequest/missing"}}, "p"),
    ("l1", "Observation", {"status": "final", "valueQuantity": {"value": 5, "code": "%"}}, "p"),
    ("l2", "Observation", {"status": "final", "valueQuantity": {"value": 5}}, "p"),
    # the view reads Patient/id as the patient, so the column must agree with it
    ("pat1", "Patient", {"resourceType": "Patient", "id": "pat1", "birthDate": "2025-02-30"}, "pat1"),
    ("lab1", "Observation", {
        "resourceType": "Observation", "id": "lab1", "status": "final",
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                  "code": "laboratory"}]}],
        "code": {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]},
        "effectiveDateTime": "2025-01-01",
    }, "q"),
]
CHECKS = DEFAULT_CHECKS + (
    Check("referral", "Task", "$.focus.reference", "registry", "Verify link",
          reference_target="ServiceRequest"),
    Check("unit", "Observation", "$.valueQuantity.unit", "laboratory", "Verify unit",
          when_path="$.valueQuantity.value", alternate_field="$.valueQuantity.code"),
)
LINKAGE = {
    "resourceType": "Linkage", "id": "l", "active": True,
    "item": [{"type": "source", "resource": {"reference": "Observation/l1"}},
             {"type": "alternate", "resource": {"reference": "Observation/l2"}}],
}


def connect(rows: _t.Sequence[ROW] = ROWS) -> duckdb.DuckDBPyConnection:
    db = duckdb.connect(config={"allow_unsigned_extensions": "true"})
    db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
    db.executemany(
        "INSERT INTO resources VALUES (?, ?, ?, ?)",
        [(rid, kind, json.dumps(resource), patient) for rid, kind, resource, patient in rows],
    )
    import fhir4ds

    fhir4ds.register(db)
    return db


def assessment_mapping(db, *requirements, snapshot_identity: str = "piqi-test-snapshot") -> dict:
    from fhir4ds.workload.assess import assess_workload
    from fhir4ds.workload.contract import CoverageSummary, WorkloadContract, WorkloadInfo

    contract = WorkloadContract(
        "1", WorkloadInfo("measure-x", "1", None, "measure", "Main"), (),
        tuple(sorted(requirements, key=lambda r: r.id)), (), CoverageSummary(1, 1, 0, 0, 0, 0, 0),
    )
    # an in-memory connection: the caller names its snapshot (PR119-R08)
    return json.loads(assess_workload(contract, db, snapshot_identity=snapshot_identity).to_json())


def rename(mapping: dict, workload: str, version: str) -> dict:
    """Give an assessment mapping another workload id/version in BOTH places the
    report reads them (``workload`` and the identity envelope, PR119-R08)."""
    mapping["workload"]["id"] = workload
    mapping["workload"]["version"] = version
    mapping["identity"]["workload_id"] = workload
    mapping["identity"]["workload_version"] = version
    return mapping


def req(kind, resource_type, element_path=None):
    import dataclasses

    from fhir4ds.workload.contract import (
        Requirement,
        RequirementKind,
        RequirementStatus,
        SourceRef,
        requirement_id,
    )

    requirement = Requirement(
        id="", kind=RequirementKind(kind), resource_type=resource_type, profile=None,
        terminology=None, element_path=element_path, predicate=None, dependency=(),
        source=SourceRef("Main", "D", "root"), status=RequirementStatus.SUPPORTED,
    )
    return dataclasses.replace(requirement, id=requirement_id("measure-x", "1", requirement.identity()))


def rows_of(report) -> dict[str, dict]:
    return {(row["workload"], row["requirement_id"]): row for row in report.workload_coverage}


def test_piqi_never_imports_workload():
    source = Path(reporting.__file__).read_text(encoding="utf-8")
    assert "workload import" not in source and "import fhir4ds.workload" not in source
    assert "from ..workload" not in source
    code = "import fhir4ds.piqi.reporting, sys; print('fhir4ds.workload' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_identity_without_workload_matches_the_dev_baseline(tmp_path):
    """INV-4: every pre-existing column and every finding_id is unchanged."""
    with connect() as db:
        report = build_quality_report(db, "sample", SourceContext("<feed>", "1"),
                                      checks=CHECKS, dedup_linkage=[LINKAGE])
    write_quality_report(report, tmp_path)
    with (tmp_path / "findings.csv").open(newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames[-1] == "workloads" and len(reader.fieldnames) == 15
        actual = list(reader)
    with BASELINE.open(newline="") as file:
        baseline = list(csv.DictReader(file))
    assert [row["finding_id"] for row in actual] == [row["finding_id"] for row in baseline]
    for new, old in zip(actual, baseline, strict=False):
        assert {k: v for k, v in new.items() if k != "workloads"} == old
        assert new["workloads"] == ""
    assert (tmp_path / "workload_coverage.csv").exists() is False
    assert json.loads((tmp_path / "findings.json").read_text())["workload_coverage"] == []


def test_identity_with_workload_keeps_every_finding_id():
    with connect() as db:
        plain = build_quality_report(db, "sample", SourceContext("<feed>", "1"),
                                     checks=CHECKS, dedup_linkage=[LINKAGE])
        projected = build_quality_report(
            db, "sample", SourceContext("<feed>", "1"), checks=CHECKS, dedup_linkage=[LINKAGE],
            workload_assessments=[assessment_mapping(db, req("element", "Observation", "status"))],
        )
    assert [f.finding_id for f in plain.findings] == [f.finding_id for f in projected.findings]
    assert all(f.workloads is None for f in plain.findings)
    assert all(f.workloads is not None for f in projected.findings)
    assert projected.summary == plain.summary


def test_finding_scope_for_the_three_shapes():
    check = CHECKS[2]  # encounter-period-order: two JSONPaths in the field
    assert check_scope(check, "$.period.start, $.period.end") == reporting.FindingScope(
        ("Encounter",), ("period.start", "period.end"),
    )
    assert check_scope(CHECKS[0], "$.status").element_paths == ("status",)
    assert rubric_scope("piqi/Demographics/birthDate/Attr_IsValidDate", "birthDate").__dict__ == {
        "resource_types": ("Patient",), "element_paths": ("birthDate",),
    }
    assert rubric_scope("piqi/LabResult/test/Attr_IsComplete", "test").__dict__ == {
        "resource_types": ("Observation",), "element_paths": ("code.text",),
    }
    # a computed column names no plain element: unscoped, never a guessed path
    assert rubric_scope("piqi/LabResult/resultValue/Attr_HasType", "resultValue_type").element_paths == ()
    # Medication unions four views: every one of its resource types is in scope
    medication = rubric_scope("piqi/Medication/medication/Attr_IsComplete", "medication")
    assert set(medication.resource_types) == {
        "MedicationRequest", "MedicationAdministration", "MedicationDispense", "MedicationStatement",
    } and medication.element_paths == ("medicationCodeableConcept.text",)
    assert rubric_scope("piqi/Nope/x/Attr_y", "x").__dict__ == {
        "resource_types": (), "element_paths": (),
    }
    with pytest.raises(ValueError, match="piqi/<data_class>"):
        rubric_scope("piqi/Demographics/birthDate", "birthDate")


def test_relevance_rules(tmp_path):
    with connect() as db:
        requirements = [
            req("element", "Observation", "status"),          # both p observations qualify
            req("element", "Observation", "valueQuantity"),     # a prefix of the unit finding's path
            req("element", "Observation", "valueQuantity.unit"),
            req("element", "Encounter", "period.start"),        # the period finding is potential
            req("element", "Task", "focus"),                    # a check finding on Task
            req("element", "Patient", "birthDate"),             # the rubric finding, patient q
            req("resource", "Observation"),                     # names no element: matches nothing
            req("element", "Observation", "code"),              # patient q only
        ]
        report = build_quality_report(
            db, "sample", SourceContext("<feed>", "1"), checks=CHECKS, dedup_linkage=[LINKAGE],
            workload_assessments=[assessment_mapping(db, *requirements)],
        )
    findings = {f.rule: f for f in report.findings}
    ids = {(r.element_path or r.kind) + "@" + r.resource_type: r.id for r in requirements}
    proj = {f.finding_id: {i["requirement_id"]: i["relevance"] for i in json.loads(f.workloads)} for f in report.findings}

    def rel(rule, requirement):  # type: ignore[no-untyped-def]
        return proj[findings[rule].finding_id][ids[requirement]]

    assert rel("observation-status", "status@Observation") == RELEVANCE_POTENTIAL
    assert rel("observation-status", "valueQuantity@Observation") == RELEVANCE_NO_MATCHING_RECORD
    assert rel("unit", "valueQuantity@Observation") == RELEVANCE_POTENTIAL  # a prefix of the finding path
    # same path, but no record of patient p carries ``valueQuantity.unit``:
    # the path matches and the data does not
    assert rel("unit", "valueQuantity.unit@Observation") == RELEVANCE_NO_MATCHING_RECORD
    assert rel("encounter-period-order", "period.start@Encounter") == RELEVANCE_POTENTIAL
    assert rel("referral", "focus@Task") == RELEVANCE_POTENTIAL
    assert rel("piqi/Demographics/birthDate/Attr_IsValidDate", "birthDate@Patient") == RELEVANCE_POTENTIAL
    assert rel("observation-status", "code@Observation") == RELEVANCE_NO_MATCHING_RECORD  # patient q only
    assert ids["resource@Observation"] not in proj[findings["observation-status"].finding_id]
    # dedup findings are never workload-relevant
    assert json.loads(findings["duplicate-event"].workloads) == []
    # a rubric entity without a plain path is unscoped, never silently potential
    assert RELEVANCE_UNSCOPED not in proj[findings["observation-status"].finding_id].values()
    write_quality_report(report, tmp_path)
    text = (tmp_path / "index.html").read_text()
    assert "<h2>Workload coverage</h2>" in text and "Workload</th>" in text
    assert "status</td>" in text
    coverage = json.loads((tmp_path / "workload_coverage.json").read_text())
    assert len(coverage) == len(requirements)
    assert [row["requirement_id"] for row in coverage] == sorted(r.id for r in requirements)
    rows = rows_of(report)
    status_row = rows[("measure-x", ids["status@Observation"])]
    # the missing-status finding of patient p; the unit finding is on another element
    assert status_row["potentially_relevant_findings"] == 1
    assert status_row["matching_records"] == 4 and status_row["distinct_patients"] == 2


def test_unavailable_input_is_visible_with_its_reason(tmp_path):
    import dataclasses

    from fhir4ds.workload.contract import TerminologyInfo, TerminologyKind

    requirement = req("terminology", "Observation", "code")
    requirement = dataclasses.replace(
        requirement, terminology=TerminologyInfo(TerminologyKind.VALUESET, "VS", "http://vs/none"),
    )
    with connect() as db:
        report = build_quality_report(
            db, None, SourceContext("f", "1"), checks=(),
            workload_assessments=[assessment_mapping(db, requirement)],
        )
    write_quality_report(report, tmp_path)
    rows = json.loads((tmp_path / "workload_coverage.json").read_text())
    assert rows[0]["status"] == "unavailable"
    assert rows[0]["unavailable_inputs"].startswith("valueset_not_loaded")
    assert rows[0]["matching_records"] is None
    assert "valueset_not_loaded" in (tmp_path / "index.html").read_text()
    assert "valueset_not_loaded" in (tmp_path / "workload_coverage.csv").read_text()
    assert all(f.workloads == "[]" for f in report.findings)


def test_workload_csv_column_and_coverage_files_keep_the_formula_guard(tmp_path):
    hostile = '=HYPERLINK("http://x")'
    with connect() as db:
        mapping = assessment_mapping(db, req("element", "Observation", "status"))
        rename(mapping, hostile, hostile)
        report = build_quality_report(db, None, SourceContext("f", "1"), checks=(CHECKS[0],),
                                      workload_assessments=[mapping])
    write_quality_report(report, tmp_path)
    with (tmp_path / "findings.csv").open(newline="") as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["workloads"].startswith("'") or not rows[0]["workloads"].lstrip().startswith("=")
    with (tmp_path / "workload_coverage.csv").open(newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames[-2:] == ["potentially_relevant_findings", "requirement_id"]
        coverage = list(reader)
    assert coverage[0]["workload"] == "'" + hostile and coverage[0]["version"] == "'" + hostile
    assert coverage[0]["matching_records"] == "4"


def test_malformed_assessment_is_a_typed_error():
    with connect() as db:
        good = assessment_mapping(db, req("element", "Observation", "status"))
        with pytest.raises(ValueError, match="workload_assessments\\[1\\] is not a workload assessment"):
            build_quality_report(db, None, SourceContext("f", "1"), checks=(),
                                 workload_assessments=[good, {"nope": 1}])
        bad_row = json.loads(json.dumps(good))
        bad_row["requirements"] = [{"requirement": {"id": "r"}}]
        with pytest.raises(ValueError, match="malformed requirement row"):
            build_quality_report(db, None, SourceContext("f", "1"), checks=(),
                                 workload_assessments=[bad_row])


def test_report_cli_accepts_workload_assessments(tmp_path, monkeypatch):
    snapshot = tmp_path / "source.duckdb"
    output = tmp_path / "report"
    with connect() as db:
        db.execute(f"ATTACH {reporting.quote_sql_literal(str(snapshot))} AS out")
        db.execute("CREATE TABLE out.resources AS SELECT * FROM resources")
    with duckdb.connect(str(snapshot), read_only=True) as db:
        mapping = assessment_mapping(db, req("element", "Observation", "status"))
    assessment_file = tmp_path / "assessment.json"
    assessment_file.write_text(json.dumps(mapping))
    monkeypatch.setattr(sys, "argv", [
        "reporting", str(snapshot), str(output), "--feed", "fixture", "--export-id", "1",
        "--workload", str(assessment_file),
    ])
    reporting.main()
    with (output / "findings.csv").open() as file:
        findings = list(csv.DictReader(file))
    assert findings and all(row["workloads"] for row in findings)
    assert (output / "workload_coverage.json").exists() and (output / "findings.json").exists()
    assert "<h2>Workload coverage</h2>" in (output / "index.html").read_text()


def test_population_membership_is_a_separate_field_and_needs_a_baseline_run():
    """With a baseline run (``population_flags`` on the assessment) every matched
    item says, per population, whether the patient is in it; ``relevance`` is
    unchanged by it, and without a baseline the field is null."""
    with connect() as db:
        requirements = [req("element", "Observation", "status"), req("element", "Observation", "code")]
        plain = assessment_mapping(db, *requirements)
        assert "population_flags" not in plain
        flags = json.loads(json.dumps(plain))
        # a baseline run of THIS assessment: its envelope, with the populations it evaluated
        flags["population_flags"] = {
            "identity": {**plain["identity"], "populations": {"Initial Population": ["Initial Population"],
                                                               "Numerator": ["Numerator"]}},
            "populations": ["Initial Population", "Numerator"],
            "flags": {"p": {"Initial Population": True, "Numerator": False}},  # patient q: no row
        }
        without = build_quality_report(db, "sample", SourceContext("f", "1"), checks=CHECKS,
                                       workload_assessments=[plain])
        with_run = build_quality_report(db, "sample", SourceContext("f", "1"), checks=CHECKS,
                                        workload_assessments=[flags])
    def items(report, rule):
        finding = next(f for f in report.findings if f.rule == rule)
        return {i["requirement_id"]: i for i in json.loads(finding.workloads)}

    status = req("element", "Observation", "status")
    assert all("membership" not in i or i["membership"] is None for i in items(without, "observation-status").values())
    after = items(with_run, "observation-status")[status.id]
    assert after["membership"] == {"Initial Population": "in_population", "Numerator": "not_in_population"}
    before = items(without, "observation-status")[status.id]
    assert after["relevance"] == before["relevance"] == RELEVANCE_POTENTIAL  # untouched
    # patient q has a record but no baseline row: membership stays null, never defaulted
    lab = next(f for f in with_run.findings if f.rule == "piqi/Demographics/birthDate/Attr_IsValidDate")
    assert all(i["membership"] is None for i in json.loads(lab.workloads))
    assert with_run.workloads_with_flags and not without.workloads_with_flags
    bad = json.loads(json.dumps(plain))
    bad["population_flags"] = {"identity": flags["population_flags"]["identity"], "populations": "nope"}
    with connect() as db:
        with pytest.raises(ValueError, match="population_flags"):
            build_quality_report(db, "sample", SourceContext("f", "1"), checks=CHECKS,
                                 workload_assessments=[bad])


def test_an_unassessed_requirement_is_unavailable_never_no_matching_record(tmp_path):
    """INV-8 on the finding: a requirement the assessment could not answer (its
    value set not loaded) is `unavailable`, not "measured, no match"."""
    with connect() as db:
        mapping = assessment_mapping(db, req("element", "Observation", "status"))
        (row,) = mapping["requirements"]
        row["status"] = "unavailable"
        row["unavailable_inputs"] = [{"reason": "valueset_not_loaded", "detail": "http://vs/x"}]
        row["matching_records"] = row["distinct_patients"] = row["matching_patients"] = None
        report = build_quality_report(
            db, "sample", SourceContext("<feed>", "1"), checks=CHECKS, dedup_linkage=[LINKAGE],
            workload_assessments=[mapping],
        )
    finding = next(f for f in report.findings if f.rule == "observation-status")
    assert json.loads(finding.workloads) == [{
        "workload": "measure-x", "version": "1", "requirement_id": row["requirement_id"],
        "kind": "element", "relevance": RELEVANCE_UNAVAILABLE, "membership": None,
    }]
    write_quality_report(report, tmp_path)
    text = (tmp_path / "index.html").read_text()
    assert "unavailable" in text


def _status_requirement() -> object:
    """The workload's requirement: Observation.status in {final, amended}."""
    import dataclasses

    from fhir4ds.workload.contract import (
        PredicateInfo,
        PredicateValue,
        RequirementKind,
        Scalar,
        requirement_id,
    )

    requirement = dataclasses.replace(
        req("element", "Observation", "status"),
        kind=RequirementKind.PREDICATE,
        predicate=PredicateInfo("status", "in", PredicateValue(
            "list", "{'final', 'amended'}",
            (Scalar("string", "final"), Scalar("string", "amended")),
        )),
    )
    return dataclasses.replace(requirement, id=requirement_id("measure-x", "1", requirement.identity()))


VALID_LAB: dict = {
    "resourceType": "Observation", "id": "lab", "status": "final",
    "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                              "code": "laboratory"}]}],
    "code": {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]},
    "valueQuantity": {"value": 5, "unit": "%"}, "effectiveDateTime": "2025-01-01",
}


def _corrupt(path: str, value: object) -> dict:
    """A seeded corruption of the valid observation: ``...`` deletes the element."""
    resource = json.loads(json.dumps(VALID_LAB))
    target = resource
    *parents, leaf = path.split(".")
    for parent in parents:
        target = target[parent]
    if value is ...:
        del target[leaf]
    else:
        target[leaf] = value
    return resource


#: one corruption per finding mechanism: the element the workload requires (a
#: feed check), an element of the same resource it does not read (a check),
#: and an element of another resource (a rubric SAM)
CORRUPTIONS = {
    "observation-status": _corrupt("status", "in-transit"),
    "unit": _corrupt("valueQuantity.unit", ...),
}
NO_GENDER_IDENTITY = {"resourceType": "Patient", "id": "pat"}


def test_seeded_corruptions_mark_the_required_element_relevant_and_others_not(tmp_path):
    """Plan §8: relevance on seeded corruptions. A corruption of the element the
    workload requires makes its finding `potential` (the patient also holds a
    valid observation); a corruption of an element no requirement reads is
    never `potential`."""
    rows: list[ROW] = [(f"c{i}", "Observation", resource, "pat")
                       for i, resource in enumerate(CORRUPTIONS.values())]
    rows.append(("ok", "Observation", {**VALID_LAB, "id": "ok"}, "pat"))
    rows.append(("pat", "Patient", NO_GENDER_IDENTITY, "pat"))
    with connect(rows) as db:
        mapping = assessment_mapping(db, _status_requirement())
        report = build_quality_report(
            db, "sample", SourceContext("<feed>", "1"), checks=CHECKS, dedup_linkage=[LINKAGE],
            workload_assessments=[mapping],
        )
    (requirement_id,) = [row["requirement_id"] for row in mapping["requirements"]]
    relevance = {}
    for finding in report.findings:
        items = [i for i in json.loads(finding.workloads) if i["requirement_id"] == requirement_id]
        if not items:  # a dedup finding is never matched
            assert finding.rule == "duplicate-event", finding.rule
            continue
        relevance[finding.rule] = items[0]["relevance"]
    assert set(CORRUPTIONS) | {"piqi/Demographics/genderIdentity/Attr_IsPopulated"} <= set(relevance), relevance
    assert relevance["observation-status"] == RELEVANCE_POTENTIAL       # the required element
    assert relevance["unit"] == RELEVANCE_NO_MATCHING_RECORD             # same resource, not read
    assert relevance["piqi/Demographics/genderIdentity/Attr_IsPopulated"] != RELEVANCE_POTENTIAL
    # precision: the status finding is the only potential one
    assert [rule for rule, state in relevance.items() if state == RELEVANCE_POTENTIAL] == [
        "observation-status"]


# --- PR119-R01: every workload survives on every finding ---------------------

TWO_WORKLOADS = (
    ("first", "element", "Observation", "status"),
    ("second", "element", "Observation", "valueQuantity"),
)


def _two_workloads(db, order=tuple(range(2)), versions=("1", "1")) -> list[dict]:
    mappings = []
    for index in order:
        wid, kind, resource_type, path = TWO_WORKLOADS[index]
        mappings.append(rename(
            assessment_mapping(db, req(kind, resource_type, path)), wid, versions[index]))
    return mappings


def _workloads_of(report, rule: str) -> dict[str | None, list[tuple[str, str]]]:
    return {
        f.patient_id: [(v["workload"], v["relevance"]) for v in json.loads(f.workloads)]
        for f in report.findings if f.rule == rule
    }


def test_pr119_r01_every_finding_keeps_every_workload_and_order_is_stable():
    with connect() as db:
        forward = build_quality_report(
            db, "sample", SourceContext("test", "export"), checks=CHECKS,
            workload_assessments=_two_workloads(db),
        )
        reverse = build_quality_report(
            db, "sample", SourceContext("test", "export"), checks=CHECKS,
            workload_assessments=_two_workloads(db, order=(1, 0)),
        )
    # `first` (status) matches the status finding and `second` (valueQuantity)
    # the unit finding; both entries stay, in the order the workloads were given
    expected = {
        "observation-status": [("first", RELEVANCE_POTENTIAL), ("second", RELEVANCE_NO_MATCHING_RECORD)],
        "unit": [("first", RELEVANCE_NO_MATCHING_RECORD), ("second", RELEVANCE_POTENTIAL)],
    }
    assert {rule: _workloads_of(forward, rule)["p"] for rule in expected} == expected
    # reversed input: same entries, reversed order; nothing depends on it otherwise
    for rule, entries in expected.items():
        assert _workloads_of(reverse, rule)["p"] == entries[::-1]
    assert sorted(f.finding_id for f in forward.findings) == sorted(f.finding_id for f in reverse.findings)
    for fid in {f.finding_id for f in forward.findings}:
        left = next(json.loads(f.workloads) for f in forward.findings if f.finding_id == fid)
        right = next(json.loads(f.workloads) for f in reverse.findings if f.finding_id == fid)
        key = lambda item: (item["workload"], item["version"], item["requirement_id"])  # noqa: E731
        assert sorted(left, key=key) == sorted(right, key=key)
    # the coverage rows count what the serialized projections say, per workload
    for workload in ("first", "second"):
        rows = [r for r in forward.workload_coverage if r["workload"] == workload]
        for row in rows:
            serialized = sum(
                1 for f in forward.findings for v in json.loads(f.workloads)
                if v["workload"] == workload and v["requirement_id"] == row["requirement_id"]
                and v["relevance"] == RELEVANCE_POTENTIAL
            )
            assert row["potentially_relevant_findings"] == serialized


def test_pr119_r01_a_duplicate_workload_id_and_version_is_a_typed_error():
    with connect() as db:
        mappings = _two_workloads(db)
        rename(mappings[1], "first", "1")  # same id AND version as the first
        with pytest.raises(ValueError, match="duplicate workload"):
            build_quality_report(
                db, "sample", SourceContext("test", "export"), checks=CHECKS,
                workload_assessments=mappings,
            )
        # the same id at another version is another workload and is kept
        distinct = _two_workloads(db, versions=("1", "2"))
        report = build_quality_report(
            db, "sample", SourceContext("test", "export"), checks=CHECKS,
            workload_assessments=distinct,
        )
    assert {r["version"] for r in report.workload_coverage} == {"1", "2"}
    assert _workloads_of(report, "observation-status")["p"] == [
        ("first", RELEVANCE_POTENTIAL), ("second", RELEVANCE_NO_MATCHING_RECORD),
    ]
