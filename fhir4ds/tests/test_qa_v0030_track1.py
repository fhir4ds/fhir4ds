"""v0.0.30 Track 1 remediation regressions — DQM, Audit, Reactive & Registration.

Covers:
- QA-D09-001 (CRITICAL): ReactiveEvaluator / execute_compiled_measure must not
  reuse DuckDB PREPARE/EXECUTE across resources / _fhir4ds_target_patients
  mutations (no NUL-byte patient_id corruption, no dropped new resource types).
- QA-D04-001 / QA-D09-002 (HIGH): _prune_population_evidence must handle
  nullable Boolean columns containing SQL NULL (pd.NA) without crashing.
- QA-D04-003 (HIGH): Multi-group summary_report() preserves 0-IP groups in
  summary["groups"] under filter_to_ip=True so to_measure_report() never
  copies another group's counts/score onto an empty group.
- QA-D04-006 / QA-D09-005 (MEDIUM): Individual MeasureReport slices df per
  _group_id for supportingEvidence; _tuple_field_extension emits
  data-absent-reason: unknown for None tuple fields.
- QA-D09-006 (MEDIUM): _prune_population_evidence gates
  measure_population_exclusion by initial_population & measure_population.
- QA-D10-001 (HIGH): cql.duckdb.extension.register() / register_cql() return
  engine-status dict.
- QA-D03-003 / REV-009 (HIGH): ConvertsToDecimal, ConvertsToRatio, and
  Comparable restored to _PYTHON_PREFERRED_CPP_CONFLICTS for desktop parity
  and ConvertsToX == (ToX IS NOT NULL) / CanConvertQuantity twin invariants.
- QA-D10-002 (MEDIUM): Repeat cql.duckdb.register() / core.register() catch
  duckdb.NotImplementedException with zero WARNING spam.
- QA-D10-003 (MEDIUM): cql_equivalent_in_valueset registered on forced Python
  fallback and wired to valueset_cache in fhir4ds.core.register().
- QA-D10-004 (MEDIUM): FHIRPath loader logs unsupported DuckDB versions at
  WARNING and honors FHIR4DS_REQUIRE_CPP=1 on pre-existing function conflicts.
- QA-D10-006 (MEDIUM): Missing-duckdb import of fhir4ds / fhir4ds.cql succeeds,
  stub carries DuckDBPyConnection, and register_udfs raises ImportError.
- QA-D11-005 (MEDIUM): fhir4ds.evaluate_measure rejects non-dict parameters
  (e.g. []) with TypeError; cql._validate_parameters accepts Decimal for
  Decimal and rejects bool for Integer/Decimal.
- QA-D11-006 (MEDIUM): fhir4ds.cql.register_udfs returns bool on repeat calls.
- QA-D08-011 (LOW): dqm.config.load_run_config wraps UnicodeDecodeError in
  DQMConfigError.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pandas as pd
import pytest

import fhir4ds
from fhir4ds.cql import register_udfs
from fhir4ds.cql.duckdb import extension as cql_extension
from fhir4ds.dqm import MeasureEvaluator
from fhir4ds.dqm.config import DQMConfigError, load_run_config
from fhir4ds.dqm.reactive import ReactiveEvaluator
from fhir4ds.dqm.types import (
    AuditPersona,
    GroupMap,
    PopulationEntry,
    PopulationMap,
    SupportingEvidenceDef,
)
from fhir4ds.fhirpath.duckdb import extension as fp_extension

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# QA-D09-001 (CRITICAL): ReactiveEvaluator live table mutations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("audit_mode", ["none", "population", "full"])
def test_reactive_evaluator_live_mutation_no_nul_corruption_or_dropped_types_qa_d09_001(
    tmp_path: Path, audit_mode: str
) -> None:
    """Exact E5 reproducer: inserting Condition & longer patient_id between batches."""
    con = fhir4ds.create_connection()
    try:
        fhir4ds.register(con)
        loader = fhir4ds.FHIRDataLoader(con)
        loader.load_resources([
            {"resourceType": "Patient", "id": "p1", "birthDate": "1980-01-01"},
            {
                "resourceType": "Encounter",
                "id": "e1",
                "status": "finished",
                "subject": {"reference": "Patient/p1"},
            },
            {
                "resourceType": "Observation",
                "id": "o1",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
            },
        ])

        cql_path = tmp_path / "reactive_e5.cql"
        cql_path.write_text(
            """library ExpE45 version '1.0.0'
