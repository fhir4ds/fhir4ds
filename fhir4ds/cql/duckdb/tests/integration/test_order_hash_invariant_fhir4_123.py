"""FHIR4-123: the order-vs-hash invariant for order-sensitive consumers.

An operator whose ANSWER depends on element order — ``First``, ``Last``,
``Tail``, ``Take``, ``Skip``, the indexer, interval-boundary extraction over a
built list — must not inherit the output order of a ``SELECT DISTINCT`` /
``GROUP BY`` / hash-joined source. De-duplication is the likeliest trigger
because ``SELECT DISTINCT`` has no defined order.

Measured case (FHIR4-112): the first version of its fix made ``list()`` over a
DISTINCT source hash-ordered, and ``Tail`` answered py ``[1,3]`` vs native
``[3,2]`` on identical data. It was caught by ``test_list_part2_parity`` and
fixed by ordering the aggregate's elements.

These tests pin the invariant, not the operator: the same logical data is
evaluated repeatedly on every engine and must answer identically.

See ``fhir4ds/cql/AGENTS.md`` ("Order-vs-hash invariant") for the doctrine.
"""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.cql.duckdb import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

from .wasm_runtime_helpers import no_python_connection

# A de-duplicated per-patient list: `return` is distinct at a definition root,
# and every patient carries the same three codes over repeated Observations.
# Three distinct values is the smallest set that can be mis-ordered.
_CODES = ["A", "B", "C"]
_PATIENT_COUNT = 20

_CQL = """
library OrderHashInvariant version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Codes": [Observation] O return O.code.coding.code
define "RFirst": First("Codes")
define "RLast": Last("Codes")
define "RTail": Tail("Codes")
define "RTake2": Take("Codes", 2)
define "RSkip1": Skip("Codes", 1)
"""

_OUTPUT_COLUMNS = {
    "First": "RFirst",
    "Last": "RLast",
    "Tail": "RTail",
    "Take2": "RTake2",
    "Skip1": "RSkip1",
}


def _resources():
    patients = [
        (f"P{i}", "Patient", '{"resourceType":"Patient","id":"P%s"}' % i, None)
        for i in range(1, _PATIENT_COUNT + 1)
    ]
    observations = [
        (
            f"O{i}_{j}",
            "Observation",
            '{"resourceType":"Observation","id":"O%s_%s","status":"final",'
            '"code":{"coding":[{"system":"http://loinc.org","code":"%s"}]},'
            '"subject":{"reference":"Patient/P%s"}}' % (i, j, code, i),
            f"P{i}",
        )
        for i in range(1, _PATIENT_COUNT + 1)
        for j, code in enumerate(_CODES)
    ]
    return patients + observations


def _population_sql(output_columns=None) -> str:
    return CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(_CQL), output_columns=output_columns or _OUTPUT_COLUMNS
    )


def _connections():
    py = duckdb.connect(config={"allow_unsigned_extensions": True})
    _register_python_supplements(py, cpp_loaded=False, include_fhirpath=True)
    cpp = duckdb.connect(config={"allow_unsigned_extensions": True})
    register(cpp, include_fhirpath=True)
    return py, cpp


def _load(con: duckdb.DuckDBPyConnection, threads: int | None = None) -> None:
    if threads is not None:
        con.execute(f"SET threads={threads}")
    con.execute(
        "CREATE OR REPLACE TABLE resources "
        "(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    con.executemany("INSERT INTO resources VALUES (?,?,?,?)", _resources())


def _answers(con: duckdb.DuckDBPyConnection, sql: str, repeats: int = 6):
    return [con.execute(sql).fetchall() for _ in range(repeats)]


def test_the_emitted_sql_does_not_order_its_list_aggregate() -> None:
    """Documents the exact shape the invariant is about.

    This is a SHAPE assertion, not a prohibition: if the list aggregate gains
    an ORDER BY (the FHIR4-112 remedy) this test starts failing so the
    accompanying xfail below can be un-marked.
    """
    sql = _population_sql()
    assert "LIST(" in sql or "list(" in sql, f"no list aggregate emitted:\n{sql}"
    has_order = "LIST(" in sql and "ORDER BY" in sql.split("LIST(", 1)[1]
    assert not has_order, (
        "the list aggregate is now ordered; the order-vs-hash invariant may "
        f"hold — re-check and un-mark the xfail below:\n{sql}"
    )


def test_serial_execution_is_deterministic_control() -> None:
    """CONTROL: with a single thread the same query repeats identically.

    This passes today and shows the instability is a parallel hash-aggregate
    artifact, not a data or translation nondeterminism.
    """
    sql = _population_sql()
    py, cpp = _connections()
    try:
        for label, con in (("py", py), ("cpp", cpp)):
            _load(con, threads=1)
            answers = _answers(con, sql, repeats=4)
            distinct = {repr(a) for a in answers}
            assert len(distinct) == 1, (
                f"{label}: serial execution produced {len(distinct)} different "
                f"answers:\n{distinct}"
            )
    finally:
        py.close()
        cpp.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FHIR4-123 OPEN: order-sensitive consumers of a de-duplicated query "
        "list inherit the parallel hash-aggregate order. The list is built as "
        "`(SELECT COALESCE(LIST(value), []) FROM <DISTINCT source> ...)` with "
        "no ORDER BY, so First/Last/Tail/Take/Skip answer differently between "
        "repeated executions and between engines. Measured: 6 of 6 repeats of "
        "the same query gave 6 different answers. Reported, not fixed here."
    ),
)
def test_de_duplicated_list_answers_identically_across_engines_and_repeats() -> None:
    """THE INVARIANT: one answer, on both engines, across repeated runs.

    Each operator is projected on its own — that is the shape a measure
    actually writes (`define "...": First(...)`) and the shape where the
    parallel hash-aggregate order leaks through.
    """
    py, cpp = _connections()
    no_py_cm = no_python_connection()
    no_py = no_py_cm.__enter__()
    try:
        for column, definition in _OUTPUT_COLUMNS.items():
            sql = _population_sql({column: definition})
            observed = {}
            for label, con in (("py", py), ("cpp", cpp), ("nopy", no_py)):
                _load(con)
                observed[label] = _answers(con, sql, repeats=6)

            for label, answers in observed.items():
                distinct = {repr(a) for a in answers}
                assert len(distinct) == 1, (
                    f"{column} on {label}: 6 repeats gave {len(distinct)} "
                    f"different answers — an order-sensitive operator "
                    f"inherited a hash order:\n{distinct}"
                )

            engines = {label: tuple(answers[0]) for label, answers in observed.items()}
            reference_label = next(iter(engines))
            reference = engines[reference_label]
            for label, value in engines.items():
                assert value == reference, (
                    f"{column}: {label} disagrees with {reference_label} on "
                    f"identical data:\n  {label}: {value}\n"
                    f"  {reference_label}: {reference}"
                )
    finally:
        no_py_cm.__exit__(None, None, None)
        py.close()
        cpp.close()
