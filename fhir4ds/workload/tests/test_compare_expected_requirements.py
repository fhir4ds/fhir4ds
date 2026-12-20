"""Compare the extractor with the independently written expected requirements (plan §8, AC2).

The expected files under ``fixtures/`` were written by a separate agent from
the CQL sources only and are never edited. Every disagreement they have with
the contract is adjudicated against the CQL text in
``fhir4ds-private/docs/prompts/.ai_loop/20261220-amux-308/m2_adjudication.md``;
the allowlist below restates those verdicts, and the test fails on any
disagreement the allowlist does not name and on any allowlist entry that no
longer names a disagreement.
"""

from __future__ import annotations

import dataclasses
import json
import typing as _t
from pathlib import Path

import pytest

from fhir4ds.workload import extract_workload
from fhir4ds.workload.compare import Disagreement, compare_requirements

REPO_ROOT = Path(__file__).resolve().parents[3]
QICORE = REPO_ROOT / "tests" / "data" / "ecqm-content-qicore-2025" / "input"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

MEASURES = {
    "CMS125": "CMS125FHIRBreastCancerScreening",
    "CMS50": "CMS50FHIRCRLReceiptofSpecialistReport",
}

#: verdicts the plan lets stand without a change to the extractor
ADJUDICATED_VERDICTS = frozenset({
    "expected_overreach", "not_expressible", "expected_inexact",
})


@dataclasses.dataclass(frozen=True)
class Adjudicated:
    """One allowlist entry: the disagreements it covers and the adjudication id."""

    adjudication_id: str
    verdict: str
    selector: _t.Callable[[Disagreement], bool]
    #: when set, every disagreement the selector admits must correspond to a
    #: contract gap of this reason on the same resource type, whose element is
    #: the expected path or its first unknown segment
    gap_reason: str | None = None


def _gap_path(gap: _t.Any) -> tuple[str, str] | None:
    """``(resource type, element path)`` of an ``element T.p`` gap, else ``None``."""
    kind = gap.expression_kind or ""
    if not kind.startswith("element ") or "." not in kind:
        return None
    resource_type, _, path = kind[len("element "):].partition(".")
    return resource_type, path


def _key(d: Disagreement) -> tuple[_t.Any, ...]:
    return d.key


def _missing(kind: str, resource_type: str, element_path: str | None, predicate_kind: str | None = None):
    def select(d: Disagreement) -> bool:
        if d.side != "missing" or d.key[0] != kind or d.key[1] != resource_type:
            return False
        if d.key[4] != element_path:
            return False
        return predicate_kind is None or (d.key[5] is not None and d.key[5][0] == predicate_kind)

    return select


def _misleading(key0: str, resource_type: str, element_path: str | None, *, predicate_kind: str | None = None,
                unjustified: str | None = None, library: str | None = None) -> _t.Callable[[Disagreement], bool]:
    def select(d: Disagreement) -> bool:
        if d.side != "misleading" or d.key[0] != key0 or d.key[1] != resource_type:
            return False
        if d.key[4] != element_path:
            return False
        if predicate_kind is not None and (d.key[5] is None or d.key[5][0] != predicate_kind):
            return False
        if unjustified is not None and not any(unjustified in u for u in d.unjustified):
            return False
        if library is not None and d.requirement is not None and d.requirement.source.library != library:
            return False
        return True

    return select


def _or(*selectors: _t.Callable[[Disagreement], bool]) -> _t.Callable[[Disagreement], bool]:
    return lambda d: any(s(d) for s in selectors)


PSEUDO = ("prevalenceInterval()", "medicationRequestPeriod()")