using FHIR version '4.0.1'
parameter "Measurement Period" Interval<DateTime> default Interval[@2026-01-01T00:00:00.0, @2026-12-31T23:59:59.999]
context Patient

define "Initial Population": exists ([Encounter] E where E.status = 'finished')
define "Denominator": "Initial Population"
define "Denominator Exclusion": exists ([Condition] C)
define "Numerator": exists ([Observation] O where O.status = 'final')
""",
            encoding="utf-8",
        )
        measure = {
            "resourceType": "Measure",
            "id": "m-e45",
            "url": "http://example.org/Measure/e45",
            "library": ["http://example.org/Library/ExpE45|1.0.0"],
            "group": [{
                "id": "g1",
                "population": [
                    {
                        "code": {"coding": [{"code": "initial-population"}]},
                        "criteria": {"expression": "Initial Population"},
                    },
                    {
                        "code": {"coding": [{"code": "denominator"}]},
                        "criteria": {"expression": "Denominator"},
                    },
                    {
                        "code": {"coding": [{"code": "denominator-exclusion"}]},
                        "criteria": {"expression": "Denominator Exclusion"},
                    },
                    {
                        "code": {"coding": [{"code": "numerator"}]},
                        "criteria": {"expression": "Numerator"},
                    },
                ],
            }],
        }

        class MutableAdapter:
            def __init__(self) -> None:
                self.next_ids: list[str] = []

            def supports_incremental(self) -> bool:
                return True

            def get_changed_patients(self, since: datetime) -> list[str]:
                return list(self.next_ids)

        adapter = MutableAdapter()
        reval = ReactiveEvaluator(con, measure, str(cql_path), adapter, audit_mode=audit_mode)
        t0 = datetime(2026, 1, 1)

        # Batch 1: only p1 (2-char id), no Condition rows in resources table
        adapter.next_ids = ["p1"]
        d1 = reval.update(as_of=t0 + timedelta(minutes=1))
        assert d1 is not None
        row1 = d1.dataframe.set_index("patient_id").loc["p1"]
        if audit_mode == "none":
            assert bool(row1["denominator_exclusion"]) is False
            assert bool(row1["numerator"]) is True
        else:
            assert row1["denominator_exclusion"]["effective_result"] is False
            assert row1["numerator"]["result"] is True

        # Live mutations: insert a brand-new resource type (Condition) for p1
        # AND a new patient with a longer patient_id ('p-zero').
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [
                "c1-new",
                "Condition",
                json.dumps({
                    "resourceType": "Condition",
                    "id": "c1-new",
                    "subject": {"reference": "Patient/p1"},
                }),
                "p1",
            ],
        )
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [
                "p-zero",
                "Patient",
                json.dumps({
                    "resourceType": "Patient",
                    "id": "p-zero",
                    "birthDate": "1990-01-01",
                }),
                "p-zero",
            ],
        )

        # Batch 2: re-evaluate p1 and p-zero reusing the compiled SQL cache
        adapter.next_ids = ["p1", "p-zero"]
        d2 = reval.update(as_of=t0 + timedelta(minutes=2))
        assert d2 is not None
        pids = sorted(d2.dataframe["patient_id"].tolist())
        assert pids == ["p-zero", "p1"], f"Corrupted patient_ids: {pids!r}"

        rows2 = d2.dataframe.set_index("patient_id")
        if audit_mode == "none":
            assert bool(rows2.loc["p1", "denominator_exclusion"]) is True
            assert bool(rows2.loc["p-zero", "initial_population"]) is False
            assert bool(rows2.loc["p-zero", "denominator_exclusion"]) is False
        else:
            assert rows2.loc["p1", "denominator_exclusion"]["effective_result"] is True
            assert rows2.loc["p1", "numerator"]["effective_result"] is False
            assert rows2.loc["p-zero", "denominator_exclusion"]["effective_result"] is False

        # Compiled SQL was still cached and reused (only 1 compilation for 2 executions)
        metrics = reval._evaluator.compiled_measure_metrics()
        assert metrics["compile_count"] == 1
        assert metrics["cache_hits"] == 1
        assert metrics["execute_count"] == 2
    finally:
        con.close()


# ---------------------------------------------------------------------------
# QA-D04-001 / QA-D09-002 (HIGH): pd.NA in _prune_population_evidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("audit_mode", ["population", "full"])
def test_prune_population_evidence_handles_nullable_boolean_pd_na_qa_d04_001(
    tmp_path: Path, audit_mode: str
) -> None:
    """FHIR4-104 value-bearing Boolean define (Patient.active) with SQL NULL."""
    con = fhir4ds.create_connection()
    try:
        fhir4ds.register(con)
        loader = fhir4ds.FHIRDataLoader(con)
        loader.load_resources([
            {"resourceType": "Patient", "id": "p-true", "active": True},
            {"resourceType": "Patient", "id": "p-false", "active": False},
            {"resourceType": "Patient", "id": "p-null"},  # active absent -> SQL NULL (pd.NA)
        ])
        cql_path = tmp_path / "active_null.cql"
        cql_path.write_text(
            """library ActiveNull version '1.0.0'
