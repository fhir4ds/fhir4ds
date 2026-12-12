"""Typed domain model for CQL artifact distribution.

FDD: ``fhir4ds-private/docs/architecture/plans/FEATURE_CQL_ARTIFACT_DISTRIBUTION.md``
§4.2. These dataclasses are PURE STATE (engineering standards §3): no I/O, no
clock reads, no network, no framework. They are the vocabulary the pure domain
functions (``feed``, ``closure``, ``lock``, ``readiness``) and the
infrastructure layer (``transport``, ``store``, ``registry``, ``resolve``)
share.

Layering rule (FDD §4.2): no module in the domain half may import
``urllib``/``socket``/``ssl``/``http*`` or perform a file write or clock read.
``fhir4ds/cql/tests/unit/test_artifacts_import_isolation.py`` enforces it with
an AST scan, so keep this module importable in a bare interpreter.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .errors import ArtifactResolutionError

__all__ = [
    "LOCK_SCHEMA",
    "ArtifactKind",
    "ClosureGraph",
    "EdgeKind",
    "FeedItem",
    "FeedItem",
    "LibraryContent",
    "LibraryNode",
    "LibrarySource",
    "LockFile",
    "LockProvenance",
    "LockVerification",
    "MaterializedClosure",
    "PackageManifest",
    "PackageRef",
    "ReadinessEntry",
    "ReadinessReport",
    "ReadinessStatus",
    "TerminologyRef",
    "ValueSetSource",
    "VerificationOutcome",
    "parse_canonical",
    "split_canonical_version",
]

#: Schema id of the lock file (FDD §4.4). Bumping this is a breaking change for
#: every consumer that verifies a lock, so it is compared verbatim.
LOCK_SCHEMA = "fhir4ds-artifact-lock/1"


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class PackageRef:
    """A FHIR package identity: ``name`` + ``version``.

    NOT the resolution key for library edges — see :func:`split_canonical_version`
    and FDD §3.2: an edge target is a bare canonical with no package id, so the
    walker resolves by ``(canonical url, version)`` across the whole closure and
    never by package id or name.
    """

    id: str
    version: str

    @classmethod
    def parse(cls, spec: str) -> PackageRef:
        """Parse the ``<id>#<version>`` spelling used on the CLI.

        The separator is ``#`` because a package id contains dots and never a
        ``#`` (FDD §4.9 makes the same split for feed titles). A spec without
        ``#`` is a typed error rather than a guess at "latest" — run-time
        ``latest`` resolution is non-reproducible by construction (FDD E3/§9.10).
        """
        if not isinstance(spec, str) or not spec.strip():
            raise ArtifactResolutionError(
                f"package reference must be a non-empty '<id>#<version>' string, got {spec!r}"
            )
        identifier, sep, version = spec.strip().rpartition("#")
        if not sep or not identifier or not version:
            raise ArtifactResolutionError(
                "package reference must be '<id>#<version>' "
                f"(e.g. 'hl7.fhir.uv.cql#2.0.0'), got {spec!r}. "
                "Resolving a moving 'latest' tag is deliberately unsupported."
            )
        return cls(id=identifier, version=version)

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.id}#{self.version}"


@dataclass(frozen=True)
class PackageManifest:
    """The subset of a package's ``package.json`` the walker needs."""

    ref: PackageRef
    dependencies: Mapping[str, str] = field(default_factory=dict)
    canonical: str | None = None
    fhir_versions: Sequence[str] = ()
    kind: str | None = None
    tarball_sha256: str | None = None
    tarball_bytes: int = 0


