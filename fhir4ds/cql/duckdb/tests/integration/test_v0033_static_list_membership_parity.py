"""QA-D07-001 — `x in { <static primitive literals> }` is a constant `IN` list.

The `CQLListContainsEq` macro cannot know that its list argument is a constant:
it UNNESTs per row and runs `CQLListElementEqual` on every element, so a retrieve
filtered by `O.status in {1000 literals}` cost ~1000 s on 2,000 rows. The
translator now lowers a plain literal list of String / Integer / Decimal /
Boolean to

    CASE WHEN x IS NULL THEN <the list has a null literal>
         WHEN typeof(x) is not the literals' class THEN FALSE
         ELSE x IN (<the non-null literals>) END

which is CQL 1.5 §9.2 Contains (the operator `x in L` invokes as
`L contains x`): "using equality semantics, with the exception that null
elements are considered equal. If the first argument is null, the result is
false. If the second argument is null, the result is true if the list contains
any null elements." A null element is never equal to a NON-null value (§5.2
Equal), so
it is dropped from the IN list: SQL `IN` is three-valued (`'b' IN ('a', NULL)`
is NULL) and CQL `in` answers FALSE there. Everything else (Quantity, Code,
Interval, temporal elements, `~in`, a named or dynamic list, the age family)
keeps the macro / the uncertainty chain.
"""

from __future__ import annotations

import re

import pytest

from fhir4ds.cql.parser.ast_nodes import ListExpression, Literal
from fhir4ds.cql.translator import translate_cql
from fhir4ds.cql.translator.expressions._operators import OperatorsMixin
from fhir4ds.cql.translator.types import SQLArray, SQLLiteral, SQLNull, SQLRaw

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

LIB = "library T\ncontext Patient\n"
STR = "parameter X String default 'b'\n"
INT = "parameter X Integer default 2\n"
LONG = "parameter X Long default 2L\n"
BOOL = "parameter X Boolean default true\n"


def _sql(expression: str, preamble: str = "") -> str:
    """The SQL of ``define X: <expression>`` (after an optional preamble)."""
    return re.sub(r"\s+", " ", translate_cql(f"{LIB}{preamble}define R: {expression}")["R"].to_sql())


def _one(con, sql: str):
    return con.execute(f"SELECT ({sql})").fetchone()[0]


# --------------------------------------------------------------------------
# SQL shape
# --------------------------------------------------------------------------

LOWERING = [
    "X in {'a', 'b'}",
    "X in {1, 2}",
    "X in {1, 2.5}",
    "X in {true, false}",
    "X in {'a', null}",
    "X in {null}",
    "X in {}",
    "{'a', 'b'} contains X",
    "{'a', 'b'} includes X",
    "X included in {'a', 'b'}",
    "X properly included in {'a', 'b'}",
    "not (X in {'a'})",
    "X in {'a', 'b'} and X in {'b', 'c'}",
]


@pytest.mark.parametrize("expression", LOWERING, ids=LOWERING)
def test_static_primitive_list_membership_is_a_constant_in_list(expression):
    sql = _sql(expression, STR)
    assert "CQLListContainsEq" not in sql, sql
    if sql not in ("FALSE", "'b' IS NULL"):  # `{}` and `{null}` fold to the spec constants
        assert re.search(r"CASE WHEN .* IS NULL THEN (TRUE|FALSE) WHEN .* IN \[", sql), sql


def test_non_static_or_non_primitive_lists_keep_the_macro():
    keep = {
        "quantity": "X in {5 'mg'}",
        "code": "X in {Code { system: 'http://loinc.org', code: '8480-6' }}",
        "interval": "X in {Interval[1, 2]}",
        "equivalence": "'a' ~in {'a', 'b'}",
        "named list": "'x' in L",
    }
    preambles = {
        "named list": "define L: {'x', 'y'}\n",
    }
    for case, expression in keep.items():
        sql = _sql(expression, preambles.get(case, STR))
        assert "CQLListContains" in sql, (case, sql)
        assert " IN [" not in sql, (case, sql)
    temporal = _sql("@2024 in {@2024, @2025}", STR)
    assert "CQLListContainsTemporalEq" in temporal
    # the age family keeps the cqlUncertainCompare chain (§22.21 VARCHAR)
    age = _sql("AgeInYearsAt(@2026-01-01) in {1, 2, null}", STR)
    assert "cqlUncertainCompare" in age and " IN [" not in age


