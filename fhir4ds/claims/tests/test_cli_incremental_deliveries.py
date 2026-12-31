"""Regression fixtures for the claims CLI delivery boundary."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import duckdb

from fhir4ds.claims.convert import PROVENANCE_EXTENSION_URL
from fhir4ds.cli.main import main


def _delivery(root: Path, delivery_id: str, rows: list[str], *, source: str = "s") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    csv = root / "header.csv"
    # Every delivery carries a service period start: ``billablePeriod.start`` is 1..1 MS
    # in CARIN BB and a header without one is a HIGH finding (QA-D17-001), which is not
    # what these delivery-boundary tests are about.
    csv.write_text(
        "claim_id,beneficiary_id,claim_type,claim_version,cancel_flag,payer_id,total,from_date\n"
        + "\n".join(f"{row},2026-01-15" for row in rows)
        + "\n"
    )
    mapping = {
        "mapping_id": "mapping",
        "source_system": source,
        "delivery_id": delivery_id,
        "tables": {
            "medical_header": {
                "claim_id": "claim_id",
                "beneficiary_id": "beneficiary_id",
                "claim_type": "claim_type",
                "claim_version": "claim_version",
                "cancel_flag": "cancel_flag",
                "payer_id": "payer_id",
                "total_submitted": "total",
                "from_date": "from_date",
            }
        },
        "source": {"type": "csv", "tables": {"medical_header": str(csv)}},
    }
    path = root / "mapping.json"
    path.write_text(json.dumps(mapping))
    return path


def _convert(mapping: Path, out: Path, db: Path | None = None) -> int:
    args = ["claims", "convert", str(mapping), "--out", str(out)]
    if db is not None:
        args += ["--load", "--db", str(db)]
    return main(args)


def test_incremental_delivery_preserves_state_and_provenance(tmp_path):
    db = tmp_path / "claims.db"
    first = _delivery(
        tmp_path / "first",
        "first",
        [
            "C1,B1,professional,1,0,P,50",
            "C2,B2,professional,1,0,P,40",
        ],
    )
    second = _delivery(tmp_path / "second", "second", ["C1,B1,professional,2,1,P,60"])
    third = _delivery(tmp_path / "third", "third", ["C1,B1,professional,1,0,P,55"])
    other = _delivery(
        tmp_path / "other", "other", ["C1,B3,professional,1,0,P,90"], source="another"
    )
    for mapping in (first, second, third, other, third):
        assert _convert(mapping, tmp_path / mapping.parent.name / "out", db) == 0
    with duckdb.connect(str(db), read_only=True) as con:
        state = con.execute(
            "SELECT source_system, claim_id, version, status FROM claims_active_state ORDER BY 1,2"
        ).fetchall()
        assert state == [
            ("another", "C1", "1", "active"),
            ("s", "C1", "2", "cancelled"),
            ("s", "C2", "1", "active"),
        ]
        raw = con.execute(
            "SELECT resource FROM resources WHERE resourceType='ExplanationOfBenefit'"
        ).fetchall()
    assert len(raw) == 4
    eobs = [json.loads(row[0]) for row in raw]
    updated = [e for e in eobs if e.get("total", [{}])[0].get("amount", {}).get("value") == 55]
    assert len(updated) == 1
    associated = [
        {child["url"]: child.get("valueString") for child in ext["extension"]}
        for ext in updated[0]["extension"]
        if ext["url"] == PROVENANCE_EXTENSION_URL
    ]
    assert {entry["delivery-id"] for entry in associated} == {"first", "third"}
    assert len(associated) == 2


def test_reused_output_excludes_stale_files_and_is_private(tmp_path):
    first = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    second = _delivery(tmp_path / "second", "second", ["C2,B2,professional,1,0,,40"])
    out = tmp_path / "out"
    assert _convert(first, out) == 0
    assert (out / "Coverage.ndjson").exists()
    (out / "conversion_report.json").chmod(0o644)
    (out / "Patient.ndjson").chmod(0o644)
    db = tmp_path / "fresh.db"
    assert _convert(second, out, db) == 0
    assert not (out / "Coverage.ndjson").exists()
    assert not (out / "Organization.ndjson").exists()
    assert stat.S_IMODE(db.stat().st_mode) == 0o600
    for path in out.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM resources").fetchone()[0] == 2


def test_validation_false_verdict_aborts_conversion(tmp_path, monkeypatch):
    """A validation operation can complete successfully while its verdict is invalid."""
    import fhir4ds.operations
    from fhir4ds.operations.capabilities.validate import ValidateResourceResult

    mapping = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    out = tmp_path / "out"
    assert _convert(mapping, out) == 0
    original = {path.name: path.read_bytes() for path in out.iterdir()}
    monkeypatch.setattr(
        fhir4ds.operations,
        "validate_resource",
        lambda _r: ValidateResourceResult(ok=True, valid=False),
    )
    assert _convert(mapping, out) == 1
    assert {path.name: path.read_bytes() for path in out.iterdir()} == original
    assert _convert(mapping, tmp_path / "new-out") == 1
    assert not (tmp_path / "new-out").exists()


def test_legacy_state_rejects_reimport_without_mutation(tmp_path, capsys):
    db = tmp_path / "legacy.db"
    with duckdb.connect(str(db)) as con:
        con.execute(
            "CREATE TABLE claims_active_state (claim_id VARCHAR, version VARCHAR, status VARCHAR, resource_id VARCHAR)"
        )
        con.execute("INSERT INTO claims_active_state VALUES ('C1', '2', 'active', 'legacy')")
    mapping = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    assert _convert(mapping, tmp_path / "out", db) != 0
    assert "replay" in capsys.readouterr().err.lower()
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT * FROM claims_active_state").fetchall() == [
            ("C1", "2", "active", "legacy")
        ]
        assert (
            con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name='resources'"
            ).fetchone()[0]
            == 0
        )


def test_failed_load_rolls_back_all_types_and_state(tmp_path, monkeypatch):
    from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

    first = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    second = _delivery(tmp_path / "second", "second", ["C1,B2,professional,2,1,P2,60"])
    db = tmp_path / "claims.db"
    out = tmp_path / "out"
    assert _convert(first, out, db) == 0
    previous_output = {path.name: path.read_bytes() for path in out.iterdir()}
    with duckdb.connect(str(db), read_only=True) as con:
        previous_resources = con.execute("SELECT * FROM resources ORDER BY id").fetchall()
        previous_state = con.execute("SELECT * FROM claims_active_state").fetchall()
    original = FHIRDataLoader.load_ndjson

    def fail_late(self, path, **kwargs):
        if path.name == "ExplanationOfBenefit.ndjson":
            raise ValueError("injected late load failure")
        return original(self, path, **kwargs)

    monkeypatch.setattr(FHIRDataLoader, "load_ndjson", fail_late)
    assert _convert(second, out, db) != 0
    assert {path.name: path.read_bytes() for path in out.iterdir()} == previous_output
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT * FROM resources ORDER BY id").fetchall() == previous_resources
        assert con.execute("SELECT * FROM claims_active_state").fetchall() == previous_state


def test_claim_only_delivery_preserves_known_patient_details(tmp_path):
    first = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    beneficiary = first.parent / "beneficiary.csv"
    beneficiary.write_text("id,mbi,gender,dob\nB1,1S00E00AA14,F,1950-01-02\n")
    mapping = json.loads(first.read_text())
    mapping["source"]["tables"]["beneficiary"] = str(beneficiary)
    mapping["tables"]["beneficiary"] = {
        "beneficiary_id": "id",
        "mbi": "mbi",
        "gender": "gender",
        "birth_date": "dob",
    }
    first.write_text(json.dumps(mapping))
    second = _delivery(tmp_path / "second", "second", ["C2,B1,professional,1,0,P,40"])
    db = tmp_path / "claims.db"
    assert _convert(first, tmp_path / "out", db) == 0
    assert _convert(second, tmp_path / "out", db) == 0
    with duckdb.connect(str(db), read_only=True) as con:
        patient = json.loads(
            con.execute("SELECT resource FROM resources WHERE resourceType='Patient'").fetchone()[0]
        )
    assert patient["gender"] == "female"
    assert patient["birthDate"] == "1950-01-02"
    assert any(i.get("value") == "1S00E00AA14" for i in patient["identifier"])


def test_recover_state_from_current_ndjson_and_keep_unrelated_fhir(tmp_path):
    from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

    first = _delivery(tmp_path / "first", "first", ["C1,B1,professional,2,1,P,50"])
    out = tmp_path / "first-out"
    assert _convert(first, out) == 0
    db = tmp_path / "claims.db"
    with duckdb.connect(str(db)) as con:
        loader = FHIRDataLoader(con)
        for path in out.glob("*.ndjson"):
            loader.load_ndjson(path, strict=True)
        loader.load_resource({"resourceType": "ExplanationOfBenefit", "id": "unrelated-eob"})
    second = _delivery(tmp_path / "second", "second", ["C2,B2,professional,1,0,P,40"])
    assert _convert(second, tmp_path / "second-out", db) == 0
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute(
            "SELECT claim_id, version, status FROM claims_active_state ORDER BY 1"
        ).fetchall() == [
            ("C1", "2", "cancelled"),
            ("C2", "1", "active"),
        ]
        assert (
            con.execute("SELECT count(*) FROM resources WHERE id='unrelated-eob'").fetchone()[0]
            == 1
        )


def test_canonical_numeric_claim_version_across_deliveries(tmp_path):
    first = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    newer = _delivery(tmp_path / "newer", "newer", ["C1,B1,professional,2,1,P,70"])
    other = _delivery(tmp_path / "other", "other", ["C1,B1,professional,01,0,P,60"])
    db = tmp_path / "claims.db"
    assert _convert(first, tmp_path / "first-out", db) == 0
    assert _convert(newer, tmp_path / "newer-out", db) == 0
    assert _convert(other, tmp_path / "other-out", db) == 0
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT version, status FROM claims_active_state").fetchall() == [("2", "cancelled")]
        eobs = [json.loads(row[0]) for row in con.execute(
            "SELECT resource FROM resources WHERE resourceType='ExplanationOfBenefit'"
        ).fetchall()]
        assert len(eobs) == 2
        assert {eob["total"][0]["amount"]["value"] for eob in eobs} == {60.0, 70.0}


def test_mapping_option_and_no_preflight_keep_integrity_checks(tmp_path):
    mapping = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    assert main(["claims", "preflight", "--mapping", str(mapping)]) == 0
    assert (
        main(["claims", "convert", "--mapping", str(mapping), "--out", str(tmp_path / "out")]) == 0
    )
    duplicate = _delivery(
        tmp_path / "duplicate",
        "duplicate",
        ["C1,B1,professional,1,0,P,50", "C1,B1,professional,1,0,P,50"],
    )
    assert (
        main(
            ["claims", "convert", str(duplicate), "--out", str(tmp_path / "bad"), "--no-preflight"]
        )
        != 0
    )
    assert not (tmp_path / "bad").exists()


def test_preflight_opens_existing_duckdb_source(tmp_path, capsys):
    mapping_path = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    mapping = json.loads(mapping_path.read_text())
    db = tmp_path / "source.db"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE header AS SELECT * FROM read_csv_auto(?)", [mapping["source"]["tables"]["medical_header"]])
    mapping["source"] = {"type": "duckdb", "tables": {"medical_header": "header"}}
    mapping_path.write_text(json.dumps(mapping))
    assert main(["claims", "preflight", str(mapping_path), "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["table_counts"]["medical_header"] == 1


def test_existing_database_is_private_after_claims_load(tmp_path):
    mapping_path = _delivery(tmp_path / "first", "first", ["C1,B1,professional,1,0,P,50"])
    db = tmp_path / "existing.db"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE ordinary_data AS SELECT 1 AS value")
    db.chmod(0o644)
    assert _convert(mapping_path, tmp_path / "out", db) == 0
    assert stat.S_IMODE(db.stat().st_mode) == 0o600
    with duckdb.connect(str(db), read_only=True) as con:
        assert con.execute("SELECT value FROM ordinary_data").fetchall() == [(1,)]
