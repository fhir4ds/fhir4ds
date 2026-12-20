"""Assessment cost on a large snapshot (CR-001).

A value-set condition must not cost (rows x value-set codes) JSON extractions:
each row's condition is evaluated once, over columns extracted once, before the
grouped counts. The bound is generous against the measured cost of the
one-extraction-per-row shape (~1 s here) and far below the nested-loop shape it
replaces (over a minute for this input).
"""

from __future__ import annotations

import dataclasses
import re
import time

import duckdb

from fhir4ds.workload import (
    PredicateInfo,
    PredicateValue,
    RequirementKind,
    Scalar,
    TerminologyInfo,
    TerminologyKind,
    assess_workload,
)
from fhir4ds.workload.assess import build_grouped_query

from .test_assess_workload import contract, requirement

ROWS = 200_000
CODES = 120
URL = "http://vs/scale"


def scale_database() -> duckdb.DuckDBPyConnection:
    db = duckdb.connect()
    db.execute("CREATE TABLE resources(id VARCHAR, resourceType VARCHAR, resource JSON, patient_id VARCHAR)")
    # one document per row with a coding at `code`, `~900` bytes like a real Observation
    filler = "repeat('x', 800)"
    db.execute(
        """
        INSERT INTO resources
        SELECT 'o' || i, 'Observation',
               '{' || '"resourceType":"Observation","id":"o' || i || '","status":"final",'
                  || '"subject":{"reference":"Patient/p' || (i % 5000) || '"},'
                  || '"code":{"coding":[{"system":"http://sn","code":"C' || (i % 120) || '"}]},'
                  || '"valueQuantity":{"value":' || i || ',"unit":"%"},'
                  || '"note":"' || FILLER || '"' || '}',
               'p' || (i % 5000)
        FROM range(ROWS) AS t(i)
        """.replace("FILLER", filler).replace("ROWS", str(ROWS)).replace("% 120", f"% {CODES}")
    )
    db.execute("CREATE TABLE valueset_codes(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
    db.execute(
        f"INSERT INTO valueset_codes SELECT '{URL}', 'http://sn', 'C' || i, NULL FROM range({CODES}) AS t(i)"
    )
    return db


def test_a_value_set_condition_costs_one_extraction_per_row():
    db = scale_database()
    value_set = dataclasses.replace(
        requirement(RequirementKind.TERMINOLOGY, "Observation", element_path="code",
                    terminology=TerminologyInfo(TerminologyKind.VALUESET, "SCALE", URL)),
        id="vs",
    )
    predicate = dataclasses.replace(
        requirement(RequirementKind.PREDICATE, "Observation", element_path="status",
                    predicate=PredicateInfo("status", "=", PredicateValue("string", "'final'", (Scalar("string", "final"),)))),
        id="pred",
    )
    assessment = contract(value_set, predicate)
    started = time.perf_counter()
    result = assess_workload(assessment, db)
    elapsed = time.perf_counter() - started
    rows = {row.requirement_id: row for row in result.requirements}
    assert rows["vs"].matching_records == ROWS and rows["vs"].status.value == "assessed"
    assert rows["pred"].matching_records == ROWS
    assert elapsed < 10.0, f"assessment took {elapsed:.1f} s for {ROWS} rows x {CODES} codes"


def test_the_condition_is_evaluated_once_per_row_not_once_per_count():
    sql, = [build_grouped_query("resources", "patient_id", "Observation", ["cond_a", "cond_b"])]
    # the conditions appear once each, inside the per-row subquery; the grouped
    # counts read the resulting columns
    assert sql.count("cond_a") == 1 and sql.count("cond_b") == 1


def test_generated_sql_uses_lambda_syntax_only():
    """AMUX-308 CI (py3.11 leg, duckdb 2.0.1): the `->` arrow is rejected on the 2.0 line
    (``Binder Error: Deprecated lambda arrow``), so every lambda the assessment emits must be
    the ``lambda x:`` form, as the translator and the ViewDefinition generator already do
    (``fhir4ds/tests/test_duckdb2_dual_support.py``)."""
    from fhir4ds.workload import assess as mod

    arrow = re.compile(r"\b\w+\s*->\s")
    sources = [
        mod._elements_expr("r.resource", "code.coding"),
        mod._codings_expr("r.resource", "code.coding"),
        mod._pairs_expr("codings"),
        mod._valueset_test("valueset_codes", "http://x/vs", "codings"),
        build_grouped_query("snap", "patient_id", "Observation", ["TRUE"], ["r.resource"]),
    ]
    for source in sources:
        assert arrow.search(source) is None, f"arrow lambda leaked into assessment SQL: {source}"
    assert any("lambda " in source for source in sources)