def test_empty_and_null_only_lists_fold_to_a_constant():
    assert _sql("X in {}", STR) == "FALSE"
    assert _sql("X in {null}", STR) == "'b' IS NULL"


# --------------------------------------------------------------------------
# Runtime: the spec truth table on the three surfaces
# --------------------------------------------------------------------------

# (expression, preamble, expected) — CQL 1.5 §9.11 In
SPEC_CASES = [
    ("X in {'a', 'b'}", STR, True),
    ("X in {'a', 'c'}", STR, False),
    ("X in {'A'}", STR, False),  # String equality is case sensitive
    ("X in {'a', null}", STR, False),  # a null element is never equal to a non-null value
    ("X in {null}", STR, False),
    ("X in {}", STR, False),
    ("{'a', 'b'} contains X", STR, True),
    ("{'a', 'b'} includes X", STR, True),
    ("X included in {'a', 'b'}", STR, True),
    ("X included in {'a', 'c'}", STR, False),
    ("not (X in {'a'})", STR, True),
    ("(X in {'a'}) is false", STR, True),
    ("(X in {null}) is false", STR, True),
    ("null as String in {'a', 'b'}", STR, False),
    ("null as String in {'a', null}", STR, True),
    ("null as String in {null}", STR, True),
    ("null as String in {}", STR, False),
    ("(null as String in {'a', null}) is true", STR, True),
    ("X in {1, 2}", INT, True),
    ("X in {1, 3}", INT, False),
    ("X in {1, 3, null}", INT, False),
    ("X in {2.0}", INT, True),  # Integer beside a Decimal literal compares numerically
    ("X in {1.5}", INT, False),
    ("2.0 in {2}", INT, True),
    ("2.5 in {2, 3}", INT, False),
    ("X in {'a'}", INT, False),  # typeof mismatch is FALSE, as the macro answers
    ("X in {true}", INT, False),
    ("null as Integer in {1, 2}", INT, False),
    ("null as Integer in {1, null}", INT, True),
    ("X in {1, 2}", LONG, True),
    ("X in {1, 2.5}", LONG, False),  # 2 is not 1.0 nor 2.5
    ("X in {3}", LONG, False),
    ("X in {false, true}", BOOL, True),
    ("X in {false}", BOOL, False),
    ("X in {1}", BOOL, False),
    ("X in {'true'}", BOOL, False),
]


@pytest.mark.parametrize(("expression", "preamble", "expected"), SPEC_CASES,
                         ids=[f"spec-{index}" for index in range(len(SPEC_CASES))])
def test_static_list_membership_matches_the_spec(connection, expression, preamble, expected):
    result = _one(connection, _sql(expression, preamble))
    assert result is expected, (expression, result)


# --------------------------------------------------------------------------
# Runtime: the lowering agrees with the macro it replaces, on raw SQL types
# --------------------------------------------------------------------------

# (x SQL, list SQL, expected) — the macro's own answers for primitives
RAW_CASES = [
    ("NULL::VARCHAR", "['a', 'b']", False),
    ("'b'", "['a', 'b', NULL]", True),
    ("'c'", "['a', 'b', NULL]", False),
    ("'c'", "['a', NULL]", False),
    ("'c'", "[NULL]", False),
    ("NULL::VARCHAR", "['a', NULL]", True),
    ("NULL::VARCHAR", "[]", False),
    ("2", "[1, 2.5]", False),  # 2 is neither 1 nor 2.5
    ("2.5", "[1, 2.5]", True),
    ("2.5", "[2]", False),
    ("2.0", "[2]", True),
    ("9223372036854775807::BIGINT", "[9223372036854775806::DECIMAL(19,0)]", False),
    ("9223372036854775807::BIGINT", "[9223372036854775807::DECIMAL(19,0)]", True),
    ("'1'", "[1]", False),
    ("TRUE", "[TRUE]", True),
    ("TRUE", "[1]", False),
    ("NULL::BIGINT", "[1, NULL]", True),
]


