"""FHIR Bulk Data ``$export`` — kickoff, status, cancel, and NDJSON output files.

The contract is the Bulk Data Access IG (v3.0.0, STU 3) on top of the FHIR
asynchronous request pattern, not this module's convenience:

* export.html — "Bulk Data Kick-off Request", "Bulk Data Status Request",
  "Bulk Data Delete Request", "Bulk Data Output File Request", "Bulk Data
  Output File Organization" and "Response - Output Manifest";
* ``OperationDefinition-export`` — the parameter table the kickoff validates
  against;
* FHIR R4 ``async.html`` — ``202`` + ``Content-Location`` for a kick-off,
  ``202`` + ``X-Progress`` while in progress, delete at the polling location.

Shape of the implementation:

* a **job** is created by the kickoff, runs on its own thread, and is polled at
  ``/$export-status/{id}``; ``DELETE`` on that location cancels it;
* the job writes **one NDJSON file per resource type** into a private directory
  (spooled to disk, never held in memory) and the manifest points at plain
  ``/export/{id}/{type}.ndjson`` URLs — no ``$`` outside an operation path;
* the files are read **from the live ``resources`` relation**, not from the
  published parquet parts: the IG requires "only the most recent version of any
  exported resources", which is exactly the latest-wins view. The dataset stays
  what it is — durability, not an API.

``requiresAccessToken`` is always ``false``: this server has no OAuth surface,
so the output URLs are capability URLs (unguessable job id + short expiry).
That is the IG's own spelling for a server whose files are fetched without a
token ("SHALL be dereferenceable directly (a 'capability URL')").
"""

from __future__ import annotations

import datetime
import json
import logging
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.utils import formatdate
from pathlib import Path
from typing import Any

from . import versioning
from .config import ServeConfig, require_identifier
from .errors import bad_request, not_found, unprocessable, unsupported
from .metadata import utc_now_instant
from .parameters import ParameterSpec, decode_json_body

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Wire constants
# ---------------------------------------------------------------------------

#: The one format this server produces. export.html, Kick-off `_outputFormat`:
#: "The server SHALL support Newline Delimited JSON ... SHALL accept the full
#: content type of `application/fhir+ndjson` as well as the abbreviated
#: representations `application/ndjson` and `ndjson`."
NDJSON_MEDIA_TYPE = "application/fhir+ndjson"
DEFAULT_OUTPUT_FORMAT = "application/fhir+ndjson"
ACCEPTED_OUTPUT_FORMATS: frozenset[str] = frozenset(
    {"application/fhir+ndjson", "application/ndjson", "ndjson"}
)

#: Kick-off endpoint for a system-level export: `[fhir base]/$export`.
KICKOFF_PATH = "/$export"

#: Polling location the kick-off's `Content-Location` names (and DELETE cancels).
STATUS_PATH_PREFIX = "/$export-status"

#: Output files. A plain path on purpose: this is not an operation, so it must
#: not carry a ``$``.
FILE_PATH_PREFIX = "/export"

#: Rows fetched per DuckDB round trip while writing one file.
ROWS_PER_BATCH = 500

#: Bytes per chunk when streaming a finished file to the client.
CHUNK_SIZE = 64 * 1024

#: Body cap for an async kick-off apology — the IG caps `X-Progress` text at
#: 100 characters; keep our own descriptions well inside that.
_MAX_PROGRESS = 90

# ---------------------------------------------------------------------------
# Kick-off parameters (OperationDefinition-export)
# ---------------------------------------------------------------------------

