"""``BCDASource`` — a fhir4ds source adapter for CMS BCDA v3 (FHIR4-138).

Unlike the zero-ETL adapters, this one MATERIALIZES: BCDA is a push API with
nothing to query lazily, so ``sync()`` runs an export and lands the FHIR R4
NDJSON in DuckDB through the **existing** ``FHIRDataLoader``, while
``register()`` mounts the ``resources`` view locally without network calls
(unless ``sync_on_register=True`` is explicitly requested and the backing table
does not yet exist).

Reusing that loader is not a shortcut. *(measured)* The real sandbox export —
707 resources — loads through ``FHIRDataLoader.load_ndjson(strict=True)`` with
zero rejections, every row gets a ``patient_ref`` (94 distinct patients, including
``Coverage`` whose reference is ``beneficiary``, not ``patient``), negative ids
survive as text, and re-loading the same window does not duplicate. A second
loader would re-solve a solved problem and drift from the ``patient_ref`` doctrine
every other ingestion mode shares.

Three rules this module holds:

* **The partial-error policy is decided by SEVERITY** (design D-004). Error files
  are always parsed and always reported; they raise only when they carry
  ``error``/``fatal`` issues (under the default policy), so a production export
  missing part of its population stops while CMS's routine ``warnings-and-info``
  file does not block.
* **Downloads are parallel; loading is serial on the caller's connection.**
  DuckDB's Python connection is not thread-safe, so worker threads only fetch
  bytes to private temp files.
* **No identifier reaches SQL unquoted** (``quote_identifier`` for the table name)
  and no SQL is built from anything that came over the wire.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..base import SchemaValidationError, quote_identifier, validate_schema
from .client import BCDAClient, _validate_job_id
from .errors import BCDAConfigError, BCDAError, BCDAPartialError
from .types import (
    DEFAULT_RESOURCE_TYPES,
    ENVIRONMENTS,
    KNOWN_RESOURCE_TYPES,
    ON_PARTIAL_ERROR_POLICIES,
    BCDACredentials,
    BCDAJob,
    BCDASyncReport,
    DownloadedFile,
    ErrorReport,
    ExportManifest,
    validate_resource_types,
)

__all__ = ["BCDASource", "DEFAULT_RESOURCE_TYPES", "KNOWN_RESOURCE_TYPES"]

_logger = logging.getLogger(__name__)

DEFAULT_MAX_WORKERS = 4


@dataclass
class BCDASource:
    """A fhir4ds source that syncs a CMS BCDA v3 export into a DuckDB table.

    Credentials are read from the environment BY NAME (``BCDA_CLIENT_ID`` /
    ``BCDA_CLIENT_SECRET``); they are never accepted as command-line arguments,
    so a secret cannot reach the process argv.

    ``register(con)`` performs no network calls by default
    (``sync_on_register=False``): it creates an empty backing table if missing,
    mounts the ``resources`` view, and validates its schema. Call ``sync(con)``
    to run an export, or opt in with ``sync_on_register=True`` to run one export
    automatically when the backing table does not yet exist. After a sync,
    ``last_report`` holds row counts per resource type, the ``transactionTime``
    and the parsed error report.
    """

    credentials: BCDACredentials
    environment: str = "sandbox"
    #: Name of the BACKING TABLE the loader writes. It must differ from
    #: ``resources``, because the adapter mounts a *view* of that name over it:
    #: DuckDB refuses to replace a table with a view. ``resources`` is always the
    #: view; this is where the bytes live.
    table_name: str = "bcda_resources"
    resource_types: Sequence[str] = tuple(DEFAULT_RESOURCE_TYPES)
    since: str | None = None
    on_partial_error: str = "raise"
    resume_job_id: str | None = None
    max_workers: int = DEFAULT_MAX_WORKERS
    keep_files_dir: Path | str | None = None
    client: BCDAClient | None = None
    #: Whether ``register()`` may run an export. OFF by default (review R-138-02):
    #: ``fhir4ds.create_connection(source=...)`` is a local mount for every other
    #: adapter, and silently downloading Medicare claims inside it would surprise
    #: a caller who only wanted a view. Call ``sync(con)`` yourself, or opt in.
    sync_on_register: bool = False
    last_report: BCDASyncReport | None = field(default=None, repr=False)
    _production_warned: bool = field(default=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.credentials, BCDACredentials):
            raise BCDAConfigError(
                "credentials must be a BCDACredentials instance, "
                f"got {type(self.credentials).__name__}"
            )
        if not isinstance(self.environment, str) or self.environment not in ENVIRONMENTS:
            raise BCDAConfigError(
                f"unknown BCDA environment {self.environment!r}; expected one of "
                f"{sorted(ENVIRONMENTS)}"
            )
        if (
            not isinstance(self.on_partial_error, str)
            or self.on_partial_error not in ON_PARTIAL_ERROR_POLICIES
        ):
            raise BCDAConfigError(
                f"on_partial_error must be one of {ON_PARTIAL_ERROR_POLICIES}, "
                f"got {self.on_partial_error!r} (there is no 'ignore': an error file "
                "is either fatal or reported, never dropped)"
            )
        if not isinstance(self.table_name, str) or not self.table_name.isidentifier():
            raise BCDAConfigError(
                f"table_name must be a valid SQL identifier, got {self.table_name!r}"
            )
        if self.table_name.lower() == "resources":
            raise BCDAConfigError(
                "table_name must not be 'resources' (case-insensitive): that name is "
                "the VIEW this adapter mounts over the backing table (DuckDB cannot "
                "replace a table with a view). Use any other identifier; queries "
                "always read 'resources'."
            )
        self.resource_types = validate_resource_types(self.resource_types)
        if (
            isinstance(self.max_workers, bool)
            or not isinstance(self.max_workers, int)
            or self.max_workers < 1
        ):
            raise BCDAConfigError(
                f"max_workers must be an integer >= 1, got {self.max_workers!r}"
            )
        if not isinstance(self.sync_on_register, bool):
            raise BCDAConfigError(
                f"sync_on_register must be a bool, got {type(self.sync_on_register).__name__}"
            )
        if self.keep_files_dir is not None:
            if isinstance(self.keep_files_dir, str):
                if not self.keep_files_dir.strip():
                    raise BCDAConfigError("keep_files_dir must be a non-empty path or None")
                self.keep_files_dir = Path(self.keep_files_dir).expanduser()
            elif isinstance(self.keep_files_dir, os.PathLike):
                self.keep_files_dir = Path(self.keep_files_dir).expanduser()
            else:
                raise BCDAConfigError(
                    "keep_files_dir must be a Path, str, or None, "
                    f"got {type(self.keep_files_dir).__name__}"
                )
        if self.resume_job_id is not None:
            self.resume_job_id = _validate_job_id(self.resume_job_id)
        if self.client is None:
            self.client = BCDAClient(
                credentials=self.credentials, environment=self.environment
            )
        elif not isinstance(self.client, BCDAClient):
            raise BCDAConfigError(
                f"client must be a BCDAClient instance or None, got {type(self.client).__name__}"
            )

    # -- SourceAdapter contract --------------------------------------------------

    def _table_exists(self, con: Any) -> bool:
        return (
            con.execute(
                "SELECT count(*) FROM duckdb_tables() "
                "WHERE database_name = current_database() "
                "AND schema_name = current_schema() AND lower(table_name) = lower(?)",
                [self.table_name],
            ).fetchone()[0]
            > 0
        )

    def register(self, con: Any) -> None:
        """Mount the ``resources`` view over the backing table. No network by default.

        This is the operation ``fhir4ds.create_connection(source=...)`` calls.
        It creates the backing table if it is missing, then mounts and validates
        the view. It runs an export ONLY when ``sync_on_register=True`` is set
        explicitly — and then only when the table has never been synced into.

        An EMPTY table is not treated as "never synced": an export can
        legitimately return nothing (design §3.3), and re-downloading on every
        reconnect because of it would be a surprise network call. To refresh,
        call :meth:`sync`.
        """
        if not self._table_exists(con):
            if self.sync_on_register:
                self.sync(con)
            else:
                # An empty table with the contract's columns, so the view still
                # validates and a later sync() can fill it.
                from ...cql import FHIRDataLoader

                FHIRDataLoader(con, table_name=self.table_name)
        self._create_view(con)
        validate_schema(con, self.__class__.__name__)

    def unregister(self, con: Any) -> None:
        con.execute("DROP VIEW IF EXISTS resources")

    def supports_incremental(self) -> bool:
        return True

    # -- sync ----------------------------------------------------------------------

    def sync(
        self, con: Any, *, since: str | None = None, transaction: bool = True
    ) -> BCDASyncReport:
        """Run (or resume) an export and land its files. Returns the report.

        Re-running is idempotent: the loader upserts by ``(resourceType, id)``,
        which is what BCDA's ``_since`` requires — it re-sends full histories for
        newly attributed enrollees.

        ``transaction`` groups the whole export: a failure on any file lands
        nothing. Pass ``transaction=False`` only when you already own a
        transaction on ``con`` — DuckDB has no nested transactions, and a failed
        ``BEGIN`` aborts the caller's work (measured), so this is explicit rather
        than guessed.
        """
        assert self.client is not None
        self._warn_production_once()
        effective_since = since if since is not None else self.since

        manifest, resumed = self._run_job(effective_since)
        error_report = (
            self.client.fetch_error_report(manifest) if manifest.error else ErrorReport()
        )
        _apply_partial_error_policy(
            error_report, self.on_partial_error, job_id=manifest.job_id
        )

        if not manifest.output:
            # A complete export of ZERO resources is a success, not a failure.
            # *(measured)* asking for `_since = <the previous transactionTime>`
            # — the obvious way to chain incremental syncs — answers a manifest
            # whose `output` is empty when nothing changed. The error policy has
            # ALREADY run above, so an error file in this manifest still stops a
            # load under the default policy; what remains is genuinely "nothing
            # new". If the backing table does not yet exist (e.g. an empty
            # initial export via `register(sync_on_register=True)`), create the
            # empty table with the contract schema so the `resources` view can
            # mount cleanly; an existing table is left untouched.
            if not self._table_exists(con):
                from ...cql import FHIRDataLoader

                FHIRDataLoader(con, table_name=self.table_name)
            _logger.info(
                "BCDA export job %s returned no files: nothing changed since %s "
                "(the table was not modified)",
                manifest.job_id,
                effective_since or "the beginning of the export window",
            )
            report = BCDASyncReport(
                job_id=manifest.job_id,
                transaction_time=manifest.transaction_time,
                request=manifest.request,
                environment=self.environment,
                resumed=resumed,
                rows_by_type={},
                total_rows=0,
                files=(),
                error_report=error_report,
            )
            self.last_report = report
            return report

        temp_dir = Path(tempfile.mkdtemp(prefix="fhir4ds-bcda-"))
        try:
            files = self._download_all(manifest, temp_dir)
            rows = self._load_files(con, files, transaction=transaction)
            report = BCDASyncReport(
                job_id=manifest.job_id,
                transaction_time=manifest.transaction_time,
                request=manifest.request,
                environment=self.environment,
                resumed=resumed,
                rows_by_type=rows,
                total_rows=sum(rows.values()),
                files=tuple(Path(f.path).name for f in files),
                error_report=error_report,
            )
            self.last_report = report
            if self.keep_files_dir is not None:
                self._persist_kept_files(files, report)
        finally:
            # Always clean up the private temp directory, even when
            # `keep_files_dir` is set (kept files were copied there) or when
            # loading/copying raised, so PHI never leaks in $TMPDIR (QA-D06-001).
            shutil.rmtree(temp_dir, ignore_errors=True)

        _logger.info("%s", report)
        return report

    def cancel(self, job_id: str) -> int:
        """Cancel a job on CMS's side. Returns the status CMS answered with."""
        assert self.client is not None
        return self.client.cancel(job_id)

    # -- internals -------------------------------------------------------------------

    def _warn_production_once(self) -> None:
        if self.environment == "production" and not self._production_warned:
            self._production_warned = True
            _logger.warning(
                "BCDA production is UNTESTED by fhir4ds: it needs CMS model-entity "
                "onboarding, carries real Medicare claims, and only the sandbox was "
                "verified. The workflow is documented as identical."
            )

    def _run_job(self, since: str | None) -> tuple[ExportManifest, bool]:
        assert self.client is not None
        if self.resume_job_id:
            from .client import _validate_job_id

            resume_job_id = _validate_job_id(self.resume_job_id)
            status_url = f"{self.client.base_url}/api/v3/jobs/{resume_job_id}"
            job = BCDAJob(job_id=resume_job_id, status_url=status_url)
            return self.client.wait_for_job(job), True
        job = self.client.start_export(resource_types=self.resource_types, since=since)
        _logger.info("BCDA export job %s started", job.job_id)
        return self.client.wait_for_job(job), False

    def _download_all(self, manifest: ExportManifest, dest_dir: Path) -> list[DownloadedFile]:
        """Download every output file concurrently; each to a private temp file."""
        assert self.client is not None
        entries = list(manifest.output)

        def fetch(index_entry: tuple[int, Mapping[str, Any]]) -> DownloadedFile:
            index, entry = index_entry
            url = str(entry["url"])
            name = Path(url.split("?")[0]).name or f"file-{index}"
            dest = str(dest_dir / f"{index:04d}-{name}")
            downloaded = self.client.download(url, dest=dest)
            return DownloadedFile(
                url=url,
                resource_type=str(entry.get("type") or ""),
                path=downloaded.path,
                decoded_bytes=downloaded.decoded_bytes,
            )

        workers = min(self.max_workers, len(entries))
        if workers <= 1:
            return [fetch(item) for item in enumerate(entries)]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(fetch, enumerate(entries)))

    def _load_files(
        self, con: Any, files: Sequence[DownloadedFile], *, transaction: bool = True
    ) -> dict[str, int]:
        """Land the WHOLE export through the loader, atomically, on THIS thread.

        Per-file ``strict=True`` makes one file all-or-nothing, which is not
        enough: an export routinely spans several files (one resource type can
        arrive as many), so a failure on the last one used to leave the earlier
        files committed - a population missing part of its claims, which measures
        happily score as if it were complete. The batch is therefore one
        transaction (design D-009): every file lands or none does.

        ``transaction=False`` is for a caller that already owns one (see
        :meth:`sync`): DuckDB has no nested transactions, and *attempting* a nested
        ``BEGIN`` aborts the caller's transaction rather than merely failing, so
        the ownership cannot be probed — it is passed in.
        """
        from ...cql import FHIRDataLoader

        rows: dict[str, int] = {}
        if transaction:
            try:
                con.execute("BEGIN TRANSACTION")
            except Exception as exc:
                import duckdb

                if isinstance(exc, duckdb.TransactionException):
                    raise BCDAConfigError(
                        "sync() could not open its own transaction: this connection "
                        "already has one open, and DuckDB cannot nest them. Pass "
                        "sync(con, transaction=False) to land the export inside the "
                        "transaction you are managing."
                    ) from None
                raise
        try:
            # Create the backing table INSIDE the transaction so a failure on a
            # fresh connection rolls back table creation too instead of leaving
            # an empty committed table that blocks future sync_on_register=True
            # retries (QA-D06-002).
            loader = FHIRDataLoader(con, table_name=self.table_name)
            for downloaded in files:
                resource_type = downloaded.resource_type or "Unknown"
                rows[resource_type] = rows.get(resource_type, 0) + loader.load_ndjson(
                    downloaded.path, strict=True
                )
        except BaseException as primary_exc:
            if transaction:
                try:
                    con.execute("ROLLBACK")
                except Exception as rollback_exc:
                    _logger.warning(
                        "ROLLBACK after failed BCDA load also failed "
                        "(preserving primary error): %s",
                        rollback_exc,
                    )
                    # Second code review (v0.0.30): the operator is told "load
                    # failed" while the transaction may still be open. Attach
                    # that to the PRIMARY error (never replace it); on 3.11+
                    # a note keeps the message intact, on 3.10 append to it.
                    _note = (
                        f"ROLLBACK also failed ({rollback_exc}); the "
                        "transaction may still be open"
                    )
                    if hasattr(primary_exc, "add_notes"):
                        primary_exc.add_notes([_note])
                    else:
                        try:
                            primary_exc.args = (
                                f"{primary_exc.args[0] if primary_exc.args else primary_exc} "
                                f"({_note})",
                            ) + tuple(primary_exc.args[1:])
                        except Exception:  # noqa: BLE001 - never mask the primary error
                            pass
            raise
        if transaction:
            con.execute("COMMIT")
        return rows

    def _persist_kept_files(
        self, files: Sequence[DownloadedFile], report: BCDASyncReport
    ) -> None:
        """Copy downloaded PHI files into ``keep_files_dir`` with ``0700``/``0600`` modes.

        Runs AFTER the DuckDB transaction commits and ``self.last_report`` is
        recorded; an I/O error here raises a distinct ``BCDAError`` stating that
        rows were already committed so operators never mistake a post-commit
        archive failure for a rolled-back load (REV-006).
        """
        assert isinstance(self.keep_files_dir, Path)
        kept_dir = self.keep_files_dir
        try:
            kept_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            # ``mkdir(mode=...)`` only applies when we create the directory and is
            # subject to the umask, so an existing looser directory would stay
            # loose around PHI. Tighten it explicitly (the owner of a directory we
            # are about to put claims in is us, not whoever made it).
            os.chmod(kept_dir, 0o700)
            for downloaded in files:
                destination = kept_dir / Path(downloaded.path).name
                _copy_private(downloaded.path, destination)
        except OSError as exc:
            raise BCDAError(
                f"BCDA export job {report.job_id} committed {report.total_rows} row(s) "
                f"into {self.table_name!r}, but copying downloaded files to "
                f"{kept_dir} failed: {exc}"
            ) from exc

    def _create_view(self, con: Any) -> None:
        table = quote_identifier(self.table_name)
        try:
            con.execute(
                f"CREATE OR REPLACE VIEW resources AS "
                f"SELECT id, resourceType, resource, patient_ref FROM {table}"
            )
        except Exception as exc:
            import duckdb

            if isinstance(exc, duckdb.BinderException):
                raise SchemaValidationError(
                    f"{self.__class__.__name__}: existing backing table "
                    f"{self.table_name!r} does not conform to the required "
                    f"resources schema (id, resourceType, resource, patient_ref): {exc}"
                ) from exc
            raise


