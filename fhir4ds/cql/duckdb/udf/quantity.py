"""
CQL Quantity Arithmetic UDFs

Implements CQL quantity operations with unit-aware calculations:
- parseQuantity(quantity_json) - Parse FHIR Quantity JSON
- quantityValue(quantity_json) - Extract numeric value
- quantityUnit(quantity_json) - Extract unit
- quantityCompare(q1, q2, op) - Unit-aware comparison
- quantityAdd(q1, q2) - Add two quantities with unit conversion
- quantitySubtract(q1, q2) - Subtract two quantities
- quantityConvert(q, target_unit) - Convert to different unit

Quantity format: JSON string {"value": 140, "code": "mm[Hg]", "system": "http://unitsofmeasure.org"}
"""

from __future__ import annotations

import ast as _ast
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import re
import threading
from typing import TYPE_CHECKING

import orjson
from orjson import JSONDecodeError

try:
    from pint.errors import DimensionalityError, RedefinitionError, UndefinedUnitError
except ImportError:
    class DimensionalityError(Exception):
        """Fallback used when pint is unavailable at import time."""

    class RedefinitionError(Exception):
        """Fallback used when pint is unavailable at import time."""

    class UndefinedUnitError(Exception):
        """Fallback used when pint is unavailable at import time."""

if TYPE_CHECKING:
    import duckdb


import logging

_logger = logging.getLogger(__name__)
# Thread-safe singleton for UnitRegistry
_ureg_lock = threading.Lock()
_ureg = None

_CQL_DECIMAL_INTEGER_DIGITS = 30
_CQL_DECIMAL_SCALE = 8
_JSON_NUMBER_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_JSON_VALUE_RE = re.compile(rf'"value"\s*:\s*({_JSON_NUMBER_RE})')

# Mapping from UCUM codes to Pint unit names
# UCUM uses special characters that aren't valid Python identifiers
UCUM_TO_PINT = {
    # Pressure - use abbreviations that pint supports
    "mm[Hg]": "mmHg",
    "cm[H2O]": "cmH2O",
    # Temperature
    "[degF]": "degF",
    "degF": "degF",
    "Cel": "degC",
    # Time - use standard pint abbreviations
    "a": "year",
    "mo": "month",
    "wk": "week",
    "d": "day",
    "h": "hour",
    "min": "minute",
    "s": "second",
    "ms": "millisecond",
    # Length
    "[in_i]": "inch",
    "in": "inch",
    "ft": "foot",
    "[ft_i]": "foot",
    "cm": "centimeter",
    "mm": "millimeter",
    "m": "meter",
    "km": "kilometer",
    # Mass
    "mg": "milligram",
    "g": "gram",
    "kg": "kilogram",
    "ug": "microgram",
    # Volume
    "mL": "milliliter",
    "L": "liter",
    "dL": "deciliter",
    # Concentration - compound units
    "mg/dL": "milligram / deciliter",
    "g/dL": "gram / deciliter",
    "mmol/L": "millimole / liter",
    "ug/mL": "microgram / milliliter",
    "g/cm3": "gram / centimeter ** 3",
    # Dimensionless
    "1": "dimensionless",
}

# Reverse mapping from Pint to UCUM
PINT_TO_UCUM = {
    "millimeter_of_mercury": "mm[Hg]",
    "mmHg": "mm[Hg]",
    "centimeter_of_water": "cm[H2O]",
    "cmH2O": "cm[H2O]",
    "degF": "[degF]",
    "degC": "Cel",
    "year": "a",
    "month": "mo",
    "week": "wk",
    "day": "d",
    "hour": "h",
    "minute": "min",
    "second": "s",
    "millisecond": "ms",
    "inch": "[in_i]",
    "foot": "[ft_i]",
    "millimeter": "mm",
    "centimeter": "cm",
    "meter": "m",
    "kilometer": "km",
    "milligram": "mg",
    "gram": "g",
    "kilogram": "kg",
    "microgram": "ug",
    "milliliter": "mL",
    "liter": "L",
    "deciliter": "dL",
    "dimensionless": "1",
}

_CQL_CALENDAR_DURATION_UNITS = {
    "year",
    "years",
    "month",
    "months",
    "week",
    "weeks",
    "day",
    "days",
    "hour",
    "hours",
    "minute",
    "minutes",
    "second",
    "seconds",
    "millisecond",
    "milliseconds",
}

_CQL_VARIABLE_CALENDAR_UNITS = {
    "year": Decimal("12"),
    "years": Decimal("12"),
    "month": Decimal("1"),
    "months": Decimal("1"),
}

_CQL_EQUIVALENT_DURATION_DAYS = {
    "year": Decimal("365"),
    "years": Decimal("365"),
    "a": Decimal("365"),
    "month": Decimal("30"),
    "months": Decimal("30"),
    "mo": Decimal("30"),
    "week": Decimal("7"),
    "weeks": Decimal("7"),
    "wk": Decimal("7"),
    "day": Decimal("1"),
    "days": Decimal("1"),
    "d": Decimal("1"),
    "hour": Decimal("1") / Decimal("24"),
    "hours": Decimal("1") / Decimal("24"),
    "h": Decimal("1") / Decimal("24"),
    "minute": Decimal("1") / Decimal("1440"),
    "minutes": Decimal("1") / Decimal("1440"),
    "min": Decimal("1") / Decimal("1440"),
    "second": Decimal("1") / Decimal("86400"),
    "seconds": Decimal("1") / Decimal("86400"),
    "s": Decimal("1") / Decimal("86400"),
    "millisecond": Decimal("1") / Decimal("86400000"),
    "milliseconds": Decimal("1") / Decimal("86400000"),
    "ms": Decimal("1") / Decimal("86400000"),
}

_CQL_DEFINITE_DURATION_DAYS = {
    key: value
    for key, value in _CQL_EQUIVALENT_DURATION_DAYS.items()
    if key not in {"year", "years", "a", "month", "months", "mo"}
}

# UCUM year/month codes (distinct from the calendar keywords year/month).
_UCUM_YEAR_MONTH_UNITS = frozenset({"a", "mo"})

_DURATION_NOT_APPLICABLE = object()

# Sentinel for "this is not a cross-unit offset-temperature comparison".
_OFFSET_NOT_APPLICABLE = object()

# UCUM and pint aliases that all refer to offset-temperature units. Used by
# `_compare_offset_temperature` to detect when explicit Cel<->[degF]
# conversion is required (pint refuses with "Ambiguous operation with
# offset unit"). Keys are canonical lowercased UCUM codes / aliases; the
# value is a canonical symbol used in the conversion table below.
_OFFSET_TEMPERATURE_ALIASES = {
    "cel": "Cel",
    "degc": "Cel",
    "degree_celsius": "Cel",
    "celsius": "Cel",
    "[degf]": "[degF]",
    "degf": "[degF]",
    "degree_fahrenheit": "[degF]",
    "fahrenheit": "[degF]",
    "k": "K",
    "kelvin": "K",
}


def _to_kelvin(value: float, unit: str) -> float | None:
    """Convert a temperature value in `unit` to Kelvin."""
    if unit == "Cel":
        return value + 273.15
    if unit == "[degF]":
        return (value - 32.0) * 5.0 / 9.0 + 273.15
    if unit == "K":
        return value
    return None


def _to_celsius(value: float, unit: str) -> float | None:
    """Convert an offset-temperature value to Celsius (the affine pivot)."""
    if unit == "Cel":
        return value
    if unit == "[degF]":
        return (value - 32.0) * 5.0 / 9.0
    if unit == "K":
        return value - 273.15
    return None


def _from_celsius(value: float, unit: str) -> float | None:
    """Convert a Celsius value to an offset-temperature unit."""
    if unit == "Cel":
        return value
    if unit == "[degF]":
        return value * 9.0 / 5.0 + 32.0
    if unit == "K":
        return value + 273.15
    return None


def _convert_offset_temperature(value, from_code: str | None, to_unit: str | None):
    """Convert an offset-temperature value, or report that the pair is not one.

    Returns `_OFFSET_NOT_APPLICABLE` when NEITHER unit is an offset temperature
    (the caller falls through to the pint path), `None` when only one is (an
    incompatible pair, i.e. a null result), and the converted float otherwise.

    Pint refuses offset-temperature conversion entirely ("Ambiguous operation
    with offset unit") — including the SAME-unit case — so CQL §ConvertQuantity
    computes it here. The Celsius pivot mirrors the native C++ to_base/from_base
    special cases exactly (5 '[degF]' -> 'Cel' is -15.0, not the
    -15.000000000000028 a Kelvin round-trip would produce).
    """
    canon_from = _OFFSET_TEMPERATURE_ALIASES.get((from_code or "").strip().lower())
    canon_to = _OFFSET_TEMPERATURE_ALIASES.get((to_unit or "").strip().lower())
    if canon_from is None and canon_to is None:
        return _OFFSET_NOT_APPLICABLE
    if canon_from is None or canon_to is None:
        return None
    if value is None or isinstance(value, (bool, str)):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    celsius = _to_celsius(numeric, canon_from)
    if celsius is None:
        return None
    return _from_celsius(celsius, canon_to)


