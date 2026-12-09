"""v0.0.29 QA wave 1, domain 3 — list sources, element typing, interval points.

Each class pins one finding from the release-sweep QA reports
(``qa_issues_d03.json``). Every class fails on the pre-fix tree for the reason
named in its docstring; the fix and the pin are one change.

* :class:`TestQueryDefineElementType` — QA-D03-001 (HIGH, silent wrong answer):
  a query-valued define loses its ELEMENT type, so typed membership answers
  FALSE while its string spelling answers TRUE.
* :class:`TestJsonListSourceConsumers` — QA-D03-002/003/004 (HIGH/MEDIUM):
  the ``expand``/``collapse`` JSON-array source is coerced for
  ``exists``/``Count``/``First``/``Last`` only.
* :class:`TestPointIntervalPromotion` — QA-D03-005 (MEDIUM): six interval
  operators do not promote a point operand to ``[p, p]``.
* :class:`TestNestedLiteralQuerySource` — QA-D03-006 (MEDIUM): a
  literal-bodied nested query source with any clause becomes a scalar
  subquery.

The two engines are the Python supplements and the no-Python C++
registration (``cpp`` here is a superset: no FHIRPath UDFs), exactly as the
sibling FHIR4-70/92 referees do — the translator is shared, so a translator
defect reproduces identically on both.
"""

from __future__ import annotations

import json

import pytest

from .wasm_runtime_helpers import no_python_connection

_PREAMBLE = """library V0029Q1 version '1.0.0'
using FHIR version '4.0.1'
context Patient

"""

_EPILOGUE = """
define "Initial Population": exists (Patient)
define "Denominator": "Initial Population"
define "Numerator": true
"""


def _connections():
    """Python-supplement and no-Python engines."""
    from contextlib import contextmanager

    import duckdb

    from fhir4ds.cql.duckdb.extension import _register_python_supplements

    @contextmanager
    def _py():
        con = duckdb.connect()
        _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
        try:
            yield con
        finally:
            con.close()

    yield from ((_py(), "python"), (no_python_connection(), "no_python"))


def _populate(con, resources) -> None:
    con.execute(
        "CREATE OR REPLACE TABLE resources (id VARCHAR, resourceType VARCHAR, "
        "resource JSON, patient_ref VARCHAR)"
    )
    for r in resources:
        ref = (r.get("subject") or {}).get("reference", "")
        patient_ref = ref.split("/")[-1] or None
        con.execute(
            "INSERT INTO resources VALUES (?,?,?::JSON,?)",
            [r["id"], r["resourceType"], json.dumps(r), patient_ref],
        )


def _evaluate(con, cql_text: str, columns) -> dict:
    """Translate one library and return ``{patient_id: {column: value}}``."""
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(cql_text)
    translator = CQLToSQLTranslator(connection=con)
    translator.translate_library(library)
    sql = translator.translate_library_to_population_sql(
        library=library, output_columns={c: c for c in columns}
    )
    # Keep DuckDB's default strictness (FHIR4-48/53 doctrine): a shape defect
    # must not be masked by a permissive harness flag.
    con.execute("SET scalar_subquery_error_on_multiple_rows=true")
    cursor = con.execute(sql)
    names = [d[0] for d in cursor.description]
    return {row[0]: dict(zip(names[1:], row[1:])) for row in cursor.fetchall()}


# ---------------------------------------------------------------------------
# QA-D03-001
# ---------------------------------------------------------------------------

_TYPED_DEFINES = """
define "Ints": ([Observation] O return O.valueInteger)
define "Strs": ([Observation] O return O.status)
define "Dates": ([Observation] O return O.issued)
define "Decs": ([Observation] O return (O.valueQuantity.value as Decimal))
define "AnyV": ([Observation] O return O.value)
"""

_TYPED_CONSUMERS = {
    # Integer element type
    "IntIn": '10 in "Ints"',
    "IntContains": '"Ints" contains 30',
    "IntIncludedIn": '{10} included in "Ints"',
    "IntIntersect": 'Count("Ints" intersect {10})',
    "IntExcept": 'Count("Ints" except {10})',
    "IntInAsString": '\'10\' in "Ints"',
    # String element type (already worked — regression guard)
    "StrIn": '\'amended\' in "Strs"',
    # Date element type
    "DateIn": '@2024-01-02 in "Dates"',
    # Decimal element type
    "DecIn": '1.5 in "Decs"',
    # A genuinely Any element type must keep its current answer
    "AnyIn": '10 in "AnyV"',
}

