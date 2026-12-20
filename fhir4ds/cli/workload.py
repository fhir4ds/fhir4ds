"""``fhir4ds workload`` — what a CQL workload requires, and whether the data is there.

    fhir4ds workload extract LIBRARY.cql --id ID [--version V] [--canonical URL]
                               [--kind measure|library] [--population LABEL=DEF ...]
                               [--include-dir DIR ...] --output CONTRACT.json
                               [--listing requirements.md [--listing-format markdown|html]]
    fhir4ds workload assess --contract CONTRACT.json [--db FILE] [--source-table NAME]
                               [--valuesets FILE_OR_DIR ...] [--baseline BASELINE.json]
                               --output ASSESSMENT.json
    fhir4ds workload baseline LIBRARY.cql --db FILE --population LABEL=DEFINITION ...
                               [--measure FILE ...] [--include-dir DIR ...] [--parameter "NAME=START..END" ...]
                               [--valuesets FILE_OR_DIR ...] [--allow-unloaded-valuesets] --output BASELINE.json
    fhir4ds workload replay LIBRARY.cql --db FILE --population LABEL=DEFINITION ...
                               --findings FINDINGS.json --edits EDITS.json --workload-id ID
                               --output IMPACTS.json
                               [--measure FILE ...] [--include-dir DIR ...] [--parameter ...] [--valuesets ...]
                               [--allow-unloaded-valuesets] [--baseline-out BASELINE.json]

``baseline`` evaluates the workload on the snapshot (opened read-only) and
records per-patient population flags; ``replay`` runs that baseline and then
applies each proposed edit (``EDITS.json``: a list of ``{finding_id, ops}``,
vocabulary in ``fhir4ds.workload.replay``) to an in-memory copy, writing
``IMPACTS.json`` = ``{finding_id: {state, before, after[, error]}}`` for the
reporting ``--measure-impacts``. ``assess --baseline`` carries a baseline into
the assessment so the report can say whether a patient is in each population.
``baseline`` and ``replay`` raise (exit 2) when the CQL references a value set
neither in the snapshot nor in ``--valuesets``: its membership is unknown and
the baseline would not be ground truth. ``--allow-unloaded-valuesets`` accepts
that. ``replay`` also exits 2 when no finding names ``--workload-id``.

``extract`` is pure: it reads the CQL text and its includes and writes the
contract (``fhir4ds.workload``); ``--listing`` additionally renders it for a
measure author (plan §5.5 "The listing"; generated, never hand-edited). ``assess`` answers the contract on a snapshot
table (``id, resourceType, resource, patient_id|patient_ref``) with one grouped
DuckDB query per resource type; the output carries the contract and one
assessment row per requirement, sorted. The reporting CLI takes it as
``--workload ASSESSMENT.json``.

No command writes a file that is also one of its inputs (``--db``, the library,
the contract, the findings, the edits, ``--measure``, ``--valuesets``): the check
runs before anything is evaluated, so the snapshot is never replaced by its own
output. Two outputs naming one file are refused the same way. JSON is published
atomically (a temporary file in the target directory, then ``os.replace``).

Exit codes: ``0`` success · ``1`` the assessment ran with unavailable inputs
(the file is still written; the reason is on every unavailable row), or the
replay left a finding ``undetermined`` (the reason is on the finding) · ``2``
invalid command-line input or a file that cannot be read.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import typing as _t
from pathlib import Path

__all__ = ["OutputPathError", "configure_parser", "main", "validate_output_paths"]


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
        "--listing-format", choices=("markdown", "html"), default="markdown",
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
    assess.add_argument(
        "--baseline", type=Path, metavar="BASELINE.json",
        help="Per-patient population flags from `fhir4ds workload baseline` (carried into the assessment)",
    )
    assess.add_argument("--output", required=True, type=Path, help="Assessment JSON to write")

    def measure_command(name: str, help_text: str) -> argparse.ArgumentParser:
        command = sub.add_parser(name, help=help_text)
        command.add_argument("cql", type=Path, help="The measure's main library")
        command.add_argument("--db", required=True, type=Path, help="Snapshot database file (opened read-only)")
        command.add_argument("--source-table", default="resources", help="Snapshot table name")
        command.add_argument(
            "--population", action="append", default=[], metavar="LABEL=DEFINITION",
            help="A population label and the Boolean definition that counts it (repeatable; "
                 "a label given twice keeps both definitions)",
        )
        command.add_argument(
            "--include-dir", action="append", default=[], type=Path, metavar="DIR",
            help="A directory holding included libraries as `<Name>.cql` (repeatable)",
        )
        command.add_argument(
            "--parameter", action="append", default=[], metavar="NAME=START..END",
            help="An interval parameter such as the measurement period (repeatable)",
        )
        command.add_argument(
            "--valuesets", action="append", default=[], type=Path, metavar="FILE_OR_DIR",
            help="ValueSet resources to load (a JSON file, an NDJSON file or a directory; repeatable)",
        )
        command.add_argument(
            "--measure", action="append", default=[], type=Path, metavar="FILE",
            help="A Measure resource whose populations, stratifiers and supplemental data are taken "
                 "as populations (repeatable); `--population` adds to them",
        )
        command.add_argument(
            "--allow-unloaded-valuesets", action="store_true",
            help="Accept that a referenced value set nobody loaded answers unknown (the baseline is "
                 "then not ground truth); the default exits 2 and names each such value set",
        )
        return command

    baseline = measure_command("baseline", "Record per-patient population flags on the original snapshot")
    baseline.add_argument("--output", required=True, type=Path, help="Baseline JSON to write")
    replay = measure_command("replay", "Apply proposed edits on a scratch copy and compare population flags")
    replay.add_argument("--findings", required=True, type=Path, help="findings.json of the quality report")
    replay.add_argument("--edits", required=True, type=Path, help="Proposed edits: [{finding_id, ops}]")
    replay.add_argument("--output", required=True, type=Path, help="Impacts JSON (the report's --measure-impacts)")
    replay.add_argument("--baseline-out", type=Path, help="Also write the baseline run here")
    replay.add_argument(
        "--workload-id", required=True,
        help="The workload whose `potential` relevance marks a finding as potentially relevant",
    )


class OutputPathError(ValueError):
    """An output path names a protected input file, or another output."""


def _same_file(left: Path, right: Path) -> bool:
    """One file under two spellings: the resolved path, or (both existing) the
    same inode, which also catches hard links the resolved path cannot see."""
    if left.resolve() == right.resolve():
        return True
    if left.exists() and right.exists():
        return os.path.samefile(left, right)
    return False


def validate_output_paths(outputs: _t.Sequence[Path], inputs: _t.Sequence[Path]) -> list[Path]:
    """Refuse every output that is also an input, or another output; return the outputs.

    Call it before any evaluation so a refused command has written nothing."""
    for output in outputs:
        for source in inputs:
            if _same_file(output, source):
                raise OutputPathError(
                    f"--output {output} is also an input ({source}); the snapshot and the other "
                    "inputs are read-only: write to a different path"
                )
    for index, output in enumerate(outputs):
        for other in outputs[:index]:
            if _same_file(output, other):
                raise OutputPathError(f"two outputs name one file: {output} and {other}")
    return list(outputs)


def write_json_atomic(path: Path, text: str) -> None:
    """Publish ``text`` at ``path`` atomically: a previous artifact stays intact
    if the write fails, and no reader sees a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _inputs(args: argparse.Namespace) -> list[Path]:
    """Every file the command reads (``None`` and empty lists contribute nothing)."""
    paths: list[Path] = []
    for name in ("db", "cql", "contract", "findings", "edits", "baseline"):
        value = getattr(args, name, None)
        if value is not None:
            paths.append(value)
    for name in ("measure", "valuesets", "include_dir"):
        paths.extend(getattr(args, name, None) or [])
    return paths


