"""The expectation rules must catch what they claim to catch.

Each test plants one defect in an otherwise sound situation and requires the
rule to report it; a rule that cannot fail is not a check.
"""

import copy
from pathlib import Path

import pytest
from rt_b import reconcile

PATIENT = {"resourceType": "Patient", "id": "pat-1", "identifier": [{"value": "bene-1"}]}
OTHER_PATIENT = {"resourceType": "Patient", "id": "pat-2", "identifier": [{"value": "bene-2"}]}


def eob(claim="c1", version="0", patient="pat-1", status="active", lines=1, diagnoses=1):
    records = [f"medical_header:{claim}:{version}"]
    records += [f"medical_line:{claim}:{version}:{n}" for n in range(1, lines + 1)]
    records += [f"diagnosis:{claim}:{version}:{n}" for n in range(1, diagnoses + 1)]
    return {
        "resourceType": "ExplanationOfBenefit",
        "id": f"eob-{claim}-{version}",
        "status": status,
        "patient": {"reference": f"Patient/{patient}"},
        "item": [{"sequence": n} for n in range(1, lines + 1)],
        "diagnosis": [{"sequence": n} for n in range(1, diagnoses + 1)],
        "extension": [{
            "url": reconcile.PROVENANCE_URL,
            "extension": [
                {"url": "delivery-id", "valueString": "delivery-1"},
                {"url": "claim-id", "valueString": claim},
                {"url": "claim-version", "valueString": version},
                {"url": "source-record-ids", "valueString": ",".join(records)},
            ],
        }],
    }


BENEFICIARIES = {"c1": "bene-1", "c2": "bene-2"}


def test_a_sound_delivery_has_no_violations_and_nothing_unaccounted():
    resources = [PATIENT, eob()]
    counts = {"beneficiary": 1, "medical_header": 1, "medical_line": 1, "diagnosis": 1, "payer": 0, "eligibility": 0}
    assert reconcile.patient_isolation_violations(resources, BENEFICIARIES) == []
    assert reconcile.version_isolation_violations(resources) == []
    assert all(row["unaccounted"] == 0 for row in reconcile.reconciliation_table(counts, resources, True))


def test_evidence_moved_to_another_patient_is_reported():
    resources = [PATIENT, OTHER_PATIENT, eob(patient="pat-2")]
    violations = reconcile.patient_isolation_violations(resources, BENEFICIARIES)
    assert len(violations) == 1
    assert violations[0]["claim_beneficiary"] == "bene-1" and violations[0]["actual_patient"] == "pat-2"


def test_a_dropped_line_is_unaccounted():
    counts = {"beneficiary": 1, "medical_header": 1, "medical_line": 2, "diagnosis": 1, "payer": 0, "eligibility": 0}
    rows = {r["table"]: r for r in reconcile.reconciliation_table(counts, [PATIENT, eob(lines=1)], True)}
    assert rows["medical_line"]["lost"] == 1 and rows["medical_line"]["unaccounted"] == 1


def test_a_duplicated_claim_is_unaccounted():
    counts = {"beneficiary": 1, "medical_header": 1, "medical_line": 2, "diagnosis": 2, "payer": 0, "eligibility": 0}
    rows = {r["table"]: r for r in reconcile.reconciliation_table(counts, [PATIENT, eob(), eob()], True)}
    assert rows["medical_header"]["duplicated"] == 1


def test_lines_from_another_version_are_reported():
    resources = [PATIENT, eob(version="1")]
    broken = copy.deepcopy(resources[1])
    ids = next(e for e in broken["extension"][0]["extension"] if e["url"] == "source-record-ids")
    records = ids["valueString"].split(",")
    records[1] = "medical_line:c1:0:1"
    ids["valueString"] = ",".join(records)
    violations = reconcile.version_isolation_violations([PATIENT, broken])
    assert [(v["table"], v["source_record"]) for v in violations] == [("medical_line", "c1:0:1")]
    assert reconcile.version_isolation_violations(resources) == []