_TYPED_RESOURCES = [
    {"resourceType": "Patient", "id": "p1", "gender": "female"},
    {"resourceType": "Patient", "id": "p2", "gender": "male"},
    {
        "resourceType": "Observation",
        "id": "o1",
        "subject": {"reference": "Patient/p1"},
        "status": "final",
        "issued": "2024-01-02",
        "valueInteger": 10,
        "valueQuantity": {"value": 1.5, "unit": "mg"},
    },
    {
        "resourceType": "Observation",
        "id": "o2",
        "subject": {"reference": "Patient/p1"},
        "status": "amended",
        "issued": "2024-03-05",
        "valueInteger": 30,
        "valueQuantity": {"value": 2.5, "unit": "mg"},
    },
]


class TestQueryDefineElementType:
    """QA-D03-001: a query-valued define keeps its declared ELEMENT type.

    ``define "Ints": ([Observation] O return O.valueInteger)`` is
    ``List<Integer>`` (the inference layer already types it), but the element
    travels through ``fhirpath_text`` (VARCHAR). Before the fix the hoisted
    per-patient list aggregated those VARCHARs and declared
    ``result_type = "List<Any>"``, so a TYPED needle never equalled a member:

        "Ints" -> ['10', '30']          (text)
        10 in "Ints"    -> FALSE        (expected TRUE)
        '10' in "Ints"  -> TRUE         (the inverted proof)

    CQL 1.5.3 Appendix B In/Contains/Includes use ``=`` over the list's
    DECLARED element type, so the string spelling answering TRUE while the
    Integer spelling answers FALSE is the defect signature.
    """

    def test_typed_membership_over_a_query_define(self):
        text = (
            _PREAMBLE
            + _TYPED_DEFINES
            + "".join(f'define "{n}": {e}\n' for n, e in _TYPED_CONSUMERS.items())
            + _EPILOGUE
        )
        for ctx, label in _connections():
            with ctx as con:
                _populate(con, _TYPED_RESOURCES)
                rows = _evaluate(con, text, list(_TYPED_CONSUMERS))

                p1 = rows["p1"]
                assert p1["IntIn"] is True, (
                    f"{label}: 10 in Ints is {p1['IntIn']!r} — Ints is "
                    f"List<Integer> and 10 IS an element"
                )
                assert p1["IntContains"] is True, f"{label}: Ints contains 30"
                assert p1["IntIncludedIn"] is True, (
                    f"{label}: {{10}} included in Ints"
                )
                assert p1["IntIntersect"] == 1, (
                    f"{label}: Count(Ints intersect {{10}}) = "
                    f"{p1['IntIntersect']!r}"
                )
                assert p1["IntExcept"] == 1, (
                    f"{label}: Count(Ints except {{10}}) = {p1['IntExcept']!r}"
                )
                # The inverted proof: the elements must NOT be comparable as
                # text once the element type is Integer.
                assert p1["IntInAsString"] is False, (
                    f"{label}: '10' in Ints is {p1['IntInAsString']!r} — a "
                    f"String needle is not an Integer element"
                )
                assert p1["StrIn"] is True, f"{label}: String element list"
                assert p1["DateIn"] is True, (
                    f"{label}: @2024-01-02 in Dates is {p1['DateIn']!r}"
                )
                assert p1["DecIn"] is True, (
                    f"{label}: 1.5 in Decs is {p1['DecIn']!r}"
                )
                # A genuinely `Any` element type is unchanged: the elements are
                # the transported choice values, and 10 is not one of them.
                assert p1["AnyIn"] is False, (
                    f"{label}: an Any-typed define must keep its current answer"
                )

                # p2 owns no Observation: every list is empty.
                p2 = rows["p2"]
                assert p2["IntIn"] is False, f"{label}: p2 has no Ints"
                assert p2["IntExcept"] == 0, f"{label}: p2 IntExcept"

    def test_the_declared_element_type_is_carried_and_cast(self):
        """Shape pin: the emitted SQL casts to the declared element type."""
        text = (
            _PREAMBLE
            + _TYPED_DEFINES
            + 'define "IntIn": 10 in "Ints"\n'
            + 'define "StrIn": \'amended\' in "Strs"\n'
            + _EPILOGUE
        )
        from fhir4ds.cql.parser import parse_cql
        from fhir4ds.cql.translator.translator import CQLToSQLTranslator

        for ctx, label in _connections():
            with ctx as con:
                library = parse_cql(text)
                translator = CQLToSQLTranslator(connection=con)
                translator.translate_library(library)
                sql = translator.translate_library_to_population_sql(
                    library=library,
                    output_columns={"IntIn": "IntIn", "StrIn": "StrIn"},
                )
                assert "TRY_CAST(_lst_src.value AS INTEGER)" in sql, (
                    f"{label}: the Integer define's list must cast its elements "
                    f"to INTEGER; got:\n{sql}"
                )
                # A String element needs no cast (its text IS the value).
                assert "TRY_CAST(_lst_src.value AS VARCHAR)" not in sql, label


