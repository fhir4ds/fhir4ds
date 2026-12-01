"""FHIR4-127 — a supplied two-element value is an Interval only when the DECLARATION says so.

QA-025 made a browser's `Interval<Date>` work by coercing any two-element Python value into the
`(start, end)` tuple the interval lowering expects. It fired whatever the parameter was declared:
`List<Integer>` supplied `[3, 4]` bound as the interval `('3', '4')`, so `Count`/`Sum` were a
GROUP BY binder error and `First`/indexing answered the first CHARACTER of the interval JSON
(`'{'`, `'"'`).

The coercion is now gated on the declared type — `Interval<...>` coerces, `Any`/undeclared
coerces (that is QA-025's caller), everything else keeps the value the caller supplied, which is
the plain list the list-parameter resolver already lowers. Nothing is synthesised: an earlier
attempt that rebuilt a supplied list as a `ListExpression` of literals overrode
`CoreMixin._parameter_list_reference_ast` and broke the lane's whole suite.

Referees (both engines):

- the declared-list rows below answer as CQL 1.5 Appendix B says, and lower to the same SQL as
  the authored default — `test_wp33_list_parameter_operand.py` is the full matrix for that;
- the interval spellings (JSON list, tuple, `{"start","end"}` dict) still coerce, proven by
  `start of` / `end of` / `in` VALUES and by the `intervalFromBounds` call in the SQL;
- `"Measurement Period"` supplied as a JSON array is unchanged.

The harness is the WP-33 file's, so the two referees cannot drift apart.
"""

from __future__ import annotations

import json

import pytest

from fhir4ds.cql.duckdb.tests.integration.test_wp33_list_parameter_operand import (
    _HEADER,
    _PATIENTS,
    _answer,
    _assert_answer,
    _assert_same,
    _engines,
    _library,
    _quantity,
    _run,
)

_MP = ("2024-01-01T00:00:00", "2024-12-31T23:59:59")

#: (declaration, value supplied at run time, expression, the spec's answer) — the referee table.
#: A one-element and an empty list never took the two-element branch and are here so the gate
#: cannot be "fixed" by narrowing the coercion to the wrong shape.
_TWO_ELEMENT_LIST: list[tuple[str, list[object], str, object]] = [
    ("List<Integer>", [3, 4], 'Count("P")', 2),
    ("List<Integer>", [3, 4], 'Sum("P")', 7),
    ("List<Integer>", [3, 4], 'First("P")', 3),
    ("List<Integer>", [3, 4], '"P"[1]', 4),
    ("List<Integer>", [3], 'Count("P")', 1),
    ("List<Integer>", [], 'Count("P")', 0),
    ("List<Integer>", [], 'Sum("P")', None),
    ("List<String>", ["a", "b"], 'Count("P")', 2),
    ("List<String>", ["a", "b"], "Combine(\"P\", '|')", "a|b"),
    ("List<Quantity>", [_quantity(2.5, "mg"), _quantity(500, "mg")], 'Count("P")', 2),
    (
        "List<Quantity>",
        [_quantity(2.5, "mg"), _quantity(500, "mg")],
        'Sum("P")',
        _answer(502.5, "mg"),
    ),
]


def _ids(cases: list[tuple]) -> list[str]:
    return [f"{case[0]}: {case[1]!r} {case[2]}" for case in cases]


def _lowered_as_an_interval(sql: str | None) -> bool:
    """True when the supplied parameter was lowered through the interval constructor.

    The referee libraries hold one parameter and one define, so the marker can only come from
    that binding; a boolean define projects no value column, which is why this is asked of the
    whole statement rather than of one projection line.
    """
    assert sql, "the library did not translate"
    return "intervalFromBounds" in sql


