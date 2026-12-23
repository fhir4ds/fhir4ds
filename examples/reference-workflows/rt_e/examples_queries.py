"""Example queries (RT-E), each timed: cohort and encounter summaries, and a small SQL-on-FHIR
ExplanationOfBenefit extract.

The first two read the staged ``resources`` table with plain SQL. The extract is a ViewDefinition
authored by this workflow (``resources/ExplanationOfBenefit.extract.json``) run through the public
``fhir4ds.generate_view_sql``. It is SQL-on-FHIR, NOT OMOP: the OMOP composition consumes no
ExplanationOfBenefit, which is one of the named gaps.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import common

VD_PATH = Path(__file__).with_name("resources") / "ExplanationOfBenefit.extract.json"

SUMMARIES = {
    "patients_by_gender_and_age_band": """
        SELECT COALESCE(json_extract_string(resource, '$.gender'), '(none)') AS gender,
               CASE WHEN age < 18 THEN '0-17' WHEN age < 40 THEN '18-39' WHEN age < 65 THEN '40-64'
                    WHEN age < 80 THEN '65-79' ELSE '80+' END AS age_band,
               count(*) AS patients
        FROM (SELECT resource,
                     date_diff('year', CAST(json_extract_string(resource, '$.birthDate') AS DATE), DATE '2026-01-01') AS age
              FROM resources WHERE resourceType = 'Patient')
        GROUP BY 1, 2 ORDER BY 1, 2""",
    "encounters_per_patient_and_class": """
        SELECT COALESCE(json_extract_string(resource, '$.class.code'), '(none)') AS encounter_class,
               count(*) AS encounters, count(DISTINCT patient_ref) AS patients,
               CAST(count(*) * 1.0 / count(DISTINCT patient_ref) AS DECIMAL(10, 2)) AS encounters_per_patient
        FROM resources WHERE resourceType = 'Encounter' GROUP BY 1 ORDER BY 1""",
}


def eob_view_definition() -> dict:
    return json.loads(VD_PATH.read_text(encoding="utf-8"))


def eob_extract_sql(source_table: str = "resources") -> str:
    import fhir4ds

    return fhir4ds.generate_view_sql(eob_view_definition(), source_table=source_table)


def run_queries(warehouse: Path, *, source_table: str = "resources", include_extract: bool = True) -> dict:
    """Run every query on the built warehouse through the product's connection; record rows and wall time."""
    import fhir4ds

    con = fhir4ds.create_connection(database=str(warehouse))
    out: dict = {}
    try:
        has_eob = con.execute("SELECT count(*) FROM resources WHERE resourceType = 'ExplanationOfBenefit'").fetchone()[0]
        queries = dict(SUMMARIES)
        if include_extract and has_eob:
            queries["eob_extract_sql_on_fhir"] = eob_extract_sql(source_table)
        elif include_extract:
            out["eob_extract_sql_on_fhir"] = {"skipped": "the input has no ExplanationOfBenefit resources"}
        for name, sql in queries.items():
            started = time.perf_counter()
            cur = con.execute(sql)
            columns = [d[0] for d in cur.description]
            rows = cur.fetchall()
            out[name] = {"columns": columns, "rows": rows, "seconds": round(time.perf_counter() - started, 4)}
    finally:
        con.close()
    return out
