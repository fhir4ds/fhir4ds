"""``fhir4ds enrich`` (compare, measure, input validation) and the claims ``--enrich`` flag.

The parts that need medterm4ds live in ``test_enrichment_engine.py``.
"""

from __future__ import annotations

import json

import pytest

from fhir4ds.cli.main import main


def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _record(outcome: str, targets: list, applied: list) -> dict:
    return {
        "schema_version": 1,
        "contract_version": "1.0.0",
        "terminology_release": "r1",
        "policy_digest": "d",
        "counters": {},
        "entries": [
            {
                "resource_ref": "Condition/A",
                "path": "code.coding[0]",
                "system": "ICD10CM",
                "code": "A",
                "version": None,
                "outcome": outcome,
                "canonical_display": "d",
                "targets": targets,
                "engine_findings": [],
                "applied_codes": applied,
            }
        ],
    }


TARGET = [
    {
        "source": "SNOMEDCT_US",
        "code": "1",
        "display": "x",
        "system_uri": "http://snomed.info/sct",
        "relationship": "equivalent",
        "fhir_equivalence": "equivalent",
        "match_type": None,
        "provenance": None,
    }
]


def test_the_enrich_command_is_registered():
    with pytest.raises(SystemExit):
        main(["enrich", "--help"])


def test_compare_writes_a_before_after_report(tmp_path):
    before, after, report = tmp_path / "b.json", tmp_path / "a.json", tmp_path / "r.json"
    _write(before, _record("unresolved", [], []))
    _write(after, _record("auto_enriched", TARGET, ["1"]))
    assert main(["enrich", "compare", str(before), str(after), "--out", str(report)]) == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["totals"]["newly_resolved"] == 1 and payload["release_changed"] is False


def test_measure_prints_precision_and_coverage(tmp_path, capsys):
    run, expectations = tmp_path / "run.json", tmp_path / "exp.json"
    _write(run, _record("auto_enriched", TARGET, ["1"]))
    _write(
        expectations, {"ICD10CM|A": {"outcome": "auto_enriched", "targets": [["SNOMEDCT_US", "1"]]}}
    )
    assert main(["enrich", "measure", str(run), str(expectations)]) == 0
    numbers = json.loads(capsys.readouterr().out)
    stats = numbers["ICD10CM->SNOMEDCT_US"]
    assert (stats["expected"], stats["expected_auto"], stats["outcome_agreement"]) == (1, 1, 1.0)
    assert (
        stats["unique"]
        == stats["occurrences"]
        == {
            "tp": 1,
            "fp": 0,
            "fn": 0,
            "unreviewed": 0,
            "precision": 1.0,
            "coverage": 1.0,
        }
    )
    assert stats["outcomes"] == {"auto_enriched": 1}


@pytest.mark.parametrize(
    "body",
    [
        "enrich compare {bad} {bad}",
        "enrich measure {run} {bad}",
        "enrich measure {bad} {run}",
        "enrich run --input {bad} --terminology-db x.duckdb --out {out}",
        "enrich run --input {paths_file} --terminology-db x.duckdb --out {out} --paths {paths}",
    ],
    ids=["compare", "expectations", "run-record", "input", "paths"],
)
def test_invalid_input_exits_2_and_names_the_problem(tmp_path, capsys, body):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    paths_file = tmp_path / "paths.json"
    paths_file.write_text('{"Condition": "code"}', encoding="utf-8")
    run = tmp_path / "run.json"
    _write(run, _record("validated", [], []))
    args = [
        a.format(bad=bad, run=run, paths_file=paths_file, paths=paths_file, out=tmp_path / "o")
        for a in body.split(" ")
    ]
    assert main(args) == 2, body
    assert "enrich:" in capsys.readouterr().err


def test_a_run_record_of_another_schema_is_invalid_input(tmp_path, capsys):
    bad = tmp_path / "bad.json"
    _write(bad, {"schema_version": 99, "entries": []})
    assert main(["enrich", "compare", str(bad), str(bad)]) == 2
    assert "schema" in capsys.readouterr().err


def test_claims_convert_refuses_enrich_without_a_terminology_database(tmp_path, capsys):
    from fhir4ds.claims.tests.fixtures import mapping_dict, write_csvs

    mapping = tmp_path / "mapping.json"
    _write(mapping, mapping_dict({"type": "csv", "tables": write_csvs(tmp_path / "csv")}))
    assert (
        main(["claims", "convert", str(mapping), "--out", str(tmp_path / "out"), "--enrich"]) == 2  # invalid command-line/config input exits 2 (documented exit-code table)
    )
    assert "--enrich needs --terminology-db" in capsys.readouterr().err


def test_measure_counts_distinct_gold_keys_not_occurrences_amux_348(tmp_path, capsys):
    """The public ``enrich measure`` CLI: a duplicated source occurrence of a gold
    code must not push outcome agreement past 1.0 (AMUX-348; was 2 occurrences over
    1 distinct gold key = 2.0). Occurrence-level agreement is reported separately."""
    run_path, expectations = tmp_path / "run.json", tmp_path / "exp.json"
    _write(run_path, _record("auto_enriched", TARGET, ["1"]))
    record = json.loads(run_path.read_text(encoding="utf-8"))
    record["entries"] = [dict(record["entries"][0]), dict(record["entries"][0])]
    _write(run_path, record)
    _write(
        expectations, {"ICD10CM|A": {"outcome": "auto_enriched", "targets": [["SNOMEDCT_US", "1"]]}}
    )
    assert main(["enrich", "measure", str(run_path), str(expectations)]) == 0
    stats = json.loads(capsys.readouterr().out)["ICD10CM->SNOMEDCT_US"]
    assert stats["expected"] == 1
    assert stats["outcome_agreement"] == 1.0  # one distinct gold key, was 2.0
    assert stats["outcome_agreement_occurrences"] == 1.0  # 2 of 2 occurrences, separately labelled
    assert stats["outcomes"] == {"auto_enriched": 2}


def test_an_output_location_that_cannot_be_written_is_a_run_failure(tmp_path, capsys):
    """CR2-P-003: exit 2 is for what the user typed; an I/O failure of the run
    itself is exit 1 in every CLI (ARCH-003)."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    before, after = tmp_path / "b.json", tmp_path / "a.json"
    _write(before, _record("unresolved", [], []))
    _write(after, _record("auto_enriched", TARGET, ["1"]))
    try:
        code = main(["enrich", "compare", str(before), str(after), "--out", str(locked / "r.json")])
    finally:
        locked.chmod(0o700)
    assert code == 1, capsys.readouterr()
    assert "Permission denied" in capsys.readouterr().err
