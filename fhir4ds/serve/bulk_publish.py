"""The ``$bulk-publish`` feed: a SMART Scheduling Links manifest, and per-type NDJSON.

``$bulk-publish`` is a convention owned by **HL7 SMART Scheduling Links 1.0.0**
(specification.html, "Manifest File"), not by the FHIR Bulk Data ``$export``
guide, and the two manifests differ in ways a client can see:

* ``output[].type`` is a **resource type** (``Slot``, ``Schedule``,
  ``PractitionerRole``, ``Location``, …) and the URL beside it serves *only*
  that type's resources (clients "SHOULD ignore any output items with types
  other than PractitionerRole, Location, Schedule, or Slot", §sched-11).
* the document is ``transactionTime``, ``request`` (the **URL string** of the
  manifest), ``output[]`` and ``error[]``. There is no ``requiresAccessToken``:
  that is Bulk Data's field, and this feed is public by design (§sched-9).

So the feed has two halves, and both are served by this server:

* ``GET /$bulk-publish`` — the manifest. One ``output`` entry per resource type
  present in the publish store, each naming this server's file route below.
* ``GET /bulk-publish/{Type}.ndjson`` — that type's resources, one JSON
  resource per line, ``Content-Type: application/fhir+ndjson``, public. The
  path carries no ``$``: only the manifest is an operation-shaped URL.

Both are public (no write key, no Hub token) and both bodies are independent of
``Accept`` (§sched-2 for the manifest, §sched-3 for the files), and both carry
``Cache-Control: max-age`` so a client knows when polling again is worth it
(§sched-5; clients "SHOULD NOT" poll more than once a minute, §sched-6).

**The dataset carries durability only.** A flush still publishes the parquet
parts, the README, the served definitions and ``meta/state.json``, but it no
longer writes a ``$bulk-publish`` document into the dataset. Two reasons: that
copy could not be a conformant feed (the demo repository is private, so every
``resolve`` URL answers ``401`` to a client with no token, and a part is
parquet, not NDJSON), and a file named ``$bulk-publish`` that is not a manifest
is worse than no file at all — a client that finds one will try to follow it.
The parts themselves are the index of what was published, and
``meta/state.json`` carries the sequence and revision.

Layout written by every flush (append-only for parts, rewritten for README and
definitions):

    README.md
    resources/dt=YYYY-MM-DD/part-<seq>.parquet
    viewdefinitions/*.json
    sqlqueries/*.json
    meta/state.json
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .errors import unprocessable

logger = logging.getLogger(__name__)

#: Directory holding the append-only resource parts.
PARTS_DIRECTORY = "resources"

#: Path prefix of the per-type NDJSON route. It deliberately has no ``$``: only
#: the manifest is an operation, a data file is a plain GET (§specification).
FILE_ROUTE_PREFIX = "/bulk-publish"

#: Suffix of the per-type NDJSON route.
FILE_SUFFIX = ".ndjson"

#: Media type of the per-type files (§sched-3 spells it out).
NDJSON_MEDIA_TYPE = "application/fhir+ndjson"

#: ``Cache-Control: max-age=`` for the feed, in seconds (§sched-5). Clients
#: "SHOULD NOT request a manifest or any individual data file more than once per
#: minute" (§sched-6), so the hint is that minute and no less.
FEED_MAX_AGE_SECONDS = 60

#: What a servable type may look like: a plain FHIR resource-type name. A path,
#: ``..``, a NUL byte or a lower-case word is a typed 400, so a client picks a
#: type and can never steer the route at a file.
RESOURCE_TYPE_PATTERN = re.compile(r"^[A-Z][A-Za-z0-9]+$")

#: ``resourceType`` values of every published part, tombstones excluded.
TYPES_QUERY = """
SELECT DISTINCT resourceType
FROM read_parquet(?)
WHERE resource IS NOT NULL
  AND coalesce(_deleted, false) = false
  AND resourceType IS NOT NULL
