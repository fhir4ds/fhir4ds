"""``fhir4ds workload`` — what a CQL workload requires, and whether the data is there.

    fhir4ds workload extract LIBRARY.cql --id ID [--version V] [--canonical URL]
                               [--kind measure|library] [--population LABEL=DEF ...]
                               [--include-dir DIR ...] --output CONTRACT.json
                               [--listing requirements.md [--listing-format markdown|html]]
    fhir4ds workload assess --contract CONTRACT.json --db FILE [--source-table NAME]
                               [--valuesets FILE_OR_DIR ...] [--baseline BASELINE.json]
                               --output ASSESSMENT.json
    fhir4ds workload baseline LIBRARY.cql --db FILE --workload-id ID [--version V] [--canonical URL]
                               [--kind measure|library] --population LABEL=DEFINITION ...
                               [--measure FILE ...] [--include-dir DIR ...] [--parameter "NAME=START..END" ...]
                               [--valuesets FILE_OR_DIR ...] [--allow-unloaded-valuesets] --output BASELINE.json
    fhir4ds workload replay LIBRARY.cql --db FILE --workload-id ID [--version V] [--canonical URL]
                               [--kind measure|library] --population LABEL=DEFINITION ...
                               [--findings FINDINGS.json --edits EDITS.json] [--candidates CANDIDATES.json]
                               --output IMPACTS.json
                               [--measure FILE ...] [--include-dir DIR ...] [--parameter ...] [--valuesets ...]
                               [--allow-unloaded-valuesets] [--baseline-out BASELINE.json]
    fhir4ds workload candidates --contract CONTRACT.json --db FILE --output CANDIDATES.json
                               [--source-table NAME] [--valuesets FILE_OR_DIR ...] [--baseline BASELINE.json]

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

Every artifact is bound to what it was computed from (PR119-R08). A baseline
carries an identity envelope: the workload id and version (``--workload-id``,
``--version``: the library's own version by default), the hash of the contract
extracted from the same CQL, includes and populations, the sha256 of the
snapshot FILE and the loaded value-set URLs. ``assess --baseline`` refuses a
baseline whose workload, contract hash, snapshot or terminology differs from
its own (exit 2, the field named), and records its own envelope; the report
refuses an assessment without one and two assessments of one workload that
name two contracts. ``replay`` refuses a findings file whose items for the
workload name another version or a requirement the contract does not have.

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

``candidates`` (FHIR4-191) writes ``CANDIDATES.json`` (schema 1): ``observed`` — the
records where a requirement's element path is absent — and ``candidates`` — one
proposed value per record, derived only from the requirement's expected value
and validated against the field's FHIR type, with the ``add_field`` (or
``set_field`` for a JSON-null key) op a replay applies. It never contains a
confirmation. ``replay --candidates`` replays each candidate on its own and
writes ``IMPACTS.json`` schema 2: the four legacy keys unchanged in every item,
``confirmed`` only for a candidate whose flags moved as it predicted, and
three ``counts`` objects that are never summed. At least one of ``--edits``,
``--candidates`` is required; ``--findings`` is required with ``--edits``; a
candidates file whose envelope names another contract, snapshot or terminology
is refused (exit 2, the field named). A candidates file built without
``--baseline`` carries no predicted label for any candidate, so none of them can
be ``confirmed`` (a flag that moves is ``flags_changed_not_as_predicted``);
``replay`` prints a warning naming how many, rebuild the file with
``candidates --baseline`` to confirm as predicted.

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

from fhir4ds.cql.errors import CQLError
from fhir4ds.cli.exit_codes import InvalidInputError, report

__all__ = ["OutputPathError", "configure_parser", "main", "validate_output_paths"]


def _read_contract(path: Path):
    """The contract file as a :class:`WorkloadContract`; every problem names the file."""
    import json as _json

    import fhir4ds.workload as workload

    try:
        document = _json.loads(path.read_text(encoding="utf-8"))
    except _json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not JSON: {exc.msg}") from exc
    try:
        return workload.contract_from_dict(document)
    except KeyError as exc:
        # ``contract_from_dict`` names a missing field with a KeyError.
        raise ValueError(f"{path}: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def configure_parser(parser: argparse.ArgumentParser) -> None:
    # ``fhir4ds workload --help`` (through cli/main.py) shows what ``python -m
    # fhir4ds.workload --help`` shows: the command family's own description.
    parser.description = __doc__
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
        help="A directory holding included libraries as `<Name>-<version>.cql`, `<version>/<Name>.cql` "
             "or `<Name>.cql` (repeatable; the version the include declares is searched first)",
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
    assess.add_argument("--db", required=True, type=Path,
                        help="Snapshot database file (opened read-only): the assessment is bound to its sha256")
    assess.add_argument("--source-table", default="resources", help="Snapshot table name")
    assess.add_argument(
        "--valuesets", action="append", default=[], type=Path, metavar="FILE_OR_DIR",
        help="ValueSet resources to expand (a JSON file, an NDJSON file or a directory; repeatable)",
    )
    assess.add_argument(
        "--baseline", type=Path, metavar="BASELINE.json",
        help="Per-patient population flags from `fhir4ds workload baseline` (carried into the "
        "assessment when its workload, contract hash, snapshot and terminology are this command's)",
    )
    assess.add_argument("--output", required=True, type=Path, help="Assessment JSON to write")

    candidates = sub.add_parser(
        "candidates", help="Propose values for missing required fields (observed and candidate, never confirmed)")
    candidates.add_argument("--contract", required=True, type=Path, help="Contract JSON from `extract`")
    candidates.add_argument("--db", required=True, type=Path,
                            help="Snapshot database file (opened read-only): the candidates are bound to its sha256")
    candidates.add_argument("--source-table", default="resources", help="Snapshot table name")
    candidates.add_argument(
        "--valuesets", action="append", default=[], type=Path, metavar="FILE_OR_DIR",
        help="ValueSet resources to expand (a JSON file, an NDJSON file or a directory; repeatable)",
    )
    candidates.add_argument(
        "--baseline", type=Path, metavar="BASELINE.json",
        help="Per-patient population flags from `fhir4ds workload baseline` (gives each candidate the "
             "populations it predicts; carried only when its workload, contract hash, snapshot and "
             "terminology are this command's). WITHOUT it no candidate predicts a label and "
             "`replay --candidates` can never confirm one: rebuild with --baseline to confirm as predicted",
    )
    candidates.add_argument("--output", required=True, type=Path, help="Candidates JSON to write")

    def measure_command(name: str, help_text: str) -> argparse.ArgumentParser:
        command = sub.add_parser(name, help=help_text)
        command.add_argument("cql", type=Path, help="The measure's main library")
        command.add_argument("--db", required=True, type=Path, help="Snapshot database file (opened read-only)")
        command.add_argument(
            "--workload-id", required=True,
            help="Workload id of the contract this command evaluates (the id `extract` and the "
            "reporting `--workload` were given)",
        )
        command.add_argument("--version", help="Workload version (default: the library's version)")
        command.add_argument("--canonical", help="Workload canonical URL")
        command.add_argument("--kind", choices=("measure", "library"), default="library")
        command.add_argument("--source-table", default="resources", help="Snapshot table name")
        command.add_argument(
            "--population", action="append", default=[], metavar="LABEL=DEFINITION",
            help="A population label and the Boolean definition that counts it (repeatable; "
                 "a label given twice keeps both definitions)",
        )
        command.add_argument(
            "--include-dir", action="append", default=[], type=Path, metavar="DIR",
            help="A directory holding included libraries as `<Name>-<version>.cql`, `<version>/<Name>.cql` "
             "or `<Name>.cql` (repeatable; the version the include declares is searched first)",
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
    replay.add_argument("--findings", type=Path, help="findings.json of the quality report")
    replay.add_argument("--edits", type=Path, help="Authored edits: [{finding_id, ops}]")
    replay.add_argument("--candidates", type=Path, metavar="CANDIDATES.json",
                        help="Candidates from `fhir4ds workload candidates`, each replayed under its own id. "
                             "A file built without --baseline predicts no label, so none can be confirmed "
                             "(a warning names how many)")
    replay.add_argument("--output", required=True, type=Path, help="Impacts JSON (the report's --measure-impacts)")
    replay.add_argument("--baseline-out", type=Path, help="Also write the baseline run here")


class OutputPathError(ValueError):
    """An output path names a protected input file, or another output."""


class FindingsIdentityError(ValueError):
    """A findings file does not say, or does not say for this snapshot, what
    input it was computed from (its ``input`` block, PR119-CR-005)."""


def _same_file(left: Path, right: Path) -> bool:
    """One file under two spellings: the resolved path, or (both existing) the
    same inode, which also catches hard links the resolved path cannot see."""
    if left.resolve() == right.resolve():
        return True
    if left.exists() and right.exists():
        return os.path.samefile(left, right)
    return False


def validate_output_paths(
    outputs: _t.Sequence[Path],
    inputs: _t.Sequence[Path],
    label_for: _t.Callable[[Path], str] | None = None,
) -> list[Path]:
    """Refuse every output that is also an input, or another output; return the outputs.

    Call it before any evaluation so a refused command has written nothing.
    ``label_for`` names an output's command-line option in the message
    (``--output`` for every output when omitted)."""
    label = label_for or (lambda output: "--output")
    for output in outputs:
        for source in inputs:
            if _same_file(output, source):
                raise OutputPathError(
                    f"{label(output)} {output} is also an input ({source}); the snapshot and the other "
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
    for name in ("db", "cql", "contract", "findings", "edits", "baseline", "candidates"):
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


def _contract(source: str, args: argparse.Namespace, loader, populations: dict[str, list[str]]):
    """The workload contract of ``source``: what ``baseline`` / ``replay`` are the
    evaluation of and what the findings are checked against. Same options as
    ``extract`` (the version defaults to the library's, as it does there)."""
    import fhir4ds.workload as workload

    version = args.version
    if not version:
        from fhir4ds.cql.parser import parse_cql

        version = parse_cql(source).version
        if not version:
            raise ValueError("the library declares no version; pass --version")
    return workload.extract_workload(
        source, loader, workload_id=args.workload_id, workload_version=version,
        canonical=args.canonical, kind=args.kind, populations=_mapping(populations),
    )


def _mapping(populations: dict[str, list[str]]) -> dict[str, str | list[str]]:
    """``{label -> one definition, or the list when a label has several}``:
    the mapping ``extract_workload`` records (one spelling for extract,
    baseline and replay, so the same inputs give the same contract hash)."""
    return {label: names[0] if len(names) == 1 else names for label, names in populations.items()}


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


class _LibraryLoader:
    """Resolves an include by the version the ``include`` declares:
    ``<dir>/<Name>-<version>.cql``, then ``<dir>/<version>/<Name>.cql``; only
    when neither exists does it read ``<dir>/<Name>.cql`` and remember the
    fallback, so the command can warn that another version's text may have
    been loaded (CR-004). ``missing`` holds the aliases no directory has."""

    def __init__(self, include_dirs: list[Path]):
        self.include_dirs = include_dirs
        self.missing: list[str] = []
        self.fallbacks: list[tuple[str, str, Path]] = []

    def __call__(self, alias: str, version: str | None = None) -> str | None:
        for directory in self.include_dirs:
            unversioned = directory / f"{alias}.cql"
            candidates = [unversioned]
            if version:
                candidates = [directory / f"{alias}-{version}.cql", directory / version / f"{alias}.cql",
                              unversioned]
            for path in candidates:
                if path.is_file():
                    if version and path == unversioned:
                        self.fallbacks.append((alias, version, path))
                    return path.read_text(encoding="utf-8")
        self.missing.append(alias)
        return None

    def warn_fallbacks(self, stream: _t.TextIO) -> None:
        """One line per include loaded from the unversioned file although the
        include declares a version: the alias, the declared version, the file."""
        for alias, version, path in sorted(set(self.fallbacks)):
            print(f"warning: include {alias} version {version} was not found in --include-dir as "
                  f"{alias}-{version}.cql or {version}/{alias}.cql; loaded {path}, which declares "
                  "another version: the engine evaluates it and warns", file=stream)


def _library_loader(include_dirs: list[Path]) -> tuple[_LibraryLoader, list[str]]:
    loader = _LibraryLoader(include_dirs)
    return loader, loader.missing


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


def _run_baseline(args: argparse.Namespace, loader) -> dict[str, _t.Any]:
    """The baseline run of the contract extracted from the command's own inputs,
    as its JSON mapping (identity envelope, populations, flags)."""
    from fhir4ds.workload.replay import run_baseline

    source = args.cql.read_text(encoding="utf-8")
    populations = _populations(args.population, args.measure)
    run = run_baseline(
        args.db, contract=_contract(source, args, loader, populations), cql_text=source,
        library_loader=loader, populations=populations,
        parameters=_parameters(args.parameter) or None, source_table=args.source_table,
        value_set_paths=args.valuesets, allow_unloaded_valuesets=args.allow_unloaded_valuesets,
    )
    return run.to_dict()


def _run_measure(args: argparse.Namespace) -> int:
    _check_paths(args)
    from fhir4ds.workload.replay import ReplayFinding, read_edits, run_replay

    if args.workload_command == "replay":
        if args.edits is None and args.candidates is None:
            raise ValueError(
                "replay needs --edits EDITS.json (with --findings FINDINGS.json), "
                "--candidates CANDIDATES.json, or both"
            )
        if args.edits is not None and args.findings is None:
            raise ValueError("--edits needs --findings: an authored edit is replayed for its finding")
    loader = _library_loader(args.include_dir)[0]
    if args.workload_command == "baseline":
        run = _run_baseline(args, loader)
        loader.warn_fallbacks(sys.stderr)
        write_json_atomic(args.output, json.dumps(run, sort_keys=True, indent=1) + "\n")
        print(f"{len(run['flags'])} patients · populations: {', '.join(run['populations'])}")
        return 0
    source = args.cql.read_text(encoding="utf-8")
    populations = _populations(args.population, args.measure)
    contract = _contract(source, args, loader, populations)
    loader.warn_fallbacks(sys.stderr)
    findings: list[ReplayFinding] = []
    if args.findings is not None:
        document = json.loads(args.findings.read_text(encoding="utf-8"))
        if not isinstance(document, dict) or not isinstance(document.get("findings"), list):
            raise ValueError(f"{args.findings} is not a findings.json (no 'findings' list)")
        _check_findings_input(args, document)
        named = 0
        for item in document["findings"]:
            matches = [
                match for match in json.loads(item.get("workloads") or "[]")
                if match.get("workload") == args.workload_id
            ]
            _check_findings(args, contract, matches)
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
    edits = (
        read_edits(json.loads(args.edits.read_text(encoding="utf-8")))
        if args.edits is not None else {}
    )
    candidates, candidates_identity = (
        _read_candidates(args.candidates) if args.candidates is not None else ((), None)
    )
    result = run_replay(
        args.db, contract=contract, cql_text=source,
        library_loader=loader,
        populations=populations, findings=findings, edits=edits,
        parameters=_parameters(args.parameter) or None, source_table=args.source_table,
        value_set_paths=args.valuesets, allow_unloaded_valuesets=args.allow_unloaded_valuesets,
        candidates=candidates, candidates_identity=candidates_identity,
    )
    unpredicted = sum(1 for candidate in candidates if not tuple(candidate.predicted))
    if unpredicted:
        print(
            f"warning: {unpredicted} of {len(candidates)} candidates carry no predicted label: the "
            "candidates file was built without --baseline (or the patient's flags are not False), so "
            "none of them can be confirmed as predicted; rebuild it with `fhir4ds workload candidates "
            "--baseline BASELINE.json`", file=sys.stderr,
        )
    # IMPACTS.json is the version-2 file (the per-item legacy keys are unchanged)
    write_json_atomic(args.output, json.dumps(result.to_dict(), sort_keys=True, indent=1) + "\n")
    if args.baseline_out is not None:
        write_json_atomic(
            args.baseline_out, json.dumps(result.baseline.to_dict(), sort_keys=True, indent=1) + "\n")
    document = result.to_dict()
    observed = document["counts"]["observed"]["findings_or_candidates"]
    candidate = document["counts"]["candidate"]
    confirmed = document["counts"]["confirmed"]
    print(f"observed: {observed} · candidate: proposed {candidate['proposed']}, not_proposed "
          f"{candidate['not_proposed']} · confirmed: {confirmed['as_predicted']}, no_change "
          f"{confirmed['no_change']}, undetermined {confirmed['undetermined']}")
    return 1 if any(item["state"] == "undetermined" for item in result.impacts.values()) else 0


def _read_candidates(path: Path) -> tuple[list, object]:
    """``(candidates, identity)`` of a CANDIDATES.json, as ``run_replay`` takes them."""
    import fhir4ds.workload as workload
    document = json.loads(path.read_text(encoding="utf-8"))
    # read with the file named in every error; a ``confirmed`` key is refused here
    read = workload.candidates_from_dict(document, artifact=str(path))
    return list(read.candidates), read.identity


def _check_findings_input(args: argparse.Namespace, document: dict[str, _t.Any]) -> None:
    """The findings file must be ABOUT this replay's snapshot (PR119-CR-005).

    ``findings.json`` records, under ``input``, what the report was computed
    from: the ``SourceContext`` and the ONE snapshot its workload assessments
    name (``identity.snapshot`` of the assessment, as ``fhir4ds workload
    assess`` wrote it). The replay reads the snapshot file ``--db`` names, so
    a findings file of another snapshot, or one that records no input (written
    before the field existed), is refused by name: never replayed against this
    one on the strength of a matching workload version and requirement ids.
    """
    from fhir4ds.workload.identity import file_snapshot_identity

    def bad(why: str) -> FindingsIdentityError:
        return FindingsIdentityError(
            f"{args.findings} {why}: a replay reads the snapshot --db names, and a findings file of "
            "another input cannot say what its findings mean on it; re-run the reporting command on "
            "this snapshot (or replay against the snapshot the report read)"
        )

    source = document.get("input")
    if not isinstance(source, dict):
        raise bad("records no input identity (field 'input' is missing)")
    recorded = source.get("snapshot")
    if not isinstance(recorded, dict) or not any(isinstance(recorded.get(k), str) and recorded[k]
                                                 for k in ("sha256", "name")):
        raise bad("'input' names no snapshot ('input.snapshot' is missing or blank)")
    actual = file_snapshot_identity(args.db)
    # the recorded identity carries the envelope's fields (``name: null`` for a
    # file): one snapshot is the same kind and the same sha256 or name
    key = "sha256" if recorded.get("kind") == "file" else "name"
    if (recorded.get("kind"), recorded.get(key)) != (actual["kind"], actual[key]):
        raise FindingsIdentityError(
            f"{args.findings} was computed on another snapshot: its 'input' names "
            f"{recorded!r} and --db {args.db} is {actual!r}; replay against the snapshot the report "
            "read, or re-run the reporting command on this one"
        )


def _check_findings(args: argparse.Namespace, contract, matches: list[dict[str, _t.Any]]) -> None:
    """The findings' items for this workload must be about THIS workload: its
    version, and requirements its contract has (a requirement id is a content
    address of the workload id, version and what is required). A findings file
    of another version or another contract is refused, never replayed against
    this one (PR119-R08)."""
    for match in matches:
        if match.get("version") != contract.workload.version:
            raise ValueError(
                f"{args.findings} names workload {args.workload_id!r} version {match.get('version')!r}; "
                f"this replay evaluates version {contract.workload.version!r} (the library's version, "
                "or --version): replay the workload the report assessed"
            )
        known = {requirement.id for requirement in contract.requirements}
        unknown = sorted({str(m.get("requirement_id")) for m in matches} - known)
        if unknown:
            raise ValueError(
                f"{args.findings} names requirements {unknown} of workload {args.workload_id!r} that "
                "this workload's contract does not have: the report assessed another contract (other "
                "CQL, includes or populations); replay the workload the report assessed"
            )


def _run_candidates(args: argparse.Namespace) -> int:
    """OBSERVED absences and CANDIDATE values on an UNREGISTERED connection (the
    record query reads ``trim``; on a registered connection that is the CQL
    ``Trim`` macro, AMUX-353). The same bindings as ``assess``."""
    import duckdb

    import fhir4ds.workload as workload
    from fhir4ds.sources.base import quote_identifier as quote_sql_identifier
    from fhir4ds.sources.base import quote_sql_literal
    from fhir4ds.workload.identity import file_snapshot_identity
    from fhir4ds.workload.replay import load_terminology, table_exists

    _check_paths(args)
    contract = _read_contract(Path(args.contract))
    snapshot_identity = file_snapshot_identity(args.db)
    with duckdb.connect(config={"allow_unsigned_extensions": "true"}) as connection:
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
        loaded = sorted(load_terminology(
            connection, snapshot_valueset_table=snapshot_valueset_table,
            value_set_paths=args.valuesets, valueset_table=workload.assess.DEFAULT_VALUESET_TABLE,
        ))
        baseline = (
            json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline is not None else None
        )
        result = workload.build_candidates(
            contract, connection, source_table=args.source_table, loaded_valuesets=loaded,
            baseline=baseline, snapshot_identity=snapshot_identity,
        )
    write_json_atomic(args.output, result.to_json())
    counts = result.counts()
    print(f"{counts['observed']['absent_fields']} absent fields on {counts['observed']['patients']} patients · "
          f"candidates: proposed {counts['candidate']['proposed']}, not_proposed "
          f"{counts['candidate']['not_proposed']}")
    return 0


def _run_extract(args: argparse.Namespace) -> int:
    _check_paths(args)
    import fhir4ds.workload as workload
    from fhir4ds.cql.parser import parse_cql

    source = args.cql.read_text(encoding="utf-8")
    loader, missing = _library_loader(args.include_dir)
    contract = workload.extract_workload(
        source, loader, workload_id=args.id, workload_version=args.version or parse_cql(source).version,
        canonical=args.canonical, kind=args.kind,
        populations=_mapping(_populations(args.population, [])) if args.population else None,
    )
    if not contract.workload.version:
        raise ValueError("the library declares no version; pass --version")
    write_json_atomic(args.output, contract.to_json() + "\n")
    if args.listing is not None:
        write_json_atomic(
            args.listing, workload.render_listing(contract, format=args.listing_format))
    loader.warn_fallbacks(sys.stderr)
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

    contract = _read_contract(Path(args.contract))
    from fhir4ds.workload.identity import file_snapshot_identity

    connection = duckdb.connect(config={"allow_unsigned_extensions": "true"})
    snapshot_identity = file_snapshot_identity(args.db)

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
            loaded_valuesets=loaded, population_flags=baseline, snapshot_identity=snapshot_identity,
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
        if args.workload_command == "candidates":
            return _run_candidates(args)
        return _run_measure(args)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError, CQLError) as exc:
        # QA-D08-001: a CQL parse error is input (exit 2), never a traceback. The
        # workload package's RuntimeErrors (``ReplayError``, ``ConservationError``)
        # are typed refusals of what the command was given, so they are input too.
        if isinstance(exc, RuntimeError) and not isinstance(exc, ValueError):
            raise InvalidInputError(str(exc)) from exc
        return report("fhir4ds workload", exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fhir4ds workload", description=__doc__)
    configure_parser(parser)
    return run(parser.parse_args(argv))
