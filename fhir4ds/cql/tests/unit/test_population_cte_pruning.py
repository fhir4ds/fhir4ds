"""Explicit population outputs keep their transitive SQL dependencies."""

from fhir4ds.cql import CQLToSQLTranslator, parse_cql
from fhir4ds.cql.translator.types import CTEDefinition, SQLFragment, SQLIdentifier, SQLRaw, SQLSelect


_CQL = """
library Projection
using FHIR version '4.0.1'
context Patient
define "Unrequested": [Condition]
define "Required": [Encounter]
define "Population": exists "Required"
"""


def test_population_output_prunes_unused_definitions_and_their_retrieves():
    library = parse_cql(_CQL)
    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        library, output_columns={"population": "Population"},
    )
    assert '"Unrequested" AS' not in sql
    assert '"Condition" AS' not in sql
    assert '"Required" AS' in sql
    assert '"Encounter" AS' in sql

    all_sql = CQLToSQLTranslator().translate_library_to_population_sql(library)
    assert '"Unrequested" AS' in all_sql
    assert '"Condition" AS' in all_sql


def test_pruning_keeps_case_insensitive_and_quoted_raw_dependencies():
    def select(column):
        return SQLSelect(columns=[column])

    fragment = SQLFragment(
        main_query=select(SQLRaw(raw_sql='(SELECT x FROM "mixed Case")')),
        ctes=[
            CTEDefinition(name='"odd "" name"', query=select(SQLRaw(raw_sql='1 AS x'))),
            CTEDefinition(
                name='"Mixed Case"',
                query=SQLSelect(
                    columns=[SQLIdentifier(name="x")],
                    from_clause=SQLRaw(raw_sql='"odd "" name"'),
                ),
            ),
            CTEDefinition(name='"Unused"', query=select(SQLRaw(raw_sql='2 AS x'))),
        ],
    )
    fragment.prune_unreferenced_ctes()
    assert [cte.name for cte in fragment.ctes] == ['"odd "" name"', '"Mixed Case"']
