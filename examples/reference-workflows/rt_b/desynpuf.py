"""DE-SynPUF: one bounded mapping of an independent CMS claims source.

    python -m rt_b.desynpuf --dataset-root DIR --out DIR

``DIR`` holds ``DE1_0_2008_to_2010_Inpatient_Claims_Sample_1.csv`` and
``DE1_0_2008_Beneficiary_Summary_File_Sample_1.csv`` (or a slice of them with
the same headers). The expected figures are derived here from the CSV files
only, independently of the SQL normalization and of the converter.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import duckdb

from . import reconcile, synthea
from .run import assert_same_product, extract_json, load_ndjson_dir, run_cli, write_mapping

MAPPING = synthea.ROOT / "mappings" / "desynpuf_inpatient.json"
INPATIENT = "DE1_0_2008_to_2010_Inpatient_Claims_Sample_1.csv"
BENEFICIARY = "DE1_0_2008_Beneficiary_Summary_File_Sample_1.csv"
PROCEDURE_COLUMNS = tuple(f"ICD9_PRCDR_CD_{n}" for n in range(1, 7))
HCPCS_COLUMNS = tuple(f"HCPCS_CD_{n}" for n in range(1, 46))
DIAGNOSIS_COLUMNS = tuple(f"ICD9_DGNS_CD_{n}" for n in range(1, 11))
TABLES = ("beneficiary", "medical_header", "medical_line", "diagnosis")

# What this source does not carry, or carries in a form the contract cannot use.
UNSUPPORTED_FIELDS = (
    {"field": "total_submitted", "reason": "the file has no submitted charge; only payment and patient amounts"},
    {"field": "billing_provider_npi / facility_provider_npi", "reason": "PRVDR_NUM is a provider number (for example 2600GD), not an NPI"},
    {"field": "payer / eligibility", "reason": "no payer or coverage table in these two files"},
    {"field": "claim_version / cancel_flag", "reason": "DE-SynPUF records no revisions or cancellations"},
    {"field": "CLM_DRG_CD and the remaining 50 claim columns", "reason": "no contract field; not mapped in this bounded example"},
    {"field": "BENE_RACE_CD and the yearly summary columns", "reason": "no contract field; not mapped in this bounded example"},
)


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _amount(value: str) -> float:
    return float(value) if value else 0.0


def _filled(row: dict[str, str], columns: tuple[str, ...]) -> int:
    return sum(1 for column in columns if row.get(column))


def derive_expected(dataset_root: Path) -> dict[str, Any]:
    """Counts and totals from the CSV files alone."""
    inpatient = read_rows(dataset_root / INPATIENT)
    beneficiary = read_rows(dataset_root / BENEFICIARY)
    first = [r for r in inpatient if r["SEGMENT"] == "1"]
    claimants = {r["DESYNPUF_ID"] for r in inpatient}
    beneficiaries = {r["DESYNPUF_ID"] for r in beneficiary}
    amounts = defaultdict(set)
    for row in inpatient:
        amounts[row["CLM_ID"]].add((row["CLM_PMT_AMT"], row["NCH_BENE_IP_DDCTBL_AMT"], row["NCH_BENE_PTA_COINSRNC_LBLTY_AM"]))
    return {
        "derivation": "rt_b.desynpuf.derive_expected over the source CSV files only",
        "segment_rows": {"value": len(inpatient), "derivation": "rows in the inpatient claims file"},
        "claims": {"value": len({r["CLM_ID"] for r in inpatient}), "derivation": "distinct CLM_ID"},
        "claims_with_several_segments": {"value": len({r["CLM_ID"] for r in inpatient if r["SEGMENT"] != "1"}), "derivation": "claims with a segment other than 1"},
        "claims_with_segment_level_amounts": {"value": sum(1 for v in amounts.values() if len(v) > 1), "derivation": "claims whose payment or deductible differs between segments"},
        "claimants": {"value": len(claimants), "derivation": "distinct DESYNPUF_ID in the claims file"},
        "claimants_missing_from_beneficiary_file": {"value": len(claimants - beneficiaries), "derivation": "claimants with no beneficiary row"},
        "beneficiaries": {"value": len(beneficiary), "derivation": "rows in the beneficiary file"},
        "lines": {
            "value": sum(_filled(r, PROCEDURE_COLUMNS) + _filled(r, HCPCS_COLUMNS) for r in inpatient),
            "derivation": "non-empty ICD9_PRCDR_CD_1..6 and HCPCS_CD_1..45 cells, every segment",
        },
        "diagnoses": {
            "value": sum(_filled(r, ("ADMTNG_ICD9_DGNS_CD",)) + _filled(r, DIAGNOSIS_COLUMNS) for r in first),
            "derivation": "non-empty ADMTNG_ICD9_DGNS_CD and ICD9_DGNS_CD_1..10 cells on segment 1",
        },
        # An empty amount cell is read as no amount; how many there are is reported.
        "paid": {"value": round(sum(_amount(r["CLM_PMT_AMT"]) for r in first), 2), "derivation": "sum of CLM_PMT_AMT on segment 1"},
        "patient_paid": {
            "value": round(sum(_amount(r["NCH_BENE_IP_DDCTBL_AMT"]) + _amount(r["NCH_BENE_PTA_COINSRNC_LBLTY_AM"]) for r in first), 2),
            "derivation": "sum of deductible plus coinsurance on segment 1",
        },
        "rows_with_blank_amounts": {
            "value": sum(1 for r in first if not r["CLM_PMT_AMT"] or not r["NCH_BENE_IP_DDCTBL_AMT"] or not r["NCH_BENE_PTA_COINSRNC_LBLTY_AM"]),
            "derivation": "segment 1 rows with an empty payment, deductible or coinsurance cell (read as no amount)",
        },
        "rows_with_attending_npi": {"value": sum(1 for r in first if r["AT_PHYSN_NPI"]), "derivation": "segment 1 rows with an attending physician NPI"},
    }


def prepare(dataset_root: Path, db_path: Path) -> dict[str, int]:
    if db_path.exists():
        db_path.unlink()
    con = duckdb.connect(str(db_path))
    try:
        for table, source in (("inpatient", INPATIENT), ("beneficiary", BENEFICIARY)):
            con.execute(
                f"CREATE OR REPLACE TABLE desynpuf_{table} AS "
                "SELECT * FROM read_csv(?, header = true, all_varchar = true)",
                [str(Path(dataset_root) / source)],
            )
        con.execute((synthea.SQL_DIR / "desynpuf_inpatient.sql").read_text())
        order = {
            "beneficiary": "beneficiary_id",
            "medical_header": "claim_id, claim_version",
            "medical_line": "claim_id, claim_version, line_number",
            "diagnosis": "claim_id, claim_version, sequence",
        }
        for table in TABLES:
            view = f"desynpuf_contract_{table}"
            con.execute(f"CREATE OR REPLACE TABLE {view}__base AS SELECT * FROM {view} ORDER BY {order[table]}")
            con.execute(f"DROP VIEW {view}")
            con.execute(f"ALTER TABLE {view}__base RENAME TO {view}")
            synthea.add_missing_contract_columns(con, view, table)
        counts = {t: con.execute(f"SELECT count(*) FROM desynpuf_contract_{t}").fetchone()[0] for t in TABLES}
    finally:
        con.close()
    return counts


def slice_sample(source: Path, dest: Path) -> dict[str, int]:
    """Write a small slice with the full headers: the first claimant and the first
    claimant who has a two-segment claim, with all of their rows."""
    dest.mkdir(parents=True, exist_ok=True)
    inpatient = read_rows(Path(source) / INPATIENT)
    claimants = [inpatient[0]["DESYNPUF_ID"]]
    second = next((r["DESYNPUF_ID"] for r in inpatient if r["SEGMENT"] != "1"), None)
    if second and second not in claimants:
        claimants.append(second)
    chosen = set(claimants)
    written: dict[str, int] = {}
    for name, key in ((INPATIENT, "DESYNPUF_ID"), (BENEFICIARY, "DESYNPUF_ID")):
        rows = [r for r in read_rows(Path(source) / name) if r[key] in chosen]
        _write_csv(dest / name, rows, list(rows[0].keys()))
        written[name] = len(rows)
    return written


def _write_csv(path: Path, rows: list[dict[str, str]], columns: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run_desynpuf(dataset_root: Path, out: Path) -> dict[str, Any]:
    product = assert_same_product()
    out.mkdir(parents=True, exist_ok=True)
    expected = derive_expected(dataset_root)
    db = out / "desynpuf.duckdb"
    counts = prepare(dataset_root, db)
    mapping = write_mapping(MAPPING, "desynpuf-1", out / "mapping.json")
    preflight_code, preflight_text, _ = run_cli(["claims", "preflight", str(mapping), "--db", str(db)])
    preflight = extract_json(preflight_text, require="ok")
    ndjson = out / "ndjson"
    code, convert_text, stderr = run_cli(
        ["claims", "convert", str(mapping), "--out", str(ndjson), "--load", "--db", str(db)]
    )
    report = extract_json(convert_text, require="mapping_id")
    loaded = extract_json(convert_text, require="loaded_resources")
    resources = load_ndjson_dir(ndjson) if ndjson.is_dir() else []
    accepted = code == 0
    counts["payer"] = 0
    counts["eligibility"] = 0
    con = duckdb.connect(str(db), read_only=True)
    try:
        claim_beneficiary = {str(a): str(b) for a, b in con.execute("SELECT claim_id, beneficiary_id FROM desynpuf_contract_medical_header").fetchall()}
        headers = [dict(zip(("claim_id", "claim_version", "cancel_flag"), row, strict=True)) for row in con.execute("SELECT claim_id, claim_version, cancel_flag FROM desynpuf_contract_medical_header").fetchall()]
    finally:
        con.close()
    reconciliation = reconcile.reconciliation_table(counts, resources, accepted)
    comparisons = _comparisons(counts, expected)
    return {
        "dataset_root": str(dataset_root),
        "product": product,
        "accepted": accepted,
        "exit_code": code,
        "preflight_exit_code": preflight_code,
        "preflight_ok": (preflight or {}).get("ok"),
        "reports_read": {"preflight": preflight is not None, "convert": report is not None, "loaded": loaded is not None},
        "preflight_findings": dict(sorted(Counter(
            f"{f.get('severity')} {f.get('rule')}" for f in (preflight or {}).get("findings", [])
        ).items())),
        "convert_findings": dict(sorted(Counter(
            f"{f.get('severity')} {f.get('rule')}" for f in (report or {}).get("findings", [])
        ).items())),
        "resources_by_type": (report or {}).get("resources_by_type"),
        "loaded_resources": (loaded or {}).get("loaded_resources"),
        "resources_on_disk": sum(1 for path in sorted(ndjson.glob("*.ndjson")) for line in path.read_text().splitlines() if line.strip()) if ndjson.is_dir() else 0,
        "profile_coverage": (report or {}).get("coverage"),
        "contract_counts": counts,
        "expected": expected,
        "independent_derivation_agrees": comparisons,
        "reconciliation": reconciliation,
        "unaccounted": sum(r["unaccounted"] for r in reconciliation),
        "disagreements": reconcile.compare_active_state(reconcile.expected_active_state(headers), reconcile.state_from_resources(resources)),
        "patient_isolation_violations": reconcile.patient_isolation_violations(resources, claim_beneficiary),
        "version_isolation_violations": reconcile.version_isolation_violations(resources),
        "content_digest": reconcile.content_digest(resources),
        "unsupported_fields": list(UNSUPPORTED_FIELDS),
        "stderr_tail": stderr.strip().splitlines()[-3:] if not accepted else [],
    }


def _comparisons(counts: dict[str, int], expected: dict[str, Any]) -> list[dict[str, Any]]:
    """The SQL normalization against the independent derivation, figure by figure."""
    pairs = (("beneficiary", "beneficiaries"), ("medical_header", "claims"), ("medical_line", "lines"), ("diagnosis", "diagnoses"))
    return [
        {"contract_table": table, "sql": counts[table], "independent": expected[key]["value"], "agrees": counts[table] == expected[key]["value"]}
        for table, key in pairs
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_b.desynpuf", description=__doc__)
    parser.add_argument("--dataset-root", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    result = run_desynpuf(Path(args.dataset_root), Path(args.out))
    (Path(args.out) / "desynpuf_report.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
    # A report that could not be read is a failure, not an empty findings list (review CR-002).
    ok = result["accepted"] and all(result["reports_read"].values()) and result["preflight_exit_code"] == 0
    ok = ok and result["unaccounted"] == 0 and all(c["agrees"] for c in result["independent_derivation_agrees"])
    ok = ok and result["loaded_resources"] == result["resources_on_disk"]
    ok = ok and not result["disagreements"] and not result["patient_isolation_violations"] and not result["version_isolation_violations"]
    print(
        f"ok={ok} accepted={result['accepted']} claims={result['contract_counts']['medical_header']} "
        f"lines={result['contract_counts']['medical_line']} diagnoses={result['contract_counts']['diagnosis']} "
        f"unaccounted={result['unaccounted']} agrees={[c['agrees'] for c in result['independent_derivation_agrees']]}"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
