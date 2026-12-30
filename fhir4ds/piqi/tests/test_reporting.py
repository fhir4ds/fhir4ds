import csv
import json

import duckdb

from fhir4ds.piqi.reporting import (
    DEFAULT_CHECKS,
    Check,
    SourceContext,
    build_quality_report,
    write_quality_report,
)


def test_report_flags_seeded_defects_and_preserves_controls(tmp_path):
    rows = [
        ("o1", "Observation", {}, "p"),
        ("o2", "Observation", {"status": "preliminary"}, "p"),
        ("e1", "Encounter", {"period": {"start": "2025-01-02", "end": "2025-01-01"}}, "p"),
        ("e2", "Encounter", {"period": {"start": "2025", "end": "2024"}}, "p"),
        ("r1", "ServiceRequest", {}, "p"),
        ("t1", "Task", {"focus": {"reference": "ServiceRequest/r1"}}, "p"),
        ("t2", "Task", {"focus": {"reference": "ServiceRequest/missing"}}, "p"),
        ("l1", "Observation", {"status": "final", "valueQuantity": {"value": 5, "code": "%"}}, "p"),
        ("l2", "Observation", {"status": "final", "valueQuantity": {"value": 5}}, "p"),
    ]
    checks = DEFAULT_CHECKS + (
        Check(
            "referral",
            "Task",
            "$.focus.reference",
            "registry",
            "Verify link",
            reference_target="ServiceRequest",
        ),
        Check(
            "unit",
            "Observation",
            "$.valueQuantity.unit",
            "laboratory",
            "Verify unit",
            when_path="$.valueQuantity.value",
            alternate_field="$.valueQuantity.code",
        ),
    )
    linkage = {
        "resourceType": "Linkage",
        "id": "l",
        "active": True,
        "item": [
            {"type": "source", "resource": {"reference": "Observation/l1"}},
            {"type": "alternate", "resource": {"reference": "Observation/l2"}},
        ],
    }
    with duckdb.connect() as db:
        db.execute(
            "CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)"
        )
        db.executemany(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [(rid, kind, json.dumps(resource), patient) for rid, kind, resource, patient in rows],
        )
        context = SourceContext("<feed>", "1")
        report = build_quality_report(db, None, context, checks=checks, dedup_linkage=[linkage])
        assert (
            build_quality_report(db, None, context, checks=checks, dedup_linkage=[linkage])
            == report
        )
        assert db.execute("SELECT count(*) FROM resources").fetchone() == (len(rows),)
    assert {finding.resource for finding in report.findings} == {
        "Observation/o1",
        "Encounter/e1",
        "Task/t2",
        "Observation/l2",
        "Linkage/l",
    }
    counts = {row["rule"]: row["assessed_records"] for row in report.summary}
    assert counts["unit"] == 2
    assert counts["encounter-period-order"] == 1
    assert counts["medication-request-intent"] == 0
    write_quality_report(report, tmp_path)
    assert "&lt;feed&gt;" in (tmp_path / "index.html").read_text()
    with (tmp_path / "findings.csv").open() as file:
        assert len(list(csv.DictReader(file))) == 5


