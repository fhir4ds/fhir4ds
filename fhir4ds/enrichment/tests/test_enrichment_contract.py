"""The contract boundary and the pure run record (no medterm4ds needed)."""

from __future__ import annotations

import pytest

from fhir4ds.enrichment.contract import (
    SUPPORTED_CONTRACT_VERSION,
    EnrichedCoding,
    EnrichedTarget,
    EnrichmentContractError,
    parse_result,
)
from fhir4ds.enrichment.records import EnrichmentEntry, EnrichmentRun

RELEASE = "2026.12.9.1"
DIGEST = "a" * 64


def wire(**overrides) -> dict:
    payload = {
        "input": {
            "system": "ICD10CM",
            "code": "E11.9",
            "declared_source_version": None,
            "service_date": None,
            "context": None,
        },
        "outcome": "auto_enriched",
        "lookup": {"code": "E11.9", "name": "Type 2 diabetes", "cui": "C1", "suppress": "N"},
        "canonical_display": "Type 2 diabetes",
        "targets": [
            {
                "source": "SNOMEDCT_US",
                "code": "44054006",
                "display": "Diabetes mellitus type 2",
                "system_uri": "http://snomed.info/sct",
                "relationship": "equivalent",
                "fhir_equivalence": "equivalent",
                "match_type": "same_cui",
                "provenance": {"strategy": "same_cui", "steps": [{"op": "input"}]},
            }
        ],
        "terminology_release": RELEASE,
        "contract_version": SUPPORTED_CONTRACT_VERSION,
        "findings": [],
        "policy_digest": DIGEST,
    }
    payload.update(overrides)
    return payload


def test_a_well_formed_result_is_parsed_with_its_evidence():
    result = parse_result(wire())
    assert isinstance(result, EnrichedCoding)
    assert result.key == ("ICD10CM", "E11.9", None)
    assert (
        result.outcome == "auto_enriched" and result.targets[0].provenance["strategy"] == "same_cui"
    )
    assert result.targets[0] == EnrichedTarget(
        source="SNOMEDCT_US",
        code="44054006",
        display="Diabetes mellitus type 2",
        system_uri="http://snomed.info/sct",
        relationship="equivalent",
        fhir_equivalence="equivalent",
        match_type="same_cui",
        provenance={"strategy": "same_cui", "steps": [{"op": "input"}]},
    )


def test_an_unknown_contract_version_is_refused_not_guessed():
    with pytest.raises(EnrichmentContractError, match="contract version '2.0.0'"):
        parse_result(wire(contract_version="2.0.0"))


@pytest.mark.parametrize(
    "overrides",
    [
        {"outcome": "definitely-enriched"},
        {"outcome": "auto_enriched", "targets": []},
        {"terminology_release": ""},
        {"targets": [{"source": "SNOMEDCT_US", "code": "44054006"}]},
        {"findings": ["ok", 3]},
        {"input": {"system": "ICD10CM"}},
        {"canonical_display": 12},
    ],
    ids=[
        "outcome",
        "automatic-without-target",
        "no-release",
        "target-missing-fields",
        "findings-type",
        "input-missing-code",
        "display-type",
    ],
)
def test_malformed_results_are_refused(overrides):
    with pytest.raises(EnrichmentContractError):
        parse_result(wire(**overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"targets": [dict(wire()["targets"][0], relationship="bogus")]},
        {"targets": [dict(wire()["targets"][0], fhir_equivalence="made-up")]},
        {"targets": [dict(wire()["targets"][0], fhir_equivalence="narrower")]},
        {"targets": [dict(wire()["targets"][0], system_uri=7)]},
        {"targets": [dict(wire()["targets"][0], display=False)]},
        {"targets": [dict(wire()["targets"][0], match_type=["x"])]},
        {"targets": [dict(wire()["targets"][0], source="")]},
        {"policy_digest": ""},
        {"policy_digest": None},
        {"policy_digest": 64},
        {"input": dict(wire()["input"], declared_source_version=2024)},
    ],
    ids=[
        "relationship",
        "equivalence-unknown",
        "equivalence-contradicts",
        "system-uri-type",
        "display-type",
        "match-type-type",
        "empty-source",
        "empty-digest",
        "null-digest",
        "non-string-digest",
        "version-type",
    ],
)
def test_targets_outside_the_vocabulary_or_of_the_wrong_type_are_refused(overrides):
    with pytest.raises(EnrichmentContractError):
        parse_result(wire(**overrides))


def test_every_engine_relationship_maps_to_exactly_one_fhir_equivalence():
    from fhir4ds.enrichment.contract import RELATIONSHIP_EQUIVALENCE, RELATIONSHIPS

    assert set(RELATIONSHIP_EQUIVALENCE) == RELATIONSHIPS
    assert all(len(values) == 1 for values in RELATIONSHIP_EQUIVALENCE.values())


def test_missing_required_keys_are_named():
    payload = wire()
    del payload["findings"]
    with pytest.raises(EnrichmentContractError, match=r"\['findings'\]"):
        parse_result(payload)


