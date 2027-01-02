"""Quantity arithmetic across ordinary unit pairs, on three surfaces (v0.0.33).

QA-D22-001/002/003/006/010/011, QA-D03-003, REV1A-002/003 and QA-D07-004/005:
the default desktop engine answered null (or a wrong value) wherever the two
operands did not share a unit the flat native table listed by name, and
equivalence rounded in the most granular unit.  Both engines now resolve a
UCUM code to its dimension and an exact factor (``_resolve_ucum_unit`` in
``udf/quantity.py``, ``resolve_ucum_unit`` in ``extensions/cql/src/cql/quantity.cpp``).

The rules, each pinned by its spec text (CQL 1.5 reference):

* §Divide / §Add / §Subtract / §Equal / §Greater: "the dimensions of each
  quantity must be the same, but not necessarily the unit"; a division of
  commensurable units is the dimensionless ``'1'``; §Add: "The unit of the
  result will be the most granular unit of either input".
* §Equivalent: "When comparing quantities with different units, convert to the
  least granular unit", then decimal equivalence at the less precise operand.
* §Modulo / §TruncatedDivide: "If the operands are in different UCUM units,
  they are converted to the divisor's unit"; a converted operand outside the
  Decimal range is null on both engines, at the same step.
* §ConvertQuantity: "implementations that do support unit conversion shall do
  so according to the conversion specified by UCUM": ``a`` = 365.25 d,
  ``mo`` = a/12, ``mm[Hg]`` = 133.322 Pa, ``kcal`` = 4184 J.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from .test_cql_tests_cbba01a_limits_parity import _one, _quantity, _translated  # noqa: F401  (three-surface helpers)
from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

MAX = "99999999999999999999.99999999"

# (expression, expected (value, unit) or None)
DIVIDE_CASES = [
    ("1.0 'g' / 1.0 'ng'", ("1000000000", "1")),  # QA-D22-001: g/ng before
    ("1.0 'kg' / 1.0 't'", ("0.001", "1")),
    ("1.0 'L' / 1.0 'cL'", ("100.0", "1")),
    ("1.0 'd' / 1.0 'ks'", ("86.4", "1")),
    ("1000 'mg' / 1 'g'", ("1.0", "1")),  # the reference engine's example pair
    ("10 'g' div 3 'ng'", ("3333333333", "1")),  # null before
    ("0.0 'kg' div 5.0 't'", ("0", "1")),
    ("1.0 'mm[Hg]' / 0.001 'kPa'", ("133.322", "1")),  # QA-D22-011: 133.322387415 before
    ("12 'cm2' / 3 'cm'", ("4.0", "cm")),  # control: CqlArithmeticFunctionsTest Divide
]

# (expression, expected Boolean)
EQUIVALENT_CASES = [
    ("10 'mm' ~ 2 'cm'", False),  # QA-D22-002: 1 cm is not 2 cm
    ("10 'mm' ~ 3 'cm'", False),
    ("1 'mm' ~ 2 'cm'", False),
    ("10 'mg' ~ 2 'ug'", False),
    ("10 'cm' ~ 2 '[in_i]'", False),
    ("0.049 'cm' ~ 0.5 'mm'", False),  # the larger unit decides: 0.05 is not 0.5
    ("10 'mm' ~ 1 'cm'", True),
    ("1.0 'm' ~ 101 'cm'", True),  # decimal equivalence at precision 0
    ("2.5 'cm' ~ 1 '[in_i]'", True),
    ("1'cm' ~ 0.01'm'", True),  # control: CqlComparisonOperatorsTest EquivEqCM1M01
    ("60 's' ~ 2 'min'", False),  # QA-D22-006: true on the Python engine before
    ("1000 'ms' ~ 2 's'", False),
    ("1 'min' ~ 120 's'", False),
    ("2 'min' ~ 60 's'", False),
    ("60 's' ~ 1 'min'", True),
    ("1 'h' ~ 60 'min'", True),
    ("0.5 'h' ~ 30 'min'", True),
    ("1 'h' ~ 90 'min'", False),
    ("1 'wk' ~ 7 'd'", True),
    ("1 'a' ~ 1 year", True),  # control: CqlComparisonOperatorsTest TestQuantityYearEquivalentA
    ("1 year ~ 365 days", True),  # control
    ("1 month ~ 1 'mo'", True),  # control
    ("1 'cm' ~ 1 'cm'", True),  # control: EquivEqCM1CM1
]

# (expression, expected Boolean or None)
COMPARE_CASES = [
    ("1000000.0 'mg' > 0.001 't'", False),  # QA-D22-003: null before
    ("1000000.0 'mg' >= 1 'g'", True),
    ("5 'mcg' = 5 'mcg'", True),  # a same-code compare outside the old tables
    ("5 't' > 1 't'", True),
    ("1 'wk' = 7 'd'", True),  # control: TestWeekEqualDays
    ("1 'g' > 1 'L'", None),  # different dimensions
    ("1 'ks' = 1000 's'", True),  # a UCUM time unit outside the keyword table compares in the table
    ("1 'yr' = 365 'd'", False),  # 365.25 d
    ("1 month = 1 'ks'", None),  # a calendar keyword against a UCUM unit stays incomparable
]

# (expression, expected (value, unit) or None)
ADD_CASES = [
    ("1.0 'g' + 1.0 'ng'", ("1000000001.0", "ng")),  # QA-D22-003: null before
    ("1.0 'm' - 1.0 'cm'", ("0.99", "m")),
    ("0.3 'week' + 0.1 'year'", ("5.51785714", "week")),  # QA-D22-010: 365.25 d per year
    ("0.1 'mg' + 0.2 'mg'", ("0.3", "mg")),  # control: CqlArithmeticFunctionsTest
    ("-5.5 'cm' + 2 'cm2'", None),  # control: different dimensions
    ("5 'mg' + 5 'cm'", None),
]

# (expression, expected (value, unit) or None)
MODULO_CASES = [
    ("-7.0 'ug' mod 2.0 'ng'", ("0.0", "ng")),  # QA-D22-003: null before
    ("150.0 'mg/dL' mod 1.0 'g/L'", ("0.5", "g/L")),  # QA-D03-003
    ("1.0 'm' mod 30.0 'cm'", ("10.0", "cm")),  # control: Modulo1MBy30CMQuantity
    ("1.0 'kg' mod 300.0 'g'", ("100.0", "g")),  # control
    ("250.0 'cm' div 1.0 'm'", ("2.0", "1")),  # control: TruncatedDivide250CMBy1MQuantity
    ("7.0 'kg' div 2.0 'g'", ("3500.0", "1")),  # control
]

# (expression, expected (value, unit) or None)
CONVERT_CASES = [
    ("convert 1.0 'mg/L' to 'g/L'", ("0.001", "g/L")),  # QA-D03-003: null on desktop before
    ("convert 1.0 'ug/mL' to 'mg/L'", ("1.0", "mg/L")),
    ("convert 1.0 'ng/mL' to 'ug/L'", ("1.0", "ug/L")),
    ("convert 1.0 'ug' to 'mcg'", ("1.0", "mcg")),
    ("convert 1 'kcal' to 'J'", ("4184", "J")),
    ("convert 1 'cm3' to 'mL'", ("1.0", "mL")),
    ("convert 1 'yr' to 'd'", ("365.25", "d")),
    ("convert 1.0 'a' to 'd'", ("365.25", "d")),  # QA-D22-010: 365.2425 natively before
    ("convert 1.0 'mo' to 'd'", ("30.4375", "d")),
    ("convert 100 'degC' to 'K'", ("373.15", "K")),
    ("convert 1.0 'mm[Hg]' to 'Pa'", ("133.322", "Pa")),  # QA-D22-011: 133.322387415 in Python
    ("convert 5 'mg' to 'g'", ("0.005", "g")),  # control: CqlTypeOperatorsTest
    ("convert 5 'mg' to 'cm'", None),  # control
    ("convert 1.0 'g' to 'ng'", ("1000000000", "ng")),
]

# (left JSON, right JSON, expected (value, unit) or None): the AUTHORED digits,
# past the literal transport's float. The Decimal-range rule of a converted
# operand (REV1A-002, QA-D07-005) and of a quotient (REV1A-003, QA-D07-004)
# is the same on both engines.
MODULO_UDF_CASES = [
    ('{"value":9E+18,"unit":"min"}', '{"value":7,"unit":"s"}', None),  # native 1.0 's' before
    ('{"value":-1.2E+19,"unit":"kg"}', '{"value":5,"unit":"g"}', None),  # native 0.0 'g' before
    ('{"value":%s,"unit":"a"}' % MAX, '{"value":1,"unit":"s"}', None),  # native 0.68443048 's' before
    ('{"value":123456789012.12345678,"unit":"mg"}', '{"value":1.0,"unit":"g"}', ("0.01212346", "g")),  # control
]

DIV_UDF_CASES = [
    ('{"value":%s,"unit":"g"}' % MAX, '{"value":0.5,"unit":"g"}', None),  # Python 199999999999999999999.0 before
    ('{"value":%s,"unit":"mg"}' % MAX, '{"value":0.00000001,"unit":"g"}', None),  # Python 1e25 before
    ('{"value":%s,"unit":"g"}' % MAX, '{"value":-7.5,"unit":"g"}', ("-13333333333333333333", "1")),  # control
]


@pytest.mark.parametrize(("expression", "expected"), DIVIDE_CASES, ids=[c[0] for c in DIVIDE_CASES])
def test_divide_converts_commensurable_units(connection, expression, expected):
    assert _quantity(_one(connection, _translated(expression))) == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("expression", "expected"), EQUIVALENT_CASES, ids=[c[0] for c in EQUIVALENT_CASES])
def test_equivalence_converts_to_the_least_granular_unit(connection, expression, expected):
    assert _one(connection, _translated(expression)) is expected


@pytest.mark.parametrize(("expression", "expected"), COMPARE_CASES, ids=[c[0] for c in COMPARE_CASES])
def test_comparison_requires_the_same_dimension_not_the_same_unit(connection, expression, expected):
    assert _one(connection, _translated(expression)) is expected


@pytest.mark.parametrize(("expression", "expected"), ADD_CASES, ids=[c[0] for c in ADD_CASES])
def test_add_and_subtract_convert_to_the_result_unit(connection, expression, expected):
    assert _quantity(_one(connection, _translated(expression))) == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("expression", "expected"), MODULO_CASES, ids=[c[0] for c in MODULO_CASES])
def test_modulo_and_truncated_divide_convert_to_the_divisor_unit(connection, expression, expected):
    assert _quantity(_one(connection, _translated(expression))) == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("expression", "expected"), CONVERT_CASES, ids=[c[0] for c in CONVERT_CASES])
def test_convert_quantity_follows_ucum(connection, expression, expected):
    assert _quantity(_one(connection, _translated(expression))) == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("left", "right", "expected"), MODULO_UDF_CASES, ids=["minutes-by-seconds", "kilograms-by-grams", "years-by-seconds", "control"])
def test_modulo_nulls_a_converted_operand_outside_the_decimal_range(connection, left, right, expected):
    value = _quantity(_one(connection, f"SELECT quantityModulo('{left}', '{right}')"))
    assert value == (None if expected is None else (Decimal(expected[0]), expected[1]))


@pytest.mark.parametrize(("left", "right", "expected"), DIV_UDF_CASES, ids=["by-half", "by-1e-8", "control"])
def test_truncated_divide_nulls_a_quotient_outside_the_decimal_range(connection, left, right, expected):
    value = _quantity(_one(connection, f"SELECT quantityTruncatedDivide('{left}', '{right}')"))
    assert value == (None if expected is None else (Decimal(expected[0]), expected[1]))


# (unit, convertible to) over the UCUM table on both engines: the units the
# flat native table lacked (QA-D03-003) resolve through prefixes and atoms.
UNIT_PAIRS = [
    ("ng", "mg"), ("t", "kg"), ("ks", "s"), ("cL", "L"), ("uL", "mL"), ("mcg", "ug"), ("yr", "d"),
    ("g/L", "mg/L"), ("ug/mL", "mg/L"), ("mcg/mL", "ug/L"), ("ng/mL", "g/L"), ("cm3", "mL"), ("m3", "L"),
    ("kcal", "J"), ("mm[Hg]", "kPa"), ("cm[H2O]", "Pa"), ("[lb_av]", "g"), ("[oz_av]", "g"), ("[in_i]", "cm"),
    ("/min", "/s"), ("{copies}/mL", "10*3/uL"), ("%", "1"),
]


@pytest.mark.parametrize(("source", "target"), UNIT_PAIRS, ids=[f"{a}-to-{b}" for a, b in UNIT_PAIRS])
def test_every_table_unit_converts_and_is_comparable(connection, source, target):
    left = '{"value": 1.0, "unit": "%s"}' % source
    right = '{"value": 1.0, "unit": "%s"}' % target
    assert connection.execute("SELECT Comparable(parse_quantity(?), parse_quantity(?))", [left, right]).fetchone()[0] is True
    converted = _quantity(connection.execute("SELECT quantityConvert(parse_quantity(?), ?)", [left, target]).fetchone()[0])
    assert converted is not None and converted[1] == target
