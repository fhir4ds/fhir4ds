"""Independent fixture assertions for the public quality and dedup workflow."""

from __future__ import annotations

import copy
import json

import pytest
from rt_c.quality import main, run_report, score_gold


def observation(rid, patient, **extra):
    return {
        "resourceType": "Observation",
        "id": rid,
        "status": "final",
        "subject": {"reference": f"Patient/{patient}"},
        "category": [
            {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                        "code": "laboratory",
                    }
                ]
            }
        ],
        "code": {"coding": [{"system": "http://loinc.org", "code": "2345-7"}]},
        "effectiveDateTime": "2025-02-02T12:00:00Z",
        "valueQuantity": {
            "value": 90,
            "unit": "mg/dL",
            "system": "http://unitsofmeasure.org",
            "code": "mg/dL",
        },
        **extra,
    }


def test_rt_c_quality_independent_seeded_checks(tmp_path):
    patients = [
        {"resourceType": "Patient", "id": pid, "gender": "female", "birthDate": "1980-01-01"}
        for pid in ("p", "q")
    ]
    records = patients + [
        observation("missing-status", "p"),
        observation("missing-unit", "p", valueQuantity={"value": 10}),
        observation("duplicate-original", "p"),
        observation("duplicate-copy", "p"),
        observation("control", "q"),
    ]
    # Place the observations at distinct dates except the intentional pair.
    records[2].pop("status")
    records[2]["effectiveDateTime"] = "2025-03-02T12:00:00Z"
    records[3]["effectiveDateTime"] = "2025-04-02T12:00:00Z"
    records.extend(
        [
            {
                "resourceType": "Encounter",
                "id": "invalid-period",
                "status": "finished",
                "subject": {"reference": "Patient/p"},
                "period": {"start": "2025-02-03", "end": "2025-02-02"},
            },
            {
                "resourceType": "Encounter",
                "id": "valid-period",
                "status": "finished",
                "subject": {"reference": "Patient/q"},
                "period": {"start": "2025-02-02", "end": "2025-02-03"},
            },
            {
                "resourceType": "Condition",
                "id": "missing-code",
                "subject": {"reference": "Patient/p"},
                "code": {"text": "Reviewed source diagnosis"},
            },
            {
                "resourceType": "Condition",
                "id": "valid-code",
                "subject": {"reference": "Patient/q"},
                "code": {"coding": [{"system": "http://snomed.info/sct", "code": "44054006"}]},
            },
        ]
    )
    # Gold is authored from these independent seeds, never obtained from the report.
    targets = {
        "observation-status-missing": ["missing-status"],
        "encounter-period-invalid": ["invalid-period"],
        "quantity-unit-absent": ["missing-unit"],
        "codeable-concept-without-coding": ["missing-code"],
        "duplicate-event": ["duplicate-original", "duplicate-copy"],
    }
    gold = {
        "defects": {
            "expected_detections": [
                {"rule": rule, "defect_id": rule, "patients": ["p"], "resource_ids": ids}
                for rule, ids in targets.items()
            ],
            "negative_controls": [{"rule": rule, "patient_id": "q"} for rule in targets],
        }
    }
    pristine = copy.deepcopy(records)
    run = run_report(records, tmp_path, variant="corrupted")
    assert records == pristine
    assert run["dedup"]["status"] == "completed", run["dedup"]
    assert run["snapshot_unchanged"] and run["rerun_identical"]
    report = json.loads((tmp_path / "findings.json").read_text())
    scores = score_gold(report, gold, "corrupted", run, records)
    for row in scores["rules"]:
        assert (row["TP"], row["FP"], row["FN"], row["TN"], row["unassessed"]) == (1, 0, 0, 1, 0), (
            row
        )
    expected = {
        "observation-status": "Observation/missing-status",
        "encounter-period-order": "Encounter/invalid-period",
        "quantity-unit-absent": "Observation/missing-unit",
        "codeable-concept-without-coding": "Condition/missing-code",
    }
    for rule, resource in expected.items():
        finding = next(f for f in report["findings"] if f["rule"] == rule)
        assert finding["resource"] == resource and finding["patient_id"] == "p"
        assert all(finding[key] for key in ("field", "evidence", "owner", "action"))
    assert (tmp_path / "findings.csv").is_file() and (tmp_path / "index.html").is_file()


def test_rt_c_quality_gold_does_not_accept_unrelated_findings():
    gold = {
        "defects": {
            "expected_detections": [
                {
                    "rule": "observation-status-missing",
                    "patients": ["p"],
                    "resource_ids": ["target"],
                    "defect_id": "s1",
                }
            ],
            "negative_controls": [{"rule": "observation-status-missing", "patient_id": "q"}],
        }
    }
    report = {
        "summary": [{"rule": "observation-status", "assessed_records": 3}],
        "findings": [
            {
                "finding_id": "f1",
                "rule": "observation-status",
                "patient_id": "p",
                "resource": "Observation/unrelated",
            },
            {
                "finding_id": "f2",
                "rule": "observation-status",
                "patient_id": "q",
                "resource": "Observation/control",
            },
        ],
    }
    scores = score_gold(
        report,
        gold,
        "corrupted",
        {"dedup": {"status": "completed"}},
        [observation("target", "p"), observation("unrelated", "p"), observation("control", "q")],
    )
    assert scores["rules"][0]["TP"] == 0
    assert scores["rules"][0]["FN"] == 1
    assert scores["rules"][0]["FP"] == 1
    assert scores["unreviewed_findings"] == 1
    scores = score_gold(
        report,
        gold,
        "corrupted",
        {"dedup": {"status": "completed"}},
        [
            observation("unrelated", "p"),
            observation("control", "q"),
            {"resourceType": "Condition", "id": "target", "subject": {"reference": "Patient/p"}},
        ],
    )
    assert scores["rules"][0]["unassessed"] == 1
    assert scores["rules"][0]["FN"] == 0


def test_rt_c_mimic_refuses_existing_output(tmp_path):
    existing = tmp_path / "public"
    existing.mkdir(mode=0o755)
    file = existing / "findings.csv"
    file.write_text("existing")
    with pytest.raises(FileExistsError):
        main(["--mimic", str(tmp_path), "--out", str(existing)])
    assert file.read_text() == "existing"


def test_rt_c_missing_prerequisites_are_not_true_negatives():
    gold = {
        "defects": {
            "expected_detections": [],
            "negative_controls": [{"rule": "observation-status-missing", "patient_id": "q"}],
        }
    }
    report = {"summary": [{"rule": "observation-status", "assessed_records": 1}], "findings": []}
    score = score_gold(
        report,
        gold,
        "clean",
        {"dedup": {"status": "completed"}},
        [
            observation("unrelated", "p"),
            observation("missing-subject", "q", subject=None),
            observation("null-reference", "q", subject={"reference": None}),
        ],
    )
    assert score["rules"][0]["TN"] == 0
    assert score["rules"][0]["unassessed"] == 1
