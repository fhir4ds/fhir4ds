"""The BCDA protocol against a local stub — no network, no waiting (FHIR4-138 §6).

Every case replays the protocol as MEASURED from the sandbox (design §3), and the
scripted clock lets each assert the exact sleeps requested.
"""

from __future__ import annotations

import gzip
import os
import stat

import pytest

from fhir4ds.sources.bcda.client import decode_body, parse_expires_in, retry_after_seconds
from fhir4ds.sources.bcda.errors import (
    BCDAAuthError,
    BCDAJobError,
    BCDARateLimited,
    BCDATransportError,
)
from fhir4ds.sources.bcda.types import BCDACredentials

from . import _stub
from ._stub import BCDAStubServer, StubScript

SECRET = "stub-secret"


def _tokens_used(server: BCDAStubServer, route: str) -> list[str | None]:
    """The bearer token each request to ``route`` carried (``None`` if none)."""
    return [
        token.removeprefix("Bearer ") if token else None
        for path, token in server.state.auth_seen
        if path == route
    ]


# ---------------------------------------------------------------------------
# token
# ---------------------------------------------------------------------------


def test_token_is_fetched_with_basic_auth_and_parsed_from_a_string_expires_in():
    with BCDAStubServer(StubScript(expires_in="1200")) as server:
        client = server.make_client()
        assert client._current_token() == "token-a"
        assert server.state.token_requests == 1
        # the Basic credential never appears as a bearer token anywhere
        assert all(SECRET not in (header or "") for _, header in server.state.auth_seen)


@pytest.mark.parametrize(
    "value, expected",
    [("1200", 1200.0), (1200, 1200.0), ("bogus", 1200.0), (None, 1200.0), ("-5", 1200.0), (99999, 1200.0)],
)
def test_expires_in_is_tolerant_and_capped(value, expected):
    assert parse_expires_in(value) == expected


# ---------------------------------------------------------------------------
# job lifecycle
# ---------------------------------------------------------------------------


def test_start_poll_download_lifecycle_with_progress_in_parentheses():
    with BCDAStubServer() as server:
        client = server.make_client()
        job = client.start_export(resource_types=["Patient"], since="2026-12-01T00:00:00.000+00:00")
        assert job.job_id == "4242"
        # _type and _since reach the query string
        assert server.state.last_start_query["_type"] == ["Patient"]
        assert server.state.last_start_query["_since"] == ["2026-12-01T00:00:00.000+00:00"]

        manifest = client.wait_for_job(job)
        assert server.state.poll_requests == 3  # 202, 202, 200
        assert manifest.transaction_time == "2026-12-11T00:00:00Z"
        # a type can span several files (measured)
        assert len(manifest.urls_for_type("ExplanationOfBenefit")) == 2
        assert set(manifest.resource_types) == {"Patient", "Coverage", "ExplanationOfBenefit"}
        # backoff between the two in-progress polls: 2s then 4s
        assert client.fake_clock.sleeps == [2.0, 4.0]


def test_a_bad_token_is_refreshed_once_and_the_request_retried():
    with BCDAStubServer(StubScript(auth_failures=[400])) as server:
        client = server.make_client()
        job = client.start_export()
        # the first attempt used token-a and was rejected; the retry used token-b
        tokens = _tokens_used(server, "/api/v3/Group/all/$export")
        assert tokens == ["token-a", "token-b"]
        assert server.state.token_requests == 2
        assert job.job_id == "4242"


def test_a_second_auth_rejection_raises_a_typed_error():
    with BCDAStubServer(StubScript(auth_failures=[400, 400])) as server:
        client = server.make_client()
        with pytest.raises(BCDAAuthError, match="rejected a refreshed token"):
            client.start_export()


def test_a_job_that_never_finishes_times_out_with_a_resume_hint():
    with BCDAStubServer(StubScript(polls_in_progress=10_000)) as server:
        client = server.make_client(job_timeout=100.0)
        job = client.start_export()
        with pytest.raises(BCDAJobError, match="resume") as excinfo:
            client.wait_for_job(job)
        assert excinfo.value.job_id == "4242"


