"""WP-33(c) — a supplied parameter is bound by its DECLARED TYPE, not by its shape.

QA-025 taught the population translator to read a two-element JSON array as
``(start, end)`` interval bounds, because a browser/env caller supplies an
``Interval<Date>`` parameter that way. The rule keyed on the VALUE's shape, so it
fired for every two-element sequence: ``parameter "P" List<Integer>`` supplied
``[3, 4]`` bound as the interval ``('3', '4')`` and

    define "CountP": Count("P")     -- became COUNT(intervalFromBounds('3','4'))

counted interval COMPONENTS instead of elements (and ``"P"[0]`` returned the
first character of the interval JSON, ``'{'``). That is the one defect in this
area that changes a measure ANSWER rather than raising.

WHAT THIS CARD CHANGES. The interval reading is now gated on the parameter's
DECLARED type (``Interval<...>`` — or no contradicting declaration, i.e.
undeclared/``Any``, which is QA-025's caller shape). A list-typed parameter keeps
its list, in the same translation shape an AUTHORED default already takes
(``parameter "P" List<Integer> default {3, 4}`` reaches the translator as a
``ListExpression``), so ``Count``/indexing lower identically for a supplied value
and a default. A bare Python two-tuple, for a parameter that is not an interval,
is bound as a list too: ``_interval_parameter_binding_parts`` accepts ANY
two-tuple as bounds, so leaving it a tuple would re-introduce the same misread.

Both engines are exercised for every case: the Python-supplement registration and
the no-Python (browser/WASM) registration.

NOT asserted here (measured red BEFORE this card, still red after, owned
elsewhere): ``Sum("P")`` over a list PARAMETER lowers to a SQL row aggregate
(``SUM(TRY_CAST([3, 4] AS DOUBLE))``). It fails identically for an authored
``default {3, 4}``, so it is not this card's regression; it lives in the
aggregate operand recogniser (``expressions/_functions.py::_unwrap_list_source``,
which claims ``ListExpression``/``flatten``/set-operation arguments and not a
parameter reference). Kept visible as a strict xfail.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_PATIENTS = ("p1", "p2")

_HEADER = """library SuppliedParameterType version '1.0'
using FHIR version '4.0.1'
context Patient
"""

#: A required list parameter: every run supplies it.
_LIST_LIBRARY = _HEADER + """
parameter "P" List<Integer>
define "CountP": Count("P")
define "FirstP": "P"[0]
define "SecondP": "P"[1]
define "SumP": Sum("P")
"""

#: The same list, authored as a DEFAULT — the shape a supplied value must match.
_LIST_DEFAULT_LIBRARY = _HEADER + """
parameter "P" List<Integer> default {3, 4}
define "CountP": Count("P")
define "FirstP": "P"[0]
"""

_STRING_LIST_LIBRARY = _HEADER + """
parameter "S List" List<String>
define "CountS": Count("S List")
define "FirstS": "S List"[0]
"""

_INTERVAL_DATE_LIBRARY = _HEADER + """
parameter "I" Interval<Date>
define "StartI": start of "I"
define "EndI": end of "I"
define "InI": @2025-06-15 in "I"
define "BeforeI": Interval[@2020-01-01, @2020-12-31] before "I"
"""

_INTERVAL_INTEGER_LIBRARY = _HEADER + """
parameter "II" Interval<Integer>
define "StartII": start of "II"
define "EndII": end of "II"
define "InII": 3 in "II"
"""

_STRING_LIBRARY = _HEADER + """
parameter "S" String
define "SVal": "S"
define "SLen": Length("S")
"""

_QUANTITY_LIBRARY = _HEADER + """
parameter "Q" Quantity
define "QVal": "Q"
"""

#: An UNTYPED parameter: the historical (QA-025) coercion is preserved.
_ANY_LIBRARY = _HEADER + """
parameter "A" Any
define "StartA": start of ("A" as Interval<Date>)
"""

_DECIMAL_LIST_LIBRARY = _HEADER + """
parameter "D" List<Decimal>
define "CountD": Count("D")
"""


@contextmanager
def _python_connection():
    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    con = duckdb.connect()
    _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    try:
        yield con
    finally:
        con.close()


def _engines() -> Iterator[tuple[str, object]]:
    """The Python-supplement engine and the C++-only engine: the binding holds on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            for patient_id in _PATIENTS:
                con.execute(
                    "INSERT INTO resources VALUES (?,?,?::JSON,?)",
                    [patient_id, "Patient",
                     json.dumps({"resourceType": "Patient", "id": patient_id}), patient_id],
                )
            yield label, con


