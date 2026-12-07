"""FHIR Bulk Data ``$export`` to the letter of the IG (v3.0.0, STU 3).

Every test names the clause it pins, from
https://hl7.org/fhir/uv/bulkdata/export.html and the FHIR R4 asynchronous
request pattern (http://hl7.org/fhir/R4/async.html). The surface this replaces —
``GET /$bulk-publish`` and ``GET /$bulk-publish-output/<path>`` — is not in any
IG, and :func:`test_the_non_spec_bulk_publish_routes_are_gone` is the pin that it
stays gone.
"""

from __future__ import annotations

import json
import threading
import time

import duckdb
import pytest
from fastapi.testclient import TestClient

from fhir4ds.serve import versioning
from fhir4ds.serve.app import create_app
from fhir4ds.serve.config import ServeConfig

from ._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY, keyed_client

FHIR_JSON = {"Content-Type": "application/fhir+json"}
NDJSON = "application/fhir+ndjson"


@pytest.fixture()
def connection():
    con = duckdb.connect()
    try:
        yield con
    finally:
        con.close()


@pytest.fixture()
def app(tmp_path, connection):
    return create_app(
        ServeConfig(
            admin_key=TEST_ADMIN_KEY,
            write_key=TEST_WRITE_KEY,
            publish_dir=str(tmp_path / "publish"),
            flush_autostart=False,
        ),
        connection=connection,
    )


@pytest.fixture()
def client(app):
    """A client holding the write key (needed to create test resources)."""
    return keyed_client(app)


@pytest.fixture()
def anonymous(app):
    """A client with no key at all — the Bulk Data client of the IG."""
    return TestClient(app)


def patient(resource_id: str, family: str = "Smith") -> dict:
    return {"resourceType": "Patient", "id": resource_id, "name": [{"family": family}]}


def observation(resource_id: str) -> dict:
    return {"resourceType": "Observation", "id": resource_id, "status": "final"}


def write(client, resource: dict) -> None:
    response = client.post(
        f"/{resource['resourceType']}", json=resource, headers=FHIR_JSON
    )
    assert response.status_code == 201, response.text


def poll(client, location: str, *, timeout: float = 20.0) -> object:
    """Poll a status URL until it answers something other than 202."""
    path = location.split("testserver", 1)[-1]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(path)
        if response.status_code != 202:
            return response
        time.sleep(0.01)
    raise AssertionError("the export never left the in-progress state")


def manifest(client, *, query: str = "") -> dict:
    kickoff = client.get(f"/$export{query}")
    assert kickoff.status_code == 202, kickoff.text
    response = poll(client, kickoff.headers["content-location"])
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Kick-off (export.html, "Bulk Data Kick-off Request" / "Response - Success")
# ---------------------------------------------------------------------------


def test_kickoff_is_202_with_an_absolute_polling_location(client):
    """export.html, Response - Success: "HTTP Status Code of 202 Accepted" and a
    "Content-Location header with the absolute URL of an endpoint for subsequent
    status requests (polling location)".
    """
    response = client.get("/$export")

    assert response.status_code == 202
    location = response.headers["content-location"]
    assert location.startswith("http://testserver/$export-status/")
    assert location.rsplit("/", 1)[-1]
    # async.html: "Optionally an X-Progress header with a text description".
    assert response.headers["x-progress"]
    assert len(response.headers["x-progress"]) < 100
    # No manifest in the kick-off: that belongs to the status response.
    assert response.content == b""


def test_kickoff_echoes_preference_applied_for_respond_async(client):
    """export.html, Headers: with `Prefer: respond-async` and server support,
    "the server SHALL return the header Preference-Applied"."""
    response = client.get("/$export", headers={"Prefer": "respond-async"})

    assert response.status_code == 202
    assert "respond-async" in response.headers["preference-applied"]


def test_post_kickoff_reads_parameters_from_the_parameters_body(client):
    """export.html: "A server SHALL support GET requests and MAY support POST
    requests that supply parameters using the FHIR Parameters Resource"."""
    write(client, patient("p1"))
    write(client, observation("o1"))

    response = client.post(
        "/$export",
        headers=FHIR_JSON,
        json={
            "resourceType": "Parameters",
            "parameter": [
                {"name": "_type", "valueString": "Observation"},
                {"name": "_outputFormat", "valueString": "ndjson"},
            ],
        },
    )

    assert response.status_code == 202, response.text
    body = poll(client, response.headers["content-location"]).json()
    assert [entry["type"] for entry in body["output"]] == ["Observation"]
    # export.html, `request`: "In the case of a POST request, this URL will not
    # include the request parameters."
    assert body["request"] == "http://testserver/$export"


