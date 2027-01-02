"""
fhir4ds.sources.filesystem
==========================
SourceAdapter for FHIR resources stored as Parquet, NDJSON, or Iceberg
files on local disk or cloud object storage (S3, Azure Blob, GCS).
"""

from __future__ import annotations

import os
import warnings
from typing import Any

from fhir4ds.duckdb_version import running_version
from fhir4ds.sources.base import (
    SchemaValidationError,
    quote_identifier,
    quote_sql_literal,
    validate_schema,
)
from fhir4ds.sources.grammar import R4_ID_PATTERN

_CLOUD_PREFIXES = ("s3://", "az://", "abfs://", "gs://", "gcs://")

_SUPPORTED_FORMATS = ("parquet", "ndjson", "json", "iceberg")

# Credential kwarg name -> DuckDB 1.5.x secret option name.  DuckDB's
# config-credential providers accept these option names case-insensitively;
# the legacy snake_case spellings remain the documented fhir4ds API and are
# translated at SQL-build time.
_SECRET_OPTION_ALIASES = {
    "S3": {
        "access_key_id": "KEY_ID",
        "key_id": "KEY_ID",
        "secret_access_key": "SECRET",
        "secret": "SECRET",
        "session_token": "SESSION_TOKEN",
        "region": "REGION",
        "endpoint_url": "ENDPOINT",
        "endpoint": "ENDPOINT",
        "url_style": "URL_STYLE",
        "use_ssl": "USE_SSL",
    },
    "AZURE": {
        "connection_string": "CONNECTION_STRING",
        "account_name": "ACCOUNT_NAME",
        "endpoint": "ENDPOINT",
        "tenant_id": "TENANT_ID",
        "client_id": "CLIENT_ID",
        "client_secret": "CLIENT_SECRET",
    },
    "GCS": {
        "key_id": "KEY_ID",
        "secret": "SECRET",
        "session_token": "SESSION_TOKEN",
        "bearer_token": "BEARER_TOKEN",
    },
}

# Options removed by DuckDB 1.5+ — rejected with actionable guidance instead
# of a raw DuckDB BinderException at CREATE SECRET time.
_REMOVED_SECRET_OPTIONS = {
    ("AZURE", "account_key"): (
        "DuckDB 1.5+ removed the Azure 'account_key' secret option. Use "
        "'connection_string' (or 'account_name' with an externally "
        "configured credential provider) instead."
    ),
    ("GCS", "service_account_json"): (
        "DuckDB 1.5+ GCS secrets accept S3-interoperable HMAC credentials "
        "('key_id' + 'secret') or 'bearer_token'; 'service_account_json' is "
        "no longer accepted."
    ),
}

# Azure service-principal credentials require an explicit PROVIDER clause.
_AZURE_SERVICE_PRINCIPAL_KEYS = {"tenant_id", "client_id", "client_secret"}


class CloudCredentials:
    """
    Encapsulates DuckDB secret configuration for cloud storage access.

    Args:
        provider: Cloud provider — ``'S3'``, ``'AZURE'``, or ``'GCS'``.
        secret_name: Optional name for the DuckDB secret.  Defaults to
            ``'fhir4ds_{provider}_secret'``.
        **kwargs: Provider-specific credential fields.  Names are the
            documented snake_case spellings; they are translated to the
            DuckDB secret option names at ``configure()`` time.

            S3: ``access_key_id``, ``secret_access_key``,
            ``session_token``, ``region``, ``endpoint_url``, ``url_style``,
            ``use_ssl``.

            Azure: ``connection_string``, or ``account_name``.  Service
            principals: ``tenant_id`` + ``client_id`` + ``client_secret``
            (emits ``PROVIDER service_principal``).

            GCS: ``key_id`` + ``secret`` (S3-interoperable HMAC), or
            ``bearer_token``.

    Example::

        creds = CloudCredentials(
            provider="S3",
            access_key_id="AKIAIOSFODNN7EXAMPLE",
            secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            region="us-east-1",
        )
        source = FileSystemSource("s3://my-bucket/fhir/**/*.parquet", credentials=creds)
    """

    def __init__(
        self,
        provider: str,
        secret_name: str | None = None,
        **kwargs: Any,
    ) -> None:
        self.provider = provider.upper()
        if self.provider not in _SECRET_OPTION_ALIASES:
            raise ValueError(
                f"Unsupported cloud provider '{provider}'. "
                f"Supported providers: {tuple(_SECRET_OPTION_ALIASES)}"
            )
        self.secret_name = secret_name or f"fhir4ds_{self.provider.lower()}_secret"
        self.kwargs = kwargs

    def configure(self, con: Any) -> None:
        """Registers a DuckDB secret for this provider on *con*."""
        aliases = _SECRET_OPTION_ALIASES[self.provider]
        invalid = sorted(set(self.kwargs) - set(aliases))
        if invalid:
            for option in invalid:
                guidance = _REMOVED_SECRET_OPTIONS.get((self.provider, option))
                if guidance:
                    raise ValueError(
                        f"Unsupported credential option '{option}' for "
                        f"{self.provider}: {guidance}"
                    )
            raise ValueError(
                f"Unsupported credential option(s) for {self.provider}: {invalid}. "
                f"Supported options: {sorted(aliases)}"
            )

        option_items = sorted(
            (aliases[key], str(value)) for key, value in self.kwargs.items()
        )
        provider_clause = ""
        if self.provider == "AZURE" and (
            _AZURE_SERVICE_PRINCIPAL_KEYS & set(self.kwargs)
        ):
            provider_clause = "PROVIDER service_principal,\n                "

        kv_pairs = ",\n                ".join(
            f"{option} {quote_sql_literal(value)}"
            for option, value in option_items
        )
        separator = "," if kv_pairs else ""
        con.execute(f"""
            CREATE OR REPLACE SECRET {quote_identifier(self.secret_name)} (
                TYPE {self.provider}{separator}
                {provider_clause}{kv_pairs}
            )
        """)


