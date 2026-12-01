"""FHIR4-126 — an aggregate over an element-rows define reads its NUMBERS, not its text.

An element-rows define's element type is a CQL DECLARATION; the list's PHYSICAL type is
whatever the define's body produced. A numeric FHIR property navigated out of a resource
transports as VARCHAR, so on the list

    define "V": [Observation] O return O.valueQuantity.value   // List<Decimal>, VARCHAR elements

the aggregate family split three ways over the same data — and the two engines AGREED on every
cell, so a parity probe could not see any of it:

===========================  ===========================================================
Sum / Avg / Product          BinderException: No function matches 'sum(VARCHAR)'
Count                        correct (it never looks at the element type)
Median / StdDev / Variance   correct (they TRY_CAST an element before aggregating)
Min / Max                    SILENTLY WRONG — ``list_min``/``list_max`` ordered the text
                             lexicographically: Min answered '120' and Max answered '80'
                             where CQL says 80 and 120
===========================  ===========================================================

That is the dangerous shape: no error, a plausible value, and both engines wrong together.

The lowering now widens the element list once, at the aggregate boundary
(``_numeric_element_list``), with ``list_transform(<list>, x -> TRY_CAST(x AS <element type>))``
— and Min/Max go through the same widened list instead of the bare lexicographic ``list_min``.
``TRY_CAST`` never raises, so a genuinely non-numeric element becomes NULL and is dropped by
the aggregates' existing ``IS NOT NULL`` filtering: for a define the author already declared
numeric that is the honest answer.

The cast cannot MANUFACTURE numeric evidence, and that part is pinned here too: the dispatch is
only reached for a definition whose element type really is ``List<Integer|Long|Decimal>``, so a
``List<String>`` define still gets the typed ``TranslationError`` it got before (``Min``/``Max``
over ``List<String>`` stay legal — Appendix B defines them for String, and text order is then the
right answer).

A Quantity list is a different list: it goes through the unit-aware ``quantityAdd`` /
``quantityCompare`` fold and is untouched by this change — the control below proves it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import duckdb
import pytest

from fhir4ds.cql.duckdb.tests.integration.wasm_runtime_helpers import no_python_connection

_SYSTEM = "http://unitsofmeasure.org"

#: Two observations whose only difference is the ORDER of the numbers: 120 then 80. Text order
#: and numeric order disagree, which is what makes Min/Max above answer the other one.
_OBSERVATIONS = (
    ("o1", 120, 120, "120"),
    ("o2", 80, 80, "80"),
)

LIBRARY = """library FHIR4_126 version '1.0'
using FHIR version '4.0.1'
context Patient

// `List<Decimal>` whose elements are the property's VARCHAR text.
define "V": [Observation] O return O.valueQuantity.value
// The same class in another CQL type: `List<Integer>`, VARCHAR elements.
define "I": [Observation] O return O.valueInteger
// The CONTROL: a Quantity list takes the unit-aware fold, not this path.
define "Q": [Observation] O return O.valueQuantity
// `List<String>` — Min/Max are legal for String (Appendix B) and text order is then correct.
define "S": [Observation] O return O.valueString

define "VCount": Count("V")
define "VSum": Sum("V")
define "VAvg": Avg("V")
define "VProduct": Product("V")
define "VMin": Min("V")
define "VMax": Max("V")

define "ICount": Count("I")
define "ISum": Sum("I")
define "IAvg": Avg("I")
define "IProduct": Product("I")
define "IMin": Min("I")
define "IMax": Max("I")

define "QCount": Count("Q")
define "QSum": Sum("Q")
define "QMin": Min("Q")
define "QMax": Max("Q")