# ---------------------------------------------------------------------------
# QA-D03-002 / 003 / 004 — the JSON-array list source
# ---------------------------------------------------------------------------

_JSON_LIST_CONSUMERS = {
    # membership (was FALSE: the elements were the VARCHAR text '1'/'2')
    "In": "1 in expand Interval[1, 2] per 1",
    "InMiss": "9 in expand Interval[1, 2] per 1",
    "Contains": "expand Interval[1, 2] per 1 contains 1",
    "Includes": "expand Interval[1, 2] per 1 includes 1",
    "ProperlyIncludes": "expand Interval[1, 2] per 1 properly includes {1}",
    "IncludedIn": "{1} included in expand Interval[1, 2] per 1",
    # set operations
    "Union": "Count({9} union expand Interval[1, 2] per 1)",
    "Except": "Count(expand Interval[1, 2] per 1 except {1})",
    "Intersect": "Count(expand Interval[1, 2] per 1 intersect {1})",
    "Distinct": "Count(distinct expand Interval[1, 2] per 1)",
    # subsetting (was '[' — the first CHARACTER of the JSON text)
    "Take": "Take(expand Interval[1, 2] per 1, 1)",
    "Skip": "Skip(expand Interval[1, 2] per 1, 1)",
    "Tail": "Tail(expand Interval[1, 2] per 1)",
    "Indexer": "expand Interval[1, 2] per 1[0]",
    "Length": "Length(expand Interval[1, 2] per 1)",
    # aggregates (Sum/Min raised Binder errors)
    "Sum": "Sum(expand Interval[1, 2] per 1)",
    "Min": "Min(expand Interval[1, 2] per 1)",
    "Max": "Max(expand Interval[1, 2] per 1)",
    # element types other than Integer keep their own comparison space
    "TemporalIn": "@2024-01-02 in expand Interval[@2024-01-01, @2024-01-03] per day",
    "DecimalIn": "1.5 in expand Interval[1.5, 2.5] per 1",
    # a query-valued define reaching `includes` (ConversionException ... "NULL"[])
    "DefineIncludes": "\"Strs\" includes 'amended'",
}

_JSON_LIST_EXPECTED = {
    "In": True,
    "InMiss": False,
    "Contains": True,
    "Includes": True,
    "ProperlyIncludes": True,
    "IncludedIn": True,
    "Union": 3,
    "Except": 1,
    "Intersect": 1,
    "Distinct": 2,
    "Take": [1.0],
    "Skip": [2.0],
    "Tail": [2.0],
    "Indexer": 1.0,
    "Length": 2,
    "Sum": 3.0,
    "Min": 1.0,
    "Max": 2.0,
    "TemporalIn": True,
    "DecimalIn": True,
}