@dataclass(frozen=True)
class FeedItem:
    """One item of a FHIR package feed (FDD §4.9, E4/E5).

    ``version`` is the version the feed's ``<title>`` advertises;
    ``link_version`` is what the tarball URL actually serves. They are recorded
    SEPARATELY because they disagree in the wild (E4: a title of
    ``1.0.0-ballot`` served from a ``1.0.0-202701-ballot`` path), and silently
    picking one would make a lock's provenance lie about where the bytes came
    from.
    """

    id: str
    version: str | None
    link: str
    link_version: str | None = None
    fhir_version: str | None = None
    kind: str | None = None
    pub_date: str | None = None
    details: str | None = None
    guid: str | None = None

    @property
    def ref(self) -> PackageRef | None:
        """``PackageRef`` for the item, or None when the title carried no version."""
        if not self.id or not self.version:
            return None
        return PackageRef(id=self.id, version=self.version)

    @property
    def version_disagreement(self) -> tuple[str, str] | None:
        """``(title_version, link_version)`` when they differ (the E4 hazard)."""
        if self.version and self.link_version and self.version != self.link_version:
            return (self.version, self.link_version)
        return None


def split_canonical_version(resource_ref: str) -> tuple[str, str | None]:
    """Split ``<canonical>[|<version>]`` on the FIRST ``|`` only.

    Two measured shapes force this (FDD §4.5.2):
    a CodeSystem edge whose *version* is itself a URI
    (``http://snomed.info/sct|http://snomed.info/sct/…/version/20250301``), and
    a ValueSet edge whose version is a date (``…|20160929``). Never assume the
    version is numeric, and never split on more than one ``|``.
    """
    if not isinstance(resource_ref, str):
        return "", None
    url, sep, version = resource_ref.partition("|")
    return url.strip(), (version.strip() if sep and version.strip() else None)


def parse_canonical(url: str) -> tuple[str | None, str | None]:
    """Return ``(resource_type, id)`` for ``…/<Type>/<id>`` canonicals.

    Used only for target-kind classification (FDD §4.5.2). Returns
    ``(None, None)`` for anything that is not that shape — never raises, because
    classification must tolerate 83 third-party feeds' spellings.
    """
    if not isinstance(url, str) or "/" not in url:
        return None, None
    parts = [p for p in url.rstrip("/").split("/") if p]
    if len(parts) < 2:
        return None, None
    return parts[-2], parts[-1]


class EdgeKind:
    """Target kinds a ``relatedArtifact[depends-on]`` edge can name (FDD §4.5.2)."""

    LIBRARY = "library"
    MODEL_INFO = "model-info"
    VALUE_SET = "value-set"
    CODE_SYSTEM = "code-system"
    UNRECOGNISED = "unrecognised"


class ArtifactKind:
    """The three-way content classification of a ``Library`` (FDD §4.5.1)."""

    READABLE = "readable"
    OPAQUE = "opaque"


@dataclass(frozen=True)
class LibraryContent:
    """One ``Library.content[]`` entry, already base64-decoded."""

    content_type: str
    data: bytes


@dataclass(frozen=True)
class TerminologyRef:
    """A terminology reference carried by the closure.

    Identity + provenance only — never codes, expansions or hosting (INV-7).
    """

    url: str
    kind: str  # EdgeKind.VALUE_SET | EdgeKind.CODE_SYSTEM
    declared_in: str | None = None
    package: PackageRef | None = None
    version: str | None = None


@dataclass(frozen=True)
class ValueSetSource:
    """A ``ValueSet`` resource found in the closure — the readiness inventory.

    Carries identity, provenance and *presence of an expansion* only. The
    expansion itself is never read into the report (INV-7), because a report
    over references is the one thing this layer can publish without hosting
    licensed content.
    """

    url: str
    version: str | None = None
    package: PackageRef | None = None
    sha256: str | None = None
    last_updated: str | None = None
    has_expansion: bool = False
    has_compose: bool = False