def test_repeated_type_parameters_are_one_comma_delimited_list(client):
    """export.html, Kick-off: "A client MAY repeat kick-off parameters that
    accept comma delimited values ... The server SHALL treat the values provided
    as if they were comma delimited values within a single instance"."""
    write(client, patient("p1"))
    write(client, observation("o1"))

    body = manifest(client, query="?_type=Patient&_type=Observation")

    assert {entry["type"] for entry in body["output"]} == {"Patient", "Observation"}


# ---------------------------------------------------------------------------
# Status (export.html, "Response - In-Progress Status" / "Response - Complete
# Status")
# ---------------------------------------------------------------------------


def test_status_is_202_with_progress_then_200_with_the_manifest(app, client, monkeypatch):
    """export.html, In-Progress: "202 Accepted" plus an optional "X-Progress"
    header; Complete: "HTTP status of 200 OK" with the manifest body."""
    write(client, patient("p1"))
    manager = app.state.serve.exports
    started = threading.Event()
    release = threading.Event()
    original = manager._write_type

    def blocking(cursor, job, resource_type):
        started.set()
        assert release.wait(10), "the test never released the export worker"
        return original(cursor, job, resource_type)

    monkeypatch.setattr(manager, "_write_type", blocking)

    kickoff = client.get("/$export")
    assert kickoff.status_code == 202
    location = kickoff.headers["content-location"]
    assert started.wait(10), "the export worker never started"

    running = client.get(location.split("testserver", 1)[-1])
    assert running.status_code == 202
    assert running.headers["x-progress"]
    assert len(running.headers["x-progress"]) < 100

    release.set()
    complete = poll(client, location)
    assert complete.status_code == 200
    assert complete.headers["content-type"].startswith("application/json")
    # export.html, Complete Status: "The server SHOULD return an Expires header".
    assert complete.headers["expires"]


def test_complete_manifest_carries_exactly_the_ig_fields(client):
    """export.html, "Response - Output Manifest": `transactionTime` (required,
    FHIR instant), `request` (required), `requiresAccessToken` (required),
    `output` (required) and `error` (required)."""
    write(client, patient("p1"))

    response = client.get("/$export?_type=Patient")
    complete = poll(client, response.headers["content-location"])
    body = complete.json()

    assert set(body) == {
        "transactionTime",
        "request",
        "requiresAccessToken",
        "output",
        "error",
    }
    # "The full URL of the original Bulk Data kick-off request."
    assert body["request"] == "http://testserver/$export?_type=Patient"
    # This server has no OAuth surface, so the files are capability URLs.
    assert body["requiresAccessToken"] is False
    # export.html: "If there are no relevant messages, the server SHOULD return
    # an empty array."
    assert body["error"] == []
    assert versioning_instant(body["transactionTime"])
    entry = body["output"][0]
    assert entry["type"] == "Patient"
    assert entry["url"].startswith("http://testserver/export/")
    assert entry["count"] == 1


def versioning_instant(text: str) -> bool:
    """True when ``text`` is a FHIR instant (date, time and a time zone)."""
    return (
        isinstance(text, str)
        and text.endswith("Z")
        and text.count("T") == 1
        and text.count(":") == 2
    )


# ---------------------------------------------------------------------------
# Output files (export.html, "Bulk Data Output File Request" / "Bulk Data
# Output File Organization")
# ---------------------------------------------------------------------------


def test_there_is_one_file_per_resource_type_and_each_holds_one_type(client):
    """export.html, Output File Organization: "When the organizeOutputBy kickoff
    parameter is not populated, each output file SHALL contain resources of only
    one type"."""
    write(client, patient("p1"))
    write(client, patient("p2"))
    write(client, observation("o1"))

    body = manifest(client)

    types = [entry["type"] for entry in body["output"]]
    assert types == ["Observation", "Patient"], "one entry per type, sorted"
    counts = {entry["type"]: entry["count"] for entry in body["output"]}
    assert counts == {"Observation": 1, "Patient": 2}

    for entry in body["output"]:
        lines = [
            json.loads(line)
            for line in client.get(entry["url"].split("testserver", 1)[-1]).text.splitlines()
        ]
        assert {line["resourceType"] for line in lines} == {entry["type"]}