def test_expected_state_follows_the_highest_delivered_version():
    rows = [
        {"claim_id": "a", "claim_version": None, "cancel_flag": None},
        {"claim_id": "a", "claim_version": "3", "cancel_flag": None},
        {"claim_id": "a", "claim_version": "12", "cancel_flag": "0"},
        {"claim_id": "b", "claim_version": "2", "cancel_flag": "YES"},
    ]
    assert reconcile.expected_active_state(rows) == {"a": (12, False), "b": (2, True)}


def test_state_disagreement_is_reported_for_version_and_for_status():
    expected = {"c1": (2, True), "c2": (0, False)}
    actual = {"c1": (2, "active", "eob-1"), "c2": (0, "active", "eob-2")}
    rows = reconcile.compare_active_state(expected, actual)
    assert rows == [{"claim_id": "c1", "expected_version": 2, "actual_version": 2, "expected_status": "cancelled", "actual_status": "active"}]
    late = {"c1": (1, "active", "eob-0"), "c2": (0, "active", "eob-2")}
    assert reconcile.compare_active_state(expected, late)[0]["expected_version"] == 2


def test_state_read_from_resources_ignores_superseded_versions():
    state = reconcile.state_from_resources([eob(version="0"), eob(version="2", status="cancelled"), eob(version="1")])
    assert state == {"c1": (2, "eob-c1-2", "cancelled")}


def test_provenance_is_read_across_every_block_and_content_ignores_it():
    redelivered = copy.deepcopy(eob())
    second = copy.deepcopy(redelivered["extension"][0])
    second["extension"][3]["valueString"] = "medical_header:c1:0"
    for entry in second["extension"]:
        if entry["url"] == "delivery-id":
            entry["valueString"] = "delivery-2"
    redelivered["extension"].insert(0, second)
    assert reconcile.provenance_deliveries([redelivered]) == {"eob-c1-0": ["delivery-1", "delivery-2"]}
    assert reconcile.claim_identity(redelivered) == ("c1", "0")
    assert reconcile.content_digest([eob()]) == reconcile.content_digest([redelivered])
    assert reconcile.normalized_digest([eob()]) != reconcile.normalized_digest([redelivered])


def test_digest_ignores_order_but_not_content():
    a = [PATIENT, eob()]
    assert reconcile.normalized_digest(a) == reconcile.normalized_digest(a[::-1])
    changed = copy.deepcopy(a)
    changed[1]["status"] = "cancelled"
    assert reconcile.normalized_digest(a) != reconcile.normalized_digest(changed)
    assert reconcile.state_digest([["x", "1"], ["y", "2"]]) == reconcile.state_digest([["y", "2"], ["x", "1"]])


def test_a_refused_delivery_refuses_every_row_and_emits_nothing():
    counts = {"beneficiary": 1, "medical_header": 3, "medical_line": 4, "diagnosis": 5, "payer": 1, "eligibility": 2}
    rows = reconcile.reconciliation_table(counts, [PATIENT, eob()], False)
    assert all(r["emitted"] == 0 and r["refused"] == counts[r["table"]] for r in rows)


@pytest.mark.parametrize("cancel_flag", ["1", "true", "Y", "void", "cancelled"])
def test_cancel_spellings(cancel_flag):
    assert reconcile.expected_active_state([{"claim_id": "a", "claim_version": "1", "cancel_flag": cancel_flag}]) == {"a": (1, True)}


def test_the_cli_report_is_parsed_and_selected_by_its_key():
    from rt_b.run import extract_json

    pretty = 'INFO something\n{\n  "ok": true,\n  "findings": [\n    {"rule": "x"}\n  ]\n}\nWARN after\n'
    assert extract_json(pretty) == {"ok": True, "findings": [{"rule": "x"}]}
    assert extract_json('{"ok": false, "findings": []}\n') == {"ok": False, "findings": []}
    assert extract_json("no report here\n{not json\n") is None
    # convert prints a short count first and the conversion report second
    convert = '{\n  "loaded_resources": 4\n}\n{\n  "mapping_id": "m",\n  "findings": []\n}\n'
    assert extract_json(convert, require="mapping_id") == {"mapping_id": "m", "findings": []}
    assert extract_json(convert, require="loaded_resources") == {"loaded_resources": 4}
    assert extract_json(convert) == {"loaded_resources": 4}
    assert extract_json(convert, require="absent") is None