def _compare_offset_temperature(q1_dict: dict, q2_dict: dict, op: str):
    """Compare two quantities when at least one is an offset-temperature unit.

    Returns `_OFFSET_NOT_APPLICABLE` when neither operand is an offset-
    temperature unit (caller should fall through to the standard pint path),
    or when both operands are in the SAME unit (the standard path handles
    same-unit comparison correctly). Otherwise performs explicit conversion
    to Kelvin and compares magnitudes, returning True/False per `op`.

    Per CQL §Equal/§Equivalent (Quantity), comparison is performed after
    converting to a common unit. Pint refuses cross-unit offset-temperature
    conversion with "Ambiguous operation with offset unit"; the native C++
    quantity.cpp handles this internally, so the Python fallback must too
    or cross-unit temperature comparisons will silently return None.
    """
    code1 = (q1_dict.get("code") or "").strip()
    code2 = (q2_dict.get("code") or "").strip()
    if not code1 or not code2:
        return _OFFSET_NOT_APPLICABLE

    canon1 = _OFFSET_TEMPERATURE_ALIASES.get(code1.lower())
    canon2 = _OFFSET_TEMPERATURE_ALIASES.get(code2.lower())
    if canon1 is None and canon2 is None:
        return _OFFSET_NOT_APPLICABLE
    # Only handle offset-temperature; if only one operand is offset-temperature
    # and the other is not, units are genuinely incompatible -> return None
    # (do not raise; spec requires null for incompatible units).
    if canon1 is None or canon2 is None:
        return None
    # Same unit -> explicit comparison. Pint refuses even same-unit offset
    # comparison (`pint_q2.to(pint_q1.units)` raises "Ambiguous operation
    # with offset unit" for degC/degF), so we cannot fall through to the
    # standard pint path. Compare magnitudes directly.
    if canon1 == canon2:
        v1s = q1_dict.get("value")
        v2s = q2_dict.get("value")
        if v1s is None or v2s is None or isinstance(v1s, (str, bool)) or isinstance(v2s, (str, bool)):
            return None
        try:
            v1 = float(v1s)
            v2 = float(v2s)
        except (TypeError, ValueError):
            return None
    else:
        v1s = q1_dict.get("value")
        v2s = q2_dict.get("value")
        if v1s is None or v2s is None or isinstance(v1s, (str, bool)) or isinstance(v2s, (str, bool)):
            return None
        try:
            k1 = _to_kelvin(float(v1s), canon1)
            k2 = _to_kelvin(float(v2s), canon2)
        except (TypeError, ValueError):
            return None
        if k1 is None or k2 is None:
            return None
        v1 = k1
        v2 = k2

    if op == ">":
        return v1 > v2
    if op == "<":
        return v1 < v2
    if op == ">=":
        return v1 >= v2
    if op == "<=":
        return v1 <= v2
    if op == "==":
        return v1 == v2
    if op == "!=":
        return v1 != v2
    if op in ("~", "!~"):
        # Equivalence uses least-precision operand rounding. For temperatures
        # both operands are typically Decimal-scale; use a tight tolerance
        # consistent with the existing pint-based ~ path.
        tolerance = 1e-8
        if op == "~":
            return abs(v1 - v2) <= tolerance
        return abs(v1 - v2) > tolerance
    return None


def _get_ureg():
    """Lazy-load UnitRegistry (thread-safe singleton) with UCUM aliases."""
    global _ureg
    if _ureg is not None:
        return _ureg

    with _ureg_lock:
        if _ureg is not None:
            return _ureg

        try:
            from pint import UnitRegistry

            # Use default registry which has all standard units
            _ureg = UnitRegistry()

            # Add UCUM-specific aliases
            # Pressure units that pint doesn't have by default
            try:
                _ureg.define("mmHg = millimeter_Hg = 133.322 * pascal")
                _ureg.define("cmH2O = centimeter_H2O = 98.0665 * pascal")
            except RedefinitionError as e:
                _logger.warning("_get_ureg define unit failed: %s", e)  # Units may already exist

        except ImportError:
            _ureg = None

        return _ureg


def _require_ureg():
    """Return the unit registry or raise a clear error if pint is unavailable."""
    ureg = _get_ureg()
    if ureg is None:
        raise ImportError(
            "Quantity UDFs require 'pint' to be installed and importable. "
            "Reinstall fhir4ds-v2 (pip install 'fhir4ds-v2') with its "
            "declared dependencies."
        )
    return ureg


def _is_bare_number_unit(unit: object) -> bool:
    """True for a digit-only unit code such as ``"0"`` (never a UCUM symbol).

    ``"1"`` (unity) is a real unit; every other bare number is not. pint < 0.25
    raised UndefinedUnitError for it, but pint >= 0.25 parses it as a plain
    dimensionless Quantity, which would silently convert the CMS72 fixture
    quirk ``{"value":100,"unit":"0"}`` to any target.
    """
    return (
        isinstance(unit, str)
        and unit.strip() != "1"
        and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", unit.strip()) is not None
    )


def _ucum_to_pint_unit(ucum_code: str) -> str:
    """Convert UCUM code to Pint-compatible unit name."""
    # Check mapping first
    if ucum_code in UCUM_TO_PINT:
        return UCUM_TO_PINT[ucum_code]

    # Handle compound UCUM codes with / (e.g., "mg/dL" not in map)
    if "/" in ucum_code:
        parts = ucum_code.split("/", 1)
        return _ucum_to_pint_unit(parts[0]) + " / " + _ucum_to_pint_unit(parts[1])

    # Handle power notation like "cm2" → "centimeter ** 2"
    m = re.match(r'^([a-zA-Z\[\]]+)(\d+)$', ucum_code)
    if m:
        base = _ucum_to_pint_unit(m.group(1))
        return f"{base} ** {m.group(2)}"

    # Default: assume the code is already a valid Pint unit
    return ucum_code


def _pint_to_ucum_unit(pint_unit_str: str) -> str:
    """Convert Pint unit name back to UCUM code."""
    # Check reverse mapping
    if pint_unit_str in PINT_TO_UCUM:
        return PINT_TO_UCUM[pint_unit_str]

    # Handle compound units like "milligram / deciliter"
    if " / " in pint_unit_str:
        parts = pint_unit_str.split(" / ")
        converted_parts = [_pint_to_ucum_unit(p.strip()) for p in parts]
        return "/".join(converted_parts)

    # Handle power units like "centimeter ** 2" → "cm2"
    if " ** " in pint_unit_str:
        base, exp = pint_unit_str.split(" ** ", 1)
        base_ucum = _pint_to_ucum_unit(base.strip())
        return f"{base_ucum}{exp.strip()}"

    # Default: return as-is
    return pint_unit_str


def _is_valid_quantity_unit(unit: str | None) -> bool:
    if unit is None or unit == "1" or unit in _CQL_CALENDAR_DURATION_UNITS:
        return True
    ureg = _get_ureg()
    if ureg is None:
        return unit in UCUM_TO_PINT
    try:
        ureg(_ucum_to_pint_unit(unit))
        return True
    except (UndefinedUnitError, ValueError, TypeError, AssertionError):
        # pint's internal parser raises bare AssertionError on some malformed
        # unit strings (e.g. the single-codepoint degree-Celsius ``℃`` U+2103).
        # The CQL §ConvertsToQuantity / §ConvertsToRatio / §CanConvertQuantity
        # contracts require returning False for invalid units rather than
        # leaking the assertion through the public UDF surface.
        return False


def _decimal_quantity_value(q_dict: dict) -> Decimal | None:
    try:
        value = q_dict.get("value")
        if value is None:
            return None
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _decimal_equivalence_precision(q_dict: dict) -> int:
    raw_precision = q_dict.get("_precision")
    if isinstance(raw_precision, int) and raw_precision >= 0:
        return raw_precision
    value = _decimal_quantity_value(q_dict)
    if value is None:
        return 0
    normalized = value.normalize()
    return max(0, -normalized.as_tuple().exponent)


def _round_decimal_for_equivalence(value: Decimal, precision: int) -> Decimal:
    quant = Decimal(1).scaleb(-precision)
    return value.quantize(quant, rounding=ROUND_HALF_UP)


def _apply_quantity_compare(
    left: Decimal,
    right: Decimal,
    op: str,
    left_precision: int | None = None,
    right_precision: int | None = None,
) -> bool | None:
    if op == "~":
        precision = min(left_precision or 0, right_precision or 0)
        return (
            _round_decimal_for_equivalence(left, precision)
            == _round_decimal_for_equivalence(right, precision)
        )
    if op == "!~":
        precision = min(left_precision or 0, right_precision or 0)
        return (
            _round_decimal_for_equivalence(left, precision)
            != _round_decimal_for_equivalence(right, precision)
        )
    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    return None


def _quantity_unit(q_dict: dict) -> str:
    """The unit of a parsed quantity, always a str (empty = dimensionless).

    Same rule as native parse_quantity_json(): a non-string `code`/`unit`
    is no unit. A parsed dict may also come straight from a caller, so the
    type is enforced here and not only in `_parse_quantity`."""
    code = q_dict.get("code")
    if isinstance(code, str) and code:
        return code
    unit = q_dict.get("unit")
    if isinstance(unit, str) and unit:
        return unit
    return ""