def test_cancel_issues_a_delete():
    with BCDAStubServer() as server:
        client = server.make_client()
        assert client.cancel("4242") == 202
        assert server.state.delete_requests == 1


# ---------------------------------------------------------------------------
# 429 / Retry-After  (card acceptance: honoured, no busy retry, no failure)
# ---------------------------------------------------------------------------


def test_a_429_with_retry_after_is_honoured_exactly_once_before_retrying():
    with BCDAStubServer(StubScript(start_429s=[(429, "120")])) as server:
        client = server.make_client()
        job = client.start_export()
        assert job.job_id == "4242"
        # exactly ONE sleep, of exactly the header's value, before the retry
        assert client.fake_clock.sleeps[:1] == [120.0]
        assert server.state.start_requests == 2


def test_a_persistent_429_gives_up_after_the_budget_without_busy_retrying():
    with BCDAStubServer(StubScript(rate_limit_forever=(429, "10"))) as server:
        client = server.make_client(max_attempts=3)
        with pytest.raises(BCDARateLimited) as excinfo:
            client.start_export()
        err = excinfo.value
        assert err.attempts == 3
        # a sleep precedes each RETRY (attempt 1 -> wait, attempt 2 -> wait), and
        # the final attempt raises without a pointless wait first.
        assert client.fake_clock.sleeps == [10.0, 10.0]
        assert err.total_wait_seconds == 20.0
        assert server.state.start_requests == 3


@pytest.mark.parametrize(
    "value, attempt, expected",
    [("120", 1, 120.0), (None, 1, 2.0), ("junk", 2, 4.0), ("9999", 1, 300.0)],
)
def test_retry_after_falls_back_and_is_capped(value, attempt, expected):
    assert retry_after_seconds(value, attempt) == expected


# ---------------------------------------------------------------------------
# token refresh mid-job  (card acceptance)
# ---------------------------------------------------------------------------


def test_a_job_started_under_one_token_is_completed_under_a_refreshed_one():
    with BCDAStubServer() as server:
        client = server.make_client()
        job = client.start_export()  # token-a
        # the token expires (its 1200 s lifetime passes) while the job runs
        client.fake_clock.now += 1300
        manifest = client.wait_for_job(job)  # token-b
        # the job completed and its manifest is complete, under the refreshed token
        assert manifest.job_id == "4242" and manifest.output
        assert client.token_fetches == 2
        assert _tokens_used(server, "/api/v3/Group/all/$export") == ["token-a"]
        assert set(_tokens_used(server, "/api/v3/jobs/4242")) == {"token-b"}
        assert client._current_token() == "token-b"


def test_a_download_rejected_on_auth_retries_once_from_byte_zero():
    with BCDAStubServer() as server:
        client = server.make_client()
        manifest = client.wait_for_job(client.start_export())
        # make only the first download reject its token
        server.script.auth_failures.append(401)
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "patient.ndjson")
            first_url = manifest.urls_for_type("Patient")[0]
            server.script.download_auth_failures.append(401)
            downloaded = client.download(first_url, dest=dest)
            assert downloaded.decoded_bytes > 0
            # the file is COMPLETE: it holds every line, not a prefix
            with open(dest, encoding="utf-8") as handle:
                assert len(handle.read().splitlines()) == len(_stub.PATIENT_LINES)
            # a new token was fetched for the retry
            assert client.token_fetches == 2


def test_download_files_are_private():
    with BCDAStubServer() as server:
        client = server.make_client()
        manifest = client.wait_for_job(client.start_export())
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "p.ndjson")
            client.download(manifest.urls_for_type("Patient")[0], dest=dest)
            assert stat.S_IMODE(os.stat(dest).st_mode) == 0o600


# ---------------------------------------------------------------------------
# integrity of the body  (design D-003)
# ---------------------------------------------------------------------------


def test_a_truncated_gzip_download_raises_and_writes_nothing():
    with BCDAStubServer() as server:
        client = server.make_client()
        manifest = client.wait_for_job(client.start_export())
        server.script.truncate_first_download_to = 20
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "patient.ndjson")
            with pytest.raises(BCDATransportError, match="truncated"):
                client.download(manifest.urls_for_type("Patient")[0], dest=dest)
            assert not os.path.exists(dest)


