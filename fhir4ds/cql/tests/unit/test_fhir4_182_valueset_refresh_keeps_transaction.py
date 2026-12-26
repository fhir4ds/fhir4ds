"""FHIR4-182: the native ValueSet cache refresh must not abort the caller's transaction.

``load_dataset`` stages one ``DatasetSpec`` in an explicit transaction. The last
step of ``FHIRDataLoader.load_valuesets`` removes stale Python macros named
``in_valueset`` / ``fhirpath_in_valueset`` so SQL resolves to the native
functions. On a native connection those names are the extension's own scalar
functions, and DuckDB (1.5.6 and 2.0.1 alike) answers ``DROP MACRO IF EXISTS``
on them with ``Cannot drop internal catalog entry``. DuckDB 2.0.1 aborts the
transaction on that failed statement, so every later statement in the same
transaction failed with ``Current transaction is aborted`` and hid this one.
"""

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.operations.capabilities.dataset_ops import load_dataset
from fhir4ds.operations.envelopes import DatasetSpec

VALUESET = {
    "resourceType": "ValueSet",
    "id": "f182",
    "url": "http://example.org/ValueSet/f182",
    "status": "active",
    "expansion": {
        "contains": [
            {"system": "http://example.org/cs", "code": "a"},
            {"system": "http://example.org/cs", "code": "b"},
        ]
    },
}


@pytest.fixture
def native_con():
    """A connection with the bundled CQL extension, whose cache API the refresh uses."""
    con = fhir4ds.create_connection()
    found = con.execute(
        "SELECT COUNT(*) FROM duckdb_functions() "
        "WHERE function_name IN ('cql_valueset_cache_add', 'cql_valueset_cache_clear')"
    ).fetchone()[0]
    if not found:
        con.close()
        pytest.skip("bundled CQL extension not loaded on this DuckDB")
    yield con
    con.close()


def _functions(con, name):
    return con.execute(
        "SELECT function_type FROM duckdb_functions() WHERE function_name = ?", [name]
    ).fetchall()


def _transaction_round_trip(con):
    """The connection must be able to open, use and commit a transaction afterwards."""
    con.execute("BEGIN TRANSACTION")
    con.execute("CREATE TABLE IF NOT EXISTS f182_probe(a INTEGER)")
    con.execute("INSERT INTO f182_probe VALUES (1)")
    con.execute("COMMIT")
    assert con.execute("SELECT COUNT(*) FROM f182_probe").fetchone()[0] == 1


def test_second_valueset_load_succeeds_after_the_first(native_con):
    # One DatasetSpec per load, as the testgen run connection does it per patient.
    first = load_dataset(DatasetSpec(valueset_resources=[VALUESET]), native_con)
    other = dict(VALUESET, id="f182b", url="http://example.org/ValueSet/f182b")
    second = load_dataset(DatasetSpec(valueset_resources=[other]), native_con)
    assert first.ok, first.diagnostics
    assert second.ok, second.diagnostics
    assert native_con.execute(
        "SELECT COUNT(DISTINCT valueset_url) FROM valueset_codes"
    ).fetchone()[0] == 2
    _transaction_round_trip(native_con)


def test_one_load_holds_many_valuesets_in_one_transaction(native_con):
    sets = [dict(VALUESET, id=f"f182{i}", url=f"http://example.org/ValueSet/f182{i}") for i in range(3)]
    result = load_dataset(DatasetSpec(valueset_resources=sets), native_con)
    assert result.ok, result.diagnostics
    assert native_con.execute(
        "SELECT COUNT(DISTINCT valueset_url) FROM valueset_codes"
    ).fetchone()[0] == 3


def test_stale_python_macro_is_still_removed_on_a_native_connection(native_con):
    # The removal exists for a macro that shadows the native function.
    native_con.execute("CREATE OR REPLACE MACRO in_valueset(r, p, u) AS (FALSE)")
    native_con.execute("CREATE OR REPLACE MACRO fhirpath_in_valueset(r, p, u) AS (FALSE)")
    assert ("macro",) in _functions(native_con, "in_valueset")

    assert FHIRDataLoader(native_con).load_valuesets([VALUESET]) == 2

    for name in ("in_valueset", "fhirpath_in_valueset"):
        assert [row[0] for row in _functions(native_con, name)] == ["scalar"]
    _transaction_round_trip(native_con)


def test_python_macro_connection_keeps_its_macro(native_con):
    """Without the native cache the refresh goes the Python-UDF way; no drop is issued there."""
    loader = FHIRDataLoader(native_con)
    loader._cpp_cache_available = False
    assert loader.load_valuesets([VALUESET]) == 2
    for name in ("in_valueset", "fhirpath_in_valueset"):
        assert "macro" in [row[0] for row in _functions(native_con, name)]


def test_the_dropped_statement_is_the_cause_on_this_duckdb(native_con):
    """Documents the mechanism the fix removes: a rejected DROP inside a transaction."""
    native_con.execute("BEGIN TRANSACTION")
    try:
        with pytest.raises(duckdb.Error):
            native_con.execute("DROP MACRO IF EXISTS in_valueset")
    finally:
        native_con.execute("ROLLBACK")