def test_output_file_is_ndjson_with_one_resource_per_line(client):
    """export.html, Response - Success: "Content-Type header that matches the
    file format being delivered. For files in NDJSON format, SHALL be
    application/fhir+ndjson" and a body of "FHIR resources in newline delimited
    json"."""
    write(client, patient("p1", family="Chalmers"))
    write(client, patient("p2"))

    entry = manifest(client)["output"][0]
    response = client.get(entry["url"].split("testserver", 1)[-1])

    assert response.status_code == 200
    assert response.headers["content-type"] == NDJSON
    lines = response.text.splitlines()
    assert len(lines) == entry["count"] == 2
    resources = [json.loads(line) for line in lines]
    assert [resource["id"] for resource in resources] == ["p1", "p2"]
    assert resources[0]["name"] == [{"family": "Chalmers"}]
    # A file is a file, not an operation: no `$` anywhere in its URL.
    assert "$" not in entry["url"]


def test_output_urls_are_plain_paths_the_server_serves(client):
    """A "plain path" is the point: only real operations carry a `$`."""
    write(client, patient("p1"))
    entry = manifest(client)["output"][0]

    assert entry["url"].startswith("http://testserver/export/")
    assert entry["url"].endswith("/Patient.ndjson")


def test_an_unknown_output_file_is_a_typed_404(client):
    """The route names a resource type, never a path; anything else is 404."""
    write(client, patient("p1"))
    kickoff = client.get("/$export")
    job_id = kickoff.headers["content-location"].rsplit("/", 1)[-1]
    poll(client, kickoff.headers["content-location"])

    for name in ("Bogus.ndjson", "Patient.json", "../../etc/passwd"):
        response = client.get(f"/export/{job_id}/{name}")
        assert response.status_code == 404, name
        assert response.json()["resourceType"] == "OperationOutcome"


# ---------------------------------------------------------------------------
# Parameter handling (OperationDefinition-export)
# ---------------------------------------------------------------------------


def test_type_filters_the_export_and_an_unknown_type_is_a_400_naming_it(client):
    """export.html, `_type`: "The response SHALL be filtered to only include
    resources of the specified resource types(s)" and, for a type the server
    does not support, "the server SHOULD return details via a FHIR
    OperationOutcome resource in an error response"."""
    write(client, patient("p1"))
    write(client, observation("o1"))

    filtered = manifest(client, query="?_type=Observation")
    assert [entry["type"] for entry in filtered["output"]] == ["Observation"]

    response = client.get("/$export?_type=NotAResourceType")
    assert response.status_code == 400
    issue = response.json()["issue"][0]
    assert "NotAResourceType" in issue["diagnostics"]
    assert issue["code"] == "not-supported"


def test_output_format_accepts_the_three_spellings_and_refuses_the_rest(client):
    """export.html, `_outputFormat`: "The server SHALL accept the full content
    type of application/fhir+ndjson as well as the abbreviated representations
    application/ndjson and ndjson"."""
    # Both wire spellings of the full type: a raw `+` (what curl examples send,
    # which the query-string decoder reads as a space) and `%2B` (what a
    # parameter-encoding client sends).
    for value in (
        "application/fhir+ndjson",
        "application%2Ffhir%2Bndjson",
        "application/ndjson",
        "ndjson",
    ):
        assert client.get(f"/$export?_outputFormat={value}").status_code == 202, value

    for value in ("application/xml", "text/csv", "application/fhir+xml"):
        response = client.get(f"/$export?_outputFormat={value}")
        assert response.status_code == 400, value
        assert response.json()["issue"][0]["code"] == "not-supported"


def test_since_limits_the_export_to_resources_changed_after_the_instant(
    connection, client
):
    """export.html, `_since`: "Resources will be included in the response if
    their state has changed after the supplied time (e.g., if
    Resource.meta.lastUpdated is later than the supplied _since time)"."""
    _seed(connection, "Patient", "old", "2020-01-01T00:00:00Z", seq=1)
    _seed(connection, "Patient", "new", "2026-01-01T00:00:00Z", seq=2)

    everything = _output_ids(client, manifest(client))
    assert everything == {"old", "new"}, "no _since exports everything"

    filtered = manifest(client, query="?_since=2025-01-01T00:00:00Z")
    assert _output_ids(client, filtered) == {"new"}


