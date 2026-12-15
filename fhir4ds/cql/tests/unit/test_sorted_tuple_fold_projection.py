"""An ordered fold can reuse the interval already projected by its input."""

import json

import duckdb
import pytest

from fhir4ds import create_connection
from fhir4ds.cql.translator.context import SQLTranslationContext
from fhir4ds.cql.translator.expressions._query import _fold_marker_swap, _listify_tuple_projection
from fhir4ds.cql.translator.placeholder import RetrievePlaceholder
from fhir4ds.cql.translator.types import (
    SQLAlias,
    SQLBinaryOp,
    SQLCase,
    SQLExists,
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


def test_fold_shares_array_reads_without_eager_singleton_validation():
    resource = SQLQualifiedIdentifier(["obs", "resource"])

    def components():
        return SQLFunctionCall("from_json", [
            SQLFunctionCall("fhirpath", [resource, SQLLiteral("component")]),
            SQLLiteral('["VARCHAR"]'),
        ])

    def first_value(path):
        return SQLFunctionCall("json_extract_string", [
            SQLFunctionCall("list_extract", [components(), SQLLiteral(1)]),
            SQLLiteral(path),
        ])

    def length():
        return SQLFunctionCall("array_length", [components()])

    period = SQLFunctionCall("coalesce", [
        SQLCase(when_clauses=[
            (
                SQLBinaryOp("=", SQLFunctionCall("fhirpath_text", [resource, SQLLiteral("status")]),
                            SQLLiteral("preliminary")),
                SQLNull(),
            ),
            (
                SQLBinaryOp(">", length(), SQLLiteral(1)),
                SQLFunctionCall("error", [SQLLiteral("singleton overflow")]),
            ),
            (
                SQLBinaryOp("=", length(), SQLLiteral(1)),
                SQLFunctionCall("intervalFromBounds", [
                    first_value("$.valuePeriod.start"), first_value("$.valuePeriod.end"),
                    SQLLiteral(True), SQLLiteral(True),
                ]),
            ),
        ]),
        SQLNull(),
    ])
    start = SQLFunctionCall("intervalStart", [period])
    rows = SQLSelect(
        columns=[SQLIdentifier("patient_id"), SQLIdentifier("resource")],
        from_clause=SQLIdentifier("observations"),
        where=SQLBinaryOp("=", SQLIdentifier("patient_id"), SQLLiteral("p")),
    )
    query = SQLSelect(
        columns=[SQLFunctionCall("json_object", [
            SQLLiteral("period"), period,
            SQLLiteral("periodStart"), start,
        ])],
        from_clause=SQLAlias(SQLSubquery(rows), "obs"),
        order_by=[(start, "ASC NULLS LAST")],
    )
    field = SQLFunctionCall("json_extract_string", [SQLSubquery(query), SQLLiteral("$.period")])
    before = _listify_tuple_projection(field, share_array_reads=False).to_sql()
    after = _listify_tuple_projection(field).to_sql()
    assert before.count("'component'") == 4
    assert after.count("fhirpath(resource, 'component')") == 1
    assert "singleton overflow" in after

    with create_connection() as con:
        con.execute("CREATE TABLE observations(patient_id VARCHAR, resource JSON)")
        observations = [
            ("p", "later", "final", [("2025-03-01", "2025-03-04")]),
            ("p", "earlier", "final", [("2025-01-01", "2025-01-03")]),
            ("p", "missing", "final", []),
            ("p", "guarded", "preliminary", [("2025-01-01", "2025-01-02")] * 2),
            ("other", "out-of-scope", "final", [("2025-02-01", "2025-02-02")] * 2),
        ]
        con.executemany("INSERT INTO observations VALUES (?, ?::JSON)", [
            (patient, json.dumps({
                "resourceType": "Observation", "id": identifier, "status": status,
                "component": [{"valuePeriod": {"start": low, "end": high}} for low, high in periods],
            }))
            for patient, identifier, status, periods in observations
        ])
        for sql in (before, after):
            assert con.execute(f"SELECT list_transform({sql}, lambda p: intervalEnd(p))").fetchone() == (
                ["2025-01-03", "2025-03-04", None, None],
            )
        con.execute("UPDATE observations SET resource = json_merge_patch(resource, '{\"status\":\"final\"}') "
                    "WHERE json_extract_string(resource, '$.id') = 'guarded'")
        for sql in (before, after):
            with pytest.raises(duckdb.InvalidInputException, match="singleton overflow"):
                con.execute(f"SELECT {sql}").fetchall()


def test_fold_markers_reuse_scalar_copies_and_keep_select_occurrences_independent():
    context = SQLTranslationContext()
    observation = RetrievePlaceholder("Observation", "active")
    condition = RetrievePlaceholder("Condition", "active")
    duplicate = RetrievePlaceholder("Condition", "active", code_property="clinicalStatus")
    scalar = SQLCase(
        when_clauses=[(SQLLiteral(True), condition)],
        else_clause=duplicate,
    )
    query = SQLSelect(
        columns=[scalar],
        from_clause=SQLAlias(observation, "obs"),
        where=SQLLiteral(True),
        order_by=[(SQLLiteral(1), "DESC")],
        limit=2,
    )
    exists = SQLExists(SQLSubquery(query))
    original = SQLFunctionCall("coalesce", [exists, exists, scalar])

    result = _fold_marker_swap(original, context)
    first, second = (argument.subquery.query for argument in result.args[:2])
    shared = result.args[2]
    assert first is not second and first is not query
    assert shared is first.columns[0] is second.columns[0]
    assert shared.when_clauses[0][1].name == shared.else_clause.name == "__f4ds_ph_0__"
    assert first.from_clause.expr.name == "__f4ds_ph_1__"
    assert context._fold_marker_placeholders[0] is condition
    assert context._fold_marker_placeholders[1] is observation
    assert first.to_sql() == second.to_sql()
    assert first.order_by == query.order_by
    assert first.limit == query.limit

    first.where = SQLLiteral(False)
    assert second.where == query.where == SQLLiteral(True)
    assert query.columns[0].when_clauses[0][1] is condition
