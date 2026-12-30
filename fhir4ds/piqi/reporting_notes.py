"""Opt-in experiment for source-linked mammography evidence in R4 reports."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..cql.loader.notes_text_extractor import extract_note_texts

_COMPLETED = re.compile(
    r"\s*(?P<excerpt>(?:screening )?mammogra(?:m|phy) (?:was )?"
    r"(?:performed|completed) on (?P<date>\d{4}-\d{2}-\d{2})\.?)\s*",
    re.IGNORECASE,
)
_OBSERVATION_REF = re.compile(r"Observation/[A-Za-z0-9.-]{1,64}")


@dataclass(frozen=True)
class NoteCandidate:
    source: str
    path: str
    span_start: int
    span_end: int
    excerpt: str
    missing_result: str


def mammography_note_candidates(
    reports: Iterable[dict],
    present_observation_refs: set[str],
) -> Iterator[NoteCandidate]:
    """Find explicit completed-study statements with a missing linked result.

    The caller supplies the observation references in the same export. A
    qualifying statement supports a registry investigation into the missing
    reference. Its offsets are relative to the extracted plain-text field.
    """
    for report in reports:
        if (
            report.get("resourceType") != "DiagnosticReport"
            or not report.get("id")
            or report.get("status") not in {"final", "amended", "corrected"}
        ):
            continue
        missing = sorted(
            {
                ref
                for result in report.get("result", [])
                if isinstance(result, dict)
                and isinstance(ref := result.get("reference"), str)
                and _OBSERVATION_REF.fullmatch(ref)
                and ref not in present_observation_refs
            }
        )
        if not missing:
            continue
        for note in extract_note_texts(report, {"DiagnosticReport": ["conclusion"]}):
            match = _COMPLETED.fullmatch(note.text)
            if match is None:
                continue
            try:
                date.fromisoformat(match.group("date"))
            except ValueError:
                continue
            start, end = match.span("excerpt")
            for ref in missing:
                yield NoteCandidate(
                    note.source_ref, note.path, start, end, note.text[start:end], ref
                )


def write_mammography_shadow(connection, table: str, output: Path) -> None:
    """Write isolated shadow evidence for an operator-selected local snapshot."""
    from dataclasses import asdict

    from ..viewdef.utils import quote_sql_identifier

    source = quote_sql_identifier(table)
    observations = {
        f"Observation/{rid}"
        for (rid,) in connection.execute(
            f"SELECT id FROM {source} WHERE resourceType = 'Observation' AND id IS NOT NULL"
        ).fetchall()
    }
    reports = connection.execute(
        f"SELECT resource FROM {source} WHERE resourceType = 'DiagnosticReport' ORDER BY id"
    ).fetchall()
    with output.open("w", encoding="utf-8") as file:
        for row in mammography_note_candidates(
            (json.loads(row[0]) for row in reports), observations
        ):
            file.write(json.dumps(asdict(row), sort_keys=True) + "\n")
