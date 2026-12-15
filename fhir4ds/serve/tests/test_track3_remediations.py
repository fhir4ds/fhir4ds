"""Track 3 Serve HTTP surface remediation regression tests (v0.0.30).

Covers:
* REV-001 / QA-D13-001: ``POST /Patient/{id}/$summary`` watchdog timeout -> 408.
* QA-D13-002: ``$bulk-publish`` manifest and NDJSON exclude fully-tombstoned types (-> 404).
* QA-D13-003: ``POST /Bundle`` enforces ``reject_registry_owned`` for Library/ViewDefinition.
* QA-D13-004: runtime ``POST /ViewDefinition`` & ``POST /Library`` survive flush & restart.
* QA-D13-005 / QA-D13-007 / REV-002: ``$summary`` clean errors when ``writes_enabled=False``
  (missing/custom/unindexed ``resources``) and startup valueset warmup.
* QA-D13-006: duplicate query parameters rejected with 400.
* QA-D13-011: whitespace-only ``language``/``title`` and inverted ``periodStart > periodEnd`` -> 400.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fhir4ds.connection import create_connection
from fhir4ds.serve.app import create_app
from fhir4ds.serve.config import ServeConfig

from ._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY, keyed_client

FHIR_JSON = {"Content-Type": "application/fhir+json"}


def _make_app(tmp_path, *, connection=None, **cfg_overrides):
    con = connection or create_connection(":memory:")
    config = ServeConfig(
        admin_key=TEST_ADMIN_KEY,
        write_key=TEST_WRITE_KEY,
        publish_dir=str(tmp_path / "pub"),
        flush_autostart=False,
        **cfg_overrides,
    )
    app = create_app(config, connection=con)
    return app, con


# ------------------------------------------------------------------ REV-001 / QA-D13-001


def test_summary_watchdog_interrupts_slow_compose_with_408(tmp_path, monkeypatch):
    """REV-001 / QA-D13-001: open-tier $summary must respect query_timeout_seconds -> 408."""
    from fhir4ds.serve.routes import summary as summary_route

    app, con = _make_app(tmp_path, query_timeout_seconds=0.15)
    try:
        client = keyed_client(app)
        resp = client.post("/Patient", json={"resourceType": "Patient", "id": "p-slow"}, headers=FHIR_JSON)
        assert resp.status_code == 201, resp.text

        def slow_compose(connection, **_kwargs):
            # A genuine DuckDB query that runs long enough for the 150ms watchdog to interrupt it.
            connection.execute(
                "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 50000000) "
                "SELECT sum(n) FROM t"
            ).fetchall()
            raise AssertionError("expected watchdog to interrupt slow DuckDB query")

        monkeypatch.setattr(summary_route, "compose", slow_compose)
        t0 = time.monotonic()
        with TestClient(app) as anonymous:
            out = anonymous.post("/Patient/p-slow/$summary")
        elapsed = time.monotonic() - t0

        assert out.status_code == 408, (out.status_code, out.text)
        body = out.json()
        assert body["resourceType"] == "OperationOutcome"
        assert body["issue"][0]["code"] == "timeout"
        assert elapsed < 5.0, f"watchdog took too long: {elapsed:.2f}s"
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D13-002


def test_bulk_publish_omits_type_and_returns_404_when_all_resources_deleted(tmp_path):
    """QA-D13-002: deleting all resources of a type removes it from manifest and returns 404."""
    app, con = _make_app(tmp_path)
    try:
        client = keyed_client(app)
        assert client.post(
            "/Patient", json={"resourceType": "Patient", "id": "p1"}, headers=FHIR_JSON
        ).status_code == 201
        assert client.post(
            "/Device", json={"resourceType": "Device", "id": "d1", "status": "active"}, headers=FHIR_JSON
        ).status_code == 201
        assert client.post("/admin/flush").status_code == 200

        # Both types present before delete.
        before = client.get("/$bulk-publish").json()
        assert [entry["type"] for entry in before["output"]] == ["Device", "Patient"]
        assert client.get("/bulk-publish/Device.ndjson").status_code == 200

        # Delete the only Device and flush tombstone into a new part.
        assert client.delete("/Device/d1").status_code == 204
        assert client.post("/admin/flush").status_code == 200

        after = client.get("/$bulk-publish").json()
        assert [entry["type"] for entry in after["output"]] == ["Patient"]
        gone = client.get("/bulk-publish/Device.ndjson")
        assert gone.status_code == 404, (gone.status_code, gone.text)
        assert gone.json()["issue"][0]["code"] == "not-found"

        # Resurrecting Device restores it in manifest and NDJSON.
        assert client.put(
            "/Device/d1", json={"resourceType": "Device", "id": "d1", "status": "active"}, headers=FHIR_JSON
        ).status_code == 201
        assert client.post("/admin/flush").status_code == 200
        restored = client.get("/$bulk-publish").json()
        assert [entry["type"] for entry in restored["output"]] == ["Device", "Patient"]
        ndjson = client.get("/bulk-publish/Device.ndjson")
        assert ndjson.status_code == 200
        assert len([ln for ln in ndjson.text.splitlines() if ln.strip()]) == 1
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D13-003


@pytest.mark.parametrize(
    "method, url, resource",
    [
        ("POST", "Library", {"resourceType": "Library", "id": "lib-bypass", "status": "active"}),
        ("PUT", "Library/lib-bypass", {"resourceType": "Library", "id": "lib-bypass", "status": "active"}),
        ("DELETE", "Library/lib-bypass", None),
        (
            "POST",
            "ViewDefinition",
            {"resourceType": "ViewDefinition", "id": "vd-bypass", "resource": "Patient", "select": []},
        ),
        (
            "PUT",
            "ViewDefinition/vd-bypass",
            {"resourceType": "ViewDefinition", "id": "vd-bypass", "resource": "Patient", "select": []},
        ),
    ],
)
def test_bundle_rejects_registry_owned_types_and_rolls_back(tmp_path, method, url, resource):
    """QA-D13-003: write-tier POST /Bundle cannot bypass admin auth to write Library/ViewDefinition."""
    app, con = _make_app(tmp_path)
    try:
        # Use write key only (not admin key), matching the bypass reproducer.
        write_headers = {"X-Write-Key": TEST_WRITE_KEY, **FHIR_JSON}
        entry = {"request": {"method": method, "url": url}}
        if resource is not None:
            entry["resource"] = resource
        bundle = {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [
                {
                    "resource": {"resourceType": "Patient", "id": "p-should-rollback"},
                    "request": {"method": "POST", "url": "Patient"},
                },
                entry,
            ],
        }
        with TestClient(app) as client:
            resp = client.post("/Bundle", json=bundle, headers=write_headers)
            assert resp.status_code == 400, (resp.status_code, resp.text)
            outcome = resp.json()
            assert outcome["resourceType"] == "OperationOutcome"
            assert outcome["issue"][0]["code"] == "not-supported"

            # Verify atomicity: neither the preceding Patient nor any Library/ViewDefinition landed.
            assert client.get("/Patient/p-should-rollback").status_code == 404
            rows = con.execute(
                "SELECT resourceType FROM resources_base WHERE resourceType IN ('Library', 'ViewDefinition')"
            ).fetchall()
            assert rows == []
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D13-004


def test_runtime_viewdefinition_and_library_survive_flush_and_restart(tmp_path):
    """QA-D13-004: POST /ViewDefinition & POST /Library persist on /admin/flush with 0 resource rows."""
    pub = tmp_path / "pub"
    vd = {
        "resourceType": "ViewDefinition",
        "id": "pv-persist",
        "name": "pv_persist",
        "status": "active",
        "resource": "Patient",
        "select": [{"column": [{"name": "id", "path": "id"}]}],
    }
    lib = {
        "resourceType": "Library",
        "id": "lib-persist",
        "name": "lib_persist",
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": "U0VMRUNUIDE="}],
    }

    con1 = create_connection(":memory:")
    try:
        app1 = create_app(
            ServeConfig(
                admin_key=TEST_ADMIN_KEY,
                write_key=TEST_WRITE_KEY,
                publish_dir=str(pub),
                flush_autostart=False,
            ),
            connection=con1,
        )
        c1 = keyed_client(app1)
        assert c1.post("/ViewDefinition", json=vd, headers=FHIR_JSON).status_code == 201
        assert c1.post("/Library", json=lib, headers=FHIR_JSON).status_code == 201
        # Zero resource rows buffered; /admin/flush must still publish definition files.
        flush_resp = c1.post("/admin/flush")
        assert flush_resp.status_code == 200, flush_resp.text
        assert (pub / "viewdefinitions" / "pv-persist.json").is_file()
        assert (pub / "sqlqueries" / "lib-persist.json").is_file()
    finally:
        con1.close()

    # Clean restart from publish_dir restores both definitions.
    con2 = create_connection(":memory:")
    try:
        app2 = create_app(
            ServeConfig(
                admin_key=TEST_ADMIN_KEY,
                write_key=TEST_WRITE_KEY,
                publish_dir=str(pub),
                flush_autostart=False,
            ),
            connection=con2,
        )
        c2 = keyed_client(app2)
        got_vd = c2.get("/ViewDefinition/pv-persist")
        got_lib = c2.get("/Library/lib-persist")
        assert got_vd.status_code == 200, got_vd.text
        assert got_vd.json()["id"] == "pv-persist"
        assert got_lib.status_code == 200, got_lib.text
        assert got_lib.json()["id"] == "lib-persist"
    finally:
        con2.close()


# ------------------------------------------------- second code review (v0.0.30)
# Three defects in the definition-dirty flag: it was cleared without a
# confirmed publish, so runtime definition edits could be lost while the
# server reported clean.


def _definition_to_publish(vd_id: str) -> dict:
    return {
        "resourceType": "ViewDefinition",
        "id": vd_id,
        "name": vd_id.replace("-", "_"),
        "status": "active",
        "resource": "Patient",
        "select": [{"column": [{"name": "id", "path": "id"}]}],
    }


def test_shutdown_publishes_definitions_even_when_autostart_is_off(tmp_path):
    """M4: with flush_autostart=False and no buffered rows, a runtime definition
    made before shutdown used to be dropped with no log, because the shutdown
    publish was gated on flush_autostart."""
    pub = tmp_path / "pub"
    con = create_connection(":memory:")
    try:
        app = create_app(
            ServeConfig(
                admin_key=TEST_ADMIN_KEY,
                write_key=TEST_WRITE_KEY,
                publish_dir=str(pub),
                flush_autostart=False,
            ),
            connection=con,
        )
        with keyed_client(app) as c:
            assert (
                c.post(
                    "/ViewDefinition", json=_definition_to_publish("shutdown-pub"), headers=FHIR_JSON
                ).status_code
                == 201
            )
    finally:
        con.close()
    # Leaving the client ran the lifespan shutdown: the definition must be on disk.
    assert (pub / "viewdefinitions" / "shutdown-pub.json").is_file()


def test_failed_final_flush_keeps_definitions_dirty_and_warns(tmp_path, caplog):
    """M1: flush() does not raise on a publish failure - it re-buffers and returns
    committed=0. Shutdown cleared the dirty flag regardless, so a definition made
    before shutdown was dropped and nothing was logged."""
    pub = tmp_path / "pub"
    con = create_connection(":memory:")
    try:
        app = create_app(
            ServeConfig(
                admin_key=TEST_ADMIN_KEY,
                write_key=TEST_WRITE_KEY,
                publish_dir=str(pub),
                flush_autostart=False,
            ),
            connection=con,
        )
        # The publish store is held by the flusher (``FlushManager._store``); the
        # context's ``store`` is the resource registry, which is a different object.
        publish_store = app.state.serve.flusher._store
        original_commit = publish_store.commit

        # Make every store commit fail, for both the row flush and the
        # definition publish. Restore only AFTER shutdown has run.
        def _boom(*_a, **_k):
            raise OSError("disk full")

        publish_store.commit = _boom
        with caplog.at_level("WARNING"):
            with keyed_client(app) as c:
                assert (
                    c.post(
                        "/ViewDefinition", json=_definition_to_publish("lost-def"), headers=FHIR_JSON
                    ).status_code
                    == 201
                )
                # Buffer a resource row too, so the shutdown path takes the
                # row-flush branch rather than the definition-only one.
                assert (
                    c.post(
                        "/Patient",
                        json={"resourceType": "Patient", "id": "p-shutdown"},
                        headers=FHIR_JSON,
                    ).status_code
                    in (200, 201)
                )
        publish_store.commit = original_commit
        # A LocalDirStore writes staged files directly (there is no separate
        # upload step), so "the file is absent" is NOT an observable here. What
        # the fix guarantees is that the loss is REPORTED and that the store is
        # still marked dirty rather than claiming a clean publish.
        assert app.state.serve.store.dirty is True
        assert any(
            "definition state was not published" in rec.getMessage() for rec in caplog.records
        ), [rec.getMessage() for rec in caplog.records]
    finally:
        con.close()


def test_admin_flush_does_not_mask_a_failed_row_flush(tmp_path):
    """M2: when the row flush failed (committed=0, rows re-buffered), /admin/flush
    still published definition state and then cleared last_error, so /health
    reported clean while unpublished rows sat in the buffer."""
    pub = tmp_path / "pub"
    con = create_connection(":memory:")
    try:
        app = create_app(
            ServeConfig(
                admin_key=TEST_ADMIN_KEY,
                write_key=TEST_WRITE_KEY,
                publish_dir=str(pub),
                flush_autostart=False,
            ),
            connection=con,
        )
        flusher = app.state.serve.flusher
        with keyed_client(app) as c:
            assert (
                c.post(
                    "/ViewDefinition", json=_definition_to_publish("masked-def"), headers=FHIR_JSON
                ).status_code
                == 201
            )
            assert (
                c.post(
                    "/Patient",
                    json={"resourceType": "Patient", "id": "p-masked"},
                    headers=FHIR_JSON,
                ).status_code
                in (200, 201)
            )
            # Fail only the row publish; definition state would publish fine.
            original_publish = flusher._publish

            def _fail_rows(rows):
                raise OSError("hub unreachable")

            flusher._publish = _fail_rows
            try:
                resp = c.post("/admin/flush")
            finally:
                flusher._publish = original_publish
            assert resp.status_code == 200, resp.text
            body = resp.json()
            # The failure is still visible and the rows are still pending.
            assert body["committed"] == 0, body
            assert body["pending"] > 0, body
            assert body["last_error"] and "OSError" in body["last_error"], body
            assert app.state.serve.store.dirty is True
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D13-005 / QA-D13-007


def test_summary_handles_uninitialized_custom_and_missing_patient_ref_cleanly(tmp_path):
    """QA-D13-005: no 500 CatalogException/BinderException when writes_enabled=False."""
    # Case 1: writes_enabled=False, no resources table -> 404
    con1 = create_connection(":memory:")
    try:
        app1 = create_app(ServeConfig(writes_enabled=False), connection=con1)
        with TestClient(app1) as client:
            r1 = client.post("/Patient/p1/$summary")
            assert r1.status_code == 404, (r1.status_code, r1.text)
            assert r1.json()["resourceType"] == "OperationOutcome"
    finally:
        con1.close()

    # Case 2: writes_enabled=False, custom source_table -> 422
    con2 = create_connection(":memory:")
    try:
        con2.execute("CREATE TABLE custom_fhir (id VARCHAR, resourceType VARCHAR, resource JSON)")
        app2 = create_app(
            ServeConfig(writes_enabled=False, source_table="custom_fhir"), connection=con2
        )
        with TestClient(app2) as client:
            r2 = client.post("/Patient/p1/$summary")
            assert r2.status_code == 422, (r2.status_code, r2.text)
            assert r2.json()["resourceType"] == "OperationOutcome"
    finally:
        con2.close()

    # Case 3: writes_enabled=False, resources exists without patient_ref -> 422
    con3 = create_connection(":memory:")
    try:
        con3.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
        app3 = create_app(ServeConfig(writes_enabled=False), connection=con3)
        with TestClient(app3) as client:
            r3 = client.post("/Patient/p1/$summary")
            assert r3.status_code == 422, (r3.status_code, r3.text)
            assert r3.json()["resourceType"] == "OperationOutcome"
            assert "patient_ref" in r3.json()["issue"][0]["diagnostics"]
    finally:
        con3.close()


def test_startup_warms_ips_valuesets_so_anonymous_summary_does_not_mutate_valueset_codes(tmp_path):
    """REV-002 / QA-D13-007: create_app warms valueset_codes at boot, not on anonymous $summary."""
    app, con = _make_app(tmp_path)
    try:
        # Immediately after create_app, valueset_codes is already populated.
        boot_count = con.execute("SELECT count(*) FROM valueset_codes").fetchone()[0]
        assert boot_count > 0

        client = keyed_client(app)
        assert client.post(
            "/Patient", json={"resourceType": "Patient", "id": "p-warm"}, headers=FHIR_JSON
        ).status_code == 201
        with TestClient(app) as anonymous:
            resp = anonymous.post("/Patient/p-warm/$summary")
            assert resp.status_code == 200, resp.text
        after_count = con.execute("SELECT count(*) FROM valueset_codes").fetchone()[0]
        assert after_count == boot_count
    finally:
        con.close()


# ------------------------------------------------------------------ QA-D13-006 / QA-D13-011


@pytest.mark.parametrize(
    "query",
    [
        "?periodStart=2020-01-01&periodStart=not-a-date",
        "?periodStart=2020-01-01&periodStart=2021-01-01",
        "?language=en-US&language=de-DE",
        "?language=%20%20%20",
        "?title=%20%20%20",
        "?language=",
        "?title=",
        "?periodStart=2025-01-01&periodEnd=2020-01-01",
        "?periodStart=2025&periodEnd=2024",
    ],
)
def test_summary_rejects_duplicate_whitespace_and_inverted_params_with_400(tmp_path, query):
    """QA-D13-006 & QA-D13-011: duplicate query params, blank language/title, inverted period -> 400."""
    app, con = _make_app(tmp_path)
    try:
        client = keyed_client(app)
        assert client.post(
            "/Patient", json={"resourceType": "Patient", "id": "p-val"}, headers=FHIR_JSON
        ).status_code == 201
        with TestClient(app) as anonymous:
            resp = anonymous.post(f"/Patient/p-val/$summary{query}")
        assert resp.status_code == 400, (query, resp.status_code, resp.text)
        assert resp.json()["resourceType"] == "OperationOutcome"
    finally:
        con.close()


def test_duplicate_query_parameter_rejected_on_viewdefinition_run(tmp_path):
    """QA-D13-006: duplicate _limit in query string is rejected with 400 (never silently dropped)."""
    app, con = _make_app(tmp_path)
    try:
        client = keyed_client(app)
        vd = {
            "resourceType": "ViewDefinition",
            "id": "v-dup",
            "name": "v_dup",
            "status": "active",
            "resource": "Patient",
            "select": [{"column": [{"name": "id", "path": "id"}]}],
        }
        assert client.post("/ViewDefinition", json=vd, headers=FHIR_JSON).status_code == 201
        resp = client.post("/ViewDefinition/v-dup/$run?_limit=1&_limit=notanint")
        assert resp.status_code == 400, (resp.status_code, resp.text)
        assert resp.json()["resourceType"] == "OperationOutcome"
    finally:
        con.close()