def _outputs(args: argparse.Namespace) -> list[Path]:
    values = [args.output]
    for name in ("baseline_out", "listing"):
        value = getattr(args, name, None)
        if value is not None:
            values.append(value)
    return values


def _check_paths(args: argparse.Namespace) -> None:
    """Refuse an output that aliases an input or another output, before any work."""
    validate_output_paths(_outputs(args), _inputs(args))


def _population(text: str) -> tuple[str, str]:
    label, separator, definition = text.partition("=")
    if not separator or not label.strip() or not definition.strip():
        raise ValueError(f"--population expects LABEL=DEFINITION, got {text!r}")
    return label.strip(), definition.strip()


def _populations(items: list[str], measure_files: list[Path]) -> dict[str, list[str]]:
    """``{label -> [definition names]}`` from every ``--population`` and every
    ``--measure``: a label keeps all the definitions given for it."""
    populations: dict[str, list[str]] = {}
    for label, definition in (_population(item) for item in items):
        populations.setdefault(label, []).append(definition)
    for path in measure_files:
        for label, definition in _measure_populations(path):
            populations.setdefault(label, []).append(definition)
    if not populations:
        raise ValueError("no populations: pass --population LABEL=DEFINITION or --measure FILE")
    return populations


def _measure_populations(path: Path) -> list[tuple[str, str]]:
    """``(label, definition)`` for every population, stratifier and supplemental
    data entry of a Measure resource. The label is the code's text, then its
    display, then its code; a stratifier's label is prefixed ``stratifier:``."""
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("resourceType") != "Measure":
        raise ValueError(f"{path} is not a Measure resource")
    entries: list[tuple[str, dict]] = []
    for index, group in enumerate(document.get("group", []) or []):
        for population in group.get("population", []) or []:
            entries.append((str(_code_label(population.get("code")) or f"group-{index + 1}"), population))
        for stratifier in group.get("stratifier", []) or []:
            entries.append((f"stratifier:{_code_label(stratifier.get('code')) or stratifier.get('id') or ''}",
                            stratifier))
    for data in document.get("supplementalData", []) or []:
        entries.append((str(_code_label(data.get("code")) or data.get("description") or data.get("id") or ""),
                        data))
    result: list[tuple[str, str]] = []
    for label, entry in entries:
        expression = entry.get("criteria", {}).get("expression")
        if isinstance(expression, str) and expression.strip() and label:
            result.append((label, expression.strip()))
    return result


