"""Before/after comparison and precision/coverage measurement (pure)."""

from __future__ import annotations

import pytest

from fhir4ds.enrichment.compare import compare_runs
from fhir4ds.enrichment.measure import measure
from fhir4ds.enrichment.records import EnrichmentEntry, EnrichmentRun

from .test_enrichment_contract import DIGEST, RELEASE, wire

SNOMED_TARGET = (dict(wire()["targets"][0]),)


def entry(code, outcome, targets=(), version=None):
    return EnrichmentEntry(
        resource_ref=f"Condition/{code}",
        path="code.coding[0]",
        system="ICD10CM",
        code=code,
        version=version,
        outcome=outcome,
        canonical_display=None,
        targets=tuple(dict(t) for t in targets),
        engine_findings=(),
        applied_codes=tuple(str(t["code"]) for t in targets) if outcome == "auto_enriched" else (),
    )


def run(entries, release=RELEASE, digest=DIGEST):
    return EnrichmentRun(
        entries=tuple(entries),
        terminology_release=release,
        policy_digest=digest,
        contract_version="1.0.0",
    )


OTHER_TARGET = ({**wire()["targets"][0], "code": "999"},)


def test_a_terminology_release_change_is_classified_and_attributed():
    before = run(
        [
            entry("A", "auto_enriched", SNOMED_TARGET),
            entry("B", "unresolved"),
            entry("C", "validated"),
            entry("D", "auto_enriched", SNOMED_TARGET),
            entry("E", "validated"),
            entry("G", "auto_enriched", SNOMED_TARGET),
        ]
    )
    after = run(
        [
            entry("A", "auto_enriched", SNOMED_TARGET),  # unchanged
            entry("B", "auto_enriched", SNOMED_TARGET),  # newly resolved
            entry("C", "ambiguous"),  # newly ambiguous
            entry("D", "auto_enriched", OTHER_TARGET),  # target changed
            entry("E", "inactive"),  # newly inactive
            entry("F", "validated"),  # exists in "after" only
        ],
        release="2027.01.1",
    )
    report = compare_runs(before, after)
    assert report["release_changed"] is True and report["policy_changed"] is False
    assert report["unpaired"] == {"before_only": 1, "after_only": 1}
    assert report["totals"] == {
        "unchanged": 1,
        "newly_resolved": 1,
        "no_longer_resolved": 0,
        "target_changed": 1,
        "newly_ambiguous": 1,
        "no_longer_ambiguous": 0,
        "newly_inactive": 1,
        "no_longer_inactive": 0,
        "other_outcome_changed": 0,
    }
    pairs = report["per_vocabulary_pair"]
    assert set(pairs) == {"ICD10CM->http://snomed.info/sct", "ICD10CM->-"}
    assert pairs["ICD10CM->http://snomed.info/sct"] == {
        "unchanged": 1,
        "newly_resolved": 1,
        "no_longer_resolved": 0,
        "target_changed": 1,
        "newly_ambiguous": 0,
        "no_longer_ambiguous": 0,
        "newly_inactive": 0,
        "no_longer_inactive": 0,
        "other_outcome_changed": 0,
        "total": 3,
    }


def test_a_policy_change_is_stated_and_identical_runs_report_no_change():
    same = run([entry("A", "auto_enriched", SNOMED_TARGET)])
    assert compare_runs(same, same)["totals"]["unchanged"] == 1
    report = compare_runs(same, run([entry("A", "candidate", SNOMED_TARGET)], digest="b" * 64))
    assert report["policy_changed"] is True and report["totals"]["no_longer_resolved"] == 1


def test_precision_and_coverage_are_reported_per_vocabulary_pair():
    run_ = run(
        [
            entry("A", "auto_enriched", SNOMED_TARGET),  # correct
            entry("B", "auto_enriched", OTHER_TARGET),  # enriched, wrong target
            entry("C", "candidate", SNOMED_TARGET),  # should have been automatic
            entry("D", "validated"),
            entry("E", "inactive"),
        ]
    )
    numbers = measure(
        run_,
        {
            "ICD10CM|A": {"outcome": "auto_enriched", "target": ["SNOMEDCT_US", "44054006"]},
            "ICD10CM|B": {"outcome": "auto_enriched", "target": ["SNOMEDCT_US", "111"]},
            "ICD10CM|C": {"outcome": "auto_enriched", "target": ["SNOMEDCT_US", "44054006"]},
            "ICD10CM|D": {"outcome": "validated"},
            "ICD10CM|E": {"outcome": "inactive"},
            "ICD10CM|MISSING": {"outcome": "validated"},
        },
    )
    snomed = numbers["ICD10CM->SNOMEDCT_US"]
    assert (snomed["expected"], snomed["auto_enriched"], snomed["correct"]) == (3, 2, 1)
    assert snomed["precision"] == 0.5 and snomed["coverage"] == round(1 / 3, 4)
    assert snomed["outcomes"] == {"auto_enriched": 2, "candidate": 1}
    validation = numbers["ICD10CM-(validation)"]
    assert (validation["expected"], validation["precision"], validation["coverage"]) == (
        3,
        None,
        None,
    )
    assert validation["outcome_agreement"] == 0.6667  # D and E agree; MISSING has no entry
    assert validation["outcomes"] == {"inactive": 1, "missing": 1, "validated": 1}


# -- code-format normalisation (Joel's decision of 2026-12-20) -------------------


@pytest.mark.parametrize(
    ("system", "code", "expected"),
    [
        ("ICD10CM", "E119", "E11.9"),
        ("http://hl7.org/fhir/sid/icd-10-cm", "I214", "I21.4"),
        ("ICD10CM", "I21.4", "I21.4"),
        ("ICD10CM", "I10", "I10"),
        ("ICD10CM", "E11.65", "E11.65"),
        ("NDC", "0002-0821-01", "0002-0821-01"),  # the engine normalises NDCs itself
        ("CPT", "99213", "99213"),
        ("http://www.ama-assn.org/go/cpt", "E119", "E119"),  # another vocabulary: untouched
    ],
)
def test_lookup_spellings_are_derived_conservatively(system, code, expected):
    from fhir4ds.enrichment.normalize import lookup_code

    assert lookup_code(system, code) == expected
