"""Two labels that differ only in case are ONE relation (QA-09-001).

DuckDB resolves identifiers case-insensitively, so ``CREATE OR REPLACE VIEW
"Pats"`` followed by ``... "pats"`` leaves one relation and both spellings read
it. Every guard compared labels EXACTLY — ``validate_sql_library``'s per-Library
``seen`` map, ``runner._iter_views``'s plan-wide ``seen`` map, and the composer's
``owner`` map — so a document with ``Pats`` (2 rows) and ``pats`` (0 rows) was
accepted and answered ``(0, 0)`` instead of ``(2, 0)``: silent wrong rows, with
``plan_sqlquery`` emitting two DDL statements for one relation.

``web/shared/compose/composeSqlRefs.ts`` already folded candidate labels
case-insensitively ("the way an unquoted SQL identifier resolves"); these tests
pin the Python side to the same rule.
"""

from __future__ import annotations

import base64

import pytest

from .. import (
    SQLQueryRunner,
    SQLQueryValidationError,
)
from ..parser import parse_library
from ..runner import plan_sqlquery
from .builders import sqlquery_dict


def _sqlview_dict(*, url: str, sql: str, related) -> dict:
    return {
        "resourceType": "Library",
        "id": url.split("/")[-1],
        "url": url,
        "meta": {"profile": [
            "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]},
        "status": "active",
        "type": {"coding": [{"code": "sql-view"}]},
        "content": [{
            "contentType": "application/sql",
            "data": base64.b64encode(sql.encode()).decode("ascii"),
        }],
        "relatedArtifact": related,
    }


def _patient_view(url: str, *, gender: str | None = None) -> dict:
    vd = {
        "url": url,
        "resource": "Patient",
        "select": [{"column": [{"path": "id", "name": "pid", "type": "id"}]}],
    }
    if gender:
        vd["where"] = [{"path": f"gender = '{gender}'"}]
    return vd


def test_one_library_cannot_declare_case_variant_labels():
    """The exact-duplicate rule already said 'a label is a table name'."""
    lib = sqlquery_dict(
        url="https://example.org/SQL/CaseLabels",
        sql='SELECT (SELECT count(*) FROM "Pats"), (SELECT count(*) FROM "pats")',
        related=[
            {"type": "depends-on", "label": "Pats",
             "resource": "https://example.org/vd/female"},
            {"type": "depends-on", "label": "pats",
             "resource": "https://example.org/vd/all"},
        ],
    )
    with pytest.raises(SQLQueryValidationError) as excinfo:
        parse_library(lib)
    message = str(excinfo.value)
    assert "'Pats'" in message and "'pats'" in message
    assert "case-insensitively" in message


def test_two_libraries_cannot_claim_case_variant_labels():
    """The plan-wide namespace is flat and the engine folds it (QA-09-001)."""
    nested = _sqlview_dict(
        url="https://example.org/sql/nested",
        sql='SELECT pid FROM "pats"',
        related=[{"type": "depends-on", "label": "pats",
                  "resource": "https://example.org/vd/all"}],
    )
    outer = sqlquery_dict(
        url="https://example.org/sql/outer",
        sql='SELECT * FROM "Pats"',
        related=[
            {"type": "depends-on", "label": "Pats",
             "resource": "https://example.org/vd/female"},
            {"type": "depends-on", "label": "Q",
             "resource": "https://example.org/sql/nested"},
        ],
    )
    deps = {
        "https://example.org/vd/female": _patient_view(
            "https://example.org/vd/female", gender="female"),
        "https://example.org/vd/all": _patient_view("https://example.org/vd/all"),
        "https://example.org/sql/nested": nested,
    }
    with pytest.raises(SQLQueryValidationError) as excinfo:
        plan_sqlquery(outer, deps)
    message = str(excinfo.value)
    # Both spellings and both Libraries are named, so the user can fix it.
    assert "'Pats'" in message and "'pats'" in message
    assert "https://example.org/sql/outer" in message
    assert "https://example.org/sql/nested" in message


def test_the_collision_is_refused_before_any_view_is_created(duckdb_con):
    nested = _sqlview_dict(
        url="https://example.org/sql/nested",
        sql='SELECT pid FROM "pats"',
        related=[{"type": "depends-on", "label": "pats",
                  "resource": "https://example.org/vd/all"}],
    )
    outer = sqlquery_dict(
        url="https://example.org/sql/outer",
        sql='SELECT * FROM "Pats"',
        related=[
            {"type": "depends-on", "label": "Pats",
             "resource": "https://example.org/vd/female"},
            {"type": "depends-on", "label": "Q",
             "resource": "https://example.org/sql/nested"},
        ],
    )
    deps = {
        "https://example.org/vd/female": _patient_view(
            "https://example.org/vd/female", gender="female"),
        "https://example.org/vd/all": _patient_view("https://example.org/vd/all"),
        "https://example.org/sql/nested": nested,
    }
    runner = SQLQueryRunner(
        duckdb_con, lambda canonical: deps[canonical], source_table="resources")
    with pytest.raises(SQLQueryValidationError):
        runner.execute(outer)
    created = duckdb_con.execute(
        "SELECT view_name FROM duckdb_views() "
        "WHERE lower(view_name) IN ('pats', 'q')"
    ).fetchall()
    assert created == []


def test_distinct_labels_still_plan_and_execute(duckdb_con):
    duckdb_con.execute(
        "INSERT INTO resources VALUES (?::JSON), (?::JSON)",
        ['{"resourceType": "Patient", "id": "p1", "gender": "female"}',
         '{"resourceType": "Patient", "id": "p2", "gender": "male"}'],
    )
    outer = sqlquery_dict(
        url="https://example.org/sql/outer",
        sql='SELECT (SELECT count(*) FROM "Pats") AS upper, '
            '(SELECT count(*) FROM "others") AS lower',
        related=[
            {"type": "depends-on", "label": "Pats",
             "resource": "https://example.org/vd/female"},
            {"type": "depends-on", "label": "others",
             "resource": "https://example.org/vd/male"},
        ],
    )
    deps = {
        "https://example.org/vd/female": _patient_view(
            "https://example.org/vd/female", gender="female"),
        "https://example.org/vd/male": _patient_view(
            "https://example.org/vd/male", gender="male"),
    }
    runner = SQLQueryRunner(
        duckdb_con, lambda canonical: deps[canonical], source_table="resources")
    assert runner.execute(outer) == [(1, 1)]