def _compare_cql_duration_quantities(q1_dict: dict, q2_dict: dict, op: str):
    unit1 = _quantity_unit(q1_dict) or "1"
    unit2 = _quantity_unit(q2_dict) or "1"
    if unit1 not in _CQL_EQUIVALENT_DURATION_DAYS and unit2 not in _CQL_EQUIVALENT_DURATION_DAYS:
        return _DURATION_NOT_APPLICABLE
    if unit1 not in _CQL_EQUIVALENT_DURATION_DAYS or unit2 not in _CQL_EQUIVALENT_DURATION_DAYS:
        return None

    value1 = _decimal_quantity_value(q1_dict)
    value2 = _decimal_quantity_value(q2_dict)
    if value1 is None or value2 is None:
        return None
    precision1 = _decimal_equivalence_precision(q1_dict)
    precision2 = _decimal_equivalence_precision(q2_dict)

    # Exact rational comparison: the day-conversion tables store values as
    # context-rounded Decimals (1/24 rounds at 28 digits), so Decimal
    # arithmetic makes 1 'h' and 60 'min' differ by 1 ulp and equality
    # wrongly returns False. Fractions keep the comparison exact.
    from fractions import Fraction
    from decimal import localcontext

    def _exact_days(value, table, unit):
        # table[unit] is a context-rounded Decimal (1/24 at 28 digits);
        # limit_denominator recovers the exact rational it was rounded
        # from, so 1 'h' and 60 'min' compare exactly equal.
        return Fraction(value) * Fraction(table[unit]).limit_denominator(10**9)

    def _to_decimal(frac):
        with localcontext() as ctx:
            ctx.prec = 60
            return Decimal(frac.numerator) / Decimal(frac.denominator)

    # Calendar year/month pairs (BOTH sides in the year-month family) compare in
    # MONTHS for EVERY operator, including equivalence. The conversion table is
    # month-based for year<->month (1 year = 12 months) and day-based for
    # year/month versus day-and-below (12 * 30 d = 360 d, but 1 year = 365 d), so
    # no single day mapping satisfies both rows. Reading `1 year ~ 12 months` in
    # day space gives 365 vs 360 and answers FALSE; the official fixture
    # CqlComparisonOperatorsTest.xml::TestYearEquivalentMonths pins TRUE, so the
    # calendar pair has to be compared in a month space (12 vs 12).
    #
    # Mirrors extensions/cql/src/cql/quantity.cpp
    # compare_cql_duration_quantities()'s calendar_month_factor() block; keep the
    # two in lockstep (FHIR4-36).
    #
    # The family is deliberately CALENDAR-KEYWORD ONLY (year/years/month/months):
    # admitting UCUM 'a'/'mo' would compare `1 year = 1 'a'` in months as 12 vs
    # 12 and return TRUE, breaking the fixture-pinned EMPTY of
    # TestQuantityYearEqualA / TestQuantityMonthEqualMo ("definite time and
    # calendar units are not comparable"). UCUM year/month equivalence therefore
    # stays on the day-based path below (1 'a' ~ 12 'mo' -> false, 365 vs 360).
    months1 = _CQL_VARIABLE_CALENDAR_UNITS.get(unit1)
    months2 = _CQL_VARIABLE_CALENDAR_UNITS.get(unit2)
    if months1 is not None and months2 is not None:
        # Exact rational month comparison (the same machinery the equality /
        # ordering path already used), now applied to `~` / `!~` as well.
        left = _to_decimal(_exact_days(value1, _CQL_VARIABLE_CALENDAR_UNITS, unit1))
        right = _to_decimal(_exact_days(value2, _CQL_VARIABLE_CALENDAR_UNITS, unit2))
        return _apply_quantity_compare(left, right, op, precision1, precision2)

    if op in ("~", "!~"):
        left = _to_decimal(_exact_days(value1, _CQL_EQUIVALENT_DURATION_DAYS, unit1))
        right = _to_decimal(_exact_days(value2, _CQL_EQUIVALENT_DURATION_DAYS, unit2))
        return _apply_quantity_compare(left, right, op, precision1, precision2)

    if unit1 in _CQL_VARIABLE_CALENDAR_UNITS or unit2 in _CQL_VARIABLE_CALENDAR_UNITS:
        # Exactly one side is a calendar year/month unit by this point (the
        # both-sides case returned above). Calendar and definite durations are
        # not comparable for equality/ordering, so the result is null.
        return None
    if unit1 in _UCUM_YEAR_MONTH_UNITS or unit2 in _UCUM_YEAR_MONTH_UNITS:
        # UCUM 'a'/'mo' are neither definite nor calendar-keyword durations:
        # native definite_duration_day_factor() refuses them, so ordering and
        # equality of such pairs are null (`1 'mo' > 29 days` -> null). The
        # fallback used to raise KeyError here (FHIR4-168).
        return None

    left = _exact_days(value1, _CQL_DEFINITE_DURATION_DAYS, unit1)
    right = _exact_days(value2, _CQL_DEFINITE_DURATION_DAYS, unit2)
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    if op == "==":
        return left == right
    return left != right


def _parse_quantity(value: str | None) -> dict | None:
    """Parse FHIR Quantity JSON to dict."""
    if not value:
        return None
    raw_precision = None
    try:
        match = _JSON_VALUE_RE.search(value)
        if match:
            raw_number = match.group(1)
            raw_precision = len(raw_number.split(".", 1)[1].split("e", 1)[0].split("E", 1)[0].rstrip("0")) if "." in raw_number else 0
    except (TypeError, AttributeError):
        raw_precision = None
    try:
        data = orjson.loads(value)
        if not isinstance(data, dict):
            _logger.warning("_parse_quantity expected object, got %s", type(data).__name__)
            return None
        raw_value = data.get("value")
        quantity_value = raw_value
        if raw_value is not None and (
            isinstance(raw_value, (bool, str))
            or not isinstance(raw_value, (int, float))
        ):
            quantity_value = None
        elif isinstance(quantity_value, int) and not isinstance(quantity_value, bool):
            # CQL §Types/Quantity: structured type Quantity { value Decimal,
            # unit String }. The serialized JSON must always present `value`
            # as Decimal/float, never as Integer. Without this normalization
            # the Python fallback diverges from the native C++ UDF for
            # integer-valued Quantity literals like `5 'mg'` or `1 year`
            # (Python emits `"value":5`, native emits `"value":5.0`).
            # bool is excluded because Python `True`/`False` are subclasses
            # of int; a Boolean `value` is invalid per spec.
            quantity_value = float(quantity_value)

        # Mirrors native parse_quantity_json(): only a STRING `code`, else a
        # STRING `unit`, is a unit. Any other JSON type (an object, a number,
        # a list) reads as "no unit" so the caller normalises it to "1".
        # `CQLListElementEqual` routes any two JSON objects that contain the
        # text "value" and "unit" through quantityCompare — including FHIR
        # resources, whose `code` is a CodeableConcept object. Keeping that
        # object in the unit slot raised `TypeError: unhashable type: 'dict'`
        # in `_compare_cql_duration_quantities` (CMS832, FHIR4-168).
        raw_code = data.get("code")
        raw_unit = data.get("unit")
        if isinstance(raw_code, str):
            code = raw_code
        elif isinstance(raw_unit, str):
            code = raw_unit
        else:
            code = "1"
        result = {
            "value": quantity_value,
            "code": code,
            "system": data.get("system", "http://unitsofmeasure.org"),
        }
        if raw_precision is not None:
            result["_precision"] = raw_precision
        # Preserve the unit field for FHIRPath .unit access
        if isinstance(raw_unit, str):
            result["unit"] = raw_unit
        return result
    except JSONDecodeError as e:
        _logger.warning("_parse_quantity failed: %s", e)
        return None


def _quantity_to_pint(q_dict: dict | None):
    """Convert quantity dict to pint Quantity."""
    value = q_dict.get("value") if q_dict else None
    if (
        not q_dict
        or value is None
        or isinstance(value, (bool, str))
        or not q_dict.get("code")
    ):
        return None

    ureg = _get_ureg()
    if ureg is None:
        return None

    try:
        ucum_code = q_dict["code"]
        if _is_bare_number_unit(ucum_code):
            raise UndefinedUnitError(ucum_code)
        value = float(value)
        pint_unit = _ucum_to_pint_unit(ucum_code)
        parsed_unit = ureg(pint_unit)
        if not hasattr(parsed_unit, "magnitude") or not hasattr(
                parsed_unit, "units"):
            # Digit-only "unit" spellings (e.g. the CMS72 fixture quirk
            # {"value":100,"unit":"0"}) parse in pint as plain numbers,
            # so `value * parsed_unit` would return a bare float/int and
            # every downstream Quantity call (`.to`, `.magnitude`) would
            # raise AttributeError. Treat as unconvertible (AMUX-145
            # phase 0.5 root-cause fix at the source).
            raise UndefinedUnitError(ucum_code)
        return value * parsed_unit
    except (TypeError, ValueError, UndefinedUnitError, AssertionError) as e:
        # AssertionError: pint raises bare asserts for some exotic UCUM
        # spellings (REALISM-F1: MIMIC micro units '#/hpf', '#/lpf', '#/uL')
        # — unconvertible, never a crash.
        _logger.warning("_quantity_to_pint conversion failed: %s", e)
        return None


def _format_quantity(pint_q) -> str | None:
    """Format pint Quantity back to FHIR Quantity JSON."""
    if pint_q is None:
        return None

    try:
        # Get the magnitude and units
        value = float(pint_q.magnitude)
        unit_str = str(pint_q.units)
        code = _pint_to_ucum_unit(unit_str)

        result = {"value": value, "unit": code, "code": code, "system": "http://unitsofmeasure.org"}
        return orjson.dumps(result).decode("utf-8")
    except (TypeError, ValueError, AttributeError) as e:
        _logger.warning("_format_quantity failed: %s", e)
        return None


