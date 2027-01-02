"""v0.0.33 Domain 6: a raw-FHIR key whose first occurrence lies past DuckDB's
20,480-row sniff sample must not fail a ``resources`` scan (QA-D06-002).

FHIR R4 json.html §2.6.2: a property may appear on any document; a view that
``register()`` accepted must answer every row.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import duckdb

from fhir4ds.sources.filesystem import FileSystemSource

_ROWS = 25_000
_LATE_FROM = 21_000  # past the 20,480-row default sample


def _write_late_key_file(directory: str, name: str = "late.ndjson") -> str:
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as handle:
        for index in range(_ROWS):
            resource = {"resourceType": "Patient", "id": f"p{index}", "gender": "male"}
            if index >= _LATE_FROM:
                resource["rareFlag"] = True
            handle.write(json.dumps(resource) + "\n")
    return path


def test_a_key_first_seen_past_the_sniff_sample_is_readable(tmp_path):
    path = _write_late_key_file(str(tmp_path))
    con = duckdb.connect(":memory:")
    FileSystemSource(path, format="ndjson").register(con)
    flagged, total = con.execute(
        "SELECT count(*) FILTER (WHERE json_extract_string(resource, '$.rareFlag') IS NOT NULL), "
        "count(*) FROM resources"
    ).fetchone()
    assert (flagged, total) == (_ROWS - _LATE_FROM, _ROWS)


def test_get_changed_patients_reads_a_file_with_a_late_key(tmp_path):
    path = _write_late_key_file(str(tmp_path))
    con = duckdb.connect(":memory:")
    source = FileSystemSource(path, format="ndjson")
    source.register(con)
    # Every file is newer than the watermark.
    changed = source.get_changed_patients(since=datetime.utcnow() - timedelta(hours=1))
    assert len(changed) == _ROWS


# REV2C-010: the whole-file sniff runs once, at register(); the view carries
# the frozen column spec, so a query never sniffs the file again.


def _view_sql(con) -> str:
    return con.execute(
        "SELECT sql FROM duckdb_views() WHERE view_name = 'resources'"
    ).fetchone()[0]


def test_the_view_carries_the_frozen_column_spec_and_never_the_sniff(tmp_path):
    path = _write_late_key_file(str(tmp_path))
    con = duckdb.connect(":memory:")
    source = FileSystemSource(path, format="ndjson")
    source.register(con)
    sql = _view_sql(con)
    assert "read_json_auto" not in sql and "sample_size" not in sql
    # DuckDB renders the named columns as ``name := 'TYPE'``.
    assert "read_json(" in sql and "rareFlag := 'BOOLEAN'" in sql
    assert source._json_columns is not None
    # A second register on the same connection reuses the detected spec.
    before = source._json_columns
    source.register(con)
    assert source._json_columns == before


def test_a_file_added_after_register_keeps_the_frozen_spec(tmp_path):
    directory = tmp_path / "data"
    directory.mkdir()
    _write_late_key_file(str(directory), "a.ndjson")
    con = duckdb.connect(":memory:")
    FileSystemSource(str(directory), format="ndjson").register(con)
    (directory / "b.ndjson").write_text(
        '{"resourceType": "Patient", "id": "late", "newerKey": true}\n', encoding="utf-8"
    )
    rows, new_keys = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE json_extract_string(resource, '$.newerKey') IS NOT NULL) "
        "FROM resources"
    ).fetchone()
    # The row is read under the frozen spec; a key unknown to the spec is not in the STRUCT.
    assert (rows, new_keys) == (_ROWS + 1, 0)


def test_unregister_drops_the_frozen_spec(tmp_path):
    path = _write_late_key_file(str(tmp_path))
    con = duckdb.connect(":memory:")
    source = FileSystemSource(path, format="ndjson")
    source.register(con)
    source.unregister(con)
    assert source._json_columns is None
