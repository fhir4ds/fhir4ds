"""End-to-end DuckDB parity regression tests for v0.0.30 Track 2 remediation.

Covers CQL translator & execution fixes across both desktop native C++ registration
and forced Python fallback registration:
- QA-D03-001: ToChars define passed to Combine and logical operators (no AttributeError)
- QA-D03-004: nested set-operation defines `((A intersect B) except C) union C`
- QA-D03-005: included-library topo-sort with CTE ref inside CASE/CAST/EXISTS
- QA-D03-007: mixed set-operation `DistA except B` (stored resource list vs filtered rows)
- QA-D03-009: `from ToChars('aba') ch where ch = 'a' return all ch`
- QA-D04-002: retrieve_optimizer never replaces fhirpath_bool with VARCHAR column
- QA-D04-004: 2-level transitive & diamond library includes (`Main -> Mid -> Base`)
- QA-D09-003: inline `Count(A except B)` and `Count(A intersect B)` across audit modes
"""

from __future__ import annotations

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator


def _make_connection(engine: str) -> duckdb.DuckDBPyConnection:
    if engine == "desktop":
        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        flags = fhir4ds.register(con)
        assert flags["fhirpath_cpp"] and flags["cql_cpp"]
        return con
    con = duckdb.connect()
    orig_version = duckdb.__version__
    try:
        duckdb.__version__ = "0.0.0-forced-python-fallback"
        flags = fhir4ds.register(con)
        assert not flags["fhirpath_cpp"] and not flags["cql_cpp"]
    finally:
        duckdb.__version__ = orig_version
    return con


def _load_resources(con: duckdb.DuckDBPyConnection, resources: list[dict]) -> None:
    loader = FHIRDataLoader(con)
    loader.load_resources(resources)


# ---------------------------------------------------------------------------
# QA-D03-001 & QA-D03-009: ToChars define in Combine, logic, and query source
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
def test_qa_d03_001_and_009_tochars_combine_logic_and_query_source(engine: str) -> None:
    con = _make_connection(engine)
    _load_resources(con, [{"resourceType": "Patient", "id": "p1"}])

    cql = """library TestToChars version '1.0.0'
using FHIR version '4.0.1'
context Patient
define C: ToChars('aab')
define Joined: Combine(C, '-')
define Filtered: from ToChars('aba') ch where ch = 'a' return all ch
"""
    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(cql),
        output_columns={"C": "C", "Joined": "Joined", "Filtered": "Filtered"},
    )
    rows = con.execute(sql).fetchall()
    assert rows == [("p1", ["a", "a", "b"], "a-a-b", ["a", "a"])]

    bad_logic = """library TestToCharsLogic version '1.0.0'
using FHIR version '4.0.1'
context Patient
define C: ToChars('aab')
define Bad: C and true
"""
    with pytest.raises(TranslationError):
        CQLToSQLTranslator().translate_library_to_population_sql(parse_cql(bad_logic))


# ---------------------------------------------------------------------------
# QA-D03-004: nested set-operation defines (`((A intersect B) except C) union C`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
def test_qa_d03_004_nested_set_operation_define(engine: str) -> None:
    con = _make_connection(engine)
    _load_resources(
        con,
        [
            {"resourceType": "Patient", "id": "p1"},
            {"resourceType": "Patient", "id": "p2"},
            {
                "resourceType": "Observation",
                "id": "o10",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 10,
            },
            {
                "resourceType": "Observation",
                "id": "o20",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 20,
            },
            {
                "resourceType": "Observation",
                "id": "o40",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 40,
            },
            {
                "resourceType": "Observation",
                "id": "o25",
                "status": "final",
                "subject": {"reference": "Patient/p2"},
                "valueInteger": 25,
            },
        ],
    )

    cql = """library TestNestedSetOp version '1.0.0'
using FHIR version '4.0.1'
context Patient
define A: [Observation] O where O.valueInteger >= 10
define B: [Observation] O where O.valueInteger <= 30
define C: [Observation] O where O.valueInteger = 20
define ChainSet: ((A intersect B) except C) union C
define ChainCount: Count(ChainSet)
"""
    pop_sql = CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(cql), output_columns={"ChainCount": "ChainCount"}
    )
    rows = dict(con.execute(pop_sql).fetchall())
    # p1: A={o10,o20,o40}, B={o10,o20}, C={o20} -> ((A∩B)\C)∪C = {o10, o20} (count 2)
    # p2: A={o25}, B={o25}, C={} -> {o25} (count 1)
    assert rows == {"p1": 2, "p2": 1}


