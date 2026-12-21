"""``fhir4ds dbt init``: write a dbt project for a composition manifest."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="verb", required=True)
    init = sub.add_parser(
        "init",
        help="generate a dbt (dbt-duckdb) project from a composition manifest",
    )
    init.add_argument("--manifest", required=True, help="composition manifest.json")
    init.add_argument("--out", required=True, help="directory to write the project into")
    init.add_argument(
        "--source-table", default="resources", help="[schema.]table (default resources)"
    )
    init.add_argument("--project-name", help="dbt project name (default fhir4ds_<manifest dir>)")
    init.add_argument(
        "--force", action="store_true", help="write into a non-empty output directory"
    )


def run(args: argparse.Namespace) -> int:
    from .project import DbtProjectError, build_dbt_project, write_dbt_project

    out = Path(args.out)
    try:
        project = build_dbt_project(
            Path(args.manifest), source_table=args.source_table, project_name=args.project_name
        )
    except (DbtProjectError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if out.exists() and any(out.iterdir()) and not args.force:
        print(
            f"ERROR: {out} is not empty; pass --force to add the project files to it",
            file=sys.stderr,
        )
        return 2
    try:
        written = write_dbt_project(project, out)
    except OSError as exc:
        print(f"ERROR: cannot write the project: {exc}", file=sys.stderr)
        return 2
    kinds = {}
    for model in project.models:
        kinds[model.kind] = kinds.get(model.kind, 0) + 1
    print(
        f"wrote {len(written)} files to {out}: {len(project.models)} models "
        f"({kinds.get('view', 0)} ViewDefinition, {kinds.get('sqlquery', 0)} SQLQuery) "
        f"in schema '{project.schema}'"
    )
    print("next: put FHIR NDJSON under data/, then  cd", out, "&& dbt run --profiles-dir .")
    return 0