def _copy_private(src: str, dst: Path) -> None:
    """Copy ``src`` to ``dst`` with mode ``0600`` from creation (and tighten existing)."""
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, "wb") as out_handle:
            fd = -1  # ownership transferred to out_handle
            with open(src, "rb") as in_handle:
                shutil.copyfileobj(in_handle, out_handle)
    finally:
        if fd >= 0:
            os.close(fd)



def _apply_partial_error_policy(
    report: ErrorReport, policy: str, *, job_id: str | None
) -> None:
    """Raise or warn according to the policy and the report's SEVERITIES (D-004).

    Called BEFORE anything is downloaded or loaded, so a raising outcome leaves
    the table untouched.
    """
    if report.is_empty:
        return
    detail = (
        f"BCDA export job {job_id} reported errors in {len(report.files)} file(s): "
        + "; ".join(report.files)
        + f". Issues: {report.summary()}"
    )
    if report.has_blocking_errors:
        if policy == "raise":
            raise BCDAPartialError(detail + ". Nothing was loaded.", report=report)
        _logger.warning(
            "%s Loading the complete files anyway (on_partial_error='warn').", detail
        )
        return
    _logger.info(
        "BCDA export job %s carried warning-only error files (no errors): %s",
        job_id,
        report.summary(),
    )


def _json_line_count(path: str) -> int:  # pragma: no cover - diagnostics only
    with open(path, encoding="utf-8") as handle:
        return sum(1 for line in handle if line.strip() and json.loads(line))
