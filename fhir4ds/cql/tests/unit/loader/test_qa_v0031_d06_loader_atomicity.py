"""v0.0.31 Domain 6 loader findings: atomic replace, Bundle.type on every mode,
null list members, ``load_directory`` inputs, one reference grammar."""

import json
import logging
import sys

import duckdb
import pytest

from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.sources.filesystem import FileSystemSource


def _patient(identifier: str, gender: str = "male") -> dict:
    return {"resourceType": "Patient", "id": identifier, "gender": gender}


def _caller_owned_table() -> tuple[duckdb.DuckDBPyConnection, FHIRDataLoader]:
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE resources (id VARCHAR NOT NULL, resourceType VARCHAR, "
        "resource JSON, patient_ref VARCHAR)"
    )
    return con, FHIRDataLoader(con, create_table=False)


class TestStrictBatchKeepsThePreviousVersion:
    """QA-D06-001: a failed strict batch must not delete what it was replacing."""

    @pytest.mark.parametrize("bulk_path", [True, False], ids=["arrow", "executemany"])
    def test_an_insert_failure_restores_the_deleted_version(self, bulk_path, monkeypatch):
        if not bulk_path:
            # Force the executemany fallback: ``import pyarrow`` raises ImportError.
            monkeypatch.setitem(sys.modules, "pyarrow", None)
        con, loader = _caller_owned_table()
        loader.load_resource(_patient("p1", "old"))
        batch = [_patient("p1", "new"), {"resourceType": "Observation"}]
        with pytest.raises(duckdb.ConstraintException):
            loader.load_resources(batch)
        assert con.execute("SELECT id, resource->>'$.gender' FROM resources").fetchall() == [
            ("p1", "old")
        ]
        # The connection is usable and not left inside a transaction.
        loader.load_resource(_patient("p1", "new"))
        assert con.execute(
            "SELECT resource->>'$.gender' FROM resources"
        ).fetchall() == [("new",)]

    def test_a_failing_rollback_does_not_mask_the_original_error(self, monkeypatch, caplog):
        """CR2-C-006: a dead connection makes ROLLBACK raise too; the caller
        still sees the error that failed the write, and the rollback failure
        is logged."""
        con, loader = _caller_owned_table()

        class DeadOnRollback:
            def __getattr__(self, name):
                return getattr(con, name)

            def execute(self, sql, *args, **kwargs):
                if sql.strip().upper() == "ROLLBACK":
                    raise duckdb.ConnectionException("Connection already closed!")
                return con.execute(sql, *args, **kwargs)

        loader.con = DeadOnRollback()

        def failing_write(self, seen, final_rows):
            raise duckdb.ConstraintException("NOT NULL constraint failed: resources.id")

        monkeypatch.setattr(FHIRDataLoader, "_replace_rows", failing_write)
        with caplog.at_level(logging.WARNING, logger="fhir4ds.cql.loader.fhir_loader"):
            with pytest.raises(duckdb.ConstraintException, match="NOT NULL constraint"):
                loader.load_resources([_patient("p2")])
        assert "rollback" in caplog.text.lower()
        assert "Connection already closed" in caplog.text

    def test_a_caller_transaction_stays_the_callers(self):
        con, loader = _caller_owned_table()
        loader.load_resource(_patient("p1", "old"))
        con.execute("BEGIN TRANSACTION")
        loader.load_resource(_patient("p1", "new"))
        assert con.execute(
            "SELECT count(*) FROM resources WHERE resource->>'$.gender' = 'new'"
        ).fetchone() == (1,)
        with pytest.raises(duckdb.ConstraintException):
            loader.load_resources([_patient("p2"), {"resourceType": "Observation"}])
        # DuckDB aborts the whole open transaction on a failed statement; the
        # caller owns it, so the caller is the one who rolls back.
        con.execute("ROLLBACK")
        assert con.execute(
            "SELECT id, resource->>'$.gender' FROM resources"
        ).fetchall() == [("p1", "old")]


def _bad_type_bundle() -> dict:
    return {
        "resourceType": "Bundle",
        "type": "bogus-type",
        "entry": [{"resource": _patient("p9")}],
    }


class TestBundleTypeIsCheckedOnEveryIngestionMode:
    """QA-D06-003: ``load_bundle`` refuses an unknown Bundle.type; the other
    modes used to store the document as one Bundle row whose entries never load."""

    def test_load_resources_names_the_index(self):
        _, loader = _caller_owned_table()
        with pytest.raises(ValueError, match=r"resources\[1\].*bogus-type"):
            loader.load_resources([_patient("p1"), _bad_type_bundle()])
        assert loader.count() == 0

    def test_strict_ndjson_names_the_line(self, tmp_path):
        path = tmp_path / "b.ndjson"
        path.write_text(json.dumps(_bad_type_bundle()) + "\n")
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        with pytest.raises(ValueError, match=r"line 1.*bogus-type"):
            loader.load_ndjson(path)
        assert loader.count() == 0

    def test_non_strict_ndjson_warns_and_loads_nothing(self, tmp_path, caplog):
        path = tmp_path / "b.ndjson"
        path.write_text(json.dumps(_bad_type_bundle()) + "\n")
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        with caplog.at_level(logging.WARNING, logger="fhir4ds.loader"):
            assert loader.load_ndjson(path, strict=False) == 0
        assert loader.count() == 0
        assert "bogus-type" in caplog.text

    def test_a_well_typed_bundle_line_still_loads_as_a_bundle_row(self, tmp_path):
        path = tmp_path / "b.ndjson"
        path.write_text(json.dumps({"resourceType": "Bundle", "type": "searchset"}) + "\n")
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        assert loader.load_ndjson(path) == 1


