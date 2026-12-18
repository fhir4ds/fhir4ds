"""FHIR4-104 and FHIR4-143: Boolean defines preserve nullable values.

Selectors, navigation, predicates and aliases produce one Boolean value per
patient. CQL consumers read TRUE, FALSE or NULL. Subject-based population
membership is the boundary that interprets NULL as FALSE (QM IG 3.10).
"""

from __future__ import annotations

import json

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.context import RowShape
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

from .wasm_runtime_helpers import no_python_connection

_PREAMBLE = """library FHIR4104 version '1.0.0'
using FHIR version '4.0.1'
context Patient

define Target: Interval[@2014-06-01, @2014-06-02]
"""


def _python_only_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    return con


def _cpp_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    status = fhir4ds.register(con)
    assert status == {"fhirpath_cpp": True, "cql_cpp": True}, status
    return con


def _seed(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources "
        "(id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
    )
    rows = [
        ("p1", "Patient", {"resourceType": "Patient", "id": "p1", "active": True}, "p1"),
        ("p2", "Patient", {"resourceType": "Patient", "id": "p2", "active": False}, "p2"),
        ("p3", "Patient", {"resourceType": "Patient", "id": "p3"}, "p3"),
        # p1: partial date "2014" -> `overlaps day of Target` is UNCERTAIN (null)
        (
            "o1",
            "Observation",
            {"resourceType": "Observation", "id": "o1", "subject": {"reference": "Patient/p1"},
             "effectiveDateTime": "2014"},
            "p1",
        ),
        # p2: overlaps -> TRUE
        (
            "o2",
            "Observation",
            {"resourceType": "Observation", "id": "o2", "subject": {"reference": "Patient/p2"},
             "effectivePeriod": {"start": "2014-05-31", "end": "2014-06-01"}},
            "p2",
        ),
        # p3: before the target -> FALSE
        (
            "o3",
            "Observation",
            {"resourceType": "Observation", "id": "o3", "subject": {"reference": "Patient/p3"},
             "effectiveDateTime": "2014-01-01"},
            "p3",
        ),
    ]
    for rid, rtype, payload, pref in rows:
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?::JSON, ?)",
            [rid, rtype, json.dumps(payload), pref],
        )


def _truth(value: object) -> object:
    """A projected Boolean is a SQL BOOLEAN (or NULL) on every surface — never
    the 'true'/'false' text a FHIR boolean leaf is otherwise transported as."""
    assert value is None or isinstance(value, bool), f"not a SQL BOOLEAN: {value!r}"
    return value


def _cell(key: str, value: object) -> object:
    """Validate Boolean columns strictly (no VARCHAR coercion), passing strings for `If`."""
    return value if key == "If" else _truth(value)


def _run(
    cql: str,
    names: list[str],
    *,
    library: str | None = None,
    includes: str = "",
    translator_kwargs: dict | None = None,
) -> tuple[CQLToSQLTranslator, str, dict[str, dict[str, object]]]:
    loader = None
    if library is not None:
        parsed = parse_cql(library)
        loader = lambda alias, version=None, _lib=parsed: _lib  # noqa: E731
    header = (
        "library FHIR4104 version '1.0.0'\n"
        "using FHIR version '4.0.1'\n"
        + (includes + "\n" if includes else "")
        + "context Patient\n\n"
        + "define Target: Interval[@2014-06-01, @2014-06-02]\n"
    )
    translator = CQLToSQLTranslator(library_loader=loader, **(translator_kwargs or {}))
    sql = translator.translate_library_to_population_sql(
        parse_cql(header + cql), output_columns={n: n for n in names}
    )
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        with no_python_connection() as no_py:
            tables = {}
            for label, con in (("py", py), ("cpp", cpp), ("no_py", no_py)):
                _seed(con)
                cur = con.execute(sql)
                cols = [d[0] for d in cur.description]
                tables[label] = {r[0]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()}
    finally:
        py.close()
        cpp.close()
    # all three surfaces must agree cell for cell
    for label in ("cpp", "no_py"):
        assert tables[label] == tables["py"], f"{label} disagrees with the Python authority"
    return translator, sql, tables["py"]


