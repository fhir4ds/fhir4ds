"""Lazy access to the artifact subsystem's data files (FDD §4.10 / F-5).

The gated-terminology prefixes are DATA, and they are loaded **on first use**,
never at import. Two reasons that are both tested:

* ``import fhir4ds`` must stay free of I/O (INV-1 / acceptance §10.10): a
  library import that reads a file changes behaviour under a read-only or
  broken filesystem, and slows every process that never asks about readiness.
* the file may legitimately be absent in a stripped deployment; the readiness
  report then simply classifies nothing as gated, which is a smaller lie than
  refusing to report.

This is infrastructure (it touches the disk), so it sits outside the six domain
modules the import-isolation AST scan covers.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = ["DATA_DIR", "gated_terminology_patterns", "reset_cache"]

DATA_DIR = Path(__file__).resolve().parent.parent / "resources" / "artifact"
_GATED_FILE = DATA_DIR / "gated_terminology_patterns.json"

_cache: tuple[Mapping[str, Any], ...] | None = None


def gated_terminology_patterns() -> tuple[Mapping[str, Any], ...]:
    """Return the gated-terminology prefixes, loading them once.

    A missing or unreadable data file yields an empty tuple rather than raising:
    the report still runs and reports nothing as gated. A *malformed* file is
    also tolerated for the same reason — this data only downgrades detail, it
    never decides whether a build is correct.
    """
    global _cache
    if _cache is not None:
        return _cache
    try:
        payload = json.loads(_GATED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _cache = ()
        return _cache
    patterns = payload.get("patterns") if isinstance(payload, Mapping) else None
    if not isinstance(patterns, Sequence):
        _cache = ()
        return _cache
    _cache = tuple(
        dict(p) for p in patterns if isinstance(p, Mapping) and p.get("prefix")
    )
    return _cache


def reset_cache() -> None:
    """Drop the cached patterns (tests, and a long-lived process that re-reads)."""
    global _cache
    _cache = None