def _format_quantity_with_code(pint_q, code: str) -> str | None:
    """Format pint Quantity back to FHIR Quantity JSON, preserving the
    provided UCUM ``code`` string verbatim for both ``unit`` and ``code``
    fields.

    CQL Quantity arithmetic preserves the operand unit code as authored
    (CQL §09-b-cqlreference Sum/Subtract; LHS-preservation rule documented
    in ``fhir4ds/cql/AGENTS.md``). Routing the result back through
    :func:`_pint_to_ucum_unit` would normalize case (e.g. ``ml`` -> ``mL``)
    and lose the original authoring, diverging from the C++ extension which
    preserves the input code. Use this helper whenever the original operand
    code is known.
    """
    if pint_q is None:
        return None

    try:
        return _format_quantity_value_with_code(float(pint_q.magnitude), code)
    except (TypeError, ValueError, AttributeError) as e:
        _logger.warning("_format_quantity_with_code failed: %s", e)
        return None


def _format_quantity_value_with_code(value: float, code: str) -> str:
    """Render FHIR Quantity JSON for an already-computed magnitude and unit code."""
    return orjson.dumps(
        {
            "value": float(value),
            "unit": code,
            "code": code,
            "system": "http://unitsofmeasure.org",
        }
    ).decode("utf-8")


def _most_granular_compatible_unit(code1: str, code2: str) -> str | None:
    """Return the smaller compatible UCUM unit for CQL Quantity addition."""
    if code1 == code2:
        return code1

    ureg = _get_ureg()
    if ureg is None:
        return None

    try:
        unit1 = _ucum_to_pint_unit(code1)
        unit2 = _ucum_to_pint_unit(code2)
        q1 = 1 * ureg(unit1)
        q2 = 1 * ureg(unit2)
        q2.to(q1.units)
        base1 = q1.to_base_units()
        base2 = q2.to_base_units()
        if str(base1.units) != str(base2.units):
            return None
        return code1 if abs(float(base1.magnitude)) <= abs(float(base2.magnitude)) else code2
    except (DimensionalityError, UndefinedUnitError, ValueError, AttributeError) as e:
        _logger.warning("_most_granular_compatible_unit failed: %s", e)
        return None


def _is_finite_decimal_value(value) -> bool:
    if isinstance(value, bool):
        return False
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return False
    return decimal_value.is_finite()


def _representable_cql_decimal(value) -> Decimal | None:
    if isinstance(value, bool):
        return None
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not decimal_value.is_finite():
        return None
    if decimal_value.as_tuple().exponent < -_CQL_DECIMAL_SCALE:
        return None
    if decimal_value.is_zero():
        return decimal_value
    integer_digits = decimal_value.copy_abs().adjusted() + 1
    if integer_digits > _CQL_DECIMAL_INTEGER_DIGITS:
        return None
    return decimal_value


def _raw_json_quantity_value_is_representable(value: str) -> bool:
    match = _JSON_VALUE_RE.search(value)
    return match is not None and _representable_cql_decimal(match.group(1)) is not None


def _decimal_json_number(value: Decimal) -> str:
    return format(value, "f")


def is_valid_quantity_object(value) -> bool:
    """Return true when a JSON object has the minimum CQL Quantity shape."""
    quantity_value = value.get("value") if isinstance(value, dict) else None
    if (
        not isinstance(value, dict)
        or quantity_value is None
        or isinstance(quantity_value, (bool, str))
        or _representable_cql_decimal(quantity_value) is None
    ):
        return False
    return _is_valid_quantity_unit(value.get("unit") or value.get("code") or "1")


def _format_cql_quantity(value, unit: str = "1") -> str | None:
    if (
        value is None
        or isinstance(value, bool)
        or not _is_valid_quantity_unit(unit)
    ):
        return None
    decimal_value = _representable_cql_decimal(value)
    if decimal_value is None:
        return None
    return (
        '{"value":'
        + _decimal_json_number(decimal_value)
        + ',"unit":'
        + orjson.dumps(unit).decode("utf-8")
        + ',"code":'
        + orjson.dumps(unit).decode("utf-8")
        + ',"system":"http://unitsofmeasure.org"}'
    )


def _quantity_from_ratio_json(value: str) -> str | None:
    if not _raw_json_quantity_value_is_representable(value):
        return None
    try:
        data = orjson.loads(value)
    except JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    numerator = data.get("numerator")
    denominator = data.get("denominator")
    if not is_valid_quantity_object(numerator) or not is_valid_quantity_object(denominator):
        return None
    return quantityDivide(orjson.dumps(numerator).decode("utf-8"), orjson.dumps(denominator).decode("utf-8"))


def _quantity_identity_from_json(value: str) -> str | None:
    """CQL 1.5 Appendix B §ToQuantity (Table 9-E): Quantity -> Quantity is the
    identity conversion; re-emit the canonical form after shape/unit validation."""
    try:
        data = orjson.loads(value)
    except JSONDecodeError:
        return None
    if not is_valid_quantity_object(data):
        return None
    return _format_cql_quantity(
        data["value"], data.get("unit") or data.get("code") or "1"
    )


# ========================================
# Core Functions
# ========================================


def parseQuantity(quantity_json: str | None) -> str | None:
    """Parse FHIR Quantity JSON and return as JSON string.

    Args:
        quantity_json: JSON string representing a FHIR Quantity

    Returns:
        JSON string with normalized quantity, or None if invalid
    """
    q = _parse_quantity(quantity_json)
    if q is None:
        return None
    public_q = {key: value for key, value in q.items() if key != "_precision"}
    return orjson.dumps(public_q).decode("utf-8")


def quantityValue(quantity_json: str | None) -> float | None:
    """Extract numeric value from a FHIR Quantity.

    Args:
        quantity_json: JSON string representing a FHIR Quantity

    Returns:
        The numeric value or None if invalid
    """
    q = _parse_quantity(quantity_json)
    if not q or q.get("value") is None:
        return None

    try:
        return float(q["value"])
    except (TypeError, ValueError):
        return None


def quantityUnit(quantity_json: str | None) -> str | None:
    """Extract unit from a FHIR Quantity.

    Args:
        quantity_json: JSON string representing a FHIR Quantity

    Returns:
        The unit code or None if invalid
    """
    q = _parse_quantity(quantity_json)
    if not q:
        return None
    return q.get("code")


# Canonical UCUM symbol set for structural same-code validity. Mirrors the
# native conversion-table keys in
# extensions/cql/src/include/shared/ucum_units.hpp (85 entries) plus 'l'
# (liter) and 'G' (gauss), which are valid UCUM symbols without a local
# conversion factor. Keep in lockstep with the C++ is_known_ucum_symbol().
_UCUM_VALIDITY_SYMBOLS = frozenset({
    "%", "[ft_i]", "[in_i]", "[lb_av]", "[oz_av]", "cm", "cm2", "d", "g", "h",
    "kg", "km", "m", "m2", "mg", "min", "mm", "ms", "s", "ug", "wk",
    "Cel", "K", "L", "Pa", "[degF]", "cmH2O", "cm[H2O]", "degF", "dL",
    "day", "days", "foot", "ft", "g/dL", "hour", "hours", "in", "inch",
    "kPa", "lb", "mL", "mg/dL", "millisecond", "milliseconds", "minute",
    "minutes", "mmHg", "mm[Hg]", "mmol/L", "mo", "month", "months", "oz",
    "second", "seconds", "uL", "ug/mL", "week", "weeks", "year", "years",
    "a", "'cm'", "'m'", "'mm'", "'km'", "'kg'", "'g'", "'[ft_i]'",
    "'[in_i]'", "'[lb_av]'", "'[oz_av]'", "/min", "l", "G",
    # Quoted UCUM spellings the shared table lists as their own entries.
    "'ms'", "'s'", "'min'", "'h'", "'d'", "'wk'", "'mg'", "'ug'", "'m2'", "'cm2'",
})

# UCUM case-sensitive metric prefixes (single-char, plus two-char 'da').
_UCUM_METRIC_PREFIX_CHARS = frozenset("YZEPTGMkhdcunpfazy")


def _is_valid_ucum_atom(atom: str) -> bool:
    """Structural validity of a separator-free, annotation-free UCUM term.

    Mirrors the native is_valid_ucum_atom(): power-of-ten terms ('10*3',
    '10^-6'), known symbols, or a metric prefix applied to a known symbol
    ('Mg', 'ML', 'dag'). A bare prefix ('M') or unknown code ('xyz') is
    invalid.
    """
    if len(atom) > 3 and atom[:2] == "10" and atom[2] in "*^":
        digits = atom[3:]
        stripped = digits.lstrip("+-")
        if stripped and stripped.isdigit():
            return True
    if atom in _UCUM_VALIDITY_SYMBOLS:
        return True
    # Exponent-suffixed symbols ('m2', 'cm3'): a known symbol plus one
    # trailing exponent digit (1-9) is a valid UCUM atom.
    if len(atom) > 1 and atom[-1] in "123456789" and atom[:-1] in _UCUM_VALIDITY_SYMBOLS:
        return True
    if len(atom) > 2 and atom.startswith("da") and atom[2:] in _UCUM_VALIDITY_SYMBOLS:
        return True
    if (
        len(atom) > 1
        and atom[0] in _UCUM_METRIC_PREFIX_CHARS
        and atom[1:] in _UCUM_VALIDITY_SYMBOLS
    ):
        return True
    return False


