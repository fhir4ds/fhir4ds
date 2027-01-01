"""The input boundary shared by the CLI commands (ARCH-003).

Every path, JSON argument and dataset a command is given is read here, before the
command evaluates anything. A problem is an :class:`InvalidInputError` whose message
names the argument and the file, so the command's one ``except`` answers with a
typed line and exit 2; ``fhir4ds/cli/exit_codes.py`` decides the code.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from fhir4ds.cli.exit_codes import InvalidInputError, RefusedWriteError, is_invalid_input
from fhir4ds.cli.workload import validate_output_paths
from fhir4ds.operations.envelopes import DatasetSpec, LibraryText, dataset_spec_from_dict

#: Line-delimited files: one resource per line (``FHIRDataLoader.load_ndjson``).
LINE_DELIMITED_SUFFIXES = frozenset({".ndjson", ".jsonl"})
#: A JSON document: a FHIR Bundle or one resource.
DOCUMENT_SUFFIXES = frozenset({".json"})
_DATASET_SUFFIXES = LINE_DELIMITED_SUFFIXES | DOCUMENT_SUFFIXES
_NOT_A_RESOURCE = "--data file {path}: not a FHIR resource or Bundle (no resourceType)"


def _as_resource(document: Any, path: Path) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise InvalidInputError(_NOT_A_RESOURCE.format(path=path))
    return document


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


_HEAD_BYTES = 64 * 1024
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"', re.DOTALL)


class _HeadExhausted(Exception):
    """The first ``_HEAD_BYTES`` do not hold the top-level keys needed; the
    caller falls back to reading the whole document."""


def _skip_space(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _skip_value(text: str, pos: int) -> int:
    """Position after the JSON value that starts at ``pos`` (a tokenizer: it
    counts brackets outside strings and does not read the values)."""
    depth = 0
    while pos < len(text):
        char = text[pos]
        if char == '"':
            match = _JSON_STRING.match(text, pos)
            if match is None:
                raise _HeadExhausted
            pos = match.end()
            if depth == 0:
                return pos
        elif char in "{[":
            depth += 1
            pos += 1
        elif char in "}]":
            if depth == 0:
                return pos
            depth -= 1
            pos += 1
            if depth == 0:
                return pos
        else:
            end = pos
            while end < len(text) and text[end] not in ",}] \t\r\n":
                end += 1
            if end == pos:  # a separator inside a nested value
                pos += 1
                continue
            if end >= len(text):
                raise _HeadExhausted
            if depth == 0:
                return end
            pos = end
    raise _HeadExhausted


def _document_head(path: Path) -> tuple[str | None, bool]:
    """``(resourceType, has entry)`` of the top-level JSON object, read from the
    first ``_HEAD_BYTES`` only (a Bundle is never parsed to be classified).
    Raises ``_HeadExhausted`` when the head does not answer."""
    with path.open("rb") as fh:
        head = fh.read(_HEAD_BYTES).decode("utf-8-sig", errors="replace")
    pos = _skip_space(head, 0)
    if pos >= len(head) or head[pos] != "{":
        raise _HeadExhausted
    pos += 1
    resource_type: str | None = None
    has_entry = False
    seen_key = False
    while True:
        pos = _skip_space(head, pos)
        if pos >= len(head):
            raise _HeadExhausted
        if head[pos] == "}":
            return resource_type, has_entry
        if seen_key:
            if head[pos] != ",":
                raise ValueError("expected , or }")
            pos = _skip_space(head, pos + 1)
        seen_key = True
        match = _JSON_STRING.match(head, pos)
        if match is None:
            raise _HeadExhausted
        key = json.loads(match.group(0))
        pos = _skip_space(head, match.end())
        if pos >= len(head):
            raise _HeadExhausted
        if head[pos] != ":":
            raise ValueError("expected :")
        pos = _skip_space(head, pos + 1)
        if pos >= len(head):
            raise _HeadExhausted
        if key == "resourceType":
            if head[pos] != '"':
                raise _HeadExhausted
            string = _JSON_STRING.match(head, pos)
            if string is None:
                raise _HeadExhausted
            resource_type = json.loads(string.group(0))
            pos = string.end()
        elif key == "entry":
            if head[pos] != "[":
                raise _HeadExhausted
            has_entry = True
            pos = _skip_value(head, pos)
        else:
            pos = _skip_value(head, pos)


def _document_kind(path: Path) -> Literal["bundle", "resource"]:
    """Classify a ``.json`` document as a FHIR Bundle or one resource. A
    Bundle is never parsed to be classified: the head decides."""
    try:
        resource_type, has_entry = _document_head(path)
    except (_HeadExhausted, ValueError):
        # The head does not hold the top-level keys (or is not JSON): the
        # whole document decides, with the real parse error when it is not JSON.
        document = _as_resource(read_json(path, "--data file"), path)
        resource_type = document.get("resourceType")
        has_entry = "entry" in document
    if resource_type == "Bundle" or has_entry:
        return "bundle"
    if isinstance(resource_type, str):
        return "resource"
    raise InvalidInputError(_NOT_A_RESOURCE.format(path=path))


def dataset_spec(data: Sequence[str] | None, valuesets: Sequence[str] | None) -> DatasetSpec | None:
    """The ``DatasetSpec`` of ``--data`` / ``--valueset``.

    A ``--data`` entry is a file or a directory. A directory contributes its
    line-delimited files (``*.ndjson`` / ``*.jsonl``); its ``*.json`` files are
    read only when it holds no line-delimited file (a Bundle or one resource
    each). A ``DatasetSpec`` carries one kind, so what the entries contribute
    must agree: every line-delimited file and Bundle, or single resources only
    (``DatasetSpec.resources``).
    """
    if not data and not valuesets:
        return None
    lines: list[str] = []
    bundles: list[str] = []
    resources: list[dict[str, Any]] = []
    for entry in data or []:
        p = Path(entry)
        if p.is_dir():
            members = sorted(
                f for f in p.iterdir() if f.is_file() and f.suffix.lower() in _DATASET_SUFFIXES
            )
            if not members:
                raise InvalidInputError(
                    f"--data {p}: no resource files found (looked for *.ndjson, *.jsonl, *.json)"
                )
            delimited = [f for f in members if f.suffix.lower() in LINE_DELIMITED_SUFFIXES]
            files = delimited if delimited else members
        else:
            if not p.exists():
                raise InvalidInputError(f"--data {p}: not found")
            files = [p]
        for f in files:
            if f.suffix.lower() in LINE_DELIMITED_SUFFIXES:
                lines.append(str(f))
            elif _document_kind(f) == "bundle":
                bundles.append(str(f))
            else:
                resources.append(_as_resource(read_json(f, "--data file"), f))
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
    """An ``OSError`` from writing an output, with the option named when the
    path the user gave is what is wrong (a directory, a non-UTF-8 name); a
    refused write is returned as raised (a failure of the run). The path is
    an OUTPUT: a ``PermissionError`` here is always a refused write, whether
    or not a file of that name already exists."""
    if isinstance(exc, PermissionError):
        raise RefusedWriteError(f"{option} {path}: {exc.strerror or exc}") from exc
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