def test_decode_body_detects_truncation_at_several_cut_points():
    full = gzip.compress(b'{"resourceType":"Patient"}\n' * 200)
    for cut in (len(full) // 2, len(full) - 8, len(full) - 1):
        response = _response(200, {"content-encoding": "gzip"}, full[:cut])
        with pytest.raises(BCDATransportError, match="truncated gzip"):
            decode_body(response, url="https://x/data/1/p.ndjson")


def test_decode_body_checks_content_length_on_identity_bodies():
    response = _response(200, {"content-length": "100"}, b"only 20 bytes here  ")
    with pytest.raises(BCDATransportError, match="Content-Length"):
        decode_body(response, url="https://x/data/1/p.ndjson")
    ok = _response(200, {"content-length": "5"}, b"12345")
    assert decode_body(ok, url="https://x") == b"12345"


def _response(status: int, headers: dict[str, str], body: bytes):
    from fhir4ds.sources.bcda.client import HttpResponse

    return HttpResponse(status=status, headers={k.lower(): v for k, v in headers.items()}, body=body)


# ---------------------------------------------------------------------------
# redirect refusal  (design D-001)
# ---------------------------------------------------------------------------


def test_a_redirect_is_refused_and_the_token_never_reaches_the_other_host():
    with BCDAStubServer(StubScript(redirect_first_download_to="https://evil.example/steal")) as server:
        client = server.make_client()
        manifest = client.wait_for_job(client.start_export())
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            with pytest.raises(BCDATransportError, match="refused a 302 redirect"):
                client.download(
                    manifest.urls_for_type("Patient")[0], dest=os.path.join(tmp, "p.ndjson")
                )
        # the redirect target was never requested
        assert all("evil.example" not in path for path, _ in server.state.auth_seen)


def test_job_history_is_listed_newest_first_and_an_empty_history_is_not_an_error():
    script = StubScript(
        job_history=[
            ("1", "completed", "2026-12-01T00:00:00Z", "2026-12-01T00:01:00Z"),
            ("2", "completed", "2026-12-03T00:00:00Z", "2026-12-03T00:01:00Z"),
        ]
    )
    with BCDAStubServer(script) as server:
        client = server.make_client()
        rows = client.list_jobs()
        assert [row["job_id"] for row in rows] == ["2", "1"], "newest first"
        assert rows[0]["status"] == "completed"
        assert rows[0]["request"].endswith("/Group/all/$export")
        assert client.list_jobs(limit=1) == rows[:1]

    with BCDAStubServer() as server:  # no history -> CMS answers 404
        assert server.make_client().list_jobs() == []


# ---------------------------------------------------------------------------
# concurrent downloads vs. a token that expires mid-flight  (review R-138-01)
# ---------------------------------------------------------------------------


class _ExpiryTransport:
    """A token endpoint whose FIRST token dies while a batch is in flight.

    This is the realistic expiry model: token ``t1`` is refused, every token
    issued afterwards is good. ``fetches`` counts token requests, so the test
    can assert the refresh happened exactly ONCE for the whole batch.
    """

    def __init__(self, *, everything_dead: bool = False) -> None:
        import threading

        self._lock = threading.Lock()
        self.fetches = 0
        self.everything_dead = everything_dead
        self.requests = 0

    def request(self, method, url, *, headers, body=None, timeout=None):
        if url.endswith("/auth/token"):
            with self._lock:
                self.fetches += 1
                token = f"t{self.fetches}"
            return _response(200, {}, f'{{"access_token":"{token}","expires_in":"1200"}}'.encode())
        token = headers["Authorization"].removeprefix("Bearer ")
        dead = self.everything_dead or token == "t1"
        if dead:
            return _response(401, {}, b"expired")
        self.requests += 1
        return _response(200, {"content-length": "2"}, b"{}")


def _concurrent_downloads(client, n: int, tmp: str) -> list[str]:
    import threading

    errors: list[str] = []
    threads = []

    def worker(index: int) -> None:
        try:
            client.download(
                f"{client.base_url}/data/{index}.ndjson",
                dest=os.path.join(tmp, f"{index}.ndjson"),
            )
        except Exception as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(type(exc).__name__)

    for index in range(n):
        threads.append(threading.Thread(target=worker, args=(index,)))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


@pytest.mark.parametrize("width", [2, 6, 12, 24])
def test_a_token_expiring_mid_flight_costs_one_refresh_whatever_the_concurrency(width, tmp_path):
    """One expiry, however many threads in flight, costs exactly ONE token refresh.

    Before the fix every thread rejected on the dead token forced a refresh of
    its own, so N parallel downloads cost N+1 token requests — a thundering herd
    against the very endpoint CMS rate-limits (a 429 there delays the whole
    batch). A refresh is now allowed once per token GENERATION.

    What this defect was NOT: downloads did not fail because of it. Each thread
    retried with a token that worked. The herd was the whole bug.
    """
    from fhir4ds.sources.bcda.client import BCDAClient

    transport = _ExpiryTransport()
    client = BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport)
    client._current_token()  # t1 — the token that will die

    errors = _concurrent_downloads(client, width, str(tmp_path))

    assert errors == [], f"{len(errors)} of {width} downloads failed: {sorted(set(errors))}"
    assert transport.requests == width, "every file was downloaded"
    assert transport.fetches == 2, "exactly one refresh for the whole batch, however many threads"