def _code_label(code: object) -> str | None:
    if not isinstance(code, dict):
        return None
    if isinstance(code.get("text"), str) and code["text"].strip():
        return code["text"].strip()
    for coding in code.get("coding", []) or []:
        for key in ("display", "code"):
            if isinstance(coding.get(key), str) and coding[key].strip():
                return coding[key].strip()
    return None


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


def _parsed_library_loader(include_dirs: list[Path]):
    """The loader shape replay needs (the AMUX-308 M0 note): a parsed ``Library``,
    or ``None`` for a missing include (the translator then raises, never guesses)."""
    from fhir4ds.cql import parse_cql

    cache: dict[str, object] = {}

    def load(alias: str, version: str | None = None):
        for directory in include_dirs:
            path = directory / f"{alias}.cql"
            if path.is_file():
                if alias not in cache:
                    cache[alias] = parse_cql(path.read_text(encoding="utf-8"))
                return cache[alias]
        return None

    return load


def _parameters(items: list[str]) -> dict[str, dict[str, str]]:
    """``NAME=START..END`` -> ``{NAME: {start, end}}`` (an interval parameter)."""
    parameters: dict[str, dict[str, str]] = {}
    for item in items:
        name, separator, interval = item.partition("=")
        start, dots, end = interval.partition("..")
        if not separator or not dots or not name.strip() or not start.strip() or not end.strip():
            raise ValueError(f"--parameter expects NAME=START..END, got {item!r}")
        parameters[name.strip()] = {"start": start.strip(), "end": end.strip()}
    return parameters


def _run_baseline(args: argparse.Namespace) -> int:
    from fhir4ds.workload.replay import run_baseline

    return run_baseline(
        args.db, cql_text=args.cql.read_text(encoding="utf-8"),
        library_loader=_parsed_library_loader(args.include_dir),
        populations=_populations(args.population, args.measure),
        parameters=_parameters(args.parameter) or None, source_table=args.source_table,
        value_set_paths=args.valuesets, allow_unloaded_valuesets=args.allow_unloaded_valuesets,
    )