class TestNullListMember:
    """QA-D06-004."""

    def test_a_null_member_is_named(self):
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        with pytest.raises(TypeError, match=r"Bundle.entry\[0\] is null"):
            loader.load_bundle(
                {"resourceType": "Bundle", "type": "collection",
                 "entry": [None, {"resource": _patient("p1")}]}
            )
        assert loader.count() == 0

    def test_a_null_entry_element_is_still_an_empty_bundle(self):
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        assert loader.load_bundle({"resourceType": "Bundle", "type": "collection", "entry": None}) == 0


class TestLoadDirectoryInputs:
    """QA-D06-005."""

    def test_jsonl_is_read_as_line_delimited(self, tmp_path):
        (tmp_path / "a.jsonl").write_text(
            json.dumps(_patient("p1")) + "\n" + json.dumps(_patient("p2")) + "\n"
        )
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        assert loader.load_directory(tmp_path, extensions=[".jsonl"]) == 2
        assert loader.count() == 2

    def test_extensions_without_a_dot_are_normalised(self, tmp_path):
        (tmp_path / "a.json").write_text(json.dumps(_patient("p1")))
        (tmp_path / "b.jsonl").write_text(json.dumps(_patient("p2")) + "\n")
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        assert loader.load_directory(tmp_path, extensions=["json"]) == 1
        assert loader.load_directory(tmp_path, extensions=["JSON", "Jsonl"]) == 2

    def test_an_unsupported_suffix_is_counted_in_the_log(self, tmp_path, caplog):
        (tmp_path / "a.json").write_text(json.dumps(_patient("p1")))
        (tmp_path / "b.jsonl").write_text(json.dumps(_patient("p2")) + "\n")
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        with caplog.at_level(logging.INFO, logger="fhir4ds.loader"):
            assert loader.load_directory(tmp_path) == 1
        assert "1 file(s)" in caplog.text and "of ['.jsonl']" in caplog.text

    def test_an_unreadable_selected_file_is_not_called_non_fhir(self, tmp_path, caplog):
        (tmp_path / "ok.json").write_text(json.dumps(_patient("ok1")))
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps(_patient("never")))
        bad.chmod(0o000)
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        try:
            with caplog.at_level(logging.WARNING, logger="fhir4ds.loader"):
                loaded = loader.load_directory(tmp_path)
        finally:
            bad.chmod(0o644)
        assert loaded == 1
        assert "Cannot read file" in caplog.text
        assert "Skipping non-FHIR file" not in caplog.text


class TestOneReferenceGrammar:
    """QA-D06-009: the id segment is the R4 id grammar in both modes."""

    @pytest.mark.parametrize(
        "reference",
        ["Patient/p1\nx", "Patient/p1\t", "Patient/p1 x", "Patient/p" + "9" * 65],
    )
    def test_both_modes_attribute_nobody(self, reference, tmp_path):
        condition = {"resourceType": "Condition", "id": "c1",
                     "subject": {"reference": reference}}
        con = duckdb.connect(":memory:")
        loader = FHIRDataLoader(con)
        loader.load_resource(condition)
        assert con.execute("SELECT patient_ref FROM resources").fetchall() == [(None,)]

        path = tmp_path / "raw.ndjson"
        path.write_text(json.dumps(condition) + "\n")
        con = duckdb.connect(":memory:")
        FileSystemSource(str(path), format="ndjson").register(con)
        assert con.execute("SELECT patient_ref FROM resources").fetchall() == [(None,)]

    def test_a_well_formed_id_still_attributes(self, tmp_path):
        condition = {"resourceType": "Condition", "id": "c1",
                     "subject": {"reference": "https://h/fhir/Patient/p-1.2/_history/4"}}
        con = duckdb.connect(":memory:")
        FHIRDataLoader(con).load_resource(condition)
        assert con.execute("SELECT patient_ref FROM resources").fetchall() == [("p-1.2",)]
        path = tmp_path / "raw.ndjson"
        path.write_text(json.dumps(condition) + "\n")
        con = duckdb.connect(":memory:")
        FileSystemSource(str(path), format="ndjson").register(con)
        assert con.execute("SELECT patient_ref FROM resources").fetchall() == [("p-1.2",)]
