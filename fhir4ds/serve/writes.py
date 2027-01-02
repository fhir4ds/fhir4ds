"""FHIR-native write surface: versioned writes, reads, history and bundles.

Every write appends one version row to the append-only log
(:mod:`fhir4ds.serve.versioning`) with a writer-assigned ``_seq``; reads go
through the latest-wins view, so a client sees its write immediately while the
row is still pending publication. ``meta.versionId`` is that ``_seq`` — the
same number the dataset's ``_seq`` column carries, which is what makes
``_history``, ``If-Match`` and the published parquet agree.

Status codes are the FHIR REST ones (``201``/``200``/``204``/``410``/``412``/
``415``) because clients depend on them. Buffering is visible, but out of band:
``X-Pending-Commits`` on every write, ``pending`` in ``/health``, ``committed``
from ``POST /admin/flush``. (The brief's ``202 {accepted, pending}`` for writes
would contradict its own FHIR surface table; see the design doc's decisions.)
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from email.utils import format_datetime
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response, StreamingResponse

from . import bulk_publish, search, versioning
from .config import context_for
from .errors import Issue, ServeError, bad_request, not_found, unprocessable, unsupported
from .parameters import JSON_CONTENT_TYPES, decode_json_body, parsed_json_body
from .resources import (
    paging_links,
    require_object_meta,
    search_controls,
    searchset_bundle,
)

FHIR_JSON = "application/fhir+json"

#: FHIR ``id`` lexical space, same rule the definition registry enforces.
ID_PATTERN = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")

#: Header reporting how many rows are still waiting for a Hub commit.
PENDING_HEADER = "X-Pending-Commits"

#: Types owned by the definition registry (phase 1/2). Generic resource writes
#: would bypass the registry's canonical/url handling, so they are refused with
#: a pointer at the routes that do own them.
REGISTRY_OWNED_TYPES: tuple[str, ...] = ("Library", "ViewDefinition")

#: Write result statuses as FHIR spells them in a bundle response.
STATUS_CREATED = "201 Created"
STATUS_OK = "200 OK"
STATUS_DELETED = "204 No Content"


def etag_for(seq: int) -> str:
    """Weak ETag carrying the version id (``W/"3"``)."""
    return f'W/"{seq}"'


def is_version_id(text: str) -> bool:
    """``str.isdigit()`` is true for ``'²'`` and ``'２'``; ``int()`` then raises or
    re-reads them as other digits. A version id is ASCII ``[0-9]+``."""
    return isinstance(text, str) and text.isascii() and text.isdigit()


def parse_if_match(value: str | None) -> int | None:
    """Parse ``If-Match`` into a version id.

    ``*`` means "any existing version" and is reported as ``0``. A malformed
    value raises the FHIR ``412`` (a precondition the client asserted cannot be
    evaluated is not satisfiable either).
    """
    if value is None:
        return None
    candidate = value.strip()
    if candidate == "*":
        return 0
    if candidate.startswith("W/"):
        candidate = candidate[2:]
    candidate = candidate.strip('"')
    if not is_version_id(candidate):
        raise precondition_failed(f"If-Match {value!r} is not a version id")
    return int(candidate)


def precondition_failed(message: str) -> ServeError:
    """412 — the resource does not match the asserted version."""
    return ServeError(412, [Issue(code="conflict", diagnostics=message)])


@dataclass
class WriteResult:
    """One applied write."""

    resource: dict
    seq: int
    created: bool
    deleted: bool = False
    publish_row: dict = field(default_factory=dict)

    @property
    def status(self) -> str:
        if self.deleted:
            return STATUS_DELETED
        return STATUS_CREATED if self.created else STATUS_OK


class ResourceWriter:
    """Assigns versions, persists them, and reads them back.

    All methods require the caller to hold the connection lock
    (``ServeContext.run_locked``).
    """

    def __init__(self, connection: Any, *, seq: int) -> None:
        self._connection = connection
        self._seq = max(0, int(seq))

    @property
    def seq(self) -> int:
        """Last assigned sequence (the next write takes ``seq + 1``)."""
        return self._seq

    def advance_to(self, seq: int) -> None:
        """Raise the writer's sequence floor (never lower it).

        QA-D13H-003: a boot after a mid-flush crash can restore published
        rows whose ``_seq`` is AHEAD of ``meta/state.json`` (the crash
        happened between writing the part and writing the state). The writer
        was constructed from the stale state, so without this floor the next
        write would reissue a colliding ``_seq`` — and the following boot's
        ``NOT EXISTS`` rehydration dedup would silently drop that write.
        """
        self._seq = max(self._seq, int(seq))

    # -- writes ----------------------------------------------------------

    def create(self, resource_type: str, resource: dict) -> WriteResult:
        """Create (or reject a duplicate) with a server-assigned id when absent."""
        _require_type(resource, resource_type)
        resource = dict(resource)
        resource_id = resource.get("id")
        if resource_id is None:
            resource_id = uuid.uuid4().hex
            resource["id"] = resource_id
        validate_id(resource_id)

        existing = versioning.latest_row(self._connection, resource_type, resource_id)
        if existing is not None and not existing["deleted"]:
            raise bad_request(
                f"{resource_type} with id {resource_id!r} already exists; use PUT to "
                "create a new version",
                expression=["id"],
                code="duplicate",
            )
        return self._append(resource_type, resource_id, resource, created=True)

    def update(
        self,
        resource_type: str,
        resource_id: str,
        resource: dict,
        *,
        if_match: int | None = None,
    ) -> WriteResult:
        """Create-or-update one resource, honouring ``If-Match``."""
        _require_type(resource, resource_type)
        validate_id(resource_id)
        body_id = resource.get("id")
        if body_id is not None and body_id != resource_id:
            raise bad_request(
                f"Resource id {body_id!r} does not match the path id {resource_id!r}",
                expression=["id"],
                code="value",
            )
        resource = dict(resource)
        resource["id"] = resource_id

        latest = versioning.latest_row(self._connection, resource_type, resource_id)
        if if_match is not None:
            if latest is None:
                raise precondition_failed(
                    f"If-Match asserted a version for {resource_type}/{resource_id}, "
                    "which does not exist"
                )
            if if_match != 0 and latest["seq"] != if_match:
                raise precondition_failed(
                    f"If-Match W/\"{if_match}\" does not match the current version "
                    f"W/\"{latest['seq']}\" of {resource_type}/{resource_id}"
                )
        created = latest is None or latest["deleted"]
        return self._append(resource_type, resource_id, resource, created=created)

    def delete(
        self, resource_type: str, resource_id: str, *, idempotent: bool = False
    ) -> WriteResult | None:
        """Tombstone a resource: gone from reads, still in ``_history``.

        With ``idempotent`` a resource that is already deleted is ``None``:
        FHIR R4 http.html §3.1.0.6.1 says deleting it "has no effect" (the
        interaction answers 204). A resource that never existed is still 404.
        """
        validate_id(resource_id)
        latest = versioning.latest_row(self._connection, resource_type, resource_id)
        if latest is None:
            raise not_found(f"{resource_type} with id {resource_id!r} not found")
        if latest["deleted"]:
            if idempotent:
                return None
            raise not_found(f"{resource_type} with id {resource_id!r} not found")
        resource = dict(latest["resource"])
        return self._append(resource_type, resource_id, resource, created=False, deleted=True)

    def _append(
        self,
        resource_type: str,
        resource_id: str,
        resource: dict,
        *,
        created: bool,
        deleted: bool = False,
    ) -> WriteResult:
        self._seq += 1
        seq = self._seq
        stored = _with_meta(resource, seq)
        versioning.insert_version(
            self._connection, resource=stored, seq=seq, deleted=deleted
        )
        return WriteResult(
            resource=stored,
            seq=seq,
            created=created,
            deleted=deleted,
            publish_row={
                "id": resource_id,
                "resourceType": resource_type,
                "resource": json.dumps(stored, ensure_ascii=False, separators=(",", ":")),
                "patient_ref": versioning.extract_patient_ref(stored),
                "_seq": seq,
                "_deleted": deleted,
                "_ingested_at": bulk_publish.utc_timestamp(),
            },
        )

    # -- reads -----------------------------------------------------------

    def read(self, resource_type: str, resource_id: str) -> dict:
        """Current version, or the FHIR error the state deserves."""
        validate_id(resource_id)
        latest = versioning.latest_row(self._connection, resource_type, resource_id)
        if latest is None:
            raise not_found(f"{resource_type} with id {resource_id!r} not found")
        if latest["deleted"]:
            raise ServeError(
                410,
                [
                    Issue(
                        code="deleted",
                        diagnostics=(
                            f"{resource_type} with id {resource_id!r} was deleted "
                            f"(last version W/\"{latest['seq']}\")"
                        ),
                    )
                ],
            )
        return latest["resource"]

    def current_seq(self, resource_type: str, resource_id: str) -> int:
        latest = versioning.latest_row(self._connection, resource_type, resource_id)
        if latest is None:
            raise not_found(f"{resource_type} with id {resource_id!r} not found")
        return int(latest["seq"])

    def history(self, resource_type: str, resource_id: str) -> list[dict]:
        validate_id(resource_id)
        rows = versioning.history_rows(self._connection, resource_type, resource_id)
        if not rows:
            raise not_found(f"{resource_type} with id {resource_id!r} not found")
        return rows

    def read_version(self, resource_type: str, resource_id: str, seq: int) -> dict:
        validate_id(resource_id)
        row = versioning.version_row(self._connection, resource_type, resource_id, seq)
        if row is None:
            raise not_found(
                f"{resource_type}/{resource_id} has no version W/\"{seq}\""
            )
        if row["deleted"]:
            # FHIR R4 §3.1.0.3 (vread): "If the version referred to is actually
            # one where the resource was deleted, the server should return a 410
            # status code." Without this branch a DELETE version answered 200
            # carrying the PREVIOUS version's body, so a client following the
            # ETag the delete returned was told the resource is alive
            # (v0.0.29 QA-D13-002). Mirrors the current-read path above.
            raise ServeError(
                410,
                [
                    Issue(
                        code="deleted",
                        diagnostics=(
                            f"{resource_type}/{resource_id} version W/\"{seq}\" is a "
                            f"delete: the resource did not exist at that version "
                            f"(it was removed by that delete)"
                        ),
                    )
                ],
            )
        return row["resource"]

    # -- bundles ---------------------------------------------------------

    def apply_bundle(self, bundle: dict) -> list[WriteResult]:
        """Apply a ``transaction``/``batch`` bundle atomically.

        A ``transaction`` is all-or-nothing: the log writes run inside one
        DuckDB transaction and a failing entry rolls everything back, so no
        publish rows are handed to the flush loop. ``batch`` stops at the first
        failure too — partial application of a batch is defensible in FHIR, but
        mixing that with a single flush boundary is not worth the ambiguity.
        """
        bundle_type = bundle.get("type")
        if bundle_type not in ("transaction", "batch"):
            raise bad_request(
                f"Bundle.type must be 'transaction' or 'batch'; got {bundle_type!r}",
                expression=["type"],
                code="value",
            )
        entries = bundle.get("entry")
        if entries is None:
            raise bad_request("Bundle.entry is required", expression=["entry"], code="required")
        if not isinstance(entries, list):
            raise bad_request("Bundle.entry must be an array", expression=["entry"])

        results: list[WriteResult] = []
        # FHIR R4 http.html §3.1.0.11.2: "If any resource identities ...
        # overlap in steps 1-3, then the transaction SHALL fail." A batch has
        # no such rule (its entries are independent, applied in order).
        identities: set[tuple[str, str]] | None = set() if bundle_type == "transaction" else None
        self._connection.execute("BEGIN TRANSACTION")
        try:
            for index, entry in enumerate(entries):
                results.append(self._apply_entry(index, entry, identities))
        except Exception:
            self._connection.execute("ROLLBACK")
            raise
        self._connection.execute("COMMIT")
        return results

    def _apply_entry(
        self,
        index: int,
        entry: Any,
        identities: set[tuple[str, str]] | None = None,
    ) -> WriteResult:
        where = ["entry", f"entry[{index}]"]
        if not isinstance(entry, dict):
            raise bad_request("Bundle.entry entries must be objects", expression=where)
        request = entry.get("request")
        if not isinstance(request, dict):
            raise bad_request("Bundle.entry.request is required", expression=where, code="required")
        method = str(request.get("method", "")).upper()
        url = request.get("url")
        if not isinstance(url, str) or not url.strip("/"):
            raise bad_request("Bundle.entry.request.url is required", expression=where, code="required")

        segments = [segment for segment in url.strip("/").split("/") if segment]
        resource_type = segments[0]
        resource_id = segments[1] if len(segments) > 1 else None
        # QA-D13-003: registry-owned types (Library, ViewDefinition) are managed by the
        # admin-tier definition registry and must not be written through generic Bundle entries.
        reject_registry_owned(resource_type)

        if method == "POST":
            if len(segments) != 1:
                raise bad_request(
                    f"POST entries address a type ('{resource_type}'), not '{url}'",
                    expression=where,
                )
            resource = entry.get("resource")
            if not isinstance(resource, dict):
                raise bad_request("POST entries require a resource", expression=where, code="required")
            if isinstance(resource.get("id"), str):
                _claim_identity(identities, resource_type, resource["id"], where)
            return self.create(resource_type, resource)

        if method == "PUT":
            if len(segments) != 2 or resource_id is None:
                raise bad_request(
                    f"PUT entries address '{resource_type}/{{id}}', not '{url}'",
                    expression=where,
                )
            resource = entry.get("resource")
            if not isinstance(resource, dict):
                raise bad_request("PUT entries require a resource", expression=where, code="required")
            _claim_identity(identities, resource_type, resource_id, where)
            raw_if_match = request.get("ifMatch")
            if_match = None
            if raw_if_match is not None:
                if not isinstance(raw_if_match, str):
                    raise bad_request(
                        "Bundle entry request.ifMatch must be a string (an ETag "
                        f"value); got {type(raw_if_match).__name__}",
                        expression=[*where, "ifMatch"],
                        code="value",
                    )
                if_match = parse_if_match(raw_if_match)
            return self.update(
                resource_type, resource_id, resource, if_match=if_match
            )

        if method == "DELETE":
            if len(segments) != 2 or resource_id is None:
                raise bad_request(
                    f"DELETE entries address '{resource_type}/{{id}}', not '{url}'",
                    expression=where,
                )
            _claim_identity(identities, resource_type, resource_id, where)
            return self.delete(resource_type, resource_id)

        raise bad_request(
            f"Unsupported bundle method {method!r}; use POST, PUT or DELETE",
            expression=where,
            code="not-supported",
        )

    # -- import ----------------------------------------------------------

    def import_rows(self, rows: Iterable[dict]) -> list[WriteResult]:
        """Append pre-existing resources (``--resources`` preload) to the log.

        Returns the write results so the caller can publish them — a preload
        is a write like any other and belongs in the dataset, not only in the
        local log.
        """
        imported: list[WriteResult] = []
        for row in rows:
            resource = row.get("resource")
            if not isinstance(resource, dict):
                continue
            resource_type = resource.get("resourceType")
            resource_id = resource.get("id")
            if not resource_type or not resource_id:
                continue
            try:
                validate_id(str(resource_id))
            except ServeError:
                continue
            imported.append(
                self._append(
                    str(resource_type), str(resource_id), resource, created=True
                )
            )
        return imported


# -- helpers -----------------------------------------------------------------


def _claim_identity(
    identities: set[tuple[str, str]] | None,
    resource_type: str,
    resource_id: str,
    where: list[str],
) -> None:
    """Refuse a second entry for the same ``type/id`` inside one transaction."""
    if identities is None:
        return
    identity = (resource_type, resource_id)
    if identity in identities:
        raise bad_request(
            f"Bundle entry {where[1]} addresses {resource_type}/{resource_id} again: resource "
            "identities must not overlap in a transaction (FHIR R4 http.html §3.1.0.11.2)",
            expression=where,
            code="duplicate",
        )
    identities.add(identity)


#: FHIR resource type names are UpperCamel ASCII (shape check at writes).
RESOURCE_TYPE_PATTERN = re.compile(r"^[A-Z][A-Za-z0-9]{1,63}$")


def _require_type(resource: Any, resource_type: str) -> None:
    if not isinstance(resource, dict):
        raise bad_request("Request body must be a FHIR resource", code="structure")
    # Type names become part of the stored log and published dataset; reject
    # obvious garbage at the boundary instead of persisting it forever.
    if not RESOURCE_TYPE_PATTERN.match(resource_type):
        raise bad_request(
            f"{resource_type!r} is not a valid FHIR resource type name "
            "(UpperCamel ASCII letters/digits)",
            expression=["resourceType"],
        )
    # A resource type is a CLOSED set: `Resource` is defined by the FHIR
    # specification, so an unrecognized name is not a resource and must not be
    # persisted — otherwise `POST /NotAResourceType` answers 201 and poisons
    # later ViewDefinition/analytics queries and type filters. The set is
    # data-driven from the published fhir-types value set (same source the CQL
    # retrieve guard uses).
    from fhir4ds.viewdef.metadata import KNOWN_FHIR_RESOURCE_TYPES

    if resource_type not in KNOWN_FHIR_RESOURCE_TYPES:
        raise bad_request(
            f"{resource_type!r} is not a known FHIR resource type",
            expression=["resourceType"],
            code="not-supported",
        )
    body_type = resource.get("resourceType")
    if body_type != resource_type:
        raise bad_request(
            f"Request body must be a {resource_type} resource; got resourceType "
            f"{body_type!r}",
            code="structure",
        )


def validate_id(resource_id: Any) -> str:
    if not isinstance(resource_id, str) or not ID_PATTERN.match(resource_id):
        raise bad_request(
            f"Resource id {resource_id!r} is not a valid FHIR id "
            f"([A-Za-z0-9-.]{{1,64}})",
            expression=["id"],
            code="value",
        )
    return resource_id


def _with_meta(resource: dict, seq: int) -> dict:
    stored = dict(resource)
    meta = dict(stored.get("meta") or {})
    meta["versionId"] = str(seq)
    meta["lastUpdated"] = bulk_publish.utc_timestamp()
    stored["meta"] = meta
    return stored


def version_from_etag_header(request: Request) -> int | None:
    return parse_if_match(request.headers.get("if-match"))


def require_json_content_type(request: Request) -> None:
    """415 unless the request body is FHIR JSON (writes only)."""
    raw = request.headers.get("content-type") or ""
    media_type = raw.split(";", 1)[0].strip().lower()
    if media_type not in JSON_CONTENT_TYPES:
        raise ServeError(
            415,
            [
                Issue(
                    code="not-supported",
                    diagnostics=(
                        f"Unsupported content type {raw!r}; this surface accepts "
                        f"{' or '.join(JSON_CONTENT_TYPES)}"
                    ),
                )
            ],
        )


def _decode(request: Request, body: Any) -> dict:
    payload = decode_json_body(body, label="request body")
    if payload is None:
        raise bad_request("A FHIR resource body is required", code="structure")
    if not isinstance(payload, dict):
        raise bad_request(
            f"Request body must be a FHIR resource; got {type(payload).__name__}",
            code="structure",
        )
    require_object_meta(payload)
    return payload


def reject_registry_owned(resource_type: str) -> None:
    """Refuse generic writes for the types the definition registry owns."""
    if resource_type in REGISTRY_OWNED_TYPES:
        raise unsupported(
            f"{resource_type} is managed by the definition registry; use "
            f"POST /{resource_type} and GET /{resource_type}/{{id}}",
            expression=["resourceType"],
        )


def _etag_of(resource: dict) -> str:
    version = int(resource.get("meta", {}).get("versionId", 0) or 0)
    return etag_for(version)


def _conditional_query(request: Request, resource_type: str, header: str | None) -> Any:
    """A search query from an ``If-None-Exist`` header or the query string."""
    pairs = search.parse_query_string(header) if header else request.query_params
    query = search.parse_search(resource_type, pairs)
    if not query.has_filter:
        raise bad_request(
            "A conditional request needs a search filter (for example "
            "identifier=urn:mrn|A1 or _id=abc)",
            expression=["_id"],
            code="required",
        )
    return query


def _writer(request: Request) -> ResourceWriter:
    return context_for(request).writer


def _pending(request: Request) -> int:
    flusher = context_for(request).flusher
    return flusher.pending() if flusher is not None else 0


def last_modified_header(resource: dict) -> dict[str, str]:
    """``Last-Modified`` from ``meta.lastUpdated``, which every stored version
    carries (FHIR R4 http.html §3.1.0.1.3: the two are the same instant)."""
    last_updated = str(resource.get("meta", {}).get("lastUpdated", "") or "")
    try:
        moment = datetime.fromisoformat(last_updated.replace("Z", "+00:00"))
    except ValueError:
        return {}
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return {"Last-Modified": format_datetime(moment, usegmt=True)}


def _resource_response(
    result: WriteResult,
    *,
    pending: int,
    location: str | None = None,
    status_code: int | None = None,
) -> Response:
    headers = {"ETag": etag_for(result.seq), PENDING_HEADER: str(pending)}
    headers.update(last_modified_header(result.resource))
    if location:
        headers["Location"] = location
    return Response(
        content=json.dumps(result.resource, ensure_ascii=False),
        media_type=FHIR_JSON,
        status_code=status_code or (201 if result.created else 200),
        headers=headers,
    )


def _enqueue(request: Request, results: Iterable[WriteResult]) -> None:
    rows = [result.publish_row for result in results if result.publish_row]
    flusher = context_for(request).flusher
    if flusher is not None and rows:
        flusher.enqueue(rows)


# -- content negotiation -----------------------------------------------------


#: Client-acceptable media types and the content type each is answered with.
#: FHIR R4 http.html §3.1.0.1.9: a generic ``application/json`` SHOULD be
#: answered as that type; the FHIR-specific type is answered as itself.
JSON_REPRESENTATIONS: dict[str, str] = {
    "application/fhir+json": FHIR_JSON,
    "application/json": "application/json",
}
#: Shorthands accepted in ``_format`` (R4 lists ``json``/``xml`` beside the
#: full mime types).
_FORMAT_SHORTHANDS: dict[str, str] = {
    "json": "application/fhir+json",
    "xml": "application/fhir+xml",
}


def not_acceptable(message: str) -> ServeError:
    """406 — the client asked for a representation this server cannot produce."""
    return ServeError(406, [Issue(code="not-supported", diagnostics=message)])


def representation_media_type(request: Request) -> str:
    """The content type to answer a resource response with, or a 406.

    ``_format`` wins when present (R4 http.html §3.1.0.1.9); otherwise the
    ``Accept`` header is negotiated. This surface produces JSON only: a client
    that accepts no JSON representation (``application/fhir+xml``,
    ``application/pdf``, an unknown ``_format``) gets ``406 Not Acceptable``,
    "the appropriate response when the Accept header requests a format that
    the server does not support".
    """
    requested = request.query_params.get("_format")
    if requested is not None and requested.strip():
        wanted = _FORMAT_SHORTHANDS.get(requested.strip().lower(), requested.strip().lower())
        if wanted in JSON_REPRESENTATIONS:
            return JSON_REPRESENTATIONS[wanted]
        raise not_acceptable(
            f"_format {requested!r} is not supported; this server produces "
            f"{' or '.join(JSON_REPRESENTATIONS)}"
        )
    return _negotiated_media_type(request.headers.get("accept"))


def _negotiated_media_type(accept: str | None) -> str:
    """Server-driven negotiation over ``Accept`` (RFC 9110 §12): the most
    preferred JSON representation, or 406 when none is acceptable."""
    if accept is None or not accept.strip():
        return FHIR_JSON
    best: tuple[float, int, str] | None = None
    for position, item in enumerate(accept.split(",")):
        range_, _, parameters = item.strip().partition(";")
        media_range = range_.strip().lower()
        if media_range in JSON_REPRESENTATIONS:
            representation = media_range
        elif media_range in ("application/*", "*/*"):
            representation = "application/fhir+json"
        else:
            continue  # not a JSON representation: XML, PDF, HTML, malformed
        weight = 1.0
        for parameter in parameters.split(";"):
            name, _, value = parameter.strip().partition("=")
            if name.strip().lower() == "q":
                # RFC 9110 §12.4.2: qvalue = "0"["."0*3DIGIT] / "1"["."0*3"0"].
                # Anything else (nan, inf, 2, text) is not a weight; the
                # range is treated as "not acceptable" (weight 0).
                try:
                    parsed = float(value.strip())
                except ValueError:
                    parsed = -1.0
                weight = parsed if 0.0 <= parsed <= 1.0 else 0.0
        if weight <= 0:
            continue  # explicitly refused by the client
        candidate = (weight, -position, representation)
        if best is None or candidate > best:
            best = candidate
    if best is None:
        raise not_acceptable(
            f"No representation in Accept {accept!r} is supported; this server produces "
            f"{' or '.join(JSON_REPRESENTATIONS)}"
        )
    return JSON_REPRESENTATIONS[best[2]]


# -- routes ------------------------------------------------------------------

router = APIRouter(tags=["resources"])


@router.head(
    f"{bulk_publish.FILE_ROUTE_PREFIX}/{{resource_type}}{bulk_publish.FILE_SUFFIX}",
    summary="Headers of one bulk publish feed file",
)
def head_bulk_publish_type_file(resource_type: str, request: Request) -> Response:
    """HEAD is GET without a body (FHIR R4 http.html §3.1.0.15, RFC 9110 §9.3.2).

    Registered for the file route explicitly: FastAPI does not derive HEAD
    from GET, so without it the request fell through to the generic resource
    route and answered a false 404.
    """
    response = bulk_publish_type_file(resource_type, request)
    return Response(status_code=response.status_code, headers=dict(response.headers))


@router.post("/Bundle", summary="Apply a transaction or batch bundle")
def apply_bundle(request: Request, body: Any = Depends(parsed_json_body)) -> Response:
    """Apply a Bundle's entries in order, one flush, per-entry response statuses."""
    require_json_content_type(request)
    bundle = _decode(request, body)
    if bundle.get("resourceType") != "Bundle":
        raise bad_request(
            f"Request body must be a Bundle; got resourceType {bundle.get('resourceType')!r}",
            code="structure",
        )
    context = context_for(request)
    results = context.run_locked(context.writer.apply_bundle, bundle)
    _enqueue(request, results)

    response = {
        "resourceType": "Bundle",
        "type": f"{bundle['type']}-response",
        "entry": [
            {
                "response": {
                    "status": result.status,
                    "location": f"{result.resource['resourceType']}/{result.resource['id']}/_history/{result.seq}",
                    "etag": etag_for(result.seq),
                }
            }
            for result in results
        ],
    }
    return Response(
        content=json.dumps(response, ensure_ascii=False),
        media_type=FHIR_JSON,
        headers={PENDING_HEADER: str(_pending(request))},
    )


