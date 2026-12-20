"""Finding and report models for claims ingestion (AMUX-314).

Pure dataclasses. Finding identity is a stable digest over
``(rule, feed/delivery, resource ref, path)`` so reports are deterministic
and consumable by the quality-findings initiative (opportunity 1).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


def _digest(*parts: str) -> str:
    h = hashlib.sha256("\x1f".join(p or "" for p in parts).encode("utf-8"))
    return h.hexdigest()[:16]


@dataclass(frozen=True)
class Finding:
    """One reviewable defect or omission detected around claims mapping."""

    rule: str
    feed: str
    resource_ref: str
    path: str
    severity: str
    evidence: str
    suggested_verification: str = ""

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise ValueError(
                f"Finding severity {self.severity!r} invalid; expected one of {SEVERITIES}"
            )

    @property
    def id(self) -> str:
        return _digest(self.rule, self.feed, self.resource_ref, self.path)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "rule": self.rule,
            "feed": self.feed,
            "resource_ref": self.resource_ref,
            "path": self.path,
            "severity": self.severity,
            "evidence": self.evidence,
            "suggested_verification": self.suggested_verification,
        }


@dataclass(frozen=True)
class CoverageItem:
    """One CARIN (CBB) profile element coverage statement."""

    profile: str
    element: str
    status: str  # "mapped" | "omitted-with-permission" | "unsupported"
    note: str = ""


@dataclass
class PreflightReport:
    """Result of preflight diagnostics over resolved contract tables."""

    feed: str
    table_counts: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(
            f.severity in ("CRITICAL", "HIGH") for f in self.findings
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "feed": self.feed,
            "table_counts": self.table_counts,
            "ok": self.ok,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass
class ConversionReport:
    """Result of a deterministic claims-to-FHIR conversion run."""

    mapping_id: str
    contract_version: str
    delivery_id: str
    resources_by_type: dict[str, int] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    coverage: list[CoverageItem] = field(default_factory=list)
    output_dir: str | None = None

    @property
    def total_resources(self) -> int:
        return sum(self.resources_by_type.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "mapping_id": self.mapping_id,
            "contract_version": self.contract_version,
            "delivery_id": self.delivery_id,
            "resources_by_type": self.resources_by_type,
            "total_resources": self.total_resources,
            "findings": [f.to_dict() for f in self.findings],
            "coverage": [
                {
                    "profile": c.profile,
                    "element": c.element,
                    "status": c.status,
                    "note": c.note,
                }
                for c in self.coverage
            ],
            "output_dir": self.output_dir,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)


__all__ = [
    "ConversionReport",
    "CoverageItem",
    "Finding",
    "PreflightReport",
    "SEVERITIES",
]