#: the three values a single-element Boolean define holds, and what each consumer must answer
#: per patient: (p1 = null, p2 = true, p3 = false)
_CONSUMERS = {
    "Value": "{s}",
    "If": "if {s} then 'yes' else 'no'",
    "Where": "exists ([Observation] O where {s})",
    "AndTrue": "{s} and true",
    "OrNull": "{s} or null",
    "XorTrue": "{s} xor true",
    "ImpliesFalse": "{s} implies false",
    "TrueImplies": "true implies {s}",
    "Not": "not {s}",
    "IsNull": "{s} is null",
    "IsNotNull": "{s} is not null",
    "Coalesce": "Coalesce({s}, true)",
    "EqTrue": "{s} = true",
    "EqFalse": "{s} = false",
    "IsTrue": "{s} is true",
    "IsFalse": "{s} is false",
}
# Population output interprets NULL as FALSE. The IsNull and Coalesce
# consumers verify that the nullable value survives inside the CQL expression.
_EXPECTED = {
    "Value": (False, True, False),
    "If": ("no", "yes", "no"),
    "Where": (False, True, False),
    "AndTrue": (False, True, False),
    "OrNull": (False, True, False),
    "XorTrue": (False, False, True),
    "ImpliesFalse": (False, False, True),
    "TrueImplies": (False, True, False),
    "Not": (False, False, True),
    "IsNull": (True, False, False),
    "IsNotNull": (False, True, True),
    "Coalesce": (True, True, False),
    "EqTrue": (False, True, False),
    "EqFalse": (False, False, True),
    "IsTrue": (False, True, False),
    "IsFalse": (False, False, True),
    "IsNullFn": (True, False, False),
    "IsNotNullFn": (False, True, True),
    "IsTrueFn": (False, True, False),
    "IsFalseFn": (False, False, True),
    "EqNull": (False, False, False),
    "NotEqNull": (False, False, False),
}
_CONSUMERS.update({
    "IsNullFn": "IsNull({s})",
    "IsNotNullFn": "IsNotNull({s})",
    "IsTrueFn": "IsTrue({s})",
    "IsFalseFn": "IsFalse({s})",
    "EqNull": "{s} = null",
    "NotEqNull": "{s} != null",
})

_SELECTORS = {
    "Singleton": "singleton from ([Observation] O return O.effective overlaps day of Target)",
    "First": "First([Observation] O return O.effective overlaps day of Target)",
    "Last": "Last([Observation] O return O.effective overlaps day of Target)",
    "Indexer": "([Observation] O return O.effective overlaps day of Target)[0]",
    "MethodFirst": "([Observation] O return O.effective overlaps day of Target).first()",
}


@pytest.mark.parametrize("selector", list(_SELECTORS), ids=list(_SELECTORS))
def test_every_single_element_boolean_selector_keeps_null_and_reads_by_value(selector: str) -> None:
    defines = [f"define S: {_SELECTORS[selector]}"]
    defines += [f"define C_{k}: {tpl.format(s='S')}" for k, tpl in _CONSUMERS.items()]
    defines.append("define Alias: S")
    defines += [f"define A_{k}: {_CONSUMERS[k].format(s='Alias')}" for k in ("Value", "If", "IsNull", "AndTrue", "Not")]
    names = [f"C_{k}" for k in _CONSUMERS] + [f"A_{k}" for k in ("Value", "If", "IsNull", "AndTrue", "Not")]
    translator, _sql, table = _run("\n".join(defines) + "\n", names)

    for k, expected in _EXPECTED.items():
        got = tuple(_cell(k, table[p][f"C_{k}"]) for p in ("p1", "p2", "p3"))
        assert got == expected, (selector, k, got)
    for k in ("Value", "If", "IsNull", "AndTrue", "Not"):
        got = tuple(_cell(k, table[p][f"A_{k}"]) for p in ("p1", "p2", "p3"))
        assert got == _EXPECTED[k], (selector, "alias", k, got)

    for name in ("S", "Alias"):
        m = translator._context.definition_meta[name]
        assert (m.shape, m.cql_type, m.has_resource, m.value_column) == (
            RowShape.PATIENT_SCALAR, "Boolean", False, "value"
        ), (selector, name, m)
        assert m.projects_value is True and m.is_row_presence_boolean is False, (selector, name, m)


def test_a_literal_boolean_selector_keeps_null() -> None:
    """The same over literal lists: no retrieve, no FHIR navigation — only the encoding."""
    defines = [
        "define N: First({null as Boolean})",
        "define T: First({true, false})",
        "define F: Last({true, false})",
        "define E: First({} as List<Boolean>)",
        "define NIsNull: N is null",
        "define NCoalesce: Coalesce(N, true)",
        "define TNot: not T",
        "define FNot: not F",
        "define EIsNull: E is null",
        "define AliasN: N",
        "define AliasNIsNull: AliasN is null",
    ]
    names = ["N", "T", "F", "E", "NIsNull", "NCoalesce", "TNot", "FNot", "EIsNull", "AliasN", "AliasNIsNull"]
    _, _sql, table = _run("\n".join(defines) + "\n", names)
    for pid in ("p1", "p2", "p3"):
        got = {k: _truth(table[pid][k]) for k in names}
        assert got == {
            "N": False, "T": True, "F": False, "E": None,
            "NIsNull": True, "NCoalesce": True, "TNot": False, "FNot": True, "EIsNull": True,
            "AliasN": False, "AliasNIsNull": True,
        }, (pid, got)


