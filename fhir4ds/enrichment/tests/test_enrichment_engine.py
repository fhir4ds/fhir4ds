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

# medterm4ds pulls the native ML stack: this module runs in a child process (FHIR4-103),
# and the shared pytest process must never import it.
pytestmark = pytest.mark.ml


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


def test_a_declared_version_is_carried_and_is_no_finding_or_substitution(terminology_db):
    """Decision of 2026-12-28: a differing declared version yields no finding.

    medterm4ds removed its ``declared_version_differs`` finding on purpose (a declared
    code-system version and a terminology release id are different kinds of id), and
    fhir4ds does not rebuild the comparison. The declaration is still on the entry.
    """
    source = {"system": ICD, "code": tf.ICD_AUTO, "version": "2024"}
    resources = [{"resourceType": "Condition", "id": "c1", "code": {"coding": [dict(source)]}}]
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    (entry,) = run.entries
    assert entry.outcome == "auto_enriched" and entry.version == "2024"
    assert entry.applied_codes == (tf.SNOMED_TARGET,)
    codings = resources[0]["code"]["coding"]
    assert codings[0] == source
    assert [(c["system"], c["code"]) for c in codings[1:]] == [(SNOMED, tf.SNOMED_TARGET)]
    assert [f["rule"] for f in neutral_findings(run)] == []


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
    # AMUX-349: the release label travels with its verification state.
    assert concept_map["extension"] == [
        {
            "url": "https://fhir4ds.com/fhir/StructureDefinition/"
            "terminology-release-verification",
            "valueCode": run.release_verification,
        }
    ]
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


def test_claims_spellings_are_normalised_for_lookup_and_the_source_is_kept(terminology_db):
    """``E119`` is asked for as ``E11.9``; the coding on the resource still says ``E119``."""
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "subject": {"reference": "Patient/p1"},
            "code": {"coding": [{"system": ICD, "code": "E119"}]},
        },
        {
            "resourceType": "MedicationRequest",
            "id": "mr1",
            "medicationCodeableConcept": {"coding": [{"system": NDC, "code": "0002-0821-01"}]},
        },
    ]
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    assert [e.outcome for e in run.entries] == ["auto_enriched", "auto_enriched"]
    assert [(e.code, e.lookup_code) for e in run.entries] == [
        ("E119", "E11.9"),
        ("0002-0821-01", None),
    ]
    assert resources[0]["code"]["coding"][0] == {"system": ICD, "code": "E119"}
    added = resources[0]["code"]["coding"][1]
    extension = next(e for e in added["extension"] if e["url"].endswith("terminology-enrichment"))
    fields = {
        i["url"]: next(v for k, v in i.items() if k.startswith("value"))
        for i in extension["extension"]
    }
    assert fields["source-code"] == "E119" and fields["lookup-code"] == "E11.9"
    assert run.entries[0].patient_id == "p1"


def test_normalisation_can_be_switched_off(terminology_db):
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {"coding": [{"system": ICD, "code": "E119"}]},
        }
    ]
    run = enrich_resources(
        resources,
        MedtermEnricher(open_terminology_engine(str(terminology_db))),
        normalize_formats=False,
    )
    assert run.entries[0].outcome == "unresolved" and run.entries[0].lookup_code is None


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


def test_claims_convert_enrich_normalises_claim_codes_and_reports_the_rest(
    tmp_path, terminology_db
):
    out = tmp_path / "out"
    mapping = _claims_mapping(tmp_path, dotted=False)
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
    eobs = [
        json.loads(line) for line in (out / "ExplanationOfBenefit.ndjson").read_text().splitlines()
    ]
    sources, added = [], []
    for eob in eobs:
        for where in ("diagnosis", "procedure"):
            for group in eob.get(where, []):
                for coding in group[f"{where}CodeableConcept"]["coding"]:
                    (added if is_autocoded(coding) else sources).append(
                        (coding["system"], coding["code"])
                    )
        for item in eob.get("item", []):
            for coding in item["productOrService"]["coding"]:
                (added if is_autocoded(coding) else sources).append(
                    (coding["system"], coding["code"])
                )
    assert sorted(code for _, code in sources) == sorted(
        code for _, code in _source_codes_of_plain_conversion(tmp_path, mapping)
    ), "every source coding is exactly what the plain conversion wrote"
    assert sorted(code for system, code in added if system == SNOMED) == [tf.SNOMED_TARGET] * 2
    assert [code for system, code in added if system == RXNORM] == [tf.RXNORM_850]
    report = json.loads((out / "conversion_report.json").read_text())
    terminology = [f for f in report["findings"] if f["rule"].startswith("terminology.")]
    assert {f["rule"] for f in terminology} == {"terminology.inactive", "terminology.unresolved"}
    assert {f["severity"] for f in terminology} <= {"MEDIUM", "LOW"}
    run = EnrichmentRun.from_dict(json.loads((out / "enrichment_run.json").read_text()))
    assert run.counters()["applied"] == 3 and run.counters()["by_outcome"]["inactive"] == 3
    assert {
        (g["source"], g["target"])
        for g in json.loads((out / "conceptmap.json").read_text())["group"]
    } == {(ICD, SNOMED), (NDC, RXNORM)}


