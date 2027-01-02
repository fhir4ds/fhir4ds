"""List, collection, and aggregate expression translations."""
from __future__ import annotations

import json
import copy
import logging
import re as _re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

from ...parser.ast_nodes import (
    AggregateExpression,
    AliasRef,
    AllExpression,
    AnyExpression,
    BinaryExpression,
    CaseExpression,
    CaseItem,
    ConditionalExpression,
    DateComponent,
    DateTimeLiteral,
    DifferenceBetween,
    DistinctExpression,
    DurationBetween,
    ExistsExpression,
    FirstExpression,
    FunctionRef,
    Identifier,
    IndexerExpression,
    InstanceExpression,
    Interval,
    LastExpression,
    ListExpression,
    Literal,
    MethodInvocation,
    NamedTypeSpecifier,
    Property,
    QualifiedIdentifier,
    Quantity,
    Query,
    QuerySource,
    Retrieve,
    ReturnClause,
    SingletonExpression,
    SkipExpression,
    TakeExpression,
    TimeLiteral,
    TupleElement,
    TupleExpression,
    UnaryExpression,
)
from ...translator.context import ExprUsage, RowShape, DefinitionMeta
from ...translator.function_inliner import FunctionDef, ParameterPlaceholder
from ...parser.ast_nodes import Identifier, ReturnClause
from ...translator.placeholder import RetrievePlaceholder
from ...translator.types import (
    PRECEDENCE,
    SQLAlias,
    SQLArray,
    SQLBinaryOp,
    SQLCase,
    SQLCast,
    SQLExists,
    SQLExpression,
    SQLExtract,
    SQLFunctionCall,
    SQLIdentifier,
    SQLInterval,
    SQLIntervalLiteral,
    SQLJoin,
    SQLLambda,
    SQLLiteral,
    SQLNamedArg,
    SQLNull,
    SQLParameterRef,
    SQLQualifiedIdentifier,
    SQLRaw,
    SQLSelect,
    SQLSubquery,
    SQLUnaryOp,
    SQLUnion,
    SQLIntersect,
    SQLExcept,
    _is_null_expression,
)
from ...translator.expressions._utils import (
    _promote_fhirpath_text_list,
    BINARY_OPERATOR_MAP,
    UNARY_OPERATOR_MAP,
    _coerce_query_rows_to_list,
    _coerce_json_list_source,
    _row_element_column,
    _element_iteration_select,
    _is_list_returning_sql,
    _list_element_sql_type,
    _list_has_order_by,
    _contains_sql_subquery,
    _ensure_scalar_body,
    escape_fhirpath_string_literal,
    _get_qicore_extension_fhirpath,
    _resolve_library_code_constant,
    identifier_binds_a_query_alias,
    is_included_library_property,
    names_library_definition,
)
from ...translator.expressions._operators import _ensure_parse_quantity
from ...errors import TranslationError

if TYPE_CHECKING:
    from ...translator.context import SQLTranslationContext

logger = logging.getLogger(__name__)


def _list_element_cast_type(cql_type: object) -> Optional[str]:
    """The scalar DuckDB type of a declared ``List<T>`` element, or ``None``.

    QA-D03-001: a query-valued define (``define Ints: [Observation] O return
    O.valueInteger``) is typed ``List<Integer>`` — the inference layer knows
    that — but its element travels through ``fhirpath_text`` (VARCHAR). The
    per-patient list built by the list-operator path must therefore CAST each
    element back to the declared type, or a typed needle never equals a member
    (``10 in "Ints"`` FALSE while ``'10' in "Ints"`` TRUE).

    Element types the translator transports as JSON TEXT (Quantity,
    Interval<T>, Concept, Any, tuples, and String, whose text IS the
    representation) keep VARCHAR: ``_list_element_sql_type`` answers
    ``VARCHAR[]`` for them and no cast is emitted. Reuses that table so the
    two answers cannot drift.
    """
    text = str(cql_type or "").strip()
    if not (text.startswith("List<") and text.endswith(">")):
        return None
    array_type = _list_element_sql_type(text[len("List<"):-1])
    if not array_type.endswith("[]"):
        return None
    return array_type[: -len("[]")] or None


def _declared_list_type(result: SQLExpression, meta: object) -> SQLExpression:
    """Carry a define's declared ``List<T>`` type onto *result*. QA-D03-001."""
    declared = str(getattr(meta, "cql_type", "") or "").strip()
    if declared.startswith("List<") and declared != "List<Any>":
        result.result_type = declared
    return result

from ...translator.fhirpath_builder import (
    build_coding_exists_expr,
    build_where_return_expr,
    FHIRPathBuilder,
)

#: The METHOD spelling of the CQL 1.5 §22.21 age operators: lower-case method
#: name -> the operator's CQL spelling. ``Patient.ageInYears()`` is
#: ``AgeInYears()`` and ``Patient.ageInYearsAt(asOf)`` is ``AgeInYearsAt(asOf)``
#: (WP-27, WP-29).
_BUILTIN_AGE_METHOD_OPERATORS: dict[str, str] = {
    **{
        f"agein{unit}": f"AgeIn{unit.title()}"
        for unit in ("years", "months", "weeks", "days", "hours", "minutes", "seconds")
    },
    **{
        f"agein{unit}at": f"AgeIn{unit.title()}At"
        for unit in ("years", "months", "weeks", "days", "hours", "minutes", "seconds")
    },
}


def _mirror_sort_direction(direction_text: str) -> str:
    """The mirror of one ORDER BY key: reverse the direction AND re-derive the null ordering.

    The CQL sort emits ``ASC NULLS LAST`` / ``DESC NULLS FIRST`` (design doc §9.4), so the
    reverse of a sort is the opposite direction with the null ordering that direction calls
    for. Rewriting the direction WORD alone is not a mirror: DuckDB's ``default_null_order``
    is ``NULLS LAST`` for BOTH directions, so ``ORDER BY N DESC`` reads ``[3, 1, null]`` where
    the CQL tail of ``sort by N asc`` (``[1, 3, null]``) is the null — ``Last(from {1, null, 3}
    N sort by N asc)`` answered 3 instead of null. The ROW_NUMBER First/Last path below has
    always done it this way; this is the element-list path's copy of that rule.
    """
    text = str(direction_text).strip().upper()
    reversed_direction = "ASC" if text.startswith("DESC") else "DESC"
    nulls_order = "NULLS FIRST" if reversed_direction == "DESC" else "NULLS LAST"
    return f"{reversed_direction} {nulls_order}"


def _stored_list_define_is_a_list(meta: Any, body_ast: Any) -> bool:
    """FHIR4-81/101: does a stored-list define hold a LIST for the indexer to index?

    A stored-list define keeps its whole value in ONE CTE row per patient, and — by the meaning
    of the marker — that value IS the element list: a list literal, a typed list cast, a query's
    ``return`` values, or the elements of a multi-valued FHIR property. ``Indexer(source
    List<T>, index Integer) T`` (CQL 1.5 §17.6) is therefore the only signature that applies:
    element 0 is the whole element, element 1 does not exist. The answer is "a list" for every
    body we can see (``body_ast is not None``), and the element-type branch above is only a
    fast path.

    FHIR4-81 could not say that, because it could not TYPE a navigation define, so it carved
    navigation out ("the element type is known, or the body is not a Property"). FHIR4-89
    removed the reason (a navigation define now carries its element type; the FHIR4-89 sibling
    ``Patient.name.family`` is ``List<String>`` — 0..1 in R4, flattened through the repeated
    ``name`` — and ``First([Patient]).name.family`` is that same element). FHIR4-101 removed the
    carve-out: it was not a guard, it was the DEFECT, because the classes typing still leaves
    ``List<Any>`` (an untypeable chain, a single-valued navigation such as ``Patient.active``)
    fell through to ``Indexer(array_extract(value, 1), i)`` and answered a CHARACTER:

        define "Fam": First([Patient]).name.family      "Fam"[0]  'M'   -> 'Montavon'
        define "Flag": Patient.active                   "Flag"[0] 't'   -> 'true'
        define "ExtV": Patient.extension.value          "ExtV"[0] 'h'   -> 'hello'

    The feared failure mode (a binder error) does not exist: the value column holds a list, so
    ``LIST_EXTRACT`` reads element i+1 and out-of-range/negative indexes stay NULL. A genuine
    scalar String define is untouched — it is not a stored-list define, so it never reaches this
    function and keeps the character ``Indexer`` (``'Montavon'[1]`` is still 'o').

    A stored-list define with NO recorded body keeps the string Indexer: with nothing known about
    the body we do not claim a list we cannot see.
    """
    cql_type = str(getattr(meta, "cql_type", "") or "")
    element_type = ""
    if cql_type.startswith("List<") and cql_type.endswith(">"):
        element_type = cql_type[5:-1].split(".")[-1]
    if element_type and element_type != "Any":
        return True
    return body_ast is not None


