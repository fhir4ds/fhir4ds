"""v0.0.33 second code review (round 3, remediation engineer Q1 "cql_r3") —
three-surface pins for REV2B-001..007 and REV2A-001/002/005/006/007.

Every runtime test runs on the three surfaces (C++ only, desktop, Python
only). The rules, each pinned by its spec text:

* Expand without ``per`` (CQL 1.5 §9.10): "If the per argument is null, a per
  value will be constructed based on the coarsest precision of the boundaries
  of the intervals in the input set" — a Time interval at second precision
  steps by a second, at millisecond precision by a millisecond (REV2B-002).
* The expand cap is a REFUSAL for every Integer/Long/Decimal expansion
  whatever is known statically (ADR 0009: a bounded result is named and
  refused, never truncated or uncapped; REV2B-001, REV2B-003).
* Equivalent (§5.4): "When comparing quantities with different units, convert
  to the least granular unit and then compare the resulting decimal values
  using decimal semantics" (REV2A-001).
* Add (§6.1): "the dimensions of each quantity must be the same" — two
  spellings of degree Celsius are one unit (REV2A-002).
* The CQL DateTime range is @0001-01-01T00:00:00.0 .. @9999-12-31T23:59:59.999
  (§1.7): an evaluation-zone spelling outside it is not a value (REV2A-007).

The native halves (REV2B-002/003, REV2A-001/007) are plain assertions on the
rebuilt bundles (source ``e217f4e2c9f``). The one exception is the LIST form of
the year-zero expansion (REV2A-007 residual, ``ExpandIntervalListJson``): its
``[cpp_only-list]`` / ``[desktop-list]`` cells carry ``_pending_native`` until
the cql bundle is rebuilt; they xfail STRICTLY and name the mark to drop.
"""

from __future__ import annotations

import json
import re

import duckdb
import pytest

from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.parser import parse_expression
from fhir4ds.cql.translator import translate_cql

from .test_cql_tests_915af70_runtime_parity import connection  # noqa: F401  (three-surface fixture)

LIB = "library T\ncontext Patient\n"


class NativePending(Exception):
    """Raised on a native surface for a half the rebuilt bundle has not landed yet."""


def _pending_native(request, issue: str) -> None:
    """A native surface before the rebuild: a STRICT xfail claim, not a skip.

    Attached at run time to the native-surface node only; after the rebuild the
    cell passes and `[XPASS(strict)]` fails it, naming the mark to drop.
    """
    if str(request.node.callspec.params["connection"]) == "python_only":
        return
    request.node.add_marker(pytest.mark.xfail(strict=True, raises=NativePending))
    raise NativePending(f"{issue}: native half pending rebuild (cql bundle, both slots)")


def _sql(expression: str, preamble: str = "") -> str:
    return translate_cql(f"{LIB}{preamble}define X: {expression}")["X"].to_sql()


def _one(con, sql: str):
    return con.execute(f"SELECT ({sql})").fetchone()[0]


def _value(con, sql: str):
    """A list-valued define as a Python list."""
    raw = _one(con, sql)
    return json.loads(raw) if isinstance(raw, str) else raw


def _q(value: str, unit: str) -> str:
    return "parse_quantity('%s')" % json.dumps(
        {"value": float(value) if "." in value or "e" in value else int(value),
         "unit": unit, "system": "http://unitsofmeasure.org"}
    )


def _iv(low: str, high: str, closed: bool = True) -> str:
    brackets = ("[", "]") if closed else ("(", "]")
    return f"intervalFromBounds('{low}', '{high}', {str(closed).upper()}, TRUE)"


REFUSAL = re.compile(
    r"would produce more than 10000 points; the result is refused, not truncated "
    r"\(the expand cap is 10000 points\)\. Narrow the interval or use a larger per\."
)


def _assert_refused(con, sql: str) -> None:
    try:
        con.execute(f"SELECT ({sql})").fetchone()
    except duckdb.Error as exc:
        assert REFUSAL.search(str(exc)), str(exc)
        return
    pytest.fail("answered an expansion past the cap")


