"""The ``$bulk-publish`` feed: a SMART Scheduling Links manifest, and its parts as NDJSON.

The manifest here follows **HL7 SMART Scheduling Links 1.0.0** — the spec that
owns the ``$bulk-publish`` convention — and not the FHIR Bulk Data ``$export``
manifest. The two differ in ways that matter:

* ``output[].type`` is a **resource type** (``PractitionerRole``, ``Location``,
  ``Schedule``, ``Slot``) and the URL beside it serves *only* that type
  (specification.html, "Manifest File"; clients "SHOULD ignore any output items
  with types other than PractitionerRole, Location, Schedule, or Slot",
  §sched-11).
* the manifest is ``transactionTime``, ``request`` (a URL **string**),
  ``output[]`` and ``error[]``. There is no ``requiresAccessToken``: that is
  Bulk Data's field, and this feed is public by design (§sched-9).

There are **two manifest variants, and they differ on purpose**:

* the **dataset** manifest — ``$bulk-publish`` and
  ``publishers/<publisher>/$bulk-publish``, both written by a flush — points
  every ``output[].url`` at the Hub
  (``https://huggingface.co/datasets/<repo>/resolve/main/<path>``). Its whole
  purpose is to be consumed **without this server running**: the document sits
  in the dataset next to the parts it names. Those URLs are parquet, so that
  copy is an *index* of the parts, not a fetchable SMART feed (see
  ``serve_bulk_publish_conformance.md``, residual 1).
* the **live** manifest — ``GET /$bulk-publish`` — points every
  ``output[].url`` at **this server**: ``{base_url}/$bulk-publish-output/<token>``.
  That route (:mod:`fhir4ds.serve.writes`) streams the (type, part) slice as
  **NDJSON**, with no key and no Hub token.

Why the live variant exists. Two properties of the Hub-backed variant make it
unusable as a live feed: a ``resolve`` URL needs the dataset to be **public**
(ours is private, so every URL answers ``401`` to a client with no token), and
a part is **parquet**, which a SMART client cannot read. The live variant needs
neither: the parts are already in the publish store's local snapshot
(``fixtures``/``snapshot_download`` alike), so the server streams them itself,
publicly, as one JSON resource per line.

Layout written by every flush (append-only for parts, rewritten for manifests):

    README.md
    $bulk-publish
    publishers/<publisher>/$bulk-publish
    resources/dt=YYYY-MM-DD/part-<seq>.parquet

One published **part** holds whatever types that flush carried, so the manifest
carries one entry per **(resource type, part)** pair: a two-type part becomes
two entries with two URLs, each serving only its own type's rows. The spec
allows exactly that — "a server MAY split one type across files" — and the
grouping key stays ingestion date (the brief's layout), so no second copy of
the data is needed. A part is an append-only log slice: it carries the versions
that flush published (old versions included), never a deduplicated snapshot.
Tombstones are not served — a SMART client has no representation for a deleted
resource — so the NDJSON route skips ``_deleted`` rows.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import string
import time
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import bad_request, not_found, unprocessable

logger = logging.getLogger(__name__)

#: Characters a part token may contain (unpadded base64url).
_TOKEN_ALPHABET = frozenset(string.ascii_letters + string.digits + "-_")

#: What a token may name as a resource type: a FHIR resource name. Anything
#: else (a path, ``..``, a NUL byte, a lower-case word) is a typed 400, so the
#: route can never be steered at a file — a client picks a type, never a path.
_RESOURCE_TYPE_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,63}$")

#: Separates the two halves of a decoded token. A resource type cannot contain
#: ``:``, so the split is unambiguous and the path half may contain slashes.
_TOKEN_SEPARATOR = ":"

#: Path of the aggregator manifest inside the dataset.
MANIFEST_PATH = "$bulk-publish"

#: Manifest path for one publisher.
PUBLISHER_MANIFEST_TEMPLATE = "publishers/{publisher}/$bulk-publish"

#: ``Cache-Control: max-age=`` on the live manifest, in seconds (§sched-5).
#: Clients "SHOULD NOT request a manifest ... more than once per minute"
#: (§sched-6), so the hint is that minute and no less.
MANIFEST_MAX_AGE_SECONDS = 60

#: Path prefix of the live part route; a token naming (type, part) is appended.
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
* `$bulk-publish` — the SMART Scheduling Links manifest (one `output` entry
  per resource type and part). This copy is an index of the parquet parts
  above, so its URLs are parquet, not NDJSON.
* `publishers/<publisher>/$bulk-publish` — the same feed for one publisher.
* `meta/state.json` — `{ "seq": <int>, "revision": "<sha>" }`.
* `viewdefinitions/*.json`, `sqlqueries/*.json` — the definitions the publisher
  served when the flush ran.

Query the whole dataset without this server:

```sql
SELECT * FROM read_parquet('hf://datasets/fhir4ds/bulk-publish-demo-data/resources/**/*.parquet');
```

When the server is running, its live manifest (`GET /$bulk-publish`, a SMART
Scheduling Links manifest) points every `output[].url` at
`GET /$bulk-publish-output/<opaque token>`, which streams one resource type of
one part as NDJSON (one resource per line, no key needed). The manifest file in
this dataset keeps the Hugging Face URLs on purpose: this copy has to work with
the server down.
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


def resource_types_of(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """Sorted distinct resource types a flush's rows carry."""
    return sorted({str(row["resourceType"]) for row in rows if row.get("resourceType")})