# ---------------------------------------------------------------------------
# QA-D03-005: included-library topo-sort with CTE ref inside CASE/CAST/EXISTS
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
def test_qa_d03_005_included_library_topo_sort_over_case_cast_exists(engine: str) -> None:
    con = _make_connection(engine)
    _load_resources(
        con,
        [
            {"resourceType": "Patient", "id": "p1"},
            {"resourceType": "Patient", "id": "p2"},
            {
                "resourceType": "Observation",
                "id": "o1",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "effectiveDateTime": "2014-06-01T12:00:00Z",
            },
            {
                "resourceType": "Observation",
                "id": "o2",
                "status": "final",
                "subject": {"reference": "Patient/p2"},
                "effectiveDateTime": "2014-07-15T12:00:00Z",
            },
        ],
    )

    helper_cql = """library Helper version '1.0.0'
using FHIR version '4.0.1'
context Patient
define IncBool: First([Observation] O return O.effective overlaps day of Target)
define Target: Interval[@2014-06-01, @2014-06-02]
"""
    main_cql = """library Main version '1.0.0'
using FHIR version '4.0.1'
include Helper version '1.0.0' called Helper
context Patient
define MainCheck: Helper.IncBool
"""
    libs = {"Helper": parse_cql(helper_cql)}
    translator = CQLToSQLTranslator(library_loader=lambda name: libs.get(name))
    sql = translator.translate_library_to_population_sql(
        parse_cql(main_cql), output_columns={"MainCheck": "MainCheck"}
    )
    assert sql.index('"Helper.Target"') < sql.index('"Helper.IncBool"')
    rows = dict(con.execute(sql).fetchall())
    assert rows == {"p1": True, "p2": False}


# ---------------------------------------------------------------------------
# QA-D03-007: mixed set operation `DistA except B`
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
def test_qa_d03_007_mixed_stored_resource_list_except_filtered_rows(engine: str) -> None:
    con = _make_connection(engine)
    _load_resources(
        con,
        [
            {"resourceType": "Patient", "id": "p1"},
            {"resourceType": "Patient", "id": "p2"},
            {
                "resourceType": "Observation",
                "id": "o10",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 10,
            },
            {
                "resourceType": "Observation",
                "id": "o25",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 25,
            },
            {
                "resourceType": "Observation",
                "id": "o30",
                "status": "final",
                "subject": {"reference": "Patient/p2"},
                "valueInteger": 30,
            },
        ],
    )

    cql = """library TestMixedExcept version '1.0.0'
using FHIR version '4.0.1'
context Patient
define DistA: distinct [Observation]
define B: [Observation] O where O.valueInteger >= 20
define MixedE: DistA except B
define MixedCount: Count(MixedE)
"""
    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(cql), output_columns={"MixedCount": "MixedCount"}
    )
    rows = dict(con.execute(sql).fetchall())
    assert rows == {"p1": 1, "p2": 0}


# ---------------------------------------------------------------------------
# QA-D04-002: retrieve_optimizer preserves BOOLEAN type for fhirpath_bool
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
def test_qa_d04_002_fhirpath_bool_not_replaced_by_varchar_precomputed_column(
    engine: str,
) -> None:
    con = _make_connection(engine)
    _load_resources(
        con,
        [
            {"resourceType": "Patient", "id": "p-false"},
            {"resourceType": "Patient", "id": "p-true"},
            {"resourceType": "Patient", "id": "p-str"},
            {
                "resourceType": "Observation",
                "id": "obs-false",
                "status": "final",
                "subject": {"reference": "Patient/p-false"},
                "valueBoolean": False,
            },
            {
                "resourceType": "Observation",
                "id": "obs-true",
                "status": "final",
                "subject": {"reference": "Patient/p-true"},
                "valueBoolean": True,
            },
            {
                "resourceType": "Observation",
                "id": "obs-str",
                "status": "final",
                "subject": {"reference": "Patient/p-str"},
                "valueString": "false",
            },
        ],
    )

    cql = """library TestBoolChoice version '1.0.0'
using FHIR version '4.0.1'
context Patient
define FirstVal: First([Observation] O return O.value as Boolean)
define ValIsFalse: FirstVal is false
define ValIsTrue: FirstVal is true
define ValIsNull: FirstVal is null
"""
    translator = CQLToSQLTranslator()
    names = ("FirstVal", "ValIsFalse", "ValIsTrue", "ValIsNull")
    sql = translator.translate_library_to_population_sql(
        parse_cql(cql), output_columns={name: name for name in names}
    )
    assert all(translator.get_definition_meta(name).is_scalar_boolean for name in names)
    rows = {r[0]: r[1:] for r in con.execute(sql).fetchall()}
    assert rows["p-false"] == (False, True, False, False)
    assert rows["p-true"] == (True, False, True, False)
    assert rows["p-str"] == (False, False, False, True)