#: Advertised feed URLs depend on these request headers, and the feed responses
#: are cacheable (§sched-5), so a shared cache must key on them (RFC 9111 §4.1).
#: ``Host`` is part of the request URI already; naming it keeps that explicit.
FEED_VARY = "X-Forwarded-Proto, Host"

#: Header values that may decide the advertised scheme. Anything else (a
#: protocol-relative URL, ``javascript:``, a comma list) is ignored.
_TRUSTED_SCHEMES = frozenset({"http", "https"})

#: ``host[:port]`` or ``[v6][:port]``. A resolved host that does not match is
#: replaced by the ASGI server's own tuple.
_HOST_PATTERN = re.compile(r"^(?:[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?$")


def _client_base_url(request: Request) -> str:
    """The base URL a *client* should use, honouring a TLS-terminating proxy.

    Behind a proxy the ASGI scope says ``http`` even when the client is on
    ``https``, so a manifest built from ``request.base_url`` advertises URLs the
    proxy then 301s — and at worst a browser on an https page refuses them as
    mixed content. The proxy's own ``X-Forwarded-Proto`` carries the truth, and
    only that header is honoured.

    The **host** comes from the request's own ``Host`` header (which a proxy
    preserves and which is part of the cache key), never from
    ``X-Forwarded-Host``: these responses carry ``Cache-Control: max-age``, so a
    shared cache would serve one forged request's host to every client for the
    whole window, pointing SMART clients at an attacker's server for the
    published resources. ``Vary`` (``FEED_VARY``) declares the dependency.
    """
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    scheme = proto if proto in _TRUSTED_SCHEMES else request.url.scheme
    host = (request.headers.get("host") or "").strip()
    if not _HOST_PATTERN.fullmatch(host):
        host = _server_authority(request, scheme)
    return f"{scheme}://{host}".rstrip("/")


