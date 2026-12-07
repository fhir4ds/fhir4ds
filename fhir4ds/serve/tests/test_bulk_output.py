"""The live ``$bulk-publish-output`` feed: parts as NDJSON, no token needed.

Two halves, on purpose (see :mod:`fhir4ds.serve.bulk_publish`): the manifest
**committed into the dataset** keeps Hub ``resolve`` URLs (it must work with the
server down), while the **live** ``GET /$bulk-publish`` advertises this
server's ``$bulk-publish-output`` route, which streams a parquet part as NDJSON
so a Bulk Data client with no Hugging Face token — and no parquet reader — can
consume the feed. These tests pin both variants, the stream, and the refusals
(traversal, non-parts, missing parts, unreadable parts).
"""

from __future__ import annotations

import inspect
import json
import pathlib

import duckdb
import pytest
from fastapi.testclient import TestClient

from fhir4ds.serve import bulk_publish
from fhir4ds.serve.app import create_app
from fhir4ds.serve.config import ServeConfig
from fhir4ds.serve.errors import ServeError

from ._helpers import TEST_ADMIN_KEY, TEST_WRITE_KEY, keyed_client

FHIR_JSON = {"Content-Type": "application/fhir+json"}
NDJSON = "application/x-ndjson"
REPO = bulk_publish.DATASET_REPOSITORY
PREFIX = bulk_publish.OUTPUT_ROUTE_PREFIX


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


def patient(resource_id: str, family: str = "Smith") -> dict:
    return {"resourceType": "Patient", "id": resource_id, "name": [{"family": family}]}


def published_part(publish_dir: pathlib.Path) -> pathlib.Path:
    parts = sorted((publish_dir / "resources").rglob("part-*.parquet"))
    assert parts, "a flush publishes one part"
    return parts[0]


def relative(part: pathlib.Path, publish_dir: pathlib.Path) -> str:
    return str(part.relative_to(publish_dir)).replace("\\", "/")


def part_rows(part: pathlib.Path) -> list[dict]:
    connection = duckdb.connect()
    try:
        rows = connection.execute(f"SELECT resource FROM read_parquet('{part}')").fetchall()
    finally:
        connection.close()
    return [json.loads(row[0]) for row in rows]


def part_url(relative_path: str) -> str:
    """The route's URL for a path: an opaque token, never the storage layout."""
    return f"{PREFIX}/{bulk_publish.output_token(relative_path)}.ndjson"


def fetch_part(client, publish_dir: pathlib.Path, part: pathlib.Path):
    return client.get(part_url(relative(part, publish_dir)))


# ---------------------------------------------------------------------------
# The manifest: two variants, differing on purpose
# ---------------------------------------------------------------------------


def test_dataset_manifest_keeps_hub_resolve_urls(tmp_path):
    """The copy that lives in the dataset names the Hub, never a server."""
    (tmp_path / "resources" / "dt=2026-01-01").mkdir(parents=True)
    (tmp_path / "resources" / "dt=2026-01-01" / "part-00000001.parquet").write_bytes(b"")

    manifest = bulk_publish.build_manifest(
        repository=REPO, root=tmp_path, request_url="/$bulk-publish"
    )

    assert [entry["url"] for entry in manifest["output"]] == [
        f"https://huggingface.co/datasets/{REPO}/resolve/main/"
        "resources/dt=2026-01-01/part-00000001.parquet"
    ]


def test_live_manifest_advertises_the_ndjson_route(tmp_path):
    """The live variant points at this server's own output route."""
    (tmp_path / "resources" / "dt=2026-01-01").mkdir(parents=True)
    (tmp_path / "resources" / "dt=2026-01-01" / "part-00000007.parquet").write_bytes(b"")

    manifest = bulk_publish.build_manifest(
        repository=REPO,
        root=tmp_path,
        request_url="https://api.example.org/$bulk-publish",
        output_base_url="https://api.example.org/",
    )

    assert manifest["output"] == [
        {
            "type": "resources",
            "url": bulk_publish.output_url(
                "https://api.example.org", "resources/dt=2026-01-01/part-00000007.parquet"
            ),
        }
    ]
    # The rest of the Bulk Data shape is untouched by the variant.
    assert manifest["request"] == {
        "method": "GET",
        "url": "https://api.example.org/$bulk-publish",
    }
    assert manifest["transactionTime"].endswith("Z")


