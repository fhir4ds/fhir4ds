"""HTTP transport for artifact fetching (FDD §4.2, INV-4/INV-5).

``urllib.request`` only: no third-party dependency is added (INV-6,
``git diff pyproject.toml`` stays empty). The transport is a *protocol* so the
offline tests can supply one that raises on every call and assert the call count
is zero (FDD §4.7), and so a caller can inject an authenticated transport
without this module growing an auth story it does not have (out of v0, §9.6).

Redirects matter here: the standard FHIR client follows them (E7) and a
Hugging Face tarball reaches the consumer through a >=2-hop chain (E6). urllib
follows redirects by default, so the immutable ``resolve/<commit-sha>/<path>``
and ``resolve/main/...`` forms both work.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from .errors import ArtifactError

__all__ = ["BinaryResponse", "Transport", "TransportError", "UrllibTransport"]

DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_BYTES = 512 * 1024 * 1024


class TransportError(ArtifactError):
    """A network fetch failed. Transient by nature (retry may help)."""


@dataclass(frozen=True)
class BinaryResponse:
    """A fetched body plus the metadata the lock's provenance records."""

    url: str
    data: bytes
    content_type: str | None = None
    status: int = 200
    #: Final URL after redirects, which is where the bytes actually came from.
    final_url: str | None = None


@runtime_checkable
class Transport(Protocol):
    """The one operation the artifact layer needs from the network."""

    def get(self, url: str, *, max_bytes: int | None = None) -> BinaryResponse:
        """Fetch ``url``, following redirects, and return its bytes."""


@dataclass
class UrllibTransport:
    """Stdlib transport. No auth, explicit timeout, bounded body.

    ``calls`` counts attempted fetches so a test can prove the offline path made
    ZERO of them (FDD §4.7) — a counter is the only way to assert a negative
    about the network.
    """

    timeout: float = DEFAULT_TIMEOUT
    max_bytes: int = DEFAULT_MAX_BYTES
    user_agent: str = "fhir4ds-artifacts"
    calls: list[str] = field(default_factory=list)

    def get(self, url: str, *, max_bytes: int | None = None) -> BinaryResponse:
        limit = max_bytes or self.max_bytes
        self.calls.append(url)
        request = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                content_type = response.headers.get("Content-Type")
                payload = response.read(limit + 1)
                if len(payload) > limit:
                    raise TransportError(
                        f"{url} exceeded the {limit}-byte transport cap"
                    )
                return BinaryResponse(
                    url=url,
                    data=payload,
                    content_type=content_type,
                    status=int(getattr(response, "status", 200) or 200),
                    final_url=response.geturl(),
                )
        except urllib.error.HTTPError as exc:
            raise TransportError(f"GET {url} failed with HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise TransportError(f"GET {url} failed: {exc.reason}") from exc
        except TimeoutError as exc:  # pragma: no cover - platform dependent
            raise TransportError(f"GET {url} timed out after {self.timeout}s") from exc