_LIST_VALUES = {
    "['a', 'b']": ["a", "b"],
    "['a', 'b', NULL]": ["a", "b", None],
    "['a', NULL]": ["a", None],
    "[NULL]": [None],
    "[1, 2.5]": [1, 2.5],
    "[2]": [2],
    "[9223372036854775806::DECIMAL(19,0)]": [9223372036854775806],
    "[9223372036854775807::DECIMAL(19,0)]": [9223372036854775807],
    "[1]": [1],
    "[TRUE]": [True],
    "[1, NULL]": [1, None],
    "[]": [],
}


def _lowered(x_sql: str, list_sql: str) -> str:
    """The translator's lowering for a literal list, rendered against raw SQL."""
    values = _LIST_VALUES[list_sql]
    elements = [Literal(value=value) for value in values]
    list_ast = ListExpression(elements=elements)
    sql_list = SQLArray(elements=[
        SQLNull() if item.value is None else SQLLiteral(value=item.value) for item in elements
    ])
    lowered = OperatorsMixin._static_primitive_list_in(sql_list, list_ast, SQLRaw(x_sql))
    assert lowered is not None
    return lowered.to_sql()


@pytest.mark.parametrize(("x_sql", "list_sql", "expected"), RAW_CASES,
                         ids=[f"raw-{index}" for index in range(len(RAW_CASES))])
def test_lowering_agrees_with_the_list_contains_macro(connection, x_sql, list_sql, expected):
    macro = _one(connection, f"CQLListContainsEq({list_sql}, {x_sql})")
    lowered = _one(connection, _lowered(x_sql, list_sql))
    assert macro is expected, (x_sql, list_sql, macro)
    assert lowered is expected, (x_sql, list_sql, lowered)


# --------------------------------------------------------------------------
# The scaling case: a retrieve filtered by a long literal status list
# --------------------------------------------------------------------------

RETRIEVE_LIBRARY = (
    "library R version '1'\nusing FHIR version '4.0.1'\ncontext Patient\n"
    "define Hit: [Observation] O where O.status in {{ {statuses} }}\n"
    "define NH: Count(Hit)\n"
)


def _seed(con) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources(id VARCHAR, resourceType VARCHAR, resource VARCHAR, "
        "patient_ref VARCHAR)"
    )
    rows = []
    for index in range(40):
        status = "final" if index % 5 == 0 else ("amended" if index % 7 == 0 else None)
        resource = '{"resourceType":"Observation","id":"o%d","subject":{"reference":"Patient/p%d"}%s}' % (
            index, index, ',"status":"%s"' % status if status else "")
        rows.append("('o%d', 'Observation', '%s', 'p%d')" % (index, resource, index))
    con.execute("INSERT INTO resources VALUES " + ", ".join(rows))
    con.execute(
        "INSERT INTO resources SELECT 'p' || i, 'Patient', "
        "'{\"resourceType\":\"Patient\",\"id\":\"p' || i || '\"}', 'p' || i FROM range(40) s(i)"
    )


def test_retrieve_membership_over_a_long_literal_list(connection):
    statuses = ", ".join("'s%d'" % index for index in range(300))
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator import CQLToSQLTranslator

    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(RETRIEVE_LIBRARY.format(statuses="'final', 'amended', " + statuses))
    )
    assert "CQLListContainsEq" not in sql and " IN [" in sql
    _seed(connection)
    result = connection.execute(sql).fetchall()
    # index % 5 == 0 -> 8 'final'; index % 7 == 0 and not % 5 -> 4 'amended'
    assert len(result) == 40
    assert sum(int(row[-1] or 0) for row in result) == 12


