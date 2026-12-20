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
