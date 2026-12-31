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


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` so readers see either the old or the new file, never a
    truncated one: temp file in the same directory, then ``os.replace``."""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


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