class FileSystemSource:
    r"""
    SourceAdapter for FHIR resources stored as Parquet, NDJSON, or
    Iceberg files on local disk or cloud object storage (S3, Azure, GCS).

    The source files must already contain columns conforming to the
    fhir4ds schema: ``id``, ``resourceType``, ``resource``, ``patient_ref``.

    Args:
        path_pattern: Glob pattern or directory path pointing to source
            files.  Examples:

            - ``'/data/fhir/**/*.parquet'``
            - ``'s3://my-bucket/fhir/exports/*.parquet'``
            - ``'/data/fhir/ndjson/'``

        format: File format — ``'parquet'``, ``'ndjson'``, ``'json'``, or
            ``'iceberg'``.  Defaults to ``'parquet'``.  In raw-FHIR
            ``ndjson``/``json`` mode every file (or line) maps to one row:
            a Bundle file is stored as a single inert ``Bundle`` row and is
            NOT expanded — use :class:`~fhir4ds.cql.loader.fhir_loader.
            FHIRDataLoader`\ ``.load_file``/``load_directory`` for bundle
            expansion.
        credentials: Optional :class:`CloudCredentials` for cloud storage
            access.  If ``None`` and *path_pattern* begins with a cloud
            prefix, a :exc:`UserWarning` is emitted that DuckDB secrets
            must be configured externally.
        hive_partitioning: Whether to enable Hive partition pruning.
            Recommended for large Parquet datasets partitioned by
            ``resourceType`` or date.  Defaults to ``False``.

    Raises:
        ValueError: If *format* is not one of the supported values.
        SchemaValidationError: If the mounted files do not conform to
            the required schema.

    Example — local Parquet::

        source = FileSystemSource('/data/fhir/**/*.parquet')
        fhir4ds.attach(con, source)

    Example — S3 with credentials::

        creds = CloudCredentials("S3", access_key_id="...", secret_access_key="...")
        source = FileSystemSource(
            "s3://my-bucket/fhir/**/*.parquet",
            credentials=creds,
            hive_partitioning=True,
        )
        fhir4ds.attach(con, source)
    """

    def __init__(
        self,
        path_pattern: str,
        format: str = "parquet",
        credentials: CloudCredentials | None = None,
        hive_partitioning: bool = False,
    ) -> None:
        if not isinstance(path_pattern, str):
            raise TypeError("path_pattern must be a string")
        if not path_pattern:
            raise ValueError("path_pattern must be non-empty")
        if not isinstance(format, str):
            raise TypeError("format must be a string")
        if not format:
            raise ValueError("format must be non-empty")
        fmt = format.lower()
        if fmt not in _SUPPORTED_FORMATS:
            raise ValueError(
                f"Unsupported format '{format}'. "
                f"Supported formats: {_SUPPORTED_FORMATS}"
            )
        self._path_pattern = path_pattern
        self._format = fmt
        self._credentials = credentials
        self._hive_partitioning = hive_partitioning
        # Stored during register() for incremental delta scanning
        self._con: Any | None = None
        # The JSON column spec detected once at register() (raw ndjson/json):
        # (name, DuckDB type) pairs, frozen into the view (REV2C-010).
        self._json_columns: list[tuple[str, str]] | None = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _warn_if_cloud_without_credentials(self) -> None:
        if self._credentials is None:
            for prefix in _CLOUD_PREFIXES:
                if self._path_pattern.startswith(prefix):
                    warnings.warn(
                        f"FileSystemSource path '{self._path_pattern}' appears to be a "
                        f"cloud URI but no credentials were provided. DuckDB secrets must "
                        f"be configured externally before calling register(). "
                        f"Pass a CloudCredentials instance to suppress this warning.",
                        UserWarning,
                        stacklevel=3,
                    )
                    return

    def _effective_path_pattern(self) -> str:
        """Return the path pattern with local directory paths expanded.

        DuckDB read_* functions and ``glob`` require a glob; a bare directory
        path matches no files ("No files found that match the pattern").
        Local directory paths expand to a recursive glob so the documented
        directory usage works everywhere the pattern is consumed (scan
        expression and incremental delta scan). Cloud prefixes and explicit
        globs pass through untouched.
        """
        path_pattern = self._path_pattern
        if not any(ch in path_pattern for ch in "*?["):
            try:
                if os.path.isdir(path_pattern):
                    return path_pattern.rstrip("/\\") + "/**"
            except (OSError, ValueError):
                pass
        return path_pattern

    def _build_scan_expression(self) -> str:
        """Builds the DuckDB scan expression for the configured format."""
        # Path is passed to DuckDB's own parser — do not quote as identifier.
        # DuckDB handles glob patterns natively in these functions.
        path_literal = quote_sql_literal(self._effective_path_pattern())
        if self._format == "parquet":
            options = []
            if self._hive_partitioning:
                options.append("hive_partitioning=true")
            opts = f", {', '.join(options)}" if options else ""
            return f"read_parquet({path_literal}{opts})"
        elif self._format in ("ndjson", "json"):
            # QA-D06-002 (v0.0.33): DuckDB's default sniff sample is 20,480
            # rows, so a key whose first occurrence lies past it was absent
            # from the detected STRUCT and every ``to_json(src)`` of the
            # resource failed at evaluation time with a raw
            # ``InvalidInputException ... has unknown key``. Raw FHIR lets a
            # property appear on any row (R4 json §2.6.2), so the schema is
            # detected over the whole file — ONCE, at ``register()``
            # (REV2C-010: in the view expression it was re-sniffed by every
            # query). The detected column spec is frozen into the view.
            if self._json_columns is None:
                # Before register() (or after unregister()) nothing has been
                # detected; register() freezes the spec before the view is built.
                return f"read_json_auto({path_literal}, sample_size=-1)"
            format_option = (
                ", format='newline_delimited'" if self._format == "ndjson" else ""
            )
            # The type travels as a string literal: DESCRIBE renders field
            # names unquoted, which the bare-type grammar rejects.
            columns = ", ".join(
                f"{quote_sql_literal(name)}: {quote_sql_literal(data_type)}"
                for name, data_type in self._json_columns
            )
            return f"read_json({path_literal}, columns={{{columns}}}{format_option})"
        elif self._format == "iceberg":
            return f"iceberg_scan({path_literal})"
        else:
            raise ValueError(f"Unsupported format: {self._format}")

    def _freeze_json_columns(self, con: Any) -> None:
        """Detect the JSON column spec once (whole-file sniff) and keep it."""
        if self._format not in ("ndjson", "json") or self._json_columns is not None:
            return
        path_literal = quote_sql_literal(self._effective_path_pattern())
        rows = con.execute(
            f"DESCRIBE SELECT * FROM read_json_auto({path_literal}, sample_size=-1)"
        ).fetchall()
        self._json_columns = [(row[0], row[1]) for row in rows]

    def _scan_column_names(self, con: Any, scan_expr: str) -> set[str]:
        """Return the columns exposed by a DuckDB scan expression."""
        rows = con.execute(f"DESCRIBE SELECT * FROM {scan_expr}").fetchall()
        return {row[0] for row in rows}

    def _raw_fhir_patient_ref_sql(self, resource_expr: str, has_id: bool = True) -> str:
        """Build SQL that derives patient_ref from a raw FHIR resource JSON.

        Follows the shared patient-identity doctrine (see
        ``FHIRDataLoader._extract_patient_ref``): only Patient-typed
        references (relative ``Patient/{id}``, absolute URLs ending
        ``/Patient/{id}``, and version-specific variants of either form
        resolved to the current id) and bundle-local ``urn:uuid:`` references
        populate patient_ref; references targeting other resource types (e.g.
        ``Group/{id}``) and bare ids yield NULL so they cannot fabricate
        phantom patient ids downstream.  List-valued reference elements are
        scanned for the first urn:uuid or Patient-typed entry, mirroring the
        loader's candidate scan.
        """
        # ``has_id`` is False for raw FHIR documents that omit Resource.id
        # (0..1 in FHIR): there is no ``src.id`` column to reference, and an
        # id-less Patient has no id to contribute anyway.
        candidates = (
            ["CASE WHEN src.resourceType = 'Patient' THEN src.id::VARCHAR END"]
            if has_id
            else []
        )
        # First candidate entry per element path: an urn:uuid or Patient-typed
        # reference (relative/absolute, optionally version-specific).
        first_typed = (
            f"^(urn:uuid:.+|Patient/{R4_ID_PATTERN}|https?://.*/Patient/{R4_ID_PATTERN})"
            r'(/_history/[^/]+)?$'
        )
        # ``for`` included: Task's patient compartment reference (same
        # Patient-typed guard; mirrors the loader's path tuple).
        # Lambda syntax is duckdb-version dependent (2.0 deprecates the
        # bare ``r ->`` arrow form); pick per running version.
        _version = running_version()
        _lam = "lambda r:" if _version is not None and _version.major >= 2 else "r ->"
        for path in ("$.subject", "$.patient", "$.beneficiary", "$.for"):
            ref_expr = (
                f"CASE WHEN json_type({resource_expr}, '{path}') = 'ARRAY' THEN "
                f"list_extract(list_filter(from_json(json_extract({resource_expr}, "
                f"'{path}[*].reference'), '[\"VARCHAR\"]'), "
                f"{_lam} regexp_matches(r, '{first_typed}')), 1) "
                f"ELSE json_extract_string({resource_expr}, '{path}.reference') END"
            )
            candidates.append(
                f"NULLIF(regexp_extract({ref_expr}, '^Patient/({R4_ID_PATTERN})$', 1), '')"
            )
            candidates.append(
                f"NULLIF(regexp_extract({ref_expr}, '^https?://.*/Patient/({R4_ID_PATTERN})$', 1), '')"
            )
            candidates.append(
                f"NULLIF(regexp_extract({ref_expr}, '^Patient/({R4_ID_PATTERN})/_history/[^/]+$', 1), '')"
            )
            candidates.append(
                f"NULLIF(regexp_extract({ref_expr}, '^https?://.*/Patient/({R4_ID_PATTERN})/_history/[^/]+$', 1), '')"
            )
            candidates.append(
                f"NULLIF(regexp_extract({ref_expr}, '^urn:uuid:(.+)$', 1), '')"
            )
        return f"COALESCE({', '.join(candidates)})"

    def _resources_view_sql(self, con: Any, scan_expr: str) -> str:
        """Build the CREATE VIEW statement for the configured file source."""
        columns = self._scan_column_names(con, scan_expr)
        has_resources_schema = {
            "id",
            "resourceType",
            "resource",
            "patient_ref",
        }.issubset(columns)

        if has_resources_schema:
            # Qualify source columns with src.* so a missing input column cannot
            # be confused with a SELECT-list alias of the same name.
            return f"""
                CREATE OR REPLACE VIEW resources AS
                SELECT
                    src.id::VARCHAR           AS id,
                    src.resourceType::VARCHAR AS resourceType,
                    src.resource::JSON        AS resource,
                    src.patient_ref::VARCHAR  AS patient_ref
                FROM {scan_expr} AS src
            """

        if self._format in ("ndjson", "json") and "resourceType" in columns:
            # Raw FHIR JSON/NDJSON: one row per file/line. ``id`` is OPTIONAL
            # here — FHIR Resource.id is 0..1, so a legal Bundle (or any
            # resource) may omit it. Emitting a missing ``src.id`` reference
            # produced a raw DuckDB binder error instead of the documented
            # "stored as a single inert row" behaviour.
            id_expr = "src.id::VARCHAR" if "id" in columns else "NULL::VARCHAR"
            resource_expr = "to_json(src)"
            return f"""
                CREATE OR REPLACE VIEW resources AS
                SELECT
                    {id_expr}                 AS id,
                    src.resourceType::VARCHAR AS resourceType,
                    {resource_expr}::JSON     AS resource,
                    {self._raw_fhir_patient_ref_sql(resource_expr, has_id="id" in columns)}::VARCHAR AS patient_ref
                FROM {scan_expr} AS src
            """

        # Neither the canonical fhir4ds schema nor a raw FHIR document shape.
        # Fail with the actual cause instead of emitting SQL that DuckDB
        # rejects with a binder error about a column the caller never had.
        raise SchemaValidationError(
            f"FileSystemSource cannot derive the 'resources' view from "
            f"{self._path_pattern!r} (format={self._format!r}). Expecting either "
            f"the fhir4ds schema ['id', 'resourceType', 'resource', 'patient_ref'] "
            f"or raw FHIR documents carrying 'resourceType' (optionally 'id'); "
            f"found columns {sorted(columns)!r}."
        )

    # ------------------------------------------------------------------
    # SourceAdapter interface
    # ------------------------------------------------------------------

    def register(self, con: Any) -> None:
        """
        Mounts the file source as the ``resources`` view.

        Configures cloud credentials (if provided), builds the DuckDB
        scan expression, creates the view, then validates the schema.

        Raises:
            SchemaValidationError: If the files do not expose the required
                columns with the required types.
        """
        from fhir4ds.sources.base import SchemaValidationError

        self._warn_if_cloud_without_credentials()

        if self._credentials is not None:
            self._credentials.configure(con)

        try:
            self._freeze_json_columns(con)
            scan_expr = self._build_scan_expression()
            # Explicit casts ensure portable JSON type regardless of whether
            # the source is Parquet, NDJSON (STRUCT), or already-typed JSON.
            con.execute(self._resources_view_sql(con, scan_expr))
        except Exception as exc:
            self._json_columns = None
            raise SchemaValidationError(
                f"{self.__class__.__name__} failed to create the 'resources' view: {exc}"
            ) from exc

        self._con = con
        validate_schema(con, self.__class__.__name__)

    def unregister(self, con: Any) -> None:
        """
        Drops the ``resources`` view.

        Safe to call even if :meth:`register` was never called.
        """
        try:
            con.execute("DROP VIEW IF EXISTS resources")
        except Exception:
            pass
        self._con = None
        self._json_columns = None

    def supports_incremental(self) -> bool:
        """
        Returns ``True`` for Parquet, NDJSON, and JSON formats.

        Iceberg format does not support file-mtime-based delta tracking.
        """
        return self._format in ("parquet", "ndjson", "json")

    def get_changed_patients(self, since: datetime) -> list[str]:  # type: ignore[name-defined]  # noqa: F821
        """
        Returns patients whose source files have been modified since *since*
        by scanning file modification timestamps.

        Limitations:

        - File mtime is not a reliable proxy for patient-level data changes.
          A file touched without data changes will produce false positives.
        - Deletions within a file are not detectable — only file-level changes.
        - Cloud storage mtime may have lower resolution than local filesystem.
        - Only supported for Parquet, NDJSON, and JSON formats.

        Args:
            since: UTC :class:`datetime` timestamp.  Only files modified
                strictly after this time are scanned.

        Returns:
            List of distinct ``patient_ref`` values from modified files.
            Empty list if no files have changed.

        Raises:
            NotImplementedError: If the adapter format does not support
                incremental updates (e.g. ``'iceberg'``).
            RuntimeError: If called before :meth:`register`.
        """
        import glob as glob_module
        import os
        from datetime import datetime

        if not self.supports_incremental():
            raise NotImplementedError(
                f"Incremental updates are not supported for format '{self._format}'."
            )

        if self._con is None:
            raise RuntimeError(
                "Cannot call get_changed_patients() before register()."
            )

        changed_files = [
            f
            for f in glob_module.glob(self._effective_path_pattern(), recursive=True)
            if os.path.isfile(f)
            and datetime.utcfromtimestamp(os.path.getmtime(f)) > since
        ]

        if not changed_files:
            return []

        if self._format == "parquet":
            paths = ", ".join(quote_sql_literal(path) for path in changed_files)
            scan = f"read_parquet([{paths}])"
        else:
            paths = ", ".join(quote_sql_literal(path) for path in changed_files)
            # ``sample_size=-1`` for the same reason as the view scan
            # (QA-D06-002): a late key must not fail the delta scan.
            scan = f"read_json_auto([{paths}], sample_size=-1)"

        scan_columns = self._scan_column_names(self._con, scan)
        if "patient_ref" in scan_columns:
            rows = self._con.execute(f"""
                SELECT DISTINCT patient_ref FROM {scan}
            """).fetchall()
        else:
            # Raw-FHIR files have no patient_ref column; derive it with the
            # shared patient-identity doctrine, mirroring _resources_view_sql.
            ref_expr = self._raw_fhir_patient_ref_sql(
                "to_json(src)", has_id="id" in scan_columns
            )
            rows = self._con.execute(f"""
                SELECT DISTINCT {ref_expr}::VARCHAR AS patient_ref FROM {scan} AS src
            """).fetchall()

        return [row[0] for row in rows if row[0] is not None]
