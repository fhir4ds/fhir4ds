"""CQL string operator parity checks."""

from __future__ import annotations

import json

import duckdb
import pytest

from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.duckdb import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.parser import parse_expression
from fhir4ds.cql.parser.ast_nodes import FunctionRef, IndexerExpression
from fhir4ds.cql.translator import translate_cql

from .wasm_runtime_helpers import no_python_connection


def _python_only_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    return con


def _cpp_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    register(con, include_fhirpath=True)
    return con


def test_cql_string_expressions_parse_and_translate() -> None:
    for expression in [
        "Combine({'a', 'b'}, ',')",
        "Concatenate('a','b')",
        "EndsWith('abc','bc')",
        "LastPositionOf('l','hello')",
        "Length('abc')",
        "Lower('ABC')",
        "Matches('abc','a.*')",
        "PositionOf('b','abc')",
        "ReplaceMatches('abc','b','X')",
        "Split('a,b', ',')",
        "SplitOnMatches('a1b2','\\d')",
        "StartsWith('abc','a')",
        "Substring('abc', 1, 2)",
        "Upper('abc')",
    ]:
        parsed = parse_expression(expression)
        assert isinstance(parsed, FunctionRef)

    parsed_indexer = parse_expression("'abc'[1]")
    assert isinstance(parsed_indexer, IndexerExpression)

    cql = """library Strings version '1.0.0'
using FHIR version '4.0.1'
context Patient
define CombineCheck: Combine({'a', 'b'}, ',')
define ConcatCheck: Concatenate('a','b')
define EndsCheck: EndsWith('abc','bc')
define IndexCheck: 'abc'[1]
define LastPosCheck: LastPositionOf('l','hello')
define LengthCheck: Length('abc')
define LowerCheck: Lower('ABC')
define MatchesCheck: Matches('abc','a.*')
define PositionCheck: PositionOf('b','abc')
define ReplaceMatchesCheck: ReplaceMatches('abc','b','X')
define SplitCheck: Split('a,b', ',')
define SplitOnMatchesCheck: SplitOnMatches('a1b2','\\d')
define StartsCheck: StartsWith('abc','a')
define SubstringCheck: Substring('abc', 1, 2)
define UpperCheck: Upper('abc')
"""
    translated = translate_cql(cql)

    assert "CombineSep" in str(translated["CombineCheck"])
    assert "Concatenate" in str(translated["ConcatCheck"])
    assert "EndsWith" in str(translated["EndsCheck"])
    assert "Indexer" in str(translated["IndexCheck"])
    assert "LastPositionOf" in str(translated["LastPosCheck"])
    assert "LENGTH" in str(translated["LengthCheck"])
    assert "LOWER" in str(translated["LowerCheck"])
    assert "Matches" in str(translated["MatchesCheck"])
    assert "strpos" in str(translated["PositionCheck"])
    assert "ReplaceMatches" in str(translated["ReplaceMatchesCheck"])
    assert "STR_SPLIT" in str(translated["SplitCheck"])
    assert "SplitOnMatches" in str(translated["SplitOnMatchesCheck"])
    assert "StartsWith" in str(translated["StartsCheck"])
    assert "system.substring" in str(translated["SubstringCheck"])
    assert "UPPER" in str(translated["UpperCheck"])


