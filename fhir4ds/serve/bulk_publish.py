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
parts, the README, the served definitions and ``meta/state.json``, but it does
not write a ``$bulk-publish`` document into the dataset. Two reasons: that copy
could not be a conformant feed (the demo repository is private, so every
``resolve`` URL answers ``401`` to a client with no token, and a part is
parquet, not NDJSON), and a file named ``$bulk-publish`` that is not a manifest
is worse than no file at all — a client that finds one will try to follow it.
The parts themselves are the index of what was published, and
``meta/state.json`` carries the sequence and revision.

The store is additive (it has no delete primitive), so a dataset first published
by a release that still wrote the document can keep a stale ``$bulk-publish``
until it is removed by hand; the README says so rather than claiming otherwise.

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
from urllib.parse import quote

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

#: ``resourceType`` values of every published part whose latest ``_seq`` per
#: ``(resourceType, id)`` is live (tombstones excluded).
TYPES_QUERY = """
SELECT DISTINCT resourceType
FROM (
    SELECT resourceType,
           resource,
           row_number() OVER (PARTITION BY resourceType, id ORDER BY _seq DESC) AS _rn,
           coalesce(_deleted, false) AS _del
    FROM read_parquet(?)
    WHERE resourceType IS NOT NULL
) AS latest
WHERE _rn = 1
  AND NOT _del
  AND resource IS NOT NULL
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
) AS latest
WHERE _rn = 1
  AND NOT _del
  AND resource IS NOT NULL
ORDER BY _seq
"""

#: Does this type have live published rows, and can every part be read?
#:
#: ``LIMIT 0`` short-circuits the plan — DuckDB answers without opening a single
#: file — so it cannot tell readable parts from damaged ones. This aggregate
#: opens every part and resolves latest ``_seq`` per id (matching ``STREAM_QUERY``)
#: before filtering tombstones, so deleting every resource of a type makes the
#: count drop to 0 and the route answer ``404`` instead of an empty ``200``.
TYPE_COUNT_QUERY = """
SELECT count(*)
FROM (
    SELECT resource,
           row_number() OVER (PARTITION BY id ORDER BY _seq DESC) AS _rn,
           coalesce(_deleted, false) AS _del
    FROM read_parquet(?)
    WHERE resourceType = ?
) AS latest
WHERE _rn = 1
  AND NOT _del
  AND resource IS NOT NULL
"""

#: What a client is told when the published parts cannot be read. The detail
#: (paths, layout, the SQL) is logged, never returned: both feed routes are
#: public (§sched-9), so the reader is anonymous.
UNREADABLE_PARTS_DIAGNOSTIC = (
    "A published part could not be read, so this feed cannot be served; "
    "the server log holds the detail"
)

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

A dataset first published before this layout may still carry a `$bulk-publish`
file (and `publishers/<publisher>/$bulk-publish`) from an older release. The
publish store only ever adds files, so such a leftover is not deleted
automatically: ignore or delete it by hand. It is not a manifest and does not
describe this dataset.

Query the whole dataset without this server:

```sql
SELECT * FROM read_parquet('hf://datasets/fhir4ds/bulk-publish-demo-data/resources/**/*.parquet');
```
"""


def utc_timestamp() -> str:
    """Current UTC time as a FHIR ``instant`` (second precision)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def collect_parts(root: Path) -> list[str]:
    """Every published part under ``root``, as ABSOLUTE paths, sorted.

    Absolute is load-bearing: the two functions that consume a parts list
    (:func:`count_published_rows`, :func:`iter_type_ndjson`) hand it to
    DuckDB's ``read_parquet``, which resolves a relative path against the
    process CWD — so a relative list made the same call answer 1 from the
    dataset root and 422 from anywhere else (v0.0.29 QA-D11-007). ``root`` is
    resolved too, so a relative root yields the same paths from any CWD.
    """
    base = Path(root).resolve()
    parts_root = base / PARTS_DIRECTORY
    if not parts_root.exists():
        return []
    return sorted(str(path.resolve()) for path in parts_root.rglob("part-*.parquet"))


