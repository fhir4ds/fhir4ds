"""Typed error tree for CQL artifact distribution.

FDD §4.2 fixes the names; FDD §3.2 fixes what the most important one must
carry. Design rules, from the engineering standards (§2 Error Integrity):

* No error here is raised for a condition the caller can be expected to ignore:
  a dangling edge, an ambiguity and a missing digest are all *loud*, because
  each one silently changes what a consumer's measure computes.
* Failures are never collapsed into a single message string. The E13 defect in
  HL7's own package (``ELMExample`` declares ``…/Library/FHIRHelpers|2.0.0``
  while the package ships ``4.0.1``) is only actionable if the error names the
  edge, the declaring library, the requested version **and** the versions that
  actually exist, so those are attributes, not prose.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

__all__ = [
    "ArtifactAmbiguityError",
    "ArtifactError",
    "ArtifactIntegrityError",
    "ArtifactLockSchemaError",
    "ArtifactOfflineError",
    "ArtifactResolutionError",
    "FeedParseError",
]


class ArtifactError(Exception):
    """Base class for every artifact-distribution failure.

    Deliberately NOT a ``ValueError``: a caller distinguishing "the feed is
    malformed" from "the user typed a bad argument" must branch on type, never
    on message text.
    """


class FeedParseError(ArtifactError):
    """A package feed could not be parsed safely (FDD §4.9).

    A feed is arbitrary bytes from any of 83 third-party hosts. Oversized
    bodies, ``DOCTYPE``/``ENTITY`` declarations (entity expansion), and a root
    element that is not RSS all land here rather than in the XML parser's own
    exception, which says nothing about which defence fired.
    """

    def __init__(self, message: str, *, feed_url: str | None = None) -> None:
        self.feed_url = feed_url
        super().__init__(f"{message} (feed: {feed_url})" if feed_url else message)


class ArtifactResolutionError(ArtifactError):
    """An artifact could not be resolved to bytes.

    Carries the E13 shape as structured data (FDD §3.2): ``edge_url``,
    ``version``, ``declared_in`` and ``available``. ``available`` is what makes
    "you asked for a version nobody published" different from "the package is
    missing", instead of the opaque ``could not be loaded`` this replaces.
    """

    def __init__(
        self,
        message: str,
        *,
        edge_url: str | None = None,
        version: str | None = None,
        declared_in: str | Sequence[str] | None = None,
        available: Iterable[str] | None = None,
        package: str | None = None,
    ) -> None:
        self.edge_url = edge_url
        self.version = version
        if declared_in is None:
            self.declared_in: tuple[str, ...] = ()
        elif isinstance(declared_in, str):
            self.declared_in = (declared_in,)
        else:
            self.declared_in = tuple(declared_in)
        self.available: tuple[str, ...] = tuple(sorted(available or ()))
        self.package = package
        super().__init__(message)

    def as_diagnostic(self) -> dict:
        """Serialise for the readiness report / CLI (FDD §4.10.1)."""
        return {
            "edge": f"{self.edge_url}|{self.version}"
            if self.version
            else (self.edge_url or ""),
            "url": self.edge_url,
            "version": self.version,
            "declared_in": list(self.declared_in),
            "available": list(self.available),
            "package": self.package,
            "message": str(self),
        }


class ArtifactIntegrityError(ArtifactError):
    """Bytes present but hash wrong — corruption or injection (FDD §4.4.4).

    Distinct from :class:`ArtifactResolutionError` on purpose: the lock's job is
    to make *this* case impossible to confuse with "upstream republished".
    """

    def __init__(
        self,
        message: str,
        *,
        expected_sha256: str | None = None,
        actual_sha256: str | None = None,
        location: str | None = None,
    ) -> None:
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256
        self.location = location
        super().__init__(message)


class ArtifactAmbiguityError(ArtifactError):
    """One canonical url resolving to two different contents (FDD §4.5 step 4c).

    Ambiguity is an error, not a guess, and it is decided by content sha256
    because version strings are not identity (FDD E4: ``-ballot``/``-snapshot``
    are republished in place).
    """

    def __init__(
        self,
        message: str,
        *,
        url: str | None = None,
        version: str | None = None,
        candidates: Sequence[object] | None = None,
    ) -> None:
        self.url = url
        self.version = version
        self.candidates: tuple[object, ...] = tuple(candidates or ())
        super().__init__(message)


class ArtifactOfflineError(ArtifactError):
    """A required digest is absent from the store and ``offline=True``.

    Raised by the pre-flight diff BEFORE any fetch, listing every missing
    digest and the package needing it (FDD §4.7), and the transport call count
    must be zero.
    """

    def __init__(self, message: str, *, missing: Sequence[tuple[str, str]] = ()) -> None:
        self.missing: tuple[tuple[str, str], ...] = tuple(missing)
        super().__init__(message)


class ArtifactLockSchemaError(ArtifactError):
    """The lock is unreadable or carries an unknown ``schema`` (FDD §4.4).

    Unknown schema is an error rather than a best-effort parse: a lock written
    by a future producer may express a different identity projection, and
    silently accepting it would compare two different things.
    """