def _server_authority(request: Request, scheme: str) -> str:
    """``host[:port]`` from the ASGI scope, for a missing/implausible ``Host``."""
    server = request.scope.get("server") or ()
    if len(server) == 2 and server[0]:
        name, port = server
        if port is None or int(port) == (443 if scheme == "https" else 80):
            return str(name)
        return f"{name}:{port}"
    return request.url.netloc or "localhost"


def _flusher(request: Request):
    """The publish store's flush manager, or a typed 422 when there is none."""
    flusher = context_for(request).flusher
    if flusher is None:
        raise unprocessable("This server has no publish store configured")
    return flusher


@router.get("/$bulk-publish", summary="Bulk publish manifest")
def bulk_publish_manifest(request: Request) -> Response:
    """The feed's index: a SMART Scheduling Links manifest.

    One ``output`` entry per resource type the publish store carries; each
    ``url`` serves only that type (§sched-11), and every URL points back at this
    server's ``/bulk-publish/<Type>.ndjson`` route, which needs no key and no
    Hugging Face token (§sched-9). ``request`` is the manifest's own URL as a
    string, and ``error`` is an empty array — the specification's field table.
    The body is the same whatever ``Accept`` says (§sched-2), and
    ``Cache-Control: max-age`` is the polling hint (§sched-5, one minute per
    §sched-6).
    """
    flusher = _flusher(request)
    base_url = _client_base_url(request)
    manifest = flusher.manifest(base_url)
    return Response(
        content=json.dumps(manifest, ensure_ascii=False),
        media_type="application/json",
        headers={
            "Cache-Control": f"max-age={bulk_publish.FEED_MAX_AGE_SECONDS}",
            "Vary": FEED_VARY,
        },
    )