def _run_measure(args: argparse.Namespace) -> int:
    _check_paths(args)
    from fhir4ds.workload.replay import ReplayFinding, read_edits, run_replay

    if args.workload_command == "baseline":
        run = _run_baseline(args)
        write_json_atomic(args.output, json.dumps(run.to_dict(), sort_keys=True, indent=1) + "\n")
        print(f"{len(run.flags)} patients · populations: {', '.join(run.populations)}")
        return 0
    document = json.loads(args.findings.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("findings"), list):
        raise ValueError(f"{args.findings} is not a findings.json (no 'findings' list)")
    named = 0
    findings = []
    for item in document["findings"]:
        matches = [
            match for match in json.loads(item.get("workloads") or "[]")
            if match.get("workload") == args.workload_id
        ]
        named += bool(matches)
        findings.append(ReplayFinding(
            item["finding_id"], item.get("patient_id"),
            any(match.get("relevance") == "potential" for match in matches),
        ))
    if not named:
        raise ValueError(
            f"no finding in {args.findings} names workload {args.workload_id!r} in its `workloads` column; "
            "pass the workload id the report was given (`--workload` on the reporting command)"
        )
    edits = read_edits(json.loads(args.edits.read_text(encoding="utf-8")))
    result = run_replay(
        args.db, cql_text=args.cql.read_text(encoding="utf-8"),
        library_loader=_parsed_library_loader(args.include_dir),
        populations=_populations(args.population, args.measure), findings=findings, edits=edits,
        parameters=_parameters(args.parameter) or None, source_table=args.source_table,
        value_set_paths=args.valuesets, allow_unloaded_valuesets=args.allow_unloaded_valuesets,
    )
    write_json_atomic(args.output, json.dumps(result.measure_impacts(), sort_keys=True, indent=1) + "\n")
    if args.baseline_out is not None:
        write_json_atomic(
            args.baseline_out, json.dumps(result.baseline.to_dict(), sort_keys=True, indent=1) + "\n")
    states: dict[str, int] = {}
    for impact in result.impacts.values():
        states[impact["state"]] = states.get(impact["state"], 0) + 1
    print(" · ".join(f"{state}: {states[state]}" for state in sorted(states)))
    return 1 if "undetermined" in states else 0


def _run_extract(args: argparse.Namespace) -> int:
    _check_paths(args)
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
    write_json_atomic(args.output, contract.to_json() + "\n")
    if args.listing is not None:
        write_json_atomic(
            args.listing, workload.render_listing(contract, format=args.listing_format))
    for alias in sorted(set(missing)):
        print(f"warning: include {alias} not found in --include-dir; it is a coverage gap", file=sys.stderr)
    return 0


def _run_assess(args: argparse.Namespace) -> int:
    _check_paths(args)
    import duckdb

    import fhir4ds.workload as workload
    from fhir4ds.sources.base import quote_identifier as quote_sql_identifier
    from fhir4ds.sources.base import quote_sql_literal
    from fhir4ds.workload.replay import load_terminology, table_exists

    contract = workload.contract_from_dict(
        json.loads(args.contract.read_text(encoding="utf-8"))
    )
    connection = duckdb.connect(config={"allow_unsigned_extensions": "true"})
    if args.db is None:
        snapshot_valueset_table = None
    else:
        connection.execute(f"ATTACH {quote_sql_literal(str(args.db.resolve(strict=True)))} AS workload_snapshot (READ_ONLY)")
        table = quote_sql_identifier(args.source_table)
        original = f"workload_snapshot.main.{table}"
        if not table_exists(connection, original):
            raise ValueError(
                f"the snapshot {args.db} has no table {args.source_table!r} in its main schema "
                "(--source-table names the table of id, resourceType, resource, patient_id|patient_ref)"
            )
        connection.execute(f"CREATE VIEW {table} AS SELECT * FROM {original}")
        snapshot_valueset_table = f"workload_snapshot.main.{quote_sql_identifier(workload.assess.DEFAULT_VALUESET_TABLE)}"
    with connection:
        # the snapshot's own ValueSet table (by fully qualified identity), then
        # the explicit files on top: the same rule replay uses
        loaded = sorted(load_terminology(
            connection, snapshot_valueset_table=snapshot_valueset_table,
            value_set_paths=args.valuesets, valueset_table=workload.assess.DEFAULT_VALUESET_TABLE,
        ))
        baseline = (
            json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline is not None else None
        )
        assessment = workload.assess_workload(
            contract, connection, source_table=args.source_table,
            loaded_valuesets=loaded, population_flags=baseline,
        )
        write_json_atomic(args.output, assessment.to_json() + "\n")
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
        if args.workload_command == "assess":
            return _run_assess(args)
        return _run_measure(args)
    except (OSError, ValueError, KeyError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"fhir4ds workload: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fhir4ds workload", description=__doc__)
    configure_parser(parser)
    return run(parser.parse_args(argv))