KICKOFF_PARAMETERS: tuple[ParameterSpec, ...] = (
    ParameterSpec(
        "_type",
        "string",
        documentation=(
            "Comma-delimited FHIR resource types to include. Repeatable; the values "
            "are treated as one comma-delimited list."
        ),
    ),
    ParameterSpec(
        "_outputFormat",
        "string",
        documentation=(
            "Output format. This server produces application/fhir+ndjson and accepts "
            "the application/ndjson and ndjson abbreviations."
        ),
    ),
    ParameterSpec(
        "_since",
        "instant",
        documentation=(
            "Only resources whose state changed after this instant are included "
            "(Resource.meta.lastUpdated)."
        ),
    ),
    ParameterSpec(
        "_until",
        "instant",
        supported=False,
        documentation="Not supported: only _since is implemented.",
    ),
    ParameterSpec(
        "_elements",
        "string",
        supported=False,
        documentation=(
            "Not supported. The IG requires an error rather than a silently "
            "unfiltered export, so a request naming _elements is refused."
        ),
    ),
    ParameterSpec(
        "_typeFilter",
        "string",
        supported=False,
        documentation="Not supported: no search-parameter filtering in the export.",
    ),
    ParameterSpec(
        "includeAssociatedData",
        "code",
        supported=False,
        documentation="Not supported: no associated-data sets are defined here.",
    ),
    ParameterSpec(
        "organizeOutputBy",
        "string",
        supported=False,
        documentation=(
            "Not supported. Output is organized by resource type (one file per "
            "type), the IG's default when organizeOutputBy is absent."
        ),
    ),
    ParameterSpec(
        "allowPartialManifests",
        "boolean",
        supported=False,
        documentation="Not supported: one manifest per export, no paging.",
    ),
    ParameterSpec(
        "patient",
        "reference",
        supported=False,
        documentation="Not supported: this is a system-level export.",
    ),
)

_PARAMETERS_BY_NAME = {spec.name: spec for spec in KICKOFF_PARAMETERS}

#: ``value[x]`` element accepted for each declared kick-off parameter type.
_VALUE_FIELDS = {
    "string": "valueString",
    "code": "valueCode",
    "instant": "valueInstant",
    "boolean": "valueBoolean",
    "reference": "valueReference",
}

#: A FHIR ``instant``: mandatory time zone, at least second precision.
_INSTANT_PATTERN = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"T(?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})"
    r"(?:\.(?P<fraction>\d{1,9}))?"
    r"(?P<zone>Z|[+-]\d{2}:\d{2})$"
)


# ---------------------------------------------------------------------------
# URL base (proxy-aware — the same rule the live manifest used)
# ---------------------------------------------------------------------------


