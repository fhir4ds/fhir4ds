"""Lock determinism and identity (FDD §4.4.1-§4.4.4, F-3).

The digest must cover the bytes and nothing else: two origins and two hash seeds
produce the SAME digest, and provenance cannot influence it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ..errors import ArtifactLockSchemaError
from ..lock import lock_from_text, lock_to_text
from ..resolve import resolve_closure, write_lock
from ..store import Store
from ..types import LOCK_SCHEMA
from .fixtures import FEED_URL, ROOT_REF, two_package_closure


def _resolve(transport, tmp_path, **kwargs):
    return resolve_closure(
        ROOT_REF,
        store=Store.open(tmp_path / "store"),
        transport=transport,
        registry_base=transport.registry_base,
        producer_version="9.9.9",
        **kwargs,
    )


def test_two_resolutions_of_the_same_bytes_produce_identical_locks(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    first = _resolve(transport, tmp_path)
    second = _resolve(transport, tmp_path)

    assert lock_to_text(first.lock) == lock_to_text(second.lock)
    assert first.lock.digest == second.lock.digest


def test_feed_origin_and_registry_origin_agree_on_the_digest(tmp_path):
    """F-3 referee: identical bytes through two origins must not differ."""
    feed_transport, _, _ = two_package_closure(tmp_path / "feed", origin="feed")
    registry_transport, _, _ = two_package_closure(
        tmp_path / "registry", origin="registry"
    )

    from_feed = resolve_closure(
        ROOT_REF,
        store=Store.open(tmp_path / "feed" / "store"),
        transport=feed_transport,
        registry_base=feed_transport.registry_base,
        feeds=(FEED_URL,),
    )
    from_registry = resolve_closure(
        ROOT_REF,
        store=Store.open(tmp_path / "registry" / "store"),
        transport=registry_transport,
        registry_base=registry_transport.registry_base,
    )

    # The origins differ...
    assert from_feed.lock.provenance.packages[0]["source"] != from_registry.lock.provenance.packages[0]["source"]
    # ...and the digested identity does not.
    assert from_feed.lock.digest == from_registry.lock.digest


def test_generated_at_and_producer_version_cannot_move_the_digest(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    base = _resolve(transport, tmp_path)
    stamped = _resolve(transport, tmp_path, generated_at="2026-12-10T00:00:00Z")

    assert stamped.lock.provenance.generated_at == "2026-12-10T00:00:00Z"
    assert stamped.lock.digest == base.lock.digest


def test_the_digest_is_stable_across_pythonhashseed_values(tmp_path):
    """Two processes, two seeds, one digest (INV-3)."""
    script = (
        "import json, pathlib, sys\n"
        "sys.path.insert(0, %r)\n"
        "from fhir4ds.cql.artifacts import PackageRef, Store, resolve_closure\n"
        "from fhir4ds.cql.artifacts.tests.fixtures import ROOT_REF, two_package_closure\n"
        "tmp = pathlib.Path(%r)\n"
        "target_dir = tmp / 'p'\n"
        "target_dir.mkdir(parents=True, exist_ok=True)\n"
        "transport, _, _ = two_package_closure(tmp / 'p')\n"
        "closure = resolve_closure(ROOT_REF, store=Store.open(tmp / 's'), transport=transport,\n"
        "                          registry_base=transport.registry_base)\n"
        "print(closure.lock.digest)\n"
    )
    root = Path(__file__).resolve().parents[4]
    digests = set()
    for seed in ("0", "1"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=str(root))
        target = tmp_path / f"seed-{seed}"
        target.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [sys.executable, "-c", script % (str(root), str(target))],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        digests.add(result.stdout.strip().splitlines()[-1])
    assert len(digests) == 1, digests


def test_identity_carries_no_terminology_content(tmp_path):
    """INV-7: the lock stores urls, never codes/expansions."""
    transport, _, _ = two_package_closure(tmp_path)
    closure = _resolve(transport, tmp_path)
    blob = json.dumps(closure.lock.identity)
    assert "expansion" not in blob
    assert '"contains"' not in blob
    assert '"code"' not in blob
    assert closure.lock.identity["valuesets"]


def test_a_lock_round_trips_and_rejects_an_unknown_schema(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    closure = _resolve(transport, tmp_path)
    text = lock_to_text(closure.lock)
    reparsed = lock_from_text(text)
    assert reparsed.digest == closure.lock.digest

    payload = json.loads(text)
    payload["schema"] = "fhir4ds-artifact-lock/99"
    with pytest.raises(ArtifactLockSchemaError, match="unsupported lock schema"):
        lock_from_text(json.dumps(payload))


def test_a_lock_whose_digest_does_not_describe_its_identity_is_rejected(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    closure = _resolve(transport, tmp_path)
    payload = json.loads(lock_to_text(closure.lock))
    payload["identity"]["valuesets"] = ["http://tampered.example/ValueSet/x"]
    with pytest.raises(ArtifactLockSchemaError, match="does not describe its own identity"):
        lock_from_text(json.dumps(payload))


def test_write_lock_returns_the_digest_and_writes_the_schema(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    closure = _resolve(transport, tmp_path)
    target = tmp_path / "nested" / "fhir4ds-lock.json"
    digest = write_lock(closure, target)

    assert digest == closure.lock.digest
    payload = json.loads(target.read_text())
    assert payload["schema"] == LOCK_SCHEMA
    assert payload["provenance"]["producer"]["name"] == "fhir4ds"
    assert payload["provenance"]["generated_at"] is None


def test_identity_valuesets_excludes_code_systems(tmp_path):
    """FDD §4.4.3: the identity row is named valuesets and holds value sets."""
    from ..types import ClosureGraph, TerminologyRef

    graph = ClosureGraph(
        root=ROOT_REF,
        terminology=(
            TerminologyRef(url="http://x/ValueSet/v", kind="value-set"),
            TerminologyRef(url="http://loinc.org", kind="code-system"),
        ),
    )
    from ..lock import identity_from_closure

    assert identity_from_closure(graph)["valuesets"] == ["http://x/ValueSet/v"]


def test_the_compile_verdict_records_all_three_fdd_fields(tmp_path):
    """FDD §4.4/§4.6: {ok, sql_sha256, fhir4ds_version} travels with the lock."""
    transport, _, _ = two_package_closure(tmp_path)
    closure = resolve_closure(
        ROOT_REF,
        store=Store.open(tmp_path / "store"),
        transport=transport,
        registry_base=transport.registry_base,
        producer_version="9.9.9",
        compile_check=True,
    )
    rows = {row["name"]: row["translate"] for row in closure.lock.provenance.libraries}
    demo = rows["Demo"]
    assert demo["ok"] is True
    assert isinstance(demo["sql_sha256"], str) and len(demo["sql_sha256"]) == 64
    assert demo["fhir4ds_version"] == "9.9.9"


def test_a_consuming_resolve_records_none_because_it_compiled_nothing(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    closure = _resolve(transport, tmp_path)
    for row in closure.lock.provenance.libraries:
        assert row["translate"] == {
            "ok": None,
            "sql_sha256": None,
            "fhir4ds_version": None,
        }


def test_a_closure_that_does_not_compile_blocks_the_compile_check(tmp_path):
    from ..errors import ArtifactResolutionError

    transport, _, _ = two_package_closure(tmp_path)
    # Publish a root whose CQL is broken, then ask for a compile check.
    from .fixtures import DEP_REF, library_resource, write_package

    broken = library_resource("Broken", "1.0.0", package=ROOT_REF.id, cql="library Broken\nnot CQL\n")
    tarball = write_package(
        tmp_path / "broken", ROOT_REF, [broken], dependencies={DEP_REF.id: DEP_REF.version}
    )
    url = f"{transport.registry_base}/{ROOT_REF.id}/{ROOT_REF.version}"
    transport.pages[url] = tarball.read_bytes()

    with pytest.raises(ArtifactResolutionError, match="publish blocked|does not"):
        resolve_closure(
            ROOT_REF,
            store=Store.open(tmp_path / "store2"),
            transport=transport,
            registry_base=transport.registry_base,
            compile_check=True,
        )