# --------------------------------------------------------------------------
# REV2B-001 — the cap holds for a bound whose value is not static
# --------------------------------------------------------------------------

LO_PARAMETER = "parameter Lo Integer default 1\n"

RUNTIME_INTEGER_BOUNDS = [
    "expand({Interval[Coalesce(1, 2), 2000000]})",
    "expand({Interval[1 + 1, 2000000]})",
    "expand({Interval[ToInteger('1'), 2000000]})",
    "expand({Interval[Length('ab') - 1, 2000000]})",
    "expand({Interval[Lo, 2000000]})",
]


@pytest.mark.parametrize("expression", RUNTIME_INTEGER_BOUNDS,
                         ids=["coalesce", "sum", "to-integer", "length", "parameter"])
def test_non_static_integer_bound_takes_the_bounded_engine_expand(expression):
    sql = _sql(expression, LO_PARAMETER)
    assert "generate_series" not in sql, sql
    assert "expand1(" in sql, sql


@pytest.mark.parametrize("expression", RUNTIME_INTEGER_BOUNDS,
                         ids=["coalesce", "sum", "to-integer", "length", "parameter"])
def test_non_static_integer_bound_past_the_cap_is_refused_at_run_time(connection, expression):
    # Coalesce(1, 2) once materialised 2,000,000 intervals here.
    _assert_refused(connection, _sql(expression, LO_PARAMETER))


@pytest.mark.parametrize(("expression", "points"), [
    ("expand({Interval[Coalesce(1, 2), 3]})", (1, 2, 3)),
    ("expand({Interval[1 + 1, 4]})", (2, 3, 4)),
    ("expand({Interval[Coalesce(1, 2) * 1, 3]})", (1, 2, 3)),
], ids=["coalesce", "sum", "product"])
def test_non_static_integer_bound_under_the_cap_answers_unit_intervals(connection, expression, points):
    assert _value(connection, _sql(expression)) == [
        {"low": n, "high": n, "lowClosed": True, "highClosed": True} for n in points
    ]


@pytest.mark.parametrize("expression", [
    "expand({Interval[0, 19999999]})",
    "expand({Interval[-1, 2000000]})",
    "expand({Interval[0.0, 0.5]})",
    "expand({Interval[@2020-01-01T00:00:00.000, @2020-01-01T00:00:30.000]})",
    "expand({Interval[@T00:00:00.000, @T00:00:10.000]})",
], ids=["integer", "negated", "decimal", "datetime-ms", "time-ms"])
def test_a_static_width_past_the_cap_is_a_typed_translation_error(expression):
    with pytest.raises(TranslationError, match=r"past the engine cap of 10000 points"):
        _sql(expression)


# REV2B-007: the refusal names the authored bounds (a negated literal is not `?`).
def test_the_static_refusal_names_the_authored_bounds():
    with pytest.raises(TranslationError) as raised:
        _sql("expand({Interval[-1, 2000000]})")
    assert "expand of Interval[-1, 2000000]" in str(raised.value)


# --------------------------------------------------------------------------
# REV2B-002 / REV2B-003 — the default `per` follows the point type
# --------------------------------------------------------------------------

DEFAULT_PER_CASES = [
    # (expression, expected list of [low, high])
    ("expand({Interval[@T00, @T02]})", [["T00", "T00"], ["T01", "T01"], ["T02", "T02"]]),
    ("expand({Interval[@T00:00, @T00:02]})", [["T00:00", "T00:00"], ["T00:01", "T00:01"], ["T00:02", "T00:02"]]),
    ("expand({Interval[@T00:30, @T02]})", [["T00", "T00"], ["T01", "T01"], ["T02", "T02"]]),
    ("expand({Interval[@T00:00:00, @T00:00:02]})",
     [["T00:00:00", "T00:00:00"], ["T00:00:01", "T00:00:01"], ["T00:00:02", "T00:00:02"]]),
    ("expand({Interval[@T00:00:00.000, @T00:00:00.002]})",
     [[f"T00:00:00.00{s}", f"T00:00:00.00{s}"] for s in range(3)]),
    ("expand({Interval[@2018-01-01, @2018-01-04]})",
     [[f"2018-01-0{d}", f"2018-01-0{d}"] for d in range(1, 5)]),
    ("expand({Interval[@2018-01-01T00:00:00, @2018-01-01T00:00:02]})",
     [[f"2018-01-01T00:00:0{s}", f"2018-01-01T00:00:0{s}"] for s in range(3)]),
    ("expand({Interval[@2018-01-01T00:00:00.000, @2018-01-01T00:00:00.002]})",
     [[f"2018-01-01T00:00:00.00{s}", f"2018-01-01T00:00:00.00{s}"] for s in range(3)]),
]
DEFAULT_PER_IDS = ["time-hour", "time-minute", "time-hour-high-minute-low", "time-second",
                   "time-millisecond", "date-day", "datetime-second", "datetime-millisecond"]