def test_a_single_valued_navigation_leaf_reads_by_value() -> None:
    """`define A: Patient.active` (WP-49) and a navigation off a single-element selector
    are values too: absent is null, not false."""
    defines = [
        "define A: Patient.active",
        "define Leaf: First([Patient]).active",
        "define AliasA: A",
    ]
    names = []
    for tag, src in (("A", "A"), ("L", "Leaf"), ("Alias", "AliasA")):
        for k, tpl in _CONSUMERS.items():
            if k == "Where":
                # Patient has no Observation rows for every patient here; keep the
                # predicate but source it from the patient itself.
                continue
            defines.append(f"define {tag}_{k}: {tpl.format(s=src)}")
            names.append(f"{tag}_{k}")
    _, _sql, table = _run("\n".join(defines) + "\n", names)

    # `active` is true / false / ABSENT for p1 / p2 / p3 (the reverse of the
    # observation fixture), so the expected column is computed from that value:
    # value-context reads keep the null, predicate defines report FALSE for it.
    active = {"p1": True, "p2": False, "p3": None}
    pids = ("p1", "p2", "p3")
    leaf_expected = {
        "Value": tuple(active[p] is True for p in pids),
        "If": tuple("yes" if active[p] else "no" for p in pids),
        "AndTrue": tuple(bool(active[p]) for p in pids),
        "OrNull": tuple(active[p] is True for p in pids),
        "XorTrue": tuple(active[p] is False for p in pids),
        "ImpliesFalse": tuple(active[p] is False for p in pids),
        "TrueImplies": tuple(active[p] is True for p in pids),
        "Not": tuple(active[p] is False for p in pids),
        "IsNull": tuple(active[p] is None for p in pids),
        "IsNotNull": tuple(active[p] is not None for p in pids),
        "Coalesce": tuple(active[p] is not False for p in pids),
        "EqTrue": tuple(active[p] is True for p in pids),
        "EqFalse": tuple(active[p] is False for p in pids),
        "IsTrue": tuple(active[p] is True for p in pids),
        "IsFalse": tuple(active[p] is False for p in pids),
    }
    for tag in ("A", "L", "Alias"):
        for k, expected in leaf_expected.items():
            got = tuple(_cell(k, table[p][f"{tag}_{k}"]) for p in pids)
            assert got == expected, (tag, k, got)


def test_an_ordinary_predicate_preserves_null_until_population_membership() -> None:
    """A predicate keeps NULL for consumers and reports FALSE for membership."""
    translator = CQLToSQLTranslator()
    sql = translator.translate_library_to_population_sql(
        parse_cql(
            "library FHIR4104Pred version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
            "define HasObs: exists ([Observation])\n"
            "define NullLogic: null and true\n"
            "define NotHasObs: not HasObs\n"
            "define Alias: HasObs\n"
            "define NullIsNull: NullLogic is null\n"
            "define Coalesced: Coalesce(NullLogic, true)\n"
            "define Negated: not NullLogic\n"
            "define NegatedIsNull: Negated is null\n"
        ),
        output_columns={name: name for name in ("HasObs", "NullLogic", "NotHasObs", "Alias", "NullIsNull", "Coalesced", "Negated", "NegatedIsNull")},
    )
    meta = translator._context.definition_meta
    for name in ("HasObs", "NullLogic", "NotHasObs", "Alias"):
        assert meta[name].is_scalar_boolean and not meta[name].is_row_presence_boolean, name
        assert meta[name].projects_value is False, name

    con = _cpp_connection()
    try:
        _seed(con)
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = {r[0]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()}
    finally:
        con.close()
    assert [rows[p]["HasObs"] for p in ("p1", "p2", "p3")] == [True, True, True]
    assert [rows[p]["NotHasObs"] for p in ("p1", "p2", "p3")] == [False, False, False]
    assert [rows[p]["Alias"] for p in ("p1", "p2", "p3")] == [True, True, True]
    assert [rows[p]["NullLogic"] for p in ("p1", "p2", "p3")] == [False, False, False]
    for row in rows.values():
        assert row["NullIsNull"] is True
        assert row["Coalesced"] is True
        assert row["Negated"] is False
        assert row["NegatedIsNull"] is True


