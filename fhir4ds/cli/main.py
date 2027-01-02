"""Top-level fhir4ds command-line interface."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

from fhir4ds.cli.exit_codes import REPORTABLE_ERRORS, report

from . import cql, cql_server, dqm, fhirpath_cli, validate_resource, verify
from . import serve as serve_cmd


def main(argv: list[str] | None = None) -> int:
    import fhir4ds

    parser = argparse.ArgumentParser(prog="fhir4ds")
    parser.add_argument(
        "--version",
        action="version",
        version=f"fhir4ds {fhir4ds.__version__}",
        help="Print the fhir4ds version and exit",
    )
    subparsers = parser.add_subparsers(dest="command")

    dqm_parser = subparsers.add_parser("dqm", help="Run digital quality measures")
    dqm.configure_parser(dqm_parser)

    cql_parser = subparsers.add_parser(
        "cql", help="Translate or evaluate CQL (WASM-demo-aligned surface)"
    )
    cql.configure_parser(cql_parser)

    cql_server_parser = subparsers.add_parser(
        "cql-server",
        help="Serve the local FHIR $cql conformance facade",
    )
    cql_server.configure_parser(cql_server_parser)

    fhirpath_parser = subparsers.add_parser(
        "fhirpath", help="Evaluate a FHIRPath expression against a resource"
    )
    fhirpath_cli.configure_parser(fhirpath_parser)

    validate_parser = subparsers.add_parser(
        "validate-resource", help="Validate FHIR resource JSON files"
    )
    validate_resource.configure_parser(validate_parser)

    verify_parser = subparsers.add_parser(
        "verify",
        help="Evaluate a CQL library against a dataset with optional test cases",
    )
    verify.configure_parser(verify_parser)

    serve_parser = subparsers.add_parser(
        "serve",
        help="Serve the FHIR R4 / SQL-on-FHIR HTTP API (requires the [serve] extra)",
    )
    serve_cmd.configure_parser(serve_parser)

    from . import bcda as bcda_cmd
    from . import claims as claims_cmd
    from . import dev as dev_cmd
    from . import package as package_cmd
    from . import profile as profile_cmd
    from . import workload as workload_cmd

    dev_parser = subparsers.add_parser(
        "dev", help="Start the CQL cleanroom dev server (single-user, 127.0.0.1)"
    )
    dev_cmd.configure_parser(dev_parser)

    bcda_parser = subparsers.add_parser(
        "bcda",
        help="Sync Medicare claims from the CMS BCDA v3 API into DuckDB (FHIR4-138)",
    )
    bcda_cmd.configure_parser(bcda_parser)

    claims_parser = subparsers.add_parser(
        "claims",
        help="Map tabular claims (CSV/Parquet/DuckDB/Postgres) to FHIR R4 (AMUX-314)",
    )
    claims_cmd.configure_parser(claims_parser)

    workload_parser = subparsers.add_parser(
        "workload",
        help="Extract what a CQL workload requires and assess it on a snapshot",
    )
    workload_cmd.configure_parser(workload_parser)

    from fhir4ds.enrichment import cli as enrich_cmd

    enrich_parser = subparsers.add_parser(
        "enrich",
        help="Terminology enrichment through medterm4ds: run, compare, measure (AMUX-315)",
    )
    enrich_cmd.configure_parser(enrich_parser)
    profile_parser = subparsers.add_parser(
        "profile",
        help="Capture a workload profile, render it, compare two profiles",
    )
    profile_cmd.configure_parser(profile_parser)

    package_parser = subparsers.add_parser(
        "package",
        help="Resolve, lock, verify and publish CQL artifacts (FHIR packages)",
    )
    package_cmd.configure_parser(package_parser)

    from fhir4ds.dbt import cli as dbt_cmd

    dbt_parser = subparsers.add_parser(
        "dbt",
        help="Generate a dbt project from a composition manifest (AMUX-313)",
    )
    dbt_cmd.configure_parser(dbt_parser)

    from fhir4ds.testgen import cli as testgen_cmd

    testgen_parser = subparsers.add_parser(
        "testgen",
        help="Decision coverage, candidate fixtures and replay for CQL measures",
    )
    testgen_cmd.configure_parser(testgen_parser)

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    if args.command == "claims" and args.claims_command is None:
        # QA-D20-012: a command group without a subcommand prints its usage.
        claims_parser.print_help(sys.stderr)
        return 2
    try:
        return _dispatch(args)
    except REPORTABLE_ERRORS as exc:
        # The last boundary (ARCH-003): a command answers its own failures; what
        # still escapes is invalid input (exit 2), or I/O and the engine (exit 1),
        # each as one typed line. A bug is none of these and keeps its traceback.
        return report(f"fhir4ds {args.command}", exc)


def _dispatch(args: argparse.Namespace) -> int:
    """Route one parsed command to its module's ``run``."""
    # Imported here, not at module import: ``fhir4ds <other command>`` and
    # ``import fhir4ds`` never pay for them.
    from fhir4ds.dbt import cli as dbt_cmd
    from fhir4ds.enrichment import cli as enrich_cmd
    from fhir4ds.testgen import cli as testgen_cmd

    from . import bcda as bcda_cmd
    from . import claims as claims_cmd
    from . import dev as dev_cmd
    from . import package as package_cmd
    from . import profile as profile_cmd
    from . import workload as workload_cmd

    commands: dict[str, Callable[[argparse.Namespace], int]] = {
        "dqm": dqm.run,
        "cql": cql.run,
        "cql-server": cql_server.run,
        "fhirpath": fhirpath_cli.run,
        "validate-resource": validate_resource.run,
        "verify": verify.run,
        "serve": serve_cmd.run,
        "dev": dev_cmd.run,
        "bcda": bcda_cmd.run,
        "claims": claims_cmd.run,
        "enrich": enrich_cmd.run,
        "dbt": dbt_cmd.run,
        "workload": workload_cmd.run,
        "profile": profile_cmd.run,
        "package": package_cmd.run,
        "testgen": testgen_cmd.run,
    }
    run = commands.get(args.command)
    if run is None:
        raise ValueError(f"unknown command {args.command!r}")
    return run(args)
