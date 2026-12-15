"""Typed errors for the CMS BCDA connector (FHIR4-138).

Every message here is built from REDACTED parts — status, reason, the URL's host
and path with any query stripped, a body excerpt capped at a few hundred bytes.
None is ever formatted from a request's headers, so no token or credential can
reach a log through an exception (design D-006).
"""

from __future__ import annotations

__all__ = [
    "BCDAAuthError",
    "BCDAConfigError",
    "BCDAError",
    "BCDAJobError",
    "BCDAPartialError",
    "BCDARateLimited",
    "BCDATransportError",
]

#: Longest slice of a response body that may appear in an error message.
BODY_EXCERPT_CHARS = 200


def redact_url(url: str) -> str:
    """Scheme + host[:port] + path of a URL, with userinfo, query, and fragment stripped.

    Userinfo (``user:pass@``) and query strings can carry credentials or signed
    tokens; the host and path carry the job id and file name an operator needs
    to act on.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        # Second code review (v0.0.30): ``urlsplit`` raises on a malformed
        # IPv6 literal ("Invalid IPv6 URL"). This function is called from
        # inside ``except`` handlers to build error messages, so it must
        # never raise - a second exception there would replace the original.
        return "<invalid url>"
    host = parts.hostname
    if not host:
        return parts.path
    if ":" in host:
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    authority = f"{host}:{port}" if port is not None else host
    return f"{parts.scheme}://{authority}{parts.path}" if parts.scheme else f"//{authority}{parts.path}"


def body_excerpt(body: bytes | str | None) -> str:
    """A short, printable excerpt of a response body for an error message."""
    if body is None:
        return ""
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    return " ".join(text.split())[:BODY_EXCERPT_CHARS]


class BCDAError(Exception):
    """Base class for every BCDA connector failure.

    Not a ``ValueError``: callers distinguishing "my configuration is wrong"
    from "CMS rate-limited me" must branch on type, never on message text.
    """


class BCDAConfigError(BCDAError):
    """The connector was configured incorrectly (missing env var, bad argument).

    Raised before any network request is attempted.
    """


class BCDATransportError(BCDAError):
    """An HTTP request failed at the transport level.

    Covers connection failures, timeouts, a refused redirect (design D-001: a
    redirect would forward the ``Authorization`` header to another host), and a
    response body that is truncated or does not match its declared length
    (design D-003). The message names the status, the redacted URL and a short
    body excerpt — never a request header.
    """


class BCDAAuthError(BCDAError):
    """CMS rejected the credentials, or a token could not be refreshed.

    The message carries the status CMS answered with and a body excerpt only.
    """


class BCDARateLimited(BCDAError):
    """A ``429`` persisted past the retry budget.

    ``attempts`` and ``total_wait_seconds`` say how long the client waited, so an
    operator can tell "rate-limited hard" from "rate-limited once".
    """

    def __init__(
        self, message: str, *, attempts: int = 0, total_wait_seconds: float = 0.0
    ) -> None:
        super().__init__(message)
        self.attempts = attempts
        self.total_wait_seconds = total_wait_seconds


class BCDAJobError(BCDAError):
    """The export job did not complete: a non-202/200 status, or an unknown job."""

    def __init__(self, message: str, *, status: int | None = None, job_id: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.job_id = job_id


class BCDAPartialError(BCDAError):
    """The export completed WITH errors, and the policy is to stop.

    The manifest named one or more ``OperationOutcome`` files whose issues carry
    ``severity: error`` or ``fatal`` — resources CMS could not produce. Under the
    default policy this raises BEFORE anything is loaded, because loading a
    fraction of a population yields a plausible, wrong measure.

    ``report`` is the parsed :class:`~fhir4ds.sources.bcda.types.ErrorReport`; its
    ``files`` and ``issue_counts`` are what an operator acts on.
    """

    def __init__(self, message: str, *, report: object | None = None) -> None:
        super().__init__(message)
        self.report = report
