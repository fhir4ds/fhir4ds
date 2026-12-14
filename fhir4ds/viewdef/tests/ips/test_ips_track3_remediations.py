"""Track 3 IPS Views, Composer, and R4 Choice-Path Parity regression tests (v0.0.30).

Covers:
* QA-D01-001 / QA-D05-001: canonical R4 choiceTypePaths in Python fallback (all 22 IPS views).
* QA-D05-002: multi-element Composition.event / protocolApplied / recommendation without crash.
* QA-D05-003: MedicationRequest.authored_on and MedicationDispense whenHandedOver/dosageInstruction.
* QA-D05-004: compose(con) auto-loads IPS ValueSets on a fresh connection.
* QA-D05-005: conformance 2-Composition dedup, id-less Composition, LOINC system check, text-only section.code.
* QA-D05-006: document_summary 0-section counts are 0, not 1.
* QA-D05-007 / QA-D05-009: urn:uuid case-insensitivity in grouping/section-content & SNOMED system check on is_no_known.
* QA-D05-008 / REV-002 / REV-003 / REV-015: spanning periods, inverted period & blank title/language validation,
  caching, anchor drift guard, one-way viewdef !=> sqlquery boundary.
* QA-D07-001 / QA-D07-002: hash-join composer (no BLOCKWISE_NL_JOIN), single-patient pushdown,
  and fast Result Observations on dense DiagnosticReport -> Observation corpora.
"""

from __future__ import annotations

import ast
import json
import time
from pathlib import Path

import duckdb
import pytest

import fhir4ds
from fhir4ds.fhirpath.duckdb.extension import register_fhirpath
from fhir4ds.fhirpath.duckdb.fhir_model import build_fhir_model
from fhir4ds.viewdef import ips_summary
from fhir4ds.viewdef.ips_runner import IPS_DIR, create_ips_views
from fhir4ds.viewdef.ips_summary import IPSSummaryError, compose, load_ips_valuesets

FHIRDataLoader = ips_summary.fhir_data_loader()
TIMESTAMP = "2026-12-11T00:00:00Z"


def _load_bundle_con(*bundles: dict):
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
    for b in bundles:
        con.execute("INSERT INTO resources VALUES (?, 'Bundle', ?)", [b.get("id"), json.dumps(b)])
    create_ips_views(con)
    return con


def _loinc(code: str) -> dict:
    return {"coding": [{"system": "http://loinc.org", "code": code}]}


def _sec(code: str, refs: list[str] | None = None, **extra) -> dict:
    s = {
        "title": code,
        "code": _loinc(code),
        "text": {"status": "generated", "div": "<div/>"},
    }
    if refs:
        s["entry"] = [{"reference": r} for r in refs]
    s.update(extra)
    return s


# ------------------------------------------------------------------ QA-D01-001 / QA-D05-001


def test_fhir_model_loads_all_canonical_r4_choice_paths():
    model = build_fhir_model()
    assert len(model["choiceTypePaths"]) >= 187
    for path in (
        "MedicationStatement.medication",
        "MedicationStatement.effective",
        "MedicationAdministration.medication",
        "MedicationDispense.medication",
        "DeviceUseStatement.timing",
        "Consent.source",
        "CarePlan.activity.detail.product",
        "CarePlan.activity.detail.scheduled",
    ):
        assert path in model["choiceTypePaths"], path


