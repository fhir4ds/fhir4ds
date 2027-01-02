"""The packaged CARIN BB profile and code-system registry (WP-66)."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import MappingProxyType

import pytest

import fhir4ds.claims.convert as convert
from fhir4ds.claims import registry
from fhir4ds.claims.mapping import mapping_from_dict
from fhir4ds.claims.registry import RegistryError

CLAIMS = Path(convert.__file__).parent
IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9-]*$")

#: Authored independently of the registry file from the CARIN BB implementation guide and
#: HL7 terminology: the guard against a value drifting in a routine edit.
EXPECTED_PROFILES = {
    "professional": "C4BB-ExplanationOfBenefit-Professional-NonClinician",
    "institutional": "C4BB-ExplanationOfBenefit-Inpatient-Institutional",
    "inpatient-institutional": "C4BB-ExplanationOfBenefit-Inpatient-Institutional",
    "outpatient-institutional": "C4BB-ExplanationOfBenefit-Outpatient-Institutional",
    "pharmacy": "C4BB-ExplanationOfBenefit-Pharmacy",
}
CLAIM_TYPE = "http://terminology.hl7.org/CodeSystem/claim-type"
EXPECTED_CLAIM_TYPES = {
    "professional": "professional",
    "institutional": "institutional",
    "pharmacy": "pharmacy",
}
EXPECTED_CODE_SYSTEMS = {
    "ndc": "http://hl7.org/fhir/sid/ndc",
    "cpt": "http://www.ama-assn.org/go/cpt",
    "hcpcs": "http://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets",
    "icd-10-cm": "http://hl7.org/fhir/sid/icd-10-cm",
    "icd-10-pcs": "http://hl7.org/fhir/sid/icd-10-pcs",
    "npi": "http://hl7.org/fhir/sid/us-npi",
    "ex-diagnosistype": "http://terminology.hl7.org/CodeSystem/ex-diagnosistype",
    "c4bb-diagnosis-type": "http://hl7.org/fhir/us/carin-bb/CodeSystem/C4BBClaimDiagnosisType",
}
#: ``diagnosis_type`` -> (code-system name, code), authored from the CARIN BB Claim
#: Diagnosis Type value set (C4BB v2.0.0)
EXPECTED_DIAGNOSIS_TYPES = {
    "principal": ("ex-diagnosistype", "principal"),
    "secondary": ("c4bb-diagnosis-type", "secondary"),
    "other": ("c4bb-diagnosis-type", "other"),
}
CBB_BASE = "http://hl7.org/fhir/us/carin-bb/StructureDefinition"


def test_the_knowledge_lives_in_a_packaged_file_not_in_the_converter():
    source = (CLAIMS / "convert.py").read_text(encoding="utf-8")
    for name in ("CBB_PROFILES", "DEFAULT_CLAIM_TYPE_CODINGS", "DEFAULT_CODE_SYSTEMS"):
        nodes = [
            n
            for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
        ]
        assert (
            not nodes
        ), f"{name} is implementation-guide knowledge and must come from the registry"
        assert getattr(convert, name) is getattr(
            registry, name
        ), "convert must use the registry's object"
    assert (
        CLAIMS / "resources" / "cbb_registry.json"
    ).is_file(), "the registry ships with the package"


def test_the_registry_holds_the_carin_bb_values():
    assert {k: v.rsplit("/", 1)[-1] for k, v in registry.CBB_PROFILES.items()} == EXPECTED_PROFILES
    assert all(v.startswith(CBB_BASE + "/") for v in registry.CBB_PROFILES.values())
    assert {
        k: v["code"] for k, v in registry.DEFAULT_CLAIM_TYPE_CODINGS.items()
    } == EXPECTED_CLAIM_TYPES
    assert all(v["system"] == CLAIM_TYPE for v in registry.DEFAULT_CLAIM_TYPE_CODINGS.values())
    for name, system in EXPECTED_CODE_SYSTEMS.items():
        assert registry.DEFAULT_CODE_SYSTEMS[name] == {"system": system}
    assert registry.DEFAULT_CODE_SYSTEMS["hcpcs-level-ii"] == registry.DEFAULT_CODE_SYSTEMS["hcpcs"]
    assert registry.DEFAULT_CODE_SYSTEMS["icd-10"] == registry.DEFAULT_CODE_SYSTEMS["icd-10-cm"]
    assert {
        k: (v["system"], v["code"]) for k, v in registry.DEFAULT_DIAGNOSIS_TYPES.items()
    } == EXPECTED_DIAGNOSIS_TYPES


def test_the_registry_is_read_only_and_consistent():
    for table in (
        registry.CBB_PROFILES,
        registry.DEFAULT_CLAIM_TYPE_CODINGS,
        registry.DEFAULT_CODE_SYSTEMS,
        registry.DEFAULT_DIAGNOSIS_TYPES,
    ):
        assert isinstance(table, MappingProxyType)
        with pytest.raises(TypeError):
            table["x"] = {}  # type: ignore[index]
    for key in registry.CBB_PROFILES:
        assert IDENTIFIER.match(key), key
    document = json.loads((CLAIMS / "resources" / "cbb_registry.json").read_text(encoding="utf-8"))
    assert set(document) == {
        "schema_version", "base", "profiles", "claim_types", "code_systems", "diagnosis_types"
    }
    assert document["base"] == CBB_BASE


def _mapping(**overrides):
    from fhir4ds.claims.tests.fixtures import BINDINGS

    data = {
        "mapping_id": "m",
        "source_system": "s",
        "tables": {k: dict(v) for k, v in BINDINGS.items()},
    }
    return mapping_from_dict({**data, **overrides})


def test_what_the_converter_relies_on_is_there():
    """``resolve_claim_type`` binds a profile kind, falls back to the institutional coding
    for the two institutional kinds, and takes a feed code only through the mapping."""
    for kind in (
        "professional",
        "institutional",
        "inpatient-institutional",
        "outpatient-institutional",
        "pharmacy",
    ):
        assert kind in registry.CBB_PROFILES
    mapping = _mapping()
    for raw, code, kind in (
        ("institutional", "institutional", "institutional"),
        ("inpatient-institutional", "institutional", "inpatient-institutional"),
        ("outpatient-institutional", "institutional", "outpatient-institutional"),
        ("professional", "professional", "professional"),
        ("pharmacy", "pharmacy", "pharmacy"),
    ):
        assert convert.resolve_claim_type(raw, mapping) == (
            {"system": CLAIM_TYPE, "code": code, "display": code.capitalize()},
            kind,
        )
    assert convert.resolve_claim_type("71", mapping) is None, "a feed code needs the mapping"
    assert convert.resolve_claim_type("nope", mapping) is None


def test_mapping_overrides_still_win_over_the_registry():
    custom = {"system": "http://example.org/claim-type", "code": "x", "display": "X"}
    mapping = _mapping(
        claim_type_codings={"71": custom},
        claim_type_bindings={"71": "pharmacy"},
        code_systems={
            "PRNCPAL_DGNS_CD": {
                "system": "http://example.org/dx",
                "code": "E11.9",
                "version": "2026",
            }
        },
    )
    assert convert.resolve_claim_type("71", mapping) == (custom, "pharmacy")
    assert convert._system_for("PRNCPAL_DGNS_CD", mapping) == {
        "system": "http://example.org/dx",
        "code": "E11.9",
        "version": "2026",
    }
    assert convert._system_for("hcpcs", mapping) == {"system": EXPECTED_CODE_SYSTEMS["hcpcs"]}


def test_a_malformed_registry_is_a_typed_error_naming_the_field(tmp_path, monkeypatch):
    good = json.loads((CLAIMS / "resources" / "cbb_registry.json").read_text(encoding="utf-8"))
    cases = {
        "base": {**good, "base": "carin-bb"},
        "profiles": {**good, "profiles": {"professional": "http://example.org/other/Profile"}},
        "claim_types": {
            **good,
            "claim_types": {"professional": {"system": CLAIM_TYPE, "display": "P"}},
        },
        "code_systems": {**good, "code_systems": {"cpt": {"system": "not a uri"}}},
        "schema_version": {**good, "schema_version": 2},
        "key": {
            **good,
            "profiles": {**good["profiles"], "Not An Identifier": good["profiles"]["professional"]},
        },
    }
    for field, document in cases.items():
        path = tmp_path / f"{field.replace('-', '_')}.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        monkeypatch.setattr(registry, "_REGISTRY_PATH", path)
        registry._registry.cache_clear()
        with pytest.raises(RegistryError, match=field):
            registry._registry()
    monkeypatch.undo()
    registry._registry.cache_clear()
    assert registry.CBB_PROFILES["pharmacy"].endswith("C4BB-ExplanationOfBenefit-Pharmacy")


def test_an_unreadable_or_invalid_file_is_a_typed_error(tmp_path, monkeypatch):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(registry, "_REGISTRY_PATH", broken)
    registry._registry.cache_clear()
    with pytest.raises(RegistryError, match="not valid JSON"):
        registry._registry()
    monkeypatch.setattr(registry, "_REGISTRY_PATH", tmp_path / "absent.json")
    registry._registry.cache_clear()
    with pytest.raises(RegistryError, match="cannot be read"):
        registry._registry()
    monkeypatch.undo()
    registry._registry.cache_clear()
