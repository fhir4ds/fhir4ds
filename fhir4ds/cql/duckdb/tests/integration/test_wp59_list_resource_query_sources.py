"""WP-59 — list-valued and resource-valued query sources (the remaining family).

Grouped referee covering every item of WP-59 on BOTH engines (desktop Python authority and
no-Python C++), per patient, with disjoint per-patient data (including an empty patient ``p3``
with no Observations and no names) and explicit absence of foreign patient IDs:

1. HIGH (was WP-58): a function from an INCLUDED library with a query body called inside an
   aggregate (``Count``/``Sum``/``Min``/``Max``/``Avg``/``Count(distinct ...)``) or list
   consumer (``First``/``Last``/``Length``) must correlate to the patient and keep its return
   projection. Controls: same function defined locally; same query written inline.
2. MEDIUM: a MIXED set operation (``union`` / ``|`` / ``intersect`` / ``except``) of a stored
   resource list define (``define "A": distinct [Observation]``) and a row retrieve
   (``[Observation]``), in either order, as a query source or in ``Count(...)``. Controls:
   two stored resource lists; row-level union of two retrieves (WP-42 control).
2b. MEDIUM: a query (and ``Count``/``First``) over an INCLUDED library's stored navigation-list
    define (``Helper."Names": Patient.name``) and over a set operation of those. Control:
    local ``define "Names": Patient.name``.
2c. MEDIUM: an INCLUDED library's bare-retrieve define (``Helper."Encs": [Observation]``),
    both referenced directly and as a query source / ``Count``. Control: included query-wrapped
    resource define (CMS108 shape).
3. MEDIUM (PR63-REV-003 + PR63-REV-009): ``First``/``Last`` over an already-built list value
   (``"O".component.valueQuantity.value V sort by ... return Tuple { s: V }``, multi-key
   sorts, navigation-with-where-and-sort, and CMS135/144/145/645/646 ``collapse`` sorted by
   ``start of $this`` / ``end of $this``) must sort by the actual CQL sort keys, never by
   serialized text, and honour every sort key's direction.
4. MEDIUM (PR63-REV-002 follow-up): a library's own fluent ``first(n)`` / ``nth(n)`` (and
   non-fluent ``first(xs, n)``) with an indexer body ``source[n]`` over a query receiver must
   bind, correlate per patient, and return the scalar element (not ``[6]`` and not built-in
   ``First``).
5 + 6. MEDIUM/LOW (PR63-REV-004/005/006/007): unified source-kind classifier in ``_utils.py``,
   ``SymbolInfo.source_ast`` replacing stale ``_alias_source_asts`` on alias rebinding,
   shadowed include-alias names (``from [Patient] Helper, Helper.name N``), and conforming
   ``as List<T>`` casts inside set operations
   (``(Patient.name as List<FHIR.HumanName>) union Patient.name``).
3-LOW: ``(singleton from (from {1} N return Tuple { v: N, w: N + 1 })).w`` returns scalar ``2``
   (not ``['2']``), unparenthesized ``singleton from (from {1} N return Tuple {...}).w``
   binds and returns ``2`` (and raises SingletonFrom error on ``{1, 2}``), and cycles through
   ``define function`` bodies raise typed ``TranslationError`` (not ``RecursionError``) while
   legal same-name overload delegation stays valid.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import duckdb
import pandas as pd
import pytest

from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator
from .wasm_runtime_helpers import no_python_connection

_BASE_HEADER = "library WP59 version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"
_INC_HEADER = (
    "library WP59 version '1.0.0'\n"
    "using FHIR version '4.0.1'\n"
    "include Helper version '1.0.0' called Helper\n"
    "context Patient\n\n"
)
_HELPER_HEADER = "library Helper version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"

# Three patients with strictly disjoint data:
# - p1: two names (Doe / Alice,Zara; Roe / Carl), two final Observations (o1_p1 val=10 with
#   components 9 & 10, o2_p1 val=20) and one preliminary Observation (o3_p1 val=99).
# - p2: one name (Smith / Bob), one final Observation (o4_p2 val=5 with components 100 & 20).
# - p3: NO names, NO Observations (catches any cross-patient leak or missing-row fabrication).
_RESOURCES = [
    (
        "p1",
        "Patient",
        None,
        {
            "name": [
                {"family": "Doe", "given": ["Alice", "Zara"]},
                {"family": "Roe", "given": ["Carl"]},
            ]
        },
    ),
    ("p2", "Patient", None, {"name": [{"family": "Smith", "given": ["Bob"]}]}),
    ("p3", "Patient", None, {}),
    (
        "o1-p1",
        "Observation",
        "p1",
        {
            "status": "final",
            "valueInteger": 10,
            "component": [
                {"valueQuantity": {"value": 10}},
                {"valueQuantity": {"value": 9}},
            ],
        },
    ),
    (
        "o2-p1",
        "Observation",
        "p1",
        {
            "status": "final",
            "valueInteger": 20,
            "component": [
                {"valueQuantity": {"value": 30}},
                {"valueQuantity": {"value": 5}},
            ],
        },
    ),
    (
        "o3-p1",
        "Observation",
        "p1",
        {"status": "preliminary", "valueInteger": 99},
    ),
    (
        "o4-p2",
        "Observation",
        "p2",
        {
            "status": "final",
            "valueInteger": 5,
            "component": [
                {"valueQuantity": {"value": 100}},
                {"valueQuantity": {"value": 20}},
            ],
        },
    ),
]


def _load(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(resourceType VARCHAR, id VARCHAR, patient_ref VARCHAR, "
        "resource VARCHAR)"
    )
    for rid, rtype, pid, extra in _RESOURCES:
        body = {"resourceType": rtype, "id": rid, **extra}
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?, ?)",
            [rtype, rid, pid, json.dumps(body)],
        )


@pytest.fixture(scope="module")
def engine_connections():
    import fhir4ds

    py_con = duckdb.connect(config={"allow_unsigned_extensions": True})
    fhir4ds.register(py_con)
    _load(py_con)
    try:
        with no_python_connection() as cpp_con:
            _load(cpp_con)
            yield {"python": py_con, "c++": cpp_con}
    finally:
        py_con.close()


@contextmanager
def _engine(engine: str, connections: dict | None = None):
    if connections is not None:
        yield connections[engine]
        return
    if engine == "python":
        import fhir4ds

        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        try:
            fhir4ds.register(con)
            _load(con)
            yield con
        finally:
            con.close()
    else:
        with no_python_connection() as con:
            _load(con)
            yield con


def _eval_r(con, cql: str, includes: dict[str, str] | None = None) -> list[str]:
    def _loader(name: str, version: str | None = None):
        if includes and name in includes:
            return parse_cql(includes[name])
        return None

    library = parse_cql(cql)
    translator = CQLToSQLTranslator(connection=con, library_loader=_loader)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
    )
    df = con.execute(sql).df().sort_values("patient_id")
    assert df["patient_id"].tolist() == ["p1", "p2", "p3"]
    out: list[str] = []
    for value in df["R"].tolist():
        if hasattr(value, "tolist"):
            out.append(str(value.tolist()))
        elif value is None or (not isinstance(value, (list, dict)) and pd.isna(value)):
            out.append("NULL")
        else:
            out.append(str(value))
    return out


# ---------------------------------------------------------------------------
# Item 1 (HIGH, was WP-58): included-library query-bodied function in
# aggregates and list consumers
# ---------------------------------------------------------------------------

_HELPER_QUERY_FNS = (
    _HELPER_HEADER
    + "define function SimpleObs(): [Observation] O return O.id\n"
    + "define function FinalObs(): [Observation] O where O.status = 'final' return O.id\n"
    + "define function FinalObsRows(): [Observation] O where O.status = 'final'\n"
    + "define function ObsVals(): [Observation] O where O.status = 'final' return O.valueInteger\n"
    + "define function ObsStatus(): [Observation] O where O.status = 'final' return O.status\n"
)

_LOCAL_QUERY_FNS = "\n".join(_HELPER_QUERY_FNS.splitlines()[3:]) + "\n\n"


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "includes", "expected"),
    [
        (
            "included Count(Helper.SimpleObs())",
            _INC_HEADER + 'define "R": Count(Helper.SimpleObs())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["3", "1", "0"],
        ),
        (
            "included Count(Helper.FinalObs())",
            _INC_HEADER + 'define "R": Count(Helper.FinalObs())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["2", "1", "0"],
        ),
        (
            "included Count(Helper.FinalObsRows())",
            _INC_HEADER + 'define "R": Count(Helper.FinalObsRows())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["2", "1", "0"],
        ),
        (
            "included Count(Helper.ObsStatus()) deduplicates return",
            _INC_HEADER + 'define "R": Count(Helper.ObsStatus())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["1", "1", "0"],
        ),
        (
            "included Sum(Helper.ObsVals())",
            _INC_HEADER + 'define "R": Sum(Helper.ObsVals())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["30", "5", "NULL"],
        ),
        (
            "included Min(Helper.ObsVals())",
            _INC_HEADER + 'define "R": Min(Helper.ObsVals())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["10", "5", "NULL"],
        ),
        (
            "included Max(Helper.ObsVals())",
            _INC_HEADER + 'define "R": Max(Helper.ObsVals())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["20", "5", "NULL"],
        ),
        (
            "included Count(distinct Helper.FinalObs())",
            _INC_HEADER + 'define "R": Count(distinct Helper.FinalObs())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["2", "1", "0"],
        ),
        (
            "included Length(Helper.FinalObs())",
            _INC_HEADER + 'define "R": Length(Helper.FinalObs())\n',
            {"Helper": _HELPER_QUERY_FNS},
            ["2", "1", "0"],
        ),
        (
            "control: local Count(SimpleObs())",
            _BASE_HEADER + _LOCAL_QUERY_FNS + 'define "R": Count(SimpleObs())\n',
            None,
            ["3", "1", "0"],
        ),
        (
            "control: inline Count([Observation] O return O.id)",
            _BASE_HEADER + 'define "R": Count([Observation] O return O.id)\n',
            None,
            ["3", "1", "0"],
        ),
        (
            "control: local Count(distinct FinalObs())",
            _BASE_HEADER + _LOCAL_QUERY_FNS + 'define "R": Count(distinct FinalObs())\n',
            None,
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item1_included_query_function_in_aggregates(engine, engine_connections, label, cql, includes, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql, includes) == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "includes"),
    [
        (
            "included First(Helper.FinalObs())",
            _INC_HEADER + 'define "R": First(Helper.FinalObs())\n',
            {"Helper": _HELPER_QUERY_FNS},
        ),
        (
            "included First(Helper.FinalObsRows()).id",
            _INC_HEADER + 'define "R": First(Helper.FinalObsRows()).id\n',
            {"Helper": _HELPER_QUERY_FNS},
        ),
        (
            "local First(FinalObs())",
            _BASE_HEADER + _LOCAL_QUERY_FNS + 'define "R": First(FinalObs())\n',
            None,
        ),
    ],
    ids=["included-ids", "included-rows", "local-ids"],
)
def test_item1_first_over_query_function_is_patient_isolated(engine, engine_connections, label, cql, includes):
    """Per-patient isolation: p1 gets one of p1's ids, p2 gets o4-p2 (never p1's), p3 gets NULL."""
    with _engine(engine, engine_connections) as con:
        vals = _eval_r(con, cql, includes)
        assert vals[0] in {"o1-p1", "o2-p1"}, f"{label}: p1 got {vals[0]}"
        assert vals[1] == "o4-p2", f"{label}: p2 got foreign/wrong id {vals[1]}"
        assert vals[2] == "NULL", f"{label}: p3 leaked {vals[2]}"


# ---------------------------------------------------------------------------
# Item 2 (MEDIUM): mixed union/intersect/except of stored resource list and
# row retrieve
# ---------------------------------------------------------------------------

_MIXED_PRELUDE = (
    _BASE_HEADER
    + 'define "A": distinct [Observation]\n'
    + 'define "B": distinct [Observation]\n'
    + 'define "ObsFinal": [Observation] O where O.status = \'final\'\n\n'
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expr", "expected"),
    [
        (
            "stored union retrieve",
            'Count(from ("A" union [Observation]) N where N.status = \'final\' return N.id)',
            ["2", "1", "0"],
        ),
        (
            "retrieve union stored (reversed order)",
            'Count(from ([Observation] union "A") N where N.status = \'final\' return N.id)',
            ["2", "1", "0"],
        ),
        (
            "stored | retrieve (symbolic union)",
            'Count(from ("A" | [Observation]) N where N.status = \'final\' return N.id)',
            ["2", "1", "0"],
        ),
        (
            "stored union resource-rows define",
            'Count(from ("A" union "ObsFinal") N where N.status = \'final\' return N.id)',
            ["2", "1", "0"],
        ),
        (
            "stored intersect retrieve",
            'Count(from ("A" intersect [Observation]) N where N.status = \'final\' return N.id)',
            ["2", "1", "0"],
        ),
        (
            "stored except resource-rows define (keeps preliminary only)",
            'Count(from ("A" except "ObsFinal") N where N.status = \'preliminary\' return N.id)',
            ["1", "0", "0"],
        ),
        (
            "control: two stored resource lists",
            'Count(from ("A" union "B") N where N.status = \'final\' return N.id)',
            ["2", "1", "0"],
        ),
        (
            "control (WP-42): row-level union of two retrieves",
            "Count(from ([Observation] union [Observation]) N where N.status = 'final' return N.id)",
            ["2", "1", "0"],
        ),
        (
            "value-position Count(stored union retrieve)",
            'Count("A" union [Observation])',
            ["3", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item2_mixed_stored_resource_list_and_retrieve_setops(engine, engine_connections, label, expr, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _MIXED_PRELUDE + f'define "R": {expr}\n') == expected, label


# ---------------------------------------------------------------------------
# Items 2b & 2c (MEDIUM): included library navigation-list and bare-retrieve defines
# ---------------------------------------------------------------------------

_HELPER_DEFINES = (
    _HELPER_HEADER
    + 'define "Names": Patient.name\n'
    + 'define "Encs": [Observation]\n'
    + 'define "EncsAlias": "Encs"\n'
    + 'define "FinalEncs": [Observation] O where O.status = \'final\'\n'
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "includes", "expected"),
    [
        (
            "2b: query over included nav-list define",
            _INC_HEADER
            + 'define "R": Count(from Helper."Names" N where N.family = \'Doe\' return N.family)\n',
            {"Helper": _HELPER_DEFINES},
            ["1", "0", "0"],
        ),
        (
            "2b: set-op query over included nav-list define",
            _INC_HEADER
            + 'define "R": Count(from (Helper."Names" union Helper."Names") N where N.family = \'Doe\' return N.family)\n',
            {"Helper": _HELPER_DEFINES},
            ["1", "0", "0"],
        ),
        (
            "2b: Count(Helper.\"Names\") counts list elements per patient",
            _INC_HEADER + 'define "R": Count(Helper."Names")\n',
            {"Helper": _HELPER_DEFINES},
            ["2", "1", "0"],
        ),
        (
            "2b control: local nav-list define query",
            _BASE_HEADER
            + 'define "Names": Patient.name\n'
            + 'define "R": Count(from "Names" N where N.family = \'Doe\' return N.family)\n',
            None,
            ["1", "0", "0"],
        ),
        (
            "2c: Count(Helper.\"Encs\") bare retrieve define",
            _INC_HEADER + 'define "R": Count(Helper."Encs")\n',
            {"Helper": _HELPER_DEFINES},
            ["3", "1", "0"],
        ),
        (
            "2c: query over included bare retrieve define",
            _INC_HEADER
            + 'define "R": Count(from Helper."Encs" O where O.status = \'final\' return O.id)\n',
            {"Helper": _HELPER_DEFINES},
            ["2", "1", "0"],
        ),
        (
            "2c: included alias of bare retrieve define",
            _INC_HEADER
            + 'define "R": Count(from Helper."EncsAlias" O where O.status = \'final\' return O.id)\n',
            {"Helper": _HELPER_DEFINES},
            ["2", "1", "0"],
        ),
        (
            "2c control (CMS108 shape): query over included query-wrapped resource define",
            _INC_HEADER
            + 'define "R": Count(from Helper."FinalEncs" O where O.status = \'final\' return O.id)\n',
            {"Helper": _HELPER_DEFINES},
            ["2", "1", "0"],
        ),
        (
            "2c: union of included bare retrieve define and local retrieve",
            _INC_HEADER
            + 'define "R": Count(from (Helper."Encs" union [Observation]) O where O.status = \'final\' return O.id)\n',
            {"Helper": _HELPER_DEFINES},
            ["2", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_items_2b_2c_included_navigation_and_bare_retrieve_defines(engine, engine_connections, label, cql, includes, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql, includes) == expected, label


# ---------------------------------------------------------------------------
# Item 3 (MEDIUM, PR63-REV-003 + PR63-REV-009): First/Last over already-built
# lists must sort by the actual CQL sort keys (numeric, multi-key, interval),
# never serialized text
# ---------------------------------------------------------------------------

_SORT_PRELUDE = (
    _BASE_HEADER
    + 'define "O": First([Observation] Obs where Obs.id in { \'o1-p1\', \'o4-p2\' })\n\n'
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "expected"),
    [
        (
            "numeric component asc (9 vs 10; 20 vs 100 — text sort gave '10'/'100')",
            _SORT_PRELUDE
            + 'define "R": First(from "O".component.valueQuantity.value V sort by V asc return Tuple { s: V }).s\n',
            ["9", "20", "NULL"],
        ),
        (
            "numeric component desc (9 vs 10; 20 vs 100 — text sort gave '9'/'20')",
            _SORT_PRELUDE
            + 'define "R": First(from "O".component.valueQuantity.value V sort by V desc return Tuple { s: V }).s\n',
            ["10", "100", "NULL"],
        ),
        (
            "Last over numeric component asc",
            _SORT_PRELUDE
            + 'define "R": Last(from "O".component.valueQuantity.value V sort by V asc return Tuple { s: V }).s\n',
            ["10", "100", "NULL"],
        ),
        (
            "Last over numeric component desc",
            _SORT_PRELUDE
            + 'define "R": Last(from "O".component.valueQuantity.value V sort by V desc return Tuple { s: V }).s\n',
            ["9", "20", "NULL"],
        ),
        (
            "multi-key sort over component values: even first (mod 2 asc), then value desc",
            _SORT_PRELUDE
            + 'define "R": First(from "O".component.valueQuantity.value V sort by (V as Integer) mod 2 asc, V desc return Tuple { s: V }).s\n',
            ["10", "100", "NULL"],
        ),
        (
            "navigation with where and sort desc (Alice/Zara -> Zara; Carl -> Zara)",
            _BASE_HEADER
            + 'define "R": First(from Patient.name.given N where exists(N) sort by N desc)\n',
            ["Zara", "Bob", "NULL"],
        ),
        (
            "navigation with sort desc (no where)",
            _BASE_HEADER
            + 'define "R": First(from Patient.name.given N sort by N desc)\n',
            ["Zara", "Bob", "NULL"],
        ),
        (
            "collapse sorted by start of $this asc (CMS135/144/145/645/646 shape)",
            _BASE_HEADER
            + 'define "R": start of First((collapse { Interval[@2024-05-01, @2024-05-10], Interval[@2024-01-01, @2024-01-10] }) DrugPeriods sort by start of $this)\n',
            ["2024-01-01", "2024-01-01", "2024-01-01"],
        ),
        (
            "collapse sorted by end of $this desc (cannot be right by text sort on start)",
            _BASE_HEADER
            + 'define "R": end of First((collapse { Interval[@2024-05-01, @2024-05-02], Interval[@2024-01-01, @2024-12-31] }) DrugPeriods sort by end of $this desc)\n',
            ["2024-12-31", "2024-12-31", "2024-12-31"],
        ),
        (
            "collapse sorted by start of $this feeds overlaps after day of (CMS145 interval recognition)",
            _BASE_HEADER
            + 'define "R": First((collapse { Interval[@2024-05-01, @2024-05-10], Interval[@2024-01-01, @2024-01-10] }) DrugPeriods sort by start of $this) overlaps day of Interval[@2024-01-05, @2024-01-20]\n',
            ["True", "True", "True"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item3_sorted_list_queries_order_by_actual_sort_keys(engine, engine_connections, label, cql, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql) == expected, label


def test_item3_no_list_sort_emitted_for_sorted_component_query():
    """Shape pin: text list_sort must not be emitted over serialized Tuple JSON."""
    con = duckdb.connect()
    try:
        lib = parse_cql(
            _SORT_PRELUDE
            + 'define "R": First(from "O".component.valueQuantity.value V sort by V asc return Tuple { s: V }).s\n'
        )
        t = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
        t.translate_library(lib)
        sql = t.translate_library_to_population_sql(
            library=lib, output_columns={"R": "R"}, parameters={}, patient_ids=None
        )
        assert "list_sort(" not in sql, sql
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Item 4 (MEDIUM, PR63-REV-002 follow-up): library fluent first(n) / nth(n)
# with indexer body over a query receiver
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "includes", "expected"),
    [
        (
            "same-lib fluent first(source, n): source[n] on query returns scalar 6 (not [6])",
            _BASE_HEADER
            + "define fluent function first(source List<Integer>, n Integer): source[n]\n"
            + 'define "R": (from {5, 6, 7} N return N).first(1)\n',
            None,
            ["6", "6", "6"],
        ),
        (
            "same-lib fluent nth(source, n): source[n] on query binds and returns scalar 6",
            _BASE_HEADER
            + "define fluent function nth(source List<Integer>, n Integer): source[n]\n"
            + 'define "R": (from {5, 6, 7} N return N).nth(1)\n',
            None,
            ["6", "6", "6"],
        ),
        (
            "same-lib non-fluent first(source, n): source[n] function-call form is not shadowed by built-in First",
            _BASE_HEADER
            + "define function first(source List<Integer>, n Integer): source[n]\n"
            + 'define "R": first((from {5, 6, 7} N return N), 1)\n',
            None,
            ["6", "6", "6"],
        ),
        (
            "included fluent first(source, n): source[n] on query returns scalar 6",
            _INC_HEADER + 'define "R": (from {5, 6, 7} N return N).first(1)\n',
            {
                "Helper": _HELPER_HEADER
                + "define fluent function first(source List<Integer>, n Integer): source[n]\n"
            },
            ["6", "6", "6"],
        ),
        (
            "fluent nth over retrieve query correlates per patient",
            _BASE_HEADER
            + "define fluent function nth(source List<String>, n Integer): source[n]\n"
            + 'define "R": (from [Observation] O where O.status = \'final\' sort by O.id asc return O.id).nth(0)\n',
            None,
            ["o1-p1", "o4-p2", "NULL"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item4_library_fluent_indexer_over_query_receiver(engine, engine_connections, label, cql, includes, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql, includes) == expected, label


# ---------------------------------------------------------------------------
# Items 5 & 6 (PR63-REV-004/005/006/007): unified source-kind classifier,
# SymbolInfo.source_ast on alias rebinding, shadowed include names, and
# conforming 'as List<T>' casts in set operations
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "cql", "includes", "expected"),
    [
        (
            "6c (REV-007): conforming as List<T> cast inside set operation",
            _BASE_HEADER
            + 'define "R": Count(from ((Patient.name as List<FHIR.HumanName>) union Patient.name) N where N.family = \'Doe\' return N.family)\n',
            None,
            ["1", "0", "0"],
        ),
        (
            "6a (REV-005): alias name X bound to list literal in earlier define, then to retrieve",
            _BASE_HEADER
            + 'define "Earlier": Count(from {1, 2, 3} X where X > 1 return X)\n'
            + 'define "R": Count(from [Observation] X where X.status = \'final\' return X.id)\n',
            None,
            ["2", "1", "0"],
        ),
        (
            "6a (REV-005): alias name N bound to list literal in earlier define, then to row-level retrieve union",
            _BASE_HEADER
            + 'define "Earlier": Count(from {1, 2, 3} N where N > 1 return N)\n'
            + 'define "R": Count(from ([Observation] union [Observation]) N where N.status = \'final\' return N.id)\n',
            None,
            ["2", "1", "0"],
        ),
        (
            "6b (REV-006): local define named like an included library navigating .name",
            _INC_HEADER
            + 'define "Helper": First([Patient])\n'
            + 'define "R": Count(from ("Helper".name union Patient.name) N where N.family = \'Doe\' return N.family)\n',
            {"Helper": _HELPER_DEFINES},
            ["1", "0", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_items_5_6_unified_classifier_alias_rebinding_and_cast_setop(engine, engine_connections, label, cql, includes, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql, includes) == expected, label


# ---------------------------------------------------------------------------
# Item 3-LOW: singleton from tuple query + cycles through define function
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "expr", "expected"),
    [
        (
            "parenthesized (singleton from tuple query).w returns scalar 2 (not ['2'])",
            "(singleton from (from {1} N return Tuple { v: N, w: N + 1 })).w",
            ["2", "2", "2"],
        ),
        (
            "unparenthesized singleton from (tuple query).w on 1-element list returns 2",
            "singleton from (from {1} N return Tuple { v: N, w: N + 1 }).w",
            ["2", "2", "2"],
        ),
        (
            "unparenthesized singleton from (tuple query).w on empty list returns NULL",
            "singleton from (from {1} N where N > 9 return Tuple { v: N, w: N + 1 }).w",
            ["NULL", "NULL", "NULL"],
        ),
    ],
    ids=["paren-1", "unparen-1", "unparen-empty"],
)
def test_item3_low_singleton_tuple_projection(engine, engine_connections, label, expr, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + f'define "R": {expr}\n') == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_item3_low_unparenthesized_singleton_tuple_multi_element_errors(engine, engine_connections):
    """CQL 1.5 §20.30: singleton from a 2-element list raises SingletonFrom error, not BinderException."""
    cql = _BASE_HEADER + 'define "R": singleton from (from {1, 2} N return Tuple { v: N, w: N + 1 }).w\n'
    with _engine(engine, engine_connections) as con:
        with pytest.raises(duckdb.InvalidInputException, match="SingletonFrom"):
            _eval_r(con, cql)


@pytest.mark.parametrize(
    ("label", "body"),
    [
        (
            "define -> function -> define",
            'define "A": F()\ndefine function F(): "A"\n',
        ),
        (
            "define -> function -> function -> define",
            'define "A": F()\ndefine function F(): G()\ndefine function G(): "A"\n',
        ),
        (
            "function -> function cycle (even when unused by any define)",
            "define function F(): G()\ndefine function G(): F()\n",
        ),
        (
            "direct self-recursive function",
            "define function F(): F()\n",
        ),
        (
            "define -> fluent function -> define",
            'define "A": (1).f()\ndefine fluent function f(x Integer): "A"\n',
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_item3_low_cycles_through_define_function_raise_translation_error(label, body):
    """PR58-REV-002: cycles passing through define function bodies must raise TranslationError."""
    from fhir4ds.cql.translator import translate_cql

    with pytest.raises(TranslationError, match="Circular definition reference detected"):
        translate_cql(_BASE_HEADER + body)


def test_item3_low_function_parameter_shadowing_and_overload_delegation_are_not_cycles():
    """Legal CQL controls: (1) a function parameter named like a define shadows it;
    (2) overloaded functions calling another overload of the same name (QICoreCommon.references
    / CMS145.overlapsDayOfEncounter pattern) must NOT be falsely rejected as a cycle."""
    from fhir4ds.cql.translator import translate_cql

    cql = (
        _BASE_HEADER
        + 'define "A": Id(5)\n'
        + "define function Id(A Integer): A + 1\n"
        + "define fluent function wrap(xs List<Integer>, n Integer): xs X return X.wrap(n)\n"
        + "define fluent function wrap(x Integer, n Integer): x + n\n"
        + 'define "B": ({1, 2}).wrap(10)\n'
    )
    out = translate_cql(cql)
    assert {"A", "B"} <= set(out)


# ---------------------------------------------------------------------------
# DQM-discovered regressions pinned for WP-59:
# 1. CQLClinicalValueKind must not classify FHIR resources with `.code` as CQL Code (CMS832).
# 2. Backbone-array query with `return <expr> sort ascending/descending` inside a fluent
#    function called inside an outer WHERE must preserve `list(... ORDER BY ...)` through
#    `replace_qualified_alias` and resolve bare `sort ascending` against `body_sql` (CMS996/CMS1264).
# 3. `function_inliner` must preserve `ReturnClause.distinct` / `explicit_distinct` (CMS832/Item 1).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_dqm_regression_distinct_observations_with_same_code_are_not_collapsed(engine):
    """CMS832 regression pin: two distinct FHIR Observations sharing the same `code`
    CodeableConcept must NOT be collapsed to 1 by `CQLListDistinctEq` / `CQLClinicalValueKind`."""
    same_code = {"coding": [{"system": "http://loinc.org", "code": "2160-0"}]}
    rows = [
        ("p1", "Patient", None, {}),
        ("p2", "Patient", None, {}),
        ("o1", "Observation", "p1", {"status": "final", "code": same_code, "valueQuantity": {"value": 1.1, "unit": "mg/dL"}}),
        ("o2", "Observation", "p1", {"status": "final", "code": same_code, "valueQuantity": {"value": 1.8, "unit": "mg/dL"}}),
        ("o3", "Observation", "p2", {"status": "final", "code": same_code, "valueQuantity": {"value": 0.9, "unit": "mg/dL"}}),
    ]
    cql = (
        _BASE_HEADER
        + "define function PatientObs():\n"
        + "  from [Observation] O where O.status = 'final' return O\n"
        + 'define "R": Count(PatientObs())\n'
    )
    with _engine(engine) as con:
        con.execute("DELETE FROM resources")
        for rid, rtype, pid, extra in rows:
            con.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?)",
                [rtype, rid, pid, json.dumps({"resourceType": rtype, "id": rid, **extra})],
            )
        lib = parse_cql(cql)
        t = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
        t.translate_library(lib)
        sql = t.translate_library_to_population_sql(
            library=lib, output_columns={"R": "R"}, parameters={}, patient_ids=None
        )
        df = con.execute(sql).df().sort_values("patient_id")
        assert df["patient_id"].tolist() == ["p1", "p2"]
        assert [str(v) for v in df["R"].tolist()] == ["2", "1"]


@pytest.mark.parametrize("engine", ["python", "c++"])
def test_dqm_regression_backbone_array_bare_sort_ascending_preserved_in_where(engine):
    """CMS996/CMS1264 regression pin: a fluent function querying an Encounter's backbone
    `location` array with `return end of Location.period sort ascending`, invoked inside an
    outer `where` clause, must order by the returned timestamp (not document order) and keep
    `SQLFunctionCall.order_by` intact across `replace_qualified_alias`."""
    rows = [
        ("p1", "Patient", None, {}),
        ("p2", "Patient", None, {}),
        # p1: later departure appears FIRST in JSON array; earlier appears SECOND.
        # `Last(... sort ascending)` must return 15:00:00 (not 10:00:00);
        # `First(... sort ascending)` must return 10:00:00 (not 15:00:00).
        (
            "e1",
            "Encounter",
            "p1",
            {
                "status": "finished",
                "location": [
                    {"period": {"start": "2026-05-01T12:00:00", "end": "2026-05-01T15:00:00"}},
                    {"period": {"start": "2026-05-01T08:00:00", "end": "2026-05-01T10:00:00"}},
                ],
            },
        ),
        # p2: single location ending at 09:00:00 (fails >= 14:00:00 check).
        (
            "e2",
            "Encounter",
            "p2",
            {
                "status": "finished",
                "location": [
                    {"period": {"start": "2026-05-01T08:00:00", "end": "2026-05-01T09:00:00"}},
                ],
            },
        ),
    ]
    cql = (
        _BASE_HEADER
        + "define fluent function edLastEnd(E Encounter):\n"
        + "  Last(E.location L where end of L.period is not null return end of L.period sort ascending)\n"
        + "define fluent function edFirstEnd(E Encounter):\n"
        + "  First(E.location L where end of L.period is not null return end of L.period sort ascending)\n"
        + 'define "Matched":\n'
        + "  [Encounter] E\n"
        + "    where E.edLastEnd() >= @2026-05-01T14:00:00\n"
        + "      and E.edFirstEnd() <= @2026-05-01T11:00:00\n"
        + 'define "R": Count("Matched")\n'
    )
    with _engine(engine) as con:
        con.execute("DELETE FROM resources")
        for rid, rtype, pid, extra in rows:
            con.execute(
                "INSERT INTO resources VALUES (?, ?, ?, ?)",
                [rtype, rid, pid, json.dumps({"resourceType": rtype, "id": rid, **extra})],
            )
        lib = parse_cql(cql)
        t = CQLToSQLTranslator(connection=con, library_loader=lambda *a: None)
        t.translate_library(lib)
        sql = t.translate_library_to_population_sql(
            library=lib, output_columns={"R": "R"}, parameters={}, patient_ids=None
        )
        assert "ORDER BY" in sql, sql
        assert "list_sort(" not in sql, sql
        df = con.execute(sql).df().sort_values("patient_id")
        assert df["patient_id"].tolist() == ["p1", "p2"]
        assert [str(v) for v in df["R"].tolist()] == ["1", "0"]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "fn_def", "expected"),
    [
        (
            "return all preserves duplicate statuses inside inlined function",
            "define function Statuses(): [Observation] O where O.status = 'final' return all O.status\n",
            ["2", "1", "0"],
        ),
        (
            "plain return deduplicates statuses inside inlined function",
            "define function Statuses(): [Observation] O where O.status = 'final' return O.status\n",
            ["1", "1", "0"],
        ),
        (
            "return distinct deduplicates statuses inside inlined function",
            "define function Statuses(): [Observation] O where O.status = 'final' return distinct O.status\n",
            ["1", "1", "0"],
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else None,
)
def test_dqm_regression_function_inliner_preserves_return_distinct(
    engine, engine_connections, label, fn_def, expected
):
    """Function inliner must preserve ReturnClause.distinct and explicit_distinct."""
    cql = _BASE_HEADER + fn_def + 'define "R": Count(Statuses())\n'
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, cql) == expected, label


# ---------------------------------------------------------------------------
# WP-59 code review regressions (CR-001 .. CR-016). Each case was a wrong
# answer or a crash reported by the independent review of the first cut.
# ---------------------------------------------------------------------------


def _eval_r_two_pass(con, cql: str, includes: dict[str, str] | None = None) -> list[str]:
    """`_eval_r` through the DQM sequence: the metadata pass, THEN the population SQL.

    A definition is translated twice on this path, so an in-place mutation of a
    definition's CQL AST (a `sort by` key in particular) corrupts the second pass.
    """
    def _loader(name: str, version: str | None = None):
        if includes and name in includes:
            return parse_cql(includes[name])
        return None

    library = parse_cql(cql)
    translator = CQLToSQLTranslator(connection=con, library_loader=_loader)
    translator.prepare_population_metadata(library)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={"R": "R"}, parameters={}, patient_ids=None
    )
    df = con.execute(sql).df().sort_values("patient_id")
    return [
        "NULL" if value is None or (not isinstance(value, (list, dict)) and pd.isna(value))
        else str(value.tolist() if hasattr(value, "tolist") else value)
        for value in df["R"].tolist()
    ]


def _sort_regressions() -> list[tuple[str, str, list[str]]]:
    o_first = 'define "O": First([Observation] O where O.id = \'o1-p1\')\n'
    return [
        (
            "CR-001 sort by Upper($this) over a list source, two-pass",
            'define "R": First(Patient.name.family F sort by Upper($this) asc)\n',
            ["Doe", "Smith", "NULL"],
        ),
        (
            "CR-001 + CR-014 sort by C.valueQuantity.value asc is numeric, two-pass",
            o_first
            + 'define "R": First("O".component C sort by C.valueQuantity.value asc '
              "return C.valueQuantity.value)\n",
            ["9", "NULL", "NULL"],
        ),
        (
            "CR-005 sort by <let> reads the let, not a FHIR property named k",
            'define "R": First(from Patient.name N let k: if N.family = \'Roe\' then 100 '
              "else 1 sort by k asc return N.family)\n",
            ["Doe", "Smith", "NULL"],
        ),
        (
            "CR-005 sort by a quoted library define",
            'define "ObsCnt": Count([Observation])\n'
              'define "R": First(Patient.name N sort by "ObsCnt" desc return N.family)\n',
            ["Doe", "Smith", "NULL"],
        ),
        (
            "CR-006 outer sort over a sorted list subquery WITH a return clause",
            'define "R": First(((from Patient.name N return N.family) F sort desc) '
              "X return X sort asc)\n",
            ["Doe", "Smith", "NULL"],
        ),
        (
            "CR-007 a sorted query over an empty list is [], not NULL",
            'define "R": Count(from Patient.name N sort by N.family)\n',
            ["2", "1", "0"],
        ),
        (
            "CR-008 a retrieve that appears only inside sort by gets its CTE",
            'define "R": First(Patient.name N sort by Count([Observation]) desc '
              "return N.family)\n",
            ["Doe", "Smith", "NULL"],
        ),
    ]


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "body", "expected"),
    _sort_regressions(),
    ids=[case[0] for case in _sort_regressions()],
)
def test_review_sort_by_regressions(engine, engine_connections, label, body, expected):
    """`sort by` keys are evaluated in the element scope and survive two-pass translation."""
    with _engine(engine, engine_connections) as con:
        assert _eval_r_two_pass(con, _BASE_HEADER + body) == expected, label


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "body", "expected"),
    [
        (
            "CR-007 sorted list query answers [] for the patient with no names",
            'define "R": from Patient.name N sort by N.family\n',
            None,
        ),
        (
            "CR-009 fluent indexer over a SORTED query receiver takes the ordered element",
            "define fluent function nth(xs List<Integer>, n Integer): xs[n]\n"
              'define "R": (from {30, 10, 20} N sort by N asc).nth(0)\n',
            ["10", "10", "10"],
        ),
        (
            "CR-015 (singleton from <tuple query>).w keeps its Integer type in arithmetic",
            'define "R": (singleton from (from {1} N return Tuple { v: N, w: N + 1 })).w + 10\n',
            ["12", "12", "12"],
        ),
        (
            "CR-016 fluent `singleton from xs` yields the scalar, not a one-element list",
            "define fluent function onlyOne(xs List<Integer>): singleton from xs\n"
              'define "R": (from {42} N return N).onlyOne()\n',
            ["42", "42", "42"],
        ),
    ],
    ids=[
        "sorted-list-query-empty-is-empty-list",
        "fluent-indexer-sorted-receiver",
        "singleton-tuple-field-arithmetic",
        "fluent-unary-singleton-is-scalar",
    ],
)
def test_review_list_value_regressions(engine, engine_connections, label, body, expected):
    with _engine(engine, engine_connections) as con:
        out = _eval_r(con, _BASE_HEADER + body)
        if expected is None:
            assert out[2] == "[]", label
            assert out[0].index('"Doe"') < out[0].index('"Roe"'), label
        else:
            assert out == expected, label


_MIXED_REVIEW = 'define "A": distinct [Observation]\n'
_MIXED_FILTERED = 'define "A": distinct ([Observation] O where O.status = \'preliminary\')\n'


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "prelude", "expr", "expected"),
    [
        ("CR-012 mixed intersect", _MIXED_REVIEW, '"A" intersect [Observation]', ["3", "1", "0"]),
        ("CR-012 mixed except", _MIXED_REVIEW, '"A" except [Observation]', ["0", "0", "0"]),
        (
            "CR-012 mixed union with a filtered query operand",
            _MIXED_FILTERED,
            '"A" union ([Observation] O where O.status = \'final\')',
            ["3", "1", "0"],
        ),
    ],
    ids=["mixed-intersect", "mixed-except", "mixed-union-filtered-query"],
)
def test_review_mixed_stored_list_setops(engine, engine_connections, label, prelude, expr, expected):
    with _engine(engine, engine_connections) as con:
        assert _eval_r(con, _BASE_HEADER + prelude + f'define "R": Count({expr})\n') == expected, label


_REVIEW_HELPER = (
    'define "Names": Patient.name\n'
    'define "Encs": [Observation]\n'
    'define "Encs2": "Encs"\n'
    'define "Collapsed": collapse { Interval[1, 3], Interval[2, 5] }\n'
    'define "OverflowInts": {2147483647, 1}\n'
    'define "Decimals": {0.1, 0.2}\n'
    "define function B(): [Observation] O return O.id\n"
    "define function A(): B()\n"
)


@pytest.mark.parametrize("engine", ["python", "c++"])
@pytest.mark.parametrize(
    ("label", "body", "expected"),
    [
        ("CR-002 distinct Helper.<nav-list define>", 'Count(distinct Helper."Names")', ["2", "1", "0"]),
        ("CR-003 First(Helper.<resource define>).id", 'First(Helper."Encs").id', None),
        ("CR-004 Helper.<nav-list define>[0]", 'Helper."Names"[0]', None),
        ("CR-010 Count(Helper.<collapse define>)", 'Count(Helper."Collapsed")', ["1", "1", "1"]),
        ("CR-010 Sum(Helper.<Integer list>) overflows to null", 'Sum(Helper."OverflowInts")', ["NULL"] * 3),
        ("CR-010 Sum(Helper.<Decimal list>) is exact", 'Sum(Helper."Decimals")', ["0.3"] * 3),
        ("CR-013 alias of an included bare-retrieve define", 'Count(Helper."Encs2")', ["3", "1", "0"]),
        (
            "CR-011 a chained call resolves in its OWN library",
            'define function B(): {1, 2, 3, 4, 5}\ndefine "R": Count(Helper.A())\n',
            ["3", "1", "0"],
        ),
    ],
    ids=[
        "distinct-included-nav-list",
        "first-included-resource-define-id",
        "indexer-included-nav-list",
        "count-included-collapse",
        "sum-included-integer-overflow",
        "sum-included-decimal-exact",
        "count-included-alias-of-bare-retrieve",
        "chained-call-own-library",
    ],
)
def test_review_included_library_regressions(engine, engine_connections, label, body, expected):
    """Included-library defines and functions behave like their local spellings."""
    if body.startswith("define function"):
        cql = _INC_HEADER + body
    else:
        cql = _INC_HEADER + f'define "R": {body}\n'
    with _engine(engine, engine_connections) as con:
        out = _eval_r(con, cql, {"Helper": _HELPER_HEADER + _REVIEW_HELPER})
        if expected is None and "Encs" in body:
            # the retrieve has no defined order: the id must be one of the patient's own
            p1_ids = ("o1-p1", "o2-p1", "o3-p1")
            assert any(i in out[0] for i in p1_ids), label
            assert "o4-p2" in out[1] and not any(i in out[1] for i in p1_ids), label
            assert out[2] == "NULL", label
        elif expected is None:
            # the element is one of the patient's own names, never another patient's
            assert '"family"' in out[0] and "Doe" in out[0] or "Roe" in out[0], label
            assert "Smith" in out[1] and "Doe" not in out[1], label
            assert out[2] == "NULL", label
        else:
            assert out == expected, label