class TestJsonListSourceConsumers:
    """QA-D03-002/003/004: the JSON-array list source, for EVERY consumer.

    ``expand`` / ``collapse`` return a JSON-array **VARCHAR**, and
    ``_coerce_json_list_source`` is the one place a list consumer parses it.
    Only ``exists``/``Count``/``First``/``Last`` and the equality/membership
    lowerings went through it, so the rest of the family either character-sliced
    the text (``Take(expand …, 1)`` answered ``'['``) or binder-failed:

        "Strs" includes 'amended'          ConversionException … "NULL"[]
        expand … includes 1                Cannot mix INTEGER_LITERAL and "NULL"[]
        expand … properly includes {1}     array_length(VARCHAR)
        Sum(expand …)                      patient_id must appear in the GROUP BY
        Min(expand …)                      list_aggr(VARCHAR, STRING_LITERAL)
        Count(distinct expand …)           UNNEST() for correlated expressions
        Count({9} union expand …)          lists of types INTEGER[] and VARCHAR[]

    The element TYPE matters as much as the coercion: ``expand`` of an Integer
    interval is ``List<Integer>`` (CQL 1.5.3 §19.10 ``Expand`` returns
    ``List<T>``), but a ``["VARCHAR"]`` cast makes 1 the text ``'1'`` and a
    typed needle never equals it (``1 in expand Interval[1, 2] per 1`` was
    FALSE while ``'1' in …`` was TRUE). The expand lowering records the point
    type on its call (``json_list_element_type``) for the helper to parse with.
    """

    def test_every_list_consumer_parses_the_json_array_source(self):
        text = (
            _PREAMBLE
            + _TYPED_DEFINES
            + "".join(
                f'define "{name}": {expr}\n'
                for name, expr in _JSON_LIST_CONSUMERS.items()
            )
            + _EPILOGUE
        )
        for ctx, label in _connections():
            with ctx as con:
                _populate(con, _TYPED_RESOURCES)
                rows = _evaluate(con, text, list(_JSON_LIST_CONSUMERS))
                for name, expected in _JSON_LIST_EXPECTED.items():
                    actual = rows["p1"][name]
                    if isinstance(actual, tuple):
                        actual = list(actual)
                    assert actual == expected, (
                        f"{label}: {name} ({_JSON_LIST_CONSUMERS[name]}) = "
                        f"{actual!r}, expected {expected!r}"
                    )
                # "Strs" is per patient: p1 has an 'amended' Observation, p2
                # only 'final'/'cancelled'.
                assert rows["p1"]["DefineIncludes"] is True, label
                assert rows["p2"]["DefineIncludes"] is False, label

    def test_the_expand_point_type_decides_the_parsed_element_type(self):
        """Shape pin: a numeric expansion is parsed as numbers, a temporal one as text."""
        text = (
            _PREAMBLE
            + 'define "NumIn": 1 in expand Interval[1, 2] per 1\n'
            + 'define "DayIn": @2024-01-02 in '
            'expand Interval[@2024-01-01, @2024-01-03] per day\n'
            + 'define "NumSum": Sum(expand Interval[1, 2] per 1)\n'
            + _EPILOGUE
        )
        from fhir4ds.cql.parser import parse_cql
        from fhir4ds.cql.translator.translator import CQLToSQLTranslator

        for ctx, label in _connections():
            with ctx as con:
                library = parse_cql(text)
                translator = CQLToSQLTranslator(connection=con)
                translator.translate_library(library)
                sql = translator.translate_library_to_population_sql(
                    library=library,
                    output_columns={"NumIn": "NumIn", "DayIn": "DayIn", "NumSum": "NumSum"},
                )
                assert "from_json(expand_points(" in sql, label
                assert '\'["DOUBLE"]\'' in sql, (
                    f"{label}: an Integer expansion must parse as DOUBLE "
                    f"numbers; got:\n{sql}"
                )
                assert '\'["VARCHAR"]\'' in sql, (
                    f"{label}: a Date expansion keeps its ISO text; got:\n{sql}"
                )


# ---------------------------------------------------------------------------
# QA-D03-005 — point operands of the interval family
# ---------------------------------------------------------------------------