def test_a_malformed_since_is_a_400(client):
    """`_since` is declared as a FHIR instant; "yesterday" is not one."""
    response = client.get("/$export?_since=yesterday")

    assert response.status_code == 400
    assert "_since" in response.json()["issue"][0]["diagnostics"]


@pytest.mark.parametrize(
    "query",
    [
        "?_elements=id",
        "?_typeFilter=Observation%3Fstatus%3Dfinal",
        "?organizeOutputBy=Patient",
        "?includeAssociatedData=LatestProvenanceResources",
        "?_until=2030-01-01T00:00:00Z",
    ],
)
def test_unsupported_parameters_are_refused_rather_than_ignored(client, query):
    """export.html requires an error (not a silent no-op) for every parameter a
    server cannot honour: "_elements"/"_typeFilter"/"organizeOutputBy"/
    "includeAssociatedData" each say a server that cannot support it "SHOULD
    return an error and FHIR OperationOutcome resource so the client can
    re-submit a request" without it."""
    response = client.get(f"/$export{query}")

    assert response.status_code == 400
    issue = response.json()["issue"][0]
    assert issue["code"] == "not-supported"
    assert query.split("=")[0].lstrip("?") in issue["diagnostics"]


# ---------------------------------------------------------------------------
# Cancel (export.html, "Bulk Data Delete Request")
# ---------------------------------------------------------------------------


def test_delete_cancels_the_job_and_the_polling_location_then_404s(client):
    """export.html, Bulk Data Delete Request: `DELETE [polling content
    location]` answers "202 Accepted", and afterwards "when subsequent requests
    are made to the polling location, the server SHALL return a 404 Not Found
    error"."""
    write(client, patient("p1"))
    kickoff = client.get("/$export")
    location = kickoff.headers["content-location"].split("testserver", 1)[-1]

    cancelled = client.delete(location)
    assert cancelled.status_code == 202

    after = client.get(location)
    assert after.status_code == 404
    assert after.json()["resourceType"] == "OperationOutcome"


# ---------------------------------------------------------------------------
# Unknown and expired jobs
# ---------------------------------------------------------------------------


def test_an_unknown_job_id_is_a_typed_404(client):
    for response in (
        client.get("/$export-status/deadbeef"),
        client.delete("/$export-status/deadbeef"),
        client.get("/export/deadbeef/Patient.ndjson"),
    ):
        assert response.status_code == 404
        assert response.json()["resourceType"] == "OperationOutcome"


def test_an_expired_export_is_gone(tmp_path, connection, client):
    """export.html, Output File Request: a client downloads "within the time
    period specified in the Expires header"; `export_ttl_seconds` is that
    period, and both the status and the files answer 404 after it."""
    app = create_app(
        ServeConfig(
            admin_key=TEST_ADMIN_KEY,
            write_key=TEST_WRITE_KEY,
            publish_dir=str(tmp_path / "publish-expiry"),
            flush_autostart=False,
            export_ttl_seconds=1,
        ),
        connection=connection,
    )
    expiring = keyed_client(app)
    write(expiring, patient("p1"))
    body = manifest(expiring)
    url = body["output"][0]["url"].split("testserver", 1)[-1]
    location = None

    kickoff = expiring.get("/$export")
    location = kickoff.headers["content-location"].split("testserver", 1)[-1]
    poll(expiring, kickoff.headers["content-location"])

    time.sleep(1.2)

    expired = expiring.get(location)
    assert expired.status_code == 404
    assert "expired" in expired.json()["issue"][0]["diagnostics"]
    assert expiring.get(url).status_code == 404


# ---------------------------------------------------------------------------
# requiresAccessToken: false  (export.html, Output File Request)
# ---------------------------------------------------------------------------


def test_output_files_download_with_no_key_at_all(app, anonymous):
    """export.html: "If the requiresAccessToken field is set to false and no
    additional authorization-related extensions are present in the manifest's
    output entry, then the output URLs SHALL be dereferenceable directly (a
    'capability URL')" — so this is an end-to-end fetch by a client that sends
    no key, not a field comparison."""
    writer = keyed_client(app)
    write(writer, patient("p1"))

    body = manifest(writer)
    assert body["requiresAccessToken"] is False

    response = anonymous.get(body["output"][0]["url"].split("testserver", 1)[-1])

    assert response.status_code == 200
    assert response.headers["content-type"] == NDJSON
    assert [json.loads(line)["id"] for line in response.text.splitlines()] == ["p1"]


