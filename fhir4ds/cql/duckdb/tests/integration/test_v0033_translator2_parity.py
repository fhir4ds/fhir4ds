"""v0.0.33 translator round (remediation engineer K) — three-surface pins.

Every runtime test here runs on the three surfaces (C++ only, desktop, Python
only), so the two engines answer alike. The rules, each pinned by its spec text:

* Power (CQL 1.5 §6.15 / 2.0 §22.21): "If the result of the operation cannot be
  represented, the result is null"; cql-tests ``Power2ToNeg2`` expects
  ``Power(2, -2) = 0.25`` — a negative exponent yields a fraction for Long
  operands too, never a narrowed integer (QA-D03-002 / REV1B-001).
* In (interval) (§9.11): "comparisons of values are performed with the same
  semantics as specified for the comparison of the point type"; Greater Or
  Equal (§5.6): "if one input has a value for the precision and the other does
  not, the comparison stops and the result is null"; Equal (§5.2):
  ``@2012-01-01 = @2012-01-01T12`` is null. A Date beside DateTime bounds, a
  coarser point beside finer bounds and a value whose precision is only known
  at run time are the point type's three-valued comparison, never a VARCHAR
  ``BETWEEN`` (QA-D03-001, QA-D03-005, QA-D04-002).
* Expand (§9.10): the ``per`` is the point type's Quantity; the one-argument
  form steps by the point type's default unit, and an expansion past the
  engines' 10,000-point cap is refused, never truncated (QA-D07-002,
  QA-D07-003).
* A parameter interval's DateTime bound is written as CQL DateTime text (§1.7
  ``YYYY-MM-DDThh:mm:ss.fff``), never DuckDB's space-separated TIMESTAMP
  spelling (QA-D03-008).
"""

from __future__ import annotations

import decimal
import json
from decimal import Decimal

import pytest

from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

LIB = "library T\ncontext Patient\n"


def _sql(expression: str, preamble: str = "", definitions: str = "") -> str:
    """The SQL of ``define X: <expression>`` (optionally after other definitions)."""
    library = f"{LIB}{preamble}{definitions}define X: {expression}"
    return translate_cql(library)["X"].to_sql()


def _one(con, sql: str, params: list | None = None):
    return con.execute(f"SELECT ({sql})", params or []).fetchone()[0]


