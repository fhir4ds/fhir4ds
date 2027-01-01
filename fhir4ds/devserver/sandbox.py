"""Path containment and atomic file writes for the dev server.

Single-user (127.0.0.1) doctrine: the server reads and writes files inside
named roots only. Every file a route touches — static asset, workspace
file, baseline — goes through ``resolve_inside`` (QA-D20-001/003/015).
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from pathlib import Path
from typing import Iterator


class PathEscapeError(ValueError):
    """A path resolves outside every root it is allowed to be in."""

    def __init__(self, roots: list[Path], candidate: Path) -> None:
        shown = ", ".join(str(r) for r in roots)
        super().__init__(f"path escapes the allowed root(s) [{shown}]: {candidate}")
        self.roots = roots
        self.candidate = candidate


def _reject_non_text(path: Path, roots: list[Path]) -> None:
    """A path is text all the way down: a NUL byte or a non-str part is an
    escape, not a ``ValueError`` from ``Path.resolve`` (REV2C-001)."""
    for part in path.parts:
        if not isinstance(part, str) or "\x00" in part:
            raise PathEscapeError(roots, path)


def _strict(path: Path) -> Path:
    try:
        return path.resolve(strict=True)
    except RuntimeError as exc:  # Python 3.10 raises this for a symlink loop
        raise OSError(f"symlink loop: {path}") from exc


def resolve_inside(roots: list[Path], candidate: Path) -> Path:
    """Resolve ``candidate`` (symlinks followed) and require it inside one root.

    Each root and the candidate are resolved strictly, so a symlink whose
    target leaves every root is refused and a missing target raises
    ``FileNotFoundError`` — never a silent fallback to an unresolved path.
    """
    _reject_non_text(candidate, roots)
    target = _strict(candidate)
    missing: list[FileNotFoundError] = []
    for root in roots:
        try:
            resolved_root = _strict(root)
        except FileNotFoundError as exc:
            missing.append(exc)
            continue
        if target.is_relative_to(resolved_root):
            return target
    if missing and len(missing) == len(roots):
        raise missing[0]
    raise PathEscapeError(roots, candidate)


def resolve_write_target(roots: list[Path], candidate: Path) -> Path:
    """The path a route may create or rewrite, contained like ``resolve_inside``.

    An existing target (or a symlink, even a dangling one) goes through
    ``resolve_inside``. A new file may only be created directly inside a
    root: its parent must exist and be contained, and its name must be one
    ordinary component — so ``root / "../../x"`` and ``root / "/etc/x"``
    are refused before anything is written.
    """
    _reject_non_text(candidate, roots)
    if candidate.name in ("", ".", ".."):
        raise PathEscapeError(roots, candidate)
    if os.path.lexists(candidate):
        return resolve_inside(roots, candidate)
    parent = resolve_inside(roots, candidate.parent)
    return parent / candidate.name


def _target_mode(path: Path) -> int:
    """An existing file keeps its mode; a new file gets the mode ``open()``
    would give it (``0666`` minus the umask), so a rewrite never tightens
    a previously world-readable file to mkstemp's ``0600``."""
    try:
        return path.stat().st_mode & 0o7777
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        return 0o666 & ~umask


def _fsync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, _target_mode(path))
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        _fsync_directory(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` so readers see either the old or the new file, never a
    truncated one: temp file in the same directory, ``fsync``, ``os.replace``,
    then the directory is ``fsync``ed so the rename itself survives a crash
    (the durability contract of :mod:`fhir4ds.devserver.sandbox`: a write the
    route answered is on disk after power loss)."""
    _atomic_write(path, text.encode("utf-8"))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """``atomic_write_text`` for binary content."""
    _atomic_write(path, data)


_registry_lock = threading.Lock()
_file_locks: dict[str, threading.Lock] = {}


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Serialize read-modify-write cycles on one file across handler threads."""
    key = str(path)
    with _registry_lock:
        lock = _file_locks.setdefault(key, threading.Lock())
    with lock:
        yield
