"""An ordered fold can reuse the interval already projected by its input."""

from fhir4ds import create_connection
from fhir4ds.cql.translator.expressions._query import _listify_tuple_projection
from fhir4ds.cql.translator.types import (
    SQLAlias,
    SQLFunctionCall,
    SQLIdentifier,
    SQLLiteral,
    SQLNull,
    SQLQualifiedIdentifier,
    SQLSelect,
    SQLSubquery,
)


def test_fold_projects_interval_once_and_keeps_sorted_rows():
    period = SQLFunctionCall("coalesce", [
        SQLQualifiedIdentifier(["orders", "period"]), SQLNull()
    ])
    identifier = SQLQualifiedIdentifier(["orders", "id"])
    period_start = SQLFunctionCall("intervalStart", [period])
    source = SQLSelect(
        columns=[SQLFunctionCall("json_object", [
            SQLLiteral("period"), period,
            SQLLiteral("periodStart"), period_start,
            SQLLiteral("otherField"), identifier,
        ])],
        from_clause=SQLAlias(SQLIdentifier("orders"), "orders"),
        order_by=[
            (period_start, "ASC NULLS LAST"),
            (identifier, "ASC NULLS LAST"),
        ],
    )
    projection = _listify_tuple_projection(SQLFunctionCall(
        "json_extract_string", [SQLSubquery(source), SQLLiteral("$.period")]
    ))
    sql = projection.to_sql()
    assert sql.count("coalesce(") == 1
    assert "'periodStart'" not in sql
    assert "'otherField'" in sql

    with create_connection() as con:
        con.execute("CREATE TABLE orders(id VARCHAR, period VARCHAR)")
        con.executemany("INSERT INTO orders VALUES (?, intervalFromBounds(?, ?, TRUE, TRUE))", [
            ("b", "2025-01-01", "2025-01-04"),
            ("a", "2025-01-01", "2025-01-03"),
            ("c", "2024-12-31", "2025-01-02"),
        ])
        assert con.execute(f"SELECT list_transform({sql}, lambda p: intervalEnd(p))").fetchone() == (
            ["2025-01-02", "2025-01-03", "2025-01-04"],
        )
