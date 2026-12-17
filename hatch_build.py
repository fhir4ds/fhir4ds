"""
Hatchling build hook: optionally bundle compiled C++ DuckDB extensions.

Searches for pre-compiled FHIRPath and CQL extension binaries and copies them
into the wheel under their respective package directories:

- fhir4ds/fhirpath/duckdb/extensions/fhirpath.duckdb156_extension  (DuckDB 1.5.6)
- fhir4ds/cql/duckdb/extensions/cql.duckdb156_extension
- fhir4ds/fhirpath/duckdb/extensions/fhirpath.duckdb201_extension (DuckDB 2.0.1)
- fhir4ds/cql/duckdb/extensions/cql.duckdb201_extension

At runtime, registration functions load the bundled file for the running DuckDB
release; a release with no bundled file is an explicit error unless
FHIR4DS_ALLOW_PYTHON_FALLBACK is set (fhir4ds/native_slots.py).

In CI, set DUCKDB_FHIRPATH_EXT / DUCKDB_CQL_EXT to override search paths:
    DUCKDB_FHIRPATH_EXT=/build/fhirpath.duckdb156_extension pip wheel .
    DUCKDB_CQL_EXT=/build/cql.duckdb156_extension pip wheel .
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


PLATFORMS = [
    "linux_amd64",
    "linux_amd64_gcc4",
    "osx_amd64",
    "osx_arm64",
    "windows_amd64",
]

EXTENSIONS = [
    {
        # DuckDB 1.5.6 — the only supported 1.5.x patch (FHIR4-151).
        "name": "fhirpath",
        "filename": "fhirpath.duckdb156_extension",
        "duckdb": "1.5.6",
        "env_var": "DUCKDB_FHIRPATH_EXT",
        "cpp_dir": "extensions/fhirpath",
        "dst_dir": "fhir4ds/fhirpath/duckdb/extensions",
    },
    {
        "name": "cql",
        "filename": "cql.duckdb156_extension",
        "duckdb": "1.5.6",
        "env_var": "DUCKDB_CQL_EXT",
        "cpp_dir": "extensions/cql",
        "dst_dir": "fhir4ds/cql/duckdb/extensions",
    },
    {
        # DuckDB 2.0.1 — the only supported 2.0.x patch (FHIR4-151).
        "name": "fhirpath",
        "filename": "fhirpath.duckdb201_extension",
        "duckdb": "2.0.1",
        "env_var": "DUCKDB_FHIRPATH_EXT2",
        "cpp_dir": "extensions/fhirpath",
        "dst_dir": "fhir4ds/fhirpath/duckdb/extensions",
    },
    {
        "name": "cql",
        "filename": "cql.duckdb201_extension",
        "duckdb": "2.0.1",
        "env_var": "DUCKDB_CQL_EXT2",
        "cpp_dir": "extensions/cql",
        "dst_dir": "fhir4ds/cql/duckdb/extensions",
    },
]


def _discover_versions(repo_dir: Path, prefix: str | None = None) -> list[str]:
    """Auto-discover DuckDB versions from the build/release/repository/ tree.

    Scans the directory for ``v*`` subdirectories and returns them sorted
    newest-first so the most recent build is found first.  Falls back to an
    empty list when the directory doesn't exist (e.g. clean CI checkout).
    """
    if not repo_dir.is_dir():
        return []
    versions = sorted(
        (
            d.name
            for d in repo_dir.iterdir()
            if d.is_dir()
            and d.name.startswith("v")
            and (prefix is None or d.name.startswith(prefix))
        ),
        reverse=True,
    )
    return versions


class CustomBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        for ext_cfg in EXTENSIONS:
            self._bundle_extension(ext_cfg, build_data)

    def _bundle_extension(self, ext_cfg: dict, build_data: dict) -> None:
        dst_dir = Path(ext_cfg["dst_dir"])
        dst = dst_dir / ext_cfg["filename"]

        candidates: list[Path] = []

        # 1. Environment variable override
        if env_path := os.environ.get(ext_cfg["env_var"]):
            candidates.append(Path(env_path))

        # 2. Relocated extensions/ directory (new layout). The build tree names
        #    its output `<name>.duckdb_extension` inside a per-release directory;
        #    a slot takes ONLY the directory of its own DuckDB release, and the
        #    binary is copied under the slot's bundled filename.
        repo_dir = Path(ext_cfg["cpp_dir"]) / "build" / "release" / "repository"
        build_name = f"{ext_cfg['name']}.duckdb_extension"
        for platform in PLATFORMS:
            candidates.append(repo_dir / f"v{ext_cfg['duckdb']}" / platform / build_name)

        # 3. Legacy sibling directory layout (fallback)
        legacy_repo = Path(f"duckdb-{ext_cfg['name']}-cpp") / "build" / "release" / "repository"
        legacy_versions = _discover_versions(legacy_repo)
        if f"v{ext_cfg['duckdb']}" in legacy_versions:
            for platform in PLATFORMS:
                candidates.append(legacy_repo / f"v{ext_cfg['duckdb']}" / platform / build_name)

        for src in candidates:
            if src.exists() and src.is_file():
                dst_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                build_data.setdefault("artifacts", []).append(str(dst))
                self.app.display_info(
                    f"[fhir4ds] Bundled C++ {ext_cfg['name']} extension: {src} → {dst}"
                )
                return

        if dst.exists():
            # QA-D10-005 (v0.0.29): the committed bundle at the destination IS
            # package data. No build-tree candidate means "no fresh build to
            # copy", NOT "no binary ships" — announcing a Python-UDF fallback
            # here was false (every slot is in the wheel, md5-identical to the
            # repo copy) and would put a limitation into the release notes that
            # does not exist. The 2.0/*156 slots in particular are built on
            # their own ABI schedules and normally reach the tree by commit.
            self.app.display_info(
                f"[fhir4ds] C++ {ext_cfg['name']} extension: shipping the committed "
                f"bundle {dst} as package data (no build-tree candidate under "
                f"{repo_dir}; set {ext_cfg['env_var']} to bundle a specific binary)."
            )
            return

        self.app.display_info(
            f"[fhir4ds] No compiled C++ {ext_cfg['name']} extension found for DuckDB "
            f"{ext_cfg['duckdb']} — {dst.name} is not in the wheel, so register() will "
            f"raise at runtime on that release unless FHIR4DS_ALLOW_PYTHON_FALLBACK is set. "
            f"Set {ext_cfg['env_var']} to bundle a specific binary."
        )