@dataclass
class LibrarySource:
    """A ``Library`` resource found somewhere in the extracted closure.

    ``raw`` is the resource JSON exactly as it appeared in the package; the
    domain walker works from ``resource`` (already decoded) so it needs no I/O.
    """

    resource: Mapping[str, Any]
    package: PackageRef
    path: str
    sha256: str

    @property
    def name(self) -> str:
        return str(self.resource.get("id") or self.resource.get("name") or "")

    @property
    def version(self) -> str | None:
        version = self.resource.get("version")
        return str(version) if version else None

    @property
    def url(self) -> str:
        return str(self.resource.get("url") or "")

    @property
    def library_type(self) -> str:
        """The ``type`` code of a Library.

        In R4 ``Library.type`` is a **CodeableConcept**, and ``hl7.fhir.uv.cql``
        2.0.0 really does emit ``{"coding":[{"system":…,"code":
        "model-definition"}]}`` (measured). Reading it with ``str()`` yielded a
        dict repr that never equals a code, which made every ModelInfo look like
        a logic library that had failed to parse. A bare string is tolerated for
        hand-written fixtures.
        """
        raw = self.resource.get("type")
        if isinstance(raw, str):
            return raw
        if isinstance(raw, Mapping):
            for coding in raw.get("coding") or []:
                if isinstance(coding, Mapping) and isinstance(coding.get("code"), str):
                    return str(coding["code"])
            if isinstance(raw.get("text"), str):
                return str(raw["text"])
        return ""

    def contents(self) -> list[LibraryContent]:
        """Return the base64-decoded ``content[]`` entries.

        A malformed base64 payload yields no entry rather than raising: content
        classification (FDD §4.5.1) must degrade a bad entry to ``opaque``, not
        abort a whole closure walk.
        """
        import base64
        import binascii

        out: list[LibraryContent] = []
        for entry in self.resource.get("content") or []:
            if not isinstance(entry, Mapping):
                continue
            content_type = entry.get("contentType")
            data = entry.get("data")
            if not isinstance(content_type, str) or not isinstance(data, str):
                continue
            try:
                decoded = base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                continue
            out.append(LibraryContent(content_type=content_type, data=decoded))
        return out


@dataclass
class LibraryNode:
    """One node of the include closure.

    ``kind`` is the FDD §4.5.1 classification; ``edge_kind`` records the kind of
    the edge that reached it (a node can be reached only as a Library or a
    ModelInfo — terminology targets are never nodes).
    """

    source: LibrarySource
    kind: str
    url: str
    version: str | None
    edge_kind: str = EdgeKind.LIBRARY
    declared_in: tuple[str, ...] = ()
    includes: tuple[tuple[str, str | None, str | None], ...] = ()

    @property
    def name(self) -> str:
        return self.source.name

    @property
    def package(self) -> PackageRef:
        return self.source.package


@dataclass
class ClosureGraph:
    """The pure result of ``walk_closure`` (FDD §4.5).

    ``dangling_edges``, ``ambiguities``, ``unclassified_edges`` and
    ``unresolved_opaque_required`` are DIAGNOSTICS, not repairs: v0 reports an
    authoring defect and never silently satisfies it with another version
    (FDD §9.14). Each is a tuple of small dicts so the readiness report and the
    CLI can serialise them verbatim.
    """

    root: PackageRef
    nodes: tuple[LibraryNode, ...] = ()
    terminology: tuple[TerminologyRef, ...] = ()
    #: Every ValueSet resource the walk saw — the readiness inventory (FDD §4.10).
    valuesets: tuple[ValueSetSource, ...] = ()
    dangling_edges: tuple[Mapping[str, Any], ...] = ()
    ambiguities: tuple[Mapping[str, Any], ...] = ()
    unclassified_edges: tuple[Mapping[str, Any], ...] = ()
    unresolved_opaque_required: tuple[Mapping[str, Any], ...] = ()

    @property
    def has_problems(self) -> bool:
        return bool(
            self.dangling_edges
            or self.ambiguities
            or self.unclassified_edges
            or self.unresolved_opaque_required
        )

    def node_for(self, url: str, version: str | None) -> LibraryNode | None:
        for node in self.nodes:
            if node.url == url and node.version == version:
                return node
        return None

    def by_name(self, name: str) -> list[LibraryNode]:
        return [n for n in self.nodes if n.name == name]


@dataclass
class MaterializedClosure:
    """A resolved closure on disk: graph + where its bytes live.

    ``root_dir`` is the atomic output directory; ``store_dir`` is the
    content-addressed store the tarballs were unpacked into.
    """

    graph: ClosureGraph
    root_dir: str
    store_dir: str
    packages: Mapping[PackageRef, PackageManifest] = field(default_factory=dict)
    lock: LockFile | None = None