@pytest.mark.parametrize(("case_id", "expression", "expected"),
                         [(i, e, x) for i, (e, x) in zip(DEFAULT_PER_IDS, DEFAULT_PER_CASES)],
                         ids=DEFAULT_PER_IDS)
def test_expand_without_per_steps_by_the_coarsest_boundary_precision(connection, case_id, expression,
                                                                      expected):
    got = _value(connection, _sql(expression))
    assert [[iv["low"], iv["high"]] for iv in got] == expected


def test_a_millisecond_time_interval_spans_its_whole_range(connection):
    got = _value(connection, _sql("expand({Interval[@T00:00:00.000, @T00:00:02.000]})"))
    assert len(got) == 2001
    assert (got[0]["low"], got[-1]["high"]) == ("T00:00:00.000", "T00:00:02.000")


MIXED_DECIMAL = ["expand({Interval[1.0, 3]})", "expand({Interval[1, 3.0]})", "expand({Interval[1.0, 3.0]})"]


@pytest.mark.parametrize("expression", MIXED_DECIMAL, ids=["decimal-low", "decimal-high", "both-decimal"])
def test_a_mixed_decimal_integer_interval_has_the_decimal_point_type(expression):
    # Interval[1.0, 3] reached the engines as a Decimal-low / Integer-high
    # pair and they answered `[]`; the Decimal rule (step 10^-8) is a refusal.
    with pytest.raises(TranslationError, match=r"about 200000001 points"):
        _sql(expression)


@pytest.mark.parametrize("sql", [
    f"expand1([{_iv('1.0', '3')}])",
    f"expand1([{_iv('1', '3.0')}])",
], ids=["decimal-low", "decimal-high"])
def test_the_engines_refuse_a_mixed_decimal_integer_pair_at_run_time(connection, sql):
    _assert_refused(connection, sql)


@pytest.mark.parametrize("low", ["1.0", "1"], ids=["decimal-low", "integer-low"])
def test_a_mixed_pair_with_a_per_answers_decimal_points(connection, low):
    per = "parse_quantity('{\"value\": 0.00001, \"unit\": \"\"}')"
    got = _value(connection, f"expand([{_iv(low, '1.00002')}], {per})")
    assert [iv["low"] for iv in got] == [1.0, 1.00001, 1.00002]


# --------------------------------------------------------------------------
# REV2B-004 — a DateTime parameter bound keeps its written precision
# --------------------------------------------------------------------------

DAY_MP = 'parameter "MP" Interval<DateTime> default Interval[@2024-01-01T, @2024-06-30T]\n'


def test_a_day_precision_datetime_parameter_bound_is_cql_text():
    sql = _sql('@2024-03-01T in "MP"', DAY_MP)
    assert "'2024-01-01T'" in sql and "'2024-06-30T'" in sql, sql
    assert "CAST('2024-01-01T' AS TIMESTAMP)" not in sql, sql


@pytest.mark.parametrize(("expression", "expected"), [
    ('@2024-03-01T in "MP"', True),
    ('@2024-07-01T in "MP"', False),
    ('start of "MP"', "2024-01-01T"),
    ('end of "MP"', "2024-06-30T"),
], ids=["in", "out", "start", "end"])
def test_a_day_precision_datetime_parameter_interval_evaluates(connection, expression, expected):
    assert _one(connection, _sql(expression, DAY_MP)) == expected


