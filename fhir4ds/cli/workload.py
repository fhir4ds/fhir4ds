"""``fhir4ds workload`` — what a CQL workload requires, and whether the data is there.

    fhir4ds workload extract LIBRARY.cql --id ID [--version V] [--canonical URL]
                               [--kind measure|library] [--population LABEL=DEF ...]
                               [--include-dir DIR ...] --output CONTRACT.json
                               [--listing requirements.md [--listing-format markdown|html]]
    fhir4ds workload assess --contract CONTRACT.json [--db FILE] [--source-table NAME]
                               [--valuesets FILE_OR_DIR ...] --output ASSESSMENT.json

``extract`` is pure: it reads the CQL text and its includes and writes the
contract (``fhir4ds.workload``); ``--listing`` additionally renders it for a
measure author (plan §5.5 "The listing"; generated, never hand-edited). ``assess`` answers the contract on a snapshot
table (``id, resourceType, resource, patient_id|patient_ref``) with one grouped
DuckDB query per resource type; the output carries the contract and one
assessment row per requirement, sorted. The reporting CLI takes it as
``--workload ASSESSMENT.json``.

Exit codes: ``0`` success · ``1`` the assessment ran with unavailable inputs
(the file is still written; the reason is on every unavailable row) · ``2``
invalid command-line input or a file that cannot be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

__all__ = ["configure_parser", "main"]

LISTING_FORMATS = ("markdown", "html")


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="workload_command", required=True)

    extract = sub.add_parser("extract", help="Write the workload contract of a CQL library")
    extract.add_argument("cql", type=Path, help="The main library (a measure's CQL or a library)")
    extract.add_argument("--id", required=True, help="Workload id (content is addressed on it)")
    extract.add_argument("--version", help="Workload version (default: the library's version)")
    extract.add_argument("--canonical", help="Workload canonical URL")
    extract.add_argument("--kind", choices=("measure", "library"), default="library")
    extract.add_argument(
        "--population", action="append", default=[], metavar="LABEL=DEFINITION",
        help="A population label and the definition name it counts (repeatable)",
    )
    extract.add_argument(
        "--include-dir", action="append", default=[], type=Path, metavar="DIR",
        help="A directory holding included libraries as `<Name>.cql` (repeatable)",
    )
    extract.add_argument("--output", required=True, type=Path, help="Contract JSON to write")
    extract.add_argument(
        "--listing", type=Path, metavar="FILE",
        help="Also render the contract for a measure author (one section per population)",
    )
    extract.add_argument(
        "--listing-format", choices=LISTING_FORMATS, default="markdown",
        help="Listing format (default: markdown)",
    )

    assess = sub.add_parser("assess", help="Answer a contract on a snapshot table")
    assess.add_argument("--contract", required=True, type=Path, help="Contract JSON from `extract`")
    assess.add_argument("--db", type=Path, help="DuckDB database file (opened read-only; default: in-memory)")
    assess.add_argument("--source-table", default="resources", help="Snapshot table name")
    assess.add_argument(
        "--valuesets", action="append", default=[], type=Path, metavar="FILE_OR_DIR",
        help="ValueSet resources to expand (a JSON file, an NDJSON file or a directory; repeatable)",
    )
    assess.add_argument("--output", required=True, type=Path, help="Assessment JSON to write")


def _population(text: str) -> tuple[str, str]:
    label, separator, definition = text.partition("=")
    if not separator or not label.strip() or not definition.strip():
        raise ValueError(f"--population expects LABEL=DEFINITION, got {text!r}")
    return label.strip(), definition.strip()


def _library_loader(include_dirs: list[Path]):
    missing: list[str] = []

    def load(alias: str, version: str | None = None) -> str | None:
        for directory in include_dirs:
            path = directory / f"{alias}.cql"
            if path.is_file():
                return path.read_text(encoding="utf-8")
        missing.append(alias)
        return None

    return load, missing


def _run_extract(args: argparse.Namespace) -> int:
    import fhir4ds.workload as workload
    from fhir4ds.cql.parser import parse_cql

    source = args.cql.read_text(encoding="utf-8")
    loader, missing = _library_loader(args.include_dir)
    populations = dict(_population(item) for item in args.population)
    version = args.version or parse_cql(source).version
    if not version:
        raise ValueError("the library declares no version; pass --version")
    contract = workload.extract_workload(
        source, loader, workload_id=args.id, workload_version=version,
        canonical=args.canonical, kind=args.kind, populations=populations or None,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(contract.to_json() + "\n", encoding="utf-8")
    if args.listing is not None:
        listing = workload.render_listing(contract, format=args.listing_format)
        args.listing.parent.mkdir(parents=True, exist_ok=True)
        args.listing.write_text(listing, encoding="utf-8")
    for alias in sorted(set(missing)):
        print(f"warning: include {alias} not found in --include-dir; it is a coverage gap", file=sys.stderr)
    return 0


def _valueset_resources(paths: list[Path]) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = []
    for path in paths:
        files = sorted(path.glob("*.json")) + sorted(path.glob("*.ndjson")) if path.is_dir() else [path]
        if not path.exists():
            raise FileNotFoundError(str(path))
        for file in files:
            text = file.read_text(encoding="utf-8")
            for line in (text.splitlines() if file.suffix == ".ndjson" else [text]):
                if not line.strip():
                    continue
                resource = json.loads(line)
                if resource.get("resourceType") != "ValueSet":
                    raise ValueError(f"{file} is not a ValueSet resource")
                resources.append(resource)
    return resources


def _run_assess(args: argparse.Namespace) -> int:
    import duckdb

    import fhir4ds.workload as workload
    from fhir4ds.cql.loader import FHIRDataLoader
    from fhir4ds.sources.base import quote_identifier as quote_sql_identifier
    from fhir4ds.sources.base import quote_sql_literal

    contract = workload.contract_from_dict(
        json.loads(args.contract.read_text(encoding="utf-8"))
    )
    if args.db is None:
        connection = duckdb.connect()
    else:
        connection = duckdb.connect(config={"allow_unsigned_extensions": "true"})
        snapshot = quote_sql_literal(str(args.db.resolve(strict=True)))
        connection.execute(f"ATTACH {snapshot} AS workload_snapshot (READ_ONLY)")
        table = quote_sql_identifier(args.source_table)
        connection.execute(
            f"CREATE VIEW {table} AS SELECT * FROM workload_snapshot.main.{table}"
        )
    with connection:
        loaded: list[str] = []
        if args.valuesets:
            resources = _valueset_resources(args.valuesets)
            FHIRDataLoader(connection).load_valuesets(resources, workload.assess.DEFAULT_VALUESET_TABLE)
            loaded = [resource["url"] for resource in resources]
        assessment = workload.assess_workload(
            contract, connection, source_table=args.source_table,
            loaded_valuesets=loaded,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(assessment.to_json() + "\n", encoding="utf-8")
    unavailable = sum(
        1 for row in assessment.requirements if row.status.value == "unavailable"
    )
    print(f"{len(assessment.requirements)} requirements assessed; {unavailable} unavailable")
    return 1 if unavailable else 0


def run(args: argparse.Namespace) -> int:
    """Entry for the top-level ``fhir4ds`` parser and ``python -m fhir4ds.workload``."""
    try:
        if args.workload_command == "extract":
            return _run_extract(args)
        return _run_assess(args)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"fhir4ds workload: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fhir4ds workload", description=__doc__)
    configure_parser(parser)
    return run(parser.parse_args(argv))