def _population(
    con, text: str, column: str, parameters: dict[str, object] | None = None
) -> tuple[dict[str, object], str]:
    """Every patient's answer for one column, plus the SQL that produced it."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(text)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={column: column}, parameters=parameters or {}
    )
    cursor = con.execute(sql)
    names = [entry[0] for entry in cursor.description]
    answers = {
        str(row[0]): row[names.index(column)] for row in cursor.fetchall()
    }
    assert set(answers) == set(_PATIENTS), f"{column}: patients {sorted(answers)}"
    return answers, sql


def _assert_answer(con, text, column, expected, context, parameters=None) -> str:
    answers, sql = _population(con, text, column, parameters)
    for patient_id, answer in answers.items():
        assert answer == expected, (
            f"{context}: {column} for {patient_id}: {answer!r}, expected {expected!r}"
        )
    return sql


# ---------------------------------------------------------------------------
# Referee 1: a two-element List parameter IS the list
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("spelling", ["list", "tuple"])
def test_two_element_list_integer_parameter_is_the_list(spelling: str) -> None:
    """`[3, 4]` (and the Python tuple `(3, 4)`) is two elements, never interval bounds."""
    supplied = [3, 4] if spelling == "list" else (3, 4)
    for label, con in _engines():
        context = f"[{label}] {spelling}"
        # Count counts ELEMENTS.
        sql = _assert_answer(con, _LIST_LIBRARY, "CountP", 2, context, {"P": supplied})
        assert "intervalFromBounds" not in sql, f"{context}: the list was bound as an interval"
        # Indexing addresses elements.
        _assert_answer(con, _LIST_LIBRARY, "FirstP", 3, context, {"P": supplied})
        _assert_answer(con, _LIST_LIBRARY, "SecondP", 4, context, {"P": supplied})


def test_a_two_element_supplied_list_answers_like_the_authored_default() -> None:
    """The supplied value lowers the way `default {3, 4}` already lowers."""
    for label, con in _engines():
        default_sql = _assert_answer(con, _LIST_DEFAULT_LIBRARY, "CountP", 2, f"[{label}] default")
        supplied_sql = _assert_answer(con, _LIST_LIBRARY, "CountP", 2, f"[{label}] supplied", {"P": [3, 4]})
        for spelling, sql in (("default", default_sql), ("supplied", supplied_sql)):
            assert "len([3, 4])" in sql, f"[{label}] {spelling}: {sql.count('len(')} x len(): {sql}"
        _assert_answer(con, _LIST_DEFAULT_LIBRARY, "FirstP", 3, f"[{label}] default")
        _assert_answer(con, _LIST_LIBRARY, "FirstP", 3, f"[{label}] supplied", {"P": [3, 4]})


def test_two_element_string_list_parameter_is_the_list() -> None:
    """`List<String>`: two strings are two elements, not a start/end pair."""
    for label, con in _engines():
        _assert_answer(con, _STRING_LIST_LIBRARY, "CountS", 2, f"[{label}]", {"S List": ["b", "a"]})
        _assert_answer(con, _STRING_LIST_LIBRARY, "FirstS", "b", f"[{label}]", {"S List": ["b", "a"]})


@pytest.mark.xfail(
    strict=True,
    reason="Sum over a list PARAMETER lowers to a row aggregate "
    "(`SUM(TRY_CAST([3, 4] AS DOUBLE))`) — identically for a list parameter with an "
    "authored default, so it predates and outlives this card's binding gate. The "
    "aggregate operand recogniser (expressions/_functions.py::_unwrap_list_source) "
    "claims ListExpression/flatten/set-operation arguments and not a parameter "
    "reference; remove this marker when it learns one.",
)
def test_sum_over_a_two_element_list_parameter() -> None:
    """A known gap OUTSIDE this card, kept visible: the list VALUE binding is correct."""
    for label, con in _engines():
        _assert_answer(con, _LIST_LIBRARY, "SumP", 7, f"[{label}]", {"P": [3, 4]})


# ---------------------------------------------------------------------------
# Referee 2 (QA-025, the regression this gate must not cause): intervals still
# coerce from a two-element JSON array
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "supplied",
    [["2025-01-01", "2025-12-31"], ("2025-01-01", "2025-12-31")],
    ids=["json-array", "python-tuple"],
)
def test_interval_date_parameter_supplied_as_a_pair_still_coerces(supplied) -> None:
    """`Interval<Date>` supplied `[start, end]` is the interval, on both engines."""
    for label, con in _engines():
        parameters = {"I": supplied}
        start_sql = _assert_answer(con, _INTERVAL_DATE_LIBRARY, "StartI", "2025-01-01", f"[{label}]", parameters)
        assert "intervalFromBounds" in start_sql, f"[{label}] the interval parameter lost its bounds"
        _assert_answer(con, _INTERVAL_DATE_LIBRARY, "EndI", "2025-12-31", f"[{label}]", parameters)
        # An interval OPERATOR over the bound interval, both directions.
        _assert_answer(con, _INTERVAL_DATE_LIBRARY, "InI", True, f"[{label}]", parameters)
        _assert_answer(con, _INTERVAL_DATE_LIBRARY, "BeforeI", True, f"[{label}]", parameters)


def test_interval_date_parameter_supplied_as_a_dict_still_coerces() -> None:
    """The `{"start","end"}` spelling (devserver/Parameters input) is unchanged."""
    for label, con in _engines():
        parameters = {"I": {"start": "2025-01-01", "end": "2025-12-31"}}
        _assert_answer(con, _INTERVAL_DATE_LIBRARY, "StartI", "2025-01-01", f"[{label}]", parameters)
        _assert_answer(con, _INTERVAL_DATE_LIBRARY, "EndI", "2025-12-31", f"[{label}]", parameters)
        _assert_answer(con, _INTERVAL_DATE_LIBRARY, "InI", True, f"[{label}]", parameters)


def test_interval_integer_parameter_supplied_as_a_pair_still_coerces() -> None:
    """`Interval<Integer>` supplied `[1, 5]` keeps its integer bounds."""
    for label, con in _engines():
        parameters = {"II": [1, 5]}
        sql = _assert_answer(con, _INTERVAL_INTEGER_LIBRARY, "StartII", "1", f"[{label}]", parameters)
        assert "intervalFromBounds" in sql, f"[{label}] the interval parameter lost its bounds"
        _assert_answer(con, _INTERVAL_INTEGER_LIBRARY, "EndII", "5", f"[{label}]", parameters)
        _assert_answer(con, _INTERVAL_INTEGER_LIBRARY, "InII", True, f"[{label}]", parameters)


def test_untyped_parameter_keeps_the_historical_interval_coercion() -> None:
    """`Any` has no declaration contradicting interval bounds: QA-025's behaviour stands."""
    for label, con in _engines():
        _assert_answer(
            con, _ANY_LIBRARY, "StartA", "2025-01-01", f"[{label}]", {"A": ["2025-01-01", "2025-12-31"]}
        )


