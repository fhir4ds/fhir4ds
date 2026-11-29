"""FHIR4-115 — a query consumed as a LIST de-duplicates, even when nothing is materialised.

SPEC CONFIRMATION (quoted from **CQL 1.5.3**, normative, cql.hl7.org/N1A, Author's Guide
§Queries → Shaping):

  "By default, a query returns a list of distinct results, suppressing duplicates. To include
   duplicates, use the `all` keyword in the return clause."

WHY THIS CARD EXISTS. FHIR4-112 put that de-duplication at the two places a define's value is
MATERIALISED (the definition root, and an inlined define body). A query that is consumed directly
and never materialised still lost it:

    Count(from ({1, 1, 2, 3, 3}) D return D)   -> 5   (spec: 3)

THE DESIGN (deliberately not the obvious one). De-duplicating an INNER select is the CMS56 shape
that once took CMS56 from 58/58 to 54/58, because `SELECT DISTINCT` inside a scalar subquery
changes what the scalar returns. So the de-duplication goes at the LIST BOUNDARY, at the consumer:
the query's result is a list, and removing duplicates from that list is the literal reading of the
sentence. Only list consumers are affected; a scalar inlining path is untouched.

IT CALLS FHIR4-118's equality-based distinct, not a hash: `{100 'cm', 1 'm'}` is ONE element under
CQL equality, and `Count(distinct (from ({100 'cm', 1 'm'}) Q return Q))` is the cross-card case
that proves the two mechanisms agree.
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
library T115 version '1.0.0'
using FHIR version '4.0.1'
context Patient

// the card: an inline query consumed by a list aggregate
define "PlainCount": Count(from ({1, 1, 2, 3, 3}) D return D)
define "AllCount": Count(from ({1, 1, 2, 3, 3}) D return all D)
define "ExplicitCount": Count(from ({1, 1, 2, 3, 3}) D return distinct D)

// neighbours that must keep working
define "LiteralCount": Count({1, 1, 2, 3, 3})
define "StoredListCount": Count("Stored")
define "Stored": {1, 1, 2}
define "TailOfQuery": Count(Tail(from ({1, 1, 2, 3, 3}) D return D))

// an aggregate whose ANSWER changes under de-duplication: 1+1+2+3+3 = 10, the
// de-duplicated 1+2+3 = 6. Pins the boundary for the row-aggregate lowering,
// which is a different code path from Count.
define "SumOfQuery": Sum(from ({1, 1, 2, 3, 3}) D return D)
define "SumOfQueryAll": Sum(from ({1, 1, 2, 3, 3}) D return all D)

// the cross-card case: the boundary dedup must use CQL EQUALITY (FHIR4-118)
define "QtyQueryCount": Count(distinct (from ({100 'cm', 1 'm'}) Q return Q))

// the same question through a define alias: `distinct <rows define>` must agree with
// `distinct (<query>)` — the mechanism is chosen by ELEMENT TYPE (FHIR4-118)
define "QtyRows": (from ({100 'cm', 1 'm'}) Q return Q)
define "QtyAliasDistinct": Count(distinct "QtyRows")

define "Initial Population": exists (Patient)
define "Denominator": "Initial Population"
define "Numerator": true
"""

_COLUMNS = (
    "Initial Population",
    "Denominator",
    "Numerator",
    "PlainCount",
    "AllCount",
    "ExplicitCount",
    "LiteralCount",
    "StoredListCount",
    "TailOfQuery",
    "QtyQueryCount",
    "QtyAliasDistinct",
    "SumOfQuery",
    "SumOfQueryAll",
)


@pytest.fixture(scope="module")
def row_and_sql():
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
        return dict(zip([d[0] for d in cursor.description], cursor.fetchone())), sql
    finally:
        con.close()


class TestAQueryConsumedAsAListDeDuplicates:
    def test_the_card(self, row_and_sql):
        row, _ = row_and_sql
        assert row["PlainCount"] == 3, (
            f"Count(from ({{1,1,2,3,3}}) D return D) must be 3 — a plain `return` de-duplicates "
            f"(CQL 1.5.3 Author's Guide, Queries -> Shaping); got {row['PlainCount']!r}"
        )

    def test_return_all_keeps_duplicates(self, row_and_sql):
        row, _ = row_and_sql
        assert row["AllCount"] == 5, (
            f"`return all` must keep all five, got {row['AllCount']!r}"
        )

    def test_return_distinct_still_de_duplicates(self, row_and_sql):
        row, _ = row_and_sql
        assert row["ExplicitCount"] == 3