def test_cql_string_duckdb_surface_matches_cpp_registration() -> None:
    expressions = [
        "SELECT Combine(['a','b'])",
        "SELECT Combine([])",
        "SELECT CombineSep(['a','b'], ',')",
        "SELECT CombineSep([], ',')",
        "SELECT CombineSep(['a','b'], NULL)",
        "SELECT Concatenate('a','b')",
        "SELECT EndsWith('abc','bc')",
        "SELECT Indexer('abc', 1)",
        "SELECT LastPositionOf('l','hello')",
        "SELECT Length('abc')",
        "SELECT Lower('ABC')",
        "SELECT Matches('abc','a.*')",
        "SELECT Matches('a\nb','a.b')",
        "SELECT Matches('aa','(.)\\1')",
        "SELECT Matches('ab','(?=b)')",
        "SELECT PositionOf('b','abc')",
        "SELECT ReplaceMatches('abc','b','X')",
        "SELECT ReplaceMatches('a\nb','a.b','x')",
        "SELECT ReplaceMatches('book','(.)\\1','X')",
        "SELECT Split('a,b', ',')",
        "SELECT SplitOnMatches('a1b2','\\d')",
        "SELECT SplitOnMatches('a\nb','.')",
        "SELECT SplitOnMatches('ab','(?=b)')",
        "SELECT StartsWith('abc','a')",
        "SELECT StartsWith('abc','a%')",
        "SELECT Substring('abc', 1)",
        "SELECT Substring('abc', 1, 2)",
        "SELECT Substring('abc', 1, CAST(NULL AS INTEGER))",
        "SELECT Substring('abc', 1, -1)",
        "SELECT Substring('abc', 3)",
        "SELECT SubstringLen('abc', 1, 2)",
        "SELECT SubstringLen('abc', 1, -1)",
        "SELECT Upper('abc')",
        "SELECT stringLength('abc')",
        "SELECT stringStartsWith('abc', NULL)",
        "SELECT stringEndsWith('abc', NULL)",
        "SELECT stringSubstring('abc', 1, -1)",
        "SELECT stringSplit('a,b', ',')",
        # ReDoS pattern '(a+)+b' excluded: CQL-12 SKEPTIC made Python fallback
        # raise CQLRegexPatternRejected while C++ returns None silently.
        # Documented intentional platform difference.
        "SELECT stringMatches('a\nb', 'a.b')",
        "SELECT stringMatches('abc', NULL)",
        "SELECT stringReplace('abc', NULL, 'x')",
        "SELECT stringReplace('abc', 'a', NULL)",
    ]

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for expression in expressions:
            assert cpp.execute(expression).fetchone() == py.execute(expression).fetchone()
    finally:
        py.close()
        cpp.close()


def test_cql_string_skeptic_regressions() -> None:
    cql = """library StringSkeptic version '1.0.0'
using FHIR version '4.0.1'
context Patient
define CombineEmpty: Combine({})
define CombineSepEmpty: Combine({}, '-')
define CombineSepNullSeparator: Combine({'a', 'b'}, null)
define SubstringAtEnd: Substring('ab', 2)
define SubstringPastEnd: Substring('ab', 3)
define SubstringNegativeLength: Substring('ab', 0, -1)
define StartsWithWildcardLiteral: StartsWith('abc', 'a%')
define EndsWithWildcardLiteral: EndsWith('abc', '_c')
define BracketIndexerAtEnd: 'ab'[2]
define CombineIndexerAtEnd: Combine({'a', 'b'})[2]
define ReplaceMatchesIndexerAtEnd: ReplaceMatches('abc', 'b', 'x')[3]
define LastSplitIndexerAtEnd: Last(Split('ab/cd', '/'))[2]
define AmpersandLeftNull: null & 'b'
define AmpersandRightNull: 'a' & null
define AmpersandBothNull: null & null
"""
    translated = translate_cql(cql)
    expected = {
        "CombineEmpty": None,
        "CombineSepEmpty": None,
        "CombineSepNullSeparator": "ab",
        "SubstringAtEnd": None,
        "SubstringPastEnd": None,
        "SubstringNegativeLength": None,
        "StartsWithWildcardLiteral": False,
        "EndsWithWildcardLiteral": False,
        "BracketIndexerAtEnd": None,
        "CombineIndexerAtEnd": None,
        "ReplaceMatchesIndexerAtEnd": None,
        "LastSplitIndexerAtEnd": None,
        "AmpersandLeftNull": "b",
        "AmpersandRightNull": "a",
        "AmpersandBothNull": "",
    }

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = "SELECT " + translated[name].to_sql()
            assert py.execute(sql).fetchone()[0] == expected_value
            assert cpp.execute(sql).fetchone()[0] == expected_value
    finally:
        py.close()
        cpp.close()

    direct_queries = {
        "SELECT Combine([])": None,
        "SELECT CombineSep([], '-')": None,
        "SELECT CombineSep(['a','b'], NULL)": "ab",
        "SELECT Substring('ab', 0, 1)": "a",
        "SELECT Substring('ab', 0, CAST(NULL AS INTEGER))": None,
        "SELECT Substring('ab', 0, -1)": None,
        "SELECT Substring('ab', 2)": None,
        "SELECT Substring('ab', 3)": None,
        "SELECT SubstringLen('ab', 0, -1)": None,
        "SELECT StartsWith('abc', 'a%')": False,
        "SELECT EndsWith('abc', '_c')": False,
    }
    with no_python_connection() as con:
        for sql, expected_value in direct_queries.items():
            assert con.execute(sql).fetchone()[0] == expected_value


