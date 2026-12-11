"""The content-addressed store (FDD §4.2 task 3, §4.7, §4.4.4).

Keyed by content, never by ``id#version`` (E4), idempotent, and hostile to a
tarball that tries to escape its own directory.
"""

from __future__ import annotations

import io
import json
import tarfile

import pytest

from ..errors import ArtifactIntegrityError
from ..store import Store, sha256_bytes
from ..types import PackageRef


def _tarball(payload: dict) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = json.dumps(payload).encode("utf-8")
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_put_is_content_addressed_and_idempotent(tmp_path):
    store = Store.open(tmp_path)
    blob = _tarball({"name": "p", "version": "1"})
    digest = store.put(blob, ref=PackageRef("p", "1"))

    assert digest == sha256_bytes(blob)
    assert store.has(digest)
    assert json.loads((tmp_path / "index.json").read_text())["blobs" if False else digest]["id"] == "p"

    before = (tmp_path / "index.json").stat().st_mtime_ns
    assert store.put(blob, ref=PackageRef("p", "1")) == digest
    assert (tmp_path / "index.json").stat().st_mtime_ns == before, "re-put must be a no-op"


def test_extract_is_idempotent_and_yields_the_package_directory(tmp_path):
    store = Store.open(tmp_path)
    digest = store.put(_tarball({"name": "p", "version": "1"}))
    first = store.extract(digest)
    second = store.extract(digest)
    assert first == second
    assert (first / "package.json").exists()


def test_a_path_traversal_member_is_refused(tmp_path):
    store = Store.open(tmp_path)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"{}"
        info = tarfile.TarInfo("package/../../escape.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    digest = store.put(buffer.getvalue())
    with pytest.raises(ArtifactIntegrityError, match="escapes the package root"):
        store.extract(digest)
    assert not (tmp_path / "blobs" / digest / "package").exists()


def test_a_mismatched_expected_digest_rejects_the_bytes_before_storing(tmp_path):
    store = Store.open(tmp_path)
    with pytest.raises(ArtifactIntegrityError, match="does not hash to the locked digest"):
        store.put(b"not the right bytes", expected_sha256="0" * 64)
    assert not any((tmp_path / "blobs").iterdir()) if (tmp_path / "blobs").exists() else True


def test_verify_blob_detects_on_disk_corruption(tmp_path):
    store = Store.open(tmp_path)
    digest = store.put(_tarball({"name": "p", "version": "1"}))
    store.verify_blob(digest)
    target = store.tarball_path(digest)
    target.write_bytes(target.read_bytes() + b"tampered")
    with pytest.raises(ArtifactIntegrityError, match="hashes to"):
        store.verify_blob(digest)


def test_a_torn_index_does_not_lose_the_blobs(tmp_path):
    store = Store.open(tmp_path)
    digest = store.put(_tarball({"name": "p", "version": "1"}))
    (tmp_path / "index.json").write_text('{"broken": ', encoding="utf-8")

    assert store.read_index() == {}
    rebuilt = store.rebuild_index()
    assert digest in rebuilt
    assert store.has(digest)


def test_missing_lists_only_absent_digests(tmp_path):
    store = Store.open(tmp_path)
    present = store.put(_tarball({"name": "p", "version": "1"}))
    assert store.missing([present, "f" * 64]) == ("f" * 64,)
