"""Readiness report (FDD §4.10, §4.10.1, INV-7).

Built from an in-memory graph so all four statuses — and the "no codes, ever"
rule — are pinned without a package or a network.
"""

from __future__ import annotations

import json

from ..readiness import (
    build_readiness_report,
    readiness_json,
    readiness_to_csv,
    readiness_to_dict,
    status_for_reference,
)
from ..types import (
    ClosureGraph,
    PackageRef,
    ReadinessStatus,
    TerminologyRef,
    ValueSetSource,
)
from ..resources import gated_terminology_patterns

ROOT = PackageRef("org.fhir4ds.demo", "1.0.0")
A = PackageRef("a.pkg", "1.0.0")
B = PackageRef("b.pkg", "2.0.0")

GATED = "http://cts.nlm.nih.gov/fhir/ValueSet/2.16.840.1.113883.3.464.1003.111.12.1006"
RESOLVED = "http://example.org/ValueSet/present"
COMPOSE_ONLY = "http://example.org/ValueSet/compose-only"
ABSENT = "http://example.org/ValueSet/absent"
DRIFTED = "http://example.org/ValueSet/drifted"


def _graph() -> ClosureGraph:
    return ClosureGraph(
        root=ROOT,
        terminology=tuple(
            TerminologyRef(url=url, kind="value-set", declared_in="Demo", package=ROOT)
            for url in (GATED, RESOLVED, COMPOSE_ONLY, ABSENT, DRIFTED)
        ),
        valuesets=(
            ValueSetSource(
                url=RESOLVED, version="1.0.0", package=A, sha256="a", has_expansion=True
            ),
            ValueSetSource(
                url=COMPOSE_ONLY, version="1.0.0", package=A, sha256="b", has_compose=True
            ),
            ValueSetSource(url=DRIFTED, version="1.0.0", package=A, sha256="c"),
            ValueSetSource(url=DRIFTED, version="2.0.0", package=B, sha256="d"),
        ),
        dangling_edges=({"edge": "x|1", "message": "not resolvable"},),
    )


def test_all_four_statuses_and_the_has_expansion_subflag():
    report = build_readiness_report(_graph(), gated_patterns=gated_terminology_patterns())
    by_url = {entry.url: entry for entry in report.entries}

    assert by_url[RESOLVED].status == ReadinessStatus.RESOLVED
    assert by_url[RESOLVED].has_expansion is True
    assert by_url[COMPOSE_ONLY].status == ReadinessStatus.RESOLVED
    assert by_url[COMPOSE_ONLY].has_expansion is False
    assert "compose-only" in (by_url[COMPOSE_ONLY].detail or "")
    assert by_url[ABSENT].status == ReadinessStatus.MISSING
    assert by_url[GATED].status == ReadinessStatus.ACCESS_GATED
    assert by_url[DRIFTED].status == ReadinessStatus.DRIFTED
    assert by_url[DRIFTED].packages == (str(A), str(B))


def test_counts_and_problem_flag_drive_the_exit_status():
    report = build_readiness_report(_graph(), gated_patterns=gated_terminology_patterns())
    counts = report.counts()
    assert counts[ReadinessStatus.RESOLVED] == 2
    assert counts[ReadinessStatus.ACCESS_GATED] == 1
    assert counts[ReadinessStatus.MISSING] == 1
    assert counts[ReadinessStatus.DRIFTED] == 1
    assert report.has_problems is True

    clean = ClosureGraph(root=ROOT, terminology=(), valuesets=())
    assert build_readiness_report(clean, gated_patterns=()).has_problems is False


def test_a_gated_url_is_a_fact_not_a_failure():
    report = build_readiness_report(_graph(), gated_patterns=gated_terminology_patterns())
    gated_entry = next(e for e in report.entries if e.url == GATED)
    assert gated_entry.status == ReadinessStatus.ACCESS_GATED
    assert "licence" in (gated_entry.detail or "").lower()


def test_the_report_carries_no_terminology_content():
    """INV-7: references only — no codes, no expansion, no contains."""
    payload = readiness_to_dict(build_readiness_report(_graph(), gated_patterns=gated_terminology_patterns()))
    blob = json.dumps(payload)
    assert '"expansion"' not in blob
    assert '"contains"' not in blob
    assert '"code"' not in blob
    assert "(?i)" not in blob


def test_diagnostics_travel_with_the_report_so_e13_is_visible():
    payload = readiness_to_dict(build_readiness_report(_graph(), gated_patterns=()))
    assert payload["dangling_edges"] == [{"edge": "x|1", "message": "not resolvable"}]
    assert payload["ok"] is False


def test_serialisation_is_deterministic_and_has_a_stable_shape():
    report = build_readiness_report(_graph(), gated_patterns=gated_terminology_patterns())
    first = readiness_json(report)
    second = readiness_json(build_readiness_report(_graph(), gated_patterns=gated_terminology_patterns()))
    assert first == second

    payload = json.loads(first)
    assert set(payload) == {
        "root",
        "summary",
        "entries",
        "dangling_edges",
        "unclassified_edges",
        "ambiguities",
        "unresolved_opaque_required",
        "ok",
    }
    assert payload["root"] == {"id": ROOT.id, "version": ROOT.version}
    assert set(payload["entries"][0]) == {
        "url",
        "status",
        "has_expansion",
        "packages",
        "versions",
        "detail",
    }

    csv_text = readiness_to_csv(report)
    assert csv_text.splitlines()[0] == "status,url,has_expansion,packages,versions,detail"
    assert len(csv_text.strip().splitlines()) == len(report.entries) + 1


def test_code_system_references_never_become_readiness_rows():
    graph = ClosureGraph(
        root=ROOT,
        terminology=(
            TerminologyRef(url="http://loinc.org", kind="code-system", declared_in="Demo"),
            TerminologyRef(url=RESOLVED, kind="value-set", declared_in="Demo"),
        ),
        valuesets=(ValueSetSource(url=RESOLVED, package=A, has_expansion=True),),
    )
    report = build_readiness_report(graph, gated_patterns=())
    assert [entry.url for entry in report.entries] == [RESOLVED]


def test_a_single_package_is_never_drifted():
    graph = ClosureGraph(
        root=ROOT,
        terminology=(TerminologyRef(url=DRIFTED, kind="value-set", declared_in="Demo"),),
        valuesets=(
            ValueSetSource(url=DRIFTED, version="1.0.0", package=A, sha256="c"),
            ValueSetSource(url=DRIFTED, version="1.0.0", package=A, sha256="c"),
        ),
    )
    report = build_readiness_report(graph, gated_patterns=())
    assert report.entries[0].status == ReadinessStatus.RESOLVED


def test_status_for_reference_is_pure_and_needs_no_closure():
    entry = status_for_reference(
        TerminologyRef(url=ABSENT, kind="value-set", declared_in="Demo", package=ROOT),
        inventory={},
        gated=(),
    )
    assert entry.status == ReadinessStatus.MISSING
    assert "Demo" in (entry.detail or "")