def test_cql_string_skeptic_rejects_non_string_coercion() -> None:
    """String operator signatures must not inherit DuckDB string coercion."""
    invalid_cql = [
        "Concatenate(1, 'x')",
        "1 & 'x'",
        "'a' + 2",
        "Combine({1, 2})",
    ]
    for expression in invalid_cql:
        cql = f"""library StringTypeDiscipline version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Bad: {expression}
"""
        with pytest.raises(TranslationError):
            translate_cql(cql)

    invalid_direct = [
        "SELECT Concatenate(1, 'x')",
        "SELECT Concatenate(CAST(NULL AS INTEGER), 'x')",
        "SELECT Concat(1, 'x')",
        "SELECT Combine([1, 2])",
        "SELECT Combine(CAST(NULL AS INTEGER[]))",
        "SELECT CombineSep([1, 2], '-')",
        "SELECT CombineSep(['a', 'b'], 1)",
        "SELECT CombineSep(CAST(NULL AS VARCHAR[]), CAST(NULL AS INTEGER))",
    ]
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for sql in invalid_direct:
            with pytest.raises(duckdb.Error):
                py.execute(sql).fetchone()
            with pytest.raises(duckdb.Error):
                cpp.execute(sql).fetchone()
    finally:
        py.close()
        cpp.close()

    with no_python_connection() as con:
        for sql in invalid_direct:
            with pytest.raises(duckdb.Error):
                con.execute(sql).fetchone()


def test_cql_string_historian_regex_single_line_regressions() -> None:
    cql = """library StringHistorian version '1.0.0'
using FHIR version '4.0.1'
context Patient
define MatchDotCrossesNewline: Matches('a\\nb', 'a.b')
define ReplaceDotCrossesNewline: ReplaceMatches('a\\nb', 'a.b', 'x')
define SplitDotCrossesNewline: SplitOnMatches('a\\nb', '.')
define MatchBackreference: Matches('aa', '(.)\\1')
define MatchLookahead: Matches('ab', '(?=b)')
define ReplaceBackreferencePattern: ReplaceMatches('book', '(.)\\1', 'X')
define SplitLookahead: SplitOnMatches('ab', '(?=b)')
"""
    translated = translate_cql(cql)
    expected = {
        "MatchDotCrossesNewline": True,
        "ReplaceDotCrossesNewline": "x",
        "SplitDotCrossesNewline": ["", "", "", ""],
        "MatchBackreference": True,
        "MatchLookahead": True,
        "ReplaceBackreferencePattern": "bXk",
        "SplitLookahead": ["a", "b"],
    }

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = "SELECT " + translated[name].to_sql()
            assert py.execute(sql).fetchone()[0] == expected_value
            assert cpp.execute(sql).fetchone()[0] == expected_value
    finally:
        py.close()
        cpp.close()

    direct_queries = {
        "SELECT Matches('a\nb', 'a.b')": True,
        "SELECT ReplaceMatches('a\nb', 'a.b', 'x')": "x",
        "SELECT SplitOnMatches('a\nb', '.')": ["", "", "", ""],
        "SELECT Matches('aa', '(.)\\1')": True,
        "SELECT Matches('ab', '(?=b)')": True,
        "SELECT ReplaceMatches('book', '(.)\\1', 'X')": "bXk",
        "SELECT SplitOnMatches('ab', '(?=b)')": ["a", "b"],
    }
    with no_python_connection() as con:
        for sql, expected_value in direct_queries.items():
            assert con.execute(sql).fetchone()[0] == expected_value


def test_cql_string_explorer_ext_escapes_fhirpath_string_literals() -> None:
    """CQL string literals embedded into FHIRPath predicates must stay literal."""
    cql_url_literal = r"http://evil\') or true or (url=\'x"
    exact_url = "http://evil') or true or (url='x"
    cql = f"""library StringExplorerExt version '1.0.0'
using FHIR version '4.0.1'
context Patient
define ExtValue: Patient.ext('{cql_url_literal}').value
"""
    translated = translate_cql(cql)
    sql = "SELECT " + translated["ExtValue"].to_sql().replace(
        "_pt.patient_resource",
        "?::JSON",
    )
    nonmatching = json.dumps(
        {
            "resourceType": "Patient",
            "id": "p1",
            "extension": [
                {"url": "http://safe", "valueString": "SECRET"},
                {"url": "x", "valueString": "X"},
            ],
        }
    )
    matching = json.dumps(
        {
            "resourceType": "Patient",
            "id": "p2",
            "extension": [
                {"url": exact_url, "valueString": "MATCH"},
            ],
        }
    )

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for con in (py, cpp):
            assert con.execute(sql, [nonmatching]).fetchone()[0] is None
            assert con.execute(sql, [matching]).fetchone()[0] == "MATCH"
    finally:
        py.close()
        cpp.close()

    with no_python_connection() as con:
        assert con.execute(sql, [nonmatching]).fetchone()[0] is None
        assert con.execute(sql, [matching]).fetchone()[0] == "MATCH"


