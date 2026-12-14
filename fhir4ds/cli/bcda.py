"""``fhir4ds bcda`` — sync Medicare claims from CMS BCDA v3 into DuckDB (FHIR4-138).

    fhir4ds bcda sync [--environment sandbox|production] [--type T,T] [--since INSTANT]
                      [--resume JOB_ID] [--on-partial-error raise|warn]
                      [--out DIR] [--table NAME] [--db FILE] [--json FILE]
    fhir4ds bcda cancel JOB_ID
    fhir4ds bcda jobs

Credentials are read from the environment BY NAME (``BCDA_CLIENT_ID`` /
``BCDA_CLIENT_SECRET``). There is deliberately no ``--client-secret`` flag: a
value passed on the command line is visible in the process list and in shell
history, and this API carries real Medicare claims in production.

Exit codes: ``0`` success · ``1`` the export reported blocking errors (the
default ``raise`` policy) · ``2`` a configuration, authentication, transport or
rate-limit failure · ``130`` interrupted.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

__all__ = ["configure_parser", "run"]


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="bcda_command", required=True)

    sync = sub.add_parser("sync", help="Run or resume a BCDA export and load it into DuckDB")
    sync.add_argument(
        "--environment",
        choices=("sandbox", "production"),
        default="sandbox",
        help="sandbox (synthetic data, default) or production (real claims; UNTESTED)",
    )
    sync.add_argument("--type", dest="resource_types", help="Comma-separated FHIR resource types")
    sync.add_argument(
        "--since",
        help="FHIR instant; export only resources updated after it. Defaults to a full export",
    )
    sync.add_argument("--resume", metavar="JOB_ID", help="Poll a job already started on CMS")
    sync.add_argument(
        "--on-partial-error",
        choices=("raise", "warn"),
        default="raise",
        help="raise (default) stops before loading when the export reports errors; warn loads "
        "the complete files and reports them",
    )
    sync.add_argument("--out", metavar="DIR", help="Keep the downloaded NDJSON files here (0700)")
    sync.add_argument(
        "--table", default="bcda_resources", help="Backing table name (the view is 'resources')"
    )
    sync.add_argument("--db", metavar="FILE", help="DuckDB database file (default: in-memory)")
    sync.add_argument("--json", dest="json_out", metavar="FILE", help="Write the sync report as JSON")
    sync.add_argument(
        "--max-workers", type=int, default=4, help="Concurrent downloads (default 4)"
    )

    cancel = sub.add_parser("cancel", help="Cancel a BCDA export job on CMS's side")
    cancel.add_argument("job_id")
    cancel.add_argument("--environment", choices=("sandbox", "production"), default="sandbox")

    jobs = sub.add_parser("jobs", help="List recent BCDA export jobs")
    jobs.add_argument("--environment", choices=("sandbox", "production"), default="sandbox")
    jobs.add_argument("--limit", type=int, default=10)


def run(args: argparse.Namespace) -> int:
    # Imported here so `fhir4ds dqm` and friends never pay for this package.
    import fhir4ds
    from fhir4ds.sources.bcda import (
        BCDAAuthError,
        BCDAConfigError,
        BCDACredentials,
        BCDAError,
        BCDAJobError,
        BCDAPartialError,
        BCDARateLimited,
        BCDASource,
        BCDATransportError,
    )

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        credentials = BCDACredentials.from_env()
        if args.bcda_command == "cancel":
            source = BCDASource(credentials=credentials, environment=args.environment, sync_on_register=False)
            status = source.cancel(args.job_id)
            print(f"cancel requested for job {args.job_id}: HTTP {status}")
            return 0
        if args.bcda_command == "jobs":
            return _list_jobs(args)
        return _sync(args, credentials, fhir4ds)

    except BCDAPartialError as exc:
        # exit 1: the export itself reported blocking errors
        print(f"BCDA export reported errors - nothing was loaded:\n  {exc}", file=sys.stderr)
        return 1
    except BCDAConfigError as exc:
        print(f"CONFIGURATION ERROR: {exc}", file=sys.stderr)
        return 2
    except (BCDAAuthError, BCDARateLimited, BCDAJobError, BCDATransportError) as exc:
        print(f"BCDA ERROR: {exc}", file=sys.stderr)
        return 2
    except BCDAError as exc:  # any other typed connector failure
        print(f"BCDA ERROR: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:  # pragma: no cover - interactive
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"BCDA ERROR: {exc}", file=sys.stderr)
        return 2


def _write_json_atomic_private(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write a JSON report with ``0600`` permissions (REV-017)."""
    target = path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        try:
            os.chmod(fd, 0o600)
            view = memoryview(encoded)
            written = 0
            total = len(view)
            while written < total:
                count = os.write(fd, view[written:])
                if count <= 0:
                    raise OSError(f"short write to {target!r} ({written}/{total} bytes written)")
                written += count
        finally:
            os.close(fd)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _sync(args: argparse.Namespace, credentials, fhir4ds) -> int:
    from fhir4ds.sources.bcda import BCDASource
    from fhir4ds.sources.bcda.types import DEFAULT_RESOURCE_TYPES

    resource_types = (
        tuple(t.strip() for t in args.resource_types.split(","))
        if args.resource_types is not None
        else DEFAULT_RESOURCE_TYPES
    )
    keep_dir = Path(args.out).expanduser() if args.out else None
    source = BCDASource(
        credentials=credentials,
        environment=args.environment,
        table_name=args.table,
        resource_types=resource_types,
        since=args.since,
        resume_job_id=args.resume,
        on_partial_error=args.on_partial_error,
        max_workers=args.max_workers,
        keep_files_dir=keep_dir,
    )
    # The public factory, not a bare duckdb.connect(): it enables the native
    # C++ extensions (a bare connection silently falls back to Python UDFs and
    # logs two warnings about it) and registers the UDFs the resources view needs.
    db_path = str(Path(args.db).expanduser()) if args.db else None
    con = fhir4ds.create_connection(db_path) if db_path else fhir4ds.create_connection()
    try:
        report = source.sync(con)
        source.register(con)  # mount the view over what was just loaded
    finally:
        con.close()
    print(report)
    if report.transaction_time and not args.since:
        print(f"\nNext incremental sync:  --since {report.transaction_time}")

    payload = {
        "job_id": report.job_id,
        "transaction_time": report.transaction_time,
        "environment": report.environment,
        "resumed": report.resumed,
        "rows_by_type": dict(report.rows_by_type),
        "total_rows": report.total_rows,
        "files": list(report.files),
        "error_report": (
            {
                "files": [_file_label(url) for url in report.error_report.files],
                "issue_counts": {f"{s}/{c}": n for (s, c), n in report.error_report.issue_counts.items()},
            }
            if report.error_report and not report.error_report.is_empty
            else None
        ),
    }
    if args.json_out:
        _write_json_atomic_private(Path(args.json_out), payload)
    return 0


def _file_label(url: str) -> str:
    """A file's name, without the job id in its path.

    The manifest's URLs are ``/data/<job id>/<file>``. A report is something
    people paste into tickets and commit, and a job id is all that is needed to
    poll the job or re-download its files while they are valid — so the report
    carries the file name, which is what identifies an error file, and not the
    id-bearing URL.
    """
    return url.rstrip("/").rsplit("/", 1)[-1]


def _list_jobs(args: argparse.Namespace) -> int:
    from fhir4ds.sources.bcda import BCDAClient, BCDACredentials

    client = BCDAClient(credentials=BCDACredentials.from_env(), environment=args.environment)
    rows = client.list_jobs(limit=args.limit)
    for row in rows:
        print(json.dumps(row))
    return 0
