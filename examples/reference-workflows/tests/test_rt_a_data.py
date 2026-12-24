"""The shared data files: manifest, inventory, gold and the enrichment policies.

Each file validates against ``rt_a.schema`` (no new dependency), states only what the
checkout verifies, and says why wherever it does not know.
"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path

import pytest
from rt_a import digest, generate, gold, inventory, schema, variants
from rt_b import reconcile, synthea

from fhir4ds.enrichment.normalize import PolicyError, validate_policy

ROOT = Path(__file__).resolve().parents[1]
DATASETS = ROOT / "datasets"
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"


PATIENTS_TUTORIAL = json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text())["facts"]["birth_dates"]


@pytest.fixture(scope="module")
def committed():
    return {
        "manifest": json.loads((DATASETS / "manifest.json").read_text()),
        "inventory": json.loads((DATASETS / "inventory.json").read_text()),
        "gold": json.loads((ROOT / "expected" / "gold" / "tutorial.json").read_text()),
    }


def test_the_three_files_validate(committed):
    schema.validate_manifest(committed["manifest"])
    schema.validate_inventory(committed["inventory"])
    schema.validate_gold(committed["gold"])


def test_the_manifest_states_the_tutorial_tier_from_its_files(committed, tmp_path):
    tier = committed["manifest"]["tiers"]["tutorial"]
    assert tier["patient_count"] == 3 and tier["location"] == "committed"
    assert tier["digests"]["clean"] == tier["digests"]["repaired"] == reconcile.normalized_digest(synthea.read_fhir_directory(FIXTURE / "fhir"))
    assert tier["digests"]["corrupted"] != tier["digests"]["clean"]
    assert tier["sources"]["csv"]["rows"] == 301 and tier["sources"]["fhir"]["rows"] == 777
    # the three FHIR variants carry a CONTENT digest (RT-B's normalized_digest), the
    # directory variants the digest of their files
    from rt_a.prepare import materialise_variant

    materialised = materialise_variant(FIXTURE / "fhir", FIXTURE / "variants" / "corrupted", tmp_path / "corrupted")
    assert tier["digests"]["corrupted"] == reconcile.normalized_digest(synthea.read_fhir_directory(materialised / "fhir"))
    for name, variant in committed["manifest"]["variants"].items():
        assert variant["of_tier"] == "tutorial"
        if name.startswith(("delivery_", "enrichment_")):
            assert variant["digest"] == digest.tree_digest(FIXTURE / "variants" / name)["sha256"], name
    assert committed["manifest"]["variants"]["corrupted"]["digest"] == tier["digests"]["corrupted"]
    assert committed["manifest"]["crosswalk"]["verification"] == {"linked": 3, "unmatched": 0, "demographic_disagreements": 0}
    measures = {m["id"]: m for m in committed["manifest"]["measures"]}
    # every measure the gold derives is declared with the identity of what it reads (PR136-R01/R03)
    assert set(measures) == set(gold.MEASURE_IDS) == {"CMS125", "CMS50", "CMS69", "CMS130", "CMS124"}
    assert {k: v["suite"] for k, v in measures.items()} == gold.MEASURE_SUITE
    for measure in measures.values():
        assert measure["file_sha256"] and all(v["expansion_sha256"] for v in measure["valueset_expansion_identity"].values()), measure["id"]
        assert all((ROOT.parents[1] / v["file"]).is_file() for v in measure["valueset_expansion_identity"].values())
    # evaluable by the public engine on this checkout: every include of every measure resolves over the suite's
    # include paths and parses. For us-core that needs the supplemental directory (see gold.SUITES).
    assert {k: v["evaluable"] for k, v in measures.items()} == dict.fromkeys(measures, True)
    assert all("evaluable_note" not in v for v in measures.values())
    assert all(i["file"] and i["loaded"] for v in measures.values() for i in v["includes"])
    supplemental = "tests/data/cql/dqm-content-cms-2025/"
    by_alias = {i["alias"]: i["file"] for i in measures["CMS130"]["includes"]}
    assert {alias: by_alias[alias].startswith(supplemental) for alias in ("FHIRCommon", "USCoreCommon", "USCoreElements")} == dict.fromkeys(("FHIRCommon", "USCoreCommon", "USCoreElements"), True)
    assert by_alias["FHIRHelpers"].startswith("tests/data/ecqm-content-qicore-2025/") and by_alias["USQualityCoreCommon"].startswith("tests/data/dqm-content-cms-2025/")
    # the same directories the DQM conformance harness passes for the suite, in the same order
    assert measures["CMS130"]["include_paths"] == ["tests/data/dqm-content-cms-2025/input/cql", "tests/data/ecqm-content-qicore-2025/input/cql", "tests/data/cql/dqm-content-cms-2025"]
    assert measures["CMS125"]["include_paths"] == ["tests/data/ecqm-content-qicore-2025/input/cql"]


def test_the_data_root_tiers_are_recorded_from_their_prepared_files(committed):
    """smoke100 and scale1000 live under the data root: the manifest states digests, counts and generator facts."""
    manifest = committed["manifest"]
    for tier, requested, generated in (("smoke100", 100, 104), ("scale1000", 1000, 1155)):
        entry = manifest["tiers"][tier]
        prepared = json.loads((DATASETS / "prepared" / f"{tier}.json").read_text())
        assert entry["location"] == "data_root" and entry["patient_count"] == requested
        assert entry["generator"]["patients_requested"] == requested and entry["generator"]["patients_generated"] == generated
        assert entry["patient_ids_digest"] == prepared["patient_ids_digest"]
        assert entry["sources"]["csv"]["sha256"] == prepared["csv"]["sha256"] and entry["sources"]["fhir"]["sha256"] == prepared["fhir_bytes"]
        assert entry["sources"]["fhir"]["rows"] == prepared["fhir"]["resources"] and entry["digests"]["repaired"] == entry["digests"]["clean"] != entry["digests"]["corrupted"]
        assert entry["crosswalk_digest"] == prepared["crosswalk_digest"]
    assert manifest["generator_runs"]["tutorial"]["patients_generated"] == 42
    assert "FALSE" in manifest["tiers_are_disjoint"] and "0 of 42" in manifest["tiers_are_disjoint"]
    # since FHIR4-186 (a reversed charge end is an open end in sql/synthea_v4_claims.sql) the public converter
    # accepts the scale1000 feed: every one of its 1,000 patients has a claims leg; before that it was refused
    assert "crosswalk_note" not in manifest["tiers"]["scale1000"]
    scale = json.loads((DATASETS / "prepared" / "scale1000.json").read_text())
    assert len(scale["crosswalk"]["linked"]) == 1000 and scale["crosswalk"]["claims_patients_unmatched"] == []
    assert manifest["tiers"]["scale1000"]["gold"] is None and "2.5 MB" in manifest["tiers"]["scale1000"]["gold_reason"]
    # the committed smoke100 gold agrees with the prepared digest and gives no coverage
    smoke = json.loads((ROOT / "expected" / "gold" / "smoke100.json").read_text())
    assert digest.digest_of(smoke) == json.loads((DATASETS / "prepared" / "smoke100.json").read_text())["gold_digest"]
    schema.validate_gold(smoke)
    for measure in ("CMS125", "CMS50", "CMS124"):
        assert smoke["populations"][measure]["counts"]["initial_population"] == 0
    # the two measures Synthea's plain fields can feed (derived from sources; official cases agree)
    # definition flags: the Numerator definition does not condition on the population; the patients it makes true
    # outside the population are listed as attribution differences and never raise the attributed numerator's bound
    assert smoke["populations"]["CMS69"]["counts"] == {"initial_population": 41, "denominator": 41, "numerator": 12, "denominator_exclusions": None}
    assert smoke["populations"]["CMS130"]["counts"] == {"initial_population": 18, "denominator": 18, "numerator": 12, "denominator_exclusions": None}
    for measure, inside, differences in (("CMS69", 3, 9), ("CMS130", 10, 2)):
        block = smoke["populations"][measure]
        assert block["attributed_bounds"]["numerator"] == {"min": 0, "max": inside} and block["attributed_counts"]["numerator"] is None
        assert len(block["attribution_differences"]) == differences and {d["reason"] for d in block["attribution_differences"]} == {"Numerator definition true outside the initial population"}
        assert all(row["initial_population"] is False and row["numerator"] is True for row in block["per_patient"] if row["patient_id"] in {d["patient_id"] for d in block["attribution_differences"]})
    facts = smoke["facts"]
    assert (facts["patients"], facts["gender_female"], facts["patients_with_us_core_sex_extension"]) == (100, 48, 0)
    assert (facts["top_level_service_requests"], facts["contained_service_requests_with_code_and_authored_on"]) == (0, 0)
    # nothing large was committed for the data-root tiers
    assert not (ROOT / "expected" / "gold" / "scale1000.json").exists() and not (ROOT / "fixtures" / "synthea_v4_smoke100").exists()


def test_a_tier_without_prepared_files_is_null_with_its_reason_never_zero():
    """Built from the tutorial tier alone, the other tiers stay null with a reason (never a zero)."""
    from rt_a import manifest as manifest_module

    generation = json.loads((DATASETS / "generation.json").read_text())
    built = manifest_module.build({"tutorial": json.loads((DATASETS / "prepared" / "smoke100.json").read_text())} | {"tutorial": _tutorial_prepared()}, generation=generation)
    for name in ("smoke100", "scale1000"):
        entry = built["tiers"][name]
        assert entry["patient_count"] is None and entry["patient_count_reason"]
        assert entry["location"] == "data_root" and entry["generator"]["patients_requested"] in (100, 1000)
        assert set(entry["digests"].values()) == {None} and entry["sources"]["csv"]["rows"] is None
    schema.validate_manifest(built)


def _tutorial_prepared():
    from rt_a import prepare

    return prepare.prepare(FIXTURE, "tutorial", Path(tempfile.mkdtemp(prefix="rt-a-manifest-")), patient_ids=list(PATIENTS_TUTORIAL))


def test_every_manifest_path_has_one_base_the_repository_root(committed):
    """Review F-16: no path is relative to the example directory."""
    manifest = committed["manifest"]
    repo_root = (ROOT.parents[1] / manifest["inventory"]).is_file()
    assert repo_root
    for variant in manifest["variants"].values():
        if variant["gold"] is not None:
            assert (ROOT.parents[1] / variant["gold"]).is_file(), variant["gold"]
        if "policy" in variant["definition"]:
            assert variant["definition"]["policy"].startswith("examples/reference-workflows/scenarios/")
    for measure in manifest["measures"]:
        assert (ROOT.parents[1] / measure["library"]).is_file()
    for dataset in committed["inventory"]["datasets"]:
        if dataset["location"] is not None:
            assert (ROOT.parents[1] / dataset["location"]).exists(), dataset["location"]
        else:
            assert dataset["location_reason"]


def test_a_reason_key_belongs_only_beside_a_null(committed):
    """Review F-16: no `<field>_reason: null` beside a known value, in either file."""
    def walk(value, where):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.endswith("_reason"):
                    assert value[key[:-7]] is None and isinstance(item, str) and item, f"{where}.{key}"
                walk(item, f"{where}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{where}[{index}]")
    walk(committed["manifest"], "manifest")
    walk(committed["inventory"], "inventory")


def test_the_generator_record_says_what_was_and_was_not_pinned(committed):
    manifest = committed["manifest"]
    generator = committed["manifest"]["generator"]
    assert generator["artifact_sha256"] == generate.JAR_SHA256 and generator["seed"] == "20261222"
    assert generator["reference_time"]["requested"] is None and "referenceDate" in generator["reference_time"]["requested_reason"]
    assert generator["licence"] is None and generator["licence_reason"]
    assert generator["artifact_url"] and "not verified against the release asset" in generator["artifact_url_verification"]  # review F-19
    assert "evidence/gates.md" not in json.dumps(manifest)  # review F-17: reasons point where this checkout can follow
    assert "README.md" in manifest["tiers"]["smoke100"].get("gold", "") or manifest["tiers"]["smoke100"]["gold"]
    rules = manifest["defect_rules"]
    assert sum(1 for r in rules.values() if r["status"].startswith("planned")) == 6 and "RT-C" in manifest["defect_rules_note"]
    assert "2.16.840.1.113883.3.526.3.1492" in next(m for m in manifest["measures"] if m["id"] == "CMS50")["valueset_expansion_identity"]  # review F-10


def test_the_inventory_builds_again_identically_and_names_what_is_absent(committed):
    again = inventory.build_inventory()
    assert again == committed["inventory"]
    presence = {d["name"]: d["presence"] for d in again["datasets"]}
    assert presence["synthea_v4_tutorial"] == "committed" and presence["MIMIC-IV-FHIR demo v2.1.0"] == "absent"
    assert presence["synthea_v4_smoke100"] == presence["synthea_v4_scale1000"] == "absent"
    absent = next(d for d in again["datasets"] if d["name"] == "MIMIC-IV-FHIR demo v2.1.0")
    assert "/mnt/d/scaling-data" in absent["location_reason"] and absent["digests"] is None and absent["digests_reason"]
    gitlinks = {d["name"]: d for d in again["datasets"] if d["presence"] == "gitlink"}
    assert set(gitlinks) == {"dqm-content-cms-2025", "dqm-content-qicore-2026"}
    assert all("git submodule update --init" in d["note"] for d in gitlinks.values())
    measure_source = next(d for d in again["datasets"] if d["name"] == "ecqm-content-qicore-2025")
    assert measure_source["presence"] == "committed" and measure_source["licence"]["sha256"]


@pytest.mark.parametrize(
    "break_it",
    [
        lambda m: m["tiers"]["smoke100"].update(location="/data/smoke100"),  # an absolute cohort path
        lambda m: m["tiers"]["scale1000"].update(patient_count=0),  # a zero standing in for unknown
        lambda m: m["tiers"]["tutorial"].update(location="/absolute/cohort"),
        lambda m: m.pop("open_decisions"),
        lambda m: m["variants"]["clean"].pop("gold"),
        lambda m: m["variants"]["clean"].update(digest="not-a-digest"),
        lambda m: m["generator"].update(licence="MIT"),  # a reason left beside a value that is no longer null
        lambda m: m["variants"]["clean"].update(gold="expected/gold/tutorial.json"),  # example-relative path
    ],
)
def test_the_manifest_schema_refuses_a_hole(committed, break_it):
    broken = copy.deepcopy(committed["manifest"])
    break_it(broken)
    with pytest.raises(schema.SchemaError):
        schema.validate_manifest(broken)


@pytest.mark.parametrize(
    "break_it",
    [
        lambda i: i["datasets"][0].update(presence="empty"),
        lambda i: next(d for d in i["datasets"] if d["presence"] == "absent").update(digests={"tree": "0" * 64}),
        lambda i: next(d for d in i["datasets"] if d["presence"] == "absent").update(digests=None, digests_reason=None),
        lambda i: next(d for d in i["datasets"] if d["presence"] == "absent").pop("location_reason"),
        lambda i: i["datasets"].append(copy.deepcopy(i["datasets"][0])),
        lambda i: next(d for d in i["datasets"] if d["presence"] == "committed").update(digests={}),
    ],
)
def test_the_inventory_schema_refuses_a_hole(committed, break_it):
    broken = copy.deepcopy(committed["inventory"])
    break_it(broken)
    with pytest.raises(schema.SchemaError):
        schema.validate_inventory(broken)


def test_the_gold_schema_refuses_an_unexplained_unknown(committed):
    broken = copy.deepcopy(committed["gold"])
    broken["populations"]["CMS50"]["unknown"] = []
    with pytest.raises(schema.SchemaError, match="CMS50.counts.denominator_exclusions"):
        schema.validate_gold(broken)
    broken = copy.deepcopy(committed["gold"])
    broken["populations"]["CMS125"]["counts"]["initial_population"] = -1
    with pytest.raises(schema.SchemaError, match="non-negative"):
        schema.validate_gold(broken)


def test_every_enrichment_policy_is_well_formed_for_the_public_parser():
    definitions = json.loads((ROOT / "scenarios" / "enrichment_policies.json").read_text())["variants"]
    assert set(definitions) == {"enrichment_off", "enrichment_on", "enrichment_candidate_only"}
    assert definitions["enrichment_off"]["policy"] is None
    validate_policy(definitions["enrichment_on"]["policy"])
    validate_policy(definitions["enrichment_candidate_only"]["policy"])
    assert all(e["mode"] == "automatic" for e in definitions["enrichment_on"]["policy"]["catalogue"])
    assert all(e["mode"] == "candidates_only" for e in definitions["enrichment_candidate_only"]["policy"]["catalogue"])
    with pytest.raises(PolicyError, match="unknown policy fields"):
        validate_policy({**definitions["enrichment_on"]["policy"], "automatic_max_target": 1})  # a misspelled safety knob
    for name, definition in definitions.items():
        descriptor = json.loads((FIXTURE / "variants" / name / "variant.json").read_text())
        assert descriptor["input"] == "clean" and "unavailable" in descriptor["run_status"]
        assert (FIXTURE / "variants" / name / "policy.json").is_file() == (definition["policy"] is not None)
        if definition["policy"] is not None:
            assert json.loads((FIXTURE / "variants" / name / "policy.json").read_text()) == definition["policy"]


def test_the_generator_module_is_pinned_and_is_not_a_test():
    assert not [name for name in dir(generate) if name.startswith("test")]
    argv = generate.command(Path("synthea.jar"), 100)
    assert argv[:5] == ["java", "-jar", "synthea.jar", "-p", "100"] and argv[5:7] == ["-s", "20261222"]
    assert generate.FLAGS == tuple(argv[7:]) and generate.CLOCK_ARGS == ()
    assert variants.load_defects  # the defect vocabulary is the generator-independent part