ORDER BY resourceType
"""

#: One line per published resource of one type, tombstones excluded.
#:
#: A part is an append-only slice, so an amended resource appears once per
#: version it went through; a feed is a set of *resources*, not a change log, so
#: the latest ``_seq`` per id wins. A tombstone's body is skipped: a SMART client
#: has no representation for a deleted resource.
STREAM_QUERY = """
SELECT resource
FROM (
    SELECT resource,
           _seq,
           row_number() OVER (PARTITION BY id ORDER BY _seq DESC) AS _rn,
           coalesce(_deleted, false) AS _del
    FROM read_parquet(?)
    WHERE resourceType = ?
      AND resource IS NOT NULL
) AS latest
WHERE _rn = 1 AND NOT _del
ORDER BY _seq
"""

#: Rows fetched per batch while streaming a type file.
STREAM_BATCH_SIZE = 500

README = """# fhir4ds bulk-publish demo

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

There is no `$bulk-publish` manifest in this dataset. The live manifest is
served by the running server (`GET /$bulk-publish`, a SMART Scheduling Links
manifest whose `output[]` entries name `GET /bulk-publish/<Type>.ndjson`); a
copy here could not be a working feed, because this repository is private and
the parts are parquet rather than NDJSON.

Query the whole dataset without this server:

```sql
SELECT * FROM read_parquet('hf://datasets/fhir4ds/bulk-publish-demo-data/resources/**/*.parquet');
```
"""


def utc_timestamp() -> str:
    """Current UTC time as a FHIR ``instant`` (second precision)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def collect_parts(root: Path) -> list[str]:
    """Every published part under ``root``, sorted (stable manifest order)."""
    parts_root = Path(root) / PARTS_DIRECTORY
    if not parts_root.exists():
        return []
    return sorted(
        str(path.relative_to(root)).replace("\\", "/")
        for path in parts_root.rglob("part-*.parquet")
    )


def part_paths(root: Path | str) -> list[str]:
    """Absolute paths of every published part (what DuckDB is handed)."""
    base = Path(root)
    return [str((base / relative).resolve()) for relative in collect_parts(base)]


def type_file_path(resource_type: str) -> str:
    """Path of one type's NDJSON file, relative to the server root."""
    return f"{FILE_ROUTE_PREFIX}/{resource_type}{FILE_SUFFIX}"


def type_file_url(base_url: str, resource_type: str) -> str:
    """Absolute URL of one type's NDJSON file under ``base_url``."""
    return f"{base_url.rstrip('/')}{type_file_path(resource_type)}"


def _connect() -> Any:
    """A short-lived in-memory DuckDB connection for reading published parts.

    Reading parquet needs nothing from the server's shared connection, so the
    feed never holds the server's connection lock — a large stream cannot block
    a request, and a request cannot starve the stream.
    """
    import duckdb

    return duckdb.connect()


def published_resource_types(root: Path | str) -> list[str]:
    """Sorted resource types the published parts actually carry.

    This is what the manifest advertises: an ``output`` entry for a type with no
    rows would hand a client a URL that can only answer an empty file, and
    §sched-11 asks clients to fetch what the manifest names.

    One ``DISTINCT resourceType`` scan over every part answers it. A part that
    cannot be read is **skipped with a warning** rather than sinking the whole
    feed: the manifest is a best-effort index, and one damaged part is not
    evidence that the other types are gone. Asking for such a part's type
    directly still fails loudly (``probe_type_stream`` answers a typed 422).
    """
    parts = part_paths(root)
    if not parts:
        return []
    connection = _connect()
    try:
        try:
            rows = connection.execute(TYPES_QUERY, [parts]).fetchall()
            return [str(row[0]) for row in rows]
        except Exception as exc:  # noqa: BLE001 - one damaged part only
            logger.warning(
                "resource-type scan over %d published part(s) failed (%s); "
                "retrying part by part",
                len(parts),
                exc,
            )
        types: set[str] = set()
        for part in parts:
            try:
                types.update(
                    str(row[0]) for row in connection.execute(TYPES_QUERY, [[part]]).fetchall()
                )
            except Exception as exc:  # noqa: BLE001 - skip this part, keep the rest
                logger.warning("skipping published part %s: %s", part, exc)
        return sorted(types)
    finally:
        connection.close()


