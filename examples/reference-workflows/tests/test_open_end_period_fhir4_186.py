"""FHIR4-186: in the reference cohort's normalization, a claim period that ends before it starts
is an OPEN end (owner ruling 2026-12-24: a mapping decision for the reference cohort, not a
product change). The rule sits in RT-B's SQL beside the ``1970-01-01`` placeholder rule, and its
count is derived independently from the source rows by ``rt_b.derive_expected``.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import duckdb
from rt_b import derive_expected, synthea

from fhir4ds.cli.main import main

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "fixtures" / "synthea_v4_tutorial"


def _dataset_with_one_reversed_charge(tmp_path: Path) -> tuple[Path, str, str]:
    """A copy of the tutorial fixture in which ONE charge row's TODATE precedes its FROMDATE."""
    dataset = tmp_path / "dataset"
    (dataset / "csv").mkdir(parents=True)
    for source in sorted((FIXTURE / "csv").glob("*.csv")):
        (dataset / "csv" / source.name).write_bytes(source.read_bytes())
    path = dataset / "csv" / "claims_transactions.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
        fieldnames = list(rows[0])
    charges_per_claim = Counter(r["CLAIMID"] for r in rows if r["TYPE"] == "CHARGE")
    single = [r for r in rows if r["TYPE"] == "CHARGE" and r["TODATE"][:10] != "1970-01-01"
              and charges_per_claim[r["CLAIMID"]] == 1]
    victim = single[0]
    victim["TODATE"] = (date.fromisoformat(victim["FROMDATE"][:10]) - timedelta(days=1)).isoformat() + "T00:00:00Z"
    assert victim["TODATE"] < victim["FROMDATE"] and victim["TODATE"] != "1970-01-01"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return dataset, victim["CLAIMID"], victim["FROMDATE"][:10]


def test_the_expected_count_is_derived_from_the_source_rows(tmp_path: Path):
    assert derive_expected.derive(FIXTURE)["claims_with_reversed_period"]["value"] == 0
    dataset, claim_id, _ = _dataset_with_one_reversed_charge(tmp_path)
    fact = derive_expected.derive(dataset)["claims_with_reversed_period"]
    assert fact["value"] == 1 and fact["claim_ids"] == [claim_id]


def test_the_sql_reads_a_reversed_charge_end_as_an_open_end_and_the_product_accepts_the_feed(tmp_path: Path):
    dataset, claim_id, victim_from = _dataset_with_one_reversed_charge(tmp_path)
    facts = derive_expected.derive(dataset)
    db = tmp_path / "source.duckdb"
    con = duckdb.connect(str(db))
    try:
        synthea.load_synthea_csv(con, dataset / "csv")
        synthea.materialize(con)
        through = con.execute(
            "SELECT through_date FROM synthea_contract_medical_header WHERE claim_id = ?", [claim_id]).fetchone()[0]
        open_ends = con.execute(
            "SELECT count(*) FROM synthea_contract_medical_header h WHERE through_date IS NULL AND claim_id IN "
            "(SELECT claim_id FROM synthea_line WHERE tx_type = 'CHARGE')").fetchone()[0]
        line_ends = con.execute(
            "SELECT count(*) FROM synthea_line WHERE to_date IS NOT NULL AND to_date < from_date").fetchone()[0]
        victim_line_end = con.execute(
            "SELECT to_date FROM synthea_line WHERE tx_type = 'CHARGE' AND claim_id = ? AND from_date = ?",
            [claim_id, victim_from]).fetchall()
    finally:
        con.close()
    assert through is None, "the claim's period ends before it starts: the end is open"
    assert open_ends == facts["claims_with_open_period"]["value"]
    # the line view reads the same rule: no line carries an end before its start
    assert line_ends == 0 and victim_line_end == [(None,)]
    # the product's refusal is untouched: the normalised feed passes it
    mapping = json.loads((ROOT / "mappings" / "synthea_v4_csv.json").read_text(encoding="utf-8"))
    mapping_file = tmp_path / "mapping.json"
    mapping_file.write_text(json.dumps(mapping), encoding="utf-8")
    assert main(["claims", "preflight", str(mapping_file), "--db", str(db)]) == 0


def test_the_placeholder_rule_is_unchanged():
    """The 1970-01-01 sentinel is still an open end and is not counted as a reversed period."""
    facts = derive_expected.derive(FIXTURE)
    assert facts["lines_with_open_end"]["value"] > 0 and facts["claims_with_reversed_period"]["value"] == 0


def test_a_claim_with_one_reversed_and_one_valid_charge_end_keeps_the_valid_end(tmp_path: Path):
    dataset, _, _ = _dataset_with_one_reversed_charge(tmp_path)
    path = dataset / "csv" / "claims_transactions.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
        fieldnames = list(rows[0])
    reversed_row = next(r for r in rows if r["TYPE"] == "CHARGE" and r["TODATE"][:10] < r["FROMDATE"][:10]
                        and r["TODATE"][:10] != "1970-01-01")
    valid = dict(reversed_row)
    valid["ID"] = valid["ID"] + "-valid"
    valid["TODATE"] = (date.fromisoformat(valid["FROMDATE"][:10]) + timedelta(days=1)).isoformat() + "T00:00:00Z"
    rows.append(valid)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    facts = derive_expected.derive(dataset)
    assert facts["claims_with_reversed_period"]["value"] == 1          # still counted ...
    assert facts["claims_with_open_period"]["value"] == facts_open_ends_of_fixture()  # ... but the claim is not open
    con = duckdb.connect(str(tmp_path / "mixed.duckdb"))
    try:
        synthea.load_synthea_csv(con, dataset / "csv")
        synthea.materialize(con)
        through = con.execute(
            "SELECT through_date FROM synthea_contract_medical_header WHERE claim_id = ?",
            [reversed_row["CLAIMID"]]).fetchone()[0]
    finally:
        con.close()
    assert through == valid["TODATE"][:10]


def facts_open_ends_of_fixture() -> int:
    return derive_expected.derive(FIXTURE)["claims_with_open_period"]["value"]


def test_an_empty_charge_end_is_open_and_is_not_counted_as_reversed(tmp_path: Path):
    """An empty TODATE states no end; it is not a reversed period. Both derivations agree."""
    dataset, claim_id, _ = _dataset_with_one_reversed_charge(tmp_path)
    path = dataset / "csv" / "claims_transactions.csv"
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle, restval=""))
        fieldnames = list(rows[0])
    row = next(r for r in rows if r["TYPE"] == "CHARGE" and r["TODATE"][:10] < r["FROMDATE"][:10]
               and r["TODATE"][:10] != "1970-01-01")
    row["TODATE"] = ""
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    facts = derive_expected.derive(dataset)
    assert facts["claims_with_reversed_period"]["value"] == 0
    con = duckdb.connect(str(tmp_path / "empty.duckdb"))
    try:
        synthea.load_synthea_csv(con, dataset / "csv")
        synthea.materialize(con)
        through = con.execute(
            "SELECT through_date FROM synthea_contract_medical_header WHERE claim_id = ?", [claim_id]).fetchone()[0]
        open_ends = con.execute(
            "SELECT count(*) FROM synthea_contract_medical_header h WHERE through_date IS NULL AND claim_id IN "
            "(SELECT claim_id FROM synthea_line WHERE tx_type = 'CHARGE')").fetchone()[0]
    finally:
        con.close()
    assert through is None and open_ends == facts["claims_with_open_period"]["value"]
