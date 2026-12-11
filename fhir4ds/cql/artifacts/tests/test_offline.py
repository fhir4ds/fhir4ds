"""Offline-first and atomic materialisation (FDD §4.7, F-7, INV-5).

The two guarantees are about ORDER, so they are asserted by counting transport
calls and by looking at the output directory after a failure.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ..errors import ArtifactOfflineError, ArtifactResolutionError
from ..resolve import resolve_closure, write_lock
from ..store import Store
from ..transport import BinaryResponse, TransportError
from .fixtures import DEP_REF, ROOT_REF, DictTransport, two_package_closure


class _RaisingTransport:
    """A transport that records every attempt and refuses all of them."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, url: str, *, max_bytes: int | None = None) -> BinaryResponse:
        self.calls.append(url)
        raise TransportError(f"no network: {url}")


class _FailingDependencyTransport(DictTransport):
    """Serves the root package, then fails on the dependency (mid-resolve failure)."""

    def get(self, url: str, *, max_bytes: int | None = None) -> BinaryResponse:
        if url.endswith(f"/{DEP_REF.id}/{DEP_REF.version}"):
            self.calls.append(url)
            raise TransportError("dependency fetch failed")
        return super().get(url, max_bytes=max_bytes)


def test_a_warm_store_completes_without_the_network(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    store = Store.open(tmp_path / "store")
    first = resolve_closure(ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base)
    lock = first.lock

    raising = _RaisingTransport()
    replay = resolve_closure(ROOT_REF, store=store, transport=raising, lock=lock)
    assert raising.calls == [], f"warm replay must not fetch, got {raising.calls}"
    assert replay.lock.digest == lock.digest


def test_a_cold_offline_resolve_fails_before_any_fetch_and_lists_every_digest(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    store = Store.open(tmp_path / "store")
    closure = resolve_closure(ROOT_REF, store=store, transport=transport, registry_base=transport.registry_base)
    lock_path = tmp_path / "lock.json"
    write_lock(closure, lock_path)

    from ..lock import lock_from_text

    lock = lock_from_text(lock_path.read_text())
    cold = Store.open(tmp_path / "cold")

    with pytest.raises(ArtifactOfflineError) as excinfo:
        resolve_closure(ROOT_REF, store=cold, offline=True, lock=lock)

    message = str(excinfo.value)
    assert "No network request was attempted" in message
    # EVERY missing package is named, not just the first one.
    for row in lock.identity["packages"]:
        assert row["sha256"] in message
        assert row["id"] in message
    assert excinfo.value.missing


def test_offline_never_constructs_a_network_transport(tmp_path):
    """offline=True must be a decision about the client, not a hope."""
    raising = _RaisingTransport()
    store = Store.open(tmp_path / "store")
    with pytest.raises(ArtifactOfflineError):
        resolve_closure(ROOT_REF, store=store, transport=raising, offline=True)
    assert raising.calls == []


def test_a_mid_resolve_failure_materialises_nothing(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    failing = _FailingDependencyTransport(transport.pages, registry_base=transport.registry_base)
    out_dir = tmp_path / "closure"

    with pytest.raises(TransportError):
        resolve_closure(
            ROOT_REF,
            store=Store.open(tmp_path / "store"),
            transport=failing,
            registry_base=failing.registry_base,
            out_dir=out_dir,
        )

    leftovers = list(out_dir.iterdir()) if out_dir.exists() else []
    assert leftovers == [], f"a failed resolve left {leftovers}"
    # and no half-built staging directory survives either
    assert not any(p.name.startswith(".tmp-") for p in tmp_path.iterdir())


def test_a_successful_resolve_materialises_packages_and_the_lock(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    out_dir = tmp_path / "closure"
    closure = resolve_closure(
        ROOT_REF,
        store=Store.open(tmp_path / "store"),
        transport=transport,
        registry_base=transport.registry_base,
        out_dir=out_dir,
    )
    entries = sorted(p.name for p in out_dir.iterdir())
    assert "fhir4ds-lock.json" in entries
    assert f"{ROOT_REF.id}@{ROOT_REF.version}" in entries
    assert f"{DEP_REF.id}@{DEP_REF.version}" in entries

    payload = json.loads((out_dir / "fhir4ds-lock.json").read_text())
    assert payload["digest"] == closure.lock.digest


def test_the_missing_lock_is_a_startup_error_not_a_late_one(tmp_path):
    from ..errors import ArtifactLockSchemaError

    with pytest.raises(ArtifactLockSchemaError, match="cannot read lock"):
        from ..resolve import read_lock

        read_lock(Path(tmp_path) / "nope.json")