def test_the_outcome_vocabulary_mirrors_medterm4ds_when_it_is_installed():
    """Run in a subprocess: importing medterm4ds here would pull the ML stack into this one."""
    import subprocess
    import sys

    code = (
        "import json, sys\n"
        "try:\n"
        "    import medterm4ds.core.enrichment_contract as m\n"
        "except ImportError as exc:\n"
        "    print(json.dumps({'skipped': str(exc)})); sys.exit(0)\n"
        "from fhir4ds.enrichment.contract import OUTCOMES, SUPPORTED_CONTRACT_VERSION\n"
        "print(json.dumps({'outcomes': sorted(OUTCOMES), 'release': sorted(m.ENRICHMENT_OUTCOMES), "
        "'ours': SUPPORTED_CONTRACT_VERSION, 'theirs': m.ENRICHMENT_CONTRACT_VERSION}))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    import json

    answer = json.loads(done.stdout.strip().splitlines()[-1])
    if "skipped" in answer:
        pytest.skip(f"medterm4ds is not installed: {answer['skipped']}")
    assert answer["outcomes"] == answer["release"], "the mirrored outcome set drifted"
    assert answer["ours"] == answer["theirs"], "the pinned contract version drifted"


def test_the_run_record_round_trips_and_counts_by_outcome_and_pair():
    entry = EnrichmentEntry(
        resource_ref="Condition/c1",
        path="code.coding[0]",
        system="ICD10CM",
        code="E11.9",
        version=None,
        outcome="auto_enriched",
        canonical_display="Type 2 diabetes",
        targets=tuple(dict(t) for t in wire()["targets"]),
        engine_findings=(),
        applied_codes=("44054006",),
    )
    run = EnrichmentRun(
        entries=(entry,),
        terminology_release=RELEASE,
        policy_digest=DIGEST,
        contract_version=SUPPORTED_CONTRACT_VERSION,
    )
    assert EnrichmentRun.from_dict(run.to_dict()) == run
    assert run.applied == 1 and run.automatic == (entry,)
    assert run.counters() == {
        "codings": 1,
        "applied": 1,
        "by_outcome": {"auto_enriched": 1},
        "by_vocabulary_pair": {"ICD10CM->http://snomed.info/sct": 1},
    }


def test_a_run_record_of_another_schema_is_refused():
    with pytest.raises(ValueError, match="schema"):
        EnrichmentRun.from_dict({"schema_version": 99})


def test_importing_the_consumer_does_not_import_medterm4ds():
    """The optional dependency stays lazy: ``import fhir4ds`` must not pull it."""
    import subprocess
    import sys

    code = (
        "import sys, fhir4ds; import fhir4ds.enrichment.apply, fhir4ds.enrichment.cli; "
        "import fhir4ds.cli.main; assert 'medterm4ds' not in sys.modules, "
        "sorted(m for m in sys.modules if m.startswith('medterm4ds'))"
    )
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# -- AMUX-349: the producer's release verification survives the consumer ----------


@pytest.mark.parametrize(
    "state", ["manifest_verified", "manifest_mismatch", "unverified"]
)
def test_release_verification_survives_parse_and_to_dict_amux_349(state):
    """The producer's ``release_verification`` is part of the answer: parse_result
    must preserve it typed and to_dict must emit it verbatim (AMUX-349)."""
    result = parse_result(wire(release_verification=state))
    assert result.release_verification == state
    assert result.to_dict()["release_verification"] == state


def test_an_older_response_without_release_verification_is_unverified_amux_349():
    """Compatibility: a response from an older producer without the field parses and
    is recorded as ``unverified`` — absence is never read as verified."""
    result = parse_result(wire())
    assert "release_verification" not in wire()
    assert result.release_verification == "unverified"
    assert result.to_dict()["release_verification"] == "unverified"


def test_an_unknown_release_verification_is_refused_amux_349():
    with pytest.raises(EnrichmentContractError, match="release_verification"):
        parse_result(wire(release_verification="definitely_fine"))


def test_the_release_verification_vocabulary_mirrors_medterm4ds_amux_349():
    """Run in a subprocess: importing medterm4ds here would pull the ML stack."""
    import json
    import subprocess
    import sys

    code = (
        "import json, sys\n"
        "try:\n"
        "    import medterm4ds.core.enrichment_contract as m\n"
        "except ImportError as exc:\n"
        "    print(json.dumps({'skipped': str(exc)})); sys.exit(0)\n"
        "from fhir4ds.enrichment.contract import RELEASE_VERIFICATION_VALUES\n"
        "theirs = sorted(getattr(m, 'RELEASE_VERIFICATION_VALUES', ()))\n"
        "print(json.dumps({'ours': sorted(RELEASE_VERIFICATION_VALUES), 'theirs': theirs}))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout.strip().splitlines()[-1])
    if "skipped" in answer or not answer.get("theirs"):
        pytest.skip("installed medterm4ds predates release_verification")
    assert answer["ours"] == answer["theirs"], "the mirrored verification set drifted"


def test_the_concept_map_release_verification_extension_shape_amux_349():
    """The ConceptMap carries the run's verification as a FHIR extension; importing
    the exporter module stays lazy, so this pure shape test needs no medterm4ds."""
    from fhir4ds.enrichment.concept_map import release_verification_extension

    for state in ("manifest_verified", "manifest_mismatch", "unverified"):
        assert release_verification_extension(state) == {
            "url": "https://fhir4ds.com/fhir/StructureDefinition/"
            "terminology-release-verification",
            "valueCode": state,
        }