def test_ips_choice_views_have_native_vs_fallback_parity_on_demo_corpus():
    """QA-D01-001 / QA-D05-001: Python fallback extracts identical medication/device rows to native."""
    demo_dir = IPS_DIR / "demo"
    docs: dict[tuple, str] = {}
    for path in sorted(demo_dir.glob("resources*.ndjson")):
        for line in path.read_text().splitlines():
            if line.strip():
                b = json.loads(line)
                docs[(b["resourceType"], b.get("id"))] = line

    def run_on(con):
        con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
        for (_, rid), line in docs.items():
            con.execute("INSERT INTO resources VALUES (?, 'Bundle', ?)", [rid, line])
        create_ips_views(con)
        return {
            tbl: con.execute(f"SELECT * FROM ips.{tbl} ORDER BY ALL").fetchall()
            for tbl in (
                "medication_statement",
                "medication_administration",
                "medication_dispense",
                "device",
                "ips_section_content",
            )
        }

    con_nat = duckdb.connect(config={"allow_unsigned_extensions": True})
    assert register_fhirpath(con_nat) is True
    orig = duckdb.__version__
    duckdb.__version__ = "0.0.0-forced-python-fallback"
    try:
        con_py = duckdb.connect()
        assert register_fhirpath(con_py) is False
    finally:
        duckdb.__version__ = orig

    try:
        nat = run_on(con_nat)
        py = run_on(con_py)
        for tbl in nat:
            assert py[tbl] == nat[tbl], f"parity diff in ips.{tbl}"
    finally:
        con_nat.close()
        con_py.close()


# ------------------------------------------------------------------ QA-D05-002


def test_multi_item_r4_arrays_do_not_crash_collection_false_views():
    """QA-D05-002: >=2 Composition.event, protocolApplied, recommendation must not raise."""
    bundle = {
        "resourceType": "Bundle",
        "id": "multi-arr",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {
                "fullUrl": "urn:uuid:comp-1",
                "resource": {
                    "resourceType": "Composition",
                    "id": "comp-1",
                    "status": "final",
                    "type": _loinc("60591-5"),
                    "subject": {"reference": "urn:uuid:p1"},
                    "date": "2024-01-01",
                    "author": [{"reference": "urn:uuid:p1"}],
                    "title": "IPS",
                    "event": [
                        {"period": {"start": "2024-01-01", "end": "2024-01-02"}},
                        {"period": {"start": "2024-02-01", "end": "2024-02-02"}},
                    ],
                    "section": [_sec("11450-4"), _sec("48765-2"), _sec("10160-0")],
                },
            },
            {"fullUrl": "urn:uuid:p1", "resource": {"resourceType": "Patient", "id": "p1"}},
            {
                "fullUrl": "urn:uuid:imm-1",
                "resource": {
                    "resourceType": "Immunization",
                    "id": "imm-1",
                    "status": "completed",
                    "vaccineCode": {"coding": [{"code": "141"}]},
                    "protocolApplied": [
                        {"doseNumberPositiveInt": 1},
                        {"doseNumberPositiveInt": 2},
                    ],
                },
            },
            {
                "fullUrl": "urn:uuid:ir-1",
                "resource": {
                    "resourceType": "ImmunizationRecommendation",
                    "id": "ir-1",
                    "date": "2024-01-01",
                    "recommendation": [
                        {"forecastStatus": {"coding": [{"code": "due"}]}, "doseNumberPositiveInt": 1},
                        {"forecastStatus": {"coding": [{"code": "overdue"}]}, "doseNumberPositiveInt": 2},
                    ],
                },
            },
        ],
    }
    con = _load_bundle_con(bundle)
    try:
        doc_row = con.execute("SELECT event_period_start, event_period_end FROM ips.document").fetchone()
        assert doc_row == ("2024-01-01", "2024-01-02")
        imm_row = con.execute("SELECT dose_number FROM ips.immunization").fetchone()
        assert imm_row == ("1",)
        ir_row = con.execute("SELECT dose_number FROM ips.immunization_recommendation").fetchone()
        assert ir_row == ("1",)
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D05-003 / QA-D05-007 / QA-D05-009


