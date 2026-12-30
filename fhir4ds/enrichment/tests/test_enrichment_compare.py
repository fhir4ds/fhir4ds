"""Before/after comparison and precision/coverage measurement (pure)."""

from __future__ import annotations

import pytest

from fhir4ds.enrichment.compare import compare_runs
from fhir4ds.enrichment.precision import measure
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


# -- precision and coverage (F123-R05) -------------------------------------------


def scores(**counts):
    return {
        "tp": counts.get("tp", 0),
        "fp": counts.get("fp", 0),
        "fn": counts.get("fn", 0),
        "unreviewed": counts.get("unreviewed", 0),
        "precision": counts.get("precision"),
        "coverage": counts.get("coverage"),
    }


AUTO = {"outcome": "auto_enriched", "targets": [["SNOMEDCT_US", "44054006"]]}
OTHER = {"outcome": "auto_enriched", "targets": [["SNOMEDCT_US", "111"]]}
T = ("SNOMEDCT_US", "44054006")


def test_an_automatic_answer_for_an_expected_candidate_is_a_false_positive():
    """The review's case: two identical automatic answers, one of them expected candidate."""
    run_ = run(
        [entry("A", "auto_enriched", SNOMED_TARGET), entry("I219", "auto_enriched", SNOMED_TARGET)]
    )
    snomed = measure(
        run_,
        {
            "ICD10CM|A": AUTO,
            "ICD10CM|I219": {"outcome": "candidate", "targets": AUTO["targets"]},
        },
    )["ICD10CM->SNOMEDCT_US"]
    assert snomed["unique"] == scores(tp=1, fp=1, precision=0.5, coverage=1.0)
    assert snomed["occurrences"] == scores(tp=1, fp=1, precision=0.5, coverage=1.0)
    assert snomed["expected"] == 2 and snomed["expected_auto"] == 1
    assert snomed["outcome_agreement"] == 0.5


def test_all_candidate_expectations_leave_precision_undefined_and_coverage_null():
    run_ = run([entry("A", "candidate", SNOMED_TARGET), entry("B", "validated")])
    numbers = measure(
        run_,
        {
            "ICD10CM|A": {"outcome": "candidate", "targets": [list(T)]},
            "ICD10CM|B": {"outcome": "validated"},
        },
    )
    assert numbers["ICD10CM->SNOMEDCT_US"]["unique"] == scores(precision=None, coverage=None)
    assert numbers["ICD10CM->SNOMEDCT_US"]["outcomes"] == {"candidate": 1}
    assert numbers["ICD10CM-(validation)"]["unique"] == scores(precision=None, coverage=None)


def test_wrong_missing_and_extra_targets_are_counted_independently():
    extra = ({**wire()["targets"][0], "code": "999"},)
    run_ = run(
        [
            entry("A", "auto_enriched", SNOMED_TARGET + extra),  # right target plus an extra
            entry("B", "auto_enriched", OTHER_TARGET),  # wrong target
            entry("C", "candidate", SNOMED_TARGET),  # not delivered
        ]
    )
    snomed = measure(run_, {f"ICD10CM|{c}": AUTO for c in "ABC"})["ICD10CM->SNOMEDCT_US"]
    assert snomed["unique"] == scores(tp=0, fp=2, fn=1, precision=0.0, coverage=0.0)


def test_a_missing_actual_is_a_false_negative_and_an_unreviewed_actual_is_not_correct():
    run_ = run(
        [entry("A", "auto_enriched", SNOMED_TARGET), entry("X", "auto_enriched", OTHER_TARGET)]
    )
    numbers = measure(run_, {"ICD10CM|A": AUTO, "ICD10CM|MISSING": AUTO})
    snomed = numbers["ICD10CM->SNOMEDCT_US"]
    assert snomed["unique"] == scores(tp=1, fn=1, unreviewed=1, precision=1.0, coverage=0.5)
    assert snomed["outcomes"] == {"auto_enriched": 1, "missing": 1}