def test_cql_string_explorer_query_compositions_match_surfaces() -> None:
    cql = r"""library StringExplorerQuery version '1.0.0'
using FHIR version '4.0.1'
context Patient
define QueryCombineSep:
  Combine((from { 'A', null, Lower('B') } S return S), '|')
define QueryCombine:
  Combine((from { 'A', null, Lower('B') } S return S))
define SingletonSubstring:
  Substring(singleton from { 'abcdef' }, 2, 3)
define RegexChain:
  Last(SplitOnMatches(ReplaceMatches('a-1;b-2', '\d', 'X'), ';'))[2]
"""
    translated = translate_cql(cql)
    expected = {
        "QueryCombineSep": "A|b",
        "QueryCombine": "Ab",
        "SingletonSubstring": "cde",
        "RegexChain": "X",
    }

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = "SELECT " + translated[name].to_sql()
            assert py.execute(sql).fetchone()[0] == expected_value
            assert cpp.execute(sql).fetchone()[0] == expected_value
    finally:
        py.close()
        cpp.close()

    with no_python_connection() as con:
        for name, expected_value in expected.items():
            sql = "SELECT " + translated[name].to_sql()
            assert con.execute(sql).fetchone()[0] == expected_value


def test_cql_string_indexer_over_scalar_string_define() -> None:
    """CQL §17.6: WHICH indexer signature a define reference takes.

    Two regressions are pinned here together, because telling them apart is the
    whole point:

    * CQL-12 SKEPTIC — the RESOURCE_ROWS list-index branch fired on
      ``has_resource`` alone, so a define whose expression merely CONTAINS a
      retrieve was indexed over a one-element resource list. A genuine row-list
      define (``define Obs: [Observation]``) must keep the list-index lowering.
    * FHIR4-101 — the opposite error for the same shape. ``define Fam:
      First([Patient]).name.family`` is a STORED-LIST define (its value column
      holds the element list) with a ``List<Any>`` meta, and the FHIR4-81
      "navigation is the exception" carve-out sent it to the String ``Indexer``:
      ``Fam[0]`` answered 'M' (a character of 'Montavon') and ``Fam[3]`` 't'.
      It is a LIST — the FHIR4-89 sibling ``Patient.name.family`` is typed
      ``List<String>`` (0..1 in R4, flattened through the repeated ``name``) and
      ``First([Patient]).name.family`` is that same element — so index 0 is the
      element and any index >= 1 is NULL. EXPECTATION MOVED WITH THE FIX.

    A genuinely scalar String define is the case that really needs the character
    indexer, and it keeps it (``S[1]`` is 'o').
    """
    cql = """library StringIndexerScalar version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Fam: First([Patient]).name.family
define FamThird: Fam[3]
define FamFirst: Fam[0]
define FamNullIndex: Fam[null]
define FamOutOfRange: Fam[99]
define FamNegative: Fam[-1]
define S: 'Montavon'
define SFirst: S[0]
define SSecond: S[1]
define Obs: [Observation]
define ObsFirstStatus: Obs[0].status
"""
    translated = translate_cql(cql)

    # Stored-list navigation define -> element indexing (FHIR4-101).
    scalar_sql = translated["FamThird"].to_sql()
    assert "Indexer(" not in scalar_sql
    assert "list_extract" in scalar_sql.lower()
    # A genuinely scalar String define -> the public Indexer macro.
    string_sql = translated["SSecond"].to_sql()
    assert "Indexer(" in string_sql
    assert "list_extract" not in string_sql.lower()
    # Genuine RESOURCE_ROWS define keeps the per-patient list indexing.
    rows_sql = translated["ObsFirstStatus"].to_sql()
    assert "list_extract" in rows_sql

    # End-to-end over retrieved data, on both the native and Python-only engines.
    from fhir4ds.cql import FHIRDataLoader, evaluate_measure

    cql_path = _tmp_cql_path("string_indexer_scalar.cql")
    cql_path.write_text(cql)
    output_columns = {
        "fam_third": "FamThird",
        "fam_first": "FamFirst",
        "fam_null_index": "FamNullIndex",
        "fam_out_of_range": "FamOutOfRange",
        "fam_negative": "FamNegative",
        "s_first": "SFirst",
        "s_second": "SSecond",
    }
    for cpp in (False, True):
        con = (
            _cpp_connection()
            if cpp
            else _python_only_connection()
        )
        try:
            loader = FHIRDataLoader(con)
            loader.load_resource(
                {
                    "resourceType": "Patient",
                    "id": "p1",
                    "name": [{"family": "Montavon", "given": ["Joel"]}],
                }
            )
            df = evaluate_measure(str(cql_path), con, output_columns=output_columns)
            row = df.iloc[0]
            # FHIR4-101: element 0 is the element; 3 is out of range.
            assert row["fam_first"] == "Montavon", row.to_dict()
            assert row["fam_third"] is None or df["fam_third"].isna().iloc[0]
            assert row["fam_null_index"] is None or df["fam_null_index"].isna().iloc[0]
            assert row["fam_out_of_range"] is None or df["fam_out_of_range"].isna().iloc[0]
            assert row["fam_negative"] is None or df["fam_negative"].isna().iloc[0]
            # a scalar String define keeps character indexing
            assert row["s_first"] == "M", row.to_dict()
            assert row["s_second"] == "o", row.to_dict()
        finally:
            con.close()


