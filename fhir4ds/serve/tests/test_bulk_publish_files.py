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
from pathlib import Path
import re
import time

import duckdb
import pytest
from fastapi.testclient import TestClient

from fhir4ds.serve.app import create_app
from fhir4ds.serve.config import ServeConfig

from ._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY, keyed_client

FHIR_JSON = {"Content-Type": "application/fhir+json"}

#: FHIR ``instant``, which §sched-1 pins for ``transactionTime``.
INSTANT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _part_folder(publish_dir):
    """The partition folder the STORE writes into, created.

    ``LocalDirStore._write_part`` partitions by the CURRENT UTC date, so a part
    written by a test has to land in today's folder — a hardcoded date makes the
    test fail on every other day (and one did: ``dt=2026-12-07`` was red as soon
    as the clock rolled over). ``mkdir`` is required as well: a part written by
    another tool is not preceded by a store flush.
    """
    folder = publish_dir / "resources" / f"dt={time.strftime('%Y-%m-%d', time.gmtime())}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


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
    """A proxy's ``X-Forwarded-Proto`` decides the scheme, or https pages break.

    The HOST is the request's own ``Host`` header, which a proxy preserves, and
    which is part of the cache key — never a forwarded header a client can forge
    (REV-65-003).
    """
    seed(client, slot("s1"))

    manifest = client.get(
        "/$bulk-publish",
        headers={"X-Forwarded-Proto": "https", "Host": "api.example.org"},
    ).json()

    assert manifest["request"] == "https://api.example.org/$bulk-publish"
    assert manifest["output"][0]["url"] == (
        "https://api.example.org/bulk-publish/Slot.ndjson"
    )


def test_a_forged_forwarded_host_cannot_change_the_advertised_urls(client):
    """REV-65-003: the manifest is cacheable, so only the cache key may decide URLs.

    A shared cache keys on the request URI (authority included), not on
    ``X-Forwarded-Host``. Honouring that header would let one forged request
    poison the manifest for every client for the whole ``max-age`` window, and
    ``output[].url`` would send SMART clients to an attacker-chosen host.
    """
    seed(client, slot("s1"))

    honest = client.get("/$bulk-publish", headers={"X-Forwarded-Proto": "https"}).json()
    forged = client.get(
        "/$bulk-publish",
        headers={
            "X-Forwarded-Host": "attacker.example",
            "X-Forwarded-Proto": "https",
        },
    ).json()

    assert forged["request"] == "https://testserver/$bulk-publish"
    assert forged["output"] == [
        {
            "type": "Slot",
            "url": "https://testserver/bulk-publish/Slot.ndjson",
        }
    ], "a forged forwarded host never reaches an advertised URL"
    assert forged["output"] == honest["output"]


def test_feed_declares_vary_for_the_forwarded_proto_sched_5(client):
    """RFC 9111 §4.1: a cacheable response that depends on a header says so."""
    seed(client, slot("s1"))

    for response in (
        client.get("/$bulk-publish"),
        client.get("/bulk-publish/Slot.ndjson"),
    ):
        vary = response.headers.get("vary", "")
        assert "X-Forwarded-Proto" in vary, response.headers
        assert "Host" in vary, "the authority decides the advertised URLs"


def test_an_implausible_host_header_falls_back_to_the_server_address(client):
    """A ``Host`` that is not ``host[:port]`` never reaches the manifest."""
    seed(client, slot("s1"))

    manifest = client.get("/$bulk-publish", headers={"Host": "evil.example/x?y"}).json()

    assert manifest["request"] == "http://testserver/$bulk-publish"
    assert manifest["output"][0]["url"] == "http://testserver/bulk-publish/Slot.ndjson"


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


def _parts(publish_dir) -> list:
    return sorted((publish_dir / "resources").rglob("part-*.parquet"))