def client_base_url(request: Any) -> str:
    """The base URL a *client* should use, honouring a TLS-terminating proxy.

    Behind a proxy the ASGI scope says ``http`` even though the client is on
    ``https``, so a ``Content-Location`` or manifest built from
    ``request.base_url`` advertises URLs the proxy then 301s — a browser on an
    https page refuses them as mixed content. The proxy's own
    ``X-Forwarded-*`` headers carry the truth. Only the reply's own URLs are
    affected, so a spoofed header can change nothing but the manifest the
    requester already asked for.
    """
    def first(name: str) -> str:
        raw = request.headers.get(name) or ""
        return raw.split(",")[0].strip()

    scheme = first("x-forwarded-proto") or request.url.scheme
    host = first("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{scheme}://{host}".rstrip("/")


def status_url(base_url: str, job_id: str) -> str:
    """Absolute polling location for one job (the `Content-Location` value)."""
    return f"{base_url.rstrip('/')}{STATUS_PATH_PREFIX}/{job_id}"


def file_url(base_url: str, job_id: str, resource_type: str) -> str:
    """Absolute URL of one output file: a plain path, no ``$``."""
    return f"{base_url.rstrip('/')}{FILE_PATH_PREFIX}/{job_id}/{resource_type}.ndjson"


def http_date(epoch_seconds: float) -> str:
    """RFC 7231 HTTP-date, the format the ``Expires`` header requires."""
    return formatdate(epoch_seconds, usegmt=True)


# ---------------------------------------------------------------------------
# Kick-off request parsing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExportRequest:
    """A validated system-level export request."""

    types: tuple[str, ...]
    since: str | None
    output_format: str


def split_types(values: list[str]) -> list[str]:
    """Flatten comma-delimited ``_type`` values, order-preserving and unique.

    export.html, Kick-off: "A client MAY repeat kick-off parameters that accept
    comma delimited values multiple times ... The server SHALL treat the values
    provided as if they were comma delimited values within a single instance."
    """
    ordered: list[str] = []
    for value in values:
        for part in value.split(","):
            name = part.strip()
            if name and name not in ordered:
                ordered.append(name)
    return ordered


def validate_types(names: list[str], known: frozenset[str]) -> tuple[str, ...]:
    """Reject a resource type this server cannot name; keep the rest in order."""
    unknown = [name for name in names if name not in known]
    if unknown:
        raise unsupported(
            f"Unknown FHIR resource type(s) {', '.join(sorted(unknown))}; this "
            "server exports FHIR R4 resource types. Omit _type to export every "
            "type it holds.",
            expression=["_type"],
        )
    return tuple(names)


def normalize_output_format(value: str) -> str:
    """Map an accepted spelling onto ``application/fhir+ndjson``, or 400.

    Parameters (``; charset=utf-8``) and case are ignored — HTTP media types are
    case-insensitive — but the three spellings the IG names are the whole set
    this server can produce.
    """
    candidate = (value or "").split(";", 1)[0].strip().lower()
    # A raw `+` in a query string decodes as a space (application/
    # x-www-form-urlencoded), so `?_outputFormat=application/fhir+ndjson` —
    # the spelling every curl example uses — arrives as
    # "application/fhir ndjson". A media type never contains a space, so
    # reading one back as "+" recovers the client's intent; `%2B` (what a
    # parameter-encoding client sends) is already correct.
    candidate = candidate.replace(" ", "+")
    if candidate not in ACCEPTED_OUTPUT_FORMATS:
        raise unsupported(
            f"Unsupported _outputFormat {value!r}; this server produces "
            "application/fhir+ndjson (also accepted: application/ndjson, ndjson). "
            "Re-submit the request with a supported format.",
            expression=["_outputFormat"],
        )
    return DEFAULT_OUTPUT_FORMAT


def validate_instant(value: str, *, parameter: str) -> str:
    """Validate a FHIR ``instant`` and return it unchanged, or 400."""
    text = (value or "").strip()
    match = _INSTANT_PATTERN.match(text)
    if match is None:
        raise bad_request(
            f"Parameter {parameter!r} must be a FHIR instant "
            "(YYYY-MM-DDThh:mm:ss[.sss](Z|+hh:mm|-hh:mm)); got {value!r}",
            expression=[parameter],
            code="value",
        )
    parts = {key: match.group(key) for key in ("year", "month", "day", "hour", "minute", "second")}
    try:
        datetime.datetime(
            int(parts["year"]),
            int(parts["month"]),
            int(parts["day"]),
            int(parts["hour"]),
            int(parts["minute"]),
            int(parts["second"]),
        )
    except ValueError as exc:
        raise bad_request(
            f"Parameter {parameter!r} is not a valid instant: {exc}",
            expression=[parameter],
            code="value",
        ) from None
    zone = match.group("zone")
    if zone != "Z":
        hours, minutes = int(zone[1:3]), int(zone[4:6])
        if hours > 14 or minutes > 59 or (hours == 14 and minutes > 0):
            raise bad_request(
                f"Parameter {parameter!r} has an out-of-range time zone offset {zone!r}",
                expression=[parameter],
                code="value",
            )
    return text


def collect_parameters(request: Any, body: Any) -> dict[str, list[Any]]:
    """Every declared kick-off parameter, in both the body and the query string.

    Repeated occurrences are collected rather than rejected: the IG's kick-off
    parameters are multi-valued. Unknown names and known-but-unsupported names
    are a typed 400 (``not-supported`` for the latter) so a client learns to
    re-submit without them, which is what export.html asks for in every
    "_elements/_typeFilter/organizeOutputBy/..." row.
    """
    collected: dict[str, list[Any]] = {}

    payload = decode_json_body(body, label="kickoff body")
    if payload is not None and payload != {}:
        if not isinstance(payload, dict) or payload.get("resourceType") != "Parameters":
            raise bad_request(
                "A POST kick-off body must be a FHIR Parameters resource",
                code="structure",
            )
        entries = payload.get("parameter") or []
        if not isinstance(entries, list):
            raise bad_request(
                "Parameters.parameter must be an array",
                expression=["parameter"],
                code="structure",
            )
        for index, entry in enumerate(entries):
            name, value = _body_parameter(entry, index)
            collected.setdefault(name, []).append(value)

    for raw_name, raw_value in request.query_params.multi_items():
        name = str(raw_name)
        spec = _require_supported(name)
        if spec.value_type == "boolean":
            lowered = str(raw_value).strip().lower()
            if lowered not in ("true", "false"):
                raise bad_request(
                    f"query parameter {name!r} must be true/false; got {raw_value!r}",
                    expression=[name],
                    code="value",
                )
            collected.setdefault(name, []).append(lowered == "true")
        else:
            collected.setdefault(name, []).append(str(raw_value))

    return collected


def _body_parameter(entry: Any, index: int) -> tuple[str, Any]:
    where = [f"parameter[{index}]"]
    if not isinstance(entry, dict):
        raise bad_request(
            f"kickoff body parameter[{index}] must be an object",
            expression=where,
            code="structure",
        )
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        raise bad_request(
            f"kickoff body parameter[{index}].name must be a non-empty string",
            expression=where + ["name"],
            code="structure",
        )
    spec = _require_supported(name)
    field_name = _VALUE_FIELDS[spec.value_type]
    if spec.value_type == "reference":
        raw = entry.get(field_name)
        if not isinstance(raw, dict) or not isinstance(raw.get("reference"), str):
            raise bad_request(
                f"parameter {name!r} expects a Reference in {field_name}",
                expression=[name],
                code="value",
            )
        return name, raw["reference"]
    if field_name not in entry:
        raise bad_request(
            f"parameter {name!r} expects a {spec.value_type} value in {field_name}",
            expression=[name],
            code="value",
        )
    raw = entry[field_name]
    if spec.value_type == "boolean":
        if not isinstance(raw, bool):
            raise bad_request(
                f"parameter {name!r} expects a JSON boolean in {field_name}",
                expression=[name],
                code="value",
            )
        return name, raw
    if not isinstance(raw, str):
        raise bad_request(
            f"parameter {name!r} expects a JSON string in {field_name}; "
            f"got {type(raw).__name__}",
            expression=[name],
            code="value",
        )
    return name, raw


def _require_supported(name: str) -> ParameterSpec:
    spec = _PARAMETERS_BY_NAME.get(name)
    if spec is None:
        raise bad_request(
            f"Unknown parameter {name!r}. Supported parameters: "
            f"{', '.join(sorted(spec.name for spec in KICKOFF_PARAMETERS if spec.supported))}",
            expression=[name],
        )
    if not spec.supported:
        raise unsupported(
            f"The server does not support the {name} parameter"
            f"{(' — ' + spec.documentation) if spec.documentation else ''}. "
            "Re-submit the request without it.",
            expression=[name],
        )
    return spec


def _single(collected: dict[str, list[Any]], name: str) -> str | None:
    """One value for a single-valued parameter; conflicting repeats are a 400."""
    values = collected.get(name) or []
    if not values:
        return None
    distinct = []
    for value in values:
        text = str(value)
        if text not in distinct:
            distinct.append(text)
    if len(distinct) > 1:
        raise bad_request(
            f"parameter {name!r} is single-valued but was supplied "
            f"{len(distinct)} different values: {', '.join(distinct)}",
            expression=[name],
            code="invalid",
        )
    return distinct[0]


def parse_request(request: Any, body: Any) -> ExportRequest:
    """Validate a kick-off request into an :class:`ExportRequest`."""
    from fhir4ds.viewdef.metadata import KNOWN_FHIR_RESOURCE_TYPES

    collected = collect_parameters(request, body)

    raw_types = [str(value) for value in collected.get("_type") or []]
    names = split_types(raw_types)

    output_format = DEFAULT_OUTPUT_FORMAT
    requested_format = _single(collected, "_outputFormat")
    if requested_format is not None:
        output_format = normalize_output_format(requested_format)

    since_value = _single(collected, "_since")
    since = validate_instant(since_value, parameter="_since") if since_value else None

    return ExportRequest(
        types=validate_types(names, KNOWN_FHIR_RESOURCE_TYPES),
        since=since,
        output_format=output_format,
    )


# ---------------------------------------------------------------------------
# The relation an export reads
# ---------------------------------------------------------------------------


def export_relation(connection: Any, config: ServeConfig) -> str:
    """The table/view an export reads: the live ``resources`` relation.

    The latest-wins view is exactly what the IG asks for ("The exported data
    SHALL include only the most recent version of any exported resources"), and
    it is also what every other read on this surface uses — an export and
    ``GET /{type}/{id}`` can never disagree. A deployment without the write
    surface falls back to the configured source table (the loader's schema),
    and a server with neither cannot export at all.
    """
    for name in (versioning.LATEST_VIEW, config.source_table):
        row = connection.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_name = ?",
            [name],
        ).fetchone()
        if row:
            return require_identifier(name, field_name="export table")
    raise unprocessable(
        "This server holds no resource table to export "
        f"(looked for {versioning.LATEST_VIEW!r} and {config.source_table!r})",
        code="not-supported",
    )


