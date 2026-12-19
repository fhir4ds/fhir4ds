"""CLI for claims ingestion: preflight, convert, status (AMUX-314)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .convert import RESOURCE_ORDER, convert_tables
from .lifecycle import LifecycleRules
from .mapping import load_mapping_file
from .report import ConversionReport
from .sources import PostgresProvider, fetch_tables, provider_from_spec

_NDJSON_TYPES = RESOURCE_ORDER


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="claims_command")

    preflight = sub.add_parser(
        "preflight", help="Run diagnostics over a mapped claims feed"
    )
    _add_mapping(preflight)

    convert = sub.add_parser(
        "convert", help="Deterministically convert a claims feed to FHIR R4"
    )
    _add_mapping(convert)
    convert.add_argument("--out", required=True, help="output directory for NDJSON")
    convert.add_argument(
        "--load",
        action="store_true",
        help="load the produced NDJSON through FHIRDataLoader after writing it",
    )
    convert.add_argument(
        "--db", default=None, help="DuckDB database file for --load (default: in-memory)"
    )
    convert.add_argument(
        "--no-preflight", action="store_true", help="skip preflight diagnostics"
    )

    status = sub.add_parser("status", help="Show active claim state from a loaded run")
    status.add_argument("--db", required=True, help="DuckDB database file")


def _add_mapping(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("mapping", help="path to a JSON or YAML mapping config")


def run(args: argparse.Namespace) -> int:
    if args.claims_command == "preflight":
        return _run_preflight(args)
    if args.claims_command == "convert":
        return _run_convert(args)
    if args.claims_command == "status":
        return _run_status(args)
    return 2


def _connection(args: argparse.Namespace):
    import duckdb

    db = getattr(args, "db", None)
    return duckdb.connect(db) if db else duckdb.connect()


def _run_preflight(args: argparse.Namespace) -> int:
    from .preflight import run_preflight

    mapping = load_mapping_file(args.mapping)
    provider = provider_from_spec(mapping.source)
    con = _connection(args)
    try:
        report = run_preflight(con, provider, mapping)
    finally:
        # Best-effort detach is deliberate; the connection is always closed.
        if isinstance(provider, PostgresProvider):
            try:
                provider.detach(con)
            except Exception:
                pass
        con.close()
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0 if report.ok else 1


def _run_convert(args: argparse.Namespace) -> int:
    from .preflight import run_preflight
    from fhir4ds.operations import validate_resource

    mapping = load_mapping_file(args.mapping)
    provider = provider_from_spec(mapping.source)
    con = _connection(args)
    try:
        if not args.no_preflight:
            preflight = run_preflight(con, provider, mapping)
            if not preflight.ok:
                print(
                    json.dumps(preflight.to_dict(), indent=2, sort_keys=True),
                    file=sys.stderr,
                )
                return 1

        rows = fetch_tables(con, provider, mapping)
        result = convert_tables(rows, mapping, LifecycleRules())

        # Validation gate: every resource must pass the base FHIR verdict.
        failures = []
        for resource in result.resources:
            verdict = validate_resource(resource)
            if not verdict.ok:
                failures.append(
                    (resource["resourceType"], resource.get("id"), verdict.to_dict())
                )
        if failures:
            print(
                json.dumps(
                    {"validation_failures": failures[:20], "count": len(failures)},
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1

        out_dir = Path(args.out)
        _prepare_private_dir(out_dir)
        for rtype in _NDJSON_TYPES:
            typed = [r for r in result.resources if r["resourceType"] == rtype]
            if not typed:
                continue
            path = out_dir / f"{rtype}.ndjson"
            existing = path.exists()
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                for resource in typed:
                    fh.write(json.dumps(resource, separators=(",", ":")))
                    fh.write("\n")
            if not existing:
                os.chmod(path, 0o600)
        report = result.report(mapping, output_dir=str(out_dir))
        (out_dir / "conversion_report.json").write_text(
            report.to_json(), encoding="utf-8"
        )

        if args.load:
            from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

            loader = FHIRDataLoader(con)
            total = 0
            for rtype in _NDJSON_TYPES:
                path = out_dir / f"{rtype}.ndjson"
                if path.exists():
                    total += loader.load_ndjson(path, strict=True)
            _write_active_state(con, result)
            print(json.dumps({"loaded_resources": total}, indent=2))
        print(report.to_json())
        return 0
    finally:
        # Best-effort detach is deliberate (mirrors the sources unregister
        # doctrine); the connection itself is always closed here.
        if isinstance(provider, PostgresProvider):
            try:
                provider.detach(con)
            except Exception:
                pass
        con.close()


def _write_active_state(con, result) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS claims_active_state ("
        "claim_id VARCHAR, version VARCHAR, status VARCHAR, resource_id VARCHAR)"
    )
    con.execute("DELETE FROM claims_active_state")
    for v in result.active_state:
        con.execute(
            "INSERT INTO claims_active_state VALUES (?, ?, ?, ?)",
            [v.claim_id, v.version, v.status, v.resource_id],
        )


def _run_status(args: argparse.Namespace) -> int:
    import duckdb

    if not args.db or not Path(args.db).is_file():
        print(f"database file not found: {args.db}", file=sys.stderr)
        return 1
    con = duckdb.connect(args.db, read_only=True)
    try:
        rows = con.execute(
            "SELECT claim_id, version, status, resource_id FROM claims_active_state "
            "ORDER BY claim_id"
        ).fetchall()
    except Exception as exc:
        print(f"no claims_active_state table in {args.db}: {exc}", file=sys.stderr)
        return 1
    finally:
        con.close()
    print(json.dumps([list(map(str, r)) for r in rows], indent=2))
    return 0


def _prepare_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


__all__ = ["configure_parser", "run"]
