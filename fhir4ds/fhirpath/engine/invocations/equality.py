from collections import abc
from decimal import Decimal, ROUND_HALF_UP
import json
from ...engine import util as util
from ...engine import nodes as nodes
from ...engine.errors import FHIRPathError

"""
This file holds code to hande the FHIRPath Math functions.
"""
DATETIME_NODES_LIST = (nodes.FP_Date, nodes.FP_DateTime, nodes.FP_Time)

_CALENDAR_DURATION_UNITS = {
    "year", "years", "month", "months", "week", "weeks", "day", "days",
    "hour", "hours", "minute", "minutes", "second", "seconds",
    "millisecond", "milliseconds",
}
_UCUM_DURATION_UNITS = {"'a'", "'mo'", "'wk'", "'d'", "'h'", "'min'", "'s'", "'ms'", "a", "mo", "wk", "d", "h", "min", "s", "ms"}
_YEAR_MONTH_CALENDAR_UNITS = {"year", "years", "month", "months"}
_YEAR_MONTH_UCUM_UNITS = {"'a'", "'mo'", "a", "mo"}


def _is_numeric_value(value):
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _numeric_to_unit_quantity(value):
    return nodes.FP_Quantity(Decimal(str(value)), "'1'")


def _coerce_numeric_quantity_pair(left, right):
    if isinstance(left, nodes.FP_Quantity) and _is_numeric_value(right):
        return left, _numeric_to_unit_quantity(right)
    if _is_numeric_value(left) and isinstance(right, nodes.FP_Quantity):
        return _numeric_to_unit_quantity(left), right
    return left, right


def _mixed_calendar_ucum_year_month(left_unit, right_unit):
    return (
        left_unit in _YEAR_MONTH_CALENDAR_UNITS and right_unit in _YEAR_MONTH_UCUM_UNITS
    ) or (
        left_unit in _YEAR_MONTH_UCUM_UNITS and right_unit in _YEAR_MONTH_CALENDAR_UNITS
    )