def _tmp_cql_path(name: str):
    import tempfile
    from pathlib import Path

    d = Path(tempfile.mkdtemp(prefix="cql12_string_"))
    return d / name


def test_cql_string_combine_over_the_first_patients_names_joins_them_all() -> None:
    """CQL-12 HISTORIAN QA-001's pin, moved and strengthened (WP-26).

    That iteration made ``Combine(First([Patient]).name.given, '+')`` a typed
    TranslationError because the navigation lowered to a SCALAR extraction —
    only the FIRST given name — and a scalar cannot feed the list macro. The
    truncation was the defect, not the expression: ``First([Patient]).name.given``
    is every given name of the patient's own Patient resource, a List<String>,
    so ``Combine`` joins them. The navigation is now read as a list, so this
    asserts the VALUE per patient on both engines — which the typed error never
    could. ``First([Patient]).name.family`` is a list of one element (0..1 in R4,
    flattened through the repeated ``name``, the FHIR4-89 typing).
    """
    cql = """library CombineFirstPatient version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Given: Combine(First([Patient]).name.given, '+')
define Family: Combine(First([Patient]).name.family, '+')
"""
    from fhir4ds.cql import FHIRDataLoader, evaluate_measure

    cql_path = _tmp_cql_path("combine_first_patient.cql")
    cql_path.write_text(cql)
    output_columns = {"given": "Given", "family": "Family"}
    patients = (
        ("p1", "Doe", ["Jane", "Ann"]),
        ("p2", None, []),
        ("p3", "Roe", ["Zoe"]),
    )
    for cpp in (False, True):
        con = _cpp_connection() if cpp else _python_only_connection()
        try:
            loader = FHIRDataLoader(con)
            loader.load_resources(
                [
                    {"resourceType": "Patient", "id": patient_id}
                    | ({"name": [{"family": family, "given": given}]} if given else {})
                    for patient_id, family, given in patients
                ]
            )
            df = evaluate_measure(str(cql_path), con, output_columns=output_columns)
            patient_column = next(c for c in df.columns if c not in output_columns.values())
            rows = df.set_index(patient_column)
            expected = {"p1": ("Jane+Ann", "Doe"), "p2": (None, None), "p3": ("Zoe", "Roe")}
            def text(value: object) -> object:
                """A missing answer (None or NaN) as None; anything else unchanged."""
                return None if value is None or value != value else value

            for patient_id, (given, family) in expected.items():
                row = rows.loc[patient_id]
                got = (text(row["given"]), text(row["family"]))
                assert got == (given, family), (cpp, patient_id, row.to_dict())
        finally:
            con.close()


