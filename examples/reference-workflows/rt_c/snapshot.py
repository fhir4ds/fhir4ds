"""Verify RT-B's combined snapshot before and after using it for RT-C.

The manifest is created by RT-B. Verify physical input identity independently
of any clinical result, including files added after the snapshot was made.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def verify_snapshot(root: Path) -> dict:
    root = root.resolve()
    manifest = json.loads((root / "manifest.json").read_text())
    expected = manifest["files"]
    actual = {
        path.relative_to(root).as_posix(): path
        for name in ("clinical", "claims", "linkage")
        for path in (root / name).rglob("*")
        if path.is_file()
    }
    if set(actual) != set(expected):
        raise ValueError("Snapshot file inventory differs from its manifest")
    for name, path in actual.items():
        if not path.resolve().is_relative_to(root):
            raise ValueError(f"Snapshot file resolves outside its directory: {name}")
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected[name]["sha256"]:
            raise ValueError(f"Snapshot file digest differs: {name}")
    return manifest