def _source_codes_of_plain_conversion(tmp_path, mapping):
    plain = tmp_path / "plain"
    assert main(["claims", "convert", mapping, "--out", str(plain), "--no-normalize-formats"]) == 0
    eobs = [
        json.loads(line)
        for line in (plain / "ExplanationOfBenefit.ndjson").read_text().splitlines()
    ]
    codes = []
    for eob in eobs:
        for where in ("diagnosis", "procedure"):
            for group in eob.get(where, []):
                codes += [
                    (c["system"], c["code"]) for c in group[f"{where}CodeableConcept"]["coding"]
                ]
        for item in eob.get("item", []):
            codes += [(c["system"], c["code"]) for c in item["productOrService"]["coding"]]
    return codes


def test_claims_convert_enrich_adds_a_normalized_coding_for_an_already_dotted_code(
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
    assert (ICD, SNOMED) in {(g["source"], g["target"]) for g in concept_map["group"]}


def test_a_policy_file_decides_what_is_automatic(tmp_path, terminology_db):
    """The same coding, a policy that makes its pair candidates-only: nothing is applied."""
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "catalogue": [
                    {"source": "NDC", "target": "RXNORM", "mode": "automatic"},
                    {"source": "ICD10CM", "target": "SNOMEDCT_US", "mode": "candidates_only"},
                ]
            }
        ),
        encoding="utf-8",
    )
    source = tmp_path / "in.ndjson"
    source.write_text(json.dumps(_resources()[0]) + "\n", encoding="utf-8")
    for name, extra, applied in (
        ("default", [], 1),
        ("candidates-only", ["--policy", str(policy)], 0),
    ):
        out = tmp_path / name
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
                    *extra,
                ]
            )
            == 0
        )
        run = EnrichmentRun.from_dict(json.loads((out / "enrichment_run.json").read_text()))
        assert run.applied == applied, name
        assert run.entries[0].outcome == ("auto_enriched" if applied else "candidate")


def test_a_database_that_is_not_a_terminology_database_is_an_explicit_error(tmp_path, capsys):
    import duckdb

    empty = tmp_path / "empty.duckdb"
    duckdb.connect(str(empty)).close()
    source = tmp_path / "in.ndjson"
    source.write_text(json.dumps(_resources()[0]) + "\n", encoding="utf-8")
    assert (
        main(
            [
                "enrich",
                "run",
                "--input",
                str(source),
                "--terminology-db",
                str(empty),
                "--out",
                str(tmp_path / "o"),
            ]
        )
        == 2  # invalid command-line/config input exits 2 (documented exit-code table)
    )
    assert "is not a medterm4ds terminology database" in capsys.readouterr().err


def test_the_claims_stage_honours_the_normalisation_switch(tmp_path, terminology_db):
    out = tmp_path / "out"
    mapping = _claims_mapping(tmp_path, dotted=False)
    assert (
        main(
            [
                "claims",
                "convert",
                mapping,
                "--out",
                str(out),
                "--enrich",
                "--no-normalize-formats",
                "--terminology-db",
                str(terminology_db),
            ]
        )
        == 0
    )
    run = EnrichmentRun.from_dict(json.loads((out / "enrichment_run.json").read_text()))
    # without normalisation only the NDC resolves (the engine normalises NDCs itself)
    assert run.applied == 1 and all(e.lookup_code is None for e in run.entries)


# -- review pr123-pr35: F123-R01/R03/R04/R06/R07 through the real engine and CLIs --------


