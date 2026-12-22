"""Synthea v4 CSV cohort handling for the RT-B reference workflow.

Normalization is SQL (``sql/synthea_v4_claims.sql``); this module only registers the
raw CSV files as all-VARCHAR tables, installs the contract views and materializes
them when a scenario has to change rows.
"""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SQL_DIR = ROOT / "sql"
EXPECTED_DIR = ROOT / "expected"

# Raw files the normalization reads. Synthea writes lowercase names.
SYNTHEA_CSV_FILES = (
    "patients",
    "claims",
    "claims_transactions",
    "encounters",
    "medications",
    "immunizations",
    "payer_transitions",
    "payers",
)

# The contract tables the normalization produces, in dependency order.
SYNTHEA_CONTRACT_TABLES = (
    "beneficiary",
    "eligibility",
    "payer",
    "medical_header",
    "medical_line",
    "diagnosis",
)

# Raw tables keyed by the patient column, used when slicing a cohort.
_PATIENT_COLUMN = {
    "patients": "Id",
    "claims": "PATIENTID",
    "claims_transactions": "PATIENTID",
    "encounters": "PATIENT",
    "medications": "PATIENT",
    "immunizations": "PATIENT",
    "payer_transitions": "PATIENT",
}

# Tables that are not patient specific and are copied whole.
_WHOLE_TABLES = ("payers",)


def generator_headers() -> dict[str, list[str]]:
    """Column headers of each raw file, as written by Synthea v4.0.0.

    Captured once from the generator's output and pinned in
    ``expected/synthea_v4_csv_headers.json`` so a fixture can be checked against it.
    """
    pinned = json.loads((EXPECTED_DIR / "synthea_v4_csv_headers.json").read_text())
    missing = set(SYNTHEA_CSV_FILES) - set(pinned)
    if missing:
        raise RuntimeError(f"pinned headers lack {sorted(missing)}")
    return {name: pinned[name] for name in SYNTHEA_CSV_FILES}


def read_headers(csv_dir: Path) -> dict[str, list[str]]:
    """Header row of each raw file present in ``csv_dir``."""
    out: dict[str, list[str]] = {}
    for name in SYNTHEA_CSV_FILES:
        path = csv_dir / f"{name}.csv"
        if not path.is_file():
            raise FileNotFoundError(f"Synthea CSV missing: {path}")
        with path.open(newline="", encoding="utf-8") as handle:
            out[name] = next(csv.reader(handle))
    return out


def check_headers(csv_dir: Path) -> None:
    """Fail unless every raw file carries the generator's header verbatim."""
    actual = read_headers(csv_dir)
    for name, expected in generator_headers().items():
        if actual[name] != expected:
            extra = sorted(set(actual[name]) - set(expected))
            absent = sorted(set(expected) - set(actual[name]))
            raise ValueError(
                f"{name}.csv does not match the Synthea v4.0.0 header "
                f"(unexpected columns {extra}, missing columns {absent})"
            )


def load_synthea_csv(con, csv_dir: Path) -> dict[str, int]:
    """Register each raw CSV as an all-VARCHAR table ``synthea_<name>``.

    Everything is read as text so that codes keep their spelling and leading
    zeros; the SQL layer casts the few columns that are numbers.
    """
    csv_dir = Path(csv_dir)
    check_headers(csv_dir)
    counts: dict[str, int] = {}
    for name in SYNTHEA_CSV_FILES:
        con.execute(
            f"CREATE OR REPLACE TABLE synthea_{name} AS "
            "SELECT * FROM read_csv(?, header = true, all_varchar = true)",
            [str(csv_dir / f"{name}.csv")],
        )
        counts[name] = con.execute(f"SELECT count(*) FROM synthea_{name}").fetchone()[0]
    return counts


def create_contract_views(con) -> None:
    """Install the contract views defined by the normalization SQL."""
    con.execute((SQL_DIR / "synthea_v4_claims.sql").read_text())


def materialize(con) -> None:
    """Turn the contract views into tables with identical contents and order.

    Row order is fixed by the primary key so that two runs of the same input
    produce identical bytes.
    """
    create_contract_views(con)
    order = {
        "beneficiary": "beneficiary_id",
        "eligibility": "beneficiary_id, plan_id, payer_id, start_date",
        "payer": "payer_id",
        "medical_header": "claim_id, claim_version",
        "medical_line": "claim_id, claim_version, line_number",
        "diagnosis": "claim_id, claim_version, sequence",
    }
    for table in SYNTHEA_CONTRACT_TABLES:
        view = f"synthea_contract_{table}"
        con.execute(
            f"CREATE OR REPLACE TABLE {view}__base AS "
            f"SELECT * FROM {view} ORDER BY {order[table]}"
        )
        con.execute(f"DROP VIEW {view}")
        con.execute(f"ALTER TABLE {view}__base RENAME TO {view}")
        add_missing_contract_columns(con, view, table)


# DuckDB types for contract fields the normalization leaves unbound.
_UNBOUND_TYPE = {"string": "VARCHAR", "date": "VARCHAR", "decimal": "DECIMAL(38, 2)",
                 "integer": "BIGINT"}


def add_missing_contract_columns(con, table_name: str, contract_table: str) -> None:
    """Add every contract field the normalization did not produce, as NULL.

    A feed table carries the whole contract so that a later delivery can set a
    field this source leaves empty (for example a cancellation flag).
    """
    from fhir4ds.claims import CONTRACT_TABLES

    present = {row[0] for row in con.execute(f"DESCRIBE {table_name}").fetchall()}
    for field in CONTRACT_TABLES[contract_table].fields:
        if field.name not in present:
            con.execute(
                f"ALTER TABLE {table_name} ADD COLUMN {field.name} {_UNBOUND_TYPE[field.type]} DEFAULT NULL"
            )


def contract_row_counts(con) -> dict[str, int]:
    return {
        table: con.execute(f"SELECT count(*) FROM synthea_contract_{table}").fetchone()[0]
        for table in SYNTHEA_CONTRACT_TABLES
    }


def read_fhir_directory(fhir_dir: Path) -> list[dict]:
    """Every resource in a Synthea FHIR directory (bundles and information files)."""
    resources: list[dict] = []
    for path in sorted(Path(fhir_dir).glob("*.json")):
        bundle = json.loads(path.read_text())
        resources.extend(entry["resource"] for entry in bundle.get("entry", []))
    return resources


def slice_cohort(source_csv: Path, source_fhir: Path, patient_ids: set[str], dest: Path) -> dict[str, int]:
    """Write a sub-cohort: every row of the chosen patients, plus whole-file tables."""
    dest_csv = dest / "csv"
    dest_fhir = dest / "fhir"
    dest_csv.mkdir(parents=True, exist_ok=True)
    dest_fhir.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}
    for name in SYNTHEA_CSV_FILES:
        src = source_csv / f"{name}.csv"
        with src.open(newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            header = next(reader)
            rows = list(reader)
        if name not in _WHOLE_TABLES:
            col = header.index(_PATIENT_COLUMN[name])
            rows = [row for row in rows if row[col] in patient_ids]
        with (dest_csv / src.name).open("w", newline="", encoding="utf-8") as out:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)
        written[name] = len(rows)
    bundles = 0
    for path in sorted(source_fhir.glob("*.json")):
        if "_" in path.stem:
            pid = path.stem.split("_", 1)[1].rsplit("_", 1)[1]
            if pid not in patient_ids:
                continue
        shutil.copyfile(path, dest_fhir / path.name)
        bundles += 1
    written["fhir_files"] = bundles
    return written
