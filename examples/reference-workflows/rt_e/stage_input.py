"""Stage the cohort's input and read relations (RT-E).

``flatten_resources`` turns a directory of FHIR Bundles and/or single resources into one JSON
text per resource. That one NDJSON file is the input of BOTH routes, so input identity is a
single sha256. ``read_relation`` describes a built relation (columns, rows, digest) over a
connection the caller opened with ``fhir4ds.create_connection``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import common
from .parity import fingerprint


def iter_resources(documents: list) -> tuple[list[dict], int]:
    """Pure: every resource in Bundle/transaction documents and single-resource documents.

    Returns the resources and the number of Bundle entries that carry no resource (counted, never
    silently dropped: the caller records it). A Bundle nested inside a Bundle, a document that is
    neither a Bundle nor a resource with ``resourceType``, and a non-object are errors (strict).
    """
    resources: list[dict] = []
    empty_entries = 0
    for document in documents:
        if not isinstance(document, dict):
            raise common.StageProblem(f"not a JSON object: {type(document).__name__}")
        if document.get("resourceType") == "Bundle":
            for entry in document.get("entry", []):
                resource = entry.get("resource") if isinstance(entry, dict) else None
                if isinstance(resource, dict) and resource.get("resourceType") == "Bundle":
                    raise common.StageProblem("a Bundle nested in a Bundle is not flattened; export one level")
                if isinstance(resource, dict) and resource.get("resourceType"):
                    resources.append(resource)
                else:
                    empty_entries += 1
        elif document.get("resourceType"):
            resources.append(document)
        else:
            raise common.StageProblem("a staged document has no resourceType")
    return resources, empty_entries


def flatten_input(source: Path) -> dict:
    """Read a cohort: a directory of FHIR Bundles and/or single resources (``*.json``/``*.ndjson``),
    or one NDJSON file. Returns the resources and counts. ``only`` names a single file inside a
    directory that also holds non-FHIR files (the built-in demo's ``resources.ndjson``)."""
    if source.is_file():
        files = [source]
    elif source.is_dir():
        files = sorted(p for p in source.iterdir() if p.is_file() and p.suffix in (".json", ".ndjson"))
    else:
        files = []
    if not files:
        raise common.Blocked(f"no FHIR input under {source}: pass --cohort <a directory of Bundles or NDJSON>, or "
                             "--cohort demo for the built-in OMOP demo")
    documents: list[dict] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".ndjson":
            documents += [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            documents.append(json.loads(text))
    resources, empty_entries = iter_resources(documents)
    return {"source": str(source), "files": len(files), "resources": resources, "documents": len(documents),
            "bundle_entries_without_resource": empty_entries}


def stage(fhir_source: Path, data_dir: Path, name: str = "resources.ndjson") -> dict:
    """Write ``data_dir/<name>`` (one resource per line) and describe the input."""
    loaded = flatten_input(fhir_source)
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / name
    temporary = data_dir / (name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        for resource in loaded["resources"]:
            handle.write(json.dumps(resource, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(temporary, target)  # a reader never sees a half-written staging file
    by_type: dict[str, int] = {}
    for resource in loaded["resources"]:
        by_type[resource["resourceType"]] = by_type.get(resource["resourceType"], 0) + 1
    return {"source": loaded["source"], "files": loaded["files"], "documents": loaded["documents"],
            "bundle_entries_without_resource": loaded["bundle_entries_without_resource"],
            "resources": len(loaded["resources"]),
            "by_type": dict(sorted(by_type.items())), "ndjson": str(target), "sha256": common.sha256_file(target)}


def read_relation(con, qualified: str) -> dict:
    """Fingerprint of a built relation: column names/types, row count, normalized digest."""
    described = con.execute(f"DESCRIBE {qualified}").fetchall()
    columns = [(row[0], row[1]) for row in described]
    rows = con.execute(f"SELECT * FROM {qualified}").fetchall()
    return fingerprint(columns, rows)


def relation_exists(con, qualified: str) -> bool:
    schema, _, name = qualified.rpartition(".")
    row = con.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
        [schema or "main", name],
    ).fetchone()
    return bool(row and row[0])
