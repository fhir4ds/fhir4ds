"""Inserting many rows, through DuckDB 2.0's native appender where it is faster.

``executemany`` runs one prepared statement per row. DuckDB 2.0 adds a native
appender that inserts a whole batch at once; DuckDB 1.x has none. Every bulk
row write in fhir4ds goes through :func:`insert_rows`, which decides once, from
one version source, which of the two to use.

Both paths produce the same table contents: values are converted the same loose
way and omitted columns take their DEFAULT. They differ only when a row cannot
be written. The prepared statement keeps the rows before the failing one, as
``executemany`` always has. The appender converts a whole call before inserting
any of it, so a failed call leaves the table unchanged (measured to two million
rows). No caller should rely on the rows a failed call leaves behind.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .duckdb_version import running_version
from .sources.base import quote_identifier

if TYPE_CHECKING:
    import duckdb

#: The first DuckDB line whose Python client has the native appender.
_FIRST_APPENDER_MAJOR = 2

#: The smallest batch the appender is faster for. It has a fixed cost per write
#: (about 0.6 ms to open and flush, plus the 0.2 ms drain below) where the
#: prepared statement pays about 0.5 ms for its first row and 0.2 ms for each
#: further one (DuckDB 2.0.1, Python 3.11). Measured: 1 row 523 us vs 798 us,
#: 2 rows 744 vs 804, 3 rows 960 vs 806, 8 rows 1948 vs 816. Below this the
#: prepared statement is used on every DuckDB.
_APPENDER_MIN_ROWS = 3


def supports_native_appender() -> bool:
    """Whether the running DuckDB has the native appender."""
    version = running_version()
    return version is not None and version.major >= _FIRST_APPENDER_MAJOR


def _uses_appender(row_count: int) -> bool:
    """Whether a write of ``row_count`` rows should go through the appender."""
    return row_count >= _APPENDER_MIN_ROWS and supports_native_appender()


def _finish_open_result(con: duckdb.DuckDBPyConnection) -> None:
    """End any result the caller left unread on ``con``.

    An appender refuses to write while a ``SELECT`` result is still open
    (``ResourceInUseException``); ``executemany`` did not care. Any statement
    the caller runs next discards that result anyway, so finishing it here
    changes nothing the caller could still observe.
    """
    con.execute("SELECT 1").fetchall()


def insert_rows(
    con: duckdb.DuckDBPyConnection,
    table: str,
    rows: Sequence[Sequence[Any]],
    *,
    columns: Sequence[str] | None = None,
) -> int:
    """Insert ``rows`` into the existing ``table`` and return how many were written.

    ``table`` and ``columns`` are raw identifiers; they are quoted here, so a
    reserved word or an embedded quote is safe. Without ``columns`` the rows
    fill every column of the table in its declared order.

    This is a plain ``INSERT``: it fails on a row that violates a constraint
    and never replaces or ignores an existing row. It runs in the caller's
    transaction. An empty ``rows`` writes nothing and returns 0.

    DuckDB 2.x writes a batch of ``_APPENDER_MIN_ROWS`` or more rows through
    its native appender and anything smaller through a prepared statement,
    which is faster for one or two rows. DuckDB 1.x always uses the prepared
    statement.
    """
    materialized = list(rows)
    if not materialized:
        return 0

    if _uses_appender(len(materialized)):
        _finish_open_result(con)
        # One call for the whole batch is what makes a failed call write
        # nothing. The table name is quoted; the appender takes column names
        # raw and rejects a quoted one as unknown.
        # The appender takes a list; a tuple raises TypeError.
        appender_columns = None if columns is None else list(columns)
        with con.appender(quote_identifier(table), columns=appender_columns) as appender:
            appender.append_rows([list(row) for row in materialized])
    else:
        if columns is None:
            column_sql = ""
            width = len(materialized[0])
        else:
            column_sql = f" ({', '.join(quote_identifier(name) for name in columns)})"
            width = len(columns)
        placeholders = ", ".join("?" for _ in range(width))
        con.executemany(
            f"INSERT INTO {quote_identifier(table)}{column_sql} VALUES ({placeholders})",
            materialized,
        )
    return len(materialized)
