"""CLI for CQL translation and evaluation aligned with the WASM demo surface.

``fhir4ds cql translate``  — CQL → SQL (the CQLEditor/SQLOutput capability).
``fhir4ds cql evaluate``   — evaluate a library against a dataset
                             (the CQLEditor Run capability; ``verify``
                             remains the battery command with tests,
                             evidence, and baselines).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fhir4ds.cli.exit_codes import exit_code_for_envelope, report
from fhir4ds.cli.inputs import (
    dataset_spec,
    include_libraries,
    json_arg,
    library,
    output_problem,
    refuse_aliasing,
)


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="cql_command")

    translate = sub.add_parser(
        "translate", help="Translate CQL to SQL (no execution)"
    )
    translate.add_argument("library", help="Path to the main .cql library")
    translate.add_argument(
        "--include-dir", action="append", default=None,
        help="Directory containing included libraries (repeatable; a path that "
        "is not a directory is refused)",
    )
    translate.add_argument(
        "--audit", action="store_true",
        help="Use population SQL shape (one row per patient, plain boolean "
        "columns) instead of the one-row CTE shape the SQL viewer shows",
    )
    translate.add_argument(
        "--parameters", default=None, help="JSON object of parameter values"
    )
    translate.add_argument(
        "--output-columns", default=None,
        help='JSON object {"COLUMN": "CQL define name"} (population mode)',
    )
    translate.add_argument(
        "--sql-out", default=None,
        help="Write the generated SQL to this path instead of stdout (refused "
        "when it is also the library or an include)",
    )

    evaluate = sub.add_parser(
        "evaluate", help="Evaluate a CQL library against a dataset"
    )
    evaluate.add_argument("library", help="Path to the main .cql library")
    evaluate.add_argument(
        "--include-dir", action="append", default=None,
        help="Directory containing included libraries (repeatable; a path that "
        "is not a directory is refused)",
    )
    evaluate.add_argument(
        "--data", action="append", default=None,
        help="Dataset (repeatable): NDJSON files, Bundle .json files, single-resource "
        ".json files, or a directory: a directory contributes its NDJSON files and "
        "reads its .json files only when it has no NDJSON; NDJSON, Bundles and "
        "single resources cannot be mixed in one command",
    )
    evaluate.add_argument(
        "--valueset", action="append", default=None,
        help="ValueSet JSON file (repeatable)",
    )
    evaluate.add_argument(
        "--parameters", default=None, help="JSON object of parameter values"
    )
    evaluate.add_argument(
        "--output-columns", default=None,
        help='JSON object {"COLUMN": "CQL define name"}',
    )
    evaluate.add_argument(
        "--emit-sql", action="store_true", help="Include generated SQL in output"
    )


def _inputs(args: argparse.Namespace) -> list[Path]:
    """Every file ``cql translate|evaluate`` reads (for the output-aliasing check)."""
    paths = [Path(args.library)]
    for directory in args.include_dir or []:
        paths.extend(sorted(Path(directory).glob("*.cql")))
    for entry in (getattr(args, "data", None) or []) + (getattr(args, "valueset", None) or []):
        path = Path(entry)
        if path.is_dir():
            paths.extend(sorted(path.glob("*.json")))
            paths.extend(sorted(path.glob("*.ndjson")))
        else:
            paths.append(path)
    return paths


def _refuse_aliasing(args: argparse.Namespace) -> None:
    refuse_aliasing([("--sql-out", Path(args.sql_out))], _inputs(args))


def _translate(args: argparse.Namespace) -> int:
    from fhir4ds.operations import translate_cql

    try:
        main = library(args.library)
        libraries = [main, *include_libraries(args.include_dir)]
        parameters = json_arg(args.parameters, "parameters")
        output_columns = json_arg(args.output_columns, "output-columns")
        if args.sql_out:
            _refuse_aliasing(args)
    except (ValueError, OSError) as exc:
        return report("fhir4ds cql", exc)

    result = translate_cql(
        libraries,
        main,
        audit_mode="population" if args.audit else "none",
        parameters=parameters,
        output_columns=output_columns,
    )
    payload = result.to_dict()
    payload["library"] = str(args.library)
    if not result.ok:
        print(json.dumps(payload, indent=2))
        return exit_code_for_envelope(result.diagnostics)
    if args.sql_out:
        try:
            Path(args.sql_out).write_text(result.sql, encoding="utf-8")
        except OSError as exc:
            return report("fhir4ds cql", output_problem("--sql-out", Path(args.sql_out), exc))
        payload["sql_path"] = str(args.sql_out)
        payload.pop("sql", None)
        print(json.dumps(payload, indent=2))
    else:
        print(json.dumps(payload, indent=2))
    return 0


def _evaluate(args: argparse.Namespace) -> int:
    from fhir4ds import create_connection
    from fhir4ds.operations import evaluate_library

    try:
        main = library(args.library)
        libraries = [main, *include_libraries(args.include_dir)]
        parameters = json_arg(args.parameters, "parameters")
        output_columns = json_arg(args.output_columns, "output-columns")
        dataset = dataset_spec(args.data, args.valueset)
    except (ValueError, OSError) as exc:
        return report("fhir4ds cql", exc)

    conn = create_connection()
    try:
        result = evaluate_library(
            libraries, main, dataset, conn,
            parameters=parameters, output_columns=output_columns,
            emit_sql=args.emit_sql,
        )
    except Exception as exc:  # adapter boundary: never a traceback
        from fhir4ds.operations import diagnostic_from_exception

        diag = diagnostic_from_exception(exc, context="cql evaluate")
        print(
            json.dumps(
                {"schema": 1, "ok": False, "passed": None,
                 "diagnostics": [diag.to_dict()]},
                indent=2,
            )
        )
        return exit_code_for_envelope([diag])
    finally:
        conn.close()

    payload = result.to_dict()
    payload["library"] = str(args.library)
    print(json.dumps(payload, indent=2))
    if not result.ok:
        return exit_code_for_envelope(result.diagnostics)
    return 0


def run(args: argparse.Namespace) -> int:
    if args.cql_command == "translate":
        return _translate(args)
    if args.cql_command == "evaluate":
        return _evaluate(args)
    print("ERROR: fhir4ds cql requires a subcommand: translate or evaluate", file=sys.stderr)
    return 2
