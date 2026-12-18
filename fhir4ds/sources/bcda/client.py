"""The CMS BCDA v3 protocol client (FHIR4-138).

This module speaks BCDA and nothing else: it imports no ``duckdb``, no
``fhir4ds.cql`` and no ``fhir4ds.sources`` (asserted by an AST scan in
``test_import_isolation.py``), so the whole protocol is testable against a local
stub HTTP server with no database.

Three protections here are not conveniences; each closes a way to lose data or a
credential without noticing:

* **No redirect is ever followed (D-001).** stdlib ``urllib`` re-sends every
  header except ``content-*`` on a redirect — *including* ``Authorization`` — to
  any host. A redirect would hand the bearer token to whoever issued it.
* **A short read is never returned as a complete body (D-003).** A dropped
  connection can yield fewer bytes without raising, and a gzip stream cut at a
  member boundary decompresses cleanly. A silently short claims file would
  produce a plausible, wrong measure, so the body is checked three ways.
* **No error message carries a request header (D-006).** Messages are built from
  the status, the redacted URL and a capped body excerpt.

Measured protocol facts this encodes (FHIR4-138 design §3): ``expires_in`` is the
JSON *string* ``"1200"``; ``X-Progress`` reads ``In Progress (25%)`` with
parentheses; one resource type can span several output files; an error file holds
one ``OperationOutcome`` per line.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from .errors import (
    BCDAAuthError,
    BCDAConfigError,
    BCDAJobError,
    BCDARateLimited,
    BCDATransportError,
    body_excerpt,
    redact_url,
)
from .types import (
    ENVIRONMENTS,
    TOKEN_LIFETIME_SECONDS,
    TOKEN_REFRESH_MARGIN_SECONDS,
    BCDACredentials,
    BCDAJob,
    DownloadedFile,
    ErrorIssue,
    ErrorReport,
    ExportManifest,
    validate_resource_types,
)

__all__ = [
    "BCDAClient",
    "HttpResponse",
    "redirect_refusing_handler",
    "Transport",
    "UrllibTransport",
]

_logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 120.0
#: honoured verbatim up to this many seconds; a larger or missing Retry-After
#: falls back to exponential backoff. CMS does not publish a maximum.
MAX_RETRY_AFTER_SECONDS = 300.0
DEFAULT_MAX_ATTEMPTS = 6
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
MAX_POLL_INTERVAL_SECONDS = 30.0
#: how long a sync waits for a job to finish before giving up with a typed error
DEFAULT_JOB_TIMEOUT_SECONDS = 3600.0
#: auth failures (400/401) on an authenticated endpoint are retried this many times
AUTH_RETRIES_PER_REQUEST = 1


class Transport(Protocol):
    """The one operation the protocol needs from the network.

    A protocol so tests can run against a local stub and so the client never
    opens a socket of its own.
    """

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse: ...


@dataclass(frozen=True)
class HttpResponse:
    """A response: status, lower-cased header names, and the raw (still-encoded) body."""

    status: int
    headers: Mapping[str, str]
    body: bytes

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


def redirect_refusing_handler() -> Any:
    """The handler class that refuses redirects, built on demand.

    ``urllib.request`` is imported HERE and not at the top of the module, and that is
    load-bearing: this package is imported by ``import fhir4ds`` (``fhir4ds.sources`` loads
    every adapter), which must not load the network stack (FHIR4-139 pins that). Nothing in
    this module needs it until a connection is opened.
    """
    import urllib.request

    class RefuseRedirect(urllib.request.HTTPRedirectHandler):
        """Raise instead of following a redirect (design D-001)."""

        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
            raise BCDATransportError(
                f"refused a {code} redirect to {redact_url(newurl)}: following it would "
                "forward the Authorization header to another host. BCDA's documented "
                "flow has no redirect; check the environment base URL."
            )

    return RefuseRedirect


class UrllibTransport:
    """Stdlib-only transport. TLS verification is urllib's default (on)."""

    def __init__(self, *, opener: Any | None = None) -> None:
        # The default opener is built on first use, not here: constructing a transport
        # must not import the network stack either.
        self._opener = opener

    def opener(self) -> Any:
        if self._opener is None:
            import urllib.request

            self._opener = urllib.request.build_opener(redirect_refusing_handler())
        return self._opener

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        import urllib.request

        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
        try:
            with self.opener().open(req, timeout=timeout or DEFAULT_TIMEOUT_SECONDS) as resp:
                return HttpResponse(
                    status=int(resp.status),
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    body=resp.read(),
                )
        except urllib.error.HTTPError as exc:
            # An HTTP error IS a response the client must inspect (429, 400, 404).
            return HttpResponse(
                status=int(exc.code),
                headers={k.lower(): v for k, v in exc.headers.items()},
                body=exc.read(),
            )
        except BCDATransportError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise BCDATransportError(
                f"{method} {redact_url(url)} failed: {exc.__class__.__name__}: {exc}"
            ) from None