using FHIR version '4.0.1'
context Patient

define "Initial Population": exists (Patient)
define "Denominator": Patient.active
define "Numerator": Patient.active
""",
            encoding="utf-8",
        )
        measure = {
            "resourceType": "Measure",
            "id": "m-active",
            "url": "http://example.org/Measure/m-active",
            "library": ["http://example.org/Library/ActiveNull|1.0.0"],
            "group": [{
                "id": "g1",
                "population": [
                    {
                        "code": {"coding": [{"code": "initial-population"}]},
                        "criteria": {"expression": "Initial Population"},
                    },
                    {
                        "code": {"coding": [{"code": "denominator"}]},
                        "criteria": {"expression": "Denominator"},
                    },
                    {
                        "code": {"coding": [{"code": "numerator"}]},
                        "criteria": {"expression": "Numerator"},
                    },
                ],
            }],
        }
        ev = MeasureEvaluator(con)
        res = ev.evaluate(measure, str(cql_path), audit_mode=audit_mode, generate_narratives=True)
        summary = ev.summary_report(res)
        assert summary["initial_population"] == 3
        assert summary["denominator"] == 1
        assert summary["numerator"] == 1
    finally:
        con.close()


def test_prune_population_evidence_direct_pd_na_column_qa_d09_002() -> None:
    """Direct unit check with pandas BooleanDtype containing pd.NA."""
    ev = MeasureEvaluator(conn=None)
    pop_map = PopulationMap(
        measure_id="m-na",
        cql_library_ref="lib",
        groups=[
            GroupMap(
                group_id="g1",
                population_basis="boolean",
                populations=[
                    PopulationEntry("initial-population", "g1", "IP", AuditPersona.INCLUSION),
                    PopulationEntry("denominator", "g1", "D", AuditPersona.INCLUSION),
                    PopulationEntry("denominator-exclusion", "g1", "DX", AuditPersona.EXCLUSION),
                ],
            )
        ],
    )
    df = pd.DataFrame({
        "patient_id": ["p1", "p2"],
        "initial_population": pd.Series([True, pd.NA], dtype="boolean"),
        "denominator": pd.Series([True, pd.NA], dtype="boolean"),
        "denominator_exclusion": [
            {"result": True, "evidence": [{"target": "Condition/c1"}]},
            {"result": True, "evidence": [{"target": "Condition/c2"}]},
        ],
    })
    pruned = ev._prune_population_evidence(df, pop_map)
    assert pruned.loc[0, "denominator_exclusion"]["effective_result"] is True
    assert pruned.loc[1, "denominator_exclusion"]["effective_result"] is False
    assert pruned.loc[1, "denominator_exclusion"]["evidence"] == []


# ---------------------------------------------------------------------------
# QA-D04-003 (HIGH): Multi-group 0-IP group preserved under filter_to_ip=True
# ---------------------------------------------------------------------------


def test_multigroup_zero_ip_group_not_overwritten_by_group1_qa_d04_003(tmp_path: Path) -> None:
    """Group 2 with 0 IP patients under filter_to_ip=True must stay 0 in summary & MeasureReport."""
    con = fhir4ds.create_connection()
    try:
        fhir4ds.register(con)
        loader = fhir4ds.FHIRDataLoader(con)
        loader.load_resources([
            {"resourceType": "Patient", "id": "p1", "gender": "male"},
            {"resourceType": "Patient", "id": "p2", "gender": "male"},
            {
                "resourceType": "Observation",
                "id": "o1",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
            },
        ])
        cql_path = tmp_path / "mg_zero.cql"
        cql_path.write_text(
            """library MGZero version '1.0.0'