# ---------------------------------------------------------------------------
# Referee 3: declared non-collection types are untouched
# ---------------------------------------------------------------------------


def test_string_parameter_is_untouched() -> None:
    """A two-CHARACTER string is a string: it is not a sequence of bounds."""
    for label, con in _engines():
        sql = _assert_answer(con, _STRING_LIBRARY, "SVal", "ab", f"[{label}]", {"S": "ab"})
        assert "intervalFromBounds" not in sql, f"[{label}] a String parameter was bound as an interval"
        _assert_answer(con, _STRING_LIBRARY, "SLen", 2, f"[{label}]", {"S": "ab"})


def test_quantity_parameter_supplied_a_two_element_list_is_a_list() -> None:
    """A two-element list for a `Quantity` is a list of two values, not interval bounds."""
    for label, con in _engines():
        sql = _assert_answer(con, _QUANTITY_LIBRARY, "QVal", [3, 4], f"[{label}]", {"Q": [3, 4]})
        assert "intervalFromBounds" not in sql, f"[{label}] a Quantity parameter was bound as an interval"


# ---------------------------------------------------------------------------
# Referee 4: a typed null and an empty list still bind
# ---------------------------------------------------------------------------


def test_typed_null_list_parameter_binds() -> None:
    """`None` for a list parameter is an empty list (not an interval pair)."""
    for label, con in _engines():
        _assert_answer(con, _LIST_LIBRARY, "CountP", 0, f"[{label}]", {"P": None})


def test_empty_list_parameter_binds() -> None:
    """`[]` for a list parameter is the empty list."""
    for label, con in _engines():
        _assert_answer(con, _LIST_LIBRARY, "CountP", 0, f"[{label}]", {"P": []})
        _assert_answer(con, _LIST_LIBRARY, "FirstP", None, f"[{label}]", {"P": []})


def test_two_element_decimal_list_parameter_is_the_list() -> None:
    """Non-integer scalars take the same route (`List<Decimal>` supplied two values)."""
    from decimal import Decimal

    for label, con in _engines():
        _assert_answer(
            con, _DECIMAL_LIST_LIBRARY, "CountD", 2, f"[{label}]", {"D": [Decimal("1.5"), Decimal("2.5")]}
        )


def test_the_operations_envelope_reaches_the_same_gate() -> None:
    """QA-025's caller path (`translate_cql`, i.e. evaluate_library) binds the same way.

    That envelope passes user parameters through unchanged into
    ``translate_library_to_population_sql`` (operations/capabilities/translate.py:203),
    so both directions are pinned here rather than only at the translator API.
    """
    from fhir4ds.operations.capabilities.translate import translate_cql
    from fhir4ds.operations.envelopes import LibraryText

    listed = translate_cql(
        [],
        LibraryText(name="TwoElementParameter", text=_LIST_LIBRARY),
        audit_mode="population",
        output_columns={"CountP": "CountP"},
        parameters={"P": [3, 4]},
    )
    assert listed.ok, listed.diagnostics
    assert "len([3, 4])" in listed.sql, listed.sql
    assert "intervalFromBounds" not in listed.sql

    interval = translate_cql(
        [],
        LibraryText(name="TwoElementParameterInterval", text=_INTERVAL_DATE_LIBRARY),
        audit_mode="population",
        output_columns={"StartI": "StartI"},
        parameters={"I": ["2025-01-01", "2025-12-31"]},
    )
    assert interval.ok, interval.diagnostics
    assert "intervalFromBounds" in interval.sql, interval.sql
