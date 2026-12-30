"""Acceptance-criteria gap tests (AMUX-314 follow-up, 2026-12-19).

Pins the plan's §10 criteria that the first implementation pass covered only
indirectly: (4) orphan-line preflight, (5) a ViewDefinition and a CQL measure
over the loaded output, (7) full code/date/amount reconciliation, (8) coding
source versions surviving into output codings.
"""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.cli.main import main

from .fixtures import mapping_dict, normalized, write_csvs


@pytest.fixture()
def loaded_db(tmp_path):
    csv_paths = write_csvs(tmp_path / "csv")
    data = mapping_dict({"type": "csv", "tables": csv_paths})
    mapping_file = tmp_path / "mapping.json"
    mapping_file.write_text(__import__("json").dumps(data), encoding="utf-8")
    out = tmp_path / "out"
    db = tmp_path / "loaded.db"
    code = main(
        [
            "claims",
            "convert",
            str(mapping_file),
            "--out",
            str(out),
            "--load",
            "--db",
            str(db),
        ]
    )
    assert code == 0
    return db, out


def test_preflight_detects_orphan_lines(tmp_path):

    from fhir4ds.claims.mapping import mapping_from_dict
    from fhir4ds.claims.preflight import run_preflight
    from fhir4ds.claims.sources import provider_from_spec

    csv_paths = write_csvs(tmp_path / "csv")
    con = duckdb.connect()
    for table in csv_paths:
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto('{csv_paths[table]}')")
    # A line referencing a claim that exists in no header table.
    con.execute(
        "INSERT INTO medical_line SELECT 'C999', * EXCLUDE (CLM_ID) FROM medical_line LIMIT 1"
    )
    mapping = mapping_from_dict(
        mapping_dict({"type": "duckdb", "tables": {t: t for t in csv_paths}})
    )
    report = run_preflight(con, provider_from_spec(mapping.source), mapping)
    orphans = [f for f in report.findings if f.rule == "claims.orphan-lines"]
    assert orphans and "C999" not in orphans[0].evidence  # evidence is a count
    assert "1 line row" in orphans[0].evidence or "1 row" in orphans[0].evidence


def test_viewdefinition_runs_over_loaded_claims(loaded_db):
    import fhir4ds

    db, _ = loaded_db
    con = fhir4ds.create_connection(database=str(db))
    try:
        view = {
            "resource": "ExplanationOfBenefit",
            "select": [
                {
                    "column": [
                        {"name": "eob_id", "path": "id", "type": "string"},
                        {"name": "status", "path": "status", "type": "string"},
                        {
                            "name": "patient_ref",
                            "path": "patient.reference",
                            "type": "string",
                        },
                    ]
                }
            ],
        }
        sql = fhir4ds.generate_view_sql(view, source_table="resources")
        rows = con.execute(sql).fetchall()
        assert len(rows) == 4
        statuses = {r[1] for r in rows}
        assert "active" in statuses and "cancelled" in statuses
        patient_ids = {
            r[0]
            for r in con.execute(
                "SELECT id FROM resources WHERE resourceType = 'Patient'"
            ).fetchall()
        }
        refs = {r[2] for r in rows}
        assert refs == {f"Patient/{p}" for p in patient_ids}
    finally:
        con.close()


def test_cql_measure_runs_over_loaded_claims(loaded_db, tmp_path):
    import fhir4ds

    db, _ = loaded_db
    cql = tmp_path / "claims_check.cql"
    cql.write_text(
        """library ClaimsCheck version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "EobCount": count([ExplanationOfBenefit])
define "HasClaims": "EobCount" > 0
""",
        encoding="utf-8",
    )
    con = fhir4ds.create_connection(database=str(db))
    try:
        df = fhir4ds.evaluate_measure(str(cql), con)
        results = df.to_dicts() if hasattr(df, "to_dicts") else df.to_dict("records")
        assert len(results) == 2  # B1 and B2
        with_claims = [r for r in results if r.get("HasClaims") in (True, "true", 1)]
        assert len(with_claims) == 2  # both patients carry claims
        counts = sorted(r["EobCount"] for r in results)
        assert counts == [1, 3]  # B2: C200; B1: C100 v1+v2+P300
    finally:
        con.close()


def test_reconciliation_codes_dates_amounts():
    from fhir4ds.claims.convert import convert_tables
    from fhir4ds.claims.mapping import mapping_from_dict

    rows = normalized()
    mapping = mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))
    result = convert_tables(rows, mapping)
    eobs = [e for e in result.resources if e["resourceType"] == "ExplanationOfBenefit"]
    assert len(eobs) == 4
    for eob in eobs:
        metadata = {part["url"]: part["valueString"] for part in eob["extension"][0]["extension"]}
        claim_id, version = metadata["claim-id"], metadata["claim-version"]
        source_table = metadata["claim-source-kind"]
        header = next(
            h
            for h in rows[source_table]
            if h["claim_id"] == claim_id and h["claim_version"] == version
        )
        if source_table == "medical_header":
            expected_lines = [
                line
                for line in rows["medical_line"]
                if line["claim_id"] == claim_id and line["claim_version"] == version
            ]
            expected_diags = [
                d
                for d in rows["diagnosis"]
                if d["claim_id"] == claim_id and d["claim_version"] == version
            ]
            assert [
                (
                    i["sequence"],
                    i["productOrService"]["coding"][0]["code"],
                    i["servicedDate"],
                    i["net"]["value"],
                )
                for i in eob.get("item", [])
            ] == [
                (line["line_number"], line["code"], line["service_date"], float(line["charged_amount"]))
                for line in expected_lines
            ]
            assert [
                (d["sequence"], d["diagnosisCodeableConcept"]["coding"][0]["code"])
                for d in eob.get("diagnosis", [])
            ] == [(d["sequence"], d["code"]) for d in expected_diags]
        else:
            assert eob["item"][0]["productOrService"]["coding"][0]["code"] == header["ndc"]
        assert eob["total"][0]["amount"]["value"] == float(header["total_submitted"])


def test_coding_source_versions_carried():
    from fhir4ds.claims.convert import convert_tables
    from fhir4ds.claims.mapping import mapping_from_dict

    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["code_systems"] = {
        "icd-10-cm": {
            "system": "http://hl7.org/fhir/sid/icd-10-cm",
            "version": "2026",
        }
    }
    mapping = mapping_from_dict(data)
    result = convert_tables(normalized(), mapping)
    eob = next(
        r
        for r in result.resources
        if r["resourceType"] == "ExplanationOfBenefit" and r.get("diagnosis")
    )
    coding = eob["diagnosis"][0]["diagnosisCodeableConcept"]["coding"][0]
    assert coding["system"] == "http://hl7.org/fhir/sid/icd-10-cm"
    assert coding["version"] == "2026"  # survives for the AMUX-315 batch contract