_HELPER = """library FHIR4104Helper version '1.0.0'
using FHIR version '4.0.1'
context Patient

define S: singleton from ([Observation] O return O.effective overlaps day of Interval[@2014-06-01, @2014-06-02])
define PatAct: Patient.active
define FirstAct: First([Patient]).active
"""


def test_an_included_library_value_boolean_reads_by_value() -> None:
    """`H.S`, `H."S"`, `H.PatAct`, `H.FirstAct` and aliases of them parse as a
    Property over the library alias, not as a QualifiedIdentifier — every route
    must agree."""
    cql = (
        "\n".join(f"define C_{k}: {tpl.format(s='H.S')}" for k, tpl in _CONSUMERS.items())
        + "\ndefine Alias: H.S\n"
        + "\n".join(f"define A_{k}: {_CONSUMERS[k].format(s='Alias')}" for k in ("Value", "If", "IsNull", "AndTrue", "Not"))
        + "\ndefine PA: H.PatAct\ndefine PAIf: if PA then 'yes' else 'no'\ndefine PAIsNull: PA is null\n"
        + "define FA: H.FirstAct\ndefine FAIsNull: FA is null\n"
    )
    names = (
        [f"C_{k}" for k in _CONSUMERS]
        + [f"A_{k}" for k in ("Value", "If", "IsNull", "AndTrue", "Not")]
        + ["PA", "PAIf", "PAIsNull", "FA", "FAIsNull"]
    )
    translator, _sql, table = _run(
        cql,
        names,
        library=_HELPER,
        includes="include FHIR4104Helper version '1.0.0' called H",
    )
    for k, expected in _EXPECTED.items():
        got = tuple(_cell(k, table[p][f"C_{k}"]) for p in ("p1", "p2", "p3"))
        assert got == expected, ("H.S", k, got)
    for k in ("Value", "If", "IsNull", "AndTrue", "Not"):
        got = tuple(_cell(k, table[p][f"A_{k}"]) for p in ("p1", "p2", "p3"))
        assert got == _EXPECTED[k], ("alias of H.S", k, got)
    assert tuple(_truth(table[p]["PA"]) for p in ("p1", "p2", "p3")) == (True, False, False)
    assert tuple(table[p]["PAIf"] for p in ("p1", "p2", "p3")) == ("yes", "no", "no")
    assert tuple(_truth(table[p]["PAIsNull"]) for p in ("p1", "p2", "p3")) == (False, False, True)
    assert tuple(_truth(table[p]["FA"]) for p in ("p1", "p2", "p3")) == (True, False, False)
    assert tuple(_truth(table[p]["FAIsNull"]) for p in ("p1", "p2", "p3")) == (False, False, True)
    for name in ("H.S", "H.PatAct", "H.FirstAct", "Alias", "PA", "FA"):
        m = translator._context.get_definition_meta(name)
        assert m is not None and m.projects_value is True and m.is_row_presence_boolean is False, (name, m)


def test_a_forward_reference_reads_a_value_boolean_by_value() -> None:
    """Definitions translate in source order; a consumer written BEFORE the define
    it reads has no metadata yet and must still see the value, not row presence."""
    body = _SELECTORS["Singleton"]
    pre = [f"define F_{k}: {tpl.format(s='S')}" for k, tpl in _CONSUMERS.items() if k != "Where"]
    pre.append("define F_Alias: S")
    pre += [f"define FA_{k}: {_CONSUMERS[k].format(s='F_Alias')}" for k in ("Value", "IsNull", "If", "AndTrue", "Not")]
    defines = pre + [f"define S: {body}"]
    names = [f"F_{k}" for k in _CONSUMERS if k != "Where"] + [f"FA_{k}" for k in ("Value", "IsNull", "If", "AndTrue", "Not")]
    _, _sql, table = _run("\n".join(defines) + "\n", names)
    for k, expected in _EXPECTED.items():
        if k == "Where":
            continue
        got = tuple(_cell(k, table[p][f"F_{k}"]) for p in ("p1", "p2", "p3"))
        assert got == expected, ("forward", k, got)
    for k in ("Value", "IsNull", "If", "AndTrue", "Not"):
        got = tuple(_cell(k, table[p][f"FA_{k}"]) for p in ("p1", "p2", "p3"))
        assert got == _EXPECTED[k], ("forward alias", k, got)