_POINT_CONSUMERS = {
    # the six operators that did not promote a point (Binder: No function
    # matches 'intervalOverlaps(VARCHAR, INTEGER_LITERAL)')
    "Overlaps": "Interval[1, 5] overlaps 3",
    "Meets": "Interval[1, 5] meets 6",
    "MeetsBefore": "Interval[1, 5] meets before 3",
    "OverlapsBefore": "Interval[1, 5] overlaps before 3",
    "OverlapsAfter": "Interval[1, 5] overlaps after 3",
    "IntersectPoint": "PointFrom(Interval[1, 5] intersect 3)",
    # except of a properly-contained point yields null (§19.12 single-interval rule)
    "ExceptPoint": "IsNull(Interval[1, 5] except 3)",
    # siblings whose point overloads already existed: unchanged controls
    "Before": "Interval[1, 5] before 9",
    "After": "Interval[6, 9] after 3",
    "Includes": "Interval[1, 5] includes 3",
    "ProperlyIncludes": "Interval[1, 5] properly includes 3",
    "IncludedIn": "3 included in Interval[1, 5]",
    "During": "3 during Interval[1, 5]",
    "In": "3 in Interval[1, 5]",
    # official fixtures anchor the rule for the family
    # (IntegerIntervalPointAfterTrue / IntegerIntervalAfterPointTrue)
    "FixturePointAfter": "12 after Interval[1, 10]",
    "FixtureAfterPoint": "Interval[11, 20] after 5",
    # a genuine interval right operand still takes the interval overload
    "IntervalMeets": "Interval[1, 5] meets Interval[6, 10]",
    "IntervalOverlaps": "Interval[1, 5] overlaps Interval[5, 7]",
}

_POINT_EXPECTED = {
    "Overlaps": True,
    "Meets": True,
    "MeetsBefore": False,
    "OverlapsBefore": True,
    "OverlapsAfter": True,
    "IntersectPoint": '3',
    "ExceptPoint": True,
    "Before": True,
    "After": True,
    "Includes": True,
    "ProperlyIncludes": True,
    "IncludedIn": True,
    "During": True,
    "In": True,
    "FixturePointAfter": True,
    "FixtureAfterPoint": True,
    "IntervalMeets": True,
    "IntervalOverlaps": True,
}


class TestPointIntervalPromotion:
    """QA-D03-005: a POINT beside an interval is the degenerate ``[point, point]``.

    CQL 1.5.3 Appendix B spells ``overlaps`` / ``meets`` / ``meets before`` /
    ``overlaps before`` / ``overlaps after`` / ``except`` / ``intersect`` over
    ``Interval<T>``, and the reference engine promotes a point operand (the
    official fixtures pin it for the sibling ``before``/``after`` family:
    ``IntegerIntervalAfterPointTrue`` is ``Interval[11, 20] after 5`` and
    ``IntegerIntervalPointAfterTrue`` is ``12 after Interval[1, 10]``).

    Without the promotion the point reached the UDF as an ``INTEGER_LITERAL``
    and the call did not bind, while ``before``/``after``/``includes``/
    ``included in``/``during``/``in`` — whose point overloads exist — answered.
    """

    def test_point_operands_promote_to_degenerate_intervals(self):
        text = (
            _PREAMBLE
            + "".join(
                f'define "{name}": {expr}\n'
                for name, expr in _POINT_CONSUMERS.items()
            )
            + _EPILOGUE
        )
        for ctx, label in _connections():
            with ctx as con:
                _populate(con, _TYPED_RESOURCES)
                rows = _evaluate(con, text, list(_POINT_CONSUMERS))
                for name, expected in _POINT_EXPECTED.items():
                    actual = rows["p1"][name]
                    assert actual == expected, (
                        f"{label}: {name} ({_POINT_CONSUMERS[name]}) = "
                        f"{actual!r}, expected {expected!r}"
                    )

    def test_the_point_side_is_wrapped_by_the_translator(self):
        text = (
            _PREAMBLE
            + 'define "OverlapsPoint": Interval[1, 5] overlaps 3\n'
            + 'define "OverlapsInterval": Interval[1, 5] overlaps Interval[3, 4]\n'
            + _EPILOGUE
        )
        from fhir4ds.cql.parser import parse_cql
        from fhir4ds.cql.translator.translator import CQLToSQLTranslator

        for ctx, label in _connections():
            with ctx as con:
                library = parse_cql(text)
                translator = CQLToSQLTranslator(connection=con)
                translator.translate_library(library)
                sql = translator.translate_library_to_population_sql(
                    library=library,
                    output_columns={
                        "OverlapsPoint": "OverlapsPoint",
                        "OverlapsInterval": "OverlapsInterval",
                    },
                )
                point_call = sql.split("intervalOverlaps(")[1]
                assert "intervalFromBounds" in point_call.split(")")[0] or (
                    "intervalFromBounds" in point_call[:400]
                ), (
                    f"{label}: the point operand must be promoted to "
                    f"intervalFromBounds; got:\n{sql}"
                )
                # An interval right operand is untouched (exactly two
                # intervalFromBounds calls, one per side).
                assert sql.count("intervalFromBounds(") == 4, (
                    f"{label}: expected the point promotion plus the three "
                    f"interval literals; got:\n{sql}"
                )


