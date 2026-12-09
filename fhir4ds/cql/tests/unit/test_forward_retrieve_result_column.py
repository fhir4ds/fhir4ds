"""Forward lookups use the physical column of the selected query element."""

import pytest

from fhir4ds.cql import CQLToSQLTranslator, parse_cql


@pytest.mark.parametrize("function", ["First", "Last"])
def test_forward_first_last_of_resource_query_use_resource_column(function):
    library = parse_cql(f"""
library ForwardPick
using FHIR version '4.0.1'
context Patient
define IP: S.status = 'finished' and S.id is not null and S.status is not null
define S: {function}([Encounter] E sort by id)
""")
    sql = CQLToSQLTranslator().translate_library_to_population_sql(
        library, output_columns={"IP": "IP"},
    )
    assert 'SELECT sub.resource FROM "S" AS sub' in sql
    assert 'SELECT sub.value FROM "S" AS sub' not in sql
