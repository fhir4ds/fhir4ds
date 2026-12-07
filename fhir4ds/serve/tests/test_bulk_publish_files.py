"""The SMART Scheduling Links half of ``$bulk-publish``: manifest and type files.

The guide that owns the ``$bulk-publish`` convention is **HL7 SMART Scheduling
Links 1.0.0**, so these tests name the clause each behaviour implements:

* manifest field table (``transactionTime``, ``request``, ``output[]``,
  ``error[]``) — specification.html, "Manifest File"
* §sched-1 — ``transactionTime``/``request`` timestamps and URL shape
* §sched-2 — the manifest body is the same with no ``Accept`` and ``application/json``
* §sched-3 — a type file's body is the same with no ``Accept`` and ``application/fhir+ndjson``
* §sched-5 — ``Cache-Control: max-age=<seconds>``
* §sched-9 — the feed is public: no key, no token
* §sched-11 — an ``output`` entry's URL serves only its own type

Runs against a fresh in-memory DuckDB and a ``LocalDirStore``, so no token and
no Hub. The Hub-backed path is ``test_store_hf.py`` (skipped without a token).
"""

from __future__ import annotations

import json
import re

import duckdb
import pytest
from fastapi.testclient import TestClient

from fhir4ds.serve.app import create_app
from fhir4ds.serve.config import ServeConfig

from ._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY, keyed_client

FHIR_JSON = {"Content-Type": "application/fhir+json"}

#: FHIR ``instant``, which §sched-1 pins for ``transactionTime``.
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


@pytest.fixture()
def publish_dir(tmp_path):
    return tmp_path / "publish"


@pytest.fixture()
def app_connection():
    con = duckdb.connect()
    try:
        yield con
    finally:
        con.close()


@pytest.fixture()
def app(publish_dir, app_connection):
    return create_app(
        ServeConfig(
            admin_key=TEST_ADMIN_KEY,
            write_key=TEST_WRITE_KEY,
            publish_dir=str(publish_dir),
            flush_autostart=False,
        ),
        connection=app_connection,
    )


@pytest.fixture()
def client(app):
    return keyed_client(app)


def patient(resource_id: str) -> dict:
    return {"resourceType": "Patient", "id": resource_id, "active": True}


def slot(resource_id: str) -> dict:
    return {"resourceType": "Slot", "id": resource_id, "status": "free"}


def schedule(resource_id: str) -> dict:
    return {"resourceType": "Schedule", "id": resource_id, "active": True}


def seed(client, *resources, flush: bool = True) -> None:
    """POST resources of several types, then publish them in one part."""
    for resource in resources:
        response = client.post(
            f"/{resource['resourceType']}", json=resource, headers=FHIR_JSON
        )
        assert response.status_code == 201, response.text
    if flush:
        assert client.post("/admin/flush").status_code == 200


