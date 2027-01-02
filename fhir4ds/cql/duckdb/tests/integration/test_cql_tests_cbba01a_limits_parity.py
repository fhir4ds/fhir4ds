"""Numeric limits at the cql-tests corpus pin cbba01a (upstream #167, #206).

Eight cells of that corpus fail on an engine that computes a Quantity modulo
in the LEFT operand's unit (or not at all for a unitless divisor), that steps
a Quantity past the Decimal range, that raises a Long to a power in binary64,
that expands or sizes a Long interval through a DOUBLE, or that reports an
Integer interval size above the Integer range.  Each test runs on the three
surfaces (C++ only, desktop, Python only), so the two engines answer alike.

The rules, each pinned by its spec text (CQL 2.0 reference):

* Modulo / TruncatedDivide: "When invoked with mixed Integer or Decimal, and
  Quantity arguments, the Integer or Decimal argument will be implicitly
  converted to Quantity"; "When a quantity has no units specified, it is
  treated as a quantity with the default unit ('1')".  FHIR-59659: the
  operands are converted to the divisor's unit, as for division, so the
  remainder carries it (``1.0 'm' mod 30.0 'cm'`` is ``10.0 'cm'``); a
  unitless divisor has no dimension to convert, so ``10.0 'g' mod 3`` keeps
  ``'g'``.  "the right argument is 0, the result is null".
* Predecessor / Successor (22.25 / 22.26): "If the result of the operation
  cannot be represented (i.e. would result in an underflow [overflow]), the
  result is null" - the Quantity value is a Decimal, so the Decimal range
  bounds the step.
* Power (22.21): "If the result of the operation cannot be represented, the
  result is null"; a Decimal holds 28 digits (``(-10^28 + 1) / 10^8`` to
  ``(10^28 - 1) / 10^8``).  The 1.5 ``^(Long, Long) Long`` overload is exact:
  ``2L^62L`` is ``4611686018427387904L``.
* Size (10.18) returns the point type, and the Arithmetic Operators header
  makes an unrepresentable result null: ``Size(Interval[-2147483648,
  2147483647])`` is null, ``Size(Interval[1L, 9223372036854775807L])`` is the
  Long maximum.
* Expand (10.9) on Integer and Long "uses the integer range": an interval of
  size ``per`` that ends past the upper boundary is not contributed, and no
  Long bound passes through binary64.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

LONG_MAX = "9223372036854775807"
LONG_MAX_MINUS_1 = "9223372036854775806"
LONG_MAX_MINUS_2 = "9223372036854775805"


def _translated(expression: str) -> str:
    return translate_cql(f"library T\ncontext Patient\ndefine X: {expression}")["X"].to_sql()


def _one(connection, sql: str):
    return connection.execute(f"SELECT ({sql})").fetchone()[0]


def _quantity(value: object) -> tuple[Decimal, str] | None:
    """A Quantity result as (value, unit), whatever JSON spacing the engine used.

    The value is read from the JSON text exactly (never through a float), so a
    20-digit quotient keeps its digits.
    """
    if value is None:
        return None
    parsed = json.loads(value, parse_float=Decimal, parse_int=Decimal) if isinstance(value, str) else value
    return Decimal(parsed["value"]), parsed["unit"]


def _number(value: object) -> Decimal | None:
    """An Integer, Long or Decimal result as an exact Decimal (Size and Power transport as text)."""
    return None if value is None else Decimal(str(value))


def _intervals(value: object) -> list[tuple[Decimal, ...]]:
    """An expanded list: unit intervals collapse to their point (ExpandIntervalOpenPer2IntervalOverload)."""
    out = []
    # The native scalar returns a LIST (interval JSON texts, bare points), the
    # Python one a JSON list text.
    items = json.loads(value) if isinstance(value, str) else value
    for item in items:
        parsed = json.loads(item) if isinstance(item, str) and item.lstrip().startswith("{") else item
        if not isinstance(parsed, dict):
            out.append((Decimal(str(parsed)),))
        elif parsed["low"] == parsed["high"]:
            out.append((Decimal(str(parsed["low"])),))
        else:
            out.append((Decimal(str(parsed["low"])), Decimal(str(parsed["high"]))))
    return out


# (expression, expected (value, unit) or None)
MODULO_CASES = [
    ("1.0 'm' mod 30.0 'cm'", ("10.0", "cm")),  # Modulo1MBy30CMQuantity
    ("1.0 'kg' mod 300.0 'g'", ("100.0", "g")),  # Modulo1KGBy300GQuantity
    ("10.0 'g' mod 3", ("1.0", "g")),  # Modulo10GBy3Quantity
    ("3.5 'cm' mod 3 'cm'", ("0.5", "cm")),  # ModuloQuantity
    ("10.0 'g' mod 0.0 'g'", None),  # Modulo10By0Quantity
    ("-1.0 'm' mod 30.0 'cm'", ("-10.0", "cm")),  # truncation toward zero
    ("1.0 'm' mod -0.3 'm'", ("0.1", "m")),
    ("0.3 'g' mod 0.1 'g'", ("0.0", "g")),  # exact at the Decimal scale, not 0.09999999999999998
    ("250.0 'cm' mod 1.0 'm'", ("0.5", "m")),  # the divisor's unit, also when it is the larger one
    ("10.0 'g' mod 3.0 'mg'", ("1.0", "mg")),
    ("3 mod 2.0 'g'", None),  # '1' does not convert to 'g'
    ("3 'cm' mod 2", ("1.0", "cm")),  # an integer-authored Quantity and a number
    ("10 'mg' mod 3.5 'g'", ("0.01", "g")),  # -10 / -3.5 truncate toward zero on both sides
    ("-10 'mg' mod 3.5 'g'", ("-0.01", "g")),
    ("10 'mg' mod -3.5 'g'", ("0.01", "g")),
    ("100000000000 'g' mod 7 'g'", ("5.0", "g")),  # 1E+11: past the native 64-bit-unit fallback, exact
]

# (expression, expected (value, unit) or None): a unitless divisor now divides.
DIV_CASES = [
    ("250.0 'cm' div 1.0 'm'", ("2.0", "1")),  # TruncatedDivide250CMBy1MQuantity
    ("7.0 'kg' div 2.0 'g'", ("3500.0", "1")),  # TruncatedDivide7KGBy2GQuantity
    ("10.0 'g' div 0.0 'g'", None),  # TruncatedDivide10GBy0GQuantity
    ("10.0 'g' div 3", ("3.0", "1")),
    ("-10.0 'g' div 3", ("-3.0", "1")),
    ("0.3 'g' div 0.1 'g'", ("3.0", "1")),  # the same exact counts as `mod`: 3 * 0.1 + 0.0 == 0.3
    ("3 'mg' div 10", ("0.0", "1")),
    ("10 div 3 'mg'", None),  # a unitless LEFT operand does not convert to 'mg' (like `3 mod 2.0 'g'`)
]

# (left JSON, right JSON, expected (value, unit) or None): the AUTHORED JSON
# digits, as a resource column carries them. The CQL literal transport
# renders a Quantity value through a float (parser.py `Quantity(value=float(...))`,
# `parse_quantity`), so a literal above 15 significant digits reaches the UDF
# already rounded; the JSON text is passed here without that wrapper.
MODULO_UDF_CASES = [
    ('{"value":123456789012.12345678,"unit":"g"}', '{"value":1,"unit":"g"}', ("0.12345678", "g")),
    ('{"value":12345678901234567890.12345678,"unit":"g"}', '{"value":7,"unit":"g"}', ("1.12345678", "g")),
    ('{"value":99999999999999999999.99999999,"unit":"g"}', '{"value":-7.5,"unit":"g"}', ("2.49999999", "g")),  # negative divisor, exact
    ('{"value":99999999999999999999.99999999,"unit":"g"}', '{"value":3,"unit":"g"}', ("0.99999999", "g")),
    ('{"value":1E+11,"unit":"g"}', '{"value":3,"unit":"g"}', ("1.0", "g")),  # exponent JSON: the double's own digits
    ('{"value":1E+20,"unit":"g"}', '{"value":3,"unit":"g"}', None),  # outside the Decimal range in both engines
    ('{"value":100000000000000000000,"unit":"g"}', '{"value":3,"unit":"g"}', None),
    ('{"value":123456789012.12345678,"unit":"mg"}', '{"value":1.0,"unit":"g"}', ("0.01212346", "g")),  # 0.01212345678 rounded
    ('{"value":12345678901.23456789,"unit":"g"}', '{"value":1,"unit":"mg"}', ("0.56789", "mg")),  # × 1000, exact
    ('{"value":-0.000000005,"unit":"g"}', '{"value":1,"unit":"g"}', ("-0.00000001", "g")),  # half away from zero
]

# (left JSON, right JSON, expected (value, unit) or None)
DIV_UDF_CASES = [
    ('{"value":0.3,"unit":"g"}', '{"value":0.1,"unit":"g"}', ("3", "1")),
    ('{"value":123456789012.12345678,"unit":"g"}', '{"value":1,"unit":"g"}', ("123456789012", "1")),
    ('{"value":10,"unit":"1"}', '{"value":3,"unit":"mg"}', None),
    ('{"value":99999999999999999999.99999999,"unit":"g"}', '{"value":-7.5,"unit":"g"}', ("-13333333333333333333", "1")),
]

# (expression, expected (value, unit) or None)
ORDINAL_CASES = [
    ("predecessor of System.Quantity { value: minimum Decimal, unit: 'cm' }", None),  # PredecessorUnderflowQuantity
    ("successor of System.Quantity { value: maximum Decimal, unit: 'cm' }", None),  # SuccessorOverflowQuantity
    ("predecessor of System.Quantity { value: 1.0, unit: 'cm' }", ("0.9", "cm")),  # control
    ("successor of System.Quantity { value: 1.0, unit: 'cm' }", ("1.1", "cm")),  # control
    ("predecessor of (minimum Decimal)", None),  # the Decimal analogue, PredecessorUnderflowDecimal
    ("successor of (maximum Decimal)", None),  # SuccessorOverflowDecimal
    ("predecessor of (minimum Long)", None),  # PredecessorUnderflowLong
    ("successor of (maximum Long)", None),  # SuccessorOverflowLong
    ("predecessor of (minimum Integer)", None),  # PredecessorUnderflowInteger
    ("successor of (maximum Integer)", None),  # SuccessorOverflowInteger
    ("predecessor of -9223372036854775807L", (Decimal(-9223372036854775808),)),  # PredecessorOfLongAboveMinimum
    ("successor of 9223372036854775806L", (Decimal(LONG_MAX),)),  # SuccessorOfLongBelowMaximum
    ("predecessor of -2147483647", (Decimal(-2147483648),)),  # PredecessorOfIntegerAboveMinimum
]

# (expression, expected exact Decimal or None)
POWER_CASES = [
    ("2L^62L", Decimal("4611686018427387904")),  # Power2LTo62L
    ("2L^4294967297L", None),  # PowerLongExponentOutsideIntegerRange
    ("2L^64L", None),  # PowerLongOverflow
    ("3L^40L", None),  # above the Long maximum
    ("2^31", None),  # PowerIntegerOverflow
    ("(-2)^31", Decimal(-2147483648)),  # PowerNegativeIntegerAtMinimum
    ("2^30", Decimal(1073741824)),  # inside the Integer range
    ("2L^3L", Decimal(8)),  # Power2LTo3L
    ("1^2000000000", Decimal(1)),  # Power1ToLargeExponent
    ("(-1L)^-4294967297L", Decimal("-1")),  # PowerNeg1LToNegativeLongExponent
    ("(-1)^(minimum Integer)", Decimal("1")),  # PowerNeg1ToMinInteger
    ("0L^-4294967297L", None),  # PowerZeroLToNegativeLongExponent
    ("2^-2", Decimal("0.25")),  # Power2ToNeg2
    ("2.0^4.0", Decimal("16.00000000")),  # Power2DTo4D
    ("10.0^20.0", None),  # above the Decimal maximum 99999999999999999999.99999999
    ("Power(2, 2)", Decimal(4)),  # Power2To2, the function form
    ("2.0^40.0", Decimal("1099511627776.00000000")),  # the Decimal overload: representable
    ("Power(2.0, 100.0)", None),  # Power(Decimal, Decimal) above the Decimal range: null
    ("First({2.0}) ^ First({100.0})", Decimal("1.2676506002282294e+30")),  # the Double overload keeps the Double's range
    ("Power(First({2.0}), First({100.0}))", Decimal("1.2676506002282294e+30")),
    ("First({2.0}) ^ First({-2.0})", Decimal("0.25")),
    ("First({-2.0}) ^ First({0.5})", None),  # a complex result is not representable: null
    ("First({0.0}) ^ First({-1.0})", None),  # infinite: null
]

# (expression, expected exact Decimal or None)
WIDTH_CASES = [
    (f"width of Interval[-9223372036854775808L, {LONG_MAX}L]", None),  # 2^64 - 1 is outside the Long point type
    ("width of Interval[-2147483648, 2147483647]", None),  # 2^32 - 1 is outside the Integer point type
    ("width of Interval[1, 3]", Decimal(2)),
    (f"width of Interval[{LONG_MAX_MINUS_1}L, {LONG_MAX}L]", Decimal(1)),  # a Long width that fits
    ("width of Interval[-10, 2147483640]", None),  # an Integer interval of width 2^31 + 4
]

# (expression, expected exact Decimal or None)
SIZE_CASES = [
    ("Size(Interval[-2147483648, 2147483647])", None),  # SizeOfIntegerRangeOverflow
    (f"Size(Interval[1L, {LONG_MAX}L])", Decimal(LONG_MAX)),  # SizeToLongMaximum
    ("Size(Interval[3, 7])", Decimal(5)),  # SizeTest
    ("Size(Interval[3, 8))", Decimal(5)),  # SizeTestEquivalent
    ("Size(Interval[0, 2147483647])", None),  # 2^31 does not fit an Integer
    ("Size(Interval[-2147483648, 2147483646])", None),  # neither does 2^32 - 1
    (f"Size(Interval[-9223372036854775808L, {LONG_MAX}L])", None),  # 2^64 does not fit a Long
    (f"Size(Interval[-9223372036854775808L, -1L])", None),  # neither does 2^63
    ("Size(Interval[-9223372036854775807L, -1L])", Decimal("9223372036854775807")),  # a Long size that fits
]

# (expression, expected list of intervals / points)
EXPAND_CASES = [
    (f"expand {{ Interval[{LONG_MAX_MINUS_2}L, {LONG_MAX}L] }} per 3",
     [(Decimal(LONG_MAX_MINUS_2), Decimal(LONG_MAX))]),  # ExpandLongPer3EndingAtLongMaximum
    ("expand { Interval[2147483640, 2147483647] } per 5", [(2147483640, 2147483644)]),  # ExpandPer5EndingAtIntegerMaximum
    ("expand { Interval[2147483643, 2147483647] } per 5", [(2147483643, 2147483647)]),  # ExpandPer5LastIntervalEndsAtIntegerMaximum
    ("expand { Interval[2147483645, 2147483646] } per 5", []),  # ExpandPerLargerThanRemainingIntegerRange
    ("expand { Interval[-2147483648, -2147483646] } per 2", [(-2147483648, -2147483647)]),  # ExpandPer2StartingAtIntegerMinimum
    (f"expand {{ Interval[{LONG_MAX_MINUS_1}L, {LONG_MAX}L] }} per 3", []),  # two Longs left, per 3
    (f"expand {{ Interval[{LONG_MAX}L, {LONG_MAX}L] }} per 1", [(Decimal(LONG_MAX),)]),
    ("expand { Interval[1L, 7L] } per 3", [(1, 3), (4, 6)]),
    ("expand { Interval[1, 10) } per 2", [(1, 2), (3, 4), (5, 6), (7, 8)]),  # ExpandIntervalOpenPer2
    ("expand Interval[1, 10) per 2", [(1,), (3,), (5,), (7,)]),  # ExpandIntervalOpenPer2IntervalOverload
]

# (SQL, expected) at the UDF level, typed by the engine's own transport.
UDF_CASES = [
    ("SELECT quantityModulo(parse_quantity('%s'), parse_quantity('%s'))" % (a, b), expected)
    for a, b, expected in [
        ('{"value":1.0,"unit":"m"}', '{"value":30.0,"unit":"cm"}', ("10.0", "cm")),
        ('{"value":1.0,"unit":"kg"}', '{"value":300.0,"unit":"g"}', ("100.0", "g")),
        ('{"value":10.0,"unit":"g"}', '{"value":3,"unit":"1"}', ("1.0", "g")),
        ('{"value":10.0,"unit":"g"}', '{"value":0,"unit":"1"}', None),
        ('{"value":10.0,"unit":"g"}', '{"value":3,"unit":"mg"}', ("1.0", "mg")),
        ('{"value":10.0,"unit":"g"}', '{"value":3,"unit":"cm2"}', None),
        ('{"value":0.123456789,"unit":"g"}', '{"value":0.1,"unit":"g"}', ("0.02345679", "g")),
    ]
] + [
    ("SELECT mathPower('%s', '%s')" % (a, b), expected)
    for a, b, expected in [
        ("2.0", "40.0", "1099511627776"),  # the Decimal overload, inside its range
        ("10.0", "20.0", None),  # the Decimal overload at its maximum + 1
    ]
] + [
    ("SELECT mathPower('2', '62')", "4611686018427387904"),
    ("SELECT mathPower('3', '40')", "12157665459056928801"),  # a Decimal holds it; the Long narrowing nulls it
    ("SELECT mathPower('-2', '31')", "-2147483648"),
    ("SELECT mathPower('2', '4294967297')", None),
    ("SELECT mathPower('1', '2000000000')", "1"),
    ("SELECT mathPower('0', '0')", "1"),
    ("SELECT mathPower('-1', '4294967297')", "-1"),
    ("SELECT mathPower('2', '-2')", "0.25"),
    ("SELECT mathPower('2.0', '4.0')", "16"),
    ("SELECT mathPower('10', '19')", "10000000000000000000"),
    ("SELECT mathPower('10', '20')", None),
    ("SELECT mathPower('10.0', '21.0')", None),
    ("SELECT predecessorOf('{\"value\":-99999999999999999999.99999999,\"unit\":\"cm\"}')", None),
    ("SELECT successorOf('{\"value\":99999999999999999999.99999999,\"unit\":\"cm\"}')", None),
    ("SELECT predecessorOf('{\"value\":1.0,\"unit\":\"cm\"}')", "0.9"),
    ("SELECT interval_size('{\"low\":\"-2147483648\",\"high\":\"2147483647\",\"lowClosed\":true,\"highClosed\":true}')", None),
    (f"SELECT interval_size('{{\"low\":\"1\",\"high\":\"{LONG_MAX}\",\"lowClosed\":true,\"highClosed\":true}}')", LONG_MAX),
    ("SELECT interval_size('{\"low\":\"-9223372036854775808\",\"high\":\"9223372036854775807\",\"lowClosed\":true,\"highClosed\":true}')", None),
    ("SELECT interval_size('{\"low\":\"3\",\"high\":\"8\",\"lowClosed\":true,\"highClosed\":false}')", "5"),
]


def _as_decimals(expected):
    return tuple(Decimal(str(item)) for item in expected)


@pytest.mark.parametrize(("expression", "expected"), MODULO_CASES,
                         ids=["m-cm", "kg-g", "g-by-3", "cm-control", "by-zero", "negative", "negative-divisor",
                              "exact-scale", "cm-by-m", "g-by-mg", "number-by-g", "decimal-control",
                              "mg-by-g", "negative-mg-by-g", "mg-by-negative-g", "1e11-exact"])
def test_quantity_modulo_converts_to_the_divisor_unit(connection, expression, expected):
    value = _quantity(_one(connection, _translated(expression)))
    assert value == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("expression", "expected"), DIV_CASES,
                         ids=["cm-by-m", "kg-by-g", "by-zero", "g-by-3", "negative-g-by-3", "exact-scale",
                              "mg-by-10", "number-by-mg"])
def test_quantity_truncated_divide_accepts_a_unitless_divisor(connection, expression, expected):
    value = _quantity(_one(connection, _translated(expression)))
    assert value == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("left", "right", "expected"), MODULO_UDF_CASES,
                         ids=["authored-digits", "authored-20-digits", "decimal-maximum", "decimal-maximum-by-3",
                              "exponent-1e11", "exponent-1e20", "1e20-plain", "converted-authors-digits",
                              "converted-to-smaller-unit", "half-away-from-zero"])
def test_quantity_modulo_reads_the_authored_digits(connection, left, right, expected):
    value = _quantity(_one(connection, f"SELECT quantityModulo('{left}', '{right}')"))
    assert value == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("left", "right", "expected"), DIV_UDF_CASES,
                         ids=["exact-counts", "authored-digits", "unitless-left-by-unit", "decimal-maximum"])
def test_quantity_truncated_divide_at_the_udf_level(connection, left, right, expected):
    value = _quantity(_one(connection, f"SELECT quantityTruncatedDivide('{left}', '{right}')"))
    assert value == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("expression", "expected"), WIDTH_CASES,
                         ids=["long-range-overflow", "integer-range-overflow", "integer-control",
                              "long-control", "integer-2-31-plus-4"])
def test_width_is_null_past_the_point_type_range(connection, expression, expected):
    assert _number(_one(connection, _translated(expression))) == expected


@pytest.mark.parametrize(("expression", "expected"), ORDINAL_CASES,
                         ids=["quantity-minimum", "quantity-maximum", "quantity-control-predecessor",
                              "quantity-control-successor", "decimal-minimum", "decimal-maximum", "long-minimum",
                              "long-maximum", "integer-minimum", "integer-maximum", "long-above-minimum",
                              "long-below-maximum", "integer-above-minimum"])
def test_predecessor_successor_stop_at_the_type_range(connection, expression, expected):
    value = _one(connection, _translated(expression))
    if expected is None:
        assert value is None
        return
    if len(expected) == 2 and isinstance(expected[1], str):
        assert _quantity(value) == (Decimal(expected[0]), expected[1])
    else:
        assert _number(value) == expected[0]


@pytest.mark.parametrize(("expression", "expected"), POWER_CASES,
                         ids=["long-62", "long-exponent-outside-integer", "long-overflow", "long-3-to-40",
                              "integer-overflow", "negative-integer-at-minimum", "integer-in-range", "long-control",
                              "one-large-exponent", "neg-one-large-exponent", "neg-one-min-integer", "zero-negative",
                              "negative-exponent", "decimal", "decimal-above-range", "function-form",
                              "decimal-40", "function-decimal-above-range", "double-above-decimal-range",
                              "double-function-form", "double-control", "double-complex", "double-infinite"])
def test_power_is_exact_and_null_past_the_result_range(connection, expression, expected):
    assert _number(_one(connection, _translated(expression))) == expected


@pytest.mark.parametrize(("expression", "expected"), SIZE_CASES,
                         ids=["integer-range-overflow", "long-maximum", "size-test", "size-equivalent",
                              "integer-2-31", "integer-2-32-minus-1", "long-range-overflow", "long-2-63",
                              "long-size-in-range"])
def test_size_is_null_past_the_point_type_range(connection, expression, expected):
    assert _number(_one(connection, _translated(expression))) == expected


@pytest.mark.parametrize(("expression", "expected"), EXPAND_CASES,
                         ids=["long-maximum", "integer-maximum", "integer-last-full", "integer-too-small",
                              "integer-minimum", "long-two-left", "long-single", "long-control", "open",
                              "open-interval-overload"])
def test_expand_keeps_long_bounds_exact(connection, expression, expected):
    value = _one(connection, _translated(expression))
    assert _intervals(value) == [_as_decimals(interval) for interval in expected]


@pytest.mark.parametrize(("sql", "expected"), UDF_CASES,
                         ids=[f"udf-{index}" for index in range(len(UDF_CASES))])
def test_limits_at_the_udf_level(connection, sql, expected):
    value = connection.execute(sql).fetchone()[0]
    if isinstance(expected, tuple):
        assert _quantity(value) == (Decimal(expected[0]), expected[1])
    elif isinstance(expected, str) and value is not None and str(value).startswith("{"):
        assert Decimal(str(json.loads(value)["value"])) == Decimal(expected)
    else:
        assert (None if value is None else Decimal(str(value))) == (
            None if expected is None else Decimal(str(expected)))