def _same_code_unit_valid_for_compare(unit: str | None) -> bool:
    """Mirror of the native C++ ``same_code_unit_valid_for_compare`` guard.

    CQL 1.5 §Equal (Quantity): operating on quantities with invalid units
    yields null. Identical unit codes may compare by value only when the
    unit is valid — a known UCUM/calendar unit, a UCUM annotation
    ('{dose}', '[pH]'), an annotated known unit ('mm[Hg]' -> 'mm'), or a
    compound of valid components ('mg/m2'). Bare unknown codes ('xyz') are
    invalid. Keeps the Python fallback in lockstep with the native
    quantity_compare() same-code fast path.
    """
    if unit is None or unit == "1" or unit in _CQL_CALENDAR_DURATION_UNITS:
        return True
    # A unit the conversion table lists WHOLE is valid before any component
    # split — native checks is_valid_quantity_unit(unit) first. '/min' (heart
    # rate) is a table unit that begins with a separator; the component walk
    # below would reject its empty leading component and null every
    # `Observation.value < 50 '/min'` (CMS145, FHIR4-168).
    if unit in UCUM_TO_PINT or unit in _UCUM_VALIDITY_SYMBOLS:
        return True
    core = ""
    i = 0
    while i < len(unit):
        c = unit[i]
        if c in "{[":
            closer = "}" if c == "{" else "]"
            close = unit.find(closer, i + 1)
            if close == -1:
                return False  # unterminated annotation
            i = close + 1
            continue
        core += c
        i += 1
    if not core:
        return True  # pure annotation ('{dose}', '[pH]')
    # Structural UCUM grammar, not pint: metric-prefixed symbols ('Mg',
    # 'ML') and power-of-ten terms ('10*3/uL') are valid UCUM that pint
    # cannot reliably judge, while invalid bare prefixes ('M') must not be
    # rescued by pint's case-insensitive parsing. Mirrors the native
    # same_code_unit_valid_for_compare() atom check.
    seps = "/."
    if not any(s in core for s in seps):
        return _is_valid_ucum_atom(core)
    # A separator directly after a stripped annotation ('{copies}/mL' ->
    # core '/mL') leaves an EMPTY first component — annotations are valid
    # UCUM components, so empty components are accepted when the original
    # unit carried an annotation (CMS314 viral-load '{copies}/mL'
    # comparisons nulled out entirely).
    had_annotation = ("{" in unit) or ("[" in unit)
    component = ""
    for i, ch in enumerate(core):
        if ch in seps:
            if component:
                if not _same_code_unit_valid_for_compare(component):
                    return False
            elif not had_annotation:
                return False
            component = ""
        else:
            component += ch
    if component:
        return _same_code_unit_valid_for_compare(component)
    return had_annotation


def quantityCompare(q1_json: str | None, q2_json: str | None, op: str) -> bool | None:
    """Compare two quantities with unit-aware comparison.

    Supports operators: >, <, >=, <=, ==, !=, ~, !~

    Args:
        q1_json: First quantity as JSON string
        q2_json: Second quantity as JSON string
        op: Comparison operator

    Returns:
        bool result, or None if units are incompatible
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)

    if not q1_dict or not q2_dict:
        return None

    duration_result = _compare_cql_duration_quantities(q1_dict, q2_dict, op)
    if duration_result is not _DURATION_NOT_APPLICABLE:
        return duration_result

    # CQL §Equal/§Equivalent (Quantity): comparison is performed after
    # converting to a common unit. Offset-temperature units (Cel/[degF])
    # require non-linear conversion (degF = degC * 9/5 + 32) which pint
    # refuses with "Ambiguous operation with offset unit". The native C++
    # quantity.cpp handles this internally; the Python fallback must do the
    # same so cross-unit temperature comparisons return correct True/False
    # instead of None.
    offset_result = _compare_offset_temperature(q1_dict, q2_dict, op)
    if offset_result is not _OFFSET_NOT_APPLICABLE:
        return offset_result

    # CQL 1.5 §Equal (Quantity): identical unit codes compare by value only
    # when the unit is valid; unknown UCUM codes ('xyz') yield null. This
    # mirrors the native quantity_compare() same-code fast path including
    # annotation ('{dose}') and compound ('mg/m2') units that pint cannot
    # resolve directly.
    code1 = q1_dict.get("code") or "1"
    code2 = q2_dict.get("code") or "1"
    if code1 == code2 and _same_code_unit_valid_for_compare(code1):
        # A null value on either side makes the comparison NULL (CQL §Equal
        # null propagation). This also guards non-Quantity JSON (e.g.
        # Concept JSON {"codes": [...]} re-serialized by parse_quantity with
        # value=None, code='1' on BOTH sides) against a float(None)
        # TypeError crash (CQL-21-F01); the surrounding COALESCE then falls
        # through to the Concept-equality arm, matching the native engine.
        raw_v1 = q1_dict.get("value")
        raw_v2 = q2_dict.get("value")
        if raw_v1 is None or raw_v2 is None:
            return None
        v1 = float(raw_v1)
        v2 = float(raw_v2)
        if op == ">":
            return v1 > v2
        if op == "<":
            return v1 < v2
        if op == ">=":
            return v1 >= v2
        if op == "<=":
            return v1 <= v2
        if op == "==":
            return v1 == v2
        if op == "!=":
            return v1 != v2
        if op in ("~", "!~"):
            return _apply_quantity_compare(
                Decimal(str(v1)),
                Decimal(str(v2)),
                op,
                _decimal_equivalence_precision(q1_dict),
                _decimal_equivalence_precision(q2_dict),
            )
    elif code1 == code2:
        # Identical but INVALID unit codes must not be rescued by pint's
        # case-insensitive parsing (it accepts the bare prefix 'M'); the
        # native same-code path returns null here.
        return None

    pint_q1 = _quantity_to_pint(q1_dict)
    pint_q2 = _quantity_to_pint(q2_dict)

    if pint_q1 is None or pint_q2 is None:
        return None

    try:
        # Try to convert to same units for comparison
        pint_q2_converted = pint_q2.to(pint_q1.units)
    except (DimensionalityError, UndefinedUnitError, ValueError) as e:
        _logger.warning("UDF quantityCompare unit conversion failed: %s", e)
        return None

    v1 = pint_q1.magnitude
    v2 = pint_q2_converted.magnitude
    precision1 = _decimal_equivalence_precision(q1_dict)
    precision2 = _decimal_equivalence_precision(q2_dict)

    if op == ">":
        return v1 > v2
    elif op == "<":
        return v1 < v2
    elif op == ">=":
        return v1 >= v2
    elif op == "<=":
        return v1 <= v2
    elif op == "==":
        return v1 == v2
    elif op == "!=":
        return v1 != v2
    elif op == "~":
        return _apply_quantity_compare(Decimal(str(v1)), Decimal(str(v2)), op, precision1, precision2)
    elif op == "!~":
        return _apply_quantity_compare(Decimal(str(v1)), Decimal(str(v2)), op, precision1, precision2)
    else:
        return None


#: The CQL Decimal maximum 99999999999999999999.99999999 in 1e-8 units.
_CQL_DECIMAL_MAX_UNITS = 10**28 - 1

#: The CQL Decimal implementation scale (DECIMAL(38,8); CQL-01 doctrine). Quantity
#: arithmetic results are quantized to it, matching the C++ `at_cql_decimal_scale`.
_QUANTITY_DECIMAL_SCALE = Decimal("1e-8")


def _exact_decimal_sum(first: float, second: float) -> Decimal | None:
    """Exact Decimal sum of two already-converted magnitudes (FHIR4-135).

    Subtraction calls this with a NEGATED second magnitude, so one helper covers
    both operators.

    ``Decimal(str(x))`` is the shortest round-trip text of the binary64 value,
    i.e. the decimal the author wrote (``0.1``, not its 17-digit expansion), so
    the sum is exact: ``0.1 'mg' + 0.2 'mg'`` is ``0.3 'mg'``, not
    ``0.30000000000000004 'mg'``. The result is quantized to the CQL Decimal
    scale so the Python authority and the C++ extension answer the same value
    (the C++ implementation has no decimal text to add and quantizes the
    binary64 sum instead).
    """
    try:
        exact = Decimal(str(first)) + Decimal(str(second))
    except (InvalidOperation, ValueError, TypeError) as e:  # pragma: no cover - defensive
        _logger.warning("quantity exact decimal sum failed: %s", e)
        return None
    try:
        return exact.quantize(_QUANTITY_DECIMAL_SCALE, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        # Magnitude beyond DECIMAL(38,8); the exact sum is still the best answer.
        return exact


def quantityAdd(q1_json: str | None, q2_json: str | None) -> str | None:
    """Add two quantities with unit conversion.

    Args:
        q1_json: First quantity as JSON string
        q2_json: Second quantity as JSON string

    Returns:
        JSON string of resulting quantity, or None if incompatible units
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)

    if not q1_dict or not q2_dict:
        return None

    pint_q1 = _quantity_to_pint(q1_dict)
    pint_q2 = _quantity_to_pint(q2_dict)

    if pint_q1 is None or pint_q2 is None:
        return None

    try:
        code1 = q1_dict.get("code") or "1"
        code2 = q2_dict.get("code") or "1"
        result_code = _most_granular_compatible_unit(code1, code2)
        if result_code is None:
            return None
        result_unit = _ucum_to_pint_unit(result_code)
        # FHIR4-135: sum the CONVERTED magnitudes as Decimals, not as the
        # binary64 pair pint returns. A Quantity's value is a CQL Decimal
        # (§Quantity: "value Decimal"), and 0.1 + 0.2 in binary64 is
        # 0.30000000000000004, so `0.1 'mg' + 0.2 'mg' = 0.3 'mg'` was FALSE.
        # pint still performs the unit conversion (including the affine
        # temperature units, which a plain factor cannot express); only the
        # ADDITION moves to Decimal, where an 8-digit-scale sum is exact.
        exact = _exact_decimal_sum(
            pint_q1.to(result_unit).magnitude, pint_q2.to(result_unit).magnitude
        )
        if exact is None:
            return None
        # Preserve the original result unit code (CQL §09-b Sum preserves
        # LHS or most-granular unit; pint round-trip would normalize case).
        return _format_quantity_value_with_code(float(exact), result_code)
    except (DimensionalityError, UndefinedUnitError, ValueError) as e:
        _logger.warning("UDF quantityAdd failed: %s", e)
        return None


