"""CQL artifact distribution: publish / discover / resolve / pin (FHIR4-139).

FDD: ``fhir4ds-private/docs/architecture/plans/FEATURE_CQL_ARTIFACT_DISTRIBUTION.md``.

fhir4ds does not become a registry. It becomes a participant in the FHIR
package federation — a static feed plus tarballs — and builds only the layer
with no incumbent: the CQL include closure and its readiness.

Four capabilities, all client-side:

* **Resolve** — walk the package dependency closure *and* the CQL ``include``
  graph inside it, and fetch the bytes (:func:`resolve_closure`).
* **Pin** — a content-addressed lock so the same closure reproduces offline,
  byte-for-byte (:func:`read_lock` / :func:`write_lock`).
* **Wire** — :class:`PackageLibraryLoader`, which drops into the existing
  ``CQLToSQLTranslator(library_loader=...)`` seam.
* **Report** — terminology readiness over the closure's value-set *references*,
  with no licensed content and no hosting (:func:`build_readiness_report`).

Nothing here runs unless asked: importing this package changes no existing
behaviour, and ``include_paths``/``library_path`` closures keep working exactly
as before (INV-1).

The heavy half is the *whole* point of the split in FDD §4.2: the domain
modules (``types``, ``errors``, ``feed``, ``closure``, ``lock``, ``readiness``)
are pure — no network, no disk, no clock — so every defect class is testable
without a server. Everything in ``transport``/``store``/``registry``/``resolve``
is infrastructure.
"""

from __future__ import annotations

from .closure import walk_closure
from .errors import (
    ArtifactAmbiguityError,
    ArtifactError,
    ArtifactIntegrityError,
    ArtifactLockSchemaError,
    ArtifactOfflineError,
    ArtifactResolutionError,
    FeedParseError,
)
from .feed import MAX_FEED_BYTES, parse_feed
from .loader import PackageLibraryLoader
from .lock import lock_from_text, lock_to_text, verify_identity
from .publisher import BuildResult, build_feed, build_package
from .readiness import build_readiness_report, readiness_to_csv, readiness_to_dict, readiness_json
from .resolve import resolve_closure, verify_closure, write_lock
from .resolve import read_lock
from .resources import gated_terminology_patterns
from .store import Store, default_store_root
from .transport import BinaryResponse, Transport, TransportError, UrllibTransport
from .types import (
    LOCK_SCHEMA,
    ClosureGraph,
    FeedItem,
    LibraryNode,
    LibrarySource,
    LockFile,
    LockVerification,
    MaterializedClosure,
    PackageManifest,
    PackageRef,
    ReadinessEntry,
    ReadinessReport,
    ReadinessStatus,
    ValueSetSource,
    VerificationOutcome,
)

__all__ = [
    "ArtifactAmbiguityError",
    "ArtifactError",
    "ArtifactIntegrityError",
    "ArtifactLockSchemaError",
    "ArtifactOfflineError",
    "ArtifactResolutionError",
    "BinaryResponse",
    "BuildResult",
    "ClosureGraph",
    "FeedItem",
    "FeedParseError",
    "LOCK_SCHEMA",
    "LibraryNode",
    "LibrarySource",
    "LockFile",
    "LockVerification",
    "MAX_FEED_BYTES",
    "MaterializedClosure",
    "PackageLibraryLoader",
    "PackageManifest",
    "PackageRef",
    "ReadinessEntry",
    "ReadinessReport",
    "ReadinessStatus",
    "Store",
    "Transport",
    "TransportError",
    "UrllibTransport",
    "ValueSetSource",
    "VerificationOutcome",
    "build_feed",
    "build_package",
    "build_readiness_report",
    "default_store_root",
    "gated_terminology_patterns",
    "lock_from_text",
    "lock_to_text",
    "parse_feed",
    "read_lock",
    "readiness_json",
    "readiness_to_csv",
    "readiness_to_dict",
    "resolve_closure",
    "verify_closure",
    "verify_identity",
    "walk_closure",
    "write_lock",
]