def test_live_manifest_route_advertises_what_it_serves(client, publish_dir):
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    client.post("/admin/flush")

    manifest = client.get("/$bulk-publish").json()

    part = published_part(publish_dir)
    assert [entry["url"] for entry in manifest["output"]] == [
        bulk_publish.output_url("http://testserver", relative(part, publish_dir))
    ]
    assert all(entry["type"] == "resources" for entry in manifest["output"])


def test_dataset_manifest_file_still_carries_hub_urls(client, publish_dir):
    """The dataset's manifest file is the offline variant: Hub URLs."""
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    client.post("/admin/flush")

    for path in (
        publish_dir / bulk_publish.MANIFEST_PATH,
        publish_dir / bulk_publish.PUBLISHER_MANIFEST_TEMPLATE.format(publisher="fhir4ds-serve"),
    ):
        document = json.loads(path.read_text(encoding="utf-8"))
        # LocalDirStore has no repository, so the dataset form is a file:// URL
        # here; what matters is that it never names the server route.
        assert document["output"]
        assert all(not entry["url"].startswith("http") for entry in document["output"])
        assert all(entry["type"] == "resources" for entry in document["output"])


# ---------------------------------------------------------------------------
# The stream
# ---------------------------------------------------------------------------


def test_part_route_streams_the_part_as_ndjson(client, publish_dir):
    for index in range(3):
        client.post("/Patient", json=patient(f"p{index}", family=f"F{index}"), headers=FHIR_JSON)
    client.post("/admin/flush")
    part = published_part(publish_dir)
    expected = part_rows(part)

    response = fetch_part(client, publish_dir, part)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(NDJSON)
    lines = response.text.splitlines()
    assert len(lines) == len(expected) == 3, "one line per row of the part"
    served = [json.loads(line) for line in lines]
    assert served == expected
    assert {resource["id"] for resource in served} == {"p0", "p1", "p2"}
    assert all(resource["resourceType"] == "Patient" for resource in served)


def test_part_route_skips_tombstones(client, publish_dir):
    client.post("/Patient", json=patient("alive"), headers=FHIR_JSON)
    client.post("/Patient", json=patient("gone"), headers=FHIR_JSON)
    client.post("/admin/flush")
    client.delete("/Patient/gone")
    client.post("/admin/flush")

    first, second = sorted((publish_dir / "resources").rglob("part-*.parquet"))
    # The tombstone row is published; a Bulk Data client must not receive it.
    assert len(part_rows(second)) == 1
    response = fetch_part(client, publish_dir, second)
    assert response.status_code == 200, response.text
    assert response.text == "", "a tombstone-only part streams an empty body"

    # The earlier part still streams its two live rows.
    body = fetch_part(client, publish_dir, first).text
    assert sorted(json.loads(line)["id"] for line in body.splitlines()) == ["alive", "gone"]


def test_part_route_needs_no_key(app, publish_dir):
    """Public like ``$bulk-publish``: no admin/write key, no Hub token."""
    seeded = keyed_client(app)
    seeded.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    seeded.post("/admin/flush")
    part = published_part(publish_dir)

    anonymous = TestClient(app)  # no key headers at all

    manifest = anonymous.get("/$bulk-publish")
    assert manifest.status_code == 200, manifest.text
    response = anonymous.get(part_url(relative(part, publish_dir)))
    assert response.status_code == 200, response.text
    assert [json.loads(line)["id"] for line in response.text.splitlines()] == ["p1"]


def test_part_route_inherits_the_cors_configuration(publish_dir, app_connection):
    """A configured CORS origin is allowed on the feed, as on every other GET."""
    origin = "https://fhir4ds.com"
    app = create_app(
        ServeConfig(
            admin_key=TEST_ADMIN_KEY,
            write_key=TEST_WRITE_KEY,
            publish_dir=str(publish_dir),
            flush_autostart=False,
            cors_origins=(origin,),
        ),
        connection=app_connection,
    )
    client = keyed_client(app)
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    client.post("/admin/flush")
    part = published_part(publish_dir)

    response = client.get(
        part_url(relative(part, publish_dir)), headers={"Origin": origin}
    )
    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == origin


