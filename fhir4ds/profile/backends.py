"""Which engine runs each function the statement uses (plan 5.5, "Backend
classification"), and WHAT RUNS on the engine the profile ran on (PR124-R06).

``backend`` is the plan's class, decided per function NAME by presence in a
connection on which only the two bundled extensions are ``LOAD`` ed:

``python_only``
    absent there: a Python UDF, or a macro registered from Python.
``python_preferred``
    in ``fhir4ds.cql.duckdb.extension._PYTHON_PREFERRED_CPP_CONFLICTS``: both
    engines provide it and desktop registration installs the Python one.
``native_or_builtin``
    present there: a C++ function OR a DuckDB builtin - the class does not
    tell which, so it names what the bundles PROVIDE, never what ran.

PR124-R06 answers "what runs" by comparing THREE catalogs by name
(:func:`classify`): the BARE DuckDB catalog (a fresh connection with no
fhir4ds registration), the bundles-only catalog (per bundle) and the profiled
connection's ``duckdb_functions()``. Every row carries

``provided_by``
    the sorted providers of the name: ``duckdb_builtin`` (in the bare
    catalog), ``native_extension`` (in a bundle, not in the bare catalog),
    ``registered_macro`` (``function_type`` ``macro`` on the profiled
    connection where the bare catalog has no ``macro`` for the name: a
    DuckDB built-in macro such as ``ifnull`` is not "registered"), ``python_udf`` (on the
    profiled connection, absent from the bundles-only catalog, not a macro).
    Each provider is decided independently, so a name that a DuckDB built-in
    and a fhir4ds registration share lists both. For a built-in and a
    registered MACRO ``execution`` says the macro shadows the built-in
    (``EXEC_MACRO_SHADOWING_BUILTIN``, PR124-R2-010: measured, the macro wins
    name resolution); for every other shared name it says it cannot be
    established by name. (On DuckDB 1.5.6 ``coalesce`` is grammar,
    not a catalog entry: a bare connection does not list it, and fhir4ds's
    registered ``coalesce`` is a ``python_udf`` there.)
``execution``
    a ``Metric`` whose value is a labelled statement of what runs, true in
    native AND in fallback mode; ``unavailable`` with the reason when a
    catalog needed for the name could not be read. Several providers are
    never resolved by guess: the statement says it cannot be established by
    name - except for a ``_PYTHON_PREFERRED_CPP_CONFLICTS`` name, whose
    desktop rule (the Python implementation is preferred) is stated.
    What a comparison by NAME cannot see: a Python UDF registered under a DuckDB
    built-in's name and function type. That is said in the artifact's limitations.

``occurrences_in_plan`` counts textual occurrences of ``name(`` in the
statement: an estimate, not a call count.

This module imports no DuckDB and no ``fhir4ds.cql`` module (INV-7). The
catalogs and the private constant are read by the caller
(:mod:`fhir4ds.profile.capture`) and passed in; a test fails visibly when the
constant disappears.
"""

from __future__ import annotations

import typing as _t

from ._sqlscan import PUNCT, WORD, mask_literals, tokenize
from .schema import MEASURED, FunctionBackend, Metric, unavailable

