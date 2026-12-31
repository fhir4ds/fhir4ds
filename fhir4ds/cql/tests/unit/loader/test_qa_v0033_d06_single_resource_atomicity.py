"""v0.0.33 Domain 6 loader finding: the single-resource write is atomic.

QA-D06-001 (v0.0.33): ``load_resource`` (and ``load_file`` of one document)
ran DELETE then INSERT in autocommit, so a failed INSERT erased the previous
version; only the batch path had the v0.0.31 atomic-write fix.
"""

import json

import duckdb
import pytest

from fhir4ds.cql.loader import FHIRDataLoader


def _constrained_table() -> tuple[duckdb.DuckDBPyConnection, FHIRDataLoader]:
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE resources (id VARCHAR NOT NULL, resourceType VARCHAR, "
        "resource JSON, patient_ref VARCHAR, "
        "CHECK(length(resource::VARCHAR) < 120))"
    )
    return con, FHIRDataLoader(con, create_table=False)


def _patient(identifier: str, marker: str = "old") -> dict:
    return {"resourceType": "Patient", "id": identifier, "gender": marker}


def _too_big(identifier: str) -> dict:
    return {"resourceType": "Patient", "id": identifier, "name": [{"text": "x" * 300}]}


def _rows(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    return con.execute("SELECT id, resource->>'$.gender' FROM resources").fetchall()


class TestSingleResourceWriteIsAtomic:
    def test_a_failed_insert_keeps_the_previous_version(self):
        con, loader = _constrained_table()
        loader.load_resource(_patient("p1"))
        with pytest.raises(duckdb.ConstraintException):
            loader.load_resource(_too_big("p1"))
        assert _rows(con) == [("p1", "old")]
        # The connection is usable and not left inside a transaction.
        loader.load_resource(_patient("p1", "new"))
        assert _rows(con) == [("p1", "new")]

    def test_load_file_of_one_document_keeps_the_previous_version(self, tmp_path):
        con, loader = _constrained_table()
        loader.load_resource(_patient("p1"))
        path = tmp_path / "big.json"
        path.write_text(json.dumps(_too_big("p1")))
        with pytest.raises(duckdb.ConstraintException):
            loader.load_file(path)
        assert _rows(con) == [("p1", "old")]

    def test_a_caller_transaction_stays_the_callers(self):
        con, loader = _constrained_table()
        loader.load_resource(_patient("p1"))
        con.execute("BEGIN TRANSACTION")
        loader.load_resource(_patient("p1", "new"))
        assert _rows(con) == [("p1", "new")]
        with pytest.raises(duckdb.ConstraintException):
            loader.load_resource(_too_big("p2"))
        # DuckDB aborts the caller's open transaction on a failed statement;
        # the caller owns it, so the caller is the one who rolls back.
        con.execute("ROLLBACK")
        assert _rows(con) == [("p1", "old")]

    def test_an_id_less_resource_never_opens_a_delete(self):
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        loader.load_resource({"resourceType": "Patient", "gender": "female"})
        loader.load_resource({"resourceType": "Patient", "gender": "male"})
        assert loader.count() == 2