class _HerdTransport(_ExpiryTransport):
    """``_ExpiryTransport`` with the interleaving forced.

    A slow token endpoint plus a barrier that withholds every ``401`` until all
    threads are in flight on the dead token. The herd is timing-dependent, and a
    race test that passes by winning the race proves nothing — here the old
    logic is red on EVERY run.
    """

    def __init__(self, width: int) -> None:
        super().__init__()
        import threading

        self._barrier = threading.Barrier(width)

    def request(self, method, url, *, headers, body=None, timeout=None):
        import time

        if url.endswith("/auth/token"):
            response = super().request(method, url, headers=headers, body=body, timeout=timeout)
            time.sleep(0.01)  # a slow token endpoint: room for the herd to form
            return response
        if headers["Authorization"] == "Bearer t1":
            self._barrier.wait(timeout=10)
        return super().request(method, url, headers=headers, body=body, timeout=timeout)


@pytest.mark.parametrize("width", [2, 4, 8])
def test_overlapping_rejections_do_not_herd_the_token_endpoint(width, tmp_path):
    from fhir4ds.sources.bcda.client import BCDAClient

    transport = _HerdTransport(width)
    client = BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport)
    client._current_token()  # t1

    errors = _concurrent_downloads(client, width, str(tmp_path))

    assert errors == []
    assert transport.requests == width
    # the old logic made N + 1 token requests here (measured: 3, 5, 9 for 2, 4, 8)
    assert transport.fetches == 2


# ---------------------------------------------------------------------------
# review R-138-06 (independent review, MEDIUM): the bearer token stays home
# ---------------------------------------------------------------------------


class _RecordingTransport:
    """Records what was asked for; refuses to be a network.

    The token endpoint answers normally so a test can reach the request it is
    about; ``calls`` records only the NON-token requests, which is what a test
    asserting "nothing left the host" cares about.
    """

    def __init__(self, body: bytes = b'{"entry": []}', status: int = 200) -> None:
        self.calls: list[tuple[str, str]] = []
        self.body = body
        self.status = status

    def request(self, method, url, *, headers, body=None, timeout=None):
        if url.endswith("/auth/token"):
            payload = b'{"access_token":"token-a","expires_in":"1200"}'
            return _response(200, {"content-length": str(len(payload))}, payload)
        self.calls.append((method, url))
        return _response(self.status, {"content-length": str(len(self.body))}, self.body)


def test_a_manifest_cannot_move_the_token_to_another_host(tmp_path):
    """The download URL comes from the MANIFEST, which is data, not code.

    Redirects are refused for exactly this reason; following a manifest entry to
    another host would be strictly worse, because it needs no redirect at all.
    """
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDATransportError

    transport = _RecordingTransport()
    client = BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport)
    with pytest.raises(BCDATransportError) as caught:
        client.download("https://attacker.example/data/1.ndjson", dest=str(tmp_path / "1.ndjson"))
    assert "attacker.example" in str(caught.value)
    assert transport.calls == [], "no request (and no token) left the host"