def test_section_content_projects_medreq_authored_meddispense_fields_uuid_case_and_snomed_no_known():
    """QA-D05-003, QA-D05-007, QA-D05-009 on ips.ips_section_content."""
    uuid_mr = "a1b2c3d4-0000-4000-8000-000000000001"
    bundle = {
        "resourceType": "Bundle",
        "id": "med-content",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {
                "fullUrl": "urn:uuid:comp-m",
                "resource": {
                    "resourceType": "Composition",
                    "id": "comp-m",
                    "status": "final",
                    "type": _loinc("60591-5"),
                    "subject": {"reference": "urn:uuid:p1"},
                    "date": "2024-01-01",
                    "author": [{"reference": "urn:uuid:p1"}],
                    "title": "IPS",
                    "section": [
                        _sec("11450-4"),
                        _sec("48765-2", ["urn:uuid:a-local"]),
                        _sec("10160-0", [f"URN:UUID:{uuid_mr.upper()}", "urn:uuid:md-1"]),
                    ],
                },
            },
            {"fullUrl": "urn:uuid:p1", "resource": {"resourceType": "Patient", "id": "p1"}},
            {
                "fullUrl": "urn:uuid:a-local",
                "resource": {
                    "resourceType": "AllergyIntolerance",
                    "id": "a-local",
                    "code": {"coding": [{"system": "http://example.org/local", "code": "716186003"}]},
                },
            },
            {
                "fullUrl": f"urn:uuid:{uuid_mr}",
                "resource": {
                    "resourceType": "MedicationRequest",
                    "id": uuid_mr,
                    "status": "active",
                    "intent": "order",
                    "authoredOn": "2024-05-10",
                    "medicationCodeableConcept": {"coding": [{"code": "197361"}]},
                    "dosageInstruction": [{"text": "Take 1 daily"}],
                },
            },
            {
                "fullUrl": "urn:uuid:md-1",
                "resource": {
                    "resourceType": "MedicationDispense",
                    "id": "md-1",
                    "status": "completed",
                    "whenHandedOver": "2024-05-12",
                    "medicationCodeableConcept": {"coding": [{"code": "197361"}]},
                    "dosageInstruction": [{"text": "Dispensed 30 tabs"}],
                },
            },
        ],
    }
    con = _load_bundle_con(bundle)
    try:
        rows = {
            r[0]: r[1:]
            for r in con.execute(
                "SELECT resource_type, effective_date, value_text, is_no_known "
                "FROM ips.ips_section_content"
            ).fetchall()
        }
        assert rows["MedicationRequest"] == ("2024-05-10", "Take 1 daily", False)
        assert rows["MedicationDispense"] == ("2024-05-12", "Dispensed 30 tabs", False)
        # Non-SNOMED 716186003 must NOT be flagged is_no_known=True.
        assert rows["AllergyIntolerance"][2] is False
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D05-005 / QA-D05-006