class ListsMixin:
    """Mixin providing list operations, method invocations, and aggregation."""
    def _translate_interval(self, interval: Interval, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL interval to SQL.

        Closed null bounds are the MAXIMUM interval (unbounded per CQL
        §9.14/§9.15 Start/End: a closed null bound resolves to the point-type
        extremum), regardless of whether the null is typed
        (``Interval[null as Integer, null as Integer]``) or untyped
        (``Interval[null, null]``) — official CqlIntervalOperatorsTest pins
        ``5 in Interval[null, null]`` → true and
        ``Interval[null, null] union Interval[1, 10]`` → ``Interval[null, null]``.
        OPEN null bounds (``Interval(null, null)``) are the UNKNOWN interval
        and evaluate to null.  We pass the sentinel ``__null__`` to
        ``intervalFromBounds`` for closed null bounds so the UDF builds an
        unbounded interval; two untyped null bounds with any open bracket
        keep the null-interval behaviour (both SQL NULL → null interval).
        """
        # Interval bounds are always scalar values.  Using SCALAR usage ensures
        # that definition references become correlated subqueries instead of
        # JOIN-alias references (j1.value) which would be invisible inside
        # nested subqueries.
        low = self.translate(interval.low, usage=ExprUsage.SCALAR) if interval.low else SQLNull()
        high = self.translate(interval.high, usage=ExprUsage.SCALAR) if interval.high else SQLNull()

        # Detect typed-null bounds at the AST level:
        # ``null as Integer`` parses as BinaryExpression(op='as', left=Literal(null))
        # CQL §5.4 distinguishes null intervals from intervals with null boundaries.
        # TYPED null bounds (``null as <Type>``) always produce unbounded bounds.
        def _is_typed_null_ast(ast_node):
            """Return True if the AST node is ``null as <Type>``."""
            return (isinstance(ast_node, BinaryExpression)
                    and getattr(ast_node, 'operator', '') == 'as'
                    and isinstance(getattr(ast_node, 'left', None), Literal)
                    and getattr(ast_node.left, 'value', object()) is None)

        if interval.low and _is_typed_null_ast(interval.low):
            low = SQLLiteral("__null__")
        if interval.high and _is_typed_null_ast(interval.high):
            high = SQLLiteral("__null__")

        # UNTYPED closed null bounds on BOTH sides are the maximum interval
        # (official corpus: ``5 in Interval[null, null]`` → true). Only the
        # fully-closed two-null form is promoted; any open bracket keeps the
        # unknown-interval (null) behaviour of ``Interval(null, null)``.
        if (
            interval.low_closed and interval.high_closed
            and interval.low is not None and interval.high is not None
            and isinstance(interval.low, Literal) and interval.low.value is None
            and isinstance(interval.high, Literal) and interval.high.value is None
        ):
            low = SQLLiteral("__null__")
            high = SQLLiteral("__null__")

        return SQLInterval(
            low=low,
            high=high,
            low_closed=interval.low_closed,
            high_closed=interval.high_closed,
        )

    def _translate_list_expression(self, lst: ListExpression, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL list to SQL array."""
        self._validate_list_selector_common_type(lst)
        # CQL 1.5 listSelector grammar: '{' (query | expression)? '}' — a
        # query element makes the selector the query's result rows as a
        # list value. Wrapping a rows subquery inside SQLArray produces
        # `[(SELECT * FROM ...)]` — a multi-column subquery in scalar
        # position that DuckDB rejects. Coerce the single query element to
        # a per-row-value LIST instead (exists/Count/First/flatten/
        # singleton-from consumers all operate on the LIST shape).
        from ...parser.ast_nodes import Query as _QueryAST
        if len(lst.elements) == 1 and isinstance(lst.elements[0], _QueryAST):
            element_sql = self.translate(lst.elements[0], usage=ExprUsage.LIST)
            # Rows-shaped query translations (subquery over a retrieve CTE)
            # take the rows-to-list coercion path below. In list-source
            # contexts (aggregate folds iterating an unnest element, query
            # over a literal list), the query translation is the per-row
            # element expression itself — keep the SQLArray single-element
            # wrap (the pre-iteration-10 shape) so list-type union/concat
            # consumers still see a LIST.
            _is_rows_shaped = isinstance(element_sql, (SQLSubquery, SQLSelect))
            if _is_rows_shaped:
                # Star-shaped where-only queries (`SELECT * FROM ... AS C`)
                # project `*` — DuckDB would resolve it to the FIRST column
                # (patient_id), but the query's element type is the resource
                # (matching the unbraced query-define path: elements are
                # CQL resources, value column = row.resource).
                _inner = element_sql.query if isinstance(element_sql, SQLSubquery) else element_sql
                if isinstance(_inner, SQLSelect) and _inner.columns and isinstance(_inner.columns[0], SQLIdentifier) and _inner.columns[0].name == "*":
                    row_alias = None
                    if isinstance(_inner.from_clause, SQLAlias):
                        row_alias = _inner.from_clause.alias
                    if row_alias:
                        _inner.columns = [SQLQualifiedIdentifier(parts=[row_alias, "resource"])]
                coerced = _coerce_query_rows_to_list(element_sql)
                # Patient correlation (iteration 10 QA-017): the coerced
                # inner SELECT projects the query's value column but,
                # unlike the query-as-define path, carries no patient
                # predicate — without the correlation the per-patient LIST
                # leaks rows across patients. AND
                # `<row_alias>.patient_id = _pt.patient_id` onto the inner
                # projection (matching the QA-013 aggregate convention;
                # replace_qualified_alias fixes the alias later).
                inner_select = None
                if isinstance(coerced, SQLSubquery) and isinstance(coerced.query, SQLSelect):
                    from_clause = coerced.query.from_clause
                    if isinstance(from_clause, SQLAlias) and isinstance(from_clause.expr, SQLSubquery):
                        inner_select = from_clause.expr.query
                if isinstance(inner_select, SQLSelect) and inner_select.from_clause is not None:
                    row_alias = None
                    if isinstance(inner_select.from_clause, SQLAlias):
                        row_alias = inner_select.from_clause.alias
                    # v0.0.24 it8 (d3 HISTORIAN): only correlate when the
                    # inner FROM source actually CARRIES patient_id — a
                    # CTE-named source does; an inline constant list source
                    # (`(SELECT unnest([...]) AS I) AS _list`) does NOT, and
                    # the blind correlation raised Binder Error "Referenced
                    # table _list ... patient_id" for Count/exists over
                    # filtered inline list queries.
                    _src = inner_select.from_clause.expr
                    _carries_pid = False
                    if isinstance(_src, (SQLIdentifier,)) and _src.quoted:
                        _carries_pid = True
                    elif isinstance(_src, RetrievePlaceholder):
                        # Phase-1 translation: the retrieve is still a
                        # placeholder; it resolves to a patient-keyed
                        # retrieve CTE which carries patient_id. Skipping
                        # the correlation here leaked rows across patients
                        # for Count/First/... over `{ [Resource: VS] ... }`
                        # braced-query selectors (d3-SKEPTIC v0.0.26).
                        _carries_pid = True
                    elif isinstance(_src, SQLSubquery) and isinstance(_src.query, SQLSelect):
                        for _c in _src.query.columns or []:
                            _cname = (
                                _c.alias
                                if isinstance(_c, SQLAlias)
                                else getattr(_c, "name", None)
                            )
                            if _cname == "patient_id":
                                _carries_pid = True
                                break
                    if row_alias and _carries_pid:
                        from ._query import _patient_correlated_where
                        outer = self._correlation_patient_alias(include_resource_alias=False)
                        inner_select.where = _patient_correlated_where(
                            inner_select.where, row_alias, outer
                        )
                return coerced
            return SQLArray(elements=[element_sql])
        elements = []
        for element in lst.elements:
            source = self._static_conversion_source_node(element)
            # FHIR4-70: a multi-row ELEMENT-ROWS define
            # (`define Ids: ([Condition] C return C.id) X`) is one CTE ROW PER
            # ELEMENT, so the generic element translation produced the scalar
            # `LIMIT 1` VARCHAR — the selector became `[VARCHAR]` and
            # `Flatten({"Ids"})` failed with `flatten(VARCHAR[])` while the
            # stored-list spelling (`{ "G" }`, `define G: Patient.name.given`)
            # already nested correctly. Materialize the element list so the
            # selector element is the LIST (CQL 1.5 Appendix B list selector:
            # `{ "Ids" }` is a List<List<T>> holding the whole define list).
            _multi_row = self._multi_row_define_materialized_list(source or element)
            if _multi_row is not None:
                elements.append(_multi_row)
                continue
            element_ast = source or element
            element_sql = None
            if isinstance(element_ast, Property) and self._navigation_is_multi_valued(
                element_ast
            ):
                # WP-54: a list selector does not flatten. A multi-valued navigation
                # element (`{Patient.name.given}`) is ONE element that is a list, exactly
                # as a reference to a stored-list define is. Translated for a scalar it
                # is the first value only, so `First({Patient.name.given})` answered the
                # first name, `Last` the same, and `exists` False for a patient with no
                # names. Promoted to the list it is (CQL-18), the selector nests — the
                # official fixture `Flatten({{1,2}, {3,4}})` only makes sense if it does.
                # A single-valued navigation stays a scalar element.
                element_sql = _promote_fhirpath_text_list(
                    self.translate(element_ast, usage=ExprUsage.LIST)
                )
            if element_sql is None:
                element_sql = self.translate(element_ast, boolean_context=False)
            elements.append(element_sql)
        return SQLArray(elements=elements)

    def _navigation_is_multi_valued(self, navigation: Property) -> bool:
        """Whether the FHIR schema gives this navigation MORE THAN ONE element.

        Decided by the schema (``argument_type`` is the one typing authority), never by the
        lowered SQL: a navigation's scalar and list spellings look the same at the SQL level
        until it is promoted.
        """
        from ...translator.argument_types import argument_type
        from ...translator.overload import ListType

        return isinstance(argument_type(self.context, navigation), ListType)

    def _validate_list_selector_common_type(self, lst: ListExpression) -> None:
        """CQL-18 EXPLORER QA-005: list selector elements must share a common
        type (CQL 1.5 Appendix B List selector). A statically String vs
        numeric/Boolean heterogeneous literal list has no common element
        type; it must fail at translation time with a typed error instead of
        surfacing later as a DuckDB ConversionException on generated SQL.
        """
        from ...errors import TranslationError
        from ...parser.ast_nodes import Literal as CQLLiteral
        numeric = {"Integer", "Long", "Decimal"}
        saw_string = saw_numeric = saw_boolean = False
        for element in lst.elements:
            node = self._static_conversion_source_node(element) or element
            inferred = None
            if hasattr(self, "_infer_cql_type"):
                try:
                    inferred = self._infer_cql_type(node)
                except Exception:
                    inferred = None
            t = str(inferred or "").replace("System.", "")
            if not t or t == "Any":
                # Fall back to literal-shape inference (the expression
                # translator may not carry the full inference mixin).
                if isinstance(node, CQLLiteral):
                    v = node.value
                    if isinstance(v, bool):
                        t = "Boolean"
                    elif isinstance(v, (int, float)):
                        t = "Integer" if isinstance(v, int) else "Decimal"
                    elif isinstance(v, str):
                        t = "String"
            if t == "String":
                saw_string = True
            elif t in numeric:
                saw_numeric = True
            elif t == "Boolean":
                saw_boolean = True
        if (saw_string and (saw_numeric or saw_boolean)) or (saw_boolean and saw_numeric):
            raise TranslationError(
                "CQL list selector elements must share a common element type "
                "(CQL 1.5 Appendix B List selector); the literal list mixes "
                "incompatible element types (String/numeric/Boolean)."
            )

    def _infer_row_shape_for_expr(self, expr: Any) -> RowShape:
        """Helper to infer row shape from expression for conditional handling."""
        from ...parser.ast_nodes import Retrieve, Query

        # Check definition metadata if it's a named reference
        if hasattr(expr, 'name'):
            meta = self.context.definition_meta.get(expr.name)
            if meta:
                return meta.shape

        # Check for Identifier that references a definition
        if isinstance(expr, Identifier):
            meta = self.context.definition_meta.get(expr.name)
            if meta:
                return meta.shape

        # Check for Retrieve (always RESOURCE_ROWS)
        if isinstance(expr, Retrieve):
            return RowShape.RESOURCE_ROWS

        # Check for Query expressions (produce rows)
        if isinstance(expr, Query):
            return RowShape.RESOURCE_ROWS

        # Check for property access on RESOURCE_ROWS source
        if isinstance(expr, Property):
            return self._infer_row_shape_for_expr(expr.source)

        # Check for binary expressions that produce RESOURCE_ROWS
        if isinstance(expr, BinaryExpression):
            op = getattr(expr, 'operator', '').lower()
            if op in ('union', 'intersect', 'except'):
                return RowShape.RESOURCE_ROWS

        # Nested conditional
        if isinstance(expr, ConditionalExpression):
            then_shape = self._infer_row_shape_for_expr(expr.then_expr)
            else_shape = self._infer_row_shape_for_expr(expr.else_expr)
            if then_shape == RowShape.RESOURCE_ROWS or else_shape == RowShape.RESOURCE_ROWS:
                return RowShape.RESOURCE_ROWS
            return RowShape.PATIENT_SCALAR

        return RowShape.UNKNOWN

    def _translate_conditional_expression(self, expr: ConditionalExpression, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL conditional (if-then-else) expression to SQL CASE.

        Uses shape-aware strategy:
        - RESOURCE_ROWS branches: handled with COALESCE pattern to avoid UNION in scalar context
        - Scalar branches: standard CASE translation
        """
        # Infer shapes of branches to determine strategy
        then_shape = self._infer_row_shape_for_expr(expr.then_expr)
        else_shape = self._infer_row_shape_for_expr(expr.else_expr)

        # If either branch is RESOURCE_ROWS, use COALESCE pattern
        if then_shape == RowShape.RESOURCE_ROWS or else_shape == RowShape.RESOURCE_ROWS:
            return self._translate_conditional_with_coalesce(expr, boolean_context)

        # Otherwise safe to use standard CASE with JOINs
        return self._translate_conditional_with_case(expr, boolean_context)

    def _translate_conditional_with_case(
        self,
        expr: ConditionalExpression,
        boolean_context: bool
    ) -> SQLExpression:
        """Standard CASE translation for scalar branches."""
        condition = self.translate(expr.condition, boolean_context=True)
        then_expr = self.translate(expr.then_expr, boolean_context=boolean_context)
        else_expr = self.translate(expr.else_expr, boolean_context=boolean_context)

        # Handle SQLUnion in THEN clause - can't put UNION in scalar context
        if isinstance(then_expr, SQLUnion):
            # Convert to COALESCE of individual cases
            coalesce_args = []
            for operand in then_expr.operands:
                coalesce_args.append(SQLCase(
                    when_clauses=[(condition, operand)],
                    else_clause=SQLNull(),
                ))
            # Handle else_expr by adding it as another COALESCE arg.
            # EXP1-008: `IS NOT TRUE` so a FALSE **or NULL** condition takes
            # the else branch (`IS NULL` alone missed false; `NOT` alone
            # missed null).
            if else_expr is not None and not isinstance(else_expr, SQLNull):
                coalesce_args.append(SQLCase(
                    when_clauses=[(SQLUnaryOp(operator="IS NOT TRUE", operand=condition, prefix=False), else_expr)],
                    else_clause=SQLNull(),
                ))
            return SQLFunctionCall(name="COALESCE", args=coalesce_args)

        # Ensure type compatibility across CASE branches.
        # CQL allows mixed-type if/then/else (e.g., if bool then 'str' else bool).
        # DuckDB requires all branches to have compatible types.
        then_is_str = isinstance(then_expr, SQLLiteral) and isinstance(then_expr.value, str)
        else_is_str = isinstance(else_expr, SQLLiteral) and isinstance(else_expr.value, str)
        if then_is_str and not else_is_str and not isinstance(else_expr, (SQLNull, SQLLiteral)):
            else_expr = SQLCast(expression=else_expr, target_type="VARCHAR")
        elif else_is_str and not then_is_str and not isinstance(then_expr, (SQLNull, SQLLiteral)):
            then_expr = SQLCast(expression=then_expr, target_type="VARCHAR")

        result = SQLCase(
            when_clauses=[(condition, then_expr)],
            else_clause=else_expr,
        )
        # Propagate Quantity type hint through CASE branches
        if getattr(then_expr, 'result_type', None) == "Quantity" or getattr(else_expr, 'result_type', None) == "Quantity":
            result.result_type = "Quantity"
        return result

    def _translate_conditional_with_coalesce(
        self,
        expr: ConditionalExpression,
        boolean_context: bool
    ) -> SQLExpression:
        """Use COALESCE pattern for RESOURCE_ROWS branches.

        For RESOURCE_ROWS branches, we translate each branch independently
        and use COALESCE to select the non-null result. This prevents issues
        with putting UNION/subquery results in scalar CASE context.
        """
        condition = self.translate(expr.condition, boolean_context=True)
        then_expr = self._ensure_scalar_for_case(
            self.translate(expr.then_expr, boolean_context=boolean_context))
        else_expr = self._ensure_scalar_for_case(
            self.translate(expr.else_expr, boolean_context=boolean_context))

        coalesce_args = []

        # Handle THEN expression
        if isinstance(then_expr, SQLUnion):
            # Multiple union operands - each gets its own CASE
            for operand in then_expr.operands:
                coalesce_args.append(SQLCase(
                    when_clauses=[(condition, self._ensure_scalar_for_case(operand))],
                    else_clause=SQLNull(),
                ))
        elif then_expr is not None and not isinstance(then_expr, SQLNull):
            coalesce_args.append(SQLCase(
                when_clauses=[(condition, self._ensure_scalar_for_case(then_expr))],
                else_clause=SQLNull(),
            ))

        # Handle ELSE expression (when condition is FALSE / NOT condition).
        # EXP1-008: a NULL condition must take the ELSE branch (CQL treats a
        # null condition as false for conditionals), but `NOT NULL` is NULL —
        # `condition IS NOT TRUE` covers both false and null.
        _not_condition = SQLUnaryOp(
            operator="IS NOT TRUE", operand=condition, prefix=False
        )
        if isinstance(else_expr, SQLUnion):
            # For UNION in else, add operands directly (selected when condition is false)
            for operand in else_expr.operands:
                coalesce_args.append(SQLCase(
                    when_clauses=[(_not_condition, operand)],
                    else_clause=SQLNull(),
                ))
        elif else_expr is not None and not isinstance(else_expr, SQLNull):
            coalesce_args.append(SQLCase(
                when_clauses=[(_not_condition, self._ensure_scalar_for_case(else_expr))],
                else_clause=SQLNull(),
            ))

        if not coalesce_args:
            return SQLNull()

        if len(coalesce_args) == 1:
            return coalesce_args[0]

        return SQLFunctionCall(name="COALESCE", args=coalesce_args)

    @staticmethod
    def _ensure_scalar_for_case(sql_expr: SQLExpression) -> SQLExpression:
        """Ensure a SQL expression is scalar-safe for use in CASE branches.

        When a Query translates to a multi-column SELECT (patient_id, resource
        or SELECT *), it cannot appear in a scalar CASE branch.  Wrap it as
        a subquery that returns only the ``resource`` column.
        """
        inner = sql_expr
        if isinstance(inner, SQLSubquery):
            inner = inner.query

        if isinstance(inner, SQLSelect):
            cols = inner.columns
            if isinstance(cols, list):
                has_star = any(
                    (isinstance(c, SQLRaw) and c.sql.strip() == "*")
                    or (isinstance(c, SQLIdentifier) and c.name == "*")
                    for c in cols
                )
                if len(cols) > 1 or has_star:
                    inner_alias = "_scq"
                    return SQLSubquery(query=SQLSelect(
                        columns=[SQLQualifiedIdentifier(parts=[inner_alias, "resource"])],
                        from_clause=SQLAlias(
                            expr=SQLSubquery(query=inner) if not isinstance(sql_expr, SQLSubquery) else sql_expr,
                            alias=inner_alias,
                        ),
                    ))
        return sql_expr

    def _translate_case_expression(self, expr: CaseExpression, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL case expression to SQL CASE."""
        from ...translator.expressions._query import _demote_audit_struct_to_bool

        when_clauses = []
        is_searched_case = expr.comparand is None

        reached_true_tail = False
        else_clause = None
        for item in expr.case_items:
            condition = self.translate(item.when, boolean_context=True)
            condition = _demote_audit_struct_to_bool(condition)
            if is_searched_case and isinstance(condition, SQLLiteral):
                if condition.value is False:
                    continue
                if condition.value is True:
                    true_result = self.translate(item.then, boolean_context=boolean_context)
                    if not when_clauses:
                        # No earlier (dynamic) whens: everything before was
                        # statically false, so this branch wins outright.
                        return true_result
                    # Earlier dynamic whens exist: CASE is first-match, so a
                    # later literal-true when is only the fallback. Later
                    # whens and the else clause are unreachable past it.
                    else_clause = true_result
                    reached_true_tail = True
                    break
            result = self.translate(item.then, boolean_context=boolean_context)
            when_clauses.append((condition, result))

        if not reached_true_tail and expr.else_expr:
            else_clause = self.translate(expr.else_expr, boolean_context=boolean_context)

        if is_searched_case and not when_clauses:
            return else_clause if else_clause is not None else SQLNull()

        comparand = None
        if expr.comparand:
            comparand = self.translate(expr.comparand, boolean_context=False)

        # Check if any when_clauses have SQLUnion as result - can't put UNION in scalar context
        has_union_result = any(isinstance(result, SQLUnion) for _, result in when_clauses)
        if has_union_result:
            # Convert to COALESCE of individual cases
            coalesce_args = []
            for cond, result in when_clauses:
                if isinstance(result, SQLUnion):
                    for operand in result.operands:
                        coalesce_args.append(SQLCase(
                            when_clauses=[(cond, operand)],
                            else_clause=SQLNull(),
                        ))
                else:
                    coalesce_args.append(SQLCase(
                        when_clauses=[(cond, result)],
                        else_clause=SQLNull(),
                    ))
            # Handle else_clause
            if else_clause is not None and not isinstance(else_clause, SQLNull):
                # For simplicity, just add else as another arg (will be selected if all others are NULL)
                if isinstance(else_clause, SQLUnion):
                    for operand in else_clause.operands:
                        coalesce_args.append(operand)
                else:
                    coalesce_args.append(else_clause)
            return SQLFunctionCall(name="COALESCE", args=coalesce_args)

        return SQLCase(
            when_clauses=when_clauses,
            else_clause=else_clause,
            operand=comparand,
        )

    def _translate_tuple_expression(self, tup: TupleExpression, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL tuple to SQL JSON using json_object().
        
        Uses json_object('key', value, ...) instead of to_json(struct_pack(key := value))
        because struct_pack's := syntax fails inside DuckDB CASE expressions.
        """
        args = []
        for elem in tup.elements:
            name = elem.name
            value = self.translate(elem.type, boolean_context=False)
            value = self._narrow_to_resource_column(value)
            args.append(SQLLiteral(value=name))
            args.append(value)

        return SQLFunctionCall(name="json_object", args=args)

    def _translate_instance_expression(self, inst: InstanceExpression, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL instance expression to SQL."""
        if inst.type == "Interval":
            # Handle Interval[low, high] syntax
            low_elem = next((e for e in inst.elements if e.name == "low"), None)
            high_elem = next((e for e in inst.elements if e.name == "high"), None)
            low_closed_elem = next((e for e in inst.elements if e.name == "lowClosed"), None)
            high_closed_elem = next((e for e in inst.elements if e.name == "highClosed"), None)

            low = self.translate(low_elem.type, boolean_context=False) if low_elem else SQLNull()
            high = self.translate(high_elem.type, boolean_context=False) if high_elem else SQLNull()
            low_closed = True
            high_closed = True

            if low_closed_elem:
                closed_val = self.translate(low_closed_elem.type, boolean_context=False)
                if isinstance(closed_val, SQLLiteral) and isinstance(closed_val.value, bool):
                    low_closed = closed_val.value

            if high_closed_elem:
                closed_val = self.translate(high_closed_elem.type, boolean_context=False)
                if isinstance(closed_val, SQLLiteral) and isinstance(closed_val.value, bool):
                    high_closed = closed_val.value

            return SQLInterval(low=low, high=high, low_closed=low_closed, high_closed=high_closed)

        # `Quantity { .. }` and the namespaced `System.Quantity { .. }` of
        # FHIRHelpers 4.4 are one type: the bare name decides.
        if self._bare_cql_type_name(inst.type) == "Quantity":
            # Handle Quantity { value: 5, unit: 'mg' } and Quantity { value: <expr>, unit: <expr> }
            value_elem = next((e for e in inst.elements if e.name == "value"), None)
            unit_elem = next((e for e in inst.elements if e.name == "unit"), None)

            value = 0.0
            unit = ""
            dynamic_value_sql = None  # set when value is a non-literal expression
            dynamic_unit_sql = None  # set when unit is a non-literal expression

            if value_elem:
                val_expr = self.translate(value_elem.type, boolean_context=False)
                if isinstance(val_expr, SQLLiteral):
                    value = float(val_expr.value) if not isinstance(val_expr.value, float) else val_expr.value
                else:
                    # Dynamic expression (e.g., duration in days of X) — cannot
                    # serialize to a compile-time literal; build JSON at runtime.
                    dynamic_value_sql = val_expr

            if unit_elem:
                unit_expr = self.translate(unit_elem.type, boolean_context=False)
                if isinstance(unit_expr, SQLLiteral) and isinstance(unit_expr.value, str):
                    unit = unit_expr.value
                else:
                    dynamic_unit_sql = unit_expr

            if dynamic_value_sql is not None or dynamic_unit_sql is not None:
                from ...translator.types import SQLFunctionCall as _SFC, SQLLiteral as _SL
                # Quantity `value` is a Decimal (CQL 1.5 §7), and `parse_quantity`
                # reads a JSON NUMBER: an element reached through the FHIR text
                # transport (`fhirpath_text(.., 'value.value.value')` → `'1.5'`)
                # must be typed, or the object carries `"value":"1.5"` and the
                # Quantity has no value (QA-D04-004).
                value_sql = (
                    dynamic_value_sql if dynamic_value_sql is not None
                    else _SL(value=value)
                )
                return _SFC(
                    name="parse_quantity",
                    args=[_SFC(
                        name="json_object",
                        args=[
                            _SL(value="value"),
                            SQLCast(expression=value_sql, target_type="DECIMAL(38, 8)", try_cast=True),
                            _SL(value="unit"),
                            dynamic_unit_sql if dynamic_unit_sql is not None else _SL(value=unit),
                            _SL(value="system"), _SL(value="http://unitsofmeasure.org"),
                        ],
                    )],
                )
            return self._translate_quantity(Quantity(value=value, unit=unit), boolean_context)

        # CQL-03 QA-002: Ratio { numerator: X, denominator: Y } tuple
        # selectors must produce canonical FHIR Ratio JSON with
        # quantity-object components, so ratioCompare()/accessors see the
        # same shape as ToRatio() literals. The generic json_object path
        # embeds quantity JSON as raw scalars/strings, which
        # _parse_valid_ratio rejects (equality → null, equivalence → false).
        if self._bare_cql_type_name(inst.type) == "Ratio":
            folded = self._fold_ratio_instance(inst)
            if folded is not None:
                return folded

        # CQL-02 QA-002: Concept { codes: { ... } } instances with statically
        # resolvable members must produce the same structured Concept JSON as
        # ToConcept/named concept declarations. The generic json_object path
        # below embeds already-serialized named-code literals as STRINGS
        # inside the codes list, double-serializing them.
        if self._bare_cql_type_name(inst.type) == "Concept":
            folded = self._fold_static_concept_instance(inst)
            if folded is not None:
                return folded

        # Generic instance - build JSON object
        args = []
        for elem in inst.elements:
            name = elem.name
            value = self.translate(elem.type, boolean_context=False)
            args.append(SQLLiteral(value=name))
            args.append(value)

        return SQLFunctionCall(name="json_object", args=args)

    def _fold_ratio_instance(self, inst: InstanceExpression):
        """Fold a Ratio { numerator: X, denominator: Y } instance to canonical
        FHIR Ratio JSON with quantity-object components.

        Per CQL 1.5 (Types/Ratio + Appendix B), the Ratio constructor takes
        Quantity components; Integer/Decimal components implicitly convert to
        unit-'1' quantities. Components are emitted as nested JSON objects
        (CAST(<quantity JSON> AS JSON)) so ratioCompare's quantity-object
        validation accepts them, matching the ToRatio() literal shape.

        Returns None when a component cannot be statically folded to a
        quantity, letting the generic instance path apply.
        """
        def component_quantity_sql(elem):
            if elem is None:
                return SQLNull()
            node = elem.type
            if isinstance(node, Literal):
                if node.value is None:
                    return SQLNull()
                if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                    return self._translate_quantity(
                        Quantity(value=node.value, unit="1"), boolean_context=False
                    )
                return None
            if self._is_cql_quantity_expr(node):
                return _ensure_parse_quantity(
                    self.translate(node, boolean_context=False)
                )
            return None

        numerator_elem = next((e for e in inst.elements if e.name == "numerator"), None)
        denominator_elem = next((e for e in inst.elements if e.name == "denominator"), None)
        numerator = component_quantity_sql(numerator_elem)
        denominator = component_quantity_sql(denominator_elem)
        if numerator is None or denominator is None:
            return None

        def as_json_object(expr):
            # parse_quantity(...) yields VARCHAR quantity JSON; nest it as a
            # JSON object so json_object('numerator', ...) stores the object,
            # not a double-encoded string.
            return SQLCast(expression=expr, target_type="JSON")

        return SQLFunctionCall(
            name="json_object",
            args=[
                SQLLiteral(value="numerator"), as_json_object(numerator),
                SQLLiteral(value="denominator"), as_json_object(denominator),
            ],
        )

    def _fold_static_concept_instance(self, inst: InstanceExpression):
        """Fold a Concept instance with statically known members to a literal.

        Returns None when any codes member is not statically resolvable so
        dynamic Concept instances keep the generic runtime construction.
        """
        import json as _json

        codes = None
        display = None
        for elem in inst.elements:
            if elem.name == "codes" and isinstance(elem.type, ListExpression):
                entries = []
                for item in elem.type.elements:
                    value = self._static_clinical_value_object(item)
                    if not (isinstance(value, dict) and value.get("code")):
                        return None
                    entries.append(self._normalize_static_clinical_code(value))
                codes = entries
            elif elem.name == "display":
                display_expr = self.translate(elem.type, boolean_context=False)
                if isinstance(display_expr, SQLLiteral) and isinstance(display_expr.value, str):
                    display = display_expr.value
        if codes is None:
            return None
        concept_obj = {"codes": codes}
        if display is not None:
            concept_obj["display"] = display
        return SQLLiteral(value=_json.dumps(concept_obj, separators=(",", ":")))

    def _receiver_is_context_patient(self, node: Any) -> bool:
        """True when ``node`` is the context resource itself (``Patient`` in a
        patient-context library) - not an alias and not a navigation of one."""
        if not isinstance(node, Identifier) or node.quoted:
            return False
        symbol = self.context.resolve_symbol(node.name)
        return symbol is None or symbol.symbol_type != "alias"

    def _cql_fluent_overload_on_retrieve(
        self, method: str, resource_type: Optional[str], argument_asts: list, *, allow_status_filter: bool = False
    ) -> Optional[object]:
        """The CQL-bodied fluent overload a call on a bare retrieve expands through.

        Resolved like ``FluentFunctionTranslator.translate_fluent_call`` resolves it
        (the library's own declaration first, then the included libraries), and only
        when nothing else owns the call: a body of CQL (not a template or a stub) and
        no dynamic status filter, which has its own AST builder.
        """
        fluent_translator = self.context.fluent_translator
        func = self.context.get_function(
            method, resource_type=resource_type, argument_nodes=argument_asts
        )
        library_name = None
        if func is None or not getattr(func, "is_fluent", False):
            func = None
            for lib_alias in self.context.includes.keys():
                lib_func = self.context.resolve_library_function(
                    lib_alias, method, resource_type=resource_type
                )
                if lib_func and getattr(lib_func, "is_fluent", False):
                    func, library_name = lib_func, lib_alias
                    break
        if not (func and getattr(func, "is_fluent", False) and func.expression):
            return None
        if not allow_status_filter and fluent_translator._has_dynamic_status_filter(method, self.context, func):
            return None
        if fluent_translator._cql_body_has_unsupported_construct(func.expression):
            return None
        parameters = []
        for param in func.parameters or []:
            param_type = getattr(param, "type", None)
            param_type = getattr(param_type, "name", None) or (
                repr(param_type) if param_type is not None else None
            )
            parameters.append((param.name, param_type))
        return FunctionDef(
            name=func.name,
            library_name=library_name,
            parameters=parameters,
            return_type=func.return_type,
            body=func.expression,
            fluent=True,
        )

    def _expand_fluent_on_retrieve(self, expr: MethodInvocation, overload) -> Optional[Any]:
        """The CQL AST of a fluent call on a bare retrieve, expanded with the receiver."""

        from ...parser.ast_nodes import Query, Retrieve

        if self.context.function_inliner is None or not isinstance(expr.source, (Retrieve, Query)):
            return None
        return self.context.function_inliner.expand_function(
            expr.method, expr.source, expr.arguments, overload=overload
        )

    def _query_valued_navigable_call(self, argument: Any) -> Optional[Any]:
        """The QUERY an argument stands for, when it is a query-valued fluent call on a bare
        retrieve (AMUX-271 review) or a NAVIGATION over one (AMUX-275 review H2:
        `Count([Observation].pick().id)`); else None."""
        from ...parser.ast_nodes import MethodInvocation, Property, Query

        if isinstance(argument, Property):
            simple = self._navigable_retrieve_query(argument.source)
            if simple is not None:
                sources, _query, library, alias, returned = simple
                return Query(
                    source=[sources[0]],
                    where=_query.where,
                    return_clause=ReturnClause(
                        expression=Property(source=Identifier(name=alias), path=argument.path),
                        distinct=returned.distinct if returned is not None else False,
                    ),
                    sort=_query.sort,
                )
            return None
        if not isinstance(argument, MethodInvocation):
            return None
        overload = self._cql_fluent_overload_on_retrieve(
            argument.method, None, argument.arguments, allow_status_filter=True
        )
        if overload is None:
            return None
        expanded = self._expand_fluent_on_retrieve(argument, overload)
        return expanded if isinstance(expanded, Query) else None

    def _expand_query_valued_fluent_args(self, func: FunctionRef) -> FunctionRef:
        """Replace a QUERY-valued fluent call on a bare retrieve inside a function's
        arguments by its expansion.

        Independent review of this branch: `Count([Observation].big())`, where `big` is
        `xs O where … return O`, was lowered to the ROW select of the expanded query, which
        Count's row-count branch read WITHOUT the patient predicate — every patient got the
        whole corpus's count (4,4,4; right is 3,1,0). The same query written inline
        (`Count(from [Observation] O where … return O)`) takes the aggregate's own query
        path and is correlated. Substituting the expanded QUERY as the argument sends the
        call down that path. Only a QUERY-valued body is substituted; a scalar body keeps
        the method path. A status-filter function is included: its own AST builder answers
        the method form without the patient predicate in exactly the same way.
        """
        from ...parser.ast_nodes import FunctionRef as _FunctionRef

        if not func.arguments:
            return func
        arguments = list(func.arguments)
        changed = False
        for index, argument in enumerate(arguments):
            if not isinstance(argument, (MethodInvocation, Property)):
                continue
            expanded = self._query_valued_navigable_call(argument)
            if expanded is not None:
                # AMUX-281: mark the substituted node so a SCALAR consumer of the
                # argument can tell the substituted navigation apart from a query
                # the AUTHOR wrote (see `_translate_scalar_function_argument`).
                try:
                    expanded._fhir4ds_substituted_navigation = True
                except AttributeError:  # pragma: no cover - frozen/extended AST
                    pass
                arguments[index] = expanded
                changed = True
        return _FunctionRef(name=func.name, arguments=arguments) if changed else func

    def _translate_method_invocation(self, expr: MethodInvocation, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL method invocation to SQL."""
        # Check if this is a library-qualified function call (e.g., QICoreCommon.ToInterval(X))
        # before translating the source as an expression.
        # WP-59: a query alias or local definition of the same name shadows the include alias.
        if (
            isinstance(expr.source, Identifier)
            and expr.source.name in self.context.includes
            and not identifier_binds_a_query_alias(self.context, expr.source)
            and not names_library_definition(self.context, expr.source.name)
        ):
            library_alias = expr.source.name
            func_name = expr.method
            # Delegate to function ref translation with library-qualified name
            from ...parser.ast_nodes import FunctionRef as CQLFunctionRef
            qualified_func = CQLFunctionRef(name=f"{library_alias}.{func_name}", arguments=expr.arguments)
            return self._translate_function_ref(qualified_func, boolean_context=boolean_context)

        method = expr.method
        # CQL 1.5 §Empty, method spelling: `X.empty()`.
        if method.lower() == "empty":
            return self._translate_empty_source(expr.source)
        # CQL 1.5 §10.1: `X.exists()` is `exists (X)`. It fell through to the
        # generic method call below and emitted an SQL function named `exists`.
        if method.lower() == "exists":
            return self._translate_exists_expression(
                ExistsExpression(source=expr.source), usage=ExprUsage.BOOLEAN
            )

        # RESOURCE_ROWS definition aliases must surface the per-patient
        # element LIST for element-selection methods (CQL 1.5 Appendix B
        # First/Last/SingletonFrom); generic identifier translation
        # scalarizes the reference instead.
        _method_lower = method.lower()
        if (
            isinstance(expr.source, Identifier)
            and _method_lower in {"first", "last", "singletonfrom"}
        ):
            _rows_list = self._definition_resource_rows_list(expr.source.name)
            if _rows_list is not None:
                _pos = 1 if _method_lower in {"first", "singletonfrom"} else -1
                return SQLFunctionCall(
                    name="list_extract",
                    args=[_rows_list, SQLLiteral(value=_pos)],
                )
            # FHIR4-70: the method form of the same element-rows-define defect
            # the function form has (`"Ids".first()`). Materialize the whole
            # per-patient element list — the generic receiver translation
            # scalarizes it to a `LIMIT 1` VARCHAR and list_extract
            # CHARACTER-SLICES it ('c1' -> 'c'). FHIR4-65 doctrine: the
            # consumer materializes, the define keeps its row CTE.
            if _method_lower in {"first", "last"}:
                _multi_row_src = self._multi_row_define_materialized_list(expr.source)
                if _multi_row_src is not None:
                    _pos = 1 if _method_lower == "first" else -1
                    return SQLFunctionCall(
                        name="list_extract",
                        args=[_multi_row_src, SQLLiteral(value=_pos)],
                    )
        source_usage = (
            ExprUsage.LIST
            if method.lower() in {"first", "last", "singletonfrom", "count", "distinct", "where", "select"}
            else ExprUsage.SCALAR
        )
        # Fluent receiver that is a RESOURCE_ROWS definition (CMS136:
        # `("Qualifying Numerator Encounter".isEncounterPerformed())`):
        # CQL fluent functions apply ELEMENTWISE over list receivers, but
        # generic SCALAR translation demotes the definition reference to a
        # LIMIT-1 subquery projecting only `resource` — the inlined body
        # query then builds `SELECT patient_id, resource FROM (<demotion>)`
        # (dangling patient_id) and downstream `<query-alias>.patient_id`
        # correlations fail (Binder Error). Build the rows SELECT directly,
        # mirroring what retrieve receivers produce.
        _rows_def_cte = None
        if (
            source_usage == ExprUsage.SCALAR
            and isinstance(expr.source, Identifier)
        ):
            _rows_def_cte = self._definition_resource_cte_name(expr.source.name)
        if _rows_def_cte is not None:
            _outer_pid = (
                self._correlation_patient_alias()
            )
            source = SQLSubquery(query=SQLSelect(
                columns=[
                    SQLIdentifier(name="patient_id"),
                    SQLIdentifier(name="resource"),
                ],
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name=_rows_def_cte, quoted=True),
                    alias="sub",
                ),
                where=SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                ),
            ))
        else:
            # FHIR4-107: a filtered navigation as the receiver of a list method
            # (`X.where(url = '…').first()`, `.count()`) is ONE navigation.
            _fused = (
                self._filtered_navigation_list(expr.source)
                if isinstance(expr.source, Query)
                else None
            )
            if _fused is not None and _method_lower == "count":
                # FHIRPath `count()` of an empty navigation is 0, not null.
                return SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(name="ARRAY_LENGTH", args=[_fused, SQLLiteral(value=1)]),
                        SQLLiteral(value=0),
                    ],
                )
            # FHIR4-111 item 3: `.select(<field>)` over a filtered navigation folds into the
            # SAME navigation. Lowered separately it became `LIST_SELECT(<list>, value)`,
            # which resolved the projection as a bare SQL column
            # (`Binder Error: Referenced column "value" not found`).
            if _method_lower == "select":
                _fused_projection = self._filtered_navigation_list(expr)
                if _fused_projection is not None:
                    return _fused_projection
            # The built-in `first()` / `last()` take ONE operand (Appendix B
            # `First(source List<T>)`). With arguments, the call is a library's OWN
            # `first(n)` when one is declared — then the inliner path further down
            # handles it and must get its chance — and otherwise invalid CQL:
            # dropping the arguments (as the redirect below used to) turned
            # `(...).first(1)` into `First(...)`.
            _library_first = False
            if (
                _method_lower in {"first", "last"}
                and expr.arguments
                and self.context.function_inliner is not None
            ):
                _library_first = (
                    self.context.function_inliner.expand_function(
                        _method_lower, expr.source, expr.arguments
                    )
                    is not None
                )
            if _method_lower in {"first", "last"} and expr.arguments and not _library_first:
                raise TranslationError(
                    f"'{_method_lower}' takes no arguments besides the collection it is called "
                    f"on (got {len(expr.arguments)}): {_method_lower}({', '.join('@this' for _ in expr.arguments)}). "
                    "First and Last are declared with a single List<T> operand."
                )
            if _library_first:
                # REV-002: the inliner CAN expand a library-defined `first`/`last`, so the
                # LIBRARY's body is the answer. Answering it here keeps the built-in dispatch
                # below unreachable for this call — that dispatch returns
                # `list_extract(<receiver>, 1)` with the ARGUMENTS DROPPED, so a library's
                # own `first(n)` was silently replaced by the built-in (`{5, 6, 7}.first(2)`
                # answered 5, the built-in's first element, instead of the library's answer).
                # The inliner is consulted through the same expansion the generic path at the
                # end of this method uses, including its library scope.
                _expanded_first = self.context.function_inliner.expand_function(
                    _method_lower, expr.source, expr.arguments
                )
                if _expanded_first is not None:
                    with self.context.inlined_library(
                        self._library_of_function(_method_lower)
                    ):
                        return self.translate(_expanded_first)
            if (
                _fused is None
                and not _library_first
                and _method_lower in {"first", "last"}
                and isinstance(expr.source, (Query, Retrieve))
            ):
                # AMUX-271 #1: a BARE RETRIEVE receiver (`[Observation].first()`) is the
                # same function form. Translated on its own the retrieve is a
                # resource-type placeholder, and `list_extract("Observation", 1)` is
                # `Referenced column "Observation" not found`.
                # WP-44: a QUERY receiver (`(from … N where … return N).first()`) IS the function form
                # `First(from …)` (CQL 1.5: `X.f()` is `f(X)`). Translated as a LIST the query is a bare
                # select, and `list_extract(<select>, 1)` made DuckDB read a SCALAR subquery: a binder
                # error for an Integer result and, for a String result, the VARCHAR overload — the first
                # CHARACTER of one arbitrary row. One implementation of First/Last over a query.
                return self.translate(
                    FunctionRef(
                        name="First" if _method_lower == "first" else "Last", arguments=[expr.source]
                    ),
                    boolean_context=boolean_context,
                )
            source = _fused if _fused is not None else self.translate(expr.source, usage=source_usage)
        args = [self.translate(arg, boolean_context=False) for arg in expr.arguments]

        # Element-selection methods need the LIST-returning fhirpath UDF as
        # their source. `fhirpath_text` returns the FIRST match as a VARCHAR
        # scalar, so `list_extract(fhirpath_text(...), 1)` slices a single
        # CHARACTER out of that string instead of selecting the first list
        # element (e.g. Patient.address.first().city navigated from '{').
        # The property translator emits fhirpath_text even under LIST usage,
        # so repair the source here by swapping the scalar UDF for the list
        # form (both take the same resource/path arguments).
        if _method_lower in {"first", "last", "singletonfrom"} and isinstance(source, SQLFunctionCall):
            if source.name == "fhirpath_text" and len(source.args) >= 1:
                source = SQLFunctionCall(name="fhirpath", args=list(source.args))
            elif (
                source.name == "from_json"
                and len(source.args) >= 1
                and isinstance(source.args[0], SQLFunctionCall)
                and source.args[0].name == "fhirpath_text"
            ):
                # from_json(fhirpath_text(x, p), '["VARCHAR"]') — swap the
                # inner scalar call for the list form and drop the from_json
                # wrapper (fhirpath already returns a typed list).
                source = SQLFunctionCall(
                    name="from_json",
                    args=[
                        SQLFunctionCall(name="fhirpath", args=list(source.args[0].args))
                    ] + list(source.args[1:]),
                )

        # EXP1-009: the method form must enforce the same List<T> signature
        # as the function form — a statically String receiver silently
        # character-indexed ('abc'.first() -> 'a').
        if _method_lower in {"first", "last", "singletonfrom"}:
            self._reject_scalar_string_list_function_arg(
                [source],
                {"first": "First", "last": "Last"}.get(_method_lower, "SingletonFrom"),
            )

        # Handle common method invocations
        # REV-002: these two branches answer the BUILT-IN First/Last, so they must be
        # unreachable once `_library_first` is set (a library-defined `first`/`last` is
        # answered above by inlining its body). The guard is explicit so a future edit
        # cannot reintroduce the silent substitution.
        if method.lower() == "first" and not _library_first:
            # DuckDB uses list_extract with 1-based indexing
            return SQLFunctionCall(name="list_extract", args=[source, SQLLiteral(value=1)])

        if method.lower() == "last" and not _library_first:
            # DuckDB uses list_extract with -1 for last element
            return SQLFunctionCall(name="list_extract", args=[source, SQLLiteral(value=-1)])

        if method.lower() == "singletonfrom":
            # Singleton expects exactly one element - use list_extract
            return SQLFunctionCall(name="list_extract", args=[source, SQLLiteral(value=1)])

        if method.lower() == "count":
            return SQLFunctionCall(name="ARRAY_LENGTH", args=[source])

        if method.lower() == "distinct":
            # FHIR4-129: `X.distinct()` IS the CQL prefix operator `distinct X` (CQL 1.5
            # §10.2 / Appendix B), exactly as `X.first()` is `First(X)` (FHIR4-70) and
            # `Patient.ageInYearsAt(asOf)` is `AgeInYearsAt(asOf)` (WP-29). It used to be
            # answered here, in isolation, by DuckDB's `ARRAY_DISTINCT(<receiver>)`:
            #
            #   * a receiver that lowers to a scalar - every element-rows define
            #     (`([Observation] O return O.id)` becomes a `LIMIT 1` VARCHAR) and every
            #     inline query - binder-failed: `array_distinct(VARCHAR)`;
            #   * a receiver that IS a list was de-duplicated by RAW value comparison
            #     instead of CQL equality, so `{100 'cm', 1 'm'}` stayed two elements
            #     (FHIR4-118), and no patient correlation was applied to a rows-shaped
            #     receiver.
            #
            # So: build the prefix-operator node and let the ONE `distinct` lowering answer
            # it (`_translate_distinct_expression`), which owns the define/parameter/null
            # cases, the CQL-equality mechanism choice by element type, and the patient
            # correlation. Dispatch must not depend on the spelling the author chose.
            if expr.arguments:
                # §10.2 declares ONE signature, `Distinct(argument List<T>) List<T>`; the
                # method spelling takes no argument. Ignoring an author's argument would
                # answer a different question silently (WP-29 arity discipline).
                raise TranslationError(
                    "CQL 'distinct' takes no argument: it is the prefix operator "
                    f"'distinct <list>', and {method}() is its method spelling."
                )
            return self._translate_distinct_expression(DistinctExpression(source=expr.source))

        if method.lower() == "where":
            # where is handled by the query translator
            # For method form, treat as filter
            if args:
                return SQLFunctionCall(name="LIST_FILTER", args=[source, args[0]])
            return source

        if method.lower() == "select":
            if args:
                return SQLFunctionCall(name="LIST_SELECT", args=[source, args[0]])
            return source

        # FHIRCommon ext(element, url) -> extension.where(url='URL')
        # Returns JSON so subsequent .value/.valueCoding access can be flattened
        if method == "ext" and len(args) == 1:
            url_val = getattr(args[0], 'value', None)
            if url_val and isinstance(url_val, str):
                escaped_url = escape_fhirpath_string_literal(url_val)
                fhirpath_expr = f"extension.where(url='{escaped_url}')"
                return SQLFunctionCall(
                    name="fhirpath_json",
                    args=[source, SQLLiteral(value=fhirpath_expr)],
                )

        # toInterval(): converts choice-type values (Period, DateTime, etc.)
        # to an interval.  intervalStart/End UDFs natively parse Period JSON
        # and bare datetime strings, so for Period values we pass through
        # and for scalar datetimes we wrap in a point-interval.
        if method.lower() == "tointerval":
            # NULL guard: if the source value is NULL, toInterval() must
            # return NULL so that Coalesce(...) can fall through correctly.
            # Without this, intervalFromBounds(NULL, NULL, ...) returns a
            # non-NULL JSON object {"low":null,"high":null,...}.
            return SQLCase(
                when_clauses=[
                    (
                        SQLBinaryOp(
                            operator="IS",
                            left=source,
                            right=SQLNull(),
                        ),
                        SQLLiteral(value=None),
                    ),
                    (
                        SQLFunctionCall(
                            name="starts_with",
                            args=[
                                SQLFunctionCall(name="LTRIM", args=[source]),
                                SQLLiteral(value="{"),
                            ],
                        ),
                        source,
                    ),
                ],
                else_clause=SQLFunctionCall(
                    name="intervalFromBounds",
                    args=[source, source, SQLLiteral(value=True), SQLLiteral(value=True)],
                ),
            )

        # Handle references() BEFORE the fluent translator to avoid wrong
        # overload selection.  The CQL library defines 4 overloads of
        # references(); the overload resolver only matches on the first
        # parameter type and can pick references(Reference, Resource) when
        # references(Reference, String) is needed, causing
        # fhirpath_text(fhirpath_text(C.resource,'id'),'id') double-wrapping.
        # We handle all cases directly with proper AST construction.
        if method.lower() == "references":
            if args:
                arg = args[0]
                if isinstance(arg, SQLIdentifier):
                    # Arg is a resource alias — extract its id
                    id_expr = SQLFunctionCall(
                        name="json_extract_string",
                        args=[SQLQualifiedIdentifier(parts=[arg.name, "resource"]), SQLLiteral(value="$.id")],
                    )
                elif isinstance(arg, SQLQualifiedIdentifier) and arg.parts[-1] == "resource":
                    # Arg is a resource column (e.g., QualifyingEncounter.resource) — extract id
                    id_expr = SQLFunctionCall(
                        name="json_extract_string",
                        args=[arg, SQLLiteral(value="$.id")],
                    )
                elif (
                    isinstance(arg, SQLFunctionCall)
                    and arg.name == "fhirpath_text"
                    and len(arg.args) >= 2
                    and isinstance(arg.args[1], SQLLiteral)
                    and arg.args[1].value == "id"
                ):
                    # Already an id extraction — use directly
                    id_expr = arg
                else:
                    # Unknown expression — wrap in fhirpath_text to extract id safely
                    id_expr = SQLFunctionCall(
                        name="fhirpath_text",
                        args=[arg, SQLLiteral(value="id")],
                    )
                # CQL semantics: resource.id = Last(Split(reference.reference, '/'))
                # Extract reference URL from source, split on '/', take last segment
                ref_url = self._flatten_fhirpath_source(source, "reference", "fhirpath_text")
                last_segment = SQLFunctionCall(
                    name="LIST_EXTRACT",
                    args=[
                        SQLFunctionCall(name="STR_SPLIT", args=[ref_url, SQLLiteral(value="/")]),
                        SQLLiteral(value=-1),
                    ],
                )
                return SQLBinaryOp(operator="=", left=id_expr, right=last_segment)
            return SQLLiteral(value=True)

        # Get resource_type - first try to extract from source expression (AST),
        # then fall back to context (set during query translation)
        resource_type = self._infer_resource_type(expr.source)
        if resource_type is None:
            resource_type = getattr(self.context, 'resource_type', None)

        # If the pre-scan built a function CTE for this source/function pair,
        # use it before the fluent SQL inliner expands the full body.
        if self.context.promoted_functions and (
            not expr.arguments or isinstance(expr.source, Identifier)
        ):
            _promoted = self._try_promoted_function_lookup(method, expr.source)
            if _promoted is not None:
                return _promoted

        # Try FluentFunctionTranslator for functions with dedicated AST builders
        # (prevalenceInterval, status filters, etc.) and CQL-defined fluent
        # functions that are not promoted above.
        fluent_translator = self.context.fluent_translator

        # A CQL-DEFINED fluent function called on a BARE retrieve (`[Observation].elemAt(0)`,
        # `[Observation].pick()`) is the function form `elemAt([Observation], 0)` (CQL 1.5:
        # `X.f(a)` is `f(X)`), expanded on the CQL AST so the receiver stays a real list.
        # The fluent translator below is handed the receiver translated on its own — the
        # resource-type name — and emitted `Referenced column "Observation"`.
        # Only functions WITHOUT a dedicated handling take this route: registry AST builders
        # and status-filter functions keep theirs (routing Status.cql's filters here regressed
        # CMS137, PR #93). The overload is resolved as the fluent translator resolves it;
        # a by-NAME lookup takes the first overload registered under that name.
        if (
            isinstance(expr.source, Retrieve)
            and self.context.function_inliner is not None
            and fluent_translator is not None
            and method not in fluent_translator.registry.functions
            and f"{resource_type}_{method}" not in fluent_translator.registry.functions
        ):
            _overload = self._cql_fluent_overload_on_retrieve(method, resource_type, expr.arguments)
            if _overload is not None:
                _expanded_on_retrieve = self._expand_fluent_on_retrieve(expr, _overload)
                if _expanded_on_retrieve is not None:
                    with self.context.inlined_library(_overload.library_name):
                        return self.translate(_expanded_on_retrieve)

        # Check if this is a known fluent function with a dedicated AST builder
        if fluent_translator.is_fluent_function(method, resource_type, self.context):
            try:
                return fluent_translator.translate_fluent_call(
                    resource_expr=source,
                    function_name=method,
                    args=args,
                    context=self.context,
                    resource_type=resource_type,
                    # The receiver type cannot always name a declared receiver
                    # (CMS145: a union of two Condition profiles resolves to the
                    # base `Condition`); the argument ASTs let the resolver
                    # break that tie instead of taking the last-declared
                    # overload, whose shape may expect a different arity kind
                    # (single Encounter vs List<Encounter>).
                    argument_asts=expr.arguments,
                )
            except NotImplementedError:
                pass  # No AST builder — fall through to inliner

        # Expand-then-translate: try shared FunctionInliner (CQL AST -> CQL AST)
        inliner = self.context.function_inliner
        if inliner:
            expanded_cql = inliner.expand_function(
                method, expr.source, expr.arguments
            )
            if expanded_cql is not None:
                # FHIR4-116: the body is translated in ITS library's scope.
                with self.context.inlined_library(self._library_of_function(method)):
                    return self.translate(expanded_cql)

        # CQL 1.5 section 22.21: `AgeInYears()` and `AgeInYearsAt(asOf)` are
        # the age of the PATIENT IN CONTEXT, so their method spelling
        # `Patient.ageInYears()` / `Patient.ageInYearsAt(asOf)` is that
        # operator. This sits after the inliner ON PURPOSE: a library may
        # define its own function of the same name (USCoreElements declares
        # fluent `ageInYearsAt`), and the library's definition wins. A receiver
        # that is another Patient is aged by its own birth date. Before this,
        # the method spelling fell through to a raw UDF call named as written
        # (`ageInYearsAt(<patient>, asOf)`) - a VARCHAR no comparison or
        # arithmetic could use (WP-27, WP-29).
        _age_operator = _BUILTIN_AGE_METHOD_OPERATORS.get(method.lower())
        if _age_operator is not None:
            from ...errors import TranslationError as _TE

            _as_of_form = _age_operator.endswith("At")
            if len(args) != (1 if _as_of_form else 0):
                if _as_of_form:
                    _method_name = _age_operator[0].lower() + _age_operator[1:]
                    if expr.arguments:
                        _hint = (
                            f"{_age_operator}(birthDate, asOf) is not a CQL operator; "
                            f"to age any birth date use "
                            f"Calculate{_age_operator}(birthDate, asOf)."
                        )
                    else:
                        _hint = (
                            f"It has no zero-argument form; the patient's age today is "
                            f"Patient.{_method_name[:-2]}()."
                        )
                    raise _TE(
                        f"CQL '{_age_operator}' takes one argument, the as-of date: "
                        f"Patient.{_method_name}(asOf) is the age of the patient at "
                        f"that date. {_hint}"
                    )
                raise _TE(
                    f"CQL '{method}' takes no argument: {method}() is the age of "
                    f"the patient today. {method}(asOf) is not a CQL operator; "
                    f"the age at a given date is {method}At(asOf)."
                )
            if self._receiver_is_context_patient(expr.source):
                _birth_date = None
            else:
                _birth_date = self._make_fhirpath_call(source, "birthDate", False)
            if _as_of_form:
                return self._translate_age_at_function(method, args, birth_date=_birth_date)
            return self._translate_age_function(method, [], birth_date=_birth_date)

        # Default: the name is not a CQL method, a declared fluent function nor an
        # inlinable call. Pass it through only when the connection provides it
        # (AMUX-275 #3: `[Observation].elemAt(1)` with no such function was a raw
        # `elemat(...)` call and an opaque Catalog Error at execution).
        if not self._connection_knows_function(method):
            from ...errors import TranslationError as _TE

            raise _TE(
                f"Unknown CQL function or method '{method}'. CQL 1.5 (Developer's Guide 2.3, "
                "Function Resolution) requires the invocation to refer to a locally defined "
                "function or a CQL system function; the dotted form X.f(a) is f(X, a). Check "
                "the spelling and that every library that declares it is included."
            )
        return SQLFunctionCall(name=method, args=[source] + args)

    def _try_promoted_function_lookup(self, func_name: str, source_ast) -> Optional[SQLExpression]:
        """Check if a function call should use a promoted CTE lookup.

        For fluent calls like alias.methodName(...), this checks if
        (methodName, source_cql_definition) has a built CTE, then returns
        a correlated subquery lookup.

        Returns None if the function is not promoted (caller should inline).
        """
        # Quick check: any promoted functions at all?
        if not self.context.promoted_functions:
            return None

        bound_row = isinstance(source_ast, ParameterPlaceholder)
        if bound_row:
            # Inlining substitutes a passed resource with its SQL expression.
            # A direct row column still carries the same lookup key as its
            # query alias. Computed values and projected elements do not.
            source = source_ast.sql_expr
            if (
                not isinstance(source, SQLQualifiedIdentifier)
                or len(source.parts) != 2
                or source.parts[1] != "resource"
            ):
                return None
            alias_name = source.parts[0]
        elif isinstance(source_ast, Identifier):
            alias_name = source_ast.name
        else:
            return None

        # Let-bound and lambda variables are NOT table-backed rows — they
        # have no patient_id/resource columns, so a correlated CTE lookup
        # keyed on them is invalid SQL (CMS2: the ToDaily promotion CTE
        # lookup emitted `frequency.patient_id` for the let variable
        # `frequency` inside medicationRequestPeriod's body). Let variables
        # inherit the enclosing row scope's cte_name when registered, so the
        # key check below would otherwise pass.
        if alias_name in getattr(self.context, "let_variables", {}):
            return None
        if alias_name.startswith("_lt_"):
            return None

        # Look up the alias in the symbol table
        sym = self.context.lookup_symbol(alias_name)
        if sym is None:
            return None
        if bound_row and (
            sym.symbol_type != "alias"
            or sym.table_alias != alias_name
            or not sym.cte_name
            or sym.is_value_projection
            or sym.patient_row_alias
        ):
            return None

        # Get the CQL definition name from the symbol's cte_name or table_alias
        cql_def_name = sym.cte_name or sym.table_alias
        if not cql_def_name:
            return None

        # Canonicalize URL-form symbol labels to the valueset-name form the
        # promotion keys and emitted retrieve CTEs use (CMS2 fix).
        from ...translator.cte_manager import canonical_promotion_source
        cql_def_name = canonical_promotion_source(cql_def_name, self.context)

        # Check if (func_name, cql_def_name) has a built CTE
        key = (func_name, cql_def_name)
        if key not in self.context._promoted_cte_keys:
            return None
        if bound_row:
            # Promotion keys have no overload or library identity. Keep
            # normal resolution for ambiguous or included fluent calls.
            overloads = self.context._function_overloads.get(func_name, ())
            inliner = self.context.function_inliner
            if (
                self.context.audit_mode
                or getattr(self.context, "_current_inlining_library", None) is not None
                or len(overloads) != 1
                or not overloads[0].is_fluent
                or inliner is None
                or any(name.endswith(f".{func_name}") for name in inliner._functions)
            ):
                return None

        from ...translator.cte_manager import generate_function_cte_name
        fn_cte_name = generate_function_cte_name(func_name, cql_def_name)
        # The correlated lookup must reference the SQL table alias actually in
        # scope. Inside a promotion CTE build the CQL alias differs from the
        # SQL alias (sym.table_alias='_fns'); emitting the CQL alias produces
        # invalid SQL (CMS156 `Order.patient_id`).
        source_alias = getattr(sym, "table_alias", None) or alias_name
        return self._make_function_cte_lookup(
            fn_cte_name, source_alias, func_name=func_name, match_resource=bound_row
        )

    def _translate_alias_ref(self, ref: AliasRef, boolean_context: bool = False) -> SQLExpression:
        """Translate an alias reference to SQL."""
        return SQLIdentifier(name=ref.name)

    def _is_string_index_source(self, ast_expr, sql_expr: SQLExpression) -> bool:
        if isinstance(ast_expr, Literal) and getattr(ast_expr, "type", None) == "String":
            return True
        if isinstance(ast_expr, Identifier):
            meta = self.context.definition_meta.get(ast_expr.name)
            meta_type = getattr(meta, "cql_type", None) if meta else None
            if meta_type and str(meta_type).split(".")[-1] == "String":
                return True
            # Scalar (non-list) definitions are the other legal Indexer
            # target besides lists: the String indexer (CQL §17.6). Static
            # inference cannot yet resolve property chains such as
            # ``First([Patient]).name.family`` (cql_type 'Any'), so any
            # scalar definition that is not a tuple routes through the
            # public Indexer macro (null on out-of-range), never
            # LIST_EXTRACT — per the pinned CQL-12 string-indexer doctrine.
            if meta is not None and getattr(meta, "is_scalar", False):
                bare = str(meta_type or "Any").split(".")[-1]
                if bare == "String":
                    return True
                # Untyped scalar (cql_type Any) and scalar stored-list
                # defines (navigation lowering wraps the element as a list,
                # e.g. First([Patient]).name.family): only String indexing
                # is defined for scalars in CQL, so use the string Indexer —
                # never LIST_EXTRACT (pinned CQL-12 string-indexer doctrine:
                # scalar definitions route through the public Indexer macro,
                # null on out-of-range). Typed non-String scalars fall
                # through to the list path, which surfaces the invalid
                # indexer.
                return bare in ("Any", "List<Any>")
        if isinstance(ast_expr, BinaryExpression) and ast_expr.operator == "as":
            target = ast_expr.right
            if isinstance(target, NamedTypeSpecifier) and target.name.split(".")[-1] == "String":
                return True
        if isinstance(ast_expr, FunctionRef) and ast_expr.name.lower() in {
            "combine",
            "replacematches",
            "replace",
            "tostring",
            "substring",
            "lower",
            "upper",
            "concatenate",
        }:
            return True
        if isinstance(ast_expr, FunctionRef) and ast_expr.name.lower() == "last":
            args = getattr(ast_expr, "arguments", []) or []
            if args:
                source = args[0]
                if isinstance(source, FunctionRef) and source.name.lower() in {"split", "splitonmatches"}:
                    return True
                if isinstance(source, ListExpression) and all(
                    isinstance(elem, Literal) and (elem.type == "String" or elem.value is None)
                    for elem in source.elements
                ):
                    return True
        if isinstance(sql_expr, SQLLiteral) and isinstance(sql_expr.value, str):
            return True
        if isinstance(sql_expr, SQLCast) and sql_expr.target_type.upper() in {"VARCHAR", "TEXT", "STRING"}:
            return True
        if isinstance(sql_expr, SQLFunctionCall) and sql_expr.name in {
            "ToString",
            "system.substring",
            "system.upper",
            "system.lower",
            "Concatenate",
            "Combine",
            "ReplaceMatches",
            "Replace",
            "UPPER",
            "LOWER",
        }:
            return True
        return False

    def _translate_indexer_expression(self, expr: IndexerExpression, boolean_context: bool = False) -> SQLExpression:
        """Translate an indexer expression (array[i]) to SQL."""
        # WP-20: `("G" as List<String>)[0]` is `"G"[0]`.
        import dataclasses as _dc

        _list_cast = self._list_cast_source(expr.source)
        if _list_cast is not None:
            expr = _dc.replace(expr, source=_list_cast)
        # WP-23: `"Gen"[0]` is `Patient.gender[0]` — the indexer asks the reference for
        # its VALUE (SCALAR usage), which would be the one-row list the define stores.
        _scalar_navigation = self._as_scalar_navigation(expr.source)
        if _scalar_navigation is not None:
            expr = _dc.replace(expr, source=_scalar_navigation)
        # RESOURCE_ROWS definition aliases (``define L: [Observation]`` then
        # ``L[0].status``) must index the per-patient element LIST; generic
        # identifier translation scalarizes the reference (LIMIT-1 row or a
        # multi-row scalar-subquery binder error).
        index = self.translate(expr.index, boolean_context=False)
        # DuckDB uses 1-based indexing, CQL uses 0-based
        adjusted_index = SQLCast(
            expression=SQLBinaryOp(
                operator="+",
                left=index,
                right=SQLLiteral(value=1),
            ),
            target_type="BIGINT",
        )
        if isinstance(expr.source, Identifier):
            _rows_list = self._definition_resource_rows_list(expr.source.name)
            if _rows_list is not None:
                return SQLFunctionCall(
                    name="list_extract", args=[_rows_list, adjusted_index]
                )
        elif is_included_library_property(expr.source, self.context):
            _inc_rows_list = self._definition_resource_rows_list(
                f"{expr.source.source.name}.{expr.source.path}"
            )
            if _inc_rows_list is not None:
                return SQLFunctionCall(
                    name="list_extract", args=[_inc_rows_list, adjusted_index]
                )
        # FHIR4-81: every other source that is a LIST of rows — an element-rows define
        # alias (`define Ids: ([Condition] C return C.id) X; Ids[0]`), an inline
        # query with a return clause, a bare retrieve, a retrieve union — is
        # indexed as the per-patient element list, the same materialization
        # Tail/Take/Skip/Length use. The generic path below consumed such a
        # define through its scalar lookup and indexed one kept row.
        _full_list = self._list_operator_full_list_source(expr.source)
        if _full_list is not None:
            return SQLFunctionCall(name="LIST_EXTRACT", args=[_full_list, adjusted_index])

        # Stored-list defines (local or included) hold the element(s) as a
        # per-patient LIST in the CTE value column; translate with SCALAR usage
        # so included defines emit `(SELECT sub.value ...)` instead of the
        # 2-column `(SELECT * FROM "Helper.Names")` (CR-004). Scalar string
        # indexing (CQL §17.6) unwraps element 1 so Indexer receives VARCHAR.
        _stored_idx_ref = self._stored_list_define_ref(expr.source)
        if _stored_idx_ref is not None:
            source = self.translate(expr.source, usage=ExprUsage.SCALAR)
            _src_def_name, _src_meta = _stored_idx_ref
            _body_of = getattr(self, "_definition_ast_for_identifier", None)
            _src_body = (
                _body_of(expr.source)
                if isinstance(expr.source, Identifier) and callable(_body_of)
                else None
            )
            if isinstance(expr.source, Property) or _stored_list_define_is_a_list(_src_meta, _src_body):
                # FHIR4-81 / WP-59 Item 2b: the value column holds the whole list — index it.
                return SQLFunctionCall(name="LIST_EXTRACT", args=[source, adjusted_index])
            source = SQLFunctionCall(
                name="array_extract", args=[source, SQLLiteral(value=1)]
            )
        else:
            source = self.translate(expr.source, boolean_context=False)

        if self._is_string_index_source(expr.source, source):
            return SQLFunctionCall(name="Indexer", args=[source, index])

        _scalar_boolean_source = isinstance(source, SQLFunctionCall) and source.name == "fhirpath_bool"
        if not _scalar_boolean_source and isinstance(expr.source, Identifier):
            _sb_meta = self.context.get_definition_meta(expr.source.name)
            _sb_body = self._navigation_define_body(expr.source)
            if (
                _sb_meta is not None
                and _sb_meta.cql_type == "Boolean"
                and not _sb_meta.has_resource
                and not getattr(_sb_meta, "stores_list_value", False)
                and _sb_body is None
            ):
                _scalar_boolean_source = True
        if _scalar_boolean_source:
            # FHIR4-104: a single-valued FHIR boolean (`"Flag": Patient.active`;
            # `"Flag"[0]`) — or a define holding one Boolean value (`"S"[0]`) — is one
            # SCALAR value. CQL promotes a scalar to a
            # one-element list for the Indexer, so element 0 is the value and
            # every other index (including negatives) is null.
            return SQLFunctionCall(
                name="LIST_EXTRACT",
                args=[
                    SQLCase(
                        when_clauses=[
                            (
                                SQLBinaryOp(
                                    operator=">=",
                                    left=index,
                                    right=SQLLiteral(value=0),
                                ),
                                SQLArray(elements=[source]),
                            )
                        ],
                        else_clause=SQLArray(elements=[]),
                    ),
                    adjusted_index,
                ],
            )

        # When the source is a JSON string (from json_extract_string, json_extract,
        # fhirpath, or fhirpath_text), convert it to a DuckDB list before calling
        # LIST_EXTRACT.  These UDFs return JSON array text which DuckDB cannot
        # index directly — it must first be parsed into a native list type.
        _json_string_funcs = {'json_extract_string', 'json_extract'}
        if isinstance(source, SQLFunctionCall) and source.name in _json_string_funcs:
            source = SQLFunctionCall(
                name="from_json",
                args=[source, SQLLiteral(value='["VARCHAR"]')],
            )
        elif isinstance(source, SQLFunctionCall) and source.name in (
            'fhirpath_text', 'fhirpath_scalar',
        ):
            # fhirpath_text/fhirpath_scalar return a single value, not an
            # array — switch to fhirpath() which returns VARCHAR[] for
            # proper indexing. CQL 1.5 §Property: accessing a property of a
            # multi-valued element yields the LIST of values (implicit
            # traversal), so bracket indexing over chained navigation is
            # element indexing, never character indexing (CQL-12 EXPLORER
            # QA-002: 'name.given[0]' must be the first given element, not
            # the first character of the collapsed first value).
            source = SQLFunctionCall(name='fhirpath', args=source.args)
        # fhirpath/fhirpath_json already return arrays — no conversion needed

        # QA-D03-003: an expand/collapse JSON-array source is VARCHAR text and
        # `LIST_EXTRACT` over it answered the first CHARACTER ('['). ONE
        # coercion for the whole family (JSON list funcs doctrine, CQL-15).
        source = _coerce_json_list_source(source)

        return SQLFunctionCall(name="LIST_EXTRACT", args=[source, adjusted_index])

    def _translate_skip_expression(self, node: SkipExpression, boolean_context: bool = False) -> SQLExpression:
        """Skip first N elements using the CQL Skip macro for null/negative count semantics."""
        count_type = self._infer_static_cql_type_for_logical_operand(node.count)
        normalized_count_type = (count_type or "Any").split(".")[-1]
        if normalized_count_type not in {"Any", "Integer"}:
            raise TranslationError(f"CQL Skip count argument must be Integer; got {count_type}")
        source = self.translate(node.source, boolean_context=False)
        # CQL-19 SKEPTIC QA-002: dynamic multi-valued FHIR properties lower
        # to scalar fhirpath_text (first-node truncation); Skip must see the
        # full element list (CQL 1.5 §10.23).
        source = _promote_fhirpath_text_list(source)
        # QA-D03-003: a JSON-array source (expand/collapse) is TEXT, so Skip
        # counted characters. Parse it like every other list consumer does.
        source = _coerce_json_list_source(source)
        # CQL-19 EXPLORER QA-002: retrieve-shaped sources (bare retrieves,
        # resource-define aliases, retrieve unions, query returns) lower
        # rows-shaped and must be materialized into the element list.
        _full_list = self._list_operator_full_list_source(node.source)
        if _full_list is not None:
            source = _full_list
        count = self.translate(node.count, boolean_context=False)
        return SQLFunctionCall(name="Skip", args=[source, count])

    def _translate_take_expression(self, node: TakeExpression, boolean_context: bool = False) -> SQLExpression:
        """Take first N elements using the CQL Take macro for null/non-positive counts."""
        count_type = self._infer_static_cql_type_for_logical_operand(node.count)
        normalized_count_type = (count_type or "Any").split(".")[-1]
        if normalized_count_type not in {"Any", "Integer"}:
            raise TranslationError(f"CQL Take count argument must be Integer; got {count_type}")
        source = self.translate(node.source, boolean_context=False)
        # CQL-19 SKEPTIC QA-002: promote scalar fhirpath_text sources to the
        # full list projection — Take over VARCHAR character-slices the first
        # node ('P') instead of taking the first ELEMENT (CQL 1.5 §10.24).
        source = _promote_fhirpath_text_list(source)
        # QA-D03-003: `Take(expand …, 1)` sliced the JSON text and answered
        # '[' — a JSON-array source must be parsed to a list first.
        source = _coerce_json_list_source(source)
        # CQL-19 EXPLORER QA-002: retrieve-shaped sources lower rows-shaped
        # and must be materialized into the element list.
        _full_list = self._list_operator_full_list_source(node.source)
        if _full_list is not None:
            source = _full_list
        count = self.translate(node.count, boolean_context=False)
        return SQLFunctionCall(name="Take", args=[source, count])

    def _translate_first_expression(self, node: FirstExpression, boolean_context: bool = False) -> SQLExpression:
        """Get first element using ROW_NUMBER() window function.

        Uses ROW_NUMBER() OVER (PARTITION BY patient_id ORDER BY ... ASC NULLS LAST, resource_id ASC)
        with deterministic tie-breaking to ensure consistent results.

        For simple list sources (not queries), falls back to list_extract.
        """
        # If source is a Query with sort, use window function for deterministic ordering
        if isinstance(node.source, Query):
            return self._translate_first_last_with_window(node.source, direction="ASC")

        # For non-Query sources, use list_extract (pre-sorted list)
        source = self.translate(node.source, boolean_context=False)
        # FHIR4-70: a multi-row element-rows define (`define Ids: ([Condition]
        # C return C.id) X`) holds ONE ROW PER ELEMENT, so the scalar lookup
        # above produced `(SELECT sub.value ... LIMIT 1)` — a VARCHAR that
        # LIST_EXTRACT CHARACTER-SLICES ('c1' -> 'c'), a SILENT WRONG ANSWER.
        # A list-valued define must never reach the string Indexer (CQL-12
        # EXPLORER `_is_string_index_source` boundary); materialize the whole
        # per-patient element list instead (FHIR4-65 doctrine: the CONSUMER
        # materializes the list, the define keeps its row CTE).
        _full_list = self._multi_row_define_materialized_list(node.source)
        if _full_list is not None:
            source = _full_list
        # EXP1-009: the method form (X.first()) must enforce the same
        # List<T> signature as the function form — a statically String
        # source silently character-indexed ('abc'.first() -> 'a').
        self._reject_scalar_string_list_function_arg([source], "First")
        return SQLFunctionCall(name="LIST_EXTRACT", args=[source, SQLLiteral(value=1)])

    def _translate_last_expression(self, node: LastExpression, boolean_context: bool = False) -> SQLExpression:
        """Get last element using ROW_NUMBER() window function.

        Uses ROW_NUMBER() OVER (PARTITION BY patient_id ORDER BY ... DESC NULLS LAST, resource_id ASC)
        with deterministic tie-breaking to ensure consistent results.

        For simple list sources (not queries), falls back to list_extract.
        """
        # If source is a Query with sort, use window function for deterministic ordering
        if isinstance(node.source, Query):
            return self._translate_first_last_with_window(node.source, direction="DESC")

        # For non-Query sources, use list_extract (pre-sorted list)
        source = self.translate(node.source, boolean_context=False)
        # FHIR4-70: same element-rows-define fix as First (above) — the
        # `LIMIT 1` scalar was CHARACTER-SLICED ('c1' -> '1').
        _full_list = self._multi_row_define_materialized_list(node.source)
        if _full_list is not None:
            source = _full_list
        # EXP1-009: same List<T> signature enforcement as First (above).
        self._reject_scalar_string_list_function_arg([source], "Last")
        return SQLFunctionCall(name="LIST_EXTRACT", args=[source, SQLLiteral(value=-1)])

    def _translate_distinct_expression(self, node: DistinctExpression) -> SQLExpression:
        """Translate CQL prefix 'distinct expr' to DuckDB list_distinct.

        For definition references, builds a correlated subquery that collects
        values into a list and applies list_distinct.
        """
        from ...parser.ast_nodes import Identifier as CQLIdentifier

        # WP-23: `distinct "Gen"` is `distinct Patient.gender` — `distinct` asks the
        # reference for its VALUE (SCALAR usage), which would be the stored list.
        _scalar_navigation = self._as_scalar_navigation(node.source)
        if _scalar_navigation is not None:
            node = DistinctExpression(source=_scalar_navigation)

        # WP-59 Item 1: expand library-defined query/retrieve-bodied functions
        # (`distinct Helper.SimpleObs()`, `distinct SimpleObs()`) before lowering.
        _exp_dist, _exp_dist_lib = self._expand_user_function_ast(node.source)
        if _exp_dist is not None:
            with self.context.inlined_library(_exp_dist_lib):
                return self._translate_distinct_expression(
                    DistinctExpression(source=_exp_dist)
                )

        # AMUX-275 review H2: a navigation over a query-valued call is that query returning
        # the property; `distinct [Observation].pick().id` read the whole corpus otherwise.
        _exp_nav = self._query_valued_navigable_call(node.source)
        if _exp_nav is not None:
            return self._translate_distinct_expression(DistinctExpression(source=_exp_nav))

        # WP-32 / WP-59 Item 2b: the CTE path below reads `FROM "<name>"`, which
        # exists for a local or included DEFINE (never for a list PARAMETER).
        _distinct_def_name: Optional[str] = None
        if (
            isinstance(node.source, CQLIdentifier)
            and node.source.name in self.context.definition_meta
        ):
            _distinct_def_name = node.source.name
        elif is_included_library_property(node.source, self.context):
            _prefixed = f"{node.source.source.name}.{node.source.path}"
            if _prefixed in self.context.definition_meta:
                _distinct_def_name = _prefixed
        if _distinct_def_name is not None:
            name = _distinct_def_name
            meta = self.context.definition_meta.get(name)
            if (
                meta
                and meta.shape == RowShape.PATIENT_SCALAR
                and str(meta.cql_type).startswith("List<")
            ):
                source = self.translate(node.source, usage=ExprUsage.SCALAR)
                return SQLFunctionCall(name='"Distinct"', args=[source])
            # Use 'resource' for resource CTEs, 'value' for value CTEs
            col = "value"
            if meta:
                col = "resource" if meta.has_resource else (meta.value_column or "value")
            # FHIR4-115: `distinct` is CQL equality (§10.2 -> §12.1), so the mechanism is chosen
            # by ELEMENT TYPE (FHIR4-118) exactly as in the literal and aggregate spellings —
            # a value hash where raw comparison already agrees with CQL equality, the CQL-aware
            # `"Distinct"` macro where it does not (and for unknown types, correctness wins).
            # Before this, the alias spelling was the last `list_distinct` bypass:
            # `Length(distinct "<rows define>")` over `{100 'cm', 1 'm'}` answered 2.
            _distinct_elems = None
            _cql_type = str(getattr(meta, "cql_type", "") or "")
            if _cql_type.startswith("List<") and _cql_type.endswith(">"):
                _distinct_elems = {_cql_type[len("List<"):-1]}
            _outer_pid = self._correlation_patient_alias()
            # Build: list_distinct((SELECT COALESCE(LIST(cte.col), []) FROM cte WHERE cte.patient_id = outer.patient_id))
            # Wrap the SELECT in SQLSubquery inside SQLFunctionCall so the CTE builder
            # does not unwrap it (it only unwraps top-level SQLSubquery → SQLSelect).
            inner_select = SQLSelect(
                columns=[SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(
                            name="LIST",
                            args=[SQLQualifiedIdentifier(parts=["_dq", col])]
                        ),
                        SQLArray(elements=[]),
                    ]
                )],
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name=name, quoted=True),
                    alias="_dq",
                ),
                where=SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["_dq", "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                ),
            )
            return SQLFunctionCall(
                name=self._distinct_fn_for(_distinct_elems),
                args=[SQLSubquery(query=inner_select)]
            )

        # CQL spec "Distinct": a null list argument yields null (pinned by
        # the upstream DistinctNull fixture, cql-tests f724ee4). Static
        # typed-null lists must lower to SQL NULL before any LIST() wrap.
        _probe = self.translate(node.source, usage=ExprUsage.SCALAR)
        if isinstance(_probe, SQLNull) or (
            isinstance(_probe, SQLLiteral) and _probe.value is None
        ) or self._is_static_null_case(_probe):
            return SQLNull()

        # WP-32: a list PARAMETER is a value, not a row source. Its declaration
        # says `List<T>`, so its scalar translation IS the list — including a
        # SUPPLIED value, which arrives as raw SQL text the list-shape
        # recogniser cannot classify, and which the LIST() wrap at the end of
        # this function would turn into an aggregate that cannot sit next to
        # the patient column (BinderException "patient_id must appear in the
        # GROUP BY clause") for every supplied value, empty or not.
        if (
            isinstance(node.source, CQLIdentifier)
            and node.source.name in self.context.parameters
        ):
            _parameter = self.context.parameters[node.source.name]
            _declared = str(getattr(_parameter, "cql_type", "") or "")
            if not _declared.startswith("List<"):
                raise TranslationError(
                    f"CQL 'distinct' takes a list: parameter "
                    f"\"{node.source.name}\" is declared {_declared or 'without a type'}."
                )
            return SQLFunctionCall(name='"Distinct"', args=[_probe])

        # Generic fallback: translate source as list, apply order-preserving Distinct macro
        source = self.translate(node.source, usage=ExprUsage.LIST)
        # CQL-18 SKEPTIC relaunch QA-003: dynamic multi-valued FHIR properties
        # lower to scalar fhirpath_text; promote to the full list projection
        # so Distinct sees every element (and LIST() aggregation is not needed).
        source = _promote_fhirpath_text_list(source)
        # QA-D03-004: a JSON-array source is VARCHAR text; `Distinct` over it
        # raised UNNEST()/array_length binder errors. Parse it once, here.
        source = _coerce_json_list_source(source)
        if _is_list_returning_sql(source):
            return SQLFunctionCall(name='"Distinct"', args=[source])
        # WP-31: a retrieve-shaped source is materialised PER PATIENT by the
        # shared list materializer the other list operators use (the WP-30
        # rule: a rows-to-list wrap must never copy a query's rows without the
        # patient predicate). The private wrap below copies the inner select
        # verbatim, so `distinct (<an inline query over a retrieve>)` had no
        # correlation at all: every patient was answered from every patient's
        # rows — `define "R": distinct ([Observation] O return O.id)` gave p2
        # p1's ids, on both engines, with no error. The RAW materializer is
        # enough: its wrapper only adds a query's own de-duplication, and
        # `distinct` de-duplicates here anyway.
        materialized = self._list_operator_full_list_source_raw(node.source)
        if materialized is not None and _is_list_returning_sql(materialized):
            return SQLFunctionCall(name='"Distinct"', args=[materialized])
        # Iteration 8 QA-012: a row-shaped source (query return over a
        # retrieve: `distinct ([Observation] O return O.status)`) must be
        # coerced to the scalar per-patient list subquery BEFORE wrapping —
        # the bare `LIST((SELECT ...))` put an aggregate next to the outer
        # `_pt.patient_id` projection (DuckDB GROUP BY BinderException).
        if isinstance(source, (SQLSelect, SQLSubquery)):
            from ._utils import _coerce_query_rows_to_list
            coerced = _coerce_query_rows_to_list(source)
            if coerced is not source and _is_list_returning_sql(coerced):
                return SQLFunctionCall(name='"Distinct"', args=[coerced])
        return SQLFunctionCall(name='"Distinct"',
                               args=[SQLFunctionCall(name="LIST", args=[source])])

    def _translate_first_last_with_window(self, query: Query, direction: str = "ASC") -> SQLExpression:
        """Translate First/Last on a Query using ROW_NUMBER() window function.

        Uses ROW_NUMBER() OVER (PARTITION BY patient_id ORDER BY ... direction NULLS LAST, resource_id ASC)
        with deterministic tie-breaking to ensure consistent results.

        Args:
            query: The CQL Query AST node with optional sort clause.
            direction: "ASC" for First, "DESC" for Last.

        Returns:
            SQLExpression representing the ranked subquery.

        Generated SQL pattern:
            SELECT patient_id, resource
            FROM (
                SELECT
                    patient_id,
                    resource,
                    ROW_NUMBER() OVER (PARTITION BY patient_id ORDER BY sort_col ASC NULLS LAST, resource_id ASC) AS rn
                FROM source
            ) ranked
            WHERE rn = 1
        """
        from ...translator.types import SQLWindowFunction, SQLAlias, SQLSubquery

        # WP-44: `First(from Q sort by …)` arrives as the parser's TRANSPARENT wrapper (FHIR4-115,
        # `_is_transparent_query_wrapper`): every clause — the `sort` included — is Q's and the wrapper
        # has none, so the ORDER BY below fell back to the resource id and the sort was dropped
        # without a word (`First(from [Observation] O sort by O.valueInteger desc …)` answered the
        # first row by id). The wrapper's value IS Q's value.
        _wrapped = self._transparent_wrapper_inner_query(query)
        if isinstance(_wrapped, Query):
            query = _wrapped

        # Translate the source query to get the base SELECT
        # We need to wrap it with ROW_NUMBER window function
        source_sql = self.translate(query, boolean_context=False)

        # WP-42: a query whose source is a list VALUE (a set operation of lists) is iterated by its
        # where-apply site as `SELECT <alias> FROM (SELECT unnest(<list>) AS <alias>) AS _list WHERE …`
        # (`_element_iteration_select`). That select is the list again — filtered — not a patient-keyed
        # row source: take the element from the LIST. The window below partitions by `patient_id` and
        # orders by a `resource` column, neither of which exists there (`Referenced table "_list" not
        # found`); before the where-site iterated the source, the `where` was simply lost.
        if _element_iteration_select(source_sql) is not None:
            # A sorted source: the query's own `sort by` is this select's ORDER BY, so the
            # first (or last) element by the CQL sort is its first row — keep the order for
            # First, reverse every key for Last, and take one row. This deliberately does
            # NOT go through `list()`: DuckDB's `list()` aggregate does not in general keep
            # its input's ORDER BY once the input is large and is aggregated in parallel
            # (measured by code review: 150k elements -> a wrong, run-dependent answer).
            # Nor may it re-sort the built list: a `list_sort` fallback that used to sit
            # here sorted the SERIALIZED element text and answered '-1' where -3 was right
            # for `First(from {1, 2, 3} N return Tuple { s: N * -1 } sort by s).s`.
            _ordered_select = (
                source_sql.query if isinstance(source_sql, SQLSubquery) else source_sql
            )
            if query.sort and isinstance(_ordered_select, SQLSelect) and _ordered_select.order_by:
                ordered = copy.copy(_ordered_select)
                if direction != "ASC":
                    # every key mirrored: the last row by the CQL sort is the first row by
                    # the reversed sort. Reversing the DIRECTION is not enough — the mirror
                    # of `ASC NULLS LAST` is `DESC NULLS FIRST`, and DuckDB's
                    # `default_null_order` is NULLS LAST for BOTH directions, so
                    # `ORDER BY N DESC` alone reads [3, 1, null] where the CQL tail of
                    # `sort by N asc` is the null (`Last(from {1, null, 3} N sort by N asc)`
                    # answered 3). Re-derive the null ordering from the reversed direction,
                    # exactly as the ROW_NUMBER path below does.
                    ordered.order_by = [
                        (key, _mirror_sort_direction(d))
                        for key, d in _ordered_select.order_by
                    ]
                ordered.limit = 1
                return SQLSubquery(query=ordered)
            # An unsorted source: the list's own (unspecified) order.
            list_expr = _coerce_query_rows_to_list(source_sql)
            return SQLFunctionCall(
                name="list_extract",
                args=[list_expr, SQLLiteral(value=1 if direction == "ASC" else -1)],
            )

        # Check for list-returning expressions BEFORE building `window_order` (CR-001):
        # Backbone array queries and sorted list-source queries already produce
        # `(SELECT COALESCE(list(x ORDER BY ...), []) FROM UNNEST(...) ...)` directly
        # in `_query.py` (WP-59 Item 3 / PR63-REV-003 / PR63-REV-009). Returning here
        # avoids both the serialized-text `list_sort` fallback AND translating/mutating
        # `query.sort.by` outside the element scope (which corrupted `$this`/`C.code.text`
        # across DQM's two-pass translation).
        if _is_list_returning_sql(source_sql):
            list_expr = source_sql
            # JSON-array-string sources (expand/collapse UDF families,
            # Iteration 7 QA-011) are VARCHAR text — parse to a DuckDB
            # list before list_extract.
            if (
                isinstance(list_expr, SQLFunctionCall)
                and list_expr.name in (
                    "expand", "expand1", "expand_points", "expand_points1",
                    "collapse_intervals", "collapse_intervals_per",
                )
            ):
                list_expr = SQLFunctionCall(
                    name="from_json",
                    args=[list_expr, SQLLiteral(value='["VARCHAR"]')],
                )
            idx = 1 if direction == "ASC" else -1
            return SQLFunctionCall(
                name="list_extract",
                args=[list_expr, SQLLiteral(value=idx)],
            )

        # Extract computed columns from the translated source.
        # If the inner query has a return clause, these will be the computed
        # columns (e.g., date expressions) rather than just resource/*.
        inner_computed_cols = None
        if isinstance(source_sql, SQLSelect):
            inner_computed_cols = source_sql.columns
        elif isinstance(source_sql, SQLSubquery) and isinstance(source_sql.query, SQLSelect):
            inner_computed_cols = source_sql.query.columns

        # FHIR4-125: a row-shaped source that already carries the patient key projects
        # `(patient_id, <value>)` — the shape a multi-source query's `return` materializes.
        # `columns[0]` is then the KEY, not the row's value, so the projection and the
        # tie-breaker below must both read the element column instead.
        source_value_col = _row_element_column(inner_computed_cols or [])
        source_value_expr = (
            (source_value_col.expr if isinstance(source_value_col, SQLAlias) else source_value_col)
            if source_value_col is not None
            else None
        )
        source_value_alias = (
            source_value_col.alias if isinstance(source_value_col, SQLAlias) else None
        )

        # Determine the value column name from the source definition
        # If source is RESOURCE_ROWS (has_resource=True), use 'resource'
        # Otherwise use the definition's value_column (typically 'value')
        value_col_name = "resource"
        source_def_name = None
        from ...parser.ast_nodes import QuerySource, Identifier as CQLIdentifier
        src = query.source
        if isinstance(src, list) and len(src) == 1:
            src = src[0]
        if isinstance(src, QuerySource) and src.expression:
            src_expr = src.expression
            if isinstance(src_expr, CQLIdentifier):
                source_def_name = src_expr.name
        if source_def_name:
            source_meta = self.context.definition_meta.get(source_def_name)
            if source_meta and not source_meta.has_resource:
                value_col_name = source_meta.value_column or "value"
            elif source_meta is None:
                # Forward reference — meta not yet available.
                # Check the CQL definition's AST for a return clause.
                # If it has one, the CTE will project scalar 'value', not 'resource'.
                from ...parser.ast_nodes import (
                    Definition as CQLDefinition, Query as CQLQuery, FunctionRef,
                    BinaryExpression as CQLBinaryExpression,
                )
                if hasattr(self.context, '_definition_cql_asts'):
                    cql_ast = self.context._definition_cql_asts.get(source_def_name)
                    if isinstance(cql_ast, CQLQuery) and cql_ast.return_clause is not None:
                        value_col_name = "value"
                    elif isinstance(cql_ast, FunctionRef) and getattr(cql_ast, 'name', '') in ('First', 'Last'):
                        args = getattr(cql_ast, 'arguments', []) or []
                        if args and isinstance(args[0], CQLQuery) and args[0].return_clause is not None:
                            value_col_name = "value"
                    elif isinstance(cql_ast, CQLBinaryExpression) and cql_ast.operator in ('intersect', 'union', 'except'):
                        # intersect/union/except of queries with return clauses yields
                        # scalar 'value' column rows, not FHIR resource rows.
                        def _cql_operand_is_scalar(op: Any) -> bool:
                            if isinstance(op, CQLQuery) and op.return_clause is not None:
                                return True
                            if isinstance(op, CQLIdentifier):
                                op_meta = self.context.definition_meta.get(op.name)
                                if op_meta is not None:
                                    return not op_meta.has_resource
                                op_cql = self.context._definition_cql_asts.get(op.name)
                                if isinstance(op_cql, CQLQuery) and op_cql.return_clause is not None:
                                    return True
                            if isinstance(op, CQLBinaryExpression) and op.operator in ('intersect', 'union', 'except'):
                                return _cql_operand_is_scalar(op.left) and _cql_operand_is_scalar(op.right)
                            return False

                        if _cql_operand_is_scalar(cql_ast.left) and _cql_operand_is_scalar(cql_ast.right):
                            value_col_name = "value"

        # Detect whether the "resource" column actually contains FHIR JSON
        # resources or promoted scalar values (e.g., DateTime from a union of
        # scalar-returning defines where value was renamed to resource).
        source_is_json_resource = (value_col_name == "resource")
        if value_col_name == "resource" and source_def_name is None:
            # Source might be a union of scalar-returning defines.
            from ...parser.ast_nodes import BinaryExpression as CQLBinaryExpression
            src_node = query.source
            if isinstance(src_node, list) and len(src_node) == 1:
                src_node = src_node[0]
            if isinstance(src_node, QuerySource) and src_node.expression:
                src_bin = src_node.expression
                if isinstance(src_bin, CQLBinaryExpression) and src_bin.operator in ("union", "|"):
                    operand_exprs = [src_bin.left, src_bin.right]
                    all_scalar = True
                    for op_expr in operand_exprs:
                        if isinstance(op_expr, CQLIdentifier):
                            op_meta = self.context.definition_meta.get(op_expr.name)
                            if op_meta is None or op_meta.has_resource:
                                all_scalar = False
                                break
                        else:
                            all_scalar = False
                            break
                    if all_scalar:
                        source_is_json_resource = False

        # FHIR4-125: when the source PROJECTS its own element column, that column is the
        # row's value — there is no `resource` column to fall back to, so neither the
        # projection nor the resource-id tie-breaker below may assume one.
        if source_value_alias is not None:
            value_col_name = source_value_alias
            source_is_json_resource = False

        # Build ORDER BY for window function from query's sort clause
        window_order = []

        # Extract source alias for qualifying bare identifiers in sort expressions
        sort_source_alias = None
        if query.sort:
            from ...parser.ast_nodes import QuerySource
            source_node = query.source
            if isinstance(source_node, list) and len(source_node) == 1:
                source_node = source_node[0]
            if isinstance(source_node, QuerySource):
                sort_source_alias = source_node.alias
            else:
                sort_source_alias = getattr(source_node, 'alias', None)

        # Per design doc §9.4: NULLS LAST for ASC, NULLS FIRST for DESC
        if query.sort:
            for item in query.sort.by:
                if item.expression is None:
                    # CQL `sort asc` without expression means sort by the implicit result.
                    # Check outer query's return clause, or inner source's computed columns
                    sort_cols = None
                    if query.return_clause is not None and isinstance(source_sql, SQLSelect):
                        sort_cols = source_sql.columns
                    elif inner_computed_cols is not None:
                        sort_cols = inner_computed_cols
                    if sort_cols and len(sort_cols) > 0:
                        first_col = sort_cols[0]
                        is_passthrough = (
                            isinstance(first_col, SQLIdentifier)
                            and first_col.name in ("*", "resource")
                            and len(sort_cols) == 1
                        )
                        if not is_passthrough:
                            expr_sql = first_col
                        else:
                            continue
                    else:
                        # No return clause — sort by the value column
                        expr_sql = SQLIdentifier(name=value_col_name)
                else:
                    # In CQL sort clauses, bare identifiers are properties of the source.
                    # Qualify them with the source alias so they resolve correctly.
                    sort_expr = item.expression
                    # When the query has a return clause with a TupleExpression,
                    # sort identifiers may refer to tuple field names (e.g. "AuthorDate")
                    # rather than FHIR properties. Resolve them to the underlying expression.
                    sort_expr = self._resolve_sort_through_tuple_return(sort_expr, query)
                    if sort_source_alias:
                        _win_lets = {
                            lc.alias
                            for lc in (getattr(query, "let_clauses", None) or [])
                            if getattr(lc, "alias", None)
                        }
                        sort_expr = self._qualify_sort_identifiers(
                            copy.deepcopy(sort_expr), sort_source_alias, local_lets=_win_lets
                        )
                    expr_sql = self.translate(sort_expr, boolean_context=False)
                # Use the specified direction (or default to parameter direction)
                # For LIMIT 1 approach: Last() needs reversed sort to get last element
                if item.direction:
                    item_dir = item.direction.upper()
                    # When direction is "DESC" (Last), reverse the explicit CQL sort
                    # because LIMIT 1 takes from the top: Last(sort asc) → ORDER BY DESC LIMIT 1
                    if direction == "DESC":
                        item_dir = "DESC" if item_dir == "ASC" else "ASC"
                else:
                    item_dir = direction
                # Add explicit NULLS ordering per design doc §9.4:
                # NULLS LAST for ASC, NULLS FIRST for DESC
                nulls_order = "NULLS FIRST" if item_dir == "DESC" else "NULLS LAST"
                window_order.append((expr_sql, f"{item_dir} {nulls_order}"))
                # Temporal-component sort keys (`date from authoredOn`,
                # `year from X`, ...) truncate the operand's precision, so
                # same-period rows tie. The reference engine's stable sort
                # preserves retrieve order, which for authored fixtures is
                # the underlying timestamp order — tie-break on the FULL
                # operand (same effective direction) before the
                # deterministic id tiebreaker (CMS50 First Referral: two
                # ServiceRequests one minute apart tied at day precision
                # and the id ASC tiebreak picked the later one).
                from ...parser.ast_nodes import FunctionRef as _SortFnRef
                _si = sort_expr if item.expression is not None else None
                if (
                    isinstance(_si, _SortFnRef)
                    and getattr(_si, "name", "").lower() in (
                        "date", "time", "year", "month", "day", "hour",
                        "minute", "second", "millisecond", "timezoneoffset",
                    )
                    and len(getattr(_si, "arguments", []) or []) == 1
                ):
                    try:
                        _full_sql = self.translate(
                            _si.arguments[0], boolean_context=False
                        )
                        window_order.append((_full_sql, f"{item_dir} {nulls_order}"))
                    except TranslationError:
                        # A rejected static expression must not be silently
                        # dropped from the sort key.
                        raise
                    except Exception:  # noqa: BLE001
                        pass  # keep the primary key only on translation failure

        # Get the FROM clause from the source query
        from_clause = None
        where_sql = None
        # FHIR4-125: a multi-source query's rows come from a CROSS JOIN of its sources, so
        # the JOIN list is part of the row set. Rebuilding the select with only
        # `from_clause`/`where` left every secondary source unreferenced while its own
        # correlation predicate stayed in the WHERE: `First(from "G" Y, "Ids" Z return Y)`
        # raised `Referenced table "Z" not found`.
        source_joins = None

        if isinstance(source_sql, SQLSelect):
            from_clause = source_sql.from_clause
            where_sql = source_sql.where
            source_joins = source_sql.joins
        elif isinstance(source_sql, SQLSubquery) and isinstance(source_sql.query, SQLSelect):
            from_clause = source_sql.query.from_clause
            where_sql = source_sql.query.where
            source_joins = source_sql.query.joins
        else:
            # collapse_intervals / expand UDF forms return a JSON array
            # string (VARCHAR), not a DuckDB list.  Convert to list so
            # First/Last can extract (Iteration 7 QA-011: expand family
            # joined the collapse pair — without it, First(X) character-
            # slices the JSON text).
            if (
                isinstance(source_sql, SQLFunctionCall)
                and source_sql.name in (
                    "collapse_intervals", "collapse_intervals_per",
                    "expand", "expand1", "expand_points", "expand_points1",
                )
            ):
                list_expr = SQLFunctionCall(
                    name="from_json",
                    args=[source_sql, SQLLiteral(value='["VARCHAR"]')],
                )
                idx = 1 if direction == "ASC" else -1
                return SQLFunctionCall(
                    name="list_extract",
                    args=[list_expr, SQLLiteral(value=idx)],
                )
            # Scalar values cannot be used as FROM clause sources.
            # First/Last on a scalar is identity — return the scalar directly.
            return source_sql

        # Add patient correlation: the subquery must be correlated to the outer
        # _patients CTE (alias "_pt") so each patient gets their own First/Last value.
        # Determine source alias from the FROM clause for qualification.
        src_alias = None
        if isinstance(from_clause, SQLAlias):
            src_alias = from_clause.alias

        # Add tie-breaker for deterministic ordering
        # Per design doc §9.4 and §7.1 - this guarantees deterministic ordering when multiple
        # rows share the same sort key value.
        # Must be added AFTER src_alias is known so we can qualify the resource column.
        if source_is_json_resource:
            # For actual FHIR RESOURCE_ROWS, use json_extract_string(alias.resource, '$.id')
            res_ref: SQLExpression = (
                SQLQualifiedIdentifier(parts=[src_alias, "resource"])
                if src_alias
                else SQLIdentifier(name="resource")
            )
            tie_breaker = SQLFunctionCall(
                name="json_extract_string",
                args=[res_ref, SQLLiteral(value="$.id")],
            )
            window_order.append((tie_breaker, "ASC NULLS LAST"))
        else:
            # For scalar values (including promoted scalars in "resource" column),
            # use the value column directly as tie-breaker. FHIR4-125: a source that
            # projects its own element column has no column by that name at this FROM
            # level — the element EXPRESSION is what binds here.
            tie_breaker = (
                source_value_expr
                if source_value_expr is not None
                else SQLIdentifier(name=value_col_name)
            )
            window_order.append((tie_breaker, "ASC NULLS LAST"))

        patient_corr = SQLBinaryOp(
            left=SQLQualifiedIdentifier(parts=[src_alias, "patient_id"]) if src_alias else SQLIdentifier(name="patient_id"),
            operator="=",
            right=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
        )
        if where_sql is not None:
            where_sql = SQLBinaryOp(left=where_sql, operator="AND", right=patient_corr)
        else:
            where_sql = patient_corr

        # Use ORDER BY ... LIMIT 1 instead of ROW_NUMBER window function
        # This avoids DuckDB's "correlated columns in window functions" error
        # when the ranked query is used as a scalar subquery
        order_by_clauses = []
        for expr_sql, dir_str in window_order:
            order_by_clauses.append((expr_sql, dir_str))

        # If the source query has computed columns (from a return clause on the
        # inner or outer query), use those columns in the result.
        result_columns = [SQLIdentifier(name=value_col_name)]
        # Check both the outer query's return clause and the inner source's columns
        # (the inner query may have a return clause that was already applied)
        cols_to_check = None
        if query.return_clause is not None and isinstance(source_sql, SQLSelect):
            cols_to_check = source_sql.columns
        elif inner_computed_cols is not None:
            cols_to_check = inner_computed_cols
        if cols_to_check and source_value_col is not None:
            # FHIR4-125: the source carries `(patient_id, <element>)`. Project ONLY the
            # element — the key is a per-row column, not part of the value, and DuckDB
            # resolves a bare reference to a multi-column projection's FIRST column.
            result_columns = [source_value_col]
        elif cols_to_check:
            first_col = cols_to_check[0]
            is_passthrough = (
                isinstance(first_col, SQLIdentifier)
                and first_col.name in ("*", "resource")
                and len(cols_to_check) == 1
            )
            if not is_passthrough:
                result_columns = list(cols_to_check)

        result_select = SQLSelect(
            columns=result_columns,
            from_clause=from_clause,
            where=where_sql,
            joins=source_joins or None,
            order_by=order_by_clauses,
            limit=1,
        )

        result = SQLSubquery(query=result_select)

        # In audit mode, attach a twin subquery that returns the "winner" resource ID
        # from the same row (same WHERE/ORDER BY/LIMIT 1). This metadata flows through
        # CAST/fhirpath wrappers and is picked up by _maybe_wrap_audit_comparison().
        if getattr(self.context, "audit_mode", False) and source_is_json_resource:
            res_col = (
                SQLQualifiedIdentifier(parts=[src_alias, "resource"])
                if src_alias
                else SQLIdentifier(name="resource")
            )
            from ._operators import _build_resource_id_expr
            id_expr = _build_resource_id_expr(res_col)
            target_select = SQLSelect(
                columns=[id_expr],
                from_clause=from_clause,
                where=where_sql,
                order_by=order_by_clauses,
                limit=1,
            )
            result._audit_target = SQLSubquery(query=target_select)  # type: ignore[attr-defined]

        return result

    def _resolve_sort_through_tuple_return(self, sort_expr: Any, query: Any) -> Any:
        """Resolve sort identifiers through a tuple return clause.

        When a query has `return { Field: expr, ... } sort by Field`, the sort
        identifier 'Field' refers to the tuple field, not a FHIR property.
        This replaces it with the underlying expression from the tuple.
        """
        from ...parser.ast_nodes import (
            Identifier as CQLIdentifier,
            TupleExpression,
        )

        if not isinstance(sort_expr, CQLIdentifier):
            return sort_expr
        rc = getattr(query, "return_clause", None)
        if rc is None:
            return sort_expr
        ret_expr = getattr(rc, "expression", rc)
        if not isinstance(ret_expr, TupleExpression):
            return sort_expr
        for elem in ret_expr.elements:
            if elem.name == sort_expr.name:
                # elem.type holds the value expression (parser reuses type field)
                return elem.type
        return sort_expr

    def _qualify_sort_identifiers(self, expr: Any, alias: str, local_lets: Optional[set] = None) -> Any:
        """Qualify bare Identifiers in sort expressions with the source alias.

        In CQL sort clauses, bare identifiers like 'effective' refer to properties
        of the query source. This rewrites them as Property(source=Identifier(alias), path=name)
        so they translate correctly.
        """
        from ...parser.ast_nodes import Identifier as CQLIdentifier, Property, MethodInvocation, UnaryExpression, FunctionRef

        if isinstance(expr, CQLIdentifier):
            # Bare identifier → property of the source alias
            # NOTE (review MEDIUM-12, deliberately NOT applied): skipping
            # qualification for names that match *global* context.let_variables
            # breaks real content — included-library sorts (CQMCommon)
            # share the main context's let_variables, so a sort identifier
            # named like a main-library let (CMS871 `period`) would skip
            # qualification and dangle (verified A/B on the QI-Core gate).
            # Only *this query's own* `let_clauses` (`local_lets`) and explicitly
            # quoted library definitions/parameters (`expr.quoted`) bypass
            # qualification (CR-005).
            if local_lets and expr.name in local_lets:
                return expr
            if getattr(expr, "quoted", False) and (
                expr.name in getattr(self.context, "_definition_names", ())
                or expr.name in self.context.definition_meta
                or expr.name in self.context.parameters
            ):
                return expr
            if not self.context.is_alias(expr.name) and not self.context.lookup_symbol(expr.name):
                return Property(source=CQLIdentifier(name=alias), path=expr.name)
            return expr

        if isinstance(expr, MethodInvocation):
            # Qualify the source of the method invocation
            expr.source = self._qualify_sort_identifiers(expr.source, alias, local_lets=local_lets)
            return expr

        if isinstance(expr, UnaryExpression):
            # Qualify the operand
            expr.operand = self._qualify_sort_identifiers(expr.operand, alias, local_lets=local_lets)
            return expr

        if isinstance(expr, FunctionRef):
            # Component-extraction sorts parse as FunctionRefs
            # (``sort by date from authoredOn`` -> FunctionRef('date',
            # [Identifier('authoredOn')])). Qualify bare identifier args
            # so they resolve against the source alias (CMS50).
            expr.arguments = [
                self._qualify_sort_identifiers(a, alias, local_lets=local_lets)
                for a in (expr.arguments or [])
            ]
            return expr

        if isinstance(expr, Property):
            if expr.source:
                expr.source = self._qualify_sort_identifiers(expr.source, alias, local_lets=local_lets)
            return expr

        return expr

    @staticmethod
    def _bare_cql_type_name(type_name: Optional[str]) -> Optional[str]:
        """Normalize a CQL/FHIR type name to its terminal identifier."""
        if not type_name:
            return None
        name = str(type_name).strip()
        if not name:
            return None
        return name.split(".")[-1]

    def _profile_base_resource_type(self, type_name: Optional[str]) -> Optional[str]:
        """Resolve a profile type name to its base FHIR resource type.

        Uses the profile registry's named_profiles (name -> base_type), e.g.
        "ConditionEncounterDiagnosis" -> "Condition". Returns None when the
        name is not a known profile (plain resource names have no registry
        entry and are handled by the caller).
        """
        if not type_name:
            return None
        registry = getattr(self.context, "profile_registry", None)
        if registry is None:
            return None
        info = getattr(registry, "_named_profiles", {}).get(type_name)
        if isinstance(info, dict):
            return info.get("base_type")
        return None

    def _resource_type_from_cql_type(self, cql_type: Optional[str]) -> Optional[str]:
        """Extract a concrete list element/resource type from a CQL type hint."""
        if not cql_type:
            return None
        type_hint = str(cql_type).strip()
        if not type_hint or type_hint in {"Any", "Resource", "FHIR.Resource"}:
            return None
        if type_hint.startswith("List<") and type_hint.endswith(">"):
            type_hint = type_hint[5:-1].strip()
        if type_hint.startswith("Choice<"):
            return None
        return self._bare_cql_type_name(type_hint)

    def _infer_resource_type_from_definition_name(
        self,
        name: Optional[str],
        visited: Optional[set[str]] = None,
    ) -> Optional[str]:
        """Infer the row resource/profile type for a named definition.

        This mirrors the translator-level source-definition inference, but works
        inside expression translation where forward definition metadata may not
        exist yet.  It intentionally follows row sources and return aliases
        rather than scanning arbitrary relationship retrieves.
        """
        if not name:
            return None
        if visited is None:
            visited = set()
        key = f"def:{name}"
        if key in visited:
            return None
        visited.add(key)

        meta = getattr(self.context, "definition_meta", {}).get(name)
        if meta is not None:
            inferred = self._resource_type_from_cql_type(getattr(meta, "cql_type", None))
            if inferred:
                return inferred

        cql_ast = getattr(self.context, "_definition_cql_asts", {}).get(name)
        if cql_ast is None:
            expr_defs = getattr(self.context, "expression_definitions", {})
            ast_def = expr_defs.get(name)
            if ast_def is not None:
                cql_ast = ast_def.expression if hasattr(ast_def, "expression") else ast_def

        if cql_ast is not None:
            inferred = self._infer_resource_type_from_cql_expr(cql_ast, visited=visited)
            if inferred:
                return inferred

        schema = getattr(self.context, "fhir_schema", None)
        bare_name = self._bare_cql_type_name(name)
        if schema is not None and bare_name in getattr(schema, "resources", {}):
            return bare_name
        return None

    def _infer_resource_type_from_alias(
        self,
        name: Optional[str],
        visited: Optional[set[str]] = None,
    ) -> Optional[str]:
        """Infer the resource/profile type represented by a CQL/SQL alias."""
        if not name:
            return None
        if visited is None:
            visited = set()
        key = f"alias:{name}"
        if key in visited:
            return None
        visited.add(key)

        alias_rts = getattr(self.context, "_alias_resource_types", {})
        alias_rt = alias_rts.get(name)
        if alias_rt:
            return alias_rt

        lookup_symbol = getattr(self.context, "lookup_symbol", None)
        symbol = lookup_symbol(name) if lookup_symbol is not None else None
        if symbol is not None:
            ast_expr = getattr(symbol, "ast_expr", None)
            if ast_expr is not None:
                inferred = self._infer_resource_type_from_cql_expr(ast_expr, visited=visited)
                if inferred:
                    return inferred

            cte_name = getattr(symbol, "cte_name", None)
            if cte_name:
                inferred = self._infer_resource_type_from_definition_name(cte_name, visited=visited)
                if inferred:
                    return inferred

            source_alias = getattr(symbol, "source_alias", None)
            if source_alias:
                inferred = self._infer_resource_type_from_alias(source_alias, visited=visited)
                if inferred:
                    return inferred

            inferred = self._resource_type_from_cql_type(getattr(symbol, "cql_type", None))
            if inferred:
                return inferred

        return self._infer_resource_type_from_definition_name(name, visited=visited)

    def _infer_resource_type_from_sql_expr(
        self,
        expr: Any,
        visited: Optional[set[str]] = None,
    ) -> Optional[str]:
        """Infer resource/profile type from a SQL alias/reference expression."""
        if isinstance(expr, ParameterPlaceholder):
            return self._infer_resource_type_from_sql_expr(expr.sql_expr, visited=visited)
        if isinstance(expr, SQLQualifiedIdentifier) and expr.parts:
            # Only alias.resource is guaranteed to represent the FHIR resource row.
            if len(expr.parts) >= 2 and expr.parts[1] != "resource":
                return None
            part = expr.parts[0]
            alias = part if isinstance(part, str) else getattr(part, "name", None)
            return self._infer_resource_type_from_alias(alias, visited=visited)
        if isinstance(expr, SQLIdentifier):
            return self._infer_resource_type_from_alias(expr.name, visited=visited)
        return None

    def _infer_resource_type_from_cql_expr(
        self,
        expr: Any,
        visited: Optional[set[str]] = None,
        alias_types: Optional[Dict[str, Optional[str]]] = None,
    ) -> Optional[str]:
        """Infer the concrete FHIR row resource/profile type for an AST expression."""
        if expr is None:
            return None
        if visited is None:
            visited = set()
        key = f"expr:{id(expr)}"
        if key in visited:
            return None
        visited.add(key)

        if isinstance(expr, ParameterPlaceholder):
            return self._infer_resource_type_from_sql_expr(expr.sql_expr, visited=visited)

        if isinstance(expr, Retrieve):
            return getattr(expr, "type", None) or getattr(expr, "resource_type", None)

        if isinstance(expr, QuerySource):
            return self._infer_resource_type_from_cql_expr(
                expr.expression,
                visited=visited,
                alias_types=alias_types,
            )

        if isinstance(expr, (Identifier, AliasRef)):
            name = expr.name
            if alias_types and name in alias_types:
                return alias_types[name]
            return self._infer_resource_type_from_alias(name, visited=visited)

        if isinstance(expr, QualifiedIdentifier) and expr.parts:
            return self._infer_resource_type_from_definition_name(".".join(expr.parts), visited=visited)

        if isinstance(expr, Property) and isinstance(expr.source, Identifier):
            prefixed = f"{expr.source.name}.{expr.path}"
            inferred = self._infer_resource_type_from_definition_name(prefixed, visited=visited)
            if inferred:
                return inferred

        if isinstance(expr, (FirstExpression, LastExpression, SingletonExpression, DistinctExpression)):
            return self._infer_resource_type_from_cql_expr(
                expr.source,
                visited=visited,
                alias_types=alias_types,
            )

        if isinstance(expr, (SkipExpression, TakeExpression)):
            return self._infer_resource_type_from_cql_expr(
                expr.source,
                visited=visited,
                alias_types=alias_types,
            )

        if isinstance(expr, FunctionRef):
            fn_name = getattr(expr, "name", "").split(".")[-1].lower()
            args = getattr(expr, "arguments", []) or []
            if fn_name in {"first", "last", "singletonfrom"} and args:
                return self._infer_resource_type_from_cql_expr(
                    args[0],
                    visited=visited,
                    alias_types=alias_types,
                )

        if isinstance(expr, BinaryExpression) and expr.operator.lower() in {"union", "intersect", "except"}:
            left_type = self._infer_resource_type_from_cql_expr(
                expr.left,
                visited=visited,
                alias_types=alias_types,
            )
            right_type = self._infer_resource_type_from_cql_expr(
                expr.right,
                visited=visited,
                alias_types=alias_types,
            )
            if left_type and right_type and left_type == right_type:
                return left_type
            if left_type and right_type:
                # Different profile types over the same base resource are
                # common in 2025 US Core content (e.g. a union of
                # ConditionProblemsHealthConcerns and ConditionEncounterDiagnosis
                # retrieves). Resolve both sides to their profile BASE type
                # and use it when they agree — otherwise fluent overload
                # resolution on the union alias gets no type and falls back
                # to a stale ambient context type, inlining the WRONG
                # overload body (CMS144 "Has Diagnosis of Allergy..." inlined
                # the Observation overload's `.effective` chain on a
                # Condition union and emptied the define for every patient).
                # Normalize each side to its profile BASE (plain resource
                # names pass through unchanged) so nested unions — inner
                # pair already resolved to the base, outer operand still a
                # profile name — compare equal.
                left_base = self._profile_base_resource_type(left_type) or left_type
                right_base = self._profile_base_resource_type(right_type) or right_type
                if left_base == right_base:
                    return left_base
            return None

        if isinstance(expr, Query):
            sources = expr.source if isinstance(expr.source, list) else [expr.source]
            query_alias_types: Dict[str, Optional[str]] = {}
            for source in sources:
                if isinstance(source, QuerySource):
                    query_alias_types[source.alias] = self._infer_resource_type_from_cql_expr(
                        source.expression,
                        visited=visited,
                        alias_types=alias_types,
                    )

            if isinstance(expr.return_clause, ReturnClause):
                ret = expr.return_clause.expression
                ret_name = getattr(ret, "name", None)
                if ret_name in query_alias_types:
                    return query_alias_types[ret_name]
                inferred_return = self._infer_resource_type_from_cql_expr(
                    ret,
                    visited=visited,
                    alias_types={**(alias_types or {}), **query_alias_types},
                )
                if inferred_return:
                    return inferred_return

            if len(sources) == 1:
                source = sources[0]
                if isinstance(source, QuerySource):
                    return query_alias_types.get(source.alias)
                return self._infer_resource_type_from_cql_expr(
                    source,
                    visited=visited,
                    alias_types=alias_types,
                )
            return None

        return None

    def _infer_resource_type(self, expr: Any) -> Optional[str]:
        """Infer the FHIR resource/profile type from an expression."""
        return self._infer_resource_type_from_cql_expr(expr)

    def _extract_query_source_resource_type(self, query_node: Any) -> Optional[str]:
        """Extract the FHIR resource type from a query's source.

        Walks through QuerySource wrappers, Union/BinaryExpression, and Retrieves
        to find the resource/profile type (e.g., 'ConditionProblemsHealthConcerns').
        """
        sources = query_node.source if isinstance(query_node.source, list) else [query_node.source]
        for src in sources:
            rt = self._infer_resource_type_from_cql_expr(src)
            if rt:
                return rt
        return None

    def _is_component_filter_query(self, expr: Any) -> bool:
        """Check if expression is a Query filtering on a component array.

        Detects patterns like:
            BPReading.component BPComponent
                where BPComponent.code ~ "Systolic blood pressure"
                return BPComponent.value as Quantity

        Args:
            expr: An AST expression node.

        Returns:
            True if this is a component filter query, False otherwise.
        """
        if not isinstance(expr, Query):
            return False
        if not expr.where:
            return False
        if not expr.return_clause:
            return False

        # Check if source is a QuerySource with property access on 'component'
        if isinstance(expr.source, QuerySource):
            source_expr = expr.source.expression
            if isinstance(source_expr, Property):
                # Check if the path contains 'component'
                path_lower = source_expr.path.lower()
                return 'component' in path_lower

        return False

    def _is_component_filter_query_no_return(self, expr: Any) -> bool:
        """Check if a Query filters a component array WITHOUT a return clause.

        Detects patterns like:
            (singleton from (X.component C where C.code ~ "Systolic")).value
        where the outer property access provides the implicit return path.
        """
        if not isinstance(expr, Query):
            return False
        if not expr.where:
            return False
        if isinstance(expr.source, QuerySource):
            source_expr = expr.source.expression
            if isinstance(source_expr, Property):
                return 'component' in source_expr.path.lower()
        return False

    def _translate_component_filter_with_outer_path(
        self, query: Query, outer_path: str
    ) -> SQLExpression:
        """Translate a component filter query using the outer property as return path.

        Handles: (singleton from (X.component C where C.code ~ "Systolic")).value
        The query has no return clause; ``outer_path`` (e.g. "value") becomes
        the return path appended to the component.where(...) FHIRPath.
        """
        source_expr = query.source.expression
        source_source = source_expr.source

        # Resolve the resource SQL for the source
        if isinstance(source_source, Identifier):
            source_name = source_source.name
            if self.context.is_alias(source_name):
                symbol = self.context.lookup_symbol(source_name)
                table_alias = getattr(symbol, 'table_alias', None) if symbol else None
                if table_alias:
                    resource_sql = SQLQualifiedIdentifier(parts=[table_alias, "resource"])
                else:
                    resource_sql = self.translate(source_source, boolean_context=False)
            else:
                resource_sql = self.translate(source_source, boolean_context=False)
        else:
            resource_sql = self.translate(source_source, boolean_context=False)

        # Build the where clause filter from the query
        where_expr = query.where.expression if hasattr(query.where, 'expression') else query.where
        code_value = self._extract_component_code_value(query)
        code_display = self._extract_code_display_from_where(where_expr)

        # Build FHIRPath filter
        if code_value:
            where_clause = FHIRPathBuilder.build_code_condition(code_value)
        elif code_display:
            where_clause = FHIRPathBuilder.build_display_condition(code_display)
        else:
            where_clause = "true"

        # Append any unit filters: (C.value as Quantity).unit = 'X'
        unit_filters = self._extract_unit_filters_from_where(where_expr)
        for fhir_path, literal_val in unit_filters:
            escaped = literal_val.replace("'", "\\'")
            where_clause += f" and {fhir_path} = '{escaped}'"

        # Map outer_path to FHIR element path
        return_path_mapping = {
            'value': 'valueQuantity.value',
            'valueQuantity': 'valueQuantity.value',
            'valueString': 'valueString',
            'valueInteger': 'valueInteger',
            'valueCodeableConcept': 'valueCodeableConcept',
        }
        return_path = return_path_mapping.get(outer_path, outer_path)

        base_path = source_expr.path  # "component"
        fhirpath_expr = build_where_return_expr(base_path, where_clause, return_path)

        # Determine function based on the outer path
        if outer_path in ('value', 'valueQuantity', 'valueInteger', 'valueDecimal'):
            func_name = "fhirpath_number"
        elif outer_path in ('valueDate', 'valueDateTime'):
            func_name = "fhirpath_date"
        elif outer_path in ('valueBoolean',):
            func_name = "fhirpath_bool"
        else:
            func_name = "fhirpath_number"  # default for component values

        result = SQLFunctionCall(
            name=func_name,
            args=[resource_sql, SQLLiteral(value=fhirpath_expr)],
        )
        if func_name == "fhirpath_date":
            result = SQLCast(expression=result, target_type="DATE")
        return result

    def _generate_component_fhirpath(
        self,
        query: Query,
        resource_sql: SQLExpression,
    ) -> SQLExpression:
        """Generate FHIRPath expression for filtered component access.

        Transforms a Query like:
            BPReading.component BPComponent
                where BPComponent.code ~ "Systolic blood pressure"
                return BPComponent.value as Quantity

        Into FHIRPath:
            fhirpath_number(resource, 'component.where(code.display = ''Systolic blood pressure'').valueQuantity.value')

        Args:
            query: The Query AST node with component filter.
            resource_sql: SQL expression for the source resource.

        Returns:
            SQL expression with fhirpath function call.
        """
        # Extract the base property path (e.g., "component")
        source_expr = query.source.expression
        base_path = source_expr.path  # e.g., "component"

        # Extract the code filter from where clause
        # Pattern: BPComponent.code ~ "Systolic blood pressure"
        where_expr = query.where.expression
        code_display = self._extract_code_display_from_where(where_expr)

        # Extract the return path (e.g., "value" -> "valueQuantity.value")
        return_expr = query.return_clause.expression
        return_path = self._extract_return_path(return_expr)

        # Determine the fhirpath function based on return type
        # Check if there's a type specifier in the return clause
        func_name = self._infer_fhirpath_func_from_return(query.return_clause)

        # Build the FHIRPath expression
        # component.where(code.display = 'Systolic blood pressure').valueQuantity.value
        if code_display:
            where_clause = FHIRPathBuilder.build_display_condition(code_display)
        else:
            where_clause = "true"

        # Append any unit filters: (C.value as Quantity).unit = 'X'
        unit_filters = self._extract_unit_filters_from_where(where_expr)
        for fhir_path, literal_val in unit_filters:
            escaped = literal_val.replace("'", "\\'")
            where_clause += f" and {fhir_path} = '{escaped}'"

        fhirpath_expr = build_where_return_expr(base_path, where_clause, return_path)

        # Generate the SQL function call
        result = SQLFunctionCall(
            name=func_name,
            args=[resource_sql, SQLLiteral(value=fhirpath_expr)],
        )
        # fhirpath_date returns VARCHAR; wrap in CAST to DATE
        if func_name == "fhirpath_date":
            result = SQLCast(expression=result, target_type="DATE")
        return result

    def _extract_code_display_from_where(self, where_expr: Any) -> Optional[str]:
        """Extract the display string from a where clause like 'C.code ~ "Systolic"'.

        Traverses AND expressions to find the embedded ~ condition.

        Args:
            where_expr: The where clause expression.

        Returns:
            The display string or None if not found.
        """
        # Handle BinaryExpression with ~ operator
        if isinstance(where_expr, BinaryExpression):
            if where_expr.operator == "~":
                # Left side: C.code (Property)
                # Right side: "Systolic blood pressure" (Literal or Identifier)
                right = where_expr.right
                if isinstance(right, Literal):
                    return str(right.value)
                elif isinstance(right, Identifier):
                    return right.name
            # Traverse AND expressions to find embedded ~ condition
            if where_expr.operator == "and":
                left_result = self._extract_code_display_from_where(where_expr.left)
                if left_result:
                    return left_result
                return self._extract_code_display_from_where(where_expr.right)

        return None

    def _extract_unit_filters_from_where(self, where_expr: Any) -> List[Tuple[str, str]]:
        """Extract ``(X.value as Quantity).unit = 'literal'`` conditions.

        Traverses AND expressions and returns a list of
        ``(fhir_path, literal_value)`` pairs.  For example,
        ``(C.value as Quantity).unit = '[hnsf\\'U]'`` yields
        ``("valueQuantity.unit", "[hnsf'U]")``.
        """
        results: List[Tuple[str, str]] = []
        if not isinstance(where_expr, BinaryExpression):
            return results
        if where_expr.operator == "and":
            results.extend(self._extract_unit_filters_from_where(where_expr.left))
            results.extend(self._extract_unit_filters_from_where(where_expr.right))
            return results
        if where_expr.operator != "=":
            return results
        left, right = where_expr.left, where_expr.right
        # Detect (X.value as Quantity).unit pattern
        if isinstance(left, Property) and left.path == "unit":
            src = left.source
            if isinstance(src, BinaryExpression) and src.operator == "as":
                type_spec = src.right
                if isinstance(type_spec, NamedTypeSpecifier) and type_spec.name == "Quantity":
                    # Right side must be a literal
                    if isinstance(right, Literal):
                        results.append(("valueQuantity.unit", str(right.value)))
        return results

    def _extract_quantity_numeric_value(self, qty_call: SQLFunctionCall) -> Optional[SQLExpression]:
        """Extract the numeric value from a parse_quantity() call.

        parse_quantity('{"value": 140.0, "unit": "mm[Hg]", ...}') → SQLLiteral(140.0)
        """
        if qty_call.args and isinstance(qty_call.args[0], SQLLiteral):
            try:
                qty_json = json.loads(qty_call.args[0].value)
                if isinstance(qty_json, dict) and "value" in qty_json:
                    return SQLLiteral(value=qty_json["value"])
            except (json.JSONDecodeError, TypeError):
                pass
        return None

    def _extract_component_code_value(self, query: Query) -> Optional[str]:
        """Return the LOINC-style code string from a component filter query.

        Inspects the where clause (``C.code ~ <ref>``) and resolves the
        right-hand side through the context's code registry so that a
        symbolic name like ``"Systolic blood pressure"`` is mapped back to
        its code value (e.g. ``"8480-6"``).

        Traverses AND expressions to find the embedded ~ condition.

        Returns:
            The code value string, or ``None`` if it cannot be determined.
        """
        if not query.where:
            return None
        where_expr = query.where.expression if hasattr(query.where, 'expression') else query.where
        return self._extract_code_value_from_expr(where_expr)

    def _extract_code_value_from_expr(self, where_expr: Any) -> Optional[str]:
        """Recursively extract code value from a where expression, traversing ANDs."""
        if not isinstance(where_expr, BinaryExpression):
            return None
        if where_expr.operator == "~":
            right = where_expr.right
            if isinstance(right, Literal):
                return str(right.value)
            if isinstance(right, Identifier):
                code_def = self.context.get_code(right.name)
                if code_def and "code" in code_def:
                    return code_def["code"]
            return None
        if where_expr.operator == "and":
            left_result = self._extract_code_value_from_expr(where_expr.left)
            if left_result:
                return left_result
            return self._extract_code_value_from_expr(where_expr.right)
        return None

    def _extract_return_path(self, return_expr: Any) -> str:
        """Extract the FHIRPath from a return expression like 'C.value'.

        Args:
            return_expr: The return clause expression.

        Returns:
            The FHIRPath for the return value.
        """
        # Handle BinaryExpression with 'as' operator (e.g., C.value as Quantity)
        if isinstance(return_expr, BinaryExpression) and return_expr.operator == 'as':
            inner_expr = return_expr.left
            if isinstance(inner_expr, Property):
                return self._extract_return_path(inner_expr)

        # Handle FunctionRef with 'as' operator (e.g., C.value as Quantity)
        if isinstance(return_expr, FunctionRef) and return_expr.name.lower() == 'as':
            if return_expr.arguments:
                # First argument is the actual expression
                inner_expr = return_expr.arguments[0]
                if isinstance(inner_expr, Property):
                    return self._extract_return_path(inner_expr)

        if isinstance(return_expr, Property):
            # Simple property like C.value
            path = return_expr.path
            # Map CQL property names to FHIRPath
            path_mapping = {
                'value': 'valueQuantity.value',
                'valueQuantity': 'valueQuantity.value',
                'valueString': 'valueString',
                'valueInteger': 'valueInteger',
                'valueDecimal': 'valueDecimal',
                'valueBoolean': 'valueBoolean',
                'valueDate': 'valueDate',
                'valueDateTime': 'valueDateTime',
                'valueTime': 'valueTime',
                'valueCodeableConcept': 'valueCodeableConcept',
            }
            return path_mapping.get(path, path)

        return "value"

    def _infer_fhirpath_func_from_return(self, return_clause: Any) -> str:
        """Infer the fhirpath function name from the return clause.

        Args:
            return_clause: The ReturnClause AST node.

        Returns:
            The fhirpath function name (fhirpath_number, fhirpath_text, etc.)
        """
        # Check for type specifier like "return C.value as Quantity"
        # The return expression might have type info
        expr = return_clause.expression

        # Check if there's an 'as' cast in the expression
        # This is often represented as a FunctionRef with name 'as'
        if isinstance(expr, FunctionRef) and expr.name.lower() == 'as':
            if expr.arguments:
                type_arg = expr.arguments[-1] if len(expr.arguments) > 1 else expr.arguments[0]
                if isinstance(type_arg, Identifier):
                    type_name = type_arg.name.lower()
                    if type_name in ('quantity', 'decimal', 'integer', 'int'):
                        return "fhirpath_number"
                    elif type_name in ('string', 'text'):
                        return "fhirpath_text"
                    elif type_name in ('date', 'datetime'):
                        return "fhirpath_date"
                    elif type_name in ('boolean', 'bool'):
                        return "fhirpath_bool"

        # Check the property path for hints
        if isinstance(expr, Property):
            path = expr.path.lower()
            if 'quantity' in path or 'value' in path:
                return "fhirpath_number"
            elif 'date' in path or 'time' in path:
                return "fhirpath_date"
            elif 'string' in path or 'text' in path:
                return "fhirpath_text"

        # Default to fhirpath_number for Quantity values (common case)
        return "fhirpath_number"

    def _list_operator_source_is_retrieve_shaped(self, node) -> bool:
        """CQL-19 EXPLORER QA-002 companion predicate for
        `_list_operator_full_list_source`: True for sources the generic
        list-operator paths lower rows-shaped."""
        if isinstance(node, (Retrieve, Query)):
            return True
        if isinstance(node, ParameterPlaceholder):
            inner = getattr(node, "sql_expr", None)
            return isinstance(inner, (SQLSelect, SQLSubquery)) and not _is_list_returning_sql(inner)
        _exp, _exp_lib = self._expand_user_function_ast(node)
        if _exp is not None:
            with self.context.inlined_library(_exp_lib):
                return self._list_operator_source_is_retrieve_shaped(_exp)
        _def_name = None
        if isinstance(node, Identifier):
            _def_name = node.name
        elif is_included_library_property(node, self.context):
            _def_name = f"{node.source.name}.{node.path}"
        if _def_name is not None:
            meta = self.context.definition_meta.get(_def_name)
            if meta is None:
                return False
            if getattr(meta, "has_resource", False):
                return True
            # Element-rows value CTE (`define RetList: [Observation] O
            # return O.id` stores one row per element): consumers must
            # LIST()-aggregate the rows (CQL-19 EXPLORER QA-002). Scalar
            # defines (PATIENT_SCALAR, e.g. String for Length(String)) keep
            # their existing scalar paths.
            return (
                meta.shape == RowShape.PATIENT_MULTI_VALUE
                or str(meta.cql_type).startswith("List<")
            ) and not getattr(meta, "stores_list_value", False)
        if isinstance(node, BinaryExpression) and (getattr(node, "operator", "") or "").strip().lower() in {"union", "|"}:
            return True
        return False

    def _multi_row_define_materialized_list(self, node) -> Optional[SQLExpression]:
        """FHIR4-70: materialize a multi-row element-rows define as a list.

        Thin delegating wrapper over ``OperatorsMixin._multi_row_define_list``
        (FHIR4-65, ``_operators.py``) so the list-consuming expression
        translators in THIS module share ONE definition of "element-rows
        define" instead of growing a second gate.

        A define whose body is a query with a ``return`` clause
        (``define Ids: ([Condition] C return C.id) X``) materializes as
        ``RowShape.PATIENT_MULTI_VALUE`` — ONE ROW PER ELEMENT. Consumed
        through the generic SCALAR identifier lookup it becomes
        ``(SELECT sub.value ... LIMIT 1)``, so a list consumer inspected one
        element (and LIST_EXTRACT character-sliced the VARCHAR).

        Returns ``None`` for every operand the FHIR4-65 gate does not claim
        (``stores_list_value`` defines, ``has_resource`` defines, literals,
        retrieves, queries, unions, dotted references that are not
        definitions), leaving the caller's existing lowering untouched.
        """
        gate = getattr(self, "_multi_row_define_list", None)
        if gate is None:  # pragma: no cover - composed translator always has it
            return None
        return gate(node)

    def _list_operator_full_list_source(self, node) -> Optional[SQLExpression]:
        """FHIR4-115: the per-patient list of a list-operator source, de-duplicated when the spec says so.

        A query consumed directly as a LIST never reaches a materialisation boundary, so FHIR4-112's
        de-duplication did not apply to it and ``Tail(from ({1,1,2,3,3}) D return D)`` kept every
        duplicate. CQL 1.5.3 says "By default, a query returns a list of distinct results,
        suppressing duplicates", and the query's RESULT is a list — so the de-duplication belongs
        here, where the consumer builds it. NOT as DISTINCT on the inner select: that is the CMS56
        shape.

        ``_dedup_query_result_list`` owns the rule; this is the list-operator call site of it. Only
        a query whose return clause de-duplicates is wrapped; ``return all`` and literal/stored
        lists pass through untouched.
        """
        _exp, _exp_lib = self._expand_user_function_ast(node)
        if _exp is not None:
            with self.context.inlined_library(_exp_lib):
                result = self._list_operator_full_list_source_raw(_exp)
                return self._dedup_query_result_list(_exp, result)
        result = self._list_operator_full_list_source_raw(node)
        return self._dedup_query_result_list(node, result)

    def _list_operator_full_list_source_raw(self, node) -> Optional[SQLExpression]:
        """CQL-19 EXPLORER QA-002: materialize retrieve-shaped list-operator
        operands into the per-patient element list.

        CQL 1.5 Appendix B (Tail §10.23 / Take §10.24 / Skip / Length /
        SingletonFrom §20.30) accepts any list — including lists of resources
        from retrieves and lists produced by query return clauses. Those
        sources lower rows-shaped (RetrievePlaceholder CTE scans, 2-column
        retrieve unions, scalar return subqueries); consuming them directly
        produces binder errors or cross-patient rows. Build the correlated
        per-patient LIST here. Returns None when the operand keeps the
        existing (literal / stored-list / dynamic-property) paths.
        """
        def _patient_list(
            from_expr, col: str = "resource", cast_to: Optional[str] = None
        ) -> SQLExpression:
            """The per-patient element list of *from_expr*.

            QA-D03-001: ``cast_to`` is the ELEMENT's SQL type when the define
            declares one. An element-rows define transports each element through
            ``fhirpath_text`` (VARCHAR), so the aggregated list is a ``VARCHAR[]``
            and a typed CQL needle never equals its members by value
            (``10 in "Ints"`` was FALSE while ``'10' in "Ints"`` was TRUE).
            ``TRY_CAST`` per row keeps an unrepresentable element NULL instead
            of failing the whole list.
            """
            _outer_pid = self._correlation_patient_alias()
            _element: SQLExpression = SQLQualifiedIdentifier(
                parts=["_lst_src", col]
            )
            if cast_to and cast_to != "VARCHAR":
                _element = SQLCast(
                    expression=_element, target_type=cast_to, try_cast=True
                )
            return SQLFunctionCall(
                name="COALESCE",
                args=[
                    SQLSubquery(query=SQLSelect(
                        columns=[SQLFunctionCall(name="list", args=[_element])],
                        from_clause=SQLAlias(expr=from_expr, alias="_lst_src"),
                        where=SQLBinaryOp(
                            operator="=",
                            left=SQLQualifiedIdentifier(parts=["_lst_src", "patient_id"]),
                            right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                        ),
                    )),
                    SQLArray(elements=[]),
                ],
            )

        def _shared(shared_key, inline_cols: SQLExpression) -> SQLExpression:
            """FHIR4-109: one evaluation per DEFINE, shared by every consumer.

            A define denotes one value, but this aggregate is built once per
            consumer and runs over a CTE whose row order is undefined, so the
            consumers each got their own permutation of the same list and
            positional consumers disagreed (`"Ids"[0]` in two defines). Share
            ONE materialized evaluation instead — see
            `OperatorsMixin._share_define_list`. Falls back to the inline
            operand when the CTE cannot be attached (no definition scope).
            """
            share = getattr(self, "_share_define_list", None)
            if share is not None:
                shared = share(shared_key, inline_cols)
                if shared is not None:
                    return shared
            return inline_cols

        # WP-59 Item 4 (PR63-REV-002 follow-up): an inlined fluent function
        # (`define fluent function nth(xs List<Integer>, n Integer): xs[n]`)
        # called on a query receiver passes a ParameterPlaceholder whose
        # `sql_expr` is a row-producing `SQLSelect`/`SQLSubquery` (`SELECT N
        # FROM (SELECT unnest(...)) AS _list`). Materialize it into a DuckDB
        # list before indexing so `LIST_EXTRACT` never receives a multi-row
        # scalar subquery.
        if isinstance(node, ParameterPlaceholder):
            _pp_sql = getattr(node, "sql_expr", None)
            if isinstance(_pp_sql, (SQLSelect, SQLSubquery)) and not _is_list_returning_sql(_pp_sql):
                _wrapped = self._wrap_list_aggregate("list", _pp_sql)
                if _wrapped is not None:
                    return SQLFunctionCall(
                        name="COALESCE",
                        args=[_wrapped, SQLArray(elements=[])],
                    )

        # Bare retrieve (list of resources) -> per-patient resource list.
        if isinstance(node, Retrieve):
            return _patient_list(self.translate(node, usage=ExprUsage.LIST))

        # Resource-define or element-rows define alias (local or included:
        # `define Obs: [Observation]; Tail(Obs)` or `Length(Helper."Encs")`).
        _def_ref_name: Optional[str] = None
        _is_included_def = False
        if isinstance(node, Identifier):
            _def_ref_name = node.name
        elif is_included_library_property(node, self.context):
            _def_ref_name = f"{node.source.name}.{node.path}"
            _is_included_def = True
        if _def_ref_name is not None:
            meta = self.context.definition_meta.get(_def_ref_name)
            if meta is not None and getattr(meta, "has_resource", False):
                return _shared(
                    (_def_ref_name, "resource"),
                    _patient_list(SQLIdentifier(name=_def_ref_name, quoted=True)),
                )
            if (
                meta is not None
                and (
                    meta.shape == RowShape.PATIENT_MULTI_VALUE
                    or str(meta.cql_type).startswith("List<")
                )
                and not getattr(meta, "stores_list_value", False)
            ):
                # Element-rows value CTE: LIST()-aggregate the value column
                # rows per patient.
                _col = meta.value_column or "value"
                _element_type = _list_element_cast_type(meta.cql_type)
                # FHIR4-92: when the define's own body reads no CTE its rows
                # are patient-independent, so build the list from the BODY —
                # a scan of the define's rows CTE buys nothing there and costs
                # a `_cse_deflist_…` shared-evaluation CTE that an
                # expression-only consumer cannot emit (translate_cql returns
                # bare expressions with no WITH clause). CTE-backed bodies
                # (retrieves, other defines' rows) keep the CTE scan, which is
                # what carries the per-patient correlation.
                _body_list = (
                    None
                    if _is_included_def
                    else self._inline_element_rows_define_list(_def_ref_name)
                )
                if _body_list is not None:
                    return _declared_list_type(_shared((_def_ref_name, _col), _body_list), meta)
                return _declared_list_type(
                    _shared(
                        (_def_ref_name, _col),
                        _patient_list(
                            SQLIdentifier(name=_def_ref_name, quoted=True),
                            col=_col,
                            cast_to=_element_type,
                        ),
                    ),
                    meta,
                )

        # Retrieve union (`Length([Observation] union [Condition])`) —
        # resolve resource-define aliases to their retrieves, then LIST the
        # union rows' resource column per patient.
        if isinstance(node, BinaryExpression) and (getattr(node, "operator", "") or "").strip().lower() in {"union", "|"}:
            def _resolve_leaf(_n):
                if isinstance(_n, Retrieve):
                    return _n
                if isinstance(_n, BinaryExpression) and (getattr(_n, "operator", "") or "").strip().lower() in {"union", "|"}:
                    _l = _resolve_leaf(_n.left)
                    _r = _resolve_leaf(_n.right)
                    return _n if (_l is not None and _r is not None) else None
                if isinstance(_n, Identifier):
                    _m = self.context.definition_meta.get(_n.name)
                    if _m is not None and getattr(_m, "has_resource", False):
                        _ast = self._definition_ast_for_identifier(_n)
                        return _resolve_leaf(_ast) if _ast is not None else None
                return None

            _resolved = _resolve_leaf(node)
            if _resolved is not None:
                _union_sql = self.translate(_resolved, usage=ExprUsage.LIST)
                if isinstance(_union_sql, SQLUnion):
                    return _patient_list(_union_sql)

        # Query with a return clause (`[Observation] O return O.id`) — the
        # LIST translation is a single-column rows subquery; wrap with the
        # aggregate LIST() machinery, which also injects the per-patient
        # correlation for CTE-backed sources.
        if isinstance(node, Query):
            _sql = self.translate(node, usage=ExprUsage.LIST)
            if not isinstance(_sql, RetrievePlaceholder):
                _wrapped = self._wrap_list_aggregate("list", _sql)
                if _wrapped is not None:
                    return SQLFunctionCall(
                        name="COALESCE",
                        args=[_wrapped, SQLArray(elements=[])],
                    )

        return None

    def _inline_element_rows_define_list(self, name: str) -> Optional[SQLExpression]:
        """FHIR4-92: an element-rows define's list, built from its OWN body.

        Returns ``None`` unless the body translates to a list that reads no CTE
        (``_rows_come_from_a_cte``). Such rows are PATIENT-INDEPENDENT, so the
        list is deterministic per patient and a scan of the define's rows CTE
        adds nothing — while it does add a ``_cse_deflist_…`` shared-evaluation
        CTE (FHIR4-109) that an EXPRESSION-ONLY consumer cannot emit:
        ``translate_cql``/``translate_library`` return bare expressions with no
        WITH clause, so ``Last(define)`` over a literal-list query used to
        dangle with ``Catalog Error: Table with name _cse_deflist_… does not
        exist``.

        CTE-backed bodies (retrieves, another define's rows, retrieve unions)
        deliberately keep the CTE scan: that is what carries the per-patient
        correlation, and inlining them would leak rows across patients — the
        same rule the aggregate path applies when it prefers an inlined
        definition expression.
        """
        from ._utils import _rows_come_from_a_cte

        ast_def = getattr(self.context, "_definition_cql_asts", {}).get(name)
        if ast_def is None:
            return None
        stack = getattr(self.context, "_inlined_element_define_stack", None)
        if stack is None:
            stack = set()
            self.context._inlined_element_define_stack = stack
        if name in stack:  # pragma: no cover - CQL forbids definition cycles
            return None
        stack.add(name)
        try:
            body = self.translate(ast_def, usage=ExprUsage.LIST)
        except Exception:  # noqa: BLE001 - fall back to the CTE scan
            return None
        finally:
            stack.discard(name)
        if body is None or isinstance(body, RetrievePlaceholder):
            return None
        inner = body.query if isinstance(body, SQLSubquery) else body
        if not isinstance(inner, SQLSelect) or not inner.columns:
            # Already a scalar list value (a list macro, a stored array): leave
            # it to the CTE scan, which reads the define's value column.
            return None
        if _rows_come_from_a_cte(inner.from_clause):
            return None
        wrapped = self._wrap_list_aggregate("list", body)
        if wrapped is None:
            return None
        return SQLFunctionCall(name="COALESCE", args=[wrapped, SQLArray(elements=[])])

    def _apply_singleton_from_list_value(self, source: SQLExpression) -> SQLExpression:
        """Element-cardinality CASE for an SQL expression that EVALUATES to
        the element list but is not statically recognized by
        `_is_list_returning_sql` (e.g., a stored-list define's value-column
        subquery). CQL 1.5 §20.30 Singleton From: null list -> null,
        0 elements -> null, 1 element -> the element, >1 -> run-time error.
        See CQL-19 HISTORIAN QA-002.
        """
        # LIST_EXTRACT returns NULL for null or empty lists and preserves the
        # element type. Only the overflow branch needs a cardinality check.
        length_expr = SQLFunctionCall(name="array_length", args=[source, SQLLiteral(value=1)])
        return SQLCase(
            when_clauses=[
                (
                    SQLBinaryOp(operator=">", left=length_expr, right=SQLLiteral(value=1)),
                    SQLFunctionCall(
                        name="error",
                        args=[SQLLiteral("SingletonFrom: Expected a list with at most one element")],
                    ),
                ),
            ],
            else_clause=SQLFunctionCall(name="LIST_EXTRACT", args=[source, SQLLiteral(value=1)]),
        )

    def _apply_singleton_from(self, source: SQLExpression) -> SQLExpression:
        """Apply 'singleton from' semantics to source.

        CQL singleton from semantics: returns the element if there is exactly one,
        returns NULL if there are 0 elements, and raises if there is more than
        one element.

        For row subqueries over retrieve CTEs (SELECT * FROM "CTE") the LIST_EXTRACT
        pattern fails because the subquery returns multiple columns. In that case,
        rewrite to a cardinality-checking subquery:
            CASE WHEN (SELECT COUNT(*) FROM ...) = 1
                 THEN (SELECT resource FROM ... LIMIT 1)
                 ELSE NULL END

        For array/list expressions, use a similar pattern with array_length.
        """
        if _is_list_returning_sql(source):
            return self._apply_singleton_from_list_value(source)

        # Determine the inner SELECT (works for both SQLSelect and SQLSubquery)
        if isinstance(source, SQLSubquery) and isinstance(source.query, SQLSelect):
            inner = source.query
        elif isinstance(source, SQLSelect):
            inner = source
        else:
            inner = None

        if inner is not None:
            cols = inner.columns
            # For any subquery, use count/value pattern to check cardinality
            # Build count subquery
            count_query = SQLSelect(
                columns=[SQLFunctionCall(name="COUNT", args=[SQLIdentifier(name="*")])],
                from_clause=inner.from_clause,
                where=inner.where,
                joins=inner.joins,
                group_by=inner.group_by,
            )
            # Build value subquery: for SELECT *, narrow to resource column;
            # otherwise keep original columns
            if (cols and len(cols) == 1
                    and isinstance(cols[0], SQLIdentifier)
                    and cols[0].name == "*"):
                value_cols = [SQLIdentifier(name="resource")]
            else:
                value_cols = cols
            value_query = SQLSelect(
                columns=value_cols,
                from_clause=inner.from_clause,
                where=inner.where,
                joins=inner.joins,
                group_by=inner.group_by,
                order_by=inner.order_by,
                limit=1,
            )
            # Add patient_id correlation to prevent cross-patient data leakage
            # when singleton from references a CTE-backed retrieve
            count_query = self._add_patient_id_correlation_to_exists(count_query)
            value_query = self._add_patient_id_correlation_to_exists(value_query)
            # CQL-19 EXPLORER QA-003: CQL 1.5 §20.30 Singleton From says >1
            # element is a run-time error. That error is raised on the
            # ELEMENT-semantics paths (list-value CASE above; the
            # materialized per-patient list over inline queries). This
            # legacy rows-subquery branch is used by guarded fluent-function
            # bodies (CQMCommon `singleton from ((A union B) C where ...)`)
            # where SQL evaluates eagerly for every patient/row while the
            # reference engine short-circuits the enclosing guard — raising
            # here regressed DQM CMS1017/CMS832, so >1 stays NULL here
            # (adjudication: gate/fixtures outrank prose; element-exact
            # paths keep the typed error).
            return SQLCase(
                when_clauses=[
                    (
                        SQLBinaryOp(
                            operator="=",
                            left=SQLSubquery(query=count_query),
                            right=SQLLiteral(value=1),
                        ),
                        SQLSubquery(query=value_query),
                    ),
                ],
                else_clause=SQLNull(),
            )

        # For fhirpath results (JSON strings), use JSON array functions
        if isinstance(source, SQLFunctionCall) and source.name in ('fhirpath_text', 'fhirpath_scalar'):
            # CQL-19 SKEPTIC QA-005: fhirpath_text returns the FIRST matching
            # node as plain text (not a JSON array), so json_array_length
            # raised a Malformed-JSON runtime error on valid CQL. CQL 1.5
            # §10.21 Singleton From needs the full element list: promote to
            # the list-valued fhirpath projection and re-dispatch into the
            # cardinality-checking list branch above (0 -> null, 1 -> element,
            # >1 -> typed run-time error, null list -> null).
            promoted = _promote_fhirpath_text_list(source)
            if promoted is source and len(source.args) == 2:
                promoted = SQLFunctionCall(
                    name="from_json",
                    args=[
                        SQLFunctionCall(name="fhirpath", args=list(source.args)),
                        SQLLiteral(value='["VARCHAR"]'),
                    ],
                )
            return self._apply_singleton_from(promoted)

        return self._apply_singleton_from_list_value(source)

    def _translate_singleton_expression(self, node: SingletonExpression, boolean_context: bool = False) -> SQLExpression:
        """Get single element: list_extract(arr, 1) or scalar subquery with LIMIT 1.

        Special handling for component filter queries:
            singleton from(BPReading.component C where C.code ~ "Systolic" return C.value)
        These are translated to FHIRPath .where() expressions.
        """
        # Check if source is a Query with where on component array
        if self._is_component_filter_query(node.source):
            return self._translate_component_filter_singleton(node.source)

        # WP-59 Item 1: expand library-defined query/retrieve-bodied functions
        # (`singleton from Helper.SimpleObs()`) inside their owning library scope.
        _exp_sing, _exp_sing_lib = self._expand_user_function_ast(node.source)
        if _exp_sing is not None:
            with self.context.inlined_library(_exp_sing_lib):
                return self._translate_singleton_expression(
                    SingletonExpression(source=_exp_sing),
                    boolean_context=boolean_context,
                )

        source_node = self._definition_ast_for_identifier(node.source) or node.source
        if isinstance(source_node, Query) and self._is_list_typed_ast(source_node):
            source = _coerce_query_rows_to_list(self.translate(source_node, usage=ExprUsage.LIST))
        else:
            source = self.translate(node.source, boolean_context=False)
            # WP-59 Item 6: `singleton from (from {1, 2} N return Tuple {...}).w`
            # translates the Property over a multi-row tuple query to
            # `json_extract_string((SELECT json_object(...) FROM ...), '$.w')`.
            # Listify that projection so `_apply_singleton_from` checks list
            # cardinality (0 -> null, 1 -> element, >1 -> SingletonFrom error)
            # instead of letting DuckDB fail with a raw multi-row scalar subquery error.
            from ._query import _listify_tuple_projection

            source = _listify_tuple_projection(source)
        return self._apply_singleton_from(source)

    def _translate_component_filter_singleton(self, query: Query) -> SQLExpression:
        """Translate a singleton from with component filter.

        When the component filter uses a well-known code (e.g. LOINC 8480-6
        for systolic BP), emit a direct precomputed-column reference instead
        of a nested FHIRPath call.  Unknown codes fall through to the
        FHIRPath-based translation.

        Handles patterns like:
            singleton from(BPReading.component C
                where C.code ~ "Systolic blood pressure"
                return C.value as Quantity
            )

        Args:
            query: The Query AST node with component filter.

        Returns:
            SQL expression – either a precomputed column or a fhirpath call.
        """
        # --- Translate via FHIRPath ---
        # Always use FHIRPath-based extraction for component values rather than
        # precomputed columns, because retrieve CTEs may not have component columns.
        # Get the source expression (e.g., BPReading.component)
        source_expr = query.source.expression
        source_source = source_expr.source  # e.g., BPReading (Identifier)

        # Translate the source to get the resource SQL
        # This could be an Identifier referencing a definition or alias
        if isinstance(source_source, Identifier):
            source_name = source_source.name

            # Check if this is an alias in the current scope
            if self.context.is_alias(source_name):
                symbol = self.context.lookup_symbol(source_name)
                table_alias = getattr(symbol, 'table_alias', None) if symbol else None
                if table_alias:
                    resource_sql = SQLQualifiedIdentifier(parts=[table_alias, "resource"])
                else:
                    # Fall back to translating the source
                    resource_sql = self.translate(source_source, boolean_context=False)
            else:
                # This is a definition reference - translate it
                resource_sql = self.translate(source_source, boolean_context=False)
        else:
            # Translate the source expression
            resource_sql = self.translate(source_source, boolean_context=False)

        # Generate the FHIRPath expression
        return self._generate_component_fhirpath(query, resource_sql)

    def _translate_any_expression(self, node: AnyExpression, boolean_context: bool = False) -> SQLExpression:
        """True if any element matches: use list_any with lambda."""
        source = self.translate(node.source, boolean_context=False)
        # Bind alias in context for condition evaluation
        alias = node.alias or "x"
        # Push alias scope for condition evaluation
        self.context.push_alias_scope(alias)
        try:
            condition = self.translate(node.condition, boolean_context=True)
        finally:
            self.context.pop_alias_scope()
        # Use list_any with lambda - condition SQL becomes the lambda body
        return SQLFunctionCall(name="LIST_ANY", args=[source, SQLLiteral(value=alias), condition])

    def _translate_all_expression(self, node: AllExpression, boolean_context: bool = False) -> SQLExpression:
        """True if all elements match: use list_all with lambda."""
        source = self.translate(node.source, boolean_context=False)
        # Bind alias in context for condition evaluation
        alias = node.alias or "x"
        # Push alias scope for condition evaluation
        self.context.push_alias_scope(alias)
        try:
            condition = self.translate(node.condition, boolean_context=True)
        finally:
            self.context.pop_alias_scope()
        # Use list_all with lambda - condition SQL becomes the lambda body
        return SQLFunctionCall(name="LIST_ALL", args=[source, SQLLiteral(value=alias), condition])

    def _translate_parameter_placeholder(self, placeholder: ParameterPlaceholder, boolean_context: bool = False) -> SQLExpression:
        """Translate a parameter placeholder to SQL.

        ParameterPlaceholder is used during function inlining to carry
        the substituted SQL expression for a function parameter.
        """
        return placeholder.sql_expr

    def _stored_list_define_name(self, node: Any) -> Optional[str]:
        """The define name when ``node`` references a stored-list define, else None.

        A stored-list define's CTE holds ONE row per patient whose value column is the whole
        element list (`stores_list_value`), so consumers must look at the list, never at row
        presence.
        """
        from ...parser.ast_nodes import Identifier, QualifiedIdentifier

        name = None
        if isinstance(node, Identifier):
            name = node.name
        elif isinstance(node, QualifiedIdentifier) and node.parts:
            name = node.parts[-1]
        elif is_included_library_property(node, self.context):
            name = f"{node.source.name}.{node.path}"
        if not name:
            return None
        meta = self.context.definition_meta.get(name)
        if meta is None or not getattr(meta, "stores_list_value", False):
            return None
        if getattr(meta, "has_resource", False):
            return None
        return name

    def _list_is_non_empty(self, source: SQLExpression) -> SQLExpression:
        """``COALESCE(list_count(source), 0) > 0`` — non-emptiness of a list VALUE.

        Null elements do not count (the `exists` doctrine) and a null list is empty.
        """
        return SQLBinaryOp(
            operator=">",
            left=SQLFunctionCall(
                name="COALESCE",
                args=[SQLFunctionCall(name="list_count", args=[source]), SQLLiteral(value=0)],
            ),
            right=SQLLiteral(value=0),
        )

    def _list_value_of_existence_source(self, source: SQLExpression) -> Optional[SQLExpression]:
        """The DuckDB LIST behind a list-VALUED existence source, else None.

        `exists` and `empty` ask whether a list has a non-null element (CQL 1.5
        Appendix B), so a list VALUE is read by its content. The value is recognised
        by the shape of its SQL — an array literal, a typed array cast, a
        list-producing call — never by a hand-kept list of function names. A
        JSON-array TEXT (the expand/collapse family) is parsed to a list first.

        Row-shaped sources are NOT list values and answer None, because their
        emptiness is row presence (`EXISTS`): a subquery, a select, a set
        operation, a retrieve placeholder, a CTE name.
        """
        if isinstance(
            source,
            (
                SQLSubquery,
                SQLSelect,
                SQLExists,
                SQLUnion,
                SQLIntersect,
                SQLExcept,
                RetrievePlaceholder,
                SQLIdentifier,
            ),
        ):
            return None
        if not _is_list_returning_sql(source):
            return None
        return _coerce_json_list_source(source)

    def _translate_exists_expression(self, node: ExistsExpression, usage: ExprUsage = ExprUsage.LIST) -> SQLExpression:
        """Handle: exists [Condition: "Diabetes"]

        The source should be translated with EXISTS context so that
        Retrieve expressions register JOINs instead of generating subqueries.
        """
        from ...translator.types import SQLUnion

        # WP-20: `exists("G" as List<String>)` is `exists("G")`.
        _list_cast = self._list_cast_source(node.source)
        if _list_cast is not None:
            node = ExistsExpression(source=_list_cast)

        # WP-23: `exists "Gen"` is `exists Patient.gender` — `exists` asks the reference
        # for its VALUE (SCALAR usage), which would be the stored list, and then
        # tests it as a scalar. It is the navigation, exactly as the inline spelling.
        _scalar_navigation = self._as_scalar_navigation(node.source)
        if _scalar_navigation is not None:
            node = ExistsExpression(source=_scalar_navigation)

        # For backward compatibility with old callers
        if isinstance(usage, bool):
            usage = ExprUsage.BOOLEAN if usage else ExprUsage.LIST

        # CQL 1.5 listSelector: exists ({ <query> }) — the braced query
        # list selector is a 1-element list of the query's result rows.
        # exists tests non-emptiness, identical to the unbraced
        # exists (<query>) form; unwrap the selector and apply the
        # query directly (the LIST coercion shape cannot be reused by
        # the EXISTS rewrite below — its aggregate projection breaks
        # the correlated-EXISTS FROM clause).
        from ...parser.ast_nodes import Query as _QueryAST
        if (
            isinstance(node.source, ListExpression)
            and len(node.source.elements) == 1
            and isinstance(node.source.elements[0], _QueryAST)
        ):
            node = ExistsExpression(source=node.source.elements[0])

        # FHIR4-107: `exists (<filtered navigation>.a.b)` is one fhirpath_bool.
        fused = self._translate_filtered_navigation_exists(node.source)
        if fused is not None:
            return fused

        if self._is_list_typed_ast(node.source) and not isinstance(node.source, ListExpression):
            source = self.translate(node.source, usage=ExprUsage.SCALAR)
            # FHIR4-75: a stored-list define is ONE row per patient whose value
            # is the whole element list. Row presence therefore says nothing
            # about emptiness: `exists(X)` was TRUE for `[]`. Test the list.
            if self._stored_list_define_name(node.source) is not None:
                return self._list_is_non_empty(source)
            # Queries with WHERE clauses lower to row subqueries; DuckDB has no
            # scalar list_count over a subquery and a multi-row scalar subquery
            # errors at run time.  EXISTS is the faithful non-empty test.
            _inner_sel = None
            if isinstance(source, SQLSubquery) and isinstance(source.query, SQLSelect):
                _inner_sel = source.query
            elif isinstance(source, SQLSelect):
                _inner_sel = source
            if _inner_sel is not None:
                return SQLExists(subquery=SQLSubquery(query=_inner_sel))
            return SQLBinaryOp(
                operator=">",
                left=SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(name="list_count", args=[source]),
                        SQLLiteral(value=0),
                    ],
                ),
                right=SQLLiteral(value=0),
            )

        # WP-37: a list PARAMETER is a list value in every binding (WP-33), but no
        # definition metadata types it, so the block above never claims it and it fell
        # to the scalar `IS NOT NULL` default — TRUE for an empty list.
        if self._parameter_list_reference_ast(node.source) is not None:
            return self._list_is_non_empty(self.translate(node.source, usage=ExprUsage.SCALAR))

        # The source should be translated with EXISTS context
        # This allows nested Retrieves to register JOINs
        source = self.translate(node.source, usage=ExprUsage.EXISTS)

        # WP-37: a source that is null when it is translated (`distinct (null as
        # List<Integer>)` folds to NULL) is false — CQL 1.5 Appendix B Exists: a null
        # argument is false. It was left to the scalar `NULL IS NOT NULL` default.
        if _is_null_expression(source):
            return SQLLiteral(value=False)

        # CQL-18 SKEPTIC relaunch QA-001: dynamic FHIR paths lower to scalar
        # fhirpath_bool, which is NULL for non-boolean collections, so
        # `exists Patient.name.given` returned false despite data. CQL 1.5
        # §10.6: exists is true when the full node list has any non-null
        # element — evaluate the list-valued fhirpath() projection instead.
        if (
            isinstance(source, SQLFunctionCall)
            and source.name == "fhirpath_bool"
            and len(source.args) == 2
        ):
            from ...translator.types import SQLFunctionCall as _FC, SQLLiteral as _Lit
            promoted = _FC(
                name="from_json",
                args=[_FC(name="fhirpath", args=list(source.args)), _Lit(value='["VARCHAR"]')],
            )
            return SQLBinaryOp(
                operator=">",
                left=SQLFunctionCall(
                    name="COALESCE",
                    args=[SQLFunctionCall(name="list_count", args=[promoted]), SQLLiteral(value=0)],
                ),
                right=SQLLiteral(value=0),
            )

        # QA-024 (iter 15, EXPLORER): a bare Retrieve source translates to a
        # RetrievePlaceholder. Nested-position exists(...) (e.g. inside
        # Coalesce args or `exists([Obs]) and true`) previously fell through
        # to the `source IS NOT NULL` default, and the late placeholder
        # resolution swapped the placeholder for a bare CTE identifier —
        # producing `CTE IS NOT NULL` with no FROM/patient correlation
        # (BinderException). Emit the correlated-EXISTS shape directly with
        # the placeholder INSIDE the subquery FROM: resolve_placeholders
        # recurses SQLSelect.from_clause/SQLAlias/SQLExists, so the final
        # SQL becomes EXISTS (SELECT 1 FROM "<CTE>" sub WHERE
        # sub.patient_id = <outer>.patient_id).
        from ...translator.placeholder import RetrievePlaceholder as _RetPl
        if isinstance(source, _RetPl):
            outer_alias = self._correlation_patient_alias(include_resource_alias=False)
            if self.context.current_patient_id:
                correlation_where = SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                    right=SQLLiteral(value=self.context.current_patient_id),
                )
            else:
                correlation_where = SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[outer_alias, "patient_id"]),
                )
            exists_select = SQLSelect(
                columns=[SQLLiteral(value=1)],
                from_clause=SQLAlias(expr=source, alias="sub"),
                where=correlation_where,
            )
            return SQLExists(subquery=SQLSubquery(query=exists_select))

        # If source is already an EXISTS (from boolean_context handling), return it directly
        if isinstance(source, SQLExists):
            return source

        # If source is already a boolean expression (like array_length > 0), return directly
        if isinstance(source, SQLBinaryOp) and source.operator in (">", "<", "=", ">=", "<=", "<>", "!="):
            return source

        # If source is already a null-check or logical expression, it's already boolean
        if isinstance(source, SQLBinaryOp) and source.operator in ("IS NOT", "IS", "AND", "OR"):
            return source

        if isinstance(source, SQLUnaryOp) and source.operator.upper() in ("NOT", "IS NULL", "IS NOT NULL"):
            return source

        # If source is a boolean literal, return it directly (don't wrap FALSE/TRUE with IS NOT NULL)
        if isinstance(source, SQLLiteral) and isinstance(source.value, bool):
            return source

        # If source is a SQLCase (returns scalar), check IS NOT NULL
        if isinstance(source, SQLCase):
            # Optimization: CASE WHEN <cond> THEN <val> ELSE NULL END IS NOT NULL
            # simplifies to just <cond> when <cond> is already boolean.
            # This avoids referencing <val> (which may be a non-existent column
            # like E.type from a query-aliased property access).
            if (
                len(source.when_clauses) == 1
                and isinstance(source.else_clause, SQLNull)
            ):
                cond, _ = source.when_clauses[0]
                if isinstance(cond, SQLFunctionCall) and cond.name == "fhirpath_bool":
                    return cond
                if isinstance(cond, SQLBinaryOp) and cond.operator in ("AND", "OR", "=", "!=", "<>", "IS NOT", "IS"):
                    return cond
            return SQLBinaryOp(
                operator="IS NOT",
                left=source,
                right=SQLNull(),
            )

        # For SQLSubquery, use EXISTS pattern
        if isinstance(source, SQLSubquery):
            inner = source.query if isinstance(source.query, SQLSelect) else None
            if inner:
                inner = self._add_patient_id_correlation_to_exists(inner)
                inner = self._strip_aggregates_for_exists(inner)
                return SQLExists(subquery=SQLSubquery(query=inner))
            return SQLExists(subquery=source)

        # For SQLSelect (query expressions), wrap in EXISTS as subquery
        if isinstance(source, SQLSelect):
            source = self._add_patient_id_correlation_to_exists(source)
            source = self._strip_aggregates_for_exists(source)
            return SQLExists(subquery=SQLSubquery(query=source))

        # For SQLUnion (and INTERSECT/EXCEPT — QA-D4E-002), wrap in EXISTS.
        # A bare set-op source previously fell through to the scalar
        # ``source IS NOT NULL`` default; after the later setop->correlated-
        # EXISTS rewrite that produced the tautology
        # ``EXISTS (...) IS NOT NULL`` (TRUE for every patient, including
        # those with zero matching rows — silent wrong population results).
        # Wrapping here lets the correlation pass emit the plain correlated
        # EXISTS, identical to the union path.
        if isinstance(source, (SQLUnion, SQLIntersect, SQLExcept)):
            # EXISTS (SELECT ... UNION ALL SELECT ...)
            return SQLExists(subquery=SQLSubquery(query=source))

        # If source is a SQLIdentifier (could be a CTE reference), wrap in EXISTS.
        # WP-59: an unquoted `_lt_<alias>` lambda/unnest element identifier (or an
        # element-bound query alias) is a scalar column, NOT a CTE table name.
        if isinstance(source, SQLIdentifier):
            from ._utils import alias_is_bound_to_elements

            if not source.quoted and (
                source.name.startswith("_lt_")
                or alias_is_bound_to_elements(self.context, source.name)
            ):
                return SQLBinaryOp(
                    operator="IS NOT",
                    left=source,
                    right=SQLNull(),
                )
            # Create a correlated EXISTS subquery for the CTE
            # Build correlation WHERE clause for patient context
            # Always correlate on patient_id. During translate_library(),
            # patient_alias is None; fall back to "_pt" which gets fixed up
            # later by replace_qualified_alias in translator.py.
            outer_alias = self._correlation_patient_alias(include_resource_alias=False)
            if self.context.current_patient_id:
                correlation_where = SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                    right=SQLLiteral(value=self.context.current_patient_id),
                )
            else:
                correlation_where = SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[outer_alias, "patient_id"]),
                )

            # Use alias "sub" for the CTE to enable correlation
            cte_name = source.name
            exists_select = SQLSelect(
                columns=[SQLLiteral(value=1)],
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name=cte_name, quoted=True),
                    alias="sub",
                ),
                where=correlation_where,
                # No LIMIT 1 - EXISTS stops at first match anyway
            )
            return SQLExists(subquery=SQLSubquery(query=exists_select))

        # For SQLArray (literal lists), CQL Exists checks for non-null elements.
        # Use list_count (skips nulls) instead of array_length (counts all).
        if isinstance(source, SQLArray):
            return SQLBinaryOp(
                operator=">",
                left=SQLFunctionCall(name="list_count", args=[source]),
                right=SQLLiteral(value=0),
            )

        # For list/array expressions (jsonConcat, list_filter), use array_length > 0
        # Use type checking instead of to_sql() to avoid issues with placeholders
        if isinstance(source, SQLFunctionCall):
            func_name_lower = source.name.lower()
            if func_name_lower in ("jsonconcat", "list_filter", "cqlchildren", "cqldescendants"):
                return SQLBinaryOp(
                    operator=">",
                    left=SQLFunctionCall(name="list_count", args=[source]),
                    right=SQLLiteral(value=0),
                )

        # WP-37: every other list VALUE — `distinct (X)`, `Take`/`Tail`/`Skip`, the list
        # set operations, `flatten`, the expand/collapse family — fell through to the
        # `IS NOT NULL` default, which is TRUE for `[]` and for a list of nulls.
        list_value = self._list_value_of_existence_source(source)
        if list_value is not None:
            return self._list_is_non_empty(list_value)

        # For scalar JSON values (CASE expressions returning single resource), check IS NOT NULL
        if isinstance(source, SQLCase):
            return SQLBinaryOp(
                operator="IS NOT",
                left=source,
                right=SQLNull(),
            )

        # Default: use IS NOT NULL check for scalar values
        return SQLBinaryOp(
            operator="IS NOT",
            left=source,
            right=SQLNull(),
        )

    def _translate_aggregate_expression(self, node: AggregateExpression, boolean_context: bool = False) -> SQLExpression:
        """
        Handle: Sum([1, 2, 3]), GeometricMean(values), Product(values), Count(X)

        Translates aggregate expressions with shape-aware handling:
        - RESOURCE_ROWS: Use array_length for count, list aggregation for others
        - PATIENT_SCALAR/PATIENT_MULTI_VALUE: Apply aggregate function directly
        - UNKNOWN: Fall back to standard aggregate function
        """
        operator_lower = node.operator.lower()

        # Infer source shape to determine the appropriate translation strategy
        source_shape = self._infer_source_shape(node.source)

        # Translate source with LIST context to get all values
        source = self.translate(node.source, usage=ExprUsage.LIST)

        # NOTE (external-review EXP1-013, 2026-11-13): the former
        # GeometricMean/Product special cases lived here as
        # EXP(AVG(LOG(x))) / EXP(SUM(LOG(x))). They were DEAD — the parser's
        # aggregate-token branch (parser.py ~1657) is itself shadowed by the
        # earlier identifier branch, so aggregate names parse as FunctionRefs
        # and lower through the pre-translate hooks (exact GeometricMean UDF /
        # list_aggregate 'product'); no code constructs AggregateExpression
        # with these operators. Had they been reachable they were also WRONG
        # twice over: DuckDB's 1-arg LOG is base-10 (LN is natural), and the
        # registered CQL Log(x, base) macro shadows 1-arg LOG on every
        # register()ed connection (Binder Error). Deleted rather than
        # "fixed"; pinned by TestExternalReviewB15DeadAggregateBranches.

        # Handle different aggregate functions based on source shape
        if operator_lower == "count":
            if source_shape == RowShape.RESOURCE_ROWS:
                # For RESOURCE_ROWS, count using array_length on the list result
                return SQLFunctionCall(
                    name="array_length",
                    args=[source],
                )
            else:
                # For UNKNOWN/PATIENT_SCALAR/PATIENT_MULTI_VALUE, use standard COUNT
                # This handles literal lists and other cases correctly
                func_name = node.operator.upper()
                return SQLFunctionCall(
                    name=func_name,
                    args=[source],
                )

        elif operator_lower in ('sum', 'avg', 'min', 'max'):
            # CQL aggregates operate on lists. When the source is an array literal
            # (e.g., Min({a, b})), use DuckDB's list scalar functions to avoid
            # SQL aggregate functions that are forbidden in WHERE clauses.
            if isinstance(source, SQLArray):
                list_func_map = {
                    'min': 'list_min',
                    'max': 'list_max',
                    'sum': 'list_sum',
                    'avg': 'list_avg',
                }
                # CQL-21 HISTORIAN QA-002: uncertainty-capable (§22.21
                # VARCHAR age/duration) elements compare lexicographically
                # under list_min/list_max — route through interval-aware UDFs.
                if operator_lower in ('min', 'max'):
                    from ._operators import _is_uncertain_between_sql

                    if any(_is_uncertain_between_sql(e) for e in source.elements):
                        return SQLFunctionCall(
                            name='cqlUncertainListMin' if operator_lower == 'min'
                            else 'cqlUncertainListMax',
                            args=[source],
                        )
                return SQLFunctionCall(
                    name=list_func_map[operator_lower],
                    args=[source],
                )
            func_name = operator_lower.upper()
            # When source is a multi-row subquery (e.g., Min(from X return Y)),
            # wrap the aggregate in a scalar subquery so it doesn't leak an
            # SQL aggregate into a WHERE clause.
            inner = source
            if isinstance(inner, SQLSubquery):
                inner = inner.query
            if isinstance(inner, SQLSelect):
                if inner.columns:
                    first_col = inner.columns[0]
                    if not isinstance(first_col, SQLAlias):
                        inner.columns[0] = SQLAlias(expr=first_col, alias="_val")
                        col_ref = SQLIdentifier(name="_val")
                    else:
                        col_ref = SQLIdentifier(name=first_col.alias)
                else:
                    col_ref = SQLIdentifier(name="_val")
                return SQLSubquery(query=SQLSelect(
                    columns=[SQLFunctionCall(name=func_name, args=[col_ref])],
                    from_clause=SQLAlias(
                        expr=SQLSubquery(query=inner),
                        alias="_agg",
                    ),
                ))
            return SQLFunctionCall(
                name=func_name,
                args=[source],
            )

        # Standard aggregate functions (fallback)
        func_name = node.operator.upper()
        return SQLFunctionCall(name=func_name, args=[source])