def test_a_poll_url_from_another_host_is_refused():
    """Content-Location is server-supplied too."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDATransportError

    transport = _RecordingTransport()
    client = BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport)
    with pytest.raises(BCDATransportError):
        client._request("GET", "https://attacker.example/api/v3/jobs/1")
    assert transport.calls == []


def test_job_history_tolerates_a_malformed_entry():
    """A reshape at CMS should not crash `fhir4ds bcda jobs`."""
    import json as _json

    from fhir4ds.sources.bcda.client import BCDAClient

    bundle = {
        "resourceType": "Bundle",
        "entry": [
            {"resource": None},
            {"resource": {"identifier": None, "status": "completed"}},
            {"resource": "not a task"},
            {"resource": {"identifier": {"value": "90747"}, "status": "completed",
                          "executionPeriod": {"start": "2026-12-11T00:00:00Z"}}},
        ],
    }
    transport = _RecordingTransport(body=_json.dumps(bundle).encode())
    client = BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport)
    rows = client.list_jobs()
    assert [row["job_id"] for row in rows] == ["", "", "90747"] or "90747" in [r["job_id"] for r in rows]


@pytest.mark.parametrize("bad", ["../../api/v1/patients", "a/b", "", "a?b"])
def test_a_job_id_cannot_steer_the_request_path(bad):
    """A job id is interpolated into a URL PATH, so its shape is enforced."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDAConfigError

    transport = _RecordingTransport()
    client = BCDAClient(credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport)
    with pytest.raises(BCDAConfigError):
        client.cancel(bad)
    assert transport.calls == []


def test_client_config_errors_use_bcda_config_error():
    """Construction and argument mistakes are BCDAConfigError, never BCDATransportError or bare ValueError."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDAConfigError

    creds = BCDACredentials(client_id="id", client_secret="s")
    with pytest.raises(BCDAConfigError, match="unknown BCDA environment"):
        BCDAClient(credentials=creds, environment="staging")
    with pytest.raises(BCDAConfigError, match="max_attempts"):
        BCDAClient(credentials=creds, max_attempts=0)

    transport = _RecordingTransport()
    client = BCDAClient(credentials=creds, transport=transport)
    with pytest.raises(BCDAConfigError, match="group"):
        client.start_export(group="bogus")
    assert transport.calls == []


@pytest.mark.parametrize(
    "bad_types",
    ["Patient", (), ("",), ("Patient", ""), ("   ",), ("patient",), ("Patient&x=1",)],
)
def test_start_export_rejects_malformed_resource_types_before_network(bad_types):
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDAConfigError

    transport = _RecordingTransport()
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    with pytest.raises(BCDAConfigError):
        client.start_export(resource_types=bad_types)
    assert transport.calls == []


def test_poll_wraps_non_object_json_manifest_as_job_error():
    """A JSON array or scalar from CMS is a malformed manifest, not an uncaught ValueError."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.types import BCDAJob

    transport = _RecordingTransport(body=b"[]")
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    job = BCDAJob(
        job_id="1",
        status_url=f"{client.base_url}/api/v3/jobs/1",
        request=f"{client.base_url}/api/v3/Group/all/$export",
    )
    with pytest.raises(BCDAJobError, match="not a valid manifest|JSON object"):
        client.poll(job)


# ---------------------------------------------------------------------------
# v0.0.30 Track 4 remediation regressions
# ---------------------------------------------------------------------------


def test_decode_body_decompresses_multi_member_gzip_stream():
    """QA-D06-003: RFC 1952 §2.2 multi-member gzip streams must be fully decompressed."""
    import gzip

    from fhir4ds.sources.bcda.client import HttpResponse, decode_body

    part1 = b'{"resourceType":"Patient","id":"p1"}\n'
    part2 = b'{"resourceType":"Patient","id":"p2"}\n'
    part3 = b'{"resourceType":"Patient","id":"p3"}\n'
    wire = gzip.compress(part1) + gzip.compress(part2) + gzip.compress(part3)
    resp = HttpResponse(
        status=200,
        headers={"content-encoding": "gzip", "content-length": str(len(wire))},
        body=wire,
    )
    assert decode_body(resp, url="https://sandbox.bcda.cms.gov/data/1/p.ndjson") == (
        part1 + part2 + part3
    )