__all__ = [
    "PYTHON_ONLY",
    "PYTHON_PREFERRED",
    "NATIVE_OR_BUILTIN",
    "UNAVAILABLE",
    "BACKENDS",
    "DUCKDB_BUILTIN",
    "NATIVE_EXTENSION",
    "REGISTERED_MACRO",
    "PYTHON_UDF",
    "PROVIDERS",
    "EXEC_BUILTIN",
    "EXEC_MACRO",
    "EXEC_MACRO_SHADOWING_BUILTIN",
    "EXEC_PYTHON_UDF",
    "EXEC_NATIVE",
    "EXEC_FALLBACK",
    "EXEC_PREFERRED",
    "BUNDLE_FLAGS",
    "execution_text",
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
#: Who provides a function name (``FunctionBackend.provided_by``, PR124-R06).
DUCKDB_BUILTIN = "duckdb_builtin"
NATIVE_EXTENSION = "native_extension"
REGISTERED_MACRO = "registered_macro"
PYTHON_UDF = "python_udf"
#: Sorted: the order of ``provided_by`` and of every sentence built from it.
PROVIDERS = (DUCKDB_BUILTIN, NATIVE_EXTENSION, PYTHON_UDF, REGISTERED_MACRO)
#: The engine flag of each bundled extension (``NativeFlags``).
BUNDLE_FLAGS = {"cql": "cql_cpp", "fhirpath": "fhirpath_cpp"}
MACRO = "macro"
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
    unique, sorted): the names the statement CALLS. Not every one is a function
    (``IN (`` is not); the caller drops names its catalog lacks."""
    return sorted(_calls(mask_literals(sql)))


def count_occurrences(sql: str, name: str) -> int:
    """Textual occurrences of ``name(`` in ``sql`` (not calls; literals masked)."""
    return _calls(mask_literals(sql)).get(name.lower(), 0)


def execution_text(row: FunctionBackend) -> str:
    """``row.execution`` with its status label, as :func:`fhir4ds.profile.report.figure` prints it."""
    metric = row.execution
    if metric.status == UNAVAILABLE or metric.value is None:
        return f"unavailable ({metric.reason})"
    return str(metric.value) + f" ({metric.status})"


#: What runs, by provider set (PR124-R06).
EXEC_BUILTIN = "DuckDB built-in"
EXEC_MACRO = "SQL macro defined at registration; expanded by the engine, no Python at run time"
#: PR124-R2-010: a registered macro of a built-in's name. Measured on DuckDB 1.5.6 and 2.0.1:
#: name resolution is case-insensitive and the macro WINS (``concat(1, 2)`` answers ``'12'`` on a
#: bare connection and raises the CQL macro's own error on a registered one).
EXEC_MACRO_SHADOWING_BUILTIN = (
    "SQL macro defined at registration (shadows the DuckDB built-in of the same name); "
    "expanded by the engine, no Python at run time"
)
EXEC_PYTHON_UDF = "Python UDF registered by fhir4ds"
EXEC_NATIVE = "C++ extension function"
EXEC_FALLBACK = "Python fallback implementation (fallback engine)"
#: A ``_PYTHON_PREFERRED_CPP_CONFLICTS`` name: desktop registration installs the Python
#: implementation over the C++ one, whatever else provides the name.
EXEC_PREFERRED = (
    "Python implementation: the name is in "
    f"{PREFERRED_MODULE}.{PREFERRED_ATTRIBUTE}, whose desktop rule is that the Python "
    "implementation is preferred over the C++ one"
)
_PROVIDER_WORDS = {
    DUCKDB_BUILTIN: "DuckDB built-in",
    NATIVE_EXTENSION: "C++ extension function",
    REGISTERED_MACRO: "registered macro",
    PYTHON_UDF: "Python UDF",
}
_CATALOG_SOURCE = "three catalogs by name: a bare DuckDB connection, a connection loading only the bundled extensions, duckdb_functions() on the profiled connection"


def _and(parts: list[str]) -> str:
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _native_execution(
    name: str,
    native_providers: _t.Mapping[str, _t.Iterable[str]] | None,
    flags: _t.Mapping[str, bool],
) -> str:
    """``native_extension`` only, by the engine flags. Both loaded -> C++; neither -> the
    Python fallback; one -> decided by the extension(s) that PROVIDE the name
    (``native_providers``: ``{bundle: the names only that bundle adds}``): a providing
    bundle that is loaded runs C++, otherwise the Python fallback runs; a name no bundle
    of the catalog owns is never guessed."""
    states = [bool(flags.get(flag)) for flag in sorted(BUNDLE_FLAGS.values())]
    if all(states):
        return EXEC_NATIVE
    if not any(states):
        return EXEC_FALLBACK
    owners = [bundle for bundle, names in (native_providers or {}).items() if name in {n.lower() for n in names}]
    if not owners:
        return (
            "cannot be established by name: one native bundle is loaded and the other is not, and "
            f"the catalog does not say which extension provides {name!r}"
        )
    loaded = [bundle for bundle in owners if flags.get(BUNDLE_FLAGS.get(bundle, ""), False)]
    if loaded:
        return EXEC_NATIVE + " (" + ", ".join(f"provided by the {bundle} extension" for bundle in sorted(loaded)) + ")"
    return EXEC_FALLBACK + " (" + ", ".join(f"the {bundle} extension is not loaded" for bundle in sorted(owners)) + ")"


def _execution(
    name: str,
    providers: list[str],
    *,
    preferred: bool,
    native_providers: _t.Mapping[str, _t.Iterable[str]] | None,
    flags: _t.Mapping[str, bool] | None,
) -> Metric:
    """The labelled statement of what runs ``name`` on the profiled engine."""
    if flags is None:
        return unavailable("the engine's native flags were not given, so the engine mode is unknown", _CATALOG_SOURCE)
    if preferred:
        return Metric(EXEC_PREFERRED, MEASURED, _CATALOG_SOURCE)
    if providers == [DUCKDB_BUILTIN]:
        return Metric(EXEC_BUILTIN, MEASURED, _CATALOG_SOURCE)
    if providers == [REGISTERED_MACRO]:
        return Metric(EXEC_MACRO, MEASURED, _CATALOG_SOURCE)
    if providers == [PYTHON_UDF]:
        return Metric(EXEC_PYTHON_UDF, MEASURED, _CATALOG_SOURCE)
    if providers == [DUCKDB_BUILTIN, REGISTERED_MACRO]:
        return Metric(EXEC_MACRO_SHADOWING_BUILTIN, MEASURED, _CATALOG_SOURCE)
    if providers == [NATIVE_EXTENSION]:
        return Metric(_native_execution(name, native_providers, flags), MEASURED, _CATALOG_SOURCE)
    return Metric(
        f"cannot be established by name: provided by {_and([_PROVIDER_WORDS[p] for p in providers])}",
        MEASURED,
        _CATALOG_SOURCE,
    )


def _types(kind: str) -> set[str]:
    return {part for part in str(kind or "").split("|") if part}


def classify(
    sql: str,
    *,
    catalog: _t.Mapping[str, str | None],
    native_names: _t.Iterable[str],
    preferred: _t.Iterable[str],
    native_unavailable_reason: str | None = None,
    bare_catalog: _t.Mapping[str, str] | None = None,
    bare_unavailable_reason: str | None = None,
    native_providers: _t.Mapping[str, _t.Iterable[str]] | None = None,
    flags: _t.Mapping[str, bool] | None = None,
) -> list[FunctionBackend]:
    """One row per function of ``catalog`` the statement names, sorted by name.

    ``catalog`` is ``{lower-case name: function_type}`` as the PROFILED
    connection's ``duckdb_functions()`` reports it; ``native_names`` the names
    of a connection on which only the two bundles are loaded;
    ``native_providers`` the names each bundle ADDS (``{"cql": ..., "fhirpath": ...}``,
    a bundle's own functions without the built-ins and without the other bundle's);
    ``bare_catalog`` ``{lower-case name: function types}`` of a bare
    connection; ``preferred`` the names of
    ``_PYTHON_PREFERRED_CPP_CONFLICTS``; ``flags`` the ``NativeFlags`` of the
    profiled connection. When no bundles-only connection exists pass
    ``native_unavailable_reason`` and every row is ``unavailable`` (a missing
    measurement is never a classification); when the bare catalog could not be
    read pass ``bare_unavailable_reason``: a name the bundles provide is then
    ``unavailable`` (a builtin cannot be told from a C++ function), the others
    are classified - they are fhir4ds's by exclusion.
    """
    native = {n.lower() for n in native_names}
    bare = None if bare_catalog is None else {n.lower(): str(kind) for n, kind in bare_catalog.items()}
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
        types = _types(catalog[name])
        bare_types = _types(bare.get(name, "")) if bare is not None else set()
        # The bundles-only catalog holds every DuckDB built-in too, so a name it lacks is
        # fhir4ds's; the bare catalog is what tells a built-in from a C++ function. A Python UDF
        # under a built-in's name is absent from the bundles-only connection and present here.
        in_bundles = name in native
        in_bare = bare is not None and name in bare
        providers: list[str] = []
        if backend != UNAVAILABLE:
            if in_bundles and not in_bare:
                providers.append(NATIVE_EXTENSION)
            if in_bare:
                providers.append(DUCKDB_BUILTIN)
            if MACRO in types and MACRO not in bare_types:
                providers.append(REGISTERED_MACRO)
            if not in_bundles and MACRO not in types:
                providers.append(PYTHON_UDF)
            if name in preferred_names and in_bundles:
                providers.append(PYTHON_UDF)  # the shadow list says a Python implementation is installed under the name
        ordered = sorted(providers, key=PROVIDERS.index)
        execution: Metric
        if backend == UNAVAILABLE:
            execution = unavailable(
                f"the bundles-only catalog could not be read ({native_unavailable_reason}): what runs {name!r} is unknown",
                _CATALOG_SOURCE,
            )
        elif in_bundles and bare is None:
            execution = unavailable(
                f"the bare DuckDB catalog could not be read ({bare_unavailable_reason or 'no bare catalog was given'}): "
                f"a DuckDB built-in cannot be told from a C++ extension function for {name!r}",
                _CATALOG_SOURCE,
            )
        else:
            execution = _execution(
                name,
                ordered,
                preferred=name in preferred_names and in_bundles,
                native_providers=native_providers,
                flags=flags,
            )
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
                provided_by=ordered,
                execution=execution,
            )
        )
    return rows