# ---------------------------------------------------------------------------
# QA-D03-006 — a nested literal query source with a clause
# ---------------------------------------------------------------------------

_NESTED_CONSUMERS = {
    # works today (no clause references the alias)
    "Plain": "Count(from (from {1,2,3} N return N) M)",
    # every clause spelling raised "More than one row returned by a subquery"
    "Where": "Count(from (from {1,2,3} N return N) M where M > 1)",
    "Let": "Count(from (from {1,2,3} N return N) M let Y: M return Y)",
    "Return": "Count(from (from {1,2,3} N return N) M return M)",
    "WhereReturn": "Count(from (from {1,2,3} N return N) M where M > 1 return M)",
    "WhereSort": "First(from (from {1,2,3} N return N) M where M > 1 sort by M desc)",
    "Sort": "First(from (from {1,2,3} N return N) M sort by M desc)",
    # control: a plain literal source
    "LiteralSource": "Count(from {1,2,3} M where M > 1)",
}

_NESTED_EXPECTED = {
    "Plain": 3,
    "Where": 2,
    "Let": 3,
    "Return": 3,
    "WhereReturn": 2,
    "WhereSort": 3,
    "Sort": 3,
    "LiteralSource": 2,
}


class TestNestedLiteralQuerySource:
    """QA-D03-006: a nested literal query source binds its alias per ELEMENT.

    CQL 1.5.3 §4: a query source may be any list-valued expression and the
    where/let/return clauses belong to the OUTER query. ``Count(from (from
    {1,2,3} N return N) M)`` answered 3, but adding any clause that references
    ``M`` raised ``More than one row returned by a subquery used as an
    expression``: the alias was bound to the nested query's multi-row scalar
    subquery instead of to one element at a time. The define spelling, a plain
    literal source and a retrieve-bodied nested source all worked, which is what
    isolated the defect to the nested-LITERAL source shape.
    """

    def test_nested_literal_source_binds_the_alias_per_element(self):
        prelude = 'define "Nested": (from {1,2,3} N return N)\n'
        text = (
            _PREAMBLE
            + prelude
            + "".join(
                f'define "{name}": {expr}\n'
                for name, expr in _NESTED_CONSUMERS.items()
            )
            + _EPILOGUE
        )
        for ctx, label in _connections():
            with ctx as con:
                _populate(con, _TYPED_RESOURCES)
                rows = _evaluate(con, text, list(_NESTED_CONSUMERS))
                for name, expected in _NESTED_EXPECTED.items():
                    actual = rows["p1"][name]
                    assert actual == expected, (
                        f"{label}: {name} ({_NESTED_CONSUMERS[name]}) = "
                        f"{actual!r}, expected {expected!r}"
                    )

    def test_the_define_spelling_answers_the_same(self):
        """Control in its OWN library: the define spelling was already correct."""
        text = (
            _PREAMBLE
            + 'define "Nested": (from {1,2,3} N return N)\n'
            + 'define "FromDefine": Count(from "Nested" M where M > 1)\n'
            + _EPILOGUE
        )
        for ctx, label in _connections():
            with ctx as con:
                _populate(con, _TYPED_RESOURCES)
                rows = _evaluate(con, text, ["FromDefine"])
                assert rows["p1"]["FromDefine"] == 2, f"{label}: {rows['p1']!r}"

    def test_a_retrieve_bodied_nested_source_keeps_its_correlation(self):
        text = (
            _PREAMBLE
            + 'define "Ids": Count(from (from [Observation] O return O.id) X '
            'where X = \'o1\')\n'
            + _EPILOGUE
        )
        for ctx, label in _connections():
            with ctx as con:
                _populate(con, _TYPED_RESOURCES)
                rows = _evaluate(con, text, ["Ids"])
                # p1 owns o1 and o2; p2 owns neither.
                assert rows["p1"]["Ids"] == 1, f"{label}: {rows['p1']!r}"
                assert rows["p2"]["Ids"] == 0, f"{label}: {rows['p2']!r}"