def test_dotted_and_undotted_spellings_and_a_declared_version_in_one_batch(terminology_db):
    """The review's cases: one lookup key per normalised code, versions ordered without a TypeError."""
    resources = [
        {
            "resourceType": "Condition",
            "id": "a",
            "code": {"coding": [{"system": ICD, "code": "E119"}]},
        },
        {
            "resourceType": "Condition",
            "id": "b",
            "code": {"coding": [{"system": ICD, "code": tf.ICD_AUTO}]},
        },
        {
            "resourceType": "Condition",
            "id": "c",
            "code": {"coding": [{"system": ICD, "code": tf.ICD_AUTO, "version": "2024"}]},
        },
    ]
    run = enrich_resources(resources, MedtermEnricher(open_terminology_engine(str(terminology_db))))
    assert [(e.code, e.version, e.outcome) for e in run.entries] == [
        ("E119", None, "auto_enriched"),
        (tf.ICD_AUTO, None, "auto_enriched"),
        (tf.ICD_AUTO, "2024", "auto_enriched"),
    ]
    assert run.applied == 3
    assert resources[0]["code"]["coding"][0]["code"] == "E119"


def _run_input(tmp_path, resources, out, terminology_db, *extra):
    source = tmp_path / "in.ndjson"
    source.write_text("".join(json.dumps(r) + "\n" for r in resources), encoding="utf-8")
    return main(
        [
            "enrich",
            "run",
            "--input",
            str(source),
            "--terminology-db",
            str(terminology_db),
            "--out",
            str(out),
            *extra,
        ]
    )


def test_enrich_run_writes_private_artifacts_under_a_permissive_umask(tmp_path, terminology_db):
    import os
    import stat

    out = tmp_path / "out"
    out.mkdir()
    os.chmod(out, 0o755)
    (out / "enriched.ndjson").write_text("stale", encoding="utf-8")
    os.chmod(out / "enriched.ndjson", 0o644)
    previous = os.umask(0o022)
    try:
        assert _run_input(tmp_path, _resources()[:1], out, terminology_db) == 0
        assert os.umask(0o022) == 0o022, "the caller's umask is restored"
    finally:
        os.umask(previous)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for name in ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json"):
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600, name
    assert json.loads((out / "enriched.ndjson").read_text())["id"] == "c1"


def test_enrich_run_reads_a_pretty_printed_bundle(tmp_path, terminology_db):
    bundle = tmp_path / "bundle.json"
    bundle.write_text(
        json.dumps(
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [{"resource": _resources()[0]}],
            },
            indent=4,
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


def test_a_malformed_line_late_in_the_input_publishes_nothing(tmp_path, terminology_db, capsys):
    source = tmp_path / "in.ndjson"
    source.write_text(
        "".join(json.dumps(_resources()[0]) + "\n" for _ in range(20)) + "{not json\n",
        encoding="utf-8",
    )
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
        == 2
    )
    assert "line 21 is not JSON" in capsys.readouterr().err
    assert not out.exists()


def test_an_invalid_policy_stops_before_any_output(tmp_path, terminology_db, capsys):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"automatic_max_target": 1}), encoding="utf-8")
    out = tmp_path / "out"
    assert _run_input(tmp_path, _resources()[:1], out, terminology_db, "--policy", str(policy)) == 2
    assert "automatic_max_target" in capsys.readouterr().err
    assert not out.exists()
    mapping = _claims_mapping(tmp_path / "claims", dotted=False)
    claims_out = tmp_path / "claims-out"
    assert (
        main(
            [
                "claims",
                "convert",
                mapping,
                "--out",
                str(claims_out),
                "--enrich",
                "--terminology-db",
                str(terminology_db),
                "--enrich-policy",
                str(policy),
            ]
        )
        == 2  # invalid command-line/config input exits 2 (documented exit-code table)
    )
    assert "invalid enrichment policy" in capsys.readouterr().err
    assert not claims_out.exists()


