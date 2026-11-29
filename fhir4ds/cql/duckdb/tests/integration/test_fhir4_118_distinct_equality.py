"""FHIR4-118 — `Count(distinct …)` must use CQL EQUALITY, not raw value comparison.

SPEC CONFIRMATION (quoted from **CQL 1.5.3**, normative, cql.hl7.org/N1A, Appendix B):

  §10.2 Distinct
    distinct(argument List<T>) List<T>
    "The distinct operator returns the given list with duplicates eliminated using EQUALITY
     SEMANTICS. If the argument is null, the result is null. The operator uses equality comparison
     semantics as defined in the Equal operator, with the exception that NULLS ARE CONSIDERED EQUAL
     for the purposes of distinct determination. This means that multiple nulls in the input will
     result in a [single null in the output]."

  §12.1 Equal (the semantics Distinct defers to)
    "For quantities, this means that the dimensions of each quantity must be the same, but not
     necessarily the unit. For example, units of 'cm' and 'm' are comparable."

  §11.4 Count
    "The Count operator returns the number of NON-NULL elements in the source. If the list contains
     no non-null elements, the result is 0. If the list is null, the result is 0."

THE DEFECT. The `Count(distinct …)` shortcut in `_functions.py` used DuckDB's raw `list_distinct`,
which compares the TRANSPORTED values, while the operator spelling goes through the CQL-aware
`"Distinct"` macro (equality-based, order-preserving, retains one null). So the same expression
answered differently depending on how its argument was spelled:

    Count(distinct "Qty")                -> 1   (define alias; operator path; correct)
    Count(distinct ({100 'cm', 1 'm'}))  -> 2   (literal; aggregate shortcut; WRONG)

Count is the AGGREGATE and Distinct is the operator, so `Count(distinct {null, null, 1})` is ONE
digit, not two: Distinct keeps a single null (§10.2) and Count then ignores it (§11.4). That
composition is pinned below because it is the part a reader gets wrong.
"""

from __future__ import annotations

import json
import re

import duckdb
import pytest

from fhir4ds.cql.duckdb.extension import _register_python_supplements
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

_LIBRARY = """
library T118 version '1.0.0'
using FHIR version '4.0.1'
context Patient

// the same quantity in two units: CQL equality says they are ONE element
define "Qty": {100 'cm', 1 'm'}
define "CountQty": Count("Qty")
define "CountDistinctQty": Count(distinct "Qty")
define "CountDistinctQtyLiteral": Count(distinct ({100 'cm', 1 'm'}))
define "SumDistinctQtyLiteral": Sum(distinct ({100 'cm', 1 'm'}))

// ordinary values must not regress
define "Ints": {1, 1, 2}
define "CountDistinctInts": Count(distinct {1, 1, 2})
define "SumDistinctInts": Sum(distinct {1, 1, 2})

// the null composition: Distinct keeps ONE null, Count ignores it
define "NullsMixed": distinct ({null, null, 1})
define "CountDistinctNulls": Count(distinct ({null, null, 1}))
define "CountDistinctNullList": Count(distinct (null as List<Integer>))

// set-operation source (the sibling shortcut)
define "CountDistinctUnion": Count(distinct ({1, 2} union {2, 3}))

define "Initial Population": exists (Patient)
define "Denominator": "Initial Population"
define "Numerator": true
"""

_COLUMNS = (
    "Initial Population",
    "Denominator",
    "Numerator",
    "Qty",
    "CountQty",
    "CountDistinctQty",
    "CountDistinctQtyLiteral",
    "SumDistinctQtyLiteral",
    "CountDistinctInts",
    "SumDistinctInts",
    "NullsMixed",
    "CountDistinctNulls",
    "CountDistinctNullList",
    "CountDistinctUnion",
)


def _cte_body(sql: str, name: str) -> str:
    """The body of one define's CTE, so a shape assertion cannot be satisfied elsewhere."""
    match = re.search(r'"%s" AS (?:MATERIALIZED )?\((.{0,600}?)FROM _patients' % re.escape(name), sql, re.S)
    if match:
        return " ".join(match.group(1).split())
    match = re.search(r'"%s" AS (?:MATERIALIZED )?\((.*?)\)\s*[,;]' % re.escape(name), sql, re.S)
    return " ".join(match.group(1).split()) if match else ""


def _run(engine: str) -> tuple[dict[str, object], str]:
    """Translate once, execute on the requested engine. Returns the row and the SQL."""
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
        con.execute(
            "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"
        )
        con.execute(
            "INSERT INTO resources VALUES ('p1','Patient',?,'p1')",
            [json.dumps({"resourceType": "Patient", "id": "p1"})],
        )
        library = parse_cql(_LIBRARY)
        translator = CQLToSQLTranslator(connection=con)
        translator.translate_library(library)
        sql = translator.translate_library_to_population_sql(
            library=library, output_columns={name: name for name in _COLUMNS}
        )
        cursor = con.execute(sql)
        row = dict(zip([d[0] for d in cursor.description], cursor.fetchone()))
        return row, sql
    finally:
        con.close()