def part_resource_types(
    root: Path, parts: Iterable[str] | None = None
) -> list[tuple[str, str]]:
    """Every ``(part, resource type)`` pair the manifest can name, sorted.

    A manifest entry is a *type's slice of one part*, so the manifest has to
    know what each part actually carries. One ``DISTINCT resourceType`` scan per
    part gives that; the column is small and DuckDB reads only it, and it is the
    price of a type-scoped URL without a second copy of the data
    (specification.html: "a server MAY split one type across files").

    A part that cannot be read is **skipped with a warning** rather than sinking
    the whole feed: this manifest is a best-effort index, and advertising a URL
    that can only answer 422 helps nobody. The route still refuses such a part
    with a typed 422 if a client asks for it directly.
    """
    paths = list(parts if parts is not None else collect_parts(root))
    if not paths:
        return []

    import duckdb

    base = Path(root)
    pairs: list[tuple[str, str]] = []
    connection = duckdb.connect()
    try:
        for relative_path in paths:
            try:
                rows = connection.execute(
                    "SELECT DISTINCT resourceType FROM read_parquet(?) "
                    "WHERE coalesce(_deleted, false) = false "
                    "AND resource IS NOT NULL",
                    [str((base / relative_path).resolve())],
                ).fetchall()
            except Exception as exc:  # noqa: BLE001 - one unreadable part only
                logger.warning(
                    "skipping published part %s in the manifest: %s",
                    relative_path,
                    exc,
                )
                continue
            pairs.extend((relative_path, str(row[0])) for row in rows if row[0])
    finally:
        connection.close()
    return sorted(pairs, key=lambda pair: (pair[0], pair[1]))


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


def probe_part(part: Path | str, resource_type: str) -> None:
    """Raise a typed error when ``part`` cannot answer this type's stream.

    A stream that fails halfway leaves the client with a truncated body and no
    error status, so the schema is checked *before* the response starts:
    DuckDB has to read a parquet file's footer to bind the query at all, so a
    ``LIMIT 0`` bind is what tells a part from a file that merely ends in
    ``.parquet``. The bind carries the same type predicate the stream does, so a
    part whose columns cannot answer that query fails here too.
    """
    import duckdb

    connection = duckdb.connect()
    try:
        connection.execute(
            "SELECT resource FROM read_parquet(?) WHERE coalesce(_deleted, false) = false "
            "AND resourceType = ? LIMIT 0",
            [str(part), resource_type],
        ).fetchall()
    except Exception as exc:  # noqa: BLE001 - any bind/scan failure is "unservable"
        raise unprocessable(
            f"Published part {Path(part).name!r} is not readable parquet: {exc}",
            expression=["path"],
        ) from None
    finally:
        connection.close()