def test_a_plain_conversion_removes_the_previous_enriched_runs_artifacts(tmp_path, terminology_db):
    out = tmp_path / "out"
    mapping = _claims_mapping(tmp_path, dotted=False)
    enriched = ["--enrich", "--terminology-db", str(terminology_db)]
    assert main(["claims", "convert", mapping, "--out", str(out), *enriched]) == 0
    run = EnrichmentRun.from_dict(json.loads((out / "enrichment_run.json").read_text()))
    concept_map = json.loads((out / "conceptmap.json").read_text())
    # one publication: the ConceptMap and the resources name the same run
    assert concept_map["version"] == run.terminology_release
    assert {e["code"] for g in concept_map["group"] for e in g["element"]} <= {
        e.code for e in run.entries if e.outcome == "auto_enriched"
    }
    assert main(["claims", "convert", mapping, "--out", str(out)]) == 0
    assert (out / "conversion_report.json").is_file()
    assert not (out / "enrichment_run.json").exists() and not (out / "conceptmap.json").exists()


def test_a_failed_claims_publication_restores_the_previous_enriched_artifacts(
    tmp_path, terminology_db, monkeypatch
):
    from fhir4ds.claims import cli as claims_cli

    out = tmp_path / "out"
    mapping = _claims_mapping(tmp_path, dotted=False)
    enriched = ["--enrich", "--terminology-db", str(terminology_db)]
    assert main(["claims", "convert", mapping, "--out", str(out), *enriched]) == 0
    prior = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    replace = claims_cli.os.replace
    failed = False

    def inject(source, target):
        nonlocal failed
        if not failed and str(target).endswith("conceptmap.json"):
            failed = True
            raise OSError("injected failure")
        return replace(source, target)

    monkeypatch.setattr(claims_cli.os, "replace", inject)
    assert main(["claims", "convert", mapping, "--out", str(out), *enriched]) == 1
    assert failed
    assert {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()} == prior


def test_a_destination_that_is_not_a_regular_file_changes_nothing(tmp_path, terminology_db):
    out = tmp_path / "out"
    out.mkdir()
    (out / "conceptmap.json").mkdir()
    mapping = _claims_mapping(tmp_path, dotted=False)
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
        == 2  # invalid command-line/config input exits 2 (documented exit-code table)
    )
    assert sorted(p.name for p in out.iterdir()) == ["conceptmap.json"]


def test_the_output_may_not_alias_the_terminology_database_or_the_policy(tmp_path, terminology_db):
    out = tmp_path / "out"
    out.mkdir()
    policy = out / "conceptmap.json"
    policy.write_text(json.dumps({}), encoding="utf-8")
    mapping = _claims_mapping(tmp_path, dotted=False)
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
                "--enrich-policy",
                str(policy),
            ]
        )
        == 2  # invalid command-line/config input exits 2 (documented exit-code table)
    )
    assert policy.read_text() == "{}"


# -- matching strategies (WP-69) ------------------------------------------------


def _hierarchy_db(path):
    """The synthetic database plus one SNOMED CT hierarchy: DM2 is-a diabetes mellitus."""
    return tf.build_terminology_db(
        path,
        extra_atoms=[
            (
                "73211009",
                "PT",
                "Diabetes mellitus (disorder)",
                "A73211009",
                "N",
                "SNOMEDCT_US",
                "C0010010",
            )
        ],
        extra_edges=[
            ("A44054006", "A73211009", "inverse_isa", "PAR"),
            ("A73211009", "A44054006", "isa", "CHD"),
        ],
    )