def test_part_route_allows_an_empty_ndjson_body(tmp_path):
    """A part with no live rows is an empty body, not an error (NDJSON doctrine)."""
    root = tmp_path / "publish"
    (root / "resources" / "dt=2026-01-01").mkdir(parents=True)
    part = root / "resources" / "dt=2026-01-01" / "part-00000001.parquet"
    connection = duckdb.connect()
    try:
        connection.execute(
            "COPY (SELECT 'tombstone' AS id, 'Patient' AS resourceType, "
            "'{\"resourceType\":\"Patient\",\"id\":\"tombstone\"}' AS resource, "
            "NULL AS patient_ref, 1 AS _seq, true AS _deleted, "
            "TIMESTAMP '2026-01-01 00:00:00' AS _ingested_at) "
            f"TO '{part}' (FORMAT PARQUET)"
        )
    finally:
        connection.close()

    app = create_app(
        ServeConfig(
            admin_key=TEST_ADMIN_KEY,
            write_key=TEST_WRITE_KEY,
            publish_dir=str(root),
            flush_autostart=False,
        ),
        connection=duckdb.connect(),
    )
    response = keyed_client(app).get(part_url(relative(part, root)))
    assert response.status_code == 200, response.text
    assert response.text == ""


def test_iter_part_ndjson_is_lazy_and_batched(client, publish_dir):
    """Streaming, not buffering: the reader is a generator over fetchmany batches."""
    for index in range(3):
        client.post("/Patient", json=patient(f"p{index}"), headers=FHIR_JSON)
    client.post("/admin/flush")
    part = published_part(publish_dir)

    lines = bulk_publish.iter_part_ndjson(part, batch_size=1)
    assert inspect.isgenerator(lines)
    first = next(lines)
    assert json.loads(first)["id"] == "p0"
    rest = [json.loads(line)["id"] for line in lines]
    assert rest == ["p1", "p2"], "smaller batches do not change the stream"


# ---------------------------------------------------------------------------
# Refusals: traversal, non-parts, missing parts, unreadable parts
# ---------------------------------------------------------------------------


HOSTILE_PATHS = [
    "../../../etc/passwd",
    "../etc/passwd",
    "resources/dt=2026-01-01/../../../../etc/passwd",
    "..\\..\\etc\\passwd",
    "..%5c..%5cetc%5cpasswd",
    "//etc/passwd",
    "/etc/passwd",
    "C:\\windows\\win.ini",
    "C:/windows/win.ini",
    "resources\\..\\..\\etc\\passwd.parquet",
    "resources/\x00/x.parquet",
]


@pytest.mark.parametrize("requested", HOSTILE_PATHS)
def test_resolve_part_refuses_traversal_and_absolute_paths(tmp_path, requested):
    """The guard is on the resolver, so it holds whatever routed the request."""
    root = tmp_path / "publish"
    (root / "resources" / "dt=2026-01-01").mkdir(parents=True)
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "passwd").write_text("root:x:0:0\n", encoding="utf-8")

    with pytest.raises(ServeError) as caught:
        bulk_publish.resolve_part(root, requested)

    assert caught.value.status_code == 400
    assert caught.value.issues[0].code == "invalid"


@pytest.mark.parametrize(
    "requested",
    [
        "%2e%2e/%2e%2e/etc/passwd",
        "..%2f..%2fetc%2fpasswd",
        "..\\..\\etc\\passwd",
        "..%5c..%5cetc%5cpasswd",
        "//etc/passwd",
        "/etc/passwd",
        "C:\\windows\\win.ini",
        "resources\\..\\..\\etc\\passwd.parquet",
    ],
)
def test_part_route_refuses_traversal_over_http(client, requested):
    """End to end: the traversal shape reaches the route and is a typed 400.

    The URL is an opaque token, so a hostile path can only arrive by decoding
    one; the resolver must still refuse it.
    """
    response = client.get(part_url(requested))

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["resourceType"] == "OperationOutcome"
    assert body["issue"][0]["code"] == "invalid"
    assert "root:" not in response.text, "a refusal must never be a file read"


def test_part_route_dot_segments_never_read_a_file(client, publish_dir, tmp_path):
    """``../`` outside the tree is a 4xx even when the client normalizes it away.

    ``httpx`` collapses ``..`` before sending, so the request can land on the
    generic resource read route instead of this one; either way the answer is a
    typed 4xx naming a resource, never the contents of ``/etc/passwd``.
    """
    (tmp_path / "etc").mkdir(exist_ok=True)
    (tmp_path / "etc" / "passwd").write_text("root:x:0:0\n", encoding="utf-8")

    response = client.get(f"{PREFIX}/../../../etc/passwd")

    assert response.status_code in (400, 404, 410), response.text
    assert response.json()["resourceType"] == "OperationOutcome"
    assert "root:" not in response.text