def test_the_command_line_fallback_preserves_the_exit_code(tmp_path):
    """Without a console script the entry point must be wrapped in sys.exit (conductor's
    finding on a stack with no `fhir4ds` script: a refusal exited 0)."""
    import sys

    from rt_b import run as runner

    fallback = [sys.executable, "-c", "import sys; from fhir4ds.cli.main import main; sys.exit(main())"]
    monkey = pytest.MonkeyPatch()
    monkey.setattr(runner, "fhir4ds_command", lambda: fallback)
    try:
        code, _, _ = runner.run_cli(["claims", "status", "--db", str(tmp_path / "absent.duckdb")])
    finally:
        monkey.undo()
    assert code != 0


def test_a_different_package_copy_in_the_command_is_named_and_refused(monkeypatch):
    """Two checkouts on one machine must not pass silently (review of the conductor's run)."""
    from rt_b import run as runner

    import fhir4ds

    seen = runner.assert_same_product()
    assert seen["version"] == fhir4ds.__version__ and Path(seen["path"]) == Path(fhir4ds.__file__).resolve().parent
    monkeypatch.setattr(runner, "_cli_product", lambda: ("0.0.30", "/elsewhere/fhir4ds/fhir4ds"))
    with pytest.raises(RuntimeError, match=r"this process imports .* the command imports 0.0.30 from /elsewhere/fhir4ds/fhir4ds"):
        runner.assert_same_product()


def header(claim="c1", version="0", submitted=100.0, paid=80.0, patient=20.0):
    return {"claim_id": claim, "claim_version": version, "cancel_flag": "N",
            "total_submitted": submitted, "total_paid": paid, "patient_paid": patient}


def eob_with_amounts(claim="c1", version="0", submitted=100.0, payment=80.0, member=20.0):
    resource = eob(claim=claim, version=version)
    totals = []
    if submitted is not None:
        totals.append({"category": {"coding": [{"code": "submitted"}]}, "amount": {"value": submitted}})
    if member is not None:
        totals.append({"category": {"coding": [{"code": "memberliability"}]}, "amount": {"value": member}})
    resource["total"] = totals
    if payment is not None:
        resource["payment"] = {"amount": {"value": payment}}
    return resource


def test_an_absent_amount_stays_unknown_on_both_sides():
    """ADR 0016: an absent amount is unavailable, never a zero (REV-D-003)."""
    expected = reconcile.expected_versions([header(submitted=None, paid=None, patient=None)])
    observed = reconcile.observed_versions([eob_with_amounts(submitted=None, payment=None, member=None)])
    assert expected[("c1", "0")][:3] == (None, None, None)
    assert observed[("c1", "0")][:3] == (None, None, None)
    assert reconcile.compare_versions(expected, observed) == []


def test_a_dropped_amount_is_a_disagreement_not_a_match():
    """A NULL amount in the source and an EOB without the amount must not compare equal to
    a zero on either side: only unknown-versus-unknown is equal."""
    observed = reconcile.observed_versions([eob_with_amounts(submitted=None)])
    expected_zero = reconcile.expected_versions([header(submitted=0.0)])
    assert len(reconcile.compare_versions(expected_zero, observed)) == 1
    expected_absent = reconcile.expected_versions([header(submitted=None)])
    observed_zero = reconcile.observed_versions([eob_with_amounts(submitted=0.0)])
    assert len(reconcile.compare_versions(expected_absent, observed_zero)) == 1
    # ... and the other amounts still compare when they are present
    assert reconcile.compare_versions(expected_absent, observed) == []
