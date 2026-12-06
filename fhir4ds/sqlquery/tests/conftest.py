"""Shared fixtures for the ``fhir4ds.sqlquery`` tests.

``duckdb_con`` is a real in-memory DuckDB connection with the FHIRPath UDFs
registered and the generic ``resources`` table the ViewDefinition generator
targets. It lives here so the contract test modules share one definition;
modules that need their own data (``test_plan.py``) still define a local
fixture, which pytest prefers.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def duckdb_con():
    pytest.importorskip("duckdb")
    import duckdb

    from ...fhirpath.duckdb import register_fhirpath

    con = duckdb.connect(":memory:")
    register_fhirpath(con)
    con.execute("CREATE TABLE resources (resource JSON)")
    return con
