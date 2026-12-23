"""Enrichment findings and their adapters (AMUX-315, design §5.5).

The run record is the neutral source; adapters project it onto the finding shapes the
claims conversion report and the PIQI quality report already use. No finding is ever
HIGH: an unresolvable code is a review item, not a failed feed.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .records import EnrichmentEntry, EnrichmentRun

RULES = {
    "candidate": "terminology.candidate",
    "unresolved": "terminology.unresolved",
    "invalid_code": "terminology.invalid-code",
    "inactive": "terminology.inactive",
    "ambiguous": "terminology.ambiguous",
}
VERSION_MISMATCH_RULE = "terminology.version-mismatch"
SEARCH_ERROR_RULE = "terminology.search-error"
#: (rule -> claims severity). CRITICAL/HIGH would abort the claims CLI.
CLAIMS_SEVERITY = {
    "terminology.candidate": "MEDIUM",
    "terminology.unresolved": "MEDIUM",
    "terminology.invalid-code": "MEDIUM",
    "terminology.inactive": "MEDIUM",
    "terminology.ambiguous": "MEDIUM",
    VERSION_MISMATCH_RULE: "LOW",
    SEARCH_ERROR_RULE: "MEDIUM",
}
OWNER = "terminology"
REVIEWED_CODING = "validated"


def rule_for(outcome: str) -> str | None:
    """The finding rule of an outcome class; ``None`` when there is nothing to review."""
    return RULES.get(outcome)


def _evidence(entry: EnrichmentEntry, version_mismatch: bool) -> str:
    if version_mismatch:
        declared = f"declared version {entry.version!r}" if entry.version else "a declared version"
        return (
            f"{entry.system} {entry.code}: {declared} differs from the served terminology release"
        )
    proposed = ", ".join(
        f"{t.get('source')} {t.get('code')} ({t.get('relationship')})" for t in entry.targets
    )
    detail = f"; proposed: {proposed}" if proposed else ""
    display = f" '{entry.canonical_display}'" if entry.canonical_display else ""
    return f"{entry.system} {entry.code}{display}: {entry.outcome}{detail}"


def _verification(rule: str) -> str:
    if rule == "terminology.candidate":
        return (
            "review the proposed targets and keep the source coding unless a mapping is confirmed"
        )
    if rule == VERSION_MISMATCH_RULE:
        return "confirm which terminology release the source claims to use"
    if rule == SEARCH_ERROR_RULE:
        return "the strategy could not answer for this code; candidates from it are missing"
    return "confirm the code against the source vocabulary; the source coding is preserved"


def neutral_findings(run: EnrichmentRun) -> list[dict[str, Any]]:
    """One record per reviewable outcome, in run order, engine-neutral."""
    out: list[dict[str, Any]] = []
    for entry in run.entries:
        rule = rule_for(entry.outcome)
        if rule is not None:
            out.append(_neutral(entry, rule, False))
        if any(f == "declared_version_differs" for f in entry.engine_findings):
            out.append(_neutral(entry, VERSION_MISMATCH_RULE, True))
        out.extend(_strategy_findings(entry, rule, out))
    return out


def _strategy_candidates(entry: EnrichmentEntry) -> str:
    return "; ".join(
        f"{c.get('source')} {c.get('code')} [{c.get('strategy')}"
        + (f" {c.get('match_grade')}" if c.get("match_grade") else "")
        + (f" depth {c.get('depth')}" if c.get("depth") else "")
        + "]"
        for c in entry.candidates
    )


def _strategy_findings(entry: EnrichmentEntry, rule: str | None, emitted: list[dict]) -> list[dict]:
    """Candidates a strategy found and the calls that failed (WP-69, design D-8)."""
    extra: list[dict[str, Any]] = []
    if entry.candidates:
        listed = _strategy_candidates(entry)
        if rule == "terminology.candidate" and emitted:
            emitted[-1]["evidence"] += f"; strategy candidates: {listed}"
        else:
            extra.append(_neutral(entry, "terminology.candidate", False))
            extra[-1][
                "evidence"
            ] = f"{entry.system} {entry.code}: {entry.outcome}; strategy candidates: {listed}"
    for name, outcome in entry.strategy_outcomes.items():
        if outcome.startswith("error"):
            extra.append(_neutral(entry, SEARCH_ERROR_RULE, False))
            extra[-1]["evidence"] = f"{entry.system} {entry.code}: {name}: {outcome[7:]}"
    return extra


def _neutral(entry: EnrichmentEntry, rule: str, mismatch: bool) -> dict[str, Any]:
    return {
        "rule": rule,
        "rule_version": "1",
        "resource_ref": entry.resource_ref,
        "patient_id": entry.patient_id,
        "path": entry.path,
        "system": entry.system,
        "code": entry.code,
        "outcome": entry.outcome,
        "targets": [dict(t) for t in entry.targets],
        "evidence": _evidence(entry, mismatch),
        "suggested_verification": _verification(rule),
        "severity": CLAIMS_SEVERITY[rule],
    }


def to_claims_findings(run: EnrichmentRun, feed: str) -> list[Any]:
    """``fhir4ds.claims.report.Finding`` objects for the claims conversion report."""
    from fhir4ds.claims.report import Finding

    return [
        Finding(
            rule=f["rule"],
            feed=feed,
            resource_ref=f["resource_ref"],
            path=f["path"],
            severity=f["severity"],
            evidence=f["evidence"],
            suggested_verification=f["suggested_verification"],
        )
        for f in neutral_findings(run)
    ]


def to_piqi_findings(run: EnrichmentRun, feed: str, export_id: str) -> list[Any]:
    """``fhir4ds.piqi.reporting.Finding`` objects for the quality report."""
    from fhir4ds.piqi.reporting import Finding

    out = []
    for f in neutral_findings(run):
        resource_type, _, resource_id = f["resource_ref"].partition("/")
        if not resource_id:
            continue  # the PIQI finding needs a resource identity
        identity = [feed, f["rule"], "1", None, f["resource_ref"], f["path"]]
        out.append(
            Finding(
                # Same identity rule as piqi.reporting (sha256 of the identifying tuple).
                finding_id=hashlib.sha256(json.dumps(tuple(identity)).encode()).hexdigest(),
                rule=f["rule"],
                feed=feed,
                export_id=export_id,
                patient_id=f["patient_id"],
                resource=f["resource_ref"],
                field=f["path"],
                evidence=f["evidence"],
                owner=OWNER,
                action=f["suggested_verification"],
                severity="review",
                rule_version="1",
                autocoding_evidence=json.dumps(
                    {"system": f["system"], "code": f["code"], "outcome": f["outcome"]},
                    sort_keys=True,
                ),
            )
        )
    return out
