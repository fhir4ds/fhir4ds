"""The ``$bulk-publish`` feed: a Bulk-Data-shaped manifest, and its parts as NDJSON.

There are **two manifest variants, and they differ on purpose**:

* the **dataset** manifest — ``$bulk-publish`` and
  ``publishers/<publisher>/$bulk-publish``, both written by a flush — points
  every ``output[].url`` at the Hub
  (``https://huggingface.co/datasets/<repo>/resolve/main/<path>``). Its whole
  purpose is to be consumed **without this server running**: the document sits
  in the dataset next to the parts it names.
* the **live** manifest — ``GET /$bulk-publish`` — points every
  ``output[].url`` at **this server**: ``{base_url}/$bulk-publish-output/<path>``.
  That route (:mod:`fhir4ds.serve.writes`) streams the part as **NDJSON**.

Why the live variant exists. Two properties of the Hub-backed variant make it
unusable as a live feed: a ``resolve`` URL needs the dataset to be **public**
(ours is private, so every URL answers ``401`` to a client with no token), and
a part is **parquet**, which a FHIR Bulk Data client cannot read. The live
variant needs neither: the parts are already in the publish store's local
snapshot (``fixtures``/``snapshot_download`` alike), so the server can stream
them itself, publicly, as one JSON resource per line. The dataset variant keeps
the Hub URLs because a file in a dataset cannot name a server that may not be
running.

Layout written by every flush (append-only for parts, rewritten for manifests):

    README.md
    $bulk-publish
    publishers/<publisher>/$bulk-publish
    resources/dt=YYYY-MM-DD/part-<seq>.parquet

Decisions recorded in ``docs/design/serve-writes.md``: parts are grouped by
ingestion date (the brief's layout), so an ``output`` entry is one published
**part** with ``type: "resources"`` rather than one per FHIR resource type —
grouping per type would require a second, duplicated copy of the data. One
output entry is therefore exactly one part, and a part is an append-only log
slice: it carries the versions that flush published (old versions included),
never a deduplicated snapshot. Tombstones are not served — a Bulk Data client
has no representation for a deleted resource — so the NDJSON route skips
``_deleted`` rows.
"""

from __future__ import annotations

import base64
import binascii
import json
import string
import time
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import bad_request, not_found, unprocessable

#: Characters a part token may contain (unpadded base64url).
_TOKEN_ALPHABET = frozenset(string.ascii_letters + string.digits + "-_")

#: Path of the aggregator manifest inside the dataset.
MANIFEST_PATH = "$bulk-publish"

#: Manifest path for one publisher.
PUBLISHER_MANIFEST_TEMPLATE = "publishers/{publisher}/$bulk-publish"

#: Resource type label used for a part-level output entry.
PART_OUTPUT_TYPE = "resources"

#: Path prefix of the live part route; a dataset-relative part path is appended.
OUTPUT_ROUTE_PREFIX = "/$bulk-publish-output"

#: The only dataset directory served by that route.
PARTS_DIRECTORY = "resources"

#: The only file kind served by that route.
PART_SUFFIX = ".parquet"

#: Rows fetched per batch when streaming a part.
STREAM_BATCH_SIZE = 500

#: Default publisher identity.
DEFAULT_PUBLISHER = "fhir4ds-serve"

#: Dataset repository this surface publishes to (only this one).
DATASET_REPOSITORY = "fhir4ds/bulk-publish-demo-data"

README = """# fhir4ds bulk-publish demo

Synthetic FHIR resources published by `fhir4ds serve`. Every row is synthetic;
there is no patient data here.

* `resources/dt=YYYY-MM-DD/part-<seq>.parquet` — append-only parts. Columns:
  `id`, `resourceType`, `resource` (FHIR JSON as text), `patient_ref`, `_seq`
  (the writer's monotonic version id), `_deleted`, `_ingested_at`.
  A resource's current version is the highest `_seq` per
  (`resourceType`, `id`); a row with `_deleted = true` is a tombstone.
* `$bulk-publish` — aggregate manifest (Bulk Data shaped).
* `publishers/<publisher>/$bulk-publish` — the same feed for one publisher.
* `meta/state.json` — `{ "seq": <int>, "revision": "<sha>" }`.
* `viewdefinitions/*.json`, `sqlqueries/*.json` — the definitions the publisher
  served when the flush ran.

Query the whole dataset without this server:

```sql
SELECT * FROM read_parquet('hf://datasets/fhir4ds/bulk-publish-demo-data/resources/**/*.parquet');
```

When the server is running, its live manifest (`GET /$bulk-publish`) points
every `output[].url` at `GET /$bulk-publish-output/<path>` instead, which streams
that same part as NDJSON (one resource per line, no token needed). The manifest
file in this dataset keeps the Hugging Face URLs on purpose: this copy has to
work with the server down.
"""


