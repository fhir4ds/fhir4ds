"""FHIR4-123 — the de-duplication macro must evaluate its list argument ONCE.

SPEC / ENGINE BASIS. CQL 1.5.3 §List Operators defines Distinct, Except and Intersect as
list-to-list operations: each takes ONE list value and returns ONE list value. Nothing in the
semantics allows the argument expression to be evaluated more than once, so an engine that
evaluates it twice is only defensible when the two evaluations are observationally identical.

`CQLListDistinctEq` dereferenced its `lst` argument three times — the null guard, the item side,
and the `prev` side of a POSITION-BASED de-duplication (`prev_pos < pos`) — and `"Distinct"` /
`CQLListExceptEq` / `CQLListIntersectEq` are built on it. When the argument is a per-patient
correlated `list()` aggregate (which is exactly what the three `_dedup_query_result_list` call
sites hand it: `Count(<query>)`, the Min/Max/Sum/Avg family, and the Tail/Skip/Take/Length/
SingletonFrom family) those textual copies are SEPARATE aggregates. DuckDB guarantees no order
for `list()` over a parallel scan, so under parallel execution the `prev` copy can be a
permutation of the item copy, every element gets compared against a shuffled version of itself,
and spurious "duplicates" are collapsed:

    Count(([Condition] C return C.id) X)      ->  1 or 2 instead of 3
    (([Condition] C return C.id) X)[1]        ->  null (the collapsed list is too short)

Both are silent, both are intermittent, and a single execution answers correctly ~89-95% of the
time — which is why this file asserts the SAME SQL over many executions instead of once.
`test_fhir4_72_list_operand_determinism.py` pins the same hazard for the list-BINARY operators
(its translator hoist); this is the unary `Distinct` wrap, which that hoist never covered, so the
fix belongs in the macro.

THE FIX IS THE MACRO. A translator-side materialisation would fix only the call sites we
remember and leave Except/Intersect — and any future consumer — exposed. The list now travels as
a COLUMN of the item side's derived table, so the `prev` scan unnests one evaluation instead of
re-evaluating the argument.

MEASURED (this tree, threads=32, same SQL, old body re-registered in-connection):
    python supplements   22/200 wrong before -> 0/200 after
    desktop register()   17/200 wrong before -> 0/200 after
    no-Python (macros)   10/200 wrong before -> 0/200 after
"""

from __future__ import annotations

import collections
import json

import duckdb
import pytest

from fhir4ds.cql.duckdb.extension import _register_python_supplements

from .wasm_runtime_helpers import no_python_connection

#: Executions per engine, shared by every test in this file. At the measured pre-fix rate
#: (5-11% per execution) 120 executions leave under 0.2% chance of a false green, and the
#: batch is built ONCE per engine so the cost is paid once.
_ITERATIONS = 120

_LIBRARY = """
library F123 version '1.0.0'
using FHIR version '4.0.1'
context Patient

// The card: a query consumed as a list, de-duplicated through "Distinct".
define "Ids": ([Condition] C return C.id) X
define "HowMany": Count(([Condition] C return C.id) X)
define "SecondId": (([Condition] C return C.id) X)[1]

// Except / Intersect: built ON CQLListDistinctEq, so they inherit whatever it does
// with its argument. Their left operand is the same per-patient Condition list.
define "ExceptCount": Count("Ids" except { 'c3' })
define "IntersectCount": Count("Ids" intersect { 'c1', 'c3' })

// The semantic table the fix must NOT change.
define "DupCollapse": distinct { 'b', 'c', 'b' }
define "NullList": distinct (null as List<String>)
define "EmptyList": distinct ({} as List<String>)
define "Singleton": distinct { 'x' }
define "OrderKept": distinct { 'z', 'a', 'm', 'a' }
define "QtyOneAndSame": Count(distinct { 100 'cm', 1 'm' })
define "QtyIncomparable": Count(distinct { 1 'cm', 1 's' })

define "Initial Population": exists (Patient)
define "Denominator": "Initial Population"
define "Numerator": "HowMany" = 3
"""

