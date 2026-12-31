"""``fhir4ds package`` — resolve / lock / verify / readiness / build / feed.

FDD §4.3. Six subcommands, one module, following the ``fhir4ds/cli`` convention
(``configure_parser`` + ``run``). Nothing here is on an import path any other
command takes: the artifacts package is imported lazily inside ``run`` so a
``fhir4ds dqm`` invocation never pays for it.

Exit codes are the publish gate (FDD §4.10.1): ``readiness`` returns non-zero
when a dangling edge, an ambiguity, an unresolved opaque requirement or a
missing value set is present, so CI blocks rather than warns.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fhir4ds.cli.exit_codes import report as report_error

__all__ = ["configure_parser", "run"]


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="package_command", required=True)

    resolve = sub.add_parser(
        "resolve", help="Resolve a package and its include closure into the store"
    )
    resolve.add_argument("package", help="Package reference as <id>#<version>")
    resolve.add_argument("--out", help="Materialise the closure into this directory")
    resolve.add_argument(
        "--offline", action="store_true", help="Fail rather than touch the network"
    )
    resolve.add_argument("--lock", help="Verify and pin against this lock file")
    resolve.add_argument(
        "--store", help="Content-addressed store directory (default ~/.cache/fhir4ds/packages)"
    )
    resolve.add_argument(
        "--feed", action="append", default=[], help="Package feed URL to consult first"
    )
    resolve.add_argument(
        "--compile-check",
        action="store_true",
        help="Compile every library in the closure and record the verdict in the lock",
    )

    lock = sub.add_parser("lock", help="Resolve and write a content-addressed lock")
    lock.add_argument("package", help="Package reference as <id>#<version>")
    lock.add_argument("--out", required=True, help="Lock file to write")
    lock.add_argument("--offline", action="store_true")
    lock.add_argument("--store", help="Content-addressed store directory")
    lock.add_argument("--feed", action="append", default=[])
    lock.add_argument(
        "--compile-check",
        action="store_true",
        help="Compile every library in the closure and record the verdict in the lock",
    )

    verify = sub.add_parser("verify", help="Verify a resolved closure against a lock")
    verify.add_argument("lock", help="Lock file to verify against")
    verify.add_argument("--store", help="Content-addressed store directory")

    readiness = sub.add_parser(
        "readiness", help="Report terminology readiness over a closure"
    )
    readiness.add_argument("lock", help="Lock file naming the closure")
    readiness.add_argument("--store", help="Content-addressed store directory")
    readiness.add_argument("--json", dest="json_out", help="Write the JSON report here")
    readiness.add_argument("--csv", dest="csv_out", help="Write the CSV report here")

    build = sub.add_parser("build", help="Build a FHIR package from a directory of .cql")
    build.add_argument("srcdir", help="Directory containing .cql files")
    build.add_argument("--out-dir", required=True, help="Output directory")
    build.add_argument("--id", dest="package_id", help="Package id")
    build.add_argument("--version", help="Package version")
    build.add_argument("--canonical", help="Canonical url prefix")
    build.add_argument(
        "--no-compile-check",
        action="store_true",
        help="Skip the publish gate (do NOT use for a release artifact)",
    )

    feed = sub.add_parser("feed", help="Write an RSS package feed for built tarballs")
    feed.add_argument("dist_dir", help="Directory containing .tgz packages")
    feed.add_argument("--base-url", required=True, help="Public base URL of the tarballs")
    feed.add_argument("--out", required=True, help="Feed XML path to write")


def run(args: argparse.Namespace) -> int:
    # Imported here, not at module import: ``fhir4ds dqm`` must not pay for the
    # artifact layer (INV-1 / import isolation).
    from fhir4ds.cql.artifacts import (
        PackageRef,
        Store,
        build_feed,
        build_package,
        build_readiness_report,
        gated_terminology_patterns,
        read_lock,
        readiness_json,
        readiness_to_csv,
        readiness_to_dict,
        resolve_closure,
        verify_closure,
        write_lock,
    )
    from fhir4ds.cql.artifacts.errors import ArtifactError

    def open_store() -> Store:
        return Store.open(getattr(args, "store", None))

    def resolve_offline(lock_path: str):
        """Resolve the locked closure from the store, with no network at all."""
        lock = read_lock(lock_path)
        root = PackageRef(
            id=str(lock.identity.get("root", {}).get("id")),
            version=str(lock.identity.get("root", {}).get("version")),
        )
        return resolve_closure(root, store=open_store(), offline=True, lock=lock), lock

    command = args.package_command
    try:
        if command == "resolve":
            return _resolve(args, resolve_closure, read_lock, PackageRef, open_store)
        if command == "lock":
            closure = resolve_closure(
                PackageRef.parse(args.package),
                store=open_store(),
                offline=args.offline,
                lock=read_lock(args.lock) if getattr(args, "lock", None) else None,
                feeds=tuple(args.feed or ()),
                compile_check=args.compile_check,
            )
            digest = write_lock(closure, args.out)
            graph = closure.graph
            # Terminology REFERENCES include code systems; the value-set count is
            # the readiness surface and the identity row, so report both rather
            # than labelling one as the other.
            value_sets = {t.url for t in graph.terminology if t.kind == "value-set"}
            print(
                f"wrote {args.out}\n"
                f"  digest:          {digest}\n"
                f"  libraries:       {len(graph.nodes)}\n"
                f"  terminology refs: {len(graph.terminology)}\n"
                f"  value sets:      {len(value_sets)}"
            )
            if graph.has_problems:
                _print_problems(graph)
                return 3
            return 0
        if command == "verify":
            closure, lock = resolve_offline(args.lock)
            verification = verify_closure(closure, lock, store=open_store())
            print(
                json.dumps(
                    {
                        "outcome": verification.outcome,
                        "digest": verification.digest,
                        "expected_digest": verification.expected_digest,
                        "detail": list(verification.detail),
                    },
                    indent=2,
                )
            )
            return 0 if verification.outcome == "match" else 1
        if command == "readiness":
            closure, _ = resolve_offline(args.lock)
            report = build_readiness_report(
                closure.graph, gated_patterns=gated_terminology_patterns()
            )
            if args.json_out:
                Path(args.json_out).write_text(readiness_json(report), encoding="utf-8")
            if args.csv_out:
                Path(args.csv_out).write_text(readiness_to_csv(report), encoding="utf-8")
            print(readiness_json(report))
            payload = readiness_to_dict(report)
            return 0 if payload["ok"] else 1
        if command == "build":
            result = build_package(
                args.srcdir,
                args.out_dir,
                package_id=args.package_id,
                version=args.version,
                canonical_prefix=args.canonical,
                require_compile=not args.no_compile_check,
            )
            print(
                json.dumps(
                    {
                        "package": f"{result.package_id}#{result.version}",
                        "tarball": str(result.tarball),
                        "sha256": result.sha256,
                        "libraries": list(result.libraries),
                        "verdicts": result.verdicts,
                    },
                    indent=2,
                )
            )
            return 0
        if command == "feed":
            path = build_feed(args.dist_dir, args.base_url, args.out)
            print(f"wrote {path}")
            return 0
    except (ArtifactError, OSError, ValueError) as exc:
        # A lock, a store or a source directory that is not what the option
        # names is input (exit 2); a refused write is a failure of the run.
        return report_error("fhir4ds package", exc)

    print(f"ERROR: unknown package command {command!r}", file=sys.stderr)
    return 2


def _resolve(args, resolve_closure, read_lock, package_ref_cls, open_store) -> int:
    lock = read_lock(args.lock) if getattr(args, "lock", None) else None
    closure = resolve_closure(
        package_ref_cls.parse(args.package),
        store=open_store(),
        offline=args.offline,
        lock=lock,
        feeds=tuple(args.feed or ()),
        out_dir=args.out,
        compile_check=args.compile_check,
    )
    graph = closure.graph
    print(
        json.dumps(
            {
                "root": f"{graph.root.id}#{graph.root.version}",
                "digest": closure.lock.digest if closure.lock else None,
                "root_dir": closure.root_dir,
                "libraries": len(graph.nodes),
                "terminology_refs": len(graph.terminology),
                "value_sets": len({t.url for t in graph.terminology if t.kind == "value-set"}),
                "dangling_edges": len(graph.dangling_edges),
                "ambiguities": len(graph.ambiguities),
                "unclassified_edges": len(graph.unclassified_edges),
                "unresolved_opaque_required": len(graph.unresolved_opaque_required),
            },
            indent=2,
        )
    )
    if graph.has_problems:
        _print_problems(graph)
        return 3
    return 0


def _print_problems(graph) -> None:
    for label, rows in (
        ("dangling edge", graph.dangling_edges),
        ("ambiguity", graph.ambiguities),
        ("unclassified edge", graph.unclassified_edges),
        ("required-but-opaque", graph.unresolved_opaque_required),
    ):
        for row in rows:
            print(f"  {label}: {row.get('message')}", file=sys.stderr)
