"""Resolution orchestration and atomic materialisation (FDD §4.5 Stage A, §4.7).

This module owns the only narrative the artifact layer has: locate → download →
store → extract → walk → materialise. It is also where the two failure
guarantees from F-7 live, because they are properties of *sequencing*:

* **Pre-flight before any fetch.** With a lock supplied, the required digest set
  is diffed against the store first. Any miss and ``offline=True`` raises
  :class:`ArtifactOfflineError` listing EVERY missing digest, with **zero**
  network attempts — so an air-gapped user learns everything that is missing in
  one run instead of one package at a time.
* **Atomic output.** Materialisation happens in ``<out>/.tmp-<pid>/`` and is
  moved into place with ``os.replace`` on success, so a failed resolve leaves no
  half-built closure for the next command to mistake for a complete one.

``read_lock``/``write_lock`` live here rather than in ``lock.py`` because a
domain module must not touch the disk (FDD §4.2 layering rule); the public API
re-exports them from the package.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .closure import walk_closure
from .errors import (
    ArtifactLockSchemaError,
    ArtifactOfflineError,
    ArtifactResolutionError,
)
from .lock import (
    digest_of,
    identity_from_closure,
    lock_from_text,
    lock_to_text,
    verification_with_store,
)
from .registry import DEFAULT_REGISTRY_BASE, RegistryClient
from .store import Store, sha256_bytes
from .transport import Transport, UrllibTransport
from .types import (
    LOCK_SCHEMA,
    ClosureGraph,
    LibrarySource,
    LockFile,
    LockProvenance,
    LockVerification,
    MaterializedClosure,
    PackageManifest,
    PackageRef,
    ValueSetSource,
)

__all__ = [
    "LOCK_FILENAME",
    "build_lock",
    "read_lock",
    "resolve_closure",
    "verify_closure",
    "write_lock",
]

LOCK_FILENAME = "fhir4ds-lock.json"


@dataclass
class _Accumulator:
    """Everything one resolve gathers before the pure walk runs."""

    manifests: dict[PackageRef, PackageManifest] = field(default_factory=dict)
    libraries: list[LibrarySource] = field(default_factory=list)
    valuesets: list[ValueSetSource] = field(default_factory=list)
    extracted: dict[PackageRef, Path] = field(default_factory=dict)
    origins: dict[PackageRef, Mapping[str, Any]] = field(default_factory=dict)


def resolve_closure(
    root: PackageRef,
    *,
    store: Store | None = None,
    transport: Transport | None = None,
    offline: bool = False,
    lock: LockFile | None = None,
    feeds: Sequence[str] = (),
    registry_base: str = DEFAULT_REGISTRY_BASE,
    out_dir: str | Path | None = None,
    generated_at: str | None = None,
    producer_version: str | None = None,
    compile_check: bool = False,
) -> MaterializedClosure:
    """Resolve ``root``'s package + include closure into the store.

    ``offline=True`` never constructs a network transport (FDD §4.7): it is
    refused outright when no ``store``/transport is usable, and the pre-flight
    digest diff decides success. ``lock`` pins the identities expected, so a
    replay resolves the same bytes and ``generate_at`` cannot change the digest.
    """
    target_store = store or Store.open()
    if offline and transport is not None:
        # An offline resolve must not be able to reach the network even if a
        # caller hands us a transport by mistake.
        transport = None
    client = RegistryClient(
        transport=None if offline else (transport or UrllibTransport()),
        registry_base=registry_base,
        feeds=tuple(feeds),
        offline=offline,
    )

    locked_digests: dict[PackageRef, str] = {}
    if lock is not None:
        for row in lock.identity.get("packages") or []:
            try:
                ref = PackageRef(id=str(row["id"]), version=str(row["version"]))
            except (KeyError, TypeError) as exc:
                raise ArtifactLockSchemaError(
                    f"lock package entry is malformed: {row!r}"
                ) from exc
            sha = row.get("sha256")
            if isinstance(sha, str) and sha:
                locked_digests[ref] = sha
        if offline:
            _preflight_offline(locked_digests, target_store)

    accumulator = _Accumulator()
    queue: list[PackageRef] = [root]
    queued: set[PackageRef] = {root}

    while queue:
        ref = queue.pop(0)
        digest = _ensure_package(
            ref,
            store=target_store,
            client=client,
            locked_digests=locked_digests,
            accumulator=accumulator,
        )
        package_dir = target_store.extract(digest)
        accumulator.extracted[ref] = package_dir
        # Carry the digest on the manifest: ``verify_closure`` recomputes the
        # identity projection from the closure, so the closure's own manifests
        # must be able to produce the SAME rows the lock recorded.
        manifest = replace(
            _read_manifest(ref, package_dir),
            tarball_sha256=digest,
            tarball_bytes=target_store.tarball_path(digest).stat().st_size,
        )
        accumulator.manifests[ref] = manifest
        _scan_package(manifest, package_dir, accumulator)
        for dependency_id, dependency_version in sorted(manifest.dependencies.items()):
            dependency = PackageRef(id=dependency_id, version=dependency_version)
            if dependency not in queued:
                queued.add(dependency)
                queue.append(dependency)

    graph = walk_closure(
        root, accumulator.manifests, accumulator.libraries, accumulator.valuesets
    )

    built_lock = build_lock(
        graph,
        accumulator.manifests,
        accumulator.origins,
        generated_at=generated_at,
        producer_version=producer_version,
        translate_verdicts=_translate_verdicts(graph) if compile_check else None,
    )

    if out_dir is not None:
        root_dir = _materialise(
            Path(out_dir), accumulator.extracted, root=root, lock=built_lock
        )
    else:
        root_dir = str(accumulator.extracted.get(root, target_store.root))

    return MaterializedClosure(
        graph=graph,
        root_dir=root_dir,
        store_dir=str(target_store.root),
        packages=accumulator.manifests,
        lock=built_lock,
    )


def _preflight_offline(locked: Mapping[PackageRef, str], store: Store) -> None:
    """Fail before touching the network, listing every missing digest (FDD §4.7)."""
    missing: list[tuple[str, str]] = []
    for ref, digest in sorted(locked.items(), key=lambda kv: (kv[0].id, kv[0].version)):
        if not store.has(digest):
            missing.append((str(ref), digest))
    if missing:
        listing = "; ".join(f"{ref} needs {digest}" for ref, digest in missing)
        raise ArtifactOfflineError(
            f"offline resolve cannot start: {len(missing)} package(s) absent from the "
            f"store ({listing}). No network request was attempted.",
            missing=missing,
        )


def _ensure_package(
    ref: PackageRef,
    *,
    store: Store,
    client: RegistryClient,
    locked_digests: Mapping[PackageRef, str],
    accumulator: _Accumulator,
) -> str:
    """Make sure ``ref``'s bytes are in the store; return their digest."""
    expected = locked_digests.get(ref)
    if expected and store.has(expected):
        store.verify_blob(expected)
        accumulator.origins[ref] = {
            "source": "store",
            "tarball_url": None,
            "bytes": store.tarball_path(expected).stat().st_size,
        }
        return expected

    if client.offline:
        raise ArtifactOfflineError(
            f"offline: {ref} is not in the store"
            + (f" as {expected}" if expected else " and no lock digest is recorded")
            + ". No network request was attempted."
        )

    source = client.locate(ref)
    payload = client.download(source)
    digest = store.put(payload, ref=ref, expected_sha256=expected)
    accumulator.origins[ref] = {
        "source": source.source,
        "tarball_url": source.tarball_url,
        "feed": source.feed,
        "pub_date": source.pub_date,
        "fhir_version": source.fhir_version,
        "kind": source.kind,
        "served_version": source.served_version,
        "bytes": len(payload),
    }
    return digest


