"""No credential can leak (FHIR4-138 acceptance; design D-006).

The secret and the token are distinctive strings. Every surface a leak could
reach — ``repr``, ``str``, captured logs, raised exceptions and their whole
``__cause__`` chain, and the process argv — is captured and searched for both.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import duckdb
import pytest

from fhir4ds.sources.bcda.client import BCDAClient
from fhir4ds.sources.bcda.errors import BCDAConfigError, BCDATransportError
from fhir4ds.sources.bcda.source import BCDASource
from fhir4ds.sources.bcda.types import BCDACredentials

from ._stub import NOT_FOUND_ERROR_LINES, BCDAStubServer, StubScript

#: distinctive so a substring match cannot be a coincidence
SECRET = "s3cr3t-VALUE-that-must-never-leak"
TOKEN = "tok3n-VALUE-that-must-never-leak"


class _Capture:
    """Collects every log record and every exception raised inside the block."""

    def __init__(self) -> None:
        self.records: list[logging.LogRecord] = []
        self.exceptions: list[BaseException] = []
        self._handler = logging.Handler()
        self._handler.emit = lambda record: self.records.append(record)  # type: ignore[method-assign]

    def __enter__(self) -> _Capture:
        root = logging.getLogger()
        self._old_level = root.level
        root.addHandler(self._handler)
        root.setLevel(logging.DEBUG)
        return self

    def __exit__(self, *exc: Any) -> None:
        root = logging.getLogger()
        root.removeHandler(self._handler)
        root.setLevel(self._old_level)

    def text(self) -> str:
        """Everything that was logged or raised, including the cause chain."""
        parts = [logging.Formatter("%(message)s").format(r) for r in self.records]
        for exc in self.exceptions:
            seen: set[int] = set()
            current: BaseException | None = exc
            while current is not None and id(current) not in seen:
                seen.add(id(current))
                parts.append(f"{type(current).__name__}: {current}")
                parts.append(repr(current))
                current = current.__cause__ or current.__context__
        return "\n".join(parts)


def _sync_that_fails(script: StubScript, **source_kwargs: Any) -> str:
    """Drive a sync that FAILS; return every log line and exception it produced."""
    capture = _Capture()
    with capture, BCDAStubServer(script) as server:
        con = duckdb.connect()
        source = BCDASource(
            credentials=BCDACredentials(client_id="public-id", client_secret=SECRET),
            client=server.make_client(job_timeout=60.0),
            **source_kwargs,
        )
        try:
            source.sync(con)
        except Exception as exc:  # noqa: BLE001 - the leak test wants the failure
            capture.exceptions.append(exc)
    return capture.text()


# ---------------------------------------------------------------------------
# repr / str
# ---------------------------------------------------------------------------


def test_repr_and_str_of_every_object_redact_the_secret_and_the_token():
    creds = BCDACredentials(client_id="public-id", client_secret=SECRET)
    assert SECRET not in repr(creds)
    assert SECRET not in str(creds)
    assert SECRET not in f"{creds!r} {creds!s}"

    with BCDAStubServer(StubScript(tokens=[TOKEN])) as server:
        client = server.make_client()
        assert SECRET not in repr(client)
        client._current_token()
        assert TOKEN not in repr(client)
        assert TOKEN not in str(client)
        assert TOKEN not in repr(client._token), "the token state's repr must be blind too"


def test_from_env_names_the_missing_variable_without_echoing_a_value():
    with pytest.raises(BCDAConfigError) as excinfo:
        BCDACredentials.from_env(environ={})
    message = str(excinfo.value)
    assert "BCDA_CLIENT_ID" in message
    assert "BCDA_CLIENT_SECRET" in message

    with pytest.raises(BCDAConfigError) as excinfo:
        BCDACredentials.from_env(
            environ={"BCDA_CLIENT_ID": "id", "BCDA_CLIENT_SECRET": "   "}
        )
    assert "BCDA_CLIENT_SECRET" in str(excinfo.value)
    assert "BCDA_CLIENT_ID" not in str(excinfo.value), "only the missing one is named"


def test_from_env_reads_both_variables_and_strips_them():
    creds = BCDACredentials.from_env(
        environ={"BCDA_CLIENT_ID": "  id-123 ", "BCDA_CLIENT_SECRET": f" {SECRET} "}
    )
    assert creds.client_id == "id-123"
    assert creds.client_secret == SECRET


def test_an_empty_credential_is_rejected_at_construction():
    with pytest.raises(BCDAConfigError, match="non-empty"):
        BCDACredentials(client_id="id", client_secret="")
    with pytest.raises(BCDAConfigError, match="non-empty"):
        BCDACredentials(client_id="", client_secret=SECRET)


# ---------------------------------------------------------------------------
# failures: the dangerous surfaces
# ---------------------------------------------------------------------------


def test_no_secret_when_the_token_request_is_rejected():
    capture = _Capture()
    with capture, BCDAStubServer(StubScript(tokens=[TOKEN], token_reject_status=401)) as server:
        client = server.make_client()
        try:
            client._current_token()
        except Exception as exc:  # noqa: BLE001
            capture.exceptions.append(exc)
    text = capture.text()
    assert SECRET not in text, text
    assert TOKEN not in text
    # the Basic credential (base64 of id:secret) is not in the message either
    import base64

    basic = base64.b64encode(f"public-id:{SECRET}".encode()).decode()
    assert basic not in text
    assert "401" in text, "the failure itself is still fully described"


def test_no_secret_or_token_when_a_partial_error_is_raised():
    text = _sync_that_fails(StubScript(error_files=[NOT_FOUND_ERROR_LINES]))
    assert SECRET not in text
    assert "token-a" not in text
    assert "error/not-found" in text, "the error report is still fully described"


def test_no_secret_or_token_when_a_job_times_out():
    text = _sync_that_fails(StubScript(polls_in_progress=10_000))
    assert SECRET not in text
    assert "token-a" not in text
    assert "did not finish" in text


def test_no_secret_or_token_when_the_token_cannot_be_fetched_at_all():
    text = _sync_that_fails(StubScript(token_reject_status=500))
    assert SECRET not in text
    assert "token-a" not in text


def test_no_secret_or_token_when_downloads_are_rate_limited_forever():
    text = _sync_that_fails(StubScript(rate_limit_forever=(429, "7")))
    assert SECRET not in text
    assert "token-a" not in text
    assert "rate-limited" in text


# ---------------------------------------------------------------------------
# argv and the transport rule
# ---------------------------------------------------------------------------


def test_no_secret_in_argv():
    """Credentials are read from the environment; nothing puts them in argv."""
    joined = " ".join(sys.argv)
    assert SECRET not in joined
    assert "BCDA_CLIENT_SECRET" not in joined


def test_a_base_url_over_plaintext_http_is_refused():
    """A bearer token must never travel over plaintext http (loopback excepted)."""
    creds = BCDACredentials(client_id="id", client_secret=SECRET)
    with pytest.raises(BCDATransportError, match="plaintext http"):
        BCDAClient(credentials=creds, base_url_override="http://bcda.example.com")
    with pytest.raises(BCDATransportError, match="https://"):
        BCDAClient(credentials=creds, base_url_override="ftp://bcda.example.com")
    # loopback is the one exception: it never leaves the machine
    BCDAClient(credentials=creds, base_url_override="http://127.0.0.1:8000")
    BCDAClient(credentials=creds, base_url_override="https://api.bcda.cms.gov/")


def test_redact_url_and_client_repr_strip_userinfo_credentials():
    """QA-D08-002: user:pass@ credentials in URLs must never appear in redact_url, repr, or errors."""
    from fhir4ds.sources.bcda.errors import redact_url

    assert (
        redact_url("https://secret_user:super_pass@api.bcda.cms.gov/data/1?t=x#frag")
        == "https://api.bcda.cms.gov/data/1"
    )
    assert (
        redact_url("http://u:p@127.0.0.1:8080/api/v3/jobs/9?sig=abc")
        == "http://127.0.0.1:8080/api/v3/jobs/9"
    )
    assert (
        redact_url("http://u:p@[::1]:8080/api/v3/jobs/9?sig=abc")
        == "http://[::1]:8080/api/v3/jobs/9"
    )

    creds = BCDACredentials(client_id="public-id", client_secret=SECRET)
    client = BCDAClient(
        credentials=creds,
        base_url_override="https://secret_user:super_pass@sandbox.bcda.cms.gov",
    )
    assert "secret_user" not in repr(client)
    assert "super_pass" not in repr(client)
    assert "sandbox.bcda.cms.gov" in repr(client)

    with pytest.raises(BCDATransportError) as excinfo:
        client._require_trusted_url("https://other_user:other_pass@evil.example/data/1?k=v")
    msg = str(excinfo.value)
    assert "secret_user" not in msg and "super_pass" not in msg
    assert "other_user" not in msg and "other_pass" not in msg


def test_auth_rejected_does_not_hold_or_repr_raw_token():
    """REV-016: internal _AuthRejected must not store or expose the raw bearer token."""
    from fhir4ds.sources.bcda.client import HttpResponse, _AuthRejected

    exc = _AuthRejected(HttpResponse(401, {}, b"unauthorized"), generation=2)
    assert not hasattr(exc, "token")
    assert TOKEN not in repr(exc)
    assert TOKEN not in str(exc)
    assert "status=401" in repr(exc) and "generation=2" in repr(exc)


# ----------------------------------------------------------- second code review
# A malformed URL (invalid IPv6 literal) makes urllib's urlsplit raise
# ValueError. It must never surface as a bare ValueError: redact_url runs
# inside except handlers, and the trust gate must refuse with its typed error.


# Both of these make urllib's urlsplit raise ValueError ("Invalid IPv6 URL").
# (A non-numeric port such as "https://[::1]:bad" does NOT raise at split time
# and is not a malformed-URL case; the trust gate refuses it by origin.)
@pytest.mark.parametrize(
    "bad_url",
    ["https://[::1/x", "https://[not-ipv6"],
)
def test_v0030_review_redact_url_never_raises_on_a_malformed_url(bad_url):
    from fhir4ds.sources.bcda.errors import redact_url

    assert redact_url(bad_url) == "<invalid url>"


def test_v0030_review_trust_gate_refuses_a_malformed_url_with_a_typed_error():
    """The bearer-token gate fails CLOSED with BCDATransportError, and the
    refusal message does not echo the client secret."""
    client = BCDAClient(
        credentials=BCDACredentials(client_id="cid", client_secret=SECRET),
        base_url_override="https://api.example.test/api/v3",
    )
    with pytest.raises(BCDATransportError, match="malformed URL") as exc_info:
        client._require_trusted_url("https://[::1/x")
    assert SECRET not in str(exc_info.value)