def test_feed_expectations_report_coverage_provenance_and_replayed_impact():
    from fhir4ds.cql.loader.autocoding_extension import AUTOCODING_EXTENSION_URL

    suggested_code = {
        "system": "urn:standard",
        "code": "test",
        "extension": [
            {
                "url": AUTOCODING_EXTENSION_URL,
                "extension": [{"url": "engine", "valueString": "example"}],
            }
        ],
    }
    rows = {
        "good": {
            "effectiveDateTime": "2025-05",
            "valueQuantity": {"value": 6},
            "category": [{"coding": [{"system": "urn:category", "code": "lab"}]}],
            "code": {"coding": [{"system": "urn:standard", "code": "test"}]},
        },
        "defective": {
            "effectiveDateTime": "2025-02-29",
            "valueQuantity": {"value": "6"},
            "code": {"coding": [{"system": "urn:local", "code": "123"}, suggested_code]},
        },
    }
    checks = (
        Check(
            "date",
            "Observation",
            "$.effectiveDateTime",
            "registry",
            "Verify event date",
            value_type="date",
            version="2",
        ),
        Check(
            "shape",
            "Observation",
            "$.valueQuantity.value",
            "registry",
            "Verify lab quantity",
            value_type="quantity",
        ),
        Check(
            "category",
            "Observation",
            "$.category",
            "registry",
            "Verify lab category",
            allowed=("lab",),
            allowed_systems=("urn:category",),
            coding_path="$.category[*].coding[*]",
        ),
        Check(
            "coding",
            "Observation",
            "$.code",
            "coding",
            "Verify source code",
            allowed_systems=("urn:standard",),
            coding_path="$.code.coding",
        ),
        Check("unavailable", "Task", "$.status", "registry", "Verify task status"),
    )
    with duckdb.connect() as db:
        db.execute("""
            CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)
        """)
        db.executemany(
            "INSERT INTO resources VALUES (?, 'Observation', ?, 'p')",
            [(rid, json.dumps(resource)) for rid, resource in rows.items()],
        )
        context = SourceContext("feed", "export")
        report = build_quality_report(db, None, context, checks=checks)
        db.execute("CREATE TABLE shuffled AS SELECT * FROM resources ORDER BY id DESC")
        assert (
            build_quality_report(
                db,
                None,
                SourceContext("feed", "export", "shuffled"),
                checks=checks,
            )
            == report
        )
        findings = {f.rule: f for f in report.findings}
        assert set(findings) == {"date", "shape", "category", "coding"}
        assert {f.resource for f in findings.values()} == {"Observation/defective"}
        assert findings["date"].rule_version == "2"
        assert json.loads(findings["coding"].autocoding_evidence)[0]["engine"] == "example"
        summary = {group["rule"]: group for group in report.summary}
        assert summary["category"]["assessed_records"] == 2
        assert summary["unavailable"]["assessment"] == "unavailable"
        impact = {
            "measure": "fixture",
            "before": {"Numerator": False},
            "after": {"Numerator": True},
        }
        enriched = build_quality_report(
            db,
            None,
            context,
            checks=checks,
            measure_impacts={findings["category"].finding_id: impact},
        )
        assert (
            json.loads(next(f for f in enriched.findings if f.rule == "category").measure_impact)
            == impact
        )


def test_mammography_shadow_requires_completed_statement_and_missing_link():
    from fhir4ds.piqi.reporting_notes import mammography_note_candidates

    reports = [
        {
            "resourceType": "DiagnosticReport",
            "id": name,
            "status": status,
            "result": [{"reference": ref}],
            "conclusion": text,
        }
        for name, status, ref, text in [
            ("positive", "final", "Observation/missing", " Mammogram completed on 2025-04-01."),
            ("present", "final", "Observation/present", " Mammogram completed on 2025-04-01."),
            ("order", "final", "Observation/missing", "Mammogram ordered on 2025-04-01."),
            ("bad-date", "final", "Observation/missing", "Mammogram completed on 2025-02-29."),
            ("ambiguous", "final", "Observation/missing", "Mammogram discussed."),
            ("negated", "final", "Observation/missing", "No mammogram completed on 2025-04-01."),
            (
                "preliminary",
                "preliminary",
                "Observation/missing",
                "Mammogram completed on 2025-04-01.",
            ),
        ]
    ]
    (candidate,) = mammography_note_candidates(reports, {"Observation/present"})
    assert candidate.source == "DiagnosticReport/positive"
    assert candidate.path == "conclusion"
    assert candidate.missing_result == "Observation/missing"
    assert reports[0]["conclusion"][candidate.span_start : candidate.span_end] == candidate.excerpt


def test_report_cli_materializes_rubric_using_read_only_snapshot(tmp_path, monkeypatch):
    import sys

    from fhir4ds.piqi.reporting import main

    snapshot = tmp_path / "source's export.duckdb"
    output = tmp_path / "report"
    with duckdb.connect(str(snapshot)) as db:
        db.execute("""
            CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)
        """)
        db.execute("""
            INSERT INTO resources VALUES
              ('o', 'Observation', '{"resourceType":"Observation","id":"o"}', 'p')
        """)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "reporting",
            str(snapshot),
            str(output),
            "--feed",
            "fixture",
            "--export-id",
            "1",
            "--rubric",
            "sample",
            "--mammography-shadow",
        ],
    )
    main()
    assert (output / "mammography-shadow.ndjson").read_text() == ""
    with (output / "findings.csv").open() as file:
        findings = list(csv.DictReader(file))
    assert findings[0]["resource"] == "Observation/o"
    with duckdb.connect(str(snapshot), read_only=True) as db:
        assert db.execute("SHOW TABLES").fetchall() == [("resources",)]