def equality(ctx, x, y):
    # FHIRPath §6.1.3: If either or both operands are empty, the result is empty (null propagation)
    if util.is_empty(x) or util.is_empty(y):
        return None

    if len(x) != len(y):
        return False

    if len(x) > 1:
        results = [equality(ctx, [left], [right]) for left, right in zip(x, y, strict=True)]
        if any(result is None for result in results):
            return None
        return all(results)

    # v0.0.24 it4 (SKEPTIC): complex-vs-temporal equality (either side) is
    # definitively FALSE — same it2 doctrine as complex-vs-primitive
    # (testEquality29/30). Without this guard the temporal dispatch below
    # swallowed the mismatch as uncertain (code = @2020-01-01 -> empty,
    # native -> false).
    if type(x[0]) in DATETIME_NODES_LIST or type(y[0]) in DATETIME_NODES_LIST:
        _a_early = util.get_data(x[0]) if hasattr(x[0], "data") else x[0]
        _b_early = util.get_data(y[0]) if hasattr(y[0], "data") else y[0]
        _a_cx = isinstance(_a_early, (abc.Mapping, list))
        _b_cx = isinstance(_b_early, (abc.Mapping, list))
        if _a_cx != _b_cx:
            return False
        return datetime_equality(ctx, x, y)

    a = util.parse_value(x[0])
    b = util.parse_value(y[0])
    a, b = _coerce_numeric_quantity_pair(a, b)

    # §6.1: calendar years/months are not equal to definite UCUM years/months;
    # equality is indeterminate/empty. Other time-valued units are comparable.
    # FP-01 HISTORIAN QA-001 (2026-08-16): verified against the OFFICIAL R4
    # fixtures, which pin `'1 'a''.toQuantity() = 1 year` and the 'mo' analog
    # to EMPTY (tests-fhir-r4.xml testStringQuantity{Year,Month}Literal-
    # ToQuantity have no <output> element). The N1/master prose ("considered
    # unequal", `1 year = 1 'a'` // false) conflicts with the official suite;
    # per the QA-005 precedent, official fixtures outrank spec prose.
    if isinstance(a, nodes.FP_Quantity) and isinstance(b, nodes.FP_Quantity):
        if _mixed_calendar_ucum_year_month(a.unit, b.unit):
            return None

    if isinstance(a, nodes.FP_Quantity) and isinstance(b, nodes.FP_Quantity):
        if a.unit == b.unit:
            return a.value == b.value
        # FP-01 SKEPTIC QA-003 (2026-08-16): year↔month pairs compare in
        # months (§5.5.7: "1 year = 12 months"), never through day-based
        # seconds factors — the spec table is month-based for year↔month and
        # day-based (30d/365d) for year/month vs day-and-below, and the two
        # are intentionally not reconcilable in seconds.
        if (
            a.unit in nodes.FP_Quantity._years_and_months
            and b.unit in nodes.FP_Quantity._years_and_months
        ):
            return a._compare_years_and_months(b, year_units=["'a'", "year", "years"])
        l_base = _quantity_base(a)
        r_base = _quantity_base(b)
        if l_base is None or r_base is None:
            return a == b
        l_value, l_unit = l_base
        r_value, r_unit = r_base
        if l_unit != r_unit:
            return None
        return l_value == r_value

    if isinstance(a, (abc.Mapping, list)) and isinstance(b, (abc.Mapping, list)):
        return _complex_equality(ctx, a, b)

    # FHIRPath §6.1.1: equality between incompatible types returns empty.
    # Only implicit conversions are allowed; Integer↔String is explicit.
    # Unwrap ResourceNode wrappers to get the actual data types.
    a_raw = util.get_data(a) if hasattr(a, 'data') else a
    b_raw = util.get_data(b) if hasattr(b, 'data') else b
    if isinstance(a_raw, (abc.Mapping, list)) and isinstance(b_raw, (abc.Mapping, list)):
        return _complex_equality(ctx, a_raw, b_raw)
    a_type = type(a_raw)
    b_type = type(b_raw)
    if a_type != b_type:
        # v0.0.24 it2 (HISTORIAN, upstream corpus 2026-11): complex-vs-primitive
        # equality is definitively FALSE ("different types are not equal"),
        # pinned by official tests testEquality29/30 + testNEquality25/26
        # (name.first() = 'Peter' // false). Primitive-vs-primitive type
        # mismatches (Boolean = 1, 1 = '1') remain EMPTY per the older
        # fixture-pinned uncertainty doctrine.
        a_complex = isinstance(a_raw, (abc.Mapping, list))
        b_complex = isinstance(b_raw, (abc.Mapping, list))
        if a_complex != b_complex:
            # Carve-out (official testQuantityUnitVsNoUnitEqual // empty): a
            # Quantity-shaped payload on either side keeps the UNCERTAIN
            # quantity semantics — a unit-carrying Quantity vs a unitless
            # quantity object is empty, not false.
            def _quantity_shaped(v):
                return (
                    isinstance(v, abc.Mapping)
                    and "value" in v
                    and any(k in v for k in ("unit", "code", "system"))
                )

            def _value_payload(v):
                return isinstance(v, abc.Mapping) and "value" in v

            other_numeric = lambda v: isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)
            if (
                _quantity_shaped(a_raw)
                or _quantity_shaped(b_raw)
                or isinstance(a, nodes.FP_Quantity)
                or isinstance(b, nodes.FP_Quantity)
                # Bare unitless quantity payloads vs numerics stay UNCERTAIN
                # (FP-12 milestone-4 pin: {"value":120} = 120 // empty).
                or ((_value_payload(a_raw) and other_numeric(b_raw)) or (_value_payload(b_raw) and other_numeric(a_raw)))
            ):
                return None
            return False
        # Allow numeric type mixing (int/float/Decimal)
        numeric = (int, float, Decimal)
        a_numeric = isinstance(a_raw, numeric) and not isinstance(a_raw, bool)
        b_numeric = isinstance(b_raw, numeric) and not isinstance(b_raw, bool)
        if not (a_numeric and b_numeric):
            return None  # incompatible primitives → empty

    # Compare the unwrapped values, not the original ResourceNode-wrapped
    # operands. ``util.get_data`` materializes raw JSON floats to ``Decimal``
    # so authored decimal digits survive; otherwise ResourceNode.__eq__ would
    # compare a binary float against a Decimal literal and silently return
    # False for §6.1.1-equal values such as ``probabilityDecimal = 123.45``.
    return a_raw == b_raw


def _child_equality(ctx, left, right):
    """Equality of one child pair inside a complex value.

    §6.1.1: "For complex types, equality requires all child properties to be
    equal, recursively ... Otherwise, equals returns false." A child pair that
    is not equal makes the complex value unequal, including one whose leaves
    are non-convertible primitives (Boolean vs Integer: the leaf comparison
    alone is empty, the complex comparison is false — native agrees). The
    indeterminate result of a Quantity pair with incomparable units is still
    propagated (official testQuantityUnitVsNoUnitEqual // empty).
    """
    result = _complex_equality(ctx, left, right)
    if result is None and not (
        isinstance(util.parse_value(left), nodes.FP_Quantity)
        and isinstance(util.parse_value(right), nodes.FP_Quantity)
    ):
        return False
    return result


