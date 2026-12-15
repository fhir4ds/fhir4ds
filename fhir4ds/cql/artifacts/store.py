"""Content-addressed package store on disk (FDD §4.2, §4.7).

Layout::

    <root>/blobs/<sha256>/package.tgz     the tarball, named by its own digest
    <root>/blobs/<sha256>/package/…       extracted contents (idempotent)
    <root>/index.json                     {sha256: {id, version, bytes, path}}

The store is keyed by CONTENT, never by ``id#version``: FDD §4.4.1 records that
``-ballot``/``-snapshot`` versions are republished in place and that a feed's
advertised version can differ from the path it serves, so a version-keyed cache
would serve the wrong bytes while looking correct.

``put`` is idempotent — writing identical bytes twice is a no-op — which is what
makes an offline replay of a warm store reproducible rather than merely
possible. A blob whose content does not hash to its directory name is rejected:
a store that silently returns corrupted bytes is worse than an empty one.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ArtifactIntegrityError
from .types import PackageRef

__all__ = ["Store", "default_store_root", "sha256_bytes"]

_INDEX = "index.json"
_BLOBS = "blobs"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_all(archive: tarfile.TarFile, target: Path) -> None:
    """Extract with the ``data`` filter when the interpreter has it.

    ``extractall(filter=...)`` arrived in 3.10.12/3.11.4 (the CVE-2007-4559
    backport). The declared floor is 3.10, so an older patch release would raise
    ``TypeError`` here. Member validation in :meth:`Store.extract` already
    rejects absolute paths, ``..`` traversal and links, so the fallback is the
    same guard set, not a weaker one.
    """
    try:
        archive.extractall(target, filter="data")
    except TypeError:  # pragma: no cover - only on pre-backport 3.10/3.11
        archive.extractall(target)


def default_store_root() -> Path:
    """``~/.cache/fhir4ds/packages`` (FDD §5 task 3)."""
    return Path.home() / ".cache" / "fhir4ds" / "packages"


@dataclass
class Store:
    """A content-addressed store. All I/O for artifacts lives here."""

    root: Path

    @classmethod
    def open(cls, root: Path | str | None = None) -> Store:
        path = Path(root) if root is not None else default_store_root()
        path.mkdir(parents=True, exist_ok=True)
        return cls(root=path)

    # -- paths ---------------------------------------------------------------

    def blob_dir(self, digest: str) -> Path:
        return self.root / _BLOBS / digest

    def tarball_path(self, digest: str) -> Path:
        return self.blob_dir(digest) / "package.tgz"

    def extracted_dir(self, digest: str) -> Path:
        return self.blob_dir(digest) / "package"

    # -- index ---------------------------------------------------------------

    def read_index(self) -> dict[str, Any]:
        """Read ``index.json``, tolerating a torn/missing write.

        A truncated index must not lose the blobs: the index is an optimisation
        (what a digest maps to) and the blobs are the truth, so a corrupt index
        is rebuilt by :meth:`rebuild_index` rather than raising into a resolve.
        """
        path = self.root / _INDEX
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def write_index(self, index: Mapping[str, Any]) -> None:
        """Atomically write the index (temp file + ``os.replace``)."""
        path = self.root / _INDEX
        handle, temp_name = tempfile.mkstemp(dir=str(self.root), prefix=".index-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(index, stream, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temp_name, path)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise

    def rebuild_index(self) -> dict[str, Any]:
        """Recover the index from the blobs actually present."""
        index: dict[str, Any] = {}
        blobs = self.root / _BLOBS
        if not blobs.exists():
            return index
        for entry in sorted(blobs.iterdir()):
            if not entry.is_dir():
                continue
            tarball = entry / "package.tgz"
            if tarball.exists():
                index[entry.name] = {
                    "bytes": tarball.stat().st_size,
                    "path": str(Path(_BLOBS) / entry.name),
                }
        return index

    # -- presence ------------------------------------------------------------

    def has(self, digest: str) -> bool:
        return self.tarball_path(digest).exists()

    def missing(self, digests: Sequence[str]) -> tuple[str, ...]:
        return tuple(sorted(d for d in digests if not self.has(d)))

    # -- write ---------------------------------------------------------------

    def put(
        self,
        data: bytes,
        *,
        ref: PackageRef | None = None,
        expected_sha256: str | None = None,
    ) -> str:
        """Store ``data`` under its digest and return the digest.

        Idempotent: identical bytes are not rewritten. ``expected_sha256`` turns
        a hash mismatch into :class:`ArtifactIntegrityError` BEFORE anything is
        extracted, so a corrupted download materialises nothing (acceptance
        §10.3).
        """
        digest = sha256_bytes(data)
        if expected_sha256 is not None and digest != expected_sha256:
            raise ArtifactIntegrityError(
                "tarball does not hash to the locked digest "
                f"(expected {expected_sha256}, got {digest})",
                expected_sha256=expected_sha256,
                actual_sha256=digest,
            )
        blob = self.blob_dir(digest)
        tarball = self.tarball_path(digest)
        if not tarball.exists():
            blob.mkdir(parents=True, exist_ok=True)
            handle, temp_name = tempfile.mkstemp(dir=str(blob), prefix=".tgz-")
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(data)
                os.replace(temp_name, tarball)
            except BaseException:
                Path(temp_name).unlink(missing_ok=True)
                raise
            index = self.read_index()
            index[digest] = {
                "bytes": len(data),
                "id": ref.id if ref else None,
                "version": ref.version if ref else None,
                "path": str(Path(_BLOBS) / digest),
            }
            self.write_index(index)
        return digest

    def extract(self, digest: str) -> Path:
        """Extract a stored tarball once, returning the ``package`` directory.

        Extraction is idempotent (a marker file records completion) and guarded
        against path traversal: a package is a tarball from a third party, so a
        ``../`` member must not be able to write outside the store.
        """
        target = self.extracted_dir(digest)
        marker = target / ".complete"
        if marker.exists():
            return target
        tarball = self.tarball_path(digest)
        if not tarball.exists():
            raise ArtifactIntegrityError(
                f"no stored tarball for {digest}", location=str(tarball)
            )
        scratch = Path(tempfile.mkdtemp(dir=str(self.blob_dir(digest)), prefix=".x-"))
        try:
            with tarfile.open(tarball, mode="r:gz") as archive:
                for member in archive.getmembers():
                    member_path = Path(member.name)
                    if member_path.is_absolute() or ".." in member_path.parts:
                        raise ArtifactIntegrityError(
                            f"tarball member {member.name!r} escapes the package root",
                            location=str(tarball),
                        )
                    if member.issym() or member.islnk():
                        # Links could point outside the extraction root; a FHIR
                        # package has no legitimate need for them.
                        raise ArtifactIntegrityError(
                            f"tarball member {member.name!r} is a link; refused",
                            location=str(tarball),
                        )
                _extract_all(archive, scratch)
            extracted = scratch / "package"
            if extracted.exists():
                os.replace(extracted, target)
                shutil.rmtree(scratch, ignore_errors=True)
            else:
                os.replace(scratch, target)
            marker.touch()
            return target
        except ArtifactIntegrityError:
            shutil.rmtree(scratch, ignore_errors=True)
            shutil.rmtree(target, ignore_errors=True)
            raise
        except (tarfile.TarError, OSError) as exc:
            shutil.rmtree(scratch, ignore_errors=True)
            shutil.rmtree(target, ignore_errors=True)
            raise ArtifactIntegrityError(
                f"stored tarball {digest} could not be extracted: {exc}",
                location=str(tarball),
            ) from exc

    def verify_blob(self, digest: str) -> None:
        """Re-hash a stored tarball, raising on mismatch (FDD §4.4.4 ``mismatch``)."""
        tarball = self.tarball_path(digest)
        if not tarball.exists():
            raise ArtifactIntegrityError(
                f"no stored tarball for {digest}", location=str(tarball)
            )
        actual = sha256_bytes(tarball.read_bytes())
        if actual != digest:
            raise ArtifactIntegrityError(
                f"stored tarball for {digest} hashes to {actual}",
                expected_sha256=digest,
                actual_sha256=actual,
                location=str(tarball),
            )