def quantitySubtract(q1_json: str | None, q2_json: str | None) -> str | None:
    """Subtract two quantities with unit conversion.

    Args:
        q1_json: First quantity as JSON string
        q2_json: Second quantity as JSON string

    Returns:
        JSON string of resulting quantity, or None if incompatible units
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)

    if not q1_dict or not q2_dict:
        return None

    pint_q1 = _quantity_to_pint(q1_dict)
    pint_q2 = _quantity_to_pint(q2_dict)

    if pint_q1 is None or pint_q2 is None:
        return None

    try:
        # Convert q2 to q1's units and subtract
        pint_q2_converted = pint_q2.to(pint_q1.units)
        # FHIR4-135: exact Decimal difference, mirroring quantityAdd (a
        # Quantity value is a CQL Decimal, so `0.3 'mg' - 0.2 'mg'` must be
        # exactly 0.1 'mg' rather than 0.09999999999999998).
        exact = _exact_decimal_sum(pint_q1.magnitude, -pint_q2_converted.magnitude)
        if exact is None:
            return None
        # Preserve the original LHS unit code (CQL §09-b Subtract preserves
        # LHS unit; pint round-trip would normalize case).
        lhs_code = q1_dict.get("code") or "1"
        return _format_quantity_value_with_code(float(exact), lhs_code)
    except (DimensionalityError, UndefinedUnitError, ValueError) as e:
        _logger.warning("UDF quantitySubtract failed: %s", e)
        return None


def quantityConvert(q_json: str | None, target_unit: str | None) -> str | None:
    """Convert a quantity to a different unit.

    Args:
        q_json: Quantity as JSON string
        target_unit: Target unit code

    Returns:
        JSON string of converted quantity, or None if conversion not possible

    Null-safe on BOTH arguments (FHIR4-94).  This UDF is registered with
    ``null_handling="special"``, so DuckDB hands NULLs straight through — a null
    target unit used to reach ``_ucum_to_pint_unit`` and raise
    ``TypeError: argument of type 'NoneType' is not iterable``, surfacing as a
    DuckDB ``InvalidInputException``.  CQL 1.5 Appendix B §ConvertQuantity says
    "If the unit is not specified ... the result is null", so a null unit is a
    conversion-not-possible and answers None like every other failure in here.
    """
    if q_json is None or target_unit is None:
        return None
    q_dict = _parse_quantity(q_json)

    if not q_dict:
        return None

    # Offset temperatures are affine: pint refuses them outright ("Ambiguous
    # operation with offset unit", even same-unit), while the native C++
    # quantity_convert answers them. With the Python UDF as the desktop
    # authority (FHIR4-79) this must be handled here, before the pint path.
    offset_value = _convert_offset_temperature(
        q_dict.get("value"), q_dict.get("code"), target_unit
    )
    if offset_value is not _OFFSET_NOT_APPLICABLE:
        if offset_value is None:
            return None
        return _format_quantity_value_with_code(offset_value, target_unit)

    pint_q = _quantity_to_pint(q_dict)

    if pint_q is None:
        return None

    if _is_bare_number_unit(target_unit):
        # Not a UCUM symbol: the specified "units not comparable" null.
        return None

    ureg = _get_ureg()
    if ureg is None:
        return None

    try:
        target_pint_unit = _ucum_to_pint_unit(target_unit)
        result = pint_q.to(ureg(target_pint_unit))
        # Preserve the authored target-unit code verbatim. Routing the result
        # back through _pint_to_ucum_unit would invent a spelling for units
        # the reverse table does not name (pint renders '1/uL' as
        # '1 / microliter', so a round-trip returned code '1/microliter'),
        # and the native quantity_convert emits target_unit verbatim too.
        return _format_quantity_with_code(result, target_unit)
    except (DimensionalityError, UndefinedUnitError) as e:
        # CQL 1.5 Appendix B §ConvertQuantity: "If the units are not
        # comparable, the result is null" — an incommensurable or unknown
        # target unit is the SPECIFIED null result, not a failure, so it must
        # not be logged at WARNING. Callers legitimately probe candidate
        # targets: fhir4ds/dedup/values.py walks nine canonical units per
        # quantity, and one fhir4px dedup run therefore produced 13,758
        # "UDF quantityConvert failed" lines for per-volume values that are
        # incommensurable with every candidate (FHIR4-79).
        _logger.debug(
            "quantityConvert: %s -> %s is not a convertible pair: %s",
            q_dict.get("code") or "1",
            target_unit,
            e,
        )
        return None
    except ValueError as e:
        # Malformed input (unparseable target unit expression, bad magnitude)
        # is a real data problem, not a spec-defined null.
        _logger.warning("UDF quantityConvert failed: %s", e)
        return None


def _exact_decimal_text(value) -> str:
    """Serialize a Decimal exactly — never through float (REV-26-001).

    CQL-10 doctrine: exact-Decimal end-to-end. ``str(float(d))`` loses
    precision beyond 15 significant digits and switches to scientific
    notation (the known DuckDB VARCHAR->DECIMAL cast hazard). Mirrors the
    native quantity JSON value rendering: plain fixed-point text with at
    least one fractional digit.
    """
    text = format(value, "f")
    if "." not in text:
        text += ".0"
    return text


def quantityNegate(q_json: str | None) -> str | None:
    """Negate a quantity (CQL unary minus on Quantity).

    CQL Spec §16.8: Negation. "When negating quantities, the unit is
    unchanged." Mirror the native C++ ``quantity_negate``: flip the value
    sign and re-serialize with the original unit preserved verbatim. Do
    NOT round-trip through pint — pint normalizes calendar-duration
    keywords ('day') to UCUM ('d'), which diverges from the native engine
    for temporals like `-(3 days)` (CQL-11 EXPLORER QA-003).
    """
    from decimal import Decimal, InvalidOperation

    if not q_json:
        return None
    match = _JSON_VALUE_RE.search(q_json)
    if not match:
        return None
    try:
        current = Decimal(match.group(1))
    except (InvalidOperation, TypeError):
        return None
    try:
        data = orjson.loads(q_json)
    except JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    unit = data.get("unit")
    code = data.get("code") or unit or "1"
    return (
        '{"value":'
        + _exact_decimal_text(current.copy_negate())
        + ',"unit":'
        + orjson.dumps(unit if unit is not None else code).decode("utf-8")
        + ',"code":'
        + orjson.dumps(code).decode("utf-8")
        + ',"system":'
        + orjson.dumps(
            data.get("system", "http://unitsofmeasure.org")
        ).decode("utf-8")
        + "}"
    )


def roundQuantity(q_json: str | None, precision: str | int | None = None) -> str | None:
    """Round a Quantity's value (CQL 2.0 Round(Quantity[, precision])).

    CQL 2.0 Appendix B §Round: "When invoked with a Quantity argument,
    units are not impacted (i.e. the result has the same units as the
    input)." The value rounds traditionally (ties away from zero, matching
    the number Round doctrine Round(-0.5) = -1); precision null/omitted
    is 0. Null quantity -> null.

    Mirrors ``quantityNegate``: edit the raw JSON value and preserve the
    unit/code/system fields verbatim (no pint round-trip, which would
    rewrite calendar-duration keywords).
    """
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

    if not q_json:
        return None
    match = _JSON_VALUE_RE.search(q_json)
    if not match:
        return None
    try:
        current = Decimal(match.group(1))
    except (InvalidOperation, TypeError):
        return None
    try:
        prec = int(precision) if precision is not None else 0
    except (TypeError, ValueError):
        prec = 0
    try:
        quantum = Decimal(1).scaleb(-prec)
        rounded = current.quantize(quantum, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    try:
        data = orjson.loads(q_json)
    except JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    unit = data.get("unit")
    code = data.get("code") or unit or "1"
    return (
        '{"value":'
        + _exact_decimal_text(rounded)
        + ',"unit":'
        + orjson.dumps(unit if unit is not None else code).decode("utf-8")
        + ',"code":'
        + orjson.dumps(code).decode("utf-8")
        + ',"system":'
        + orjson.dumps(
            data.get("system", "http://unitsofmeasure.org")
        ).decode("utf-8")
        + "}"
    )


def _round_quantity_1arg(q_json: str | None) -> str | None:
    return roundQuantity(q_json, None)


def _round_quantity_2arg(q_json: str | None, precision) -> str | None:
    return roundQuantity(q_json, precision)


def quantityComparable(q1_json: str | None, q2_json: str | None) -> bool | None:
    """CQL 2.0 Comparable(left Quantity, right Quantity) Boolean.

    Appendix B §Comparable: "returns true if the left Quantity can be
    compared to the right Quantity (i.e. the units are commensurable).
    Otherwise, the result is false. ... If either argument is null, the
    result is null."

    Implementation: after the null-argument guard, comparable iff the
    shared unit-aware comparison ladder reaches a determined outcome —
    i.e. ``quantityCompare(q1, q2, '==')`` is non-null. All incomparable
    unit pairs ('cm' vs 'cm2', calendar 'year' vs UCUM 'a', calendar vs
    sub-week definite durations, unknown UCUM codes) return null from
    quantityCompare and therefore false here. Values do not affect the
    result beyond the must-be-present requirement.
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)
    if not q1_dict or not q2_dict:
        return None
    if q1_dict.get("value") is None or q2_dict.get("value") is None:
        return None
    return quantityCompare(q1_json, q2_json, "==") is not None