# --------------------------------------------------------------------------
# The corpus cells the lowering touches (cql-tests cbba01a `CqlListOperatorsTest.xml`)
# --------------------------------------------------------------------------

# (test name, expression, expected) — quoted from the corpus file; the temporal,
# Quantity and `~in` cells of the same file keep the macro and are not listed.
CORPUS_CASES = [
    ("InNullEmpty", "null in {}", False),
    ("InNullAnd1Null", "null in { 1, null }", True),
    ("In1And12", "1 in { 1, 2 }", True),
    ("In3And12", "3 in { 1, 2 }", False),
    ("InIsTrue", "5 in { 1, 3, 5, 7 }", True),
    ("InIsFalse", "5 in { 1, 3 }", False),
    ("NullInIsTrue", "null in { 1, 3, 5, null }", True),
    ("ProperIn2", "'a' properly included in {}", False),
    ("ProperIn3", "'a' properly included in { 'a' }", False),
    ("ProperIn4", "null as String properly included in { null }", False),
    ("ProperIn5", "null as String properly included in { null, null }", True),
    ("ProperIn6", "'a' properly included in { 'a', 'b' }", True),
    ("ProperIn7", "'a' properly included in { 'a', 'a' }", True),
    ("ProperIn8", "'c' properly included in { 'a', 'b' }", False),
    ("ProperIn9", "'a' properly included in { 'a', null }", True),
    ("ProperIn10", "'a' properly included in { 'a', 'b', null }", True),
    ("ProperInNullRightFalse", "null as String properly included in {'s', 'u', 'n'}", False),
    ("ProperInNullRightTrue", "null properly included in {'s', 'u', 'n', null}", True),
]


@pytest.mark.parametrize(("name", "expression", "expected"), CORPUS_CASES,
                         ids=[name for name, _expression, _expected in CORPUS_CASES])
def test_corpus_list_membership_cells(connection, name, expression, expected):
    assert _one(connection, _sql(expression)) is expected, name


# --------------------------------------------------------------------------
# K's observation (round 1): an included library's function without a loader
# --------------------------------------------------------------------------

FHIRHELPERS_CALL = (
    "library T version '1'\nusing FHIR version '4.0.1'\n"
    "include FHIRHelpers version '4.4.000' called FHIRHelpers\ncontext Patient\n"
    "define Q: FHIRHelpers.ToQuantity(5 'mg')\n"
)


def test_an_included_library_function_without_a_loader_is_a_typed_error():
    # Not a bug in the documented path: with a loader the call inlines (below). Without
    # one it used to pass through as raw SQL and fail at execution with a binder error.
    from fhir4ds.cql.errors import TranslationError

    with pytest.raises(TranslationError, match="source was not loaded.*library loader"):
        translate_cql(FHIRHELPERS_CALL)


def test_an_included_library_function_inlines_with_the_documented_loader():
    import shutil
    import tempfile
    from pathlib import Path

    import fhir4ds
    from fhir4ds.cql.paths import get_resource_path

    directory = Path(tempfile.mkdtemp())
    library = directory / "T.cql"
    library.write_text(FHIRHELPERS_CALL)
    shutil.copy(get_resource_path("cql", "FHIRHelpers.cql"), directory / "FHIRHelpers.cql")
    con = fhir4ds.create_connection()
    try:
        con.execute(
            "CREATE OR REPLACE TABLE resources(id VARCHAR, resourceType VARCHAR, "
            "resource VARCHAR, patient_ref VARCHAR)"
        )
        con.execute(
            "INSERT INTO resources VALUES ('p1', 'Patient', "
            "'{\"resourceType\":\"Patient\",\"id\":\"p1\"}', 'p1')"
        )
        frame = fhir4ds.evaluate_measure(str(library), con, include_paths=[str(directory)])
    finally:
        con.close()
    assert frame.to_dict("records") == [
        {"patient_id": "p1", "Q": '{"value":5.0,"code":"mg","system":"http://unitsofmeasure.org","unit":"mg"}'}
    ]