def _read_manifest(ref: PackageRef, package_dir: Path) -> PackageManifest:
    """Read ``package.json`` and enforce the exact-version rule (FDD §9.5)."""
    manifest_path = package_dir / "package.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ArtifactResolutionError(
            f"package {ref} has no readable package.json: {exc}", package=str(ref)
        ) from exc
    if not isinstance(payload, Mapping):
        raise ArtifactResolutionError(
            f"package {ref} package.json is not an object", package=str(ref)
        )

    dependencies: dict[str, str] = {}
    for name, version in (payload.get("dependencies") or {}).items():
        if not isinstance(version, str):
            raise ArtifactResolutionError(
                f"package {ref} dependency {name!r} has a non-string version {version!r}",
                package=str(ref),
            )
        if not _is_exact_version(version):
            raise ArtifactResolutionError(
                f"package {ref} dependency {name!r} declares the constraint {version!r}; "
                "v0 resolves EXACT versions only (no range solver is shipped)",
                package=str(ref),
            )
        dependencies[str(name)] = version

    fhir_versions = payload.get("fhirVersions") or payload.get("fhirVersion") or []
    if isinstance(fhir_versions, str):
        fhir_versions = [fhir_versions]

    return PackageManifest(
        ref=ref,
        dependencies=dependencies,
        canonical=payload.get("canonical"),
        fhir_versions=tuple(str(v) for v in fhir_versions),
        kind=payload.get("type"),
    )