def ndjson_lines(response) -> list[dict]:
    """The body as parsed NDJSON lines (one resource per line)."""
    text = response.text
    assert text.endswith("\n") or text == "", "every NDJSON line ends with a newline"
    return [json.loads(line) for line in text.splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# The manifest (specification.html "Manifest File")
# ---------------------------------------------------------------------------


def test_manifest_lists_one_entry_per_published_resource_type(client):
    """An ``output`` entry per type present in the store — §sched-11's unit."""
    seed(client, patient("p1"), slot("s1"), schedule("sc1"), slot("s2"))

    manifest = client.get("/$bulk-publish").json()

    assert [entry["type"] for entry in manifest["output"]] == [
        "Patient",
        "Schedule",
        "Slot",
    ], "one entry per resource type, sorted"
    for entry in manifest["output"]:
        assert entry["url"].endswith(f"/bulk-publish/{entry['type']}.ndjson"), entry


def test_manifest_of_an_empty_store_has_an_empty_output(client):
    """Nothing published means nothing advertised — not a stale or file:// URL."""
    manifest = client.get("/$bulk-publish").json()

    assert manifest["output"] == []
    assert manifest["error"] == []


def test_manifest_request_is_the_manifest_url_string(client):
    """``request`` is a URL **string** in this spec (Bulk Data's object is not)."""
    manifest = client.get("/$bulk-publish").json()

    assert isinstance(manifest["request"], str), manifest["request"]
    assert manifest["request"] == "http://testserver/$bulk-publish"


def test_manifest_transaction_time_is_an_instant_sched_1(client):
    """§sched-1: at least to the second, with a timezone offset."""
    manifest = client.get("/$bulk-publish").json()

    assert INSTANT.match(manifest["transactionTime"]), manifest["transactionTime"]


def test_manifest_has_no_requires_access_token(client):
    """This spec's field table has no ``requiresAccessToken`` (that is Bulk Data)."""
    manifest = client.get("/$bulk-publish").json()

    assert "requiresAccessToken" not in manifest
    assert set(manifest) == {"transactionTime", "request", "output", "error"}


def test_manifest_error_is_an_empty_array(client):
    """The field table requires ``error``; nothing failed, so it is empty."""
    assert client.get("/$bulk-publish").json()["error"] == []


def test_manifest_body_is_identical_without_accept_and_with_json_sched_2(client):
    """§sched-2: no ``Accept`` and ``Accept: application/json`` agree byte for byte."""
    seed(client, patient("p1"), slot("s1"))

    without_accept = client.get("/$bulk-publish")
    with_json = client.get("/$bulk-publish", headers={"Accept": "application/json"})

    assert without_accept.status_code == with_json.status_code == 200
    assert without_accept.content == with_json.content
    assert with_json.headers["content-type"].startswith("application/json")


def test_manifest_urls_honour_a_tls_terminating_proxy(client):
    """A proxy's ``X-Forwarded-*`` decides the URLs, or https pages break."""
    seed(client, slot("s1"))

    manifest = client.get(
        "/$bulk-publish",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "api.example.org",
        },
    ).json()

    assert manifest["request"] == "https://api.example.org/$bulk-publish"
    assert manifest["output"][0]["url"] == (
        "https://api.example.org/bulk-publish/Slot.ndjson"
    )


# ---------------------------------------------------------------------------
# The type files (§sched-3, §sched-9, §sched-11)
# ---------------------------------------------------------------------------


def test_type_file_holds_only_that_type(client):
    """§sched-11: a client fetches one type per URL and must not get others."""
    seed(client, patient("p1"), slot("s1"), patient("p2"), slot("s2"), slot("s3"))

    response = client.get("/bulk-publish/Patient.ndjson")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/fhir+ndjson")
    resources = ndjson_lines(response)
    assert {resource["resourceType"] for resource in resources} == {"Patient"}
    assert {resource["id"] for resource in resources} == {"p1", "p2"}


def test_type_file_body_is_identical_without_accept_and_with_ndjson_sched_3(client):
    """§sched-3: no ``Accept`` and ``Accept: application/fhir+ndjson`` agree."""
    seed(client, slot("s1"), slot("s2"))

    without_accept = client.get("/bulk-publish/Slot.ndjson")
    with_ndjson = client.get(
        "/bulk-publish/Slot.ndjson", headers={"Accept": "application/fhir+ndjson"}
    )

    assert without_accept.status_code == with_ndjson.status_code == 200
    assert without_accept.content == with_ndjson.content
    assert len(ndjson_lines(with_ndjson)) == 2


def test_type_file_skips_tombstones(client):
    """A deleted resource is not published: a client has no tombstone concept."""
    seed(client, patient("p1"), patient("p2"), flush=False)
    assert client.delete("/Patient/p1").status_code == 204
    assert client.post("/admin/flush").status_code == 200

    resources = ndjson_lines(client.get("/bulk-publish/Patient.ndjson"))

    assert [resource["id"] for resource in resources] == ["p2"]


