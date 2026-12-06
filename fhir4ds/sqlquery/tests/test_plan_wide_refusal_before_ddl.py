"""A plan-wide refusal must happen before the first CREATE (QA-07-004).

A plan-wide label collision is decidable from the document alone, but
``SQLQueryRunner.execute`` consumed the dependency generator lazily: the outer
view was created, the nested SQLView then claimed the same label for a different
canonical, and the refusal arrived with a readable relation left behind — for
whoever ran next on the shared connection. ``plan_sqlquery`` refused the same
document with zero side effects, so the two entry points disagreed.
"""

from __future__ import annotations

import base64

import pytest

from .. import SQLQueryRunner, SQLQueryValidationError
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


def _patient_view(url: str) -> dict:
    return {
        "url": url,
        "resource": "Patient",
        "select": [{"column": [{"path": "id", "name": "pid", "type": "id"}]}],
    }


def _clashing_plan():
    """Outer Library claims label "V"; its nested SQLView claims it again.

    Both are legal per Library — the collision is only visible plan-wide — and
    the outer entry is declared FIRST, so a lazy materialiser creates it.
    """
    nested = _sqlview_dict(
        url="https://example.org/sql/nested",
        sql='SELECT pid FROM "V"',
        related=[{"type": "depends-on", "label": "V",
                  "resource": "https://example.org/vd/all"}],
    )
    outer = sqlquery_dict(
        url="https://example.org/sql/outer",
        sql='SELECT * FROM "V" ORDER BY 1',
        related=[
            {"type": "depends-on", "label": "V",
             "resource": "https://example.org/vd/female"},
            {"type": "depends-on", "label": "Q",
             "resource": "https://example.org/sql/nested"},
        ],
    )
    deps = {
        "https://example.org/vd/female": _patient_view("https://example.org/vd/female"),
        "https://example.org/vd/all": _patient_view("https://example.org/vd/all"),
        "https://example.org/sql/nested": nested,
    }
    return outer, deps


def test_execute_refuses_before_creating_any_view(duckdb_con):
    outer, deps = _clashing_plan()
    runner = SQLQueryRunner(
        duckdb_con, lambda canonical: deps[canonical], source_table="resources")
    with pytest.raises(SQLQueryValidationError, match="two different resources"):
        runner.execute(outer)
    created = duckdb_con.execute(
        "SELECT view_name FROM duckdb_views() "
        "WHERE view_name IN ('V', 'Q') ORDER BY view_name"
    ).fetchall()
    assert created == []


def test_plan_and_execute_refuse_the_same_document(duckdb_con):
    # The two entry points must agree, including on side effects: `plan` never
    # had any, `execute` now has none either.
    from ..runner import plan_sqlquery

    outer, deps = _clashing_plan()
    with pytest.raises(SQLQueryValidationError, match="two different resources"):
        plan_sqlquery(outer, deps)
    runner = SQLQueryRunner(
        duckdb_con, lambda canonical: deps[canonical], source_table="resources")
    with pytest.raises(SQLQueryValidationError, match="two different resources"):
        runner.execute(outer)
