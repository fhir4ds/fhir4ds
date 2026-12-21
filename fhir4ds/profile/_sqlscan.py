"""SQL text structure read from the statement alone (plan 5.4, 5.5).

A paren-, string- and comment-aware scanner over ONE statement. The capture
uses it for the statement's top-level ``WITH`` names and the base relations it
reads; :mod:`fhir4ds.profile.ctemap` builds the per-CTE kinds, consumers and
attribution statuses (plan 5.5) on ``cte_entries`` (INV-8).

No DuckDB, no translator (INV-7). Names are returned as written (a quoted
identifier unescaped); turning a name into SQL is the caller's job through
``quote_identifier``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

__all__ = ["SqlToken", "tokenize", "cte_names", "cte_entries", "base_tables", "mask_literals"]

WORD = "word"
IDENT = "ident"
STRING = "string"
PUNCT = "punct"

#: Clause keywords that end a ``FROM`` item list (``FROM a, b WHERE ...``).
_CLAUSE_KEYWORDS = frozenset(
    """AS WHERE GROUP ORDER LIMIT HAVING UNION INTERSECT EXCEPT SELECT ON USING JOIN LEFT RIGHT
    INNER FULL OUTER CROSS NATURAL SET WINDOW QUALIFY WITH RETURNING VALUES DISTINCT""".split()
)


@dataclass(frozen=True)
class SqlToken:
    kind: str
    text: str
    start: int
    depth: int


def tokenize(sql: str) -> list[SqlToken]:
    """Tokens of ``sql`` with the parenthesis depth BEFORE the token. A quoted
    identifier is ``ident`` with its value unescaped; a string literal is
    ``string`` with its value unescaped; comments are dropped."""
    tokens: list[SqlToken] = []
    depth = 0
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif ch == "'":
            start = i
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
            if i >= n:
                raise ValueError(f"unterminated string literal at offset {start}")
            tokens.append(SqlToken(STRING, sql[start + 1 : i].replace("''", "'"), start, depth))
            i += 1
        elif ch == '"':
            start = i
            i += 1
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    break
                i += 1
            if i >= n:
                raise ValueError(f"unterminated quoted identifier at offset {start}")
            tokens.append(SqlToken(IDENT, sql[start + 1 : i].replace('""', '"'), start, depth))
            i += 1
        elif ch == "(":
            tokens.append(SqlToken(PUNCT, "(", i, depth))
            depth += 1
            i += 1
        elif ch == ")":
            depth -= 1
            tokens.append(SqlToken(PUNCT, ")", i, depth))
            i += 1
        elif ch.isalnum() or ch == "_" or ch == "@" or ch == "#":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] in "_@$#"):
                i += 1
            tokens.append(SqlToken(WORD, sql[start:i], start, depth))
        else:
            tokens.append(SqlToken(PUNCT, ch, i, depth))
            i += 1
    return tokens


def _skip_parens(tokens: list[SqlToken], open_index: int) -> int:
    """Index just past the ``)`` closing the ``(`` at ``open_index``."""
    depth = tokens[open_index].depth
    for j in range(open_index + 1, len(tokens)):
        if tokens[j].kind == PUNCT and tokens[j].text == ")" and tokens[j].depth == depth:
            return j + 1
    raise ValueError(f"unbalanced parentheses after offset {tokens[open_index].start}")


def _is_name(token: SqlToken) -> bool:
    return token.kind in (WORD, IDENT)


def _kw(token: SqlToken, word: str) -> bool:
    return token.kind == WORD and token.text.upper() == word


class CteEntry(NamedTuple):
    """Token indexes of one ``<name> AS [MATERIALIZED] (`` entry: the name, the
    body's opening parenthesis and its closing parenthesis."""

    name: int
    open: int
    close: int


def _with_entries(tokens: list[SqlToken], top_level_only: bool) -> list[CteEntry]:
    """Every ``<name> AS [MATERIALIZED] (`` entry, in order."""
    entries: list[CteEntry] = []
    i = 0
    while i < len(tokens):
        if not (_kw(tokens[i], "WITH") and (tokens[i].depth == 0 or not top_level_only)):
            i += 1
            continue
        j = i + 1
        if j < len(tokens) and _kw(tokens[j], "RECURSIVE"):
            j += 1
        while j < len(tokens):
            if not _is_name(tokens[j]):
                break
            name_index = j
            j += 1
            if j < len(tokens) and tokens[j].text == "(" and tokens[j].kind == PUNCT:
                j = _skip_parens(tokens, j)
            if not (j < len(tokens) and _kw(tokens[j], "AS")):
                break
            j += 1
            while (
                j < len(tokens)
                and tokens[j].kind == WORD
                and tokens[j].text.upper()
                in (
                    "MATERIALIZED",
                    "NOT",
                )
            ):
                j += 1
            if not (j < len(tokens) and tokens[j].kind == PUNCT and tokens[j].text == "("):
                break
            close = _skip_parens(tokens, j) - 1
            entries.append(CteEntry(name_index, j, close))
            j = close + 1
            if j < len(tokens) and tokens[j].kind == PUNCT and tokens[j].text == ",":
                j += 1
                continue
            break
        i += 1
    return entries


def _with_lists(tokens: list[SqlToken], top_level_only: bool) -> list[int]:
    """Index of the name token of every ``<name> AS [MATERIALIZED] (`` entry."""
    return [entry.name for entry in _with_entries(tokens, top_level_only)]


def cte_entries(sql: str) -> list[tuple[str, int, int, int]]:
    """The statement's own ``WITH`` list: ``(name, start, end, body_start)`` per
    CTE, in order. ``sql[start:end]`` runs from the name to the closing
    parenthesis of the body; ``body_start`` is the offset of that parenthesis."""
    tokens = tokenize(sql)
    return [
        (tokens[e.name].text, tokens[e.name].start, tokens[e.close].start + 1, tokens[e.open].start)
        for e in _with_entries(tokens, top_level_only=True)
    ]


def cte_names(sql: str, *, top_level_only: bool = True) -> list[str]:
    """Names of the CTEs declared in ``sql`` (the statement's own ``WITH``
    list, or at every depth when ``top_level_only`` is False), in order."""
    tokens = tokenize(sql)
    return [tokens[i].text for i in _with_lists(tokens, top_level_only)]


def _read_dotted_name(tokens: list[SqlToken], j: int) -> tuple[str, int]:
    parts = [tokens[j].text]
    j += 1
    while (
        j + 1 < len(tokens)
        and tokens[j].kind == PUNCT
        and tokens[j].text == "."
        and _is_name(tokens[j + 1])
    ):
        parts.append(tokens[j + 1].text)
        j += 2
    return ".".join(parts), j


#: Words that end a ``JOIN ... ON <condition>`` at the same depth. ``FROM`` does not
#: (``IS NOT DISTINCT FROM``), nor do ``AS`` and ``DISTINCT`` (``CAST(x AS y)``).
_ON_END = _CLAUSE_KEYWORDS - {"FROM", "ON", "AS", "DISTINCT"}


def _skip_on_clause(tokens: list[SqlToken], on_index: int) -> int:
    """Index just past the ``ON`` condition that starts at ``on_index``."""
    depth = tokens[on_index].depth
    j = on_index + 1
    while j < len(tokens):
        tok = tokens[j]
        if tok.depth == depth and tok.kind == WORD and tok.text.upper() in _ON_END:
            return j
        if tok.depth < depth:
            return j
        j += 1
    return j


def base_tables(sql: str) -> list[str]:
    """Base relations the statement reads: every ``FROM`` / ``JOIN`` target
    that is a name, not a subquery or a function call, and not a CTE declared
    anywhere in the statement. Unique, in order of first appearance, as
    written (``schema.table`` for a qualified name)."""
    tokens = tokenize(sql)
    ctes = {tokens[i].text.lower() for i in _with_lists(tokens, top_level_only=False)}
    found: list[str] = []

    def take(j: int) -> int:
        if j < len(tokens) and _kw(tokens[j], "LATERAL"):
            j += 1
        if j >= len(tokens):
            return j
        if tokens[j].kind == PUNCT and tokens[j].text == "(":
            return _skip_parens(tokens, j)
        if not _is_name(tokens[j]):
            return j
        if j + 1 < len(tokens) and tokens[j + 1].kind == PUNCT and tokens[j + 1].text == "(":
            return j + 1  # a table function call
        name, j = _read_dotted_name(tokens, j)
        if name.lower() not in ctes and name not in found:
            found.append(name)
        if j < len(tokens) and _kw(tokens[j], "AS") and j + 1 < len(tokens) and _is_name(tokens[j + 1]):
            j += 2
        elif j < len(tokens) and _is_name(tokens[j]) and not _kw(tokens[j], "ON") and not (
            tokens[j].kind == WORD and tokens[j].text.upper() in _CLAUSE_KEYWORDS
        ):
            j += 1  # a bare alias
        if j < len(tokens) and _kw(tokens[j], "ON"):
            j = _skip_on_clause(tokens, j)
        elif j < len(tokens) and _kw(tokens[j], "USING") and j + 1 < len(tokens):
            j = _skip_parens(tokens, j + 1)
        return j

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind == WORD and tok.text.upper() in ("FROM", "JOIN"):
            j = take(i + 1)
            # a comma-separated FROM list: FROM a, b JOIN c ...
            while (
                tok.text.upper() == "FROM"
                and j < len(tokens)
                and tokens[j].kind == PUNCT
                and tokens[j].text == ","
                and j + 1 < len(tokens)
                and _is_name(tokens[j + 1])
                and not (
                    tokens[j + 1].kind == WORD and tokens[j + 1].text.upper() in _CLAUSE_KEYWORDS
                )
            ):
                j = take(j + 1)
            i = j
            continue
        i += 1
    return found


def mask_literals(sql: str) -> str:
    """``sql`` with the CONTENT of every string literal and comment replaced by
    spaces (quotes and newlines kept), so a name inside a literal is not
    mistaken for a name in the statement. Same length as ``sql``."""
    out = list(sql)
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end < 0 else end
            for k in range(i, end):
                out[k] = " "
            i = end
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            end = n if end < 0 else end + 2
            for k in range(i, end):
                if sql[k] != "\n":
                    out[k] = " "
            i = end
        elif ch == "'":
            i += 1
            while i < n and sql[i] != "'":
                out[i] = " "
                i += 1
            i += 1
        else:
            i += 1
    return "".join(out)