def _is_exact_version(version: str) -> bool:
    """True for an exact version, False for a range/constraint.

    Deliberately conservative: any of the range operators npm allows means a
    solver would be required, and FDD §9.5 says a mismatch raises instead.
    """
    text = version.strip()
    if not text:
        return False
    return not any(ch in text for ch in "<>=^~*| ") and not text.startswith("x")


def _scan_package(
    manifest: PackageManifest, package_dir: Path, accumulator: _Accumulator
) -> None:
    """Collect every ``Library`` and ``ValueSet`` resource in a package."""
    for path in sorted(package_dir.rglob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # A package may ship non-resource JSON (e.g. broken examples); one
            # unreadable file must not abort the closure walk.
            continue
        if not isinstance(payload, Mapping):
            continue
        resource_type = payload.get("resourceType")
        relative = str(path.relative_to(package_dir))
        if resource_type == "Library":
            accumulator.libraries.append(
                LibrarySource(
                    resource=payload,
                    package=manifest.ref,
                    path=relative,
                    sha256=sha256_bytes(path.read_bytes()),
                )
            )
        elif resource_type == "ValueSet":
            url = payload.get("url")
            if not isinstance(url, str) or not url:
                continue
            version = payload.get("version")
            meta = payload.get("meta") if isinstance(payload.get("meta"), Mapping) else {}
            accumulator.valuesets.append(
                ValueSetSource(
                    url=url,
                    version=str(version) if version else None,
                    package=manifest.ref,
                    sha256=sha256_bytes(path.read_bytes()),
                    last_updated=meta.get("lastUpdated") if isinstance(meta, Mapping) else None,
                    has_expansion=bool(payload.get("expansion")),
                    has_compose=bool(payload.get("compose")),
                )
            )


def build_lock(
    graph: ClosureGraph,
    packages: Mapping[PackageRef, PackageManifest],
    origins: Mapping[PackageRef, Mapping[str, Any]],
    *,
    generated_at: str | None = None,
    producer_version: str | None = None,
    translate_verdicts: Mapping[str, Mapping[str, Any]] | None = None,
) -> LockFile:
    """Build a lock: identity (digested) + provenance (explicitly not).

    ``packages`` must be the manifests resolution produced, each carrying its own
    ``tarball_sha256``/``tarball_bytes`` — the same objects the closure holds, so
    ``verify_closure`` recomputes a byte-identical identity.
    """
    identity = identity_from_closure(graph, packages)
    digest = digest_of(identity)

    package_provenance = []
    for ref in sorted(packages, key=lambda r: (r.id, r.version)):
        origin = dict(origins.get(ref) or {})
        package_provenance.append(
            {
                "id": ref.id,
                "version": ref.version,
                "tarball_url": origin.get("tarball_url"),
                "source": origin.get("source"),
                "feed": origin.get("feed"),
                "pub_date": origin.get("pub_date"),
                "fhir_version": origin.get("fhir_version"),
                "kind": origin.get("kind"),
            }
        )
    # FDD §4.4/§4.6: the compile verdict travels with the artifact. The three keys
    # are ALWAYS present so the schema is stable across locks; ``None`` means "this
    # producer did not compile anything" (a consuming resolve) as opposed to a
    # verdict of ``False``, which is a failed compile.
    verdicts = translate_verdicts or {}
    library_provenance = [
        {
            "name": node.name,
            "version": node.version,
            "package": node.package.id,
            "translate": {
                "ok": (verdicts.get(node.name) or {}).get("ok"),
                "sql_sha256": (verdicts.get(node.name) or {}).get("sql_sha256"),
                "fhir4ds_version": (
                    producer_version if verdicts.get(node.name) is not None else None
                ),
            },
        }
        for node in graph.nodes
    ]

    return LockFile(
        schema=LOCK_SCHEMA,
        digest=digest,
        identity=identity,
        provenance=LockProvenance(
            generated_at=generated_at,
            producer_name="fhir4ds",
            producer_version=producer_version,
            packages=tuple(package_provenance),
            libraries=tuple(library_provenance),
        ),
    )


def _materialise(
    out_dir: Path,
    extracted: Mapping[PackageRef, Path],
    *,
    root: PackageRef,
    lock: LockFile,
) -> str:
    """Atomically write the resolved closure to ``out_dir`` (FDD §4.7).

    Layout: ``<out>/<id>@<version>/…`` per package plus ``<out>/fhir4ds-lock.json``.
    The staging directory is removed on any failure, so no partial closure is
    ever left where a later command could read it as complete.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=str(out_dir), prefix=".tmp-"))
    try:
        for ref, path in extracted.items():
            destination = staging / f"{ref.id}@{ref.version}"
            shutil.copytree(path, destination)
        (staging / LOCK_FILENAME).write_text(lock_to_text(lock), encoding="utf-8")
        for entry in staging.iterdir():
            os.replace(entry, out_dir / entry.name)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return str(out_dir)


def _translate_verdicts(graph: ClosureGraph) -> Mapping[str, Mapping[str, Any]]:
    """Compile every library in the closure and return the verdicts (FDD §4.6).

    This is the ONE place a consumer can carry the publisher's claim without
    trusting it: it compiles the CQL that actually arrived. Any failure raises
    (``publisher.compile_verdicts`` -> ``ArtifactResolutionError``), because a
    closure that does not compile for fhir4ds is exactly what the flag is for.
    """
    from .publisher import compile_verdicts

    sources: dict[str, str] = {}
    for node in graph.nodes:
        for entry in node.source.contents():
            if entry.content_type == "text/cql":
                sources[node.name] = entry.data.decode("utf-8", errors="replace")
                break
    if not sources:
        return {}
    return compile_verdicts(sources)


def verify_closure(
    closure: MaterializedClosure,
    lock: LockFile,
    *,
    store: Store | None = None,
) -> LockVerification:
    """Verify a resolved closure against a lock (FDD §4.4.4).

    Store findings outrank an identity difference: corrupted bytes and absent
    bytes are decided first, because those are the dangerous readings of a
    digest that does not match. Only when every locked blob is present and
    correct does a digest difference mean "upstream republished".
    """
    target_store = store or Store.open(closure.store_dir)
    missing: list[str] = []
    mismatched: list[dict[str, Any]] = []

    for row in lock.identity.get("packages") or []:
        digest = row.get("sha256")
        if not isinstance(digest, str) or not digest:
            continue
        label = f"{row.get('id')}|{row.get('version')}"
        if not target_store.has(digest):
            missing.append(digest)
            continue
        actual = sha256_bytes(target_store.tarball_path(digest).read_bytes())
        if actual != digest:
            mismatched.append({"library": label, "was": digest, "now": actual})

    current = identity_from_closure(closure.graph, closure.packages)
    return verification_with_store(
        current=current,
        locked=lock.identity,
        locked_digest=lock.digest,
        missing_digests=missing,
        mismatched=mismatched,
    )


def read_lock(path: str | Path) -> LockFile:
    """Read a lock from disk (infrastructure wrapper around the pure parser)."""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ArtifactLockSchemaError(f"cannot read lock {target}: {exc}") from exc
    return lock_from_text(text)


def write_lock(closure: MaterializedClosure, path: str | Path) -> str:
    """Write ``closure``'s lock to ``path`` and return the identity digest."""
    lock = closure.lock
    if lock is None:
        raise ArtifactLockSchemaError(
            "closure carries no lock; build it with resolve_closure(lock=...) or build_lock()"
        )
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".lock-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(lock_to_text(lock))
        os.replace(temp_name, target)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    return lock.digest