def test_conformance_dedup_idless_loinc_system_and_text_only_section_code():
    """QA-D05-005: 2-Composition dedup, id-less Composition, non-LOINC 60591-5, text-only section.code."""
    # 1. 2-Composition bundle: COMPOSITION_COUNT emitted ONCE (not 4x)
    comp = {
        "resourceType": "Composition",
        "id": "c1",
        "status": "final",
        "type": _loinc("60591-5"),
        "subject": {"reference": "urn:uuid:p"},
        "date": "2024-01-01",
        "author": [{"reference": "urn:uuid:p"}],
        "title": "IPS",
        "section": [_sec("11450-4", emptyReason={"coding": [{"code": "unavailable"}]}),
                    _sec("48765-2", emptyReason={"coding": [{"code": "unavailable"}]}),
                    _sec("10160-0", emptyReason={"coding": [{"code": "unavailable"}]})],
    }
    b_two = {
        "resourceType": "Bundle",
        "id": "b-two",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {"fullUrl": "urn:uuid:c1", "resource": comp},
            {"fullUrl": "urn:uuid:c2", "resource": {**comp, "id": "c2"}},
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        ],
    }
    # 2. Id-less Composition with wrong type + text-only section code
    b_idless = {
        "resourceType": "Bundle",
        "id": "b-idless",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {
                "fullUrl": "urn:uuid:cidless",
                "resource": {
                    "resourceType": "Composition",
                    "status": "final",
                    "type": _loinc("11502-2"),
                    "subject": {"reference": "urn:uuid:p"},
                    "date": "2024-01-01",
                    "author": [{"reference": "urn:uuid:p"}],
                    "title": "IPS",
                    "section": [
                        {"title": "Problems", "code": {"text": "Problems"}, "text": {"status": "generated", "div": "<div/>"}},
                    ],
                },
            },
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        ],
    }
    # 3. Non-LOINC 60591-5
    b_non_loinc = {
        "resourceType": "Bundle",
        "id": "b-nonloinc",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {
                "fullUrl": "urn:uuid:cnl",
                "resource": {
                    **comp,
                    "type": {"coding": [{"system": "http://example.org/local", "code": "60591-5"}]},
                },
            },
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        ],
    }
    # 4. Secondary LOINC 60591-5 (valid)
    b_sec_loinc = {
        "resourceType": "Bundle",
        "id": "b-secloinc",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {
                "fullUrl": "urn:uuid:csl",
                "resource": {
                    **comp,
                    "type": {
                        "coding": [
                            {"system": "http://example.org/local", "code": "LOCAL"},
                            {"system": "http://loinc.org", "code": "60591-5"},
                        ]
                    },
                },
            },
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        ],
    }

    con = _load_bundle_con(b_two, b_idless, b_non_loinc, b_sec_loinc)
    try:
        rows_two = con.execute(
            "SELECT finding FROM ips.ips_conformance WHERE document_id = 'b-two'"
        ).fetchall()
        assert rows_two == [("COMPOSITION_COUNT",)], rows_two

        rows_idless = {
            r[0]
            for r in con.execute(
                "SELECT finding FROM ips.ips_conformance WHERE document_id = 'b-idless'"
            ).fetchall()
        }
        assert "COMPOSITION_TYPE" in rows_idless
        assert "SECTION_WITHOUT_CODE" in rows_idless

        rows_nl = [
            r[0]
            for r in con.execute(
                "SELECT finding FROM ips.ips_conformance WHERE document_id = 'b-nonloinc'"
            ).fetchall()
        ]
        assert rows_nl == ["COMPOSITION_TYPE"], rows_nl

        rows_sl = con.execute(
            "SELECT finding FROM ips.ips_conformance WHERE document_id = 'b-secloinc'"
        ).fetchall()
        assert rows_sl == [], rows_sl
    finally:
        con.close()


def test_document_summary_zero_section_bundle_reports_zero_counts():
    """QA-D05-006: 0-section Bundle must report 0 uncoded & 0 without_narrative."""
    b_empty = {
        "resourceType": "Bundle",
        "id": "b-zero-sec",
        "type": "document",
        "timestamp": TIMESTAMP,
        "entry": [
            {
                "fullUrl": "urn:uuid:c0",
                "resource": {
                    "resourceType": "Composition",
                    "id": "c0",
                    "status": "final",
                    "type": _loinc("60591-5"),
                    "subject": {"reference": "urn:uuid:p"},
                    "date": "2024-01-01",
                    "author": [{"reference": "urn:uuid:p"}],
                    "title": "Empty",
                },
            },
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}},
        ],
    }
    con = _load_bundle_con(b_empty)
    try:
        row = con.execute(
            "SELECT sections_present, sections_uncoded, sections_empty, sections_without_narrative "
            "FROM ips.ips_document_summary WHERE document_id = 'b-zero-sec'"
        ).fetchone()
        assert row == (0, 0, 0, 0), row
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D05-004 / 007 / 008 / REV-003 / REV-015


def test_compose_auto_loads_ips_valuesets_on_fresh_connection():
    """QA-D05-004: compose(con) without manual load_ips_valuesets still classifies EDD & Outcome."""
    con = fhir4ds.create_connection()
    try:
        FHIRDataLoader(con).load_resources([
            {"resourceType": "Patient", "id": "p-auto"},
            {
                "resourceType": "Observation", "id": "o-status", "status": "final",
                "subject": {"reference": "Patient/p-auto"},
                "code": {"coding": [{"system": "http://loinc.org", "code": "82810-3"}]},
            },
            {
                "resourceType": "Observation", "id": "o-edd", "status": "final",
                "subject": {"reference": "Patient/p-auto"},
                "code": {"coding": [{"system": "http://loinc.org", "code": "11778-8"}]},
            },
            {
                "resourceType": "Observation", "id": "o-out", "status": "final",
                "subject": {"reference": "Patient/p-auto"},
                "code": {"coding": [{"system": "http://loinc.org", "code": "11636-8"}]},
            },
        ])
        summary = compose(con, timestamp=TIMESTAMP)[0]
        preg = summary.section("10162-6")
        assert preg is not None
        assert len(preg["entry"]) == 3
    finally:
        con.close()


