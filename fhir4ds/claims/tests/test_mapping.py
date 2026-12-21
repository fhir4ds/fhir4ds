"""Unit tests for the claims input contract and mapping config."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fhir4ds.claims import contract as contract_mod
from fhir4ds.claims.mapping import (
    Binding,
    MappingError,
    load_mapping_file,
    mapping_from_dict,
    normalize_rows,
)

from .fixtures import mapping_dict


def test_contract_version_pinned():
    assert contract_mod.CONTRACT_VERSION == "0.1"
    assert "medical_header" in contract_mod.CONTRACT_TABLES
    header = contract_mod.CONTRACT_TABLES["medical_header"]
    assert "claim_id" in header.required_fields
    assert set(header.key) == {"claim_id", "claim_version"}


def test_unknown_table_rejected():
    with pytest.raises(ValueError, match="Unknown contract table"):
        contract_mod.get_table("not_a_table")


def test_mapping_requires_core_keys():
    with pytest.raises(MappingError, match="mapping_id"):
        mapping_from_dict({"tables": {}})


def test_mapping_contract_version_mismatch_fails():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["contract_version"] = "9.9"
    with pytest.raises(MappingError, match="contract version"):
        mapping_from_dict(data)


def test_mapping_unknown_field_rejected():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["tables"]["beneficiary"]["no_such_field"] = "X"
    with pytest.raises(MappingError, match="unknown field"):
        mapping_from_dict(data)


def test_mapping_missing_required_field_rejected():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    del data["tables"]["medical_header"]["claim_id"]
    with pytest.raises(MappingError, match="required"):
        mapping_from_dict(data)


def test_mapping_requires_a_claim_table():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["tables"] = {"beneficiary": data["tables"]["beneficiary"]}
    with pytest.raises(MappingError, match="medical_header"):
        mapping_from_dict(data)


def test_binding_exactly_one_of_column_literal():
    with pytest.raises(MappingError, match="exactly one"):
        Binding(field="x", column="c", literal=1)
    assert Binding(field="x", literal=3).literal == 3


def test_literal_binding_normalized():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["tables"]["beneficiary"]["gender"] = {"literal": "unknown"}
    mapping = mapping_from_dict(data)
    rows = normalize_rows(
        "beneficiary", [{"BENE_ID": "B1", "GNDR_CD": None}], mapping
    )
    assert rows[0]["gender"] == "unknown"
    assert rows[0]["beneficiary_id"] == "B1"


def test_normalize_applies_bindings_and_drops_extras():
    mapping = mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))
    rows = normalize_rows(
        "payer", [{"PAYER_ID": "P1", "PAYER_NAME": "Aetna", "EXTRA": 1}], mapping
    )
    assert rows == [{"payer_id": "P1", "name": "Aetna"}]


def test_load_json_mapping_file(tmp_path: Path):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(mapping_dict({"type": "csv", "tables": {}})))
    mapping = load_mapping_file(path)
    assert mapping.source["type"] == "csv"


def test_yaml_mapping_loaded_when_available(tmp_path: Path):
    pytest.importorskip("yaml")
    path = tmp_path / "m.yaml"
    path.write_text(
        "mapping_id: y\nsource_system: s\n"
        "tables:\n"
        "  pharmacy_claim:\n"
        "    claim_id: FILL_ID\n"
        "    beneficiary_id: BID\n"
        "    ndc: NDC\n",
        encoding="utf-8",
    )
    mapping = load_mapping_file(path)
    assert mapping.tables["pharmacy_claim"]["claim_id"].column == "FILL_ID"


def test_malformed_yaml_raises_mapping_error(tmp_path: Path):
    pytest.importorskip("yaml")
    path = tmp_path / "broken.yaml"
    path.write_text("tables: [unterminated")
    with pytest.raises(MappingError, match="not valid YAML"):
        load_mapping_file(path)


def test_example_cclf_mapping_is_valid():
    claims_dir = Path(__file__).resolve().parents[1]
    path = claims_dir / "examples" / "cclf.json"
    mapping = load_mapping_file(path)
    assert mapping.mapping_id == "cclf-example"
    assert "medical_header" in mapping.tables


@pytest.mark.parametrize(
    "table, row, field",
    [
        ("medical_line", {"CLM_LINE_NUM": "1.5"}, "line_number"),
        ("medical_header", {"CLM_TOT_CHRG_AMT": "NaN"}, "total_submitted"),
        ("medical_header", {"CLM_TOT_CHRG_AMT": "Infinity"}, "total_submitted"),
        ("beneficiary", {"DOB_DT": "2026-02-30"}, "birth_date"),
    ],
)
def test_normalization_rejects_malformed_nonempty_values(table, row, field):
    mapping = mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))
    with pytest.raises(MappingError, match=field):
        normalize_rows(table, [row], mapping)


def test_decimal_normalization_preserves_warehouse_precision():
    mapping = mapping_from_dict(mapping_dict({"type": "duckdb", "tables": {}}))
    value = "123456789012345678901234567890.12345678"
    result = normalize_rows("medical_header", [{"CLM_TOT_CHRG_AMT": value}], mapping)
    assert result[0]["total_submitted"] == value


def test_lifecycle_configuration_bound_to_mapping():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["lifecycle_rules"] = {"cancel_values": ["voided"]}
    data["gender_codes"] = {"X": "other"}
    mapping = mapping_from_dict(data)
    assert mapping.lifecycle_rules.cancel_values == ("voided",)
    assert mapping.gender_codes == {"x": "other"}


def test_lifecycle_field_typo_rejected():
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data["lifecycle_rules"] = {"version_field": "not_a_contract_field"}
    with pytest.raises(MappingError, match="unknown medical_header field"):
        mapping_from_dict(data)


@pytest.mark.parametrize(
    "config, value",
    [
        ("claim_type_codings", {"72": {}}),
        ("claim_type_codings", ["72"]),
        ("claim_type_codings", {"72": {"system": "s", "code": ""}}),
        ("claim_type_bindings", {"72": None}),
        ("code_systems", {"cpt": {"version": "2026"}}),
        ("mapping_id", ""),
    ],
)
def test_malformed_mapping_config_is_typed_error(config, value):
    data = mapping_dict({"type": "duckdb", "tables": {}})
    data[config] = value
    with pytest.raises(MappingError, match=config):
        mapping_from_dict(data)
