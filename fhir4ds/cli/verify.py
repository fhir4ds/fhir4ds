"""`fhir4ds verify` command-line implementation (adapter).

argv -> dataclasses -> fhir4ds.operations -> envelope -> stdout JSON.
Exit codes: 0 all cases pass; 1 failing cases or run validation errors;
2 invalid CLI input (``fhir4ds/cli/inputs.py`` reads every input and names the
argument and file that is wrong; ``fhir4ds/cli/exit_codes.py`` decides the code).
stdout is the contract under --format json.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from fhir4ds.cli.exit_codes import InvalidInputError, exit_code_for_envelope, report
from fhir4ds.cli.inputs import (
    dataset_spec,
    include_libraries,
    json_arg,
    library,
    output_problem,
    read_json,
    refuse_aliasing,
)
from fhir4ds.operations import (
    DatasetSpec,
    LibraryText,
    TestsInput,
    evaluate_library,
    run_tests,
    tests_input_from_dict,
)
from fhir4ds.operations.errors import diagnostic_from_exception


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--library", required=True, help="Path to the main .cql library")
    parser.add_argument(
        "--include-dir", action="append", default=None,
        help="Directory containing included libraries (repeatable; a path that "
        "is not a directory is refused)",
    )
    parser.add_argument(
        "--data", action="append", default=None,
        help="Dataset (repeatable): NDJSON files, Bundle .json files, single-resource "
        ".json files, or a directory of them; one kind per command",
    )
    parser.add_argument(
        "--valueset", action="append", default=None,
        help="ValueSet JSON file (repeatable)",
    )
    parser.add_argument("--tests", default=None, help="Path to declarative cases JSON")
    parser.add_argument("--parameters", default=None, help="JSON object of parameter values")
    parser.add_argument(
        "--output-columns", default=None,
        help='JSON object {"COLUMN": "CQL define name"}',
    )
    parser.add_argument("--emit-sql", action="store_true", help="Include generated SQL in output")
    parser.add_argument(
        "--evidence", default=None,
        help="Write the evaluation's per-patient evidence JSON artifact to "
        "this path for later --baseline comparison (refused when it is also an "
        "input, or the --baseline)",
    )
    parser.add_argument(
        "--baseline", default=None,
        help="Path to a prior evidence JSON artifact; when set, the command "
        "emits a compare_evidence delta envelope instead of a plain result",
    )
    parser.add_argument("--format", choices=["json", "text"], default="json")


def _inputs(args: argparse.Namespace) -> list[Path]:
    """Every file ``verify`` reads: the library, its includes, the dataset, the value
    sets, the cases and the baseline (for the output-aliasing check)."""
    paths = [Path(args.library)]
    for directory in args.include_dir or []:
        paths.extend(sorted(Path(directory).glob("*.cql")))
    for entry in (args.data or []) + (args.valueset or []):
        path = Path(entry)
        if path.is_dir():
            paths.extend(sorted(f for f in path.iterdir() if f.is_file()))
        else:
            paths.append(path)
    for value in (args.tests, args.baseline):
        if value:
            paths.append(Path(value))
    return paths


def _cases(path_str: str) -> TestsInput:
    """The declarative cases of ``--tests``: a JSON file shaped for ``tests_input_from_dict``."""
    path = Path(path_str)
    try:
        return tests_input_from_dict(read_json(path, "--tests"))
    except OSError as exc:
        raise InvalidInputError(f"--tests {path}: {exc.strerror}") from exc
    except (TypeError, ValueError, KeyError) as exc:
        raise InvalidInputError(f"--tests {path}: not a test-case file: {exc}") from exc


def run(args: argparse.Namespace) -> int:
    try:
        main = library(args.library)
        libraries = [main, *include_libraries(args.include_dir)]
        dataset = dataset_spec(args.data, args.valueset)
        parameters = json_arg(args.parameters, "parameters")
        output_columns = json_arg(args.output_columns, "output-columns")
        cases: TestsInput | None = _cases(args.tests) if args.tests else None
        if args.evidence:
            # QA-D20-008: an evidence output that is an input, or the baseline it is
            # compared with, would overwrite what the command reads.
            refuse_aliasing([("--evidence", Path(args.evidence))], _inputs(args))
    except (ValueError, OSError) as exc:
        return report("fhir4ds verify", exc)

    from fhir4ds import create_connection

    conn = create_connection()

    try:
        if cases is not None:
            envelope = run_tests(
                libraries, main, dataset, cases, conn,
                parameters=parameters, output_columns=output_columns,
            )
        else:
            envelope = evaluate_library(
                libraries, main, dataset, conn,
                parameters=parameters, output_columns=output_columns,
                emit_sql=args.emit_sql,
            )
    except Exception as exc:  # adapter boundary: never a traceback
        diag = diagnostic_from_exception(exc, context="verify")
        print(
            json.dumps(
                {"schema": 1, "ok": False, "passed": None,
                 "diagnostics": [diag.to_dict()]},
                indent=2,
            )
        )
        return exit_code_for_envelope([diag])

    payload = envelope.to_dict()
    payload["library"] = str(args.library)
    if "summary" not in payload and "rows" in payload:
        # Derive a population summary from evaluation rows (parity with run_tests).
        payload["summary"] = {
            col: sum(1 for row in payload["rows"] if row.get(col) is True)
            for col in payload.get("columns", [])
            if col != "patient_id"
        }
    if args.evidence:
        evidence_artifact = _evidence_artifact(libraries, main, dataset, conn, args)
        if isinstance(evidence_artifact, int):
            return evidence_artifact
        try:
            Path(args.evidence).write_text(
                json.dumps(evidence_artifact, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            return report("fhir4ds verify", output_problem("--evidence", Path(args.evidence), exc))
    if args.baseline:
        try:
            baseline_payload = _load_evidence_file(args.baseline)
        except InvalidInputError as exc:
            return report("fhir4ds verify", exc)
        current_payload = _evidence_artifact(libraries, main, dataset, conn, args)
        if isinstance(current_payload, int):
            return current_payload
        from fhir4ds.operations import compare_evidence

        delta = compare_evidence(baseline_payload, current_payload)
        delta_payload = delta.to_dict()
        delta_payload["library"] = str(args.library)
        if args.format == "json":
            print(json.dumps(delta_payload, indent=2))
        else:
            for entry in delta_payload["patients"]:
                print(
                    f"  {entry['patient_id']}: {entry['column']} "
                    f"{entry['classification']} ({entry['from']} -> {entry['to']})"
                )
        return 0 if delta.ok else 1
    if args.format == "json":
        print(json.dumps(payload, indent=2))
    else:
        _print_text(payload)
    if not envelope.ok:
        return exit_code_for_envelope(envelope.diagnostics)
    if envelope.passed is False:
        return 1
    return 0


def _evidence_artifact(
    libraries: list[LibraryText],
    main: LibraryText,
    dataset: DatasetSpec,
    conn: Any,
    args: argparse.Namespace,
) -> dict[str, Any] | int:
    """Multi-patient evidence artifact from the current evaluation.

    Runs explain per patient (audit_mode='full' equivalent via the
    operations capability). Returns the payload dict or a process exit
    code on failure.
    """
    from fhir4ds.operations import evaluate_library

    output_columns = json_arg(args.output_columns, "output-columns")
    ev = evaluate_library(
        libraries, main, dataset, conn, output_columns=output_columns
    )
    if not ev.ok:
        print(
            json.dumps(ev.to_dict(), indent=2),
        )
        return 1
    patients_map: dict[str, dict[str, Any]] = {}
    for row in ev.rows:
        pid = row.get("patient_id")
        if not isinstance(pid, str):
            continue
        populations = {
            col: bool(val) if val is not None else None
            for col, val in row.items()
            if col != "patient_id" and isinstance(val, (bool, type(None)))
        }
        patients_map[pid] = {"populations": populations}
    # S22f-promotion downstream: per-patient audit leaves ride along so
    # the artifact is a full evidence snapshot (compare_evidence keys on
    # populations; leaves are additive and ignored by the delta).
    from fhir4ds.operations import explain_patient

    for pid in list(patients_map):
        try:
            exp = explain_patient(libraries, main, dataset, pid, conn)
        except Exception:  # evidence drill-in failures never break verify
            continue
        if exp.ok:
            patients_map[pid]["evidence"] = {
                d["column"]: d.get("evidence", []) for d in exp.definitions
            }
    return {"schema": 1, "ok": True, "patients": patients_map}


def _load_evidence_file(path_str: str) -> dict[str, Any]:
    """The prior evidence artifact named by ``--baseline`` (a JSON object)."""
    path = Path(path_str)
    if not path.exists():
        raise InvalidInputError(f"--baseline {path}: not found")
    payload = read_json(path, "--baseline")
    if not isinstance(payload, dict):
        raise InvalidInputError(f"--baseline {path}: must be a JSON object")
    return payload


def _print_text(payload: dict[str, Any]) -> None:
    status = "PASS" if payload.get("passed") else ("OK" if payload.get("ok") else "FAIL")
    print(f"[{status}] library: {payload.get('library', '')}")
    for col, count in (payload.get("summary") or {}).items():
        print(f"  {col}: {count}")
    tests = payload.get("tests")
    if tests:
        print(f"  tests: {tests.get('passed')}/{tests.get('total')} passed")
        for failure in tests.get("failures", []):
            reason = failure.get("reason") or "assertion mismatch"
            print(
                f"    FAIL {failure.get('patient')} {failure.get('target')}: "
                f"expected {failure.get('expected')}, got {failure.get('actual')} ({reason})"
            )
    for diag in payload.get("diagnostics", []):
        print(f"  diagnostic [{diag.get('code')}]: {diag.get('message')}")
