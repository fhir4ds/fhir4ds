"""Derive the expected facts for a dataset from its SOURCE rows only.

This script never reads converter output. It restates the mapping rules in plain
Python over the CSV files so that the integration test compares two independent
derivations of the same source: this one and the SQL normalization the converter
consumes. If the two disagree, one of them is wrong; neither is trusted by default.

    python -m rt_b.derive_expected --dataset-root fixtures/synthea_v4_tutorial --out expected/synthea_v4_tutorial.json
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

INSTITUTIONAL_CLASSES = frozenset({"inpatient", "emergency", "hospice", "virtual"})
NO_END = "1970-01-01"


def _rows(csv_dir: Path, name: str) -> list[dict[str, str]]:
    with (csv_dir / f"{name}.csv").open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _day(value: str) -> str:
    return value[:10]


def derive(dataset_root: Path) -> dict[str, Any]:
    csv_dir = Path(dataset_root) / "csv"
    patients = _rows(csv_dir, "patients")
    claims = _rows(csv_dir, "claims")
    tx = _rows(csv_dir, "claims_transactions")
    encounters = _rows(csv_dir, "encounters")
    medications = _rows(csv_dir, "medications")
    transitions = _rows(csv_dir, "payer_transitions")
    payers = _rows(csv_dir, "payers")

    drug_lines = {(m["ENCOUNTER"], m["CODE"]) for m in medications}
    class_of = {e["Id"]: e["ENCOUNTERCLASS"] for e in encounters}

    charge_lines = [r for r in tx if r["TYPE"] == "CHARGE"]
    lines_of: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in charge_lines:
        lines_of[row["CLAIMID"]].append(row)

    def claim_type(claim_id: str) -> str:
        lines = lines_of.get(claim_id, [])
        if lines and all((r["APPOINTMENTID"], r["PROCEDURECODE"]) in drug_lines for r in lines):
            return "pharmacy"
        classes = [class_of.get(r["APPOINTMENTID"], "") for r in lines]
        if classes and min(classes) in INSTITUTIONAL_CLASSES:
            return "institutional"
        return "professional"

    types = Counter(claim_type(c["Id"]) for c in claims)

    def _end(row: dict[str, str]) -> str | None:
        """The charge end after the reference cohort's open-end rule (restates synthea_charge_end):
        the placeholder, a reversed date or an empty TODATE all state no end. The comparison is
        over the first ten characters as text, like the SQL."""
        to_date, from_date = _day(row["TODATE"]), _day(row["FROMDATE"])
        if to_date == NO_END or to_date == "" or to_date < from_date:
            return None
        return to_date

    # An empty TODATE is open, not reversed - the same reading as the SQL, where an empty cell
    # is NULL. Counted per CLAIM (distinct CLAIMID), on CHARGE rows only.
    reversed_claims = {r["CLAIMID"] for r in charge_lines
                       if _day(r["TODATE"]) not in (NO_END, "") and _day(r["TODATE"]) < _day(r["FROMDATE"])}

    charges = sum(float(r["AMOUNT"]) for r in tx if r["TYPE"] == "CHARGE")
    transfers_in = sum(float(r["TRANSFERS"]) for r in tx if r["TYPE"] == "TRANSFERIN")
    transfers_out = sum(float(r["TRANSFERS"]) for r in tx if r["TYPE"] == "TRANSFEROUT")
    payments = sum(float(r["PAYMENTS"]) for r in tx if r["TYPE"] == "PAYMENT")
    copays = sum(float(r["PAYMENTS"]) for r in tx if r["TYPE"] == "PAYMENT" and r["METHOD"] == "COPAY")

    coverage = [t for t in transitions if t["MEMBERID"]]

    return {
        "derivation": "rt_b.derive_expected over the source CSV files only",
        "beneficiaries": {"value": len(patients), "derivation": "rows in patients.csv"},
        "claims": {"value": len(claims), "derivation": "rows in claims.csv (one per claim id)"},
        "claim_types": {
            "value": dict(sorted(types.items())),
            "derivation": "pharmacy when every CHARGE line matches medications.csv on (encounter, code); "
            "institutional when the earliest linked encounter class is inpatient/emergency/hospice/virtual; "
            "otherwise professional",
        },
        "lines": {"value": len(charge_lines), "derivation": "claims_transactions rows with TYPE = CHARGE"},
        "diagnoses": {
            "value": sum(1 for c in claims for n in range(1, 9) if c[f"DIAGNOSIS{n}"]),
            "derivation": "non-empty DIAGNOSIS1..8 cells across claims.csv",
        },
        "coverage_periods": {
            "value": len(coverage),
            "derivation": "payer_transitions rows with a non-empty MEMBERID",
            "coverage_rows_without_member_id": {"value": len(transitions) - len(coverage), "derivation": "payer_transitions rows with an empty MEMBERID (not mappable: plan_id is required)"},
        },
        "distinct_coverage_periods": {
            "value": len({(t["PATIENT"], _day(t["START_DATE"]), _day(t["END_DATE"])) for t in coverage}),
            "derivation": "distinct (patient, start date, end date) over mappable coverage rows",
        },
        "payers": {"value": len(payers), "derivation": "rows in payers.csv"},
        "amounts": {
            "charges": round(charges, 2),
            "transfers_in": round(transfers_in, 2),
            "transfers_out": round(transfers_out, 2),
            "payments": round(payments, 2),
            "copays": round(copays, 2),
            "submitted": round(charges + transfers_in - transfers_out, 2),
            "derivation": "CHARGE rows carry AMOUNT; PAYMENT rows carry PAYMENTS; transfer rows carry TRANSFERS; "
            "submitted = charges + transfers in - transfers out",
        },
        "lines_with_open_end": {
            "value": sum(1 for r in charge_lines if _day(r["TODATE"]) == NO_END),
            "derivation": f"CHARGE rows whose TODATE is the placeholder {NO_END}",
        },
        "claims_with_reversed_period": {
            "value": len(reversed_claims),
            "claim_ids": sorted(reversed_claims),
            "derivation": "distinct CLAIMIDs with a CHARGE row whose TODATE is neither empty nor the "
                          f"placeholder {NO_END} and precedes FROMDATE (first ten characters, as text); "
                          "read as an open end (owner ruling 2026-12-24, FHIR4-186)",
        },
        "claims_with_open_period": {
            "value": sum(1 for lines in lines_of.values() if not any(_end(r) for r in lines)),
            "derivation": "claims with at least one CHARGE row in which no charge row states an end "
                          "(every TODATE is empty, the placeholder "
                          f"{NO_END}, or precedes FROMDATE); a claim with no CHARGE row is not counted",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_b.derive_expected", description=__doc__)
    parser.add_argument("--dataset-root", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    facts = derive(Path(args.dataset_root))
    Path(args.out).write_text(json.dumps(facts, indent=2) + "\n")
    print(json.dumps({k: v["value"] for k, v in facts.items() if isinstance(v, dict) and "value" in v}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
