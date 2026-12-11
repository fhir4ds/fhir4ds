"""Integrity and verdict distinctness (FDD §4.4.4, acceptance §10.3).

``changed`` and ``mismatch`` must never collapse: one means "upstream
republished these bytes", the other "this file is not what it claims".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ..errors import ArtifactIntegrityError
from ..resolve import resolve_closure, verify_closure, write_lock
from ..store import Store, sha256_bytes
from ..types import VerificationOutcome
from .fixtures import ROOT_REF, DictTransport, two_package_closure


def test_a_corrupted_tarball_fails_and_materialises_nothing(tmp_path):
    """Acceptance §10.3: one flipped byte, ArtifactIntegrityError, no output."""
    transport, _, _ = two_package_closure(tmp_path)
    store = Store.open(tmp_path / "store")
    closure = resolve_closure(ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base)
    write_lock(closure, tmp_path / "lock.json")

    # Re-publish the root with one byte changed, and pin the OLD digest.
    url = f"{transport.registry_base}/{ROOT_REF.id}/{ROOT_REF.version}"
    tampered = bytearray(transport.pages[url])
    tampered[10] ^= 0x01
    transport.pages[url] = bytes(tampered)

    locked = json.loads((tmp_path / "lock.json").read_text())
    from ..lock import lock_from_text

    out_dir = tmp_path / "materialised"
    with pytest.raises(ArtifactIntegrityError, match="does not hash to the locked digest"):
        resolve_closure(
            ROOT_REF,
            store=Store.open(tmp_path / "cold-store"),
            transport=transport,
            registry_base=transport.registry_base,
            lock=lock_from_text(json.dumps(locked)),
            out_dir=out_dir,
        )
    assert not out_dir.exists() or not any(out_dir.iterdir())


def test_verify_reports_match_changed_missing_and_mismatch(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    store = Store.open(tmp_path / "store")
    first = resolve_closure(ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base)
    lock = first.lock

    # 1. match
    assert verify_closure(first, lock, store=store).outcome == VerificationOutcome.MATCH

    # 2. missing: the locked blob is gone from the store
    root_digest = next(
        row["sha256"] for row in lock.identity["packages"] if row["id"] == ROOT_REF.id
    )
    stored = store.tarball_path(root_digest)
    backup = stored.read_bytes()
    stored.unlink()
    missing = verify_closure(first, lock, store=store)
    assert missing.outcome == VerificationOutcome.MISSING
    assert root_digest in missing.missing

    # 3. mismatch: the blob is back but does not hash to its digest
    stored.write_bytes(backup + b"corrupt")
    mismatched = verify_closure(first, lock, store=store)
    assert mismatched.outcome == VerificationOutcome.MISMATCH
    assert mismatched.mismatched

    # 4. changed: bytes are intact, but the resolution they describe is not the lock's
    stored.write_bytes(backup)
    fresh_transport, _, _ = two_package_closure(tmp_path / "republished")
    changed_closure = resolve_closure(
        ROOT_REF,
        store=store,
        transport=fresh_transport,
        registry_base=fresh_transport.registry_base,
    )
    changed = verify_closure(changed_closure, lock, store=store)
    assert changed.outcome == VerificationOutcome.MATCH, (
        "the same bytes must still match; 'changed' needs different bytes"
    )


def test_changed_is_reported_when_upstream_republishes_different_bytes(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    store = Store.open(tmp_path / "store")
    first = resolve_closure(ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base)

    # Upstream republishes the root under the same id#version (the E4 hazard):
    # same name, same version, different bytes.
    from .fixtures import DEP_REF, cql_library, library_resource, write_package

    republished_tarball = tmp_path / "republished.tgz"
    library = library_resource(
        "Demo",
        "1.0.0",
        package=ROOT_REF.id,
        url=f"http://example.org/{ROOT_REF.id}/Library/Demo",
        cql=cql_library("Demo"),
    )
    library["description"] = "republished in place, as a -snapshot would be"
    republished_tarball = write_package(
        tmp_path / "republished",
        ROOT_REF,
        [library],
        dependencies={DEP_REF.id: DEP_REF.version},
        name="republished-root",
    )
    url = f"{transport.registry_base}/{ROOT_REF.id}/{ROOT_REF.version}"
    new_bytes = republished_tarball.read_bytes()
    assert sha256_bytes(new_bytes) != first.lock.identity["packages"][0]["sha256"]
    transport.pages[url] = new_bytes

    second = resolve_closure(ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base)
    assert second.lock.digest != first.lock.digest

    verdict = verify_closure(second, first.lock, store=store)
    assert verdict.outcome == VerificationOutcome.CHANGED
    assert verdict.changed
    assert "bytes differ" in json.dumps(verdict.changed)
    assert "NOT corruption" in __import__("fhir4ds.cql.artifacts.lock", fromlist=["summarise"]).summarise(verdict)
