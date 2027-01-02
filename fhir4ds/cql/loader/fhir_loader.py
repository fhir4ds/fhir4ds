# src/cql_py/loader/fhir_loader.py
from __future__ import annotations

import functools
import json
import logging
import re
import threading
from pathlib import Path
from typing import Union, List, Optional, Any, Callable, TYPE_CHECKING
from urllib.parse import urlparse
from weakref import WeakKeyDictionary, WeakSet
try:
    import duckdb
except ImportError:
    duckdb = None  # type: ignore[assignment]

from fhir4ds.bulk_insert import insert_rows
from fhir4ds.sources.base import quote_identifier
from fhir4ds.sources.grammar import R4_ID_PATTERN

# Single source of truth for ValueSet -> enumerable-code extraction. Bound
# under the historical private name because `fhir4ds.devserver.api` imports it.
from fhir4ds.cql.valueset_codes import (
    extract_codes_from_valueset_resource as _extract_codes_from_valueset_resource,
)

if TYPE_CHECKING:  # pragma: no cover - import-time only
    # Forward-import AutoCoder and NotesPipeline only for type checkers —
    # never imported at runtime to preserve the loader's zero-dep default.
    # Both are passed in by callers; we never construct one inside the
    # loader.
    from .auto_coder import AutoCoder
    from .notes_pipeline import NotesPipeline

_logger = logging.getLogger(__name__)

# Per-connection caches. WeakKeyDictionary ensures entries are cleaned up
# when DuckDB connections are garbage-collected.  Protected by a lock for
# thread safety when multiple threads register UDFs on different connections.
_CACHE_LOCK = threading.Lock()
_VALUESET_UDF_CACHE_BY_CONNECTION = WeakKeyDictionary()
# Rows-per-statement ceiling for the scoped valueset cache refresh IN-lists.
_VALUESET_REFRESH_CHUNK = 500
# The native ValueSet-membership scalar functions; a Python-UDF macro of the
# same name (from a non-native refresh) shadows them and is dropped.
_NATIVE_VALUESET_MEMBERSHIP_NAMES = ("in_valueset", "fhirpath_in_valueset")

_CLOSED_CONNECTION_ERRORS: tuple = (
    (duckdb.ConnectionException,) if duckdb is not None else ()
)

# FHIR R4 references.html §2.3.0.2 publishes the literal-reference grammar:
#   ((http|https)://([A-Za-z0-9\-\.\:\%\$\]*/)+)?
#   (Patient|...)/[A-Za-z0-9\-\.]{1,64}(/_history/[A-Za-z0-9\-\.]{1,64})?
# One type segment, one id, an optional version — NO empty segment, NO trailing
# slash. These are the same anchored shapes `FileSystemSource._raw_fhir_patient_ref_sql`
# matches, so the loader and the raw-JSON adapter attribute the same patient for
# any document (v0.0.29 QA-D06-001: the loader's `split('/')` with empty segments
# dropped attributed `Patient/p1/`, `/Patient/p1`, `Patient//p1` and even
# `urn:uuid:`, and a list-form reference picked a DIFFERENT patient per mode).
# The id segment is the R4 id grammar ([A-Za-z0-9\-.]{1,64}), the same class the
# adapter's SQL regex uses (QA-D06-009, v0.0.31: a control character inside the id
# matched ``[^/]+`` on one side and nothing on the other).
_ID_SEGMENT = "(" + R4_ID_PATTERN + ")"
_PATIENT_REFERENCE_PATTERNS = (
    re.compile(r"\APatient/" + _ID_SEGMENT + r"\Z"),
    re.compile(r"\APatient/" + _ID_SEGMENT + r"/_history/" + _ID_SEGMENT + r"\Z"),
    re.compile(r"\Ahttps?://.*/Patient/" + _ID_SEGMENT + r"\Z"),
    re.compile(r"\Ahttps?://.*/Patient/" + _ID_SEGMENT + r"/_history/" + _ID_SEGMENT + r"\Z"),
)
_URN_UUID_REFERENCE = re.compile(r"\Aurn:uuid:([^\r\n]+)\Z")


def _decoded_lines(handle, path: Path):
    """Yield a text handle's lines, attributing a decode failure to the file (QA-D06-002).

    ``load_file`` wraps the same bytes as ``Invalid FHIR JSON in <path>``; a raw
    ``UnicodeDecodeError`` out of ``load_ndjson`` named neither the file nor the
    line, which is what an operator needs to find a Windows-1252 export.
    """
    try:
        for line in handle:
            yield line
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"Invalid FHIR JSON in {path}: the file is not valid UTF-8 ({exc})"
        ) from exc


def _patient_id_from_reference(reference: str) -> Optional[str]:
    """The Patient id a FHIR R4 reference names, or ``None`` when it names nobody.

    Accepts only the well-formed shapes the R4 reference grammar allows: a
    relative ``Patient/{id}``, an absolute URL ending ``/Patient/{id}``, either
    with an optional ``/_history/{vid}`` (resolved to the current id), and a
    bundle-local ``urn:uuid:{id}``. A trailing slash, an empty segment, a bare
    id, a contained-resource fragment (``#id``) or a reference to another
    resource type (``Group/{id}``) attributes nothing.
    """
    urn = _URN_UUID_REFERENCE.match(reference)
    if urn:
        return urn.group(1)
    for pattern in _PATIENT_REFERENCE_PATTERNS:
        match = pattern.match(reference)
        if match:
            return match.group(1)
    return None


def _translate_closed_connection(operation: str):
    """Re-raise a raw DuckDB closed-connection error as a namespaced one (INV-8).

    A bare `duckdb.ConnectionException: Connection Error: Connection already
    closed!` names no FHIR4DS operation, so in a long pipeline the caller cannot
    tell which call failed — and only two of this class's methods used to say
    "Cannot <op>: DuckDB connection is closed". The guard is a message
    translation (no extra query on the happy path) and is idempotent: an
    already-namespaced message passes through unchanged.
    """

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            try:
                return fn(self, *args, **kwargs)
            except _CLOSED_CONNECTION_ERRORS as exc:
                if str(exc).startswith("Cannot "):
                    raise
                raise duckdb.ConnectionException(
                    f"Cannot {operation}: DuckDB connection is closed"
                ) from exc

        return wrapper

    return decorate
_VALUESET_UDF_REGISTERED_CONNECTIONS = WeakSet()
_FHIR_RESOURCE_TYPE_RE = re.compile(r"\A[A-Z][A-Za-z0-9]*\Z")
_FHIR_ID_RE = re.compile(r"\A" + R4_ID_PATTERN + r"\Z")


def _has_lone_surrogate_json(serialized: str) -> bool:
    """Return True if JSON text contains any unpaired UTF-16 surrogate escape.

    A left-to-right JSON escape scanner (not a ``(?<!\\\\)`` regex lookbehind)
    handles arbitrary backslash runs (e.g. ``\\\\\\ud800`` = literal backslash +
    lone surrogate) and escaped high-surrogate lookalikes (``\\\\ud83d\\ude00``)
    while accepting valid surrogate pairs (``\\ud83d\\ude00``) and literal
    ``\\\\ud800`` text.
    """
    if "\\ud" not in serialized and "\\uD" not in serialized:
        return False
    i = 0
    n = len(serialized)
    while i < n:
        if serialized[i] != "\\":
            i += 1
            continue
        if i + 1 >= n:
            return False
        nxt = serialized[i + 1]
        if nxt == "u" and i + 6 <= n:
            try:
                code = int(serialized[i + 2 : i + 6], 16)
            except ValueError:
                i += 2
                continue
            if 0xD800 <= code <= 0xDBFF:
                # High surrogate: must be immediately followed by an unescaped low surrogate
                if i + 12 <= n and serialized[i + 6 : i + 8] == "\\u":
                    try:
                        low = int(serialized[i + 8 : i + 12], 16)
                    except ValueError:
                        return True
                    if 0xDC00 <= low <= 0xDFFF:
                        i += 12
                        continue
                return True
            if 0xDC00 <= code <= 0xDFFF:
                return True
            i += 6
            continue
        # Any other JSON escape (including ``\\``) consumes 2 characters.
        i += 2
    return False