# ---------------------------------------------------------------------------
# QA-D04-004: 2-level transitive & diamond library includes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
def test_qa_d04_004_transitive_and_diamond_includes(engine: str) -> None:
    con = _make_connection(engine)
    _load_resources(
        con,
        [
            {"resourceType": "Patient", "id": "p1"},
            {"resourceType": "Patient", "id": "p2"},
            {
                "resourceType": "Observation",
                "id": "obs-1",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
            },
            {
                "resourceType": "Condition",
                "id": "cond-1",
                "subject": {"reference": "Patient/p1"},
            },
        ],
    )

    base_cql = """library BaseLib version '1.0.0'
using FHIR version '4.0.1'
context Patient
define HasObs: exists([Observation])
"""
    base2_cql = """library BaseLib2 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define HasCond: exists([Condition])
"""
    mid_a_cql = """library MidA version '1.0.0'
using FHIR version '4.0.1'
include BaseLib version '1.0.0' called B
context Patient
define AHasObs: B.HasObs
"""
    mid_b_cql = """library MidB version '1.0.0'
using FHIR version '4.0.1'
include BaseLib version '1.0.0' called B
include BaseLib2 version '1.0.0' called B2
context Patient
define BHasBoth: B.HasObs and B2.HasCond
"""
    main_cql = """library DiamondMain version '1.0.0'
using FHIR version '4.0.1'
include MidA version '1.0.0' called MA
include MidB version '1.0.0' called MB
context Patient
define TransitiveOnly: MA.AHasObs
define DiamondBoth: MA.AHasObs and MB.BHasBoth
"""
    libs = {
        "BaseLib": parse_cql(base_cql),
        "BaseLib2": parse_cql(base2_cql),
        "MidA": parse_cql(mid_a_cql),
        "MidB": parse_cql(mid_b_cql),
    }
    translator = CQLToSQLTranslator(library_loader=lambda name: libs.get(name))
    sql = translator.translate_library_to_population_sql(parse_cql(main_cql))
    rows = {r[0]: r[1:] for r in con.execute(sql).fetchall()}
    assert rows == {
        "p1": (True, True),
        "p2": (False, False),
    }


# ---------------------------------------------------------------------------
# QA-D09-003: inline Count(A except B) & Count(A intersect B) across audit modes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ["desktop", "python"])
@pytest.mark.parametrize("audit_mode", [False, True])
def test_qa_d09_003_inline_count_except_and_intersect(
    engine: str, audit_mode: bool
) -> None:
    con = _make_connection(engine)
    _load_resources(
        con,
        [
            {"resourceType": "Patient", "id": "p1"},
            {"resourceType": "Patient", "id": "p2"},
            {
                "resourceType": "Observation",
                "id": "o1",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 10,
            },
            {
                "resourceType": "Observation",
                "id": "o2",
                "status": "final",
                "subject": {"reference": "Patient/p1"},
                "valueInteger": 20,
            },
            {
                "resourceType": "Observation",
                "id": "o3",
                "status": "final",
                "subject": {"reference": "Patient/p2"},
                "valueInteger": 20,
            },
        ],
    )

    cql = """library TestCountSetOps version '1.0.0'
using FHIR version '4.0.1'
context Patient
define AllObs: [Observation]
define HighObs: [Observation] O where O.valueInteger >= 20
define InlineExceptQuery: Count(([Observation] O where O.status = 'final') except ([Observation] O where O.valueInteger >= 20)) >= 1
define InlineIntersectQuery: Count(([Observation] O where O.status = 'final') intersect ([Observation] O where O.valueInteger >= 20)) >= 1
define InlineExceptDefines: Count(AllObs except HighObs) >= 1
define InlineIntersectDefines: Count(AllObs intersect HighObs) >= 1
"""
    sql = CQLToSQLTranslator(audit_mode=audit_mode).translate_library_to_population_sql(
        parse_cql(cql),
        output_columns={
            "InlineExceptQuery": "InlineExceptQuery",
            "InlineIntersectQuery": "InlineIntersectQuery",
            "InlineExceptDefines": "InlineExceptDefines",
            "InlineIntersectDefines": "InlineIntersectDefines",
        },
    )
    rows = {r[0]: r[1:] for r in con.execute(sql).fetchall()}
    if not audit_mode:
        assert rows["p1"] == (True, True, True, True)
        assert rows["p2"] == (False, True, False, True)
    else:
        assert [c["result"] for c in rows["p1"]] == [True, True, True, True]
        assert [c["result"] for c in rows["p2"]] == [False, True, False, True]
        # Verify audit evidence carries the actual winning resource target(s), not None!
        except_targets = [
            ev["target"] for ev in rows["p1"][0]["evidence"] if ev.get("target")
        ]
        assert any("Observation/o1" in t for t in except_targets)
        intersect_targets = [
            ev["target"] for ev in rows["p1"][1]["evidence"] if ev.get("target")
        ]
        assert any("Observation/o2" in t for t in intersect_targets)
