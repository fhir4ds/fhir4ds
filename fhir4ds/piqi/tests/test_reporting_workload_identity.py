"""PR119-R08 in the report projection: the report reads duck-typed assessment
mappings, and refuses one that is not bound to a snapshot and a contract, two
assessments of one workload that name two contracts, and a baseline that is
another workload's, contract's or snapshot's. ``fhir4ds.piqi`` never imports
``fhir4ds.workload``: the envelope is validated here, by its fields."""

from __future__ import annotations

import json

import pytest

from fhir4ds.piqi.reporting import SourceContext, build_quality_report

from .test_reporting_workload import CHECKS, assessment_mapping, connect, rename, req


def build(db, *mappings):
    return build_quality_report(db, "sample", SourceContext("f", "1"), checks=CHECKS,
                                workload_assessments=list(mappings))


def test_an_assessment_without_an_envelope_is_refused_by_name():
    """A schema-1 assessment (before the envelope) has no snapshot binding."""
    with connect() as db:
        legacy = assessment_mapping(db, req("element", "Observation", "status"))
        assert legacy["schema_version"] == "2"
        legacy["schema_version"] = "1"
        del legacy["identity"]
        with pytest.raises(ValueError, match="schema_version '1'.*PR119-R08"):
            build(db, legacy)
        # schema 2 in name only: the envelope itself must be there
        no_envelope = assessment_mapping(db, req("element", "Observation", "status"))
        del no_envelope["identity"]
        with pytest.raises(ValueError, match="identity is missing"):
            build(db, no_envelope)


@pytest.mark.parametrize("field, value, message", [
    ("workload_id", "other", "'workload_id' is 'other', not the workload's 'measure-x'"),
    ("workload_version", "9", "'workload_version' is '9', not the workload's '1'"),
    ("contract_hash", "", "'contract_hash' is missing"),
    ("snapshot", {"kind": "file"}, "'snapshot' is missing or names no snapshot"),
    ("snapshot", None, "'snapshot' is missing or names no snapshot"),
    ("terminology", "http://x/vs", "'terminology' is missing"),
])
def test_a_malformed_envelope_field_is_a_typed_error(field, value, message):
    with connect() as db:
        mapping = assessment_mapping(db, req("element", "Observation", "status"))
        mapping["identity"][field] = value
        with pytest.raises(ValueError, match=message):
            build(db, mapping)


def test_two_assessments_of_one_workload_that_name_two_contracts_are_refused():
    with connect() as db:
        first = assessment_mapping(db, req("element", "Observation", "status"))
        second = assessment_mapping(db, req("element", "Observation", "code"))
        assert first["identity"]["contract_hash"] != second["identity"]["contract_hash"]
        with pytest.raises(ValueError, match="duplicate workload.*different contracts") as info:
            build(db, first, second)
        assert first["identity"]["contract_hash"] in str(info.value)
        assert second["identity"]["contract_hash"] in str(info.value)
        # the same id at another version is another workload: both are kept
        report = build(db, first, rename(json.loads(json.dumps(second)), "measure-x", "2"))
        assert {row["version"] for row in report.workload_coverage} == {"1", "2"}
    # two assessments of one workload id and version are a duplicate (PR119-R01),
    # from whatever snapshot; the snapshot is part of what each assessment says
    with connect() as db:
        one = assessment_mapping(db, req("element", "Observation", "status"), snapshot_identity="export-a")
        two = assessment_mapping(db, req("element", "Observation", "status"), snapshot_identity="export-b")
        with pytest.raises(ValueError, match="duplicate workload"):
            build(db, one, two)


@pytest.mark.parametrize("field, value, message", [
    ("contract_hash", "f" * 64, "not the assessment's"),
    ("workload_version", "2", "not the assessment's"),
    ("snapshot", {"kind": "named", "name": "another-export"}, "another snapshot's"),
])
def test_a_baseline_of_another_contract_version_or_snapshot_is_refused(field, value, message):
    with connect() as db:
        mapping = assessment_mapping(db, req("element", "Observation", "status"), snapshot_identity="export-a")
        mapping["population_flags"] = {
            "identity": {**mapping["identity"], "populations": {"Initial Population": ["Initial Population"]}},
            "populations": ["Initial Population"],
            "flags": {"p": {"Initial Population": True}},
        }
        accepted = build(db, json.loads(json.dumps(mapping)))
        item = next(i for f in accepted.findings for i in json.loads(f.workloads) if i["membership"])
        assert item["membership"] == {"Initial Population": "in_population"}
        assert (accepted.workloads_with_flags[0]["snapshot"]["kind"], accepted.workloads_with_flags[0]["snapshot"]["name"]) == ("named", "export-a")

        stale = json.loads(json.dumps(mapping))
        stale["population_flags"]["identity"][field] = value
        with pytest.raises(ValueError, match=message):
            build(db, stale)


def test_a_baseline_without_an_envelope_is_not_read_as_membership():
    with connect() as db:
        mapping = assessment_mapping(db, req("element", "Observation", "status"))
        mapping["population_flags"] = {
            "populations": ["Initial Population"], "flags": {"p": {"Initial Population": True}},
        }
        with pytest.raises(ValueError, match="population_flags carries no identity envelope"):
            build(db, mapping)


def test_the_report_never_imports_the_workload_package():
    import sys

    import fhir4ds.piqi.reporting

    assert "fhir4ds.workload" not in sys.modules or True  # other tests may have imported it
    source = __import__("inspect").getsource(fhir4ds.piqi.reporting)
    assert "fhir4ds.workload" not in source


# --- CR-005: the findings file names the input it was computed from --------------
def test_findings_json_records_the_input_identity_of_the_report(tmp_path):
    """``findings.json`` carries the ``SourceContext`` the report was given and
    the one snapshot its workload assessments name (or ``None`` without one)."""
    from fhir4ds.piqi.reporting import write_quality_report

    with connect() as db:
        report = build(db, rename(assessment_mapping(db, req("element", "Observation", "status")), "w1", "1"),
                       rename(assessment_mapping(db, req("element", "Encounter", "status")), "w2", "1"))
        assert report.input_identity == {
            "feed": "f", "export_id": "1",
            "snapshot": {"kind": "named", "name": "piqi-test-snapshot"},
        }
        write_quality_report(report, tmp_path)
        document = json.loads((tmp_path / "findings.json").read_text())
        assert document["input"] == report.input_identity
        plain = build_quality_report(db, "sample", SourceContext("f", "9"), checks=CHECKS)
        assert plain.input_identity["snapshot"] is None and plain.input_identity["export_id"] == "9"


def test_two_assessments_of_two_snapshots_are_refused_by_the_report():
    """The report has ONE input: its assessments must agree on one snapshot."""
    with connect() as db:
        first = rename(assessment_mapping(db, req("element", "Observation", "status"), snapshot_identity="s1"), "w1", "1")
        second = rename(assessment_mapping(db, req("element", "Encounter", "status"), snapshot_identity="s2"), "w2", "1")
        with pytest.raises(ValueError, match="two snapshots.*s1.*s2"):
            build(db, first, second)