def probe_type_stream(parts: Iterable[str], resource_type: str) -> None:
    """Raise a typed error unless ``parts`` can answer this type's stream.

    A stream that fails halfway leaves the client with a truncated body and no
    error status, so the query is bound with ``LIMIT 0`` *before* the response
    starts: DuckDB has to read a parquet footer to bind at all, so this is what
    tells real parts from files that merely end in ``.parquet``, and the bind
    carries the same type predicate the stream does.
    """
    paths = list(parts)
    if not paths:
        raise unprocessable(
            "This server has no published resources to serve",
            expression=["type"],
        )
    connection = _connect()
    try:
        connection.execute(f"{STREAM_QUERY} LIMIT 0", [paths, resource_type]).fetchall()
    except Exception as exc:  # noqa: BLE001 - any bind/scan failure is unservable
        raise unprocessable(
            f"Published parts cannot be read as parquet: {exc}", expression=["type"]
        ) from None
    finally:
        connection.close()


def iter_type_ndjson(
    parts: Iterable[str],
    resource_type: str,
    *,
    batch_size: int = STREAM_BATCH_SIZE,
) -> Iterator[bytes]:
    """Yield one NDJSON line per published resource of ``resource_type``.

    Batched (``fetchmany``), so a large part never materialises in memory, and
    the connection is closed when the stream ends or the client goes away.
    """
    connection = _connect()
    try:
        reader = connection.execute(STREAM_QUERY, [list(parts), resource_type])
        while True:
            rows = reader.fetchmany(batch_size)
            if not rows:
                return
            for (resource,) in rows:
                yield ndjson_line(resource)
    finally:
        connection.close()


def ndjson_line(resource: Any) -> bytes:
    """One resource as exactly one NDJSON line."""
    if isinstance(resource, str):
        text = resource
    else:  # a JSON column, or a part written by someone else
        text = json.dumps(resource, ensure_ascii=False, separators=(",", ":"))
    if "\n" in text or "\r" in text:
        # Pretty-printed JSON: NDJSON needs the object on a single line.
        text = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    return (text.strip() + "\n").encode("utf-8")


def build_manifest(
    *,
    base_url: str,
    request_url: str,
    resource_types: Iterable[str],
    transaction_time: str | None = None,
) -> dict[str, Any]:
    """The SMART Scheduling Links manifest for ``resource_types``.

    ``request`` is the manifest's own URL as a **string** (the spec's type for
    that field), ``output`` has one entry per type, and ``error`` is present and
    empty — all three are required by the specification's field table.
    """
    return {
        "transactionTime": transaction_time or utc_timestamp(),
        "request": request_url,
        "output": [
            {"type": resource_type, "url": type_file_url(base_url, resource_type)}
            for resource_type in resource_types
        ],
        "error": [],
    }


def dataset_files(
    *,
    definitions: dict[str, str] | None = None,
) -> dict[str, str]:
    """Files a flush stages besides the parts: README and served definitions.

    No manifest is written here on purpose — see the module docstring; the feed
    is served live, and the dataset keeps durability only.
    """
    files = {"README.md": README}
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
    "FEED_MAX_AGE_SECONDS",
    "FILE_ROUTE_PREFIX",
    "FILE_SUFFIX",
    "NDJSON_MEDIA_TYPE",
    "PARTS_DIRECTORY",
    "README",
    "RESOURCE_TYPE_PATTERN",
    "build_manifest",
    "collect_parts",
    "dataset_files",
    "definition_files",
    "iter_type_ndjson",
    "ndjson_line",
    "part_paths",
    "probe_type_stream",
    "published_resource_types",
    "type_file_path",
    "type_file_url",
    "utc_timestamp",
]
