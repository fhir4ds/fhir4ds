"""The batched dedup audit writer, through whichever row writer the DuckDB has.

``record_dedup_audit_many`` is the only fhir4ds caller that names its columns
with a tuple. Its batch is large enough to take the native appender on DuckDB
2.x, where that tuple is not accepted as-is; no other test wrote a batch
through it (AMUX-50 code review, REV-009).
"""

from __future__ import annotations

import duckdb

from fhir4ds.dedup.audit import (
    audit_params,
    load_dedup_audit,
    record_dedup_audit,
    record_dedup_audit_many,
)

#: ``audit_params`` argument order, as tuples so each row can feed both writers.
_DECISIONS = [
    (
        "run-1",
        f"dedup-{i:03d}",
        "exact",
        2 + i % 3,
        f"Patient/surv-{i}",
        "rule",
        ["sig", 3, f"surv-{i}"],
        {"fields": ["birthDate"], "member_count": 2 + i % 3},
    )
    for i in range(25)
]
_ROWS = [audit_params(*decision) for decision in _DECISIONS]


def _digest(con: duckdb.DuckDBPyConnection) -> str:
    return con.execute(
        "SELECT count(*) || ':' || "
        "md5(coalesce(string_agg(t::VARCHAR, chr(10) ORDER BY t::VARCHAR), ''))"
        " FROM dedup_audit t"
    ).fetchone()[0]


def test_a_batch_reaches_the_table_whole_and_in_order() -> None:
    con = duckdb.connect()
    try:
        record_dedup_audit_many(con, _ROWS)
        assert [row["dedup_id"] for row in load_dedup_audit(con, "run-1")] == [
            f"dedup-{i:03d}" for i in range(25)
        ]
    finally:
        con.close()


def test_a_batch_equals_the_same_rows_written_one_at_a_time() -> None:
    """The batch writer (appender on DuckDB 2.x) and the single-row writer
    (prepared statement) leave the same table behind."""
    batched = duckdb.connect()
    single = duckdb.connect()
    try:
        record_dedup_audit_many(batched, _ROWS)
        for decision in _DECISIONS:
            record_dedup_audit(single, *decision)
        assert _digest(single).startswith("25:")
        assert _digest(batched) == _digest(single)
    finally:
        batched.close()
        single.close()