@router.get(
    f"{bulk_publish.FILE_ROUTE_PREFIX}/{{resource_type}}{bulk_publish.FILE_SUFFIX}",
    summary="Stream one resource type of the bulk publish feed as NDJSON",
)
def bulk_publish_type_file(resource_type: str, request: Request) -> Response:
    """Stream every published resource of one type, one JSON resource per line.

    Public like ``$bulk-publish`` itself (§sched-9): a SMART client fetches the
    URLs the manifest advertises with no credentials, and the bytes do not
    depend on ``Accept`` (§sched-3). ``resource_type`` may only be a plain FHIR
    resource-type name — anything else (a path, ``..``, a NUL byte, a
    lower-case word) is a typed 400, and a well-formed type the store does not
    carry is a typed 404, so a client picks a type and can never address a file.

    Reads the parts off the publish store's local snapshot through a DuckDB
    connection of its own: streaming never holds the server's connection lock,
    so a large feed cannot block a request. The parts are listed **once**, then
    COUNTED and the feed is OPENED (first batch fetched) before the response
    starts, so an unreadable or vanished part is a status code rather than a
    truncated body and an absent type is a ``404`` without a second scan;
    tombstones are skipped (a SMART client has no representation for a deleted
    resource) and only the latest version of each id is served.
    """
    if not bulk_publish.RESOURCE_TYPE_PATTERN.fullmatch(resource_type or ""):
        raise bad_request(
            f"{resource_type!r} is not a FHIR resource type name",
            expression=["type"],
        )
    flusher = _flusher(request)
    parts = bulk_publish.part_paths(flusher.snapshot_root)
    if not parts:
        raise not_found(
            "Nothing has been published yet", expression=["type"]
        )
    # One scan answers both questions: is every part readable (a bad part is a
    # status code, never a body that stops halfway) and does this type exist.
    # The same list is handed to the stream — no second glob, no TOCTOU window
    # where a flush could make the two disagree.
    if bulk_publish.count_published_rows(parts, resource_type) == 0:
        raise not_found(
            f"No published resources of type {resource_type!r}",
            expression=["type"],
        )
    return StreamingResponse(
        bulk_publish.iter_type_ndjson(parts, resource_type),
        media_type=bulk_publish.NDJSON_MEDIA_TYPE,
        headers={
            "Cache-Control": f"max-age={bulk_publish.FEED_MAX_AGE_SECONDS}",
            "Vary": FEED_VARY,
        },
    )


