"""The artifact lock — identity projection, canonical digest, parse, compare.

FDD §4.4 / F-3 / F-6. This module is PURE: it serialises, parses, digests and
compares. The path-taking ``read_lock``/``write_lock`` wrappers live in
``resolve`` (infrastructure), because a domain module must not touch the disk.

Three properties are the whole design and each is refereed by a test:

* **Identity is the bytes** (§4.4.1). A lock records ``sha256`` of a tarball and
  of each library, never ``id#version`` — E4 shows ``-ballot``/``-snapshot``
  versions are republished in place and a feed's advertised version can differ
  from the path it serves, and E3 shows ``latest`` drifts.
* **The digest covers the identity projection only** (§4.4.2). Provenance is
  outside it by construction: ``tarball_url``/``source``/``feed`` differ per
  origin for identical bytes, ``generated_at`` differs per run, and
  ``declared_in`` ordering would leak set-iteration order. So two teams
  resolving the same bytes through a feed and through a registry produce the
  SAME digest, and two ``PYTHONHASHSEED`` values produce the same bytes.
* **No terminology content** (§4.4.3, INV-7). ``identity.valuesets`` is a sorted
  list of canonical urls: no ``code``, no ``expansion``, no ``contains``.

## The trust model, stated where the lock is described (§4.4.5 / F-6)

A lock proves **"these are the bytes I resolved"**, NOT **"these are the bytes
the author published"**. Verification is integrity, not authenticity:

* the first resolution is trust-on-first-use; a digest change on a later
  resolution is the DETECTION signal, and it is reported as ``changed`` (upstream
  republished) rather than as ``mismatch`` (this file is not what it claims);
* feeds advertise optional signing keys (``package-feeds.json`` carries
  ``signing.keys`` with ``required: false`` for the HL7.org feeds). v0 records the
  feed url and ``pubDate`` so a later signing implementation has the material, and
  verifies nothing;
* preferring ``packages.fhir.org`` is a TRUST choice as well as a convenience:
  it mirrors bytes, so it is also a point of control.

Nothing in this module may be read as an authenticity claim, and no field in the
lock records who published what.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .errors import ArtifactLockSchemaError
from .types import (
    LOCK_SCHEMA,
    ClosureGraph,
    LockFile,
    LockProvenance,
    LockVerification,
    PackageRef,
    VerificationOutcome,
    unique_sorted,
)

__all__ = [
    "canonical_bytes",
    "change_summary",
    "digest_of",
    "identity_from_closure",
    "lock_from_mapping",
    "lock_from_text",
    "lock_to_mapping",
    "lock_to_text",
    "verify_identity",
]


def canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    """Canonical JSON bytes for a digested payload (FDD §4.4.2).

    ``sort_keys=True``, no separators whitespace, UTF-8, one trailing newline.
    Lists are ordered by the caller (see :func:`identity_from_closure`), because
    only the caller knows the natural key of each list.
    """
    return (
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    ).encode("utf-8")


def digest_of(payload: Mapping[str, Any]) -> str:
    """``sha256:<hex>`` over :func:`canonical_bytes`."""
    return "sha256:" + hashlib.sha256(canonical_bytes(payload)).hexdigest()


def identity_from_closure(
    graph: ClosureGraph,
    packages: Mapping[PackageRef, Any] | None = None,
) -> dict[str, Any]:
    """Project a closure onto the identity fields that are digested.

    Deliberately EXCLUDES everything volatile: no timestamps, no URLs, no feed,
    no origin, no ``declared_in`` list ordering. ``libraries`` is keyed by name
    then version so two walks that reach the same bytes in a different order
    agree.
    """
    package_rows: list[dict[str, Any]] = []
    for ref, manifest in sorted((packages or {}).items(), key=lambda kv: (kv[0].id, kv[0].version)):
        row: dict[str, Any] = {"id": ref.id, "version": ref.version}
        sha = getattr(manifest, "tarball_sha256", None)
        if sha:
            row["sha256"] = sha
            row["bytes"] = int(getattr(manifest, "tarball_bytes", 0) or 0)
        package_rows.append(row)

    library_rows: list[dict[str, Any]] = []
    for node in graph.nodes:
        library_rows.append(
            {
                "name": node.name,
                "version": node.version,
                "package": node.package.id,
                "path": node.source.path,
                "sha256": node.source.sha256,
                "includes": [
                    {"path": path, "version": version, "alias": alias}
                    for path, version, alias in sorted(
                        node.includes or (), key=lambda i: (i[0], i[1] or "", i[2] or "")
                    )
                ],
            }
        )
    library_rows.sort(key=lambda r: (r["name"], str(r["version"]), str(r["package"]), r["path"]))

    return {
        "root": {"id": graph.root.id, "version": graph.root.version},
        "packages": package_rows,
        "libraries": library_rows,
        # Value-set canonicals only. Code systems are carried in the graph for the
        # readiness report, but the FDD §4.4.3 identity row is named `valuesets`
        # and a code system in it would misdescribe what the lock pins.
        "valuesets": list(
            unique_sorted(t.url for t in graph.terminology if t.kind == "value-set")
        ),
    }


def lock_to_mapping(lock: LockFile) -> dict[str, Any]:
    """Serialise a lock to its on-disk mapping (identity + provenance)."""
    payload: dict[str, Any] = {
        "schema": lock.schema,
        "digest": lock.digest,
        "identity": dict(lock.identity),
    }
    if lock.provenance is not None:
        payload["provenance"] = {
            "generated_at": lock.provenance.generated_at,
            "producer": {
                "name": lock.provenance.producer_name,
                "version": lock.provenance.producer_version,
            },
            "packages": [dict(p) for p in lock.provenance.packages],
            "libraries": [dict(p) for p in lock.provenance.libraries],
        }
    return payload


def lock_to_text(lock: LockFile) -> str:
    """Serialize a lock as pretty JSON (stable key order, trailing newline)."""
    return json.dumps(lock_to_mapping(lock), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def lock_from_text(text: str) -> LockFile:
    """Parse lock text, refusing an unknown schema (FDD §4.4).

    An unknown ``schema`` is an error rather than a best-effort parse: a lock
    written by a future producer may carry a different identity projection, and
    accepting it would compare two different things.
    """
    try:
        payload = json.loads(text)
    except (ValueError, TypeError, RecursionError, UnicodeDecodeError) as exc:
        raise ArtifactLockSchemaError(f"lock is not valid JSON: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ArtifactLockSchemaError(
            f"lock must be a JSON object, got {type(payload).__name__}"
        )
    return lock_from_mapping(payload)


def lock_from_mapping(payload: Mapping[str, Any]) -> LockFile:
    """Build a :class:`LockFile` from an already-decoded mapping.

    The ``digest`` is RECOMPUTED from ``identity`` and compared with the recorded
    one: a lock whose digest does not describe its own identity is corrupt and
    must not be used to verify anything (its verdicts would be meaningless).
    """
    if not isinstance(payload, Mapping):
        # QA-D08-007 (v0.0.30): a non-mapping (None, a list, a string) is a
        # schema fault, not a raw AttributeError.
        raise ArtifactLockSchemaError(
            f"lock must be a JSON object, got {type(payload).__name__}"
        )
    schema = payload.get("schema")
    if schema != LOCK_SCHEMA:
        raise ArtifactLockSchemaError(
            f"unsupported lock schema {schema!r}; this build writes and reads "
            f"{LOCK_SCHEMA!r} only"
        )
    identity = payload.get("identity")
    if not isinstance(identity, Mapping):
        raise ArtifactLockSchemaError("lock has no 'identity' object")
    digest = payload.get("digest")
    if not isinstance(digest, str) or not digest:
        raise ArtifactLockSchemaError("lock has no 'digest' string")

    try:
        normalised = _normalise_identity(identity)
    except (AttributeError, TypeError, RecursionError) as exc:
        raise ArtifactLockSchemaError(
            f"lock 'identity' is malformed: {exc}"
        ) from exc

    recomputed = digest_of(normalised)
    if recomputed != digest:
        raise ArtifactLockSchemaError(
            "lock digest does not describe its own identity "
            f"(recorded {digest}, recomputed {recomputed}); the file is corrupt"
        )

    provenance_raw = payload.get("provenance") or {}
    producer = provenance_raw.get("producer") if isinstance(provenance_raw, Mapping) else None
    packages_provenance = provenance_raw.get("packages") if isinstance(provenance_raw, Mapping) else None
    libraries_provenance = provenance_raw.get("libraries") if isinstance(provenance_raw, Mapping) else None
    for label, value in (("packages", packages_provenance), ("libraries", libraries_provenance)):
        if value is not None and not isinstance(value, (list, tuple)):
            # A string would be iterated character by character into the
            # provenance rows; a dict/number would not iterate at all.
            raise ArtifactLockSchemaError(
                f"lock provenance.{label} must be a list, got {type(value).__name__}"
            )
    provenance = LockProvenance(
        generated_at=provenance_raw.get("generated_at")
        if isinstance(provenance_raw, Mapping)
        else None,
        producer_name=(producer or {}).get("name") or "fhir4ds"
        if isinstance(producer, Mapping)
        else "fhir4ds",
        producer_version=(producer or {}).get("version")
        if isinstance(producer, Mapping)
        else None,
        packages=tuple(packages_provenance or ())
        if isinstance(provenance_raw, Mapping)
        else (),
        libraries=tuple(libraries_provenance or ())
        if isinstance(provenance_raw, Mapping)
        else (),
    )
    return LockFile(
        schema=schema,
        digest=digest,
        identity=normalised,
        provenance=provenance,
    )


def _normalise_identity(identity: Mapping[str, Any]) -> dict[str, Any]:
    """Return the identity with its documented list ordering applied.

    Sorting here (rather than trusting the writer) is what makes the digest
    independent of the order a walk happened to discover things in.
    """
    raw_root = identity.get("root")
    if raw_root is None:
        root_dict: dict[str, Any] = {}
    elif isinstance(raw_root, Mapping):
        root_dict = dict(raw_root)
    else:
        raise TypeError(f"identity.root must be a mapping, got {type(raw_root).__name__}")

    raw_packages = identity.get("packages")
    if raw_packages is None:
        raw_packages = []
    elif not isinstance(raw_packages, (list, tuple)):
        raise TypeError(f"identity.packages must be a list, got {type(raw_packages).__name__}")
    for entry in raw_packages:
        if not isinstance(entry, Mapping):
            raise TypeError(f"identity.packages entries must be mappings, got {type(entry).__name__}")
    packages = [
        dict(p)
        for p in sorted(
            raw_packages,
            key=lambda r: (str(r.get("id")), str(r.get("version"))),
        )
    ]

    raw_libraries = identity.get("libraries")
    if raw_libraries is None:
        raw_libraries = []
    elif not isinstance(raw_libraries, (list, tuple)):
        raise TypeError(f"identity.libraries must be a list, got {type(raw_libraries).__name__}")
    for entry in raw_libraries:
        if not isinstance(entry, Mapping):
            raise TypeError(f"identity.libraries entries must be mappings, got {type(entry).__name__}")
    libraries = [
        dict(lib)
        for lib in sorted(
            raw_libraries,
            key=lambda r: (
                str(r.get("name")),
                str(r.get("version")),
                str(r.get("package")),
                str(r.get("path")),
            ),
        )
    ]
    for lib in libraries:
        raw_includes = lib.get("includes")
        if raw_includes is None:
            raw_includes = []
        elif not isinstance(raw_includes, (list, tuple)):
            raise TypeError(f"identity.libraries[].includes must be a list, got {type(raw_includes).__name__}")
        for inc in raw_includes:
            if not isinstance(inc, Mapping):
                raise TypeError(f"identity.libraries[].includes entries must be mappings, got {type(inc).__name__}")
        lib["includes"] = [
            dict(i)
            for i in sorted(
                raw_includes,
                key=lambda i: (str(i.get("path")), str(i.get("version") or ""), str(i.get("alias") or "")),
            )
        ]

    raw_valuesets = identity.get("valuesets")
    if raw_valuesets is None:
        raw_valuesets = []
    elif not isinstance(raw_valuesets, (list, tuple)):
        raise TypeError(f"identity.valuesets must be a list, got {type(raw_valuesets).__name__}")

    return {
        "root": root_dict,
        "packages": packages,
        "libraries": libraries,
        "valuesets": sorted({str(v) for v in raw_valuesets}),
    }


def change_summary(
    current: Mapping[str, Any], locked: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Per-library differences between two identity projections.

    Returns ``(changed, missing_identities)``. ``changed`` names entries whose
    bytes differ (the double-published ``-snapshot`` case, E4); the second list
    names identities the lock records that the current closure does not resolve
    at all.
    """
    current_map = _library_index(current)
    locked_map = _library_index(locked)
    changed: list[dict[str, Any]] = []
    for key, locked_entry in locked_map.items():
        current_entry = current_map.get(key)
        if current_entry is None:
            changed.append(
                {
                    "library": key,
                    "was": locked_entry.get("sha256"),
                    "now": None,
                    "reason": "not present in the current closure",
                }
            )
            continue
        if current_entry.get("sha256") != locked_entry.get("sha256"):
            changed.append(
                {
                    "library": key,
                    "was": locked_entry.get("sha256"),
                    "now": current_entry.get("sha256"),
                    "reason": "bytes differ from the lock",
                }
            )
    missing = sorted(set(locked_map) - set(current_map))
    return changed, missing


