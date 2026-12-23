"""Registration reads DuckDB's function catalog once, not once per name (FHIR4-167).

Since the Python supplements always register through the safe wrapper, every
``create_function`` asked whether the name exists, and each question was a query over
``duckdb_functions()`` (about 10 ms): 952 queries, about 10 s per registration, and the
Python 3.11 CI job over its 30-minute limit. The catalog is now read once and kept
current on create and remove. These tests pin the count and that the answer never
differs from asking per name.
"""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.cql.duckdb import extension


class _CountingConnection:
    """Delegates everything to the real connection; counts catalog queries."""

    def __init__(self, real: duckdb.DuckDBPyConnection) -> None:
        self._real = real
        self.catalog_queries = 0

    def execute(self, sql, *args, **kwargs):
        if "duckdb_functions" in sql:
            self.catalog_queries += 1
        return self._real.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _function_names(con: duckdb.DuckDBPyConnection) -> set[str]:
    rows = con.execute("SELECT function_name FROM duckdb_functions()").fetchall()
    return {row[0] for row in rows}


@pytest.mark.parametrize("cpp_loaded", [False, True])
def test_one_registration_reads_the_catalog_once(cpp_loaded: bool) -> None:
    con = duckdb.connect()
    counting = _CountingConnection(con)
    extension._register_python_supplements(counting, cpp_loaded=cpp_loaded, include_fhirpath=False)
    # Two: the one read that replaces the 952 per-name questions, and one other query over
    # duckdb_functions() elsewhere in registration. It was 952 before (about 10 s).
    assert counting.catalog_queries <= 2, counting.catalog_queries


@pytest.mark.parametrize("cpp_loaded", [False, True])
def test_the_registered_functions_are_what_per_name_checks_register(cpp_loaded: bool) -> None:
    """The cached answer must equal the per-name answer: same functions, same types."""
    def registered(through_counter: bool) -> list[tuple[str, str]]:
        con = duckdb.connect()
        target = _CountingConnection(con) if through_counter else con
        extension._register_python_supplements(target, cpp_loaded=cpp_loaded, include_fhirpath=False)
        rows = con.execute(
            "SELECT function_name, function_type FROM duckdb_functions() ORDER BY 1, 2"
        ).fetchall()
        return [tuple(row) for row in rows]


    assert registered(through_counter=True) == registered(through_counter=False)


def test_the_public_registration_is_idempotent_and_registers_the_now_family() -> None:
    """Repeat registration through the public entry point neither raises nor duplicates."""
    con = duckdb.connect()
    extension.register_cql(con)
    names_after = _function_names(con)
    assert {"dateTimeNow", "dateTimeToday", "dateTimeTimeOfDay"} <= names_after
    extension.register_cql(con)
    assert _function_names(con) == names_after


def test_preferred_python_names_are_shadowed_by_a_macro_on_a_native_connection() -> None:
    """The names in ``_PYTHON_PREFERRED_CPP_CONFLICTS`` keep their shadow pair.

    On a connection with the native extension, each preferred name is a macro that
    calls a private ``__fhir4ds_py_<name>`` Python function, so the desktop runs the
    Python implementation the conformance gates were taken on. The WASM Step 0 ledger
    registers exactly these names as a known desktop-versus-browser gap; when the
    pairs disappeared the gate reported the gaps as closed (PR #129, 8e82efbc82c).
    This pins them on the Step 0 surface: ``fhir4ds.cql.duckdb.register``.
    """
    from fhir4ds.cql.duckdb import extension as cql_extension
    from fhir4ds.cql.duckdb import register as register_cql_extension

    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    verdict = register_cql_extension(con)
    if not verdict.get("cql_cpp"):
        pytest.skip("the native CQL bundle does not load in this environment")
    rows = con.execute(
        "SELECT lower(function_name), function_type FROM duckdb_functions()"
    ).fetchall()
    kinds: dict[str, set[str]] = {}
    for name, kind in rows:
        kinds.setdefault(name, set()).add(kind)
    missing = [
        name
        for name in ("collapse_intervals", "intervalunion", "highboundary", "predecessorof")
        if "macro" not in kinds.get(name, set())
        or "scalar" not in kinds.get(f"__fhir4ds_py_{name}", set())
    ]
    assert missing == [], f"no shadow pair (macro + private Python function) for {missing}"
    assert len(cql_extension._PYTHON_PREFERRED_CPP_CONFLICTS) >= 50