@pytest.mark.parametrize(
    ("declaration", "supplied", "template", "expected"),
    _TWO_ELEMENT_LIST,
    ids=_ids(_TWO_ELEMENT_LIST),
)
def test_a_two_element_list_of_a_declared_list_parameter_is_the_list(
    declaration: str, supplied: list[object], template: str, expected: object
) -> None:
    """`[3, 4]` for a `List<Integer>` is the list `{3, 4}`, never the interval `('3','4')`."""
    for label, con in _engines():
        context = f"[{label}] {declaration} supplied {supplied!r}: {template}"
        answers, sql, error = _run(con, _library(declaration, template), {"P": supplied})
        _assert_answer(context, answers, error, expected, template)
        assert not _lowered_as_an_interval(sql), (
            f"{context}: a list parameter was lowered as an interval\n{sql}"
        )


@pytest.mark.parametrize(
    ("declaration", "supplied"),
    [("List<Integer>", [3, 4]), ("List<String>", ["a", "b"])],
    ids=["integers", "strings"],
)
def test_a_two_element_list_lowers_as_the_authored_default(
    declaration: str, supplied: list[object]
) -> None:
    """The supplied spelling is the default's OWN node: same SQL, same answers."""
    defaults = {
        "List<Integer>": ("List<Integer> default {3, 4}", ["Count", "Sum", "First", "index"]),
        "List<String>": ("List<String> default {'a', 'b'}", ["Count", "Combine"]),
    }
    default_declaration, consumers = defaults[declaration]
    expressions = {
        "Count": 'Count("P")',
        "Sum": 'Sum("P")',
        "First": 'First("P")',
        "index": '"P"[1]',
        "Combine": "Combine(\"P\", '|')",
    }
    for consumer in consumers:
        template = expressions[consumer]
        for label, con in _engines():
            context = f"[{label}] {declaration} supplied {supplied!r} vs its default: {template}"
            authored = _run(con, _library(default_declaration, template), None)
            _assert_same(context, authored, _run(con, _library(declaration, template), {"P": supplied}))
            assert not _lowered_as_an_interval(authored[1]), context


def test_a_two_element_tuple_of_a_declared_list_parameter_is_the_list() -> None:
    """The tuple branch has the same defect: `(3, 4)` for a `List<Integer>` is a sequence, and a
    tuple LEFT as a tuple is re-claimed as interval bounds by `_interval_parameter_binding_parts`
    (it accepts any two-element tuple), so it is kept as the list it spells."""
    for label, con in _engines():
        for template, expected in (('Count("P")', 2), ('Sum("P")', 7), ('First("P")', 3)):
            context = f"[{label}] List<Integer> supplied (3, 4): {template}"
            tuple_answers, tuple_sql, error = _run(
                con, _library("List<Integer>", template), {"P": (3, 4)}
            )
            _assert_answer(context, tuple_answers, error, expected, template)
            list_answers, list_sql, _ = _run(con, _library("List<Integer>", template), {"P": [3, 4]})
            assert tuple_sql == list_sql, f"{context}: tuple and list spellings differ"
            assert not _lowered_as_an_interval(tuple_sql), context
            assert tuple_answers == list_answers, context


#: (declaration, supplied array, expression, the spec's answer, does the lowering spell the
#: interval constructor) — `start of` / `end of` fold to the BOUND itself, which is the same
#: coercion seen from the other side (a supplied list yields no scalar bound).
_INTERVAL_ARRAY: list[tuple[str, list[object], str, object, bool]] = [
    ("Interval<Date>", ["2024-01-01", "2024-12-31"], 'start of "P"', "2024-01-01", False),
    ("Interval<Date>", ["2024-01-01", "2024-12-31"], 'end of "P"', "2024-12-31", False),
    ("Interval<Date>", ["2024-01-01", "2024-12-31"], '@2024-06-01 in "P"', True, True),
    ("Interval<Integer>", [1, 5], '3 in "P"', True, True),
    ("Interval<DateTime>", list(_MP), '"P" contains @2024-06-01T10:00:00', True, True),
]