def test_decode_body_rejects_gzip_member_boundary_truncation_and_trailing_garbage():
    """QA-D06-003: Content-Length checked before gzip decode; corrupt/truncated member 2 fails."""
    import gzip

    from fhir4ds.sources.bcda.client import HttpResponse, decode_body

    m1 = gzip.compress(b'{"resourceType":"Patient","id":"p1"}\n')
    m2 = gzip.compress(b'{"resourceType":"Patient","id":"p2"}\n')
    full_len = len(m1) + len(m2)

    # Truncated cleanly at member 1 boundary, Content-Length declares full 2-member size
    truncated_at_boundary = HttpResponse(
        status=200,
        headers={"content-encoding": "gzip", "content-length": str(full_len)},
        body=m1,
    )
    with pytest.raises(BCDATransportError, match="Content-Length"):
        decode_body(truncated_at_boundary, url="https://sandbox.bcda.cms.gov/data/1/p.ndjson")

    # Truncated mid-member 2 (no Content-Length)
    truncated_m2 = HttpResponse(
        status=200,
        headers={"content-encoding": "gzip"},
        body=m1 + m2[:10],
    )
    with pytest.raises(BCDATransportError, match="gzip"):
        decode_body(truncated_m2, url="https://sandbox.bcda.cms.gov/data/1/p.ndjson")

    # Trailing garbage after valid member 1
    garbage_tail = HttpResponse(
        status=200,
        headers={"content-encoding": "gzip"},
        body=m1 + b"not-gzip-bytes",
    )
    with pytest.raises(BCDATransportError, match="corrupt gzip"):
        decode_body(garbage_tail, url="https://sandbox.bcda.cms.gov/data/1/p.ndjson")

    # Empty body with gzip encoding
    empty_gzip = HttpResponse(status=200, headers={"content-encoding": "gzip"}, body=b"")
    with pytest.raises(BCDATransportError, match="truncated gzip"):
        decode_body(empty_gzip, url="https://sandbox.bcda.cms.gov/data/1/p.ndjson")


@pytest.mark.parametrize(
    "payload",
    [
        [],
        "not-an-object",
        {"output": 123},
        {"error": "bad"},
        {"output": ["not-a-dict"]},
        {"output": [{}]},
        {"output": [{"type": "Patient", "url": ""}]},
        {"output": [{"type": "Patient", "url": "   "}]},
        {"output": [{"type": "Patient", "url": 42}]},
        {"error": [{"type": "OperationOutcome"}]},
        {"error": [None]},
    ],
)
def test_export_manifest_and_poll_reject_malformed_entries_with_job_error(payload):
    """QA-D06-004 / REV-004: malformed manifest entries must raise BCDAJobError, never drop."""
    import json as _json

    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.types import BCDAJob, ExportManifest

    with pytest.raises(BCDAJobError):
        ExportManifest.from_response(payload)  # type: ignore[arg-type]

    transport = _RecordingTransport(body=_json.dumps(payload).encode())
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    job = BCDAJob(job_id="7", status_url=f"{client.base_url}/api/v3/jobs/7")
    with pytest.raises(BCDAJobError):
        client.poll(job)


@pytest.mark.parametrize("raw_body", [b"[]", b"null", b"42", b'{"entry": 123}', b'{"entry": "bad"}'])
def test_list_jobs_rejects_malformed_bundle_shape_with_job_error(raw_body):
    """QA-D06-004 / QA-D08-005: non-dict bundle or non-list entry raises BCDAJobError."""
    from fhir4ds.sources.bcda.client import BCDAClient

    transport = _RecordingTransport(body=raw_body)
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    with pytest.raises(BCDAJobError):
        client.list_jobs()