# --------------------------------------------------------------------------
# REV2B-005 / REV2B-006 — one `as` production; the per as authored text
# --------------------------------------------------------------------------


def test_as_binds_tighter_than_addition_and_is_forms_stay():
    assert str(parse_expression("1 + 2 as Integer")) == str(parse_expression("1 + (2 as Integer)"))
    assert str(parse_expression("O.value as Quantity mod 1 'g/L'")) == \
        str(parse_expression("(O.value as Quantity) mod 1 'g/L'"))
    assert str(parse_expression("5 is Integer")) == str(parse_expression("5 is Integer"))


def test_an_as_after_an_is_type_does_not_parse():
    # `expression 'as' typeSpecifier` is a term; `X is T as U` is not grammatical.
    from fhir4ds.cql.errors import ParseError
    with pytest.raises(ParseError):
        parse_expression("5 is Integer as Long")


@pytest.mark.parametrize("per", ["100000000000000000000.0", "0.00000001", "2.5"], ids=["1e20", "step", "fraction"])
def test_the_function_form_per_is_authored_fixed_point_text(per):
    sql = _sql(f"expand({{Interval[0, 20]}}, {per})")
    assert f'"value": {per}' in sql, sql
    assert not re.search(r"\d[eE][+-]", sql), sql


# --------------------------------------------------------------------------
# REV2A-001 — year/month equivalence converts to the least granular unit
# --------------------------------------------------------------------------

LEAST_GRANULAR_EQUIVALENT = [
    ("1", "mo", "30.4375", "d", True),
    ("1", "a", "365.25", "d", True),
    ("1", "mo", "730.5", "h", True),
    ("1", "year", "8766", "h", True),
    ("1", "mo", "2629800", "s", True),
    ("1", "mo", "43830", "min", True),
    ("12", "mo", "1", "a", False),
    # controls: the corpus pins
    ("1", "year", "1", "a", True),
    ("1", "year", "365", "days", True),
    ("1", "month", "30", "days", True),
]


@pytest.mark.parametrize(("v1", "u1", "v2", "u2", "expected"), LEAST_GRANULAR_EQUIVALENT,
                         ids=[f"{v1}-{u1}-{v2}-{u2}" for v1, u1, v2, u2, _ in LEAST_GRANULAR_EQUIVALENT])
def test_year_month_equivalence_compares_in_days(connection, v1, u1, v2, u2, expected):
    assert _one(connection, f"quantityCompare({_q(v1, u1)}, {_q(v2, u2)}, '~')") is expected


# --------------------------------------------------------------------------
# REV2A-002 — degC is the pint spelling of Cel
# --------------------------------------------------------------------------

AFFINE_SUMS = [
    ("5", "Cel", "5", "degC", "10.0", "Cel", "0.0"),
    ("5", "degC", "5", "Cel", "10.0", "degC", "0.0"),
    ("5", "Cel", "5", "Cel", "10.0", "Cel", "0.0"),
    ("5", "degC", "5", "degC", "10.0", "degC", "0.0"),
]


@pytest.mark.parametrize(("v1", "u1", "v2", "u2", "sum_value", "unit", "difference"), AFFINE_SUMS,
                         ids=[f"{u1}-{u2}" for _, u1, _, u2, _, _, _ in AFFINE_SUMS])
def test_celsius_spellings_sum_in_the_left_unit(connection, v1, u1, v2, u2, sum_value, unit, difference):
    added = json.loads(_one(connection, f"quantityAdd({_q(v1, u1)}, {_q(v2, u2)})"))
    assert (added["value"], added["unit"]) == (float(sum_value), unit)
    subtracted = json.loads(_one(connection, f"quantitySubtract({_q(v1, u1)}, {_q(v2, u2)})"))
    assert (subtracted["value"], subtracted["unit"]) == (float(difference), unit)


# --------------------------------------------------------------------------
# REV2A-005 / REV2A-006 / REV2A-007 — error hygiene at the range edges
# --------------------------------------------------------------------------