def test_an_unknown_shape_boolean_define_reads_by_value() -> None:
    """`S as Boolean` and a function returning a selector have UNKNOWN row shape but
    a value column; every consumer, including the null test, reads the value."""
    cql = (
        f"define S: {_SELECTORS['First']}\n"
        "define AsBool: S as Boolean\n"
        "define function FOverlaps():\n"
        "  singleton from ([Observation] O return O.effective overlaps day of Target)\n"
        "define FnVal: FOverlaps()\n"
        + "\n".join(f"define U_{k}: {tpl.format(s='AsBool')}" for k, tpl in _CONSUMERS.items())
        + "\n"
        + "\n".join(f"define G_{k}: {tpl.format(s='FnVal')}" for k, tpl in _CONSUMERS.items() if k != "Where")
        + "\n"
    )
    names = [f"U_{k}" for k in _CONSUMERS] + [f"G_{k}" for k in _CONSUMERS if k != "Where"]
    _, _sql, table = _run(cql, names)
    for tag, keys in (("U", list(_CONSUMERS)), ("G", [k for k in _CONSUMERS if k != "Where"])):
        for k in keys:
            got = tuple(_cell(k, table[p][f"{tag}_{k}"]) for p in ("p1", "p2", "p3"))
            assert got == _EXPECTED[k], (tag, k, got)


def test_boolean_and_text_booleans_interoperate() -> None:
    """A FHIR boolean leaf is a SQL BOOLEAN like every other Boolean define, so it
    mixes with them in Coalesce / CASE / union / `in` without a binder error."""
    cql = (
        "\ndefine S: " + _SELECTORS["Singleton"]
        + "\ndefine A: Patient.active\ndefine Leaf: First([Patient]).active"
        "\ndefine CoalAS: Coalesce(A, S)\ndefine CoalLS: Coalesce(Leaf, S)"
        "\ndefine CaseLS: case when S is null then Leaf else false end"
        "\ndefine UnionSL: {S} union {Leaf}"
        "\ndefine AInTrue: A in { true }\ndefine LeafInTrue: Leaf in { true }"
        "\ndefine SInTrue: S in { true }"
    )
    names = ["A", "Leaf", "CoalAS", "CoalLS", "CaseLS", "UnionSL", "AInTrue", "LeafInTrue", "SInTrue"]
    _, _sql, table = _run(cql, names)
    pids = ("p1", "p2", "p3")
    # p1: A=True, S=None -> True; p2: A=False, S=True -> False; p3: A=None, S=False -> False
    assert tuple(_truth(table[p]["CoalAS"]) for p in pids) == (True, False, False)
    assert tuple(_truth(table[p]["CoalLS"]) for p in pids) == (True, False, False)
    assert tuple(_truth(table[p]["CaseLS"]) for p in pids) == (True, False, False)
    assert [tuple(v for v in table[p]["UnionSL"] if v is not None) for p in pids] == [
        (True,),
        (True, False),
        (False,),
    ]
    assert tuple(_truth(table[p]["AInTrue"]) for p in pids) == (True, False, False)
    assert tuple(_truth(table[p]["LeafInTrue"]) for p in pids) == (True, False, False)
    assert tuple(_truth(table[p]["SInTrue"]) for p in pids) == (False, True, False)


def test_boolean_tests_do_not_coerce_non_boolean_defines() -> None:
    """`is true` / `is false` / `IsTrue` / `IsFalse` on a non-Boolean scalar define
    answer FALSE (CQL-08) — no cast, no crash, no SQL truthiness."""
    cql = (
        "\ndefine Str: First({'hello'})\ndefine Num: First({0})\ndefine Dt: First({@2014-06-01})"
        "\ndefine One: Count([Observation])\ndefine TxtTrue: First({'true'})"
        "\ndefine StrIsTrue: Str is true\ndefine StrIsTrueFn: IsTrue(Str)"
        "\ndefine NumIsFalse: Num is false\ndefine NumIsFalseFn: IsFalse(Num)"
        "\ndefine DtIsTrue: Dt is true\ndefine OneIsTrue: One is true"
        "\ndefine TxtTrueIsTrue: TxtTrue is true\ndefine TxtTrueIsFalse: TxtTrue is false"
    )
    names = ["Str", "Num", "Dt", "One", "StrIsTrue", "StrIsTrueFn", "NumIsFalse", "NumIsFalseFn",
             "DtIsTrue", "OneIsTrue", "TxtTrueIsTrue", "TxtTrueIsFalse"]
    _, _sql, table = _run(cql, names)
    for p in ("p1", "p2", "p3"):
        assert all(table[p][k] is False for k in names[4:]), (p, {k: table[p][k] for k in names[4:]})
        assert table[p]["Str"] == "hello" and table[p]["Num"] == 0 and table[p]["One"] == 1