def test_versions_are_part_of_the_identity_and_occurrences_are_weighted():
    run_ = run(
        [
            entry("A", "auto_enriched", SNOMED_TARGET),
            entry("A", "auto_enriched", SNOMED_TARGET, version="2024"),
            entry("A", "auto_enriched", SNOMED_TARGET),
        ]
    )
    snomed = measure(run_, {"ICD10CM|A": dict(AUTO, version="2024")})["ICD10CM->SNOMEDCT_US"]
    assert snomed["unique"] == scores(tp=1, unreviewed=1, precision=1.0, coverage=1.0)
    assert snomed["occurrences"] == scores(tp=1, unreviewed=2, precision=1.0, coverage=1.0)
    assert snomed["expected"] == 1 and snomed["outcome_agreement"] == 1.0


def test_every_ratio_is_a_null_or_between_zero_and_one():
    run_ = run([entry("A", "auto_enriched", SNOMED_TARGET), entry("B", "validated")])
    numbers = measure(
        run_,
        {
            "ICD10CM|A": AUTO,
            "ICD10CM|B": {"outcome": "inactive"},
            "ICD10CM|C": {"outcome": "auto_enriched", "targets": [list(T)]},
        },
    )
    for stats in numbers.values():
        for value in (
            *stats["unique"].values(),
            *stats["occurrences"].values(),
            stats["outcome_agreement"],
        ):
            assert value is None or 0 <= value <= 1
    assert numbers["ICD10CM-(validation)"]["unique"]["fn"] == 0
    assert numbers["ICD10CM-(validation)"]["outcome_agreement"] == 0.0


@pytest.mark.parametrize(
    "expectations",
    [
        {"A": AUTO},
        {"ICD10CM|A": {"outcome": "enriched"}},
        {"ICD10CM|A": dict(AUTO, target=["SNOMEDCT_US", "1"])},
        {"ICD10CM|A": {"outcome": "auto_enriched", "targets": [["SNOMEDCT_US"]]}},
        {"ICD10CM|A": "auto_enriched"},
    ],
    ids=["key", "outcome", "both-target-forms", "target-shape", "not-object"],
)
def test_a_malformed_expectation_is_refused(expectations):
    with pytest.raises(ValueError):
        measure(run([entry("A", "auto_enriched", SNOMED_TARGET)]), expectations)


# -- nullable versions and conflicting occurrences (F123-R01) ---------------------


def test_versions_may_be_null_in_either_run_and_the_order_is_total():
    before = run([entry("A", "validated", version="2025"), entry("A", "validated")])
    after = run(
        [entry("A", "validated"), entry("A", "auto_enriched", SNOMED_TARGET, version="2024")]
    )
    report = compare_runs(before, after)
    assert report["conflicting"] == {"before": 0, "after": 0}
    assert report["totals"]["unchanged"] == 1 and report["totals"]["newly_resolved"] == 0
    assert report["unpaired"] == {
        "before_only": 1,
        "after_only": 1,
    }  # 2025 and 2024 are their own identities


def test_conflicting_occurrences_of_one_key_are_counted_never_overwritten():
    same_key = [entry("A", "auto_enriched", SNOMED_TARGET), entry("A", "unresolved")]
    report = compare_runs(run(same_key), run(same_key))
    assert report["conflicting"] == {"before": 1, "after": 1}
    assert report["totals"]["unchanged"] == 0 and not report["per_vocabulary_pair"]


def test_repeated_identical_occurrences_are_each_classified():
    twice = [entry("A", "unresolved")] * 2
    report = compare_runs(run(twice), run([entry("A", "auto_enriched", SNOMED_TARGET)] * 2))
    assert report["conflicting"] == {"before": 0, "after": 0}
    assert report["totals"]["newly_resolved"] == 2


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


# -- AMUX-348: outcome agreement counts distinct gold keys ---------------------


