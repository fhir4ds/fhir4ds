"""Second code review (v0.0.33), REV2C-006: persisted dedup state from a
release whose ``survivor_dedup_id`` hashed bare resource ids is never mixed
with the 0.0.33 ``(resourceType, id)`` ids in one ``dedup_linkage`` table."""

from __future__ import annotations

import hashlib
import json

import duckdb
import pytest

from fhir4ds.dedup import run_dedup
from fhir4ds.dedup.linkage import (
    LegacyLinkageError,
    count_legacy_linkage_rows,
    delete_linkage,
    upsert_dedup_linkage,
)
from fhir4ds.dedup.pipeline import DedupRecord
from fhir4ds.dedup.survivorship import survivor_dedup_id

SNOMED = "http://snomed.info/sct"


def cond(rid: str) -> dict:
    return {"resourceType": "Condition", "id": rid,
            "subject": {"reference": "Patient/p1"},
            "code": {"coding": [{"system": SNOMED, "code": "44054006"}]},
            "onsetDateTime": "2024-03-05T09:00:00Z"}


def legacy_dedup_id(cluster: list[DedupRecord]) -> str:
    """The formula of fhir4ds <= 0.0.32 (bare rids)."""
    rids = sorted(r.rid for r in cluster)
    return "dedup-" + hashlib.sha256(",".join(rids).encode("utf-8")).hexdigest()[:16]


def _rows(conn):
    return conn.execute(
        "SELECT dedup_id FROM dedup_linkage ORDER BY dedup_id").fetchall()


def test_a_table_written_by_the_old_scheme_is_refused_and_names_the_remedy():
    conn = duckdb.connect()
    run_dedup([cond("a"), cond("b")], "old-run", conn=conn)
    cluster = [DedupRecord.from_resource(cond("a")), DedupRecord.from_resource(cond("b"))]
    conn.execute("INSERT OR REPLACE INTO dedup_linkage VALUES (?, ?, ?, ?)",
                 [legacy_dedup_id(cluster), json.dumps({"resourceType": "Linkage"}),
                  "other", 2])
    assert count_legacy_linkage_rows(conn) == 1
    before = sorted(r[0] for r in _rows(conn))
    assert len(before) == 2  # this release's row + the legacy row
    with pytest.raises(LegacyLinkageError, match="0.0.32") as caught:
        run_dedup([cond("a"), cond("b"), cond("c")], "new-run", conn=conn)
    assert "delete_linkage" in str(caught.value)
    # Nothing was written next to the legacy row.
    assert sorted(r[0] for r in _rows(conn)) == before


def test_after_the_remedy_the_rerun_writes_only_new_ids():
    conn = duckdb.connect()
    run_dedup([cond("a"), cond("b")], "old-run", conn=conn)
    cluster = [DedupRecord.from_resource(cond("a")), DedupRecord.from_resource(cond("b"))]
    conn.execute("INSERT OR REPLACE INTO dedup_linkage VALUES (?, ?, ?, ?)",
                 [legacy_dedup_id(cluster), "{}", "other", 2])
    delete_linkage(conn)
    assert count_legacy_linkage_rows(conn) == 0
    result = run_dedup([cond("a"), cond("b"), cond("c")], "new-run", conn=conn)
    assert result.dedup_ids == [survivor_dedup_id([DedupRecord.from_resource(r) for r in
                                                   (cond("a"), cond("b"), cond("c"))])]
    assert [r[0] for r in _rows(conn)] == result.dedup_ids


def test_rows_written_by_this_release_are_not_legacy():
    conn = duckdb.connect()
    run_dedup([cond("a"), cond("b")], "run-1", conn=conn)
    assert count_legacy_linkage_rows(conn) == 0
    # Idempotent rerun still works on the same persisted table.
    again = run_dedup([cond("a"), cond("b")], "run-2", conn=conn)
    assert len(again.dedup_ids) == 1 and len(_rows(conn)) == 1


def test_the_single_row_writer_refuses_too():
    conn = duckdb.connect()
    run_dedup([cond("a"), cond("b")], "old-run", conn=conn)
    cluster = [DedupRecord.from_resource(cond("a")), DedupRecord.from_resource(cond("b"))]
    conn.execute("INSERT OR REPLACE INTO dedup_linkage VALUES (?, ?, ?, ?)",
                 [legacy_dedup_id(cluster), "{}", "other", 2])
    with pytest.raises(LegacyLinkageError):
        upsert_dedup_linkage(conn, cluster[0], cluster[1:])


def test_the_encounter_runner_refuses_too():
    from fhir4ds.dedup import run_encounter_dedup

    conn = duckdb.connect()
    cluster = [DedupRecord.from_resource(cond("a")), DedupRecord.from_resource(cond("b"))]
    conn.execute("CREATE TABLE dedup_linkage (dedup_id VARCHAR PRIMARY KEY, resource JSON, "
                 "category VARCHAR, member_count INTEGER)")
    conn.execute("INSERT INTO dedup_linkage VALUES (?, ?, ?, ?)",
                 [legacy_dedup_id(cluster), "{}", "other", 2])
    encounter = {"resourceType": "Encounter", "id": "e1", "status": "finished",
                 "subject": {"reference": "Patient/p1"},
                 "period": {"start": "2024-03-05T09:00:00Z", "end": "2024-03-05T10:00:00Z"}}
    with pytest.raises(LegacyLinkageError):
        run_encounter_dedup([encounter], "new-run", conn=conn)