ALLOWLIST: dict[str, tuple[Adjudicated, ...]] = {
    "CMS125": (
        # A-01: `Patient.sex` is a QI-Core model element; FHIRSchemaRegistry does not
        # hold it, so plan §5.3 step 3 makes it an unknown_element gap.
        Adjudicated("A-01", "not_expressible", _or(
            _missing("element", "Patient", "sex"),
            _missing("predicate", "Patient", "sex", "comparison"),
        ), gap_reason="unknown_element"),
        # A-02: same for `Patient.ethnicity` / `Patient.race` (SDE library): the
        # gap names the first unknown segment, the expected file the whole path.
        Adjudicated("A-02", "not_expressible", _or(
            _missing("element", "Patient", "ethnicity.ombCategory"),
            _missing("element", "Patient", "ethnicity.detailed"),
            _missing("element", "Patient", "ethnicity.text"),
            _missing("element", "Patient", "race.ombCategory"),
            _missing("element", "Patient", "race.detailed"),
            _missing("element", "Patient", "race.text"),
        ), gap_reason="unknown_element"),
        # A-03: a derived interval is not a FHIR element path.
        Adjudicated("A-03", "not_expressible", lambda d: (
            d.side == "missing" and d.key[0] == "predicate" and d.key[4] in PSEUDO
        )),
        # A-04: "Hospice care [Minimum Data Set]" is a CODE in Hospice.cql:19, so
        # the expected file's value set with that oid and the contract's code
        # `45755-6` are the same requirement.
        Adjudicated("A-04", "expected_inexact", _or(
            lambda d: (_missing("terminology", "Observation", None)(d)
                       and d.key[3] is not None and str(d.key[3][1]).endswith("1003")),
            lambda d: (_misleading("terminology", "Observation", "code", library="Hospice")(d)
                       and d.key[3] is not None and d.key[3][0] == "code" and str(d.key[3][1]) == "45755-6"),
        )),
        # A-05: the expected file swaps the URLs of Status Post Left / Right Mastectomy.
        Adjudicated("A-05", "expected_inexact", lambda d: (
            d.key[0] == "terminology" and d.key[1] == "Condition" and d.key[3] is not None
            and str(d.key[3][1]).endswith(("198.12.1069", "198.12.1070"))
        )),
        # A-06: `(value as Concept) in "Frailty Device"` is one comparison; the
        # expected file labels it category on the raw choice name.
        Adjudicated("A-06", "expected_inexact", _or(
            _missing("predicate", "Observation", "value[x]", "category"),
            _misleading("predicate", "Observation", "valueConcept", predicate_kind="comparison"),
        )),
        # A-07: the expected file omits the type predicate of two implicit encounter filters.
        Adjudicated("A-07", "expected_inexact", lambda d: (
            d.side == "misleading" and d.expected is None
            and d.key[:2] == ("predicate", "Encounter") and d.key[4] == "type"
            and d.requirement is not None
            and d.requirement.source.library in ("PalliativeCare", "AdvancedIllnessandFrailty")
        )),
        # A-08: QICoreCommon's interval helpers read Patient.birthDate in their
        # Quantity branches; the expected file states it but does not list it.
        Adjudicated("A-08", "expected_inexact", _misleading(
            "element", "Patient", "birthDate", unjustified="Bilateral Mastectomy Diagnosis")),
        # A-09: same as B-03.
        Adjudicated("A-09", "expected_inexact", _misleading(
            "predicate", "Coverage", "type", predicate_kind="category")),
    ),
    "CMS50": (
        Adjudicated("B-01", "not_expressible", _or(
            _missing("element", "Patient", "sex"),
            _missing("predicate", "Patient", "sex", "comparison"),
            _missing("element", "Patient", "ethnicity.ombCategory"),
            _missing("element", "Patient", "ethnicity.detailed"),
            _missing("element", "Patient", "ethnicity.text"),
            _missing("element", "Patient", "race.ombCategory"),
            _missing("element", "Patient", "race.detailed"),
            _missing("element", "Patient", "race.text"),
        ), gap_reason="unknown_element"),
        # B-02: the ServiceRequest requirements' chain omits the definition the
        # Initial Population and the `with` join read (CMS50.cql:52 and :128);
        # only the `First Referral ...` chain is affected.
        Adjudicated("B-02", "expected_inexact", lambda d: (
            d.side == "misleading" and d.expected is not None and d.key[1] == "ServiceRequest"
            and any("First Referral" in u for u in d.unjustified)
        )),
        # B-03: `[Coverage: type in "Payer Type"]` filters Coverage.type; the
        # expected file lists the value set and the element but no predicate.
        Adjudicated("B-03", "expected_inexact", _misleading("predicate", "Coverage", "type", predicate_kind="category")),
    ),
}