def _decimal(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


# --------------------------------------------------------------------------
# QA-D03-002 / REV1B-001 — Long power with a negative exponent
# --------------------------------------------------------------------------

# (expression, expected)
POWER_CASES = [
    ("2L ^ -1L", "0.5"),  # was 1 (TRY_CAST(mathPower(..) AS BIGINT))
    ("2L ^ -2L", "0.25"),  # was 0
    ("(-2L) ^ -2L", "0.25"),  # was 0
    ("Power(2L, -3L)", "0.125"),  # the function form shares the rule
    ("2L ^ 3L", "8"),  # control: a non-negative exponent keeps the Long result
    ("2 ^ -2", "0.25"),  # control: Power2ToNeg2
    ("2 ^ 3", "8"),
]


@pytest.mark.parametrize(("expression", "expected"), POWER_CASES,
                         ids=[f"power-{index}" for index in range(len(POWER_CASES))])
def test_long_power_with_a_negative_exponent_is_a_decimal(connection, expression, expected):
    assert _decimal(_one(connection, _sql(expression))) == Decimal(expected)


@pytest.mark.parametrize(("expression", "target"), [
    ("2L ^ -2L", "DECIMAL(38, 8)"),
    ("Power(2L, -2L)", "DECIMAL(38, 8)"),
    ("2L ^ 2L", "BIGINT"),
    ("2 ^ 2", "INTEGER"),
], ids=["long-negative", "function-long-negative", "long-positive", "integer-positive"])
def test_power_result_type_follows_the_exponent_sign(expression, target):
    assert f"AS {target})" in _sql(expression)


# --------------------------------------------------------------------------
# QA-D03-001 / QA-D03-005 / QA-D04-002 — interval membership on the engine
# --------------------------------------------------------------------------

DATE_PARAMETER = "parameter Lo Date default @2024-01-15\n"
MP_PARAMETER = ('parameter "MP" Interval<DateTime> '
                'default Interval[@2024-01-01T00:00:00.000, @2024-01-02T00:00:00.000]\n')
ENCOUNTER = ('using FHIR version \'4.0.1\'\n'
             'parameter "Measurement Period" Interval<DateTime> '
             'default Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]\n')

# (expression, preamble): every operand lowers to `intervalContains`, never BETWEEN
ENGINE_ROUTED_MEMBERSHIP = [
    # a Date point beside DateTime bounds, either bracket, either keyword
    ("@2024-01-01 in Interval[@2024-01-01T00:00, @2024-01-02T00:00]", ""),
    ("@2024-01-01 in Interval(@2024-01-01T00:00, @2024-01-02T00:00)", ""),
    ("@2024-01-01 included in Interval[@2024-01-01T00:00, @2024-01-02T00:00]", ""),
    ("@2024-01-01 in Interval[@2024-01-01T00:00, @2024-01-02T00:00] and true", ""),
    # a DateTime point beside Date bounds
    ("@2024-01-01T in Interval[@2024-01-01, @2024-01-02]", ""),
    ("@2024-01-01T00:00 in Interval(@2024-01-01, @2024-01-02)", ""),
    # a function-call operand (precision only known at run time)
    ("Date(2024, 1) in Interval[@2024-01-01, @2024-06-30]", ""),
    ("First({@2024-01-01}) in Interval[@2024-01, @2024-06]", ""),
    ("ToDate(@2024-01-01T00:00) in Interval[@2024-01-01T00:00:00.000, @2024-01-02T00:00:00.000]", ""),
    # a typed parameter point (QA-D03-005)
    ("Lo in Interval[@2024-01, @2024-06]", DATE_PARAMETER),
    ("Lo in Interval[@2024-01-01, @2024-06-30]", DATE_PARAMETER),
    ("Lo in Interval[@2024-01-01T00:00, @2024-06-30T00:00]", DATE_PARAMETER),
    ("Lo as Date in Interval[@2024-01, @2024-06]", DATE_PARAMETER),
    ("@2024-01-01 in Interval[Lo, @2024-06]", DATE_PARAMETER),
    # a column operand against a literal interval (QA-D04-002)
    ("[Encounter] E where E.period.start in Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]", ENCOUNTER),
    ("[Encounter] E where E.period.start in Interval(@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]", ENCOUNTER),
    ("[Encounter] E where E.period.start included in Interval[@2026-01-01, @2026-12-31]", ENCOUNTER),
    ("[Patient] P where P.birthDate in Interval[@1950-01-01, @1975-12-31]", ENCOUNTER),
]

# (expression): same precision, or not temporal — the `BETWEEN` fast path stays
FAST_PATH_MEMBERSHIP = [
    "@2024-01-05 in Interval[@2024-01-01, @2024-06-30]",
    "@2024-01-05T10:00:00.000 in Interval[@2024-01-01T00:00:00.000, @2024-06-30T00:00:00.000]",
    "5 in Interval[1, 10]",
    "5.5 in Interval[1.0, 10.0]",
    "'b' in Interval['a', 'c']",
]


@pytest.mark.parametrize(("expression", "preamble"), ENGINE_ROUTED_MEMBERSHIP,
                         ids=[f"routed-{index}" for index in range(len(ENGINE_ROUTED_MEMBERSHIP))])
def test_temporal_membership_lowers_to_the_interval_engine(expression, preamble):
    sql = _sql(expression, preamble)
    assert "intervalContains(" in sql, sql
    assert " BETWEEN " not in sql, sql


@pytest.mark.parametrize("expression", FAST_PATH_MEMBERSHIP,
                         ids=[f"fast-{index}" for index in range(len(FAST_PATH_MEMBERSHIP))])
def test_same_precision_membership_keeps_the_fast_path(expression):
    assert " BETWEEN " in _sql(expression, ENCOUNTER)


def test_age_membership_keeps_its_uncertainty_compare():
    sql = _sql("AgeInYearsAt(@2024) in Interval[18, 64]")
    assert "cqlUncertainCompare(" in sql and "intervalContains(" not in sql


# The engines still compare a coarser point at the bound precision (QA-D04-001,
# J2's kind/precision-correct `intervalContains`; the native half then needs a
# rebuild). Strict: a surface that answers the expected value fails and asks
# for its entry to be removed.
#: case id -> the surfaces still answering the promoted (pre-fix) value.
PENDING_INTERVAL_KIND = {
    "runtime-0": {"cpp_only", "desktop"},  # native half pending rebuild
    "runtime-4": {"cpp_only", "desktop"},  # native half pending rebuild
}

# (expression, expected): CQL §Greater Or Equal — a value with no component for
# the bound's precision is null; a value definitely outside one bound is false.
MEMBERSHIP_VALUES = [
    ("@2024-01-01 in Interval[@2024-01-01T00:00, @2024-01-02T00:00]", None),  # §Equal: @2012-01-01 = @2012-01-01T12 // null
    ("@2024-01-01 in Interval[@2024-01-01, @2024-01-02]", True),  # control: same precision
    ("@2024-01-15T10 in Interval[@2024-01-01T00:00, @2024-01-02T00:00]", False),  # another day: decided
    ("@2024-01-01T12 in Interval[@2024-01-01T00:00, @2024-01-02T00:00]", True),
    ("@2024-01-01 in Interval(@2024-01-01T00:00, @2024-01-02T00:00)", None),
    ("Date(2024, 1) in Interval[@2024-01-01, @2024-06-30]", None),  # a month-precision point
    ("Date(2024, 1, 1) in Interval[@2024-01, @2024-06]", None),  # a day-precision point
]


@pytest.mark.parametrize(("expression", "expected"), MEMBERSHIP_VALUES,
                         ids=[f"runtime-{index}" for index in range(len(MEMBERSHIP_VALUES))])
def test_temporal_membership_values(connection, expression, expected, request):
    surface, case_id = request.node.nodeid.split("[", 1)[1][:-1].split("-", 1)
    result = _one(connection, _sql(expression))
    if surface in PENDING_INTERVAL_KIND.get(case_id, ()):
        if result is expected:
            pytest.fail(f"{surface} answers {case_id} as the spec expects: the interval "
                        f"precision rule landed, remove the surface from PENDING_INTERVAL_KIND")
        pytest.xfail("engine: the point is compared at the bound precision (QA-D04-001 / J2)")
    assert result is expected


# QA-D03-008 / QA-D04-005 — the parameter interval bound is CQL DateTime text
def test_parameter_interval_bound_is_cql_datetime_text():
    sql = _sql('@2024-01-01 in "MP"', MP_PARAMETER)
    assert "'2024-01-01T00:00:00.000'" in sql or "2024-01-01T00:00:00.000" in sql
    assert "'2024-01-01 00:00:00" not in sql
    assert "replace(" in sql


def test_parameter_interval_bound_adds_hours(connection):
    # CQL 1.5 §6.2 Add (DateTime, Quantity): the bound is CQL text the fixed-unit
    # arithmetic accepts (was `2024-01-01 00:00:00.000` → NULL, QA-D04-005).
    sql = _sql('start of "MP" + 5 hours', MP_PARAMETER)
    assert _one(connection, sql) == "2024-01-01T05:00:00"


# --------------------------------------------------------------------------
# QA-D09-001 — arithmetic on an age result is uncertainty-aware
# --------------------------------------------------------------------------

AGE_DEFINE = "define Age: AgeInYearsAt(@2026-01-01)\n"


def test_age_arithmetic_with_a_decimal_operand_is_uncertainty_aware():
    for expression in ("AgeInYearsAt(@2026-01-01) - 5.0", "Age - 5.0",
                       "AgeInYearsAt(@2026-01-01) - (10 / 2)", "Age - (10 / 2)",
                       "Patient.ageInYears() - 5.0", "Patient.ageInYears() * 2.5"):
        sql = _sql(expression, "", AGE_DEFINE)
        assert "cqlUncertain" in sql, (expression, sql)
        assert " AS DOUBLE)" not in sql, (expression, sql)  # the named form was `-(VARCHAR, DECIMAL)`


def test_named_age_keeps_the_inline_lowering():
    # The named reference resolves to its definition, so both forms lower to
    # the same uncertainty-aware helpers (the named form was raw SQL arithmetic
    # on a VARCHAR lookup: `-(VARCHAR, DECIMAL(38,8))`).
    named_sub = _sql("Age - 5", "", AGE_DEFINE)
    named_cmp = _sql("Age - 5 > 60", "", AGE_DEFINE)
    assert "cqlUncertainSubtract(" in named_sub
    assert "cqlUncertainCompare(CAST(cqlUncertainSubtract(" in named_cmp
    assert _sql("Age > 60", "", AGE_DEFINE).startswith("cqlUncertainCompare(")


@pytest.mark.parametrize(("left", "right", "expected"), [
    ("74", "5", "69"),
    ('{"start":73,"end":74,"lowClosed":true,"highClosed":true}', "5",
     '{"start":68,"end":69,"lowClosed":true,"highClosed":true}'),
], ids=["scalar-integer", "uncertainty-integer"])
def test_age_arithmetic_integer_operands(connection, left, right, expected):
    assert _one(connection, "SELECT cqlUncertainSubtract(?, ?)", [left, right]) == expected


# Decimal operands (Integer - Decimal promotes to Decimal, CQL 1.5 §6 Arithmetic
# header) are the engines' pending half (J2: `cqlUncertainAdd/Subtract/Multiply`
# parse integers only; the native engine answers NULL, the Python one raises).
# Strict: the surface that answers the spec value fails and asks for the mark
# to be removed. No `raises=`: the two engines fail with different exceptions.
@pytest.mark.xfail(strict=True,
                   reason="cqlUncertainSubtract parses integers only (ask to J2: Decimal scalars and endpoints)")
@pytest.mark.parametrize(("left", "right", "expected"), [
    ("74", "5.0", "69.0"),
    ('{"start":73,"end":74,"lowClosed":true,"highClosed":true}', "5.0", None),
], ids=["scalar-decimal", "uncertainty-decimal"])
def test_age_arithmetic_decimal_operands(connection, left, right, expected):
    if left.startswith("{"):
        # An uncertainty minus a Decimal is the interval of every endpoint result.
        result = _one(connection, "SELECT cqlUncertainSubtract(?, ?)", [left, right])
        assert json.loads(result)["start"] == 68
    else:
        assert _decimal(_one(connection, "SELECT cqlUncertainSubtract(?, ?)", [left, right])) == Decimal("69")


# --------------------------------------------------------------------------
# QA-D04-004 — FHIRHelpers.ToQuantity builds a real Quantity
# --------------------------------------------------------------------------

def test_system_quantity_instance_with_a_dynamic_value_is_a_quantity(connection):
    # CQL 1.5 §1.9 Quantity `value: Decimal`; the element is a JSON NUMBER.
    library = """library T
context Patient
define function Q(v Decimal):
    System.Quantity { value: v, unit: Coalesce('g', 'mg') }
define X: Q(1.5) >= 1.2 'g'
define Y: Q(1.5).unit
define Z: Quantity { value: ToDecimal('2.5'), unit: 'mg' } >= 2 'mg'
"""
    translated = translate_cql(library)
    assert _one(connection, translated["X"].to_sql()) is True
    assert _one(connection, translated["Y"].to_sql()) == ["g"]  # a navigation
    assert _one(connection, translated["Z"].to_sql()) is True
    sql = translated["X"].to_sql()
    assert "json_object('value', TRY_CAST(" in sql or "json_object('value', CAST(" in sql


def test_quantity_instance_lowering_types_the_value(connection):
    # A value reached through the FHIR text transport (`'1.5'`) is a Decimal, not
    # the string `"value":"1.5"` parse_quantity reads as no value.
    sql = _sql("Quantity { value: ToDecimal('1.5'), unit: 'g' } >= 1.2 'g'")
    assert _one(connection, sql) is True


# --------------------------------------------------------------------------
# QA-D07-002 / QA-D07-003 — expand without `per`, and a numeric `per`
# --------------------------------------------------------------------------

@pytest.mark.parametrize(("expression", "expected"), [
    ("expand({Interval[0, 20]}, 5)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand({Interval[0, 20]}, 5.0)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[0, 20] } per 5", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[@2024-01-01, @2024-01-05] }", [("2024-01-0", day) for day in (1, 2, 3, 4, 5)]),
    ("expand { Interval[1, 10] }", [[n, n] for n in range(1, 11)]),  # cql-tests ExpandInterval
    ("expand { Interval[1, 10) }", [[n, n] for n in range(1, 10)]),  # cql-tests ExpandIntervalOpen
], ids=["per-function-int", "per-function-decimal", "per-keyword", "date-default", "integer-default", "integer-default-open"])
def test_expand_values(connection, expression, expected):
    value = _one(connection, _sql(expression))
    items = json.loads(value) if isinstance(value, str) else value
    if isinstance(items, list) and items and isinstance(items[0], str) and items[0].startswith("{"):
        items = [json.loads(item) for item in items]
    if expected and isinstance(expected[0], tuple) and expected[0] and expected[0][0] == "2024-01-0":
        lows = [item["low"] for item in items]
        assert lows == [f"2024-01-0{day}" for day in (1, 2, 3, 4, 5)]
        assert [item["high"] for item in items] == lows
        return
    pairs = [(item["low"], item["high"]) if isinstance(item, dict) else (item, item) for item in items]
    assert [(int(low), int(high)) for low, high in pairs] == [tuple(pair) for pair in expected]


@pytest.mark.parametrize(("expression", "fragment"), [
    ("expand { Interval[@2020-01-01, @2020-01-05] }", "expand1("),
    ("expand { Interval[@T10, @T12] }", "expand1("),
    ("expand { Interval[0, 9999] }", "generate_series("),  # Integer keeps the exact path
], ids=["date-default", "time-default", "integer-series"])
def test_expand_without_per_follows_the_point_type(expression, fragment):
    # Date/DateTime/Time bounds were cast to INTEGER (NULL); Integer bounds
    # keep the exact-integer series.
    sql = _sql(expression)
    assert fragment in sql
    assert "TRY_CAST(CAST('2020" not in sql


@pytest.mark.parametrize("expression", [
    "expand { Interval[0, 19999999] }",  # 20,000,000 elements, 28 s, +4.3 GB
    "expand { Interval[0, 10001] }",
    "expand { Interval[1.0, 3.0] }",  # Decimal default unit 10^-8
    "expand { Interval[@2020-01-01T00:00:00.000, @2020-01-01T00:00:30.000] }",  # 30,000 ms
    "expand { Interval[@2020-01-01, @2090-01-01] }",  # ~25,500 days
], ids=["integer-20m", "integer-10002", "decimal", "datetime-ms", "date-70y"])
def test_expand_past_the_cap_is_refused_not_truncated(expression):
    with pytest.raises(TranslationError) as info:
        _sql(expression)
    message = str(info.value)
    assert "10000 points" in message and "refused, never truncated" in message
    assert "`per`" in message  # the remedy


# --------------------------------------------------------------------------
# QA-D03-007 — `as` binds tighter than the arithmetic operators
# --------------------------------------------------------------------------

@pytest.mark.parametrize("operator", ["mod", "div", "*", "/"], ids=["mod", "div", "mul", "div-slash"])
def test_as_binds_tighter_than_multiplicative_operators(operator):
    # CQL 1.5 grammar: `expression 'as' typeSpecifier` is a castExpressionTerm,
    # listed before `expression ('*'|'/'|'div'|'mod') expression`.
    parenthesised = _sql(f"(5 'g' as Quantity) {operator} 2 'g'")
    unparenthesised = _sql(f"5 'g' as Quantity {operator} 2 'g'")
    assert unparenthesised == parenthesised


def test_as_binds_tighter_than_addition():
    assert _sql("5 'g' as Quantity + 1 'g'") == _sql("(5 'g' as Quantity) + 1 'g'")


# --------------------------------------------------------------------------
# QA-D04-004 — FHIRHelpers.ToQuantity builds a real Quantity
# --------------------------------------------------------------------------

def test_system_quantity_instance_with_a_dynamic_value_is_a_quantity(connection):
    # CQL 1.5 §1.9 Quantity `value: Decimal`; the element is a JSON NUMBER.
    library = """library T
context Patient
define function Q(v Decimal):
    System.Quantity { value: v, unit: Coalesce('g', 'mg') }
define X: Q(1.5) >= 1.2 'g'
define Y: Q(1.5).unit
define Z: Quantity { value: ToDecimal('2.5'), unit: 'mg' } >= 2 'mg'
"""
    translated = translate_cql(library)
    assert _one(connection, translated["X"].to_sql()) is True
    assert _one(connection, translated["Y"].to_sql()) == ["g"]  # a navigation
    assert _one(connection, translated["Z"].to_sql()) is True
    sql = translated["X"].to_sql()
    assert "json_object('value', TRY_CAST(" in sql or "json_object('value', CAST(" in sql


def test_quantity_instance_lowering_types_the_value(connection):
    # A value reached through the FHIR text transport (`'1.5'`) is a Decimal, not
    # the string `"value":"1.5"` parse_quantity reads as no value.
    sql = _sql("Quantity { value: ToDecimal('1.5'), unit: 'g' } >= 1.2 'g'")
    assert _one(connection, sql) is True


# --------------------------------------------------------------------------
# QA-D07-002 / QA-D07-003 — expand without `per`, and a numeric `per`
# --------------------------------------------------------------------------

@pytest.mark.parametrize(("expression", "expected"), [
    ("expand({Interval[0, 20]}, 5)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand({Interval[0, 20]}, 5.0)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[0, 20] } per 5", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[@2024-01-01, @2024-01-05] }", [("2024-01-0", day) for day in (1, 2, 3, 4, 5)]),
    ("expand { Interval[1, 10] }", [[n, n] for n in range(1, 11)]),  # cql-tests ExpandInterval
    ("expand { Interval[1, 10) }", [[n, n] for n in range(1, 10)]),  # cql-tests ExpandIntervalOpen
], ids=["per-function-int", "per-function-decimal", "per-keyword", "date-default", "integer-default", "integer-default-open"])
def test_expand_values(connection, expression, expected):
    value = _one(connection, _sql(expression))
    items = json.loads(value) if isinstance(value, str) else value
    if isinstance(items, list) and items and isinstance(items[0], str) and items[0].startswith("{"):
        items = [json.loads(item) for item in items]
    if expected and isinstance(expected[0], tuple) and expected[0] and expected[0][0] == "2024-01-0":
        lows = [item["low"] for item in items]
        assert lows == [f"2024-01-0{day}" for day in (1, 2, 3, 4, 5)]
        assert [item["high"] for item in items] == lows
        return
    pairs = [(item["low"], item["high"]) if isinstance(item, dict) else (item, item) for item in items]
    assert [(int(low), int(high)) for low, high in pairs] == [tuple(pair) for pair in expected]


@pytest.mark.parametrize(("expression", "fragment"), [
    ("expand { Interval[@2020-01-01, @2020-01-05] }", "expand1("),
    ("expand { Interval[@T10, @T12] }", "expand1("),
    ("expand { Interval[0, 9999] }", "generate_series("),  # Integer keeps the exact path
], ids=["date-default", "time-default", "integer-series"])
def test_expand_without_per_follows_the_point_type(expression, fragment):
    # Date/DateTime/Time bounds were cast to INTEGER (NULL); Integer bounds
    # keep the exact-integer series.
    sql = _sql(expression)
    assert fragment in sql
    assert "TRY_CAST(CAST('2020" not in sql


@pytest.mark.parametrize("expression", [
    "expand { Interval[0, 19999999] }",  # 20,000,000 elements, 28 s, +4.3 GB
    "expand { Interval[0, 10001] }",
    "expand { Interval[1.0, 3.0] }",  # Decimal default unit 10^-8
    "expand { Interval[@2020-01-01T00:00:00.000, @2020-01-01T00:00:30.000] }",  # 30,000 ms
    "expand { Interval[@2020-01-01, @2090-01-01] }",  # ~25,500 days
], ids=["integer-20m", "integer-10002", "decimal", "datetime-ms", "date-70y"])
def test_expand_past_the_cap_is_refused_not_truncated(expression):
    with pytest.raises(TranslationError) as info:
        _sql(expression)
    message = str(info.value)
    assert "10000 points" in message and "refused, never truncated" in message
    assert "`per`" in message  # the remedy


# --------------------------------------------------------------------------
# QA-D03-007 — `as` binds tighter than the arithmetic operators
# --------------------------------------------------------------------------

@pytest.mark.parametrize("operator", ["mod", "div", "*", "/"], ids=["mod", "div", "mul", "div-slash"])
def test_as_binds_tighter_than_multiplicative_operators(operator):
    # CQL 1.5 grammar: `expression 'as' typeSpecifier` is a castExpressionTerm,
    # listed before `expression ('*'|'/'|'div'|'mod') expression`.
    parenthesised = _sql(f"(5 'g' as Quantity) {operator} 2 'g'")
    unparenthesised = _sql(f"5 'g' as Quantity {operator} 2 'g'")
    assert unparenthesised == parenthesised


def test_as_binds_tighter_than_addition():
    assert _sql("5 'g' as Quantity + 1 'g'") == _sql("(5 'g' as Quantity) + 1 'g'")


# --------------------------------------------------------------------------
# QA-D04-004 — FHIRHelpers.ToQuantity builds a real Quantity
# --------------------------------------------------------------------------

def test_system_quantity_instance_with_a_dynamic_value_is_a_quantity(connection):
    # CQL 1.5 §1.9 Quantity `value: Decimal`; the element is a JSON NUMBER.
    library = """library T
context Patient
define function Q(v Decimal):
    System.Quantity { value: v, unit: Coalesce('g', 'mg') }
define X: Q(1.5) >= 1.2 'g'
define Y: Q(1.5).unit
define Z: Quantity { value: ToDecimal('2.5'), unit: 'mg' } >= 2 'mg'
"""
    translated = translate_cql(library)
    assert _one(connection, translated["X"].to_sql()) is True
    assert _one(connection, translated["Y"].to_sql()) == ["g"]  # a navigation
    assert _one(connection, translated["Z"].to_sql()) is True
    sql = translated["X"].to_sql()
    assert "json_object('value', TRY_CAST(" in sql or "json_object('value', CAST(" in sql


def test_quantity_instance_lowering_types_the_value(connection):
    # A value reached through the FHIR text transport (`'1.5'`) is a Decimal, not
    # the string `"value":"1.5"` parse_quantity reads as no value.
    sql = _sql("Quantity { value: ToDecimal('1.5'), unit: 'g' } >= 1.2 'g'")
    assert _one(connection, sql) is True


# --------------------------------------------------------------------------
# QA-D07-002 / QA-D07-003 — expand without `per`, and a numeric `per`
# --------------------------------------------------------------------------

@pytest.mark.parametrize(("expression", "expected"), [
    ("expand({Interval[0, 20]}, 5)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand({Interval[0, 20]}, 5.0)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[0, 20] } per 5", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[@2024-01-01, @2024-01-05] }", [("2024-01-0", day) for day in (1, 2, 3, 4, 5)]),
    ("expand { Interval[1, 10] }", [[n, n] for n in range(1, 11)]),  # cql-tests ExpandInterval
    ("expand { Interval[1, 10) }", [[n, n] for n in range(1, 10)]),  # cql-tests ExpandIntervalOpen
], ids=["per-function-int", "per-function-decimal", "per-keyword", "date-default", "integer-default", "integer-default-open"])
def test_expand_values(connection, expression, expected):
    value = _one(connection, _sql(expression))
    items = json.loads(value) if isinstance(value, str) else value
    if isinstance(items, list) and items and isinstance(items[0], str) and items[0].startswith("{"):
        items = [json.loads(item) for item in items]
    if expected and isinstance(expected[0], tuple) and expected[0] and expected[0][0] == "2024-01-0":
        lows = [item["low"] for item in items]
        assert lows == [f"2024-01-0{day}" for day in (1, 2, 3, 4, 5)]
        assert [item["high"] for item in items] == lows
        return
    pairs = [(item["low"], item["high"]) if isinstance(item, dict) else (item, item) for item in items]
    assert [(int(low), int(high)) for low, high in pairs] == [tuple(pair) for pair in expected]


@pytest.mark.parametrize(("expression", "fragment"), [
    ("expand { Interval[@2020-01-01, @2020-01-05] }", "expand1("),
    ("expand { Interval[@T10, @T12] }", "expand1("),
    ("expand { Interval[0, 9999] }", "generate_series("),  # Integer keeps the exact path
], ids=["date-default", "time-default", "integer-series"])
def test_expand_without_per_follows_the_point_type(expression, fragment):
    # Date/DateTime/Time bounds were cast to INTEGER (NULL); Integer bounds
    # keep the exact-integer series.
    sql = _sql(expression)
    assert fragment in sql
    assert "TRY_CAST(CAST('2020" not in sql


@pytest.mark.parametrize("expression", [
    "expand { Interval[0, 19999999] }",  # 20,000,000 elements, 28 s, +4.3 GB
    "expand { Interval[0, 10001] }",
    "expand { Interval[1.0, 3.0] }",  # Decimal default unit 10^-8
    "expand { Interval[@2020-01-01T00:00:00.000, @2020-01-01T00:00:30.000] }",  # 30,000 ms
    "expand { Interval[@2020-01-01, @2090-01-01] }",  # ~25,500 days
], ids=["integer-20m", "integer-10002", "decimal", "datetime-ms", "date-70y"])
def test_expand_past_the_cap_is_refused_not_truncated(expression):
    with pytest.raises(TranslationError) as info:
        _sql(expression)
    message = str(info.value)
    assert "10000 points" in message and "refused, never truncated" in message
    assert "`per`" in message  # the remedy


# --------------------------------------------------------------------------
# QA-D03-007 — `as` binds tighter than the arithmetic operators
# --------------------------------------------------------------------------

@pytest.mark.parametrize("operator", ["mod", "div", "*", "/"], ids=["mod", "div", "mul", "div-slash"])
def test_as_binds_tighter_than_multiplicative_operators(operator):
    # CQL 1.5 grammar: `expression 'as' typeSpecifier` is a castExpressionTerm,
    # listed before `expression ('*'|'/'|'div'|'mod') expression`.
    parenthesised = _sql(f"(5 'g' as Quantity) {operator} 2 'g'")
    unparenthesised = _sql(f"5 'g' as Quantity {operator} 2 'g'")
    assert unparenthesised == parenthesised


def test_as_binds_tighter_than_addition():
    assert _sql("5 'g' as Quantity + 1 'g'") == _sql("(5 'g' as Quantity) + 1 'g'")


# --------------------------------------------------------------------------
# QA-D04-004 — FHIRHelpers.ToQuantity builds a real Quantity
# --------------------------------------------------------------------------

def test_system_quantity_instance_with_a_dynamic_value_is_a_quantity(connection):
    # CQL 1.5 §1.9 Quantity `value: Decimal`; the element is a JSON NUMBER.
    library = """library T
context Patient
define function Q(v Decimal):
    System.Quantity { value: v, unit: Coalesce('g', 'mg') }
define X: Q(1.5) >= 1.2 'g'
define Y: Q(1.5).unit
define Z: Quantity { value: ToDecimal('2.5'), unit: 'mg' } >= 2 'mg'
"""
    translated = translate_cql(library)
    assert _one(connection, translated["X"].to_sql()) is True
    assert _one(connection, translated["Y"].to_sql()) == ["g"]  # a navigation
    assert _one(connection, translated["Z"].to_sql()) is True
    sql = translated["X"].to_sql()
    assert "json_object('value', TRY_CAST(" in sql or "json_object('value', CAST(" in sql


def test_quantity_instance_lowering_types_the_value(connection):
    # A value reached through the FHIR text transport (`'1.5'`) is a Decimal, not
    # the string `"value":"1.5"` parse_quantity reads as no value.
    sql = _sql("Quantity { value: ToDecimal('1.5'), unit: 'g' } >= 1.2 'g'")
    assert _one(connection, sql) is True


# --------------------------------------------------------------------------
# QA-D07-002 / QA-D07-003 — expand without `per`, and a numeric `per`
# --------------------------------------------------------------------------

@pytest.mark.parametrize(("expression", "expected"), [
    ("expand({Interval[0, 20]}, 5)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand({Interval[0, 20]}, 5.0)", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[0, 20] } per 5", [[0, 4], [5, 9], [10, 14], [15, 19]]),
    ("expand { Interval[@2024-01-01, @2024-01-05] }", [("2024-01-0", day) for day in (1, 2, 3, 4, 5)]),
    ("expand { Interval[1, 10] }", [[n, n] for n in range(1, 11)]),  # cql-tests ExpandInterval
    ("expand { Interval[1, 10) }", [[n, n] for n in range(1, 10)]),  # cql-tests ExpandIntervalOpen
], ids=["per-function-int", "per-function-decimal", "per-keyword", "date-default", "integer-default", "integer-default-open"])
def test_expand_values(connection, expression, expected):
    value = _one(connection, _sql(expression))
    items = json.loads(value) if isinstance(value, str) else value
    if isinstance(items, list) and items and isinstance(items[0], str) and items[0].startswith("{"):
        items = [json.loads(item) for item in items]
    if expected and isinstance(expected[0], tuple) and expected[0] and expected[0][0] == "2024-01-0":
        lows = [item["low"] for item in items]
        assert lows == [f"2024-01-0{day}" for day in (1, 2, 3, 4, 5)]
        assert [item["high"] for item in items] == lows
        return
    pairs = [(item["low"], item["high"]) if isinstance(item, dict) else (item, item) for item in items]
    assert [(int(low), int(high)) for low, high in pairs] == [tuple(pair) for pair in expected]


@pytest.mark.parametrize(("expression", "fragment"), [
    ("expand { Interval[@2020-01-01, @2020-01-05] }", "expand1("),
    ("expand { Interval[@T10, @T12] }", "expand1("),
    ("expand { Interval[0, 9999] }", "generate_series("),  # Integer keeps the exact path
], ids=["date-default", "time-default", "integer-series"])
def test_expand_without_per_follows_the_point_type(expression, fragment):
    # Date/DateTime/Time bounds were cast to INTEGER (NULL); Integer bounds
    # keep the exact-integer series.
    sql = _sql(expression)
    assert fragment in sql
    assert "TRY_CAST(CAST('2020" not in sql


@pytest.mark.parametrize("expression", [
    "expand { Interval[0, 19999999] }",  # 20,000,000 elements, 28 s, +4.3 GB
    "expand { Interval[0, 10001] }",
    "expand { Interval[1.0, 3.0] }",  # Decimal default unit 10^-8
    "expand { Interval[@2020-01-01T00:00:00.000, @2020-01-01T00:00:30.000] }",  # 30,000 ms
    "expand { Interval[@2020-01-01, @2090-01-01] }",  # ~25,500 days
], ids=["integer-20m", "integer-10002", "decimal", "datetime-ms", "date-70y"])
def test_expand_past_the_cap_is_refused_not_truncated(expression):
    with pytest.raises(TranslationError) as info:
        _sql(expression)
    message = str(info.value)
    assert "10000 points" in message and "refused, never truncated" in message
    assert "`per`" in message  # the remedy


# --------------------------------------------------------------------------
# QA-D03-007 — `as` binds tighter than the arithmetic operators
# --------------------------------------------------------------------------

@pytest.mark.parametrize("operator", ["mod", "div", "*", "/"], ids=["mod", "div", "mul", "div-slash"])
def test_as_binds_tighter_than_multiplicative_operators(operator):
    # CQL 1.5 grammar: `expression 'as' typeSpecifier` is a castExpressionTerm,
    # listed before `expression ('*'|'/'|'div'|'mod') expression`.
    parenthesised = _sql(f"(5 'g' as Quantity) {operator} 2 'g'")
    unparenthesised = _sql(f"5 'g' as Quantity {operator} 2 'g'")
    assert unparenthesised == parenthesised


def test_as_binds_tighter_than_addition():
    assert _sql("5 'g' as Quantity + 1 'g'") == _sql("(5 'g' as Quantity) + 1 'g'")





# --------------------------------------------------------------------------
# QA-D04-004 — FHIRHelpers.ToQuantity on an alias property (the measure idiom)
# --------------------------------------------------------------------------

FHIRHELPERS_LIB = """library T
version '1.0'
using FHIR version '4.0.1'
include FHIRHelpers version '4.4.000' called FHIRHelpers
context Patient
define "MgGeList": [Observation] O where O.code.coding.code = 'mgcode'
  return FHIRHelpers.ToQuantity(O.value) >= 1.2 'mg/dL'
define "MgGeAs": [Observation] O where O.code.coding.code = 'mgcode'
  return O.value as Quantity >= 1.2 'mg/dL'
define "MgLeList": [Observation] O where O.code.coding.code = 'mgcode'
  return FHIRHelpers.ToQuantity(O.value) < 1.0 'mg/dL'
define "WUnit": [Observation] O where O.code.coding.code = 'mgcode'
  return FHIRHelpers.ToQuantity(O.value).unit
"""

MG_OBSERVATION = {
    "resourceType": "Observation", "id": "o-mg", "status": "final",
    "code": {"coding": [{"system": "http://loinc.org", "code": "mgcode"}]},
    "valueQuantity": {"value": 1.5, "unit": "mg/dL", "system": "http://unitsofmeasure.org",
                      "code": "mg/dL"},
}


def test_fhirhelpers_to_quantity_compares_as_a_quantity():
    """The FHIRHelpers 4.4 body is `System.Quantity { value: quantity.value.value, unit: ... }`.

    Its `value` reached `parse_quantity` as the FHIR text `'1.5'`, so the object
    was `{"value":"1.5", ...}` and the Quantity had no value (CQL 1.5 §1.9
    Quantity `value: Decimal`; §5.2 Equal). Runs on the desktop surface with the
    library loader a measure evaluation uses.
    """
    import fhir4ds
    from fhir4ds.cql.loader import FHIRDataLoader
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator import CQLToSQLTranslator

    from fhir4ds.cql.paths import get_resource_path

    fhirhelpers = get_resource_path("cql", "FHIRHelpers.cql")
    con = fhir4ds.create_connection()
    try:
        loader = FHIRDataLoader(con)
        loader.load_resource({"resourceType": "Patient", "id": "p-mg", "gender": "male"})
        loader.load_resource({**MG_OBSERVATION, "subject": {"reference": "Patient/p-mg"}})
        translator = CQLToSQLTranslator(connection=con)
        translator.set_library_loader(
            lambda name: parse_cql(fhirhelpers.read_text()) if name.startswith("FHIRHelpers") else None
        )
        sql = translator.translate_library_to_population_sql(
            library=parse_cql(FHIRHELPERS_LIB),
            output_columns=None,
        )
        row = con.execute(sql).fetchone()
        columns = [column[0] for column in con.description]
    finally:
        con.close()
    values = dict(zip(columns, row))
    assert values["MgGeList"] == values["MgGeAs"] == [True]
    assert values["MgLeList"] == [False]
    assert values["WUnit"] == ["mg/dL"]
