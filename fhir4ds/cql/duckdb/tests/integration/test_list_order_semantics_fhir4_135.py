"""FHIR4-135 — the list-order seam between CQL and FHIRPath, pinned.

The two languages genuinely DISAGREE about the order of list elements, and both
of our engines are right in their own language:

* CQL 1.5.3 §9.3 Equal  — "if and only if the lists contain elements of the same
  type, have the same number of elements, and for each element in the lists,
  **in order**, the elements are equal ..."
* CQL 1.5.3 §9.6 Equivalent — same sentence with "equivalent" substituted, i.e.
  list equivalence is ORDER-SENSITIVE too.
* FHIRPath `=` compares collections in order, but FHIRPath `~` (Equivalent) is
  ORDER-INDEPENDENT for collections.

So `{'a','b'} ~ {'b','a'}` is FALSE in CQL and `('a'|'b') ~ ('b'|'a')` is TRUE
in FHIRPath. Neither is a bug, and neither may be "unified" into the other.

WHY THIS FILE EXISTS: the semantics are implemented twice, deliberately — CQL in
`fhir4ds/cql/duckdb/macros/list.py` (`CQLListEqualEq`, `CQLListEquivalentEq`,
positional by `generate_subscripts(...) ... USING (_cql_*_pos)`) and FHIRPath in
its own engine (`fhir4ds/fhirpath/engine/invocations/equality.py` and the C++
`valuesEquivalentState`). The cheap future "cleanup" is to route one at the
other; these tests fail loudly if that happens, in either direction. FHIRPath is
also expected to align with CQL in a future spec revision — when that lands, the
FHIRPath half of `test_fhirpath_collection_equivalence_is_order_independent`
is the ONLY thing that changes, and CQL must not move with it.
"""

from __future__ import annotations

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.translator import translate_cql

_HEADER = "library OrderSeam version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n"


@pytest.fixture(scope="module")
def con():
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    fhir4ds.register(connection)
    try:
        yield connection
    finally:
        connection.close()


def _define_sql(expression: str) -> str:
    return translate_cql(_HEADER + f'define "R": {expression}')["R"].to_sql()


def _value(con, expression: str):
    return con.execute(f"SELECT {_define_sql(expression)}").fetchone()[0]


# ---------------------------------------------------------------------------
# CQL: order-SENSITIVE, and lowered through the CQL macros (never FHIRPath)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        # §9.3 / §9.6: "for each element in the lists, in order".
        ("{'a','b'} = {'a','b'}", True),
        ("{'a','b'} = {'b','a'}", False),
        ("{'a','b'} ~ {'a','b'}", True),
        ("{'a','b'} ~ {'b','a'}", False),
        ("{1, 2} ~ {2, 1}", False),
        ("{'a','b'} !~ {'b','a'}", True),
    ],
)
def test_cql_list_equality_and_equivalence_are_order_sensitive(con, expression, expected):
    """CQL's `~` is NOT FHIRPath's `~`: reversing a list makes them inequivalent."""
    assert _value(con, expression) is expected


_NAVIGATION_PATTERN = __import__("re").compile(r"fhirpath(?:_bool|_text|_number)?\([^,]+,\s*'([^']*)'")


def _assert_comparison_is_cql(sql: str) -> None:
    """The SEAM invariant: the comparison itself is a CQL construct.

    ``fhirpath(...)`` IS allowed — that is how a dynamic multi-valued FHIR
    navigation produces the list to compare. What must never happen is the
    COMPARISON being delegated to a FHIRPath evaluator (``fhirpath_bool(
    resource, 'a ~ b')`` or a predicate string containing ``~``/``=``), because
    that would import FHIRPath's order-INDEPENDENT `~` into CQL.
    """
    assert "fhirpath_bool(" not in sql, f"CQL comparison delegated to a FHIRPath predicate: {sql}"
    for echoed in _NAVIGATION_PATTERN.findall(sql):
        assert "~" not in echoed and "=" not in echoed, (
            "a FHIRPath expression carried the comparison instead of a navigation: "
            f"{echoed!r} in {sql}"
        )


def test_cql_list_comparison_never_reaches_a_fhirpath_predicate(con):
    """Every spelling of a list `~` stays a CQL comparison.

    Three lowerings are legitimate and all are positional: a static list literal
    FOLDS to element-wise CQL equivalence (`trim(regexp_replace(lower(...)))` per
    index), a define alias uses ``CQLListEquivalentEq``, and a dynamic FHIR
    navigation passes ``from_json(fhirpath(...))`` INTO that same macro.
    """
    static_sql = _define_sql("{'a','b'} ~ {'b','a'}")
    assert "fhirpath" not in static_sql.lower(), static_sql
    # The fold is CQL's string equivalence, applied per index (order preserved).
    assert static_sql.count("regexp_replace") >= 2, static_sql
    assert "CQLList" not in static_sql, "a literal folds; it does not need the macro"

    alias_sql = translate_cql(
        _HEADER + 'define "A": {\'a\',\'b\'}\ndefine "R": "A" ~ {\'b\',\'a\'}'
    )["R"].to_sql()
    assert "CQLListEquivalentEq" in alias_sql, alias_sql
    _assert_comparison_is_cql(alias_sql)

    dynamic_sql = _define_sql("Patient.name.given ~ {'Alice', 'Bob'}")
    assert "CQLListEquivalentEq" in dynamic_sql, dynamic_sql
    _assert_comparison_is_cql(dynamic_sql)
    dynamic_eq_sql = _define_sql("Patient.name.given = {'Alice', 'Bob'}")
    assert "CQLListEqualEq" in dynamic_eq_sql, dynamic_eq_sql
    _assert_comparison_is_cql(dynamic_eq_sql)


# ---------------------------------------------------------------------------
# FHIRPath: `=` ordered, `~` ORDER-INDEPENDENT (do not "fix" this to match CQL)
# ---------------------------------------------------------------------------

def _fhirpath(con, expression: str):
    return con.execute("SELECT fhirpath(?, ?)", ["{}", expression]).fetchone()[0]


def test_fhirpath_collection_equivalence_is_order_independent(con):
    """FHIRPath `~` ignores order; `=` does not.

    When the FHIRPath spec aligns with CQL, the `~` assertions below flip to
    `false` and this docstring/name is what a reader follows. CQL's answers in
    this module must not change with them.
    """
    assert _fhirpath(con, "('a'.combine('b')) = ('b'.combine('a'))") == ["false"]
    assert _fhirpath(con, "('a'.combine('b')) ~ ('b'.combine('a'))") == ["true"]
    assert _fhirpath(con, "(1.combine(2)) ~ (2.combine(1))") == ["true"]


def test_the_two_surfaces_answer_the_same_question_differently(con):
    """One test that spells the whole discrepancy out, for the record."""
    cql_equivalent = _value(con, "{'a','b'} ~ {'b','a'}")
    fhirpath_equivalent = _fhirpath(con, "('a'.combine('b')) ~ ('b'.combine('a'))")
    assert cql_equivalent is False
    assert fhirpath_equivalent == ["true"]