@pytest.mark.parametrize(
    ("declaration", "supplied", "template", "expected", "spells_constructor"),
    _INTERVAL_ARRAY,
    ids=[f"{case[0]}: {case[2]}" for case in _INTERVAL_ARRAY],
)
def test_an_interval_supplied_as_a_json_array_still_coerces(
    declaration: str,
    supplied: list[object],
    template: str,
    expected: object,
    spells_constructor: bool,
) -> None:
    """What QA-025 exists for: a browser's JSON array IS the interval — by VALUE, and where the
    lowering builds one, by the `intervalFromBounds` call in the SQL."""
    for label, con in _engines():
        context = f"[{label}] {declaration} supplied {supplied!r}: {template}"
        answers, sql, error = _run(con, _library(declaration, template), {"P": supplied})
        _assert_answer(context, answers, error, expected, template)
        assert _lowered_as_an_interval(sql) == spells_constructor, context


@pytest.mark.parametrize(
    ("declaration", "supplied", "template", "expected"),
    [
        ("Interval<Date>", ("2024-01-01", "2024-12-31"), '@2024-06-01 in "P"', True),
        ("Interval<Integer>", {"start": 1, "end": 5}, '3 in "P"', True),
        (
            "Interval<DateTime>",
            {"start": _MP[0], "end": _MP[1]},
            '"P" contains @2024-06-01T10:00:00',
            True,
        ),
        (
            "Interval<DateTime>",
            (_MP[0], _MP[1]),
            '"P" contains @2024-06-01T10:00:00',
            True,
        ),
    ],
    ids=["tuple", "dict", "dict DateTime", "tuple DateTime"],
)
def test_the_other_interval_spellings_are_unchanged(
    declaration: str, supplied: object, template: str, expected: object
) -> None:
    """A tuple and a `{"start","end"}` dict are intervals for a declared Interval, as before."""
    for label, con in _engines():
        context = f"[{label}] {declaration} supplied {supplied!r}: {template}"
        answers, sql, error = _run(con, _library(declaration, template), {"P": supplied})
        _assert_answer(context, answers, error, expected, template)
        assert _lowered_as_an_interval(sql), context


def test_a_measurement_period_supplied_as_a_json_array_is_unchanged() -> None:
    """The corpus's own parameter shape: `"Measurement Period"` from a JSON array still bounds
    the measure (QA-025's real caller), and a birth date outside it is not during."""
    for label, con in _engines():
        # The shared fixture's patients carry no birthDate; the `during` referee needs one.
        con.execute(
            "UPDATE resources SET resource = ?::JSON",
            [json.dumps({"resourceType": "Patient", "id": _PATIENTS[0], "birthDate": "1990-01-01"})],
        )
        for template, expected in (
            ('@2024-06-01T00:00:00 in "MP"', True),
            ('Patient.birthDate during "MP"', False),
        ):
            context = f"[{label}] Measurement Period supplied {list(_MP)!r}: {template}"
            text = _HEADER + f'parameter "MP" Interval<DateTime>\ndefine "R": {template}\n'
            answers, sql, error = _run(con, text, {"MP": list(_MP)})
            _assert_answer(context, answers, error, expected, template)
            assert _lowered_as_an_interval(sql), context


def test_an_any_parameter_keeps_the_coercion() -> None:
    """A parameter declared `Any` (like an undeclared one) has no declaration to contradict the
    caller's two-element value: QA-025's caller keeps working."""
    for label, con in _engines():
        context = f"[{label}] Any supplied an interval-shaped array"
        text = _HEADER + 'parameter "P" Any\ndefine "R": "P" is Interval<Date>\n'
        answers, sql, error = _run(con, text, {"P": ["2024-01-01", "2024-12-31"]})
        _assert_answer(context, answers, error, True, '"P" is Interval<Date>')
        assert _lowered_as_an_interval(sql), context