def _populations(measure_file: str) -> dict[str, list[str]]:
    measure = json.loads((QICORE / "resources" / "measure" / f"{measure_file}.json").read_text())
    out: dict[str, list[str]] = {}
    for group in measure["group"]:
        for population in group["population"]:
            out.setdefault(population["code"]["coding"][0]["code"], []).append(
                population["criteria"]["expression"])
        for stratifier in group.get("stratifier", []):
            out.setdefault("stratification", []).append(stratifier["criteria"]["expression"])
    for supplemental in measure.get("supplementalData", []):
        out.setdefault("sde", []).append(supplemental["criteria"]["expression"])
    return out


def _contract(measure_file: str) -> _t.Any:
    cql_dir = QICORE / "cql"
    return extract_workload(
        (cql_dir / f"{measure_file}.cql").read_text(),
        lambda alias, version=None: (cql_dir / f"{alias}.cql").read_text()
        if (cql_dir / f"{alias}.cql").exists() else None,
        workload_id=f"http://example.org/measure/{measure_file}", workload_version="0",
        kind="measure", populations=_populations(measure_file),
    )


def _comparison(measure: str) -> _t.Any:
    if not QICORE.is_dir():
        pytest.skip("QI-Core 2025 corpus not present")
    expected = json.loads((FIXTURES / f"expected_{measure.lower()}.json").read_text())
    assert expected["review"] == "agent"
    return compare_requirements(_contract(MEASURES[measure]), expected)


def test_expected_files_are_the_independent_reading():
    for name in ("expected_cms125.json", "expected_cms50.json"):
        expected = json.loads((FIXTURES / name).read_text())
        assert expected["review"] == "agent"
        assert expected["written_by"].startswith("independent agent pass")


@pytest.mark.parametrize("measure", sorted(MEASURES))
def test_every_disagreement_is_adjudicated(measure: str):
    comparison = _comparison(measure)
    allowlist = ALLOWLIST[measure]
    uncovered = []
    hits = {entry.adjudication_id: 0 for entry in allowlist}
    for disagreement in [*comparison.missing, *comparison.misleading]:
        matched = [entry for entry in allowlist if entry.selector(disagreement)]
        if not matched:
            uncovered.append(disagreement.identifier())
        for entry in matched:
            assert entry.verdict in ADJUDICATED_VERDICTS, entry.adjudication_id
            hits[entry.adjudication_id] += 1
    assert not uncovered, "unadjudicated disagreements:\n" + "\n".join(uncovered)
    stale = [key for key, count in hits.items() if count == 0]
    assert not stale, f"allowlist entries that no longer name a disagreement: {stale}"


@pytest.mark.parametrize("measure", sorted(MEASURES))
def test_everything_the_populations_reach_is_justified(measure: str):
    """Nothing outside the allowlist is misleading, and the gaps are visible."""
    comparison = _comparison(measure)
    contract = _contract(MEASURES[measure])
    allowlist = ALLOWLIST[measure]
    for disagreement in comparison.misleading:
        assert any(entry.selector(disagreement) for entry in allowlist), disagreement.identifier()
    # INV-8: what the expected files cannot get from the contract is a gap with a reason
    for disagreement in comparison.missing:
        entries = [entry for entry in allowlist if entry.selector(disagreement)]
        assert entries, disagreement.identifier()
        for entry in entries:
            if entry.gap_reason is not None:
                assert _has_gap(contract, entry.gap_reason, disagreement), (
                    f"{entry.adjudication_id}: no {entry.gap_reason} gap for {disagreement.identifier()}"
                )
    assert comparison.unreached == [] or measure == "CMS50"
    assert all(r.kind.value == "context" for r in comparison.outside_format)
    assert contract.gaps, "a real measure must surface what it could not express"


