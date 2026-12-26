"""Fixtures of the missing-field candidate tests (FHIR4-191): a small authored
workload, a snapshot file and the bindings ``fhir4ds workload candidates``
uses. Everything is hand-authored; no expectation is read from an engine."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

from fhir4ds.sources.base import quote_identifier as quote_sql_identifier
from fhir4ds.sources.base import quote_sql_literal
from fhir4ds.workload import extract_workload
from fhir4ds.workload.candidates import build_candidates
from fhir4ds.workload.replay import load_terminology

POPULATIONS = {"Initial Population": "Initial Population", "Numerator": "Numerator"}
#: RT-C's smoke workload, verbatim (``rt_c/workload.py::SMOKE_CQL``)
SMOKE_CQL = """library RTCSmoke version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Initial Population": Patient.active = true
define "Denominator": "Initial Population"
define "Numerator": exists ([Observation] O where O.status = 'final')
"""
POPULATIONS_SMOKE = {
    "initial_population": "Initial Population", "denominator": "Denominator", "numerator": "Numerator",
}


def library(numerator: str, *, declarations: str = "") -> str:
    return (
        "library S version '1.0.0'\nusing FHIR version '4.0.1'\n" + declarations
        + "context Patient\n"
        'define "Initial Population": Patient.active = true\n'
        f'define "Numerator": {numerator}\n'
    )


def contract(cql: str = SMOKE_CQL, populations=POPULATIONS):
    return extract_workload(cql, None, workload_id="S", workload_version="1.0.0", populations=populations)


def observation(rid: str, patient: str = "p1", **fields) -> tuple[str, str, dict, str]:
    return (rid, "Observation", {"resourceType": "Observation", "id": rid,
                                 "subject": {"reference": f"Patient/{patient}"}} | fields, patient)


def encounter(rid: str, patient: str = "p1", **fields) -> tuple[str, str, dict, str]:
    return (rid, "Encounter", {"resourceType": "Encounter", "id": rid,
                               "subject": {"reference": f"Patient/{patient}"}} | fields, patient)


def patient(rid: str) -> tuple[str, str, dict, str]:
    return (rid, "Patient", {"resourceType": "Patient", "id": rid, "active": True}, rid)


def snapshot(path: Path, rows: list[tuple[str, str, dict, str]], valuesets: list[tuple] = ()) -> Path:
    """``(id, resourceType, resource, patient_id)`` rows and ``valueset_codes``
    rows ``(valueset_url, system, code, display)``, in the order given."""
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
        db.executemany("INSERT INTO resources VALUES (?, ?, ?, ?)",
                       [(rid, kind, json.dumps(resource), pat) for rid, kind, resource, pat in rows])
        db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
        if valuesets:
            db.executemany("INSERT INTO valueset_codes VALUES (?, ?, ?, ?)", valuesets)
    return path


def candidates(db: Path, cql: str = SMOKE_CQL, populations=POPULATIONS, *, baseline=None,
              value_set_paths=()):
    """What ``fhir4ds workload candidates`` computes: an UNREGISTERED connection,
    the snapshot attached read-only, the same terminology rule."""
    import fhir4ds.workload as workload
    from fhir4ds.workload.identity import file_snapshot_identity

    with duckdb.connect(config={"allow_unsigned_extensions": "true"}) as connection:
        connection.execute(
            f"ATTACH {quote_sql_literal(str(db.resolve(strict=True)))} AS workload_snapshot (READ_ONLY)")
        table = quote_sql_identifier("resources")
        connection.execute(f"CREATE VIEW {table} AS SELECT * FROM workload_snapshot.main.{table}")
        loaded = load_terminology(
            connection, snapshot_valueset_table="workload_snapshot.main.valueset_codes",
            valueset_table=workload.assess.DEFAULT_VALUESET_TABLE, value_set_paths=value_set_paths,
        )
        return build_candidates(
            contract(cql, populations), connection, snapshot_identity=file_snapshot_identity(db),
            loaded_valuesets=loaded, baseline=baseline,
        )