@pytest.mark.parametrize(
    "raw_line",
    [
        b"[]\n",
        b'"fatal"\n',
        b"42\n",
        b'{"resourceType": "OperationOutcome"}\n',
        b'{"resourceType": "OperationOutcome", "issue": []}\n',
        b'{"resourceType": "OperationOutcome", "issue": "bad"}\n',
        b'{"resourceType": "OperationOutcome", "issue": [123]}\n',
    ],
)
def test_fetch_error_report_rejects_malformed_outcomes_with_job_error(raw_line):
    """QA-D06-004 / QA-D08-005: malformed error files must never be read as 0 blocking issues."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.types import ExportManifest

    transport = _RecordingTransport(body=raw_line)
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    manifest = ExportManifest(
        job_id="9",
        transaction_time=None,
        request=None,
        requires_access_token=True,
        output=(),
        error=({"type": "OperationOutcome", "url": f"{client.base_url}/data/9/error-0.ndjson"},),
    )
    with pytest.raises(BCDAJobError):
        client.fetch_error_report(manifest)


def test_fetch_error_report_tolerates_utf8_bom():
    """QA-D06-004: error NDJSON starting with a UTF-8 BOM parses cleanly."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.types import ExportManifest

    bom_line = (
        b"\xef\xbb\xbf"
        b'{"resourceType":"OperationOutcome","issue":[{"severity":"error","code":"not-found","diagnostics":"missing"}]}\n'
    )
    transport = _RecordingTransport(body=bom_line)
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    manifest = ExportManifest(
        job_id="9",
        transaction_time=None,
        request=None,
        requires_access_token=True,
        output=(),
        error=({"type": "OperationOutcome", "url": f"{client.base_url}/data/9/error-0.ndjson"},),
    )
    report = client.fetch_error_report(manifest)
    assert report.has_blocking_errors
    assert report.issue_counts == {("error", "not-found"): 1}


