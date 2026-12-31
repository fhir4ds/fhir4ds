"""The input boundary shared by the CLI commands (ARCH-003).

Every path, JSON argument and dataset a command is given is read here, before the
command evaluates anything. A problem is an :class:`InvalidInputError` whose message
names the argument and the file, so the command's one ``except`` answers with a
typed line and exit 2; ``fhir4ds/cli/exit_codes.py`` decides the code.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fhir4ds.cli.exit_codes import InvalidInputError, is_invalid_input
from fhir4ds.cli.workload import validate_output_paths
from fhir4ds.operations.envelopes import DatasetSpec, LibraryText, dataset_spec_from_dict

#: Line-delimited files: one resource per line (``FHIRDataLoader.load_ndjson``).
LINE_DELIMITED_SUFFIXES = frozenset({".ndjson", ".jsonl"})
#: A JSON document: a FHIR Bundle or one resource.
DOCUMENT_SUFFIXES = frozenset({".json"})
_DATASET_SUFFIXES = LINE_DELIMITED_SUFFIXES | DOCUMENT_SUFFIXES


def read_text(path: Path, argument: str) -> str:
    """UTF-8 text of ``path``; a file that is not UTF-8 names the file."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidInputError(
            f"{argument} {path}: not UTF-8 text ({exc.reason} at byte {exc.start})"
        ) from exc


def read_json(path: Path, argument: str) -> Any:
    """The JSON value of ``path``; a file that is not JSON names the file and the position."""
    text = read_text(path, argument)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidInputError(
            f"{argument} {path}: not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}"
        ) from exc


def json_arg(raw: str | None, label: str) -> dict[str, Any] | None:
    """An inline JSON object argument (``--parameters`` and friends)."""
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InvalidInputError(
            f"--{label} is not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}"
        ) from exc
    if not isinstance(value, dict):
        raise InvalidInputError(f"--{label} must be a JSON object, got {type(value).__name__}")
    return value


def library(path: str) -> LibraryText:
    """The main CQL library: a readable UTF-8 ``.cql`` file."""
    p = Path(path)
    if p.is_dir():
        raise InvalidInputError(f"library {p}: is a directory, not a .cql file")
    if not p.exists():
        raise InvalidInputError(f"library {p}: not found")
    return LibraryText(name=p.stem, text=read_text(p, "library"))


def include_libraries(include_dirs: Sequence[str] | None) -> list[LibraryText]:
    """Every ``*.cql`` under each ``--include-dir``; a directory that is not one is
    refused instead of silently contributing no include."""
    libs: list[LibraryText] = []
    for directory in include_dirs or []:
        d = Path(directory)
        if not d.is_dir():
            raise InvalidInputError(f"--include-dir {d}: not a directory")
        for path in sorted(d.glob("*.cql")):
            libs.append(
                LibraryText(
                    name=path.stem, text=read_text(path, "--include-dir file")
                )
            )
    return libs


def dataset_spec(data: Sequence[str] | None, valuesets: Sequence[str] | None) -> DatasetSpec | None:
    """The ``DatasetSpec`` of ``--data`` / ``--valueset``.

    A ``--data`` entry is a file or a directory of ``*.ndjson`` / ``*.jsonl`` (one
    resource per line) and ``*.json`` (a Bundle or one resource each). A
    ``DatasetSpec`` carries one kind, so the entries must agree: every line-delimited
    file and Bundle, or single resources only (``DatasetSpec.resources``).
    """
    if not data and not valuesets:
        return None
    lines: list[str] = []
    bundles: list[str] = []
    resources: list[dict[str, Any]] = []
    for entry in data or []:
        p = Path(entry)
        if p.is_dir():
            files = sorted(
                f for f in p.iterdir() if f.is_file() and f.suffix.lower() in _DATASET_SUFFIXES
            )
            if not files:
                raise InvalidInputError(
                    f"--data {p}: no resource files found (looked for *.ndjson, *.jsonl, *.json)"
                )
        else:
            if not p.exists():
                raise InvalidInputError(f"--data {p}: not found")
            files = [p]
        for f in files:
            if f.suffix.lower() in LINE_DELIMITED_SUFFIXES:
                lines.append(str(f))
                continue
            document = read_json(f, "--data file")
            if isinstance(document, dict) and document.get("resourceType") == "Bundle":
                bundles.append(str(f))
            elif isinstance(document, dict) and isinstance(
                document.get("resourceType"), str
            ):
                resources.append(document)
            else:
                raise InvalidInputError(
                    f"--data file {f}: not a FHIR resource or Bundle (no resourceType)"
                )
    given = [
        name
        for name, found in (("NDJSON", lines), ("Bundle", bundles), ("resource", resources))
        if found
    ]
    if len(given) > 1:
        raise InvalidInputError(
            "--data cannot mix these kinds: " + ", ".join(given)
            + "; give NDJSON, or Bundles, or single resources"
        )
    for path in valuesets or []:
        vs = Path(path)
        if not vs.exists():
            raise InvalidInputError(f"--valueset {vs}: not found")
        if not isinstance(read_json(vs, "--valueset"), dict):
            raise InvalidInputError(f"--valueset {vs}: must be a JSON object")
    spec: dict[str, Any] = {}
    if lines:
        spec["ndjson_paths"] = lines
    if bundles:
        spec["bundle_paths"] = bundles
    if resources:
        spec["resources"] = resources
    if valuesets:
        spec["valueset_paths"] = list(valuesets)
    try:
        return dataset_spec_from_dict(spec)
    except ValueError as exc:
        raise InvalidInputError(f"--data: {exc}") from exc


def refuse_aliasing(
    outputs: Sequence[tuple[str, Path]], inputs: Sequence[Path]
) -> None:
    """Refuse an output that is also an input, or another output, before anything is
    written (the workload CLI's resolved-path and inode check)."""
    try:
        validate_output_paths(
            [path for _, path in outputs],
            inputs,
            label_for=lambda output: dict((path, label) for label, path in outputs)[output],
        )
    except ValueError as exc:
        raise InvalidInputError(str(exc)) from exc


def output_problem(option: str, path: Path, exc: OSError) -> OSError:
    """An ``OSError`` from writing an output, with the option named when the path
    the user gave is what is wrong (a directory, a non-UTF-8 name); a refused
    write is returned as raised (a failure of the run)."""
    if is_invalid_input(exc):
        return InvalidInputError(f"{option} {path}: {exc.strerror or exc}")
    return exc


__all__ = [
    "DOCUMENT_SUFFIXES",
    "LINE_DELIMITED_SUFFIXES",
    "dataset_spec",
    "include_libraries",
    "json_arg",
    "library",
    "output_problem",
    "read_json",
    "read_text",
    "refuse_aliasing",
]