def test_repeated_occurrences_score_one_distinct_gold_key_amux_348():
    """The AMUX-348 case: two distinct gold keys with one of them occurring twice.
    The agreement denominator and numerator count the same unit (distinct gold keys),
    so the ratio is 1.0, never 1.5; occurrence-level agreement is reported separately."""
    run_ = run(
        [
            entry("E11.9", "auto_enriched", SNOMED_TARGET),
            entry("E11.9", "auto_enriched", SNOMED_TARGET),
            entry("E119", "auto_enriched", SNOMED_TARGET),
        ]
    )
    snomed = measure(
        run_, {"ICD10CM|E11.9": AUTO, "ICD10CM|E119": AUTO}
    )["ICD10CM->SNOMEDCT_US"]
    assert snomed["expected"] == 2
    assert snomed["outcome_agreement"] == 1.0
    assert snomed["outcome_agreement_occurrences"] == 1.0  # 3 of 3 occurrences
    assert snomed["outcomes"] == {"auto_enriched": 3}  # the occurrence counter is unchanged


def test_a_split_identity_agrees_once_and_occurrences_are_labelled_separately_amux_348():
    """One gold key with two occurrences, only one of which returned the expected
    class: the distinct expectation agrees, the occurrence-level ratio does not."""
    run_ = run([entry("E11.9", "validated"), entry("E11.9", "unresolved")])
    stats = measure(run_, {"ICD10CM|E11.9": {"outcome": "validated"}})["ICD10CM-(validation)"]
    assert stats["expected"] == 1
    assert stats["outcome_agreement"] == 1.0
    assert stats["outcome_agreement_occurrences"] == 0.5


def test_a_versioned_occurrence_does_not_satisfy_an_unversioned_expectation_amux_348():
    """Versioned identities stay distinct: an occurrence carrying a version never
    counts for the unversioned gold key, at either granularity."""
    run_ = run([entry("E11.9", "auto_enriched", SNOMED_TARGET, version="2024")])
    snomed = measure(run_, {"ICD10CM|E11.9": AUTO})["ICD10CM->SNOMEDCT_US"]
    assert snomed["expected"] == 1
    assert snomed["outcome_agreement"] == 0.0
    assert snomed["outcomes"].get("missing") == 1


def test_repeated_occurrences_agree_per_vocabulary_pair_amux_348():
    """Duplicates in each of two pairs: agreement is reported per pair and never
    exceeds 1.0 at either granularity."""
    from dataclasses import replace

    ndc = "http://hl7.org/fhir/sid/ndc"
    run_ = run(
        [
            entry("E11.9", "auto_enriched", SNOMED_TARGET),
            entry("E11.9", "auto_enriched", SNOMED_TARGET),
            replace(entry("0781-1500-10", "validated"), system=ndc),
            replace(entry("0781-1500-10", "validated"), system=ndc),
        ]
    )
    numbers = measure(
        run_,
        {
            "ICD10CM|E11.9": AUTO,
            f"{ndc}|0781-1500-10": {"outcome": "validated"},
        },
    )
    snomed = numbers["ICD10CM->SNOMEDCT_US"]
    ndc_stats = numbers[f"{ndc}-(validation)"]
    assert snomed["expected"] == 1 and snomed["outcome_agreement"] == 1.0
    assert snomed["outcome_agreement_occurrences"] == 1.0
    assert ndc_stats["expected"] == 1 and ndc_stats["outcome_agreement"] == 1.0
    assert ndc_stats["outcome_agreement_occurrences"] == 1.0


def test_a_run_that_matches_no_gold_key_agrees_zero_and_reports_null_occurrences_amux_348():
    """The two granularities answer different questions and say so differently: nothing
    agreed over the expected set (0.0), and no occurrence was matched to gold at all
    (null, the zero-denominator convention)."""
    stats = measure(run([]), {"ICD10CM|E11.9": AUTO})["ICD10CM->SNOMEDCT_US"]
    assert stats["expected"] == 1
    assert stats["outcome_agreement"] == 0.0
    assert stats["outcome_agreement_occurrences"] is None
    assert stats["outcomes"] == {"missing": 1}
