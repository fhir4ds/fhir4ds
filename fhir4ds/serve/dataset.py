"""The published dataset tree: parts, README, served definitions, writer state.

The dataset is **durability, not an API**. Every flush appends an immutable
parquet part plus the files that make the tree self-describing, so the data
survives this server and can be read with nothing but DuckDB:

    README.md
    resources/dt=YYYY-MM-DD/part-<seq>.parquet
    viewdefinitions/*.json   sqlqueries/*.json
    meta/state.json          { "seq": <int>, "revision": "<sha>" }

There is deliberately **no manifest file and no live feed here**. The Bulk Data
export is an operation (`GET|POST /$export`, see :mod:`fhir4ds.serve.export`)
that generates NDJSON on demand from the live ``resources`` relation; a manifest
committed into the dataset would be a second, diverging answer to the same
question — and it used to be one, with its own URL variant pointing at a
non-spec route. What the dataset keeps is what durability needs: the parts, the
files that describe them, and the writer's state.

A part is an append-only log slice: it carries every version one flush wrote
(old versions included), never a deduplicated snapshot. `_seq` is the writer's
monotonic version id; a row with `_deleted = true` is a tombstone. The current
version of a resource is the highest `_seq` per (`resourceType`, `id`).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable

#: Dataset repository this surface publishes to (only this one).
DATASET_REPOSITORY = "fhir4ds/bulk-publish-demo-data"

#: Path of the dataset README.
README_PATH = "README.md"

README = """# fhir4ds demo dataset

Synthetic FHIR resources published by `fhir4ds serve`. Every row is synthetic;
there is no patient data here.

* `resources/dt=YYYY-MM-DD/part-<seq>.parquet` — append-only parts. Columns:
  `id`, `resourceType`, `resource` (FHIR JSON as text), `patient_ref`, `_seq`
  (the writer's monotonic version id), `_deleted`, `_ingested_at`.
  A resource's current version is the highest `_seq` per
  (`resourceType`, `id`); a row with `_deleted = true` is a tombstone.
* `meta/state.json` — `{ "seq": <int>, "revision": "<sha>" }`.
* `viewdefinitions/*.json`, `sqlqueries/*.json` — the definitions the publisher
  served when the flush ran.

This dataset is the durable copy, not an API: it has no manifest and no feed.
When the server is running, FHIR Bulk Data export is an operation —
`GET $export` starts one and the manifest it returns names per-resource-type
NDJSON files. With the server down, read the parts directly:

```sql
SELECT resource
FROM read_parquet('hf://datasets/fhir4ds/bulk-publish-demo-data/resources/**/*.parquet')
WHERE resourceType = 'Patient' AND NOT _deleted;
```
"""


def utc_timestamp() -> str:
    """Current UTC time as a FHIR ``instant`` (second precision)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def dataset_files(*, definitions: dict[str, str] | None = None) -> dict[str, str]:
    """The non-row files of the next commit: the README and served definitions."""
    files = {README_PATH: README}
    for relative_path, text in (definitions or {}).items():
        files[relative_path] = text
    return files


def definition_files(definitions: Iterable[dict]) -> dict[str, str]:
    """Serialize served Library/ViewDefinition resources for the dataset."""
    files: dict[str, str] = {}
    for definition in definitions:
        resource_type = definition.get("resourceType")
        resource_id = definition.get("id")
        if not resource_type or not resource_id:
            continue
        folder = "viewdefinitions" if resource_type == "ViewDefinition" else "sqlqueries"
        files[f"{folder}/{resource_id}.json"] = (
            json.dumps(definition, ensure_ascii=False, indent=2) + "\n"
        )
    return files


__all__ = [
    "DATASET_REPOSITORY",
    "README",
    "README_PATH",
    "dataset_files",
    "definition_files",
    "utc_timestamp",
]
