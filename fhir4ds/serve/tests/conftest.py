"""Shared fixtures for the serve-layer tests.

One DuckDB connection per session (creating one loads the bundled extensions,
which is slow on the Windows mount); the resource registry is cleared and
re-seeded for each test so tests stay isolated without paying that cost
repeatedly.
"""

from __future__ import annotations

import pytest

from ._helpers import (
    LIBRARY_FIXTURES,
    RESOURCE_BUNDLE,
    TEST_ADMIN_KEY,
    TEST_WRITE_KEY,
    VIEWDEFINITION_FIXTURES,
    keyed_client,
    load_json_directory,
)


@pytest.fixture(scope="session")
def connection():
    """A DuckDB connection with the UDFs registered and the synthetic data loaded."""
    from fhir4ds.connection import create_connection
    from fhir4ds.cql.loader import FHIRDataLoader

    con = create_connection(":memory:")
    loaded = FHIRDataLoader(con).load_file(RESOURCE_BUNDLE)
    assert loaded == 9, f"expected 9 synthetic resources, loaded {loaded}"
    yield con
    con.close()


@pytest.fixture()
def store(connection):
    """A resource store seeded with the IG example Libraries and the views they use."""
    from fhir4ds.serve.store import ResourceStore

    registry = ResourceStore(connection)
    registry.ensure_schema()
    connection.execute("DELETE FROM serve_resource_registry")
    for resource in load_json_directory(VIEWDEFINITION_FIXTURES):
        registry.put(resource)
    for resource in load_json_directory(LIBRARY_FIXTURES):
        registry.put(resource)
    return registry


@pytest.fixture()
def publish_dir(tmp_path):
    """A throwaway publish directory, one PER TEST.

    Every POST is logged here and each new app instance restores its registry
    from it at boot (fhir4ds.serve.rehydrate). Sharing the directory across
    tests while the `store` fixture wipes the registry per test let one test's
    writes reappear in the next: a Library posted by an earlier test came back
    in test_library_search_returns_a_searchset_bundle (FHIR4-153)."""
    directory = tmp_path / "publish"
    directory.mkdir()
    return directory


@pytest.fixture()
def app(connection, store, publish_dir):
    """The FastAPI application bound to the session connection."""
    from fhir4ds.serve.app import create_app
    from fhir4ds.serve.config import ServeConfig

    return create_app(
        ServeConfig(
        admin_key=TEST_ADMIN_KEY,
        write_key=TEST_WRITE_KEY,
publish_dir=str(publish_dir), flush_autostart=False),
        connection=connection,
    )


@pytest.fixture()
def client(app):
    """A TestClient over the application."""

    with keyed_client(app) as test_client:
        yield test_client