def decode_body(response: HttpResponse, *, url: str) -> bytes:
    """Return the decoded body, refusing a truncated one (design D-003).

    ``read()`` can return short on a dropped connection without raising.
    ``Content-Length`` is checked against the raw wire bytes first (catching
    member-boundary truncation of multi-member gzip as well as identity bodies);
    for gzip we decompress every RFC 1952 §2.2 member in a loop over
    ``unused_data`` and require each member's end-of-file flag.
    """
    raw = response.body
    declared = response.header("content-length")
    if declared is not None:
        try:
            expected = int(declared.strip())
        except ValueError:
            expected = -1
        if expected >= 0 and len(raw) != expected:
            raise BCDATransportError(
                f"GET {redact_url(url)} body is {len(raw)} bytes but Content-Length "
                f"declares {expected}; refusing to use a partial file"
            )

    encoding = (response.header("content-encoding") or "").lower()
    is_gzip = "gzip" in encoding

    if is_gzip:
        if not raw:
            raise BCDATransportError(
                f"GET {redact_url(url)} returned a truncated gzip body "
                "(0 compressed bytes; the stream did not end cleanly); "
                "refusing to use a partial file"
            )
        chunks: list[bytes] = []
        remaining = raw
        while remaining:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                chunk = decomp.decompress(remaining)
                chunk += decomp.flush()
            except zlib.error as exc:
                raise BCDATransportError(
                    f"GET {redact_url(url)} returned a corrupt gzip body: {exc}"
                ) from None
            if not decomp.eof:
                raise BCDATransportError(
                    f"GET {redact_url(url)} returned a truncated gzip body "
                    f"({len(raw)} compressed bytes; the stream did not end cleanly); "
                    "refusing to use a partial file"
                )
            chunks.append(chunk)
            remaining = decomp.unused_data
        return b"".join(chunks)

    return raw


def write_private(dest: str, data: bytes) -> None:
    """Write ``data`` to ``dest`` with mode ``0600`` (design D-002).

    In production the bytes are real Medicare claims. A plain ``open()`` yields
    ``0664`` under the usual umask; the claims file must not be group- or
    world-readable even inside a private directory, because ``--out`` can move it.
    Existing files are tightened to ``0600`` via ``fchmod`` and writes loop until
    every byte has landed.
    """
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(fd, 0o600)
        view = memoryview(data)
        written = 0
        total = len(view)
        while written < total:
            count = os.write(fd, view[written:])
            if count <= 0:
                raise OSError(f"short write to {dest!r} ({written}/{total} bytes written)")
            written += count
    finally:
        os.close(fd)



#: What a BCDA job id may look like. Measured ids are numeric (the sandbox issues
#: ``90747``) and CMS also issues UUIDs. The point of the shape check is that the
#: id is interpolated into a URL PATH, so a value containing ``/`` or ``..`` would
#: address a different endpoint than the one intended.
_JOB_ID = re.compile(r"\A[A-Za-z0-9_-]{1,128}\Z")


def _validate_job_id(job_id: str) -> str:
    """Return ``job_id`` if it can safely be a path segment, else raise.

    Raises ``BCDAConfigError``: a bad job id is a caller/argument mistake, not a
    transport failure, and the CLI maps it to exit 2 with a configuration message.
    """
    if not isinstance(job_id, str) or not _JOB_ID.match(job_id):
        raise BCDAConfigError(
            f"{job_id!r} is not a valid BCDA job id (expected a string of letters, "
            "digits, '-' or '_'; a job id is used as a URL path segment)"
        )
    return job_id

class _AuthRejected(Exception):
    """Internal: an authenticated request answered 400/401.

    Under concurrent downloads several threads can be rejected on the SAME
    superseded token; remembering ``generation`` lets exactly one refresh happen
    per token generation (``_refresh_after_rejection``) without holding the raw
    bearer token on the exception object.
    """

    def __init__(self, response: HttpResponse, generation: int) -> None:
        super().__init__(f"HTTP {response.status}")
        self.status = response.status
        self.body = response.body
        #: the token generation that was refused
        self.generation = generation

    def __repr__(self) -> str:
        return f"_AuthRejected(status={self.status!r}, generation={self.generation!r})"


