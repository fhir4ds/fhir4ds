"""The caller chooses which engine a registration loads (QA-D10-002, QA-D10-003).

``fhir4ds.cql.register_udfs(conn, use_cpp_extensions=False)`` used to load the C++
bundles anyway: its Python branch called ``fhir4ds.cql.duckdb.register``, which loaded
unconditionally. And the FHIRPath-only registration path skipped the DuckDB 2.x session
tuning that every other path applies.
"""

from __future__ import annotations

import duckdb
import pytest


def _has_function(con, name: str) -> bool:
    return bool(
        con.execute(
            "SELECT 1 FROM duckdb_functions() WHERE lower(function_name) = lower(?) LIMIT 1", [name]
        ).fetchall()
    )


# Registered only by the two C++ extensions; the Python UDFs never define them.
CPP_ONLY_NAMES = ("fhirpath_predicate", "cql_valueset_cache_add")
# Registered on every path, by whichever engine.
ALWAYS_NAMES = ("fhirpath", "AgeInYears")


@pytest.fixture
def fresh_connection():
    def make():
        return duckdb.connect(config={"allow_unsigned_extensions": True})

    return make


@pytest.mark.parametrize("cpp_only", CPP_ONLY_NAMES)
def test_register_udfs_without_cpp_loads_no_bundle(fresh_connection, monkeypatch, cpp_only):
    """The default loads C++ on this slot; the flag must switch it off."""
    import fhir4ds.cql

    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    control = fresh_connection()
    assert fhir4ds.cql.register_udfs(control) is True
    assert _has_function(control, cpp_only)

    con = fresh_connection()
    assert fhir4ds.cql.register_udfs(con, use_cpp_extensions=False) is False
    assert not _has_function(con, cpp_only)


def test_register_udfs_without_cpp_still_registers_the_python_udfs(fresh_connection, monkeypatch):
    import fhir4ds.cql

    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    con = fresh_connection()
    fhir4ds.cql.register_udfs(con, use_cpp_extensions=False)
    for name in ALWAYS_NAMES:
        assert _has_function(con, name)
    assert con.execute("SELECT AgeInYears(NULL)").fetchone() == (None,)


def test_cql_duckdb_register_reports_the_python_engine_for_both_halves(fresh_connection, monkeypatch):
    from fhir4ds.cql.duckdb import register

    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    con = fresh_connection()
    assert register(con, use_cpp=False) == {"fhirpath_cpp": False, "cql_cpp": False}
    for name in CPP_ONLY_NAMES:
        assert not _has_function(con, name)


def test_fhirpath_register_fhirpath_honours_use_cpp(fresh_connection, monkeypatch):
    from fhir4ds.fhirpath.duckdb import register_fhirpath

    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    con = fresh_connection()
    assert register_fhirpath(con, use_cpp=False) is False
    assert not _has_function(con, "fhirpath_predicate")
    assert _has_function(con, "fhirpath")


def test_use_cpp_false_does_not_unregister_an_active_extension(fresh_connection, monkeypatch):
    """The flag withholds a LOAD; it does not unload native code the connection already runs."""
    import fhir4ds.cql

    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)
    con = fresh_connection()
    fhir4ds.cql.register_udfs(con)
    assert _has_function(con, "fhirpath_predicate")
    fhir4ds.cql.register_udfs(con, use_cpp_extensions=False)
    assert _has_function(con, "fhirpath_predicate")


def test_the_fhirpath_only_path_applies_the_engine_2x_tuning(fresh_connection, monkeypatch):
    """QA-D10-003: ``register_fhirpath`` is a registration path like the others, so the
    DuckDB 2.x session tuning must run through it (the function is version-guarded
    itself; here we only assert the path is taken, on a fresh and on a reused connection)."""
    import fhir4ds.core as core
    from fhir4ds.fhirpath.duckdb import register_fhirpath

    calls: list[duckdb.DuckDBPyConnection] = []

    def recording(con):
        calls.append(con)

    monkeypatch.setattr(core, "_apply_engine_2x_planner_tuning", recording)
    con = fresh_connection()
    register_fhirpath(con)
    register_fhirpath(con)  # already registered: the tuning still applies
    assert calls == [con, con]


def test_the_fhirpath_only_path_is_tuned_like_fhir4ds_register(fresh_connection, monkeypatch):
    """On the running DuckDB, the three tuned settings end at the same values after
    ``register_fhirpath`` and after ``fhir4ds.register``."""
    import fhir4ds
    from fhir4ds.duckdb_version import running_version
    from fhir4ds.fhirpath.duckdb import register_fhirpath

    if running_version() is None or running_version().major < 2:
        pytest.skip("the 2.x session settings do not exist on DuckDB 1.5.x")
    monkeypatch.delenv("FHIR4DS_REQUIRE_CPP", raising=False)

    def settings(con):
        return tuple(
            con.execute(f"SELECT current_setting('{name}')").fetchone()[0]
            for name in ("delim_join_as_cte", "error_on_division_by_zero", "lambda_syntax")
        )

    reference = fresh_connection()
    fhir4ds.register(reference)
    con = fresh_connection()
    register_fhirpath(con)
    assert settings(con) == settings(reference)