@router.post("/admin/key", summary="Manage write keys (admin tier)")
def manage_keys(request: Request, body: Any = Depends(parsed_json_body)) -> Response:
    """Add or revoke a labeled write key. Admin key required (guard-enforced).

    Body: ``{"action": "add"|"revoke", "label": "...", "key": "..." (add only),
    "expires_in_days": N (add only, optional — the key self-revokes once the
    deadline passes)}``. Runtime-added keys persist to the configured key
    store; the registry can never drop to zero write keys.
    """
    from .auth import AuthError

    payload = _decode(request, body)
    action = payload.get("action")
    label = payload.get("label")
    registry = context_for(request).keys
    try:
        if action == "add":
            registry.add_write_key(
                label, payload.get("key"), payload.get("expires_in_days")
            )
        elif action == "revoke":
            registry.revoke_write_key(label)
        else:
            raise bad_request(
                "action must be 'add' or 'revoke'", expression=["action"]
            )
    except AuthError as exc:
        raise unprocessable(str(exc)) from None
    # Persist the rotation to the dataset immediately (files-only commit);
    # on failure the next row flush re-stages the snapshot.
    flusher = context_for(request).flusher
    if flusher is not None:
        try:
            flusher.publish_state()
        except Exception:  # noqa: BLE001 - rotation succeeded; persistence retries
            pass
    added = next(
        (info for info in registry.write_key_info() if info["label"] == label),
        None,
    )
    return Response(
        content=json.dumps(
            {
                "action": action,
                "label": label,
                "expires_at": added["expires_at"] if added else None,
                "write_keys": registry.write_key_labels(),
                "keys": registry.write_key_info(),
            },
            ensure_ascii=False,
        ),
        media_type="application/json",
    )


