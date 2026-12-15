"""Share identical, unordered resource unions within a population statement."""

from dataclasses import replace

from .types import (
    CTEDefinition,
    SQLAlias,
    SQLArray,
    SQLBinaryOp,
    SQLCase,
    SQLCast,
    SQLExists,
    SQLExpression,
    SQLFunctionCall,
    SQLIdentifier,
    SQLList,
    SQLLiteral,
    SQLNull,
    SQLQualifiedIdentifier,
    SQLSelect,
    SQLSubquery,
    SQLUnaryOp,
    SQLUnion,
)

_RESOURCE_COLUMNS = [SQLIdentifier("patient_id"), SQLIdentifier("resource")]
_PURE_FUNCTIONS = frozenset({
    "coalesce", "count", "cqllistcontainseq", "fhirpath_date", "fhirpath_text",
    "intervalend", "intervalstart", "left", "list_extract", "nullif", "replace",
    "str_split",
})
_SUPPORTED_NODES = (
    SQLAlias, SQLArray, SQLBinaryOp, SQLCase, SQLCast, SQLExists, SQLFunctionCall,
    SQLIdentifier, SQLList, SQLLiteral, SQLNull, SQLQualifiedIdentifier,
    SQLSelect, SQLSubquery, SQLUnaryOp, SQLUnion,
)


def _is_resource_union(query: SQLExpression) -> bool:
    return (
        isinstance(query, SQLUnion)
        and query.distinct
        and bool(query.operands)
        and all(
            isinstance(arm, SQLSubquery)
            and isinstance(arm.query, SQLSelect)
            and arm.query.columns == _RESOURCE_COLUMNS
            and not (arm.query.order_by or arm.query.limit is not None)
            for arm in query.operands
        )
    )


def _singleton_projection(condition: SQLExpression, value: SQLExpression) -> bool:
    """The translator's singleton projection only reads a proven one-row input."""
    if not (
        isinstance(value, SQLSubquery)
        and isinstance(value.query, SQLSelect)
        and value.query.limit == 1
        and isinstance(condition, SQLBinaryOp)
        and condition.operator == "="
        and condition.right == SQLLiteral(1)
        and isinstance(condition.left, SQLCast)
        and condition.left.target_type == "DOUBLE"
        and isinstance(condition.left.expression, SQLSubquery)
    ):
        return False
    count = condition.left.expression.query
    select = value.query
    return (
        isinstance(count, SQLSelect)
        and count.columns == [SQLFunctionCall("COUNT", [SQLIdentifier("*")])]
        and count.from_clause == select.from_clause
        and count.where == select.where
        and not (count.distinct or count.group_by or count.having or count.limit is not None)
        and not (select.group_by or select.having)
    )


def _reads_only_retrieves(query: SQLUnion, retrieves: set[str]) -> bool:
    pending = [query]
    seen = {}
    while pending:
        node = pending.pop()
        if isinstance(node, (list, tuple)):
            pending.extend(node)
        if not isinstance(node, SQLExpression) or id(node) in seen:
            continue
        seen[id(node)] = node
        if not isinstance(node, _SUPPORTED_NODES):
            return False
        if isinstance(node, SQLLiteral) and node.raw_sql is not None:
            return False
        if isinstance(node, SQLFunctionCall) and node.name.lower() not in _PURE_FUNCTIONS:
            return False
        if isinstance(node, SQLCase):
            for condition, value in node.when_clauses:
                pending.append(condition)
                if _singleton_projection(condition, value):
                    # Check the same SELECT without its redundant one-row cap.
                    pending.append(replace(value.query, limit=None))
                else:
                    pending.append(value)
            pending.append(node.else_clause)
            continue
        if isinstance(node, SQLSelect):
            if node.joins or node.distinct_on or node.order_by or node.limit is not None:
                return False
            source = node.from_clause
            if isinstance(source, SQLAlias):
                source = source.expr
            if isinstance(source, SQLIdentifier) and source.name not in retrieves:
                return False
        pending.extend(vars(node).values())
    return True


def render_shared_resource_unions(
    ctes: list[CTEDefinition], bodies: list[str], retrieve_names: set[str]
) -> None:
    """Replace later duplicate bodies with projections of the first definition.

    The emitter already has exact SQL for each body. Keep the existing CTE
    names so consumers keep their column and definition bindings.
    """
    available_retrieves = set()
    first_by_body: dict[str, str] = {}
    for index, (cte, body) in enumerate(zip(ctes, bodies)):
        if not (cte.name.startswith('"') and cte.name.endswith('"')):
            continue
        name = cte.name[1:-1].replace('""', '"')
        if name in retrieve_names:
            available_retrieves.add(name)
            continue
        if cte.columns or cte.materialized is not None or not _is_resource_union(cte.query):
            continue
        if not _reads_only_retrieves(cte.query, available_retrieves):
            continue
        first_name = first_by_body.setdefault(body, name)
        if first_name != name:
            bodies[index] = SQLSelect(
                columns=_RESOURCE_COLUMNS,
                from_clause=SQLIdentifier(first_name, quoted=True),
            ).to_sql()
