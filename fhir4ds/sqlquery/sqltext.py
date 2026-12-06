"""Lexical questions about an author-supplied SQL body.

A SQLQuery / SQLView ``content[].data`` payload is raw SQL text, and one thing
the runner must know about it before handing it to the engine is whether it
holds a STATEMENT at all: DuckDB accepts ``"   "``, ``"-- note"``, ``";"`` and
``"/* c */"`` and returns ``None`` from ``execute`` because there is no
statement to run. Treating that as "no result" produced
``AttributeError: 'NoneType' object has no attribute 'fetchall'`` (v0.0.28
QA-09-004) instead of a typed refusal naming the Library.

The scan skips the regions where a character is DATA or a name rather than
syntax: single-quoted literals (with ``''`` escaping), ``E'...'`` escape
strings (backslash escaping), dollar-quoted literals (``$$...$$`` /
``$tag$...$tag$``), double-quoted identifiers, ``--`` line comments and
``/* */`` block comments. Everything else is code; a code character other than
whitespace and the ``;`` statement separator means the body holds a statement.
"""

from __future__ import annotations

__all__ = ["has_sql_statement"]


def _escape_string_prefix(sql: str, quote_pos: int) -> bool:
    """True when the ``'`` at ``quote_pos`` opens an ``E'...'`` escape string."""
    if quote_pos == 0:
        return False
    if sql[quote_pos - 1] not in "Ee":
        return False
    before = quote_pos - 2
    if before < 0:
        return True
    prev = sql[before]
    return not (prev.isalnum() or prev == "_")


def _dollar_quote_end(sql: str, start: int) -> int | None:
    """Index just past the dollar-quoted literal opening at ``start``, if any."""
    cursor = start + 1
    while cursor < len(sql) and (sql[cursor].isalnum() or sql[cursor] == "_"):
        cursor += 1
    if cursor >= len(sql) or sql[cursor] != "$":
        return None
    tag = sql[start : cursor + 1]
    closing = sql.find(tag, cursor + 1)
    if closing == -1:
        return None
    return closing + len(tag)


def has_sql_statement(sql: str) -> bool:
    """True when ``sql`` holds at least one statement (not just noise).

    Comments, whitespace, string/identifier literals and ``;`` separators are
    not statements; any other code character is.
    """
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "$":
            end = _dollar_quote_end(sql, i)
            if end is not None:
                i = end
                continue
            i += 1
            continue
        if ch == "'" or ch == '"':
            escape_string = ch == "'" and _escape_string_prefix(sql, i)
            quote = ch
            i += 1
            while i < n:
                if escape_string and sql[i] == "\\":
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "-" and sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end == -1 else end
            continue
        if ch == "/" and sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch.isspace() or ch == ";":
            i += 1
            continue
        return True
    return False