#: FHIR R4 Bundle.type is 1..1, code, required binding to BundleType.
#: Source: https://hl7.org/fhir/R4/valueset-bundle-type.html
_FHIR_BUNDLE_TYPES: frozenset[str] = frozenset({
    "document",
    "message",
    "transaction",
    "transaction-response",
    "batch",
    "batch-response",
    "history",
    "searchset",
    "collection",
})


def _fhir_json_loads(text: str) -> Any:
    """json.loads rejecting duplicate JSON members.

    FHIR R4 json.html: "Property names SHALL be unique." — a FHIR JSON
    document with duplicate members is invalid, so decode boundaries reject
    it instead of silently keeping the last value.
    """

    def _unique_members(pairs: list[tuple[str, Any]]) -> dict:
        obj: dict = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(
                    f"Duplicate JSON member {key!r}; FHIR requires property "
                    "names to be unique (FHIR R4 json.html)"
                )
            obj[key] = value
        return obj

    try:
        return json.loads(text, object_pairs_hook=_unique_members)
    except RecursionError:
        raise ValueError(
            "Resource nesting is too deep to parse as standard JSON."
        ) from None


def _validate_resource_identity(resource: dict) -> tuple[str, str | None]:
    resource_type = resource.get("resourceType")
    if not resource_type:
        raise ValueError(
            "Resource must have a 'resourceType' field. "
            f"Got keys: {sorted(resource.keys())}"
        )
    if not isinstance(resource_type, str):
        raise ValueError(
            f"'resourceType' must be a string, got {type(resource_type).__name__}: "
            f"{resource_type!r}"
        )
    if not _FHIR_RESOURCE_TYPE_RE.match(resource_type):
        raise ValueError(
            f"'resourceType' must be an ASCII FHIR resource type name, got {resource_type!r}"
        )

    resource_id = resource.get("id")
    if resource_id is not None:
        if not isinstance(resource_id, str):
            raise ValueError(
                f"Resource 'id' must be a string per FHIR R4 spec, "
                f"got {type(resource_id).__name__}: {resource_id!r}"
            )
        if not _FHIR_ID_RE.match(resource_id):
            raise ValueError(
                f"Resource 'id' must match the FHIR id pattern [A-Za-z0-9-.]{{1,64}}, "
                f"got {resource_id!r}"
            )
    return resource_type, resource_id


def _validate_bundle_type(bundle: dict) -> None:
    """FHIR R4 Bundle.type is 1..1 with a required binding to BundleType.

    Every ingestion mode reads a Bundle document the same way (``load_bundle``,
    a Bundle as an NDJSON line, a nested Bundle entry): an unknown type is a
    ValueError here instead of one stored Bundle row whose entries never load.
    https://hl7.org/fhir/R4/bundle-definitions.html#Bundle.type
    """
    bundle_type = bundle.get("type")
    if not isinstance(bundle_type, str) or not bundle_type:
        raise ValueError(
            "Bundle.type is required (FHIR R4 1..1 cardinality) but "
            f"got {bundle_type!r}"
        )
    if bundle_type not in _FHIR_BUNDLE_TYPES:
        raise ValueError(
            f"Bundle.type {bundle_type!r} is not a valid FHIR R4 "
            f"BundleType code. Expected one of: "
            f"{sorted(_FHIR_BUNDLE_TYPES)}"
        )


def _serialize_resource(resource: dict) -> str:
    try:
        serialized = json.dumps(resource, allow_nan=False)
    except RecursionError as exc:
        raise ValueError(
            "Resource nesting is too deep to serialize as standard JSON."
        ) from exc
    except ValueError as exc:
        raise ValueError(
            "Resource contains values that cannot be represented as standard JSON "
            "(for example NaN/Infinity values or circular references)."
        ) from exc
    except TypeError as exc:
        raise ValueError(
            "Resource contains values that cannot be represented as standard JSON "
            f"(for example datetime, Decimal, bytes, or set values): {exc}"
        ) from exc
    if _has_lone_surrogate_json(serialized):
        # DuckDB rejects lone surrogates at INSERT time with a byte-offset
        # ConversionException and no location attribution; fail at the
        # validation boundary instead (RFC 8259 §7).
        raise ValueError(
            "Resource contains unpaired Unicode surrogates that cannot be "
            "represented in standard JSON (RFC 8259 §7)."
        )
    return serialized


