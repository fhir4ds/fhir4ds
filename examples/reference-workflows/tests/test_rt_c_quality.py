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


def test_rt_c_source_verified_natural_controls_are_not_false_positives_amux_352(tmp_path):
    """AMUX-352: a control the gold marks ``unknown`` (the patient's clean resources
    already show the issue; a source predicate verified it) is not an expected
    negative. A rule firing there is a NATURAL case — never a false positive — and a
    control the gold still marks ``not detected`` (or, pre-R06, does not mark at all)
    keeps the hard FP/TN contract."""
    patients = [
        {"resourceType": "Patient", "id": pid, "gender": "female", "birthDate": "1980-01-01"}
        for pid in ("p", "q", "n")
    ]
    records = patients + [
        observation("missing-unit", "p", valueQuantity={"value": 10}),
        observation("natural-unit-missing", "n", valueQuantity={"value": 10}),
        observation("control", "q"),
    ]
    gold = {
        "defects": {
            "expected_detections": [
                {
                    "rule": "quantity-unit-absent",
                    "defect_id": "quantity_unit_absent",
                    "patients": ["p"],
                    "resource_ids": ["missing-unit"],
                }
            ],
            "negative_controls": [
                # pre-R06 shape: no 'expected' key, still a hard negative
                {"rule": "quantity-unit-absent", "patient_id": "q"},
                # R06 source-predicate shape: the source shows the natural issue
                {
                    "rule": "quantity-unit-absent",
                    "patient_id": "n",
                    "expected": "unknown",
                    "reason": "the patient's clean resources already show 1 natural "
                    "instance(s): the rule may fire without any seeded defect",
                    "natural_occurrences": 1,
                    "source_predicate": "quantity_without_usable_unit",
                },
            ],
        }
    }
    pristine = copy.deepcopy(records)
    run = run_report(records, tmp_path, variant="corrupted")
    assert records == pristine
    report = json.loads((tmp_path / "findings.json").read_text())
    scores = score_gold(report, gold, "corrupted", run, records)
    row = next(r for r in scores["rules"] if r["rule"] == "quantity-unit-absent")
    assert (row["TP"], row["FP"], row["FN"], row["TN"], row["natural"]) == (1, 0, 0, 1, 1), row
    assert scores["totals"]["natural"] == 1 and scores["totals"]["FP"] == 0
    # precision stays assertable: the natural case is outside the labelled denominators
    assert scores["totals"]["precision"] == 1.0
    natural = next(c for c in scores["cases"] if c["patient"] == "n")
    assert natural["outcome"] == "natural" and natural["natural_occurrences"] == 1
    assert natural["source_predicate"] == "quantity_without_usable_unit"
    assert natural["finding_ids"], "the firing finding is explained by the natural case"
    # the finding that fired for the natural case is reviewed, not unreviewed
    fired = next(
        f["finding_id"]
        for f in report["findings"]
        if f["rule"] == "quantity-unit-absent" and f["patient_id"] == "n"
    )
    assert scores["unreviewed_findings_by_rule"].get("quantity-unit-absent", 0) == 0 or (
        fired not in [fid for c in scores["cases"] for fid in c["finding_ids"]]
    )
    # a hard negative the rule still fires on stays a false positive
    hard = {
        "defects": {
            "expected_detections": gold["defects"]["expected_detections"],
            "negative_controls": [
                {
                    "rule": "quantity-unit-absent",
                    "patient_id": "n",
                    "expected": "not detected",
                }
            ],
        }
    }
    scores_hard = score_gold(report, hard, "corrupted", run, records)
    row_hard = next(r for r in scores_hard["rules"] if r["rule"] == "quantity-unit-absent")
    assert (row_hard["TP"], row_hard["FP"], row_hard["natural"]) == (1, 1, 0), row_hard


def test_rt_c_an_incomprehensible_or_unattributed_positive_control_is_refused_amux_352(tmp_path):
    """AMUX-352 review hardening: the scorer names an expectation it does not
    understand instead of guessing, and an explicit natural positive control (gold
    ``expected: 'detected'``) carries the same attribution discipline as a seeded
    detection — no gold target resources, no unattributed true positive."""
    patients = [
        {"resourceType": "Patient", "id": pid, "gender": "female", "birthDate": "1980-01-01"}
        for pid in ("p", "n")
    ]
    records = patients + [
        observation("missing-unit", "p", valueQuantity={"value": 10}),
        observation("natural-unit-missing", "n", valueQuantity={"value": 10}),
    ]
    gold_base = {
        "defects": {
            "expected_detections": [
                {
                    "rule": "quantity-unit-absent",
                    "defect_id": "quantity_unit_absent",
                    "patients": ["p"],
                    "resource_ids": ["missing-unit"],
                }
            ],
            "negative_controls": [],
        }
    }
    run = run_report(copy.deepcopy(records), tmp_path, variant="corrupted")
    report = json.loads((tmp_path / "findings.json").read_text())
    nonsense = copy.deepcopy(gold_base)
    nonsense["defects"]["negative_controls"] = [
        {"rule": "quantity-unit-absent", "patient_id": "n", "expected": "possibly"}
    ]
    with pytest.raises(ValueError, match="expectation the scorer does not understand"):
        score_gold(report, nonsense, "corrupted", run, records)
    unattributed = copy.deepcopy(gold_base)
    unattributed["defects"]["negative_controls"] = [
        {"rule": "quantity-unit-absent", "patient_id": "n", "expected": "detected"}
    ]
    scores = score_gold(report, unattributed, "corrupted", run, records)
    case = next(c for c in scores["cases"] if c["patient"] == "n")
    assert case["outcome"] == "unassessed" and "must name its gold target resources" in case["reason"]
    assert scores["totals"]["TP"] == 1  # only the seeded, attributed detection
    attributed = copy.deepcopy(gold_base)
    attributed["defects"]["negative_controls"] = [
        {
            "rule": "quantity-unit-absent",
            "patient_id": "n",
            "expected": "detected",
            "resource_ids": ["natural-unit-missing"],
        }
    ]
    scores = score_gold(report, attributed, "corrupted", run, records)
    case = next(c for c in scores["cases"] if c["patient"] == "n")
    assert case["outcome"] == "TP" and scores["totals"]["TP"] == 2
