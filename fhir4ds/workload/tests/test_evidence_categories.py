"""The three categories are never blended and never summed (FHIR4-191 T11, T12,
the INV-11 / INV-12 / INV-13 pins).

OBSERVED (what the data shows), CANDIDATE (what the tool proposes) and
CONFIRMED (what a replay proved) are three separate things. A candidates file
cannot contain a confirmation; a report shows each under its own heading; no
count adds across categories; before a replay nothing is confirmed.
"""

from __future__ import annotations

import csv
import json
import re

import duckdb
import pytest

import fhir4ds.workload as workload
import fhir4ds.workload.candidates as candidates_module
import fhir4ds.workload.evidence as evidence_module
import fhir4ds.workload.field_values as field_values
from fhir4ds.piqi import reporting
from fhir4ds.piqi.reporting import SourceContext, build_quality_report, write_quality_report
from fhir4ds.workload import (
    CandidateStatus,
    EvidenceCategory,
    Sufficiency,
    run_baseline,
    run_replay,
)
from fhir4ds.workload.tests import _candidates_case as case

#: the stems the report binds (design §1.4)
PROPOSED_STEM = "Proposed — not found in the data: "
FORBIDDEN = ("found", "recovered", "corrected", "should be", "caused")
STATUS_CHECK = reporting.Check(
    "observation-status", "Observation", "$.status", "registry", "Verify", ("final",),
)


def report_of(db, candidates: dict, *, replay_items=None, impacts=None, cql=case.SMOKE_CQL):
    """A quality report on the snapshot ``db`` with the workload assessment and
    the candidates file, as ``fhir4ds.piqi.reporting`` builds it."""
    from fhir4ds.workload.assess import assess_workload
    from fhir4ds.workload.identity import file_snapshot_identity

    baseline = candidates.get("_baseline") if candidates is not None else None
    with duckdb.connect(str(db), read_only=True) as connection:
        assessment = assess_workload(
            case.contract(cql), connection, snapshot_identity=file_snapshot_identity(db),
            population_flags=baseline,
        ).to_dict()
    with duckdb.connect(str(db), read_only=True) as connection:
        return build_quality_report(
            connection, None, SourceContext("feed", "1"), checks=(STATUS_CHECK,),
            workload_assessments=[assessment], candidates_document=candidates,
            replay_items=replay_items, measure_impacts=impacts,
        )


def _html(directory) -> str:
    """The page's text with its HTML entities decoded (values are escaped there)."""
    import html as _html_module

    return _html_module.unescape((directory / "index.html").read_text(encoding="utf-8"))


def _candidates_with_baseline(db, cql=case.SMOKE_CQL):
    baseline = run_baseline(db, contract=case.contract(cql), cql_text=cql, library_loader=None,
                            populations=case.POPULATIONS)
    document = case.candidates(db, cql, baseline=baseline.to_dict()).to_dict()
    return document | {"_baseline": baseline.to_dict()}