def test_type_file_serves_the_latest_version_of_an_amended_resource(client):
    """Parts are an append-only log; the feed is a set of resources, not a log."""
    seed(client, slot("s1"), flush=False)
    amended = dict(slot("s1"), status="busy")
    assert client.put("/Slot/s1", json=amended, headers=FHIR_JSON).status_code == 200
    assert client.post("/admin/flush").status_code == 200

    resources = ndjson_lines(client.get("/bulk-publish/Slot.ndjson"))

    assert len(resources) == 1, "two versions of one id are one resource"
    assert resources[0]["status"] == "busy"


def test_feed_needs_no_key_sched_9(client):
    """§sched-9: public endpoints — no write key, no admin key, no token."""
    seed(client, patient("p1"), slot("s1"))

    with TestClient(client.app) as anonymous:
        manifest = anonymous.get("/$bulk-publish")
        type_file = anonymous.get("/bulk-publish/Patient.ndjson")

    assert manifest.status_code == 200
    assert type_file.status_code == 200
    assert len(ndjson_lines(type_file)) == 1


def test_feed_sets_cache_control_sched_5(client):
    """§sched-5: ``Cache-Control: max-age=<seconds>`` on the feed."""
    seed(client, patient("p1"))

    manifest = client.get("/$bulk-publish")
    type_file = client.get("/bulk-publish/Patient.ndjson")

    for response in (manifest, type_file):
        assert re.fullmatch(r"max-age=\d+", response.headers["cache-control"]), response.headers


# ---------------------------------------------------------------------------
# Error boundaries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/bulk-publish/patient.ndjson",  # a type is capitalised
        "/bulk-publish/Patient.extra.ndjson",  # not a type name at all
        "/bulk-publish/1Patient.ndjson",  # a type never starts with a digit
        "/bulk-publish/Patient%20.ndjson",  # nor carries a space
    ],
)
def test_a_non_resource_type_name_is_a_typed_400(client, path):
    """A client picks a type; it can never steer the route at a file."""
    seed(client, patient("p1"))

    response = client.get(path)

    assert response.status_code == 400, response.text
    outcome = response.json()
    assert outcome["resourceType"] == "OperationOutcome"
    assert outcome["issue"][0]["expression"] == ["type"]


def test_an_absent_resource_type_is_a_typed_404(client):
    """A well-formed type the store does not carry is a 404, not an empty 200."""
    seed(client, patient("p1"))

    response = client.get("/bulk-publish/Observation.ndjson")

    assert response.status_code == 404, response.text
    issue = response.json()["issue"][0]
    assert issue["code"] == "not-found"
    assert issue["expression"] == ["type"], "the 404 is about the type, not a path"


def test_a_type_file_before_any_flush_is_a_404(client):
    """Writes are buffered, so nothing is published until a flush."""
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)

    assert client.get("/$bulk-publish").json()["output"] == []
    response = client.get("/bulk-publish/Patient.ndjson")
    assert response.status_code == 404
    assert response.json()["issue"][0]["expression"] == ["type"]


def test_an_unreadable_part_is_a_typed_422_not_a_truncated_body(client, publish_dir):
    """The ``LIMIT 0`` bind runs before the body starts, so a bad part is a status."""
    seed(client, patient("p1"))
    part = next((publish_dir / "resources").rglob("part-*.parquet"))
    part.write_bytes(b"this is not parquet")

    response = client.get("/bulk-publish/Patient.ndjson")

    assert response.status_code == 422, response.text
    assert response.json()["issue"][0]["expression"] == ["type"]
    # The manifest survives a damaged part: one unreadable part is not evidence
    # that the other types are gone (it warns and skips it).
    assert client.get("/$bulk-publish").status_code == 200


def test_probe_type_stream_refuses_an_empty_store():
    """The helper guards its own contract, independent of the route's 404."""
    from fhir4ds.serve import bulk_publish
    from fhir4ds.serve.errors import ServeError

    with pytest.raises(ServeError) as caught:
        bulk_publish.probe_type_stream([], "Patient")

    assert caught.value.status_code == 422