def quantityAbs(q_json: str | None) -> str | None:
    """Absolute value of a quantity (CQL Abs on Quantity).

    CQL Spec §16.1: Abs.
    """
    q_dict = _parse_quantity(q_json)
    if not q_dict:
        return None
    pint_q = _quantity_to_pint(q_dict)
    if pint_q is None:
        return None
    try:
        result = abs(pint_q)
        return _format_quantity(result)
    except Exception as e:
        _logger.warning("UDF quantityAbs failed: %s", e)
        return None


def quantityMultiply(q1_json: str | None, q2_json: str | None) -> str | None:
    """Multiply two quantities (CQL §16.7).

    Result unit is the product of units (e.g., cm * cm = cm^2).
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)
    if not q1_dict or not q2_dict:
        return None
    pint_q1 = _quantity_to_pint(q1_dict)
    pint_q2 = _quantity_to_pint(q2_dict)
    if pint_q1 is None or pint_q2 is None:
        return None
    try:
        result = pint_q1 * pint_q2
        return _format_quantity(result)
    except Exception as e:
        _logger.warning("UDF quantityMultiply failed: %s", e)
        return None


def quantityDivide(q1_json: str | None, q2_json: str | None) -> str | None:
    """Divide two quantities (CQL §16.4).

    Division by zero returns null per CQL spec.
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)
    if not q1_dict or not q2_dict:
        return None
    pint_q1 = _quantity_to_pint(q1_dict)
    pint_q2 = _quantity_to_pint(q2_dict)
    if pint_q1 is None or pint_q2 is None:
        return None
    try:
        if pint_q2.magnitude == 0:
            return None  # CQL §16.4: division by zero → null
        result = pint_q1 / pint_q2
        # CQL 1.5 §9.4 Divide: "For division operations involving quantities,
        # the resulting quantity will have the appropriate unit." Reference
        # engine (DivideEvaluator.kt) uses ucumService.divideBy, which applies
        # the unit conversion factor and cancels commensurable units, so
        # 1000 'mg' / 1 'g' is 1.0 '1' — not 1000 'mg/g'. pint only performs
        # that cancellation for equal-unit exponents, so reduce explicitly.
        # Incommensurable compound units (e.g. 'mg'/'mL') are unchanged.
        result = result.to_reduced_units()
        return _format_quantity(result)
    except Exception as e:
        _logger.warning("UDF quantityDivide failed: %s", e)
        return None


def _cql_scale_units(value: Decimal) -> int | None:
    """A Decimal as a signed count of 1e-8 units (the CQL Decimal scale).

    Rounded half away from zero at the 8th fractional digit, like
    `_exact_decimal_sum`; None once the magnitude leaves the CQL Decimal
    range (±99999999999999999999.99999999), which no Quantity can hold.
    Mirrors the C++ `decimal_text_to_scale8_units`.
    """
    from decimal import localcontext

    if not value.is_finite():
        return None
    with localcontext() as ctx:
        # The exact product before quantizing can exceed the default 28 digits.
        ctx.prec = 60
        try:
            exact = value.quantize(_QUANTITY_DECIMAL_SCALE, rounding=ROUND_HALF_UP)
        except InvalidOperation:
            return None
    units = int(exact.scaleb(8))
    if abs(units) > _CQL_DECIMAL_MAX_UNITS:
        return None
    return units


def _authored_scale8_units(q_json: str) -> int | None:
    """The AUTHORED Quantity value (the JSON decimal text, never the binary64
    pint magnitude) as 1e-8 units: `123456789012.12345678 'g'` is 12345678901212345678
    units, where a float round trip stops at 123456789012.12346."""
    match = _JSON_VALUE_RE.search(q_json or "")
    if match is None:
        return None
    return _cql_scale_units(Decimal(match.group(1)))


def _conversion_factor_text(pint_q1, pint_q2) -> str | None:
    """The unit conversion factor from the left operand's unit to the
    divisor's, as its shortest decimal text (the text pint's binary64 factor
    round-trips through), so the converted value is the authored Decimal times
    that text, never a binary64 product. C++ `scale_units_times_factor` reads
    the same text from `from_base(to_base(1, code1), code2)`."""
    return repr(float((1 * pint_q1.units).to(pint_q2.units).magnitude))


def _converted_scale8_units(q1_json: str, q1_dict: dict, q2_dict: dict) -> int | None:
    """The left operand in the divisor's unit, as 1e-8 units."""
    left = _authored_scale8_units(q1_json)
    if left is None:
        return None
    code1 = q1_dict.get("code") or "1"
    code2 = q2_dict.get("code") or "1"
    if code1 == code2 or code2 == "1":
        return left
    try:
        pint_q1 = _quantity_to_pint(q1_dict)
        pint_q2 = _quantity_to_pint(q2_dict)
        if pint_q1 is None or pint_q2 is None:
            return None
        factor = _conversion_factor_text(pint_q1, pint_q2)
    except (DimensionalityError, UndefinedUnitError) as e:
        # Not convertible: the specified null for incompatible units, not a
        # failure (same doctrine as quantityConvert).
        _logger.debug(
            "quantity modulo/divide: %s and %s are not commensurable: %s",
            q1_dict.get("code"), q2_dict.get("code"), e,
        )
        return None
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = 60
        product = Decimal(left).scaleb(-8) * Decimal(factor)
    return _cql_scale_units(product)


def _divided_pair(q1_json: str, q2_json: str):
    """The operands of Quantity `mod` / `div` in the DIVISOR's unit, as
    1e-8 unit counts, or None for the specified nulls.

    CQL §Modulo / §TruncatedDivide: a number operand is implicitly converted
    to a Quantity in the default unit ('1'); the operands are brought to a
    common unit as for division (FHIR-59659), so `x div y * y + x mod y == x`
    holds for both operators at the CQL scale. A unitless divisor has no
    dimension to convert and divides the left value in its own unit; a
    unitless LEFT operand has no dimension to convert to a unit divisor, so
    that pair is null like any incommensurable pair. The divisor's own value
    is never converted, so its authored digits are exact too.
    """
    q1_dict = _parse_quantity(q1_json)
    q2_dict = _parse_quantity(q2_json)
    if not q1_dict or not q2_dict:
        return None
    code1 = q1_dict.get("code") or "1"
    code2 = q2_dict.get("code") or "1"
    if code1 == "1" and code2 != "1":
        _logger.debug(
            "quantity modulo/divide: a unitless left operand does not convert to %s", code2
        )
        return None
    left_units = _converted_scale8_units(q1_json, q1_dict, q2_dict)
    right_units = _authored_scale8_units(q2_json)
    if left_units is None or right_units is None or right_units == 0:
        return None  # CQL §Modulo / §TruncatedDivide: a zero divisor is null
    return left_units, right_units, code2 if code2 != "1" else code1


def _truncated_quotient(left_units: int, right_units: int) -> int:
    """trunc(left / right): the quotient truncates toward zero."""
    quotient = abs(left_units) // abs(right_units)
    return -quotient if (left_units < 0) != (right_units < 0) else quotient


def _exact_quantity_value(value: Decimal, code: str) -> str:
    """A Quantity whose value keeps every digit of `value` (REV-26-001).

    The scale-8 trailing zeros are dropped (`10.00000000` renders `10.0`,
    `0.12345678` as it is), the text a binary64 rendering would give while it
    is exact; C++ `scale8_units_text` renders the same way.
    """
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = 60
        value = value.normalize()
    return (
        '{"value":'
        + _exact_decimal_text(value)
        + ',"unit":'
        + orjson.dumps(code).decode("utf-8")
        + ',"code":'
        + orjson.dumps(code).decode("utf-8")
        + ',"system":"http://unitsofmeasure.org"}'
    )


def quantityTruncatedDivide(q1_json: str | None, q2_json: str | None) -> str | None:
    """Truncated division of two quantities (CQL §TruncatedDivide).

    `x div y` is `trunc(x / y)` on the operands in the divisor's unit
    (`_divided_pair`: a unitless divisor divides the left value in its own
    unit, a unitless left operand against a unit divisor and a zero divisor
    are null), so `x div y * y + x mod y == x`. Quantity / Quantity cancels
    the unit: the quotient is the dimensionless `'1'` quantity
    (cql-tests TruncatedDivide10By5DQuantity), as an exact Decimal.
    """
    pair = _divided_pair(q1_json, q2_json)
    if pair is None:
        return None
    left_units, right_units, _ = pair
    return _exact_quantity_value(Decimal(_truncated_quotient(left_units, right_units)), "1")


def quantityModulo(q1_json: str | None, q2_json: str | None) -> str | None:
    """Modulo of two quantities (CQL §Modulo).

    x mod y = x - y * trunc(x / y) on 1e-8 unit counts of the AUTHORED
    values in the divisor's unit (`_divided_pair`), so no binary64 transit
    reaches the remainder: `123456789012.12345678 'g' mod 1 'g'` is
    `0.12345678 'g'` and `0.3 'g' mod 0.1 'g'` is `0.0 'g'`. A unit
    conversion multiplies the authored Decimal by the conversion factor's
    shortest decimal text. The remainder carries the common unit; a zero
    divisor, a unitless left operand against a unit divisor and an
    incommensurable pair are null.
    """
    pair = _divided_pair(q1_json, q2_json)
    if pair is None:
        return None
    left_units, right_units, result_code = pair
    remainder = Decimal(left_units - right_units * _truncated_quotient(left_units, right_units))
    return _exact_quantity_value(remainder.scaleb(-8), result_code)


