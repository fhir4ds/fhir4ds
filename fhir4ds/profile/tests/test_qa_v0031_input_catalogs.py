"""v0.0.31: input tables are matched by their three-part name in every catalog
(REV-B-003)."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.profile import capture as capture_module
from fhir4ds.profile.schema import UNAVAILABLE


def _inputs(connection, sql, patient_ids=("p1",)):
    holder = capture_module._Capture.__new__(capture_module._Capture)
    holder.connection, holder.sql, holder.patient_ids = connection, sql, list(patient_ids)
    holder.doc, holder.reason = None, lambda *_: "not profiled"
    return capture_module._Capture._inputs(holder)


@pytest.fixture
def connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)"
    )
    con.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
    return con


def test_a_bare_table_is_matched_in_its_own_schema_only(connection) -> None:
    connection.execute("CREATE SCHEMA other")
    connection.execute(
        "CREATE TABLE other.resources(id VARCHAR)"  # no patient columns
    )
    scoped = {row.table: row for row in _inputs(connection, "SELECT * FROM resources").patient_scoped}
    assert scoped["resources"].rows.status != UNAVAILABLE
    assert scoped["resources"].rows.value == 1


def test_a_table_in_another_schema_without_patient_columns_says_so(connection) -> None:
    connection.execute("CREATE SCHEMA other")
    connection.execute("CREATE TABLE other.limits(id VARCHAR)")
    scoped = {row.table: row for row in _inputs(connection, "SELECT * FROM other.limits").patient_scoped}
    reason = scoped["other.limits"].rows.reason
    assert "no patient column: the table has no patient_ref, resourceType column" in reason


def test_a_table_in_an_attached_catalog_is_found_by_its_own_name(tmp_path) -> None:
    snapshot = tmp_path / "snapshot.duckdb"
    duckdb.connect(str(snapshot)).execute(
        "CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)"
    ).execute("INSERT INTO resources VALUES ('p1', 'Condition', '{}', 'c1')").close()
    con = duckdb.connect()
    con.execute(f"ATTACH '{snapshot}' AS snap (READ_ONLY)")
    con.execute("CREATE TABLE resources(id VARCHAR)")  # same bare name, no patient column
    scoped = {
        row.table: row
        for row in _inputs(con, "SELECT * FROM snap.main.resources").patient_scoped
    }
    row = scoped["snap.main.resources"]
    assert row.rows.status != UNAVAILABLE, row.rows.value
    assert row.rows.value == 1


def test_a_name_no_catalog_holds_is_reported_as_such(connection) -> None:
    scoped = {row.table: row for row in _inputs(connection, "SELECT * FROM ghost").patient_scoped}
    reason = scoped["ghost"].rows.reason
    assert "no catalog holds a table named memory.main.ghost" in reason


def test_a_bare_temporary_table_is_resolved_in_temp(connection) -> None:
    """ARCH-005 (v0.0.31): a bare temp table is in ``duckdb_columns()`` under
    database ``temp``, so its columns are read, not reported as unknown."""
    connection.execute(
        "CREATE TEMP TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)"
    )
    connection.execute("INSERT INTO resources VALUES ('p1', 'Claim', '{}', 'c1')")
    scoped = {
        row.table: row
        for row in _inputs(connection, "SELECT * FROM resources").patient_scoped
    }
    assert scoped["resources"].rows.status != UNAVAILABLE, scoped["resources"].rows.reason
    assert scoped["resources"].rows.value == 1


def test_the_unknown_name_reason_no_longer_blames_a_temp_table(connection) -> None:
    scoped = {row.table: row for row in _inputs(connection, "SELECT * FROM ghost").patient_scoped}
    reason = scoped["ghost"].rows.reason
    assert "memory.main.ghost in the current database or in temp" in reason
    assert "a temporary table" not in reason