def _complex_equality(ctx, a, b):
    a_quantity = util.parse_value(a)
    b_quantity = util.parse_value(b)
    if isinstance(a_quantity, nodes.FP_Quantity) and isinstance(b_quantity, nodes.FP_Quantity):
        return equality(ctx, [a_quantity], [b_quantity])

    if isinstance(a, abc.Mapping) and isinstance(b, abc.Mapping):
        if a.keys() != b.keys():
            return False
        for key in a:
            result = _child_equality(ctx, a[key], b[key])
            if result is not True:
                return result
        return True

    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return False
        for left, right in zip(a, b, strict=True):
            result = _child_equality(ctx, left, right)
            if result is not True:
                return result
        return True

    if isinstance(a, (abc.Mapping, list)) or isinstance(b, (abc.Mapping, list)):
        return None

    return equality(ctx, [a], [b])


# FP-13 HISTORIAN (2026-08-17): §6.1.2 String Equivalence normalizes
# whitespace "as defined in the Whitespace lexical category" (§Lexical
# Structure > Whitespace), which is ONLY tab, LF, CR and space — not the
# full Unicode whitespace set that str.isspace() accepts (NBSP, U+001C-001F,
# U+2028, ideographic space, ...).
_FHIRPATH_WHITESPACE = frozenset("\t\n\r ")


# FHIR R4 §2.9.1.6 "Changes to operators" (equivalence `~` only; `=` keeps
# comparing every child, `id` included). The model does not type every JSON
# object (a Coding in an unmodelled field is `object`), so the two datatypes
# are recognised by their element names.
_CODING_ELEMENTS = frozenset(
    {"system", "version", "code", "display", "userSelected", "id", "extension"}
)
_CODEABLE_CONCEPT_ELEMENTS = frozenset({"coding", "text", "id", "extension"})


def _keys_without_id(value):
    return frozenset(key for key in value if key != "id")


def _coding_shape(value):
    keys = frozenset(value)
    return keys <= _CODING_ELEMENTS and bool(keys & {"system", "code"})


def _codeable_concept_shape(value):
    return frozenset(value) <= _CODEABLE_CONCEPT_ELEMENTS and "coding" in value


def _codings_equivalent(left, right):
    """§2.9.1.6: "for Coding values, equivalence is defined based on the code
    and system elements only. The version, display, and userSelected elements
    are ignored"."""
    for key in ("system", "code"):
        left_value = left.get(key)
        right_value = right.get(key)
        if (left_value is None) != (right_value is None):
            return False
        if left_value is not None and normalize_string(left_value) != normalize_string(right_value):
            return False
    return True


def _codeable_concepts_equivalent(left, right):
    """§2.9.1.6: "for CodeableConcept values, equivalence is defined as a
    non-empty intersection of Coding elements, using equivalence"."""
    left_codings = [c for c in util.arraify(left["coding"]) if isinstance(c, abc.Mapping)]
    right_codings = [c for c in util.arraify(right["coding"]) if isinstance(c, abc.Mapping)]
    if not left_codings or not right_codings:
        return False
    return any(
        _codings_equivalent(l, r) for l in left_codings for r in right_codings
    )


def normalize_string(s):
    return "".join(
        " " if ch in _FHIRPATH_WHITESPACE else ch.casefold() for ch in s
    )


def decimal_places(a):
    d = Decimal(str(a))
    match = f"{d:.{abs(d.as_tuple().exponent)}f}".rstrip("0").rstrip(".").split(".")
    return len(match[1]) if len(match) > 1 else 0


def round_to_decimal_places(a, n):
    rounding_format = Decimal("10") ** -n
    return Decimal(str(a)).quantize(rounding_format, rounding=ROUND_HALF_UP)


def is_equivalent(a, b):
    precision = min(decimal_places(a), decimal_places(b))
    if precision == 0:
        return round_to_decimal_places(a, 0) == round_to_decimal_places(b, 0)
    else:
        return round_to_decimal_places(a, precision) == round_to_decimal_places(b, precision)


def _quantity_equivalence_half_width(quantity, unit_scale):
    return Decimal("0.5") * (Decimal("10") ** -decimal_places(quantity.value)) * abs(unit_scale)


def _quantity_unit_base_scale(quantity):
    # QA-D02-003 (v0.0.30): derive the unit's scale factor from magnitude 1,
    # never `base_value / value` with a `1` fallback for `value == 0`. That
    # fallback inflated tolerance by 1000x for `0 'mg' ~ 0.4 'g'` (making it
    # true) and shrank it by 1000x for `0 'kg' ~ 400 'g'` (making it false).
    unit_base = _quantity_base(nodes.FP_Quantity(Decimal("1"), quantity.unit))
    if unit_base is None:
        return None
    return unit_base[0]


