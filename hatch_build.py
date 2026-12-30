"""
Hatchling build hook: make sure the committed C++ DuckDB extension bundles ship.

The wheel and the sdist carry the bundle files that ``fhir4ds/extension_bundles.json``
lists, from their committed (tracked) locations:

- fhir4ds/fhirpath/duckdb/extensions/fhirpath.duckdb156_extension  (DuckDB 1.5.6)
- fhir4ds/cql/duckdb/extensions/cql.duckdb156_extension
- fhir4ds/fhirpath/duckdb/extensions/fhirpath.duckdb201_extension (DuckDB 2.0.1)
- fhir4ds/cql/duckdb/extensions/cql.duckdb201_extension

At runtime, registration functions load the bundled file for the running DuckDB
release; a release with no bundled file is an explicit error unless
FHIR4DS_ALLOW_PYTHON_FALLBACK is set (fhir4ds/native_slots.py).

The hook reads nothing from a build tree and writes nothing into the source tree
(QA-D10-001, v0.0.31). A compiler output under ``extensions/*/build/`` is NOT a
bundle: it is unsigned, unverified and may be stale. A binary reaches the wheel
only by being built with ``scripts/build_extension_bundles.py``, verified, and
committed at the slot's path. There is no environment-variable override; set
nothing, the committed files are the release.
"""

from __future__ import annotations

import json
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

#: The single authority on which bundle files exist (``fhir4ds/native_slots.py``
#: reads the same file). Each slot is ``{"extension", "abi", "suffix", ...}``.
SLOT_MANIFEST = Path("fhir4ds/extension_bundles.json")

#: Where each extension's bundles are committed, relative to the repository root.
BUNDLE_DIRS = {
    "cql": Path("fhir4ds/cql/duckdb/extensions"),
    "fhirpath": Path("fhir4ds/fhirpath/duckdb/extensions"),
}


def committed_bundles(root: Path) -> list[Path]:
    """The committed bundle files the manifest lists, as paths relative to ``root``.

    Raises ``KeyError`` for a manifest slot whose extension has no bundle
    directory: a new extension must be added here, never discovered by a scan.
    """
    manifest = json.loads((root / SLOT_MANIFEST).read_text(encoding="utf-8"))
    return [
        BUNDLE_DIRS[slot["extension"]] / f"{slot['extension']}{slot['suffix']}"
        for slot in manifest["slots"]
    ]


class CustomBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        root = Path(self.root)
        for relative in committed_bundles(root):
            self._bundle_extension(root, relative, build_data)

    def _bundle_extension(self, root: Path, relative: Path, build_data: dict) -> None:
        # An explicit artifact pattern keeps the file in the build whatever the
        # VCS-ignore rules say (a wheel built from an exported tree, not a clone).
        pattern = relative.as_posix()
        build_data.setdefault("artifacts", [])
        if pattern not in build_data["artifacts"]:
            build_data["artifacts"].append(pattern)

        path = root / relative
        if path.is_file():
            self.app.display_info(f"[fhir4ds] Shipping the committed C++ bundle {pattern}")
            return
        self.app.display_warning(
            f"[fhir4ds] The committed C++ bundle {pattern} (listed in {SLOT_MANIFEST.as_posix()}) "
            f"is missing from this tree, so it will not be in the build and register() will "
            "raise at runtime on that DuckDB release unless FHIR4DS_ALLOW_PYTHON_FALLBACK is set. "
            "Build it with scripts/build_extension_bundles.py and commit it at that path."
        )