def part_paths(root: Path | str) -> list[str]:
    """Absolute paths of every published part (what DuckDB is handed).

    Kept as the explicit name the write path uses; it answers exactly what
    :func:`collect_parts` now answers.
    """
    return collect_parts(Path(root))


def type_file_path(resource_type: str) -> str:
    """Path of one type's NDJSON file, relative to the server root.

    The type is percent-encoded into the path so a name can never carry a path
    separator or ``..`` even if something upstream stopped validating it; a
    valid FHIR type name encodes to itself (``RESOURCE_TYPE_PATTERN`` is
    ``[A-Z][A-Za-z0-9]+``).
    """
    return f"{FILE_ROUTE_PREFIX}/{quote(resource_type, safe='')}{FILE_SUFFIX}"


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


def _servable_types(types: Iterable[str]) -> list[str]:
    """``types`` reduced to what the type-file route will actually serve.

    The route accepts ``RESOURCE_TYPE_PATTERN``; the manifest advertises the
    same predicate, so one value has one validity rule (§sched-11: an ``output``
    entry's URL serves that type, so a URL the server answers ``400`` for must
    never be advertised). A type outside the pattern can only come from a part
    written by something other than this server's write API (a migrated or
    legacy dataset), which is a log-and-skip case like a damaged part.
    """
    kept = []
    for name in sorted({str(value) for value in types if value is not None}):
        if RESOURCE_TYPE_PATTERN.fullmatch(name):
            kept.append(name)
        else:
            logger.warning(
                "a published part carries resourceType %r, which is not a FHIR "
                "resource type name; not advertising it",
                name,
            )
    return kept


def published_resource_types(root: Path | str) -> list[str]:
    """Sorted resource types the published parts actually carry.

    This is what the manifest advertises: an ``output`` entry for a type with no
    rows would hand a client a URL that can only answer an empty file, and
    §sched-11 asks clients to fetch what the manifest names.

    One ``DISTINCT resourceType`` scan over every part answers it. A part that
    cannot be read is **skipped with a warning** rather than sinking the whole
    feed: the manifest is a best-effort index, and one damaged part is not
    evidence that the other types are gone. Asking for such a part's type
    directly still fails loudly (:func:`count_published_rows` answers a typed
    422).

    When **no** part can be read the scan has learned nothing, and answering an
    empty ``output`` would be a silent "nothing was published" (REV-65-008):
    that is a typed 422 with the detail in the log, like the per-type route.
    """
    parts = part_paths(root)
    if not parts:
        return []
    connection = _connect()
    try:
        try:
            rows = connection.execute(TYPES_QUERY, [parts]).fetchall()
            return _servable_types(row[0] for row in rows)
        except Exception as exc:  # noqa: BLE001 - one damaged part only
            logger.warning(
                "resource-type scan over %d published part(s) failed (%s); "
                "retrying part by part",
                len(parts),
                exc,
            )
        readable_parts: list[str] = []
        failures = 0
        for part in parts:
            try:
                connection.execute(TYPES_QUERY, [[part]]).fetchall()
                readable_parts.append(part)
            except Exception as exc:  # noqa: BLE001 - skip this part, keep the rest
                failures += 1
                logger.warning("skipping published part %s: %s", part, exc)
        if failures == len(parts):
            logger.warning(
                "every published part (%d) failed the resource-type scan; the "
                "manifest cannot be built",
                len(parts),
            )
            raise unprocessable(UNREADABLE_PARTS_DIAGNOSTIC) from None
        rows = connection.execute(TYPES_QUERY, [readable_parts]).fetchall()
        return _servable_types(row[0] for row in rows)
    finally:
        connection.close()


