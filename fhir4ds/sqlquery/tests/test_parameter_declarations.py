"""Parameter DECLARATIONS the engine cannot honour must be refused.

Two shapes were accepted by every guard and then silently misbehaved:

* QA-09-002 — ``parameter`` entries named ``p`` and ``P``. A parameter name is
  the DuckDB named-parameter token it is bound as, and the engine folds those
  case-insensitively, so ``SELECT $p AS lower, $P AS upper`` with values
  ``{'p': 1, 'P': 2}`` answered ``(2, 2)``: both tokens took ONE value.
* QA-07-002 — a declared parameter the body never names. The declaration passed
  validation, was coerced and bound, and the engine then rejected the excess
  token with ``InvalidInputException: ... excess parameters: p`` — not an
  ``SQLError``, naming no Library, though the condition is statically decidable.
"""

from __future__ import annotations

import pytest

from .. import (
    SQLQueryRunner,
    SQLError,
    SQLQueryTypeError,
    SQLQueryValidationError,
)
from ..parser import parse_library
from ..types import SQLContent, SQLQuery
from .builders import sqlquery_dict


def test_case_variant_parameter_names_refused_at_parse():
    lib = sqlquery_dict(
        url="https://example.org/SQL/CaseParam",
        sql="SELECT $p AS lower, $P AS upper",
        params=[
            {"name": "p", "type": "integer", "use": "in"},
            {"name": "P", "type": "integer", "use": "in"},
        ],
    )
    with pytest.raises(SQLQueryValidationError, match="differ only in case"):
        parse_library(lib)


def test_exact_duplicate_parameter_name_refused_at_parse():
    lib = sqlquery_dict(
        url="https://example.org/SQL/DupParam",
        sql="SELECT $p AS v",
        params=[
            {"name": "p", "type": "integer", "use": "in"},
            {"name": "p", "type": "string", "use": "in"},
        ],
    )
    with pytest.raises(SQLQueryValidationError, match="must be unique"):
        parse_library(lib)


def test_case_variant_names_refused_on_a_directly_built_query(duckdb_con):
    # The parser refuses the document; a directly-constructed SQLQuery bypasses
    # it, and the collapse to one bound value is silent — so the runner refuses
    # it too.
    from ..types import SQLParameter

    lib = SQLQuery(
        url="https://example.org/SQL/CaseParamDirect",
        content=[SQLContent(
            content_type="application/sql",
            data="SELECT $p AS lower, $P AS upper",
        )],
        related_artifact=[],
        parameter=[
            SQLParameter(name="p", type="integer", use="in"),
            SQLParameter(name="P", type="integer", use="in"),
        ],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    with pytest.raises(SQLQueryValidationError, match="differ only in case"):
        runner.execute(lib, parameters={"p": 1, "P": 2})


def test_a_declared_but_unused_parameter_is_typed(duckdb_con):
    lib = sqlquery_dict(
        url="https://example.org/SQL/UnusedParam",
        sql="SELECT 1 AS v",
        params=[{"name": "p", "type": "integer", "use": "in"}],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    with pytest.raises(SQLQueryTypeError) as excinfo:
        runner.execute(lib, parameters={"p": 5})
    message = str(excinfo.value)
    assert isinstance(excinfo.value, SQLError)
    assert "'p'" in message
    assert "never references" in message
    assert "https://example.org/SQL/UnusedParam" in message


def test_a_parameter_named_only_in_a_string_literal_is_unused(duckdb_con):
    # The scan skips literals, so `'$p'` is data, not a reference — the same
    # region the `:name` rewriter skips.
    lib = sqlquery_dict(
        url="https://example.org/SQL/LiteralParam",
        sql="SELECT '$p' AS v",
        params=[{"name": "p", "type": "integer", "use": "in"}],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    with pytest.raises(SQLQueryTypeError, match="never references"):
        runner.execute(lib, parameters={"p": 5})


def test_a_parameter_named_in_a_comment_only_is_unused(duckdb_con):
    lib = sqlquery_dict(
        url="https://example.org/SQL/CommentParam",
        sql="-- $p is not used here\nSELECT 1 AS v",
        params=[{"name": "p", "type": "integer", "use": "in"}],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    with pytest.raises(SQLQueryTypeError, match="never references"):
        runner.execute(lib, parameters={"p": 5})


def test_a_used_parameter_in_the_spec_placeholder_form_still_binds(duckdb_con):
    # `:name` is the spec's own spelling; it must count as a reference.
    lib = sqlquery_dict(
        url="https://example.org/SQL/ColonParam",
        sql="SELECT :p AS v",
        params=[{"name": "p", "type": "integer", "use": "in"}],
    )
    runner = SQLQueryRunner(connection=duckdb_con, resolver=lambda c: None)
    assert runner.execute(lib, parameters={"p": 7}) == [(7,)]