define "SMin": Min("S")
"""

#: Column -> the answer CQL gives. Before this fix the three marked cells were a Binder Error and
#: the two Min/Max pairs were '120'/'80' (text order) on BOTH engines.
EXPECTED: dict[str, object] = {
    "VCount": 2,
    "VSum": Decimal("200"),      # was: BinderException sum(VARCHAR)
    "VAvg": Decimal("100"),      # was: BinderException sum(VARCHAR)
    "VProduct": Decimal("9600"),  # was: BinderException sum(VARCHAR)
    "VMin": Decimal("80"),       # was: '120'  (silently wrong, both engines)
    "VMax": Decimal("120"),      # was: '80'   (silently wrong, both engines)
    "ICount": 2,
    "ISum": 200,
    "IAvg": Decimal("100"),
    "IProduct": 9600,
    "IMin": 80,
    "IMax": 120,
    "QCount": 2,
    "SMin": "120",  # text order IS the answer for List<String>
}

#: The Quantity control compares by value, so its unit is asserted separately.
_QUANTITY_EXPECTED = {"QSum": 200.0, "QMin": 80.0, "QMax": 120.0}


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
    """The Python-supplement engine and the C++-only engine: the lowering must hold on both."""
    for label, build in (("python", _python_connection), ("c++", no_python_connection)):
        with build() as con:
            con.execute(
                "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
                "resource JSON, patient_ref VARCHAR)"
            )
            con.execute("INSERT INTO resources VALUES (?,?,?::JSON,?)", [
                "p1", "Patient",
                json.dumps({"resourceType": "Patient", "id": "p1"}), "p1",
            ])
            for observation_id, quantity, integer, text in _OBSERVATIONS:
                con.execute("INSERT INTO resources VALUES (?,?,?::JSON,?)", [
                    observation_id, "Observation",
                    json.dumps({
                        "resourceType": "Observation",
                        "id": observation_id,
                        "status": "final",
                        "subject": {"reference": "Patient/p1"},
                        "valueQuantity": {"value": quantity, "unit": "mm[Hg]",
                                          "code": "mm[Hg]", "system": _SYSTEM},
                        "valueInteger": integer,
                        "valueString": text,
                    }), "p1",
                ])
            yield label, con


def _population(
    con, columns: dict[str, str], library: str = LIBRARY
) -> tuple[dict[str, list], dict[str, str], str]:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(library)
    translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns=columns
    )
    cursor = con.execute(sql)
    names = [column[0] for column in cursor.description]
    types = {column[0]: column[1] for column in cursor.description}
    rows = cursor.fetchall()
    values = {
        column: [row[names.index(column)] for row in rows] for column in columns
    }
    return values, types, sql


def _answer(con, column: str) -> tuple[list, str | None, str, str]:
    """One column at a time: a binder error in ANY column kills the whole SELECT.

    Returns ``(values, column type, this define's CTE body, whole SQL)`` — the population SQL
    carries EVERY define's CTE, so the shape assertions must read the one under test (the
    ``SMin`` CTE legitimately holds a text ``list_min``, being a ``List<String>``).
    """
    values, types, sql = _population(con, {column: column})
    return values[column], types.get(column), _cte_body(sql, column), sql


_CTE_HEADER = re.compile(r'^"([^"]+)"\s+AS\b', re.M)


def _cte_body(sql: str, name: str) -> str:
    matches = list(_CTE_HEADER.finditer(sql))
    for index, match in enumerate(matches):
        if match.group(1) != name:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(sql)
        return sql[match.start():end]
    raise AssertionError(f"no CTE named {name!r} in the population SQL")


def _as_decimal(value: object) -> object:
    """DuckDB answers DECIMAL as ``Decimal``; normalize so scale does not matter."""
    if isinstance(value, Decimal):
        return value.normalize()
    return value


@pytest.mark.parametrize("column", sorted(EXPECTED))
def test_an_aggregate_over_a_numeric_element_rows_define_answers_its_numbers(
    column: str,
) -> None:
    for label, con in _engines():
        answers, _, _, _ = _answer(con, column)
        assert len(answers) == 1, f"[{label}] {column}: one patient row expected"
        actual = _as_decimal(answers[0])
        expected = EXPECTED[column]
        expected = _as_decimal(Decimal(expected)) if isinstance(expected, Decimal) else expected
        assert actual == expected, f"[{label}] {column}: {actual!r} != {expected!r}"


def test_the_silently_wrong_min_and_max_are_not_text_order() -> None:
    """The two cells that answered without an error: text order says '120' is the minimum.

    Pinned on both engines by name so a regression reads as what it is rather than as a
    confusing value mismatch on a shared parametrization.
    """
    for label, con in _engines():
        minimum, _, _, _ = _answer(con, "VMin")
        maximum, _, _, _ = _answer(con, "VMax")
        assert minimum[0] != "120" and maximum[0] != "80", (
            f"[{label}] Min/Max still order the element TEXT"
        )
        assert (_as_decimal(minimum[0]), _as_decimal(maximum[0])) == (
            Decimal("80"), Decimal("120"),
        ), f"[{label}] Min/Max are not the CQL minimum/maximum"


def test_the_element_list_is_cast_before_the_list_aggregate() -> None:
    """The mechanism: a TRY_CAST of the ELEMENT list, not of the aggregate's result.

    ``Sum``/``Product`` keep their own outer ``TRY_CAST`` (the CQL result width), so the
    assertion is about the aggregate's ARGUMENT.
    """
    shapes = {
        "VSum": ('list_aggregate(list_transform(', 'TRY_CAST(_v AS DECIMAL(38, 8))'),
        "VProduct": ('list_aggregate(list_transform(', 'TRY_CAST(_v AS DECIMAL(38, 8))'),
        "VMin": ('list_min(list_transform(', 'TRY_CAST(_v AS DECIMAL(38, 8))'),
        "VMax": ('list_max(list_transform(', 'TRY_CAST(_v AS DECIMAL(38, 8))'),
        "IAvg": ('list_aggregate(list_transform(', 'TRY_CAST(_v AS INTEGER)'),
        "IMin": ('list_min(list_transform(', 'TRY_CAST(_v AS INTEGER)'),
        "IMax": ('list_max(list_transform(', 'TRY_CAST(_v AS INTEGER)'),
    }
    for label, con in _engines():
        for column, (aggregate_shape, cast_shape) in shapes.items():
            _, _, cte, _ = _answer(con, column)
            assert aggregate_shape in cte, (
                f"[{label}] {column}: the aggregate does not read a widened element list"
            )
            assert cast_shape in cte, (
                f"[{label}] {column}: the element list is not cast to the CQL element type"
            )


def test_no_aggregate_is_lexicographic_over_the_raw_element_text() -> None:
    """The defect shape: ``list_min``/``list_max``/``list_aggregate`` over the raw value list."""
    for label, con in _engines():
        for column in ("VMin", "VMax", "VSum", "VProduct", "IAvg", "IMin", "IMax"):
            _, _, cte, _ = _answer(con, column)
            for shape in ("list_min((SELECT", "list_max((SELECT", "list_aggregate((SELECT"):
                assert shape not in cte, (
                    f"[{label}] {column}: {shape!r} aggregates the raw text elements"
                )


def test_a_quantity_list_still_takes_the_unit_aware_fold() -> None:
    """The control: a Quantity list never enters the numeric element cast.

    ``List<Quantity>`` is summed and compared by value (grams against milligrams), which is the
    pre-existing FHIR4-108 lowering — this card must leave it alone.
    """
    for label, con in _engines():
        for column, expected in _QUANTITY_EXPECTED.items():
            answers, _, cte, _ = _answer(con, column)
            value = json.loads(answers[0])
            assert value["value"] == expected, f"[{label}] {column}: {value}"
            assert value["unit"] == "mm[Hg]", f"[{label}] {column} lost its unit: {value}"
            assert "TRY_CAST(_v AS DECIMAL(38, 8))" not in cte, (
                f"[{label}] {column}: the Quantity list was numerically cast"
            )
        _, _, cte, _ = _answer(con, "QSum")
        assert "quantityAdd(" in cte, f"[{label}] QSum is not the unit-aware fold"


def test_a_string_element_rows_define_is_still_refused_by_a_numeric_aggregate() -> None:
    """No numeric evidence can be manufactured at the aggregate boundary.

    The cast is reached only for an element type that really is ``List<Integer|Long|Decimal>``,
    so the Appendix B element-type rules still fire first: a ``List<String>`` define is a TYPED
    translation error for every aggregate whose signature has no String overload. ``Min``/``Max``
    are defined for String and stay legal (``SMin`` above answers '120', which is text order and
    the right answer there).
    """
    from fhir4ds.cql.errors import TranslationError
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    refused = ("Sum", "Avg", "Product", "Median", "StdDev", "Variance")
    for aggregate in refused:
        cql = f"""library Refusal version '1.0'