_COLUMNS = [
    "Initial Population",
    "Denominator",
    "Numerator",
    "Ids",
    "HowMany",
    "SecondId",
    "ExceptCount",
    "IntersectCount",
    "DupCollapse",
    "NullList",
    "EmptyList",
    "Singleton",
    "OrderKept",
    "QtyOneAndSame",
    "QtyIncomparable",
]

#: p1 has exactly three Conditions; p2 has none.
_RESOURCES = [
    {"resourceType": "Patient", "id": "p1", "birthDate": "1980-01-01", "gender": "female"},
    {"resourceType": "Patient", "id": "p2", "birthDate": "1990-01-01", "gender": "male"},
    {"resourceType": "Condition", "id": "c1", "subject": {"reference": "Patient/p1"}},
    {"resourceType": "Condition", "id": "c2", "subject": {"reference": "Patient/p1"}},
    {"resourceType": "Condition", "id": "c3", "subject": {"reference": "Patient/p1"}},
]


def _load_resources(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
        "resource JSON, patient_ref VARCHAR)"
    )
    for resource in _RESOURCES:
        ref = (resource.get("subject") or {}).get("reference", "").split("/")[-1] or None
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [resource["id"], resource["resourceType"], json.dumps(resource), ref],
        )


def _translate(con: duckdb.DuckDBPyConnection) -> str:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(_LIBRARY)
    translator = CQLToSQLTranslator(connection=con)
    translator.translate_library(library)
    return translator.translate_library_to_population_sql(
        library=library, output_columns={name: name for name in _COLUMNS}
    )


def _execute_n(con: duckdb.DuckDBPyConnection, iterations: int) -> list[dict]:
    """Translate once (a measure run translates once), then execute the SAME SQL N times."""
    _load_resources(con)
    sql = _translate(con)
    con.execute("SET scalar_subquery_error_on_multiple_rows=true")
    rows: list[dict] = []
    for _ in range(iterations):
        cursor = con.execute(sql)
        names = [description[0] for description in cursor.description]
        rows.append(
            {row[0]: dict(zip(names[1:], row[1:])) for row in cursor.fetchall()}
        )
    return rows


@pytest.fixture(scope="module")
def executions() -> dict[str, list[dict]]:
    """`{engine: [rows per execution]}` for both execution surfaces, built once.

    "Both engines" means the desktop Python authority (Python supplements) and the C++/macro-only
    engine the browser runs (no Python UDFs). Both execute this macro, so both must be clean.
    Default thread count on purpose: `threads=1` hides the entire class of defect.
    """
    out: dict[str, list[dict]] = {}

    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
        out["python_supplements"] = _execute_n(con, _ITERATIONS)
    finally:
        con.close()

    with no_python_connection() as con:
        out["no_python"] = _execute_n(con, _ITERATIONS)
    return out


def _failures(rows_by_engine: dict[str, list[dict]], checks) -> collections.Counter:
    """`checks(row_for_p1, row_for_p2) -> list[str]` per execution, keyed engine + symptom."""
    failures: collections.Counter = collections.Counter()
    for engine, executions in rows_by_engine.items():
        for rows in executions:
            for symptom in checks(rows["p1"], rows["p2"]):
                failures[f"{engine}: {symptom}"] += 1
    return failures


def _assert_no_failures(failures: collections.Counter, explanation: str) -> None:
    total = 2 * _ITERATIONS
    detail = "; ".join(f"{count}x {what}" for what, count in failures.most_common())
    assert not failures, f"{explanation} ({sum(failures.values())}/{total} executions disagreed: {detail})"