def test_cql_string_combine_single_valued_navigation_fails_typed() -> None:
    """CQL-12 HISTORIAN QA-001 regression, narrowed by WP-26.

    ``Combine`` over a navigation that holds ONE element is still a typed,
    actionable TranslationError at translate time — never SQL that later
    crashes with an opaque DuckDB BinderException (the CombineSep macro's
    list_filter lambda binds against the scalar before the macro's type guard
    can fire). Before WP-26 the same error also covered
    ``First([Patient]).name.given``; that navigation lowered to a scalar only
    because the translator truncated it, and it is a value now (see the test
    above).
    """
    for expression in (
        "Combine(Patient.gender, '+')",
        "Combine(First([Patient]).gender, '+')",
    ):
        cql = "\n".join(
            [
                "library T version '1.0.0'",
                "using FHIR version '4.0.1'",
                "context Patient",
                f"define D: {expression}",
            ]
        ) + "\n"
        with pytest.raises(TranslationError, match="List<String>"):
            translate_cql(cql)

    # Supported Combine sources must keep translating.
    for expr in (
        "Combine({'a', 'b'}, '+')",
        "Combine({})",
        "Combine(null as List<String>)",
    ):
        ok = "\n".join(
            [
                "library T version '1.0.0'",
                "using FHIR version '4.0.1'",
                "context Patient",
                f"define D: {expr}",
            ]
        ) + "\n"
        translate_cql(ok)


def test_cql_string_splitonmatches_excludes_capture_groups() -> None:
    """CQL-12 EXPLORER QA-001 regression.

    CQL SplitOnMatches (Appendix B) has no group-inclusion clause; the
    reference engine and the native extension use Java Pattern.split
    semantics that exclude capture groups. The Python fallback must not
    leak the Python re.split behavior of interleaving group captures.
    """
    cql = """library SplitOnMatchesGroups version '1.0.0'
using FHIR version '4.0.1'
context Patient
define GroupSingle: SplitOnMatches('a1b2', '(\\d)')
define GroupDouble: SplitOnMatches('xa1yb2z', '([a-z])(\\d)')
define NoGroup: SplitOnMatches('a1b2', '\\d')
"""
    translated = translate_cql(cql)
    for cpp in (False, True):
        con = _cpp_connection() if cpp else _python_only_connection()
        try:
            for name, expected in (
                ("GroupSingle", ["a", "b", ""]),
                ("GroupDouble", ["x", "y", "z"]),
                ("NoGroup", ["a", "b", ""]),
            ):
                sql = "SELECT " + translated[name].to_sql()
                assert con.execute(sql).fetchone()[0] == expected, name
        finally:
            con.close()


def test_cql_string_indexer_over_fhirpath_chain_is_list_indexing() -> None:
    """CQL-12 EXPLORER QA-002 regression.

    CQL 1.5 implicit property traversal: accessing a property of a
    multi-valued element yields the LIST of values, so bracket indexing
    over chained navigation (``Patient.name.given[0]``) is element
    indexing — never character indexing of the collapsed first value
    (which silently returned 'J' for 'Joel', and '{' for the raw JSON of
    a Coding element). Chains must lower to the list-returning fhirpath
    UDF + LIST_EXTRACT.
    """
    import duckdb as _duckdb

    from fhir4ds.cql import FHIRDataLoader, evaluate_measure

    cql = """library ChainIndexer version '1.0.0'
using FHIR version '4.0.1'
context Patient
define GivenFirst: Patient.name.given[0]
define GivenSecond: Patient.name.given[1]
define GivenPastEnd: Patient.name.given[5]
define CodingCode: First([Observation]).code.coding[0].code
define LiteralIndex: 'abc'[1]
"""
    cql_path = _tmp_cql_path("string_indexer_chain.cql")
    cql_path.write_text(cql)
    output_columns = {
        "given_first": "GivenFirst",
        "given_second": "GivenSecond",
        "given_past_end": "GivenPastEnd",
        "coding_code": "CodingCode",
        "literal_index": "LiteralIndex",
    }
    for cpp in (False, True):
        con = _cpp_connection() if cpp else _python_only_connection()
        try:
            loader = FHIRDataLoader(con)
            loader.load_resource(
                {
                    "resourceType": "Patient",
                    "id": "p1",
                    "name": [{"family": "Montavon", "given": ["Joel", "Ray"]}],
                }
            )
            loader.load_resource(
                {
                    "resourceType": "Observation",
                    "id": "o1",
                    "status": "final",
                    "code": {"coding": [{"system": "http://loinc.org", "code": "8480-6"}]},
                    "subject": {"reference": "Patient/p1"},
                }
            )
            df = evaluate_measure(str(cql_path), con, output_columns=output_columns)
            row = df.iloc[0]
            assert row["given_first"] == "Joel", row.to_dict()
            assert row["given_second"] == "Ray", row.to_dict()
            assert row["given_past_end"] is None or df["given_past_end"].isna().iloc[0]
            assert row["coding_code"] == "8480-6", row.to_dict()
            assert row["literal_index"] == "b", row.to_dict()
        finally:
            con.close()
