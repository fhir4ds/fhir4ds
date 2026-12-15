"""CQL conversion function parity checks."""

from __future__ import annotations

import json

import duckdb

from fhir4ds.cql.duckdb import register
from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.parser import parse_cql, parse_expression
from fhir4ds.cql.parser.ast_nodes import FunctionRef
from fhir4ds.cql.translator import CQLToSQLTranslator, translate_cql


def _python_only_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    return con


def _cpp_connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    register(con, include_fhirpath=True)
    return con


def _install_patient_fixture(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE resources (
            patient_ref VARCHAR,
            resourceType VARCHAR,
            id VARCHAR,
            resource JSON
        )
        """
    )
    con.execute(
        """
        INSERT INTO resources VALUES
        ('p1', 'Patient', 'p1', '{"resourceType":"Patient","id":"p1"}'::JSON)
        """
    )


def test_cql_conversion_expressions_parse_and_translate() -> None:
    for expression in [
        "ToBoolean('true')",
        "ToInteger('42')",
        "ToLong('9223372036854775807')",
        "ToRatio('{\"numerator\":{\"value\":1},\"denominator\":{\"value\":2}}')",
        "ToQuantity('5 mg')",
        "ToConcept('{\"code\":\"x\"}')",
    ]:
        parsed = parse_expression(expression)
        assert isinstance(parsed, FunctionRef)

    cql = """library Conversions version '1.0.0'
using FHIR version '4.0.1'
context Patient
define L: ToLong('9223372036854775807')
define R: ToRatio('{"numerator":{"value":1},"denominator":{"value":2}}')
define RS: ToString(ToRatio('10 ''mg'':2 ''mL'''))
"""
    translated = translate_cql(cql)
    assert "ToLong" in str(translated["L"])
    assert "ToRatio" in str(translated["R"])
    assert "RatioToString" in str(translated["RS"])


def test_cql_conversion_duckdb_surface_matches_cpp_registration() -> None:
    ratio = '{"numerator":{"value":1,"unit":"mg"},"denominator":{"value":2,"unit":"mL"}}'
    expressions = [
        "SELECT ToString(123)",
        "SELECT ToString([1, 2])",
        "SELECT ToString({'a': 1})",
        "SELECT ToString(json_object('a', 1))",
        "SELECT ToBoolean('true')",
        "SELECT ToInteger('42')",
        "SELECT ToDecimal('1.25')::VARCHAR",
        "SELECT ToDecimal(true)::VARCHAR",
        "SELECT ToDecimal('1e2')",
        "SELECT ToDecimal('.5')",
        "SELECT ToDecimal('1.123456789')",
        "SELECT ToDecimal('1000000000000000000000000000000')",
        "SELECT ToDate('2024-01-15')::VARCHAR",
        "SELECT ToDate(TIMESTAMP '2024-01-15 10:30:00')::VARCHAR",
        "SELECT ToDateTime('2024-01-15T10:30:00')::VARCHAR",
        "SELECT ToTime('T10:30:00')::VARCHAR",
        "SELECT ToQuantity(5)",
        "SELECT ToQuantity('5.5 ''cm''')",
        "SELECT ToQuantity('5 ''year''')",
        "SELECT ToQuantity('5 ''not-a-unit''')",
        "SELECT ToQuantity('.5 ''cm''')",
        "SELECT ToQuantity('5 cm')",
        "SELECT ToQuantity(ToRatio('10 ''mg'':2 ''mL'''))",
        "SELECT ToRatio('1 ''not-a-unit'':2 ''mg''')",
        "SELECT RatioToString(ToRatio('10 ''mg'':2 ''mL'''))",
        "SELECT ToLong('9223372036854775807')",
        "SELECT ToLong('9223372036854775808')",
        f"SELECT ToRatio('{ratio}')",
        "SELECT ToRatio('not json')",
        "SELECT ToConcept('{\"code\":\"x\",\"system\":\"s\"}')",
        "SELECT ToConcept('[{\"code\":\"x\"},{\"code\":\"y\"}]')",
        "SELECT ToConcept('\"x\"')",
        "SELECT ToConcept('123')",
    ]

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for expression in expressions:
            assert cpp.execute(expression).fetchone() == py.execute(expression).fetchone()
    finally:
        py.close()
        cpp.close()


def test_cql_tostring_ratio_uses_ratio_text() -> None:
    cql = """library RatioString version '1.0.0'
using FHIR version '4.0.1'
context Patient
define RatioString: ToString(ToRatio('10 ''mg'':2 ''mL'''))
"""
    translated = translate_cql(cql)
    sql = f"SELECT {translated['RatioString'].to_sql()}"

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        assert py.execute(sql).fetchone() == ("10.0 'mg':2.0 'mL'",)
        assert cpp.execute(sql).fetchone() == ("10.0 'mg':2.0 'mL'",)
    finally:
        py.close()
        cpp.close()


def test_cql_tostring_rejects_structural_values() -> None:
    cql = """library StructuralString version '1.0.0'
using FHIR version '4.0.1'
context Patient
define ListString: ToString({1, 2})
define TupleString: ToString(Tuple { a: 1 })
define IntervalString: ToString(Interval[1, 2])
define IntervalConvertString: convert Interval[1, 2] to String
define ScalarString: ToString(5)
"""
    translated = translate_cql(cql)
    expected = {
        "ListString": None,
        "TupleString": None,
        "IntervalString": None,
        "IntervalConvertString": None,
        "ScalarString": "5",
    }

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = f"SELECT {translated[name].to_sql()}"
            assert py.execute(sql).fetchone() == (expected_value,), name
            assert cpp.execute(sql).fetchone() == (expected_value,), name
    finally:
        py.close()
        cpp.close()


def test_cql_tostring_rejects_concept_values() -> None:
    cql = """library ClinicalString version '1.0.0'
using FHIR version '4.0.1'
context Patient
define ConceptValue: ToConcept(Code { code: 'x', system: 's' })
define ConceptString: ToString(ConceptValue)
define ConceptStringable: ConvertsToString(ConceptValue)
define ConceptConvertString: convert ConceptValue to String
define QuantityStringable: ConvertsToString(5 'mg')
"""
    translated = translate_cql(cql)
    expected = {
        "ConceptString": None,
        "ConceptStringable": False,
        "ConceptConvertString": None,
        "QuantityStringable": True,
    }

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = f"SELECT {translated[name].to_sql()}"
            assert py.execute(sql).fetchone() == (expected_value,), name
            assert cpp.execute(sql).fetchone() == (expected_value,), name
    finally:
        py.close()
        cpp.close()


def test_cql_conversion_static_definition_aliases_execute_standalone() -> None:
    cql = """library ConversionAliases version '1.0.0'
using FHIR version '4.0.1'
context Patient
define StringAlias: '5'
define BooleanStringAlias: 'true'
define DateAlias: @2024-01-01
define TimeAlias: @T10:30:00
define QuantityAlias: 5 'mg'
define RatioAlias: ToRatio('10 ''mg'':2 ''mL''')
define IntegerFromStringAlias: ToInteger(StringAlias)
define IntegerConvertFromStringAlias: convert StringAlias to Integer
define BooleanFromStringAlias: ToBoolean(BooleanStringAlias)
define StringFromDateAlias: ToString(DateAlias)
define StringFromTimeAlias: ToString(TimeAlias)
define QuantityStringFromAlias: ToString(QuantityAlias)
define QuantityConvertFromAlias: convert QuantityAlias to String
define RatioStringFromAlias: ToString(RatioAlias)
define RatioConvertFromAlias: convert RatioAlias to String
define MultiCodeConcept: convert { Code { code: 'x', system: 's' }, Code { code: 'y', system: 's' } } to Concept
"""
    translated = translate_cql(cql)
    expected = {
        "IntegerFromStringAlias": (5,),
        "IntegerConvertFromStringAlias": (5,),
        "BooleanFromStringAlias": (True,),
        "StringFromDateAlias": ("2024-01-01",),
        "StringFromTimeAlias": ("10:30:00",),
        "QuantityStringFromAlias": ("5 'mg'",),
        "QuantityConvertFromAlias": ("5 'mg'",),
        "RatioStringFromAlias": ("10.0 'mg':2.0 'mL'",),
        "RatioConvertFromAlias": ("10.0 'mg':2.0 'mL'",),
    }

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_result in expected.items():
            sql = translated[name].to_sql()
            assert "_pt.patient_id" not in sql
            py_result = py.execute(f"SELECT {sql}").fetchone()
            cpp_result = cpp.execute(f"SELECT {sql}").fetchone()
            assert py_result == expected_result, name
            assert cpp_result == expected_result, name

        concept_sql = translated["MultiCodeConcept"].to_sql()
        assert "CAST(json_object" in concept_sql
        py_concept = json.loads(py.execute(f"SELECT {concept_sql}").fetchone()[0])
        cpp_concept = json.loads(cpp.execute(f"SELECT {concept_sql}").fetchone()[0])
        assert cpp_concept == py_concept == {
            "codes": [
                {"code": "x", "system": "s"},
                {"code": "y", "system": "s"},
            ]
        }
    finally:
        py.close()
        cpp.close()


def test_cql_tostring_quantity_aliases_use_quantity_text_in_population_sql() -> None:
    cql = """library QuantityAliasString version '1.0.0'
using FHIR version '4.0.1'
parameter QuantityText String default '5 ''mg'''
context Patient
define function MakeQuantity(S String): ToQuantity(S)
define QuantityAlias: ToQuantity(QuantityText)
define QuantityAliasString: ToString(QuantityAlias)
define QuantityAliasConvertString: convert QuantityAlias to String
define FunctionQuantityAlias: MakeQuantity('5 ''mg''')
define FunctionQuantityAliasString: ToString(FunctionQuantityAlias)
define DirectFunctionQuantityString: ToString(MakeQuantity('5 ''mg'''))
define QuantityAliasIsQuantity: QuantityAlias is Quantity
"""
    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(cql),
        output_columns={
            "quantity_alias_string": "QuantityAliasString",
            "quantity_alias_convert_string": "QuantityAliasConvertString",
            "function_quantity_alias_string": "FunctionQuantityAliasString",
            "direct_function_quantity_string": "DirectFunctionQuantityString",
            "quantity_alias_is_quantity": "QuantityAliasIsQuantity",
        },
    )

    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for con in (py, cpp):
            _install_patient_fixture(con)
        expected = (
            "p1",
            "5 'mg'",
            "5 'mg'",
            "5 'mg'",
            "5 'mg'",
            True,
        )
        assert py.execute(sql).fetchone() == expected
        assert cpp.execute(sql).fetchone() == expected
    finally:
        py.close()
        cpp.close()


def test_cql_tostring_decimal_trims_trailing_zeros_per_spec_cql07_historian() -> None:
    """CQL 1.5.3 §ToString Table 9-G defines Decimal format as (-)?#0.0# and
    mandates that "The result of any ToString must be round-trippable back to
    the source value." DuckDB's CAST(decimal AS VARCHAR) emits all declared
    scale digits (e.g., DECIMAL(38,8) renders 0.1 as '0.10000000'), violating
    both rules. The ToString macro must trim trailing zeros while preserving
    at least one fractional digit.
    """
    expressions = [
        # (sql, expected_string)
        ("SELECT ToString(CAST(0.1 AS DECIMAL(38,8)))", "0.1"),
        ("SELECT ToString(CAST(0 AS DECIMAL(38,8)))", "0.0"),
        ("SELECT ToString(CAST(100 AS DECIMAL(38,8)))", "100.0"),
        ("SELECT ToString(CAST(-3.14 AS DECIMAL(38,8)))", "-3.14"),
        ("SELECT ToString(CAST(1.5 AS DECIMAL(38,8)))", "1.5"),
        ("SELECT ToString(CAST(-0.5 AS DECIMAL(38,8)))", "-0.5"),
        ("SELECT ToString(CAST(0.00000001 AS DECIMAL(38,8)))", "0.00000001"),
        ("SELECT ToString(CAST(123456789.12345678 AS DECIMAL(38,8)))", "123456789.12345678"),
        # Through the CQL translator surface (ToString composed with ToDecimal)
        ("SELECT ToString(ToDecimal('3.14'))", "3.14"),
        ("SELECT ToString(ToDecimal('0'))", "0.0"),
        ("SELECT ToString(ToDecimal('5'))", "5.0"),
        ("SELECT ToString(ToDecimal('-3.14'))", "-3.14"),
        ("SELECT ToString(ToDecimal('0.00000001'))", "0.00000001"),
    ]
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for sql, expected in expressions:
            py_result = py.execute(sql).fetchone()[0]
            cpp_result = cpp.execute(sql).fetchone()[0]
            assert py_result == expected, f"PY {sql}: {py_result!r} != {expected!r}"
            assert cpp_result == expected, f"CPP {sql}: {cpp_result!r} != {expected!r}"
    finally:
        py.close()
        cpp.close()


def test_cql_tostring_decimal_round_trips_per_spec_cql07_historian() -> None:
    """CQL §ToString: "The result of any ToString must be round-trippable
    back to the source value." Verify ToDecimal(ToString(x)) preserves the
    value for all Decimal inputs.
    """
    cql = """library RoundTrip version '1.0.0'
using FHIR version '4.0.1'
context Patient
define FromZero: ToDecimal(ToString(ToDecimal('0')))
define FromPi: ToDecimal(ToString(ToDecimal('3.14')))
define FromNeg: ToDecimal(ToString(ToDecimal('-2.5')))
define FromSmall: ToDecimal(ToString(ToDecimal('0.00000001')))
define FromInt: ToDecimal(ToString(ToDecimal('42')))
"""
    translated = translate_cql(cql)
    expected = {
        "FromZero": "0.00000000",
        "FromPi": "3.14000000",
        "FromNeg": "-2.50000000",
        "FromSmall": "0.00000001",
        "FromInt": "42.00000000",
    }
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = f"SELECT {translated[name].to_sql()}::VARCHAR"
            assert py.execute(sql).fetchone()[0] == expected_value, name
            assert cpp.execute(sql).fetchone()[0] == expected_value, name
    finally:
        py.close()
        cpp.close()


def test_cql_to_integer_to_long_reject_decimals_cql08_historian() -> None:
    """CQL 1.5 Appendix B Table 9-E defines NO Decimal->Integer/Long
    conversion, and ToInteger/ToLong have no Decimal overloads (verified
    against cql.hl7.org 2026-08-20). Decimal arguments therefore yield
    null/false — the truncation behavior previously pinned here (CQL-07
    master) was a spec misread; truncation is the separate Truncate
    operator, not a conversion. Integer/Long/String inputs keep their
    spec-defined conversions including range checks.
    """
    expressions = [
        # (sql, expected)
        ("SELECT ToInteger(ToDecimal('1.9'))", None),
        ("SELECT ToInteger(ToDecimal('-1.9'))", None),
        ("SELECT ToInteger(ToDecimal('2.0'))", None),
        ("SELECT ToInteger(1.9)", None),
        ("SELECT ToInteger(-1.9)", None),
        ("SELECT ToInteger(ToDecimal('2147483647.9'))", None),
        ("SELECT ToLong(ToDecimal('2.5'))", None),
        ("SELECT ToLong(ToDecimal('-2.5'))", None),
        ("SELECT ToLong(ToDecimal('9223372036854775807'))", None),
        ("SELECT ConvertsToInteger(ToDecimal('1.9'))", False),
        ("SELECT ConvertsToLong(ToDecimal('1.9'))", False),
        ("SELECT ConvertsToInteger(ToDecimal('2147483648.5'))", False),
        # Spec-defined overloads still hold on both backends.
        ("SELECT ToInteger('-25')", -25),
        ("SELECT ToInteger('1.5')", None),
        ("SELECT ToInteger(true)", 1),
        ("SELECT ToInteger(2147483648)", None),
        ("SELECT ToLong(2147483648)", 2147483648),
        ("SELECT ToInteger(42)", 42),
    ]
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for sql, expected in expressions:
            py_result = py.execute(sql).fetchone()[0]
            cpp_result = cpp.execute(sql).fetchone()[0]
            assert py_result == expected, f"PY {sql}: {py_result!r} != {expected!r}"
            assert cpp_result == expected, f"CPP {sql}: {cpp_result!r} != {expected!r}"
    finally:
        py.close()
        cpp.close()


def test_cql_convert_decimal_to_integer_null_in_translation_cql08_historian() -> None:
    """`convert <decimal> to Integer` lowers through the same ToInteger macro
    and must yield null end-to-end: CQL 1.5 Table 9-E defines no
    Decimal->Integer/Long conversion (verified 2026-08-20). Use Truncate()
    for explicit truncation."""
    cql = """library TruncConvert version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Trunc: ToInteger(1.9)
define TruncNeg: ToInteger(-1.9)
define ConvertForm: convert 2.7 to Integer
define LongDec: ToLong(12345.678)
define IntOverflow: ToInteger(2147483648.5)
"""
    translated = translate_cql(cql)
    expected = {"Trunc": None, "TruncNeg": None, "ConvertForm": None,
                "LongDec": None, "IntOverflow": None}
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for name, expected_value in expected.items():
            sql = f"SELECT {translated[name].to_sql()}"
            assert py.execute(sql).fetchone()[0] == expected_value, name
            assert cpp.execute(sql).fetchone()[0] == expected_value, name
    finally:
        py.close()
        cpp.close()


def test_cql_patient_context_singleton_value_accessor_cql07_master() -> None:
    """CQL-06 doctrine: the FHIR-to-System `.value` accessor must work on
    every FHIR primitive path, including the patient-context singleton
    (`Patient.birthDate.value`). The retrieve-alias form worked; the context
    singleton lowered to fhirpath_text(_pt.patient_resource, 'birthDate.value')
    which returns empty. _resource_type_for_resource_ref must resolve the
    patient_resource singleton column to the declared context type."""
    cql = """library SingletonValue version '1.0.0'
using FHIR version '4.0.1'
context Patient
define ObsNum: exists ([Observation] O where ToInteger((O.value as FHIR.string).value) > 40)
define Birth: ToDate(Patient.birthDate.value)
define Twin: ToBoolean(Patient.multipleBirthBoolean.value)
"""
    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        parse_cql(cql),
        output_columns={
            "obs_num": "ObsNum",
            "birth": "Birth",
            "twin": "Twin",
        },
    )
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for con in (py, cpp):
            con.execute(
                """
                CREATE TABLE resources (
                    patient_ref VARCHAR,
                    resourceType VARCHAR,
                    id VARCHAR,
                    resource JSON
                )
                """
            )
            con.execute(
                """
                INSERT INTO resources VALUES
                ('p1','Patient','p1','{"resourceType":"Patient","id":"p1","birthDate":"1980-06-15","multipleBirthBoolean":false}'),
                ('p1','Observation','o1','{"resourceType":"Observation","status":"final","valueString":"42"}'),
                ('p1','Observation','o2','{"resourceType":"Observation","status":"final","valueString":"abc"}')
                """
            )
            assert con.execute(sql).fetchone() == ("p1", True, "1980-06-15", False)
    finally:
        py.close()
        cpp.close()


def test_cql_to_quantity_identity_conversion_cql07_historian() -> None:
    """CQL 1.5 Appendix B §ToQuantity (Table 9-E): a Quantity input is the
    identity conversion ("the quantity itself"). Previously every JSON object
    was routed to the Ratio branch and a plain Quantity JSON returned null,
    violating the CQL-06 twin invariant (ConvertsToQuantity accepted it while
    ToQuantity returned null).
    """
    quantity_json = (
        '{"value":5,"unit":"mg","code":"mg","system":"http://unitsofmeasure.org"}'
    )
    canonical = (
        '{"value":5,"unit":"mg","code":"mg","system":"http://unitsofmeasure.org"}'
    )
    expressions = [
        ("SELECT ToQuantity(ToQuantity('5 ''mg'''))", canonical),
        (f"SELECT ToQuantity('{quantity_json}')", canonical),
        ("SELECT ToQuantity(ToQuantity('5 years'))",
         '{"value":5,"unit":"years","code":"years",'
         '"system":"http://unitsofmeasure.org"}'),
        # Ratio input keeps its Table 9-E division semantics.
        ("SELECT ToQuantity(ToRatio('1.0 ''mg'':2.0 ''mg'''))",
         '{"value":0.5,"unit":"1","code":"1",'
         '"system":"http://unitsofmeasure.org"}'),
        # Twin invariant: what ConvertsToQuantity accepts, ToQuantity converts.
        ("SELECT ConvertsToQuantity(ToQuantity('5 ''mg'''))", True),
        # Invalid shapes still return null (no silent fallbacks).
        ('SELECT ToQuantity(\'{"value":5,"unit":"not a unit!"}\')', None),
        ("SELECT ToQuantity('{oops}')", None),
        ('SELECT ToQuantity(\'{"code":"x"}\')', None),
    ]
    py = _python_only_connection()
    cpp = _cpp_connection()
    try:
        for sql, expected in expressions:
            py_result = py.execute(sql).fetchone()[0]
            cpp_result = cpp.execute(sql).fetchone()[0]
            assert py_result == expected, f"PY {sql}: {py_result!r} != {expected!r}"
            assert cpp_result == expected, f"CPP {sql}: {cpp_result!r} != {expected!r}"
    finally:
        py.close()
        cpp.close()


def test_cql_to_quantity_identity_e2e_translation_cql07_historian() -> None:
    """`ToQuantity(<Quantity>)` end-to-end: quantity literals and nested
    ToQuantity calls must survive translation and DuckDB execution as the
    identity conversion on both backends."""
    cql = """library QtyIdentity version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Nested: ToQuantity(ToQuantity('5 ''mg'''))
define Literal: ToQuantity(5 'mg')
"""
    translated = translate_cql(cql)
    py = _python_only_connection()
    cpp = _cpp_connection()
    expected = (
        '{"value":5,"unit":"mg","code":"mg","system":"http://unitsofmeasure.org"}'
    )
    expected_by_define = {
        # The literal path transports the value as a DuckDB DOUBLE (5.0);
        # the nested-call path keeps the exact Decimal text (5).
        "Nested": expected,
        "Literal": expected.replace('"value":5,', '"value":5.0,'),
    }
    try:
        for name, expected_value in expected_by_define.items():
            sql = f"SELECT {translated[name].to_sql()}"
            assert py.execute(sql).fetchone()[0] == expected_value, name
            assert cpp.execute(sql).fetchone()[0] == expected_value, name
    finally:
        py.close()
        cpp.close()


def test_cql_todate_native_only_matches_python_semantics_s32() -> None:
    """The browser/WASM runtime has no Python UDFs: ToDate must be a C++
    scalar with the same spec-aware semantics as the desktop Python UDF.

    Regression: the TS macro fallback was ``CAST(x AS DATE)`` (DATE return
    type), which made generated population SQL fail with
    "Cannot mix values of type DATE and VARCHAR in CASE expression"
    (cms125 dementia-medications CTE).
    """
    from pathlib import Path

    from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import (
        load_extensions,
    )

    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        # ABI-suffixed bundles must be staged under `*.duckdb_extension` (the
        # only suffix DuckDB LOADs), so go through the shared helper rather than
        # LOADing the raw packaged path.
        load_extensions(con)
        cases = [
            ("'2024-01-01'", "2024-01-01"),
            ("'2024-01'", "2024-01"),
            ("'2024'", "2024"),
            ("'2024-02-29'", "2024-02-29"),
            ("'2023-02-29'", None),
            ("'2024-02-30'", None),
            ("'2024-01-01T12:30:00'", "2024-01-01"),
            ("'2024-01-01T12:30:00.123+05:00'", "2024-01-01"),
            ("'2024-01-01T12:30:00+14:01'", None),
            ("'2024-01-01T12:30:00Z'", "2024-01-01"),
            ("'2024-01-01 10:00'", None),
            ("DATE '2024-01-01'", "2024-01-01"),
            ("TIMESTAMP '2024-01-01 10:30:00'", "2024-01-01"),
        ]
        for expr, expected in cases:
            got = con.execute(f"SELECT ToDate({expr})").fetchone()[0]
            assert got == expected, (expr, got, expected)
        assert (
            con.execute("SELECT typeof(ToDate('2024-01-01'))").fetchone()[0]
            == "VARCHAR"
        )

        # The TS macro list must not shadow the C++ function again.
        root = Path(__file__).resolve().parents[5]
        macros_ts = (root / "web/cql-cleanroom/src/lib/cql-macros.ts").read_text()
        assert "MACRO IF NOT EXISTS ToDate(" not in macros_ts
    finally:
        con.close()


class TestExternalReviewB13ToStringQuantityAggregate:
    """B9 follow-up: ToString over inline quantity list-aggregates."""

    def test_tostring_routes_quantity_aggregates_to_quantitytostring(self):
        from fhir4ds.cql import translate_cql
        import duckdb
        from fhir4ds.cql.duckdb import register

        con = duckdb.connect()
        register(con)

        def _run(expr: str):
            res = translate_cql(
                f"library L\ncontext Unfiltered\ndefine T: {expr}"
            )
            v = next(iter(res.values()))
            sql = v.to_sql() if hasattr(v, "to_sql") else str(v)
            return con.execute(f"SELECT ({sql})").fetchone()[0], sql

        value, sql = _run("ToString(Min({5 'mg', 3 'mg'}))")
        assert "QuantityToString" in sql
        assert "ToString(" not in sql.replace("QuantityToString(", "")
        assert value == "3 'mg'"

        value, _ = _run("ToString(Sum({5 'mg', 3 'mg'}))")
        assert value == "8 'mg'"

        # Non-quantity operands keep the generic ToString path.
        _, sql = _run("ToString('Order Quantity')")
        assert "QuantityToString" not in sql
        _, sql = _run("ToString(42)")
        assert "QuantityToString" not in sql


def test_cql_tochars_returns_the_characters_in_order_fhir4_135() -> None:
    """`ToChars` returns every character, IN ORDER and with duplicates.

    CqlTypeOperatorsTest::{StringToChars,EmptyStringToChars,NullToChars} arrived
    with cql-tests #201 (from the cqframework engine's own copy of the suite).
    The operator is in NO published CQL reference (1.5.3/2019May, current 2.0 R2,
    build.fhir.org), so it exists here because the corpus asserts it - see the
    FHIR4-135 entry in fhir4ds/cql/AGENTS.md.

    ORDER AND DUPLICATES ARE THE OPERATOR: `'aab'` -> `{'a','a','b'}`. Rendering
    the characters through a set (`|`, union, any distinct path) would delete
    exactly the content this operator reports, so it is pinned directly.

    Both engines, because ToChars is a SQL MACRO registered on the shared macro
    layer - the desktop Python-fallback connection, the native-loaded connection
    and the browser (generated `cql-macros.ts`) must answer alike.
    """
    library = """library ToChars135 version '1.0.0'
using FHIR version '4.0.1'
context Patient
define Chars: ToChars('abc123')
define Repeated: ToChars('aab')
define Empty: ToChars('')
define NullChars: ToChars(null)
define Unicode: ToChars('a日b')
define Counted: Count(ToChars('aab'))
define FirstChar: First(ToChars('abc'))
define LastChar: Last(ToChars('abc'))
define Indexed: ToChars('abc')[2]
define LengthOf: Length(ToChars('abc'))
define EqualsLiteral: ToChars('abc123') = {'a','b','c','1','2','3'}
define ReversedIsNot: ToChars('aab') = {'a','b','a'}
"""
    expected = {
        "Chars": ["a", "b", "c", "1", "2", "3"],
        "Repeated": ["a", "a", "b"],
        "Empty": [],
        "NullChars": None,
        "Unicode": ["a", "日", "b"],
        "Counted": 3,
        "FirstChar": "a",
        "LastChar": "c",
        "Indexed": "c",
        "LengthOf": 3,
        "EqualsLiteral": True,
        "ReversedIsNot": False,
    }
    translated = translate_cql(library)
    def _assert_engine(label: str, connection) -> None:
        for name, want in expected.items():
            got = connection.execute(f"SELECT {translated[name].to_sql()}").fetchone()[0]
            assert got == want, f"{label} {name}: got {got!r}, expected {want!r}"

    for label, connection in (
        ("python", _python_only_connection()),
        ("native", _cpp_connection()),
    ):
        try:
            _assert_engine(label, connection)
        finally:
            connection.close()
    # Third engine: C++ extensions with no Python UDFs - the browser's world. A
    # macro is the reason this needs nothing engine-specific.
    from .wasm_runtime_helpers import no_python_connection

    with no_python_connection() as no_py:
        _assert_engine("no-python", no_py)


def test_cql_tochars_define_is_stored_as_one_list_value_fhir4_135() -> None:
    """`define C: ToChars('aab')` is ONE row holding the list, like `expand`.

    Consumers of a define reference must not aggregate the CTE's ROWS. Without
    the stored-list marker the define was filed as element rows, so `Count("C")`
    counted rows (1) and `First("C")` read a row, not the character list. The
    literal-list spelling of the same value was already correct, which is what
    made the difference visible.

    Asserted on POPULATION SQL - the surface that materialises the definition
    CTEs. (`translate_cql` returns bare expressions with no WITH clause, so a
    define reference there dangles on the CTE; that is the documented
    expression-surface limitation of CTE-backed defines, not a ToChars issue.)
    """
    from fhir4ds.cql.loader import FHIRDataLoader

    con = _python_only_connection()
    try:
        FHIRDataLoader(con).load_resources([{"resourceType": "Patient", "id": "p1", "active": True}])
        library = parse_cql(
            "library ToCharsDefine135 version '1.0.0'\n"
            "using FHIR version '4.0.1'\n"
            "context Patient\n"
            "define \"C\": ToChars('aab')\n"
            "define \"N\": Count(\"C\")\n"
            'define "F": First("C")\n'
            'define "Eq": "C" = {\'a\',\'a\',\'b\'}\n'
        )
        meta = CQLToSQLTranslator().translate_library(library)
        sql = CQLToSQLTranslator().translate_library_to_population_sql(
            library, output_columns={"C": "C", "N": "N", "F": "F", "Eq": "Eq"}
        )
        row = con.execute(sql).fetchone()
        assert row[1] == ["a", "a", "b"], row
        assert row[2] == 3, f"Count over the define must count ELEMENTS: {row}"
        assert row[3] == "a", row
        assert row[4] is True, row
    finally:
        con.close()