@pytest.mark.parametrize("audit_expressions", [True, False])
def test_audit_mode_keeps_a_value_boolean_a_plain_boolean(audit_expressions: bool) -> None:
    """In both audit modes a value-bearing Boolean define's column is a plain
    TRUE/FALSE/NULL (a comparison inside it is not left as an audit STRUCT)."""
    cql = (
        "\ndefine SingCmp: First([Observation] O return O.status = 'final')"
        "\ndefine SingAnd: First([Observation] O return (O.effective overlaps day of Target) and true)"
        "\ndefine S: " + _SELECTORS["Singleton"]
        + "\ndefine IfCmp: if SingCmp then 'yes' else 'no'\ndefine NotCmp: not SingCmp"
        "\ndefine CmpIsNull: SingCmp is null\ndefine CmpAndTrue: SingCmp and true"
        "\ndefine IfS: if S then 'yes' else 'no'"
    )
    names = ["SingCmp", "SingAnd", "S", "IfCmp", "NotCmp", "CmpIsNull", "CmpAndTrue", "IfS"]
    _, sql, table = _run(cql, names, translator_kwargs={"audit_mode": True, "audit_expressions": audit_expressions})

    def result(value: object) -> object:
        # predicate columns are audit STRUCTs: {"result": bool, "evidence": [...]}
        if isinstance(value, (dict, tuple)):
            return value["result"] if isinstance(value, dict) else value[0]
        return value

    assert '"SingCmp" AS' in sql and "audit_comparison" not in sql.split('"SingCmp" AS')[1].split("),\n")[0]
    # All observations in fixture omit `status` -> SingCmp is NULL for every patient.
    # SingAnd is (NULL and true)=NULL for p1, (True and true)=True for p2, (False and true)=False for p3.
    pids = ("p1", "p2", "p3")
    assert tuple(_truth(table[p]["SingCmp"]) for p in pids) == (False, False, False)
    assert tuple(_truth(table[p]["SingAnd"]) for p in pids) == (False, True, False)
    assert tuple(_truth(table[p]["S"]) for p in pids) == (False, True, False)
    for p in pids:
        assert result(table[p]["IfCmp"]) == "no"
        # Both audit modes interpret NULL at the population membership boundary.
        expected_null_logic = False
        assert result(table[p]["NotCmp"]) is expected_null_logic, (audit_expressions, p, table[p]["NotCmp"])
        assert result(table[p]["CmpIsNull"]) is True
        assert result(table[p]["CmpAndTrue"]) is expected_null_logic, (audit_expressions, p, table[p]["CmpAndTrue"])
    assert [result(table[p]["IfS"]) for p in pids] == ["no", "yes", "no"]


def test_choice_non_boolean_runtime_value_does_not_crash_logical_op() -> None:
    """A Choice<Boolean, DateTime> single-element define holding a DateTime value
    (e.g. `deceasedDateTime: '2020-01-01'`) must degrade to NULL/FALSE under
    logical operators rather than crashing with ConversionException."""
    cql = (
        "define Dec: First([Patient] P return P.deceased)\n"
        "define DecAndTrue: Dec and true\n"
    )
    tr = CQLToSQLTranslator()
    sql = tr.translate_library_to_population_sql(
        parse_cql(_PREAMBLE + cql),
        output_columns={"DecAndTrue": "DecAndTrue"},
    )
    con = _cpp_connection()
    try:
        con.execute(
            "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
        )
        patients = [
            ("p1", {"resourceType": "Patient", "id": "p1", "deceasedBoolean": True}),
            ("p2", {"resourceType": "Patient", "id": "p2", "deceasedBoolean": False}),
            ("p3", {"resourceType": "Patient", "id": "p3", "deceasedDateTime": "2020-01-01"}),
        ]
        for pid, payload in patients:
            con.execute(
                "INSERT INTO resources VALUES (?, 'Patient', ?::JSON, ?)",
                [pid, json.dumps(payload), pid],
            )
        rows = dict(con.execute(sql).fetchall())
        assert rows == {"p1": True, "p2": False, "p3": False}, rows
    finally:
        con.close()