def test_grouping_urn_uuid_case_insensitive_results_and_pregnancy_edd():
    """QA-D05-007: urn:uuid DiagnosticReport refs & uppercase URN:UUID pregnancy hasMember."""
    obs_uuid = "a1b2c3d4-1111-4222-8333-000000000001"
    edd_uuid = "b2c3d4e5-1111-4222-8333-000000000002"
    con = fhir4ds.create_connection()
    try:
        FHIRDataLoader(con).load_resources([
            {"resourceType": "Patient", "id": "p-u"},
            {"resourceType": "Observation", "id": obs_uuid, "status": "final",
             "subject": {"reference": "Patient/p-u"}},
            {"resourceType": "DiagnosticReport", "id": "dr-u", "status": "final",
             "subject": {"reference": "Patient/p-u"},
             "result": [{"reference": "Observation/nonexistent"}, {"reference": f"URN:UUID:{obs_uuid.upper()}"}]},
            {"resourceType": "Observation", "id": "preg-status", "status": "final",
             "subject": {"reference": "Patient/p-u"},
             "code": {"coding": [{"system": "http://loinc.org", "code": "82810-3"}]},
             "hasMember": [{"reference": f"URN:UUID:{edd_uuid.upper()}"}]},
            {"resourceType": "Observation", "id": edd_uuid, "status": "final",
             "subject": {"reference": "Patient/p-u"},
             "code": {"coding": [{"system": "http://loinc.org", "code": "11778-8"}]}},
        ])
        summary = compose(con, timestamp=TIMESTAMP)[0]
        keys = {e["fullUrl"]: f"{e['resource']['resourceType']}/{e['resource']['id']}" for e in summary.bundle["entry"]}
        results = {keys[e["reference"]] for e in summary.section("30954-2")["entry"]}
        preg = {keys[e["reference"]] for e in summary.section("10162-6")["entry"]}
        assert f"Observation/{obs_uuid}" in results
        assert preg == {"Observation/preg-status"}
    finally:
        con.close()


def test_spanning_period_included_and_inverted_period_or_blank_text_rejected():
    """QA-D05-008 & QA-D13-011: spanning Periods overlap window; inverted period / blank title/language fail."""
    con = fhir4ds.create_connection()
    try:
        FHIRDataLoader(con).load_resources([
            {"resourceType": "Patient", "id": "p-span"},
            {
                "resourceType": "Procedure",
                "id": "proc-span",
                "status": "completed",
                "subject": {"reference": "Patient/p-span"},
                "performedPeriod": {"start": "2020-01-01", "end": "2026-06-01"},
            },
        ])
        summary = compose(
            con, period_start="2025-01-01", period_end="2026-12-31", timestamp=TIMESTAMP
        )[0]
        procs = summary.section("47519-4")
        assert procs is not None and len(procs["entry"]) == 1

        with pytest.raises(IPSSummaryError, match="must not be after"):
            compose(con, period_start="2026-12-31", period_end="2020-01-01", timestamp=TIMESTAMP)
        with pytest.raises(IPSSummaryError, match="language"):
            compose(con, language="   ", timestamp=TIMESTAMP)
        with pytest.raises(IPSSummaryError, match="title"):
            compose(con, title="", timestamp=TIMESTAMP)
    finally:
        con.close()