class TestNeighboursAreUntouched:
    def test_a_literal_list_is_not_a_query(self, row_and_sql):
        row, _ = row_and_sql
        assert row["LiteralCount"] == 5, "a literal list carries its duplicates"

    def test_a_stored_list_define(self, row_and_sql):
        row, _ = row_and_sql
        assert row["StoredListCount"] == 3

    def test_tail_over_a_query(self, row_and_sql):
        row, _ = row_and_sql
        # Tail drops one element of the DE-DUPLICATED list [1,2,3] -> [2,3]
        assert row["TailOfQuery"] == 2, f"got {row['TailOfQuery']!r}"


class TestTheBoundaryDedupUsesCqlEquality:
    def test_quantities_agree_with_distinct(self, row_and_sql):
        row, _ = row_and_sql
        assert row["QtyQueryCount"] == 1, (
            "100 'cm' and 1 'm' are ONE element under CQL equality; a hash-based dedup would "
            "answer 2 (the FHIR4-118 mechanism)"
        )

    def test_the_same_question_through_a_define_alias(self, row_and_sql):
        row, _ = row_and_sql
        assert row["QtyAliasDistinct"] == 1, (
            "`distinct <rows define>` is the same CQL-equality question as "
            f"`distinct (<query>)`; got {row['QtyAliasDistinct']!r} (a value hash answers 2)"
        )


class TestAnAggregateWhoseAnswerChanges:
    """Sum is the aggregate that EXPOSES a row-aggregate fallback.

    Count can be faked by a value DISTINCT, Sum cannot: 1+1+2+3+3 is 10 while the
    de-duplicated 1+2+3 is 6. A lowering that keeps the rows and wraps the aggregate
    in DISTINCT answers 6 by accident (SQL SUM(DISTINCT …) is value-distinct) but a
    lowering that never de-duplicates answers 10.
    """

    def test_sum_over_a_de_duplicating_query(self, row_and_sql):
        row, _ = row_and_sql
        assert row["SumOfQuery"] == 6, (
            f"Sum(from ({{1,1,2,3,3}}) D return D) must be 1+2+3 = 6; got {row['SumOfQuery']!r}"
        )

    def test_sum_over_return_all_keeps_every_element(self, row_and_sql):
        row, _ = row_and_sql
        assert row["SumOfQueryAll"] == 10, (
            f"`return all` keeps every element, so Sum is 10; got {row['SumOfQueryAll']!r}"
        )


def _definition_cte(sql: str, name: str) -> str:
    """The body of `"<name>" AS MATERIALIZED ( … )` with balanced parentheses."""
    marker = f'"{name}" AS MATERIALIZED ('
    start = sql.index(marker) + len(marker)
    depth, i = 1, start
    while depth:
        if sql[i] == "(":
            depth += 1
        elif sql[i] == ")":
            depth -= 1
        i += 1
    return sql[start:i - 1]


class TestTheShapeIsTheBoundary:
    """WHERE the de-duplication lands is part of the requirement.

    The CMS56 constraint: an inner ``SELECT DISTINCT`` on a query's own select is the
    shape that once took CMS56 from 58/58 to 54/58 and the QI gate to 46/47, because
    ``intervalStart((SELECT DISTINCT …))`` over a multi-row set changes what a scalar
    subquery answers. So the de-duplication must appear as the CQL-equality
    ``"Distinct"(…)`` macro at the LIST boundary — and NOWHERE as a DISTINCT on the
    query's select.
    """

    def test_the_card_has_no_inner_select_distinct(self, row_and_sql):
        _, sql = row_and_sql
        body = _definition_cte(sql, "PlainCount")
        assert not re.search(r"select\s+distinct", body, re.IGNORECASE), (
            "the de-duplication must NOT be a DISTINCT on the query's inner select "
            f"(the CMS56 shape); got:\n{body}"
        )

    def test_the_de_duplication_is_the_list_boundary_macro(self, row_and_sql):
        _, sql = row_and_sql
        body = _definition_cte(sql, "PlainCount")
        assert '"Distinct"(' in body, (
            "the de-duplication must be applied to the query's RESULT list, i.e. the "
            f'CQL-equality "Distinct"(…) macro at the boundary; got:\n{body}'
        )

    def test_return_all_gets_no_boundary_dedup(self, row_and_sql):
        _, sql = row_and_sql
        body = _definition_cte(sql, "AllCount")
        assert '"Distinct"(' not in body, (
            f"`return all` must not de-duplicate; got:\n{body}"
        )

    def test_the_row_aggregate_path_is_also_a_list_boundary(self, row_and_sql):
        _, sql = row_and_sql
        body = _definition_cte(sql, "SumOfQuery")
        assert '"Distinct"(' in body, (
            f"Sum over a de-duplicating query must de-duplicate the LIST first; got:\n{body}"
        )
        assert not re.search(r"sum\s*\(\s*distinct", body, re.IGNORECASE), (
            "a value-level SUM(DISTINCT …) is not CQL equality (FHIR4-118); the list must be "
            f'de-duplicated by the "Distinct" macro before the aggregate; got:\n{body}'
        )