def _has_gap(contract: _t.Any, reason: str, disagreement: Disagreement) -> bool:
    """A gap of ``reason`` on the disagreement's resource type whose element is
    the expected path or its first unknown segment (``Patient.ethnicity`` for
    ``ethnicity.ombCategory``)."""
    path = disagreement.key[4]
    if path is None:
        return False
    return any(
        gap.reason.value == reason and _gap_path(gap) is not None
        and _gap_path(gap)[0] == disagreement.key[1]
        and path.startswith(_gap_path(gap)[1])  # type: ignore[index]
        for gap in contract.gaps
    )


def test_compare_helper_semantics_on_small_examples():
    from .test_extract_workload_contract import extract

    contract = extract(
        'define "Pop": [Encounter: type in "Office Visit"] E where E.status = \'finished\'\n'
        'define "Other": [Procedure] P',
        kind="measure", populations={"initial-population": "Pop"},
    )
    dependency = [{"definitions": ["Pop"], "populations": ["initial-population"]}]
    expected = {
        "measure": "X",
        "requirements": [
            {"kind": "resource", "resource_type": "Encounter", "profile": None, "terminology": None,
             "element_path": None, "predicate": None, "dependency": dependency},
            {"kind": "element", "resource_type": "Encounter", "profile": None,
             "terminology": {"kind": "valueset", "name": "Office Visit", "url": "http://x/vs-office",
                             "code": None, "system": None},
             "element_path": "type", "predicate": None, "dependency": dependency},
            {"kind": "predicate", "resource_type": "Encounter", "profile": None, "terminology": None,
             "element_path": "status", "predicate": {"element_path": "status", "kind": "status",
                                                     "operator": "=", "value": "'finished'"},
             "dependency": dependency},
            {"kind": "element", "resource_type": "Encounter", "profile": None, "terminology": None,
             "element_path": "period", "predicate": None, "dependency": dependency},
                    {"kind": "element", "resource_type": "Encounter", "profile": None, "terminology": None,
             "element_path": "class", "predicate": None,
             "dependency": [{"definitions": ["Pop"], "populations": ["numerator"]}]},
            # the encounter status, claimed for a population the measure does not have
            {"kind": "element", "resource_type": "Encounter", "profile": None, "terminology": None,
             "element_path": "status", "predicate": None,
             "dependency": [{"definitions": ["Pop"], "populations": ["numerator"]}]},
        ],
    }
    comparison = compare_requirements(contract, expected)
    assert sorted(m.key[0] for m in comparison.correct) == ["element", "predicate", "resource"]
    assert [d.key[4] for d in comparison.missing] == ["period", "class"]
    # the status element is reached from the initial population, not from the
    # numerator; the retrieve's type predicate and its terminology requirement
    # are not listed at all (the file keeps the value set inside the element)
    assert sorted((d.key[0], d.key[4]) for d in comparison.misleading) == [
        ("element", "status"), ("predicate", "type"), ("terminology", "type")]
    flagged = [d for d in comparison.misleading if d.key[0] == "element"][0]
    assert flagged.expected is not None and flagged.unjustified == ("initial-population: Pop",)
    assert all(d.expected is None and d.unjustified == () for d in comparison.misleading if d.key[0] != "element")
    assert [r.resource_type for r in comparison.unreached] == ["Procedure"]
    assert [r.kind.value for r in comparison.outside_format] == ["context"]
    assert comparison.summary() == {
        "expected_total": 6, "correct": 3, "missing": 2, "misleading": 3,
        "unreached": len(comparison.unreached), "outside_format": 1,
    }


def test_pseudo_path_is_never_matched():
    from fhir4ds.workload.compare import is_pseudo_path

    assert is_pseudo_path("prevalenceInterval()")
    assert not is_pseudo_path("hospitalization.dischargeDisposition")