@router.post("/admin/flush", summary="Force a publish flush")
def force_flush(request: Request) -> Response:
    """Commit buffered writes (and any runtime definition edits) now."""
    context = context_for(request)
    flusher = context.flusher
    if flusher is None:
        raise unprocessable("This server has no publish store configured")
    store_dirty = bool(getattr(context.store, "dirty", False))
    result = flusher.flush()
    if result.committed > 0 and store_dirty:
        context.store.dirty = False
    elif result.committed == 0 and store_dirty and flusher.last_error is None:
        # QA-D13-004: runtime POST /ViewDefinition or POST /Library writes buffer
        # no resource rows, so publish state explicitly when definitions changed.
        # Second code review: only when the row flush above did NOT fail. A
        # failed flush re-buffers its rows and reports committed=0, and
        # publishing here cleared last_error, so /health reported clean while
        # unpublished rows sat in the buffer. After a failed flush the error
        # stays visible and the store stays dirty.
        try:
            revision = flusher.publish_state()
        except Exception as exc:  # noqa: BLE001 - report error on /health, keep dirty
            flusher.last_error = f"{type(exc).__name__}: {exc}"
        else:
            flusher.last_commit = revision
            flusher.last_commit_at = bulk_publish.utc_timestamp()
            flusher.last_error = None
            context.store.dirty = False
            result = type(result)(revision=revision, committed=0)
    payload = {
        "revision": result.revision,
        "committed": result.committed,
        "pending": flusher.pending(),
        "last_error": flusher.last_error,
    }
    return Response(content=json.dumps(payload), media_type="application/json")