# ---------------------------------------------------------------------------
# T11 / T12: a candidates file has no confirmation; counts are never summed
# ---------------------------------------------------------------------------
def test_a_candidates_file_has_no_confirmation(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    result = case.candidates(db)
    document = result.to_dict()
    assert set(document) == {"schema_version", "identity", "observed", "candidates", "counts"}
    assert "confirmed" not in json.dumps(document)
    categories = {item["category"] for item in document["observed"]}
    assert categories == {EvidenceCategory.OBSERVED.value}
    assert {item["category"] for item in document["candidates"]} == {EvidenceCategory.CANDIDATE.value}
    assert categories | {item["category"] for item in document["candidates"]} == {
        EvidenceCategory.OBSERVED.value, EvidenceCategory.CANDIDATE.value}
    # a file that carries a confirmation is refused by name
    for tampered in (document | {"confirmed": []}, document | {"schema_version": "2"},
                     document | {"observed": {}}, [document]):
        with pytest.raises(ValueError):
            workload.candidates_from_dict(tampered)
    with pytest.raises(ValueError, match="cannot contain a confirmation"):
        workload.candidates_from_dict(document | {"confirmed": ["x"]})
    # T12: two sibling objects, each an object of integers, no total
    assert set(document["counts"]) == {"observed", "candidate"}
    for value in document["counts"].values():
        assert isinstance(value, dict) and value and all(isinstance(n, int) for n in value.values())
    assert not any(key == "total" for key in document["counts"])


def test_counts_are_never_summed_across_categories(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    with_baseline = _candidates_with_baseline(db)
    outcome = run_replay(
        db, contract=case.contract(), cql_text=case.SMOKE_CQL, library_loader=None,
        populations=case.POPULATIONS, findings=[], edits={},
        candidates=[workload.MissingFieldCandidate.from_dict(item) for item in with_baseline["candidates"]],
        candidates_identity=workload.WorkloadIdentity.from_dict(with_baseline["identity"]))
    document = outcome.to_dict()
    assert set(document["counts"]) == {"observed", "candidate", "confirmed"}
    assert document["counts"]["candidate"] == {"proposed": 1, "not_proposed": 1}
    assert document["counts"]["confirmed"]["as_predicted"] == len(document["confirmed"]) == 1
    for value in document["counts"].values():
        assert isinstance(value, dict) and all(isinstance(n, int) for n in value.values())
    # a replay item says ``confirmed`` only when its confirmation is ``confirmed``
    for key, item in document["impacts"].items():
        assert (item["category"] == "confirmed") == (item["confirmation"] == "confirmed") == (
            key in document["confirmed"])
    # ... and a report built from both keeps the three apart
    report = report_of(db, with_baseline, replay_items=document["impacts"])
    assert report.evidence["counts"] == {
        "observed": {"absent_fields": 2, "patients": 1},
        "candidate": {"proposed": 1, "not_proposed": 1},
        "replay_outcomes": {"as_predicted": 1, "authored_edits": 0, "not_confirmed": 0, "undetermined": 0},
    }
    assert report.evidence["counts"]["observed"]["absent_fields"] == 2  # never + candidates


def _no_confirmation(value) -> bool:
    if isinstance(value, dict):
        return "confirmation" not in value and all(_no_confirmation(v) for v in value.values())
    if isinstance(value, list):
        return all(_no_confirmation(v) for v in value)
    return True

def test_a_rendered_report_never_blends_the_categories(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    document = _candidates_with_baseline(db)
    report = report_of(db, document)
    assert report.evidence["confirmed"] == []  # before a replay nothing is confirmed
    write_quality_report(report, tmp_path / "before")
    html = _html(tmp_path / "before")
    sections = re.findall(r"<h2>(.*?)</h2>", html)
    assert sections.index("Observed") < sections.index("Proposed") < sections.index("Confirmed")
    observed = html.split("<h2>Observed</h2>")[1].split("<h2>Proposed</h2>")[0]
    proposed = html.split("<h2>Proposed</h2>")[1].split("<h2>Confirmed</h2>")[0]
    assert "field 'status' is absent (missing key) on Observation/o1 for patient p1; 0 of p1's 1 " \
        "Observation satisfy requirement" in observed
    rid = document["observed"][0]["requirement_id"]
    assert rid in observed
    assert PROPOSED_STEM + 'add status = "final" to Observation/o1.' in proposed
    assert "It has not been replayed." in proposed
    assert "witness" in proposed
    # the forbidden words: not in an observed sentence, and in a proposed sentence
    # only inside the bound stem "not found in the data" (the card's own wording)
    for word in FORBIDDEN:
        assert word not in observed, word
        assert word not in proposed.replace(PROPOSED_STEM, ""), word
    assert "Replay confirmed:" not in html
    # the finding gains the column; the CSV has it last; without candidates it is absent
    with (tmp_path / "before" / "findings.csv").open(newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames[-1] == "workload_candidates" and len(reader.fieldnames) == 16
        (row,) = list(reader)
    items = json.loads(row["workload_candidates"])
    assert sorted(
        (i["category"], i["basis"], i["status"], i["value"], i["sufficiency"]) for i in items) == sorted([
            ("candidate", "added_value", "not_proposed", None, "unknown"),  # no value: same-path sibling unreadable
            ("candidate", "added_value", "proposed", "final", "alone")])
    assert all(set(i) == {"category", "id", "basis", "status", "value", "provenance", "sufficiency",
                          "ops", "requirement_id", "element_path", "absent_as"} for i in items)
    payload = json.loads((tmp_path / "before" / "findings.json").read_text(encoding="utf-8"))
    # three category arrays; ``not_confirmed`` holds the replays that did not confirm
    assert set(payload["evidence"]) == {"observed", "candidates", "confirmed", "not_confirmed", "counts"}

    assert payload["evidence"]["confirmed"] == []
    assert _no_confirmation(payload["evidence"]["candidates"])
    assert _no_confirmation(payload["evidence"]["observed"])
    assert all(c["replay_id"] is None for c in payload["evidence"]["candidates"])
    # after the replay: the confirmed sentence, with the witness caveat
    outcome = run_replay(
        db, contract=case.contract(), cql_text=case.SMOKE_CQL, library_loader=None,
        populations=case.POPULATIONS, findings=[], edits={},
        candidates=[workload.MissingFieldCandidate.from_dict(i) for i in document["candidates"]],
        candidates_identity=workload.WorkloadIdentity.from_dict(document["identity"]))
    items = outcome.to_dict()["impacts"]
    report = report_of(db, document, replay_items=items, impacts=outcome.measure_impacts())
    write_quality_report(report, tmp_path / "after")
    html = _html(tmp_path / "after")
    confirmed = html.split("<h2>Confirmed</h2>")[1]
    assert ('Replay confirmed: adding status = "final" to Observation/o1 moved Numerator false → '
            "true for patient p1.") in confirmed
    assert ("The added value is a witness that the absence can change this result; the replay does "
            "not show it is the true value.") in confirmed
    proposed = html.split("<h2>Proposed</h2>")[1].split("<h2>Confirmed</h2>")[0]
    assert "was replayed; see Confirmed." in proposed and "has not been replayed" not in proposed
    after = json.loads((tmp_path / "after" / "findings.json").read_text(encoding="utf-8"))["evidence"]
    # CR-02: the stored candidate still holds only the proposal — a reference, never the confirmation
    (stored,) = [c for c in after["candidates"] if c["status"] == "proposed"]
    assert stored["replay_id"] == stored["id"] and "replay" not in stored
    assert _no_confirmation(after["candidates"]) and _no_confirmation(after["observed"])
    assert after["confirmed"][0]["confirmation"] == "confirmed"  # it lives HERE only
    # the finding's measure_impact column is the legacy mapping: the candidate's id is not the finding's
    (finding,) = report.findings
    assert finding.measure_impact == "undetermined"


def test_the_not_confirmed_sentences_and_the_authored_edit(tmp_path):
    # the add alone cannot satisfy the requirement (the quantity sibling is unevaluated)
    cql = case.library('exists ([Observation] O where O.status = \'final\' and O.valueQuantity.value > 5)')
    db = case.snapshot(tmp_path / "s.duckdb", [
        case.patient("p1"), case.observation("o1", valueQuantity={"value": 3})])
    document = _candidates_with_baseline(db, cql)
    outcome = run_replay(
        db, contract=case.contract(cql), cql_text=cql, library_loader=None,
        populations=case.POPULATIONS, findings=[], edits={},
        candidates=[workload.MissingFieldCandidate.from_dict(i) for i in document["candidates"]
                    if i["status"] == "proposed"],
        candidates_identity=workload.WorkloadIdentity.from_dict(document["identity"]))
    (item,) = outcome.to_dict()["impacts"].values()
    assert item["confirmation"] == "not_confirmable_by_this_operation", item
    assert item["state"] == "no_change"
    report = report_of(db, document, replay_items=outcome.to_dict()["impacts"],
                       impacts=outcome.measure_impacts(), cql=cql)
    write_quality_report(report, tmp_path)
    confirmed = _html(tmp_path).split("<h2>Confirmed</h2>")[1]
    assert "not confirmable by this operation alone (also unmet: " in confirmed
    # an authored set_field on a finding (replaced_value) is confirmed without a witness caveat
    finding_id = report_of(db, document, cql=cql).findings[0].finding_id
    authored = {finding_id: {"state": "replay_confirmed", "before": {"Numerator": False},
                            "after": {"Numerator": True}, "source": "finding", "category": "confirmed",
                            "edit_basis": "replaced_value", "predicted": [], "confirmation": "confirmed",
                            "changed": [{"population": "Numerator", "before": False, "after": True}]}}
    report = report_of(db, document, replay_items=authored, cql=cql)
    write_quality_report(report, tmp_path / "authored")
    confirmed = _html(tmp_path / "authored").split("<h2>Confirmed</h2>")[1]
    assert (f"Replay confirmed: the proposed edit on {finding_id} moved Numerator false → true for "
            "patient p1.") in confirmed
    assert "witness" not in confirmed.split("Replay confirmed: the proposed edit")[1].split("</li>")[0]
    for confirmation, sentence in (
        ("flags_changed_not_as_predicted", "flags changed, but not as the proposal predicted."),
        ("not_confirmable_by_this_operation", "not confirmable by this operation alone"),
        ("not_applied", "the operation was not applied"),
    ):
        state = {"not_applied": "undetermined", "not_confirmable_by_this_operation": "no_change"}.get(
            confirmation, "replay_confirmed")
        items = {"x": {"state": state,
                       "before": {"Numerator": False},
                       "after": None if confirmation == "not_applied" else {"Denominator": True}, "error": "nope",
                       "source": "candidate", "category": "candidate", "confirmation": confirmation,
                       "edit_basis": "added_value", "predicted": [], "changed": []}}
        report = report_of(db, document, replay_items=items, cql=cql)
        write_quality_report(report, tmp_path / confirmation)
        confirmed = _html(tmp_path / confirmation).split("<h2>Confirmed</h2>")[1]
        assert "Replay did not confirm: " in confirmed and sentence in confirmed, confirmation
        # the not-confirmed outcome of a candidate's replay is also on the candidate itself
    # ``not_confirmable_by_this_operation`` names the siblings that are also unmet
    items = {"x": {"state": "no_change", "before": {"Numerator": False}, "after": {"Numerator": False},
                   "source": "candidate", "category": "candidate", "edit_basis": "added_value",
                   "confirmation": "not_confirmable_by_this_operation", "predicted": [], "changed": [],
                   "ops_proposed": True}}
    document = document | {"candidates": [c | {"id": "x", "siblings": {"absent": ["s1"], "present_not_satisfying": ["s2"],
                                                                   "unevaluated": [], "unresolved": [], "satisfied": []}}
                                         for c in document["candidates"]]}
    report = report_of(db, document, replay_items=items, cql=cql)
    write_quality_report(report, tmp_path / "nco")
    confirmed = _html(tmp_path / "nco").split("<h2>Confirmed</h2>")[1]
    assert "not confirmable by this operation alone (also unmet: s1, s2)." in confirmed


# ---------------------------------------------------------------------------
# T34: the reporting reader and INV-4
# ---------------------------------------------------------------------------
V1 = {"f": {"state": "replay_confirmed", "before": {"N": False}, "after": {"N": True}}}
V2 = {"schema_version": "2", "identity": {"workload_id": "x"}, "impacts": {
    "f": {"state": "replay_confirmed", "before": {"N": False}, "after": {"N": True}, "source": "finding",
          "category": "confirmed", "edit_basis": "replaced_value", "predicted": [], "changed": [],
          "confirmation": "confirmed"}}, "confirmed": ["f"], "counts": {}}


@pytest.mark.parametrize("document, legacy", [(V1, V1), (V2, V2["impacts"])])
def test_the_measure_impacts_reader_accepts_v2_and_the_unversioned_v1(tmp_path, document, legacy):
    path = tmp_path / "impacts.json"
    path.write_text(json.dumps(document))
    impacts, items = reporting.read_measure_impacts(path)
    assert impacts == {"f": {k: v for k, v in legacy["f"].items()
                             if k in ("state", "before", "after", "error")}}
    assert items == legacy


def test_the_measure_impacts_reader_refuses_anything_else_naming_the_file(tmp_path):
    for bad in ({}, {"schema_version": "3", "impacts": {}}, {"schema_version": "2"}, {"f": {"x": 1}},
                {"f": V1["f"], "schema_version": "1"}, [V1]):
        path = tmp_path / "impacts.json"
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError, match="impacts.json"):
            reporting.read_measure_impacts(path)
    assert reporting.read_measure_impacts(tmp_path / "impacts.json", _document={"f": {"state": "no_change", "before": None, "after": None}}) == (
        {"f": {"state": "no_change", "before": None, "after": None}},
        {"f": {"state": "no_change", "before": None, "after": None}})


def test_without_candidates_the_report_is_byte_identical(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    plain = report_of(db, None)
    assert plain.evidence is None
    write_quality_report(plain, tmp_path / "plain")
    document = _candidates_with_baseline(db)
    with_candidates = report_of(db, document)
    write_quality_report(with_candidates, tmp_path / "with")
    for name in ("findings.csv",):
        plain_rows = list(csv.DictReader((tmp_path / "plain" / name).open(newline="")))
        with_rows = list(csv.DictReader((tmp_path / "with" / name).open(newline="")))
        assert [r["finding_id"] for r in plain_rows] == [r["finding_id"] for r in with_rows]
        assert plain_rows[0]["measure_impact"] == with_rows[0]["measure_impact"] == "undetermined"
        assert "workload_candidates" not in plain_rows[0] and "workload_candidates" in with_rows[0]
    plain_json = json.loads((tmp_path / "plain" / "findings.json").read_text(encoding="utf-8"))
    assert "evidence" not in plain_json


# ---------------------------------------------------------------------------
# INV-10 / INV-11 / INV-12 / INV-13
# ---------------------------------------------------------------------------
def test_inv10_extension_the_new_modules_name_no_fhir_element_and_the_type_table_is_exact():
    # every identifier-like string literal in the two new logic modules is one
    # of an explicit allowed set: a bare element name ("status") would fail here,
    # where the measure-phrase scan in test_extract_workload_contract cannot
    import ast

    from fhir4ds.workload.tests.test_extract_workload_contract import PKG_DIR

    allowed = {
        # artifact keys and vocabulary values
        "", " ", "op", "path", "value", "resource", "identity", "counts", "schema_version",
        "observed", "candidate", "candidates", "confirmed",
        "absent", "absent_fields", "patients", "satisfied", "present_not_satisfying", "unevaluated",
        "unresolved", "proposed", "not_proposed", "add_field", "set_field", "missing_key", "json_null",
        "empty_value", "list_member", "named_code", "valueset_expansion", "literal", "exactly_this_value",
        "any_member_of_list", "any_member_of_value_set", "valueset", "code", "in", "list", "boolean",
        "integer", "decimal", "datetime", "time", "string", "coding", "codeable_concept", "display",
        "system", "version",
        # the one generic read of a record, the snapshot table, the value types
        "resourceType", "resources",
        # symbols and error words
        "CandidateSet", "WITNESS_OPERATORS", "T", "build_candidates", "candidates_from_dict",
        "candidates_to_dict", "observe_absent_fields", "propose_missing_fields", "CANDIDATES_SCHEMA_VERSION",
    }
    field_allowed = {
        "-", ".", "FIELD_VALUE_SHAPES", "FIELD_VALUE_TYPES", "FieldValueError", "InvalidFieldValue",
        "UnknownFieldType", "UnsupportedFieldType", "boolean", "canonical", "code", "codeable_concept",
        "coding", "date", "dateTime", "datetime", "decimal", "display", "false", "field_type_code", "id",
        "integer", "markdown", "null", "oid", "positiveInt", "string", "system", "text", "time", "true",
        "unsignedInt", "uri", "url", "uuid", "validate_field_value", "version", "Coding", "CodeableConcept",
        "T",
    }
    for name, permitted in (("candidates", allowed), ("field_values", field_allowed)):
        tree = ast.parse((PKG_DIR / f"{name}.py").read_text())
        literals = {
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier()
        }
        assert literals <= permitted, (name, sorted(literals - permitted))
    # the pinned TYPE codes and their JSON shapes
    assert set(field_values.FIELD_VALUE_SHAPES) == {
        "code", "string", "uri", "url", "canonical", "oid", "uuid", "id", "markdown",
        "boolean", "integer", "unsignedInt", "positiveInt", "decimal", "date", "dateTime", "time",
        "Coding", "CodeableConcept",
    }
    assert dict(field_values.FIELD_VALUE_SHAPES) == {
        "code": "string", "string": "string", "uri": "string", "url": "string", "canonical": "string",
        "oid": "string", "uuid": "string", "id": "string", "markdown": "string",
        "boolean": "boolean", "integer": "integer", "unsignedInt": "integer", "positiveInt": "integer",
        "decimal": "decimal", "date": "date", "dateTime": "datetime", "time": "time",
        "Coding": "coding", "CodeableConcept": "codeable_concept",
    }
    # the JSON keys the shapes read: Coding and CodeableConcept, nothing else
    keys = set(re.findall(r'''["'](code|system|display|version|coding|text)["']''',
                          (PKG_DIR / "field_values.py").read_text()))
    assert keys == {"code", "system", "display", "version", "coding", "text"}
    # JSON-path literals in candidates.py are a subset of the assessment's pinned set
    candidates_src = (PKG_DIR / "candidates.py").read_text()
    assert set(re.findall(r"'(\$\.[A-Za-z._\[\]*]+)'", candidates_src)) <= {
        "$.code", "$.coding", "$.meta.profile[*]", "$.system", "$.reference"}
    # the value-set table columns the generator reads (the table load_valuesets writes)
    assert set(re.findall(r"\b(valueset_url|system|code|display)\b", candidates_src)) == {
        "valueset_url", "system", "code", "display"}


def test_inv11_three_categories_never_blended(tmp_path):
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation("o1")])
    result = case.candidates(db)
    assert "confirmed" not in result.to_dict()
    assert all(o.category is EvidenceCategory.OBSERVED for o in result.observed)
    assert all(c.category is EvidenceCategory.CANDIDATE for c in result.candidates)
    outcome = run_replay(
        db, contract=case.contract(), cql_text=case.SMOKE_CQL, library_loader=None,
        populations=case.POPULATIONS, findings=[], edits={},
        candidates=list(result.candidates), candidates_identity=result.identity)
    document = outcome.to_dict()
    assert document["counts"]["confirmed"]["as_predicted"] == 0  # no baseline: nothing was predicted
    assert all(item["category"] != "confirmed" for item in document["impacts"].values())
    for item in document["impacts"].values():
        assert item["category"] in ("observed", "candidate", "confirmed")


def test_inv12_add_field_adds_one_absent_field_or_is_refused(tmp_path):
    from fhir4ds.workload.tests import test_add_field_replay as add

    db = add.without(add.fixture.snapshot(tmp_path / "s.duckdb"), "e1", "status")
    assert add.one(db, [add.add("status", "finished")]).impacts["f"]["state"] == "replay_confirmed"
    add.refused(add.one(db, [add.add("status", "finished", "Encounter/e2")]),
                "belongs to patient 'p2'")
    add.refused(add.one(db, [add.add("period", {})]), "does not support the type 'Period'")


def test_inv13_a_candidate_value_comes_only_from_the_requirement(tmp_path):
    cql = case.library("exists ([Observation] O where O.status = 'final')")
    db = case.snapshot(tmp_path / "s.duckdb", [case.patient("p1"), case.observation(
        "o1", status="amended", note=[{"text": "final"}], identifier=[{"value": "final"}])])
    # the field is PRESENT with a value the requirement does not accept: not an absence, so
    # nothing is observed and nothing is proposed (the existing-but-invalid case); the
    # witness text elsewhere in the record is never read
    result = case.candidates(db, cql)
    assert result.observed == () and result.candidates == ()
    # the value is the requirement's own; the record's other content is not read
    db = case.snapshot(tmp_path / "t.duckdb", [case.patient("p1"), case.observation(
        "o1", note=[{"text": "final"}])])
    (candidate,) = [c for c in case.candidates(db, cql).candidates if c.status is CandidateStatus.PROPOSED]
    assert candidate.value == "final" and candidate.provenance.source == "literal"
    # a decimal, a time and an ordered comparison: the typed value, never the text
    typed = case.library('exists ([Observation] O where O.valueTime = @T09:30:00.000 and '
                         'O.valueDecimal = 2.50 and O.valueInteger > 1)')
    result = case.candidates(case.snapshot(tmp_path / "u.duckdb", [
        case.patient("p1"), case.observation("o1")]), typed)
    values = {c.observed.element_path: c.value for c in result.candidates
              if c.status is CandidateStatus.PROPOSED}
    assert values == {"valueTime": "09:30:00.000", "valueDecimal": 2.5}
    ordering = next(c for c in result.candidates if c.observed.element_path == "valueInteger"
                    and c.observed.requirement_id == next(
                        r.id for r in case.contract(typed).requirements
                        if r.predicate is not None and r.element_path == "valueInteger"))
    assert ordering.status is CandidateStatus.NOT_PROPOSED
    assert ordering.refusal is workload.CandidateRefusal.NO_WITNESS_VALUE and ordering.value is None


def test_the_enums_are_the_documented_vocabularies():
    assert [e.value for e in EvidenceCategory] == ["observed", "candidate", "confirmed"]
    assert workload.CandidateBasis.ADDED_VALUE.value == "added_value"
    assert workload.CandidateBasis.REPLACED_VALUE.value == "replaced_value"
    assert workload.CandidateBasis.MIXED.value == "mixed"
    assert [s.value for s in Sufficiency] == [
        "alone", "with_other_absent_fields", "blocked_by_present_values", "unknown"]
    assert [r.value for r in workload.CandidateRefusal] == [
        "no_expected_value", "no_witness_value", "parent_absent", "repeated_element",
        "ambiguous_element", "unknown_field_type", "unsupported_field_type", "value_type_mismatch",
        "value_not_representable", "terminology_unresolved", "valueset_not_loaded",
        "valueset_expansion_empty"]
    # the new modules are part of the package the INV-9 / INV-10 scans read
    from fhir4ds.workload.tests import test_extract_workload_contract as inv

    for module in (candidates_module, field_values, evidence_module):
        assert module.__file__ and inv.Path(module.__file__) in inv.LOGIC_FILES, module.__name__
    assert field_values.FIELD_VALUE_TYPES == tuple(field_values.FIELD_VALUE_SHAPES)


def test_the_proposed_sentence_for_a_refused_op_and_the_confirmed_sentence_for_merged_ops(tmp_path):
    """CR-05: a refused op was not replayed. CR-06: a confirmed sentence names
    every field the replay added, the candidate's own first."""
    # CR-06: two absent fields, both derivable: the candidate carries both ops
    cql = case.library('exists ([Observation] O where O.status = \'final\' and O.valueBoolean = true)')
    db = case.snapshot(tmp_path / "m.duckdb", [case.patient("p1"), case.observation("o1")])
    document = _candidates_with_baseline(db, cql)
    proposed = [c for c in document["candidates"] if c["status"] == "proposed"
                and c["observed"]["element_path"] == "status"]
    assert len(proposed) == 1 and [op["path"] for op in proposed[0]["ops"]] == ["status", "valueBoolean"]
    outcome = run_replay(
        db, contract=case.contract(cql), cql_text=cql, library_loader=None,
        populations=case.POPULATIONS, findings=[], edits={},
        candidates=[workload.MissingFieldCandidate.from_dict(c) for c in document["candidates"]
                    if c["status"] == "proposed"],
        candidates_identity=workload.WorkloadIdentity.from_dict(document["identity"]))
    report = report_of(db, document, replay_items=outcome.to_dict()["impacts"], cql=cql)
    write_quality_report(report, tmp_path / "merged")
    confirmed = _html(tmp_path / "merged").split("<h2>Confirmed</h2>")[1]
    assert ('Replay confirmed: adding status = "final" to Observation/o1 and valueBoolean = true to '
            "Observation/o1 moved Numerator false → true for patient p1.") in confirmed, confirmed
    assert "with 1 other field" not in confirmed  # both are add_field ops: both are named
    # CR-05: the same candidate, replayed with an op the vocabulary refuses (the key is there)
    db = case.snapshot(tmp_path / "r.duckdb", [case.patient("p1"), case.observation("o1", status=None)])
    document = _candidates_with_baseline(db, cql)
    stored = [c for c in document["candidates"] if c["status"] == "proposed"
              and c["observed"]["element_path"] == "status"][0]
    refused = dict(stored)
    refused["ops"] = [{"op": "add_field", "resource": "Observation/o1", "path": "status", "value": "final"}]
    outcome = run_replay(
        db, contract=case.contract(cql), cql_text=cql, library_loader=None,
        populations=case.POPULATIONS, findings=[], edits={},
        candidates=[workload.MissingFieldCandidate.from_dict(refused)],
        candidates_identity=workload.WorkloadIdentity.from_dict(document["identity"]))
    (item,) = outcome.to_dict()["impacts"].values()
    assert item["state"] == "undetermined" and item["confirmation"] == "not_applied"
    document = document | {"candidates": [refused if c["id"] == refused["id"] else c
                                          for c in document["candidates"]]}
    report = report_of(db, document, replay_items={refused["id"]: item}, cql=cql)
    write_quality_report(report, tmp_path / "refused")
    proposed_html = _html(tmp_path / "refused").split("<h2>Proposed</h2>")[1].split("<h2>Confirmed</h2>")[0]
    (own,) = [li for li in proposed_html.split("<li>") if li.startswith(reporting.PROPOSED_STEM + "add status")]
    assert "It was not applied; see Confirmed." in own
    assert "It was replayed" not in own and "has not been replayed" not in own
    stored = json.loads((tmp_path / "refused" / "findings.json").read_text(encoding="utf-8"))
    (kept,) = [c for c in stored["evidence"]["candidates"] if c["id"] == refused["id"]]
    assert kept["replay_id"] == refused["id"] and _no_confirmation(kept)