def test_review_round3_audit_forward_and_index_gaps() -> None:
    """Final-review findings: an included-library value Boolean in full audit mode,
    comparisons inside a list literal, a forward-referenced non-Boolean scalar in a
    Boolean test, and indexing a define that holds one Boolean value."""
    helper = (
        "library FHIR4104H3 version '1.0'\nusing FHIR version '4.0.1'\ncontext Patient\n"
        "define SingCmp: First([Observation] O return O.status = 'final')\n"
    )
    cql = (
        "define HCIf: if H.SingCmp then 'yes' else 'no'\ndefine HCIsNull: H.SingCmp is null\n"
        "define LitCmp: First({ 1 = 1, 2 = 3 })\n"
        "define LitIf: if LitCmp then 'yes' else 'no'\ndefine LitNot: not LitCmp\n"
        "define FwdStrIsTrue: FwdStr is true\ndefine FwdStrIsTrueFn: IsTrue(FwdStr)\n"
        "define FwdStr: First({'hello'})\n"
        "define S: " + _SELECTORS["Singleton"]
        + "\ndefine S0: S[0]\ndefine S1: S[1]\n"
    )
    names = ["HCIf", "HCIsNull", "LitCmp", "LitIf", "LitNot", "FwdStrIsTrue", "FwdStrIsTrueFn", "S0", "S1"]

    def result(value: object) -> object:
        if isinstance(value, dict):
            return value["result"]
        return value

    # every patient has one Observation with no `status` -> SingCmp is NULL for all;
    # `First({true, false})` is TRUE for all.
    for audit_expressions in (True, False):
        _, _sql, table = _run(
            cql, names, library=helper,
            includes="include FHIR4104H3 version '1.0' called H",
            translator_kwargs={"audit_mode": True, "audit_expressions": audit_expressions},
        )
        pids = ("p1", "p2", "p3")
        assert [table[p]["HCIf"] for p in pids] == ["no", "no", "no"], audit_expressions
        assert [result(table[p]["HCIsNull"]) for p in pids] == [True, True, True], audit_expressions
        assert [_truth(table[p]["LitCmp"]) for p in pids] == [True, True, True], audit_expressions
        assert [result(table[p]["LitIf"]) for p in pids] == ["yes", "yes", "yes"], audit_expressions
        assert [result(table[p]["LitNot"]) for p in pids] == [False, False, False], audit_expressions
        assert [table[p]["S0"] for p in pids] == [None, True, False], audit_expressions
        assert [table[p]["S1"] for p in pids] == [None, None, None], audit_expressions

    _, _sql, table = _run(cql, names, library=helper, includes="include FHIR4104H3 version '1.0' called H")
    for k in ("FwdStrIsTrue", "FwdStrIsTrueFn"):
        assert [table[p][k] for p in ("p1", "p2", "p3")] == [False, False, False], k
    assert [table[p]["S0"] for p in ("p1", "p2", "p3")] == [None, True, False]
    assert [table[p]["S1"] for p in ("p1", "p2", "p3")] == [None, None, None]

@pytest.mark.parametrize("audit_mode,audit_expressions", [(False, False), (True, False), (True, True)])
def test_predicate_value_consumers_preserve_three_valued_logic(audit_mode, audit_expressions):
    cql = """
define Forward: P is null
define P: Patient.active = true
define Alias: P
define Negated: not Alias
define NegatedIsNull: Negated is null
define Coalesced: Coalesce(Alias, true)
define AliasNull: Alias is null
define Filtered: exists ([Observation] O where P)
"""
    names = ["P", "Alias", "Forward", "Negated", "NegatedIsNull", "Coalesced", "AliasNull", "Filtered"]
    _, _, table = _run(
        cql, names,
        translator_kwargs={"audit_mode": audit_mode, "audit_expressions": audit_expressions},
    )
    expected = {
        "p1": (True, True, False, False, False, True, False, True),
        "p2": (False, False, False, True, False, False, False, False),
        "p3": (False, False, True, False, True, True, True, False),
    }
    for patient, values in expected.items():
        actual = tuple(
            table[patient][name]["result"]
            if isinstance(table[patient][name], dict)
            else table[patient][name]
            for name in names
        )
        assert actual == values, (patient, actual)


@pytest.mark.parametrize("audit_mode,audit_expressions", [(False, False), (True, False), (True, True)])
def test_included_predicate_alias_preserves_false_and_unknown(audit_mode, audit_expressions):
    """A local alias of an included predicate has identical membership in all modes."""
    cql = """
define IncludedPred: H.P
define Alias: IncludedPred
define NullTest: Alias is null
define NotAlias: not Alias
define PredIsTrue: IsTrue(Alias)
define PredIsFalse: IsFalse(Alias)
"""
    helper = """library FHIR4104Helper version '1.0.0'
using FHIR version '4.0.1'
context Patient
define P: Patient.active = true
"""
    names = ["IncludedPred", "Alias", "NullTest", "NotAlias", "PredIsTrue", "PredIsFalse"]
    translator, _, table = _run(
        cql, names, library=helper,
        includes="include FHIR4104Helper version '1.0.0' called H",
        translator_kwargs={"audit_mode": audit_mode, "audit_expressions": audit_expressions},
    )
    assert all(translator.get_definition_meta(name).is_scalar_boolean for name in names)
    expected = {
        "p1": (True, True, False, False, True, False),
        "p2": (False, False, False, True, False, True),
        "p3": (False, False, True, False, False, False),
    }
    for patient, values in expected.items():
        actual = tuple(
            table[patient][name]["result"]
            if isinstance(table[patient][name], dict)
            else table[patient][name]
            for name in names
        )
        assert actual == values, (patient, actual)


