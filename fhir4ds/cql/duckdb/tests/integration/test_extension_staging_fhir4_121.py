"""The bundled C++ extensions are staged ONCE per process (FHIR4-121).

DuckDB keeps every ``LOAD``ed extension for the life of the process and keys its
registry on the resolved file path, so a *fresh copy per call* makes it
``dlopen`` another shared object and retain that object's mappings forever. The
broad parity sweep does exactly that in ``no_python_connection()`` (it copied
both bundles into a per-call temporary directory), and the growth is what
stalled it: measured +11 mappings and +40 MB of ``VmSize`` per call — +18 MB of
``VmSize`` per test across a 647-test sweep — until a loop of that call slowed
from 0.09 s to more than 35 s per iteration and never finished.

``LOAD``ing the SAME path again is a no-op, which is the property these tests
pin. They read ``/proc/self/maps`` because that is the only direct evidence that
a load did nothing; the address-space reservation is the symptom, the mapping is
the cause.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.extension_staging import (
    _ABI_SUFFIXES,
    staged_extension_path,
)

from .wasm_runtime_helpers import extension_paths, no_python_connection

pytestmark = pytest.mark.integration

needs_proc = pytest.mark.skipif(
    not Path("/proc/self/maps").exists(), reason="needs procfs to count mappings"
)


def _extension_mappings() -> int:
    with open("/proc/self/maps", encoding="utf-8", errors="replace") as handle:
        return sum(1 for line in handle if "duckdb_extension" in line)


def _abi_suffixed_bundle() -> Path:
    """A bundle that needs staging, i.e. one whose name is not canonical."""
    for path in extension_paths():
        if not path.name.endswith(".duckdb_extension"):
            return path
    pytest.skip("every bundled extension is already named *.duckdb_extension")


@needs_proc
def test_staging_the_same_bundle_twice_returns_the_same_path() -> None:
    src = _abi_suffixed_bundle()
    first = staged_extension_path(src)
    assert first.name.endswith(".duckdb_extension"), "the entrypoint comes from the basename"
    assert staged_extension_path(src) == first
    assert staged_extension_path(src) == first


@needs_proc
def test_a_canonically_named_bundle_is_loaded_in_place() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        canonical = Path(tmp) / "cql.duckdb_extension"
        canonical.write_bytes(b"")  # the helper must not read it, only name it
        assert staged_extension_path(canonical) == canonical


@needs_proc
def test_loading_the_bundles_again_maps_nothing_new() -> None:
    """The sweep's own loader must be idempotent; a per-call copy is not."""
    with no_python_connection() as conn:  # warm-up: this is where mapping may happen
        conn.execute("SELECT 1").fetchone()
    baseline = _extension_mappings()
    assert baseline > 0, "the warm-up did not load a bundled extension"

    for _ in range(3):
        with no_python_connection() as conn:
            conn.execute("SELECT 1").fetchone()

    assert _extension_mappings() == baseline, (
        "loading the bundles again added mappings; each new mapping is a distinct "
        "shared object that DuckDB never unloads (FHIR4-121)"
    )


@needs_proc
def test_a_fresh_copy_of_a_bundle_is_what_leaks() -> None:
    """Pins the DuckDB behaviour the fix rests on, using the pre-fix pattern.

    This is a CANARY, not a requirement of our code: it asserts that loading a
    *copy* of an already-loaded bundle at a new path maps it again. If a future
    DuckDB dedupes loads by content, this test is the signal that staging is no
    longer load-bearing — delete it then, and re-measure before deleting
    :func:`staged_extension_path`, never on the strength of this assertion alone.
    """
    src = extension_paths()[0]
    with no_python_connection() as conn:  # makes sure the staged path is loaded first
        conn.execute("SELECT 1").fetchone()
    before = _extension_mappings()

    with tempfile.TemporaryDirectory() as tmp:
        # The pre-fix pattern: a fresh file at the canonical basename. The suffix
        # list is the staging helper's: a copy kept here missed the 2.0.1 slot, and
        # DuckDB refuses to LOAD a file that does not end in `.duckdb_extension`.
        name = src.name
        for suffix in _ABI_SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)] + ".duckdb_extension"
                break
        copy = Path(tmp) / name
        shutil.copy2(src, copy)
        con = duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})
        try:
            con.execute(f"LOAD '{copy}'")
        finally:
            con.close()

    assert _extension_mappings() > before
