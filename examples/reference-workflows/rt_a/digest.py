"""Digests of a tier's files: bytes, CSV content, FHIR content.

Three things are digested separately because they answer different questions:

* ``sha256_file`` / ``tree_digest`` — the bytes in a directory (provenance: did the
  delivery change a byte?);
* ``csv_content_digest`` — the CSV rows as a multiset per file, blind to row order and
  line endings (content: a repeat delivery that re-orders rows has the same content);
* ``fhir_digests`` — the FHIR resources through ``rt_b.reconcile`` (content and
  provenance digested separately, as RT-B does).
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Any

from rt_b import reconcile, synthea


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def digest_of(value: Any) -> str:
    """Digest of a JSON value, independent of key order and of Python hash order."""
    return sha256_text(reconcile.canonical_json(value))


def tree_digest(root: Path, suffix: str = "") -> dict[str, Any]:
    """Per-file sha256 and one digest over ``(relative path, sha256)`` pairs, sorted."""
    files: dict[str, str] = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and path.name.endswith(suffix):
            files[path.relative_to(root).as_posix()] = sha256_file(path)
    return {"files": len(files), "sha256": digest_of(files), "per_file": files}


def read_csv_rows(path: Path) -> list[list[str]]:
    with Path(path).open(newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def csv_content_digest(csv_dir: Path, names: tuple[str, ...] = synthea.SYNTHEA_CSV_FILES) -> dict[str, Any]:
    """Row-multiset digest per raw file and over all of them (row order ignored)."""
    per_file: dict[str, Any] = {}
    for name in names:
        rows = read_csv_rows(Path(csv_dir) / f"{name}.csv")
        header, body = rows[0], rows[1:]
        per_file[name] = {
            "rows": len(body),
            "sha256": digest_of([header, sorted(body)]),
        }
    return {
        "files": len(per_file),
        "rows": sum(f["rows"] for f in per_file.values()),
        "sha256": digest_of(per_file),
        "per_file": per_file,
    }


def load_bundles(fhir_dir: Path) -> list[dict[str, Any]]:
    """Every ``*.json`` document of a Synthea FHIR directory, by file name."""
    return [
        {"file": path.name, "bundle": json.loads(path.read_text())}
        for path in sorted(Path(fhir_dir).glob("*.json"))
    ]


def resources_of(bundles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry["resource"] for b in bundles for entry in b["bundle"].get("entry", [])]


def fhir_digests(fhir_dir: Path) -> dict[str, Any]:
    resources = synthea.read_fhir_directory(fhir_dir)
    return {
        "resources": len(resources),
        "normalized": reconcile.normalized_digest(resources),
        "content": reconcile.content_digest(resources),
    }


def counts_by_type(resources: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for resource in resources:
        kind = str(resource.get("resourceType"))
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items()))
