"""Repeated ordered lookups preserve encounter scope and scalar null rules."""

import duckdb

from ...translator.ordered_lookups import rank_repeated_lookups
from ...translator.types import (
    CTEDefinition,
    SQLAlias,
    SQLBinaryOp,
    SQLCast,
    SQLFragment,
    SQLFunctionCall,
    SQLIdentifier,
    SQLIntersect,
    SQLLiteral,
    SQLQualifiedIdentifier,
    SQLSelect,
    SQLSubquery,
)


def test_ranked_lookup_keeps_last_order_patient_scope_and_missing_rows():
    def ref(alias, name):
        return SQLQualifiedIdentifier(parts=[alias, name])

    def table(name, alias):
        return SQLAlias(expr=SQLIdentifier(name=name, quoted=True), alias=alias)

    def binary(operator, left, right):
        return SQLBinaryOp(operator=operator, left=left, right=right)

    def lookup(column):
        return SQLSubquery(query=SQLSelect(
            columns=[ref("O", column)],
            from_clause=table("Observations", "O"),
            where=binary(
                "AND", binary("=", ref("O", "patient_id"), ref("E", "patient_id")),
                binary("<=", ref("O", "observed_at"), SQLCast(expression=ref("E", "resource"), target_type="INTEGER")),
            ),
            order_by=[(ref("O", "observed_at"), "DESC NULLS FIRST"), (ref("O", "id"), "ASC NULLS LAST")],
            limit=1,
        ))

    def arm(name):
        return SQLSubquery(query=SQLSelect(
            columns=[SQLIdentifier(name="patient_id"), SQLIdentifier(name="resource")],
            from_clause=table(name, "S"),
        ))

    eligible = SQLSelect(
        columns=[SQLIdentifier(name="*")],
        from_clause=SQLAlias(expr=SQLIntersect(operands=[arm("First"), arm("Second")]), alias="E"),
        where=binary(
            "OR",
            binary("AND", binary(">=", lookup("value"), SQLLiteral(10)),
                   binary("=", lookup("flag"), SQLLiteral("T"))),
            binary("=", SQLFunctionCall(name="coalesce", args=[lookup("value"), SQLLiteral(0)]),
                   SQLLiteral(0)),
        ),
    )
    ctes = [
        CTEDefinition(name=f'"{name}"', query=SQLSelect(
            columns=[SQLIdentifier(name="*")],
            from_clause=table(source, "src"),
            distinct=name == "Second",
        ))
        for name, source in (("First", "encounters"), ("Second", "encounters"), ("Observations", "observations"))
    ]
    ctes.append(CTEDefinition(name='"Eligible"', query=eligible))
    select = SQLSelect(columns=[SQLIdentifier(name="*")], from_clause=table("Eligible", "eligible"))
    original = SQLFragment(main_query=select, ctes=ctes).to_sql()
    ranked = SQLFragment(main_query=select, ctes=rank_repeated_lookups(ctes)).to_sql()
    assert "ROW_NUMBER() OVER" in ranked

    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE encounters(patient_id VARCHAR, resource VARCHAR)")
        con.executemany("INSERT INTO encounters VALUES (?, ?)", [
            ("p1", "10"), ("p1", "20"), ("p2", "10"), ("p3", "30"), ("p4", "10"),
        ])
        con.execute("CREATE TABLE observations(patient_id VARCHAR, observed_at INT, id VARCHAR, value INT, flag VARCHAR)")
        con.executemany("INSERT INTO observations VALUES (?, ?, ?, ?, ?)", [
            ("p1", 5, "a", 20, "T"), ("p1", 5, "b", 3, "F"), ("p1", 15, "x", 2, "F"),
            ("p2", 8, "a", 4, "F"), ("p4", 5, "a", 3, "F"), ("p4", 7, "b", None, "F"),
        ])
        expected = [("p1", "10"), ("p3", "30"), ("p4", "10")]
        assert sorted(con.execute(original).fetchall()) == expected
        assert sorted(con.execute(ranked).fetchall()) == expected
    finally:
        con.close()