@pytest.fixture(scope="module")
def python_row():
    return _run("python")


class TestDistinctUsesCqlEquality:
    def test_two_units_of_one_quantity_are_one_distinct_element(self, python_row):
        row, _ = python_row
        # the control: the list really does carry two elements
        assert row["CountQty"] == 2, "the multiset must have two elements for this to mean anything"
        assert row["CountDistinctQtyLiteral"] == 1, (
            "Count(distinct {100 'cm', 1 'm'}) must be 1 — CQL equality compares quantities by "
            "dimension, not by transported unit (CQL 1.5.3 §12.1)"
        )

    def test_the_define_and_literal_spellings_agree(self, python_row):
        row, _ = python_row
        assert row["CountDistinctQty"] == row["CountDistinctQtyLiteral"] == 1, (
            "the aggregate shortcut and the operator path must answer the same thing"
        )

    def test_the_unit_aware_aggregate_over_the_deduped_quantity_list(self, python_row):
        row, _ = python_row
        assert row["SumDistinctQtyLiteral"] is not None, "Sum over the deduped quantity list"
        assert "100" in str(row["SumDistinctQtyLiteral"]).replace("cm", ""), (
            f"Sum of the deduped {{100 cm}} should be 100 cm, got {row['SumDistinctQtyLiteral']!r}"
        )


class TestOrdinaryValuesDoNotRegress:
    def test_integers(self, python_row):
        row, _ = python_row
        assert row["CountDistinctInts"] == 2
        assert row["SumDistinctInts"] == 3, "Sum(distinct {1,1,2}) is 3"

    def test_a_set_operation_source(self, python_row):
        row, _ = python_row
        assert row["CountDistinctUnion"] == 3, "{1,2} union {2,3} is {1,2,3}"


class TestTheNullComposition:
    def test_distinct_keeps_exactly_one_null(self, python_row):
        row, _ = python_row
        values = row["NullsMixed"]
        assert len(values) == 2, f"distinct({{null,null,1}}) is [null,1], got {values!r}"
        assert values.count(None) == 1, "CQL 1.5.3 §10.2: multiple nulls become ONE null"
        assert 1 in values

    def test_count_then_ignores_the_null(self, python_row):
        row, _ = python_row
        # Distinct keeps one null; Count counts non-null elements (§11.4). So this is 1, not 2 —
        # the composition of the two rules is the thing people get wrong.
        assert row["CountDistinctNulls"] == 1, (
            f"Count(distinct {{null,null,1}}) is 1 (one non-null element), got {row['CountDistinctNulls']!r}"
        )

    def test_a_null_list_counts_zero(self, python_row):
        row, _ = python_row
        assert row["CountDistinctNullList"] == 0, "§11.4: a null list counts 0"


class TestTheShape:
    def test_the_shortcut_calls_the_cql_aware_distinct(self, python_row):
        _, sql = python_row
        # Scoped to the LITERAL define's own CTE: asserting on the whole script would pass for the
        # wrong reason, because the OPERATOR path (`Count(distinct "Qty")`) already emits "Distinct"
        # and would satisfy a global substring check while the shortcut stayed raw.
        body = _cte_body(sql, "CountDistinctQtyLiteral")
        assert '"Distinct"' in body, (
            f"the aggregate shortcut must route through the CQL-aware Distinct macro; its CTE is "
            f"{body[:220]!r}"
        )
        assert "list_distinct" not in body, (
            "raw list_distinct compares the TRANSPORTED values, so 100 'cm' and 1 'm' stay two "
            f"elements; its CTE is {body[:220]!r}"
        )

    def test_the_choice_is_made_by_element_type(self, python_row):
        """The PROPERTY is "duplicates decided by CQL equality", not "the macro is always used".

        For Integer/Long/Decimal/String/Boolean/Date/Time the raw comparison IS CQL equality, and
        DuckDB's hash is orders of magnitude cheaper — measured 0.09 s vs 8.62 s on a 2,000-element
        literal. So the integer define may take the hash, while a QUANTITY list must not: the
        transported values of 100 'cm' and 1 'm' differ even though CQL equality makes them one
        element. Asserting "no list_distinct anywhere" would have forbidden the cheap-and-correct
        path and forced the slow one everywhere; the values above are the real gate.
        """
        _, sql = python_row
        qty_body = _cte_body(sql, "CountDistinctQtyLiteral")
        assert "list_distinct" not in qty_body, (
            f"a QUANTITY list must not use the value-based hash; its CTE is {qty_body[:200]!r}"
        )
        ints_body = _cte_body(sql, "CountDistinctInts")
        assert ints_body, "the integer define must still translate"