def test_equivalence_of_a_31_digit_quantity_answers(connection):
    # raised InvalidOperation out of the UDF on Python; native answers True.
    assert _one(connection, f"quantityCompare({_q('1e30', 'g')}, {_q('1e30', 'g')}, '~')") is True


def test_a_zero_uncertain_product_is_unsigned_zero_text(connection):
    assert _one(connection, "cqlUncertainMultiply('0', '-2.5')") == "0"


YEAR_ONE = ("0001-01-01T00:30:00+05:00", "0001-01-01T01:00:00Z")


def test_duration_between_year_one_bounds_with_offsets_is_the_elapsed_time(connection):
    # raised OverflowError on Python (the UTC spelling of the first bound is
    # in year 0); the elapsed time of the two instants is 330 minutes.
    assert int(_one(connection, f"cqlDurationBetween('{YEAR_ONE[0]}', '{YEAR_ONE[1]}', 'minutes')")) == 330
    assert int(_one(connection, f"cqlDifferenceBetween('{YEAR_ONE[0]}', '{YEAR_ONE[1]}', 'minutes')")) == 330


YEAR_ONE_PER = "parse_quantity('{\"value\": 1.0, \"unit\": \"minute\"}')"
# (form, sql builder)
YEAR_ONE_FORMS = [
    ("list", lambda iv: f"expand1([{iv}])"),
    ("points", lambda iv: f"expand_points({iv}, {YEAR_ONE_PER})"),
]


@pytest.mark.parametrize(("form", "build"), YEAR_ONE_FORMS, ids=[form for form, _ in YEAR_ONE_FORMS])
def test_expand_of_a_year_one_interval_in_year_zero_is_null(connection, request, form, build):
    # The evaluation-zone spelling of the low bound is @0000-12-31T19:30Z:
    # not a CQL DateTime (§1.7 range), so no point of the expansion is a value
    # — on the list form and the single-interval point form alike. The list
    # form used to `continue` past the NullOpt and answer `[]`.
    if form == "list":
        _pending_native(request, "REV2A-007: ExpandIntervalListJson propagates a NULL expansion")
    assert _one(connection, build(_iv(*YEAR_ONE))) is None


@pytest.mark.parametrize("year_one_first", [False, True], ids=["last", "first"])
def test_expand_of_a_list_with_a_year_zero_element_is_null(connection, request, year_one_first):
    # A NULL expansion of ONE element is a NULL scalar, never that element dropped.
    _pending_native(request, "REV2A-007: ExpandIntervalListJson propagates a NULL expansion")
    good = _iv("2024-01-01T00:00:00", "2024-01-01T02:00:00")
    bad = _iv(*YEAR_ONE)
    elements = [bad, good] if year_one_first else [good, bad]
    assert _one(connection, f"expand1([{', '.join(elements)}])") is None


NULL_BOUND_FORMS = [
    ("closed", "intervalFromBounds('2024-01-01T00', NULL, TRUE, TRUE)"),
    ("open", "intervalFromBounds('2024-01-01T00', NULL, TRUE, FALSE)"),
]


@pytest.mark.parametrize(("bracket", "null_bound"), NULL_BOUND_FORMS, ids=[b for b, _ in NULL_BOUND_FORMS])
def test_a_null_bound_element_of_a_list_is_excluded_whatever_the_bracket(connection, bracket, null_bound):
    # CQL 1.5 §9 Expand: "If the list of intervals contains nulls, they will be
    # excluded" — the skip of a null-bound ELEMENT is not the NULL propagation.
    got = _value(connection, f"expand1([{null_bound}, {_iv('2024-01-01T00', '2024-01-01T02')}])")
    assert [iv["low"] for iv in got] == ["2024-01-01T00", "2024-01-01T01", "2024-01-01T02"]


@pytest.mark.parametrize("bound", ["0001-01-01", "0001-01-01T00:30"], ids=["date", "datetime"])
def test_a_year_one_point_is_written_with_four_digits(connection, bound):
    got = _value(connection, f"expand1([{_iv(bound, bound)}])")
    assert [iv["low"] for iv in got] == [bound]