def test_cql_list_distinct_evaluates_its_argument_once(executions):
    """Count(<query>) answers 3 on EVERY execution — the card's own flake."""

    def checks(p1, _p2):
        symptoms = []
        if p1["HowMany"] != 3:
            symptoms.append(f"HowMany={p1['HowMany']}")
        # The contents were never wrong — only the collapse. Pin them anyway so a
        # "fix" that loses elements cannot pass by accident.
        if sorted(p1["Ids"] or []) != ["c1", "c2", "c3"]:
            symptoms.append(f"Ids={sorted(p1['Ids'] or [])}")
        return symptoms

    _assert_no_failures(
        _failures(executions, checks),
        "Count(([Condition] C return C.id) X) must be 3 every time: 'Distinct' re-evaluated its "
        "argument, so the position-based de-duplication compared the item copy against a "
        "PERMUTATION of itself and collapsed real elements (FHIR4-123)",
    )


def test_cql_list_distinct_indexer_is_not_collapsed(executions):
    """The same wrap feeds the indexer: a collapse puts index 1 out of range -> NULL."""

    def checks(p1, _p2):
        second = p1["SecondId"]
        if second is None:
            return ["SecondId=None"]
        if second not in ("c1", "c2", "c3"):
            return [f"SecondId={second!r}"]
        return []

    _assert_no_failures(
        _failures(executions, checks),
        "(([Condition] C return C.id) X)[1] must be a member of the three Conditions on every "
        "execution; a collapsed de-duplication leaves index 1 out of range (FHIR4-123)",
    )


def test_cql_list_except_and_intersect_inherit_the_single_evaluation(executions):
    """Except/Intersect are BUILT ON CQLListDistinctEq, so they ride the same fix.

    Their left operand here is a materialised per-patient list, which is order-stable, so this
    is a correctness pin for the shared macro rather than a rate assertion: it fails if the
    single-evaluation body changes the set operators' answers.
    """

    def checks(p1, p2):
        symptoms = []
        if p1["ExceptCount"] != 2:
            symptoms.append(f"ExceptCount={p1['ExceptCount']}")
        if p1["IntersectCount"] != 2:
            symptoms.append(f"IntersectCount={p1['IntersectCount']}")
        if p2["ExceptCount"] != 0 or p2["IntersectCount"] != 0:
            symptoms.append(f"p2 Except/Intersect={p2['ExceptCount']}/{p2['IntersectCount']}")
        return symptoms

    _assert_no_failures(
        _failures(executions, checks),
        "{c1,c2,c3} except {c3} is 2 elements and {c1,c2,c3} intersect {c1,c3} is 2 elements; "
        "a patient with no Conditions gets 0 (FHIR4-123, FHIR4-118)",
    )


def test_cql_list_distinct_semantics_are_unchanged(executions):
    """The semantic properties of Distinct, re-verified against the new macro body.

    Duplicate collapse, first-occurrence ORDER, null list -> null, empty list -> empty,
    singleton, CQL equality over quantities (100 'cm' and 1 'm' are ONE element), and
    incomparable quantities staying distinct.
    """

    def checks(p1, _p2):
        symptoms = []
        if p1["DupCollapse"] != ["b", "c"]:
            symptoms.append(f"DupCollapse={p1['DupCollapse']}")
        if p1["OrderKept"] != ["z", "a", "m"]:
            symptoms.append(f"OrderKept={p1['OrderKept']}")
        if p1["NullList"] is not None:
            symptoms.append(f"NullList={p1['NullList']!r}")
        if p1["EmptyList"] != []:
            symptoms.append(f"EmptyList={p1['EmptyList']!r}")
        if p1["Singleton"] != ["x"]:
            symptoms.append(f"Singleton={p1['Singleton']}")
        if p1["QtyOneAndSame"] != 1:
            symptoms.append(f"QtyOneAndSame={p1['QtyOneAndSame']}")
        if p1["QtyIncomparable"] != 2:
            symptoms.append(f"QtyIncomparable={p1['QtyIncomparable']}")
        return symptoms

    _assert_no_failures(
        _failures(executions, checks),
        "Distinct must keep its CQL semantics (dedup by EQUALITY, first-occurrence order, null "
        "propagation, typed-empty for an empty list)",
    )