def utc_timestamp() -> str:
    """Current UTC time as a FHIR ``instant`` (second precision)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def plan_part_path(seq: int, day: str | None = None) -> str:
    """Relative path of the part a commit of ``seq`` writes."""
    partition = day or time.strftime("%Y-%m-%d", time.gmtime())
    return f"resources/dt={partition}/part-{seq:08d}.parquet"


def collect_parts(root: Path) -> list[str]:
    """Every published part under ``root``, sorted (stable manifest order)."""
    resources = root / "resources"
    if not resources.exists():
        return []
    return sorted(
        str(path.relative_to(root)).replace("\\", "/")
        for path in resources.rglob("part-*.parquet")
    )


# ---------------------------------------------------------------------------
# Serving a part as NDJSON (the live manifest's output URLs land here)
# ---------------------------------------------------------------------------


def resolve_part(root: Path | str, requested: str) -> Path:
    """Resolve one requested part under the snapshot ``root``.

    Only ``resources/**/*.parquet`` is servable. That is exactly what the
    manifest advertises, and it keeps the rest of the dataset tree unreachable
    — ``meta/keys.json`` holds the write-key snapshot, so a route that served
    "any file under the tree" would publish it.

    Absolute paths, ``..`` segments, NUL bytes and Windows separators are
    refused with a typed 400 **before** any filesystem access, and the resolved
    path is re-checked for containment afterwards (a symlink pointing out of
    the tree is a 400 too, not a read). A well-formed path naming a file that
    is not there is a typed 404.
    """
    text = (requested or "").strip()
    if not text:
        raise bad_request(
            "A published part path is required: "
            f"{OUTPUT_ROUTE_PREFIX}/<relative path>",
            expression=["path"],
        )
    if "\x00" in text:
        raise bad_request("A part path cannot contain a NUL byte", expression=["path"])

    normalized = text.replace("\\", "/")
    candidate = PurePosixPath(normalized)
    segments = candidate.parts
    if not segments:
        raise bad_request(
            f"{text!r} is not a dataset-relative part path", expression=["path"]
        )
    if candidate.is_absolute() or normalized.startswith("//") or ":" in segments[0]:
        raise bad_request(
            f"{text!r} is not a dataset-relative part path", expression=["path"]
        )
    if any(segment in ("..", ".") for segment in segments):
        raise bad_request(
            f"{text!r} may not traverse out of the dataset tree", expression=["path"]
        )
    if segments[0] != PARTS_DIRECTORY:
        raise bad_request(
            f"Only {PARTS_DIRECTORY}/**/*{PART_SUFFIX} parts are served; "
            f"{text!r} is not one",
            expression=["path"],
        )
    if candidate.suffix != PART_SUFFIX:
        raise bad_request(
            f"Only {PART_SUFFIX} parts are served; {text!r} is not one",
            expression=["path"],
        )

    base = Path(root).resolve()
    target = (base / normalized).resolve()
    if not target.is_relative_to(base):  # pragma: no cover - symlink escape
        raise bad_request(
            f"{text!r} resolves outside the dataset tree", expression=["path"]
        )
    if not target.is_file():
        raise not_found(f"No published part at {text!r}", expression=["path"])
    return target


def probe_part(part: Path | str) -> None:
    """Raise a typed error when ``part`` is not readable parquet.

    A stream that fails halfway leaves the client with a truncated body and no
    error status, so the schema is checked *before* the response starts:
    DuckDB has to read a parquet file's footer to bind the query at all, so a
    ``LIMIT 0`` bind is what tells a part from a file that merely ends in
    ``.parquet``.
    """
    import duckdb

    connection = duckdb.connect()
    try:
        connection.execute(
            "SELECT resource FROM read_parquet(?) WHERE coalesce(_deleted, false) = false LIMIT 0",
            [str(part)],
        ).fetchall()
    except Exception as exc:  # noqa: BLE001 - any bind/scan failure is "unservable"
        raise unprocessable(
            f"Published part {Path(part).name!r} is not readable parquet: {exc}",
            expression=["path"],
        ) from None
    finally:
        connection.close()


def iter_part_ndjson(
    part: Path | str, *, batch_size: int = STREAM_BATCH_SIZE
) -> Iterator[bytes]:
    """Yield one NDJSON line per servable row of a published part.

    Batched (``fetchmany``) so a large part never materialises in memory, and
    tombstone rows (``_deleted``) are skipped: they carry the last body of a
    deleted resource, which a Bulk Data client has no representation for.

    Runs on its own short-lived in-memory DuckDB connection: reading a parquet
    file needs no state from the shared connection, so streaming a part never
    holds the server's connection lock (unlike every query route).
    """
    import duckdb

    connection = duckdb.connect()
    try:
        reader = connection.execute(
            "SELECT resource FROM read_parquet(?) "
            "WHERE coalesce(_deleted, false) = false AND resource IS NOT NULL",
            [str(part)],
        )
        while True:
            rows = reader.fetchmany(batch_size)
            if not rows:
                return
            for (resource,) in rows:
                yield _ndjson_line(resource)
    finally:
        connection.close()


def _ndjson_line(resource: Any) -> bytes:
    """One resource as exactly one NDJSON line."""
    if isinstance(resource, str):
        text = resource
    else:  # a JSON column, or a part written by someone else
        text = json.dumps(resource, ensure_ascii=False, separators=(",", ":"))
    if "\n" in text or "\r" in text:
        # Pretty-printed JSON: NDJSON needs the object on a single line.
        text = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    return (text.strip() + "\n").encode("utf-8")


def resolve_url(repository: str | None, relative_path: str, root: Path | None = None) -> str:
    """Public URL for a dataset file.

    With a repository (the Hub-backed store) this is the standard
    ``/datasets/<repo>/resolve/main/<path>`` URL, which needs no auth for a
    public dataset. Without one (``LocalDirStore``) it is a ``file://`` URL, so
    a local run is still inspectable.

    This is the **dataset** manifest's URL form. The live manifest uses
    :func:`output_url` instead — see the module docstring.
    """
    if repository:
        return f"https://huggingface.co/datasets/{repository}/resolve/main/{relative_path}"
    base = (root or Path(".")).resolve()
    return (base / relative_path).as_uri()


def output_token(relative_path: str) -> str:
    """Opaque URL token for one part.

    Bulk Data does not constrain the shape of ``output[].url``: the server
    chooses it and the client just fetches it. Echoing the storage layout
    (``resources/dt=…/part-…parquet``) into a URL that returns NDJSON both
    advertises an internal path and names the wrong format, so the token is an
    unpadded base64url encoding of that path — stable across flushes, opaque to
    the client, and never longer than the path it replaces.
    """
    raw = relative_path.encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def part_path_from_token(token: str) -> str:
    """Inverse of :func:`output_token`; a malformed token is a typed 400."""
    candidate = (token or "").strip()
    if not candidate or any(ch not in _TOKEN_ALPHABET for ch in candidate):
        raise bad_request(
            "A published part token is required: "
            f"{OUTPUT_ROUTE_PREFIX}/<token>.ndjson",
            expression=["token"],
        )
    padded = candidate + "=" * (-len(candidate) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise bad_request(
            "A published part token is not decodable", expression=["token"]
        ) from exc


def output_url(base_url: str, relative_path: str) -> str:
    """Live URL for one part: an opaque token naming its NDJSON stream."""
    return (
        f"{base_url.rstrip('/')}{OUTPUT_ROUTE_PREFIX}/"
        f"{output_token(relative_path)}.ndjson"
    )


def build_manifest(
    *,
    repository: str | None,
    root: Path,
    request_url: str,
    parts: Iterable[str] | None = None,
    transaction_time: str | None = None,
    output_base_url: str | None = None,
) -> dict[str, Any]:
    """Bulk-Data-shaped manifest over ``parts`` (default: everything on disk).

    ``output_base_url`` selects the variant. Passing it (``GET /$bulk-publish``)
    advertises this server's ``$bulk-publish-output`` NDJSON route; omitting it
    (the manifest a flush commits into the dataset) advertises the Hub
    ``resolve`` URL for the same path. Both keep the Bulk Data shape: one
    ``{"type": "resources", "url": ...}`` entry per part.
    """
    paths = list(parts if parts is not None else collect_parts(root))

    def url_for(relative_path: str) -> str:
        if output_base_url:
            return output_url(output_base_url, relative_path)
        return resolve_url(repository, relative_path, root)

    return {
        "transactionTime": transaction_time or utc_timestamp(),
        "request": {"method": "GET", "url": request_url},
        # Bulk Data requires this field; both variants are served without a key.
        "requiresAccessToken": False,
        "output": [
            {"type": PART_OUTPUT_TYPE, "url": url_for(path)} for path in paths
        ],
    }


def dataset_files(
    *,
    repository: str | None,
    root: Path,
    publisher: str,
    request_url: str,
    pending_part: str | None = None,
    definitions: dict[str, str] | None = None,
) -> dict[str, str]:
    """Files to stage for the next commit: manifests, README, definitions.

    ``pending_part`` is the part the very same commit is about to write, so the
    manifest can reference it without a second commit.
    """
    parts = collect_parts(root)
    if pending_part and pending_part not in parts:
        parts.append(pending_part)
    parts.sort()

    aggregate = build_manifest(
        repository=repository,
        root=root,
        request_url=request_url,
        parts=parts,
    )
    files = {
        MANIFEST_PATH: json.dumps(aggregate, ensure_ascii=False, indent=2) + "\n",
        PUBLISHER_MANIFEST_TEMPLATE.format(publisher=publisher): (
            json.dumps(aggregate, ensure_ascii=False, indent=2) + "\n"
        ),
        "README.md": README,
    }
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
    "DEFAULT_PUBLISHER",
    "DATASET_REPOSITORY",
    "MANIFEST_PATH",
    "OUTPUT_ROUTE_PREFIX",
    "PARTS_DIRECTORY",
    "PART_OUTPUT_TYPE",
    "PART_SUFFIX",
    "README",
    "STREAM_BATCH_SIZE",
    "build_manifest",
    "collect_parts",
    "dataset_files",
    "definition_files",
    "iter_part_ndjson",
    "output_token",
    "part_path_from_token",
    "output_url",
    "plan_part_path",
    "probe_part",
    "resolve_part",
    "resolve_url",
    "utc_timestamp",
]
