"""Terminology readiness over a closure (FDD §4.10).

This is the differentiator the FDD identifies: a report a publisher can run
that says something useful about terminology **without** hosting codes,
expanding value sets or shipping licensed content. The report is therefore over
*references* — ``resolved`` / ``access_gated`` / ``missing`` / ``drifted`` — and
never over codes (INV-7, asserted by a test that the serialised report contains
no ``code``/``expansion``/``contains`` key).

It also carries the closure diagnostics (§4.10.1). ``package readiness`` is the
one command a publisher runs, so a dangling edge has to be visible there or the
E13 class of authoring defect stays invisible. Diagnostics are reported, never
repaired: exit status is non-zero when any is populated, so a publish gate
blocks rather than warns.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Sequence

from .types import (
    ClosureGraph,
    ReadinessEntry,
    ReadinessReport,
    ReadinessStatus,
    TerminologyRef,
    ValueSetSource,
    unique_sorted,
)

__all__ = [
    "build_readiness_report",
    "readiness_to_csv",
    "readiness_to_dict",
    "status_for_reference",
]


def _gated_match(url: str, patterns: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """Return the first gated pattern whose prefix matches ``url`` (§4.10).

    Prefix matching is the documented rule, and the patterns are DATA
    (``gated_terminology_patterns.json``) rather than code: which terminologies
    are redistribution-gated is a licensing fact that changes independently of
    this module, so it must not live in an ``if``.
    """
    for pattern in patterns:
        prefix = str(pattern.get("prefix") or "")
        if prefix and url.startswith(prefix):
            return pattern
    return None


def status_for_reference(
    ref: TerminologyRef,
    *,
    inventory: Mapping[str, Sequence[ValueSetSource]],
    gated: Sequence[Mapping[str, Any]],
) -> ReadinessEntry:
    """Decide one reference's readiness (FDD §4.10 table)."""
    matches = list(inventory.get(ref.url, ()))

    if matches:
        packages = unique_sorted(str(m.package) for m in matches if m.package is not None)
        versions = unique_sorted(m.version or "" for m in matches)
        stamps = unique_sorted(m.last_updated or "" for m in matches)
        digests = unique_sorted(m.sha256 or "" for m in matches)
        drifted = len(packages) > 1 and (
            len(versions) > 1 or len(stamps) > 1 or len(digests) > 1
        )
        if drifted:
            return ReadinessEntry(
                url=ref.url,
                status=ReadinessStatus.DRIFTED,
                has_expansion=any(m.has_expansion for m in matches),
                packages=packages,
                versions=versions,
                detail=(
                    "same canonical appears in "
                    f"{len(packages)} packages with differing "
                    "version/lastUpdated/content"
                ),
            )
        return ReadinessEntry(
            url=ref.url,
            status=ReadinessStatus.RESOLVED,
            has_expansion=any(m.has_expansion for m in matches),
            packages=packages,
            versions=versions,
            detail=None
            if any(m.has_expansion for m in matches)
            else "compose-only: no expansion, a consumer must expand it",
        )

    gated_pattern = _gated_match(ref.url, gated)
    if gated_pattern is not None:
        return ReadinessEntry(
            url=ref.url,
            status=ReadinessStatus.ACCESS_GATED,
            detail=str(gated_pattern.get("reason") or gated_pattern.get("name") or "gated"),
        )

    return ReadinessEntry(
        url=ref.url,
        status=ReadinessStatus.MISSING,
        detail=(
            f"referenced by {ref.declared_in or 'the closure'}"
            f" ({ref.package}) but present in no package"
        ),
    )


def build_readiness_report(
    closure: ClosureGraph,
    *,
    gated_patterns: Sequence[Mapping[str, Any]] | None = None,
) -> ReadinessReport:
    """Build the readiness report for ``closure`` (FDD §4.10).

    ``gated_patterns`` is injected so this function stays pure; when omitted the
    caller (``fhir4ds.cql.artifacts.resources``) loads the data file lazily. The
    domain module never reads a file itself (F-5).
    """
    if gated_patterns is None:
        gated_patterns = ()

    inventory: dict[str, list[ValueSetSource]] = {}
    for value_set in closure.valuesets:
        inventory.setdefault(value_set.url, []).append(value_set)

    entries: list[ReadinessEntry] = []
    for ref in closure.terminology:
        if ref.kind != "value-set":
            # Code systems are carried for completeness and never become
            # readiness rows: a code system is not something a consumer
            # "resolves" out of a package, and reporting it as missing would be
            # noise (FDD §4.10 lists value-set references only).
            continue
        entries.append(
            status_for_reference(ref, inventory=inventory, gated=gated_patterns)
        )

    entries.sort(key=lambda e: (e.status, e.url))
    return ReadinessReport(
        root=closure.root,
        entries=tuple(entries),
        dangling_edges=closure.dangling_edges,
        unclassified_edges=closure.unclassified_edges,
        ambiguities=closure.ambiguities,
        unresolved_opaque_required=closure.unresolved_opaque_required,
    )


def readiness_to_dict(report: ReadinessReport) -> dict[str, Any]:
    """Deterministic serialisation (FDD §4.10 "deterministic JSON writer").

    No ``code``, ``expansion`` or ``contains`` key can appear here: the report is
    built from :class:`ReadinessEntry` values, which carry references only
    (INV-7).
    """
    return {
        "root": {"id": report.root.id, "version": report.root.version},
        "summary": report.counts(),
        "entries": [
            {
                "url": entry.url,
                "status": entry.status,
                "has_expansion": entry.has_expansion,
                "packages": list(entry.packages),
                "versions": list(entry.versions),
                "detail": entry.detail,
            }
            for entry in report.entries
        ],
        "dangling_edges": [dict(d) for d in report.dangling_edges],
        "unclassified_edges": [dict(d) for d in report.unclassified_edges],
        "ambiguities": [dict(d) for d in report.ambiguities],
        "unresolved_opaque_required": [dict(d) for d in report.unresolved_opaque_required],
        "ok": not report.has_problems,
    }


def readiness_to_csv(report: ReadinessReport) -> str:
    """CSV writer for the same data (status, url, expansion, packages, detail)."""
    import csv
    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["status", "url", "has_expansion", "packages", "versions", "detail"])
    for entry in report.entries:
        writer.writerow(
            [
                entry.status,
                entry.url,
                "yes" if entry.has_expansion else "no",
                ";".join(entry.packages),
                ";".join(entry.versions),
                entry.detail or "",
            ]
        )
    return buffer.getvalue()


def readiness_json(report: ReadinessReport) -> str:
    """Pretty, key-sorted JSON text."""
    return json.dumps(readiness_to_dict(report), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def all_statuses() -> Iterable[str]:
    """The four verdicts, for callers that build a gate over them."""
    return (
        ReadinessStatus.RESOLVED,
        ReadinessStatus.ACCESS_GATED,
        ReadinessStatus.MISSING,
        ReadinessStatus.DRIFTED,
    )