def count_published_rows(parts: Iterable[str], resource_type: str) -> int:
    """Published rows of ``resource_type``, after opening every part.

    Runs before the response starts, so an unreadable part is a status code
    rather than a truncated body, and returns the count so the caller can answer
    ``404`` for a type nothing was published under without a second scan (the
    stream already answers it — one scan per request, REV-65-005).
    """
    paths = list(parts)
    if not paths:
        raise unprocessable(
            "This server has no published resources to serve",
            expression=["type"],
        )
    connection = _connect()
    try:
        row = connection.execute(TYPE_COUNT_QUERY, [paths, resource_type]).fetchone()
        return int(row[0]) if row else 0
    except Exception as exc:  # noqa: BLE001 - any scan failure is unservable
        logger.warning(
            "published parts cannot be read as parquet (%d part(s), type %s): %s",
            len(paths),
            resource_type,
            exc,
            exc_info=True,
        )
        raise unprocessable(UNREADABLE_PARTS_DIAGNOSTIC, expression=["type"]) from exc
    finally:
        connection.close()


def iter_type_ndjson(
    parts: Iterable[str],
    resource_type: str,
    *,
    batch_size: int = STREAM_BATCH_SIZE,
) -> Iterator[bytes]:
    """One NDJSON line per published resource of ``resource_type``.

    OPENED here, not on first iteration: the connection is created and the FIRST
    batch fetched before this returns, so a part that vanished between the row
    count and the first ``fetchmany`` is a typed 422 from the route instead of a
    ``200`` whose body turns out empty (REV-005). Only one batch is held; the
    rest is still pulled lazily, so a large part never materialises in memory.
    The connection is closed when the stream ends or the client goes away.
    """
    paths = list(parts)
    connection = _connect()
    try:
        reader = connection.execute(STREAM_QUERY, [paths, resource_type])
        # The scan RUNS here — read_parquet opens every part's footer at
        # execution — so an unreadable part raises out of the ROUTE, before any
        # byte of the body exists.
        first_batch = reader.fetchmany(batch_size)
    except Exception as exc:  # noqa: BLE001 - any scan failure is unservable
        connection.close()
        logger.warning(
            "published parts cannot be streamed (%d part(s), type %s): %s",
            len(paths),
            resource_type,
            exc,
            exc_info=True,
        )
        raise unprocessable(UNREADABLE_PARTS_DIAGNOSTIC, expression=["type"]) from exc
    return _iter_fetched(connection, reader, first_batch, batch_size)


def _iter_fetched(
    connection: Any, reader: Any, first_batch: list, batch_size: int
) -> Iterator[bytes]:
    """The rest of the feed: the batch already fetched, then ``fetchmany``."""
    try:
        rows = first_batch
        while rows:
            for (resource,) in rows:
                yield ndjson_line(resource)
            rows = reader.fetchmany(batch_size)
    finally:
        connection.close()


def ndjson_line(resource: Any) -> bytes:
    """One resource as exactly one NDJSON line.

    Never raises on its own input: a line that failed here would fail *inside*
    the streaming response, i.e. after the status line, which is the silent
    truncation this module exists to prevent (REV-65-008). A multi-line value
    is compacted when it is JSON; a multi-line value that is **not** JSON (a part
    written by something else) is flattened to one line and logged, because the
    alternative is a ``200`` that stops halfway.
    """
    if isinstance(resource, str):
        text = resource
    else:  # a JSON column, or a part written by someone else
        text = json.dumps(resource, ensure_ascii=False, separators=(",", ":"))
    if "\n" in text or "\r" in text:
        # Pretty-printed JSON: NDJSON needs the object on a single line.
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
        except ValueError:
            logger.warning(
                "a published resource value spans several lines and is not JSON; "
                "flattening it to one NDJSON line"
            )
            text = " ".join(text.splitlines())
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
    "UNREADABLE_PARTS_DIAGNOSTIC",
    "build_manifest",
    "collect_parts",
    "count_published_rows",
    "dataset_files",
    "definition_files",
    "iter_type_ndjson",
    "ndjson_line",
    "part_paths",
    "published_resource_types",
    "type_file_path",
    "type_file_url",
    "utc_timestamp",
]