@pytest.mark.parametrize("bad_id", [None, 4242, True, "4242\n", "4242\r\n", "\n4242"])
def test_validate_job_id_rejects_non_string_and_newlines(bad_id):
    """QA-D08-003 / QA-D06-009: None/int/newline job ids raise BCDAConfigError with 0 HTTP calls."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDAConfigError

    transport = _RecordingTransport()
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    with pytest.raises(BCDAConfigError):
        client.cancel(bad_id)  # type: ignore[arg-type]
    assert transport.calls == []


def test_start_export_resolves_relative_content_location_and_strips_query():
    """QA-D06-005: RFC 9110 relative Content-Location resolves via urljoin; query stripped from job_id."""
    from fhir4ds.sources.bcda.client import BCDAClient, HttpResponse

    class _RelativeLocationTransport:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def request(self, method, url, *, headers, body=None, timeout=None):
            self.calls.append((method, url))
            if url.endswith("/auth/token"):
                return HttpResponse(200, {}, b'{"access_token":"tok","expires_in":"1200"}')
            if "$export" in url:
                return HttpResponse(
                    202,
                    {"content-location": "/api/v3/jobs/90724?audit=1"},
                    b"",
                )
            return HttpResponse(200, {}, b'{"JobID": 90724, "output": [], "error": []}')

    transport = _RelativeLocationTransport()
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"), transport=transport
    )
    job = client.start_export()
    assert job.job_id == "90724"
    assert job.status_url == "https://sandbox.bcda.cms.gov/api/v3/jobs/90724?audit=1"
    status, manifest, _ = client.poll(job)
    assert status == 200 and manifest is not None and manifest.job_id == "90724"


def test_require_trusted_url_normalizes_case_and_default_ports():
    """QA-D06-005: case-variant hosts and explicit default :443/:80 ports are same-origin."""
    from fhir4ds.sources.bcda.client import BCDAClient

    transport = _RecordingTransport()
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"),
        base_url_override="HTTPS://SANDBOX.BCDA.CMS.GOV",
        transport=transport,
    )
    client._require_trusted_url("https://sandbox.bcda.cms.gov/api/v3/jobs/1")
    client._require_trusted_url("https://sandbox.bcda.cms.gov:443/data/1/p.ndjson")
    client._require_trusted_url("HTTPS://Sandbox.BCDA.CMS.gov:443/data/1/p.ndjson")
    with pytest.raises(BCDATransportError):
        client._require_trusted_url("https://sandbox.bcda.cms.gov:8443/data/1/p.ndjson")
    with pytest.raises(BCDATransportError):
        client._require_trusted_url("http://sandbox.bcda.cms.gov/data/1/p.ndjson")


def test_wait_for_job_honors_retry_after_on_202_and_parses_http_date():
    """QA-D06-006: 202 Retry-After is honoured and retry_after_seconds parses RFC 9110 HTTP-date."""
    from datetime import datetime, timezone
    from email.utils import format_datetime

    from fhir4ds.sources.bcda.client import BCDAClient, HttpResponse, retry_after_seconds
    from fhir4ds.sources.bcda.types import BCDAJob

    from ._stub import FakeClock

    # RFC 9110 HTTP-date parsing
    base_dt = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
    future_45 = format_datetime(datetime(2026, 12, 13, 12, 0, 45, tzinfo=timezone.utc), usegmt=True)
    past = format_datetime(datetime(2026, 12, 13, 11, 59, 0, tzinfo=timezone.utc), usegmt=True)
    far_future = format_datetime(datetime(2026, 12, 13, 14, 0, 0, tzinfo=timezone.utc), usegmt=True)
    assert retry_after_seconds(future_45, 1, now_epoch=base_dt.timestamp()) == 45.0
    assert retry_after_seconds(past, 1, now_epoch=base_dt.timestamp()) == 0.0
    assert retry_after_seconds(far_future, 1, now_epoch=base_dt.timestamp()) == 300.0

    # wait_for_job honors Retry-After on 202 Accepted
    responses = [
        HttpResponse(202, {"x-progress": "In Progress (10%)", "retry-after": "17"}, b""),
        HttpResponse(202, {"x-progress": "In Progress (50%)"}, b""),
        HttpResponse(200, {}, b'{"JobID": 9, "output": [], "error": []}'),
    ]

    class _PollTransport:
        def request(self, method, url, *, headers, body=None, timeout=None):
            if url.endswith("/auth/token"):
                return HttpResponse(200, {}, b'{"access_token":"tok","expires_in":"1200"}')
            return responses.pop(0)

    clock = FakeClock()
    client = BCDAClient(
        credentials=BCDACredentials(client_id="id", client_secret="s"),
        transport=_PollTransport(),
        sleep=clock.sleep,
        clock=clock.time,
        poll_interval=2.0,
    )
    job = BCDAJob(job_id="9", status_url=f"{client.base_url}/api/v3/jobs/9")
    manifest = client.wait_for_job(job)
    assert manifest.job_id == "9"
    # Poll 1 honoured Retry-After: 17; Poll 2 fell back to poll_interval (2.0)
    assert clock.sleeps == [17.0, 2.0]


def test_write_private_tightens_existing_mode_and_loops_on_short_writes(tmp_path, monkeypatch):
    """QA-D06-007 / REV-016: existing loose 0644 file is tightened to 0600 and short writes loop."""
    import os
    import stat

    from fhir4ds.sources.bcda.client import write_private

    target = tmp_path / "claims.ndjson"
    target.write_bytes(b"old")
    os.chmod(target, 0o644)
    assert stat.S_IMODE(target.stat().st_mode) == 0o644

    real_write = os.write
    write_calls = 0

    def short_write(fd, buf):
        nonlocal write_calls
        write_calls += 1
        return real_write(fd, bytes(buf)[:3])

    monkeypatch.setattr(os, "write", short_write)
    payload = b'{"resourceType":"Patient","id":"p1"}\n'
    write_private(str(target), payload)

    assert target.read_bytes() == payload
    assert write_calls > 1
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "kwargs",
    [
        {"credentials": None},
        {"base_url_override": 123},
        {"base_url_override": "   "},
        {"max_attempts": True},
        {"max_attempts": "3"},
        {"timeout": False},
        {"timeout": 0},
        {"poll_interval": -1},
        {"job_timeout": float("nan")},
    ],
)
def test_client_constructor_validates_types_with_bcda_config_error(kwargs):
    """QA-D08-005: malformed BCDAClient constructor arguments raise BCDAConfigError."""
    from fhir4ds.sources.bcda.client import BCDAClient
    from fhir4ds.sources.bcda.errors import BCDAConfigError

    creds = BCDACredentials(client_id="id", client_secret="s")
    params = {"credentials": creds, **kwargs}
    with pytest.raises(BCDAConfigError):
        BCDAClient(**params)