@pytest.mark.parametrize(
    "requested",
    [
        "README.md",
        "meta/keys.json",
        "resources/dt=2026-01-01/notes.txt",
        "$bulk-publish",
        "viewdefinitions/patient-view.json",
    ],
)
def test_part_route_serves_only_parquet_parts(client, requested):
    """Only ``resources/**/*.parquet`` — the key snapshot is not published."""
    response = client.get(part_url(requested))

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["resourceType"] == "OperationOutcome"
    assert body["issue"][0]["code"] == "invalid"


def test_part_route_missing_part_is_a_typed_404(client):
    response = client.get(part_url("resources/dt=2000-01-01/part-00000099.parquet"))

    assert response.status_code == 404, response.text
    body = response.json()
    assert body["resourceType"] == "OperationOutcome"
    assert body["issue"][0]["code"] == "not-found"


def test_part_route_reports_a_non_parquet_part_without_a_stack_trace(client, publish_dir):
    """A ``.parquet`` file that is not parquet is a typed 422, never a 500."""
    decoy = publish_dir / "resources" / "dt=2026-01-01" / "part-00000123.parquet"
    decoy.parent.mkdir(parents=True, exist_ok=True)
    decoy.write_text("this is not a parquet file\n", encoding="utf-8")

    response = client.get(part_url(relative(decoy, publish_dir)))

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["resourceType"] == "OperationOutcome"
    assert "not readable parquet" in body["issue"][0]["diagnostics"]
    assert "Traceback" not in response.text


def test_part_route_absent_without_a_publish_store(app_connection, tmp_path):
    """Writes disabled means no publish store — and no feed surface at all."""
    app = create_app(
        ServeConfig(writes_enabled=False, publish_dir=str(tmp_path / "publish")),
        connection=app_connection,
    )
    client = keyed_client(app)

    manifest = client.get("/$bulk-publish")
    response = client.get(f"{PREFIX}/resources/dt=2026-01-01/part-00000001.parquet")

    for refused in (manifest, response):
        # The writes router is not mounted at all: a typed OperationOutcome 404
        # (not a stack trace), which is how $bulk-publish already behaves.
        assert refused.status_code == 404, refused.text
        assert refused.json()["resourceType"] == "OperationOutcome"


def test_live_manifest_honours_the_proxy_scheme(client, publish_dir):
    """Behind a TLS-terminating proxy the ASGI scheme is http.

    A manifest advertising ``http://`` URLs gets 301'd (and is mixed content on
    an https page), so the route must build them from the proxy's own headers.
    """
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    client.post("/admin/flush")

    manifest = client.get(
        "/$bulk-publish",
        headers={
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "fhir4ds-bulk-publish-demo-server.hf.space",
        },
    ).json()

    urls = [entry["url"] for entry in manifest["output"]]
    assert urls, "the flush must publish at least one part"
    assert all(
        url.startswith(
            "https://fhir4ds-bulk-publish-demo-server.hf.space/$bulk-publish-output/"
        )
        for url in urls
    )
    assert manifest["request"]["url"] == (
        "https://fhir4ds-bulk-publish-demo-server.hf.space/$bulk-publish"
    )


def test_output_url_is_opaque_and_round_trips():
    """The URL names neither the storage path nor the parquet extension."""
    path = "resources/dt=2026-11-02/part-00011623.parquet"
    url = bulk_publish.output_url("https://host.example", path)

    assert url.startswith("https://host.example/$bulk-publish-output/")
    assert url.endswith(".ndjson")
    assert "resources/" not in url and "parquet" not in url
    token = url.rsplit("/", 1)[-1].removesuffix(".ndjson")
    assert bulk_publish.part_path_from_token(token) == path


def test_part_route_refuses_a_malformed_token(client):
    response = client.get("/$bulk-publish-output/not*base64.ndjson")

    assert response.status_code == 400, response.text
    assert response.json()["issue"][0]["code"] == "invalid"


def test_dataset_manifest_also_declares_no_access_token(client, publish_dir):
    """Bulk Data requires the field; neither variant asks for a token."""
    client.post("/Patient", json=patient("p1"), headers=FHIR_JSON)
    client.post("/admin/flush")

    live = client.get("/$bulk-publish").json()
    stored = json.loads((publish_dir / bulk_publish.MANIFEST_PATH).read_text())
    for manifest in (live, stored):
        assert manifest["requiresAccessToken"] is False