def iter_part_ndjson(
    part: Path | str, resource_type: str, *, batch_size: int = STREAM_BATCH_SIZE
) -> Iterator[bytes]:
    """Yield one NDJSON line per servable row of one type in a published part.

    Only rows of ``resource_type`` are streamed: an ``output`` entry names a
    single type, so its file carries that type and nothing else (§sched-11 is
    only meaningful if the file is single-typed). Batched (``fetchmany``) so a
    large part never materialises in memory, and tombstone rows (``_deleted``)
    are skipped: they carry the last body of a deleted resource, which a SMART
    client has no representation for.

    Runs on its own short-lived in-memory DuckDB connection: reading a parquet
    file needs no state from the shared connection, so streaming a part never
    holds the server's connection lock (unlike every query route).
    """
    import duckdb

    connection = duckdb.connect()
    try:
        reader = connection.execute(
            "SELECT resource FROM read_parquet(?) "
            "WHERE coalesce(_deleted, false) = false AND resource IS NOT NULL "
            "AND resourceType = ?",
            [str(part), resource_type],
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


def output_token(resource_type: str, relative_path: str) -> str:
    """Opaque URL token for one type's slice of one part.

    Neither the spec nor Bulk Data constrains the shape of ``output[].url``: the
    server chooses it and the client just fetches it. Echoing the storage layout
    (``resources/dt=…/part-…parquet``) into a URL that returns NDJSON both
    advertises an internal path and names the wrong format, so the token is an
    unpadded base64url encoding of ``<resource type>:<part path>`` — stable
    across flushes, opaque to the client, and short.

    The *type* half is what makes the URL single-typed; the path half is only
    how the server finds its own bytes, and stays under :func:`resolve_part`'s
    guard.
    """
    raw = f"{resource_type}{_TOKEN_SEPARATOR}{relative_path}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_output_token(token: str) -> tuple[str, str]:
    """Inverse of :func:`output_token`; anything malformed is a typed 400.

    The first half has to be a resource type: a payload naming a path, a
    traversal, a NUL byte or a lower-case word is refused **before** any
    filesystem access, so the only thing a client controls is which type of
    which part it asks for. The path half then passes :func:`resolve_part`.
    """
    candidate = (token or "").strip()
    if not candidate or any(ch not in _TOKEN_ALPHABET for ch in candidate):
        raise bad_request(
            "A published output token is required: "
            f"{OUTPUT_ROUTE_PREFIX}/<token>.ndjson",
            expression=["token"],
        )
    padded = candidate + "=" * (-len(candidate) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise bad_request(
            "A published output token is not decodable", expression=["token"]
        ) from exc
    resource_type, separator, relative_path = decoded.partition(_TOKEN_SEPARATOR)
    if not separator or not relative_path:
        raise bad_request(
            "A published output token must name a resource type and a part",
            expression=["token"],
        )
    if not _RESOURCE_TYPE_RE.match(resource_type):
        raise bad_request(
            f"{resource_type!r} is not a resource type", expression=["token"]
        )
    return resource_type, relative_path


def output_url(base_url: str, resource_type: str, relative_path: str) -> str:
    """Live URL for one type's slice of one part: an opaque token."""
    return (
        f"{base_url.rstrip('/')}{OUTPUT_ROUTE_PREFIX}/"
        f"{output_token(resource_type, relative_path)}.ndjson"
    )


def build_manifest(
    *,
    repository: str | None,
    root: Path,
    request_url: str,
    parts: Iterable[str] | None = None,
    pairs: Iterable[tuple[str, str]] | None = None,
    transaction_time: str | None = None,
    output_base_url: str | None = None,
) -> dict[str, Any]:
    """SMART Scheduling Links manifest over ``parts`` (default: all on disk).

    The document is exactly ``transactionTime``, ``request``, ``output[]`` and
    ``error[]`` (specification.html, "Manifest File"):

    * ``transactionTime`` — an instant, to the second, with a zone (§sched-1);
    * ``request`` — **a string**: "the full URL of the manifest";
    * ``output[]`` — one ``{"type", "url"}`` per (resource type, part), so
      ``type`` is a resource type and each URL serves only that type (§sched-11);
    * ``error[]`` — empty: this publisher has no per-output errors to report.

    ``output_base_url`` selects the variant. Passing it (``GET /$bulk-publish``)
    advertises this server's ``$bulk-publish-output`` NDJSON route; omitting it
    (the manifest a flush commits into the dataset) advertises the Hub
    ``resolve`` URL for the same path.
    """
    if pairs is None:
        pairs = part_resource_types(root, parts)

    def url_for(resource_type: str, relative_path: str) -> str:
        if output_base_url:
            return output_url(output_base_url, resource_type, relative_path)
        return resolve_url(repository, relative_path, root)

    return {
        "transactionTime": transaction_time or utc_timestamp(),
        "request": request_url,
        "output": [
            {"type": resource_type, "url": url_for(resource_type, relative_path)}
            for relative_path, resource_type in pairs
        ],
        "error": [],
    }

def dataset_files(
    *,
    repository: str | None,
    root: Path,
    publisher: str,
    request_url: str,
    pending_part: str | None = None,
    pending_types: Iterable[str] | None = None,
    definitions: dict[str, str] | None = None,
) -> dict[str, str]:
    """Files to stage for the next commit: manifests, README, definitions.

    ``pending_part`` is the part the very same commit is about to write, so the
    manifest can reference it without a second commit. That part is not on disk
    yet, so its types come from the rows being published (``pending_types``)
    rather than from a scan; without them the manifest written beside a part
    would be missing the part it was written for.
    """
    parts = collect_parts(root)
    if pending_part and pending_part not in parts:
        parts.append(pending_part)
    parts.sort()

    pairs = part_resource_types(root, [path for path in parts if path != pending_part])
    if pending_part:
        pairs.extend(
            (pending_part, str(resource_type))
            for resource_type in sorted(set(pending_types or ()))
        )

    aggregate = build_manifest(
        repository=repository,
        root=root,
        request_url=request_url,
        parts=parts,
        pairs=sorted(pairs),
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
    "MANIFEST_MAX_AGE_SECONDS",
    "MANIFEST_PATH",
    "OUTPUT_ROUTE_PREFIX",
    "PARTS_DIRECTORY",
    "PART_SUFFIX",
    "README",
    "STREAM_BATCH_SIZE",
    "build_manifest",
    "collect_parts",
    "dataset_files",
    "decode_output_token",
    "definition_files",
    "iter_part_ndjson",
    "output_token",
    "output_url",
    "part_resource_types",
    "plan_part_path",
    "probe_part",
    "resolve_part",
    "resolve_url",
    "resource_types_of",
    "utc_timestamp",
]