# ---------------------------------------------------------------------------
# Lock
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LockProvenance:
    """Non-identity provenance (FDD §4.4.2).

    Explicitly OUTSIDE the digested identity projection: ``tarball_url``,
    ``source``, ``feed`` and ``generated_at`` differ per origin/run for
    identical bytes. Compare locks by ``digest``, never by ``diff``.
    """

    generated_at: str | None = None
    producer_name: str = "fhir4ds"
    producer_version: str | None = None
    packages: tuple[Mapping[str, Any], ...] = ()
    libraries: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class LockFile:
    """A parsed lock: identity projection + digest + provenance (FDD §4.4)."""

    schema: str
    digest: str
    identity: Mapping[str, Any]
    provenance: LockProvenance | None = None


class VerificationOutcome:
    """``verify_closure`` verdicts (FDD §4.4.4).

    ``changed`` is deliberately DISTINCT from ``mismatch``: one means "upstream
    republished these bytes", the other "this file is not what it claims".
    Collapsing them hides the most likely real incident.
    """

    MATCH = "match"
    CHANGED = "changed"
    MISSING = "missing"
    MISMATCH = "mismatch"


@dataclass(frozen=True)
class LockVerification:
    """A verdict, not a boolean (FDD §4.4.4)."""

    outcome: str
    digest: str
    expected_digest: str
    detail: Sequence[str] = ()
    changed: Sequence[Mapping[str, Any]] = ()
    missing: Sequence[str] = ()
    mismatched: Sequence[Mapping[str, Any]] = ()

    @property
    def ok(self) -> bool:
        return self.outcome == VerificationOutcome.MATCH


# ---------------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------------


class ReadinessStatus:
    """The four readiness verdicts (FDD §4.10)."""

    RESOLVED = "resolved"
    ACCESS_GATED = "access_gated"
    MISSING = "missing"
    DRIFTED = "drifted"


@dataclass(frozen=True)
class ReadinessEntry:
    """One value-set reference and what the closure says about it.

    ``has_expansion`` distinguishes a compose-only ValueSet from one a consumer
    can actually enumerate — the two are not the same thing.
    """

    url: str
    status: str
    has_expansion: bool = False
    packages: tuple[str, ...] = ()
    versions: tuple[str, ...] = ()
    detail: str | None = None


@dataclass(frozen=True)
class ReadinessReport:
    """Terminology readiness over a closure (FDD §4.10).

    Carries no code list, no expansion and no hosting (INV-7): it is a report
    over *references*. ``dangling_edges`` and friends repeat the closure
    diagnostics because ``package readiness`` is the one command a publisher
    runs, so an E13-class authoring defect has to be visible there.
    """

    root: PackageRef
    entries: tuple[ReadinessEntry, ...] = ()
    dangling_edges: tuple[Mapping[str, Any], ...] = ()
    unclassified_edges: tuple[Mapping[str, Any], ...] = ()
    ambiguities: tuple[Mapping[str, Any], ...] = ()
    unresolved_opaque_required: tuple[Mapping[str, Any], ...] = ()

    def counts(self) -> dict[str, int]:
        counts = {
            ReadinessStatus.RESOLVED: 0,
            ReadinessStatus.ACCESS_GATED: 0,
            ReadinessStatus.MISSING: 0,
            ReadinessStatus.DRIFTED: 0,
        }
        for entry in self.entries:
            counts[entry.status] = counts.get(entry.status, 0) + 1
        return counts

    @property
    def has_problems(self) -> bool:
        """True when a publish gate should block (FDD §4.10.1)."""
        return bool(
            self.dangling_edges
            or self.ambiguities
            or self.unresolved_opaque_required
            or self.unclassified_edges
            or self.counts().get(ReadinessStatus.MISSING, 0)
        )


def unique_sorted(values: Iterable[str]) -> tuple[str, ...]:
    """Sorted, de-duplicated tuple — the canonical ordering helper (FDD §4.4.2)."""
    return tuple(sorted({v for v in values if v}))