def _quantities_equivalent(left, right):
    if left.unit == right.unit:
        return is_equivalent(left.value, right.value)

    # QA-D02-005 (v0.0.30): year/month pairs (including calendar keywords vs
    # UCUM 'a'/'mo') compare in months (§5.5.7: 1 year = 12 months), mirroring
    # native `yearMonthMonthsFactor` — otherwise fractional precisions compare
    # 365-day / 30-day / 30.436875-day seconds and fail `1.01 years ~ 12.12
    # months` and `1.01 months ~ 1.01 'mo'`.
    l_months = nodes.FP_Quantity._year_month_conversion_factor.get(left.unit)
    r_months = nodes.FP_Quantity._year_month_conversion_factor.get(right.unit)
    if l_months is not None and r_months is not None:
        l_scale = Decimal(str(l_months))
        r_scale = Decimal(str(r_months))
        lmv = Decimal(str(left.value)) * l_scale
        rmv = Decimal(str(right.value)) * r_scale
        tolerance = max(
            _quantity_equivalence_half_width(left, l_scale),
            _quantity_equivalence_half_width(right, r_scale),
        )
        return abs(lmv - rmv) < tolerance

    l_base = _quantity_base(left)
    r_base = _quantity_base(right)
    if l_base is None or r_base is None:
        # v0.0.24 it2 (HISTORIAN): quantities that can't be compared are NOT
        # equivalent — official testEquivalent28 (`1 'x' ~ 1 year` // false)
        # and testEquivalent29 (`1 year ~ 1 'kg'` // false). Supersedes the
        # FP-13 SKEPTIC QA-003 empty-doctrine pin for `~` (equality `=`
        # keeps empty for uncertainty cases).
        return False
    l_value, l_unit = l_base
    r_value, r_unit = r_base
    if l_unit != r_unit:
        return False

    l_scale = _quantity_unit_base_scale(left)
    r_scale = _quantity_unit_base_scale(right)
    if l_scale is None or r_scale is None:
        return False
    tolerance = max(
        _quantity_equivalence_half_width(left, l_scale),
        _quantity_equivalence_half_width(right, r_scale),
    )
    return abs(l_value - r_value) < tolerance


def _is_implicitly_equivalent_pair(a, b):
    """Check whether two single-item values are implicitly convertible to
    the same type per FHIRPath §5.5 conversion table.

    Returns True if the types are the same OR if an implicit conversion
    exists between them. Returns False if only an Explicit conversion
    exists (e.g. Boolean<->Integer/Decimal/String, Decimal/Integer<->
    String), in which case §6.1.2 requires the result to be `false`
    (not auto-coerced).
    """
    # Unwrap ResourceNode to get the underlying data type.
    a_raw = util.get_data(a) if hasattr(a, 'data') else a
    b_raw = util.get_data(b) if hasattr(b, 'data') else b

    # Date/DateTime/Time: per §5.5 Date<->DateTime is Implicit; DateTime<->
    # Date is Explicit but Date->DateTime is Implicit. Treat the FP_TimeBase
    # family as compatible (the existing datetime_equality path handles
    # precision mismatch). Time is NOT compatible with Date/DateTime.
    a_is_temporal = isinstance(a_raw, DATETIME_NODES_LIST)
    b_is_temporal = isinstance(b_raw, DATETIME_NODES_LIST)
    # v0.0.24 it6 (EXPLORER): ResourceNode-wrapped strings participate in
    # temporal comparison when their peer is temporal (datetime_equality's
    # ResourceNode guard materializes them via get_match_data). The §6.1.2
    # gate must classify them as temporal too, or typed FHIR `time` fields
    # lose ~ comparisons: `valueTime ~ @T10:30:00` returned False because
    # the raw str was classified non-time against the FP_Time literal
    # (while `=` worked). Only the FP_Time peer needs this — Date/DateTime
    # typed fields already pass (neither side is FP_Time).
    if not a_is_temporal and b_is_temporal and isinstance(a_raw, str) \
            and isinstance(a, nodes.ResourceNode):
        a_is_temporal = True
    if not b_is_temporal and a_is_temporal and isinstance(b_raw, str) \
            and isinstance(b, nodes.ResourceNode):
        b_is_temporal = True
    if a_is_temporal or b_is_temporal:
        # Time vs Date/DateTime is not implicitly convertible (no
        # conversion path in §5.5 table between Time and Date/DateTime).
        a_is_time = isinstance(a_raw, nodes.FP_Time)
        b_is_time = isinstance(b_raw, nodes.FP_Time)
        if not a_is_time and b_is_time and isinstance(a_raw, str) \
                and isinstance(a, nodes.ResourceNode):
            a_is_time = nodes.FP_TimeBase.get_match_data(a_raw) is not None
        if not b_is_time and a_is_time and isinstance(b_raw, str) \
                and isinstance(b, nodes.ResourceNode):
            b_is_time = nodes.FP_TimeBase.get_match_data(b_raw) is not None
        if a_is_time != b_is_time:
            return False
        return True

    # FP_Quantity vs FP_Quantity or numeric vs FP_Quantity: Implicit.
    a_parsed = util.parse_value(a_raw)
    b_parsed = util.parse_value(b_raw)
    a_is_qty = isinstance(a_parsed, nodes.FP_Quantity)
    b_is_qty = isinstance(b_parsed, nodes.FP_Quantity)
    if a_is_qty or b_is_qty:
        # Numeric <-> Quantity is Implicit per §5.5; Quantity <->
        # Quantity is same-type. The downstream _quantities_equivalent
        # / _coerce_numeric_quantity_pair paths handle this.
        a_is_numeric = isinstance(a_raw, (int, float, Decimal)) and not isinstance(a_raw, bool)
        b_is_numeric = isinstance(b_raw, (int, float, Decimal)) and not isinstance(b_raw, bool)
        if a_is_qty and b_is_qty:
            return True
        if a_is_qty and b_is_numeric:
            return True
        if b_is_qty and a_is_numeric:
            return True
        # Quantity vs String/Boolean/Date/... not implicitly convertible.
        return False

    # Boolean: §5.5 says Boolean -> Integer/Decimal/String/Quantity are all
    # Explicit-only. Two Booleans are same-type. Boolean vs anything else
    # (without Quantity promotion above) returns False.
    a_is_bool = isinstance(a_raw, bool)
    b_is_bool = isinstance(b_raw, bool)
    if a_is_bool or b_is_bool:
        # Only same-type (bool==bool) is allowed.
        return a_is_bool and b_is_bool

    # Numeric (int/float/Decimal): Integer<->Decimal is Implicit.
    a_is_numeric = isinstance(a_raw, (int, float, Decimal))
    b_is_numeric = isinstance(b_raw, (int, float, Decimal))
    if a_is_numeric and b_is_numeric:
        return True

    # String: String<->Integer/Decimal/Boolean/Date/DateTime/Time are all
    # Explicit per §5.5 (String is Explicit in every From column). Only
    # String==String is implicitly equivalent.
    a_is_str = isinstance(a_raw, str)
    b_is_str = isinstance(b_raw, str)
    if a_is_str or b_is_str:
        return a_is_str and b_is_str

    # Mappings/lists: complex-type equivalence; defer to deep_equal.
    if isinstance(a_raw, (abc.Mapping, list)) or isinstance(b_raw, (abc.Mapping, list)):
        return isinstance(a_raw, (abc.Mapping, list)) and isinstance(b_raw, (abc.Mapping, list))

    # Fallback: same Python type allowed.
    return type(a_raw) == type(b_raw)