@pytest.mark.parametrize("audit_mode,audit_expressions", [(False, False), (True, False), (True, True)])
def test_qualified_boolean_cast_and_coalesce_preserve_null(audit_mode, audit_expressions):
    cql = """
define ForwardNull: UnknownPred is null
define UnknownPred: null as System.Boolean
define Fallback: Coalesce(UnknownPred, true)
define UnknownCoalesce: Coalesce(UnknownPred, null)
define IsUnknown: UnknownCoalesce is null
define UnknownListCoalesce: Coalesce({null as Boolean, null as Boolean})
define ConditionalPred: if false then true else null
define ConditionalUnknown: ConditionalPred is null
define CasePred: case when false then true else null end
define CaseUnknown: CasePred is null
define IsListUnknown: UnknownListCoalesce is null
"""
    names = ["ForwardNull", "UnknownPred", "Fallback", "UnknownCoalesce", "IsUnknown",
             "UnknownListCoalesce", "IsListUnknown", "ConditionalPred", "ConditionalUnknown",
             "CasePred", "CaseUnknown"]
    translator, sql, table = _run(
        cql, names,
        translator_kwargs={"audit_mode": audit_mode, "audit_expressions": audit_expressions},
    )
    assert all(translator.get_definition_meta(name).is_scalar_boolean for name in names)
    # NULL and COALESCE(NULL, NULL) default to INTEGER unless the Boolean CTE
    # explicitly declares the projection's type. Inspect the actual CTE column.
    ctes, _, _ = sql.rpartition("\nSELECT _pt.patient_id,")
    assert ctes
    con = _cpp_connection()
    try:
        _seed(con)
        for name in ("UnknownPred", "UnknownCoalesce", "UnknownListCoalesce", "ConditionalPred", "CasePred"):
            physical_type = con.execute(
                ctes + f'\nSELECT typeof(value) FROM "{name}" LIMIT 1'
            ).fetchone()[0]
            assert physical_type == "BOOLEAN", (name, physical_type)
    finally:
        con.close()
    for row in table.values():
        actual = tuple(row[name]["result"] if isinstance(row[name], dict) else row[name] for name in names)
        assert actual == (True, False, True, False, True, False, True, False, True, False, True)


def test_declared_functions_with_boolean_builtin_names_keep_their_result_types():
    cql = """
define function "CanConvertQuantity"(X Integer): X + 1
define function "CanConvertQuantity"(X String): X
define function "IsNull"(X Integer, Y Integer): X + Y
define function "IsTrue"(X Integer, Y Integer): X * Y
define function "ConvertsToRatio"(X Integer, Y Integer): X - Y
define function "ConvertsToString"(X Integer): X + 1
define function "ConvertsToString"(X List<Integer>): 4
define function "AllTrue"(X Observation): 7
define function FirstObservation(): First([Observation])
define NumericResult: "CanConvertQuantity"(5)
define TextResult: "CanConvertQuantity"('abc')
define SumResult: "IsNull"(5, 6)
define ProductResult: "IsTrue"(5, 6)
define DifferenceResult: "ConvertsToRatio"(5, 6)
define StringConversionResult: "ConvertsToString"(5)
define UnsupportedConversionResult: "ConvertsToString"({5})
define AggregateResult: "AllTrue"(First([Observation]))
define ExpandedAggregateResult: "AllTrue"(FirstObservation())
define BuiltinAggregate: AllTrue({true, false})
define BuiltinResult: ConvertsToInteger('5')
"""
    expected = {
        "NumericResult": (6, "Integer"),
        "TextResult": ("abc", "String"),
        "SumResult": (11, "Integer"),
        "ProductResult": (30, "Integer"),
        "DifferenceResult": (-1, "Integer"),
        "StringConversionResult": (6, "Integer"),
        "UnsupportedConversionResult": (False, "Boolean"),
        "AggregateResult": (7, "Integer"),
        "ExpandedAggregateResult": (7, "Integer"),
        "BuiltinAggregate": (False, "Boolean"),
        "BuiltinResult": (True, "Boolean"),
    }
    translator, _, rows = _run(cql, list(expected))
    from fhir4ds.cql.translator.type_map import TypeMapBuilder
    TypeMapBuilder(translator.context).attach()
    for name, (value, type_name) in expected.items():
        for row in rows.values():
            assert row[name] == value
            assert type(row[name]) is type(value)
        meta = translator.context.definition_meta[name]
        assert meta.cql_type == type_name
        assert meta.cql_type_ref.bare_name == type_name