using FHIR version '4.0.1'
context Patient
define "S": [Observation] O return O.valueString
define "T": {aggregate}("S")
"""
        library = parse_cql(cql)
        translator = CQLToSQLTranslator(connection=None, library_loader=lambda *args: None)
        with pytest.raises(TranslationError):
            translator.translate_library(library)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "FHIR4-126 residual: the element type of an INLINE query argument is not inferred, so "
        "`Min(([Observation] O return O.valueQuantity.value))` reaches the dispatcher with an "
        "unknown element type and keeps the lexicographic `list_min` on text. Fixing it means "
        "inferring a query's return-expression type, which is the `_static_list_element_types` "
        "widening that regressed CMS128 (see the CQL-20 HISTORIAN note) — a separate card, not "
        "this one. A sibling DEFINE of the same query IS typed and IS fixed (VMin above)."
    ),
)
def test_an_inline_query_argument_is_not_yet_typed() -> None:
    """The same numbers reached through an inline query argument still order as text."""
    library_cql = """library Inline version '1.0'
using FHIR version '4.0.1'
context Patient
define "InlineMin": Min(([Observation] O return O.valueQuantity.value))
"""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    for label, con in _engines():
        library = parse_cql(library_cql)
        translator = CQLToSQLTranslator(connection=con, library_loader=lambda *args: None)
        translator.translate_library(library)
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={"InlineMin": "InlineMin"}
        )
        cursor = con.execute(sql)
        names = [column[0] for column in cursor.description]
        values = [row[names.index("InlineMin")] for row in cursor.fetchall()]
        assert _as_decimal(values[0]) == Decimal("80"), f"[{label}] InlineMin: {values[0]!r}"


# ---------------------------------------------------------------------------
# A Quantity aggregate compared to a static Quantity literal.
#
# The numeric family above casts the element list at the aggregate boundary. A
# QUANTITY list transports as Quantity JSON TEXT, so its aggregate's value is a
# VARCHAR holding ``{"value":120,"unit":"mm[Hg]",...}``. Comparing that to a
# static Quantity literal is a CQL `>` between two Quantities (Appendix B §9.10)
# and must go through the unit-aware ``quantity_compare``; the translator only
# knows to do that if the AGGREGATE's static type is Quantity.
#
# It was not, so the two spellings failed differently — and neither failed
# loudly in the same way, which is why this is pinned explicitly:
#
#   inline   Max("V") > 100 'mm[Hg]'   BinderException: Cannot compare values of
#                                      type VARCHAR and type INTEGER_LITERAL
#   via alias  define T: Max("V")
#              T > 100 'mm[Hg]'        SILENTLY FALSE (TRY_CAST(<quantity JSON>
#                                      AS DOUBLE) -> NULL -> falsy)
#
# `_static_structural_type_name` now types an element-typed aggregate
# (Min/Max/Sum/Avg/Median/Mode/Product/StdDev/Variance/…) as its argument's
# element type, so both spellings reach ``quantity_compare``.
# ---------------------------------------------------------------------------

_QUANTITY_AGGREGATE_LIBRARY = """library FHIR4_126Q version '1.0'
using FHIR version '4.0.1'
context Patient