def _write_part(publish_dir, name: str, rows: list[tuple[str, str]]) -> None:
    """A part written by something other than the write API (migrated/legacy data)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder = _part_folder(publish_dir)
    table = pa.table(
        {
            "id": [resource_id for _, resource_id in rows],
            "resourceType": [resource_type for resource_type, _ in rows],
            "resource": [
                json.dumps({"resourceType": resource_type, "id": resource_id})
                for resource_type, resource_id in rows
            ],
            "patient_ref": [None for _ in rows],
            "_seq": list(range(900, 900 + len(rows))),
            "_deleted": [False for _ in rows],
            "_ingested_at": ["2026-12-07T00:00:00Z" for _ in rows],
        }
    )
    pq.write_table(table, folder / name)


def test_an_unreadable_non_first_part_is_a_typed_422_not_a_truncated_body(
    client, publish_dir
):
    """REV-65-001: the probe must open EVERY part, not just bind the query.

    The damage is in the last of three parts. ``LIMIT 0`` short-circuits the
    plan and reads no file at all, so this test is the one that can see a probe
    that only proves the SQL binds; the pre-fix version corrupted the ONLY part
    and passed either way.
    """
    for index in range(3):
        seed(client, patient(f"p{index}"))
    parts = _parts(publish_dir)
    assert len(parts) == 3, parts
    parts[-1].write_bytes(b"this is not parquet")

    response = client.get("/bulk-publish/Patient.ndjson")

    assert response.status_code == 422, response.text
    assert response.json()["issue"][0]["expression"] == ["type"]
    # One damaged part is not evidence that the other types are gone: the
    # manifest still advertises what the readable parts carry.
    manifest = client.get("/$bulk-publish")
    assert manifest.status_code == 200, manifest.text
    assert [entry["type"] for entry in manifest.json()["output"]] == ["Patient"]


def test_a_part_that_vanishes_after_the_probe_is_a_status_code_not_an_empty_body(
    client, publish_dir, monkeypatch
):
    """REV-005: the window between the probe and the first byte of the body.

    ``count_published_rows`` proves the parts readable BEFORE the response
    starts. The stream then opened its OWN connection inside the generator, i.e.
    after the status line, so a part that disappeared in between shipped
    ``200 OK`` with an EMPTY body — the exact failure ("an unreadable part is a
    status code, never a truncated body") the docstrings claim to prevent. The
    feed is now opened, and its first batch fetched, before the response is
    built, so a part that is gone by then is still a status code.
    """
    from fhir4ds.serve import bulk_publish

    seed(client, patient("p1"))
    vanished = _part_folder(publish_dir) / "part-00000777.parquet"
    assert not vanished.exists()

    # The probe answered (a row was counted) and THEN the part went away.
    real_part_paths = bulk_publish.part_paths
    monkeypatch.setattr(
        bulk_publish, "part_paths", lambda root: [*real_part_paths(root), str(vanished)]
    )
    monkeypatch.setattr(bulk_publish, "count_published_rows", lambda parts, _type: 1)

    response = client.get("/bulk-publish/Patient.ndjson")

    assert response.status_code == 422, (response.status_code, response.text)


def test_an_unreadable_part_response_discloses_nothing_about_the_store(
    client, publish_dir, caplog
):
    """REV-65-002: the 422 is public, so the detail goes to the log, not the body."""
    for index in range(2):
        seed(client, patient(f"p{index}"))
    parts = _parts(publish_dir)
    parts[-1].write_bytes(b"this is not parquet")

    with caplog.at_level("WARNING", logger="fhir4ds.serve.bulk_publish"):
        response = client.get("/bulk-publish/Patient.ndjson")

    assert response.status_code == 422, response.text
    diagnostics = response.json()["issue"][0]["diagnostics"]
    assert str(publish_dir) not in diagnostics, diagnostics
    assert "part-" not in diagnostics, diagnostics
    assert "read_parquet" not in diagnostics, diagnostics
    assert "Invalid Input Error" not in diagnostics, diagnostics
    assert "could not be read" in diagnostics, diagnostics
    assert any("part-" in record.getMessage() for record in caplog.records), (
        "the server-side log still names the failing detail"
    )


def test_a_manifest_whose_every_part_is_unreadable_is_a_typed_422(client, publish_dir):
    """REV-65-008: all-parts failure is not "nothing was published" (empty output)."""
    seed(client, patient("p1"))
    _parts(publish_dir)[0].write_bytes(b"this is not parquet")

    response = client.get("/$bulk-publish")

    assert response.status_code == 422, response.text
    issue = response.json()["issue"][0]
    assert issue["code"] == "processing"
    assert str(publish_dir) not in issue["diagnostics"], issue
    assert "could not be read" in issue["diagnostics"], issue


def test_a_data_supplied_resource_type_is_advertised_only_if_the_route_serves_it(
    client, publish_dir
):
    """REV-65-004: one predicate decides both halves of the feed (§sched-11)."""
    seed(client, patient("p1"))
    _write_part(
        publish_dir,
        "part-99999999.parquet",
        [("Patient", "direct"), ("../etc", "x9"), ("lowercase", "x8")],
    )

    manifest = client.get("/$bulk-publish").json()

    assert [entry["type"] for entry in manifest["output"]] == ["Patient"]
    for entry in manifest["output"]:
        assert ".." not in entry["url"] and "lowercase" not in entry["url"], entry
        # Whatever the manifest advertises, the route serves.
        assert client.get(f"/bulk-publish/{entry['type']}.ndjson").status_code == 200


def test_a_type_request_reads_the_parts_once(client, monkeypatch):
    """REV-65-005: one glob, one scan — and the list the stream uses is that one."""
    from fhir4ds.serve import bulk_publish

    seed(client, patient("p1"))

    calls = []
    original = bulk_publish.part_paths

    def counting_part_paths(root):
        found = original(root)
        calls.append(found)
        return found

    def forbidden(*_args, **_kwargs):  # pragma: no cover - only on regression
        raise AssertionError("the type route must not run a second parts scan")

    monkeypatch.setattr(bulk_publish, "part_paths", counting_part_paths)
    monkeypatch.setattr(bulk_publish, "published_resource_types", forbidden)

    assert client.get("/bulk-publish/Patient.ndjson").status_code == 200
    assert len(calls) == 1, calls


def test_count_published_rows_refuses_an_empty_store():
    """The helper guards its own contract, independent of the route's 404."""
    from fhir4ds.serve import bulk_publish
    from fhir4ds.serve.errors import ServeError

    with pytest.raises(ServeError) as caught:
        bulk_publish.count_published_rows([], "Patient")

    assert caught.value.status_code == 422


def test_a_multi_line_non_json_resource_does_not_truncate_the_stream(
    client, publish_dir
):
    """REV-65-008: a value that cannot be compacted must not end the body early.

    A part written by another tool can hold a multi-line string that is not
    JSON. ``json.loads`` used to raise inside the streaming response, i.e.
    after ``200 OK``; the line is now flattened (and logged) so the body always
    reaches its end.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    seed(client, patient("p1"))
    folder = _part_folder(publish_dir)
    pq.write_table(
        pa.table(
            {
                "id": ["x1"],
                "resourceType": ["Patient"],
                "resource": ["line one\nline two (not JSON)"],
                "patient_ref": [None],
                "_seq": [99],
                "_deleted": [False],
                "_ingested_at": ["2026-12-07T00:00:00Z"],
            }
        ),
        folder / "part-00000099.parquet",
    )

    response = client.get("/bulk-publish/Patient.ndjson")

    assert response.status_code == 200, response.text
    lines = [line for line in response.text.splitlines() if line.strip()]
    assert len(lines) == 2, lines
    assert "line one line two (not JSON)" in lines, lines


# ---------------------------------------------------------------------------
# QA-D11-007 — the parts list its own siblings can use, from any CWD
# ---------------------------------------------------------------------------


@pytest.fixture
def one_patient_dataset(tmp_path):
    """A hand-built published dataset: one Patient part under ``resources/``."""
    import duckdb

    root = tmp_path / "dataset"
    parts_dir = root / "resources" / "dt=2026-01-01"
    parts_dir.mkdir(parents=True)
    part = parts_dir / "part-00000000.parquet"
    con = duckdb.connect()
    try:
        con.execute(
            "COPY (SELECT 'Patient' AS resourceType, "
            "? AS resource, false AS _deleted, 1 AS _seq, 'p1' AS id) "
            f"TO '{part}' (FORMAT parquet)",
            ['{"resourceType":"Patient","id":"p1"}'],
        )
    finally:
        con.close()
    assert part.is_file()
    return root


def test_collect_parts_returns_absolute_paths(one_patient_dataset) -> None:
    from fhir4ds.serve import bulk_publish

    parts = bulk_publish.collect_parts(Path(one_patient_dataset))
    assert parts, "the dataset has a part"
    assert all(Path(part).is_absolute() for part in parts), parts
    # part_paths is the documented absolute form; the two now agree.
    assert parts == bulk_publish.part_paths(Path(one_patient_dataset))


def test_collect_parts_composes_with_its_siblings_from_another_cwd(
    one_patient_dataset, tmp_path, monkeypatch
) -> None:
    """The natural composition — list the dataset, then count it — is CWD-free.

    Before the fix the same call answered 1 from the dataset root and raised
    ``ServeError`` (422, "a published part could not be read") from anywhere
    else, because DuckDB resolved the relative paths against the CWD.
    """
    from fhir4ds.serve import bulk_publish

    monkeypatch.chdir(tmp_path)  # NOT the dataset root
    parts = bulk_publish.collect_parts(Path(one_patient_dataset))
    assert bulk_publish.count_published_rows(parts, "Patient") == 1

    lines = list(bulk_publish.iter_type_ndjson(parts, "Patient"))
    assert lines and b"Patient/p1" not in b"".join(lines)  # sanity: it is NDJSON
    assert b'"id": "p1"' in b"".join(lines) or b'"id":"p1"' in b"".join(lines)
