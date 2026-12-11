"""Repeated ordered lookups preserve encounter scope and scalar null rules."""

from copy import deepcopy

import duckdb

from ...translator.ordered_lookups import rank_repeated_lookups, share_ordered_let_lookups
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
    SQLUnion,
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


def test_share_ordered_lets_preserves_patient_scope_ties_and_different_bounds():
    def ref(alias, name):
        return SQLQualifiedIdentifier(parts=[alias, name])

    def table(name, alias):
        return SQLAlias(SQLIdentifier(name, quoted=True), alias)

    def binding(name, bound):
        order_id = SQLFunctionCall("json_extract_string", [ref("O", "resource"), SQLLiteral("$.id")])
        lookup = SQLSelect(
            columns=[SQLIdentifier("resource")],
            from_clause=table("Readings", "O"),
            where=SQLBinaryOp(
                "AND",
                SQLBinaryOp("=", ref("O", "patient_id"), ref("E", "patient_id")),
                SQLBinaryOp(bound, ref("O", "day"), ref("E", "day")),
            ),
            order_by=[(ref("O", "day"), "DESC NULLS FIRST"), (order_id, "ASC NULLS LAST")],
            limit=1,
        )
        return CTEDefinition(f'"{name}"', SQLSelect(
            columns=[
                ref("E", "patient_id"),
                SQLAlias(ref("E", "day"), "_row_key"),
                SQLAlias(SQLSubquery(lookup), "value"),
            ],
            from_clause=table("Visits", "E"),
        ))

    ctes = [
        CTEDefinition(f'"{name}"', SQLSelect(
            columns=[SQLIdentifier("*")], from_clause=SQLIdentifier(source)
        ))
        for name, source in (("Visits", "visits_input"), ("Readings", "readings_input"))
    ]
    bindings = [binding("First", "<="), binding("Second", "<="), binding("Prior", "<")]
    ctes.extend(bindings)
    # A consumer sees every row from each let, including the null lookup.
    select = SQLUnion([
        SQLSelect(columns=[SQLLiteral(label), SQLIdentifier("*")], from_clause=table(name, "L"))
        for label, name in enumerate(("First", "Second", "Prior"))
    ], distinct=False)
    fragment = SQLFragment(main_query=select, ctes=ctes)
    let_names = {cte.name for cte in bindings}
    volatile = deepcopy(fragment)
    for cte in volatile.ctes[-3:-1]:
        lookup = cte.query.columns[-1].expr.query
        lookup.where = SQLBinaryOp(
            "AND", lookup.where, SQLBinaryOp(">", SQLFunctionCall("random", []), SQLLiteral(0.5))
        )
    share_ordered_let_lookups(volatile, let_names, {"readings"})
    assert volatile.to_sql().count("LIMIT 1") == 3

    before = deepcopy(fragment).to_sql()
    share_ordered_let_lookups(fragment, let_names, {"readings"})
    after = fragment.to_sql()

    assert after.count("LIMIT 1") == 2
    assert '"Second"' not in after
    with duckdb.connect() as con:
        con.execute("CREATE TABLE visits_input AS SELECT * FROM (VALUES "
                    "('p1', 10), ('p2', 10), ('p3', 10)) V(patient_id, day)")
        con.execute("CREATE TABLE readings_input AS SELECT * FROM (VALUES "
                    "('p1', 10, '{\"id\":\"b\"}'), ('p1', 10, '{\"id\":\"a\"}'), "
                    "('p1', 8, '{\"id\":\"old\"}'), ('p2', 10, '{\"id\":\"c\"}')) "
                    "R(patient_id, day, resource)")
        expected = [
            (0, "p1", 10, '{"id":"a"}'), (0, "p2", 10, '{"id":"c"}'), (0, "p3", 10, None),
            (1, "p1", 10, '{"id":"a"}'), (1, "p2", 10, '{"id":"c"}'), (1, "p3", 10, None),
            (2, "p1", 10, '{"id":"old"}'), (2, "p2", 10, None), (2, "p3", 10, None),
        ]
        assert sorted(con.execute(before).fetchall()) == expected
        assert sorted(con.execute(after).fetchall()) == expected
