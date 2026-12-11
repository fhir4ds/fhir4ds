"""A local BCDA stub server and a scripted clock (FHIR4-138 design §6).

No test touches the network. The stub is a real ``http.server`` on ``127.0.0.1``
that replays the protocol **as measured** from ``sandbox.bcda.cms.gov`` (design
§3): the JSON *string* ``expires_in``, the parenthesised ``X-Progress``, gzip
bodies, several files per resource type, and ``OperationOutcome`` error files.

``FakeClock`` replaces time for the client: every requested sleep is recorded and
advances the clock instantly, so a test asserts the *sequence and sum* of sleeps
at zero wall-clock cost.
"""

from __future__ import annotations

import gzip
import http.server
import json
import threading
import urllib.parse
from dataclasses import dataclass, field
from typing import Any


def _resource(resource_type: str, resource_id: str, **extra: Any) -> str:
    return json.dumps({"resourceType": resource_type, "id": resource_id, **extra})


def _outcome(severity: str, code: str, diagnostics: str) -> str:
    return json.dumps(
        {
            "resourceType": "OperationOutcome",
            "issue": [{"severity": severity, "code": code, "diagnostics": diagnostics}],
        }
    )


PATIENT_LINES = [_resource("Patient", f"-100{i}", gender="female") for i in range(3)]
COVERAGE_LINES = [
    _resource(
        "Coverage",
        f"part-b--100{i}",
        beneficiary={"reference": f"Patient/-100{i}"},
        status="active",
    )
    for i in range(2)
]
EOB_LINES = [
    _resource(
        "ExplanationOfBenefit",
        f"-900{i}",
        patient={"reference": "Patient/-1000"},
        status="active",
    )
    for i in range(4)
]
#: The sandbox's real shape: one ``error/not-found`` per beneficiary CMS could not
#: resolve (design §3.3).
NOT_FOUND_ERROR_LINES = [
    _outcome("error", "not-found", f"Error retrieving BlueButton ID for MBI 1S00E00AA{i}")
    for i in range(14, 20)
]
WARNING_LINES = [_outcome("warning", "processing", "Partially adjudicated claims")]


@dataclass
class StubScript:
    """What the stub answers. Queue fields are popped; an empty queue is normal."""

    tokens: list[str] = field(default_factory=lambda: ["token-a", "token-b", "token-c"])
    expires_in: Any = "1200"
    #: statuses an authenticated JOB endpoint (start/poll) answers before the real one
    auth_failures: list[int] = field(default_factory=list)
    #: statuses the FIRST file download answers before serving the file
    download_auth_failures: list[int] = field(default_factory=list)
    #: how many polls answer ``202`` before the manifest
    polls_in_progress: int = 2
    #: ``(status, retry_after)`` the start endpoint answers before accepting
    start_429s: list[tuple[int, str]] = field(default_factory=list)
    #: answer the manifest with NO output files (the measured "nothing changed"
    #: response to `_since = <previous transactionTime>`)
    empty_output: bool = False
    #: ``(job_id, status, started, finished)`` rows for GET /api/v3/jobs
    job_history: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: reject the token request with this status (None = issue a token)
    token_reject_status: int | None = None
    #: when True the start endpoint answers 429 forever (a hard rate limit)
    rate_limit_forever: tuple[int, str] | None = None
    #: resource type -> list of files, each a list of NDJSON lines
    outputs: dict[str, list[list[str]]] = field(
        default_factory=lambda: {
            "Patient": [PATIENT_LINES],
            "Coverage": [COVERAGE_LINES],
            "ExplanationOfBenefit": [EOB_LINES[:2], EOB_LINES[2:]],
        }
    )
    error_files: list[list[str]] = field(default_factory=list)
    gzip: bool = True
    #: truncate the FIRST downloaded file's body to this many bytes
    truncate_first_download_to: int | None = None
    #: make the first download answer ``302`` to this URL instead of the file
    redirect_first_download_to: str | None = None
    #: omit ``Content-Length`` on identity (non-gzip) downloads
    omit_content_length: bool = False


