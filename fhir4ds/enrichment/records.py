"""The run record: what one enrichment run saw, did and refused (design §5.5)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .collect import CodingRef
from .contract import AUTOMATIC_OUTCOME, EnrichedCoding

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class EnrichmentEntry:
    """One source coding: the engine's answer and what was applied."""

    resource_ref: str
    path: str
    system: str
    code: str
    version: str | None
    outcome: str
    canonical_display: str | None
    targets: tuple[dict[str, Any], ...]
    engine_findings: tuple[str, ...]
    applied_codes: tuple[str, ...]  # target codes appended to the resource
    patient_id: str | None = None
    lookup_code: str | None = None  # the normalised spelling sent to the engine, if different
    display: str | None = None  # the authored display of the source coding
    candidates: tuple[dict[str, Any], ...] = ()  # review material from strategies, never applied
    strategy_outcomes: Mapping[str, str] = field(default_factory=dict)  # strategy -> outcome

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "resource_ref": self.resource_ref,
            "path": self.path,
            "system": self.system,
            "code": self.code,
            "version": self.version,
            "outcome": self.outcome,
            "canonical_display": self.canonical_display,
            "targets": [dict(t) for t in self.targets],
            "engine_findings": list(self.engine_findings),
            "applied_codes": list(self.applied_codes),
            "patient_id": self.patient_id,
            "lookup_code": self.lookup_code,
            "display": self.display,
        }
        if self.candidates:
            payload["candidates"] = [dict(c) for c in self.candidates]
        if self.strategy_outcomes:
            payload["strategy_outcomes"] = dict(self.strategy_outcomes)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnrichmentEntry:
        return cls(
            resource_ref=data["resource_ref"],
            path=data["path"],
            system=data["system"],
            code=data["code"],
            version=data.get("version"),
            outcome=data["outcome"],
            canonical_display=data.get("canonical_display"),
            targets=tuple(dict(t) for t in data.get("targets", ())),
            engine_findings=tuple(data.get("engine_findings", ())),
            applied_codes=tuple(data.get("applied_codes", ())),
            patient_id=data.get("patient_id"),
            lookup_code=data.get("lookup_code"),
            display=data.get("display"),
            candidates=tuple(dict(c) for c in data.get("candidates", ())),
            strategy_outcomes=dict(data.get("strategy_outcomes", {})),
        )

    @property
    def key(self) -> tuple[str, str, str | None]:
        return self.system, self.code, self.version

    @property
    def pair(self) -> tuple[str, str]:
        """Vocabulary pair: (source, target), ``-`` when nothing was proposed."""
        targets = sorted({str(t.get("system_uri") or t.get("source")) for t in self.targets})
        return self.system, (targets[0] if len(targets) == 1 else ("many" if targets else "-"))


@dataclass(frozen=True)
class EnrichmentRun:
    entries: tuple[EnrichmentEntry, ...]
    terminology_release: str
    policy_digest: str
    contract_version: str
    schema_version: int = SCHEMA_VERSION
    #: Whether the release stamp above was confirmed against the engine's manifest
    #: (AMUX-349); an older record without the field replays as ``unverified``.
    release_verification: str = "unverified"

    @property
    def applied(self) -> int:
        return sum(len(e.applied_codes) for e in self.entries)

    @property
    def automatic(self) -> tuple[EnrichmentEntry, ...]:
        return tuple(e for e in self.entries if e.outcome == AUTOMATIC_OUTCOME)

    def counters(self) -> dict[str, Any]:
        by_outcome = Counter(e.outcome for e in self.entries)
        by_pair: Counter[tuple[str, str]] = Counter(e.pair for e in self.entries)
        counters: dict[str, Any] = {
            "codings": len(self.entries),
            "applied": self.applied,
            "by_outcome": dict(sorted(by_outcome.items())),
            "by_vocabulary_pair": {f"{a}->{b}": n for (a, b), n in sorted(by_pair.items())},
        }
        # imported here: strategies imports records
        from .strategies import strategy_counters

        by_strategy = strategy_counters(self)
        if by_strategy:
            counters["by_strategy"] = by_strategy
        return counters

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "contract_version": self.contract_version,
            "terminology_release": self.terminology_release,
            "release_verification": self.release_verification,
            "policy_digest": self.policy_digest,
            "counters": self.counters(),
            "entries": [e.to_dict() for e in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnrichmentRun:
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"unsupported enrichment run schema {data.get('schema_version')!r}")
        return cls(
            entries=tuple(EnrichmentEntry.from_dict(e) for e in data["entries"]),
            terminology_release=data["terminology_release"],
            policy_digest=data["policy_digest"],
            contract_version=data["contract_version"],
            release_verification=data.get("release_verification", "unverified"),
        )


def entry_from(
    ref: CodingRef,
    answer: EnrichedCoding,
    applied: tuple[str, ...],
    lookup_code: str | None = None,
) -> EnrichmentEntry:
    return EnrichmentEntry(
        resource_ref=ref.resource_ref,
        path=ref.path,
        system=ref.system,
        code=ref.code,
        version=ref.version,
        outcome=answer.outcome,
        canonical_display=answer.canonical_display,
        targets=tuple(t.to_dict() for t in answer.targets),
        engine_findings=answer.findings,
        applied_codes=applied,
        patient_id=ref.patient_id,
        lookup_code=lookup_code if lookup_code != ref.code else None,
        display=ref.display,
    )
