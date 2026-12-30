"""Provider + preflight tests: source pluggability, injection, diagnostics."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.claims.mapping import mapping_from_dict
from fhir4ds.claims.preflight import PreflightError, run_preflight
from fhir4ds.claims.sources import (
    DuckDBProvider,
    FileProvider,
    PostgresProvider,
    ProviderError,
    fetch_tables,
    provider_from_spec,
)

from .fixtures import TABLES, mapping_dict, write_csvs


def _duckdb_provider_with_tables(con):
    for table, rows in TABLES.items():
        columns = sorted({k for row in rows for k in row})
        con.execute(
            f"CREATE TABLE {table} AS SELECT * FROM (VALUES "
            + ", ".join(
                "("
                + ", ".join(
                    "NULL" if row.get(c) is None else f"'{str(row.get(c))}'"
                    for c in columns
                )
                + ")"
                for row in rows
            )
            + f") AS t({', '.join(columns)})"
        )
    return DuckDBProvider({t: t for t in TABLES})


def test_csv_parquet_duckdb_yield_identical_resources(tmp_path):
    import json

    from fhir4ds.claims.convert import convert_tables

    csv_paths = write_csvs(tmp_path / "csv")
    parquet_dir = tmp_path / "parquet"
    parquet_dir.mkdir()

    csv_mapping = mapping_from_dict(
        mapping_dict({"type": "csv", "tables": csv_paths})
    )
    pq_map = {t: str(parquet_dir / f"{t}.parquet") for t in TABLES}
    parquet_mapping = mapping_from_dict(
        mapping_dict({"type": "parquet", "tables": pq_map})
    )
    duckdb_mapping = mapping_from_dict(
        mapping_dict({"type": "duckdb", "tables": {t: t for t in TABLES}})
    )

    con = duckdb.connect()
    _duckdb_provider_with_tables(con)
    for table in TABLES:
        con.execute(
            f"COPY {table} TO '{parquet_dir / (table + '.parquet')}' (FORMAT parquet)"
        )

    csv_rows = fetch_tables(con, provider_from_spec(csv_mapping.source), csv_mapping)
    pq_rows = fetch_tables(con, provider_from_spec(parquet_mapping.source), parquet_mapping)
    db_rows = fetch_tables(con, provider_from_spec(duckdb_mapping.source), duckdb_mapping)

    def key(rows):
        return json.dumps(rows, sort_keys=True, default=str)

    assert key(csv_rows) == key(pq_rows) == key(db_rows)

    results = [
        convert_tables(rows, mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}})))
        for rows in (csv_rows, pq_rows, db_rows)
    ]
    serialized = [
        [json.dumps(r, sort_keys=True) for r in res.resources] for res in results
    ]
    assert serialized[0] == serialized[1] == serialized[2]


def test_duckdb_provider_rejects_injection_in_names():
    provider = DuckDBProvider({"beneficiary": 'beneficiary" --'})
    with pytest.raises(ProviderError, match="invalid qualified"):
        provider.relation_sql("beneficiary")


def test_postgres_provider_rejects_injection_in_names():
    provider = PostgresProvider("dbname=x", {"beneficiary": "b; DROP TABLE x"})
    with pytest.raises(ProviderError, match="invalid Postgres table name"):
        provider.relation_sql("beneficiary")
    with pytest.raises(ProviderError, match="invalid Postgres schema"):
        PostgresProvider("dbname=x", {"beneficiary": "b"}, schema="s; --")


def test_postgres_attachment_conflict_detected():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS fhir4ds_claims_pg")
    provider = PostgresProvider("dbname=other", {"beneficiary": "b"})
    with pytest.raises(ProviderError, match="already exists"):
        provider.attach(con)


def test_postgres_attachment_error_redacts_credentials():
    class FailingConnection:
        def execute(self, sql, parameters=None):
            if sql.startswith("SELECT"):
                return self
            raise duckdb.IOException("failed to attach: password=secret-sentinel")

        def fetchall(self):
            return []

    provider = PostgresProvider("dbname=test password=secret-sentinel", {"beneficiary": "b"})
    with pytest.raises(ProviderError, match="unable to attach Postgres claims source") as error:
        provider.attach(FailingConnection())
    assert "secret-sentinel" not in str(error.value)
    assert error.value.__suppress_context__


def test_unknown_provider_type_rejected():
    with pytest.raises(ProviderError, match="unknown source type"):
        provider_from_spec({"type": "snowflake", "tables": {"payer": "p"}})


def test_missing_csv_file_fails_fast(tmp_path):
    with pytest.raises(ProviderError, match="not found"):
        FileProvider("csv", {"payer": str(tmp_path / "nope.csv")})


def test_preflight_clean_feed_zero_findings(tmp_path):
    csv_paths = write_csvs(tmp_path / "csv")
    mapping = mapping_from_dict(mapping_dict({"type": "csv", "tables": csv_paths}))
    con = duckdb.connect()
    report = run_preflight(con, provider_from_spec(mapping.source), mapping)
    assert report.findings == []
    assert report.table_counts["medical_header"] == 3


def test_preflight_detects_grain_violation(tmp_path):
    csv_paths = write_csvs(tmp_path / "csv")
    con = duckdb.connect()
    for t in TABLES:
        con.execute(
            f"CREATE TABLE {t} AS SELECT * FROM read_csv_auto('{csv_paths[t]}')"
        )
    # Duplicate the first medical_line row: same (claim_id, line_number).
    con.execute("INSERT INTO medical_line SELECT * FROM medical_line LIMIT 1")
    mapping = mapping_from_dict(
        mapping_dict({"type": "duckdb", "tables": {t: t for t in TABLES}})
    )
    report = run_preflight(con, provider_from_spec(mapping.source), mapping)
    assert any(f.rule == "claims.grain-violation" for f in report.findings)


def test_preflight_missing_column_is_typed_error(tmp_path):
    csv_paths = write_csvs(tmp_path / "csv")
    data = mapping_dict({"type": "csv", "tables": csv_paths})
    data["tables"]["payer"]["name"] = "NO_SUCH_COLUMN"
    mapping = mapping_from_dict(data)
    con = duckdb.connect()
    with pytest.raises(PreflightError, match="does not exist"):
        run_preflight(con, provider_from_spec(mapping.source), mapping)


def test_preflight_detects_unmapped_claim_type(tmp_path):
    csv_paths = write_csvs(tmp_path / "csv")
    data = mapping_dict({"type": "csv", "tables": csv_paths})
    data["claim_type_codings"].pop("71")
    data["claim_type_bindings"].pop("71")
    mapping = mapping_from_dict(data)
    con = duckdb.connect()
    report = run_preflight(con, provider_from_spec(mapping.source), mapping)
    assert any(f.rule == "claims.claim-type-unmapped" for f in report.findings)


def _small_mapping(tables):
    return mapping_from_dict({
        "mapping_id": "preflight-regression",
        "source_system": "test",
        "tables": tables,
    })


def _header_bindings(**overrides):
    return {"claim_id": "cid", "beneficiary_id": "bid", "claim_type": {"literal": "professional"}, **overrides}


def test_preflight_accepts_literal_claim_type_and_reuses_loaded_snapshot():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT 'C1' AS cid, 'B1' AS bid")
    provider = DuckDBProvider({"medical_header": "h"})
    mapping = _small_mapping({"medical_header": _header_bindings()})
    rows = fetch_tables(con, provider, mapping)
    assert run_preflight(con, provider, mapping).ok
    con.execute("DROP TABLE h")
    # The same fetched rows are assessed even if the source changes.
    assert run_preflight(con, provider, mapping, rows_by_table=rows).ok


def test_preflight_and_fetch_reject_missing_mapped_table():
    con = duckdb.connect()
    con.execute("CREATE TABLE p AS SELECT 'P1' AS payer_id")
    mapping = _small_mapping({"medical_header": _header_bindings()})
    provider = DuckDBProvider({"payer": "p"})
    with pytest.raises(PreflightError, match="medical_header"):
        run_preflight(con, provider, mapping)
    with pytest.raises(PreflightError, match="medical_header"):
        fetch_tables(con, provider, mapping)


def test_preflight_checks_literal_and_normalized_required_fields():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT ' ' AS cid")
    mapping = _small_mapping({"medical_header": _header_bindings(beneficiary_id={"literal": None})})
    report = run_preflight(con, DuckDBProvider({"medical_header": "h"}), mapping)
    assert not report.ok
    assert {f.path for f in report.findings if f.rule == "claims.required-field-nulls"} == {
        "claim_id", "beneficiary_id"
    }


def test_preflight_checks_effective_normalized_version_grain():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT * FROM (VALUES ('C1', '1'), (' C1 ', '1 ')) t(cid, version)")
    mapping = _small_mapping({"medical_header": _header_bindings(
        beneficiary_id={"literal": "B1"}, claim_version="version"
    )})
    report = run_preflight(con, DuckDBProvider({"medical_header": "h"}), mapping)
    assert not report.ok
    assert any(f.rule == "claims.grain-violation" for f in report.findings)


def test_preflight_checks_all_literal_grain_keys():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT * FROM range(2)")
    mapping = _small_mapping({"medical_header": _header_bindings(
        claim_id={"literal": "C1"}, beneficiary_id={"literal": "B1"}
    )})
    report = run_preflight(con, DuckDBProvider({"medical_header": "h"}), mapping)
    assert not report.ok
    assert any(f.rule == "claims.grain-violation" for f in report.findings)


def test_preflight_requires_profile_binding_for_custom_type():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT 'C1' AS cid, 'B1' AS bid")
    mapping = mapping_from_dict({
        "mapping_id": "test", "source_system": "test",
        "tables": {"medical_header": _header_bindings(claim_type={"literal": "72"})},
        "claim_type_codings": {"72": {"system": "http://terminology.hl7.org/CodeSystem/claim-type", "code": "professional"}},
    })
    report = run_preflight(con, DuckDBProvider({"medical_header": "h"}), mapping)
    assert not report.ok
    assert any(f.rule == "claims.claim-type-unmapped" for f in report.findings)


def test_preflight_rejects_ambiguous_children_and_flags_orphan_versions():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT * FROM (VALUES ('C1', '1'), ('C1', '2')) t(cid, version)")
    con.execute("CREATE TABLE l AS SELECT * FROM (VALUES ('C1', NULL), ('C1', '3')) t(cid, version)")
    mapping = _small_mapping({
        "medical_header": _header_bindings(beneficiary_id={"literal": "B1"}, claim_version="version"),
        "medical_line": {"claim_id": "cid", "claim_version": "version", "line_number": {"literal": 1}, "code": {"literal": "99213"}},
        "diagnosis": {"claim_id": "cid", "claim_version": "version", "sequence": {"literal": 1}, "code": {"literal": "E119"}},
    })
    report = run_preflight(con, DuckDBProvider({"medical_header": "h", "medical_line": "l", "diagnosis": "l"}), mapping)
    assert not report.ok
    rules = {(f.resource_ref, f.rule) for f in report.findings}
    assert ("medical_line", "claims.ambiguous-child-version") in rules
    assert ("diagnosis", "claims.ambiguous-child-version") in rules
    assert ("medical_line", "claims.orphan-lines") in rules
    assert ("diagnosis", "claims.orphan-children") in rules


def test_preflight_medical_children_cannot_join_pharmacy_claims():
    con = duckdb.connect()
    con.execute("CREATE TABLE p AS SELECT 'C1' AS cid, 'B1' AS bid")
    mapping = _small_mapping({
        "pharmacy_claim": {"claim_id": "cid", "beneficiary_id": "bid", "ndc": {"literal": "00020821001"}},
        "medical_line": {"claim_id": "cid", "line_number": {"literal": 1}, "code": {"literal": "99213"}},
    })
    report = run_preflight(con, DuckDBProvider({"pharmacy_claim": "p", "medical_line": "p"}), mapping)
    assert any(f.rule == "claims.orphan-lines" for f in report.findings)


def test_csv_reader_preserves_code_spelling(tmp_path):
    path = tmp_path / "header.csv"
    path.write_text("cid,bid\n1E3,TRUE\n2E3,FALSE\n", encoding="utf-8")
    mapping = _small_mapping({"medical_header": _header_bindings()})
    rows = fetch_tables(duckdb.connect(), FileProvider("csv", {"medical_header": str(path)}), mapping)
    assert [(r["claim_id"], r["beneficiary_id"]) for r in rows["medical_header"]] == [
        ("1E3", "TRUE"), ("2E3", "FALSE")
    ]


def test_preflight_rejects_duplicate_canonical_versions():
    con = duckdb.connect()
    con.execute("CREATE TABLE h AS SELECT * FROM (VALUES ('C1', '01'), ('C1', '1')) t(cid, version)")
    mapping = _small_mapping({"medical_header": _header_bindings(
        beneficiary_id={"literal": "B1"}, claim_version="version"
    )})
    report = run_preflight(con, DuckDBProvider({"medical_header": "h"}), mapping)
    assert not report.ok
    assert any(f.rule == "claims.grain-violation" for f in report.findings)
