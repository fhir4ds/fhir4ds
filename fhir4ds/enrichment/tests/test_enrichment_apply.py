"""Applying answers to resources: the invariants of design §5.4 (no medterm4ds needed)."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest

from fhir4ds.cql.loader.autocoding_extension import is_autocoded, parse_autocoding_extension
from fhir4ds.enrichment.apply import apply_enrichment, enrich_resources
from fhir4ds.enrichment.collect import collect_codings, concept_at
from fhir4ds.enrichment.contract import EnrichedCoding, EnrichedTarget, EnrichmentContractError
from fhir4ds.enrichment.findings import neutral_findings, to_claims_findings, to_piqi_findings
from fhir4ds.enrichment.provenance import ENRICHMENT_EXTENSION_URL, has_enrichment
from fhir4ds.enrichment.records import EnrichmentRun
from fhir4ds.enrichment.service import EnrichmentUnavailable, enrich_tuples

from .test_enrichment_contract import DIGEST, RELEASE, wire

SNOMED = "http://snomed.info/sct"
ICD = "http://hl7.org/fhir/sid/icd-10-cm"
NDC = "http://hl7.org/fhir/sid/ndc"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"


def target(
    source="SNOMEDCT_US", code="44054006", uri=SNOMED, relationship="equivalent", **overrides
):
    fields = {
        "source": source,
        "code": code,
        "display": f"display {code}",
        "system_uri": uri,
        "relationship": relationship,
        "fhir_equivalence": {"related-to": "relatedto"}.get(relationship, "equivalent"),
        "match_type": "same_cui",
        "provenance": {"strategy": "same_cui", "steps": [{"op": "input"}]},
    }
    fields.update(overrides)
    return EnrichedTarget(**fields)


def answer(system, code, outcome, targets=(), findings=(), version=None, release=RELEASE,
           release_verification="unverified"):
    return EnrichedCoding(
        system=system,
        code=code,
        declared_version=version,
        outcome=outcome,
        canonical_display=None if outcome in ("unresolved", "invalid_code") else "a display",
        targets=tuple(targets),
        terminology_release=release,
        contract_version="1.0.0",
        findings=tuple(findings),
        policy_digest=DIGEST,
        release_verification=release_verification,
    )


def condition(code="E11.9", system=ICD, **coding_extra):
    return {
        "resourceType": "Condition",
        "id": "c1",
        "code": {"coding": [dict({"system": system, "code": code}, **coding_extra)]},
    }


EOB = {
    "resourceType": "ExplanationOfBenefit",
    "id": "eob1",
    "item": [
        {"productOrService": {"coding": [{"system": NDC, "code": "00093-7267-10"}]}},
        {
            "productOrService": {
                "coding": [{"system": "http://www.ama-assn.org/go/cpt", "code": "99213"}]
            }
        },
    ],
    "diagnosis": [{"diagnosisCodeableConcept": {"coding": [{"system": ICD, "code": "Z99.999"}]}}],
}


# -- collecting -------------------------------------------------------------


def test_codings_are_collected_under_the_catalogue_with_their_locations():
    resources = [condition(), EOB, {"resourceType": "Patient", "id": "p"}]
    refs = collect_codings(resources)
    assert [(r.path, r.system, r.code, r.version) for r in refs] == [
        ("code.coding[0]", ICD, "E11.9", None),
        ("item[0].productOrService.coding[0]", NDC, "00093-7267-10", None),
        ("item[1].productOrService.coding[0]", "http://www.ama-assn.org/go/cpt", "99213", None),
        ("diagnosis[0].diagnosisCodeableConcept.coding[0]", ICD, "Z99.999", None),
    ]
    assert refs[1].resource_ref == "ExplanationOfBenefit/eob1"
    assert concept_at(EOB, refs[1].path) is EOB["item"][0]["productOrService"]


def test_enriched_and_incomplete_codings_are_not_source():
    resources = [
        condition(),
        {
            "resourceType": "Observation",
            "code": {
                "coding": [
                    {"system": "http://loinc.org"},
                    {"code": "x"},
                    {"system": "http://loinc.org", "code": "x"},
                ]
            },
        },
    ]
    apply_enrichment(
        resources,
        [
            answer(ICD, "E11.9", "auto_enriched", [target()]),
            answer("http://loinc.org", "x", "validated"),
        ],
    )
    assert [r.key for r in collect_codings(resources)] == [
        (ICD, "E11.9", None),
        ("http://loinc.org", "x", None),
    ]


# -- applying ---------------------------------------------------------------


def test_only_auto_enriched_adds_a_coding_and_the_source_is_untouched():
    resources = [copy.deepcopy(EOB)]
    before = copy.deepcopy(resources)
    run = apply_enrichment(
        resources,
        [
            answer(NDC, "00093-7267-10", "auto_enriched", [target("RXNORM", "6809", RXNORM)]),
            answer(
                "http://www.ama-assn.org/go/cpt", "99213", "inactive", findings=("code_replaced",)
            ),
            answer(ICD, "Z99.999", "unresolved", findings=("no_mapping_targets",)),
        ],
    )
    assert run.applied == 1
    first = resources[0]["item"][0]["productOrService"]["coding"]
    assert len(first) == 2 and first[0] == before[0]["item"][0]["productOrService"]["coding"][0]
    assert (first[1]["system"], first[1]["code"]) == (RXNORM, "6809")
    added = first[1]
    assert added["userSelected"] is False and added["display"] == "display 6809"
    assert is_autocoded(added) and has_enrichment(added)
    autocoding = parse_autocoding_extension(added)
    assert (
        autocoding["engine"],
        autocoding["engine_version"],
        autocoding["match_grade"],
        autocoding["index_version"],
        autocoding["query_system"],
    ) == ("medterm4ds", RELEASE, "exact", RELEASE, NDC)
    enrichment = next(e for e in added["extension"] if e["url"] == ENRICHMENT_EXTENSION_URL)
    fields = {
        item["url"]: next(v for k, v in item.items() if k.startswith("value"))
        for item in enrichment["extension"]
    }
    assert fields["outcome"] == "auto_enriched" and fields["relationship"] == "equivalent"
    assert fields["terminology-release"] == RELEASE and fields["policy-digest"] == DIGEST
    assert (fields["source-system"], fields["source-code"]) == (NDC, "00093-7267-10")
    assert json.loads(fields["provenance"]) == {"strategy": "same_cui", "steps": [{"op": "input"}]}
    # everything else is byte-identical
    assert resources[0]["item"][1] == before[0]["item"][1]
    assert resources[0]["diagnosis"] == before[0]["diagnosis"]
    assert [e.outcome for e in run.entries] == ["auto_enriched", "inactive", "unresolved"]
    assert run.entries[0].applied_codes == ("6809",) and run.entries[1].applied_codes == ()


@pytest.mark.parametrize(
    "outcome", ["candidate", "ambiguous", "inactive", "unresolved", "invalid_code", "validated"]
)
def test_no_other_outcome_touches_the_resource(outcome):
    resources = [condition()]
    before = copy.deepcopy(resources)
    run = apply_enrichment(
        resources, [answer(ICD, "E11.9", outcome, [target()] if outcome == "candidate" else ())]
    )
    assert resources == before and run.applied == 0


def test_a_second_run_adds_nothing_and_a_new_release_adds_a_distinguishable_coding():
    resources = [condition()]
    apply_enrichment(resources, [answer(ICD, "E11.9", "auto_enriched", [target()])])
    again = apply_enrichment(resources, [answer(ICD, "E11.9", "auto_enriched", [target()])])
    assert again.applied == 0 and len(resources[0]["code"]["coding"]) == 2
    assert again.counters()["by_outcome"] == {"auto_enriched": 1}  # the source was still asked
    newer = apply_enrichment(
        resources, [answer(ICD, "E11.9", "auto_enriched", [target()], release="2027.01.1")]
    )
    assert newer.applied == 1 and len(resources[0]["code"]["coding"]) == 3


def test_a_target_equal_to_its_source_is_not_appended():
    resources = [condition()]
    run = apply_enrichment(
        resources, [answer(ICD, "E11.9", "auto_enriched", [target(code="E11.9", uri=ICD)])]
    )
    assert run.applied == 0 and len(resources[0]["code"]["coding"]) == 1


def test_a_target_without_a_system_uri_is_never_a_coding():
    resources = [condition()]
    run = apply_enrichment(resources, [answer(ICD, "E11.9", "auto_enriched", [target(uri=None)])])
    assert run.applied == 0


def test_a_missing_or_duplicated_answer_is_a_contract_violation_and_nothing_is_applied():
    second = condition(code="Z99.999")
    second["id"] = "c2"
    resources = [condition(), second]
    before = copy.deepcopy(resources)
    with pytest.raises(EnrichmentContractError, match="no enrichment result"):
        apply_enrichment(resources, [answer(ICD, "E11.9", "auto_enriched", [target()])])
    with pytest.raises(EnrichmentContractError, match="two results"):
        apply_enrichment(resources, [answer(ICD, "E11.9", "validated")] * 2)
    assert resources == before


def test_a_declared_version_is_carried_and_yields_no_finding():
    # Decision of 2026-12-28: `terminology.version-mismatch` was removed. medterm4ds dropped
    # `declared_version_differs` on purpose (a declared code-system version and a terminology
    # release id are different kinds of id), so even an answer that still carries the name
    # yields no finding; the declaration stays on the entry.
    resources = [condition(version="2024")]
    run = apply_enrichment(
        resources,
        [answer(ICD, "E11.9", "validated", version="2024", findings=("declared_version_differs",))],
    )
    assert run.entries[0].version == "2024"
    assert run.entries[0].engine_findings == ("declared_version_differs",)
    assert neutral_findings(run) == []
    assert resources[0]["code"]["coding"] == [{"system": ICD, "code": "E11.9", "version": "2024"}]


# -- the enricher boundary ----------------------------------------------------


class FakeEnricher:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def enrich(self, inputs):
        self.calls.append(inputs)
        return [
            self.answers[(i["system"], i["code"], i["declared_source_version"])]
            | {"input": dict(i)}
            for i in inputs
        ]


def test_the_batch_is_one_call_over_distinct_tuples():
    enricher = FakeEnricher({("ICD10CM", "E11.9", None): wire(), ("NDC", "1", "v"): wire()})
    assert enrich_tuples([], enricher) == [] and enricher.calls == []
    enrich_tuples(
        [("ICD10CM", "E11.9", None), ("ICD10CM", "E11.9", None), ("NDC", "1", "v")], enricher
    )
    assert enricher.calls == [
        [
            {"system": "ICD10CM", "code": "E11.9", "declared_source_version": None},
            {"system": "NDC", "code": "1", "declared_source_version": "v"},
        ]
    ]


def test_an_incomplete_batch_answer_is_refused():
    class Short:
        def enrich(self, inputs):
            return [wire()] * (len(inputs) - 1)

    with pytest.raises(EnrichmentUnavailable, match="0 of 1"):
        enrich_tuples([("ICD10CM", "E11.9", None)], Short())


# -- findings -----------------------------------------------------------------


def full_run() -> object:
    resources = [copy.deepcopy(EOB)]
    return apply_enrichment(
        resources,
        [
            answer(NDC, "00093-7267-10", "auto_enriched", [target("RXNORM", "6809", RXNORM)]),
            answer(
                "http://www.ama-assn.org/go/cpt",
                "99213",
                "candidate",
                [
                    target(),
                    target(code="111", relationship="related-to"),
                ],
            ),
            answer(
                ICD,
                "Z99.999",
                "unresolved",
                findings=("no_mapping_targets",),
            ),
        ],
    )


def test_findings_name_the_resource_the_path_the_code_and_the_proposed_targets():
    # Removed with the finding (decision of 2026-12-28): the
    # ("terminology.version-mismatch", "diagnosis[0].diagnosisCodeableConcept.coding[0]", "LOW")
    # row that a declared version used to produce.
    findings = neutral_findings(full_run())
    assert [(f["rule"], f["path"], f["severity"]) for f in findings] == [
        ("terminology.candidate", "item[1].productOrService.coding[0]", "MEDIUM"),
        ("terminology.unresolved", "diagnosis[0].diagnosisCodeableConcept.coding[0]", "MEDIUM"),
    ]
    assert "http://hl7.org/fhir/sid/icd-10-cm Z99.999: unresolved" in findings[1]["evidence"]
    assert "SNOMEDCT_US 44054006 (equivalent)" in findings[0]["evidence"]


def test_the_claims_adapter_produces_valid_findings_never_high():
    findings = to_claims_findings(full_run(), feed="cclf")
    # every remaining rule is MEDIUM; the one LOW rule was the removed version finding
    assert {f.severity for f in findings} == {"MEDIUM"}
    assert all(f.feed == "cclf" for f in findings)
    assert findings[0].resource_ref == "ExplanationOfBenefit/eob1" and findings[0].id


def test_the_piqi_adapter_produces_the_quality_report_finding_shape():
    findings = to_piqi_findings(full_run(), feed="cclf", export_id="e1")
    assert all(len(f.finding_id) == 64 for f in findings)
    assert (
        findings[0].resource == "ExplanationOfBenefit/eob1" and findings[0].owner == "terminology"
    )
    assert json.loads(findings[1].autocoding_evidence) == {
        "system": ICD,
        "code": "Z99.999",
        "outcome": "unresolved",
    }


# -- F123-R01: request identity is the normalised lookup key ---------------------


def two_spellings():
    undotted, dotted = condition("E119"), condition("E11.9")
    dotted["id"] = "c2"
    return [undotted, dotted]


def wire_for(system, code, version=None, **overrides):
    return wire(
        input={"system": system, "code": code, "declared_source_version": version}, **overrides
    )


def test_two_spellings_of_one_code_are_one_question_and_each_entry_keeps_its_spelling():
    resources = two_spellings()
    enricher = FakeEnricher({(ICD, "E11.9", None): wire_for(ICD, "E11.9")})
    run = enrich_resources(resources, enricher)
    assert [i["code"] for i in enricher.calls[0]] == ["E11.9"], "one lookup key, one question"
    assert [(e.code, e.lookup_code, e.outcome) for e in run.entries] == [
        ("E119", "E11.9", "auto_enriched"),
        ("E11.9", None, "auto_enriched"),
    ]
    assert [r["code"]["coding"][0]["code"] for r in resources] == ["E119", "E11.9"]
    assert run.applied == 2


def test_a_batch_mixing_declared_and_undeclared_versions_is_ordered_and_answered():
    undeclared, declared, other = (
        condition("E11.9"),
        condition("E11.9", version="2024"),
        condition("I10"),
    )
    for resource, name in zip((undeclared, declared, other), ("a", "b", "c"), strict=True):
        resource["id"] = name
    keys = [(ICD, "E11.9", "2024"), (ICD, "E11.9", None), (ICD, "I10", None)]
    enricher = FakeEnricher({key: wire_for(*key) for key in keys})
    run = enrich_resources([undeclared, declared, other], enricher)
    assert [(i["code"], i["declared_source_version"]) for i in enricher.calls[0]] == [
        ("E11.9", None),
        ("E11.9", "2024"),
        ("I10", None),
    ]
    assert [(e.code, e.version) for e in run.entries] == [
        ("E11.9", None),
        ("E11.9", "2024"),
        ("I10", None),
    ]
    assert run.applied == 3


def test_without_normalisation_the_two_spellings_are_two_questions():
    resources = two_spellings()
    enricher = FakeEnricher(
        {
            (ICD, "E119", None): wire_for(ICD, "E119", outcome="unresolved", targets=[]),
            (ICD, "E11.9", None): wire_for(ICD, "E11.9"),
        }
    )
    run = enrich_resources(resources, enricher, normalize_formats=False)
    assert [e.outcome for e in run.entries] == ["unresolved", "auto_enriched"]
    assert [i["code"] for i in enricher.calls[0]] == ["E11.9", "E119"]
    assert all(e.lookup_code is None for e in run.entries)


def test_an_answer_for_a_key_nobody_asked_for_is_a_contract_violation():
    resources = two_spellings()
    before = copy.deepcopy(resources)
    enricher = FakeEnricher({(ICD, "E11.9", None): wire_for(ICD, "E11.9")})
    enricher.enrich = lambda inputs: [wire_for(ICD, "I10")]  # right count, wrong key
    with pytest.raises(EnrichmentContractError, match="no enrichment result"):
        enrich_resources(resources, enricher)
    assert resources == before


# -- F123-R02: the whole batch is validated before anything is written -----------------


def two_conditions():
    second = condition(code="Z99.999")
    second["id"] = "c2"
    return [condition(), second]


def answers(second=None):
    """A valid automatic answer for each of ``two_conditions``; ``second`` overrides one."""
    return [
        answer(ICD, "E11.9", "auto_enriched", [target(code="t-e")]),
        answer(ICD, "Z99.999", "auto_enriched", [target(code="t-z")]) if second is None else second,
    ]


def test_a_malformed_second_answer_leaves_every_resource_byte_identical():
    resources = two_conditions()
    before = copy.deepcopy(resources)
    bad = answer(ICD, "Z99.999", "auto_enriched", [target(code="x", relationship="bogus")])
    with pytest.raises(EnrichmentContractError, match="relationship"):
        apply_enrichment(resources, answers(bad))
    assert resources == before


@pytest.mark.parametrize(
    "second",
    [
        answer(ICD, "Z99.999", "auto_enriched", [target(code="x", relationship="related-to")]),
        answer(ICD, "Z99.999", "auto_enriched", [target(code="x", provenance=None)]),
        answer(ICD, "Z99.999", "auto_enriched", [target(code="x", uri="snomed.info/sct")]),
        answer(ICD, "Z99.999", "auto_enriched", [target(code="x", match_type=3)]),
    ],
    ids=[
        "relationship-outside-automatic-set",
        "no-provenance",
        "relative-system-uri",
        "non-string-match-type",
    ],
)
def test_an_inadmissible_automatic_answer_applies_nothing(second):
    resources = two_conditions()
    before = copy.deepcopy(resources)
    with pytest.raises(EnrichmentContractError):
        apply_enrichment(resources, answers(second))
    assert resources == before


def test_a_target_without_a_system_uri_is_recorded_not_applied_and_not_an_error():
    resources = [condition()]
    run = apply_enrichment(resources, [answer(ICD, "E11.9", "auto_enriched", [target(uri=None)])])
    assert run.applied == 0 and run.entries[0].outcome == "auto_enriched"


def test_a_batch_of_two_releases_or_two_digests_is_refused_before_anything_is_written():
    resources = two_conditions()
    before = copy.deepcopy(resources)
    with pytest.raises(EnrichmentContractError, match="more than one terminology release"):
        apply_enrichment(
            resources, answers(answer(ICD, "Z99.999", "validated", release="2027.01.1"))
        )
    with pytest.raises(EnrichmentContractError, match="more than one policy digest"):
        apply_enrichment(
            resources, answers(replace(answer(ICD, "Z99.999", "validated"), policy_digest="b" * 64))
        )
    assert resources == before


def test_missing_duplicate_and_extra_answers_all_apply_nothing():
    resources = two_conditions()
    before = copy.deepcopy(resources)
    good = answers()
    with pytest.raises(EnrichmentContractError, match="no enrichment result"):
        apply_enrichment(resources, good[:1])
    with pytest.raises(EnrichmentContractError, match="two results"):
        apply_enrichment(resources, [good[0], good[0], good[1]])
    with pytest.raises(EnrichmentContractError, match="without a collected coding"):
        apply_enrichment(resources, [*good, answer(ICD, "I10", "validated")])
    assert resources == before


def test_a_repeated_source_coding_in_one_concept_appends_one_derived_coding_amux_347():
    """Two identical source codings in one CodeableConcept are two occurrences of one
    request: both authored codings are preserved, the distinct normalized target is
    appended once, the audit keeps one entry per occurrence, and a rerun appends
    nothing (AMUX-347)."""
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {
                "coding": [
                    {"system": ICD, "code": "E11.9"},
                    {"system": ICD, "code": "E11.9"},
                ]
            },
        }
    ]
    before = copy.deepcopy(resources)
    run = apply_enrichment(
        resources, [answer(ICD, "E11.9", "auto_enriched", [target(uri=SNOMED, code="44054006")])]
    )
    codings = resources[0]["code"]["coding"]
    assert run.applied == 1
    # both source occurrences are preserved untouched, one derived coding appended
    assert len(codings) == 3
    assert codings[0] == codings[1] == before[0]["code"]["coding"][0]
    assert not has_enrichment(codings[0]) and not has_enrichment(codings[1])
    assert has_enrichment(codings[2])
    assert (codings[2]["system"], codings[2]["code"]) == (SNOMED, "44054006")
    # per-occurrence audit: one entry per source coding, applied on behalf of the first
    assert len(run.entries) == 2
    assert [e.applied_codes for e in run.entries] == [("44054006",), ()]
    assert all(e.outcome == "auto_enriched" for e in run.entries)
    # idempotent: a rerun (the derived coding is not source) appends nothing
    again = apply_enrichment(
        resources, [answer(ICD, "E11.9", "auto_enriched", [target(uri=SNOMED, code="44054006")])]
    )
    assert again.applied == 0 and len(resources[0]["code"]["coding"]) == 3


def test_two_distinct_sources_in_one_concept_sharing_a_target_append_it_once_amux_347():
    """The dedup scope is the containing concept: two different source codings whose
    answers carry the same target still append that target once (AMUX-347)."""
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {
                "coding": [
                    {"system": ICD, "code": "E11.9"},
                    {"system": ICD, "code": "E11.9", "version": "2024"},
                ]
            },
        }
    ]
    run = apply_enrichment(
        resources,
        [
            answer(ICD, "E11.9", "auto_enriched", [target(uri=SNOMED, code="44054006")]),
            answer(
                ICD, "E11.9", "auto_enriched", [target(uri=SNOMED, code="44054006")], version="2024"
            ),
        ],
    )
    codings = resources[0]["code"]["coding"]
    assert run.applied == 1 and len(codings) == 3
    assert has_enrichment(codings[2]) and (codings[2]["code"]) == "44054006"


def test_a_candidate_only_answer_for_repeated_sources_appends_nothing_amux_347():
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {
                "coding": [
                    {"system": ICD, "code": "E11.9"},
                    {"system": ICD, "code": "E11.9"},
                ]
            },
        }
    ]
    before = copy.deepcopy(resources)
    run = apply_enrichment(
        resources, [answer(ICD, "E11.9", "candidate", [target(uri=SNOMED, code="44054006")])]
    )
    assert run.applied == 0 and resources == before
    assert len(run.entries) == 2


def test_the_automatic_relationship_set_is_an_explicit_parameter():
    resources = [condition()]
    before = copy.deepcopy(resources)
    related = [target(code="x", relationship="related-to")]
    with pytest.raises(EnrichmentContractError, match="outside the automatic set"):
        apply_enrichment(resources, [answer(ICD, "E11.9", "auto_enriched", related)])
    assert resources == before
    run = apply_enrichment(
        resources,
        [answer(ICD, "E11.9", "auto_enriched", related)],
        automatic_relationships={"equivalent", "related-to"},
    )
    assert run.applied == 1


# -- AMUX-349: release verification on the apply and run-record surface ----------


def test_a_manifest_mismatch_batch_is_refused_before_anything_is_written_amux_349():
    """A release whose manifest names a different release is a known-wrong release
    label: applying codings whose provenance would record it is refused by default,
    before any resource is touched; the refusal set is an explicit parameter."""
    resources = [condition()]
    before = copy.deepcopy(resources)
    mismatch = [answer(ICD, "E11.9", "auto_enriched", [target()], release_verification="manifest_mismatch")]
    with pytest.raises(EnrichmentContractError, match="manifest_mismatch"):
        apply_enrichment(resources, mismatch)
    assert resources == before
    run = apply_enrichment(resources, mismatch, refused_verifications=())
    assert run.applied == 1 and run.release_verification == "manifest_mismatch"


def test_a_batch_mixed_on_release_verification_is_refused_amux_349():
    """One engine call has one manifest state: answers mixing verification states are
    as incoherent as two releases and are refused before anything is written."""
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {"coding": [{"system": ICD, "code": "E11.9"}]},
        },
        {
            "resourceType": "Condition",
            "id": "c2",
            "code": {"coding": [{"system": ICD, "code": "I10"}]},
        },
    ]
    before = copy.deepcopy(resources)
    answers = [
        answer(ICD, "E11.9", "validated", release_verification="manifest_verified"),
        answer(ICD, "I10", "validated"),
    ]
    with pytest.raises(EnrichmentContractError, match="release verification"):
        apply_enrichment(resources, answers)
    assert resources == before


def test_the_run_record_carries_release_verification_and_replays_amux_349():
    resources = [condition()]
    run = apply_enrichment(
        resources,
        [answer(ICD, "E11.9", "auto_enriched", [target()], release_verification="manifest_verified")],
    )
    assert run.release_verification == "manifest_verified"
    payload = run.to_dict()
    assert payload["release_verification"] == "manifest_verified"
    replayed = EnrichmentRun.from_dict(json.loads(json.dumps(payload)))
    assert replayed.release_verification == "manifest_verified" and replayed == run


def test_an_unknown_refused_verification_state_is_a_usage_error_amux_349():
    resources = [condition()]
    with pytest.raises(ValueError, match="refused_verifications"):
        apply_enrichment(
            resources, [answer(ICD, "E11.9", "validated")], refused_verifications=("nonsense",)
        )
