"""Top-level fhir4ds command-line interface."""

from __future__ import annotations

import argparse

from . import cql, cql_server, dqm, fhirpath_cli, validate_resource, verify
from . import serve as serve_cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fhir4ds")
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
    if args.command == "dqm":
        return dqm.run(args)
    if args.command == "cql":
        return cql.run(args)
    if args.command == "cql-server":
        return cql_server.run(args)
    if args.command == "fhirpath":
        return fhirpath_cli.run(args)
    if args.command == "validate-resource":
        return validate_resource.run(args)
    if args.command == "verify":
        return verify.run(args)
    if args.command == "serve":
        return serve_cmd.run(args)
    if args.command == "dev":
        return dev_cmd.run(args)
    if args.command == "bcda":
        return bcda_cmd.run(args)

    if args.command == "claims":
        return claims_cmd.run(args)
    if args.command == "enrich":
        return enrich_cmd.run(args)
    if args.command == "dbt":
        return dbt_cmd.run(args)
    if args.command == "workload":
        return workload_cmd.run(args)
    if args.command == "profile":
        return profile_cmd.run(args)

    if args.command == "package":
        return package_cmd.run(args)

    if args.command == "testgen":
        return testgen_cmd.run(args)

    parser.print_help()
    return 2