def _library_index(identity: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for row in identity.get("libraries") or []:
        key = f"{row.get('name')}|{row.get('version')}|{row.get('package')}"
        out[key] = row
    return out


def verify_identity(
    current: Mapping[str, Any],
    locked: Mapping[str, Any],
    *,
    locked_digest: str | None = None,
) -> LockVerification:
    """Compare two identity projections (pure, FDD §4.4.4).

    ``match`` when the digests agree; otherwise ``changed`` with the per-library
    differences. ``missing`` and ``mismatch`` are decided by the caller, which
    has the store: see ``resolve.verify_closure``.
    """
    current_digest = digest_of(_normalise_identity(current))
    expected = locked_digest or digest_of(_normalise_identity(locked))
    if current_digest == expected:
        return LockVerification(
            outcome=VerificationOutcome.MATCH,
            digest=current_digest,
            expected_digest=expected,
        )
    changed, missing = change_summary(current, locked)
    detail: list[str] = []
    for row in changed[:20]:
        detail.append(f"{row['library']}: {row['was']} -> {row['now']}")
    if len(changed) > 20:
        detail.append(f"… and {len(changed) - 20} more")
    return LockVerification(
        outcome=VerificationOutcome.CHANGED,
        digest=current_digest,
        expected_digest=expected,
        detail=tuple(detail),
        changed=tuple(changed),
        missing=tuple(missing),
    )


def verification_with_store(
    *,
    current: Mapping[str, Any],
    locked: Mapping[str, Any],
    locked_digest: str,
    missing_digests: Iterable[str] = (),
    mismatched: Sequence[Mapping[str, Any]] = (),
) -> LockVerification:
    """Combine store findings with the identity comparison (FDD §4.4.4 table).

    Precedence is deliberate: corrupt/missing BYTES outrank "upstream changed",
    because a corruption is the more dangerous reading of the same symptom.
    """
    missing = tuple(sorted(missing_digests))
    if mismatched:
        return LockVerification(
            outcome=VerificationOutcome.MISMATCH,
            digest=digest_of(_normalise_identity(current)),
            expected_digest=locked_digest,
            detail=tuple(f"{m['library']}: {m['was']} != {m['now']}" for m in mismatched),
            mismatched=tuple(mismatched),
        )
    if missing:
        return LockVerification(
            outcome=VerificationOutcome.MISSING,
            digest=digest_of(_normalise_identity(current)),
            expected_digest=locked_digest,
            missing=missing,
            detail=tuple(f"missing from the store: {d}" for d in missing),
        )
    return verify_identity(current, locked, locked_digest=locked_digest)


def summarise(verification: LockVerification) -> str:
    """One-line human summary of a verdict (CLI + readiness report)."""
    if verification.outcome == VerificationOutcome.MATCH:
        return f"match: {verification.digest}"
    if verification.outcome == VerificationOutcome.CHANGED:
        return (
            f"changed: {len(verification.changed)} entr(ies) differ from the lock "
            f"({verification.expected_digest} -> {verification.digest}). "
            "Upstream republished bytes; this is NOT corruption."
        )
    if verification.outcome == VerificationOutcome.MISSING:
        return f"missing: {len(verification.missing)} digest(s) absent from the store"
    return f"mismatch: {len(verification.mismatched)} entr(ies) do not hash to the lock"