def test_hierarchy_candidates_come_from_the_engine_and_nothing_is_applied(tmp_path):
    from fhir4ds.enrichment.normalize import policy_from_dict
    from fhir4ds.enrichment.service import MedtermStrategyEngine

    engine = open_terminology_engine(str(_hierarchy_db(tmp_path / "t.duckdb")))
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {
                "coding": [{"system": ICD, "code": tf.ICD_AUTO, "display": "Type 2 diabetes"}]
            },
        }
    ]
    policy = {
        "catalogue": [
            {
                "source": "ICD10CM",
                "target": "SNOMEDCT_US",
                "mode": "candidates_only",
                "strategies": [{"kind": "umls_hierarchy"}],
            }
        ]
    }
    before = copy.deepcopy(resources[0]["code"]["coding"][0])
    enricher = MedtermEnricher(engine, policy=policy_from_dict(policy))
    (out,) = enrich_resources(
        resources, enricher, policy_data=policy, strategy_engine=MedtermStrategyEngine(engine)
    ).entries
    assert resources[0]["code"]["coding"] == [before], "a strategy adds no coding"
    assert out.outcome == "candidate" and out.strategy_outcomes == {
        "umls_hierarchy->SNOMEDCT_US": "found"
    }
    (ancestor,) = [c for c in out.candidates if c["direction"] == "ancestors"]
    # the fixture gives DM2 a parent but no child, so the descendant walk finds nothing
    assert [c for c in out.candidates if c["direction"] == "descendants"] == []
    strategy_engine = MedtermStrategyEngine(engine)
    try:
        indexed = strategy_engine.covered("lexical", "SNOMEDCT_US")
    except Exception as exc:  # noqa: BLE001 - no local index or model: nothing to observe here
        pytest.skip(f"the local medterm4ds has no usable search index: {exc}")
    if indexed is False:
        pytest.skip("the local medterm4ds has no search index for SNOMED CT")
    policy = {
        "catalogue": [
            {
                "source": "ICD10CM",
                "target": "SNOMEDCT_US",
                "strategies": [
                    {"kind": "search", "mode": "lexical", "min_match_grade": "possible"}
                ],
            }
        ]
    }
    resources = [
        {
            "resourceType": "Condition",
            "id": "c1",
            "code": {
                "coding": [
                    {"system": ICD, "code": tf.ICD_UNKNOWN, "display": "Diabetes mellitus type 2"}
                ]
            },
        }
    ]
    (out,) = enrich_resources(
        resources, MedtermEnricher(engine), policy_data=policy, strategy_engine=strategy_engine
    ).entries
    assert out.outcome == "unresolved"
    outcome = out.strategy_outcomes["search->SNOMEDCT_US"]
    assert outcome in ("found", "not_found")
    for candidate in out.candidates:
        assert candidate["strategy"] == "search" and candidate["system_uri"] == SNOMED
        assert isinstance(
            candidate["index_version"], str
        ), "every hit names the index that produced it"
    cpt = {
        "catalogue": [
            {
                "source": "ICD10CM",
                "target": "CPT",
                "strategies": [{"kind": "search", "mode": "lexical"}],
            }
        ]
    }
    (none,) = enrich_resources(
        [
            {
                "resourceType": "Condition",
                "id": "c",
                "code": {"coding": [{"system": ICD, "code": tf.ICD_UNKNOWN, "display": "x"}]},
            }
        ],
        MedtermEnricher(engine),
        policy_data=cpt,
        strategy_engine=strategy_engine,
    ).entries
    assert none.strategy_outcomes["search->CPT"] == "not_indexed" and none.candidates == ()


def test_the_clis_run_strategies_from_the_policy_file(tmp_path, terminology_db):
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {"catalogue": [{"source": "ICD10CM", "strategies": [{"kind": "umls_hierarchy"}]}]}
        ),
        encoding="utf-8",
    )
    source = tmp_path / "in.ndjson"
    source.write_text(
        json.dumps(
            {
                "resourceType": "Condition",
                "id": "c1",
                "code": {
                    "coding": [
                        {"system": ICD, "code": tf.ICD_UNKNOWN, "display": "nothing like it"}
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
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
                "--policy",
                str(policy),
            ]
        )
        == 0
    )
    run = EnrichmentRun.from_dict(json.loads((out / "enrichment_run.json").read_text()))
    assert run.entries[0].strategy_outcomes == {"umls_hierarchy": "not_found"}
    assert run.counters()["by_strategy"]["umls_hierarchy"]["not_found"] == 1

    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {
                "catalogue": [
                    {
                        "source": "ICD10CM",
                        "target": "SNOMEDCT_US",
                        "strategies": [{"kind": "search", "apply": "automatic"}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    denied = tmp_path / "denied"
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
                str(denied),
                "--policy",
                str(bad),
            ]
        )
        == 2
    )
    assert not (denied / "enrichment_run.json").exists(), "an inadmissible policy publishes nothing"

    mapping = _claims_mapping(tmp_path, dotted=False)
    claims_out = tmp_path / "claims"
    assert (
        main(
            [
                "claims",
                "convert",
                mapping,
                "--out",
                str(claims_out),
                "--enrich",
                "--terminology-db",
                str(terminology_db),
                "--enrich-policy",
                str(policy),
            ]
        )
        == 0
    )
    claims_run = EnrichmentRun.from_dict(
        json.loads((claims_out / "enrichment_run.json").read_text())
    )
    assert claims_run.counters()["by_strategy"]["umls_hierarchy"]["not_found"] >= 1
    assert (
        claims_run.applied == 0
    ), "this policy has no mapping pair: strategies change what is reviewed, not what is applied"
