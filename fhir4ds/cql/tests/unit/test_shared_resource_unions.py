import duckdb
import pytest

from ...translator.types import (
    CTEDefinition,
    SQLBinaryOp,
    SQLFragment,
    SQLFunctionCall,
    SQLIdentifier,
    SQLLiteral,
    SQLSelect,
    SQLSubquery,
    SQLUnion,
)


def make_fragment(predicate):
    columns = [SQLIdentifier("patient_id"), SQLIdentifier("resource")]
    retrieve = CTEDefinition(
        '"Retrieve"',
        SQLSelect(columns=columns, from_clause=SQLIdentifier("resources")),
    )

    def union():
        return SQLUnion([
            SQLSubquery(SQLSelect(
                columns=columns,
                from_clause=SQLIdentifier("Retrieve", quoted=True),
                where=predicate,
            )),
            SQLSubquery(SQLSelect(
                columns=columns,
                from_clause=SQLIdentifier("Retrieve", quoted=True),
                where=SQLBinaryOp("=", SQLIdentifier("resource"), SQLLiteral(2)),
            )),
        ])

    return SQLFragment(
        SQLSelect(columns=[
            SQLSubquery(SQLSelect(
                columns=[SQLFunctionCall("count", [SQLIdentifier("*")])],
                from_clause=SQLIdentifier(name, quoted=True),
            ))
            for name in ('First "Definition"', "Second Definition")
        ]),
        [
            retrieve,
            CTEDefinition('"First ""Definition"""', union()),
            CTEDefinition('"Second Definition"', union()),
        ],
    )


def test_share_identical_resource_unions_preserves_definition_bindings_and_rows():
    predicate = SQLBinaryOp(">", SQLIdentifier("resource"), SQLLiteral(0))
    before = make_fragment(predicate).to_sql()
    after = make_fragment(predicate).to_sql(retrieve_names={"Retrieve"})

    assert 'SELECT patient_id, resource FROM "First ""Definition"""' in after
    assert after.count(" UNION ") == 1
    with duckdb.connect() as con:
        con.execute("CREATE TABLE resources AS SELECT * FROM (VALUES "
                    "('p1', 1), ('p1', 2), ('p1', 2), ('p2', 2), ('p2', NULL)"
                    ") AS r(patient_id, resource)")
        assert con.execute(before).fetchall() == con.execute(after).fetchall() == [(3, 3)]


@pytest.mark.parametrize(
    ("predicate", "retrieve_names"),
    [
        (SQLBinaryOp(">", SQLFunctionCall("random", []), SQLLiteral(0.5)), {"Retrieve"}),
        (SQLBinaryOp(">", SQLIdentifier("resource"), SQLLiteral(0)), {"Unrelated"}),
    ],
)
def test_share_resource_unions_requires_pure_predicates_and_known_retrieves(
    predicate, retrieve_names
):
    sql = make_fragment(predicate).to_sql(retrieve_names=retrieve_names)
    assert sql.count(" UNION ") == 2


def test_share_resource_unions_does_not_share_an_unordered_row_pick():
    pick = SQLSubquery(SQLSelect(
        columns=[SQLIdentifier("resource")],
        from_clause=SQLIdentifier("Retrieve", quoted=True),
        limit=1,
    ))
    predicate = SQLBinaryOp("=", SQLIdentifier("resource"), pick)
    sql = make_fragment(predicate).to_sql(retrieve_names={"Retrieve"})
    assert sql.count(" UNION ") == 2
