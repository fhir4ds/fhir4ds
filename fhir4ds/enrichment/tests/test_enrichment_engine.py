"""End to end through medterm4ds on the synthetic terminology database (AMUX-315).

These tests need medterm4ds with the enrichment service (0.0.18+, PR fhir4ds/medterm4ds#35);
they skip, and say so, when it is not installed.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

pytest.importorskip(
    "medterm4ds.services.enrichment",
    reason="medterm4ds with the enrichment service is not installed",
)


from fhir4ds.cli.main import main
from fhir4ds.cql.loader.autocoding_extension import is_autocoded
from fhir4ds.enrichment.apply import enrich_resources
from fhir4ds.enrichment.compare import compare_runs
from fhir4ds.enrichment.concept_map import build_concept_map
from fhir4ds.enrichment.findings import neutral_findings
from fhir4ds.enrichment.records import EnrichmentRun
from fhir4ds.enrichment.service import MedtermEnricher, open_terminology_engine

from . import terminology_fixture as tf

ICD = "http://hl7.org/fhir/sid/icd-10-cm"
NDC = "http://hl7.org/fhir/sid/ndc"
CPT = "http://www.ama-assn.org/go/cpt"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
SNOMED = "http://snomed.info/sct"


@pytest.fixture()
def terminology_db(tmp_path):
    return tf.build_terminology_db(tmp_path / "terminology.duckdb")


def _resources():
    return [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {"coding": [{"system": ICD, "code": tf.ICD_AUTO}]},
        },
        {
            "resourceType": "Condition",
            "id": "c2",
            "code": {"coding": [{"system": ICD, "code": tf.ICD_UNKNOWN}]},
        },
        {
            "resourceType": "MedicationRequest",
            "id": "mr1",
            "medicationCodeableConcept": {
                "coding": [{"system": NDC, "code": tf.NDC_METFORMIN_850}]
            },
        },
        {
            "resourceType": "ExplanationOfBenefit",
            "id": "eob1",
            "item": [
                {"productOrService": {"coding": [{"system": CPT, "code": tf.CPT_INACTIVE}]}},
                {"productOrService": {"coding": [{"system": NDC, "code": tf.NDC_METFORMIN_500}]}},
            ],
        },
    ]


def test_every_outcome_class_is_handled_according_to_the_design(terminology_db):
    resources = _resources()
    before = copy.deepcopy(resources)
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    by_ref = {e.resource_ref: e for e in run.entries}
    assert {ref: e.outcome for ref, e in by_ref.items() if ref != "ExplanationOfBenefit/eob1"} == {
        "Condition/c1": "auto_enriched",
        "Condition/c2": "unresolved",
        "MedicationRequest/mr1": "auto_enriched",
    }
    outcomes = {
        (e.path, e.outcome) for e in run.entries if e.resource_ref == "ExplanationOfBenefit/eob1"
    }
    assert outcomes == {
        ("item[0].productOrService.coding[0]", "inactive"),
        ("item[1].productOrService.coding[0]", "auto_enriched"),
    }
    # sources byte-identical
    for original, enriched in zip(before, resources, strict=True):
        for field in ("code", "medicationCodeableConcept"):
            if field in original:
                assert enriched[field]["coding"][0] == original[field]["coding"][0]
        for a, b in zip(original.get("item", []), enriched.get("item", []), strict=True):
            assert b["productOrService"]["coding"][0] == a["productOrService"]["coding"][0]
    added = resources[0]["code"]["coding"][1]
    assert (added["system"], added["code"]) == (SNOMED, tf.SNOMED_TARGET) and is_autocoded(added)
    assert run.counters()["by_outcome"] == {"auto_enriched": 3, "inactive": 1, "unresolved": 1}
    assert run.terminology_release and run.policy_digest and run.contract_version == "1.0.0"
    assert {f["rule"] for f in neutral_findings(run)} == {
        "terminology.inactive",
        "terminology.unresolved",
    }


def test_a_declared_version_mismatch_is_a_finding_never_a_substitution(terminology_db):
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {"coding": [{"system": ICD, "code": tf.ICD_AUTO, "version": "2024"}]},
        }
    ]
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    (entry,) = run.entries
    assert entry.outcome == "auto_enriched" and entry.applied_codes == (tf.SNOMED_TARGET,)
    rules = [f["rule"] for f in neutral_findings(run)]
    assert rules == ["terminology.version-mismatch"]


def test_an_ambiguous_ndc_is_never_automatic(terminology_db):
    tf.build_terminology_db(
        terminology_db, extra_ndcs=[(tf.RXNORM_850, "RXNORM", "NDC", "00093726710")]
    )
    resources = [
        {
            "resourceType": "MedicationRequest",
            "id": "mr1",
            "medicationCodeableConcept": {
                "coding": [{"system": NDC, "code": tf.NDC_METFORMIN_500}]
            },
        }
    ]
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    assert run.entries[0].outcome == "ambiguous" and run.applied == 0
    assert len(resources[0]["medicationCodeableConcept"]["coding"]) == 1


def test_repeated_runs_add_nothing_and_the_record_round_trips(terminology_db):
    resources = _resources()
    enricher = MedtermEnricher(open_terminology_engine(str(terminology_db)))
    first = enrich_resources(resources, enricher)
    snapshot = copy.deepcopy(resources)
    second = enrich_resources(resources, enricher)
    assert second.applied == 0 and resources == snapshot
    assert EnrichmentRun.from_dict(json.loads(json.dumps(first.to_dict()))) == first
    report = compare_runs(first, second)
    assert report["totals"]["unchanged"] == len(first.entries) and not report["release_changed"]


def test_the_concept_map_carries_pairs_equivalence_and_the_release(terminology_db):
    run = enrich_resources(
        _resources(), MedtermEnricher(open_terminology_engine(str(terminology_db)))
    )
    concept_map = build_concept_map(run)
    assert (
        concept_map["resourceType"] == "ConceptMap"
        and concept_map["version"] == run.terminology_release
    )
    groups = {(g["source"], g["target"]): g for g in concept_map["group"]}
    assert set(groups) == {(ICD, SNOMED), (NDC, RXNORM)}
    snomed = groups[(ICD, SNOMED)]["element"]
    assert [(e["code"], e["target"][0]["code"], e["target"][0]["equivalence"]) for e in snomed] == [
        (tf.ICD_AUTO, tf.SNOMED_TARGET, "equivalent")
    ]
    assert {e["code"] for e in groups[(NDC, RXNORM)]["element"]} == {
        tf.NDC_METFORMIN_500,
        tf.NDC_METFORMIN_850,
    }


def test_an_unformatted_claims_code_is_not_resolved_by_the_engine(terminology_db):
    """Measured: CCLF-style ``E119`` does not join the dotted ICD-10-CM atom."""
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {"coding": [{"system": ICD, "code": "E119"}]},
        }
    ]
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    assert run.entries[0].outcome == "unresolved" and run.applied == 0


# -- the CLIs, end to end -------------------------------------------------------


def test_enrich_run_writes_the_four_artifacts(tmp_path, terminology_db, capsys):

    source = tmp_path / "in.ndjson"
    source.write_text("\n".join(json.dumps(r) for r in _resources()) + "\n", encoding="utf-8")
    out = tmp_path / "out"
    assert (
        main(
            [
                "enrich",
                "run",
                "--input",
                str(source),
                "--terminology-db",
                str(terminology_db),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["applied"] == 3 and summary["by_outcome"]["inactive"] == 1
    assert sorted(p.name for p in out.iterdir()) == [
        "conceptmap.json",
        "enriched.ndjson",
        "enrichment_run.json",
        "findings.json",
    ]
    enriched = [json.loads(line) for line in (out / "enriched.ndjson").read_text().splitlines()]
    assert len(enriched[0]["code"]["coding"]) == 2
    assert json.loads((out / "conceptmap.json").read_text())["version"]
    findings = json.loads((out / "findings.json").read_text())["findings"]
    assert {f["rule"] for f in findings} == {"terminology.inactive", "terminology.unresolved"}


def test_enrich_run_accepts_a_bundle(tmp_path, terminology_db):
    bundle = tmp_path / "bundle.json"
    bundle.write_text(
        json.dumps(
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [{"resource": r} for r in _resources()[:1]],
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "enrich",
                "run",
                "--input",
                str(bundle),
                "--terminology-db",
                str(terminology_db),
                "--out",
                str(tmp_path / "o"),
            ]
        )
        == 0
    )
    assert (tmp_path / "o" / "enriched.ndjson").is_file()


def _claims_mapping(tmp_path, *, dotted: bool) -> str:
    from fhir4ds.claims.tests.fixtures import mapping_dict, write_csvs

    tables = write_csvs(tmp_path / "csv")
    if dotted:
        path = Path(tables["diagnosis"])
        text = path.read_text(encoding="utf-8")
        assert "E119" in text
        path.write_text(text.replace("E119", tf.ICD_AUTO), encoding="utf-8")
    mapping = tmp_path / "mapping.json"
    mapping.write_text(
        json.dumps(mapping_dict({"type": "csv", "tables": tables})), encoding="utf-8"
    )
    return str(mapping)


def test_claims_convert_enrich_preserves_source_codings_and_reports_the_rest(
    tmp_path, terminology_db
):
    out = tmp_path / "out"
    code = main(
        [
            "claims",
            "convert",
            _claims_mapping(tmp_path, dotted=False),
            "--out",
            str(out),
            "--enrich",
            "--terminology-db",
            str(terminology_db),
        ]
    )
    assert code == 0, "terminology findings are MEDIUM/LOW and never abort the conversion"
    eobs = [
        json.loads(line) for line in (out / "ExplanationOfBenefit.ndjson").read_text().splitlines()
    ]
    diagnoses = [
        d["diagnosisCodeableConcept"]["coding"] for eob in eobs for d in eob.get("diagnosis", [])
    ]
    assert sorted(codings[0]["code"] for codings in diagnoses) == ["E119", "E119", "I214"]
    assert all(
        len(codings) == 1 for codings in diagnoses
    ), "no coding was added to unformatted claims codes"
    report = json.loads((out / "conversion_report.json").read_text())
    rules = sorted({f["rule"] for f in report["findings"] if f["rule"].startswith("terminology.")})
    assert rules == ["terminology.inactive", "terminology.unresolved"]
    assert all(
        f["severity"] in ("MEDIUM", "LOW")
        for f in report["findings"]
        if f["rule"].startswith("terminology.")
    )
    run = EnrichmentRun.from_dict(json.loads((out / "enrichment_run.json").read_text()))
    assert (
        run.counters()["by_outcome"]["unresolved"] >= 2
        and run.counters().get("applied", run.applied) == 0
    )
    assert json.loads((out / "conceptmap.json").read_text())["group"] == []


def test_claims_convert_enrich_adds_a_normalized_coding_for_a_resolvable_code(
    tmp_path, terminology_db
):
    out = tmp_path / "out"
    mapping = _claims_mapping(tmp_path, dotted=True)
    plain = tmp_path / "plain"
    assert main(["claims", "convert", mapping, "--out", str(plain)]) == 0
    assert (
        main(
            [
                "claims",
                "convert",
                mapping,
                "--out",
                str(out),
                "--enrich",
                "--terminology-db",
                str(terminology_db),
            ]
        )
        == 0
    )

    def diagnoses(directory):
        eobs = [
            json.loads(line)
            for line in (directory / "ExplanationOfBenefit.ndjson").read_text().splitlines()
        ]
        return {
            eob["id"]: [
                c for d in eob.get("diagnosis", []) for c in d["diagnosisCodeableConcept"]["coding"]
            ]
            for eob in eobs
        }

    before, after = diagnoses(plain), diagnoses(out)
    added = 0
    for resource_id, codings in after.items():
        if not codings:
            continue  # pharmacy and orphan EOBs carry no diagnosis
        assert codings[0] == before[resource_id][0], "the source coding is byte-identical"
        for extra in codings[1:]:
            assert (
                is_autocoded(extra)
                and extra["system"] == SNOMED
                and extra["code"] == tf.SNOMED_TARGET
            )
            added += 1
    assert added == 2  # both versions of claim C100 carry the dotted code
    concept_map = json.loads((out / "conceptmap.json").read_text())
    assert [(g["source"], g["target"]) for g in concept_map["group"]] == [(ICD, SNOMED)]