def toQuantity(s) -> str | None:
    """CQL §22.31: ToQuantity — parse string like ``5.5 'cm'`` to Quantity JSON."""
    if s is None:
        return None
    if isinstance(s, bool):
        return None
    if isinstance(s, (int, float, Decimal)):
        return _format_cql_quantity(s)
    s = str(s)
    if s.strip().startswith("{"):
        # CQL 1.5 Appendix B §ToQuantity (Table 9-E): a Ratio input is
        # converted by dividing numerator by denominator; a Quantity input is
        # the identity conversion ("the quantity itself").
        ratio_result = _quantity_from_ratio_json(s)
        if ratio_result is not None:
            return ratio_result
        return _quantity_identity_from_json(s)
    import re
    # Match the CQL ToQuantity string grammar: (+|-)?#0(.0#)?('<unit>')?
    # CQL 1.5 Appendix B §ToQuantity: the unit designator is "a valid,
    # case-sensitive UCUM unit of measure or calendar duration keyword,
    # singular or plural. Spaces are allowed between the quantity value and
    # the unit designator." Table 9-G additionally requires ToString output
    # (`4 days`, i.e. a bare calendar keyword) to be round-trippable, so a
    # bare calendar duration keyword is a valid unit designator, while bare
    # UCUM units are not (they must appear as a quoted string literal).
    number = r"[+-]?\d+(?:\.\d+)?"
    m = re.match(rf"^({number})(?:\s*(?:'([^']+)'|(\S+)))?$", s)
    if not m:
        return None
    unit = m.group(2) or m.group(3) or "1"
    if m.group(3) is not None and unit not in _CQL_CALENDAR_DURATION_UNITS:
        return None
    return _format_cql_quantity(m.group(1), unit)


def toConcept(code_json: str | None) -> str | None:
    """CQL §22.30: ToConcept — wrap a Code in a Concept."""
    data = _load_clinical_json(code_json)
    if isinstance(data, dict):
        # FHIR CodeableConcept shape: inlined FHIRHelpers.ToConcept bodies
        # can hand the WHOLE CodeableConcept JSON here (dynamic medication
        # choice values) — unwrap the coding array into List<Code>
        # (CMS156 averageDailyDose strength matching produced null codes).
        if "coding" in data or "text" in data:
            codings = data.get("coding") or []
            if not isinstance(codings, list):
                codings = [codings]
            normalized = []
            for c in codings:
                if isinstance(c, str):
                    c = _load_clinical_json(c)
                code = _normalize_code_object(c) if c is not None else None
                if code is not None:
                    normalized.append(code)
            if not normalized:
                return None
            concept = {"codes": normalized}
            if data.get("text") is not None:
                concept["display"] = data["text"]
            return orjson.dumps(concept).decode("utf-8")
        code = _normalize_code_object(data)
        if code is None:
            return None
        concept = {"codes": [code]}
        if code.get("display") is not None:
            concept["display"] = code["display"]
        return orjson.dumps(concept).decode("utf-8")
    if isinstance(data, list):
        normalized = []
        for item in data:
            if isinstance(item, str):
                item = _load_clinical_json(item)
            code = _normalize_code_object(item)
            if code is None:
                return None
            normalized.append(code)
        return orjson.dumps({"codes": normalized}).decode("utf-8")
    return None


def _load_clinical_json(value):
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    if isinstance(value, str):
        try:
            return orjson.loads(value)
        except JSONDecodeError:
            try:
                parsed = _ast.literal_eval(value)
            except (SyntaxError, ValueError):
                return None
            if isinstance(parsed, (dict, list)):
                return parsed
            return None
    return value


def _normalize_code_object(value) -> dict | None:
    """Return a CQL Code-shaped object, rejecting Quantity lookalikes."""
    data = _load_clinical_json(value)
    if not isinstance(data, dict):
        return None
    code = data.get("code")
    if code is None:
        return None
    if "value" in data:
        return None
    result = {"code": code}
    system = data.get("system", data.get("codesystem"))
    if system is not None:
        result["system"] = system
    version = data.get("version")
    if version is not None:
        result["version"] = version
    display = data.get("display")
    if display is not None:
        result["display"] = display
    return result


def toConceptFromList(codes: list[str] | None) -> str | None:
    """CQL convert List<Code> to Concept."""
    if codes is None:
        return None
    normalized = []
    for item in codes:
        code = _normalize_code_object(item)
        if code is None:
            return None
        normalized.append(code)
    return orjson.dumps({"codes": normalized}).decode("utf-8")


def conceptToListCode(concept_json: str | None) -> list[str] | None:
    """CQL convert Concept to List<Code>."""
    data = _load_clinical_json(concept_json)
    if not isinstance(data, dict):
        return None
    raw_codes = data.get("codes")
    if raw_codes is None:
        raw_codes = data.get("coding")
    if not isinstance(raw_codes, list):
        return None

    result = []
    for item in raw_codes:
        code = _normalize_code_object(item)
        if code is None:
            return None
        result.append(orjson.dumps(code).decode("utf-8"))
    return result
# ========================================
# Registration
# ========================================


def registerQuantityUdfs(con: "duckdb.DuckDBPyConnection") -> None:
    """Register all quantity UDFs."""
    _require_ureg()
    con.create_function("parseQuantity", parseQuantity, null_handling="special")
    con.create_function("parse_quantity", parseQuantity, null_handling="special")  # Alias with snake_case
    con.create_function("quantityValue", quantityValue, null_handling="special")
    con.create_function("quantity_value", quantityValue, null_handling="special")  # Alias with snake_case
    con.create_function("quantityUnit", quantityUnit, null_handling="special")
    con.create_function("quantity_unit", quantityUnit, null_handling="special")  # Alias with snake_case
    con.create_function("quantityCompare", quantityCompare, null_handling="special")
    con.create_function("quantity_compare", quantityCompare, null_handling="special")  # Alias with snake_case
    con.create_function("quantityAdd", quantityAdd, null_handling="special")
    con.create_function("quantity_add", quantityAdd, null_handling="special")  # Alias with snake_case
    con.create_function("quantitySubtract", quantitySubtract, null_handling="special")
    con.create_function("quantity_subtract", quantitySubtract, null_handling="special")  # Alias with snake_case
    con.create_function("quantityConvert", quantityConvert, null_handling="special")
    con.create_function("quantity_convert", quantityConvert, null_handling="special")  # Alias with snake_case
    con.create_function("quantityNegate", quantityNegate, null_handling="special")
    con.create_function("quantityAbs", quantityAbs, null_handling="special")
    # CQL 2.0 Round(Quantity[, precision]) — value rounds, unit preserved.
    con.create_function(
        "RoundQuantity", _round_quantity_1arg,
        parameters=["VARCHAR"], return_type="VARCHAR",
        null_handling="special",
    )
    con.create_function(
        "RoundQuantityTo", _round_quantity_2arg,
        parameters=["VARCHAR", "BIGINT"], return_type="VARCHAR",
        null_handling="special",
    )
    # CQL 2.0 Comparable(Quantity, Quantity) — unit commensurability.
    con.create_function("Comparable", quantityComparable, null_handling="special")
    con.create_function("quantityMultiply", quantityMultiply, null_handling="special")
    con.create_function("quantityDivide", quantityDivide, null_handling="special")
    con.create_function("quantityTruncatedDivide", quantityTruncatedDivide, null_handling="special")
    con.create_function("quantityModulo", quantityModulo, null_handling="special")
    con.create_function("ToQuantity", toQuantity, return_type="VARCHAR", null_handling="special")
    to_concept_exists = False
    try:
        # DuckDB 2.0: drain fully — fetchone() leaves the pipelined result
        # open, blocking subsequent create_function (ResourceInUse).
        rows = con.execute(
            """
            SELECT 1
            FROM duckdb_functions()
            WHERE lower(function_name) = 'toconcept'
            LIMIT 1
            """
        ).fetchall()
        to_concept_exists = bool(rows)
    except Exception:
        to_concept_exists = False
    if not to_concept_exists:
        con.create_function(
            "__fhir4ds_py_ToConcept",
            toConcept,
            parameters=["VARCHAR"],
            return_type="VARCHAR",
            null_handling="special",
        )
        con.execute(
            'CREATE OR REPLACE MACRO ToConcept(arg) AS "__fhir4ds_py_ToConcept"(CAST(arg AS VARCHAR))'
        )
    con.create_function(
        "ToConceptFromList",
        toConceptFromList,
        parameters=["VARCHAR[]"],
        return_type="VARCHAR",
        null_handling="special",
    )
    con.create_function(
        "ConceptToListCode",
        conceptToListCode,
        parameters=["VARCHAR"],
        return_type="VARCHAR[]",
        null_handling="special",
    )


__all__ = [
    "registerQuantityUdfs",
    "parseQuantity",
    "quantityValue",
    "quantityUnit",
    "quantityCompare",
    "quantityAdd",
    "quantitySubtract",
    "quantityConvert",
    "quantityNegate",
    "quantityAbs",
    "quantityMultiply",
    "quantityDivide",
    "quantityTruncatedDivide",
    "quantityModulo",
    "toConceptFromList",
    "conceptToListCode",
    "is_valid_quantity_object",
]
