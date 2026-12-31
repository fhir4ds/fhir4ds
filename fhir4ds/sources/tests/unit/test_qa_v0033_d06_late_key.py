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
