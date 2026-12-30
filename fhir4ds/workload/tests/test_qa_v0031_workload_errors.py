"""v0.0.31 Domain 8 / 11 workload findings: typed errors for caller-supplied
documents, one description for both entry points, quoting in ``table_exists``."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cli.main import main
from fhir4ds.cli.workload import configure_parser
from fhir4ds.workload import contract_from_dict
from fhir4ds.workload.compare import compare_requirements
from fhir4ds.workload.contract import contract_hash
from fhir4ds.workload.extract import LibraryNotFound, extract_workload
from fhir4ds.workload.listing import render_listing
from fhir4ds.workload.replay import load_valueset_resources, table_exists

from .test_extract_workload_contract import COMMON, HEADER, extract


def _without_workload(contract) -> dict:
    edited = contract.to_dict()
    del edited["workload"]
    return edited


def _rehash(document: dict) -> dict:
    document["contract_hash"] = contract_hash(
        {k: v for k, v in document.items() if k != "contract_hash"}
    )
    return document


def test_a_contract_document_that_is_not_an_object_is_a_value_error():
    """QA-D08-006 / QA-D11-003: ``AttributeError: 'list' object has no attribute 'get'``."""
    for document in ([], None, "x", 3):
        with pytest.raises(ValueError, match="must be a JSON object"):
            contract_from_dict(document)


def test_a_missing_field_is_still_a_key_error_naming_it():
    contract = extract("define \"A\": [Encounter]\n")
    with pytest.raises(KeyError, match="contract field 'workload' is missing"):
        contract_from_dict(_rehash(_without_workload(contract)))


def test_a_wrong_schema_version_is_still_a_value_error():
    with pytest.raises(ValueError, match="schema_version"):
        contract_from_dict({"schema_version": "0.0.0"})


def _contract(tmp_path: Path, document) -> Path:
    path = tmp_path / "contract.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_the_contract_reader_names_the_file_for_every_problem(tmp_path):
    """QA-D11-003: the CLI used to print a Python traceback (exit 1)."""
    from fhir4ds.cli.workload import _read_contract

    contract = extract("define \"A\": [Encounter]\n")
    for document in ([], None, "text"):
        path = _contract(tmp_path / "bad", document)
        with pytest.raises(ValueError, match=f"{path}.*must be a JSON object"):
            _read_contract(path)
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match=f"{path} is not JSON"):
        _read_contract(path)
    path = _contract(tmp_path / "edited", _rehash(_without_workload(contract)))
    with pytest.raises(ValueError, match=f"{path}: .*contract field 'workload' is missing"):
        _read_contract(path)
    assert _read_contract(_contract(tmp_path / "good", contract.to_dict())) == contract


def test_a_missing_valueset_file_says_so(tmp_path):
    with pytest.raises(FileNotFoundError, match="no such ValueSet file or directory: .*nope.json"):
        load_valueset_resources([tmp_path / "nope.json"])


def test_a_malformed_valueset_file_names_the_file(tmp_path):
    path = tmp_path / "vs.ndjson"
    path.write_text('{"resourceType": "ValueSet", "url": "u", "compose" }\n', encoding="utf-8")
    with pytest.raises(ValueError, match=f"{path} is not JSON"):
        load_valueset_resources([path])


def test_an_expected_document_without_requirements_is_a_value_error():
    with pytest.raises(ValueError, match="'requirements' list"):
        compare_requirements(extract("define \"A\": [Encounter]\n"), {})


def test_both_entry_points_show_the_command_family_description(capsys):
    import argparse

    parser = argparse.ArgumentParser(prog="fhir4ds workload")
    configure_parser(parser)
    assert parser.description
    assert "exit" in parser.description.lower()


def test_table_exists_quotes_every_part():
    con = duckdb.connect()
    con.execute("CREATE TABLE t(i INT)")
    assert table_exists(con, "t") and table_exists(con, "main.t")
    with pytest.raises(ValueError, match="not a relation name"):
        table_exists(con, 't; DROP TABLE t; --')
    con.execute("ATTACH ':memory:' AS snap")
    con.execute('CREATE TABLE snap.main."main.resources"(i INT)')
    assert table_exists(con, 'snap.main."main.resources"')
    assert table_exists(con, '"t"')
    assert table_exists(con, "t"), "the argument was never executed as SQL"


def test_extract_refuses_a_workload_id_identity_would_refuse_later():
    for bad in (5, ["a"], {"a": 1}, True, "   "):
        with pytest.raises(ValueError, match="workload_id must be a non-empty string"):
            extract_workload(
                "library L version '1'\nusing FHIR\ncontext Patient\ndefine \"A\": true\n",
                None,
                workload_id=bad,
                workload_version="1",
                kind="library",
            )


def test_only_a_missing_include_is_reported_as_not_found():
    contract = extract('define "A": 1\n', includes={"Common": COMMON})
    assert contract is not None

    def broken(alias: str, version: str | None) -> str | None:
        raise KeyError("index")

    with pytest.raises(KeyError, match="index"):
        extract_workload(
            HEADER + 'define "A": 1\n',
            broken,
            workload_id="w",
            workload_version="1",
            kind="library",
        )

    def absent(alias: str, version: str | None) -> str | None:
        raise LibraryNotFound(f"no {alias}")

    contract = extract_workload(
        HEADER + 'define "A": 1\n',
        absent,
        workload_id="w",
        workload_version="1",
        kind="library",
    )
    assert contract is not None


def test_markdown_escapes_text_that_comes_from_the_cql():
    contract = extract(
        "define \"<img src=x onerror=alert(1)>\": [Condition: \"Office Visit\"] C\n"
        "  where C.code.coding.display = '<img src=y>'\n"
    )
    markdown = render_listing(contract, format="markdown")
    assert "<img" not in markdown.replace("\\<img", "")
    assert "\\<img src=y\\>" in markdown
