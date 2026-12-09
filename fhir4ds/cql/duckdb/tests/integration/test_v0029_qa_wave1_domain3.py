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