@dataclass
class FakeClock:
    """A clock whose ``sleep`` records and jumps instead of waiting."""

    now: float = 1_000_000.0
    sleeps: list[float] = field(default_factory=list)

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    @property
    def total(self) -> float:
        return sum(self.sleeps)


@dataclass
class StubState:
    """Everything the server observed, for assertions. One instance per server."""

    script: StubScript
    base: str
    job_id: str = "4242"
    transaction_time: str = "2026-12-11T00:00:00Z"
    token_requests: int = 0
    start_requests: int = 0
    poll_requests: int = 0
    download_requests: int = 0
    delete_requests: int = 0
    last_start_query: dict[str, list[str]] = field(default_factory=dict)
    #: ``(route, bearer_token_or_None)`` for every request
    auth_seen: list[tuple[str, str | None]] = field(default_factory=list)
    redirect_targets: list[str] = field(default_factory=list)


class _Handler(http.server.BaseHTTPRequestHandler):
    """Bound to one ``StubState`` through ``server.state``."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:  # keep pytest output clean
        return

    @property
    def state(self) -> StubState:
        return self.server.state  # type: ignore[attr-defined]

    def _bearer(self) -> str | None:
        header = self.headers.get("Authorization")
        self.state.auth_seen.append((self.path.split("?")[0], header))
        if not header:
            return None
        return header.removeprefix("Bearer ")

    def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if "Content-Length" not in (headers or {}):
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(payload).encode(), headers)

    def _consume_auth_failure(self) -> bool:
        if self.state.script.auth_failures:
            self._json(self.state.script.auth_failures.pop(0), {"resourceType": "OperationOutcome"})
            return True
        return False

    def do_POST(self) -> None:  # noqa: N802
        self._bearer()
        if urllib.parse.urlsplit(self.path).path != "/auth/token":
            self._json(404, {})
            return
        self.state.token_requests += 1
        script = self.state.script
        if script.token_reject_status is not None:
            self._json(script.token_reject_status, {"error": "bad credentials"})
            return
        token = script.tokens.pop(0) if len(script.tokens) > 1 else script.tokens[0]
        self._json(
            200,
            {"access_token": token, "expires_in": script.expires_in, "token_type": "bearer"},
        )

    def do_DELETE(self) -> None:  # noqa: N802
        self._bearer()
        self.state.delete_requests += 1
        self._json(202, {"resourceType": "OperationOutcome", "issue": []})

    def do_GET(self) -> None:  # noqa: N802
        state = self.state
        script = state.script
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        if path == "/api/v3/Group/all/$export":
            self._bearer()
            state.start_requests += 1
            state.last_start_query = urllib.parse.parse_qs(parsed.query)
            if script.rate_limit_forever is not None:
                status, retry_after = script.rate_limit_forever
                self._send(status, b"", {"Retry-After": retry_after})
                return
            if script.start_429s:
                status, retry_after = script.start_429s.pop(0)
                self._send(status, b"", {"Retry-After": retry_after})
                return
            if self._consume_auth_failure():
                return
            self._send(202, b"", {"Content-Location": f"{state.base}/api/v3/jobs/{state.job_id}"})
            return

        if path == f"/api/v3/jobs/{state.job_id}":
            self._bearer()
            state.poll_requests += 1
            if self._consume_auth_failure():
                return
            if state.script.polls_in_progress > 0:
                state.script.polls_in_progress -= 1
                self._send(202, b"", {"X-Progress": f"In Progress ({state.poll_requests * 25}%)"})
                return
            output = [] if script.empty_output else [
                {"type": rtype, "url": f"{state.base}/data/{state.job_id}/{rtype.lower()}-{i}.ndjson"}
                for rtype, files in script.outputs.items()
                for i in range(len(files))
            ]
            error = [
                {"type": "OperationOutcome", "url": f"{state.base}/data/{state.job_id}/error-{i}.ndjson"}
                for i in range(len(script.error_files))
            ]
            self._json(
                200,
                {
                    "transactionTime": state.transaction_time,
                    "request": f"{state.base}/api/v3/Group/all/$export",
                    "requiresAccessToken": True,
                    "output": output,
                    "error": error,
                    "JobID": int(state.job_id),
                },
            )
            return

        if path == "/api/v3/jobs":
            self._bearer()
            if not script.job_history:
                self._json(404, {"resourceType": "OperationOutcome"})
                return
            self._json(
                200,
                {
                    "resourceType": "Bundle",
                    "entry": [
                        {
                            "resource": {
                                "resourceType": "Task",
                                "status": status,
                                "identifier": {"value": job_id},
                                "executionPeriod": {"start": started, "end": finished},
                                "input": [{"valueString": f"{state.base}/api/v3/Group/all/$export"}],
                            }
                        }
                        for job_id, status, started, finished in script.job_history
                    ],
                },
            )
            return

        if path.startswith(f"/data/{state.job_id}/"):
            self._serve_file(path)
            return

        self._json(404, {"resourceType": "OperationOutcome"})

    def _serve_file(self, path: str) -> None:
        state, script = self.state, self.state.script
        self._bearer()
        name = path.rsplit("/", 1)[-1]
        if name.startswith("error-"):
            index = int(name.removeprefix("error-").split(".")[0])
            lines = script.error_files[index]
        else:
            state.download_requests += 1
            if state.download_requests == 1:
                if script.download_auth_failures:
                    self._json(script.download_auth_failures.pop(0), {"resourceType": "OperationOutcome"})
                    return
                if script.redirect_first_download_to:
                    state.redirect_targets.append(script.redirect_first_download_to)
                    self._send(302, b"", {"Location": script.redirect_first_download_to})
                    return
            rtype, index = name.rsplit("-", 1)
            index = int(index.split(".")[0])
            lines = [
                line
                for candidate, files in script.outputs.items()
                if candidate.lower() == rtype
                for line in files[index]
            ]
        body = ("\n".join(lines) + "\n").encode()
        headers: dict[str, str] = {}
        if script.gzip and not name.startswith("error-"):
            body = gzip.compress(body)
            headers["Content-Encoding"] = "gzip"
        elif script.omit_content_length:
            headers["Content-Length"] = str(len(body))
        if state.download_requests == 1 and script.truncate_first_download_to is not None:
            body = body[: script.truncate_first_download_to]
            headers["Content-Length"] = str(len(body))
        self._send(200, body, headers)


class BCDAStubServer:
    """Context manager: a real HTTP server on 127.0.0.1 replaying ``script``."""

    def __init__(self, script: StubScript | None = None) -> None:
        self.script = script or StubScript()
        self.state: StubState | None = None
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> BCDAStubServer:
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.state = StubState(script=self.script, base=f"http://127.0.0.1:{self._httpd.server_address[1]}")
        self._httpd.state = self.state  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        assert self._httpd is not None
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def base(self) -> str:
        assert self.state is not None
        return self.state.base

    def make_client(self, **overrides: Any) -> Any:
        """A ``BCDAClient`` pointed at this stub with a scripted clock.

        The loopback exception in the client's base-URL rule is what lets a plain
        ``http://127.0.0.1`` stand in for CMS; anywhere else, https is required.
        """
        from fhir4ds.sources.bcda.client import BCDAClient
        from fhir4ds.sources.bcda.types import BCDACredentials

        clock = FakeClock()
        client = BCDAClient(
            credentials=BCDACredentials(client_id="stub-id", client_secret="stub-secret"),
            base_url_override=self.base,
            sleep=clock.sleep,
            clock=clock.time,
            **overrides,
        )
        # attached under a name the client does not use: `clock` itself is the
        # injected time callable and must stay one.
        object.__setattr__(client, "fake_clock", clock)
        return client
