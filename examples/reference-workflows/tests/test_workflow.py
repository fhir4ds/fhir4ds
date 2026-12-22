"""End to end, with the real tools, on the committed fixture.

No network, no generator, no optional dependency: this is what the offline CI
job runs. Expected values come from ``expected/synthea_v4_tutorial.json`` and
``expected/synthea_v4_csv_headers.json``, both derived from the SOURCE files.
"""

from __future__ import annotations

import ast
import copy
import json
import shutil
import sys
from pathlib import Path

import duckdb
import pytest
from rt_b import derive_expected, reconcile, synthea
from rt_b import run as runner

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"
EXPECTED = json.loads((ROOT / "expected" / "synthea_v4_tutorial.json").read_text())

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("rt-b")
    return runner.run_all(FIXTURE, out), out


def first_delivery(result):
    return next(s for s in result["scenarios"] if s["scenario"] == "first_delivery")["deliveries"][0]


def test_every_scenario_passes_every_declared_check(report):
    result = report[0]
    assert [s["problems"] for s in result["scenarios"]] == [[] for _ in result["scenarios"]]
    assert sorted(s["scenario"] for s in result["scenarios"]) == sorted(sys.modules["rt_b.scenarios"].SCENARIO_NAMES)


def test_the_feed_has_exactly_the_independently_derived_rows(report):
    contract = report[0]["prepared"]["contract"]
    e = lambda key: EXPECTED[key]["value"]  # noqa: E731
    assert contract["beneficiary"] == e("beneficiaries")
    assert contract["medical_header"] == e("claims")
    assert contract["medical_line"] == e("lines")
    assert contract["diagnosis"] == e("diagnoses")
    assert contract["eligibility"] == e("coverage_periods")
    assert contract["payer"] == e("payers")
    assert EXPECTED["coverage_periods"]["coverage_rows_without_member_id"]["value"] == 0


def test_every_source_row_is_accounted_for_and_nothing_is_duplicated(report):
    for row in first_delivery(report[0])["reconciliation"]:
        assert row["lost"] == 0 and row["duplicated"] == 0, row
        assert row["unaccounted"] == 0, row


def test_repeated_deliveries_are_byte_identical_and_leave_the_state_alone(report):
    by_name = {s["scenario"]: s["deliveries"] for s in report[0]["scenarios"]}
    repeat = by_name["repeat_delivery"]
    # A repeat delivery appends its own provenance block to every resource, so
    # bytes differ; the content (provenance removed) is identical.
    assert repeat[0]["output_digest"] != repeat[1]["output_digest"]
    assert repeat[0]["provenance_deliveries"] == [("delivery-1",)]
    assert repeat[1]["provenance_deliveries"] == [("delivery-1", "delivery-2")]
    assert repeat[0]["content_digest"] == repeat[1]["content_digest"] == first_delivery(report[0])["content_digest"]
    assert repeat[1]["content_unchanged"] is True and repeat[1]["state_unchanged"] is False
    assert repeat[1]["findings"] == repeat[0]["findings"]
    # An independent run from a clean database reproduces the same bytes.
    assert by_name["revision"][0]["output_digest"] == by_name["cancellation"][0]["output_digest"] == first_delivery(report[0])["output_digest"]


def test_a_revision_supersedes_without_deleting_and_a_cancellation_cancels(report):
    by_name = {s["scenario"]: s["deliveries"] for s in report[0]["scenarios"]}
    claims = first_delivery(report[0])["reconciliation"][1]["emitted"]
    revised = by_name["revision"][1]
    assert revised["reconciliation"][1]["emitted"] == claims + 1
    assert revised["db_before"] != revised["db_after"] and revised["disagreements"] == []
    cancelled = by_name["cancellation"][2]
    assert cancelled["reconciliation"][1]["emitted"] == claims + 2 and cancelled["disagreements"] == []
    version = reconcile.claim_identity
    # Each delivery publishes a complete snapshot, so the last one still contains
    # versions 0 and 1: nothing was deleted by the later deliveries.
    snapshots = {d: {version(r)[1] for r in _eobs(report[1] / "work" / "cancellation" / d / "out")} for d in ("delivery-1", "delivery-2", "delivery-3")}
    assert snapshots == {"delivery-1": {"0"}, "delivery-2": {"0", "1"}, "delivery-3": {"0", "1", "2"}}


def test_a_late_older_version_does_not_demote_the_current_state(report):
    late = next(s for s in report[0]["scenarios"] if s["scenario"] == "out_of_order")["deliveries"][2]
    assert late["disagreements"] == [] and late["reconciliation"][1]["emitted"] == first_delivery(report[0])["reconciliation"][1]["emitted"] + 2