define "QtyVals": ([Observation] O return O.valueQuantity)
define "QtyMax": Max("QtyVals")

// The two spellings of the same comparison.
//
// The literal must be in the aggregate's own unit: `> 100 '1'` is an incompatible-dimension
// comparison, which CQL §9.10 answers NULL (pinned by the CQL-09 doctrine, not here).
define "InlineOver": Max("QtyVals") > 100 'mm[Hg]'
define "AliasOver": "QtyMax" > 100 'mm[Hg]'

// The under-threshold controls, so a comparison that always answered TRUE fails here.
define "InlineUnder": Max("QtyVals") < 100 'mm[Hg]'
define "AliasUnder": "QtyMax" < 100 'mm[Hg]'
"""

# `_OBSERVATIONS` carries 120 and 80 mm[Hg]; Max is 120.
_QUANTITY_AGGREGATE_EXPECTED = {
    "InlineOver": True,
    "AliasOver": True,
    "InlineUnder": False,
    "AliasUnder": False,
}


@pytest.mark.parametrize("column", sorted(_QUANTITY_AGGREGATE_EXPECTED))
def test_a_quantity_aggregate_compared_to_a_quantity_literal_is_unit_aware(column: str) -> None:
    expected = _QUANTITY_AGGREGATE_EXPECTED[column]
    for label, con in _engines():
        values, _, sql = _population(
            con, {column: column}, library=_QUANTITY_AGGREGATE_LIBRARY
        )
        assert len(values[column]) == 1, f"[{label}] {column}: one patient row expected"
        actual = values[column][0]
        assert actual is expected or bool(actual) is expected, (
            f"[{label}] {column}: {actual!r} != {expected!r}"
        )
        body = _cte_body(sql, column)
        assert "quantity_compare" in body or "quantityCompare" in body, (
            f"[{label}] {column}: comparison did not route through the unit-aware "
            f"helper:\n{body}"
        )
