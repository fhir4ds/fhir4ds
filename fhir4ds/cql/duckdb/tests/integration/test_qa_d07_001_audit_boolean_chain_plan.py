"""QA-D07-001: an audit-mode Boolean chain stays linear in the number of leaves.

A library whose definitions chain many Boolean references (``D_i`` retrieves,
``M_i = D_0 or ... or D_i``, ``POP = M_0 and ... and M_{k-1}``) is the shape
of every DQM measure with a compound numerator. In audit mode each compound
definition's value CTE (``__pre_<name>``) carried the audit macros NESTED;
DuckDB macros substitute textually and ``audit_or``/``audit_and`` mention
every operand 3-4 times, so a chain of depth ``k`` copied each leaf's
correlated lookup ``~3^k`` times into the plan: k=5 took 3.6 s over 2000
patients, k=6 150 s, k=8 exceeded the binder's expression-depth limit. The
value CTE now flattens the chain before demotion, like the audit CTE does.
"""

from __future__ import annotations

import json
import re
import time

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator

pytestmark = pytest.mark.integration

K = 8
PATIENTS = 1000


def _library(k: int) -> str:
    lines = [
        "library Chain version '1.0.0'",
        "using FHIR version '4.0.1'",
        "context Patient",
        'define "MP": Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]',
    ]
    for i in range(k):
        # Every other retrieve is satisfiable, so the chain mixes TRUE and FALSE.
        status = "finished" if i % 2 == 0 else "cancelled"
        lines.append(
            f'define "D{i}": exists ([Encounter] E where E.status = \'{status}\' '
            f'and E.period during "MP")'
        )
    for i in range(k):
        lines.append(f'define "M{i}": ' + " or ".join(f'"D{j}"' for j in range(i + 1)))
    lines.append('define "POP": ' + " and ".join(f'"M{i}"' for i in range(k)))
    return "\n".join(lines) + "\n"


def _seed(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources "
        "(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    rows = []
    for n in range(PATIENTS):
        pid = f"p{n}"
        rows.append((pid, "Patient", {"resourceType": "Patient", "id": pid}, pid))
        if n % 2 == 0:
            # One finished and one cancelled encounter: every D_i is TRUE.
            for j, status in enumerate(("finished", "cancelled")):
                eid = f"e-{pid}-{j}"
                rows.append(
                    (
                        eid,
                        "Encounter",
                        {
                            "resourceType": "Encounter",
                            "id": eid,
                            "status": status,
                            "subject": {"reference": f"Patient/{pid}"},
                            "period": {"start": "2026-03-01", "end": "2026-03-02"},
                        },
                        pid,
                    )
                )
    con.executemany("INSERT INTO resources VALUES (?, ?, ?::JSON, ?)", rows)


def _translate(con: duckdb.DuckDBPyConnection, library: str, audit: bool) -> str:
    translator = CQLToSQLTranslator(connection=con, audit_mode=audit)
    return translator.translate_library_to_population_sql(
        library=parse_cql(library),
        output_columns={"POP": "POP"},
        parameters={},
    )


def _pop(con: duckdb.DuckDBPyConnection, sql: str, audit: bool) -> dict[str, object]:
    rows = con.execute(sql).fetchall()
    out = {}
    for patient_id, value in rows:
        if audit:
            value = json.loads(value)["result"] if isinstance(value, str) else value["result"]
        out[patient_id] = bool(value)
    return out


@pytest.fixture(scope="module")
def native() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    status = fhir4ds.register(con)
    assert status == {"fhirpath_cpp": True, "cql_cpp": True}, status
    _seed(con)
    yield con
    con.close()


def test_value_cte_flattens_the_boolean_chain(native: duckdb.DuckDBPyConnection):
    sql = _translate(native, _library(K), audit=True)
    pre_pop = sql[sql.index('\n"__pre_POP" AS (') + 1:]
    pre_pop = pre_pop[: pre_pop.index('\n"POP"')]
    # The value CTE carries the plain Boolean: no audit macro survives in it,
    # and every operand is read exactly once.
    assert "audit_" not in pre_pop, pre_pop
    assert pre_pop.count('FROM "__pre_M') == K


def test_audit_chain_translates_and_runs_in_linear_time(native: duckdb.DuckDBPyConnection):
    library = _library(K)
    started = time.perf_counter()
    audit = _pop(native, _translate(native, library, audit=True), audit=True)
    elapsed = time.perf_counter() - started
    plain = _pop(native, _translate(native, library, audit=False), audit=False)
    # Before the fix k=8 raised `BinderException: Max expression depth limit
    # of 20000 exceeded`; k=5 took 3.6 s over 2000 patients. The bound is
    # generous (shared CI hosts) and still far below the exponential curve.
    assert elapsed < 20.0, f"audit chain took {elapsed:.1f} s"
    assert audit == plain
    assert len(audit) == PATIENTS
    assert all(audit[f"p{n}"] == (n % 2 == 0) for n in range(PATIENTS))