def _perfect_matching(left_items, right_items, pair_equivalent):
    """True when every item of both (equal-length) collections can be paired.

    FHIRPath §6.1.2: "Each item must be equivalent; Comparison is not order
    dependent." Equivalence rounds to the least precise operand, so it is not
    transitive and a greedy first-match pairing can miss an existing pairing
    (`(1.0 | 1.04) ~ (1.0 | 1.06)`). Kuhn's augmenting-path algorithm finds a
    perfect matching; the search is iterative so a large collection cannot
    overflow the recursion limit.  The augmenting paths revisit pairs, so the
    pair verdicts are computed once into an n x n matrix (n² evaluations,
    not O(n³)) and the search only reads the matrix.
    """
    n = len(left_items)
    equivalent = [[pair_equivalent(left, right) for right in right_items] for left in left_items]
    match_of_right = {}
    match_of_left = {}

    def augment(root):
        visited = set()
        parent_left = {}
        stack = [(root, 0)]
        while stack:
            i, next_index = stack[-1]
            advanced = False
            while next_index < n:
                j = next_index
                next_index += 1
                if j in visited or not equivalent[i][j]:
                    continue
                visited.add(j)
                parent_left[j] = i
                stack[-1] = (i, next_index)
                holder = match_of_right.get(j)
                if holder is None:
                    y = j
                    while True:
                        x = parent_left[y]
                        previous = match_of_left.get(x)
                        match_of_right[y] = x
                        match_of_left[x] = y
                        if previous is None:
                            break
                        y = previous
                    return True
                stack.append((holder, 0))
                advanced = True
                break
            if not advanced:
                stack.pop()
        return False

    return all(augment(i) for i in range(n))


