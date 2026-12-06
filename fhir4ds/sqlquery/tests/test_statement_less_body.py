"""A content body that holds NO statement is refused, not crashed on (QA-09-004).

``"   "``, ``"-- note"``, ``";"`` and ``"/* c */"`` parsed fine, planned clean
with ``lint=[]``, and then died inside ``SQLQueryRunner.execute`` /
``dispatch.run_sql`` on ``AttributeError: 'NoneType' object has no attribute
'fetchall'`` — because DuckDB accepts a statement-less body and returns ``None``.
Not an ``SQLError``, naming no Library, with no hint that the body has no
statement. The composer refuses only ``sql.trim() === ''``, so a comment-only
body reaches this path.
"""

from __future__ import annotations

import pytest

from .. import (
    SQLQueryRunner,
    SQLError,
    SQLQueryParseError,
)
from ..dispatch import run_sql
from ..parser import parse_library
from ..types import SQLContent, SQLQuery
from .builders import sqlquery_dict

STATEMENT_LESS = ["   ", "-- note", ";", "/* c */", "\n\n", " ; ; "]


@pytest.mark.parametrize("body", STATEMENT_LESS)
def test_parse_refuses_a_body_with_no_statement(body):
    lib = sqlquery_dict(url="https://example.org/SQL/EmptyBody", sql=body)
    with pytest.raises(SQLQueryParseError, match="no SQL statement"):
        parse_library(lib)


@pytest.mark.parametrize("body", STATEMENT_LESS)
def test_execute_refuses_a_body_with_no_statement(duckdb_con, body):
    # A directly-constructed SQLQuery bypasses the parser, so the runner holds
    # its own guard: never a raw AttributeError.
    lib = SQLQuery(
        url="https://example.org/SQL/EmptyBodyDirect",
        content=[SQLContent(content_type="application/sql", data=body)],
        related_artifact=[],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    with pytest.raises(SQLError, match="no SQL statement") as excinfo:
        runner.execute(lib)
    assert "https://example.org/SQL/EmptyBodyDirect" in str(excinfo.value)


def test_run_sql_refuses_a_body_with_no_statement(duckdb_con):
    lib = sqlquery_dict(url="https://example.org/SQL/EmptyViaDispatch", sql="-- nothing")
    with pytest.raises(SQLError, match="no SQL statement"):
        run_sql(duckdb_con, lib)


def test_a_leading_comment_then_a_statement_still_runs(duckdb_con):
    lib = sqlquery_dict(
        url="https://example.org/SQL/CommentThenStatement",
        sql="-- a leading note\n/* and a block */ SELECT 1 AS v",
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    assert runner.execute(lib) == [(1,)]


def test_a_statement_separator_after_a_statement_is_not_empty(duckdb_con):
    lib = sqlquery_dict(
        url="https://example.org/SQL/TrailingSemicolon",
        sql="SELECT 2 AS v;",
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    assert runner.execute(lib) == [(2,)]


def test_a_semicolon_inside_a_literal_is_not_a_separator(duckdb_con):
    lib = sqlquery_dict(
        url="https://example.org/SQL/SemicolonLiteral",
        sql="SELECT ';' AS v",
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    assert runner.execute(lib) == [(";",)]