using FHIR version '4.0.1'
context Patient

define "IP 1": Patient.gender = 'male'
define "Denom 1": "IP 1"
define "Numer 1": exists ([Observation] O where O.status = 'final')

define "IP 2": Patient.gender = 'female'
define "Denom 2": "IP 2"
define "Numer 2": exists ([Observation] O where O.status = 'final')
""",
            encoding="utf-8",
        )
        measure = {
            "resourceType": "Measure",
            "id": "m-mg",
            "url": "http://example.org/Measure/m-mg",
            "library": ["http://example.org/Library/MGZero|1.0.0"],
            "group": [
                {
                    "id": "g1",
                    "population": [
                        {
                            "code": {"coding": [{"code": "initial-population"}]},
                            "criteria": {"expression": "IP 1"},
                        },
                        {
                            "code": {"coding": [{"code": "denominator"}]},
                            "criteria": {"expression": "Denom 1"},
                        },
                        {
                            "code": {"coding": [{"code": "numerator"}]},
                            "criteria": {"expression": "Numer 1"},
                        },
                    ],
                },
                {
                    "id": "g2",
                    "population": [
                        {
                            "code": {"coding": [{"code": "initial-population"}]},
                            "criteria": {"expression": "IP 2"},
                        },
                        {
                            "code": {"coding": [{"code": "denominator"}]},
                            "criteria": {"expression": "Denom 2"},
                        },
                        {
                            "code": {"coding": [{"code": "numerator"}]},
                            "criteria": {"expression": "Numer 2"},
                        },
                    ],
                },
            ],
        }
        ev = MeasureEvaluator(con)
        res = ev.evaluate(measure, str(cql_path), filter_to_ip=True)
        summary = ev.summary_report(res)
        assert set(summary["groups"].keys()) == {"g1", "g2"}
        assert summary["groups"]["g1"]["initial_population"] == 2
        assert summary["groups"]["g1"]["numerator"] == 1
        assert summary["groups"]["g1"]["performance_rate"] == 0.5
        assert summary["groups"]["g2"]["initial_population"] == 0
        assert summary["groups"]["g2"]["denominator"] == 0
        assert summary["groups"]["g2"]["numerator"] == 0
        assert summary["groups"]["g2"]["performance_rate"] is None

        report = ev.to_measure_report(
            res, period_start="2026-01-01", period_end="2026-12-31", report_type="summary"
        )
        g1_rep, g2_rep = report["group"]
        g1_counts = {p["code"]["coding"][0]["code"]: p["count"] for p in g1_rep["population"]}
        g2_counts = {p["code"]["coding"][0]["code"]: p["count"] for p in g2_rep["population"]}
        assert g1_counts == {"initial-population": 2, "denominator": 2, "numerator": 1}
        assert g1_rep["measureScore"] == {"value": 0.5}
        assert g2_counts == {"initial-population": 0, "denominator": 0, "numerator": 0}
        assert "measureScore" not in g2_rep
    finally:
        con.close()


# ---------------------------------------------------------------------------
# QA-D04-006 / QA-D09-005 (MEDIUM): Individual MeasureReport & Tuple None
# ---------------------------------------------------------------------------


def test_multigroup_individual_report_preserves_supporting_evidence_and_tuple_none_qa_d09_005() -> None:
    """Multi-group individual report emits cqf-supportingEvidence per group; None tuple fields use data-absent-reason."""
    ev = MeasureEvaluator(conn=None)
    pop_map = PopulationMap(
        measure_id="m-ind",
        cql_library_ref="lib",
        measure_canonical="http://example.org/Measure/m-ind",
        groups=[
            GroupMap(
                group_id="g1",
                population_basis="boolean",
                populations=[
                    PopulationEntry(
                        "initial-population",
                        "g1",
                        "IP 1",
                        AuditPersona.INCLUSION,
                        supporting_evidence=[
                            SupportingEvidenceDef(name="enc", cql_expression="EncRef"),
                        ],
                    ),
                ],
            ),
            GroupMap(
                group_id="g2",
                population_basis="boolean",
                populations=[
                    PopulationEntry(
                        "initial-population",
                        "g2",
                        "IP 2",
                        AuditPersona.INCLUSION,
                        supporting_evidence=[
                            SupportingEvidenceDef(name="tuple_ev", cql_expression="TupleEv"),
                        ],
                    ),
                ],
            ),
        ],
    )
    from fhir4ds.dqm.models import MeasureResult

    df = pd.DataFrame([
        {
            "patient_id": "p1",
            "_group_id": "g1",
            "initial_population": True,
            "evidence_enc": {"resourceType": "Encounter", "id": "enc-1"},
            "evidence_tuple_ev": None,
        },
        {
            "patient_id": "p1",
            "_group_id": "g2",
            "initial_population": True,
            "evidence_enc": None,
            "evidence_tuple_ev": {"a": 1, "b": None},
        },
    ])
    res = MeasureResult(
        dataframe=df,
        populations={"initial_population": "IP 1"},
        parameters={"Measurement Period": ("2026-01-01", "2026-12-31")},
        measure_url=pop_map.measure_canonical,
        pop_map=pop_map,
    )
    report = ev.to_measure_report(res, report_type="individual")
    g1_exts = report["group"][0]["population"][0].get("extension", [])
    g2_exts = report["group"][1]["population"][0].get("extension", [])
    assert len(g1_exts) == 1
    assert g1_exts[0]["url"] == "http://hl7.org/fhir/StructureDefinition/cqf-supportingEvidence"
    g1_val = [e for e in g1_exts[0]["extension"] if e["url"] == "value"][0]
    assert g1_val["valueReference"] == {"reference": "Encounter/enc-1"}

    assert len(g2_exts) == 1
    g2_val = [e for e in g2_exts[0]["extension"] if e["url"] == "value"][0]
    field_by_url = {f["url"]: f for f in g2_val["extension"]}
    assert field_by_url["a"] == {"url": "a", "valueInteger": 1}
    assert "valueString" not in field_by_url["b"]
    dar = [e for e in field_by_url["b"]["extension"] if e["url"].endswith("data-absent-reason")][0]
    assert dar["valueCode"] == "unknown"


# ---------------------------------------------------------------------------
# QA-D09-006 (MEDIUM): measure_population_exclusion effective-mask gating
# ---------------------------------------------------------------------------


def test_measure_population_exclusion_effective_mask_gating_qa_d09_006() -> None:
    """Raw measure_population_exclusion=True outside IP or measure_population must be pruned."""
    ev = MeasureEvaluator(conn=None)
    pop_map = PopulationMap(
        measure_id="m-cv",
        cql_library_ref="lib",
        groups=[
            GroupMap(
                group_id="g1",
                population_basis="boolean",
                populations=[
                    PopulationEntry("initial-population", "g1", "IP", AuditPersona.INCLUSION),
                    PopulationEntry("measure-population", "g1", "MP", AuditPersona.INCLUSION),
                    PopulationEntry(
                        "measure-population-exclusion", "g1", "MPX", AuditPersona.EXCLUSION
                    ),
                ],
            )
        ],
    )
    df = pd.DataFrame({
        "patient_id": ["p-in", "p-no-ip", "p-no-mp"],
        "initial_population": [
            {"result": True, "evidence": []},
            {"result": False, "evidence": []},
            {"result": True, "evidence": []},
        ],
        "measure_population": [
            {"result": True, "evidence": []},
            {"result": True, "evidence": []},
            {"result": False, "evidence": []},
        ],
        "measure_population_exclusion": [
            {"result": True, "evidence": [{"target": "Condition/c-in"}]},
            {"result": True, "evidence": [{"target": "Condition/c-no-ip"}]},
            {"result": True, "evidence": [{"target": "Condition/c-no-mp"}]},
        ],
    })
    pruned = ev._prune_population_evidence(df, pop_map)
    assert pruned.loc[0, "measure_population_exclusion"]["effective_result"] is True
    assert len(pruned.loc[0, "measure_population_exclusion"]["evidence"]) == 1
    assert pruned.loc[1, "measure_population_exclusion"]["effective_result"] is False
    assert pruned.loc[1, "measure_population_exclusion"]["evidence"] == []
    assert pruned.loc[2, "measure_population_exclusion"]["effective_result"] is False
    assert pruned.loc[2, "measure_population_exclusion"]["evidence"] == []


# ---------------------------------------------------------------------------
# QA-D03-003 / REV-009 (HIGH): Desktop parity & twin invariants
# ---------------------------------------------------------------------------


def test_converts_to_decimal_ratio_and_comparable_desktop_parity_qa_d03_003() -> None:
    """Restored Python shadows preserve ConvertsToX == (ToX IS NOT NULL) and Comparable parity."""
    con = fhir4ds.create_connection()
    try:
        status = fhir4ds.register(con)
        assert status["cql_cpp"] is True

        # ConvertsToDecimal twin invariant
        assert con.execute("SELECT ConvertsToDecimal(CAST(1e30 AS DOUBLE))").fetchone() == (False,)
        assert con.execute("SELECT ToDecimal(CAST(1e30 AS DOUBLE))").fetchone() == (None,)
        assert con.execute("SELECT ConvertsToDecimal(CAST('NaN' AS DOUBLE))").fetchone() == (False,)
        assert con.execute(
            "SELECT ConvertsToDecimal('0000000000000000000000000000001')"
        ).fetchone() == (True,)

        # ConvertsToRatio twin invariant on invalid JSON unit & >8 fractional digits
        bad_unit = json.dumps({
            "numerator": {"value": 1.0, "unit": "bogus_unit"},
            "denominator": {"value": 2.0, "unit": "mg"},
        })
        too_precise = json.dumps({
            "numerator": {"value": 1.123456789, "unit": "mg"},
            "denominator": {"value": 2.0, "unit": "mg"},
        })
        assert con.execute("SELECT ConvertsToRatio(?)", [bad_unit]).fetchone() == (False,)
        assert con.execute("SELECT ToRatio(?)", [bad_unit]).fetchone() == (None,)
        assert con.execute("SELECT ConvertsToRatio(?)", [too_precise]).fetchone() == (False,)

        # Comparable compound & reciprocal units match CanConvertQuantity
        q_mg_dl = json.dumps({"value": 1.0, "unit": "mg/dL"})
        q_g_l = json.dumps({"value": 1.0, "unit": "g/L"})
        q_inv_ul = json.dumps({"value": 1.0, "unit": "1/uL"})
        q_inv_l = json.dumps({"value": 1.0, "unit": "1/L"})
        q_kg = json.dumps({"value": 1.0, "unit": "kg"})
        q_dag = json.dumps({"value": 1.0, "unit": "dag"})
        assert con.execute("SELECT Comparable(?, ?)", [q_mg_dl, q_g_l]).fetchone() == (True,)
        assert con.execute("SELECT Comparable(?, ?)", [q_inv_ul, q_inv_l]).fetchone() == (True,)
        assert con.execute("SELECT Comparable(?, ?)", [q_kg, q_dag]).fetchone() == (True,)
    finally:
        con.close()


# ---------------------------------------------------------------------------
# QA-D10-001 & QA-D10-002: register() return value & idempotent zero warnings
# ---------------------------------------------------------------------------


def test_cql_register_idempotent_no_not_implemented_warnings_qa_d10_002(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Repeated cql.duckdb.register() returns engine dict with 0 WARNINGs."""
    con = fhir4ds.create_connection()
    try:
        r1 = fhir4ds.register(con)
        assert r1 == {"fhirpath_cpp": True, "cql_cpp": True}
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            r2 = cql_extension.register(con)
            r3 = cql_extension.register_cql(con)
        assert r2 == {"fhirpath_cpp": True, "cql_cpp": True}
        assert r3 == {"fhirpath_cpp": True, "cql_cpp": True}
        warnings = [
            rec.getMessage()
            for rec in caplog.records
            if rec.levelno >= logging.WARNING
            and rec.name.startswith(("fhir4ds", "duckdb_cql", "duckdb_fhirpath"))
        ]
        assert warnings == [], f"Unexpected warnings on repeat register: {warnings}"
    finally:
        con.close()