@router.post("/{resource_type}", status_code=201, summary="Create a resource")
def create_resource(
    resource_type: str, request: Request, body: Any = Depends(parsed_json_body)
) -> Response:
    """Create a resource; the server assigns an id when the body omits one."""
    require_json_content_type(request)
    reject_registry_owned(resource_type)
    resource = _decode(request, body)
    context = context_for(request)

    # FHIR conditional create: If-None-Exist names a search; zero matches means
    # create, one means "already there" (200, no new version), many is a 412.
    if_none_exist = request.headers.get("if-none-exist")
    if if_none_exist:
        query = _conditional_query(request, resource_type, if_none_exist)

        # The match decision and the create run in ONE locked section: with the
        # check and the act in separate acquisitions, two concurrent identical
        # conditional creates could both see "zero matches" and both create.
        def decide_and_act() -> tuple[str, Any]:
            matches = search.match_count(context.connection, query)
            if matches > 1:
                return "conflict", matches
            if matches == 1:
                return "existing", search.first_match(context.connection, query)
            return "created", context.writer.create(resource_type, resource)

        kind, payload = context.run_locked(decide_and_act)
        if kind == "conflict":
            raise precondition_failed(
                f"If-None-Exist {if_none_exist!r} matches {payload} resources; "
                "a conditional create needs zero or one"
            )
        if kind == "existing":
            existing = payload
            return Response(
                content=json.dumps(existing, ensure_ascii=False),
                media_type=FHIR_JSON,
                status_code=200,
                headers={
                    "ETag": _etag_of(existing),
                    PENDING_HEADER: str(_pending(request)),
                    "Location": f"{resource_type}/{existing['id']}",
                    **last_modified_header(existing),
                },
            )
        result = payload
        _enqueue(request, [result])
        return _resource_response(
            result,
            pending=_pending(request),
            location=f"{resource_type}/{result.resource['id']}/_history/{result.seq}",
            status_code=201,
        )

    result = context.run_locked(context.writer.create, resource_type, resource)
    _enqueue(request, [result])
    return _resource_response(
        result,
        pending=_pending(request),
        location=f"{resource_type}/{result.resource['id']}/_history/{result.seq}",
        status_code=201,
    )


@router.get("/{resource_type}", summary="Search resources by type")
def search_resources(resource_type: str, request: Request) -> Response:
    """Search the latest-wins view. Unsupported parameters are a 400."""
    context = context_for(request)
    query = search.parse_search(resource_type, request.query_params)
    # QA-D13H-001: the resource-type set is CLOSED (the write path enforces
    # the same set in ``_require_type``). Answering an unknown type with an
    # empty searchset makes a typo'd type indistinguishable from "no data" —
    # the exact silent-wrong-answer failure this search surface must not make.
    from fhir4ds.viewdef.metadata import KNOWN_FHIR_RESOURCE_TYPES

    if resource_type not in KNOWN_FHIR_RESOURCE_TYPES:
        raise not_found(
            f"{resource_type!r} is not a FHIR resource type served here",
            expression=["resourceType"],
        )
    count, offset = search_controls(request.query_params)
    capped = context.config.capped_limit(count)
    resources, total = context.run_locked(
        search.search, context.connection, query, count=capped, offset=offset
    )
    links = paging_links(
        base_url=str(request.url).split("?")[0],
        params=request.query_params,
        page=resources,
        total=total,
        count=capped,
        offset=offset,
    )
    return Response(
        content=json.dumps(searchset_bundle(resources, total, links=links), ensure_ascii=False),
        media_type=representation_media_type(request),
    )


