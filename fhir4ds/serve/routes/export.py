"""Bulk Data ``$export`` routes: kick-off, status, cancel, and output files.

Everything here is a thin HTTP shell over :mod:`fhir4ds.serve.export`, which
owns the job, the spool files and the manifest. Status codes and headers are the
IG's, not this surface's habits:

=====================  ======================================================
``GET|POST /$export``  ``202`` + ``Content-Location`` (polling location); a
                       ``4XX`` ``OperationOutcome`` for bad parameters
``GET /$export-status/{id}``
                       ``202`` + ``X-Progress`` while running; ``200`` + the
                       manifest + ``Expires`` when complete; ``500`` when the
                       job failed; ``404`` for an unknown/expired id
``DELETE /$export-status/{id}``
                       ``202``, job cancelled, later polls ``404``
``GET /export/{id}/{type}.ndjson``
                       ``200`` + ``application/fhir+ndjson``, one resource per
                       line; ``404`` unknown/expired, ``410``-free by design
=====================  ======================================================

The output file path carries no ``$``: it is not an operation, and inventing a
``$``-shaped path for a plain download is how this surface ended up with a
non-spec feed in the first place.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Body, Request, Response
from fastapi.responses import StreamingResponse

from .. import export
from ..config import context_for
from ..errors import Issue, ServeError, not_found
from ..metadata import cap_operation

router = APIRouter(tags=["Bulk Data"])

FHIR_JSON = "application/fhir+json"
JSON_MEDIA_TYPE = "application/json"

_EXPORT_DEFINITION = "http://hl7.org/fhir/uv/bulkdata/OperationDefinition/export"

_OPERATION_DOC = (
    "Begin a system-level FHIR Bulk Data export (Bulk Data Access IG 3.0.0). "
    "Answers 202 with a Content-Location polling URL; the export runs in the "
    "background and writes one NDJSON file per resource type."
)


def _manager(request: Request) -> export.ExportManager:
    manager = context_for(request).exports
    if manager is None:  # pragma: no cover - always built by create_app
        raise ServeError(
            422,
            [Issue(code="processing", diagnostics="This server has no export manager")],
        )
    return manager


@router.get(export.KICKOFF_PATH, summary="Begin a system-level Bulk Data export")
@router.post(export.KICKOFF_PATH, summary="Begin a system-level Bulk Data export")
@cap_operation(
    operation="export",
    definition=_EXPORT_DEFINITION,
    scope="system",
    parameters=export.KICKOFF_PARAMETERS,
    documentation=_OPERATION_DOC,
)
def kickoff(request: Request, body: Any | None = Body(default=None)) -> Response:
    """Start an export and answer ``202`` with the polling location.

    export.html, "Response - Success": "HTTP Status Code of 202 Accepted" and a
    "Content-Location header with the absolute URL of an endpoint for subsequent
    status requests (polling location)". No manifest is returned here — the
    manifest belongs to the status response.
    """
    context = context_for(request)
    parsed = export.parse_request(request, body)

    def resolve() -> tuple[str, tuple[str, ...]]:
        relation = export.export_relation(context.connection, context.config)
        types = parsed.types or export.available_types(context.connection, relation)
        return relation, types

    relation, types = context.run_locked(resolve)

    base_url = export.client_base_url(request)
    # export.html, `request`: "The full URL of the original Bulk Data kick-off
    # request. In the case of a POST request, this URL will not include the
    # request parameters."
    request_url = f"{base_url}{request.url.path}"
    if request.method == "GET" and request.url.query:
        request_url = f"{request_url}?{request.url.query}"

    job = _manager(request).kickoff(
        base_url=base_url,
        request_url=request_url,
        types=types,
        since=parsed.since,
        relation=relation,
        output_format=parsed.output_format,
    )

    headers = {
        "Content-Location": export.status_url(base_url, job.id),
        "X-Progress": "in progress",
        "Retry-After": "1",
    }
    # export.html, Headers: a client SHOULD send `Prefer: respond-async`; when it
    # does and the server honours it, it returns `Preference-Applied`.
    prefer = (request.headers.get("prefer") or "").lower()
    if "respond-async" in prefer:
        headers["Preference-Applied"] = "respond-async"

    # No body and no manifest: the kick-off's answer is the polling location
    # (export.html: "Optionally, a FHIR OperationOutcome resource in the body").
    return Response(status_code=202, headers=headers)


@router.get(
    f"{export.STATUS_PATH_PREFIX}/{{job_id}}",
    summary="Poll a Bulk Data export",
)
def status(job_id: str, request: Request) -> Response:
    """``202`` + ``X-Progress`` while running, ``200`` + manifest when complete."""
    manager = _manager(request)
    job = manager.get(job_id)

    if job.status == "failed":
        # export.html, "Response - Error Status": a 4XX/5XX with an
        # OperationOutcome. This is a server-side failure of a well-formed job.
        raise ServeError(
            500,
            [
                Issue(
                    code="processing",
                    diagnostics=f"Export job {job.id} failed: {job.failure}",
                )
            ],
        )

    if job.status != "complete":
        return Response(
            status_code=202,
            headers={
                "X-Progress": manager.progress(job),
                "Retry-After": "1",
            },
        )

    # export.html, "Response - Complete Status": 200, `Content-Type:
    # application/json`, an `Expires` header, and the manifest as the body.
    return Response(
        status_code=200,
        content=json.dumps(manager.manifest(job), ensure_ascii=False),
        media_type=JSON_MEDIA_TYPE,
        headers={"Expires": export.http_date(job.expires_at)},
    )


@router.delete(
    f"{export.STATUS_PATH_PREFIX}/{{job_id}}",
    summary="Cancel a Bulk Data export",
)
def cancel(job_id: str, request: Request) -> Response:
    """``DELETE`` the polling location: ``202`` and the job is gone.

    export.html, "Bulk Data Delete Request": "a client MAY send a DELETE request
    to the URL provided in the Content-Location header to cancel the request";
    afterwards "the server SHALL return a 404 Not Found error" for that
    location — which is exactly what dropping the job does.
    """
    manager = _manager(request)
    manager.cancel(job_id)
    return Response(status_code=202)


@router.get(
    f"{export.FILE_PATH_PREFIX}/{{job_id}}/{{file_name}}",
    summary="Download one Bulk Data output file",
)
def output_file(job_id: str, file_name: str, request: Request) -> Response:
    """Stream one per-type NDJSON file.

    export.html, "Bulk Data Output File Request": ``200`` with a ``Content-Type``
    that "for files in NDJSON format, SHALL be application/fhir+ndjson" and a
    body of "FHIR resources in newline delimited json". The request names a
    resource **type**, never a path, and the type must be one this job
    advertised — so this route can only reach files the export itself wrote.
    """
    manager = _manager(request)
    job = manager.get(job_id)

    resource_type = file_name[: -len(".ndjson")] if file_name.endswith(".ndjson") else ""
    advertised = {entry["type"] for entry in job.output}
    if not resource_type or resource_type not in advertised:
        raise not_found(
            f"Export job {job.id} has no output file {file_name!r}; the manifest "
            f"lists {', '.join(sorted(advertised)) or 'no files'}",
            expression=["file"],
        )

    path = job.file_path(resource_type)
    if not path.is_file():  # pragma: no cover - expiry removes the directory
        raise not_found(
            f"Output file {file_name!r} of export job {job.id} is no longer available",
            expression=["file"],
        )
    return StreamingResponse(
        export.iter_file(path),
        media_type=export.NDJSON_MEDIA_TYPE,
        headers={"Expires": export.http_date(job.expires_at)},
    )


__all__ = ["router"]
