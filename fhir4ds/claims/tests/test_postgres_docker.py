"""Docker-Postgres end-to-end test (AMUX-314, Joel 2026-12-19).

Spins up a throwaway Postgres container, loads the synthetic claims fixture
into it, and proves the Postgres provider produces the same resources as the
CSV provider. Skips (never fails) when Docker is unavailable or the env opt-
out is set (FHIR4DS_CLAIMS_PG_TEST=0).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

from .fixtures import TABLES, mapping_dict, write_csvs

pytestmark = pytest.mark.integration

_CONTAINER = "fhir4ds-claims-pg-test"
_PASSWORD = "testpass"
_DATABASE = "claims"
_IMAGE = "postgres:16-alpine"


def _docker_available() -> bool:
    if os.environ.get("FHIR4DS_CLAIMS_PG_TEST", "1") == "0":
        return False
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "info"],
        capture_output=True,
    ).returncode == 0


def _wait_for_port(host: str, port: int, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2):
                return
        except OSError:
            time.sleep(1.0)
    raise RuntimeError(f"postgres did not open {host}:{port} within {timeout}s")


@pytest.fixture(scope="module")
def postgres_conn():
    if not _docker_available():
        pytest.skip("Docker not available or FHIR4DS_CLAIMS_PG_TEST=0")
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            _CONTAINER,
            "-e",
            f"POSTGRES_PASSWORD={_PASSWORD}",
            "-e",
            f"POSTGRES_DB={_DATABASE}",
            "-p",
            "127.0.0.1::5432",
            _IMAGE,
        ],
        check=True,
        capture_output=True,
    )
    try:
        port = int(
            subprocess.run(
                ["docker", "port", _CONTAINER, "5432/tcp"],
                check=True,
                capture_output=True,
                text=True,
            )
            .stdout.strip()
            .splitlines()[0]
            .rsplit(":", 1)[1]
        )
        _wait_for_port("127.0.0.1", port)
        # wait until postgres accepts connections
        for _ in range(60):
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    _CONTAINER,
                    "pg_isready",
                    "-U",
                    "postgres",
                    "-d",
                    _DATABASE,
                ],
                capture_output=True,
            )
            if probe.returncode == 0:
                break
            time.sleep(1.0)
        yield f"host=127.0.0.1 port={port} dbname={_DATABASE} user=postgres password={_PASSWORD}"
    finally:
        subprocess.run(["docker", "rm", "-f", _CONTAINER], capture_output=True)


def _load_fixture(conn_string: str, tmp_path: Path) -> None:
    import duckdb

    csv_paths = write_csvs(tmp_path / "csv")
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{conn_string}' AS pgload (TYPE postgres)")
        for table, path in csv_paths.items():
            con.execute(
                f"CREATE TABLE pgload.{table} AS SELECT * FROM read_csv_auto('{path}')"
            )
        con.execute("DETACH pgload")
    finally:
        con.close()


def test_postgres_provider_matches_csv(postgres_conn, tmp_path):
    import duckdb

    from fhir4ds.claims.convert import convert_tables
    from fhir4ds.claims.mapping import mapping_from_dict
    from fhir4ds.claims.sources import fetch_tables, provider_from_spec

    _load_fixture(postgres_conn, tmp_path)

    csv_paths = write_csvs(tmp_path / "csv2")
    csv_mapping = mapping_from_dict(
        mapping_dict({"type": "csv", "tables": csv_paths})
    )
    pg_mapping = mapping_from_dict(
        mapping_dict(
            {
                "type": "postgres",
                "connection": postgres_conn,
                "tables": {t: t for t in TABLES},
            }
        )
    )

    con = duckdb.connect()
    csv_rows = fetch_tables(con, provider_from_spec(csv_mapping.source), csv_mapping)
    pg_rows = fetch_tables(con, provider_from_spec(pg_mapping.source), pg_mapping)

    assert json.dumps(csv_rows, sort_keys=True, default=str) == json.dumps(
        pg_rows, sort_keys=True, default=str
    )

    csv_result = convert_tables(csv_rows, csv_mapping)
    pg_result = convert_tables(pg_rows, pg_mapping)
    assert (
        json.dumps([json.dumps(r, sort_keys=True) for r in csv_result.resources])
        == json.dumps([json.dumps(r, sort_keys=True) for r in pg_result.resources])
    )
