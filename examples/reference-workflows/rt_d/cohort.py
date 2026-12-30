"""The linked synthetic cohort: a DuckDB snapshot built through the public loader (RT-D).

A cohort directory is a dual export of one Synthea run: ``fhir/`` holds one
Bundle per patient, ``csv/`` the tabular export of the same patients. Only the
public ``fhir4ds.create_connection`` and ``fhir4ds.FHIRDataLoader`` are used.
"""

from __future__ import annotations

from pathlib import Path

from . import common


def cohort_files(dataset_root: Path) -> dict:
    """Identity of a cohort: file counts and one sha256 over the sorted file digests."""
    groups = {}
    for name in ("fhir", "csv"):
        files = sorted(p for p in (dataset_root / name).glob("*") if p.is_file())
        if not files:
            raise common.StageProblem(f"{dataset_root / name} has no files")
        groups[name] = {"files": len(files), "sha256_of_digests": common.sha256_of(common.sha256_file(p) for p in files)}
    return {"dataset_root": str(dataset_root), **groups}


def build_snapshot(fhir_dir: Path, db_path: Path, *, log: dict | None = None) -> dict:
    """Load every JSON file (Bundles or single resources) in ``fhir_dir`` into a new DuckDB file.

    Returns the resource counts by type. ``fhir_dir`` is the cohort's ``fhir/`` directory
    or the directory of one hand-authored case."""
    import fhir4ds

    if db_path.exists():
        db_path.unlink()
    conn = fhir4ds.create_connection(database=str(db_path))
    loader = fhir4ds.FHIRDataLoader(conn)
    files = sorted(fhir_dir.glob("*.json"))
    if not files:
        raise common.StageProblem(f"{fhir_dir} holds no JSON files")
    count = common.timed("db_load_s", log if log is not None else {}, _load_all, loader, files)
    by_type = dict(
        conn.execute("SELECT resourceType, count(*) FROM resources GROUP BY 1 ORDER BY 1").fetchall()
    )
    profiled = conn.execute(
        "SELECT count(*) FROM resources WHERE json_extract(resource, '$.meta.profile') IS NOT NULL"
    ).fetchone()[0]
    conn.close()
    return {"bundles": len(files), "resources": count, "resources_by_type": by_type,
            "resources_with_meta_profile": profiled}


def _load_all(loader, files: list[Path]) -> int:
    return sum(loader.load_file(path) for path in files)