def test_kickoff_and_status_need_no_key_either(app, anonymous):
    """The whole flow with no credentials: kick-off, poll, download."""
    write(keyed_client(app), patient("p1"))

    kickoff = anonymous.get("/$export")
    assert kickoff.status_code == 202
    complete = poll(anonymous, kickoff.headers["content-location"])
    assert complete.status_code == 200
    url = complete.json()["output"][0]["url"].split("testserver", 1)[-1]
    assert anonymous.get(url).status_code == 200


# ---------------------------------------------------------------------------
# Empty dataset
# ---------------------------------------------------------------------------


def test_an_empty_dataset_returns_an_empty_output_array(client):
    """export.html, `output`: "If no resources are returned from the kick-off
    request, the server SHOULD return an empty array"."""
    body = manifest(client)

    assert body["output"] == []
    assert body["error"] == []
    assert body["requiresAccessToken"] is False


# ---------------------------------------------------------------------------
# The export reads the live relation, and the dataset has no manifest
# ---------------------------------------------------------------------------


def test_export_includes_writes_that_are_not_published_yet(app, client):
    """The export answers "what does this server hold", not "what did the last
    flush publish": export.html requires "only the most recent version of any
    exported resources", which is the live latest-wins view."""
    write(client, patient("p1"))
    assert app.state.serve.flusher.pending() == 1, "the write is still buffered"

    body = manifest(client)

    assert _output_ids(client, body) == {"p1"}


def test_the_dataset_keeps_parts_readme_and_state_but_no_manifest(client, tmp_path):
    """Durability is not an API: the tree keeps the parts, the README that
    describes them and the writer state — and no manifest file, because the
    manifest is generated per export."""
    write(client, patient("p1"))
    client.post("/admin/flush")
    publish = tmp_path / "publish"

    assert list((publish / "resources").rglob("part-*.parquet"))
    assert (publish / "README.md").is_file()
    assert (publish / "meta" / "state.json").is_file()
    assert not (publish / "$bulk-publish").exists()
    assert not (publish / "publishers").exists()


# ---------------------------------------------------------------------------
# The invention is gone
# ---------------------------------------------------------------------------


def test_the_non_spec_bulk_publish_routes_are_gone(client):
    """`GET /$bulk-publish` and `GET /$bulk-publish-output/<path>` were not in
    any IG: a plain GET carrying `$`, pretending to be an operation. They must
    answer like any other unknown operation — a 404, not a manifest."""
    for method, path in (
        ("GET", "/$bulk-publish"),
        ("POST", "/$bulk-publish"),
        ("GET", "/$bulk-publish-output/resources/dt=2026-01-01/part-00000001.parquet"),
        ("GET", "/$bulk-publish-output/abc.ndjson"),
    ):
        response = client.request(method, path)
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"
        assert response.json()["resourceType"] == "OperationOutcome"


def test_metadata_advertises_export_and_nothing_called_bulk_publish(client):
    """export.html, "Server Capability Documentation": "server providers SHALL
    ensure that their Capability Statement accurately reflects the implemented
    Bulk Data Operations"."""
    document = client.get("/metadata").json()
    operations = {
        entry["name"]: entry["definition"]
        for entry in document["rest"][0].get("operation", [])
    }

    assert operations["export"] == (
        "http://hl7.org/fhir/uv/bulkdata/OperationDefinition/export"
    )
    assert "bulk-publish" not in operations


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _seed(connection, resource_type: str, resource_id: str, last_updated: str, *, seq: int):
    """Append one version straight into the log with a chosen ``lastUpdated``."""
    versioning.insert_version(
        connection,
        resource={
            "resourceType": resource_type,
            "id": resource_id,
            "meta": {"lastUpdated": last_updated},
        },
        seq=seq,
    )
    versioning.refresh_view(connection)


def _output_ids(client, body: dict) -> set[str]:
    """Every resource id across the manifest's output files."""
    ids: set[str] = set()
    for entry in body["output"]:
        response = client.get(entry["url"].split("testserver", 1)[-1])
        assert response.status_code == 200, response.text
        ids.update(json.loads(line)["id"] for line in response.text.splitlines())
    return ids
