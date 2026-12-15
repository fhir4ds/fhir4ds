"""Stage the bundled C++ extensions ONCE per process (FHIR4-121).

DuckDB only ``LOAD``s a file named ``*.duckdb_extension``, while the shipped
bundles carry an ABI suffix (``.duckdb156_extension``, ``.duckdb2_extension``),
so a test loading the bundle has to present it under the canonical basename.

``LOAD`` is also NOT free to repeat: DuckDB keeps every loaded extension for the
life of the process and keys its registry on the resolved file path, so a *fresh
copy per call* makes it ``dlopen`` another shared object and retain that object's
mappings forever. Measured on this tree (duckdb 1.5.6, 2026-11-30):

- one ``LOAD`` of a fresh copy: +5 mappings, +21 MB of ``VmSize``;
- the same file path again: nothing (a no-op);
- ``no_python_connection()`` (two bundles, fresh copies): +11 mappings,
  +40 MB of ``VmSize`` per call — i.e. +18 MB of ``VmSize`` per test over a
  647-test sweep, and a plain loop of that call slowed from 0.09 s to more than
  35 s per iteration by iteration 500, after which the sweep never finishes.

That growth is what stalled the broad parity sweep (``test_[a-l]*`` stopped ~85 %
in, on a test that is 4 s standalone). Staging one directory per process removes
it: the same loop completes 1200 iterations in 79 s with ``VmSize``, ``RSS`` and
the mapping count FLAT.

Do not reintroduce a per-call copy (a ``TemporaryDirectory`` passed down from the
caller, ``tempfile.mkdtemp()``, ...). A bundle already named canonically is
loaded in place, which is one fewer copy and the same guarantee.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

#: One staging directory per process, and the copies already made, keyed on
#: (source path, mtime, size) so a rebuilt bundle is staged afresh.
_STAGE_DIR: Path | None = None
_STAGED: dict[tuple[str, int, int], Path] = {}

_ABI_SUFFIXES = (".duckdb201_extension", ".duckdb2_extension", ".duckdb156_extension")


def staged_extension_path(src: Path) -> Path:
    """A ``LOAD``able path for ``src``, copied at most once per process."""
    src = Path(src)
    if src.name.endswith(".duckdb_extension"):
        return src  # already canonical: load it in place, never copy
    stat = src.stat()
    key = (str(src), stat.st_mtime_ns, stat.st_size)
    staged = _STAGED.get(key)
    if staged is not None and staged.exists():
        return staged

    global _STAGE_DIR
    if _STAGE_DIR is None:
        _STAGE_DIR = Path(tempfile.mkdtemp(prefix="fhir4ds-extensions-"))
        # Removed on a clean exit. A hard kill (the stall watchdog's os._exit)
        # leaves it behind: a few MB in the temp directory, not a live leak.
        atexit.register(shutil.rmtree, _STAGE_DIR, ignore_errors=True)

    # DuckDB derives the entrypoint from the filename, so the copy keeps the
    # canonical basename `<name>.duckdb_extension`.
    name = src.name
    for suffix in _ABI_SUFFIXES:
        if name.endswith(suffix):
            name = name[: -len(suffix)] + ".duckdb_extension"
            break
    dst = _STAGE_DIR / name
    if not dst.exists() or dst.stat().st_size != stat.st_size:
        shutil.copy2(src, dst)
    _STAGED[key] = dst
    return dst