def equivalence(ctx, x, y):
    if util.is_empty(x) and util.is_empty(y):
        return True

    if util.is_empty(x) or util.is_empty(y):
        return False

    # FP-13 EXPLORER (2026-06-29): Per §6.1.2 "they must be of the same
    # type (or implicitly convertible to the same type)" combined with
    # the §5.5 conversion table. Boolean<->Integer/Decimal/String and
    # Decimal/Integer<->String are Explicit-only conversions; the
    # operands are NOT implicitly convertible, so the result is `false`
    # (not auto-coerced). Single-item check; multi-item delegates below
    # recurse through equivalence() which re-checks each pair.
    if len(x) == 1 and len(y) == 1:
        if not _is_implicitly_equivalent_pair(x[0], y[0]):
            return False

    if len(x) > 1 or len(y) > 1:
        def flatten_items(items):
            result = []
            for item in items:
                data = util.get_data(item)
                if isinstance(data, list):
                    result.extend(data)
                else:
                    result.append(item)
            return result

        x_flat = flatten_items(x)
        y_flat = flatten_items(y)

        if len(x_flat) != len(y_flat):
            return False

        return _perfect_matching(
            x_flat, y_flat, lambda left, right: equivalence(ctx, [left], [right]) is True
        )

    a = util.get_data(x[0])
    b = util.get_data(y[0])

    if type(a) in DATETIME_NODES_LIST or type(b) in DATETIME_NODES_LIST:
        result = datetime_equality(ctx, x, y)
        return False if result is None else result

    if isinstance(a, str) and isinstance(b, str):
        return normalize_string(a) == normalize_string(b)

    # FP-13 EXPLORER (2026-06-29): Per §5.5 Decimal/Integer<->Quantity is
    # Implicit; route Decimal-vs-Quantity pairs through the Quantity path
    # BEFORE the Decimal-only path below, which would crash on FP_Quantity
    # inputs to is_equivalent().
    x_val_early = util.parse_value(x[0])
    y_val_early = util.parse_value(y[0])
    if isinstance(x_val_early, nodes.FP_Quantity) or isinstance(y_val_early, nodes.FP_Quantity):
        x_val_early, y_val_early = _coerce_numeric_quantity_pair(x_val_early, y_val_early)
        if isinstance(x_val_early, nodes.FP_Quantity) and isinstance(y_val_early, nodes.FP_Quantity):
            return _quantities_equivalent(x_val_early, y_val_early)

    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return is_equivalent(a, b)

    x_val = util.parse_value(x[0])
    y_val = util.parse_value(y[0])
    x_val, y_val = _coerce_numeric_quantity_pair(x_val, y_val)

    if isinstance(x_val, nodes.FP_Quantity) and isinstance(y_val, nodes.FP_Quantity):
        return _quantities_equivalent(x_val, y_val)

    if isinstance(a, (abc.Mapping, list)) and isinstance(b, (abc.Mapping, list)):

        def deep_equal(a, b):
            a_quantity = util.parse_value(a)
            b_quantity = util.parse_value(b)
            a_quantity, b_quantity = _coerce_numeric_quantity_pair(a_quantity, b_quantity)
            if isinstance(a_quantity, nodes.FP_Quantity) and isinstance(b_quantity, nodes.FP_Quantity):
                return _quantities_equivalent(a_quantity, b_quantity)

            if isinstance(a, abc.Mapping) and isinstance(b, abc.Mapping):
                # FHIR R4 §2.9.1.6 (`~` only): "for complex types, equality
                # requires all child properties to be equal, except for 'id'
                # elements". A resource keeps its `id` (it identifies the
                # resource, it is not a datatype child).
                if _codeable_concept_shape(a) and _codeable_concept_shape(b):
                    return _codeable_concepts_equivalent(a, b)
                if _coding_shape(a) and _coding_shape(b):
                    return _codings_equivalent(a, b)
                if _keys_without_id(a) != _keys_without_id(b):
                    return False
                for key in a:
                    if key == "id" and "resourceType" not in a:
                        continue
                    result = deep_equal(a[key], b[key])
                    if result is None:
                        return None
                    if result is False:
                        return False
                return True
            elif isinstance(a, list) and isinstance(b, list):
                if len(a) != len(b):
                    return False
                matched = [False] * len(b)
                saw_empty = False
                for left in a:
                    found = False
                    for idx, right in enumerate(b):
                        if matched[idx]:
                            continue
                        result = deep_equal(left, right)
                        if result is True:
                            matched[idx] = True
                            found = True
                            break
                        if result is None:
                            saw_empty = True
                    if not found:
                        if saw_empty:
                            return None
                        return False
                return True
            elif isinstance(a, str) and isinstance(b, str):
                return normalize_string(a) == normalize_string(b)
            elif (
                isinstance(a, (int, float, Decimal))
                and isinstance(b, (int, float, Decimal))
                and not isinstance(a, bool)
                and not isinstance(b, bool)
            ):
                return is_equivalent(a, b)
            elif isinstance(a, bool) != isinstance(b, bool):
                # QA-D02-006 (v0.0.30): Python `bool` subclasses `int`, so
                # `True == 1` / `False == 0`; FHIRPath §5.5 makes
                # Boolean<->Integer Explicit-only, so `{"v": true} ~ {"v": 1}`
                # is false, matching native.
                return False
            else:
                return a == b

        return deep_equal(a, b)

    return x == y


