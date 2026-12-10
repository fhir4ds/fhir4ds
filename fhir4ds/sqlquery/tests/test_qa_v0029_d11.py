"""v0.0.29 Domain 11 QA finding — ``execute()`` must refuse before it acts.

QA-D11-003 (LOW): ``SQLQueryRunner.execute()`` materialized the dependency graph
and only THEN asked for the statement, where the content type (dialect) is
chosen. ``plan()`` asks first. One document, one error class, two different
side-effect sets — against the invariant written in ``execute()`` itself: a
plan-wide refusal that is statically decidable from the document must not leave
the earlier views created.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Dict

import pytest

from .. import (
    SQLQueryRunner,
    SQLQUERY_PROFILE_CANONICAL,
    UnsupportedDialectError,
)


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _library(*, url: str, sql: str, related, dialect: str) -> Dict[str, Any]:
    return {
        "resourceType": "Library",
        "id": url.split("/")[-1],
        "url": url,
        "meta": {"profile": [SQLQUERY_PROFILE_CANONICAL]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": dialect, "data": _b64(sql)}],
        "relatedArtifact": related,
    }


def _view_definition(*, url: str) -> Dict[str, Any]:
    return {
        "url": url,
        "resource": "Patient",
        "select": [{"column": [{"path": "id", "name": "id", "type": "id"}]}],
    }


def _created_views(con) -> set[str]:
    return {row[0] for row in con.execute("SELECT view_name FROM duckdb_views()").fetchall()}


@pytest.fixture
def one_patient(duckdb_con):
    duckdb_con.execute(
        "INSERT INTO resources VALUES (?::JSON)",
        [json.dumps({"resourceType": "Patient", "id": "p1"})],
    )
    return duckdb_con


def test_execute_refuses_an_unsupported_dialect_without_creating_views(one_patient):
    """The refusal is a pure function of the document (v0.0.29 QA-D11-003)."""
    vd_url = "https://example.org/ViewDefinition/PatientIds"
    lib = _library(
        url="https://example.org/SQL/PostgresOnly",
        sql="SELECT id FROM pt",
        related=[{"type": "depends-on", "label": "pt", "resource": vd_url}],
        dialect="application/sql;dialect=postgres",
    )
    runner = SQLQueryRunner(
        connection=one_patient,
        resolver=lambda canonical: _view_definition(url=vd_url) if canonical == vd_url else None,
    )

    with pytest.raises(UnsupportedDialectError):
        runner.execute(lib)
    assert "pt" not in _created_views(one_patient), "a refused document left a dependency view behind"

    # plan() refuses the same document, so both entry points agree — the
    # invariant the execute() comment states.
    with pytest.raises(UnsupportedDialectError):
        runner.plan(lib)
    assert "pt" not in _created_views(one_patient)


def test_execute_still_materializes_a_supported_dialect(one_patient):
    """The refusal moved, the happy path did not: views still get created."""
    vd_url = "https://example.org/ViewDefinition/PatientIds"
    lib = _library(
        url="https://example.org/SQL/DuckDb",
        sql="SELECT id FROM pt",
        related=[{"type": "depends-on", "label": "pt", "resource": vd_url}],
        dialect="application/sql",
    )
    runner = SQLQueryRunner(
        connection=one_patient,
        resolver=lambda canonical: _view_definition(url=vd_url) if canonical == vd_url else None,
    )
    assert runner.execute(lib) == [("p1",)]
    assert "pt" in _created_views(one_patient)