# ---------------------------------------------------------------------------
# QA-D10-003: cql_equivalent_in_valueset fallback & valueset_cache wiring
# ---------------------------------------------------------------------------


def test_cql_equivalent_in_valueset_fallback_and_valueset_cache_qa_d10_003(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forced Python fallback provides cql_equivalent_in_valueset and honors valueset_cache."""
    obs = json.dumps({
        "resourceType": "Observation",
        "id": "o1",
        "code": {"coding": [{"system": "http://loinc.org", "code": "8867-4"}]},
    })
    vs_url = "http://example.org/ValueSet/hr"

    # 1. Forced Python fallback without valueset_cache -> NULL (no CatalogException)
    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con_fb = duckdb.connect()
    try:
        res = fhir4ds.register(con_fb)
        assert res == {"fhirpath_cpp": False, "cql_cpp": False}
        assert con_fb.execute(
            "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [obs, vs_url]
        ).fetchone() == (None,)

        # Switch cache -> True for matching code (case-insensitive equivalence)
        fhir4ds.register(con_fb, valueset_cache={vs_url: {("http://loinc.org", "8867-4")}})
        assert con_fb.execute(
            "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [obs, vs_url]
        ).fetchone() == (True,)
    finally:
        con_fb.close()
    monkeypatch.undo()

    # 2. Native C++ with valueset_cache -> honors cache updates
    con_nat = fhir4ds.create_connection()
    try:
        fhir4ds.register(con_nat, valueset_cache={vs_url: {("http://loinc.org", "8867-4")}})
        assert con_nat.execute(
            "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [obs, vs_url]
        ).fetchone() == (True,)
        fhir4ds.register(con_nat, valueset_cache={vs_url: {("http://loinc.org", "other")}})
        assert con_nat.execute(
            "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [obs, vs_url]
        ).fetchone() == (False,)
        # valueset_cache=None preserves previously attached cache
        fhir4ds.register(con_nat)
        assert con_nat.execute(
            "SELECT cql_equivalent_in_valueset(?, 'code', ?)", [obs, vs_url]
        ).fetchone() == (False,)
    finally:
        con_nat.close()


# ---------------------------------------------------------------------------
# QA-D10-004: FHIRPath unsupported DuckDB WARNING & REQUIRE_CPP on conflict
# ---------------------------------------------------------------------------


def test_fhirpath_unsupported_version_logs_warning_and_conflict_honors_require_cpp_qa_d10_004(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Unsupported DuckDB warns at WARNING; pre-existing function conflict honors FHIR4DS_REQUIRE_CPP=1."""
    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    # FHIR4-151: an unsupported release is an explicit error unless overridden.
    monkeypatch.setenv("FHIR4DS_ALLOW_PYTHON_FALLBACK", "1")
    monkeypatch.setattr(duckdb, "__version__", "1.4.3")
    con = duckdb.connect()
    try:
        with caplog.at_level(logging.WARNING):
            loaded = fp_extension.register_fhirpath(con)
        assert loaded is False
        msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("1.4.3" in m and "FHIR4DS_ALLOW_PYTHON_FALLBACK" in m for m in msgs), msgs
    finally:
        con.close()
    monkeypatch.undo()

    # Pre-existing function conflict with FHIR4DS_REQUIRE_CPP=1 must raise RuntimeError
    con2 = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        def _fake_fp_text(a: str | None, b: str) -> str | None:
            return None

        con2.create_function("fhirpath_text", _fake_fp_text, null_handling="special")
        monkeypatch.setenv("FHIR4DS_REQUIRE_CPP", "1")
        with pytest.raises(RuntimeError, match="fhirpath_text"):
            fp_extension.register_fhirpath(con2)

        monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert fp_extension.register_fhirpath(con2) is False
        msgs = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("fhirpath_text" in m for m in msgs), msgs
    finally:
        con2.close()


# ---------------------------------------------------------------------------
# QA-D10-006: Pyodide / missing-duckdb import of fhir4ds & fhir4ds.cql
# ---------------------------------------------------------------------------


def test_import_fhir4ds_cql_without_duckdb_qa_d10_006() -> None:
    """Blocking duckdb still allows importing fhir4ds/fhir4ds.cql and translating CQL."""
    code = (
        "import sys\n"
        "sys.modules['duckdb'] = None\n"
        "import fhir4ds\n"
        "import fhir4ds.cql\n"
        "assert hasattr(fhir4ds.cql._duckdb_mod, 'DuckDBPyConnection')\n"
        "try:\n"
        "    fhir4ds.cql.register_udfs('fake')\n"
        "    raise AssertionError('register_udfs should have raised ImportError')\n"
        "except ImportError:\n"
        "    pass\n"
        "res = fhir4ds.cql.translate_cql(\"library T version '1.0'\\ndefine X: 1 + 2\")\n"
        "assert 'X' in res\n"
        "print('PYODIDE_STUB_OK')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PYODIDE_STUB_OK" in proc.stdout


# ---------------------------------------------------------------------------
# QA-D11-005 & QA-D11-006: Parameter validation & register_udfs return bool
# ---------------------------------------------------------------------------


def test_evaluate_measure_parameter_validation_qa_d11_005(tmp_path: Path) -> None:
    """measure.evaluate_measure rejects parameters=[]; _validate_parameters accepts Decimal and rejects bool."""
    con = fhir4ds.create_connection()
    try:
        fhir4ds.register(con)
        loader = fhir4ds.FHIRDataLoader(con)
        loader.load_resource({"resourceType": "Patient", "id": "p1"})
        cql_path = tmp_path / "params.cql"
        cql_path.write_text(
            """library ParamCheck version '1.0.0'
using FHIR version '4.0.1'
parameter "IntParam" Integer default 1
parameter "DecParam" Decimal default 1.0
context Patient
define "Check": "DecParam" >= 2.5 and "IntParam" = 3
""",
            encoding="utf-8",
        )

        # Top-level fhir4ds.evaluate_measure must reject non-dict parameters=[]
        with pytest.raises(TypeError, match="parameters must be a dict"):
            fhir4ds.evaluate_measure(str(cql_path), con, parameters=[])  # type: ignore[arg-type]

        # Decimal parameter accepts decimal.Decimal
        df = fhir4ds.evaluate_measure(
            str(cql_path),
            con,
            parameters={"IntParam": 3, "DecParam": Decimal("2.5")},
        )
        assert bool(df.iloc[0]["Check"]) is True

        # Integer and Decimal parameters reject bool
        with pytest.raises(TypeError, match="IntParam"):
            fhir4ds.evaluate_measure(str(cql_path), con, parameters={"IntParam": True})
        with pytest.raises(TypeError, match="DecParam"):
            fhir4ds.evaluate_measure(str(cql_path), con, parameters={"DecParam": False})
    finally:
        con.close()


def test_register_udfs_returns_bool_on_repeat_calls_qa_d11_006(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fhir4ds.cql.register_udfs returns bool on both initial and repeat calls."""
    con = fhir4ds.create_connection()
    try:
        r1 = register_udfs(con)
        r2 = register_udfs(con)
        assert r1 is True
        assert r2 is True
    finally:
        con.close()

    monkeypatch.setattr(duckdb, "__version__", "0.0.0-forced-python-fallback")
    con_fb = duckdb.connect()
    try:
        f1 = register_udfs(con_fb)
        f2 = register_udfs(con_fb)
        assert f1 is False
        assert f2 is False
    finally:
        con_fb.close()


# ---------------------------------------------------------------------------
# QA-D08-011 (LOW): load_run_config wraps UnicodeDecodeError in DQMConfigError
# ---------------------------------------------------------------------------


def test_load_run_config_wraps_invalid_utf8_in_dqm_config_error_qa_d08_011(
    tmp_path: Path,
) -> None:
    bad_json = tmp_path / "bad_utf8.json"
    bad_json.write_bytes(b"\xff\xfe\x80\x81")
    with pytest.raises(DQMConfigError, match="Invalid UTF-8") as exc_info:
        load_run_config(bad_json)
    assert isinstance(exc_info.value.__cause__, UnicodeDecodeError)