def _quantity_base(q):
    # FP-01 SKEPTIC QA-003 (2026-08-16): FHIRPath N1 §5.5.7 calendar
    # conversion factors govern unanchored equality/equivalence of
    # time-valued quantities (per §6.1.1/§6.2 units are supported "as
    # specified by UCUM, as well as the calendar durations as defined in
    # the toQuantity function"): 1 month = 30 days, 1 year = 365 days.
    # UCUM 'mo'/'a' keep their mean-duration seconds. Mixed
    # calendar-vs-UCUM year/month pairs are rejected by the caller's
    # _mixed_calendar_ucum_year_month guard before reaching here.
    calendar = nodes.FP_Quantity._unanchored_duration_seconds(q.unit, q.value)
    if calendar is not None:
        return calendar
    unit = q.unit
    clean_unit = nodes.FP_Quantity._strip_unit_quotes(unit)
    if (
        unit not in nodes.FP_Quantity._ucum_base_conversion_factor
        and clean_unit not in nodes.FP_Quantity._ucum_base_conversion_factor
        # FP-02 SKEPTIC QA-003 (2026-08-16): multi-term/exponent UCUM units
        # ('m2/m', 'm3', 'g.m/s2') reduce through the base table too, so
        # §6.6.1/§6.6.2 arithmetic results compare per §6.1.1.
        and not nodes.FP_Quantity._unit_reduces_to_base(unit)
    ):
        return None
    converted = nodes.FP_Quantity.conv_unit_to_base(q.unit, q.value)
    return Decimal(str(converted.value)), converted.unit


def datetime_equality(ctx, x, y):
    datetime_x = x[0]
    datetime_y = y[0]
    if datetime_x is None or datetime_y is None:
        return None
    if type(datetime_x) not in DATETIME_NODES_LIST:
        v_x = util.get_data(datetime_x)
        if not isinstance(v_x, str):
            return None
        # FP-01 HISTORIAN QA-003 (2026-08-16): plain (untyped) Strings do
        # not implicitly convert to Time — the §5.5 conversion table marks
        # String→Date/DateTime/Time Explicit-only — so `@T14:34:28 =
        # '14:34:28'` is empty, matching the native engine. Date-like
        # strings keep the JSON-convenience coercion both engines apply
        # for Date/DateTime peers, and strings carrying FHIR type metadata
        # (ResourceNode) still participate in temporal comparison.
        if type(datetime_y) is nodes.FP_Time and not isinstance(
            datetime_x, nodes.ResourceNode
        ):
            return None
        datetime_x = nodes.FP_TimeBase.get_match_data(v_x)
    if type(datetime_y) not in DATETIME_NODES_LIST:
        v_y = util.get_data(datetime_y)
        if not isinstance(v_y, str):
            return None
        if type(datetime_x) is nodes.FP_Time and not isinstance(
            datetime_y, nodes.ResourceNode
        ):
            return None
        datetime_y = nodes.FP_TimeBase.get_match_data(v_y)
    if datetime_x is None or datetime_y is None:
        return None
    return datetime_x.equals(datetime_y)


def equal(ctx, a, b):
    equality_result = equality(ctx, a, b)
    return util.arraify(equality_result)


def unequal(ctx, a, b):
    equality_result = equality(ctx, a, b)
    unequality_result = None if equality_result is None else not equality_result
    return util.arraify(unequality_result)


def equival(ctx, a, b):
    equivalence_result = equivalence(ctx, a, b)
    return util.arraify(equivalence_result)


def unequival(ctx, a, b):
    equivalence_result = equivalence(ctx, a, b)
    unequivalence_result = None if equivalence_result is None else not equivalence_result
    return util.arraify(unequivalence_result)


def check_length(value):
    if len(value) > 1:
        raise FHIRPathError(
            "Was expecting no more than one element but got "
            + json.dumps(value)
            + ". Singleton was expected"
        )


def remove_duplicate_extension(list):
    """
    This is a temporary solution for cases where the list contains 2 items with the same key,
    like birthDate and _birthDate. Needs to be fixed to a better solution.
    """
    if len(list) == 2 and isinstance(list[1], nodes.ResourceNode) and "extension" in list[1].data:
        return list[:1]
    return list


def _get_comparison_data(value):
    """Return comparison data while preserving typed FHIR XML primitive numerics."""
    if isinstance(value, nodes.ResourceNode):
        type_info = value.get_type_info()
        type_name = type_info.name if type_info else None
        if isinstance(value.data, str):
            if type_name in {"dateTime", "instant"}:
                parsed = nodes.FP_DateTime(value.data)
                if parsed is None and nodes.FP_Date(value.data):
                    parsed = nodes.FP_DateTime(value.data + "T")
                return parsed if parsed is not None else value.data
            if type_name == "date":
                parsed = nodes.FP_Date(value.data)
                return parsed if parsed is not None else value.data
            if type_name == "time":
                parsed = nodes.FP_Time(value.data)
                return parsed if parsed is not None else value.data
            if type_name in {"integer", "integer64", "unsignedInt", "positiveInt"}:
                try:
                    return int(value.data)
                except ValueError:
                    return value.data
            if type_name == "decimal":
                try:
                    return Decimal(value.data)
                except Exception:
                    return value.data
    return util.get_data(value)


