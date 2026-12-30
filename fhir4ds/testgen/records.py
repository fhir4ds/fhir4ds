"""Candidate test-case records and their exports (AMUX-309, plan §5.5).

A :class:`Candidate` carries everything a reviewer needs to replay and judge a
generated fixture: its seed, source fixture, intended decision, exact edits,
observed results and a proposed expected outcome. In v0 **no candidate is
auto-labelled**: ``proposed_expected`` is ``None`` and every candidate is
``needs_review`` unless it carries an independently sourced expectation
(INV-F). The engine's own output is recorded as *observed*, never promoted to
*expected* by this package.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .mutations import Edit, Fixture

SCHEMA = 1

NEEDS_REVIEW = "needs_review"
PROPOSED = "proposed"
BLOCKED = "blocked"


@dataclass(frozen=True)
class Candidate:
    """One generated, replayable test case."""

    id: str
    seed_patient_id: str
    patient_id: str  # synthetic id of the generated patient
    mutation: str
    intended_decision_ids: tuple[str, ...]
    edits: tuple[Edit, ...]
    observed: dict[str, bool | None]  # population/define label -> engine result
    seed_observed: dict[str, bool | None]
    intended_exercised: bool  # the target decision is exercised by this fixture
    status: str = NEEDS_REVIEW
    proposed_expected: dict[str, bool] | None = None
    proposal_basis: str | None = None
    blocked_reason: str | None = None
    note: str | None = None

    @property
    def population_changes(self) -> dict[str, tuple[bool | None, bool | None]]:
        """Populations whose observed value differs from the seed's (seed, candidate)."""
        return {
            label: (self.seed_observed.get(label), value)
            for label, value in self.observed.items()
            if value != self.seed_observed.get(label)
        }

    def to_dict(self) -> dict[str, Any]:
        data = {
            "schema": SCHEMA,
            "id": self.id,
            "seed_patient_id": self.seed_patient_id,
            "patient_id": self.patient_id,
            "mutation": self.mutation,
            "intended_decision_ids": list(self.intended_decision_ids),
            "edits": [e.to_dict() for e in self.edits],
            "observed": dict(sorted(self.observed.items())),
            "seed_observed": dict(sorted(self.seed_observed.items())),
            "intended_exercised": self.intended_exercised,
            "status": self.status,
            "proposed_expected": self.proposed_expected,
            "proposal_basis": self.proposal_basis,
            "blocked_reason": self.blocked_reason,
            "note": self.note,
            "population_changes": {k: list(v) for k, v in sorted(self.population_changes.items())},
        }
        return data

    def verify_cases(self, populations: dict[str, str]) -> list[dict[str, Any]]:
        """``fhir4ds verify`` cases for expectations that target a population.

        Only population-targeted expectations can be expressed in the verify
        case format (plan A-006); define-level expectations are skipped.
        """
        if not self.proposed_expected:
            return []
        cases: list[dict[str, Any]] = []
        comment = (
            f"testgen {self.id}: {self.mutation} on {self.seed_patient_id}; "
            f"basis {self.proposal_basis}"
        )
        for label, expected in sorted(self.proposed_expected.items()):
            if label in populations.values() or label in populations:
                target = label if label in populations.values() else populations[label]
                cases.append(
                    {
                        "patient": self.patient_id,
                        "expect": bool(expected),
                        "population": target,
                        "comment": comment,
                    }
                )
        return cases


@dataclass
class GenerateStats:
    """Counters the strategy asks for: useful, duplicate/no-op, review-needed."""

    gaps: int = 0
    attempts: int = 0
    applied: int = 0
    noop: int = 0
    blocked: int = 0
    duplicates: int = 0
    needs_review: int = 0
    proposed: int = 0
    intended_exercised: int = 0
    useful: int = 0  # candidates that changed at least one observed population

    def to_dict(self) -> dict[str, Any]:
        return dict(sorted((k, v) for k, v in self.__dict__.items()))


def fixture_digest(fixture: Fixture) -> str:
    """Stable digest of a fixture's content (ids and resources, order-independent)."""
    payload = json.dumps(fixture, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def candidate_id(seed_digest: str, mutation: str, edits: tuple[Edit, ...]) -> str:
    """Content-derived and independent of the order edits were recorded in."""
    payload = json.dumps(
        {
            "seed": seed_digest,
            "mutation": mutation,
            "edits": sorted(json.dumps(e.to_dict(), sort_keys=True, default=str) for e in edits),
        },
        separators=(",", ":"),
    )
    return "cand-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def edit_signature(edits: tuple[Edit, ...]) -> str:
    """Signature used to drop candidates that make the same change twice."""
    return json.dumps(
        sorted(
            (e.resource_id, e.pointer, json.dumps(e.after, sort_keys=True, default=str))
            for e in edits
        ),
        separators=(",", ":"),
    )


# -- export ---------------------------------------------------------------


def write_candidate_fixture(candidate: Candidate, fixture: Fixture, out_dir: Path) -> Path:
    """Write one candidate's resources as NDJSON the CLI/Cleanroom can load.

    One resource per line, ordered by (resourceType, id) for byte-stable output.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{candidate.patient_id}.ndjson"
    lines = [
        json.dumps(fixture[rid], sort_keys=True)
        for rid in sorted(fixture, key=lambda r: (fixture[r].get("resourceType", ""), r))
        if fixture[rid].get("resourceType") not in ("Bundle", "MeasureReport")
    ]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path


def write_tests_json(candidates: list[Candidate], populations: dict[str, str], path: Path) -> int:
    """Write the ``fhir4ds verify --tests`` file for candidates with expectations."""
    cases = [case for c in candidates for case in c.verify_cases(populations)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "cases": cases}, indent=2) + "\n", encoding="utf-8")
    return len(cases)


def write_candidates_json(candidates: list[Candidate], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"schema": SCHEMA, "candidates": [c.to_dict() for c in candidates]}, indent=2)
        + "\n",
        encoding="utf-8",
    )
