"""Registry, feed and tarball fetching (FDD §4.5 Stage A, §4.3, E1/E2/E4).

Split from ``resolve`` on purpose: this module knows about URLs and the
registry protocol, ``resolve`` knows about orchestration. Everything here goes
through a :class:`~fhir4ds.cql.artifacts.transport.Transport`, so the offline
tests inject one that raises and assert the call count stays zero.

Two measured facts shape it (FDD §3):

* **Per-version registry metadata omits dependencies** (E2), so resolving a
  closure REQUIRES the tarball — which is why a lock is load-bearing rather than
  decorative.
* **A feed's title version can disagree with the path it serves** (E4), so the
  located :class:`PackageSource` records both, and the version the tarball's own
  ``package.json`` declares is what the walker trusts.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .errors import ArtifactOfflineError, ArtifactResolutionError, FeedParseError
from .feed import parse_feed
from .transport import Transport, TransportError
from .types import FeedItem, PackageRef

__all__ = ["DEFAULT_REGISTRY_BASE", "PackageSource", "RegistryClient"]

DEFAULT_REGISTRY_BASE = "https://packages.fhir.org"


@dataclass(frozen=True)
class PackageSource:
    """Where a package's bytes come from, and what the origin claimed about them.

    ``title_version`` vs ``served_version`` is recorded verbatim rather than
    reconciled: the lock's provenance is the record of what happened, and E4
    shows a real feed where they differ.
    """

    ref: PackageRef
    tarball_url: str
    source: str = "registry"  # "registry" | "feed" | "mirror"
    feed: str | None = None
    pub_date: str | None = None
    fhir_version: str | None = None
    kind: str | None = None
    served_version: str | None = None


@dataclass
class RegistryClient:
    """Locate and download packages via feeds and/or the FHIR package registry.

    ``offline=True`` refuses to construct a network path at all: every locate or
    download raises :class:`ArtifactOfflineError` instead of attempting a
    request. ``calls`` is the transport's own counter (shared with the caller)
    and exists so a test can assert zero network attempts.
    """

    transport: Transport | None = None
    registry_base: str = DEFAULT_REGISTRY_BASE
    feeds: Sequence[str] = ()
    offline: bool = False
    _feed_cache: dict[str, tuple[FeedItem, ...]] = field(default_factory=dict)
    _metadata_cache: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    #: Feed failures seen while locating, as ``(feed_url, message)``.
    feed_errors: list[tuple[str, str]] = field(default_factory=list)

    # -- feeds ---------------------------------------------------------------

    def feed_items(self, feed_url: str) -> tuple[FeedItem, ...]:
        """Fetch and parse one feed (cached for the lifetime of the client)."""
        if feed_url in self._feed_cache:
            return self._feed_cache[feed_url]
        response = self._get(feed_url, what="feed")
        items = parse_feed(response, feed_url=feed_url)
        self._feed_cache[feed_url] = items
        return items

    def locate_in_feeds(self, ref: PackageRef) -> PackageSource | None:
        """Find ``ref`` in the configured feeds, or None.

        A feed that fails to parse is skipped with the failure recorded on the
        client rather than aborting the whole resolve: 83 third-party operators
        publish these and one broken feed must not make every package
        unresolvable. The skip is visible via :attr:`feed_errors`.
        """
        for feed_url in self.feeds:
            try:
                items = self.feed_items(feed_url)
            except (TransportError, ArtifactResolutionError, FeedParseError) as exc:
                self.feed_errors.append((feed_url, str(exc)))
                continue
            for item in items:
                if item.id != ref.id or item.version != ref.version:
                    continue
                return PackageSource(
                    ref=ref,
                    tarball_url=item.link,
                    source="feed",
                    feed=feed_url,
                    pub_date=item.pub_date,
                    fhir_version=item.fhir_version,
                    kind=item.kind,
                    served_version=item.link_version,
                )
        return None

    # -- registry ------------------------------------------------------------

    def package_metadata(self, package_id: str) -> Mapping[str, Any]:
        """Per-version registry metadata (E1/E2). Cached; no dependency data."""
        if package_id in self._metadata_cache:
            return self._metadata_cache[package_id]
        url = f"{self.registry_base.rstrip('/')}/{package_id}"
        body = self._get(url, what=f"registry metadata for {package_id}")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ArtifactResolutionError(
                f"registry metadata for {package_id!r} is not JSON: {exc}"
            ) from exc
        if not isinstance(payload, Mapping):
            raise ArtifactResolutionError(
                f"registry metadata for {package_id!r} is not a JSON object"
            )
        self._metadata_cache[package_id] = payload
        return payload

    def locate_in_registry(self, ref: PackageRef) -> PackageSource:
        """Resolve ``ref`` to a tarball URL via the registry.

        The per-version metadata's ``dist.tarball`` is used when present (E1
        measured it); otherwise the registry's conventional
        ``<base>/<id>/<version>`` download path, which is what the metadata
        itself points at. ``latest`` is never consulted: run-time tag
        resolution is non-reproducible by construction (E3).
        """
        metadata = self.package_metadata(ref.id)
        versions = metadata.get("versions")
        entry: Mapping[str, Any] | None = None
        if isinstance(versions, Mapping):
            candidate = versions.get(ref.version)
            if isinstance(candidate, Mapping):
                entry = candidate
        dist = entry.get("dist") if isinstance(entry, Mapping) else None
        tarball = dist.get("tarball") if isinstance(dist, Mapping) else None
        if not isinstance(tarball, str) or not tarball:
            tarball = f"{self.registry_base.rstrip('/')}/{ref.id}/{ref.version}"
        return PackageSource(
            ref=ref,
            tarball_url=tarball,
            source="registry",
            fhir_version=entry.get("fhirVersion") if isinstance(entry, Mapping) else None,
        )

    def locate(self, ref: PackageRef) -> PackageSource:
        """Feeds first (when configured), then the registry."""
        if self.feeds:
            found = self.locate_in_feeds(ref)
            if found is not None:
                return found
        return self.locate_in_registry(ref)

    # -- download ------------------------------------------------------------

    def download(self, source: PackageSource) -> bytes:
        """Download the tarball bytes for ``source``."""
        return self._get(
            source.tarball_url, what=f"tarball {source.ref}"
        )

    # -- internals -----------------------------------------------------------

    def _get(self, url: str, *, what: str) -> bytes:
        if self.offline:
            raise ArtifactOfflineError(
                f"offline: refusing to fetch {what} from {url}. "
                "Resolve once with network access, or warm the store."
            )
        if self.transport is None:
            raise ArtifactResolutionError(
                f"no transport configured, cannot fetch {what} from {url}"
            )
        response = self.transport.get(url)
        return response.data