class _RateLimited(Exception):
    """Internal: a ``429``, carrying the ``Retry-After`` header if CMS sent one."""

    def __init__(self, retry_after: str | None) -> None:
        super().__init__("429")
        self.retry_after = retry_after


@dataclass
class _TokenState:
    access_token: str = field(repr=False)
    expires_at: float
    #: the client's ``_token_generation`` when this token was issued
    generation: int = 0


@dataclass
class BCDAClient:
    """Token, job and download operations against one BCDA environment.

    ``sleep`` and ``clock`` are injected so ``Retry-After`` and token refresh are
    asserted by the *sequence and sum of requested sleeps* with no wall-clock
    cost. ``transport`` is injected so no test touches the network.

    The token lives in ``_token`` (excluded from ``repr``) and every request
    re-evaluates it: a poll or download that finds it expired fetches a new one,
    so a job started under one token completes under a refreshed one.
    """

    credentials: BCDACredentials
    environment: str = "sandbox"
    transport: Transport | None = None
    #: Explicit API base URL. When given it overrides ``environment``'s — the way a
    #: test points the client at a local stub, and the way a caller reaches a
    #: CMS endpoint fhir4ds has not enumerated yet.
    base_url_override: str | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS
    job_timeout: float = DEFAULT_JOB_TIMEOUT_SECONDS
    user_agent: str = "fhir4ds-bcda"
    _token: _TokenState | None = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _token_fetches: int = field(default=0, repr=False)
    #: how many tokens have been issued; each thread records the generation of
    #: the token it used, so "has anyone refreshed since I was rejected?" is one
    #: integer compare (review R-138-01)
    _token_generation: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.credentials, BCDACredentials):
            raise BCDAConfigError(
                "credentials must be a BCDACredentials instance, "
                f"got {type(self.credentials).__name__}"
            )
        if not isinstance(self.environment, str) or self.environment not in ENVIRONMENTS:
            raise BCDAConfigError(
                f"unknown BCDA environment {self.environment!r}; expected one of "
                f"{sorted(ENVIRONMENTS)}"
            )
        if self.transport is None:
            self.transport = UrllibTransport()
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or self.max_attempts < 1
        ):
            raise BCDAConfigError(
                f"max_attempts must be an integer >= 1, got {self.max_attempts!r}"
            )
        if (
            isinstance(self.timeout, bool)
            or not isinstance(self.timeout, (int, float))
            or not math.isfinite(self.timeout)
            or self.timeout <= 0
        ):
            raise BCDAConfigError(f"timeout must be a positive number, got {self.timeout!r}")
        if (
            isinstance(self.poll_interval, bool)
            or not isinstance(self.poll_interval, (int, float))
            or not math.isfinite(self.poll_interval)
            or self.poll_interval < 0
        ):
            raise BCDAConfigError(
                f"poll_interval must be a non-negative number, got {self.poll_interval!r}"
            )
        if (
            isinstance(self.job_timeout, bool)
            or not isinstance(self.job_timeout, (int, float))
            or not math.isfinite(self.job_timeout)
            or self.job_timeout < 0
        ):
            raise BCDAConfigError(
                f"job_timeout must be a non-negative number, got {self.job_timeout!r}"
            )
        if self.base_url_override is not None:
            if not isinstance(self.base_url_override, str) or not self.base_url_override.strip():
                raise BCDAConfigError(
                    f"base_url_override must be a non-empty URL string, got {self.base_url_override!r}"
                )
            self.base_url_override = self.base_url_override.strip().rstrip("/")
            _require_secure_base_url(self.base_url_override)

    # -- introspection ----------------------------------------------------------

    @property
    def base_url(self) -> str:
        return self.base_url_override or ENVIRONMENTS[self.environment]

    @property
    def token_fetches(self) -> int:
        """How many times a token was fetched — the mid-job-refresh referee."""
        return self._token_fetches

    def __repr__(self) -> str:
        return (
            f"BCDAClient(environment={self.environment!r}, "
            f"base_url={redact_url(self.base_url)!r}, "
            f"client_id={self.credentials.client_id!r})"
        )

    @property
    def sleeps_requested(self) -> list[float]:
        """Every sleep this client asked for, in order (the injected ``sleep``
        records into this list when it is the test clock)."""
        return getattr(self.sleep, "sleeps", [])

    # -- token -------------------------------------------------------------------

    def _fetch_token(self) -> _TokenState:
        assert self.transport is not None
        basic = base64.b64encode(
            f"{self.credentials.client_id}:{self.credentials.client_secret}".encode()
        ).decode()
        response = self.transport.request(
            "POST",
            f"{self.base_url}/auth/token",
            headers={
                "Authorization": f"Basic {basic}",
                "Accept": "application/json",
                "User-Agent": self.user_agent,
            },
            body=b"",
            timeout=self.timeout,
        )
        if response.status != 200:
            raise BCDAAuthError(
                f"BCDA token request failed with HTTP {response.status}: "
                f"{body_excerpt(response.body)}"
            )
        try:
            payload = json.loads(response.body.decode("utf-8"))
            token = payload["access_token"]
        except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
            raise BCDAAuthError(
                f"BCDA token response is not the expected JSON: {exc.__class__.__name__}"
            ) from None
        if not isinstance(token, str) or not token:
            raise BCDAAuthError("BCDA token response carries no access_token")

        lifetime = parse_expires_in(payload.get("expires_in"))
        self._token_generation += 1
        state = _TokenState(
            access_token=token,
            expires_at=self.clock() + lifetime,
            generation=self._token_generation,
        )
        self._token = state
        self._token_fetches += 1
        return state

    def _current_token(self, *, force_refresh: bool = False) -> str:
        """The bearer token, fetching a new one when absent, expired or forced."""
        with self._lock:
            state = self._token
            expired = state is None or (
                self.clock() >= state.expires_at - TOKEN_REFRESH_MARGIN_SECONDS
            )
            if force_refresh or expired:
                state = self._fetch_token()
            return state.access_token

    def _token_with_generation(self) -> tuple[str, int]:
        """The current token and the generation it was issued in, atomically."""
        with self._lock:
            state = self._token
            expired = state is None or (
                self.clock() >= state.expires_at - TOKEN_REFRESH_MARGIN_SECONDS
            )
            if expired:
                state = self._fetch_token()
            return state.access_token, state.generation

    def _refresh_after_rejection(self, rejected: _AuthRejected) -> str:
        """Refresh once because ``rejected`` was refused — once PER GENERATION.

        The concurrent-download rule (review R-138-01). Threads racing on a token
        that expired mid-flight are all rejected on the SAME token. If each forced
        its own refresh, each refresh would supersede the last and every thread
        still holding a superseded token would be rejected again and raise — so a
        routine expiry failed part of the batch.

        So: refresh only if nobody has refreshed since the rejected token was
        ISSUED. The generation is captured when the request is built, so this is
        true regardless of how many threads are interleaved. One expiry, however
        many threads, costs exactly one refresh; and a token endpoint that refuses
        every token costs one refresh per rejected generation, never a herd.
        """
        with self._lock:
            if self._token_generation > rejected.generation:
                return self._token.access_token  # a sibling already refreshed
            return self._fetch_token().access_token

    # -- HTTP core ----------------------------------------------------------------

    def _raw(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> HttpResponse:
        """One authenticated request+response; raises only transport-level errors."""
        assert self.transport is not None
        token, generation = self._token_with_generation()
        merged = {
            "User-Agent": self.user_agent,
            "Accept": "application/fhir+json",
            **headers,
            "Authorization": f"Bearer {token}",
        }
        response = self.transport.request(
            method, url, headers=merged, body=body, timeout=self.timeout
        )
        if response.status in (400, 401):
            # CMS answers a bad or expired bearer token with 400 (measured) and a
            # spec-conformant server with 401. Both mean "this token is no good".
            raise _AuthRejected(response, generation)
        if response.status == 429:
            raise _RateLimited(response.header("retry-after"))
        return response

    def _require_trusted_url(self, url: str) -> None:
        """Refuse to send the bearer token anywhere but our own API host.

        The endpoints come from the server: ``Content-Location`` for the job and
        ``manifest.output[]``/``manifest.error[]`` for the files. A manifest is
        data, and data from a compromised or impersonated endpoint must not be
        able to move this client's credential to another host (design D-002: the
        token never leaves the environment it was issued for). The measured
        behaviour is that CMS serves both the API and its data files from one
        host, which is also what the scheme below enforces.
        """
        try:
            trusted = urllib.parse.urlsplit(self.base_url)
            candidate = urllib.parse.urlsplit(url)
            trusted_origin = _normalized_origin(self.base_url)
            candidate_origin = _normalized_origin(url)
        except ValueError:
            # Second code review (v0.0.30): a malformed URL (e.g. an invalid
            # IPv6 literal, "https://[::1/x") makes urlsplit raise ValueError.
            # It must still be a REFUSAL with this function's typed error, not
            # a bare ValueError that the CLI reports without context.
            raise BCDATransportError(
                "refusing to send the BCDA bearer token to a malformed URL "
                f"({redact_url(url)})."
            ) from None
        userinfo_mismatch = (
            (candidate.username is not None and candidate.username != trusted.username)
            or (candidate.password is not None and candidate.password != trusted.password)
        )
        if (
            not candidate_origin[0]
            or not candidate_origin[1]
            or candidate_origin != trusted_origin
            or userinfo_mismatch
        ):
            raise BCDATransportError(
                "refusing to send the BCDA bearer token to a host it was not "
                f"issued for: {redact_url(url)} (the API is {redact_url(self.base_url)}). "
                "CMS serves export files from the API host; a manifest naming another "
                "host is not one this client will follow."
            )

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        """An authenticated request with ONE auth retry and Retry-After handling.

        A ``400``/``401`` forces a token refresh and one retry; a second
        rejection raises ``BCDAAuthError``. A ``429`` sleeps for ``Retry-After``
        before the next attempt, and raises ``BCDARateLimited`` once
        ``max_attempts`` is exhausted.
        """
        # Every authenticated request goes through here, which is the only place
        # that can guarantee the bearer token is not sent to a host we do not
        # trust: the poll URL comes from a Content-Location header and the
        # download/error URLs come from the manifest, so both are server-supplied
        # strings. Redirects are already refused for the same reason; following a
        # manifest entry off-host would be strictly worse than a redirect.
        self._require_trusted_url(url)
        extra = dict(headers or {})
        attempts = 0
        auth_retried = False
        total_wait = 0.0
        while True:
            attempts += 1
            try:
                return self._raw(method, url, headers=extra, body=None)
            except _AuthRejected as rejected:
                if auth_retried:
                    raise BCDAAuthError(
                        f"BCDA rejected a refreshed token for {method} {redact_url(url)} "
                        f"(HTTP {rejected.status}): {body_excerpt(rejected.body)}"
                    ) from None
                auth_retried = True
                self._refresh_after_rejection(rejected)
            except _RateLimited as limited:
                if attempts >= self.max_attempts:
                    raise BCDARateLimited(
                        f"BCDA rate-limited {method} {redact_url(url)} after {attempts} "
                        f"attempts ({total_wait:.0f}s waited)",
                        attempts=attempts,
                        total_wait_seconds=total_wait,
                    ) from None
                wait = retry_after_seconds(limited.retry_after, attempts)
                self.sleep(wait)
                total_wait += wait

    # -- jobs ----------------------------------------------------------------------

    def start_export(
        self,
        *,
        resource_types: Sequence[str] | None = None,
        since: str | None = None,
        group: str = "all",
    ) -> BCDAJob:
        """``GET /api/v3/Group/{group}/$export`` → a job (``202`` + ``Content-Location``)."""
        if group not in ("all", "runout"):
            raise BCDAConfigError("group must be 'all' or 'runout'")
        params: list[tuple[str, str]] = []
        if resource_types is not None:
            validated = validate_resource_types(resource_types)
            params.append(("_type", ",".join(validated)))
        if since:
            params.append(("_since", since))
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{self.base_url}/api/v3/Group/{group}/$export{query}"
        response = self._request("GET", url, headers={"Prefer": "respond-async"})
        if response.status != 202:
            raise BCDAJobError(
                f"BCDA did not accept the export request (HTTP {response.status}): "
                f"{body_excerpt(response.body)}",
                status=response.status,
            )
        location = response.header("content-location")
        if not location or not location.strip():
            raise BCDAJobError(
                "BCDA accepted the export but sent no Content-Location header",
                status=response.status,
            )
        status_url = urllib.parse.urljoin(url, location.strip())
        parsed_status = urllib.parse.urlsplit(status_url)
        job_id = parsed_status.path.rstrip("/").rsplit("/", 1)[-1]
        if not job_id:
            raise BCDAJobError(
                f"BCDA Content-Location {redact_url(status_url)!r} carries no job id",
                status=response.status,
            )
        return BCDAJob(
            job_id=job_id,
            status_url=status_url,
            request=url,
        )

    def _poll_with_retry_after(
        self, job: BCDAJob
    ) -> tuple[int, ExportManifest | None, str | None, str | None]:
        response = self._request("GET", job.status_url)
        progress = response.header("x-progress")
        if response.status == 200:
            try:
                payload = json.loads(decode_body(response, url=job.status_url))
            except (ValueError, UnicodeDecodeError) as exc:
                raise BCDAJobError(
                    f"BCDA job {job.job_id} manifest is not valid JSON: {exc}",
                    status=response.status,
                    job_id=job.job_id,
                ) from None
            try:
                manifest = ExportManifest.from_response(payload)
            except BCDAJobError as exc:
                raise BCDAJobError(
                    f"BCDA job {job.job_id} manifest is not a valid manifest: {exc}",
                    status=response.status,
                    job_id=job.job_id,
                ) from None
            return 200, manifest, None, None
        if response.status == 202:
            return 202, None, progress, response.header("retry-after")
        raise BCDAJobError(
            f"BCDA job {job.job_id} status request answered HTTP {response.status}: "
            f"{body_excerpt(response.body)}",
            status=response.status,
            job_id=job.job_id,
        )

    def poll(self, job: BCDAJob) -> tuple[int, ExportManifest | None, str | None]:
        """``GET /api/v3/jobs/{id}`` → ``(status, manifest, progress)``.

        ``progress`` is passed through as the opaque string CMS sends (measured:
        ``In Progress (25%)``); no behaviour depends on its punctuation.
        """
        status, manifest, progress, _ = self._poll_with_retry_after(job)
        return status, manifest, progress

    def wait_for_job(self, job: BCDAJob) -> ExportManifest:
        """Poll until ``200``, honouring ``Retry-After`` on ``202`` or backing off."""
        deadline = self.clock() + self.job_timeout
        interval = self.poll_interval
        while True:
            status, manifest, progress, retry_after = self._poll_with_retry_after(job)
            if status == 200 and manifest is not None:
                return manifest
            if self.clock() >= deadline:
                raise BCDAJobError(
                    f"BCDA job {job.job_id} did not finish within {self.job_timeout:.0f}s "
                    f"(last status {status}, progress {progress!r}); resume it with "
                    "--resume <job id> - it keeps running on CMS's side",
                    status=status,
                    job_id=job.job_id,
                )
            hint = _parse_retry_after_delay(retry_after)
            if hint is not None:
                wait = hint
            else:
                wait = interval
                interval = min(interval * 2, MAX_POLL_INTERVAL_SECONDS)
            self.sleep(wait)

    def cancel(self, job_id: str) -> int:
        """``DELETE /api/v3/jobs/{id}``; returns the status CMS answered with."""
        _validate_job_id(job_id)
        response = self._request("DELETE", f"{self.base_url}/api/v3/jobs/{job_id}")
        return response.status

    def list_jobs(self, *, limit: int = 10) -> list[dict[str, Any]]:
        """``GET /api/v3/jobs`` — recent jobs as plain dicts (newest first).

        A read-only convenience: CMS answers a Bundle of ``Task`` resources with
        no stable ordering guarantee, so the rows are sorted by ``executionPeriod.start``
        when present. An empty history is a ``404`` and yields ``[]``.
        """
        response = self._request("GET", f"{self.base_url}/api/v3/jobs")
        if response.status == 404:
            return []
        if response.status != 200:
            raise BCDAJobError(
                f"BCDA job history answered HTTP {response.status}: {body_excerpt(response.body)}",
                status=response.status,
            )
        try:
            bundle = json.loads(decode_body(response, url=f"{self.base_url}/api/v3/jobs"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BCDAJobError(
                f"BCDA job history is not valid JSON: {exc}",
                status=response.status,
            ) from None
        if not isinstance(bundle, Mapping):
            raise BCDAJobError(
                f"BCDA job history must be a JSON object, got {type(bundle).__name__}",
                status=response.status,
            )
        raw_entries = bundle.get("entry")
        if raw_entries is None:
            entries: Sequence[Any] = ()
        elif isinstance(raw_entries, list):
            entries = raw_entries
        else:
            raise BCDAJobError(
                f"BCDA job history 'entry' must be a JSON array, got {type(raw_entries).__name__}",
                status=response.status,
            )
        rows: list[dict[str, Any]] = []
        for entry in entries:
            # Job history is a convenience view, and CMS is entitled to add or
            # reshape elements. A malformed entry yields a blank row rather than
            # an AttributeError that would take down `fhir4ds bcda jobs`.
            task = entry.get("resource") if isinstance(entry, dict) else None
            if not isinstance(task, dict):
                continue
            period = task.get("executionPeriod")
            if not isinstance(period, dict):
                period = {}
            identifier = task.get("identifier")
            identifier_value = (
                identifier.get("value") if isinstance(identifier, dict) else None
            )
            raw_inputs = task.get("input")
            inputs = raw_inputs if isinstance(raw_inputs, list) else ()
            rows.append(
                {
                    "job_id": str(identifier_value or "") or str(period.get("start") or ""),
                    "status": task.get("status"),
                    "started": period.get("start"),
                    "finished": period.get("end"),
                    "request": next(
                        (
                            inp.get("valueString")
                            for inp in inputs
                            if isinstance(inp, dict) and inp.get("valueString")
                        ),
                        None,
                    ),
                }
            )
        rows.sort(key=lambda row: str(row.get("started") or ""), reverse=True)
        return rows[: max(0, limit)]

    # -- downloads --------------------------------------------------------------------

    def download(self, url: str, *, dest: str) -> DownloadedFile:
        """Fetch one file to ``dest`` (mode ``0600``), verifying it is complete.

        An auth failure retries once **from byte 0** with a fresh token; the file
        is simply rewritten, never appended to (design D-005). A ``429`` honours
        ``Retry-After`` within the same attempt budget.
        """
        attempts = 0
        auth_retried = False
        total_wait = 0.0
        while True:
            attempts += 1
            try:
                return self._download_once(url, dest)
            except _AuthRejected as rejected:
                if auth_retried:
                    raise BCDAAuthError(
                        "BCDA rejected a refreshed token for a file download "
                        f"({redact_url(url)})"
                    ) from None
                auth_retried = True
                self._refresh_after_rejection(rejected)
            except _RateLimited as limited:
                if attempts >= self.max_attempts:
                    raise BCDARateLimited(
                        f"BCDA rate-limited a file download ({redact_url(url)}) after "
                        f"{attempts} attempts ({total_wait:.0f}s waited)",
                        attempts=attempts,
                        total_wait_seconds=total_wait,
                    ) from None
                wait = retry_after_seconds(limited.retry_after, attempts)
                self.sleep(wait)
                total_wait += wait

    def _download_once(self, url: str, dest: str) -> DownloadedFile:
        assert self.transport is not None
        self._require_trusted_url(url)
        token, generation = self._token_with_generation()
        merged = {
            "User-Agent": self.user_agent,
            "Accept": "application/fhir+json",
            "Accept-Encoding": "gzip",
            "Authorization": f"Bearer {token}",
        }
        response = self.transport.request(
            "GET", url, headers=merged, body=None, timeout=self.timeout
        )
        if response.status in (400, 401):
            raise _AuthRejected(response, generation)
        if response.status == 429:
            raise _RateLimited(response.header("retry-after"))
        if response.status == 404:
            raise BCDATransportError(
                f"the export file {redact_url(url)} is gone (HTTP 404): files expire "
                "24 hours after the job completes; restart the export"
            )
        if response.status != 200:
            raise BCDATransportError(
                f"GET {redact_url(url)} answered HTTP {response.status}: "
                f"{body_excerpt(response.body)}"
            )
        data = decode_body(response, url=url)
        write_private(dest, data)
        return DownloadedFile(url=url, resource_type=None, path=dest, decoded_bytes=len(data))

    # -- error files ---------------------------------------------------------------------

    def fetch_error_report(self, manifest: ExportManifest) -> ErrorReport:
        """Fetch and parse every error file the manifest names.

        An error entry whose file cannot be fetched or parsed raises, because an
        unreadable error report must never be read as "no errors" (design D-004).
        """
        files: list[str] = []
        issues: list[ErrorIssue] = []
        for index, entry in enumerate(manifest.error):
            if not isinstance(entry, Mapping):
                raise BCDAJobError(
                    f"export manifest error[{index}] must be a JSON object, "
                    f"got {type(entry).__name__}"
                )
            url = entry.get("url")
            if not isinstance(url, str) or not url.strip():
                raise BCDAJobError(
                    f"export manifest error[{index}] must have a non-empty string 'url'"
                )
            response = self._request(
                "GET", url, headers={"Accept": "*/*", "Accept-Encoding": "gzip"}
            )
            if response.status != 200:
                raise BCDATransportError(
                    "the manifest names an error file that could not be fetched "
                    f"(HTTP {response.status}): {redact_url(url)}"
                )
            data = decode_body(response, url=url)
            for line_no, line in enumerate(
                data.decode("utf-8-sig", errors="replace").splitlines(), 1
            ):
                line = line.strip()
                if not line:
                    continue
                try:
                    outcome = json.loads(line)
                except ValueError as exc:
                    raise BCDATransportError(
                        f"error file {redact_url(url)} holds a line that is not JSON "
                        f"(line {line_no}): {exc}"
                    ) from None
                if not isinstance(outcome, dict):
                    raise BCDAJobError(
                        f"error file {redact_url(url)} line {line_no} must be a JSON "
                        f"OperationOutcome object, got {type(outcome).__name__}",
                        job_id=manifest.job_id,
                    )
                raw_issues = outcome.get("issue")
                if not isinstance(raw_issues, list) or not raw_issues:
                    raise BCDAJobError(
                        f"error file {redact_url(url)} line {line_no} OperationOutcome "
                        "must carry a non-empty 'issue' array",
                        job_id=manifest.job_id,
                    )
                for issue_idx, issue in enumerate(raw_issues):
                    if not isinstance(issue, dict):
                        raise BCDAJobError(
                            f"error file {redact_url(url)} line {line_no} "
                            f"issue[{issue_idx}] must be a JSON object, "
                            f"got {type(issue).__name__}",
                            job_id=manifest.job_id,
                        )
                    issues.append(
                        ErrorIssue(
                            severity=str(issue.get("severity") or "unknown"),
                            code=str(issue.get("code") or "unknown"),
                            diagnostics=(
                                str(issue.get("diagnostics"))
                                if issue.get("diagnostics") is not None
                                else None
                            ),
                        )
                    )
            files.append(redact_url(url))
        return ErrorReport(files=tuple(files), issues=tuple(issues))


def _normalized_origin(url: str) -> tuple[str, str, int | None]:
    """Return ``(scheme, host, effective_port)`` with case and default-port normalization."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        return ("", "", None)
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return (scheme, host, port)


def _require_secure_base_url(base_url: str) -> None:
    """Refuse a base URL a bearer token would travel over in plaintext.

    ``https://`` is required. The one exception is a loopback host, which never
    leaves the machine: it exists so the test stub (a plain ``http.server`` on
    ``127.0.0.1``) can stand in for CMS without the production client gaining an
    insecure knob. CMS itself serves https only.
    """
    from urllib.parse import urlsplit

    parts = urlsplit(base_url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme == "https" and host:
        return
    if scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return
    raise BCDATransportError(
        f"base_url_override must be an https:// URL, got {scheme}://{host or '?'}: "
        "a bearer token must never travel over plaintext http"
    )


def _parse_retry_after_delay(
    value: str | None, *, now_epoch: float | None = None
) -> float | None:
    """Parse RFC 9110 §10.2.3 ``Retry-After`` (delay-seconds or HTTP-date) in seconds."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        asked = float(text)
    except ValueError:
        asked = None
    if asked is not None:
        if math.isfinite(asked) and asked >= 0:
            return min(asked, MAX_RETRY_AFTER_SECONDS)
        return None

    from datetime import timezone
    from email.utils import parsedate_to_datetime

    try:
        target = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if target is None:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    now = time.time() if now_epoch is None else now_epoch
    delay = target.timestamp() - now
    return min(max(0.0, delay), MAX_RETRY_AFTER_SECONDS)


def retry_after_seconds(
    value: str | None, attempt: int, *, now_epoch: float | None = None
) -> float:
    """The seconds to wait before retrying a ``429``.

    Honours ``Retry-After`` (delay-seconds or RFC 9110 HTTP-date) verbatim up to
    ``MAX_RETRY_AFTER_SECONDS``; a missing or malformed header falls back to
    exponential backoff.
    """
    parsed = _parse_retry_after_delay(value, now_epoch=now_epoch)
    if parsed is not None:
        return parsed
    return min(2.0**attempt, MAX_RETRY_AFTER_SECONDS)


def parse_expires_in(value: Any) -> float:
    """``expires_in`` as seconds. CMS sends the JSON *string* ``"1200"`` (measured)."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return TOKEN_LIFETIME_SECONDS
    if not (seconds > 0) or seconds != seconds:  # non-positive or NaN
        return TOKEN_LIFETIME_SECONDS
    return min(seconds, TOKEN_LIFETIME_SECONDS)