def typecheck(a, b):
    """
    Checks that the types of a and b are suitable for comparison in an
    inequality expression.  It is assumed that a check has already been made
    that there is at least one value in a and b.

    Parameters:
    a (list) - the left side of the inequality expression (which should be an array of one value)
    b (list) -  the right side of the inequality expression (which should be an array of one value)

    returns the singleton values of the arrays a, and b.  If one was an FP_Type and the other was convertible, the coverted value will be retureed
    """
    rtn = None

    a = remove_duplicate_extension(a)
    b = remove_duplicate_extension(b)

    check_length(a)
    check_length(b)

    a = _get_comparison_data(a[0])
    b = _get_comparison_data(b[0])

    # Try to convert Quantity dicts to FP_Quantity
    a_parsed = util.parse_value(a)
    b_parsed = util.parse_value(b)
    if isinstance(a_parsed, nodes.FP_Quantity) or isinstance(b_parsed, nodes.FP_Quantity):
        a = a_parsed
        b = b_parsed

    lClass = a.__class__
    rClass = b.__class__

    areNumbers = util.is_number(a) and util.is_number(b)

    if lClass != rClass and not areNumbers:
        d = None

        # TODO refactor
        # FP-03 SKEPTIC QA-002 (2026-08-16): time-shaped plain strings are NOT
        # coerced against FP_Time peers for ordering. Per the §5.5 conversion
        # table String→Time is Explicit-only, matching the pinned Time-vs-
        # String equality convention (FP-01 QA-003) and the native engine,
        # which signals the §6.2 type error for `@T... < 'hh:mm'` shapes.
        # Date/DateTime-shaped string coercion is a shared JSON-convenience
        # convention in BOTH engines and stays.
        if lClass == str and (rClass == nodes.FP_DateTime or rClass == nodes.FP_Date):
            d = nodes.FP_Date(a) or nodes.FP_DateTime(a)
            if d is not None:
                rtn = [d, b]
        elif rClass == str and (lClass == nodes.FP_DateTime or lClass == nodes.FP_Date):
            d = nodes.FP_Date(b) or nodes.FP_DateTime(b)
            if d is not None:
                rtn = [a, d]
        # Allow Date vs DateTime comparison - they are both FP_TimeBase types
        # The comparison will return empty ({}) when types don't match at the compare() level
        elif isinstance(a, nodes.FP_TimeBase) and isinstance(b, nodes.FP_TimeBase):
            rtn = [a, b]

        if rtn is None:
            raise FHIRPathError(
                'Type of "'
                + str(a)
                + '" ('
                + lClass.__name__
                + ') did not match type of "'
                + str(b)
                + '" ('
                + rClass.__name__
                + "). InequalityExpression"
            )

    if rtn is not None:
        return rtn

    return [a, b]


def _is_time_domain_mismatch(a, b):
    return (
        isinstance(a, nodes.FP_TimeBase)
        and isinstance(b, nodes.FP_TimeBase)
        and isinstance(a, nodes.FP_Time) != isinstance(b, nodes.FP_Time)
    )


def _compare(ctx, a, b, fp_check, py_op):
    """Shared comparison logic for lt, gt, lte, gte."""
    if len(a) == 0 or len(b) == 0:
        return []
    if len(a) > 1 or len(b) > 1:
        raise FHIRPathError("Comparison operators require singleton operands")
    if a[0] is None or b[0] is None:
        return []

    vals = typecheck(a, b)
    a0 = vals[0]
    b0 = vals[1]

    if isinstance(a0, bool) and isinstance(b0, bool):
        raise FHIRPathError("Comparison operators are not defined for Boolean operands")

    # FHIRPath Section 6.2 defines ordering within Date, DateTime, or Time
    # domains. Time-only values are not implicitly convertible to calendar
    # Date/DateTime values.
    if _is_time_domain_mismatch(a0, b0):
        return None

    if isinstance(a0, nodes.FP_Type):
        try:
            cmp_result = a0.compare(b0)
            if cmp_result is None:
                return None
            return fp_check(cmp_result)
        except TypeError:
            return None

    return py_op(a0, b0)


def lt(ctx, a, b):
    return _compare(ctx, a, b, lambda c: c == -1, lambda x, y: x < y)


def gt(ctx, a, b):
    return _compare(ctx, a, b, lambda c: c == 1, lambda x, y: x > y)


def lte(ctx, a, b):
    return _compare(ctx, a, b, lambda c: c <= 0, lambda x, y: x <= y)


def gte(ctx, a, b):
    return _compare(ctx, a, b, lambda c: c >= 0, lambda x, y: x >= y)