def test_ips_summary_caches_static_assets_and_does_not_import_sqlquery(monkeypatch):
    """REV-003, REV-015, and one-way viewdef !=> sqlquery boundary."""
    assert hasattr(ips_summary._shipped_valuesets, "cache_info")
    assert hasattr(ips_summary._composer_sql, "cache_info")

    # Verify ips_summary.py contains zero imports of sqlquery.
    tree = ast.parse(Path(ips_summary.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "sqlquery" not in node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "sqlquery" not in alias.name

    # Verify REV-003 anchor drift raises IPSSummaryError.
    con = fhir4ds.create_connection()
    try:
        FHIRDataLoader(con).load_resources([{"resourceType": "Patient", "id": "p-drift"}])
        monkeypatch.setattr(ips_summary, "_composer_sql", lambda: "SELECT 1")
        with pytest.raises(IPSSummaryError, match="drifted"):
            compose(con, patient_id="p-drift", timestamp=TIMESTAMP)
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D07-001 / QA-D07-002


def test_composer_plan_has_no_blockwise_nl_join_and_single_patient_pushdown_matches():
    """QA-D07-001: hash joins (no BLOCKWISE_NL_JOIN) and patient-scoped assignment."""
    con = fhir4ds.create_connection()
    try:
        resources = [{"resourceType": "Organization", "id": "org-1", "name": "Clinic"}]
        for i in range(40):
            pid = f"pt-{i:03d}"
            resources.append({"resourceType": "Patient", "id": pid})
            resources.append({
                "resourceType": "Condition", "id": f"c-{i}",
                "subject": {"reference": f"Patient/{pid}"},
                "clinicalStatus": {"coding": [{"code": "active"}]},
                "code": {"text": f"Cond {i}"},
                "recorder": {"reference": "Organization/org-1"},
            })
        FHIRDataLoader(con).load_resources(resources)
        load_ips_valuesets(con)

        all_summaries = {s.patient_id: s.bundle for s in compose(con, timestamp=TIMESTAMP)}
        one_summary = compose(con, patient_id="pt-007", timestamp=TIMESTAMP)[0]
        assert json.dumps(one_summary.bundle, sort_keys=True) == json.dumps(
            all_summaries["pt-007"], sort_keys=True
        )
        # Single-patient prepare must only materialize that one patient in ips_summary.assignment.
        assigned_patients = {
            r[0] for r in con.execute("SELECT DISTINCT patient_id FROM ips_summary.assignment").fetchall()
        }
        assert assigned_patients == {"pt-007"}

        sql, vals = ips_summary._bind(
            ips_summary._composer_sql(), timestamp=TIMESTAMP, language="en-US", title="IPS"
        )
        plan = "\n".join(row[1] for row in con.execute(f"EXPLAIN {sql}", vals).fetchall())
        assert "BLOCKWISE_NL_JOIN" not in plan
    finally:
        con.close()


def test_dense_diagnostic_report_prepare_has_no_quadratic_cliff():
    """QA-D07-002: 10 patients x 12 DR x 8 obs must prepare well under 2 seconds."""
    con = fhir4ds.create_connection()
    try:
        resources = []
        for p in range(10):
            pid = f"dp-{p}"
            resources.append({"resourceType": "Patient", "id": pid})
            for d in range(12):
                refs = []
                for o in range(8):
                    oid = f"{pid}-dr{d}-o{o}"
                    resources.append({
                        "resourceType": "Observation", "id": oid, "status": "final",
                        "subject": {"reference": f"Patient/{pid}"},
                        "category": [{"coding": [{"code": "laboratory"}]}],
                    })
                    refs.append({"reference": f"Observation/{oid}"})
                resources.append({
                    "resourceType": "DiagnosticReport", "id": f"{pid}-dr{d}", "status": "final",
                    "subject": {"reference": f"Patient/{pid}"},
                    "result": refs,
                })
        FHIRDataLoader(con).load_resources(resources)
        load_ips_valuesets(con)
        t0 = time.perf_counter()
        ips_summary.prepare(con)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert elapsed_ms < 2000.0, f"prepare() regressed to {elapsed_ms:.1f} ms"
        count = con.execute(
            "SELECT count(*) FROM ips_summary.assignment WHERE section_code = '30954-2'"
        ).fetchone()[0]
        assert count == 10 * 12 + 10 * 12 * 8
    finally:
        con.close()
