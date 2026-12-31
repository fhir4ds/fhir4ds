"""Ingest-time patient matching hook (AMUX-134 slice 3).

Standalone API — NOT yet wired into ``FHIRDataLoader`` (gated on Joel's
default decision in a later slice). For each Patient resource in the batch:
match it against the corpus indexed so far (self excluded — match runs
BEFORE index), record the audit row(s), upsert a Linkage resource on
approved matches, then index it (``AGENTS.md``: "In ingest, match BEFORE
index").

Batch contract: every Patient in the batch is validated — id and field
extraction — BEFORE the first row is written, so a malformed resource
aborts the batch with nothing half-linked (QA-D14-003).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

import duckdb

from .audit import record_match_audit
from .engine import match_patient
from .linkage import upsert_linkage
from .normalizers import extract_patient_fields
from .store import index_patient, require_patient_id

__all__ = [
    "IngestReport",
    "VALID_OUTCOMES",
    "validated_batch",
    "match_on_ingest",
    "maybe_match_on_ingest",
]

VALID_OUTCOMES = frozenset({"match", "ambiguous", "no_match"})


@dataclass
class IngestReport:
    indexed: int = 0
    matched: int = 0
    ambiguous: int = 0
    no_match: int = 0
    links_created: int = 0

    @property
    def counts(self) -> dict[str, int]:
        return asdict(self)


def validated_batch(resources: list[dict]) -> list[tuple[str, dict]]:
    """The Patients of ``resources`` as ``(patient_id, resource)``, each one
    validated (id pattern + field extraction) BEFORE any write happens.

    Raises ``TypeError``/``ValueError`` for the first malformed Patient and
    touches nothing: an ingest batch is all-or-nothing up to the first
    write (QA-D14-003). Non-Patient and non-dict entries are ignored, as
    in the ingest loop itself."""
    batch: list[tuple[str, dict]] = []
    for resource in resources:
        if not isinstance(resource, dict) or resource.get("resourceType") != "Patient":
            continue
        patient_id = require_patient_id(resource)
        extract_patient_fields(resource)
        batch.append((patient_id, resource))
    return batch


def match_on_ingest(
    conn: duckdb.DuckDBPyConnection,
    resources: list[dict],
    run_id: str,
    link_threshold: Iterable[str] = frozenset({"match"}),
) -> IngestReport:
    """Match every Patient in ``resources`` against the corpus as it grows.

    Patients are matched BEFORE being indexed (new patient vs existing
    corpus), with their own id excluded so re-running an ingest against an
    already-indexed corpus never self-matches. The batch is validated
    whole before the first write (:func:`validated_batch`). Linkage resources are
    created for every outcome in ``link_threshold`` (default: approved
    matches only; ``{"match", "ambiguous"}`` also links ambiguous pairs for
    human-review workflows).
    """
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("run_id must be a non-empty string")
    threshold = frozenset(link_threshold)
    invalid = threshold - VALID_OUTCOMES
    if invalid:
        raise ValueError(
            f"link_threshold entries must be outcomes {sorted(VALID_OUTCOMES)}, got {sorted(invalid)}"
        )
    # Validate the whole batch first: a malformed Patient aborts before the
    # first match/audit/linkage/index write, never after earlier resources
    # were linked (batch contract, module docstring).
    batch = validated_batch(resources)
    report = IngestReport()
    for patient_id, resource in batch:
        result = match_patient(conn, resource, exclude={patient_id})
        index_patient(conn, resource)
        report.indexed += 1
        record_match_audit(conn, run_id, patient_id, result)
        if result.outcome == "match":
            report.matched += 1
        elif result.outcome == "ambiguous":
            report.ambiguous += 1
        else:
            report.no_match += 1
        if result.outcome in threshold:
            for candidate_id in result.matched_ids:
                outcome = upsert_linkage(conn, result, patient_id, candidate_id)
                if outcome["action"] == "created":
                    report.links_created += 1
    return report


def maybe_match_on_ingest(
    conn: duckdb.DuckDBPyConnection,
    resources: list[dict],
    *,
    enabled: bool,
    run_id: str,
) -> IngestReport:
    """Flag-gated wrapper; ``enabled=False`` is a strict no-op."""
    if not enabled:
        return IngestReport()
    return match_on_ingest(conn, resources, run_id)