@router.put("/{resource_type}", summary="Conditional update")
def conditional_update(
    resource_type: str, request: Request, body: Any = Depends(parsed_json_body)
) -> Response:
    """``PUT /{type}?<filter>``: zero matches create, one updates, many are 412."""
    require_json_content_type(request)
    reject_registry_owned(resource_type)
    query = _conditional_query(request, resource_type, None)
    resource = _decode(request, body)
    context = context_for(request)
    if_match = version_from_etag_header(request)

    # One locked section for decide + act (see the conditional-create note).
    def decide_and_act() -> tuple[str, Any]:
        matches = search.match_count(context.connection, query)
        if matches > 1:
            return "conflict", matches
        if matches == 0:
            return "created", context.writer.create(resource_type, resource)
        existing = search.first_match(context.connection, query)
        body_id = resource.get("id")
        if body_id is not None and body_id != existing["id"]:
            # FHIR R4 http.html §3.1.0.4.3, "One Match, resource id provided
            # but does not match resource found": the client id is the problem.
            return "mismatch", (body_id, existing["id"])
        result = context.writer.update(
            resource_type,
            existing["id"],
            {**resource, "id": existing["id"]},
            if_match=if_match,
        )
        return "updated", result

    kind, payload = context.run_locked(decide_and_act)
    if kind == "mismatch":
        raise bad_request(
            f"The conditional update filter matches {resource_type}/{payload[1]} but the "
            f"body names id {payload[0]!r}: the resource id in the body must match the "
            "one the filter finds",
            expression=["id"],
        )
    if kind == "conflict":
        raise precondition_failed(
            f"The conditional update filter matches {payload} resources; it must "
            "match zero or one"
        )
    result = payload
    status_code = 201 if kind == "created" else 200

    _enqueue(request, [result])
    return _resource_response(
        result,
        pending=_pending(request),
        location=f"{resource_type}/{result.resource['id']}/_history/{result.seq}",
        status_code=status_code,
    )


@router.get("/{resource_type}/{resource_id}", summary="Read a resource version")
def read_resource(resource_type: str, resource_id: str, request: Request) -> Response:
    context = context_for(request)
    resource = context.run_locked(context.writer.read, resource_type, resource_id)
    seq = int(resource.get("meta", {}).get("versionId", 0))
    headers = {"ETag": etag_for(seq)}
    headers.update(last_modified_header(resource))
    return Response(
        content=json.dumps(resource, ensure_ascii=False),
        media_type=representation_media_type(request),
        headers=headers,
    )


@router.head("/{resource_type}/{resource_id}", summary="Headers of a resource")
def head_resource(resource_type: str, resource_id: str, request: Request) -> Response:
    """HEAD is GET without a body (RFC 9110 §9.3.2): same status, same headers."""
    response = read_resource(resource_type, resource_id, request)
    return Response(status_code=response.status_code, headers=dict(response.headers))


@router.put("/{resource_type}/{resource_id}", summary="Update a resource")
def update_resource(
    resource_type: str,
    resource_id: str,
    request: Request,
    body: Any = Depends(parsed_json_body),
) -> Response:
    """Create-or-update, honouring ``If-Match`` (a mismatch is 412)."""
    require_json_content_type(request)
    reject_registry_owned(resource_type)
    resource = _decode(request, body)
    if_match = version_from_etag_header(request)
    context = context_for(request)
    result = context.run_locked(
        context.writer.update, resource_type, resource_id, resource, if_match=if_match
    )
    _enqueue(request, [result])
    return _resource_response(
        result,
        pending=_pending(request),
        location=f"{resource_type}/{resource_id}/_history/{result.seq}",
        status_code=200 if result.created is False else 201,
    )


@router.delete("/{resource_type}/{resource_id}", status_code=204, summary="Delete a resource")
def delete_resource(resource_type: str, resource_id: str, request: Request) -> Response:
    """Tombstone: gone from reads, still visible in ``_history``.

    No Content-Type is required: DELETE carries no body, so a plain
    ``curl -X DELETE`` is valid. Deleting an already deleted resource is 204
    again (FHIR R4 §3.1.0.6.1: it "has no effect"); a never-existing id is 404.
    """
    reject_registry_owned(resource_type)
    context = context_for(request)

    def decide_and_act() -> WriteResult | None:
        return context.writer.delete(resource_type, resource_id, idempotent=True)

    result = context.run_locked(decide_and_act)
    if result is None:
        return Response(status_code=204, headers={PENDING_HEADER: str(_pending(request))})
    _enqueue(request, [result])
    return Response(
        status_code=204,
        headers={"ETag": etag_for(result.seq), PENDING_HEADER: str(_pending(request))},
    )


@router.get("/{resource_type}/{resource_id}/_history", summary="Resource version history")
def resource_history(resource_type: str, resource_id: str, request: Request) -> Response:
    """A ``history`` Bundle over every version, newest first."""
    context = context_for(request)
    rows = context.run_locked(context.writer.history, resource_type, resource_id)
    entries = [
        {
            "resource": row["resource"],
            "request": {
                "method": "DELETE" if row["deleted"] else "PUT",
                "url": f"{resource_type}/{resource_id}",
            },
            "response": {
                "status": "204 No Content" if row["deleted"] else "200 OK",
                "etag": etag_for(row["seq"]),
            },
        }
        for row in rows
    ]
    bundle = {
        "resourceType": "Bundle",
        "type": "history",
        "total": len(entries),
        "entry": entries,
    }
    return Response(
        content=json.dumps(bundle, ensure_ascii=False),
        media_type=representation_media_type(request),
    )


@router.get("/{resource_type}/{resource_id}/_history/{version_id}", summary="Read one version")
def read_version(
    resource_type: str, resource_id: str, version_id: str, request: Request
) -> Response:
    """vread: one specific version of a resource."""
    if not is_version_id(version_id):
        raise bad_request(
            f"Version id {version_id!r} must be an integer", expression=["version_id"]
        )
    context = context_for(request)
    resource = context.run_locked(
        context.writer.read_version, resource_type, resource_id, int(version_id)
    )
    return Response(
        content=json.dumps(resource, ensure_ascii=False),
        media_type=representation_media_type(request),
        # FHIR R4 http.html §3.1.0.3: vread returns ETag and Last-Modified.
        headers={"ETag": etag_for(int(version_id)), **last_modified_header(resource)},
    )


__all__ = [
    "ResourceWriter",
    "WriteResult",
    "router",
    "etag_for",
    "parse_if_match",
    "precondition_failed",
    "not_acceptable",
    "representation_media_type",
    "require_json_content_type",
    "validate_id",
    "FHIR_JSON",
    "PENDING_HEADER",
    "REGISTRY_OWNED_TYPES",
    "reject_registry_owned",
]