class FHIRDataLoader:
    """
    Load FHIR resources into DuckDB for CQL evaluation.

    Creates a single `resources` table with columns:
    - id VARCHAR
    - resourceType VARCHAR
    - resource JSON
    - patient_ref VARCHAR

    Example:
        loader = FHIRDataLoader(con)
        loader.load_directory(Path("./fhir-data"))
        loader.load_file(Path("./bundle.json"))
        loader.load_ndjson(Path("./patients.ndjson"))
    """

    def __init__(
        self,
        con: duckdb.DuckDBPyConnection,
        table_name: str = "resources",
        create_table: bool = True,
        auto_coder: "Optional[AutoCoder]" = None,
        notes_pipeline: "Optional[NotesPipeline]" = None,
    ):
        if con is None:
            raise TypeError("Expected a DuckDB connection for 'con', got None")
        if not isinstance(con, duckdb.DuckDBPyConnection):
            raise TypeError(
                f"Expected a DuckDB connection for 'con', got {type(con).__name__}"
            )
        # Closed-connection guard, mirroring load_resource so construction
        # fails with the same actionable wrap instead of a raw error from
        # _create_table.
        try:
            con.execute("SELECT 1").fetchone()
        except duckdb.ConnectionException:
            raise duckdb.ConnectionException(
                "Cannot create FHIRDataLoader: DuckDB connection is closed"
            ) from None
        except duckdb.Error:
            pass  # connection is alive, other DuckDB errors are expected
        self.con = con
        if not isinstance(table_name, str) or not table_name.isidentifier():
            raise ValueError(
                f"table_name must be a valid SQL identifier, got {table_name!r}"
            )
        self.table_name = table_name
        self._quoted_table_name = quote_identifier(table_name)
        # Optional Phase 2 auto-coder. With ``auto_coder=None`` (default),
        # loader behavior is byte-identical to pre-Phase-2 (INV-1).
        # Stored on the instance so all entry points (load_resource,
        # load_resources, load_bundle/load_file/load_ndjson/load_directory/
        # load_from_url which delegate) get the augmentation hook for free.
        self._auto_coder = auto_coder
        # Optional Phase 4 notes pipeline. With ``notes_pipeline=None``
        # (default), loader behavior is byte-identical to pre-Phase-4
        # (INV-1 / Phase 4 SCOPE REDUCTION invariant). When set, the
        # loader appends derived Conditions alongside each source
        # resource via ``notes_pipeline.extract_conditions(resource)``.
        self._notes_pipeline = notes_pipeline
        # Share one mutable cache per DuckDB connection so repeated FHIRDataLoader
        # instances update the same _in_valueset_python closure in-place.
        with _CACHE_LOCK:
            shared_cache = _VALUESET_UDF_CACHE_BY_CONNECTION.get(con)
            if shared_cache is None:
                shared_cache = {}
                _VALUESET_UDF_CACHE_BY_CONNECTION[con] = shared_cache
        self._valueset_udf_cache: dict = shared_cache
        # Probed lazily: does the loaded CQL extension expose its valueset cache?
        self._cpp_cache_available: Optional[bool] = None
        if create_table:
            self._create_table()

    def _create_table(self) -> None:
        """Create the resources table if it doesn't exist.

        Deduplication is handled at the application level by
        ``load_resource()``, which performs delete-before-insert for
        resources with matching (id, resourceType).  No UNIQUE index
        is added because external callers (e.g., the benchmark runner)
        may legitimately insert rows with the same (id, resourceType)
        but different context (e.g., source_measure scoping).
        """
        tbl = self._quoted_table_name
        self.con.execute(f"""
            CREATE TABLE IF NOT EXISTS {tbl} (
                id VARCHAR,
                resourceType VARCHAR,
                resource JSON,
                patient_ref VARCHAR
            )
        """)
        self._register_resolve_macro()

    def _register_resolve_macro(self) -> None:
        """Register the CQL resolve() macro that follows FHIR references.

        The macro performs a correlated subquery against the resources table
        to look up the referenced resource by ``ResourceType/id``, a full URL
        ending in ``ResourceType/id``, a bare resource id, or a JSON Reference
        object containing any of those reference forms. Version-specific
        references (``ResourceType/id/_history/{vid}``, FHIR R4
        references.html §2.3.0.4) have the version suffix stripped and
        resolve to the current stored version of the resource.
        """
        tbl = self._quoted_table_name
        try:
            self.con.execute(f"""
                CREATE OR REPLACE MACRO resolve(ref) AS (
                    WITH _raw AS (
                        SELECT CASE
                            WHEN ref IS NULL THEN NULL
                            WHEN LTRIM(ref::VARCHAR) LIKE '{{%'
                                THEN json_extract_string(ref::VARCHAR, '$.reference')
                            ELSE regexp_replace(ref::VARCHAR, '^"|"$', '', 'g')
                        END AS raw_ref
                    ),
                    _ref AS (
                        SELECT raw_ref,
                               regexp_replace(raw_ref, '/_history/[^/]+$', '') AS path_ref
                        FROM _raw
                    )
                    SELECT r.resource FROM {tbl} r
                    CROSS JOIN _ref
                    WHERE ref IS NOT NULL
                    AND raw_ref IS NOT NULL
                    AND r.id = regexp_replace(split_part(path_ref, '/', -1), '^urn:uuid:', '')
                    AND (
                        split_part(path_ref, '/', -2) = ''
                        OR r.resourceType = split_part(path_ref, '/', -2)
                    )
                    LIMIT 1
                )
            """)
        except Exception:
            _logger.debug("resolve() macro registration skipped (table may not exist)")

    def _extract_patient_ref(self, resource: dict) -> Optional[str]:
        """
        Extract the patient identity from a FHIR resource.

        - For Patient resources: returns the resource id.
        - For other resources: extracts from ``subject``, ``patient``,
          ``beneficiary``, or ``for`` when the reference is Patient-typed
          (``Patient/{id}``, an absolute URL ending ``/Patient/{id}``, or a
          version-specific ``Patient/{id}/_history/{vid}`` resolved to the
          current id), or a bundle-local ``urn:uuid:`` reference whose
          target type is not expressed in the URL.
        - Returns None when the reference targets another resource type
          (e.g. ``Group/{id}``, ``Location/{id}``), is a bare id, or is not a
          well-formed FHIR reference (a trailing slash, an empty segment, an
          empty ``urn:uuid:``), so non-patient subjects cannot fabricate
          phantom patient ids in patient-context evaluation.

        The accepted shapes are exactly the R4 reference grammar, which
        ``FileSystemSource._raw_fhir_patient_ref_sql`` also matches: one
        document therefore attributes the SAME patient whichever ingestion
        mode reads it (v0.0.29 QA-D06-001).
        """
        resource_type = resource.get("resourceType")

        if resource_type == "Patient":
            return resource.get("id")

        # ``for`` is the patient compartment reference for Task (FHIR R4:
        # Task.for 0..1 Reference(Patient|RelatedPerson|...) — the same
        # Patient-typed guard applies; without it CMS50-style
        # [Task: "Fulfill"] retrieves are invisible in patient context).
        for path in ("subject", "patient", "beneficiary", "for"):
            value = resource.get(path)
            # List-valued patient references (e.g. Appointment.patient 0..*
            # in FHIR R4) are scanned for the first Patient-typed entry.
            candidates = value if isinstance(value, list) else [value]
            for ref_obj in candidates:
                if not isinstance(ref_obj, dict):
                    continue
                reference = ref_obj.get("reference")
                if not reference or not isinstance(reference, str):
                    continue
                patient_id = _patient_id_from_reference(reference)
                if patient_id is not None:
                    return patient_id

        return None

    def load_resource(self, resource: dict) -> None:
        """Load a single FHIR resource.

        If a resource with the same (id, resourceType) already exists,
        it is replaced with the new version.  Resources without an id
        are inserted without deduplication.

        Raises:
            TypeError: If resource is not a dict.
            ValueError: If resource lacks a valid 'resourceType' field.
            duckdb.ConnectionException: If the underlying connection is
                closed (mirrors the ``evaluate_measure`` wrap pattern so
                callers get an actionable fhir4ds-typed message instead
                of the raw DuckDB string).
        """
        if not isinstance(resource, dict):
            raise TypeError(
                f"Expected dict, got {type(resource).__name__}"
            )
        # Closed-connection guard (QA-015). Mirrors cql/__init__.py:384-389.
        try:
            self.con.execute("SELECT 1").fetchone()
        except duckdb.ConnectionException:
            raise duckdb.ConnectionException(
                "Cannot load FHIR resource: DuckDB connection is closed"
            ) from None
        except duckdb.Error:
            pass  # connection is alive, other DuckDB errors are expected
        # Phase 2 augmentation hook — runs BEFORE validate/serialize so the
        # auto-coder can append Codings to text-only CodeableConcepts. With
        # ``self._auto_coder is None`` (the default) this branch is skipped
        # entirely and behavior is byte-identical to pre-Phase-2 (INV-1).
        if self._auto_coder is not None:
            self._auto_coder.augment_resource(resource)
        resource_type, resource_id = _validate_resource_identity(resource)
        patient_ref = self._extract_patient_ref(resource)
        resource_json = _serialize_resource(resource)

        # QA-D06-001 (v0.0.33): the source resource is one atomic write,
        # like the batch path, so a failed INSERT can no longer leave the
        # previous version deleted. The derived Conditions below are a
        # SECOND `_atomic_write`: a failure writing them leaves the source
        # row committed (two transactions, not one).
        self._atomic_write(
            lambda: self._write_rows([(resource_id, resource_type, resource_json, patient_ref)])
        )

        # Phase 4 notes-pipeline hook — runs AFTER the source resource is
        # loaded, in its own atomic write (see above). With
        # ``self._notes_pipeline is None`` (default) this branch is
        # skipped entirely and behavior is byte-identical to pre-Phase-4.
        # ``extract_conditions`` NEVER raises (Phase 4 INV-3) and returns
        # ``[]`` for Condition source resources (Phase 4 INV-4) so batch
        # loads cannot enter an infinite loop.
        if self._notes_pipeline is not None:
            derived = self._notes_pipeline.extract_conditions(resource)
            derived_rows: list[tuple] = []
            for derived_resource in derived or []:
                if not isinstance(derived_resource, dict):
                    continue
                try:
                    d_type, d_id = _validate_resource_identity(derived_resource)
                    d_patient_ref = self._extract_patient_ref(derived_resource)
                    d_json = _serialize_resource(derived_resource)
                except (TypeError, ValueError) as exc:
                    _logger.warning(
                        "Skipping invalid derived Condition from %s/%s: %s",
                        resource_type, resource_id, exc,
                    )
                    continue
                derived_rows.append((d_id, d_type, d_json, d_patient_ref))
            if derived_rows:
                self._atomic_write(lambda: self._write_rows(derived_rows))

    def _write_rows(self, rows: list[tuple]) -> None:
        """Delete each row's previous version, then insert the rows."""
        for row_id, row_type, _row_json, _row_ref in rows:
            if row_id is not None and row_type is not None:
                self.con.execute(
                    f"DELETE FROM {self._quoted_table_name} WHERE id = ? AND resourceType = ?",
                    [row_id, row_type],
                )
        if rows:
            # The one bulk row-write path (``fhir4ds.bulk_insert``); it runs in
            # the transaction ``_atomic_write`` opened.
            insert_rows(self.con, self.table_name, rows)

    def _atomic_write(self, write: Callable[[], None]) -> None:
        """Run ``write`` as one all-or-nothing write.

        DuckDB autocommits each statement, so a DELETE that succeeded
        followed by an INSERT that failed (a caller-owned table with a
        constraint the stock table lacks) left the previous version gone
        (QA-D06-001). A caller that has already opened a transaction keeps
        ownership of it (DuckDB then aborts that transaction on the error).
        """
        owns_transaction = not self._caller_owns_transaction()
        if owns_transaction:
            self.con.execute("BEGIN TRANSACTION")
        try:
            write()
        except BaseException:
            if owns_transaction:
                try:
                    self.con.execute("ROLLBACK")
                except duckdb.Error as rollback_exc:
                    # A dead connection fails the rollback too; the caller
                    # must still see the error that failed the write.
                    _logger.warning(
                        "ROLLBACK after a failed write of %s did not run: %s",
                        self.table_name, rollback_exc,
                    )
            raise
        if owns_transaction:
            self.con.execute("COMMIT")

    @_translate_closed_connection("load FHIR resources")
    def load_resources(self, resources: list[dict]) -> int:
        """Load multiple FHIR resources in a single batch.

        Uses executemany for better performance than individual
        load_resource() calls. Deduplicates by (id, resourceType) — when
        the same identity appears multiple times, only the last entry is kept.

        Args:
            resources: List of FHIR resource dicts.

        Returns:
            Number of unique resources loaded.

        Raises:
            TypeError: If any resource is not a dict.
            ValueError: If any resource lacks a valid 'resourceType' field.
        """
        if resources is None:
            raise TypeError("Expected list of FHIR resource dicts, got None")
        if not isinstance(resources, list):
            raise TypeError(
                f"Expected list of FHIR resource dicts, got {type(resources).__name__}"
            )
        if not resources:
            return 0

        # Phase 2 augmentation pre-pass (FDD Step 3). When an AutoCoder
        # is configured, run its batch-aware augmentation once over the
        # entire input list BEFORE the row-build loop. With
        # ``batch_size=1`` (the default), ``augment_resources`` delegates
        # to ``augment_resource`` per resource — byte-identical to the
        # pre-feature code path. ``augment_resources`` MUST NOT raise
        # (INV-9 propagated through the batch boundary).
        if self._auto_coder is not None:
            self._auto_coder.augment_resources(resources)

        # Phase 4 notes-pipeline pre-pass (FDD Step 3). When a
        # NotesPipeline is configured, run its batch-aware extraction
        # once. The returned list-of-lists is indexed by input position
        # so the row-build loop can attach derived Conditions to the
        # right source resource. ``extract_conditions_batch`` MUST NOT
        # raise (INV-3 / INV-A4 propagated through the batch boundary).
        derived_per_resource: list[list[dict]] | None = None
        if self._notes_pipeline is not None:
            derived_per_resource = self._notes_pipeline.extract_conditions_batch(
                resources
            )
            # Defensive: batch contract is len(out) == len(resources).
            # If a future bug returns a different shape, fall back to
            # per-resource extraction so the load still completes.
            if derived_per_resource is None or len(derived_per_resource) != len(resources):
                _logger.warning(
                    "extract_conditions_batch returned shape %r; falling "
                    "back to per-resource extraction.",
                    None if derived_per_resource is None else len(derived_per_resource),
                )
                derived_per_resource = [
                    self._notes_pipeline.extract_conditions(r) for r in resources
                ]

        # Build rows and deduplicate: last-write-wins for same (id, resourceType)
        seen: dict[tuple[str, str], int] = {}
        rows: list[tuple] = []
        dedup_count = 0
        for index, resource in enumerate(resources):
            if not isinstance(resource, dict):
                raise TypeError(f"Expected dict, got {type(resource).__name__}")
            # Phase 2 augmentation already ran in the pre-pass above.
            resource_type, resource_id = _validate_resource_identity(resource)
            if resource_type == "Bundle":
                try:
                    _validate_bundle_type(resource)
                except ValueError as exc:
                    raise ValueError(
                        f"Invalid FHIR resource at resources[{index}]: {exc}"
                    ) from exc
            patient_ref = self._extract_patient_ref(resource)
            resource_json = _serialize_resource(resource)
            row = (resource_id, resource_type, resource_json, patient_ref)
            if resource_id is not None:
                key = (resource_id, resource_type)
                if key in seen:
                    # Distinguish source-source dedup (a repeat of the
                    # same input row, last-write-wins per FHIR R4 id
                    # uniqueness) from cross-source/derived collisions
                    # (a derived Condition sharing a source resource's
                    # ``(id, resourceType)``). Both are logged WARNING
                    # rather than DEBUG so silent data corruption is
                    # surfaced (loader "no silent corruption" contract,
                    # QA-010). Realistic collision likelihood is low
                    # (sha256-derived ids) but the warning costs nothing.
                    _logger.warning(
                        "Duplicate resource %s/%s — overwriting earlier "
                        "row in the same batch (last-write-wins).",
                        resource_type, resource_id,
                    )
                    rows[seen[key]] = None  # type: ignore[assignment]
                    dedup_count += 1
                seen[key] = len(rows)
            rows.append(row)

            # Phase 4 notes-pipeline hook (batch path). Derived
            # Conditions were extracted in the pre-pass above; this loop
            # just serializes and inserts them. ``extract_conditions``
            # NEVER raises (Phase 4 INV-3) so a single bad resource
            # cannot poison the batch.
            if derived_per_resource is not None:
                derived_list = derived_per_resource[index]
                for derived_resource in derived_list or []:
                    if not isinstance(derived_resource, dict):
                        continue
                    try:
                        d_type, d_id = _validate_resource_identity(derived_resource)
                        d_patient_ref = self._extract_patient_ref(derived_resource)
                        d_json = _serialize_resource(derived_resource)
                    except (TypeError, ValueError) as exc:
                        _logger.warning(
                            "Skipping invalid derived Condition from %s/%s: %s",
                            resource_type, resource_id, exc,
                        )
                        continue
                    d_row = (d_id, d_type, d_json, d_patient_ref)
                    if d_id is not None:
                        d_key = (d_id, d_type)
                        if d_key in seen:
                            # Cross-source/derived collision (QA-010):
                            # the derived Condition's deterministic id
                            # matched an earlier row. Surface this as a
                            # WARNING so silent overwrites are debuggable.
                            _logger.warning(
                                "Derived Condition %s/%s collides with an "
                                "earlier resource in the same batch — "
                                "overwriting earlier row.",
                                d_type, d_id,
                            )
                            rows[seen[d_key]] = None  # type: ignore[assignment]
                            dedup_count += 1
                        seen[d_key] = len(rows)
                    rows.append(d_row)

        # Filter out replaced duplicates
        final_rows = [r for r in rows if r is not None]
        if dedup_count:
            _logger.info(
                "Loaded %d resources (%d duplicates removed)",
                len(final_rows), dedup_count,
            )

        # Remove existing duplicates in batch, then bulk insert. Prefer the
        # Arrow register + INSERT SELECT path (mirroring ``load_valuesets``):
        # duckdb ``executemany`` executes one prepared statement per row
        # (~150x slower than the bulk path for 10k+ resource batches).
        # QA-D06-001 (v0.0.31): replacing versions is one atomic write.
        # DuckDB autocommits each statement, so a DELETE that succeeded followed
        # by an INSERT that failed (a caller-owned table with a constraint the
        # stock table lacks) left the previous version gone. A caller that has
        # already opened a transaction keeps ownership of it.
        self._atomic_write(lambda: self._replace_rows(seen, final_rows))
        return len(final_rows)

    def _caller_owns_transaction(self) -> bool:
        """Whether the connection is inside a transaction the caller opened.

        DuckDB gives every autocommit statement a new ``current_transaction_id()``
        and keeps one id for the whole of an explicit transaction. A probing
        ``BEGIN`` cannot answer this: a BEGIN that fails aborts the open
        transaction.
        """
        probe = "SELECT current_transaction_id()"
        first = self.con.execute(probe).fetchone()[0]
        return first == self.con.execute(probe).fetchone()[0]

    def _replace_rows(self, seen: dict, final_rows: list) -> None:
        """Delete the replaced versions and insert ``final_rows`` (one write).

        The Arrow tables reach DuckDB through its Python replacement scan (a
        local variable named in the SQL), never through ``con.register``: a
        registered table is catalog state, and DuckDB 2.0 refuses to
        ``unregister`` it inside the aborted transaction a failed write leaves
        behind, so the cleanup masked the constraint error the caller must see.
        """
        dedup_keys = [(rid, rtype) for rid, rtype in seen.keys()]
        used_arrow = False
        try:
            import pyarrow as pa

            if dedup_keys:
                bulk_dedup_keys = pa.table({
                    "id": pa.array([k[0] for k in dedup_keys], pa.string()),
                    "resourceType": pa.array([k[1] for k in dedup_keys], pa.string()),
                })
                self.con.execute(
                    f"DELETE FROM {self._quoted_table_name} "
                    f"WHERE (id, resourceType) IN "
                    f"(SELECT id, resourceType FROM bulk_dedup_keys)"
                )
            if final_rows:
                bulk_rows = pa.table({
                    "id": pa.array([r[0] for r in final_rows], pa.string()),
                    "resourceType": pa.array([r[1] for r in final_rows], pa.string()),
                    "resource": pa.array([r[2] for r in final_rows], pa.string()),
                    "patient_ref": pa.array([r[3] for r in final_rows], pa.string()),
                })
                self.con.execute(
                    f"INSERT INTO {self._quoted_table_name} "
                    f"SELECT id, resourceType, resource::JSON, patient_ref "
                    f"FROM bulk_rows"
                )
            used_arrow = True
        except ImportError:
            used_arrow = False

        if not used_arrow:
            if dedup_keys:
                self.con.executemany(
                    f"DELETE FROM {self._quoted_table_name} WHERE id = ? AND resourceType = ?",
                    dedup_keys,
                )
            self.con.executemany(
                f"INSERT INTO {self._quoted_table_name} VALUES (?, ?, ?, ?)",
                final_rows,
            )


    @_translate_closed_connection("load FHIR bundle")
    def load_bundle(self, bundle: dict) -> int:
        """
        Load all resources from a FHIR Bundle.

        Returns the number of resources loaded.

        Raises:
            TypeError: If bundle is not a dict.
            ValueError: If bundle is not a FHIR Bundle resource, if
                Bundle.type is missing/invalid (FHIR R4 requires 1..1
                Bundle.type with required binding to BundleType), or if
                any entry resource is not a valid FHIR resource. Invalid
                entries are reported with their entry index (mirroring
                the ``load_ndjson`` per-line attribution).
        """
        if not isinstance(bundle, dict):
            raise TypeError(
                f"Expected dict for bundle, got {type(bundle).__name__}"
            )
        if bundle.get("resourceType") != "Bundle":
            raise ValueError("Expected a FHIR Bundle resource")

        # FHIR R4: Bundle.type is 1..1, code, required binding to
        # BundleType, IsModifier=true. Reject missing or unknown types
        # per the loader's fail-fast contract (GLOBAL_RULES "No Silent
        # Fallbacks"). See:
        # https://hl7.org/fhir/R4/bundle-definitions.html#Bundle.type
        _validate_bundle_type(bundle)

        entries = bundle.get("entry")
        if entries is None:
            # `entry` is 0..*: absent (or an explicit JSON null) is a legal empty bundle.
            entries = []
        if not isinstance(entries, list):
            # QA-D06-003 (v0.0.29): this guard ran AFTER `entry or []`, so every FALSY
            # non-list ({}, "", 0, false) collapsed to the empty list and loaded 0 rows
            # silently while the truthy non-list raised. Validate the SHAPE first.
            raise TypeError(
                f"Bundle.entry must be a list (Bundle.entry is 0..*), got "
                f"{type(entries).__name__}"
            )


        resources = []
        for index, entry in enumerate(entries):
            # JSON arrays never hold null (FHIR R4 json.html); ``entry: null``
            # (the whole element) is the recorded CL175 ruling, a null MEMBER
            # is not (QA-D06-004).
            if entry is None:
                raise TypeError(
                    f"Bundle.entry[{index}] is null; JSON arrays never contain null"
                )
            if not isinstance(entry, dict):
                raise TypeError(f"Bundle.entry[{index}] must be an object")
            resource = entry.get("resource")
            if resource is None:
                continue
            if not isinstance(resource, dict):
                raise TypeError(f"Bundle.entry[{index}].resource must be an object")
            if not resource:
                raise ValueError(
                    f"Bundle.entry[{index}].resource is empty; a bundled "
                    "resource must carry at least 'resourceType'"
                )
            # Per-entry FHIR validation with index attribution, mirroring
            # the load_ndjson per-line contract.
            try:
                _validate_resource_identity(resource)
                _serialize_resource(resource)
            except (TypeError, ValueError) as e:
                raise ValueError(
                    f"Invalid FHIR resource at Bundle.entry[{index}]: {e}"
                ) from e
            resources.append(resource)

        if resources:
            return self.load_resources(resources)
        return 0

    def load_file(self, path: Union[str, Path]) -> int:
        """
        Load from a JSON file.

        Automatically detects if it's a Bundle or single resource.
        Returns the number of resources loaded.

        Raises:
            ValueError: If the file contains malformed JSON. The error
                message includes the file path so the operator can
                locate the bad file in multi-file ``load_directory``
                runs (mirrors the ``load_ndjson`` per-line attribution).
            TypeError: If the JSON value is not a JSON object.
        """
        path = Path(path) if not isinstance(path, Path) else path
        try:
            # utf-8-sig tolerates a UTF-8 BOM (RFC 8259 §8.1 permits
            # ignoring it) common in Windows-origin exports, and decodes
            # plain UTF-8 identically when no BOM is present.
            data = _fhir_json_loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Malformed JSON in {path}: {e}"
            ) from e
        except ValueError as e:
            raise ValueError(
                f"Invalid FHIR JSON in {path}: {e}"
            ) from e
        if not isinstance(data, dict):
            raise TypeError(
                f"FHIR JSON file {path} must contain an object resource or Bundle, "
                f"got {type(data).__name__}"
            )
        resource_type = data.get("resourceType")

        if resource_type == "Bundle":
            return self.load_bundle(data)
        else:
            self.load_resource(data)
            return 1

    @_translate_closed_connection("load NDJSON")
    def load_ndjson(self, path: Union[str, Path], *, strict: bool = True) -> int:
        """
        Load from an NDJSON file (one resource per line).

        Returns the number of resources loaded.

        Args:
            path: Path to the NDJSON file.
            strict: If True (default), raise on malformed JSON or invalid
                FHIR resources to prevent partial loads. Per-line errors
                include the line number so the operator can locate the
                bad row. If False, skip bad lines with a warning and
                continue loading valid resources.

        Raises:
            ValueError: If strict=True and any line contains malformed
                JSON or an invalid FHIR resource (e.g. missing
                ``resourceType``, NaN/Infinity values, malformed
                ``resourceType``/``id``). Error message includes the
                1-based line number.
            TypeError: If strict=True and a line is valid JSON but not a
                JSON object.
        """
        import logging
        _logger = logging.getLogger("fhir4ds.loader")
        path = Path(path) if not isinstance(path, Path) else path
        resources = []
        # utf-8-sig tolerates a UTF-8 BOM (RFC 8259 §8.1 permits ignoring
        # it) on the first line of Windows-origin exports.
        with open(path, encoding="utf-8-sig") as f:
            lines = _decoded_lines(f, path)
            for line_num, line in enumerate(lines, 1):
                line = line.strip()
                if line:
                    try:
                        resource = _fhir_json_loads(line)
                    except json.JSONDecodeError as e:
                        if strict:
                            raise ValueError(
                                f"Malformed JSON at line {line_num} in {path}: {e}"
                            ) from e
                        _logger.warning(
                            "Skipping malformed JSON at line %d in %s: %s",
                            line_num, path, e,
                        )
                        continue
                    except ValueError as e:
                        if strict:
                            raise ValueError(
                                f"Invalid FHIR JSON at line {line_num} in {path}: {e}"
                            ) from e
                        _logger.warning(
                            "Skipping invalid FHIR JSON at line %d in %s: %s",
                            line_num, path, e,
                        )
                        continue
                    # Per-line FHIR validation. Symmetric for both
                    # strict=True (raise with line attribution) and
                    # strict=False (warn + skip). Previously strict=True
                    # only validated JSON syntax per-line and deferred
                    # FHIR validity to ``load_resources``, which raised
                    # with no line attribution on large files.
                    try:
                        if not isinstance(resource, dict):
                            raise TypeError(
                                f"Expected JSON object for FHIR resource, "
                                f"got {type(resource).__name__}"
                            )
                        _validate_resource_identity(resource)
                        if resource.get("resourceType") == "Bundle":
                            _validate_bundle_type(resource)
                        _serialize_resource(resource)
                    except (TypeError, ValueError) as e:
                        if strict:
                            raise ValueError(
                                f"Invalid FHIR resource at line {line_num} "
                                f"in {path}: {e}"
                            ) from e
                        _logger.warning(
                            "Skipping invalid FHIR resource at line %d in %s: %s",
                            line_num, path, e,
                        )
                        continue
                    resources.append(resource)

        return self.load_resources(resources)

    def load_directory(
        self,
        path: Union[str, Path],
        recursive: bool = True,
        extensions: List[str] = None
    ) -> int:
        """
        Load all supported files from a directory.

        Non-FHIR files (missing resourceType, malformed JSON) are skipped
        with a warning logged. Returns the total number of resources loaded.

        Raises:
            FileNotFoundError: If the directory does not exist.
            NotADirectoryError: If the path exists but is not a directory.
        """
        import logging
        _logger = logging.getLogger("fhir4ds.loader")
        path = Path(path) if not isinstance(path, Path) else path

        if not path.exists():
            raise FileNotFoundError(
                f"Directory not found: {path}"
            )
        if not path.is_dir():
            raise NotADirectoryError(
                f"Not a directory: {path}"
            )

        if extensions is None:
            extensions = [".json", ".ndjson"]
        # A caller may spell an extension with or without its dot and in any
        # case (QA-D06-005: ``['json', 'jsonl']`` used to match nothing, silently).
        extensions_lower = [
            ext.lower() if ext.startswith(".") else "." + ext.lower()
            for ext in extensions
        ]
        # Line-delimited suffixes read through ``load_ndjson``; ``.jsonl`` used to
        # fall into ``load_file`` and be skipped as malformed JSON.
        line_delimited = {".ndjson", ".jsonl"}

        total = 0
        pattern = "**/*" if recursive else "*"

        unsupported = 0
        unsupported_suffixes: set[str] = set()
        for file_path in path.glob(pattern):
            if not file_path.is_file():
                continue
            suffix = file_path.suffix.lower()
            if suffix not in extensions_lower:
                unsupported += 1
                unsupported_suffixes.add(suffix)
                continue
            try:
                if suffix in line_delimited:
                    total += self.load_ndjson(file_path, strict=False)
                else:
                    total += self.load_file(file_path)
            except OSError as e:
                # The file was selected but could not be read: not a content verdict.
                _logger.warning("Cannot read file %s: %s", file_path, e)
            except (json.JSONDecodeError, TypeError, ValueError, KeyError) as e:
                _logger.warning("Skipping non-FHIR file %s: %s", file_path, e)
        if unsupported:
            _logger.info(
                "%d file(s) in %s have an unsupported suffix (of %s) and were not read",
                unsupported, path, sorted(unsupported_suffixes),
            )

        return total

    @_translate_closed_connection("load FHIR resources from URL")
    def load_from_url(self, url: str, headers: Optional[dict] = None) -> int:
        """
        Load from a FHIR server URL.

        Returns the number of resources loaded.
        """
        import urllib.request

        if not isinstance(url, str) or not url:
            raise ValueError("url must be a non-empty string")
        scheme = urlparse(url).scheme.lower()
        if scheme not in {"http", "https"}:
            raise ValueError(
                f"Unsupported URL scheme {scheme!r}. Only 'http' and 'https' are allowed."
            )
        if headers is not None and not isinstance(headers, dict):
            raise TypeError(f"headers must be a dict if provided, got {type(headers).__name__}")

        req = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(req) as response:
            # utf-8-sig tolerates a UTF-8 BOM (RFC 8259 §8.1) in server
            # payloads, mirroring load_file/load_ndjson.
            try:
                data = _fhir_json_loads(response.read().decode("utf-8-sig"))
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"Malformed JSON from {url}: {e}"
                ) from e
            except ValueError as e:
                raise ValueError(
                    f"Invalid FHIR JSON from {url}: {e}"
                ) from e

        if not isinstance(data, dict):
            raise TypeError(
                "FHIR server response must contain an object resource or Bundle, "
                f"got {type(data).__name__}"
            )
        if data.get("resourceType") == "Bundle":
            return self.load_bundle(data)
        else:
            self.load_resource(data)
            return 1

    @_translate_closed_connection("clear resources")
    def clear(self) -> None:
        """Clear all resources from the table."""
        self.con.execute(f"DELETE FROM {self._quoted_table_name}")

    @_translate_closed_connection("count resources")
    def count(self, resource_type: Optional[str] = None) -> int:
        """Count resources in the table, optionally filtered by type."""
        if resource_type:
            result = self.con.execute(
                f"SELECT COUNT(*) FROM {self._quoted_table_name} WHERE resourceType = ?",
                [resource_type]
            ).fetchone()
        else:
            result = self.con.execute(
                f"SELECT COUNT(*) FROM {self._quoted_table_name}"
            ).fetchone()
        return result[0] if result else 0

    @_translate_closed_connection("load ValueSets")
    def load_valuesets(
        self,
        valuesets: List[Any],
        table_name: str = "valueset_codes"
    ) -> int:
        """Load ValueSet codes into a table for fhirpath_in_valueset UDF.

        Creates a table (default ``valueset_codes``) with columns:
        - valueset_url VARCHAR
        - system VARCHAR
        - code VARCHAR
        - display VARCHAR

        This table is queried by the fhirpath_in_valueset UDF to check
        if a code is in a valueset without making API calls.

        Loading is ADDITIVE: re-loading appends rows; duplicate rows are
        inert (membership is a set). A ValueSet whose expansion/compose
        yields ZERO codes loads as an empty entry with a WARNING
        ("membership checks against it will always be false").

        Args:
            valuesets: List of ResolvedValueSet objects from DependencyResolver,
                      or list of dicts with 'url' and 'codes' keys.
                      Each code should have 'system', 'code', and optionally
                      'display' (when present, display must be a string).
                      Extraction failures are re-raised as ``ValueError``
                      naming ``valuesets[i] (url=...)``.
            table_name: Name of the table to create/populate. Must be a
                      valid SQL identifier (default ``"valueset_codes"``).

        Returns:
            Total number of codes loaded.
        """
        if not isinstance(table_name, str) or not table_name.isidentifier():
            raise ValueError(
                f"table_name must be a valid SQL identifier, got {table_name!r}"
            )
        quoted_table_name = quote_identifier(table_name)
        if valuesets is None:
            raise TypeError("valuesets must be a list, got None")
        if not isinstance(valuesets, list):
            raise TypeError(f"valuesets must be a list, got {type(valuesets).__name__}")

        # Create table if not exists
        self.con.execute(f"""
            CREATE TABLE IF NOT EXISTS {quoted_table_name} (
                valueset_url VARCHAR,
                system VARCHAR,
                code VARCHAR,
                display VARCHAR
            )
        """)

        total_codes = 0
        valueset_urls = []
        systems = []
        code_values = []
        displays = []
        # Every loaded ValueSet URL, including ones with zero codes, so the
        # cache refresh can register loaded-but-empty ValueSets (membership
        # False) instead of leaving them conflated with unloaded (NULL).
        loaded_urls: List[str] = []
        for index, vs in enumerate(valuesets):
            if vs is None:
                raise TypeError(f"valuesets[{index}] must be a ValueSet object or dict, got None")
            # Handle both object with .url/.codes attributes and dict with 'url'/'codes' keys
            if hasattr(vs, 'url'):
                vs_url = vs.url
                codes = getattr(vs, 'codes', None)
                if codes is None:
                    raise TypeError(
                        f"valuesets[{index}] object exposes .url but not .codes; "
                        "expected a ResolvedValueSet-like object"
                    )
            elif isinstance(vs, dict):
                vs_url = vs.get("url")
                codes = vs.get("codes")
                if codes is None and vs.get("resourceType") == "ValueSet":
                    try:
                        codes = _extract_codes_from_valueset_resource(vs)
                    except (TypeError, ValueError) as e:
                        # Every other validation in this method names the
                        # offending entry (`valuesets[i] ...`); a raw extraction
                        # error would leave a caller with 700 ValueSets and no way
                        # to tell which one is broken.
                        raise type(e)(
                            f"valuesets[{index}] (url={vs_url!r}): {e}"
                        ) from e
                if codes is None:
                    codes = []
            else:
                raise TypeError(
                    f"valuesets[{index}] must be a ValueSet object or dict, "
                    f"got {type(vs).__name__}"
                )
            if not isinstance(vs_url, str) or not vs_url:
                raise ValueError(f"valuesets[{index}] must include a non-empty string 'url'")
            if not isinstance(codes, list):
                raise TypeError(f"valuesets[{index}].codes must be a list, got {type(codes).__name__}")
            loaded_urls.append(vs_url)

            if not codes:
                _logger.warning(
                    "ValueSet '%s' (valuesets[%d]) contains no codes; "
                    "membership checks against it will always be false",
                    vs_url,
                    index,
                )

            for code_index, code_entry in enumerate(codes):
                if code_entry is None:
                    raise TypeError(
                        f"valuesets[{index}].codes[{code_index}] must be a code object or dict, got None"
                    )
                # Handle both object and dict for code entries
                if hasattr(code_entry, 'system'):
                    system = code_entry.system
                    code = code_entry.code
                    display = getattr(code_entry, 'display', None)
                elif isinstance(code_entry, dict):
                    system = code_entry.get("system")
                    code = code_entry.get("code")
                    display = code_entry.get("display")
                else:
                    raise TypeError(
                        f"valuesets[{index}].codes[{code_index}] must be a code object or dict, "
                        f"got {type(code_entry).__name__}"
                    )
                if not isinstance(system, str) or not isinstance(code, str):
                    raise ValueError(
                        f"valuesets[{index}].codes[{code_index}] must include string "
                        "'system' and 'code' values"
                    )
                if display is not None and not isinstance(display, str):
                    # FHIR R4: display is `string 0..1`. Without this guard the
                    # pyarrow bulk-insert path leaks a raw ArrowTypeError from
                    # the public API (INV-8).
                    raise ValueError(
                        f"valuesets[{index}].codes[{code_index}].display must be a "
                        f"string, got {type(display).__name__}"
                    )

                valueset_urls.append(vs_url)
                systems.append(system)
                code_values.append(code)
                displays.append(display)
                total_codes += 1

        if valueset_urls:
            try:
                import pyarrow as pa

                arrow_table = pa.table({
                    "valueset_url": pa.array(valueset_urls, type=pa.string()),
                    "system": pa.array(systems, type=pa.string()),
                    "code": pa.array(code_values, type=pa.string()),
                    "display": pa.array(displays, type=pa.string()),
                })
                temp_name = f"_{table_name}_bulk_valuesets"
                quoted_temp_name = quote_identifier(temp_name)
                self.con.register(temp_name, arrow_table)
                try:
                    self.con.execute(
                        f"INSERT INTO {quoted_table_name} "
                        f"SELECT valueset_url, system, code, display "
                        f"FROM {quoted_temp_name}"
                    )
                finally:
                    self.con.unregister(temp_name)
            except ImportError:
                rows = list(zip(valueset_urls, systems, code_values, displays))
                self.con.executemany(
                    f"INSERT INTO {quoted_table_name} VALUES (?, ?, ?, ?)",
                    rows,
                )

        # Create index for fast lookups after bulk insert so fresh loads do
        # not maintain the index one row at a time.
        quoted_index_name = quote_identifier(f"idx_{table_name}_lookup")
        self.con.execute(f"""
            CREATE INDEX IF NOT EXISTS {quoted_index_name}
            ON {quoted_table_name} (valueset_url, system, code)
        """)

        # Scope the cache refresh to the ValueSets just written; a full-table
        # re-read per call made incremental loading quadratic in ValueSet count.
        # loaded_urls (not valueset_urls) so empty ValueSets are included.
        self._refresh_in_valueset_udf(
            table_name, urls=sorted(set(loaded_urls)) or None
        )
        return total_codes

    @_translate_closed_connection("count ValueSet codes")
    def count_valueset_codes(
        self,
        valueset_url: Optional[str] = None,
        table_name: str = "valueset_codes"
    ) -> int:
        """
        Count codes in the valueset_codes table, optionally filtered by valueset URL.

        Args:
            valueset_url: Optional URL to filter by
            table_name: Name of the valueset codes table

        Returns:
            Number of codes matching the filter
        """
        if not isinstance(table_name, str) or not table_name.isidentifier():
            raise ValueError(
                f"table_name must be a valid SQL identifier, got {table_name!r}"
            )
        quoted_table_name = quote_identifier(table_name)
        if not self.valueset_table_exists(table_name):
            return 0
        if valueset_url:
            result = self.con.execute(
                f"SELECT COUNT(*) FROM {quoted_table_name} WHERE valueset_url = ?",
                [valueset_url]
            ).fetchone()
        else:
            result = self.con.execute(
                f"SELECT COUNT(*) FROM {quoted_table_name}"
            ).fetchone()
        return result[0] if result else 0

    @_translate_closed_connection("clear ValueSets")
    def clear_valuesets(self, table_name: str = "valueset_codes") -> None:
        """
        Clear all codes from the valueset_codes table.

        Args:
            table_name: Name of the valueset codes table
        """
        if not isinstance(table_name, str) or not table_name.isidentifier():
            raise ValueError(
                f"table_name must be a valid SQL identifier, got {table_name!r}"
            )
        quoted_table_name = quote_identifier(table_name)
        if not self.valueset_table_exists(table_name):
            return
        self.con.execute(f"DELETE FROM {quoted_table_name}")
        self._refresh_in_valueset_udf(table_name)

    @_translate_closed_connection("check the ValueSet table")
    def valueset_table_exists(self, table_name: str = "valueset_codes") -> bool:
        """
        Check if the valueset codes table exists in the current database and schema.

        Args:
            table_name: Name of the valueset codes table to check

        Returns:
            True if the table exists, False otherwise
        """
        result = self.con.execute(
            "SELECT 1 FROM duckdb_tables() "
            "WHERE database_name = current_database() "
            "AND schema_name = current_schema() "
            "AND lower(table_name) = lower(?)",
            [table_name],
        ).fetchone()
        return result is not None

    def _refresh_in_valueset_udf(self, table_name: str = "valueset_codes",
                                 urls: Optional[List[str]] = None) -> None:
        """Refresh the in_valueset Python UDF cache from the populated valueset_codes table.

        When duckdb_cql_py registers ``in_valueset``, it uses an empty in-memory
        cache.  After codes are loaded into the SQL table we must rebuild the cache
        so that subsequent ``in_valueset()`` calls return correct results.

        ``urls`` scopes the refresh to the ValueSets just written: the cache is
        rebuilt from the TABLE for those URLs only, which keeps the table
        authoritative while making incremental loading O(rows written) instead of
        O(rows in the table). Without it the whole table is re-read (used by
        ``clear_valuesets``). A full re-read on every call made loading N
        ValueSets one at a time quadratic in N (measured: 200 single-ValueSet
        loads = 1.8 s vs 14 ms for the same content in one bulk call).

        Uses a soft import of ``duckdb_cql_py`` so that ``cql-py`` does not gain a
        hard dependency on the higher-level package.
        """
        if self._refresh_cpp_in_valueset_cache(table_name, urls):
            return
        quoted_table_name = quote_identifier(table_name)

        try:
            from fhir4ds.cql.duckdb.udf.valueset import createValuesetMembershipUdf
        except ImportError:
            return

        # System identifiers are normalized the same way the UDF does, so a
        # SNOMED module URL in the table matches the base-system member.
        from fhir4ds.cql.duckdb.udf.system_resolver import SystemResolver

        scoped_urls = None if urls is None else sorted(set(urls))
        rows: List[tuple] = []
        try:
            if scoped_urls is None:
                rows = self.con.execute(
                    f"SELECT valueset_url, system, code FROM {quoted_table_name}"
                ).fetchall()
            else:
                # Chunked IN-lists; a batched load can carry thousands of URLs.
                for start in range(0, len(scoped_urls), _VALUESET_REFRESH_CHUNK):
                    chunk = scoped_urls[start:start + _VALUESET_REFRESH_CHUNK]
                    placeholders = ", ".join("?" for _ in chunk)
                    rows.extend(self.con.execute(
                        f"SELECT valueset_url, system, code FROM {quoted_table_name} "
                        f"WHERE valueset_url IN ({placeholders})",
                        chunk,
                    ).fetchall())
        except (duckdb.CatalogException, duckdb.BinderException) if duckdb else () as e:
            _logger.warning("Failed to query valueset table '%s': %s", table_name, e)
            return
        except Exception as e:
            _logger.error("Unexpected error querying valueset table '%s': %s", table_name, e)
            raise

        # Update the instance-level cache dict IN-PLACE so the already-registered
        # UDF closure sees the new values without requiring re-registration
        # (the closure reads the dict live).
        if scoped_urls is None:
            self._valueset_udf_cache.clear()
        else:
            for url in scoped_urls:
                self._valueset_udf_cache.pop(url, None)
            # Loaded-but-empty ValueSets keep a key with zero entries so the
            # UDFs answer False (loaded, definitively not a member) instead
            # of NULL (unknown/unloaded) — same contract as the native cache.
            for url in scoped_urls:
                self._valueset_udf_cache.setdefault(url, set())
        for vs_url, system, code in rows:
            norm_sys = SystemResolver.normalize(system) if system else ""
            self._valueset_udf_cache.setdefault(vs_url, set()).add((norm_sys, code or ""))

        try:
            # Register the Python UDF once per connection. Its closure references
            # the shared cache dict above, so future refreshes only need to update
            # that dict in-place and recreate the macros.
            if self.con not in _VALUESET_UDF_REGISTERED_CONNECTIONS:
                udf_func = createValuesetMembershipUdf(self._valueset_udf_cache)
                self.con.create_function("_in_valueset_python", udf_func, null_handling="special")
                from fhir4ds.cql.duckdb.udf.valueset import (
                    createEquivalentValuesetMembershipUdf,
                )
                self.con.create_function(
                    "_cql_equivalent_in_valueset_python",
                    createEquivalentValuesetMembershipUdf(self._valueset_udf_cache),
                    null_handling="special",
                )
                with _CACHE_LOCK:
                    _VALUESET_UDF_REGISTERED_CONNECTIONS.add(self.con)
            self.con.execute(
                "CREATE OR REPLACE MACRO in_valueset(res, path, vs_url) AS "
                "_in_valueset_python(res, path, vs_url)"
            )
            self.con.execute(
                "CREATE OR REPLACE MACRO fhirpath_in_valueset(res, path, vs_url) AS "
                "_in_valueset_python(res, path, vs_url)"
            )
            # CQL 2.0 EquivalentIn/EquivalentContains (ValueSet) membership:
            # same live cache, Code `~` equivalence matching (FHIR-31675/33247).
            self.con.execute(
                "CREATE OR REPLACE MACRO cql_equivalent_in_valueset(res, path, vs_url) AS "
                "_cql_equivalent_in_valueset_python(res, path, vs_url)"
            )
            self.con.execute(
                "CREATE OR REPLACE MACRO fhirpath_equivalent_in_valueset(res, path, vs_url) AS "
                "_cql_equivalent_in_valueset_python(res, path, vs_url)"
            )
        except (duckdb.CatalogException, duckdb.InvalidInputException) if duckdb else () as e:
            _logger.warning("Failed to refresh valueset UDF macros: %s", e)
        except Exception as e:
            _logger.error("Unexpected error refreshing valueset UDF macros: %s", e)
            raise

    def _cpp_valueset_cache_available(self) -> bool:
        """True when the loaded CQL extension exposes its valueset cache API.

        Probed once per loader instance against ``duckdb_functions()`` instead of
        by attempting a mutating call: the bundled builds that predate the cache
        API raise Catalog Errors for both functions, and the previous code path
        only discovered that on ``cql_valueset_cache_clear()`` (swallowed) and
        then logged a WARNING per load for ``cql_valueset_cache_add()``. Missing
        cache support is a normal Python-UDF fallback, not a problem worth
        logging.
        """
        if self._cpp_cache_available is None:
            try:
                found = self.con.execute(
                    "SELECT COUNT(*) FROM duckdb_functions() WHERE "
                    "function_name IN ('cql_valueset_cache_add', "
                    "'cql_valueset_cache_clear')"
                ).fetchone()[0]
                self._cpp_cache_available = bool(found)
            except Exception:
                self._cpp_cache_available = False
        return self._cpp_cache_available

    def _refresh_cpp_in_valueset_cache(self, table_name: str = "valueset_codes",
                                       urls: Optional[List[str]] = None) -> bool:
        """Populate the native CQL valueset cache when the C++ extension exposes it.

        The C++ cache API is add/clear only (no per-URL removal). When ``urls``
        is given the batch's rows are ADDED without clearing, which is exactly
        equivalent to a full rebuild because ``valueset_codes`` is additive
        (``load_valuesets`` never deletes; only ``clear_valuesets`` does, and it
        passes ``urls=None`` for a full clear+rebuild). Without this, every
        incremental load re-read the whole table and added every row to the
        native map — quadratic in the number of ValueSets loaded.
        """
        import os
        use_native = os.environ.get("FHIR4DS_USE_CPP_VALUESET_CACHE", "").lower()
        if use_native in ("0", "false", "no", "off"):
            return False
        if not self._cpp_valueset_cache_available():
            return False
        quoted_table_name = quote_identifier(table_name)

        if urls is None:
            try:
                self.con.execute("SELECT cql_valueset_cache_clear()").fetchone()
            except Exception:
                return False

        try:
            if urls is None:
                self.con.execute(
                    f"SELECT cql_valueset_cache_add(valueset_url, system, code) "
                    f"FROM {quoted_table_name}"
                ).fetchall()
            else:
                scoped = sorted(set(urls))
                for start in range(0, len(scoped), _VALUESET_REFRESH_CHUNK):
                    chunk = scoped[start:start + _VALUESET_REFRESH_CHUNK]
                    placeholders = ", ".join("?" for _ in chunk)
                    self.con.execute(
                        f"SELECT cql_valueset_cache_add(valueset_url, system, code) "
                        f"FROM {quoted_table_name} "
                        f"WHERE valueset_url IN ({placeholders})",
                        chunk,
                    ).fetchall()
                    # Loaded-but-empty ValueSets: mark the url as present in
                    # the native cache with zero entries (NULL code is the
                    # marker) so membership answers False (loaded, not a
                    # member) instead of NULL (unknown) — mirrors the Python
                    # cache's empty-set key.
                    self.con.execute(
                        f"SELECT cql_valueset_cache_add(u.url, NULL, NULL) "
                        f"FROM (SELECT unnest([{placeholders}]) AS url) u "
                        f"WHERE NOT EXISTS ("
                        f"SELECT 1 FROM {quoted_table_name} t "
                        f"WHERE t.valueset_url = u.url)",
                        chunk,
                    ).fetchall()
            # Remove stale Python macros from prior refreshes so SQL resolves to
            # the native functions. The C++ extension now registers BOTH
            # in_valueset and the translator-facing fhirpath_in_valueset alias
            # (same InValuesetFunc), so no aliasing macro is needed on the
            # native path. On pure-Python connections the fallback branch
            # below recreates the Python-UDF macros.
            #
            # Drop only entries that ARE macros (FHIR4-182). DuckDB answers
            # ``DROP MACRO IF EXISTS`` on the extension's own scalar function
            # with ``Cannot drop internal catalog entry`` on 1.5.6 and 2.0.1
            # alike, and on 2.0.1 a rejected statement aborts the enclosing
            # transaction: every later statement of the caller's (load_dataset
            # stages one transaction per DatasetSpec) then failed with
            # "Current transaction is aborted", hiding this one.
            stale = self.con.execute(
                "SELECT DISTINCT function_name FROM duckdb_functions() "
                "WHERE function_type = 'macro' AND function_name IN (?, ?)",
                list(_NATIVE_VALUESET_MEMBERSHIP_NAMES),
            ).fetchall()
            for (macro_name,) in stale:
                self.con.execute(f"DROP MACRO IF EXISTS {quote_identifier(macro_name)}")
            return True
        except Exception as e:
            _logger.warning("Failed to populate C++ valueset cache; using Python UDF: %s", e)
            return False
