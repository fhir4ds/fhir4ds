"""Which engine runs each function the statement uses (plan 5.5, "Backend
classification").

Three classes, decided per function NAME:

``python_only``
    the name is absent from a connection on which ONLY the two bundled
    extensions are ``LOAD`` ed: a Python UDF, or a macro registered from
    Python (``function_type`` tells which; a macro costs no Python at run time).
``python_preferred``
    the name is in ``fhir4ds.cql.duckdb.extension._PYTHON_PREFERRED_CPP_CONFLICTS``:
    both engines provide it and desktop registration installs the Python one.
``native_or_builtin``
    present on the bundles-only connection: a C++ function or a DuckDB builtin.

``unavailable`` (with the reason in ``source``): no bundles-only connection
could be built for the running DuckDB, so nothing can be said.

``occurrences_in_plan`` counts textual occurrences of ``name(`` in the
statement, not calls.

This module imports no DuckDB and no ``fhir4ds.cql`` module (INV-7). The
private constant is read by the caller (:mod:`fhir4ds.profile.capture`) and
passed in as ``preferred``; a test fails visibly when the constant disappears.
"""

from __future__ import annotations

import typing as _t

from ._sqlscan import PUNCT, WORD, mask_literals, tokenize
from .schema import FunctionBackend, Metric

__all__ = [
    "PYTHON_ONLY",
    "PYTHON_PREFERRED",
    "NATIVE_OR_BUILTIN",
    "UNAVAILABLE",
    "BACKENDS",
    "PREFERRED_SOURCE",
    "plan_function_names",
    "count_occurrences",
    "classify",
    "PREFERRED_SOURCE",
]

PYTHON_ONLY = "python_only"
PYTHON_PREFERRED = "python_preferred"
NATIVE_OR_BUILTIN = "native_or_builtin"
UNAVAILABLE = "unavailable"
BACKENDS = (PYTHON_ONLY, PYTHON_PREFERRED, NATIVE_OR_BUILTIN)
#: ``PREFERRED_MODULE.PREFERRED_ATTRIBUTE`` is a private constant of fhir4ds/cql.
PREFERRED_MODULE = "fhir4ds.cql.duckdb.extension"
PREFERRED_ATTRIBUTE = "_PYTHON_PREFERRED_CPP_CONFLICTS"

PREFERRED_SOURCE = "fhir4ds.cql.duckdb.extension._PYTHON_PREFERRED_CPP_CONFLICTS"
_ABSENT_SOURCE = "absent from a connection loading only the two bundled extensions"
_PRESENT_SOURCE = "present on a connection loading only the two bundled extensions"
_NO_BUNDLE_SOURCE = (
    "no bundles-only connection: {reason}; the backend of every function is unknown"
)


def _calls(masked: str) -> dict[str, int]:
    """``{lower-case name: how often a bare ``name`` stands right before a
    ``(``}`` over the masked statement, in ONE pass. A quoted identifier, a
    dotted name, a literal and a comment are not calls. The statement is
    masked and scanned once for every function: scanning it per name cost
    9.3 s for 25 names on the 2 MB CMS0334 "before" statement."""
    tokens = tokenize(masked)
    counts: dict[str, int] = {}
    for index in range(1, len(tokens) - 1):
        token, following = tokens[index], tokens[index + 1]
        if token.kind != WORD or following.kind != PUNCT or following.text != "(":
            continue
        before = tokens[index - 1]
        if before.kind == PUNCT and before.text == ".":  # schema-qualified: not this name's call
            continue
        name = token.text.lower()
        counts[name] = counts.get(name, 0) + 1
    return counts


def plan_function_names(sql: str) -> list[str]:
    """Every identifier written right before a ``(`` in ``sql`` (lower-cased,
    unique, sorted): the names the statement CALLS. Not every one is a
    function (``IN (`` is not); the caller drops names its catalog lacks."""
    return sorted(_calls(mask_literals(sql)))


def count_occurrences(sql: str, name: str) -> int:
    """Textual occurrences of ``name(`` in ``sql`` (not calls; literals masked)."""
    return _calls(mask_literals(sql)).get(name.lower(), 0)


def classify(
    sql: str,
    *,
    catalog: _t.Mapping[str, str | None],
    native_names: _t.Iterable[str],
    preferred: _t.Iterable[str],
    native_unavailable_reason: str | None = None,
) -> list[FunctionBackend]:
    """One row per function of ``catalog`` the statement names, sorted by name.

    ``catalog`` is ``{lower-case name: function_type}`` as the PROFILED
    connection's ``duckdb_functions()`` reports it; ``native_names`` the names
    of a connection on which only the two bundles are loaded; ``preferred`` the
    names of ``_PYTHON_PREFERRED_CPP_CONFLICTS``. When no bundles-only
    connection exists pass ``native_unavailable_reason`` and every row is
    ``unavailable`` (a missing measurement is never a classification).
    """
    native = {n.lower() for n in native_names}
    preferred_names = {n.lower() for n in preferred}
    occurrences = _calls(mask_literals(sql))
    rows: list[FunctionBackend] = []
    for name in sorted(occurrences):
        if name not in catalog:
            continue
        if native_unavailable_reason is not None:
            backend, source = UNAVAILABLE, _NO_BUNDLE_SOURCE.format(reason=native_unavailable_reason)
        elif name not in native:
            backend, source = PYTHON_ONLY, _ABSENT_SOURCE
        elif name in preferred_names:
            backend, source = PYTHON_PREFERRED, PREFERRED_SOURCE
        else:
            backend, source = NATIVE_OR_BUILTIN, _PRESENT_SOURCE
        rows.append(
            FunctionBackend(
                name=name,
                backend=backend,
                source=source,
                function_type=catalog[name],
                occurrences_in_plan=Metric(
                    occurrences[name],
                    "measured",
                    "textual count of 'name(' in the statement",
                ),
            )
        )
    return rows
