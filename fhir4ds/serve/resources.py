"""Shared helpers for the resource CRUD routes (Library, ViewDefinition).

This surface stores definitions, not patient data: ``POST`` upserts into the
registry and ``GET`` reads back. FHIR resources stay plain dicts — only the
fields the operations depend on are validated.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from starlette.responses import Response

from .errors import bad_request, not_found, unprocessable
from .parameters import decode_json_body

FHIR_JSON = "application/fhir+json"


def require_object_meta(payload: dict) -> None:
    """FHIR R4 json.html §2.6: a complex element is a JSON object. The server
    owns meta.versionId/lastUpdated but keeps the client's tags, so a scalar,
    array or null here is a client error, not a 500 in the writer."""
    meta = payload.get("meta")
    if "meta" in payload and not isinstance(meta, dict):
        raise bad_request(
            "meta must be a JSON object; got "
            f"{'null' if meta is None else type(meta).__name__}",
            expression=["meta"],
            code="value",
        )


def parse_resource_body(body: Any, *, expected_type: str) -> dict:
    """Decode a request body into a resource dict of the expected type."""
    payload = decode_json_body(body, label="request body")
    if payload is None:
        raise bad_request(
            f"A {expected_type} resource body is required", code="structure"
        )
    if not isinstance(payload, dict):
        raise bad_request(
            f"Request body must be a {expected_type} resource; got "
            f"{type(payload).__name__}",
            code="structure",
        )
    resource_type = payload.get("resourceType")
    if resource_type != expected_type:
        raise bad_request(
            f"Request body must be a {expected_type} resource; got resourceType "
            f"{resource_type!r}",
            code="structure",
        )
    require_object_meta(payload)
    return payload


def resource_response(resource: dict, *, status_code: int = 200) -> Response:
    """Serialize a FHIR resource with the FHIR media type."""
    return Response(
        content=json.dumps(resource, ensure_ascii=False),
        media_type=FHIR_JSON,
        status_code=status_code,
    )


def require_resource(store: Any, resource_type: str, resource_id: str) -> dict:
    """Read a stored resource or raise the IG's 404 ``not-found``."""
    resource = store.get(resource_type, resource_id)
    if resource is None:
        raise not_found(f"{resource_type} with id {resource_id!r} not found")
    return resource


def resolve_reference(
    store: Any, reference: str, *, resource_type: str, parameter_name: str
) -> dict:
    """Resolve a ``queryReference``/``viewReference`` value to a stored resource."""
    resource = store.find_by_canonical(reference)
    if resource is None:
        raise not_found(
            f"{resource_type} {reference!r} not found", expression=[parameter_name]
        )
    if resource.get("resourceType") != resource_type:
        raise not_found(
            f"Reference {reference!r} resolves to a "
            f"{resource.get('resourceType')!r}, not a {resource_type}",
            expression=[parameter_name],
        )
    return resource


def searchset_bundle(
    resources: Sequence[dict], total: int, *, links: Sequence[dict] | None = None
) -> dict:
    """Build a ``searchset`` Bundle (``entry`` omitted when empty).

    ``links`` carries FHIR paging relations (``self`` / ``next`` / ``previous``)
    when the caller supplies them; the definition-registry search (phase 1)
    passes none and is unchanged.
    """
    bundle: dict = {
        "resourceType": "Bundle",
        "type": "searchset",
        "total": total,
    }
    if links:
        bundle["link"] = list(links)
    if resources:
        bundle["entry"] = [{"resource": resource} for resource in resources]
    return bundle


def paging_links(
    *, base_url: str, params: Any, page: Sequence[dict], total: int,
    count: int | None, offset: int,
) -> list[dict]:
    """``self``/``next``/``previous`` links for one search page.

    Filter parameters are carried through untouched; only ``_count`` and
    ``_offset`` are rewritten. ``next`` is omitted on the last page (and
    ``previous`` on the first).
    """
    from urllib.parse import urlencode

    default_count = 100
    size = count if count is not None else default_count
    filters = [
        (name, value)
        for name, value in (params.multi_items() if params else [])
        if name not in ("_count", "_offset")
    ]

    def url_for(page_offset: int) -> str:
        query = urlencode([*filters, ("_count", str(size)), ("_offset", str(page_offset))])
        return f"{base_url}?{query}"

    links = [{"relation": "self", "url": url_for(offset)}]
    if offset + len(page) < total and size > 0:
        links.append({"relation": "next", "url": url_for(offset + len(page))})
    if offset > 0:
        previous = max(0, offset - size)
        links.append({"relation": "previous", "url": url_for(previous)})
    return links


def search_controls(query_params: Any) -> tuple[int | None, int]:
    """Read ``_count``/``_offset`` from the query string.

    Read manually rather than through FastAPI's typed query parameters so a
    mistyped value yields a FHIR ``OperationOutcome`` instead of a bare 422.
    """
    count = _optional_integer(query_params, "_count")
    if count is not None and count < 0:
        # FHIR `_count` is a non-negative integer. The sibling `_offset` below
        # has always rejected negatives; `_count` silently accepted them (a
        # negative page size is meaningless, and the gate is right here).
        raise bad_request("_count must be >= 0", expression=["_count"])
    offset = _optional_integer(query_params, "_offset") or 0
    if offset < 0:
        raise bad_request("_offset must be >= 0", expression=["_offset"])
    if offset > _MAX_OFFSET:
        # Beyond what a 64-bit integer parameter can hold; DuckDB would fail to
        # bind it (a 500). No page can start there.
        raise bad_request(
            f"_offset must be at most {_MAX_OFFSET}; got {offset}", expression=["_offset"]
        )
    return count, offset


#: The largest ``_offset`` the engine can bind as a 64-bit integer.
_MAX_OFFSET = 2**63 - 1


def _optional_integer(query_params: Any, name: str) -> int | None:
    raw = query_params.get(name) if query_params is not None else None
    if raw is None or raw == "":
        return None
    # FHIR R4 datatypes.html `integer`: `[0]|[-+]?[1-9][0-9]*`. Python's
    # `int()` is wider (underscores, fullwidth digits, surrounding
    # whitespace) and silently served `_count=1_0` as a page of ten.
    if not isinstance(raw, str) or not FHIR_INTEGER_PATTERN.fullmatch(raw):
        raise bad_request(
            f"{name} must be an integer; got {raw!r}", expression=[name]
        )
    return int(raw)


#: The FHIR ``integer`` lexical space (R4 datatypes.html).
FHIR_INTEGER_PATTERN = re.compile(r"[0]|[-+]?[1-9][0-9]*")


__all__ = [
    "FHIR_JSON",
    "parse_resource_body",
    "resource_response",
    "require_resource",
    "resolve_reference",
    "searchset_bundle",
    "search_controls",
    "unprocessable",
]
