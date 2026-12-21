"""Applying answers to resources: the invariants of design §5.4 (no medterm4ds needed)."""

from __future__ import annotations

import copy
import json

import pytest

from fhir4ds.cql.loader.autocoding_extension import is_autocoded, parse_autocoding_extension
from fhir4ds.enrichment.apply import apply_enrichment
from fhir4ds.enrichment.collect import collect_codings, concept_at
from fhir4ds.enrichment.contract import EnrichedCoding, EnrichedTarget, EnrichmentContractError
from fhir4ds.enrichment.findings import neutral_findings, to_claims_findings, to_piqi_findings
from fhir4ds.enrichment.provenance import ENRICHMENT_EXTENSION_URL, has_enrichment
from fhir4ds.enrichment.service import EnrichmentUnavailable, enrich_tuples

from .test_enrichment_contract import DIGEST, RELEASE, wire

SNOMED = "http://snomed.info/sct"
ICD = "http://hl7.org/fhir/sid/icd-10-cm"
NDC = "http://hl7.org/fhir/sid/ndc"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"


def target(source="SNOMEDCT_US", code="44054006", uri=SNOMED, relationship="equivalent"):
    return EnrichedTarget(
        source=source,
        code=code,
        display=f"display {code}",
        system_uri=uri,
        relationship=relationship,
        fhir_equivalence="equivalent",
        match_type="same_cui",
        provenance={"strategy": "same_cui", "steps": [{"op": "input"}]},
    )


def answer(system, code, outcome, targets=(), findings=(), version=None, release=RELEASE):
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


def test_a_declared_version_is_sent_with_the_coding_and_mismatch_is_a_finding():
    resources = [condition(version="2024")]
    run = apply_enrichment(
        resources,
        [answer(ICD, "E11.9", "validated", version="2024", findings=("declared_version_differs",))],
    )
    assert run.entries[0].version == "2024"
    assert [f["rule"] for f in neutral_findings(run)] == ["terminology.version-mismatch"]


# -- the enricher boundary ----------------------------------------------------


class FakeEnricher:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def enrich(self, inputs):
        self.calls.append(inputs)
        return [
            self.answers[(i["system"], i["code"], i["declared_source_version"])] for i in inputs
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
                [target(), target(code="111", relationship="related-to")],
            ),
            answer(
                ICD,
                "Z99.999",
                "unresolved",
                findings=("no_mapping_targets", "declared_version_differs"),
            ),
        ],
    )


def test_findings_name_the_resource_the_path_the_code_and_the_proposed_targets():
    findings = neutral_findings(full_run())
    assert [(f["rule"], f["path"], f["severity"]) for f in findings] == [
        ("terminology.candidate", "item[1].productOrService.coding[0]", "MEDIUM"),
        ("terminology.unresolved", "diagnosis[0].diagnosisCodeableConcept.coding[0]", "MEDIUM"),
        ("terminology.version-mismatch", "diagnosis[0].diagnosisCodeableConcept.coding[0]", "LOW"),
    ]
    assert "http://hl7.org/fhir/sid/icd-10-cm Z99.999: unresolved" in findings[1]["evidence"]
    assert "SNOMEDCT_US 44054006 (equivalent)" in findings[0]["evidence"]


def test_the_claims_adapter_produces_valid_findings_never_high():
    findings = to_claims_findings(full_run(), feed="cclf")
    assert {f.severity for f in findings} == {"MEDIUM", "LOW"}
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