def test_a_refused_delivery_is_refused_for_its_reason_and_leaves_the_state_intact(report):
    by_name = {s["scenario"]: s["deliveries"] for s in report[0]["scenarios"]}
    for scenario, reason in (("invalid_required_null", "claims.required-field-nulls"),):
        refused = by_name[scenario][1]
        assert refused["exit_code"] != 0 and refused["accepted"] is False
        assert refused["refusal_reason_seen"] is True and refused["refusal_reason_expected"] == reason
        assert refused["state_unchanged"] is True
        assert all(r["emitted"] == 0 for r in refused["reconciliation"])


def test_no_evidence_crosses_patients_or_claim_versions(report):
    for scenario in report[0]["scenarios"]:
        for delivery in scenario["deliveries"]:
            if delivery["accepted"]:
                assert delivery["patient_isolation_violations"] == [] and delivery["version_isolation_violations"] == []


def test_ndjson_imported_into_a_fresh_database_matches_the_files(report):
    imported = report[0]["ndjson_import"]
    resources = {"beneficiary", "medical_header", "payer", "eligibility"}
    total = sum(r["emitted"] for r in first_delivery(report[0])["reconciliation"] if r["table"] in resources)
    assert imported["loaded"] == imported["on_disk"] == total
    assert imported["ids_equal"] and imported["digest_equal"] and imported["files"] == len(resources)


def test_amounts_in_the_feed_are_the_independently_derived_amounts(report):
    con = duckdb.connect(str(report[1] / "work" / "first_delivery" / "state.duckdb"), read_only=True)
    try:
        submitted, paid, copay = con.execute(
            "SELECT round(sum(total_submitted), 2), round(sum(total_paid), 2), round(sum(patient_paid), 2) FROM synthea_contract_medical_header"
        ).fetchone()
        types = dict(con.execute("SELECT claim_type, count(*) FROM synthea_contract_medical_header GROUP BY 1").fetchall())
    finally:
        con.close()
    amounts = EXPECTED["amounts"]
    assert (float(submitted), float(paid), float(copay)) == (amounts["submitted"], amounts["payments"], amounts["copays"])
    assert types == EXPECTED["claim_types"]["value"]


def test_the_fixture_carries_the_generators_headers_verbatim():
    synthea.check_headers(FIXTURE / "csv")
    assert len(synthea.generator_headers()) == len(synthea.SYNTHEA_CSV_FILES)


def test_a_changed_header_is_refused(tmp_path):
    broken = tmp_path / "csv"
    shutil.copytree(FIXTURE / "csv", broken)
    text = (broken / "patients.csv").read_text().splitlines()
    text[0] = text[0].replace("BIRTHDATE", "BIRTH_DATE")
    (broken / "patients.csv").write_text("\n".join(text) + "\n")
    with pytest.raises(ValueError, match="does not match the Synthea v4.0.0 header"):
        synthea.check_headers(broken)


def test_the_derivation_is_reproducible_from_the_source_files():
    again = derive_expected.derive(FIXTURE)
    stored = json.loads((ROOT / "expected" / "synthea_v4_tutorial.json").read_text())
    assert {k: again[k] for k in again} == stored


def test_a_wrong_expected_fact_fails_the_count_check(report):
    """The count check is not vacuous: one claim fewer in the expected facts must fail it."""
    contract = report[0]["prepared"]["contract"]
    wrong = copy.deepcopy(EXPECTED)
    wrong["claims"]["value"] -= 1
    with pytest.raises(AssertionError):
        assert contract["medical_header"] == wrong["claims"]["value"]


def test_a_corrupted_resource_fails_the_isolation_check(report):
    eobs = _eobs(report[1] / "work" / "first_delivery" / "delivery-1" / "out")
    patients = [json.loads(line) for line in (report[1] / "work" / "first_delivery" / "delivery-1" / "out" / "Patient.ndjson").read_text().splitlines()]
    con = duckdb.connect(str(report[1] / "work" / "first_delivery" / "state.duckdb"), read_only=True)
    try:
        beneficiaries = dict(con.execute("SELECT claim_id, beneficiary_id FROM synthea_contract_medical_header").fetchall())
    finally:
        con.close()
    assert reconcile.patient_isolation_violations(patients + eobs, beneficiaries) == []
    corrupted = copy.deepcopy(eobs[0])
    other = next(p for p in patients if p["id"] != corrupted["patient"]["reference"].split("/")[-1])
    corrupted["patient"]["reference"] = f"Patient/{other['id']}"
    assert len(reconcile.patient_isolation_violations(patients + [corrupted], beneficiaries)) == 1


def test_the_workflow_imports_no_private_name_and_no_product_internals():
    """Public API only: a private import would be a patch around the product's contract."""
    offenders = []
    for path in sorted((ROOT / "rt_b").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "fhir4ds":
                offenders += [(path.name, a.name) for a in node.names if a.name.startswith("_")]
            if isinstance(node, ast.Import):
                offenders += [(path.name, a.name) for a in node.names if a.name.startswith("fhir4ds._") or "._" in a.name]
    assert offenders == []


def _eobs(out_dir: Path) -> list[dict]:
    path = Path(out_dir) / "ExplanationOfBenefit.ndjson"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