def available_types(connection: Any, relation: str) -> tuple[str, ...]:
    """Resource types present in the export relation, sorted.

    The IG lets a server limit an export "to specific subsets of FHIR"; this is
    the subset the server actually holds, so an omitted ``_type`` cannot name a
    type with no data behind it.
    """
    rows = connection.execute(
        f'SELECT DISTINCT "resourceType" FROM "{relation}" '
        'WHERE "resourceType" IS NOT NULL ORDER BY 1'
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


#: `meta.lastUpdated` as a comparable instant. A resource the server has no
#: update time for (a fixture loaded straight into the table) reads as the epoch,
#: which the IG explicitly allows: "_since" filtering "MAY include these
#: resources in a response irrespective of the _since value supplied by a client".
_LAST_UPDATED_SQL = (
    "COALESCE("
    "TRY_CAST(json_extract_string(\"resource\", '$.meta.lastUpdated') AS TIMESTAMPTZ), "
    "TIMESTAMPTZ '1970-01-01 00:00:00+00')"
)


def type_query(job: ExportJob, resource_type: str) -> tuple[str, list[Any]]:
    """SQL for one output file: newest version, ordered, bounded by the instants."""
    clauses = ['"resourceType" = ?', f"{_LAST_UPDATED_SQL} <= ?::TIMESTAMPTZ"]
    params: list[Any] = [resource_type, job.transaction_time]
    if job.since is not None:
        clauses.append(f"{_LAST_UPDATED_SQL} > ?::TIMESTAMPTZ")
        params.append(job.since)
    sql = (
        f'SELECT "resource" FROM "{job.relation}" '
        f"WHERE {' AND '.join(clauses)} ORDER BY \"id\""
    )
    return sql, params


def ndjson_line(resource: Any) -> bytes:
    """One resource as exactly one NDJSON line."""
    if isinstance(resource, (bytes, bytearray, memoryview)):
        text = bytes(resource).decode("utf-8")
    elif isinstance(resource, str):
        text = resource
    else:  # a JSON column, or a row written by something else
        text = json.dumps(resource, ensure_ascii=False, separators=(",", ":"))
    if "\n" in text or "\r" in text:
        # Pretty-printed JSON: NDJSON needs the object on a single line.
        text = json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    return (text.strip() + "\n").encode("utf-8")


def iter_file(path: Path, *, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
    """Yield a finished output file in chunks, so a download never buffers."""
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                return
            yield chunk


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


@dataclass
class ExportJob:
    """One export, from kick-off to expiry."""

    id: str
    base_url: str
    request_url: str
    transaction_time: str
    types: tuple[str, ...]
    relation: str
    since: str | None
    directory: Path
    output_format: str = DEFAULT_OUTPUT_FORMAT
    status: str = "accepted"
    progress: str = "in progress"
    output: list[dict[str, Any]] = field(default_factory=list)
    #: Always empty today: a per-resource failure aborts the type and is a 500.
    error: list[dict[str, Any]] = field(default_factory=list)
    failure: str | None = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    cancelled: threading.Event = field(default_factory=threading.Event)
    thread: Any = None

    def file_path(self, resource_type: str) -> Path:
        """Path of one output file. The type is validated, never a path."""
        return self.directory / f"{resource_type}.ndjson"


class ExportManager:
    """Owns in-flight exports: kick-off, polling, cancellation, expiry.

    One job = one thread + one private directory. The worker reads through its
    **own** DuckDB cursor (a second connection to the same database), so a
    long export never holds the shared connection lock: a slow export cannot
    stall a single query on this server.
    """

    def __init__(
        self,
        connection: Any,
        *,
        config: ServeConfig,
        lock: Any = None,
        ttl_seconds: float = 3600.0,
        rows_per_batch: int = ROWS_PER_BATCH,
        directory: str | None = None,
    ) -> None:
        self._connection = connection
        self._config = config
        self._lock = lock
        self._ttl = max(1.0, float(ttl_seconds))
        self._batch = max(1, int(rows_per_batch))
        self._root = (
            Path(directory) if directory else Path(tempfile.mkdtemp(prefix="fhir4ds-export-"))
        )
        self._root.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, ExportJob] = {}
        self._jobs_lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------

    def kickoff(
        self,
        *,
        base_url: str,
        request_url: str,
        types: tuple[str, ...],
        since: str | None,
        relation: str,
        output_format: str = DEFAULT_OUTPUT_FORMAT,
    ) -> ExportJob:
        """Create a job, start its worker, and return it (still ``accepted``)."""
        self._purge_expired()
        job_id = uuid.uuid4().hex
        now = time.time()
        job = ExportJob(
            id=job_id,
            base_url=base_url,
            request_url=request_url,
            transaction_time=utc_now_instant(),
            types=tuple(types),
            since=since,
            relation=relation,
            directory=self._root / job_id,
            output_format=output_format,
            expires_at=now + self._ttl,
        )
        job.directory.mkdir(parents=True, exist_ok=True)
        with self._jobs_lock:
            self._jobs[job_id] = job
        thread = threading.Thread(
            target=self._run, args=(job,), name=f"fhir4ds-export-{job_id[:8]}", daemon=True
        )
        job.thread = thread
        thread.start()
        return job

    def get(self, job_id: str) -> ExportJob:
        """The live job, or a typed 404 (an expired job is gone, per expiry)."""
        job = self._jobs.get(job_id)
        if job is None:
            raise not_found(
                f"No export job {job_id!r} is running: an unknown, cancelled or "
                "expired job has no status. Start a new export with GET $export.",
                expression=["job"],
            )
        if time.time() >= job.expires_at:
            self._discard(job)
            raise not_found(
                f"Export job {job_id!r} expired at {http_date(job.expires_at)}; its "
                "files are no longer available. Start a new export with GET $export.",
                expression=["job"],
            )
        return job

    def cancel(self, job_id: str) -> ExportJob:
        """Cancel a job (the IG's Bulk Data Delete Request)."""
        job = self.get(job_id)
        job.cancelled.set()
        with self._jobs_lock:
            self._jobs.pop(job_id, None)
        if job.thread is None or not job.thread.is_alive():
            shutil.rmtree(job.directory, ignore_errors=True)
        return job

    def shutdown(self) -> None:
        """Stop every worker and delete every file (server shutdown)."""
        with self._jobs_lock:
            jobs = list(self._jobs.values())
            self._jobs.clear()
        for job in jobs:
            job.cancelled.set()
            thread = job.thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=5)
        shutil.rmtree(self._root, ignore_errors=True)

    def manifest(self, job: ExportJob) -> dict[str, Any]:
        """The completion manifest export.html mandates ("Response - Output Manifest")."""
        return {
            "transactionTime": job.transaction_time,
            "request": job.request_url,
            # The IG's three required fields, plus the array it requires even
            # when empty ("If there are no relevant messages, the server SHOULD
            # return an empty array").
            "requiresAccessToken": False,
            "output": list(job.output),
            "error": list(job.error),
        }

    def progress(self, job: ExportJob) -> str:
        """An ``X-Progress`` description below the IG's 100-character limit."""
        text = job.progress
        if job.status == "complete":
            text = f"export complete: {len(job.output)} file(s)"
        elif job.status == "failed":
            text = "export failed"
        return text[:_MAX_PROGRESS]

    # -- internals -------------------------------------------------------

    def _purge_expired(self) -> None:
        now = time.time()
        with self._jobs_lock:
            stale = [job for job in self._jobs.values() if now >= job.expires_at]
        for job in stale:
            self._discard(job)

    def _discard(self, job: ExportJob) -> None:
        with self._jobs_lock:
            self._jobs.pop(job.id, None)
        job.cancelled.set()
        shutil.rmtree(job.directory, ignore_errors=True)

    def _cursor(self) -> Any:
        """A second connection to the same database (never the shared one)."""
        if self._lock is not None:
            with self._lock:
                return self._connection.cursor()
        return self._connection.cursor()

    def _close(self, cursor: Any) -> None:
        if self._lock is not None:
            with self._lock:
                cursor.close()
        else:  # pragma: no cover - lock is always passed by create_app
            cursor.close()

    def _run(self, job: ExportJob) -> None:
        """The worker: one file per type, spooled to disk, then ``complete``."""
        job.status = "running"
        total = len(job.types)
        cursor = None
        try:
            cursor = self._cursor()
            for index, resource_type in enumerate(job.types, start=1):
                if job.cancelled.is_set():
                    return
                count = self._write_type(cursor, job, resource_type)
                if job.cancelled.is_set():
                    return
                if count:
                    job.output.append(
                        {
                            "type": resource_type,
                            "url": file_url(job.base_url, job.id, resource_type),
                            "count": count,
                        }
                    )
                job.progress = f"{index} of {total} resource types exported"
            job.status = "complete"
            job.progress = f"export complete: {len(job.output)} file(s)"
        except Exception as exc:  # noqa: BLE001 - surfaced to the poller, never a crash
            job.failure = f"{type(exc).__name__}: {exc}"
            job.status = "failed"
            logger.warning("export %s failed: %s", job.id, job.failure)
        finally:
            if cursor is not None:
                try:
                    self._close(cursor)
                except Exception:  # noqa: BLE001 - shutdown may have closed it
                    pass

    def _write_type(self, cursor: Any, job: ExportJob, resource_type: str) -> int:
        """Stream one resource type into its NDJSON file; return the row count."""
        sql, params = type_query(job, resource_type)
        cursor.execute(sql, params)
        target = job.file_path(resource_type)
        count = 0
        with target.open("wb") as handle:
            while not job.cancelled.is_set():
                rows = cursor.fetchmany(self._batch)
                if not rows:
                    break
                for (resource,) in rows:
                    handle.write(ndjson_line(resource))
                    count += 1
        if count == 0 and not job.cancelled.is_set():
            # "If no resources are returned from the kick-off request, the
            # server SHOULD return an empty array" — no empty file, no entry.
            target.unlink(missing_ok=True)
        return count


__all__ = [
    "ACCEPTED_OUTPUT_FORMATS",
    "CHUNK_SIZE",
    "DEFAULT_OUTPUT_FORMAT",
    "ExportJob",
    "ExportManager",
    "ExportRequest",
    "FILE_PATH_PREFIX",
    "KICKOFF_PARAMETERS",
    "KICKOFF_PATH",
    "NDJSON_MEDIA_TYPE",
    "ROWS_PER_BATCH",
    "STATUS_PATH_PREFIX",
    "available_types",
    "client_base_url",
    "collect_parameters",
    "export_relation",
    "file_url",
    "http_date",
    "iter_file",
    "ndjson_line",
    "normalize_output_format",
    "parse_request",
    "split_types",
    "status_url",
    "type_query",
    "validate_instant",
    "validate_types",
]
