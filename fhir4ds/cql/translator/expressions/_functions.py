"""Function reference translation: built-in CQL functions and aggregation."""
from __future__ import annotations

import datetime
import json
import logging
import re as _re
from decimal import Decimal, InvalidOperation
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
    SingletonExpression,
    SkipExpression,
    TakeExpression,
    TimeLiteral,
    TupleElement,
    TupleExpression,
    UnaryExpression,
)
from ...translator.context import ExprUsage, RowShape, DefinitionMeta
from ...translator.function_inliner import ParameterPlaceholder
from ...translator.overload_call import choose_call_overload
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
    SQLLambda2,
    _is_null_expression,
)
from ...translator.expressions._utils import (
    BINARY_OPERATOR_MAP,
    UNARY_OPERATOR_MAP,
    JSON_LIST_SOURCE_FUNCS,
    _coerce_json_list_source,
    _coerce_query_rows_to_list,
    _expand_point_element_sql_type,
    _is_list_returning_sql,
    _contains_sql_subquery,
    _ensure_scalar_body,
    escape_fhirpath_string_literal,
    _get_qicore_extension_fhirpath,
    is_included_library_property,
    names_library_definition,
    _resolve_library_code_constant,
    identifier_binds_a_query_alias,
)
from ...translator.expressions._operators import (
    _ensure_parse_quantity,
    _infer_static_numeric_type,
    _is_patient_id_correlation,
    _power_target_sql_type,
    _sql_double_power,
    _is_quantity_expression,
    _is_ratio_expression,
    _static_numeric_value,
    _static_type_supports_string_conversion,
)
from ...errors import TranslationError

#: The UDF whose presence marks a connection that went through `fhir4ds.register`
#: (the unknown-function check applies only there).
_REGISTERED_CONNECTION_MARKER = "fhirpath_text"

#: An ``expand`` past this many points is refused at translation (CQL §9.10
#: Expand): it is the engines' documented cap (``max_items`` in
#: ``duckdb/udf/interval.py``, ``MAX_EXPAND_POINTS`` in the C++ extension).
EXPAND_MAX_POINTS = 10_000

#: Seconds in the LARGEST calendar unit of each temporal precision rank
#: (year, month, day, hour, minute, second, millisecond): dividing a span by
#: it gives a LOWER bound on the number of default-unit points in the span.
_UNIT_MAX_SECONDS = {
    1: 366 * 86400, 2: 31 * 86400, 3: 86400, 4: 3600, 5: 60, 6: 1, 7: 0.001,
}

_TEMPORAL_OFFSET_SUFFIX_RE = _re.compile(r"(?:Z|[+-]\d{2}:\d{2})$")


def _temporal_text_moment(text: str) -> Optional[tuple[datetime.datetime, bool]]:
    """``(moment, is_time)`` for a CQL Date/DateTime/Time literal TEXT: the first
    instant of the value at its written precision (the missing finer components
    are zero) and whether it is a Time; None when the text is neither."""
    is_time = text.startswith("T")
    body = _TEMPORAL_OFFSET_SUFFIX_RE.sub("", text[1:] if is_time else text)
    if is_time:
        date_fields: list[str] = []
        time_fields = body.split(":")
    else:
        date_text, _, time_text = body.partition("T")
        date_fields = date_text.split("-")
        time_fields = time_text.split(":") if time_text else []
    # A Time has no date fields at all (its moment is on 0001-01-01).
    if len(date_fields) > (0 if is_time else 3) or len(time_fields) > 3:
        return None
    try:
        seconds_text = time_fields[2] if len(time_fields) == 3 else "0"
        whole_seconds, _, fraction = seconds_text.partition(".")
        moment = datetime.datetime(
            int(date_fields[0]) if date_fields else 1,
            int(date_fields[1]) if len(date_fields) > 1 else 1,
            int(date_fields[2]) if len(date_fields) > 2 else 1,
            int(time_fields[0]) if time_fields else 0,
            int(time_fields[1]) if len(time_fields) > 1 else 0,
            int(whole_seconds),
            int(fraction[:6].ljust(6, "0")) if fraction else 0,
        )
    except ValueError:
        return None
    return moment, is_time


def _static_temporal_point_count(low_text: str, high_text: str, unit_rank: int) -> Optional[int]:
    """A LOWER bound on the points of a temporal interval at ``unit_rank``, or None."""
    low = _temporal_text_moment(low_text)
    high = _temporal_text_moment(high_text)
    if low is None or high is None or low[1] != high[1]:
        return None
    span = (high[0] - low[0]).total_seconds()
    if span < 0:
        return 0
    # `//` on binary64 loses one unit to float drift (10 s // 0.001 s is
    # 9999.999...): the tolerance keeps the count a LOWER bound that does not
    # under-count a boundary case (10001 points must be past the cap).
    return int(span / _UNIT_MAX_SECONDS[unit_rank] + 1e-9) + 1


def _static_decimal_point_count(low_text: str, high_text: str) -> Optional[int]:
    """The points of a Decimal interval at the type's step (10^-8), or None."""
    try:
        low = Decimal(low_text)
        high = Decimal(high_text)
    except InvalidOperation:
        return None
    return int((high - low) * Decimal(10) ** 8) + 1


def _expand_cap_error(interval_text: str, count: int) -> str:
    return (
        f"expand of {interval_text} without `per` would produce about {count} points at "
        f"the point type's default unit, past the engine cap of {EXPAND_MAX_POINTS} "
        "points; an expansion is refused, never truncated. Pass a `per` "
        "(e.g. `per 1 year`, `per 100`) or narrow the interval."
    )


def _bound_decimal_text(bound: Any) -> str:
    """The AUTHORED text of a static Integer / Long / Decimal bound."""
    return str(getattr(bound, "raw_str", None) or bound.value)


def _is_decimal_point_interval(numeric_types: list) -> bool:
    """Both bounds are static numbers and at least one is a Decimal: the
    interval's point type is Decimal (CQL 1.5 §Interval constructor, Integer
    promotes to Decimal)."""
    return all(bound_type in ("Integer", "Long", "Decimal") for bound_type in numeric_types) and (
        "Decimal" in numeric_types
    )


def _interval_cql_text(interval_ast: Any) -> str:
    low = _bound_cql_text(interval_ast.low)
    high = _bound_cql_text(interval_ast.high)
    low_bracket = "[" if interval_ast.low_closed else "("
    high_bracket = "]" if interval_ast.high_closed else ")"
    return f"Interval{low_bracket}{low}, {high}{high_bracket}"


def _bound_cql_text(bound: Any) -> str:
    """A bound of the refusal message: the authored text of a literal, a
    negated literal (``FunctionCall`` ``negate``) or a ``Decimal`` literal
    that prints through a float; ``?`` for anything else."""
    if isinstance(bound, UnaryExpression) and bound.operator in {"+", "-"} and _static_numeric_value(bound) is not None:
        inner = _bound_cql_text(bound.operand)
        return f"{bound.operator}{inner}"
    value = _static_numeric_value(bound)
    if value is None:
        return "?"
    raw = getattr(bound, "raw_str", None)
    if raw:
        return str(raw)
    return str(int(value)) if float(value).is_integer() else str(value)


if TYPE_CHECKING:
    from ...translator.context import SQLTranslationContext

logger = logging.getLogger(__name__)

_UNCERTAIN_NUMERIC_HELPERS = {
    "cqlDurationBetween",
    "cqlDifferenceBetween",
    "cqlUncertainAdd",
    "cqlUncertainSubtract",
    "cqlUncertainMultiply",
}

# CQL §Coalesce (FHIR4-44): the signature list is CLOSED and asymmetric —
# identical in CQL 1.5 (cql.hl7.org/2019May/09-b-cqlreference.html §4.1) and
# the current 2.0 Appendix B:
#
#     Coalesce<T>(argument1 T, argument2 T) T
#     Coalesce<T>(argument1 T, argument2 T, argument3 T) T
#     Coalesce<T>(argument1 T, argument2 T, argument3 T, argument4 T) T
#     Coalesce<T>(argument1 T, ..., argument5 T) T
#     Coalesce<T>(arguments List<T>) T            // unbounded, list only
#
# The spec's own example spells out the consequence —
# ``define CoalesceError: Coalesce(null, 15, null, null, null, null)
#   // more than 5 inputs must be represented as list`` — and the official
# fixture CqlNullologicalOperatorsTest.xml::CoalesceMoreThanFiveArgs marks
# that call invalid="semantic". A sixth SCALAR argument therefore matches no
# overload. This supersedes the CQL-08 (2026-08-20) "variadic with no upper
# bound" reading; the List<T> overload remains unbounded. Lockstep: the public
# UDF carries the same cap (`udf/logical.py::_COALESCE_MAX_SCALAR_ARITY`).
_COALESCE_MAX_SCALAR_ARITY = 5


def _validate_coalesce_scalar_arity(count: int) -> None:
    """Reject a Coalesce invocation with more than five SCALAR arguments.

    Call this with the AUTHORED CQL argument count, never with the SQL
    COALESCE argument count: one list argument that expands to six SQL
    arguments is the List<T> overload and stays legal.
    """
    if count > _COALESCE_MAX_SCALAR_ARITY:
        raise TranslationError(
            f"Coalesce has no scalar overload with more than 5 inputs "
            f"(got {count}): CQL §Coalesce defines 2..5 scalar arguments plus "
            "a single List<T> argument — represent more than 5 inputs as a "
            "list, e.g. Coalesce({ ... })"
        )


# FHIR4-69: CQL 1.5 §5.5.1 implicit ``T -> List<T>`` promotion source types.
# An aggregate function's signatures are all ``List<T>`` (Appendix B
# §Count/§Sum/§Avg/§Min/§Max), so when the operand is statically ONE value of
# one of these SCALAR types the promotion makes it the one-element list
# ``{ x }`` and the aggregate is the SINGLETON case:
#
#     Count(x)            -> 0 when x is null, else 1
#     Sum/Min/Max/Avg(x)  -> x itself (null when x is null)
#
# Deliberately excludes every non-scalar / multi-valued / unknown shape:
# List<…>, Interval<…>, Tuple { … }, Any (forward references and
# uninferrable types), and resource types. See
# ``_static_scalar_aggregate_define_type`` for the whole gate.
_STATIC_SCALAR_AGGREGATE_CQL_TYPES = frozenset({
    "Boolean", "Integer", "Decimal", "String",
    "Date", "DateTime", "Time", "Quantity",
})

# CQL-10 HISTORIAN QA-002: statically-known operand types that are NEVER
# valid for the CQL 1.5 §16 arithmetic operator family (no String/Boolean
# overload exists and Table 9-E defines no implicit String/Boolean ->
# numeric conversion). Validation is conservative: it only rejects types
# that are definitely incompatible; unknown/dynamic ("Any") operands pass
# through to the runtime null semantics.
_ARITHMETIC_FN_STATIC_REJECTED_TYPES = {"String", "Boolean"}

# CQL 1.5 §16: Abs has a Quantity overload, but Ceiling/Floor/Exp/Ln/Log and
# High/LowBoundary do not (the reference engine raises
# InvalidOperatorArgument for Quantity inputs to these). CQL-10 EXPLORER
# QA-002: statically-known Quantity operands must fail at translation time
# instead of silently nulling at execution.
_ARITHMETIC_FN_QUANTITY_REJECTED = {
    "ceiling", "floor", "exp", "ln", "log", "highboundary", "lowboundary",
}

# Per-function argument slots: True = value slot (String/Boolean rejected);
# the boundary precision slot must additionally be Integer.
_ARITHMETIC_FN_STATIC_GUARDS = {
    "abs": (True,),
    "ceiling": (True,),
    "floor": (True,),
    "exp": (True,),
    "ln": (True,),
    "log": (True, True),
    "highboundary": (True, "Integer"),
    "lowboundary": (True, "Integer"),
}


def _casts_from_uncertain_numeric(expr: SQLExpression) -> bool:
    """Return true for scalar-or-interval helpers used in numeric contexts."""
    while isinstance(expr, SQLCast):
        expr = expr.expression
    if (
        isinstance(expr, SQLFunctionCall)
        and expr.name.upper() in ("TRUNC", "TRUNCATE", "ROUND", "FLOOR", "CEIL", "CEILING", "ABS")
        and expr.args
    ):
        return _casts_from_uncertain_numeric(expr.args[0])
    return isinstance(expr, SQLFunctionCall) and expr.name in _UNCERTAIN_NUMERIC_HELPERS


def _numeric_arg_for_uncertain_helper(expr: SQLExpression) -> SQLExpression:
    if _casts_from_uncertain_numeric(expr):
        return SQLCast(expression=expr, target_type="DOUBLE", try_cast=True)
    return expr


def _selects_from_bare_retrieve(node: Any) -> bool:
    """Whether the aggregate pre-strategy defers a singleton retrieve selector."""
    selectors = {"first", "last", "singletonfrom"}
    if isinstance(node, FunctionRef):
        return (
            node.name.rsplit(".", 1)[-1].lower() in selectors
            and bool(node.arguments)
            and isinstance(node.arguments[0], Retrieve)
            and not isinstance(node.arguments[0], Query)
        )
    return (
        isinstance(node, MethodInvocation)
        and not node.arguments
        and node.method.lower() in selectors
        and isinstance(node.source, Retrieve)
        and not isinstance(node.source, Query)
    )


def _static_datetime_component_type(node: Any) -> Optional[str]:
    def _normalize_type_name(name: Optional[str]) -> Optional[str]:
        if name is None:
            return None
        return name.split(".")[-1]

    if isinstance(node, Literal):
        if isinstance(node.value, bool):
            return "Boolean"
        return _normalize_type_name(getattr(node, "type", None))
    if isinstance(node, Quantity):
        return "Quantity"
    if isinstance(node, DateTimeLiteral):
        return "Time" if str(node.value).startswith("T") else "DateTime"
    if isinstance(node, DateComponent):
        return "Decimal" if node.component.lower() == "timezoneoffset" else "Integer"
    if isinstance(node, UnaryExpression) and node.operator in {"+", "-"}:
        return _static_datetime_component_type(node.operand)
    if isinstance(node, UnaryExpression) and node.operator.lower() == "not":
        return "Boolean"
    if isinstance(node, BinaryExpression) and node.operator == "as":
        type_spec = getattr(node, "right", None)
        if isinstance(type_spec, NamedTypeSpecifier):
            return _normalize_type_name(type_spec.name)
    if isinstance(node, BinaryExpression):
        op_lower = node.operator.lower()
        if op_lower in {
            "=",
            "!=",
            "<>",
            "<",
            "<=",
            ">",
            ">=",
            "~",
            "!~",
            "and",
            "or",
            "xor",
            "implies",
            "in",
            "contains",
            "included in",
            "includes",
            "properly includes",
            "properly included in",
        }:
            return "Boolean"
        left_type = _static_datetime_component_type(node.left)
        right_type = _static_datetime_component_type(node.right)
        if left_type is None or right_type is None:
            return None
        if node.operator == "&" or (node.operator == "+" and left_type == right_type == "String"):
            return "String"
        if node.operator == "div" and left_type == right_type == "Integer":
            return "Integer"
        if node.operator == "mod" and left_type == right_type == "Integer":
            return "Integer"
        if node.operator in {"+", "-", "*"} and left_type == right_type == "Integer":
            return "Integer"
        if node.operator in {"+", "-", "*", "/", "^", "div", "mod"} and "Decimal" in {left_type, right_type}:
            return "Decimal"
    if isinstance(node, FunctionRef):
        function_type = {
            "tointeger": "Integer",
            "tolong": "Long",
            "todecimal": "Decimal",
            "tostring": "String",
            "toboolean": "Boolean",
            "todate": "Date",
            "todatetime": "DateTime",
            "totime": "Time",
            "toquantity": "Quantity",
            "toratio": "Ratio",
            "date": "Date",
            "datetime": "DateTime",
            "time": "Time",
        }.get(node.name.lower())
        return function_type
    return None


def _reject_non_integer_temporal_components(name: str, arg_nodes: list[Any]) -> None:
    if name == "Date":
        component_nodes = arg_nodes
    elif name == "DateTime":
        component_nodes = arg_nodes[:7]
    elif name == "Time" and len(arg_nodes) >= 2:
        component_nodes = arg_nodes[:4]
    else:
        return
    for node in component_nodes:
        static_type = _static_datetime_component_type(node)
        if static_type is not None and static_type != "Integer":
            raise ValueError(f"{name} constructor components must be Integer values")
    if name == "DateTime" and len(arg_nodes) > 7:
        static_type = _static_datetime_component_type(arg_nodes[7])
        if static_type is not None and static_type not in {"Integer", "Decimal"}:
            raise ValueError("DateTime timezoneOffset must be a Decimal value")

from ...translator.component_codes import get_code_to_column_mapping
from ...translator.fhirpath_builder import (
    build_coding_exists_expr,
    build_where_return_expr,
    FHIRPathBuilder,
)

# FHIR R4 primitive type names (used in choice-type casts like
# `O.effective as dateTime`) mapped to their CQL 1.5 spellings, so
# spec overload sets keyed on CQL type names accept FHIR casts.
_FHIR_TO_CQL_TYPE_NAMES = {
    "boolean": "Boolean",
    "integer": "Integer",
    "long": "Long",
    "decimal": "Decimal",
    "quantity": "Quantity",
    "string": "String",
    "uri": "String",
    "url": "String",
    "code": "Code",
    "datetime": "DateTime",
    "instant": "DateTime",
    "date": "Date",
    "time": "Time",
}


def _list_element_is_quantity(cql_type: str) -> bool:
    """True for a list of Quantity in either type spelling (FHIR4-108).

    The definition metadata keeps the authored spelling, so the same element type
    arrives as ``List<Quantity>`` or as ``List<FHIR.Quantity>``; a model prefix is
    not part of the element type.
    """
    if not (cql_type.startswith("List<") and cql_type.endswith(">")):
        return False
    element = cql_type[5:-1].strip()
    return element.rsplit(".", 1)[-1].lower() == "quantity"


#: DuckDB element cast for a CQL numeric list element type, widest first
#: (FHIR4-114). Mirrors ``_utils._list_element_sql_type``'s numeric rows.
_NUMERIC_LIST_ELEMENT_SQL = (
    ("Decimal", "DECIMAL(38, 8)"),
    ("Long", "BIGINT"),
    ("Integer", "INTEGER"),
)

#: The CQL 1.5 §22.21 age operators, by unit.
_AGE_UNITS = ("years", "months", "weeks", "days", "hours", "minutes", "seconds")

#: ``CalculateAgeIn*`` operators: lower-case name -> (CQL spelling, number of
#: arguments, the ``AgeIn*`` operator that ages the patient in context).
#: Neither is registered — a call with the right number of arguments passes
#: through to the UDF — so the arity is checked where the call is translated
#: (WP-29).
_CALCULATE_AGE_OPERATORS: dict[str, tuple[str, int, str]] = {
    **{
        f"calculateagein{unit}": (f"CalculateAgeIn{unit.title()}", 1, f"AgeIn{unit.title()}")
        for unit in _AGE_UNITS
    },
    **{
        f"calculateagein{unit}at": (
            f"CalculateAgeIn{unit.title()}At",
            2,
            f"AgeIn{unit.title()}At",
        )
        for unit in _AGE_UNITS
    },
}


class FunctionsMixin:
    """Mixin providing function reference, exists, and age translations."""

    def _translate_structural_traversal_arg(self, node: Any) -> SQLExpression:
        """Translate Children()/Descendants() inputs with static primitive tags."""
        if isinstance(node, TupleExpression):
            args: list[SQLExpression] = []
            for elem in node.elements:
                args.append(SQLLiteral(value=elem.name))
                args.append(self._translate_structural_traversal_value(elem.type))
            return SQLFunctionCall(name="json_object", args=args)
        if isinstance(node, ListExpression):
            return self._translate_structural_traversal_value(node)
        return self.translate(node, usage=ExprUsage.SCALAR)

    def _translate_structural_traversal_value(self, node: Any) -> SQLExpression:
        if isinstance(node, TupleExpression):
            return self._translate_structural_traversal_arg(node)
        if isinstance(node, ListExpression):
            # Serialize nested list literals as JSON so heterogeneous or
            # nested arrays stay executable (a SQL array like [1, [2, 3]]
            # cannot be typed by DuckDB).  CQL 1.5 §Children/§Descendants:
            # a list source invokes the operator on each element and
            # flattens; json_array preserves that structure for the UDF.
            return SQLFunctionCall(
                name="json_array",
                args=[
                    self._translate_structural_traversal_value(element)
                    for element in node.elements
                ],
            )
        static_type = self._static_structural_type_name(node)
        if static_type in {"Long", "Date", "DateTime", "Time"}:
            return SQLFunctionCall(
                name="json_object",
                args=[
                    SQLLiteral(value="__fhir4ds_cql_type"),
                    SQLLiteral(value=static_type),
                    SQLLiteral(value="value"),
                    self.translate(node, usage=ExprUsage.SCALAR),
                ],
            )
        return self.translate(node, usage=ExprUsage.SCALAR)

    @staticmethod
    def _is_list_typed_ast(node) -> bool:
        """Check if a CQL AST node is typed as a list (e.g., ``null as List<Any>``)."""
        from ...parser.ast_nodes import BinaryExpression
        # ``null as List<X>`` parses as BinaryExpression(operator='as', right=TypeSpecifier)
        if isinstance(node, BinaryExpression) and getattr(node, 'operator', '') == 'as':
            ts = getattr(node, 'right', None)
            if ts is not None:
                ts_str = str(ts).lower()
                if 'list' in ts_str:
                    return True
        return False

    @staticmethod
    def _type_spec_name(type_spec) -> Optional[str]:
        """Return a compact CQL type name from a parsed type specifier.

        FHIR choice-type casts use FHIR primitive names (``as dateTime``,
        ``as instant``); CQL aggregate/comparison type families use the CQL
        spellings (DateTime, Date, Time, ...). Canonicalize so spec overloads
        keyed on CQL names accept FHIR choice-cast type specifiers
        (CQL-20 SKEPTIC QA-003).
        """
        if type_spec is None:
            return None
        if hasattr(type_spec, "name"):
            bare = str(type_spec.name).split(".")[-1]
            return _FHIR_TO_CQL_TYPE_NAMES.get(bare.lower(), bare)
        if hasattr(type_spec, "element_type"):
            return FunctionsMixin._type_spec_name(type_spec.element_type)
        text = str(type_spec)
        for known in (
            "Boolean", "Integer", "Long", "Decimal", "Quantity", "String",
            "DateTime", "Date", "Time", "Code", "Concept", "Interval", "Tuple",
        ):
            if known.lower() in text.lower():
                return known
        return None

    def _static_list_element_types(self, node) -> Optional[set[str]]:
        """Infer static element types for simple list expressions and aliases.

        This intentionally stays conservative: unknown dynamic sources return
        None and remain runtime-checked by the existing SQL/helper surfaces.
        """
        from ...parser.ast_nodes import BinaryExpression as ASTBinaryExpression, UnaryExpression as ASTUnaryExpression

        # CQL-20 HISTORIAN QA-002: boolean-result operators are statically
        # typed so aggregates reject them at translation (CQL 1.5 Appendix B
        # typed overloads) instead of leaking engine binder errors.
        _BOOLEAN_UNARY = {"is null", "is not null", "is true", "is false", "not"}
        _BOOLEAN_BINARY = {"and", "or", "xor", "=", "!=", "<>", "<", "<=", ">", ">=", "in", "is", "like"}

        def _from_cql_type(cql_type: str | None) -> Optional[set[str]]:
            if not cql_type:
                return None
            text = str(cql_type)
            if text.startswith("List<") and text.endswith(">"):
                inner = text[5:-1].split(".")[-1]
                # CQL-20 SKEPTIC QA-003: FHIR choice-cast element names
                # (dateTime/instant/...) canonicalize to CQL spellings.
                return {_FHIR_TO_CQL_TYPE_NAMES.get(inner.lower(), inner)}
            return None

        def _function_return_type(func: FunctionRef) -> Optional[str]:
            name = (func.name or "").lower()
            # `maximum T` / `minimum T` carry their result type as the
            # type-specifier argument (System.Integer/Long/Decimal...).
            if name in ("maximum", "minimum") and func.arguments:
                first = func.arguments[0]
                if isinstance(first, NamedTypeSpecifier):
                    return str(first.name).split(".")[-1]
                if isinstance(first, Identifier):
                    bare = str(first.name).split(".")[-1]
                    if bare in ("Integer", "Long", "Decimal", "Quantity"):
                        return bare
            conversion_returns = {
                "toboolean": "Boolean",
                "tointeger": "Integer",
                "tolong": "Long",
                "todecimal": "Decimal",
                "todate": "Date",
                "todatetime": "DateTime",
                "totime": "Time",
                "toquantity": "Quantity",
                "toconcept": "Concept",
                "tostring": "String",
                # FHIR4-135: ToChars(String) List<String> - characters in order,
                # duplicates kept (reference-engine operator; see the macro body
                # in duckdb/macros/conversion.py).
                "tochars": "List<String>",
                "quantitytostring": "String",
                "ratiotostring": "String",
                "date": "Date",
                "datetime": "DateTime",
                "time": "Time",
                "quantity": "Quantity",
                # FHIR4-94: a converter with no declared return type is how
                # mistyping creeps in downstream; ConvertQuantity is a Quantity.
                "convertquantity": "Quantity",
            }
            if name in conversion_returns:
                return conversion_returns[name]
            if name.startswith("convertsto") or name in {"canconvertquantity"}:
                return "Boolean"
            scalar_returns = {
                "count": "Integer",
                "length": "Integer",
                "precision": "Integer",
                "abs": None,
                "ceiling": "Integer",
                "floor": "Integer",
                "round": "Decimal",
                "sqrt": "Decimal",
                "ln": "Decimal",
                "exp": "Decimal",
                "log": "Decimal",
                "power": "Decimal",
            }
            if name in scalar_returns:
                return scalar_returns[name]
            return None

        def _element_type(element) -> Optional[str]:
            if isinstance(element, Literal):
                if element.value is None:
                    return "Null"
                if element.type:
                    return str(element.type).split(".")[-1]
                if isinstance(element.value, bool):
                    return "Boolean"
                if isinstance(element.value, int):
                    return "Integer"
                if isinstance(element.value, float):
                    return "Decimal"
                if isinstance(element.value, str):
                    return "String"
                return None
            if isinstance(element, ListExpression):
                return "List"
            if isinstance(element, TupleExpression):
                return "Tuple"
            if isinstance(element, Interval):
                return "Interval"
            if isinstance(element, InstanceExpression):
                return str(element.type).split(".")[-1]
            if isinstance(element, Quantity):
                return "Quantity"
            if isinstance(element, TimeLiteral):
                return "Time"
            if isinstance(element, DateTimeLiteral):
                value = str(element.value)
                return "DateTime" if "T" in value else "Date"
            if isinstance(element, FunctionRef):
                return _function_return_type(element)
            if isinstance(element, ASTBinaryExpression) and getattr(element, "operator", "") == "as":
                right = getattr(element, "right", None)
                left = getattr(element, "left", None)
                target_name = self._type_spec_name(right)
                if isinstance(left, Literal) and left.value is None:
                    return target_name or "Null"
                if target_name == "Any":
                    return _element_type(left)
                return target_name or _element_type(left)
            if isinstance(element, ASTUnaryExpression):
                # CQL-20 HISTORIAN QA-002: null/boolean checks are Boolean.
                op = (element.operator or "").strip().lower()
                if op in _BOOLEAN_UNARY:
                    return "Boolean"
                # CQL-20 EXPLORER QA-001: signed numerics (-100000000000.03)
                # keep their numeric element type so the exact shifted
                # statistical lowering still applies.
                if op in ("-", "+"):
                    inner = _element_type(getattr(element, "operand", None))
                    if inner in ("Integer", "Long", "Decimal", "Null"):
                        return inner
                return None
            if isinstance(element, ASTBinaryExpression):
                op = (element.operator or "").strip().lower()
                if op in _BOOLEAN_BINARY:
                    return "Boolean"
                # CQL-20 HISTORIAN QA-001: arithmetic result types (CQL 1.5
                # §Arithmetic Operators: Integer/Long/Decimal promotion,
                # division always Decimal) enable the exact-typed aggregate
                # lowering for dynamically derived numeric elements.
                if op in ("+", "-", "*", "/", "^", "mod", "div"):
                    # Conservative promotion inference: every operand must
                    # have a known numeric type, EXCEPT a plain Identifier
                    # (query/lambda alias with runtime type), where the
                    # other side's type governs promotion. Unknown function
                    # calls (e.g. `all(...) + 1`) must stay None — treating
                    # them as numeric misroutes struct-valued elements into
                    # the numeric list_aggregate lowering (CMS128 CMD).
                    from ...parser.ast_nodes import Identifier as _Ident
                    operand_types: set[str] = set()
                    for side in (element.left, element.right):
                        if side is None:
                            return None
                        side_type = _element_type(side)
                        if side_type is None:
                            if not isinstance(side, _Ident):
                                return None
                            continue  # open-typed alias: rely on the other side
                        operand_types.add(side_type)
                    if not operand_types or not operand_types <= {"Integer", "Long", "Decimal"}:
                        return None
                    if op == "/":
                        return "Decimal"
                    if "Decimal" in operand_types:
                        return "Decimal"
                    if "Long" in operand_types:
                        return "Long"
                    return "Integer"
                return None
            return None

        if isinstance(node, Identifier):
            meta = self.context.definition_meta.get(node.name)
            inferred = _from_cql_type(str(getattr(meta, "cql_type", "") or ""))
            if inferred:
                return inferred
            symbol = self.context.lookup_symbol(node.name)
            symbol_expr = getattr(symbol, "ast_expr", None) if symbol else None
            if symbol_expr is not None and symbol_expr is not node:
                return self._static_list_element_types(symbol_expr)
            definition_ast = getattr(self.context, "_definition_cql_asts", {}).get(node.name)
            if definition_ast is not None and definition_ast is not node:
                return self._static_list_element_types(definition_ast)

        if is_included_library_property(node, self.context):
            _inc_prefixed = f"{node.source.name}.{node.path}"
            meta = self.context.definition_meta.get(_inc_prefixed)
            inferred = _from_cql_type(str(getattr(meta, "cql_type", "") or ""))
            if inferred:
                return inferred
            _inc_def_ast = self._included_define_cql_ast(node)
            if _inc_def_ast is not None and _inc_def_ast is not node:
                return self._static_list_element_types(_inc_def_ast)

        if isinstance(node, ASTBinaryExpression) and getattr(node, "operator", "") == "as":
            right = getattr(node, "right", None)
            if hasattr(right, "element_type"):
                element_name = self._type_spec_name(right.element_type)
                return {element_name} if element_name else None
            if isinstance(getattr(node, "left", None), Literal) and node.left.value is None:
                type_name = self._type_spec_name(right)
                return {type_name} if type_name else {"Null"}
            return self._static_list_element_types(getattr(node, "left", None))

        if isinstance(node, Query):
            sources = node.source if isinstance(node.source, list) else [node.source]
            alias_types: dict[str, Optional[set[str]]] = {}
            source_expr_types: list[Optional[set[str]]] = []
            for source in sources:
                if isinstance(source, QuerySource):
                    source_types = self._static_list_element_types(source.expression)
                    source_expr_types.append(source_types)
                    if source.alias:
                        alias_types[source.alias] = source_types

            if node.return_clause is not None:
                returned = node.return_clause.expression
                if isinstance(returned, AliasRef):
                    return alias_types.get(returned.name)
                if isinstance(returned, Identifier) and returned.name in alias_types:
                    return alias_types.get(returned.name)
                returned_type = _element_type(returned)
                if returned_type:
                    return {returned_type}

                # WP-50 (FHIR4-131 residual): the return expression is a NAVIGATION the
                # local `_element_type` cannot read (`O.valueQuantity.value`). The sibling
                # DEFINE of this query IS typed, by the library's own inference, which walks
                # the FHIR schema — so ask that. Deliberately narrow on both axes:
                #   * only a navigation `Property` return: an arithmetic return
                #     (`days between ... + 1`, CMS128 CumulativeMedicationDuration) keeps
                #     the None the CQL-20 guard gives it on purpose;
                #   * only a NUMERIC element type, the one route this feeds (the numeric
                #     aggregate lowering); a wider answer re-routes lowering far from the
                #     edit (CMS128 47/47 -> 46/47, CQL-20 HISTORIAN).
                from ...parser.ast_nodes import Property as _NavProperty
                from ..type_map import infer_cql_type_compat

                if not isinstance(returned, _NavProperty):
                    return None
                inferred = _from_cql_type(infer_cql_type_compat(self.context, node))
                if inferred and inferred <= {"Integer", "Long", "Decimal"}:
                    return inferred
                return None

            if len(source_expr_types) == 1:
                return source_expr_types[0]
            return None

        if not isinstance(node, ListExpression):
            # CQL-20 HISTORIAN QA-002: single non-list expressions with a
            # statically inferable scalar type (Boolean checks, arithmetic)
            # contribute that element type so aggregate operand validation
            # sees dynamic operands, not only list literals.
            scalar_type = _element_type(node)
            if scalar_type and scalar_type not in ("List", "Tuple", "Interval"):
                return {scalar_type}
            return None

        types: set[str] = set()
        for element in node.elements:
            element_type = _element_type(element)
            if element_type:
                types.add(element_type)
                continue
            return None
        return types

    def _validate_static_aggregate_argument(
        self, name: str, arg, element_types: Optional[set[str]] = None,
    ) -> None:
        """Fail fast for statically invalid CQL aggregate list element types.

        *element_types* lets a caller supply the element type directly instead
        of inferring it from a list source — FHIR4-69 uses it for the implicit
        ``T -> List<T>`` promotion of a statically scalar operand, so the
        Appendix B element-type rules are applied to the promoted ``List<T>``
        (``Sum('abc')`` stays a translation error instead of becoming an
        identity).
        """
        lower = name.lower()
        if element_types is None:
            element_types = self._static_list_element_types(arg)
        if not element_types:
            return

        concrete = {t for t in element_types if t not in {"Null", "Any", "None"}}
        if not concrete:
            return

        numeric = self._NUMERIC_ELEMENT_TYPES
        numeric_or_quantity = numeric | {"Quantity"}

        if lower in {"alltrue", "anytrue", "allfalse", "anyfalse"}:
            if not concrete <= {"Boolean"}:
                raise TranslationError(f"{name} requires List<Boolean> source")
            return

        if lower == "geometricmean":
            if not concrete <= numeric:
                raise TranslationError(f"{name} requires List<Decimal> source")
            return

        if lower in {"avg", "median", "stddev", "stddevpop", "populationstddev", "variance", "populationvariance"}:
            if not (concrete <= numeric or concrete == {"Quantity"}):
                raise TranslationError(f"{name} requires List<Decimal> or List<Quantity> source")
            return

        if lower in {"sum", "product"}:
            if not (concrete <= numeric or concrete == {"Quantity"}):
                raise TranslationError(f"{name} requires numeric or Quantity list source")
            return

        if lower in {"min", "max"}:
            supported = numeric_or_quantity | {"Date", "DateTime", "Time", "String"}
            if not concrete <= supported:
                raise TranslationError(f"{name} does not support List<{', '.join(sorted(concrete))}> source")

    def _static_scalar_aggregate_define_type(self, name: str) -> Optional[str]:
        """Return the scalar CQL type when a DEFINE holds ONE value per patient.

        FHIR4-69: the aggregate signatures are all ``List<T>``, so a
        statically NON-list operand reaches them through the CQL 1.5 §5.5.1
        implicit ``T -> List<T>`` promotion, which yields the one-element list
        ``{ x }``. Every aggregate over it is therefore the SINGLETON case (see
        ``_translate_aggregate_pre``) — and must NEVER be lowered as a SQL row
        aggregate over the patient rows.

        The gate is deliberately narrow and positive — it claims an operand
        ONLY when the one-element promotion is provable:

        * the definition's metadata ``cql_type`` is a primitive SCALAR type
          (``_STATIC_SCALAR_AGGREGATE_CQL_TYPES``) — never ``List<…>``,
          ``Interval<…>``, ``Tuple { … }``, ``Any`` (forward references and
          uninferrable types) or a resource type;
        * the CTE stores that value in its ``value`` column, i.e. it is neither
          resource-backed (``has_resource``) nor a stored whole-list value
          (``stores_list_value``) — both shapes have their own lowering earlier
          in ``_translate_aggregate_pre`` and their row-aggregate handling is
          load-bearing for both corpora;
        * the row shape is one-row-per-patient (``PATIENT_SCALAR``), or the
          inference ABSTAINED (``UNKNOWN`` — e.g. ``define "Nul": (null as
          Integer)`` still emits a ``_patients``-joined one-row CTE).

        Everything else — property paths, retrieves, query sources, element-rows
        and multi-row defines, ``distinct`` arguments, JSON-array text functions,
        unknown types — returns ``None``. A binder error is loud; a silently
        wrong value is not.
        """
        meta = self.context.definition_meta.get(name)
        if meta is None:
            return None
        if getattr(meta, "has_resource", False):
            return None
        if getattr(meta, "stores_list_value", False):
            return None
        if getattr(meta, "shape", None) not in (RowShape.PATIENT_SCALAR, RowShape.UNKNOWN):
            return None
        cql_type = str(getattr(meta, "cql_type", "") or "")
        if cql_type not in _STATIC_SCALAR_AGGREGATE_CQL_TYPES:
            return None
        return cql_type

    def _static_scalar_aggregate_literal_type(self, node) -> Optional[str]:
        """Return the scalar CQL type of a LITERAL operand, else ``None``.

        FHIR4-69 companion to ``_static_scalar_aggregate_define_type``: a
        literal is unambiguously ONE value, so the §5.5.1 ``T -> List<T>``
        promotion always yields exactly ``{ x }``. Only the SCALAR literal
        forms are claimed — ``7``, ``'a'``, ``true``, ``@2024-01-01``,
        ``@T12:00``, ``5 'mg'`` and the typeless ``null`` literal (declared as
        ``"Null"`` so ``Count(null)`` can answer 0).

        Collections (``ListExpression``), intervals, tuples and instances are
        never literals of this kind and are not claimed; a ``Literal`` carrying
        a list/tuple/dict value is rejected defensively.
        """
        if isinstance(node, Literal):
            value = getattr(node, "value", None)
            if isinstance(value, (list, tuple, dict)):
                return None
            if value is None:
                return "Null"
        elif not isinstance(node, (DateTimeLiteral, TimeLiteral, Quantity)):
            return None
        literal_type = self._static_structural_type_name(node)
        if literal_type not in _STATIC_SCALAR_AGGREGATE_CQL_TYPES:
            return None
        return literal_type

    def _unwrap_list_source(self, arg):
        """Unwrap a potential list argument for aggregate handling.

        Returns the underlying expression if *arg* is a ``ListExpression``,
        a type-cast wrapping one (``{…} as List<T>``), a ``FunctionRef`` to
        ``flatten``, or a ``BinaryExpression`` with ``union``/``except``/
        ``intersect`` operator.  Returns ``None`` when *arg* is not a
        recognisable list source.
        """
        from ...parser.ast_nodes import ListExpression, FunctionRef as ASTFunctionRef, BinaryExpression as ASTBinaryExpression
        if isinstance(arg, ListExpression):
            return arg
        if self._is_list_typed_ast(arg):
            return getattr(arg, 'left', None)
        if isinstance(arg, ASTFunctionRef) and (arg.name or '').lower() in (
            'flatten', 'collapse', 'expand', 'children', 'descendants'
        ):
            return arg
        if isinstance(arg, ASTBinaryExpression) and getattr(arg, 'operator', '') in ('union', 'except', 'intersect'):
            return arg
        return None

    def _wrap_list_aggregate(
        self, agg_func: str, source_sql: SQLExpression
    ) -> Optional[SQLExpression]:
        """Wrap a LIST-translated SQL expression with an aggregate function.

        Returns an SQLSubquery containing ``SELECT agg_func(col) FROM (source)``,
        or ``None`` if the source shape cannot be wrapped.
        """
        inner_query = source_sql
        if isinstance(inner_query, SQLSubquery):
            inner_query = inner_query.query
        if isinstance(inner_query, SQLSelect):
            # Alias the first column so we can reference it in the aggregate.
            # WP-59: a `SELECT *` query (e.g. `[Observation] O where O.status = 'final'`
            # with no return clause) cannot be aliased as `* AS _val` (DuckDB syntax
            # error). For COUNT, count rows directly via `COUNT(*)`; for list/other
            # aggregates, project `<alias>.value` (stored-list unnest) or `<alias>.resource`.
            _star_select = False
            if inner_query.columns:
                first_col = inner_query.columns[0]
                if isinstance(first_col, SQLIdentifier) and first_col.name == "*":
                    _star_select = True
                    if agg_func.upper() == "COUNT":
                        col_ref = SQLIdentifier(name="*")
                    else:
                        _fc_alias = (
                            inner_query.from_clause.alias
                            if isinstance(inner_query.from_clause, SQLAlias)
                            else None
                        )
                        _is_slv_unnest = (
                            isinstance(inner_query.from_clause, SQLAlias)
                            and isinstance(inner_query.from_clause.expr, SQLSubquery)
                            and isinstance(inner_query.from_clause.expr.query, SQLSelect)
                            and any(
                                isinstance(c, SQLAlias) and c.alias == "value"
                                for c in (inner_query.from_clause.expr.query.columns or [])
                            )
                        )
                        _elem_field = "value" if _is_slv_unnest else "resource"
                        _elem_expr = (
                            SQLQualifiedIdentifier(parts=[_fc_alias, _elem_field])
                            if _fc_alias
                            else SQLIdentifier(name=_elem_field)
                        )
                        inner_query.columns = [SQLAlias(expr=_elem_expr, alias="_val")]
                        col_ref = SQLIdentifier(name="_val")
                        _star_select = False
                elif not isinstance(first_col, SQLAlias):
                    inner_query.columns[0] = SQLAlias(expr=first_col, alias="_val")
                    col_ref = SQLIdentifier(name="_val")
                else:
                    col_ref = SQLIdentifier(name=first_col.alias)
            else:
                col_ref = SQLIdentifier(name="_val")

            # Inject patient correlation when the inner query sources from a
            # CTE/retrieve (which contains all patients' rows) and we are
            # inside a patient-scoped context. List-literal query sources are
            # SELECT subqueries without patient_id and must not be correlated.
            def _is_cte_backed(expr):
                if isinstance(expr, SQLAlias):
                    return _is_cte_backed(expr.expr)
                if isinstance(expr, SQLIdentifier) and expr.quoted:
                    return True
                if isinstance(expr, RetrievePlaceholder):
                    return True
                if isinstance(expr, (SQLUnion, SQLIntersect, SQLExcept)):
                    return True
                if isinstance(expr, SQLSubquery):
                    inner = expr.query
                    if isinstance(inner, SQLSelect) and inner.from_clause:
                        return _is_cte_backed(inner.from_clause)
                    if isinstance(inner, (SQLUnion, SQLIntersect, SQLExcept)):
                        return True
                return False

            _outer_pid = self._correlation_patient_alias()
            _src_alias = None
            _fc = inner_query.from_clause
            if isinstance(_fc, SQLAlias):
                _src_alias = _fc.alias
            # Guard against STALE resource_alias values: fluent-function
            # inlining and with-clause handling restore resource_alias to
            # enclosing-scope aliases (e.g. the fluent body's `O1`) that are
            # NOT visible at this aggregate's scope — correlating to them
            # produces `Referenced table O1 not found` (CMS156). Only use
            # resource_alias when it differs from every alias defined INSIDE
            # the source query (those are internal scopes).
            if _outer_pid != "_pt" and _src_alias:
                _internal_aliases = set()

                def _collect_inner_aliases(n):
                    stack = [n]
                    seen = set()
                    while stack:
                        cur = stack.pop()
                        if cur is None or id(cur) in seen:
                            continue
                        seen.add(id(cur))
                        if isinstance(cur, SQLAlias):
                            _internal_aliases.add(cur.alias)
                        if isinstance(cur, (list, tuple)):
                            stack.extend(cur)
                            continue
                        for f_name in getattr(cur, "__dataclass_fields__", {}):
                            stack.append(getattr(cur, f_name, None))

                _collect_inner_aliases(_fc)
                if _outer_pid in _internal_aliases:
                    _outer_pid = self._correlation_patient_alias(include_resource_alias=False)
            if _src_alias and _is_cte_backed(_fc):
                _corr = SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=[_src_alias, "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                )
                _existing_where = inner_query.where
                _new_where = (
                    SQLBinaryOp(operator="AND", left=_existing_where, right=_corr)
                    if _existing_where else _corr
                )
                _new_cols = inner_query.columns
                # Reconcile dangling projection aliases: the composition
                # machinery (with-swap / set-op / fluent inlining) can leave
                # the projection referencing an alias that is NOT in this
                # select's FROM chain (e.g. `AntiInfectives.resource` while
                # the FROM is the OrderMedication1/2 rows chain) — the rows
                # are the same underlying resources, so rewrite dangling
                # TOP-LEVEL first-parts to the FROM's primary alias (CMS156).
                _primary = (
                    inner_query.from_clause.alias
                    if isinstance(inner_query.from_clause, SQLAlias)
                    else None
                )
                if _primary:
                    _from_aliases = {_primary, "_pt", _outer_pid}
                    for _jn in inner_query.joins or []:
                        if isinstance(_jn, SQLJoin) and _jn.alias:
                            _from_aliases.add(_jn.alias)

                    def _fix_dangling(n, depth_limit=40):
                        if n is None or depth_limit <= 0:
                            return n
                        if isinstance(n, (SQLSubquery, SQLExists)):
                            return n  # inner scopes keep their own bindings
                        if isinstance(n, SQLQualifiedIdentifier) and n.parts:
                            if n.parts[0] not in _from_aliases:
                                return SQLQualifiedIdentifier(
                                    parts=[_primary] + list(n.parts[1:])
                                )
                            return n
                        if isinstance(n, (list, tuple)):
                            items = [_fix_dangling(c, depth_limit) for c in n]
                            return type(n)(items) if isinstance(n, tuple) else items
                        if not hasattr(n, "__dataclass_fields__"):
                            return n
                        for _fn3 in n.__dataclass_fields__:
                            _v3 = getattr(n, _fn3, None)
                            _nv3 = _fix_dangling(_v3, depth_limit - 1)
                            if _nv3 is not _v3:
                                try:
                                    setattr(n, _fn3, _nv3)
                                except Exception:  # noqa: BLE001
                                    pass
                        return n

                    _new_cols = [_fix_dangling(c) for c in _new_cols]

                    # DuckDB FLATTENS derived tables whose projection is a
                    # single bare alias passthrough (`SELECT O1.resource FROM
                    # (...) AS O1`) — the outer alias then dangles and the
                    # injected <alias>.patient_id correlation fails
                    # ("Referenced table X not found"; minimal repro
                    # verified on duckdb 1.5.x). Widen such derived tables
                    # in our FROM chain to also project patient_id.
                    def _widen_passthrough_dt(fc):
                        if not (
                            isinstance(fc, SQLAlias)
                            and isinstance(fc.expr, SQLSubquery)
                            and isinstance(fc.expr.query, SQLSelect)
                        ):
                            return fc
                        _dt_sel = fc.expr.query
                        _dt_cols = _dt_sel.columns or []
                        if len(_dt_cols) != 1:
                            return fc
                        _c0 = _dt_cols[0]
                        _c0e = _c0.expr if isinstance(_c0, SQLAlias) else _c0
                        if not isinstance(_c0e, SQLQualifiedIdentifier):
                            return fc
                        _src_a = _c0e.parts[0]
                        _dt_fr = _dt_sel.from_clause
                        _dt_fr_alias = (
                            _dt_fr.alias if isinstance(_dt_fr, SQLAlias) else None
                        )
                        if _dt_fr_alias != _src_a:
                            return fc
                        return SQLAlias(
                            expr=SQLSubquery(query=SQLSelect(
                                columns=[
                                    _c0,
                                    SQLQualifiedIdentifier(
                                        parts=[_src_a, "patient_id"]
                                    ),
                                ],
                                from_clause=_dt_sel.from_clause,
                                where=_dt_sel.where,
                                joins=_dt_sel.joins,
                                distinct=_dt_sel.distinct,
                                limit=_dt_sel.limit,
                            )),
                            alias=fc.alias,
                        )

                    _new_from = _widen_passthrough_dt(inner_query.from_clause)
                    if _new_from is not inner_query.from_clause:
                        inner_query = SQLSelect(
                            columns=_new_cols,
                            from_clause=_new_from,
                            where=_new_where,
                            joins=inner_query.joins,
                            group_by=inner_query.group_by,
                            having=inner_query.having,
                            order_by=inner_query.order_by,
                            limit=inner_query.limit,
                            distinct=inner_query.distinct,
                        )
                        _new_cols = inner_query.columns
                if (
                    not _star_select
                    and inner_query.columns
                    and not any(
                        (
                            isinstance(c, SQLAlias) and c.alias == "patient_id"
                        ) or (
                            isinstance(c, SQLIdentifier) and c.name == "patient_id"
                        ) or (
                            isinstance(c, SQLQualifiedIdentifier) and c.parts[-1] == "patient_id"
                        )
                        for c in inner_query.columns
                    )
                ):
                    # DuckDB flattens derived tables whose projection is a
                    # bare alias passthrough (SELECT O1.resource ...) — the
                    # outer alias then dangles and the injected
                    # <alias>.patient_id correlation fails with "Referenced
                    # table not found" (CMS156). Project patient_id
                    # explicitly alongside the value so the alias binds.
                    _new_cols = list(inner_query.columns) + [
                        SQLQualifiedIdentifier(
                            parts=[_src_alias, "patient_id"]
                        )
                    ]
                inner_query = SQLSelect(
                    columns=_new_cols,
                    from_clause=inner_query.from_clause,
                    where=_new_where,
                    joins=inner_query.joins,
                    group_by=inner_query.group_by,
                    having=inner_query.having,
                    order_by=inner_query.order_by,
                    limit=inner_query.limit,
                    distinct=inner_query.distinct,
                )

            # For numeric-only aggregates, wrap the column in TRY_CAST(... AS
            # DOUBLE) to handle VARCHAR sources (e.g., cqlDurationBetween
            # returns VARCHAR). MIN/MAX are intentionally excluded because CQL
            # supports Date, DateTime, Time, and String signatures for them.
            agg_col = col_ref
            agg_key = agg_func.lower()
            if agg_key in {
                "sum", "avg", "median", "system.median",
                "stddev_samp", "stddev_pop", "var_samp", "var_pop",
                "system.stddev_samp", "system.stddev_pop",
                "system.var_samp", "system.var_pop",
                "system.product",
            }:
                agg_col = SQLCast(expression=col_ref, target_type="DOUBLE", try_cast=True)

            _list_order_by = None
            if agg_key == "list" and inner_query.order_by:
                # CR-009: DuckDB's parallel `list()` aggregate does NOT preserve
                # its input subquery's ORDER BY at large row counts (>=150k rows
                # on 32 threads). Carry every sort key onto the ordered
                # `list(_val ORDER BY ...)` aggregate itself (comparing ASTs
                # structurally — never calling `.to_sql()` mid-pipeline).
                _val_col_node = inner_query.columns[0] if inner_query.columns else None
                _val_col_expr = (
                    _val_col_node.expr if isinstance(_val_col_node, SQLAlias) else _val_col_node
                )
                _extra_sort_cols = []
                _carried_order = []
                _can_carry_all = True
                for _si, (_ob_expr, _ob_dir) in enumerate(inner_query.order_by):
                    if _val_col_expr is not None and _ob_expr == _val_col_expr:
                        _carried_order.append((col_ref, _ob_dir))
                    elif not inner_query.distinct:
                        _sk_name = f"__sk{_si}"
                        _extra_sort_cols.append(SQLAlias(expr=_ob_expr, alias=_sk_name))
                        _carried_order.append((SQLIdentifier(name=_sk_name), _ob_dir))
                    else:
                        _can_carry_all = False
                        break
                if _can_carry_all and _carried_order:
                    _keep_inner_order = inner_query.order_by if inner_query.limit is not None else None
                    inner_query = SQLSelect(
                        columns=list(inner_query.columns or []) + _extra_sort_cols,
                        from_clause=inner_query.from_clause,
                        where=inner_query.where,
                        joins=inner_query.joins,
                        group_by=inner_query.group_by,
                        having=inner_query.having,
                        order_by=_keep_inner_order,
                        limit=inner_query.limit,
                        distinct=inner_query.distinct,
                    )
                    _list_order_by = _carried_order

            aggregate_expr: SQLExpression = SQLFunctionCall(
                name=agg_func,
                args=[agg_col],
                order_by=_list_order_by,
            )
            if agg_key == "list" and inner_query.distinct and not inner_query.order_by and not _list_order_by:
                # A DISTINCT source select has no defined row order (de-duplication
                # is hash-ordered), so the ORDER-SENSITIVE consumers built on this
                # aggregate — First/Last/Tail/Take/Skip/the indexer — would answer
                # differently on the same data, across engines and across runs.
                # Order the projection by the element, the same rule
                # `_coerce_query_rows_to_list` already applies to a de-duplicated
                # projection (FHIR4-112; before de-duplication this aggregate
                # inherited the unnest order, which was equally unspecified but
                # happened to be deterministic).
                aggregate_expr = SQLFunctionCall(
                    name=agg_func,
                    args=[agg_col],
                    order_by=[(col_ref, "ASC")],
                )
            if agg_key == "bool_and":
                aggregate_expr = SQLFunctionCall(
                    name="COALESCE",
                    args=[aggregate_expr, SQLLiteral(value=True)],
                )
            elif agg_key == "bool_or":
                aggregate_expr = SQLFunctionCall(
                    name="COALESCE",
                    args=[aggregate_expr, SQLLiteral(value=False)],
                )
            elif agg_key == "mode":
                aggregate_expr = SQLFunctionCall(
                    name="CQLListMode",
                    args=[SQLFunctionCall(name="LIST", args=[col_ref])],
                )

            result = SQLSubquery(query=SQLSelect(
                columns=[aggregate_expr],
                from_clause=SQLAlias(
                    expr=SQLSubquery(query=inner_query),
                    alias="_agg",
                ),
            ))

            # In audit mode, for MIN/MAX, attach _audit_target using arg_min/arg_max
            # to identify the winning resource.
            if (getattr(self.context, 'audit_mode', False)
                    and agg_func in ('MIN', 'MAX')
                    and _src_alias):
                target_subq = self._build_minmax_audit_target(
                    inner_query, _src_alias, agg_func, col_ref,
                )
                if target_subq is not None:
                    result._audit_target = target_subq

            return result
        else:
            # Source translated to a list expression (e.g., list_transform)
            # rather than a row-producing SELECT.  Use DuckDB list aggregate
            # functions to avoid SQL aggregate leaks.
            if not _is_list_returning_sql(source_sql):
                if agg_func in ("bool_or", "bool_and"):
                    return source_sql
                # Not a list and not a SELECT — cannot aggregate safely.
                # Return None so the caller can fall back.
                return None
            _list_agg_map = {
                "SUM": "list_sum", "MIN": "list_min", "MAX": "list_max",
                "AVG": "list_avg", "COUNT": "list_count",
                "bool_or": "list_bool_or", "bool_and": "list_bool_and",
            }
            list_func = _list_agg_map.get(agg_func)
            # Iteration 7 QA-011: JSON-array-string list sources (expand /
            # expand_points / collapse_intervals families return VARCHAR
            # JSON text, not a DuckDB list) cannot feed list_* functions —
            # Count uses json_array_length directly; other aggregates are
            # not meaningful over interval JSON and defer to the caller.
            if (
                isinstance(source_sql, SQLFunctionCall)
                and source_sql.name in (
                    "expand", "expand1", "expand_points", "expand_points1",
                    "collapse_intervals", "collapse_intervals_per",
                )
            ):
                if agg_func == "COUNT":
                    return SQLFunctionCall(
                        name="json_array_length", args=[source_sql]
                    )
                return None
            if list_func:
                return SQLFunctionCall(name=list_func, args=[source_sql])
            # Fallback for less common aggregates: unnest into subquery
            return SQLSubquery(query=SQLSelect(
                columns=[SQLFunctionCall(name=agg_func, args=[SQLIdentifier(name="_val")])],
                from_clause=SQLAlias(
                    expr=SQLFunctionCall(name="unnest", args=[source_sql]),
                    alias="_val",
                ),
            ))

    @staticmethod
    def _is_quantity_sql_array(source_sql: SQLExpression) -> bool:
        """Return true when a translated list literal contains Quantity JSON."""
        return isinstance(source_sql, SQLArray) and any(
            isinstance(element, SQLFunctionCall) and element.name == "parse_quantity"
            for element in source_sql.elements
        )

    @staticmethod
    def _non_null_quantity_list(source_sql: SQLExpression) -> SQLExpression:
        return SQLFunctionCall(
            name="list_filter",
            args=[
                source_sql,
                SQLLambda(
                    param="__q",
                    body=SQLUnaryOp(
                        operator="IS NOT NULL",
                        operand=SQLIdentifier(name="__q"),
                        prefix=False,
                    ),
                ),
            ],
        )

    @staticmethod
    def _quantity_list_count(filtered: SQLExpression) -> SQLExpression:
        return SQLFunctionCall(name="len", args=[filtered])

    @staticmethod
    def _quantity_list_sum(filtered: SQLExpression) -> SQLExpression:
        return SQLFunctionCall(
            name="list_reduce",
            args=[
                filtered,
                SQLLambda2(
                    params=["__acc", "__item"],
                    body=SQLFunctionCall(
                        name="quantityAdd",
                        args=[
                            SQLIdentifier(name="__acc"),
                            SQLIdentifier(name="__item"),
                        ],
                    ),
                ),
            ],
        )

    @staticmethod
    def _quantity_list_minmax(filtered: SQLExpression, op: str) -> SQLExpression:
        comparison = SQLFunctionCall(
            name="quantityCompare",
            args=[
                SQLIdentifier(name="__item"),
                SQLIdentifier(name="__acc"),
                SQLLiteral(value=op),
            ],
        )
        return SQLFunctionCall(
            name="list_reduce",
            args=[
                filtered,
                SQLLambda2(
                    params=["__acc", "__item"],
                    body=SQLCase(
                        when_clauses=[
                            (comparison, SQLIdentifier(name="__item")),
                            (
                                SQLUnaryOp(
                                    operator="IS NULL",
                                    operand=comparison,
                                    prefix=False,
                                ),
                                SQLNull(),
                            ),
                        ],
                        else_clause=SQLIdentifier(name="__acc"),
                    ),
                ),
            ],
        )

    @staticmethod
    def _quantity_numeric_values(
        filtered: SQLExpression,
        unit_expr: SQLExpression,
    ) -> SQLExpression:
        converted = SQLFunctionCall(
            name="quantityConvert",
            args=[SQLIdentifier(name="__q"), unit_expr],
        )
        return SQLFunctionCall(
            name="list_transform",
            args=[
                filtered,
                SQLLambda(
                    param="__q",
                    body=SQLCast(
                        expression=SQLFunctionCall(
                            name="json_extract_string",
                            args=[converted, SQLLiteral(value="$.value")],
                        ),
                        target_type="DOUBLE",
                        try_cast=True,
                    ),
                ),
            ],
        )

    @staticmethod
    def _quantity_json(value_expr: SQLExpression, unit_expr: SQLExpression) -> SQLExpression:
        return SQLCast(
            expression=SQLFunctionCall(
                name="json_object",
                args=[
                    SQLLiteral(value="value"),
                    SQLCast(expression=value_expr, target_type="DOUBLE"),
                    SQLLiteral(value="unit"),
                    unit_expr,
                    SQLLiteral(value="code"),
                    unit_expr,
                    SQLLiteral(value="system"),
                    SQLLiteral(value="http://unitsofmeasure.org"),
                ],
            ),
            target_type="VARCHAR",
        )

    # Element types whose duplicates RAW VALUE comparison decides differently from CQL equality.
    # The CQL-aware `"Distinct"` macro is a correlated-subquery distinct (O(n^2)) while DuckDB's
    # `list_distinct` is a hash, measured at 0.10 s vs 8.62 s on a 2,000-element list - so the hash
    # is used only where raw comparison IS CQL equality.
    _DISTINCT_NEEDS_CQL_EQUALITY = frozenset({
        "Quantity", "Code", "Concept", "Ratio", "Interval", "Tuple", "Any",
    })

    def _distinct_fn_for(self, element_types):
        """`"Distinct"` where CQL equality differs from value comparison, `list_distinct` otherwise.

        FHIR4-118: {100 'cm', 1 'm'} is ONE element under CQL equality (1.5.3 10.2 -> 12.1) and the
        TRANSPORTED values differ, so a hash keeps both. For Integer/Long/Decimal/String/Boolean/
        Date/Time the raw comparison agrees with CQL equality, and the hash is orders of magnitude
        faster - measured 0.10 s vs 8.62 s on 2,000 elements - so the choice is made by TYPE rather
        than by always paying for the correct-but-slow path. Unknown/empty element types take the
        CQL-aware path: a wrong answer is worse than a slow one.
        """
        types = {t for t in (element_types or set()) if t != "Null"}
        if not types or types & self._DISTINCT_NEEDS_CQL_EQUALITY:
            return '"Distinct"'
        return "list_distinct"


    #: The CQL element types whose aggregate ANSWER (and result width) depends on the elements
    #: being numbers: Appendix B types `Sum`/`Product` by element width and `Min`/`Max` by order.
    _NUMERIC_ELEMENT_TYPES = frozenset({"Integer", "Long", "Decimal"})

    def _numeric_element_cast_target(
        self, element_types: set[str] | None
    ) -> str | None:
        """The SQL type an element list is cast to, or ``None`` when the elements are not numeric.

        ``None``/``Null``/``Any`` are dropped first, exactly as ``_translate_list_aggregate_dispatch``
        normalizes them: a typed-null element says nothing about the list's numbers.
        """
        normalized = {
            t for t in (element_types or set()) if t not in (None, "Null", "Any")
        }
        if not normalized or not normalized <= self._NUMERIC_ELEMENT_TYPES:
            return None
        # Widest declaration wins: {Integer, Decimal} has to sum exactly, in Decimal.
        for cql_name, sql_type in _NUMERIC_LIST_ELEMENT_SQL:
            if cql_name in normalized:
                return sql_type
        return None

    def _numeric_element_list(
        self, list_sql: SQLExpression, element_types: set[str] | None
    ) -> SQLExpression:
        """``list_sql`` with every element cast to the CQL element type (FHIR4-126).

        A define's element type is a CQL DECLARATION; the list's PHYSICAL type is whatever the
        define's body produced, and the two disagree wherever a numeric FHIR property is
        navigated as text: ``define "V": [Observation] O return O.valueQuantity.value`` is
        ``List<Decimal>`` whose elements are the property's VARCHAR. On that list

        * ``Sum``/``Avg``/``Product`` were a Binder Error — there is no ``sum(VARCHAR)``;
        * ``Min``/``Max`` answered SILENTLY WRONG — ``list_min`` ordered the text
          lexicographically, so ``Min`` was ``'120'`` and ``Max`` was ``'80'`` where CQL says
          80 and 120 — on BOTH engines, so a parity probe could not see it.

        Cast at the list boundary, where the declaration is still known and the physical type
        stops mattering. ``TRY_CAST`` never raises, so an element that is not a number becomes
        NULL and is dropped by the aggregate's existing ``IS NOT NULL`` filtering: for a list
        the author already declared numeric, that is the honest answer.

        A LITERAL list is cast too: the stored-list branch already widened one, so skipping the
        literal would change SQL that measures are gated on for no gain — and a literal list of
        duration TEXT (`{months between …, months between …}`) needs the widen just as much. A
        list already cast here is not cast twice (the stored-list branch of the aggregate
        preamble widens the define's value column before the dispatcher sees it).
        """
        target = self._numeric_element_cast_target(element_types)
        if target is None:
            return list_sql
        if getattr(list_sql, "_numeric_element_cast", False):
            return list_sql
        cast_list = SQLFunctionCall(
            name="list_transform",
            args=[
                list_sql,
                SQLLambda(
                    param="_v",
                    body=SQLCast(
                        expression=SQLIdentifier(name="_v"),
                        target_type=target,
                        try_cast=True,
                    ),
                ),
            ],
        )
        cast_list._numeric_element_cast = True
        return cast_list

    def _translate_list_aggregate_dispatch(
        self,
        name: str,
        list_sql: SQLExpression,
        element_types: Optional[set[str]],
    ) -> Optional[SQLExpression]:
        """Aggregate a SQL expression that EVALUATES to the element list.

        CQL-20 SKEPTIC QA-001/QA-002/QA-005/QA-006: element-rows defines,
        query-derived Quantity lists, and promoted dynamic multi-valued
        properties all need list-semantics aggregation (CQL 1.5 Appendix B
        Aggregate Functions) — routing them through scalar-subquery / row
        aggregates aggregates only the first row or fails to bind.

        ``element_types`` mirrors ``_static_list_element_types`` output and
        selects the exact/typed lowering (Quantity unit-aware, integral
        Sum/Product widths, exact Decimal Avg). Returns None when the
        aggregate name is not in the list-aggregate family.
        """
        lower = name.lower()
        if element_types is None:
            element_types = set()

        # Count: number of non-null elements (CQL Appendix B Count); a null
        # list counts 0 (official CountNullSource).
        if lower == "count":
            return self._count_non_null(SQLFunctionCall(
                name="list_filter",
                args=[list_sql, SQLLambda(param="_v", body=SQLUnaryOp(
                    operator="IS NOT NULL",
                    operand=SQLIdentifier(name="_v"),
                    prefix=False,
                ))],
            ))

        # Mode: statistical mode over the element list, ties -> null.
        if lower == "mode":
            return SQLFunctionCall(name="CQLListMode", args=[list_sql])

        # Quantity element lists: unit-aware helpers (Sum/Avg/Min/Max and
        # the statistical family), empty -> null.
        if element_types == {"Quantity"}:
            return self._translate_quantity_list_aggregate(name, list_sql, force=True)

        numeric = self._NUMERIC_ELEMENT_TYPES
        normalized = {t for t in element_types if t not in (None, "Null", "Any")}
        numeric_elements = bool(normalized) and normalized <= numeric
        # FHIR4-126: the DECLARED element type is not the list's physical type, so a numeric
        # list is widened once here, BEFORE any aggregate reads it — Min/Max included, because
        # `list_min` over text orders lexicographically and answers a plausible wrong value.
        numeric_list = (
            self._numeric_element_list(list_sql, element_types)
            if numeric_elements
            else list_sql
        )

        if lower in ("min", "max"):
            # CQL-21 HISTORIAN QA-002: uncertainty-capable (§22.21 VARCHAR
            # age/duration) elements compare lexicographically under
            # list_min/list_max — route through the interval-aware UDFs.
            from ._operators import _is_uncertain_between_sql, _unwrap_cast

            unwrapped_list = _unwrap_cast(list_sql)
            if isinstance(unwrapped_list, SQLArray) and any(
                _is_uncertain_between_sql(e) for e in unwrapped_list.elements
            ):
                return SQLFunctionCall(
                    name="cqlUncertainListMin" if lower == "min" else "cqlUncertainListMax",
                    args=[list_sql],
                )
            return SQLFunctionCall(
                name="list_min" if lower == "min" else "list_max",
                args=[numeric_list],
            )

        if numeric_elements and lower == "sum":
            native_sum = SQLFunctionCall(
                name="list_aggregate", args=[numeric_list, SQLLiteral(value="sum")],
            )
            if "Decimal" not in normalized:
                target = "INTEGER" if normalized == {"Integer"} else "BIGINT"
                return SQLCast(
                    expression=native_sum, target_type=target, try_cast=True,
                )
            # CQL 1.5 §2.3: Decimal results are exact, not floating point —
            # clamp to the CQL Decimal scale even when elements were lowered
            # through DOUBLE (dynamic JSON-derived numerics).
            return SQLCast(
                expression=native_sum, target_type="DECIMAL(38, 8)", try_cast=True,
            )

        if numeric_elements and lower == "avg":
            non_null_count = SQLFunctionCall(
                name="len",
                args=[SQLFunctionCall(
                    name="list_filter",
                    args=[numeric_list, SQLLambda(param="_v", body=SQLUnaryOp(
                        operator="IS NOT NULL",
                        operand=SQLIdentifier(name="_v"),
                        prefix=False,
                    ))],
                )],
            )
            exact_sum = SQLFunctionCall(
                name="list_aggregate", args=[numeric_list, SQLLiteral(value="sum")],
            )
            return SQLFunctionCall(
                name="cqlDivide",
                args=[
                    SQLCast(expression=exact_sum, target_type="VARCHAR"),
                    SQLCast(expression=non_null_count, target_type="VARCHAR"),
                ],
            )

        if numeric_elements and lower == "product":
            native_product = SQLFunctionCall(
                name="list_aggregate", args=[numeric_list, SQLLiteral(value="product")],
            )
            if "Decimal" not in normalized:
                # CQL Appendix B Product(List<Integer>) Integer /
                # Product(List<Long>) Long — restore CQL result width,
                # overflow -> null (TRY_CAST).
                target = "INTEGER" if normalized == {"Integer"} else "BIGINT"
                return SQLCast(
                    expression=native_product, target_type=target, try_cast=True,
                )
            # CQL 1.5 §2.3 Decimal exactness (see sum above).
            return SQLCast(
                expression=native_product, target_type="DECIMAL(38, 8)", try_cast=True,
            )

        statistical = {
            "avg": "avg", "median": "median",
            "stddev": "stddev_samp", "stddevpop": "stddev_pop",
            "populationstddev": "stddev_pop",
            "variance": "var_samp", "populationvariance": "var_pop",
            "product": "product",
        }
        agg = statistical.get(lower)
        if agg is not None:
            # CQL 1.5 Appendix B / §2.3: Decimal results carry >= 28
            # significant digits — casting large DECIMAL elements to DOUBLE
            # destroys small deviations and corrupts variance/median.
            # Shift-invariant aggregates run on exact DECIMAL deviations from
            # the first non-null element; Median is recomposed as
            # anchor + median(deviations).
            if agg != "product" and "Decimal" in normalized and isinstance(list_sql, SQLArray):
                # Static literal lists only: dynamic (subquery-derived) lists
                # cannot embed the anchor expression inside the deviations
                # lambda (DuckDB forbids subqueries in lambda bodies —
                # CQL-20 SKEPTIC QA-002 lambda-hoist doctrine).
                _not_null = SQLUnaryOp(
                    operator="IS NOT NULL", operand=SQLIdentifier(name="_v"), prefix=False,
                )
                non_null_list = SQLFunctionCall(
                    name="list_filter",
                    args=[list_sql, SQLLambda(param="_v", body=_not_null)],
                )
                anchor = SQLFunctionCall(
                    name="list_extract",
                    args=[non_null_list, SQLLiteral(value=1)],
                )
                deviations = SQLFunctionCall(
                    name="list_transform",
                    args=[
                        SQLFunctionCall(
                            name="list_transform",
                            args=[list_sql, SQLLambda(
                                param="_v",
                                body=SQLBinaryOp(
                                    operator="-",
                                    left=SQLIdentifier(name="_v"),
                                    right=anchor,
                                ),
                            )],
                        ),
                        SQLLambda(param="_v", body=SQLCast(
                            expression=SQLIdentifier(name="_v"),
                            target_type="DOUBLE",
                            try_cast=True,
                        )),
                    ],
                )
                aggregate = SQLFunctionCall(
                    name="list_aggregate",
                    args=[deviations, SQLLiteral(value=agg)],
                )
                if agg == "median":
                    return SQLBinaryOp(
                        operator="+",
                        left=SQLCast(
                            expression=anchor, target_type="DECIMAL(38, 8)", try_cast=True,
                        ),
                        right=SQLCast(
                            expression=aggregate, target_type="DECIMAL(38, 8)", try_cast=True,
                        ),
                    )
                return SQLCast(
                    expression=aggregate, target_type="DECIMAL(38, 8)", try_cast=True,
                )
            cast_source = SQLFunctionCall(
                name="list_transform",
                args=[list_sql, SQLLambda(param="_v", body=SQLCast(
                    expression=SQLIdentifier(name="_v"),
                    target_type="DOUBLE",
                    try_cast=True,
                ))],
            )
            return SQLCast(
                expression=SQLFunctionCall(
                    name="list_aggregate",
                    args=[cast_source, SQLLiteral(value=agg)],
                ),
                target_type="DECIMAL(38, 8)",
                try_cast=True,
            )
        return None

    def _element_rows_define_list(self, name: str, meta) -> Optional[SQLExpression]:
        """Per-patient element LIST for an element-rows (PATIENT_MULTI_VALUE)
        define CTE — CQL-19 `_list_operator_full_list_source` shape, but keyed
        on the define's value column so aggregate consumers see every row.

        FHIR4-109: shared with every other consumer of the same define
        (`_share_define_list`) so the aggregate path and the list-operator path
        are ONE evaluation. That helper refuses ROW-scoped operands (its
        existing hoistability rule: a free alias root other than `_pt` would
        not bind under the value CTE's `FROM "_patients"`), so an aggregate
        written INSIDE a query keeps its own inline evaluation correlated to
        the query alias — CMS117's two defines are aggregated that way and are
        therefore deliberately NOT shared.
        """
        _outer_pid = self._correlation_patient_alias()
        value_col = getattr(meta, "value_column", None) or "value"
        inline = SQLFunctionCall(
            name="COALESCE",
            args=[
                SQLSubquery(query=SQLSelect(
                    columns=[SQLFunctionCall(
                        name="list",
                        args=[SQLQualifiedIdentifier(parts=["_lst_src", value_col])],
                    )],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name=name, quoted=True), alias="_lst_src",
                    ),
                    where=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["_lst_src", "patient_id"]),
                        right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                    ),
                )),
                SQLArray(elements=[]),
            ],
        )
        share = getattr(self, "_share_define_list", None)
        if share is not None:
            shared = share((name, value_col), inline)
            if shared is not None:
                return shared
        return inline

    def _translate_quantity_list_aggregate(
        self,
        name: str,
        source_sql: SQLExpression,
        force: bool = False,
    ) -> Optional[SQLExpression]:
        """Translate Quantity list aggregates through unit-aware helpers."""
        if not force and not self._is_quantity_sql_array(source_sql):
            return None

        filtered = self._non_null_quantity_list(source_sql)
        count = self._quantity_list_count(filtered)
        empty = SQLBinaryOp(operator="=", left=count, right=SQLLiteral(value=0))
        sum_expr = self._quantity_list_sum(filtered)
        sum_is_null = SQLUnaryOp(operator="IS NULL", operand=sum_expr, prefix=False)
        lower = name.lower()

        if lower == "sum":
            return SQLCase(
                when_clauses=[(empty, SQLNull()), (sum_is_null, SQLNull())],
                else_clause=sum_expr,
            )

        if lower == "avg":
            divisor = SQLFunctionCall(
                name="ToQuantity",
                args=[SQLCast(expression=count, target_type="DOUBLE")],
            )
            avg_expr = SQLFunctionCall(
                name="quantityDivide",
                args=[sum_expr, divisor],
            )
            return SQLCase(
                when_clauses=[
                    (empty, SQLNull()),
                    (SQLUnaryOp(operator="IS NULL", operand=avg_expr, prefix=False), SQLNull()),
                ],
                else_clause=avg_expr,
            )

        if lower in ("min", "max"):
            op = "<" if lower == "min" else ">"
            result = self._quantity_list_minmax(filtered, op)
            return SQLCase(
                when_clauses=[
                    (empty, SQLNull()),
                    (SQLUnaryOp(operator="IS NULL", operand=result, prefix=False), SQLNull()),
                ],
                else_clause=result,
            )

        aggregate_name = {
            "median": "median",
            "mode": "mode",
            "stddev": "stddev_samp",
            "stddevpop": "stddev_pop",
            "populationstddev": "stddev_pop",
            "variance": "var_samp",
            "populationvariance": "var_pop",
            "product": "product",
        }.get(lower)
        if aggregate_name is None:
            return None

        unit_expr = SQLFunctionCall(name="quantityUnit", args=[sum_expr])
        if not isinstance(source_sql, SQLArray):
            # CQL-20 SKEPTIC QA-002: dynamic (subquery-derived) quantity
            # lists must not embed the sum/subquery inside the
            # list_transform lambda — DuckDB forbids subqueries in lambda
            # bodies. Hoist the list into a derived table and reference the
            # unit of its first non-null element (same canonical unit the
            # sum-based derivation yields for convertible units).
            hoisted_col = SQLQualifiedIdentifier(parts=["__qty_src", "__qty_list"])
            hoisted_filtered = self._non_null_quantity_list(hoisted_col)
            hoisted_unit = SQLFunctionCall(
                name="quantityUnit",
                args=[SQLFunctionCall(
                    name="list_extract",
                    args=[hoisted_filtered, SQLLiteral(value=1)],
                )],
            )
            hoisted_agg = SQLFunctionCall(
                name="list_aggregate",
                args=[
                    self._quantity_numeric_values(hoisted_filtered, hoisted_unit),
                    SQLLiteral(value=aggregate_name),
                ],
            )
            hoisted_empty = SQLBinaryOp(
                operator="=",
                left=self._quantity_list_count(hoisted_filtered),
                right=SQLLiteral(value=0),
            )
            return SQLSubquery(query=SQLSelect(
                columns=[SQLCase(
                    when_clauses=[
                        (hoisted_empty, SQLNull()),
                        (SQLUnaryOp(operator="IS NULL", operand=hoisted_agg, prefix=False), SQLNull()),
                    ],
                    else_clause=self._quantity_json(hoisted_agg, hoisted_unit),
                )],
                from_clause=SQLAlias(
                    expr=SQLSubquery(query=SQLSelect(
                        columns=[SQLAlias(expr=source_sql, alias="__qty_list")],
                    )),
                    alias="__qty_src",
                ),
            ))
        numeric_values = self._quantity_numeric_values(filtered, unit_expr)
        aggregate = SQLFunctionCall(
            name="list_aggregate",
            args=[numeric_values, SQLLiteral(value=aggregate_name)],
        )
        return SQLCase(
            when_clauses=[
                (empty, SQLNull()),
                (sum_is_null, SQLNull()),
                (SQLUnaryOp(operator="IS NULL", operand=aggregate, prefix=False), SQLNull()),
            ],
            else_clause=self._quantity_json(aggregate, unit_expr),
        )

    def _build_minmax_audit_target(
        self,
        inner_query: "SQLSelect",
        src_alias: str,
        agg_func: str,
        col_ref: "SQLIdentifier",
    ) -> "Optional[SQLExpression]":
        """Build an audit target subquery for MIN/MAX using arg_min/arg_max.

        Returns a SQLSubquery that uses ``arg_min(_rid, _val)`` (for MIN) or
        ``arg_max(_rid, _val)`` (for MAX) to identify the winning resource.
        Returns None if the inner query's FROM clause doesn't reference a
        RESOURCE_ROWS CTE with a ``resource`` column.
        """
        # Detect CTE name from the inner query's FROM clause
        from_clause = inner_query.from_clause
        if isinstance(from_clause, SQLAlias):
            from_inner = from_clause.expr
        else:
            from_inner = from_clause
        cte_name = None
        if isinstance(from_inner, SQLIdentifier):
            cte_name = from_inner.name
        elif isinstance(from_inner, SQLRaw):
            cte_name = from_inner.raw_sql.strip().strip('"')
        if not cte_name:
            return None

        # Check definition_meta for resource column
        meta = self.context.definition_meta.get(cte_name)
        if not meta or not getattr(meta, 'has_resource', False):
            return None

        # Build a twin inner query with _rid column for resource ID
        from ._operators import _build_resource_id_expr
        res_col = SQLQualifiedIdentifier(parts=[src_alias, "resource"])
        rid_expr = _build_resource_id_expr(res_col)
        twin_cols = list(inner_query.columns or []) + [
            SQLAlias(expr=rid_expr, alias="_rid"),
        ]
        twin_inner = SQLSelect(
            columns=twin_cols,
            from_clause=inner_query.from_clause,
            where=inner_query.where,
            joins=inner_query.joins,
            group_by=inner_query.group_by,
            having=inner_query.having,
            order_by=inner_query.order_by,
            limit=inner_query.limit,
            distinct=inner_query.distinct,
        )

        # Use arg_min for MIN, arg_max for MAX
        arg_func = "arg_min" if agg_func == "MIN" else "arg_max"
        rid_ref = SQLIdentifier(name="_rid")
        return SQLSubquery(query=SQLSelect(
            columns=[SQLFunctionCall(name=arg_func, args=[rid_ref, col_ref])],
            from_clause=SQLAlias(
                expr=SQLSubquery(query=twin_inner),
                alias="_agg",
            ),
        ))

    @staticmethod
    def _element_list_row_selects(list_sql: "SQLExpression") -> "list":
        """Every ``SELECT … FROM "<CTE>" AS alias`` inside a coerced element list.

        QA-D09-001 (v0.0.29): the ELEMENT-LIST lowering of a query aggregate keeps
        the row select it projects from; recovering it is what lets MIN/MAX keep a
        winning-resource twin on this path at all.
        """
        from ...translator.types import SQLAlias as _SA
        from ...translator.types import SQLIdentifier as _SI
        from ...translator.types import SQLSelect as _SS

        found: list = []
        seen: set = set()

        def _walk(node) -> None:
            if node is None or id(node) in seen:
                return
            seen.add(id(node))
            if isinstance(node, (list, tuple)):
                for child in node:
                    _walk(child)
                return
            if isinstance(node, _SS):
                from_clause = node.from_clause
                if (
                    isinstance(from_clause, _SA)
                    and isinstance(getattr(from_clause, "expr", None), _SI)
                    and getattr(from_clause.expr, "quoted", False)
                    and node.columns
                ):
                    found.append(node)
            for field_name in getattr(node, "__dataclass_fields__", {}):
                _walk(getattr(node, field_name, None))

        _walk(list_sql)
        return found

    def _minmax_target_from_element_list(
        self, list_sql: "SQLExpression", agg_func: str
    ) -> "Optional[SQLExpression]":
        """``arg_min``/``arg_max`` attribution for a MIN/MAX over an element list.

        QA-D09-001 (v0.0.29): `Min("BPs" O return (O.value as
        FHIR.Quantity).value)` lowers through the ELEMENT-LIST path (the return is
        a scalar) rather than a row aggregate, and that path attached no
        winning-resource twin. FULL-audit evidence then synthesized a target from
        the defining CTE's `resource` column — which holds the scalar VALUE — and
        cited `target="/"`. The row select is still in the emitted SQL, so the twin
        is built from it exactly like `_build_minmax_audit_target` does.

        Returns None when no resource-shaped row select can be recovered (the
        caller then simply carries no target, which is honest).
        """
        from ...translator.types import SQLAlias as _SA
        from ...translator.types import SQLIdentifier as _SI
        from ...translator.types import SQLSelect as _SS
        from ...translator.types import SQLSubquery as _SQ
        from ._operators import _build_resource_id_expr

        for row_select in self._element_list_row_selects(list_sql):
            from_clause = row_select.from_clause
            src_alias = getattr(from_clause, "alias", None)
            src_expr = getattr(from_clause, "expr", None)
            if not (src_alias and isinstance(src_expr, _SI)):
                continue
            meta = self.context.definition_meta.get(src_expr.name)
            if not meta or not getattr(meta, "has_resource", False):
                continue
            value_alias = next(
                (
                    column.alias
                    for column in row_select.columns or []
                    if isinstance(column, _SA) and getattr(column, "alias", None)
                ),
                None,
            )
            if value_alias is None:
                continue
            rid_expr = _build_resource_id_expr(
                SQLQualifiedIdentifier(parts=[src_alias, "resource"])
            )
            twin = _SS(
                columns=[*(row_select.columns or []), _SA(expr=rid_expr, alias="_rid")],
                from_clause=row_select.from_clause,
                where=row_select.where,
                joins=row_select.joins,
                group_by=row_select.group_by,
                having=row_select.having,
                distinct=False,
            )
            arg_func = "arg_min" if agg_func.lower() == "min" else "arg_max"
            return _SQ(query=_SS(
                columns=[
                    SQLFunctionCall(
                        name=arg_func,
                        args=[
                            SQLIdentifier(name="_rid"),
                            SQLIdentifier(name=value_alias),
                        ],
                    )
                ],
                from_clause=_SA(expr=_SQ(query=twin), alias="_agg"),
            ))
        return None

    @staticmethod
    def _extract_innermost_query(node: Any) -> Optional[Any]:
        """Walk through wrapper Query nodes to find the one with a real WHERE.

        CQL ``(from X where Y).prop`` parses as
        ``Property(source=Query(source=QuerySource(expr=Query(source=..., where=...))))``.
        This method traverses the wrapper layers and returns the innermost
        Query that actually carries a ``where`` clause or a named alias.
        """
        from ...parser.ast_nodes import Query as CQLQuery, QuerySource
        cur = node
        while isinstance(cur, CQLQuery):
            # If this query has a WHERE or named alias, it's the real one.
            if getattr(cur, 'where', None) is not None:
                return cur
            if cur.source and getattr(cur.source, 'alias', None):
                return cur
            # Otherwise, descend into the source's expression.
            if cur.source and isinstance(cur.source, QuerySource):
                inner = cur.source.expression
                if isinstance(inner, CQLQuery):
                    cur = inner
                    continue
            break
        return cur if isinstance(cur, CQLQuery) else None

    def _build_property_aggregate(
        self,
        agg_func: str,
        inner_sql: SQLExpression,
        prop_path: str,
    ) -> Optional[SQLExpression]:
        """Build ``SELECT agg(json_extract_string(resource, '$.prop')) FROM (inner)``."""
        inner_query = inner_sql
        if isinstance(inner_query, SQLSubquery):
            inner_query = inner_query.query
        if not isinstance(inner_query, SQLSelect):
            return None

        # Determine the source alias used in the inner query's FROM clause.
        _src_alias = None
        _fc = inner_query.from_clause
        if isinstance(_fc, SQLAlias):
            _src_alias = _fc.alias

        # Build the property extraction column.
        res_ref = (
            SQLQualifiedIdentifier(parts=[_src_alias, "resource"])
            if _src_alias
            else SQLIdentifier(name="resource")
        )
        prop_col = SQLFunctionCall(
            name="json_extract_string",
            args=[res_ref, SQLLiteral(value=f"$.{prop_path}")],
        )
        prop_select = SQLSelect(
            columns=[SQLAlias(expr=prop_col, alias="_val")],
            from_clause=inner_query.from_clause,
            where=inner_query.where,
            joins=inner_query.joins,
            group_by=inner_query.group_by,
            having=inner_query.having,
            order_by=inner_query.order_by,
            limit=inner_query.limit,
            distinct=inner_query.distinct,
        )

        # Inject patient correlation.
        _outer_pid = self._correlation_patient_alias()
        # Scope guard: the correlation target must be a table actually IN the
        # built select's FROM/JOIN chain (or _pt). context.resource_alias can
        # hold the ENCLOSING query's alias-under-definition when this query is
        # translated as a FROM source (CMS129: subquery aliased LastPSATest
        # correlated to itself) — fall back to _pt there.
        if _outer_pid != "_pt":
            _scope_aliases = set()
            for _ref in [prop_select.from_clause] + list(prop_select.joins or []):
                _r = _ref.table if isinstance(_ref, SQLJoin) else _ref
                if isinstance(_r, SQLAlias):
                    _scope_aliases.add(_r.alias)
                elif isinstance(_r, SQLIdentifier):
                    _scope_aliases.add(_r.name)
            if _outer_pid not in _scope_aliases:
                _outer_pid = "_pt"
        if _src_alias:
            _corr = SQLBinaryOp(
                operator="=",
                left=SQLQualifiedIdentifier(parts=[_src_alias, "patient_id"]),
                right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
            )
            existing_where = prop_select.where
            new_where = (
                SQLBinaryOp(operator="AND", left=existing_where, right=_corr)
                if existing_where else _corr
            )
            prop_select = SQLSelect(
                columns=prop_select.columns,
                from_clause=prop_select.from_clause,
                where=new_where,
                joins=prop_select.joins,
                group_by=prop_select.group_by,
                having=prop_select.having,
                order_by=prop_select.order_by,
                limit=prop_select.limit,
                distinct=prop_select.distinct,
            )

        col_ref = SQLIdentifier(name="_val")
        return SQLSubquery(query=SQLSelect(
            columns=[SQLFunctionCall(name=agg_func, args=[col_ref])],
            from_clause=SQLAlias(
                expr=SQLSubquery(query=prop_select),
                alias="_agg",
            ),
        ))

    def _validate_static_arithmetic_operands(self, func: "FunctionRef", bare_lower: str) -> None:
        """Reject statically known incompatible operands for the CQL-10
        arithmetic function family (Abs, Ceiling, Floor, Exp, Ln, Log,
        High/LowBoundary) with a typed TranslationError.

        CQL 1.5 §16 defines no String/Boolean overloads for these functions
        and Table 9-E defines no implicit String/Boolean -> numeric
        conversion, so statically String/Boolean value operands must fail at
        translation time instead of silently nulling (previous Exp/Ln/Log/
        High/LowBoundary behavior) or leaking raw DuckDB Binder/Conversion
        errors at execution (previous Abs/Floor/Ceiling behavior). The
        High/LowBoundary precision slot must be Integer. Null literals,
        unknown, and dynamic ("Any") operands pass through to runtime null
        semantics.
        """
        slots = _ARITHMETIC_FN_STATIC_GUARDS.get(bare_lower)
        if slots is None:
            return
        formal = getattr(func, "name", None) or (bare_lower[0].upper() + bare_lower[1:])
        for node, slot in zip(func.arguments or [], slots):
            if node is None:
                continue
            if isinstance(node, Literal) and node.value is None:
                continue
            operand_type = self._bare_cql_type_name(
                self._static_structural_type_name(node)
            )
            if operand_type is None or operand_type == "Any":
                continue
            if slot == "Integer":
                if operand_type != "Integer":
                    raise TranslationError(
                        f"CQL operator '{formal}' requires an Integer precision "
                        f"argument; got {operand_type}"
                    )
            elif (
                operand_type == "Quantity"
                and bare_lower in _ARITHMETIC_FN_QUANTITY_REJECTED
            ):
                raise TranslationError(
                    f"CQL arithmetic operator '{formal}' has no Quantity "
                    f"overload (CQL 1.5 §16); got {operand_type}"
                )
            elif operand_type in _ARITHMETIC_FN_STATIC_REJECTED_TYPES:
                raise TranslationError(
                    f"CQL arithmetic operator '{formal}' requires numeric "
                    f"operands; got {operand_type}"
                )

    def _translate_min_max_value(self, which: str, type_arg) -> SQLExpression:
        """Fold MinValue(T)/MaxValue(T) to compile-time literals (CQL 1.5
        Appendix B-A). Temporal values reuse the literal-string lowering used
        by temporal literals themselves."""
        if isinstance(type_arg, NamedTypeSpecifier):
            type_name = getattr(type_arg, "name", None)
        else:
            type_name = getattr(type_arg, "name", None)
        bare = (type_name or "").rsplit(".", 1)[-1].lower()
        constants = {
            "date": {"minvalue": "0001-01-01", "maxvalue": "9999-12-31"},
            "datetime": {
                "minvalue": "0001-01-01T00:00:00.000",
                "maxvalue": "9999-12-31T23:59:59.999",
            },
            "time": {"minvalue": "T00:00:00.000", "maxvalue": "T23:59:59.999"},
            "integer": {"minvalue": -2147483648, "maxvalue": 2147483647},
            "long": {
                "minvalue": -9223372036854775808,
                "maxvalue": 9223372036854775807,
            },
            # CQL 1.5 §Types: Decimal max magnitude 10^28 - 10^-8, 8 frac digits.
            "decimal": {
                "minvalue": -9999999999999999999999999999.99999999,
                "maxvalue": 9999999999999999999999999999.99999999,
            },
        }
        table = constants.get(bare)
        if table is None:
            raise TranslationError(
                f"{which.capitalize()} is only defined for Integer, Long, Decimal, "
                f"Date, DateTime, and Time (got {type_name!r}) per CQL 1.5 Appendix B-A"
            )
        literal = SQLLiteral(value=table[which])
        literal.result_type = bare.capitalize() if bare in ("date", "datetime", "time") else bare.capitalize()
        return literal

    def _expand_user_function_ast(
        self, node: Any, *, _depth: int = 0
    ) -> Tuple[Optional[Any], Optional[str]]:
        """Expand a library-defined function call (local or included) to its CQL body AST.

        WP-59 Item 1 (was WP-58): a query-bodied function in an included library
        (``Helper.SimpleObs()``, parsed as ``MethodInvocation(Identifier('Helper'), ...)``)
        or a local library (``SimpleObs()``, ``FunctionRef``) called inside an aggregate,
        ``First``/``Last``, ``Length``, ``Tail``, ``Skip``, ``Take``, ``Distinct``, or
        ``SingletonFrom`` must expand BEFORE the consumer lowers its argument, inside the
        owning library's scope, so the consumer's patient correlation and return-dedup
        machinery sees the expanded ``Query`` / ``Retrieve`` / union AST directly.

        Returns ``(expanded_ast, owner_library_alias)`` when expanded, else ``(None, None)``.
        """
        if _depth >= 8 or node is None:
            return (None, None)
        inliner = getattr(self.context, "function_inliner", None)
        if inliner is None:
            return (None, None)

        func_name: Optional[str] = None
        func_args: List[Any] = []
        if isinstance(node, FunctionRef):
            func_name = node.name
            func_args = list(node.arguments or [])
        elif (
            isinstance(node, MethodInvocation)
            and isinstance(node.source, Identifier)
            and node.source.name in (getattr(self.context, "includes", None) or {})
            and not identifier_binds_a_query_alias(self.context, node.source)
            and not names_library_definition(self.context, node.source.name)
        ):
            func_name = f"{node.source.name}.{node.method}"
            func_args = list(node.arguments or [])
        else:
            return (None, None)

        # CR-011: when expanding a chained unqualified call inside an included
        # library (e.g. `Helper.A()` -> `B()`), resolve against that included
        # library's own functions first so a same-named function in the calling
        # library cannot shadow `Helper.B()`.
        _active_lib = getattr(self.context, "_current_inlining_library", None)
        if (
            _active_lib
            and "." not in func_name
            and _active_lib in (getattr(self.context, "includes", None) or {})
        ):
            _active_lib_funcs = getattr(self.context.includes[_active_lib], "functions", None) or {}
            if func_name in _active_lib_funcs:
                func_name = f"{_active_lib}.{func_name}"

        # Do not bypass a promoted function CTE lookup when one is already active
        # for this call shape.
        if func_args and isinstance(func_args[0], Identifier):
            if self._try_promoted_function_lookup(func_name, func_args[0]) is not None:
                return (None, None)

        # strict: a provable tie of equal-precedence implicit conversions is the
        # spec's ambiguous resolution error, not a by-name (last-declared) pick.
        resolved = choose_call_overload(self.context, func_name, func_args, strict=True)
        expanded = inliner.expand_function(
            func_name,
            None,
            func_args,
            overload=(
                inliner.function_def_for(resolved.function, resolved.library_name)
                if resolved is not None
                else None
            ),
        )
        if expanded is None:
            return (None, None)

        if resolved is not None and resolved.library_name:
            owner_lib = resolved.library_name
        elif "." in func_name:
            owner_lib = func_name.split(".", 1)[0]
        else:
            owner_lib = self._library_of_function(func_name)

        # Follow chained wrapper functions (e.g. Helper.A() -> Helper.B() -> Query).
        if isinstance(expanded, (FunctionRef, MethodInvocation)):
            with self.context.inlined_library(owner_lib):
                deeper, deeper_lib = self._expand_user_function_ast(
                    expanded, _depth=_depth + 1
                )
            if deeper is not None:
                return (deeper, deeper_lib if deeper_lib is not None else owner_lib)
        return (expanded, owner_lib)

    def _stored_list_define_ref(self, node: Any) -> Optional[Tuple[str, Any]]:
        """Return ``(define_name, DefinitionMeta)`` if *node* references a stored-list
        define (local ``Identifier`` or included ``Library."Define"``), else ``None``."""
        if isinstance(node, Identifier) and not identifier_binds_a_query_alias(self.context, node):
            meta = self.context.definition_meta.get(node.name)
            if meta is not None and getattr(meta, "stores_list_value", False) and not meta.has_resource:
                return (node.name, meta)
        elif is_included_library_property(node, self.context):
            prefixed = f"{node.source.name}.{node.path}"
            meta = self.context.definition_meta.get(prefixed)
            if meta is not None and getattr(meta, "stores_list_value", False) and not meta.has_resource:
                return (prefixed, meta)
        return None

    def _included_define_cql_ast(self, node: Any) -> Optional[Any]:
        """The authored CQL AST of an included library's define (``Helper."X"``).

        ``LibraryInfo.definitions`` holds the translated SQL, not the CQL; the CQL
        body is read from the library's parsed statements (CR-010).
        """
        if not is_included_library_property(node, self.context):
            return None
        prefixed = f"{node.source.name}.{node.path}"
        ast_def = getattr(self.context, "_definition_cql_asts", {}).get(prefixed)
        if ast_def is not None:
            return ast_def
        lib_info = (getattr(self.context, "includes", None) or {}).get(node.source.name)
        for statement in getattr(lib_info, "library_ast", None).statements if lib_info is not None else ():
            if getattr(statement, "name", None) == node.path and getattr(statement, "expression", None) is not None:
                return statement.expression
        return None

    def _translate_stored_list_define_aggregate(
        self, name: str, arg: Any, def_name: str, meta: Any
    ) -> Optional[SQLExpression]:
        """Translate an aggregate over a stored-list define (local or included).

        Shared choke point for local ``Identifier`` and included ``Library."Define"``
        stored-list defines (CR-010): handles expand/collapse JSON-array-string defines,
        unit-aware Quantity lists (FHIR4-108), non-null Count, FHIR4-114 typed numeric
        dispatch (exact Decimal / Integer overflow-to-null), and statistical aggregates.
        """
        cql_type = str(getattr(meta, "cql_type", "") or "")
        source_sql = self.translate(arg, usage=ExprUsage.SCALAR)
        # Iteration 7 QA-011 / CR-010: expand/collapse stored-list defines
        # hold a JSON array STRING in the CTE value column (the UDF output
        # shape). Look up the authored AST in both local and included libraries.
        _def_ast_json = getattr(self.context, "_definition_cql_asts", {}).get(def_name)
        if _def_ast_json is None and is_included_library_property(arg, self.context):
            _def_ast_json = self._included_define_cql_ast(arg)
        if (
            isinstance(_def_ast_json, FunctionRef)
            and (_def_ast_json.name or "").lower() in ("expand", "collapse")
        ):
            if name.lower() == "count":
                return SQLFunctionCall(name="json_array_length", args=[source_sql])
            source_sql = SQLFunctionCall(
                name="from_json",
                args=[source_sql, SQLLiteral(value='["VARCHAR"]')],
            )
        # FHIR4-108: a Quantity list is summed and compared UNIT-aware.
        if _list_element_is_quantity(cql_type):
            _quantity = self._translate_list_aggregate_dispatch(
                name, source_sql, {"Quantity"},
            )
            if _quantity is not None:
                return _quantity
        if name.lower() == "count":
            filtered = SQLFunctionCall(
                name="list_filter",
                args=[source_sql, SQLLambda(param="_v", body=SQLUnaryOp(
                    operator="IS NOT NULL",
                    operand=SQLIdentifier(name="_v"),
                    prefix=False,
                ))],
            )
            return self._count_non_null(filtered)
        # FHIR4-114: typed dispatcher runs BEFORE generic list_* fallbacks so
        # Sum/Avg preserve exact Decimal arithmetic and Integer/Long overflow-to-null.
        _stored_elems = None
        try:
            _stored_elems = self._static_list_element_types(arg)
        except Exception:  # noqa: BLE001 - conservative inference
            _stored_elems = None
        _concrete_elems = {
            t for t in (_stored_elems or set())
            if t not in (None, "Null", "Any")
        }
        if _concrete_elems:
            source_sql = self._numeric_element_list(source_sql, _concrete_elems)
            _typed = self._translate_list_aggregate_dispatch(
                name, source_sql, _stored_elems,
            )
            if _typed is not None:
                return _typed
        _def_list_func = {
            "min": "list_min",
            "max": "list_max",
            "sum": "list_sum",
            "avg": "list_avg",
        }.get(name.lower())
        if _def_list_func is not None:
            return SQLFunctionCall(name=_def_list_func, args=[source_sql])
        return self._translate_list_aggregate_dispatch(
            name, source_sql, _stored_elems,
        )

    def _translate_scalar_function_argument(
        self, argument: Any, *, single_list_overload: bool = False
    ) -> SQLExpression:
        """A SCALAR function argument (the generic fallback of ``_translate_function_ref``).

        AMUX-281 (R3): a navigation substituted by ``_expand_query_valued_fluent_args``
        (``Coalesce([Observation].one().status, 'x')``) lowered to an UNCORRELATED rows
        subquery, so every patient read whichever row the whole corpus held. Developer's
        Guide 4.8 (Promotion and Demotion): "Whenever an operation that expects a
        singleton is passed a list, the list may be demoted to a singleton using
        singleton from" — the demotion also adds the patient correlation (see
        ``_apply_singleton_from``).

        Only the SUBSTITUTED navigation is demoted (the ``_fhir4ds_substituted_navigation``
        mark): a query the AUTHOR wrote as the argument keeps its previous translation
        (AMUX-281 review REV-002/REV-003 — changing authored query arguments here
        altered unrelated behaviour). A call whose single argument is a LIST overload
        (single-argument ``Coalesce``, FHIR4-44) is never demoted: the parameter is
        List<T>, not a singleton.
        """
        from ...parser.ast_nodes import Query as _Query

        if (
            single_list_overload
            or not isinstance(argument, _Query)
            or not getattr(argument, "_fhir4ds_substituted_navigation", False)
        ):
            return self.translate(argument, usage=ExprUsage.SCALAR)
        return self._apply_singleton_from(self.translate(argument, usage=ExprUsage.SCALAR))

    def _translate_function_ref(self, func: FunctionRef, boolean_context: bool = False) -> SQLExpression:
        """Translate a CQL function call to SQL via the function registry."""
        from ...translator.function_registry import (
            SimpleRename, ParameterizedTranslation, PreTranslateStrategy,
        )
        func = self._expand_query_valued_fluent_args(func)
        name = func.name
        arity = len(func.arguments) if func.arguments else 0
        # FHIR4-105: a reference to a define whose navigation holds at most one element
        # is that navigation (``Upper("Gen")`` is ``Upper(Patient.gender)``).
        _operands = [self._as_scalar_navigation(argument) for argument in (func.arguments or [])]
        if any(_operand is not None for _operand in _operands):
            arguments = list(func.arguments)
            for index, _operand in enumerate(_operands):
                if _operand is not None:
                    arguments[index] = _operand
            func = FunctionRef(name=func.name, arguments=arguments)
        # WP-20: a list consumer sees `X as List<T>` on a reference as X itself
        # (`Count("G" as List<String>)` is `Count("G")`).
        _list_casts = [self._list_cast_source(argument) for argument in (func.arguments or [])]
        if any(_cast is not None for _cast in _list_casts):
            arguments = list(func.arguments)
            for index, _cast in enumerate(_list_casts):
                if _cast is not None:
                    arguments[index] = _cast
            func = FunctionRef(name=func.name, arguments=arguments)
        bare_lower = name.rsplit(".", 1)[-1].lower() if "." in name else name.lower()

        # CQL 1.5 Appendix B-A: MinValue(T)/MaxValue(T) are compile-time
        # constants for Integer, Long, Decimal, Date, DateTime, and Time.
        # Fold them to literals instead of passing the call through to SQL
        # (which surfaces as a DuckDB Catalog Error at execution). Unknown
        # type operands raise a typed TranslationError, not a silent
        # passthrough.
        if bare_lower in ("minvalue", "maxvalue") and len(func.arguments) == 1:
            return self._translate_min_max_value(bare_lower, func.arguments[0])

        # CQL-10 HISTORIAN QA-002: statically-known incompatible operands for
        # the CQL arithmetic operator family must raise a typed
        # TranslationError (CQL 1.5 §16 has no String/Boolean overloads and
        # Table 9-E defines no implicit String/Boolean -> numeric conversion).
        # Previously this split three ways: silent null (Exp/Ln/Log/
        # High/LowBoundary), raw DuckDB BinderException (Abs/Floor/Ceiling),
        # and raw Conversion Error (HighBoundary precision argument).
        if bare_lower in _ARITHMETIC_FN_STATIC_GUARDS:
            self._validate_static_arithmetic_operands(func, bare_lower)

        # Special handling for First/Last with Query args — must check BEFORE
        # translating args so we can use window functions for deterministic ordering.
        # WP-59 Item 4: a multi-argument call `first(xs, n)` / `last(xs, n)` is a
        # library-defined function when declared (expand it before built-in dispatch
        # or function_registry can shadow it); otherwise invalid arity.
        if name.lower() in ("first", "last") and len(func.arguments) > 1:
            _exp_lib_fl, _exp_lib_fl_owner = self._expand_user_function_ast(func)
            if _exp_lib_fl is not None:
                with self.context.inlined_library(_exp_lib_fl_owner):
                    return self.translate(_exp_lib_fl, boolean_context=boolean_context)
            raise TranslationError(
                f"'{name}' takes a single List<T> argument (got {len(func.arguments)})."
            )

        if name.lower() in ("first", "last") and len(func.arguments) == 1:
            arg = func.arguments[0]
            # WP-59 Item 1: expand library-defined query/retrieve-bodied functions
            # (`First(Helper.SimpleObs())`, `First(SimpleObs())`) inside the owning
            # library's scope so window ordering and patient correlation apply.
            _exp_fl, _exp_fl_lib = self._expand_user_function_ast(arg)
            if _exp_fl is not None:
                with self.context.inlined_library(_exp_fl_lib):
                    return self._translate_function_ref(
                        FunctionRef(name=name, arguments=[_exp_fl]),
                        boolean_context=boolean_context,
                    )
            # Bare retrieves (e.g. First([Observation])) resolve to a Retrieve
            # CTE placeholder; LIST_EXTRACT on the placeholder references the
            # CTE as a column without a FROM clause. Build a correlated
            # per-patient subquery instead, mirroring the aggregate path below.
            if isinstance(arg, Retrieve):
                return self._translate_first_last_over_retrieve(
                    arg, first=name.lower() == "first"
                )
            if isinstance(arg, Query):
                # FHIR4-107: `First/Last(<filtered navigation>)` is ONE navigation.
                _fused = self._filtered_navigation_list(arg)
                if _fused is not None:
                    return SQLFunctionCall(
                        name="LIST_EXTRACT",
                        args=[_fused, SQLLiteral(value=1 if name.lower() == "first" else -1)],
                    )
                # A SORTED list-valued query must not be read through `list()`: that
                # aggregate does not in general keep its input's ORDER BY once the input
                # is large (150k+ elements answered a wrong, run-dependent element). The
                # window path takes the row from the ordered select instead. `from Q sort
                # by …` arrives as the parser's transparent wrapper, whose own `sort` is
                # empty, so look through it (WP-44).
                _sorted_query = self._transparent_wrapper_inner_query(arg)
                if _sorted_query is None or not isinstance(_sorted_query, Query):
                    _sorted_query = arg
                if self._is_list_typed_ast(arg) and not _sorted_query.sort:
                    source = _coerce_query_rows_to_list(self.translate(arg, usage=ExprUsage.LIST))
                    return SQLFunctionCall(
                        name="LIST_EXTRACT",
                        args=[source, SQLLiteral(value=1 if name.lower() == "first" else -1)],
                    )
                direction = "ASC" if name.lower() == "first" else "DESC"
                return self._translate_first_last_with_window(arg, direction=direction)
            # Definition references (e.g. First(ObsList) with `define
            # ObsList: [Observation]`, or included `First(Helper."Encs")`) resolve
            # through _translate_identifier/_translate_property, whose SCALAR usage
            # yields a LIMIT-1 single-row subquery that LIST_EXTRACT would reduce
            # to NULL. Resource-backed (RESOURCE_ROWS) definitions need the same
            # correlated list subquery the bare-retrieve path builds.
            if isinstance(arg, Identifier):
                cte_name = self._definition_resource_cte_name(arg.name)
                if cte_name is not None:
                    return self._translate_first_last_over_cte(
                        cte_name, first=name.lower() == "first", define_name=arg.name
                    )
            if is_included_library_property(arg, self.context):
                _inc_arg = func.arguments[0]
                prefixed_name = f"{_inc_arg.source.name}.{_inc_arg.path}"
                _inc_meta = self.context.definition_meta.get(prefixed_name)
                if (
                    _inc_meta is not None
                    and getattr(_inc_meta, "has_resource", False)
                    and getattr(_inc_meta, "shape", None) is RowShape.RESOURCE_ROWS
                ):
                    return self._translate_first_last_over_cte(
                        cte_name=prefixed_name,
                        first=name.lower() == "first",
                        define_name=prefixed_name,
                    )

        # CQL Message (§22.15): intercept before generic arg translation so
        # the severity-fold decision can see the AST (CQL-22 doctrine:
        # identifier-referenced severities must reach CQLMessage so runtime
        # Error severity stops evaluation — even when the identifier
        # statically resolves to a string literal via the V22-QA-001
        # scalar-define inlining).
        if name.lower() == "message" and len(func.arguments) == 5:
            arg_nodes = list(func.arguments)
            self._validate_message_signature_args(arg_nodes)
            args = [self.translate(a) for a in arg_nodes]
            sev_node = func.arguments[3]
            # Only DEFINITION references keep the CQLMessage wrapper;
            # parameter references (with compile-time defaults) fold per
            # the pinned ParameterSeverity expectation, and unresolved
            # identifiers translate to SQLParameterRef/getvariable below.
            sev_is_define_ref = (
                isinstance(sev_node, Identifier)
                and sev_node.name not in self.context.parameters
                and self._definition_source_ast(sev_node.name) is not None
            )
            return self._translate_message(
                args, severity_was_identifier=sev_is_define_ref
            )

        # Step 1: Check for pre-translate strategies (aggregates on Queries, maximum/minimum)
        function_registry = self._get_function_registry()
        pre_strategy = function_registry.get_pre_translate(name, arity)
        if pre_strategy is not None:
            result = pre_strategy.translator(func, self)
            if result is not None:
                return result
            # Fall through if pre-translate returns None (not applicable)

        if name.lower() == "children" and len(func.arguments) == 1:
            arg = self._translate_structural_traversal_arg(func.arguments[0])
            return SQLFunctionCall(name="cqlChildren", args=[arg])

        if name.lower() == "descendants" and len(func.arguments) == 1:
            arg = self._translate_structural_traversal_arg(func.arguments[0])
            return SQLFunctionCall(name="cqlDescendants", args=[arg])

        # Phase 3 (medterm4ds subsumption): CQL §20.4 ``Descendents(Code)`` —
        # when a closure table is loaded AND the argument statically resolves
        # to a code reference, emit a SQL list of (system, code) pairs pulled
        # from the closure table. When no closure table is loaded, fall
        # through to the existing identity macro (preserves the byte-identical
        # baseline — INV-1).
        if (
            name.lower() == "descendents"
            and len(func.arguments) == 1
            and getattr(self.context, "closure_table_loaded", False)
        ):
            list_result = self._translate_descendents_closure(func.arguments[0])
            if list_result is not None:
                return list_result

        # Step 2: Translate arguments. Literal/static definition aliases used
        # as conversion inputs should keep their scalar expression shape instead
        # of becoming patient-correlated CTE lookups.
        arg_nodes = list(func.arguments)
        if bare_lower == "combine" and arg_nodes:
            self._validate_static_string_list_operand(arg_nodes[0], "Combine")
            if len(arg_nodes) > 1:
                self._validate_static_string_operand(arg_nodes[1], "Combine")
        elif bare_lower == "concatenate":
            for arg_node in arg_nodes:
                self._validate_static_string_operand(arg_node, "Concatenate")
        elif bare_lower in {"lower", "upper", "tochars"} and arg_nodes:
            self._validate_static_string_operand(arg_nodes[0], name)
        elif bare_lower in {
            "endswith",
            "startswith",
            "matches",
            "positionof",
            "lastpositionof",
            "split",
            "splitonmatches",
        }:
            for arg_node in arg_nodes[:2]:
                self._validate_static_string_operand(arg_node, name)
        elif bare_lower == "replacematches":
            for arg_node in arg_nodes[:3]:
                self._validate_static_string_operand(arg_node, name)
        elif bare_lower == "substring" and arg_nodes:
            self._validate_static_string_operand(arg_nodes[0], "Substring")
        elif bare_lower == "indexer" and arg_nodes:
            self._validate_static_string_operand(arg_nodes[0], "Indexer")
        elif bare_lower == "message":
            self._validate_message_signature_args(arg_nodes)
        elif bare_lower in {"skip", "take", "head", "tail"} and len(arg_nodes) >= 2:
            count_type = self._infer_static_cql_type_for_logical_operand(arg_nodes[1])
            normalized_count_type = (count_type or "Any").split(".")[-1]
            if normalized_count_type not in {"Any", "Integer"}:
                raise TranslationError(
                    f"CQL {name} count argument must be Integer; got {count_type}"
                )
        if bare_lower in {"first", "last", "length", "tail", "skip", "take", "head", "singletonfrom", "slice"} and arg_nodes:
            # CQL-19 SKEPTIC QA-002: for a stored-list define reference
            # (`define G: Patient.name.given; Tail(G)`), inline the SOURCE
            # AST only when the alias is NOT itself a stored-list CTE —
            # inlining a dynamic-list define loses the per-patient stored
            # list and the operator sees a scalar subquery instead
            # (Tail -> [], Length -> 1, Take -> nested list).
            _alias_stored = self._stored_list_define_ref(arg_nodes[0])
            if _alias_stored is None:
                source_node = self._definition_ast_for_identifier(arg_nodes[0])
                if source_node is not None and self._is_list_typed_ast(source_node):
                    arg_nodes[0] = source_node
        static_inline_functions = {
            "canconvert",
            "canconvertquantity",
            "coalesce",
            "convertquantity",
            "convertstoboolean",
            "convertstodate",
            "convertstodatetime",
            "convertstodecimal",
            "convertstointeger",
            "convertstolong",
            "convertstoquantity",
            "convertstoratio",
            "convertstostring",
            "convertstotime",
            "isfalse",
            "isnotnull",
            "isnull",
            "istrue",
            "toboolean",
            "toconcept",
            "todate",
            "todatetime",
            "todecimal",
            "tointeger",
            "tolong",
            "toquantity",
            "toratio",
            "tostring",
            "totime",
        }
        if name.lower() in static_inline_functions:
            for idx, arg_node in enumerate(arg_nodes):
                source_node = self._static_conversion_source_node(arg_node)
                if source_node is not None:
                    arg_nodes[idx] = source_node
        if name.lower() == "coalesce" and len(arg_nodes) == 1:
            source_node = self._definition_ast_for_identifier(arg_nodes[0])
            if isinstance(source_node, Query):
                arg_nodes[0] = source_node
        if name.lower() == "coalesce" and len(arg_nodes) >= 2:
            # CQL §Coalesce: the scalar overload set is closed at five
            # arguments (2..5 scalar signatures plus one List<T> signature;
            # "more than 5 inputs must be represented as list"), and all
            # arguments must be implicitly castable to a common type.
            # Integer/Long/Decimal and String have no common implicit
            # conversion, so a static mix of string-family and numeric-family
            # operands is a translation error — regardless of argument order
            # (DuckDB's COALESCE binder accepts or rejects mixed types
            # order-dependently, which is not a spec-grounded behavior).
            _validate_coalesce_scalar_arity(len(arg_nodes))
            _STRING_FAMILY = {"String"}
            _NUMERIC_FAMILY = {"Integer", "Long", "Decimal"}
            seen_families = set()
            for arg_node in arg_nodes:
                arg_type = (self._infer_static_cql_type_for_logical_operand(arg_node) or "Any").split(".")[-1]
                if arg_type in _STRING_FAMILY:
                    seen_families.add("String")
                elif arg_type in _NUMERIC_FAMILY:
                    seen_families.add("Numeric")
            if seen_families == {"String", "Numeric"}:
                raise TranslationError(
                    "Coalesce arguments must be implicitly castable to a "
                    "common type; String and Integer/Long/Decimal are not"
                )
        if name.lower() in {"istrue", "isfalse"} and len(arg_nodes) == 1:
            args = [self._translate_boolean_test_operand(arg_nodes[0])]
        elif (
            bare_lower in {"tail", "skip", "take", "head", "length", "singletonfrom", "indexof"}
            and arg_nodes
            and (
                self._is_list_typed_ast(arg_nodes[0])
                or self._list_operator_source_is_retrieve_shaped(arg_nodes[0])
            )
        ):
            # CQL-19 EXPLORER QA-002: retrieve-shaped list-operator operands
            # (bare retrieves, resource-define aliases, retrieve unions,
            # query returns) lower rows-shaped; materialize them into the
            # per-patient element list before the macro wrap. First/Last
            # keep their existing window-function paths over queries.
            _full_list = self._list_operator_full_list_source(arg_nodes[0])
            if _full_list is not None:
                args = [_full_list]
            # CQL-19 SKEPTIC QA-002 / WP-59 Item 2b: a stored-list define reference
            # (local or included) already translates (SCALAR) to the whole element
            # list held in its CTE value column — do NOT rows-coerce it.
            elif self._stored_list_define_ref(arg_nodes[0]) is not None:
                args = [self.translate(arg_nodes[0], usage=ExprUsage.SCALAR)]
            else:
                args = [_coerce_query_rows_to_list(self.translate(arg_nodes[0], usage=ExprUsage.LIST))]
            args.extend(self.translate(arg, usage=ExprUsage.SCALAR) for arg in arg_nodes[1:])
        elif bare_lower in {"first", "last", "length", "tail", "skip", "take", "head", "singletonfrom", "slice"} and arg_nodes and self._is_list_typed_ast(arg_nodes[0]):
            # CQL-19 SKEPTIC QA-002 / WP-59 Item 2b: a stored-list define reference
            # (local or included) already translates (SCALAR) to the whole element
            # list held in its CTE value column — do NOT rows-coerce it.
            if self._stored_list_define_ref(arg_nodes[0]) is not None:
                args = [self.translate(arg_nodes[0], usage=ExprUsage.SCALAR)]
            else:
                args = [_coerce_query_rows_to_list(self.translate(arg_nodes[0], usage=ExprUsage.LIST))]
            args.extend(self.translate(arg, usage=ExprUsage.SCALAR) for arg in arg_nodes[1:])
        else:
            _reject_non_integer_temporal_components(name, arg_nodes)
            # AMUX-281 review REV-001: single-argument Coalesce is the List<T> overload
            # (FHIR4-44) — its one argument is a list, never a demoted singleton.
            _single_list_overload = bare_lower == "coalesce" and len(arg_nodes) == 1
            args = [
                self._translate_scalar_function_argument(
                    arg, single_list_overload=_single_list_overload
                )
                for arg in arg_nodes
            ]

        # CQL-19 SKEPTIC QA-001/QA-002/QA-005: the list-argument family
        # (First/Last/Length/Tail/Skip/Take/SingletonFrom — CQL 1.5 §10.x)
        # must operate on the full element list. Dynamic multi-valued FHIR
        # properties lower to scalar fhirpath_text (first-node truncation);
        # promote to the list-valued fhirpath projection. No-op for every
        # non-fhirpath_text operand.
        if (
            bare_lower in {"first", "last", "length", "tail", "skip", "take", "head", "singletonfrom"}
            and args
        ):
            from ...translator.expressions._utils import _promote_fhirpath_text_list
            args[0] = _promote_fhirpath_text_list(args[0])
            # QA-D03-002/003: the same family over an expand/collapse
            # JSON-array source needs the native list, not its text
            # (`Length(expand …)` was `array_length(VARCHAR)`,
            # `Take(expand …, 1)` sliced a character).
            args[0] = _coerce_json_list_source(args[0])

        # CQL 1.5 logical spec CanConvert(x, T): true iff x can be converted
        # to T. Lower to the same runtime check the ConvertsToT family uses
        # (ConvertsToT(x)) rather than silently passing an unregistered
        # function through to SQL.
        if name.lower() == "canconvert" and len(func.arguments) == 2:
            _CAN_CONVERT_TARGETS = {
                "boolean": "ConvertsToBoolean",
                "integer": "ConvertsToInteger",
                "long": "ConvertsToLong",
                "decimal": "ConvertsToDecimal",
                "string": "ConvertsToString",
                "date": "ConvertsToDate",
                "datetime": "ConvertsToDateTime",
                "time": "ConvertsToTime",
                "quantity": "ConvertsToQuantity",
                "ratio": "ConvertsToRatio",
            }
            target_name = self._type_spec_name(func.arguments[1])
            if target_name is None:
                raise TranslationError(
                    "CQL CanConvert requires a type specifier as its second argument"
                )
            bare_target = target_name.split(".")[-1].lower()
            macro_name = _CAN_CONVERT_TARGETS.get(bare_target)
            if macro_name is None:
                raise TranslationError(
                    f"CQL CanConvert has no supported conversion check for target type '{target_name}'"
                )
            return SQLFunctionCall(name=macro_name, args=[args[0]])

        # CQL ToString(Ratio) must use the round-trippable ratio text form,
        # not the implementation JSON used internally for Ratio values.
        if name.lower() in {"tostring", "convertstostring"} and len(args) == 1:
            static_source = self._static_structural_type_name(func.arguments[0])
            if name.lower() == "convertstostring":
                if not _static_type_supports_string_conversion(static_source):
                    return SQLLiteral(value=False)
            elif (
                static_source == "Quantity"
                or _is_quantity_expression(args[0])
                or self._is_cql_quantity_expr(func.arguments[0])
            ):
                return SQLFunctionCall(
                    name="QuantityToString",
                    args=[_ensure_parse_quantity(args[0])],
                )
            elif static_source == "Ratio" or _is_ratio_expression(args[0]):
                return SQLFunctionCall(name="RatioToString", args=args)
            elif not _static_type_supports_string_conversion(static_source):
                return SQLNull()

        # Step 2a: CQL Round — half-up semantics via custom macros
        # 1-arg → Round(x), 2-arg → RoundTo(x, precision)
        # CQL 2.0 Quantity overloads (FHIR-51030): Round(2.54 'cm') → 3 'cm'
        # — round the value, preserve the unit verbatim.
        if name == "Round" and args and func.arguments:
            _is_qty = (
                func.arguments
                and self._is_cql_quantity_expr(func.arguments[0])
            ) or _is_quantity_expression(args[0])
            if _is_qty:
                if len(args) == 1:
                    return SQLFunctionCall(name="RoundQuantity", args=args)
                if len(args) == 2:
                    return SQLFunctionCall(name="RoundQuantityTo", args=args)
            if args:
                number_arg = self._fhirpath_number_projection(args[0])
                if number_arg is not None:
                    args = [number_arg, *args[1:]]
                else:
                    args = [_numeric_arg_for_uncertain_helper(args[0]), *args[1:]]
            if len(args) == 1:
                return SQLFunctionCall(name="Round", args=args)
            elif len(args) == 2:
                return SQLFunctionCall(name="RoundTo", args=args)

        if name == "Truncate" and len(args) == 1:
            number_arg = self._fhirpath_number_projection(args[0])
            if number_arg is not None:
                args = [number_arg]
            else:
                args = [_numeric_arg_for_uncertain_helper(args[0])]
            return SQLFunctionCall(name="Truncate", args=args)

        # Step 2a2: ToConcept — ensure argument is VARCHAR for the UDF
        # If argument is a struct_pack (legacy), wrap in to_json()
        # json_object() already returns VARCHAR, no wrapping needed
        if name == "ToConcept" and len(args) == 1:
            arg = args[0]
            if isinstance(arg, SQLArray):
                return SQLFunctionCall(
                    name="ToConceptFromList",
                    args=[
                        SQLArray(
                            elements=[
                                SQLCast(expression=item, target_type="VARCHAR")
                                for item in arg.elements
                            ]
                        )
                    ],
                )
            if isinstance(arg, SQLFunctionCall) and arg.name == "struct_pack":
                arg = SQLFunctionCall(name="to_json", args=[arg])
            return SQLFunctionCall(name="ToConcept", args=[arg])

        # Step 2b: Quantity-aware routing for numeric functions
        # CQL Abs/Negate on Quantity must use UDF, not SQL ABS() macro
        if name == "Abs" and len(args) == 1:
            raw_arg = func.arguments[0]
            # CQL §16 Abs: "If the result of taking the absolute value of the
            # input cannot be represented (e.g. Abs(minimum Integer)), the
            # result is null." Detect both literal-spelled forms
            # (-(-2147483648) / -(-9223372036854775808L)) and FunctionRef
            # forms (minimum Integer / minimum Long). Without this guard,
            # Abs(minimum Integer) lowers to TRY(system.abs(-2147483648)),
            # which DuckDB evaluates to 2147483648 (a valid BIGINT after
            # auto-promotion) instead of NULL.
            if (
                isinstance(raw_arg, UnaryExpression)
                and raw_arg.operator == "-"
                and isinstance(raw_arg.operand, Literal)
                and not isinstance(raw_arg.operand.value, bool)
                and (
                    (raw_arg.operand.type == "Integer" and raw_arg.operand.value == 2147483648)
                    or (raw_arg.operand.type == "Long" and raw_arg.operand.value == 9223372036854775808)
                )
            ):
                return SQLNull()
            if (
                isinstance(raw_arg, FunctionRef)
                and raw_arg.name == "minimum"
                and len(raw_arg.arguments) == 1
                and isinstance(raw_arg.arguments[0], (Identifier, NamedTypeSpecifier))
                and str(getattr(raw_arg.arguments[0], "name", "")).split(".")[-1].lower()
                in {"integer", "long"}
            ):
                return SQLNull()
            if _is_quantity_expression(args[0]) or self._is_cql_quantity_expr(func.arguments[0]):
                return SQLFunctionCall(name="quantityAbs", args=[_ensure_parse_quantity(args[0])])
            # CQL §16.1: Abs(Integer)→Integer / Abs(Long)→Long; "if the
            # absolute value cannot be represented, the result is null".
            # Typed narrowing via TRY_CAST nulls out-of-extent results for
            # ANY statically integral operand (not just the literal shapes
            # guarded above), e.g. Abs(-2147483648 - 0) → NULL.
            abs_static_type = self._static_structural_type_name(raw_arg)
            if abs_static_type == "Integer":
                return SQLCast(
                    expression=SQLFunctionCall(name="TRY", args=[
                        SQLFunctionCall(name="system.abs", args=[args[0]])
                    ]),
                    target_type="INTEGER",
                    try_cast=True,
                )
            if abs_static_type == "Long":
                return SQLCast(
                    expression=SQLFunctionCall(name="TRY", args=[
                        SQLFunctionCall(name="system.abs", args=[args[0]])
                    ]),
                    target_type="BIGINT",
                    try_cast=True,
                )

        # Step 2c: CQL Length — polymorphic over String and List
        # CQL §20.16: Length on list returns count, null list → 0
        # CQL §17.5: Length on string returns char count, null string → null
        if name == "Length" and len(args) == 1:
            raw_arg = func.arguments[0]
            is_list = _is_list_returning_sql(args[0]) or self._is_list_typed_ast(raw_arg)
            if is_list:
                return SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(name="array_length", args=args),
                        SQLLiteral(0),
                    ],
                )

        # Step 2c2: CQL Size — polymorphic over List and Interval
        # Size(list)     → number of elements, null list → 0  (CQL §12.4)
        # Size(interval) → interval width via interval_size UDF (CQL §19.18)
        if name == "Size" and len(args) == 1:
            raw_arg = func.arguments[0]
            if isinstance(raw_arg, Interval):
                return SQLFunctionCall(name="interval_size", args=args)
            # CQL-17 SKEPTIC QA-001: Statically-typed-aware dispatch.
            # The Interval AST check above only catches literal Interval[...]
            # operands. Operands such as `null as Interval<Integer>` parse to
            # a BinaryExpression(operator='as', ..., right=IntervalTypeSpecifier)
            # and must also route to interval_size, otherwise they fall through
            # to the List Size branch (COALESCE(array_length, 0)) which
            # silently returns 0 instead of null per CQL §19.18
            # ("If the argument is null, the result is null").
            operand_type = self._static_structural_type_name(raw_arg)
            if operand_type and operand_type.startswith("Interval<"):
                return SQLFunctionCall(name="interval_size", args=args)
            return SQLFunctionCall(
                name="COALESCE",
                args=[
                    SQLFunctionCall(name="array_length", args=args),
                    SQLLiteral(0),
                    ],
                )

        if name in {"HighBoundary", "LowBoundary"} and args:
            boundary_call = SQLFunctionCall(name=name, args=args)
            source_type = self._bare_cql_type_name(
                self._static_structural_type_name(func.arguments[0])
            )
            if source_type in {"Integer", "Long", "Decimal"}:
                # CQL §16.7/§16.13: Decimal boundary results are exact
                # Decimals (fill-and-truncate per the HL7 reference
                # implementation, scale 8). DECIMAL(38,8) transport preserves
                # 28-significant-digit exactness and the fixture-mandated
                # scale-8 rendering (LowBoundaryDecimal expects 1.58700000);
                # a DOUBLE cast corrupts >15-significant-digit values
                # (CQL-10 HISTORIAN QA-001).
                return SQLCast(
                    expression=SQLCast(
                        expression=boundary_call,
                        target_type="VARCHAR",
                    ),
                    target_type="DECIMAL(38, 8)",
                    try_cast=True,
                )
            return boundary_call

        if name.lower() == "indexof" and len(args) == 2:
            if any(
                isinstance(arg, SQLNull) or (isinstance(arg, SQLLiteral) and arg.value is None)
                for arg in args
            ):
                return SQLNull()
            def _query_rows_as_index_list(source: SQLSelect) -> SQLExpression:
                if not source.columns:
                    return SQLArray([])
                first_col = source.columns[0]
                if isinstance(first_col, tuple):
                    first_expr = first_col[0]
                elif isinstance(first_col, SQLAlias):
                    first_expr = first_col.expr
                else:
                    first_expr = first_col
                value_alias = "__cql_indexof_value"
                projected = SQLSelect(
                    columns=[SQLAlias(expr=first_expr, alias=value_alias)],
                    from_clause=source.from_clause,
                    joins=source.joins,
                    where=source.where,
                    group_by=source.group_by,
                    having=source.having,
                    order_by=source.order_by,
                    limit=source.limit,
                    distinct=source.distinct,
                )
                value_ref = SQLQualifiedIdentifier(parts=["_cql_indexof_source", value_alias])
                return SQLSubquery(query=SQLSelect(
                    columns=[SQLFunctionCall(
                        name="COALESCE",
                        args=[
                            SQLFunctionCall(name="list", args=[value_ref]),
                            SQLArray(elements=[]),
                        ],
                    )],
                    from_clause=SQLAlias(
                        expr=SQLSubquery(query=projected),
                        alias="_cql_indexof_source",
                    ),
                ))

            index_args = list(args)
            # CQL-18 SKEPTIC relaunch QA-004: dynamic multi-valued FHIR
            # properties lower to scalar fhirpath_text (first-node
            # truncation); IndexOf (CQL 1.5 §10.13) needs the full list.
            from ...translator.expressions._utils import _promote_fhirpath_text_list
            index_args[0] = _promote_fhirpath_text_list(index_args[0])
            source_arg = index_args[0]
            # FHIR4-70: a multi-row element-rows define (`define Ids:
            # ([Condition] C return C.id) X`) reaches here as the SCALAR
            # `LIMIT 1` lookup, so the rows-to-list coercion below built a
            # ONE-ELEMENT list and CQLIndexOf answered 0 for whichever row the
            # LIMIT kept and -1 for every other member — a SILENT WRONG
            # ANSWER. Materialize the whole per-patient element list instead
            # (FHIR4-65 doctrine: consumers materialize, the define keeps its
            # row CTE) and skip the rows-to-list wrap that keys off the
            # scalar-subquery shape. SKIP IT EXPLICITLY (FHIR4-109): the wrap
            # is shape-based (`isinstance(source_arg, SQLSubquery)`), and the
            # materialized list is now a CORRELATED VALUE LOOKUP — also a
            # subquery — so a shape test alone re-wraps the list into
            # `list([the whole list])` and every IndexOf answers -1.
            _multi_row_list = None
            _gate = getattr(self, "_multi_row_define_list", None)
            if _gate is not None and func.arguments:
                _multi_row_list = _gate(func.arguments[0])
            if _multi_row_list is not None:
                index_args[0] = _multi_row_list
                source_arg = _multi_row_list
            # CQL-18 HISTORIAN QA-001: a reference to a PATIENT_SCALAR
            # List-typed define already lowers to a scalar subquery whose
            # value column IS the element list. Wrapping it in the
            # rows-to-list coercion below would nest list-in-list and every
            # IndexOf lookup would miss (-1).
            _list_typed_define_ref = False
            # WP-61 item 2: `_stored_list_define_name` also names an INCLUDED
            # stored-list define (`IndexOf(Helper."Givens", 'Zara')`), a Property.
            _idx_name = self._stored_list_define_name(func.arguments[0]) if func.arguments else None
            if _idx_name is not None:
                _idx_meta = self.context.definition_meta.get(_idx_name)
                if (
                    _idx_meta is not None
                    and not _idx_meta.has_resource
                    and getattr(_idx_meta, "stores_list_value", False)
                ):
                    index_args[0] = self.translate(
                        func.arguments[0], usage=ExprUsage.SCALAR
                    )
                    _list_typed_define_ref = True
            if not _list_typed_define_ref and _multi_row_list is None:
                if isinstance(source_arg, SQLSubquery) and isinstance(source_arg.query, SQLSelect):
                    index_args[0] = _query_rows_as_index_list(source_arg.query)
                elif isinstance(source_arg, SQLSelect):
                    index_args[0] = _query_rows_as_index_list(source_arg)
            # Dispatch to the temporal-aware IndexOf variant when the list and
            # element are both temporal-typed (Date/DateTime/Time). Mirrors the
            # existing _list_contains_call dispatch for Contains/In. CQL §IndexOf
            # uses equality semantics, so timezone-normalized DateTimes and
            # precision-mismatched comparisons must reach cqlDateTimeEqual.
            list_arg = index_args[0]
            elem_arg = index_args[1]
            list_ast = func.arguments[0] if len(func.arguments) >= 1 else None
            elem_ast = func.arguments[1] if len(func.arguments) >= 2 else None
            if (
                hasattr(self, "_use_temporal_list_contains")
                and list_ast is not None
                and elem_ast is not None
                and self._use_temporal_list_contains(list_ast, elem_ast)
            ):
                return SQLFunctionCall(name="CQLIndexOfTemporal", args=[list_arg, elem_arg])
            return SQLFunctionCall(name="CQLIndexOf", args=index_args)

        # CQL 2.0 Slice(list [, start [, end]]) — registered macro with
        # default params (start=0, end=length); args already list-coerced
        # and promoted by the list-family handling above.
        if bare_lower == "slice" and 1 <= len(args) <= 3:
            return SQLFunctionCall(name="Slice", args=args)

        # CQL 2.0 Tail with count (FHIR-40612): last-n elements — lower to
        # the TailN macro (the zero-arg Tail macro keeps its 1.5 "all but
        # first" semantics and 1-arg arity). Head(list, n) already passes
        # through to the 2-arg Head macro registered in macros/list.py.
        if bare_lower == "tail" and len(args) == 2:
            return SQLFunctionCall(name="TailN", args=args)

        # CQL 2.0 Comparable(Quantity, Quantity) (FHIR-55384): both
        # operands must arrive as Quantity JSON — apply the implicit
        # Integer/Long/Decimal -> Quantity('1') conversion (Table 9-E)
        # to non-quantity-shaped operands.
        if bare_lower == "comparable" and len(args) == 2:
            from ..expressions._operators import _quantity_operand_for_arithmetic
            args = [
                _quantity_operand_for_arithmetic(
                    arg, _is_quantity_expression(arg)
                )
                for arg in args
            ]
            return SQLFunctionCall(name="Comparable", args=args)

        # Step 3: Check registry for simple renames and parameterized translations
        strategy = function_registry.get(name, arity)
        if isinstance(strategy, SimpleRename):
            return SQLFunctionCall(name=strategy.sql_name, args=args)
        if isinstance(strategy, ParameterizedTranslation):
            return strategy.translator(args, self.context)

        # Step 4: Non-fluent library-qualified functions with fluent AST builders
        _NONFLUENT_TO_FLUENT = {"ToPrevalenceInterval": "prevalenceInterval"}
        bare_name = name.rsplit(".", 1)[-1] if "." in name else name
        fluent_name = _NONFLUENT_TO_FLUENT.get(bare_name)
        if fluent_name and func.arguments:
            fluent_translator = self.context.fluent_translator
            if fluent_translator:
                resource_arg = self.translate(func.arguments[0])
                extra_args = [self.translate(a) for a in func.arguments[1:]]
                arg_resource_type = self._infer_resource_type(func.arguments[0])
                try:
                    return fluent_translator.translate_fluent_call(
                        resource_expr=resource_arg,
                        function_name=fluent_name,
                        args=extra_args,
                        context=self.context,
                        resource_type=arg_resource_type,
                    )
                except NotImplementedError:
                    pass

        # Step 4.5: Check if this is a promoted function call (non-fluent style)
        # For non-fluent calls like FunctionName(alias, ...) where alias maps to a
        # promoted source CTE, use the function promotion CTE lookup instead of inlining.
        if func.arguments and isinstance(func.arguments[0], Identifier):
            _promoted = self._try_promoted_function_lookup(name, func.arguments[0])
            if _promoted is not None:
                return _promoted

        # Step 5: Try function inliner for library-defined functions
        inliner = self.context.function_inliner
        if inliner:
            # AMUX-167 Stage 1: when the call's argument types are all known
            # and exactly one declared overload is the least-converting one,
            # expand that overload; the by-name lookup otherwise. An exact type
            # match therefore wins over an implicit conversion (CQL 1.5
            # Developer's Guide "Conversion Precedence") — including the
            # Decimal argument that must not reach an Integer overload, Table
            # 9-E defining no Decimal -> Integer conversion at all.
            # 9-E defining no Decimal -> Integer conversion at all.
            # strict: `A(1)` against A(Long) and A(Decimal) converts equally and
            # is the ambiguous resolution error of Function Resolution; the
            # by-name lookup would silently run the last-declared overload.
            resolved = choose_call_overload(self.context, name, func.arguments or [], strict=True)
            expanded_cql = inliner.expand_function(
                name,
                None,
                func.arguments,
                overload=(
                    inliner.function_def_for(resolved.function, resolved.library_name)
                    if resolved is not None
                    else None
                ),
            )
            if expanded_cql is not None:
                # FHIR4-116: the body is translated in ITS library's scope.
                with self.context.inlined_library(self._library_of_function(name)):
                    return self.translate(expanded_cql)

        # WP-29: the CalculateAgeIn* family has fixed arities (CQL 1.5
        # §22.21): `CalculateAgeInYears(birthDate)` takes ONE argument and
        # `CalculateAgeInYearsAt(birthDate, asOf)` TWO. Neither is registered
        # — a correct call passes through to the UDF below — so a call with
        # another arity used to reach DuckDB as a raw binder error. Placed
        # after the inliner so a library-defined function of the same name
        # keeps winning.
        _calculate_age = _CALCULATE_AGE_OPERATORS.get(name.lower())
        if _calculate_age is not None and len(func.arguments) != _calculate_age[1]:
            from ...errors import TranslationError as _TE

            _display, _arity, _age_in_name = _calculate_age
            if _arity == 2:
                raise _TE(
                    f"CQL '{_display}' takes two arguments, the birth date and the "
                    f"as-of date: {_display}(birthDate, asOf) is the age of that birth "
                    f"date at that date. The age of the patient in context at one "
                    f"date is {_age_in_name}(asOf)."
                )
            raise _TE(
                f"CQL '{_display}' takes one argument, the birth date: "
                f"{_display}(birthDate) is the age of that birth date today. The age "
                f"of the patient in context today is {_age_in_name}()."
            )

        # Step 6: Collapse/Expand (need access to both raw CQL and translated args)
        if name.lower() == "collapse" and args:
            return self._translate_collapse(func, args)
        if name.lower() == "expand" and func.arguments:
            result = self._translate_expand(func)
            if result is not None:
                return result

        # Step 6.5: FHIRCommon ext(element, url) → fhirpath_text(element, "extension.where(url='URL')")
        if bare_name == "ext" and len(args) == 2:
            url_arg = args[1]
            url_val = getattr(url_arg, 'value', None) if hasattr(url_arg, 'value') else None
            if url_val and isinstance(url_val, str):
                escaped_url = escape_fhirpath_string_literal(url_val)
                fhirpath_expr = f"extension.where(url='{escaped_url}')"
                return SQLFunctionCall(
                    name="fhirpath_text",
                    args=[args[0], SQLLiteral(fhirpath_expr)],
                )

        # Step 6.6: Combine with separator → CombineSep macro
        # DuckDB doesn't support macro overloading, so 2-arg Combine needs
        # to use the CombineSep macro instead.
        if bare_name == "Combine" and args:
            def _query_rows_as_list(source: SQLSelect) -> SQLExpression:
                if not source.columns:
                    return SQLNull()
                first_col = source.columns[0]
                if isinstance(first_col, tuple):
                    first_expr = first_col[0]
                elif isinstance(first_col, SQLAlias):
                    first_expr = first_col.expr
                else:
                    first_expr = first_col
                value_alias = "__cql_combine_value"
                projected = SQLSelect(
                    columns=[SQLAlias(expr=first_expr, alias=value_alias)],
                    from_clause=source.from_clause,
                    joins=source.joins,
                    where=source.where,
                    group_by=source.group_by,
                    having=source.having,
                    order_by=source.order_by,
                    limit=source.limit,
                    distinct=source.distinct,
                )
                value_ref = SQLQualifiedIdentifier(parts=["_cql_combine_source", value_alias])
                return SQLSubquery(query=SQLSelect(
                    columns=[SQLFunctionCall(name="list", args=[value_ref])],
                    from_clause=SQLAlias(
                        expr=SQLSubquery(query=projected),
                        alias="_cql_combine_source",
                    ),
                ))

            combine_args = list(args)
            source_arg = combine_args[0]
            # FHIR4-106: a multi-row define (`define Ids: ([Observation] O return O.id)`)
            # lowers through the generic definition lookup to
            # `(SELECT sub.value FROM "Ids" … LIMIT 1)` — ONE row wearing a list's
            # clothes. `_query_rows_as_list` below would then wrap `list(...)` around a
            # single-row query, so `Combine(Ids, '|')` answered the FIRST id instead of
            # joining them all (three ids -> 'o1'). Route it through the same FHIR4-65
            # gate `in`/`contains` use, which materialises the WHOLE per-patient list.
            _combine_multi_row = self._multi_row_define_list(func.arguments[0])
            # WP-30: an INLINE query source (`Combine([Patient] P return P.id,
            # '|')`) lowered through `_query_rows_as_list` below with NO patient
            # correlation — the private wrap copies the uncorrelated select
            # verbatim, so every patient was answered from EVERY patient's rows
            # (measured: 'p2|p1|p3' for all three patients; a male patient
            # answered with the female patient's id). The list operators'
            # source materializer builds the same per-patient list AND
            # correlates CTE-backed sources, like Count/First/Length do.
            _combine_query_list = (
                self._list_operator_full_list_source(func.arguments[0])
                if isinstance(func.arguments[0], Query)
                else None
            )
            # WP-26: a navigation on the context resource is the list it names.
            # Inline, a multi-valued navigation lowers to the scalar `fhirpath_text`
            # call, which holds only the FIRST element; the list-returning
            # `fhirpath` UDF holds the list. By reference, a stored-list define's
            # one-row lookup ALREADY is the element list — the wrap below turned
            # it into a list of one list, and the macro rejected it at run time.
            from ...parser.ast_nodes import Identifier as _CombineIdentifier
            from ...parser.ast_nodes import Property as _CombineProperty
            from ...translator.expressions._utils import _promote_fhirpath_text_list

            # A navigation that holds at most ONE element (`Patient.gender`) is a
            # String, not a List<String>: keep its scalar lowering so the typed
            # error below fires, exactly as before (the FHIR4-89 typing answers;
            # the scalar marker of FHIR4-91 is not set for this shape).
            _combine_is_scalar_navigation = (
                isinstance(func.arguments[0], _CombineProperty)
                and self._navigation_holds_one_element(func.arguments[0])
            )
            _combine_navigation_list = (
                source_arg
                if _combine_is_scalar_navigation
                else _promote_fhirpath_text_list(source_arg)
            )
            # WP-61 item 2: the name resolver also answers for an INCLUDED stored-list
            # define (`Combine(Helper."Givens", ',')`), which is a Property, not an
            # Identifier — it was wrapped as a list of rows and rejected at run time.
            _combine_is_stored_list = self._stored_list_define_name(func.arguments[0]) is not None
            if _combine_multi_row is not None:
                combine_args[0] = _combine_multi_row
                source_arg = _combine_multi_row
            elif _combine_query_list is not None:
                combine_args[0] = _combine_query_list
                source_arg = _combine_query_list
            elif _combine_is_stored_list and isinstance(source_arg, SQLSubquery):
                # The define's one-row lookup is the list; nothing to wrap.
                pass
            elif _combine_navigation_list is not source_arg:
                combine_args[0] = _combine_navigation_list
                source_arg = _combine_navigation_list
            elif isinstance(source_arg, SQLSubquery) and isinstance(source_arg.query, SQLSelect):
                combine_args[0] = _query_rows_as_list(source_arg.query)
            elif isinstance(source_arg, SQLSelect):
                combine_args[0] = _query_rows_as_list(source_arg)
            # CQL-12 HISTORIAN QA-001: fail fast when the Combine source is a
            # scalar fhirpath extraction. A multi-valued navigation was promoted
            # to its list above (WP-26); what is left here is a navigation that
            # holds ONE element (FHIR4-91 marks it, so it is not promoted) or
            # another scalar `fhirpath_*` call. Emitting a scalar as the Combine
            # source binds the macro's list_filter lambda against a scalar and
            # fails much later with an opaque DuckDB BinderException at execution
            # time. Per the no-silent-fallback rule and the QA-004
            # `[Resource].field` guard doctrine, raise a typed, actionable
            # TranslationError at translate time instead.
            if isinstance(source_arg, SQLFunctionCall) and str(
                getattr(source_arg, "name", "")
            ).startswith("fhirpath_"):
                from ...errors import TranslationError as _TE

                raise _TE(
                    "CQL string operator 'Combine' requires a List<String> source, "
                    "but this argument is a single value, not a list: a navigation "
                    "that holds one element lowers to a scalar. Combine joins the "
                    "elements of a list; to combine several values, collect them "
                    "in a list or a query first (e.g. Combine(([Patient] P return "
                    "P.name.given), '+'))."
                )
            if len(combine_args) == 2:
                return SQLFunctionCall(name="CombineSep", args=combine_args)
            if len(combine_args) == 1:
                return SQLFunctionCall(name="Combine", args=combine_args)

        # Step 7: Fallback — a name the translator does not know. It may still be a
        # function or macro the CONNECTION provides (a CQL macro registered by the
        # UDF layer, a DuckDB builtin); that is passed through. Otherwise it is an
        # unresolved invocation: CQL 1.5 Developer's Guide 2.3 "Function Resolution"
        # — "the invocation must refer to a locally defined function, or a CQL system
        # function". AMUX-275 #3: such a name used to pass through too and fail at
        # execution with an opaque `Catalog Error: Scalar Function with name … does
        # not exist`.
        # A library-qualified name cannot be a connection-provided function: CQL 1.5
        # (Author's Guide, Includes) resolves `Alias.F` in the INCLUDED library, and an
        # include no loader resolved has no source at all (context.is_include_unresolved,
        # QA8-001). It used to pass through as raw SQL and fail at execution with
        # `Binder Error: Referenced column "FHIRHelpers" was not found` (v0.0.33 round 2).
        qualifier = name.split(".", 1)[0] if "." in name else ""
        if qualifier and self.context.is_include_unresolved(qualifier):
            raise TranslationError(
                f"Function '{name}' is declared by the included library '{qualifier}', whose "
                "source was not loaded: no library loader was given to the translator. Pass "
                "include_paths=[<directory holding FHIRHelpers.cql>] to evaluate_measure, call "
                "set_library_loader(...) on CQLToSQLTranslator, or use a PackageLibraryLoader."
            )
        if not self._connection_knows_function(name):
            raise TranslationError(
                f"Unknown CQL function '{name}'. CQL 1.5 (Developer's Guide 2.3, Function "
                "Resolution) requires the invocation to refer to a locally defined function "
                "or a CQL system function. Check the spelling and that every library that "
                "declares it is included."
            )
        logger.debug("Function '%s' passed through to SQL as a connection-provided function", name)
        return SQLFunctionCall(name=name, args=args)

    def _connection_knows_function(self, name: str) -> bool:
        """True when the translation connection provides ``name`` as a function or macro.

        True, and the unknown-function check is not applied, unless the connection is a
        REGISTERED fhir4ds connection: without a connection the names the SQL target will
        provide cannot be read, and on a bare connection several CQL functions are lowered
        to a UDF-layer SQL name that only `fhir4ds.register` provides (`Head`, `Latest`,
        `CalculateAgeInYearsAt`, ...).
        """
        import duckdb

        wanted = name.lower()
        known = self.context.sql_function_names
        if known is None:
            connection = self.context.connection
            if connection is None:
                return True
            try:
                known = {
                    str(row[0]).lower()
                    for row in connection.execute(
                        "SELECT DISTINCT lower(function_name) FROM duckdb_functions()"
                    ).fetchall()
                }
            except duckdb.Error as exc:
                # Only a DuckDB failure of the catalog read is best-effort (a
                # closing connection): say so, loudly, and pass the name through.
                logger.warning("Could not read duckdb_functions(); function names are not checked: %s", exc)
                return True
            # Only a REGISTERED connection can answer: it carries the fhir4ds functions and
            # macros. A bare connection lacks the UDF layer, and the translator deliberately
            # passes several CQL functions through to it (`CalculateAgeInYearsAt`, `ToRatio`,
            # `Skip`, ...); on such a connection the name is passed through as before.
            if _REGISTERED_CONNECTION_MARKER not in known:
                return True
            self.context.sql_function_names = known
        return wanted in known

    # ------------------------------------------------------------------
    # Phase 3 (medterm4ds subsumption): closure-aware Descendents(Code).
    # ------------------------------------------------------------------
    def _translate_descendents_closure(self, code_arg_node) -> Optional[SQLExpression]:
        """Emit a SQL list literal of descendant (system, code) pairs.

        Returns ``None`` when ``code_arg_node`` does not statically resolve
        to a code reference (caller falls back to the identity macro).

        The returned SQL selects from ``terminology_closure`` and shapes the
        output as a list of JSON structs so it composes with the rest of the
        CQL ``Code`` / ``Concept`` machinery. Reflexive rows (the seed itself
        being a descendant of itself) are inserted by the closure builder, so
        the seed code is always present in the result set.
        """
        from ...translator.expressions._operators import (
            _operand_is_type_specifier,
        )

        if _operand_is_type_specifier(code_arg_node):
            return None

        # Reuse the inline code-ref resolver from _operators.
        code_info = self._resolve_code_ref_inline(code_arg_node)
        if not code_info:
            return None
        entries = self._code_entries_static(code_info)
        if not entries:
            return None

        from ...duckdb.udf.system_resolver import SystemResolver
        from ..types import SQLRaw

        # Build a UNION ALL of SELECTs across every seed code (Concept fan-out).
        # Each branch returns descendant (system, code) pairs from the closure
        # table; the outer query wraps them into a JSON list.
        parts: list[str] = []
        for entry in entries:
            sys_url = entry.get("codesystem", "") or entry.get("system", "")
            sys_n = SystemResolver.normalize(sys_url) or sys_url
            code = entry.get("code", "")
            # Use SQLLiteral.to_sql() for proper single-quote escaping (matches
            # the pattern in _translate_code_is_op). Defense-in-depth: avoids
            # the fragile manual chr(39)+chr(39) f-string pattern.
            sys_sql = SQLLiteral(value=sys_n).to_sql()
            code_sql = SQLLiteral(value=code).to_sql()
            parts.append(
                "SELECT _tc.descendant_system AS system, _tc.descendant_code AS code "
                "FROM terminology_closure _tc "
                f"WHERE _tc.ancestor_system = {sys_sql} "
                f"AND _tc.ancestor_code = {code_sql}"
            )
        union = " UNION ALL ".join(parts)
        # Wrap into a list of structs to match the CQL ``list<Code>`` shape.
        sql = (
            "(SELECT list(struct_pack(system := _d.system, code := _d.code)) "
            f"FROM ({union}) _d)"
        )
        return SQLRaw(raw_sql=sql)

    # ── Aggregate pre-translate strategy ──────────────────────────────────
    def _translate_aggregate_pre(self, func: FunctionRef, translator) -> Optional[SQLExpression]:
        """Pre-translate strategy for CQL aggregate functions on Query sources.

        Returns a SQL expression if the aggregate applies to a Query/FunctionRef/
        Property-on-Query, or None to fall through to standard arg translation.
        """
        # FHIR4-107: `Count(<filtered navigation>)` counts ONE navigation. The
        # row-aggregate path below lowers the query's scalar value column and
        # does not bind for a navigation on the context resource.
        if (
            len(func.arguments) == 1
            and func.name.rsplit(".", 1)[-1].lower() == "count"
            and isinstance(func.arguments[0], Query)
        ):
            _fused = self._filtered_navigation_list(func.arguments[0])
            if _fused is not None:
                # FHIRPath `count()` of an empty navigation is 0, not null.
                return SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(name="ARRAY_LENGTH", args=[_fused, SQLLiteral(value=1)]),
                        SQLLiteral(value=0),
                    ],
                )
        _CQL_AGG_TO_SQL = {
            "anytrue": "bool_or",
            "alltrue": "bool_and",
            "anyfalse": "bool_and",   # AnyFalse = NOT AllTrue → uses bool_and with NOT
            "allfalse": "bool_or",    # AllFalse = NOT AnyTrue → uses bool_or with NOT
            "min": "MIN",
            "max": "MAX",
            "sum": "SUM",
            "avg": "AVG",
            "count": "COUNT",
            "median": "system.median",
            "mode": "MODE",
            "stddev": "system.stddev_samp",
            "stddevpop": "system.stddev_pop",
            "variance": "system.var_samp",
            "populationstddev": "system.stddev_pop",
            "populationvariance": "system.var_pop",
            "product": "system.product",
        }
        name = func.name
        if not func.arguments:
            return None
        # CQL-21 EXPLORER QA-003: the CQL keyword is `Average`, but every
        # downstream aggregate map/dispatcher keys on `avg`. Without this
        # normalization the lookup missed and a raw `Average(...)` SQL call
        # leaked through, failing at execution with a DuckDB Catalog error.
        if name.lower() == "average":
            name = "Avg"
        from ...parser.ast_nodes import Query as CQLQuery, ListExpression, Retrieve, DistinctExpression
        arg = func.arguments[0]
        # WP-33: an aggregate over a list PARAMETER aggregates the parameter's VALUE. The
        # static dispatch below knows list literals and defines, not parameter references:
        # `Sum("Q List")` reached the row-aggregate fallback (`SUM(TRY_CAST([3, 4, 5] AS
        # DOUBLE))` beside the patient column) and `Min` answered the list itself, in every
        # binding. The reference is replaced by the list it stands for — the default's own
        # AST, or the authored spelling of a supplied value — before that dispatch.
        parameter_list = self._parameter_list_reference_ast(arg)
        if parameter_list is not None:
            arg = parameter_list

        # WP-59 Item 1 (was WP-58): expand library-defined functions (local
        # FunctionRef AND included-library MethodInvocation such as
        # `Helper.SimpleObs()`) inside their owning library's scope BEFORE
        # aggregate dispatch so query/retrieve/union bodies flow through the
        # patient-correlated and return-dedup aggregate lowerings instead of
        # falling through to uncorrelated `SELECT COUNT(*) FROM "Observation"`.
        if isinstance(arg, DistinctExpression):
            _exp_distinct, _exp_distinct_lib = self._expand_user_function_ast(arg.source)
            if _exp_distinct is not None:
                with self.context.inlined_library(_exp_distinct_lib):
                    return self._translate_aggregate_pre(
                        FunctionRef(
                            name=func.name,
                            arguments=[DistinctExpression(source=_exp_distinct)],
                        ),
                        translator,
                    )
        else:
            _exp_arg, _exp_arg_lib = self._expand_user_function_ast(arg)
            if _exp_arg is not None:
                with self.context.inlined_library(_exp_arg_lib):
                    return self._translate_aggregate_pre(
                        FunctionRef(name=func.name, arguments=[_exp_arg]),
                        translator,
                    )

        self._validate_static_aggregate_argument(name, arg)

        # AMUX-275 #1: First/Last/SingletonFrom select ONE element (Appendix B 10.8:
        # "returns the first element in a list"). An aggregate over a selected element of
        # a BARE RETRIEVE is the singleton case of the §5.5.1 list promotion (Count is its
        # null test), never a row aggregate: `Count(First([Observation]))` was `COUNT(_val)`
        # over the retrieve's rows (a GROUP BY binder error) and the method form
        # `Count(([Observation]).first())` counted every row. Only a Retrieve argument: a
        # QUERY argument (`Count(First(from [Observation] O return O.id))`) is answered by
        # the row-aggregate path below, over the query's `LIMIT 1` subquery.
        if _selects_from_bare_retrieve(arg):
            return None

        if name.lower() == "geometricmean":
            usage = ExprUsage.LIST if isinstance(arg, (CQLQuery, FunctionRef)) else ExprUsage.SCALAR
            source_sql = self.translate(arg, usage=usage)
            if isinstance(source_sql, (SQLSelect, SQLSubquery)):
                source_sql = _coerce_query_rows_to_list(source_sql)
            if isinstance(source_sql, SQLArray) or _is_list_returning_sql(source_sql):
                return SQLFunctionCall(name="GeometricMean", args=[source_sql])

        agg_func = _CQL_AGG_TO_SQL.get(name.lower())
        if agg_func is None:
            return None
        # CQL §20.3-20.4: AllFalse/AnyFalse negate their base aggregate
        _negate_result = name.lower() in ("allfalse", "anyfalse")

        def _maybe_negate(expr: SQLExpression) -> SQLExpression:
            """Wrap with NOT for AllFalse/AnyFalse (CQL §20.3-20.4)."""
            if _negate_result:
                return SQLUnaryOp(operator="NOT", operand=expr)
            return expr

        def _singleton_aggregate(element: SQLExpression) -> Optional[SQLExpression]:
            """Lower an aggregate over ONE value (implicit ``List<T>`` promotion).

            FHIR4-69 / CQL 1.5 §5.5.1: a statically non-list operand ``x`` is
            promoted to ``{ x }``, so the aggregate family over it is the
            singleton case — ``Count`` is a null test, the rest are identities.
            Returns ``None`` so the caller can fall through for every aggregate
            whose singleton semantics are NOT an identity (AllTrue/AnyTrue/…,
            Median/StdDev/Variance/Product/GeometricMean), which keep their
            existing lowering.
            """
            lower_name = name.lower()
            if lower_name == "count":
                return SQLCase(
                    when_clauses=[(
                        SQLUnaryOp(
                            operator="IS NULL",
                            operand=element,
                            prefix=False,
                        ),
                        SQLLiteral(value=0),
                    )],
                    else_clause=SQLLiteral(value=1),
                )
            if lower_name in ("sum", "min", "max", "avg"):
                return element
            return None

        # Named scalar list definitions keep their CQL list type in metadata,
        # but translating the identifier directly in aggregate context produces
        # a scalar CTE lookup. Inline literal Quantity lists here so the
        # unit-aware aggregate path is preserved.
        if isinstance(arg, Identifier):
            symbol = self.context.lookup_symbol(arg.name)
            symbol_expr = getattr(symbol, "ast_expr", None) if symbol else None
            if (
                symbol_expr is not None
                and (
                    _is_list_returning_sql(symbol_expr)
                    or (
                        isinstance(symbol_expr, SQLQualifiedIdentifier)
                        and len(symbol_expr.parts) == 2
                        and symbol_expr.parts[1] == "__acc"
                    )
                )
            ):
                source_sql = self.translate(arg, usage=ExprUsage.SCALAR)
                if name.lower() == "count":
                    filtered = SQLFunctionCall(
                        name="list_filter",
                        args=[source_sql, SQLLambda(param="_v", body=SQLUnaryOp(
                            operator="IS NOT NULL",
                            operand=SQLIdentifier(name="_v"),
                            prefix=False,
                        ))],
                    )
                    return self._count_non_null(filtered)
                list_func = {
                    "min": "list_min",
                    "max": "list_max",
                    "sum": "list_sum",
                    "avg": "list_avg",
                }.get(name.lower())
                if list_func is not None:
                    return SQLFunctionCall(name=list_func, args=[source_sql])

            # FHIR4-63: a QUERY ALIAS always binds ONE element per iteration
            # (CQL 1.5 §Query), so every aggregate over it is the SINGLETON
            # case, and a singleton list makes the family an identity:
            #
            #   Count(x)            -> 0 when the element is null, else 1
            #   Sum/Min/Max/Avg(x)  -> the element value itself
            #
            # It is never a count of the SOURCE ROWS. Without this branch the
            # aggregate fell through to `_translate_count` / the generic
            # function path and emitted a raw SQL row aggregate in WHERE or
            # lambda scope: `COUNT(C.resource)` inside a query WHERE gives
            # "WHERE clause cannot contain aggregates!", and `COUNT(G)` inside
            # the `_lt_<alias>` unnest scope gives "Aggregate with only
            # constant parameters has to be bound in the root subquery".
            #
            # Query sources register an alias either as a table alias
            # (`add_alias(alias, table_alias=...)` — resource rows or projected
            # values) or as an element placeholder (`add_alias(alias,
            # ast_expr=SQLIdentifier(name="_lt_<alias>"))`). Both resolve to a
            # single element through `_translate_identifier(SCALAR)`.
            #
            # REV-009: the element binding is the UNQUOTED spelling only — a
            # double-quoted `"N"` names the library definition of that name, so
            # the aggregate is over the DEFINE's list, not over one element.
            if (
                identifier_binds_a_query_alias(self.context, arg)
                and arg.name not in self.context.promoted_definitions
                and (
                    getattr(symbol, "table_alias", None)
                    or getattr(symbol, "cte_name", None)
                    or symbol_expr is not None
                )
            ):
                element = self.translate(arg, usage=ExprUsage.SCALAR)
                if not _is_list_returning_sql(element):
                    if name.lower() == "count":
                        return SQLCase(
                            when_clauses=[(
                                SQLUnaryOp(
                                    operator="IS NULL",
                                    operand=element,
                                    prefix=False,
                                ),
                                SQLLiteral(value=0),
                            )],
                            else_clause=SQLLiteral(value=1),
                        )
                    if name.lower() in ("sum", "min", "max", "avg"):
                        return element

            meta = self.context.definition_meta.get(arg.name)
            cql_type = str(getattr(meta, "cql_type", "") or "")
            # CQL-18 HISTORIAN QA-001: PATIENT_SCALAR List-typed defines
            # (static list literals AND promoted dynamic multi-valued
            # properties) store ONE row per patient whose value column holds
            # the whole element list. COUNT(*) over that CTE would always
            # return 1; aggregate over the list value instead
            # (CQL §10.x / §20 Count counts non-null list elements).
            if (
                meta is not None
                and getattr(meta, "stores_list_value", False)
                and not meta.has_resource
            ):
                _stored_res = self._translate_stored_list_define_aggregate(
                    name, arg, arg.name, meta
                )
                if _stored_res is not None:
                    return _stored_res
            # CQL-20 SKEPTIC QA-001/QA-002: element-rows (PATIENT_MULTI_VALUE)
            # defines — one CTE row per list element. Scalar-subquery
            # consumption sees only the FIRST row (Min({120,80}mg) returned
            # 120; Sum silently dropped rows). Materialize the per-patient
            # element LIST and aggregate with CQL list semantics
            # (CQL 1.5 Appendix B Aggregate Functions).
            if (
                meta is not None
                and not getattr(meta, "stores_list_value", False)
                and not getattr(meta, "has_resource", False)
                and (
                    getattr(meta, "shape", None) == RowShape.PATIENT_MULTI_VALUE
                    or (
                        getattr(meta, "shape", None) == RowShape.PATIENT_SCALAR
                        and cql_type.startswith("List<")
                    )
                )
            ):
                _inner = cql_type[5:-1].strip() if (
                    cql_type.startswith("List<") and cql_type.endswith(">")
                ) else ""
                _inner = _FHIR_TO_CQL_TYPE_NAMES.get(_inner.lower(), _inner)
                _row_elems = {_inner} if _inner else None
                if _row_elems is not None and _list_element_is_quantity(cql_type):
                    # FHIR4-108: `List<FHIR.Quantity>` is the same element type as
                    # `List<Quantity>`. Left in its authored spelling it was not
                    # recognised as a Quantity, so Sum fell to a SQL row aggregate
                    # (BinderException GROUP BY) and Min/Max ordered the Quantity
                    # JSON as text.
                    _row_elems = {"Quantity"}
                if _row_elems is None:
                    _def_ast = getattr(self.context, "_definition_cql_asts", {}).get(arg.name)
                    if _def_ast is not None:
                        try:
                            _row_elems = self._static_list_element_types(_def_ast)
                        except Exception:  # noqa: BLE001 - conservative inference
                            _row_elems = None
                if _row_elems:
                    # Prefer inlining the definition expression when it
                    # translates directly to a list value (e.g. literal-list
                    # queries); otherwise materialize the per-patient element
                    # LIST from the define's rows CTE. CTE-backed (retrieve)
                    # sources must use the rows-CTE materialization — the
                    # inline translation carries no patient correlation and
                    # would leak rows across patients.
                    _row_list = None
                    _def_ast = getattr(self.context, "_definition_cql_asts", {}).get(arg.name)
                    if _def_ast is not None:
                        try:
                            _inlined = self.translate(_def_ast, usage=ExprUsage.SCALAR)
                        except Exception:  # noqa: BLE001 - fall back to rows CTE
                            _inlined = None

                        def _is_cte_backed_expr(fc):
                            from ..types import SQLAlias as _SA
                            inner = fc.expr if isinstance(fc, _SA) else fc
                            if isinstance(inner, SQLIdentifier) and inner.quoted:
                                return True
                            if isinstance(inner, RetrievePlaceholder):
                                return True
                            if isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect):
                                return inner.query.from_clause is not None and _is_cte_backed_expr(inner.query.from_clause)
                            return False

                        def _inner_from(expr):
                            from ..types import SQLSubquery as _SQ, SQLSelect as _SS
                            if isinstance(expr, _SQ) and isinstance(expr.query, _SS):
                                return _inner_from(expr.query)
                            if isinstance(expr, _SS):
                                return expr.from_clause
                            return None

                        _inline_from = _inner_from(_inlined) if _inlined is not None else None
                        _inline_ok = (
                            _inlined is not None
                            and (_inline_from is None or not _is_cte_backed_expr(_inline_from))
                        )
                        if _inline_ok and not _is_list_returning_sql(_inlined):
                            from ._utils import _coerce_query_rows_to_list as _cqrl
                            _coerced = _cqrl(_inlined)
                            if _coerced is not _inlined and _is_list_returning_sql(_coerced):
                                _inlined = _coerced
                        if _inline_ok and _is_list_returning_sql(_inlined):
                            _row_list = _inlined
                    if _row_list is None:
                        _row_list = self._element_rows_define_list(arg.name, meta)
                    _dispatched = self._translate_list_aggregate_dispatch(
                        name, _row_list, _row_elems,
                    )
                    if _dispatched is not None:
                        return _dispatched
            if _list_element_is_quantity(cql_type):
                definition_ast = getattr(self.context, "_definition_cql_asts", {}).get(arg.name)
                if definition_ast is not None:
                    source_sql = self.translate(definition_ast, usage=ExprUsage.SCALAR)
                    quantity_result = self._translate_quantity_list_aggregate(name, source_sql)
                    if quantity_result is not None:
                        return quantity_result

            # FHIR4-69: a STATICALLY SCALAR define holds ONE value per patient,
            # so every aggregate over it is the SINGLETON case of the CQL 1.5
            # §5.5.1 implicit `T -> List<T>` promotion (`x` -> `{ x }`).
            # Without this branch the aggregate fell through to
            # `_translate_count` / the generic function path and emitted a raw
            # SQL ROW aggregate over the patient rows:
            #
            #   define "N": 5
            #     Sum("N") -> SUM((SELECT sub.value ...))  -- Binder Error:
            #                 column "patient_id" must appear in the GROUP BY
            #                 clause or must be part of an aggregate function
            #     Count("N") -> (SELECT COUNT(*) FROM "N" AS sub ...)  -- binds,
            #                 but counts ROWS: `define "Nul": (null as
            #                 Integer)` then answers 1 where CQL says 0.
            #
            # Count over a null-valued scalar is the silent-wrong-value half of
            # this defect, which is why the gate below is positive rather than
            # exclusionary (see `_static_scalar_aggregate_define_type`).
            _scalar_type = self._static_scalar_aggregate_define_type(arg.name)
            if _scalar_type is not None:
                # The promoted source is `List<T>`, so Appendix B's element-type
                # rules apply unchanged: `Sum(<String define>)` is still a
                # translation error, not an identity.
                self._validate_static_aggregate_argument(
                    name, arg, element_types={_scalar_type},
                )
                element = self.translate(arg, usage=ExprUsage.SCALAR)
                if not _is_list_returning_sql(element):
                    _singleton = _singleton_aggregate(element)
                    if _singleton is not None:
                        return _singleton

        # FHIR4-69: the same singleton promotion applies to a SCALAR LITERAL
        # operand. `Count(7)` promotes 7 to `{7}` (§5.5.1), so the answer is 1
        # — never `COUNT(7)`, which is a row aggregate over `_patients` and
        # trips DuckDB's GROUP BY binder check on the bare `patient_id`.
        _literal_scalar_type = self._static_scalar_aggregate_literal_type(arg)
        if _literal_scalar_type is not None:
            self._validate_static_aggregate_argument(
                name,
                arg,
                element_types=(
                    None if _literal_scalar_type == "Null" else {_literal_scalar_type}
                ),
            )
            element = self.translate(arg, usage=ExprUsage.SCALAR)
            if not _is_list_returning_sql(element):
                _singleton = _singleton_aggregate(element)
                if _singleton is not None:
                    return _singleton

        # WP-59 Item 2b / CR-010: stored-list defines in INCLUDED libraries
        # (`Count(Helper."Names")`, `Count(Helper."Collapsed")`, `Sum(Helper."Decimals")`)
        # share the exact same stored-list aggregate lowering as local defines —
        # including expand/collapse JSON unwrapping and FHIR4-114 typed numeric dispatch.
        if is_included_library_property(arg, self.context):
            _inc_stored = self._stored_list_define_ref(arg)
            if _inc_stored is not None:
                _inc_name, _inc_meta = _inc_stored
                _stored_res = self._translate_stored_list_define_aggregate(
                    name, arg, _inc_name, _inc_meta
                )
                if _stored_res is not None:
                    return _stored_res

        # Retrieve sources (e.g. Count([Encounter])) need a correlated subquery
        # because the Retrieve translates to a RetrievePlaceholder that Phase 3
        # resolves to a CTE reference.  _wrap_list_aggregate cannot handle
        # placeholders, so we build the subquery directly.
        if isinstance(arg, Retrieve):
            placeholder = self.translate(arg, usage=ExprUsage.LIST)
            agg_col = (
                SQLFunctionCall(name=agg_func, args=[SQLIdentifier(name="*")])
                if agg_func == "COUNT"
                else SQLFunctionCall(name=agg_func, args=[SQLQualifiedIdentifier(parts=["_agg_src", "resource"])])
            )
            _outer_pid = self._correlation_patient_alias()
            correlated = SQLSubquery(query=SQLSelect(
                columns=[agg_col],
                from_clause=SQLAlias(expr=placeholder, alias="_agg_src"),
                where=SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                ),
            ))
            return _maybe_negate(correlated)

        # CQL-19 HISTORIAN QA-001: `Count(<retrieve> union <retrieve>)` — the
        # union translates to a rows-shaped SQLUnion (patient_id, resource
        # branches). The generic COUNT(func) path embeds the 2-column union
        # as a scalar subquery -> BinderException "Subquery returns 2
        # columns". CQL §20.9 Count counts the non-null elements of its list
        # argument; a resource union is a list whose elements are the union
        # rows. Resolve resource-define aliases to their underlying
        # Retrieves (so heterogeneous CTE columns do not collide), then
        # count the union rows in a patient-correlated subquery — the same
        # shape as the single-Retrieve branch above.
        from ...parser.ast_nodes import Retrieve as _UnionRetrieve, Query as _UnionQuery

        def _collect_union_leaves(node, out: list) -> bool:
            # Collect union operand leaves: plain retrieves and QUERY
            # leaves (with-clauses + returns — CMS137) are kept whole;
            # resource-define identifiers resolve to their ASTs.
            if isinstance(node, (_UnionRetrieve, _UnionQuery)):
                out.append(node)
                return True
            if isinstance(node, BinaryExpression) and (getattr(node, "operator", "") or "").strip().lower() in {"union", "|"}:
                return _collect_union_leaves(node.left, out) and _collect_union_leaves(node.right, out)
            if isinstance(node, Identifier):
                meta = self.context.definition_meta.get(node.name)
                if meta is not None and getattr(meta, "has_resource", False):
                    definition_ast = self._definition_ast_for_identifier(node)
                    if definition_ast is not None:
                        return _collect_union_leaves(definition_ast, out)
            return False

        def _union_mentions_stored_list(node) -> bool:
            """True when a set-operation operand is a define that STORES a list value."""
            from ._utils import _definition_stores_list_elements

            if isinstance(node, Identifier):
                return bool(_definition_stores_list_elements(
                    self.context.definition_meta.get(node.name)
                ))
            if isinstance(node, BinaryExpression):
                return _union_mentions_stored_list(node.left) or _union_mentions_stored_list(node.right)
            return False

        def _has_intersect_or_except(node) -> bool:
            """True when a set-operation tree contains `intersect` or `except`."""
            if isinstance(node, BinaryExpression):
                op = (getattr(node, "operator", "") or "").strip().lower()
                if op in {"intersect", "except"}:
                    return True
                return _has_intersect_or_except(node.left) or _has_intersect_or_except(node.right)
            return False

        # CR-012 + QA-D09-003: route row-shaped set operations here when:
        # (a) a stored-list define appears beside a row-shaped operand (CR-012's
        #     mixed shape, which binder-errors on the generic list path), OR
        # (b) the expression uses `intersect`/`except` (QA-D09-003: plain retrieves,
        #     filtered queries, and resource-define aliases under `except`/`intersect`
        #     never worked on the generic list path — DuckDB binder errors in all
        #     audit modes).
        # Pure `union` over filtered queries (`Count((q1) union (q2))`) stays on
        # the generic per-patient list path so its unnest count-evidence twin
        # (`test_evol_v0026_d9_explorer`) is preserved; meanwhile `_operators.py`
        # Case 3b synthesizes resource-id targets for the row-set-op COUNT(*)
        # emitted here too.
        _mixed_only = _union_mentions_stored_list(arg)
        _allow_rows_setop = _mixed_only or _has_intersect_or_except(arg)

        def _resolve_union_leaf(node):
            if isinstance(node, _UnionRetrieve):
                return node
            if (
                isinstance(node, _UnionQuery)
                and getattr(node, "return_clause", None) is None
                and getattr(node, "aggregate", None) is None
                and self._iterates_resource_rows(node)
            ):
                return node if _allow_rows_setop else None
            if (
                isinstance(node, BinaryExpression)
                and (getattr(node, "operator", "") or "").strip().lower()
                in ({"union", "|", "intersect", "except"} if _allow_rows_setop else {"union", "|"})
            ):
                left = _resolve_union_leaf(node.left)
                right = _resolve_union_leaf(node.right)
                if left is None or right is None:
                    return None
                return BinaryExpression(
                    operator=node.operator, left=left, right=right,
                    strict=getattr(node, "strict", False),
                )
            if isinstance(node, Identifier):
                meta = self.context.definition_meta.get(node.name)
                if meta is not None and getattr(meta, "has_resource", False):
                    definition_ast = self._definition_ast_for_identifier(node)
                    if definition_ast is not None:
                        _resolved = _resolve_union_leaf(definition_ast)
                        if _resolved is not None:
                            return _resolved
                    # Resource-backed define whose AST is not itself a
                    # retrieve/union — keep the CTE identifier as the union
                    # operand; the union translation projects
                    # (patient_id, resource) from its CTE.
                    return node
                if meta is not None:
                    # Scalar/value CTE defines: keep the identifier as the
                    # union operand too — the union translation projects
                    # their (patient_id, value/resource) columns. Needed for
                    # CMS137 `Min("First(...) Dates" union "First(...) Dates")`
                    # where the defines are scalar but union-able.
                    return node
            if is_included_library_property(node, self.context):
                prefixed = f"{node.source.name}.{node.path}"
                if prefixed in self.context.definition_meta:
                    return node
            return None


        if (
            agg_func == "COUNT"
            and isinstance(arg, BinaryExpression)
            and (getattr(arg, "operator", "") or "").strip().lower()
            in {"union", "|", "intersect", "except"}
        ):
            resolved = _resolve_union_leaf(arg)
            if resolved is not None:
                union_sql = self.translate(resolved, usage=ExprUsage.LIST)
                if isinstance(union_sql, (SQLUnion, SQLIntersect, SQLExcept)):
                    # Correlate to the PATIENT context: this aggregate can be
                    # a with-clause SOURCE (`with (Count(...) ...) X`) where
                    # resource_alias points at the alias being defined —
                    # self-correlation (mirrors the Min/Max-union branch;
                    # review MEDIUM-4).
                    _outer_pid = self._correlation_patient_alias(include_resource_alias=False)
                    correlated = SQLSubquery(query=SQLSelect(
                        columns=[SQLFunctionCall(name="COUNT", args=[SQLIdentifier(name="*")])],
                        from_clause=SQLAlias(expr=union_sql, alias="_agg_src"),
                        where=SQLBinaryOp(
                            operator="=",
                            left=SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"]),
                            right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                        ),
                    ))
                    return _maybe_negate(correlated)

        # Min/Max over a union (CMS137 `with (Min("A" union "B"))`):
        # the generic scalar path embeds the 2-column union in column
        # position (LEAST(((SELECT ...) UNION (...))) — binder error).
        # Derived table over the rows union + correlated aggregate.
        if (
            agg_func in ("MIN", "MAX")
            and isinstance(arg, BinaryExpression)
            and (getattr(arg, "operator", "") or "").strip().lower() in {"union", "|"}
        ):
            _mm_resolved = _resolve_union_leaf(arg)
            _mm_union = None
            if _mm_resolved is not None:
                _mm_union = self.translate(_mm_resolved, usage=ExprUsage.LIST)
                if isinstance(_mm_union, SQLSubquery) and isinstance(_mm_union.query, SQLUnion):
                    _mm_union = _mm_union.query
                if isinstance(_mm_union, SQLUnion):
                    # Value-column define operands arrive as bare quoted CTE
                    # identifiers; the render-time set-operand normalizer
                    # projects `resource` blindly — for VALUE defines
                    # (First(...) date defines) that feeds raw resource JSON
                    # into the aggregate (CMS137 CAST-AS-TIMESTAMP
                    # conversion error). Replace identifier operands whose
                    # define meta says value-column with subqueries that
                    # project the VALUE column.
                    _new_ops = []
                    for _op in _mm_union.operands:
                        _cand = _op
                        if isinstance(_cand, SQLSubquery) and isinstance(_cand.query, SQLSelect):
                            _cand = _cand.query
                        _cte_name = None
                        if isinstance(_cand, SQLIdentifier) and _cand.quoted:
                            _cte_name = _cand.name
                        elif (
                            isinstance(_cand, SQLSelect)
                            and isinstance(_cand.from_clause, SQLAlias)
                            and isinstance(_cand.from_clause.expr, SQLIdentifier)
                            and _cand.from_clause.expr.quoted
                        ):
                            _cte_name = _cand.from_clause.expr.name
                        elif (
                            isinstance(_cand, SQLSelect)
                            and isinstance(_cand.from_clause, SQLIdentifier)
                            and _cand.from_clause.quoted
                        ):
                            _cte_name = _cand.from_clause.name
                        if _cte_name is not None:
                            _m = self.context.definition_meta.get(_cte_name)
                            if _m is not None and not getattr(_m, "has_resource", False):
                                _vc = getattr(_m, "value_column", None) or "value"
                                _op = SQLSubquery(query=SQLSelect(
                                    columns=[
                                        SQLIdentifier(name="patient_id"),
                                        SQLAlias(
                                            expr=SQLIdentifier(name=_vc),
                                            alias="resource",
                                        ),
                                    ],
                                    from_clause=SQLAlias(
                                        expr=SQLIdentifier(name=_cte_name, quoted=True),
                                        alias="sub",
                                    ),
                                ))
                        _new_ops.append(_op)
                    _mm_union.operands = _new_ops
                if isinstance(_mm_union, SQLUnion):
                    # Correlate to the PATIENT context: this aggregate is
                    # commonly a with-clause SOURCE (`with (Min("A" union
                    # "B")) X`) where resource_alias may already point at
                    # the alias being defined — self-correlation. The union
                    # CTEs are patient-keyed (_pt doctrine).
                    _outer_pid = self._correlation_patient_alias(include_resource_alias=False)
                    correlated = SQLSubquery(query=SQLSelect(
                        columns=[
                            SQLAlias(
                                expr=SQLFunctionCall(
                                    name=agg_func,
                                    args=[SQLQualifiedIdentifier(parts=["_agg_src", "resource"])],
                                ),
                                # Alias the aggregate column: DuckDB fails to
                                # bind the derived table's alias downstream when
                                # the aggregate column is unaliased (misleading
                                # "Referenced table X not found"; verified on
                                # duckdb 1.5.x with a minimal repro).
                                alias="resource",
                            ),
                            # Project patient_id (GROUP BY shape): the with-
                            # clause consumer correlates
                            # <alias>.patient_id = <outer>.patient_id, and the
                            # aggregate-only projection has no patient_id
                            # column (CMS137).
                            SQLAlias(
                                expr=SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"]),
                                alias="patient_id",
                            ),
                        ],
                        from_clause=SQLAlias(expr=_mm_union, alias="_agg_src"),
                        where=SQLBinaryOp(
                            operator="=",
                            left=SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"]),
                            right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                        ),
                        group_by=[SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"])],
                    ))
                    return _maybe_negate(correlated)

        # CMS137: unions whose leaves are QUERIES (with-clauses +
        # returns) cannot use the rows-union fast path — the generic
        # union translation embeds operands in column position.
        # Translate each leaf to its per-patient element list, unnest
        # into rows selects, UNION them, then the correlated COUNT(*).
        _leaves: list = []
        if (
            agg_func == "COUNT"
            and _collect_union_leaves(arg, _leaves)
            and any(isinstance(_leaf, _UnionQuery) for _leaf in _leaves)
        ):
            from ..types import SQLUnion as _SQLUnionU
            from ._utils import _coerce_query_rows_to_list as _cql_rows
            _unnest_selects = []
            _ok = True
            for _leaf in _leaves:
                try:
                    _leaf_sql = self.translate(_leaf, usage=ExprUsage.LIST)
                except TranslationError:
                    # Static validation errors are not "fall back" material.
                    raise
                except Exception:  # noqa: BLE001 - fall back to generic path
                    _ok = False
                    break
                # Patient-correlate the leaf BEFORE coercion: the rows
                # select spans ALL patients; without the correlation every
                # patient counts every row (QI-Core gate over-count on
                # CMS74/CMS149/CMS506). SKIP patient-independent leaves —
                # a list-literal source lowers to a derived unnest table
                # `(SELECT unnest([...]) AS I) AS _list` with NO FROM and
                # no patient_id column; correlating it appends
                # `_list.patient_id = _pt.patient_id` and binder-fails
                # (d3-SKEPTIC v0.0.26: Count((from {null as Integer} I
                # return I))).
                _ls_inner = (
                    _leaf_sql.query if isinstance(_leaf_sql, SQLSubquery)
                    and isinstance(_leaf_sql.query, SQLSelect) else _leaf_sql
                )
                _leaf_from = (
                    _ls_inner.from_clause
                    if isinstance(_ls_inner, SQLSelect) else None
                )
                _leaf_from_expr = (
                    _leaf_from.expr if isinstance(_leaf_from, SQLAlias) else None
                )
                _leaf_row_scoped = isinstance(
                    _leaf_from_expr, (SQLIdentifier, SQLQualifiedIdentifier)
                ) or isinstance(_leaf_from_expr, RetrievePlaceholder) or (
                    # QA-D3H-003 / WP-59 Item 2: a parenthesized set operation
                    # (`((SELECT patient_id, resource FROM ...) UNION|INTERSECT|EXCEPT ...)
                    # AS VE`) is row-scoped too — its branches project patient_id.
                    isinstance(_leaf_from_expr, (SQLUnion, SQLIntersect, SQLExcept))
                ) or (
                    isinstance(_leaf_from_expr, (SQLSubquery, SQLSelect))
                    and (
                        _leaf_from_expr.from_clause is not None
                        if isinstance(_leaf_from_expr, SQLSelect)
                        else _leaf_from_expr.query.from_clause is not None
                    )
                )
                if (
                    _leaf_row_scoped
                    and isinstance(_ls_inner, SQLSelect)
                    and isinstance(_ls_inner.from_clause, SQLAlias)
                    and _ls_inner.from_clause.alias
                ):
                    from ._query import _patient_correlated_where
                    _ls_inner.where = _patient_correlated_where(
                        _ls_inner.where,
                        _ls_inner.from_clause.alias,
                        "_pt",
                    )
                # QA-D3E-001: a query-over-CTE leaf projects
                # `SELECT * FROM "CTE" AS X`; the rows-to-list coercion
                # cannot alias a star (every expanded column would get the
                # alias and the element list would silently hold
                # patient_id values — UNION dedup then undercounts).
                # Rewrite the star to the CTE's element column first,
                # using definition metadata for the schema.
                if (
                    isinstance(_ls_inner, SQLSelect)
                    and _ls_inner.columns
                    and isinstance(_ls_inner.columns[0], SQLIdentifier)
                    and _ls_inner.columns[0].name == "*"
                    and isinstance(_ls_inner.from_clause, SQLAlias)
                    and isinstance(
                        _ls_inner.from_clause.expr,
                        (SQLIdentifier, RetrievePlaceholder),
                    )
                ):
                    _cte_meta = None
                    if isinstance(_ls_inner.from_clause.expr, SQLIdentifier):
                        _cte_meta = self.context.definition_meta.get(
                            _ls_inner.from_clause.expr.name
                        )
                    if _cte_meta is not None:
                        _elem_col = (
                            "resource"
                            if getattr(_cte_meta, "has_resource", False)
                            else "value"
                        )
                        _ls_inner.columns = [SQLQualifiedIdentifier(
                            parts=[_ls_inner.from_clause.alias, _elem_col]
                        )]
                    else:
                        # QA-D4S-001: a plain retrieve-with-where leaf
                        # (`[Procedure: "VS"] P where P.performed during ...`)
                        # lowers to `SELECT * FROM <retrieve CTE> AS P` —
                        # the retrieve CTE is NOT in definition_meta, so the
                        # rewrite above skipped it and the rows-to-list
                        # coercion no-ops on the star (QA-D3E-001 doctrine),
                        # making the whole count-unnest union fall through
                        # to the generic path (BinderException "Subquery
                        # returns N columns"). Retrieve CTEs always project
                        # (patient_id, resource); rewrite the star to the
                        # qualified resource column. Only for leaves whose
                        # FROM is the retrieve itself (placeholder) or whose
                        # AST source is a Retrieve — arbitrary identifier
                        # FROMs keep the prior skip.
                        _leaf_src_expr = getattr(
                            getattr(_leaf, "source", None), "expression", None
                        )
                        if isinstance(_ls_inner.from_clause.expr, RetrievePlaceholder) or (
                            isinstance(_leaf_src_expr, _UnionRetrieve)
                        ):
                            _ls_inner.columns = [SQLQualifiedIdentifier(
                                parts=[_ls_inner.from_clause.alias, "resource"]
                            )]
                _coerced = _cql_rows(_leaf_sql)
                if _coerced is not _leaf_sql:
                    _leaf_sql = _coerced
                # FHIR4-115: a leaf that is a QUERY de-duplicates its own result (CQL 1.5.3
                # "a query returns a list of distinct results"). This IS the list boundary for
                # `Count(<query>)`: `_collect_union_leaves` accepts a bare Query, so a
                # single-source count lands here and the SQL UNION never runs (there is one
                # branch), leaving every duplicate. For a real union the DISTINCT is still
                # per-leaf, which is where the spec puts it.
                _leaf_sql = self._dedup_query_result_list(_leaf, _leaf_sql)
                if not _is_list_returning_sql(_leaf_sql):
                    _ok = False
                    break
                # SQLSubquery so union operands and the final FROM render
                # parenthesized (bare SQLSelect in FROM produces
                # `FROM SELECT ...` — parser error, caught by the QI-Core
                # gate on CMS149).
                _unnest_selects.append(SQLSubquery(query=SQLSelect(
                    columns=[SQLAlias(
                        expr=SQLFunctionCall(name="unnest", args=[_leaf_sql]),
                        alias="_elem",
                    )],
                )))
            if _ok and _unnest_selects:
                _union_body = _unnest_selects[0]
                for _extra in _unnest_selects[1:]:
                    _union_body = _SQLUnionU(
                        operands=[_union_body, _extra], distinct=True,
                    )
                correlated = SQLSubquery(query=SQLSelect(
                    # COUNT(<col>) not COUNT(*): CQL Count counts non-null
                    # elements only (the pre-existing lowering counted
                    # COUNT(_val) over DISTINCT values — COUNT(*) admitted
                    # NULL elements and over-counted; QI-Core gate
                    # CMS74/CMS149/CMS506).
                    columns=[SQLFunctionCall(name="COUNT", args=[SQLIdentifier(name="_elem")])],
                    from_clause=SQLAlias(expr=_union_body, alias="_agg_src"),
                ))
                return _maybe_negate(correlated)

        # Aggregate on distinct(query) — e.g., Count(distinct(query)) (CMS117).
        # Translate the inner query and wrap with COUNT(DISTINCT col) instead of
        # letting DistinctExpression produce list_distinct(LIST(...)) which puts
        # an aggregate inside WHERE clauses and breaks DuckDB.
        if isinstance(arg, DistinctExpression) and isinstance(arg.source, CQLQuery):
            source_sql = self.translate(arg.source, usage=ExprUsage.LIST)
            _distinct_elems = self._static_list_element_types(arg.source)
            # FHIR4-115: `distinct` is CQL equality (§10.2 -> §12.1), and COUNT(DISTINCT col)
            # is a VALUE hash — `Count(distinct (from ({100 'cm', 1 'm'}) Q return Q))`
            # answered 2 where the list has ONE element. FHIR4-118 decides the mechanism by
            # element TYPE (`_distinct_fn_for`): the hash where raw comparison already agrees
            # with CQL equality (Integer/Long/Decimal/String/Boolean/Date/Time — CMS117's
            # `date from …` lists keep the fast path), the CQL-aware `"Distinct"` macro where
            # it does not, and for a subquery's UNKNOWN element types correctness wins.
            if self._distinct_fn_for(_distinct_elems) != "list_distinct":
                # Patient-correlated element list, built by the SAME helper the aggregate
                # branches use (`_wrap_list_aggregate("list", …)` is what injects the
                # `patient_id` predicate) — a list built another way would de-duplicate
                # every patient's rows together.
                _wrapped = self._wrap_list_aggregate("list", source_sql)
                if _wrapped is not None:
                    distinct_list = SQLFunctionCall(name='"Distinct"', args=[SQLFunctionCall(
                        name="COALESCE", args=[_wrapped, SQLArray(elements=[])],
                    )])
                    if name.lower() == "count":
                        filtered = SQLFunctionCall(
                            name="list_filter",
                            args=[distinct_list, SQLLambda(param="_v", body=SQLUnaryOp(
                                operator="IS NOT NULL",
                                operand=SQLIdentifier(name="_v"),
                                prefix=False,
                            ))],
                        )
                        return self._count_non_null(filtered)
                    dispatched = self._translate_list_aggregate_dispatch(
                        name, distinct_list, _distinct_elems,
                    )
                    if dispatched is not None:
                        return _maybe_negate(dispatched)
            result = self._wrap_list_aggregate(agg_func, source_sql)
            if result is not None:
                # Inject DISTINCT into the aggregate function
                if isinstance(result, SQLSubquery) and isinstance(result.query, SQLSelect):
                    for i, col in enumerate(result.query.columns):
                        if isinstance(col, SQLFunctionCall) and col.name == agg_func:
                            result.query.columns[i] = SQLFunctionCall(
                                name=col.name, args=col.args, distinct=True
                            )
                return _maybe_negate(result)

        # Aggregate on distinct(list literal) — e.g., Count(distinct {1,1,2,3}).
        # Use scalar distinct + len instead of SQL COUNT aggregate to avoid
        # missing GROUP BY errors.
        #
        # FHIR4-118: this MUST be the CQL-aware "Distinct" macro, not DuckDB's list_distinct.
        # list_distinct compares the TRANSPORTED values, so {100 'cm', 1 'm'} stayed two
        # elements even though CQL equality makes it one (1.5.3 §10.2 defers to §12.1, where
        # quantities are comparable across units). The operator spelling always used the macro;
        # only these aggregate shortcuts bypassed it, so Count(distinct …) answered differently
        # from Count(distinct <define>) for the same list. Do not swap back for speed: the macro
        # is the semantics, and the lists that reach here are per-patient and small.
        if isinstance(arg, DistinctExpression) and isinstance(arg.source, ListExpression):
            source_sql = self.translate(arg.source, usage=ExprUsage.SCALAR)
            if isinstance(source_sql, SQLArray):
                distinct_list = SQLFunctionCall(
                    name=self._distinct_fn_for(self._static_list_element_types(arg.source)),
                    args=[source_sql],
                )
                if name.lower() == "count":
                    filtered = SQLFunctionCall(
                        name="list_filter",
                        args=[distinct_list, SQLLambda(param="_v", body=SQLUnaryOp(
                            operator="IS NOT NULL",
                            operand=SQLIdentifier(name="_v"),
                            prefix=False,
                        ))],
                    )
                    return self._count_non_null(filtered)
                # FHIR4-118: other aggregates go through the TYPED dispatcher rather than a plain
                # list_sum/list_min/… map. A Quantity list needs the unit-aware helpers — list_sum
                # over quantity JSON is NULL — and an integral Sum must keep its CQL type
                # (FHIR4-114). `distinct_list` is the already-deduped list.
                dispatched = self._translate_list_aggregate_dispatch(
                    name, distinct_list, self._static_list_element_types(arg.source)
                )
                if dispatched is not None:
                    return dispatched

        # Aggregate on distinct(union/except/intersect) — Count(distinct (X union Y)).
        from ...parser.ast_nodes import BinaryExpression as _ASTBinExpr
        if isinstance(arg, DistinctExpression) and isinstance(arg.source, _ASTBinExpr):
            if getattr(arg.source, 'operator', '') in ('union', 'except', 'intersect'):
                source_sql = self.translate(arg.source, usage=ExprUsage.SCALAR)
                if _is_list_returning_sql(source_sql):
                    distinct_list = SQLFunctionCall(
                        name=self._distinct_fn_for(self._static_list_element_types(arg.source)),
                        args=[source_sql],
                    )
                    if name.lower() == "count":
                        filtered = SQLFunctionCall(
                            name="list_filter",
                            args=[distinct_list, SQLLambda(param="_v", body=SQLUnaryOp(
                                operator="IS NOT NULL",
                                operand=SQLIdentifier(name="_v"),
                                prefix=False,
                            ))],
                        )
                        return self._count_non_null(filtered)
                    # FHIR4-118: same reason as the literal branch above — the typed
                    # dispatcher, not a plain list_sum/list_min/… map.
                    dispatched = self._translate_list_aggregate_dispatch(
                        name, distinct_list, self._static_list_element_types(arg.source)
                    )
                    if dispatched is not None:
                        return dispatched

        if isinstance(arg, CQLQuery):
            source_sql = self.translate(arg, usage=ExprUsage.LIST)

            def _query_element_list():
                """The query's result as a per-patient element LIST — de-duplicated per the spec.

                FHIR4-115: CQL 1.5.3 (Author's Guide, Queries -> Shaping) — "By default, a query
                returns a list of distinct results, suppressing duplicates."  A query's RESULT is
                a list, so an aggregate that consumes the query directly IS a list boundary:
                `Count(from ({1,1,2,3,3}) D return D)` is 3 and `Sum` is 6, not 10.

                TWO constraints decide the shape, and both are load-bearing:

                * the list must come from `_wrap_list_aggregate("list", …)` — that is what injects
                  the per-patient correlation, and a list built any other way aggregates every
                  patient's rows (`Min(<query>)` then answers patient 2 with patient 1's value);
                * the de-duplication goes on the LIST, never on the query's inner select — the
                  CMS56 shape (`intervalStart((SELECT DISTINCT …))` over a multi-row set answers
                  something else) and never around the ROW select, which is a scalar subquery
                  over many rows.

                Every branch below builds its list here, so the three aggregate families
                (Quantity-aware, exact-typed numeric, generic) cannot drift apart.
                """
                wrapped = self._wrap_list_aggregate("list", source_sql)
                if wrapped is None:
                    return None
                return self._dedup_query_result_list(arg, SQLFunctionCall(
                    name="COALESCE", args=[wrapped, SQLArray(elements=[])],
                ))

            # CQL-20 SKEPTIC QA-001/QA-002: Quantity-returning queries
            # (`from [Observation] O return O.value as Quantity`) must use the
            # unit-aware Quantity aggregate helpers — row aggregates over the
            # raw quantity JSON compare/sort lexicographically (Min({120,80})
            # returned 120) and TRY_CAST(JSON AS DOUBLE) silently nulls.
            if self._static_list_element_types(arg) == {"Quantity"}:
                quantity_list = _query_element_list()
                if quantity_list is not None:
                    dispatched = self._translate_list_aggregate_dispatch(
                        name, quantity_list, {"Quantity"},
                    )
                    if dispatched is not None:
                        # Mark the result Quantity-typed so downstream
                        # comparisons on the defining CTE reference route
                        # through quantity_compare (MinBP < 140 'mmHg'
                        # previously fell to TRY_CAST(... AS DOUBLE) -> NULL).
                        try:
                            dispatched.result_type = "Quantity"
                        except AttributeError:
                            pass
                        # MT-008: in audit mode, attach the winning-resource
                        # twin (arg_min/arg_max) from the row path so evidence
                        # attributes the Observation that produced the
                        # extreme, not the quantity value itself. The VALUE
                        # keeps the exact quantityCompare list semantics; the
                        # twin is best-effort attribution over native ordering.
                        if (getattr(self.context, "audit_mode", False)
                                and name.lower() in ("min", "max")):
                            twin_source = self._wrap_list_aggregate(
                                "MIN" if name.lower() == "min" else "MAX",
                                source_sql,
                            )
                            twin_target = getattr(
                                twin_source, "_audit_target", None
                            ) if twin_source is not None else None
                            if twin_target is not None:
                                dispatched._audit_target = twin_target
                        return _maybe_negate(dispatched)
            # CQL-20 HISTORIAN QA-001: numeric-returning queries must use the
            # exact-typed list lowering (CQL 1.5 §2.3 Decimal is exact;
            # Appendix B Sum(List<Integer>) -> Integer). The generic row
            # aggregate casts elements to DOUBLE — Sum of dynamic {0.1, 0.2}
            # returned 0.30000000000000004 instead of the exact 0.3.
            _query_elems = self._static_list_element_types(arg)
            if _query_elems and _query_elems <= {"Integer", "Long", "Decimal"}:
                numeric_list = _query_element_list()
                if numeric_list is not None:
                    dispatched = self._translate_list_aggregate_dispatch(
                        name, numeric_list, _query_elems,
                    )
                    if dispatched is not None:
                        # QA-D09-001 (v0.0.29): MIN/MAX over a NUMERIC element list
                        # carries the same winning-resource twin the Quantity branch
                        # above keeps (MT-008). Without it, FULL-audit evidence cited
                        # `target="/"` for `Min(BPs O return (O.value as
                        # FHIR.Quantity).value) < 140`.
                        if (getattr(self.context, "audit_mode", False)
                                and name.lower() in ("min", "max")):
                            target = self._minmax_target_from_element_list(
                                numeric_list, name,
                            )
                            if target is not None:
                                dispatched._audit_target = target
                        return _maybe_negate(dispatched)
            # FHIR4-115: aggregates whose answer changes under de-duplication and that the LIST
            # dispatcher can serve were handled above (through `_query_element_list`); the rest
            # (AllTrue/AnyTrue/AllFalse/AnyFalse) keep the row aggregate, where de-duplication
            # cannot change the answer.
            if self._return_clause_deduplicates(arg):
                _deduped = _query_element_list()
                if _deduped is not None:
                    dispatched = self._translate_list_aggregate_dispatch(
                        name, _deduped, self._static_list_element_types(arg),
                    )
                    if dispatched is not None:
                        # QA-D09-001 (v0.0.29): the UNTYPED element-list branch needs the
                        # same winning-resource twin (a numeric Min/Max over a retrieve
                        # whose element type is not statically known lands here).
                        if (getattr(self.context, "audit_mode", False)
                                and name.lower() in ("min", "max")):
                            target = self._minmax_target_from_element_list(
                                _deduped, name,
                            )
                            if target is not None:
                                dispatched._audit_target = target
                        return _maybe_negate(dispatched)
            result = self._wrap_list_aggregate(agg_func, source_sql)
            if result is not None:
                return _maybe_negate(result)
        # FunctionRef that expands to a Query
        if isinstance(arg, FunctionRef):
            source_sql = self.translate(arg, usage=ExprUsage.LIST)
            result = self._wrap_list_aggregate(agg_func, source_sql)
            if result is not None:
                return _maybe_negate(result)
        # Property-on-Query: Min((from X where Y).prop)
        if (
            name.lower() in ("min", "max", "sum", "avg", "count")
            and self._arg_involves_query(arg)
            and isinstance(arg, Property)
        ):
            inner_query_node = self._extract_innermost_query(arg.source)
            if inner_query_node is not None:
                inner_sql = self.translate(inner_query_node, usage=ExprUsage.LIST)
                result = self._build_property_aggregate(agg_func, inner_sql, arg.path)
                if result is not None:
                    return result
            scalar = self.translate(arg, usage=ExprUsage.SCALAR)
            return SQLSubquery(query=SQLSelect(
                columns=[SQLFunctionCall(name=agg_func, args=[scalar])],
            ))
        # AnyTrue/AllTrue/AnyFalse/AllFalse with non-query source (list literals)
        # CQL §20.1-20.4: these aggregate boolean lists into a single boolean.
        # CQL-20 SKEPTIC QA-005: Mode over dynamic multi-valued FHIR fields
        # (Mode(Patient.name.given)) — promote the scalar fhirpath_text
        # projection to the full element list and use CQLListMode (CQL 1.5
        # Appendix B Mode(argument List<T>) T); scalar MODE() over the JSON
        # value is never unnested and fails to bind.
        if name.lower() == "mode" and isinstance(arg, Property):
            from ...translator.expressions._utils import _promote_fhirpath_text_list
            _mode_scalar = self.translate(arg, usage=ExprUsage.SCALAR)
            _mode_promoted = _promote_fhirpath_text_list(_mode_scalar)
            if _is_list_returning_sql(_mode_promoted):
                return SQLFunctionCall(name="CQLListMode", args=[_mode_promoted])
        _BOOL_AGG_UDF = {
            "alltrue": "logicalAllTrue",
            "anytrue": "logicalAnyTrue",
            "allfalse": "logicalAllFalse",
            "anyfalse": "logicalAnyFalse",
        }
        if name.lower() in _BOOL_AGG_UDF:
            scalar = self.translate(arg, usage=ExprUsage.SCALAR)
            return SQLFunctionCall(name=_BOOL_AGG_UDF[name.lower()], args=[scalar])
        # Min/Max on list literals (including type-cast lists — CQL §20.11-20.12)
        if name.lower() in ("min", "max"):
            _list_src = self._unwrap_list_source(arg)
            if _list_src is not None:
                source_sql = self.translate(_list_src, usage=ExprUsage.SCALAR)
                # QA-D03-004: `expand` is `List<T>` (CQL 1.5 §19.10) but the
                # list travels as JSON-array TEXT; parse it (with the point
                # type the expand lowering recorded) before list_min/list_max.
                source_sql = _coerce_json_list_source(source_sql)
                if isinstance(source_sql, SQLArray) or _is_list_returning_sql(source_sql):
                    quantity_result = self._translate_quantity_list_aggregate(name, source_sql)
                    if quantity_result is not None:
                        return quantity_result
                    # CQL-21 HISTORIAN QA-002: uncertainty-capable (§22.21
                    # VARCHAR age/duration) elements compare
                    # lexicographically under list_min/list_max — route
                    # through interval-aware cqlUncertainList{Min,Max}.
                    if isinstance(source_sql, SQLArray):
                        from ._operators import _is_uncertain_between_sql

                        if any(_is_uncertain_between_sql(e) for e in source_sql.elements):
                            return SQLFunctionCall(
                                name="cqlUncertainListMin" if name.lower() == "min"
                                else "cqlUncertainListMax",
                                args=[source_sql],
                            )
                    list_func = "list_min" if name.lower() == "min" else "list_max"
                    return SQLFunctionCall(name=list_func, args=[source_sql])

        # Count/Sum/Avg/StdDev/Variance/Product on list sources — use DuckDB list functions
        _list_src = self._unwrap_list_source(arg)
        if _list_src is not None:
            source_sql = self.translate(_list_src, usage=ExprUsage.SCALAR)
            # JSON-returning list functions (collapse_intervals, expand)
            # need json_array_length. Iteration 7 QA-011: the
            # single-interval expand_points family also returns a JSON
            # array string — list_count over the VARCHAR text is a
            # BinderException.
            _JSON_LIST_FUNCS = JSON_LIST_SOURCE_FUNCS
            _is_json_list = isinstance(source_sql, SQLFunctionCall) and source_sql.name in _JSON_LIST_FUNCS
            if _is_json_list:
                if name.lower() == "count":
                    return SQLFunctionCall(name="json_array_length", args=[source_sql])
                # QA-D03-004: `expand` returns List<T> (CQL 1.5 §19.10), so
                # Sum/Min/Max/Avg over an expansion ARE defined — parse the
                # JSON array with the element type the expand lowering
                # recorded and continue on the ordinary list-aggregate path.
                # A `collapse` result holds INTERVALS, which no aggregate is
                # defined over: it carries no element type and keeps its
                # previous lowering.
                if getattr(source_sql, "json_list_element_type", None) is None:
                    return None
                source_sql = _coerce_json_list_source(source_sql)
            if isinstance(source_sql, SQLArray) or _is_list_returning_sql(source_sql):
                quantity_result = self._translate_quantity_list_aggregate(name, source_sql)
                if quantity_result is not None:
                    return quantity_result
                # CQL-21 EXPLORER QA-002: §22.21 uncertainty must propagate
                # through Sum — a literal list of age/duration VARCHARs (crisp
                # or interval) sums to [Σ lows, Σ highs] via
                # cqlUncertainListSum; the generic list lowering silently
                # dropped interval elements as null and returned a wrong
                # crisp number. Avg/Median over uncertain elements cannot be
                # represented in the integer-bounded §22.21 form, so they
                # surface null rather than a wrong crisp value.
                if isinstance(source_sql, SQLArray):
                    from ._operators import _is_uncertain_between_sql

                    if any(_is_uncertain_between_sql(e) for e in source_sql.elements):
                        if name.lower() == "sum":
                            return SQLFunctionCall(name="cqlUncertainListSum", args=[source_sql])
                        if name.lower() in ("avg", "median"):
                            return SQLNull()
                if name.lower() == "count":
                    # CQL §20.5: Count returns number of non-null elements
                    filtered = SQLFunctionCall(
                        name="list_filter",
                        args=[source_sql, SQLLambda(param="_v", body=SQLUnaryOp(
                            operator="IS NOT NULL",
                            operand=SQLIdentifier(name="_v"),
                            prefix=False,
                        ))],
                    )
                    return self._count_non_null(filtered)
                _list_agg = {
                    "sum": "sum", "avg": "avg", "median": "median",
                    "mode": "mode", "stddev": "stddev_samp",
                    "stddevpop": "stddev_pop", "populationstddev": "stddev_pop",
                    "variance": "var_samp", "populationvariance": "var_pop",
                    "product": "product",
                }.get(name.lower())
                if _list_agg:
                    # Mode works on any type; numeric aggregates need DOUBLE cast
                    if _list_agg == "mode":
                        return SQLFunctionCall(name="CQLListMode", args=[source_sql])
                    # CQL §20 aggregate result typing: Sum(List<Integer>) Integer,
                    # Sum(List<Long>) Long, Sum/List<Decimal> and Avg results are
                    # Decimal. DuckDB's native list sum is exact (HUGEINT for
                    # integral lists, DECIMAL(38,8) for decimal lists), so for
                    # statically numeric element types compute exactly instead of
                    # routing through DOUBLE (which produced artifacts such as
                    # Sum({0.1, 0.2}) = 0.30000000000000004).
                    element_types = None
                    try:
                        element_types = self._static_list_element_types(arg)
                    except Exception:  # noqa: BLE001 - conservative inference
                        element_types = None
                    numeric_elements = None
                    if element_types:
                        normalized = {
                            t for t in element_types if t not in (None, "Null", "Any")
                        }
                        if normalized and normalized <= {"Integer", "Long", "Decimal"}:
                            numeric_elements = normalized
                    if numeric_elements and _list_agg == "sum":
                        native_sum = SQLFunctionCall(
                            name="list_aggregate",
                            args=[source_sql, SQLLiteral(value="sum")],
                        )
                        if "Decimal" not in numeric_elements:
                            # Integral element types: restore the CQL result
                            # width (TRY_CAST turns overflow into null, per
                            # "if the result cannot be represented, null").
                            target = "INTEGER" if numeric_elements == {"Integer"} else "BIGINT"
                            return SQLCast(
                                expression=native_sum, target_type=target, try_cast=True
                            )
                        return native_sum
                    if numeric_elements and _list_agg == "product":
                        # CQL-20 SKEPTIC QA-006: Product(List<Integer>) Integer /
                        # Product(List<Long>) Long — exact native product with
                        # CQL result width restored (TRY_CAST overflow -> null).
                        native_product = SQLFunctionCall(
                            name="list_aggregate",
                            args=[source_sql, SQLLiteral(value="product")],
                        )
                        if "Decimal" not in numeric_elements:
                            target = "INTEGER" if numeric_elements == {"Integer"} else "BIGINT"
                            return SQLCast(
                                expression=native_product, target_type=target, try_cast=True
                            )
                        return native_product
                    if numeric_elements and _list_agg == "avg":
                        # Exact Decimal average: exact sum / count of non-null
                        # elements, quantized by cqlDivide to scale 8.
                        non_null_count = SQLFunctionCall(
                            name="len",
                            args=[SQLFunctionCall(
                                name="list_filter",
                                args=[source_sql, SQLLambda(param="_v", body=SQLUnaryOp(
                                    operator="IS NOT NULL",
                                    operand=SQLIdentifier(name="_v"),
                                    prefix=False,
                                ))],
                            )],
                        )
                        exact_sum = SQLFunctionCall(
                            name="list_aggregate",
                            args=[source_sql, SQLLiteral(value="sum")],
                        )
                        return SQLFunctionCall(
                            name="cqlDivide", args=[
                                SQLCast(expression=exact_sum, target_type="VARCHAR"),
                                SQLCast(expression=non_null_count, target_type="VARCHAR"),
                            ]
                        )
                    # CQL 1.5 Appendix B / §2.3 Decimal precision: casting
                    # large DECIMAL elements to DOUBLE destroys sub-centesimal
                    # deviations (e.g. Variance({1e11+.01, 1e11+.03}) was
                    # 0.00020024 instead of 0.0002). Variance/StdDev are
                    # shift-invariant, so run them on exact DECIMAL deviations
                    # from the first non-null element; Median is recomposed as
                    # anchor + median(deviations).
                    if (
                        numeric_elements
                        and "Decimal" in numeric_elements
                        and _list_agg in ("median", "stddev_samp", "stddev_pop", "var_samp", "var_pop")
                    ):
                        non_null_list = SQLFunctionCall(
                            name="list_filter",
                            args=[source_sql, SQLLambda(param="_v", body=SQLUnaryOp(
                                operator="IS NOT NULL",
                                operand=SQLIdentifier(name="_v"),
                                prefix=False,
                            ))],
                        )
                        anchor = SQLFunctionCall(
                            name="list_extract",
                            args=[non_null_list, SQLLiteral(value=1)],
                        )
                        deviations = SQLFunctionCall(
                            name="list_transform",
                            args=[
                                SQLFunctionCall(
                                    name="list_transform",
                                    args=[source_sql, SQLLambda(
                                        param="_v",
                                        body=SQLBinaryOp(
                                            operator="-",
                                            left=SQLIdentifier(name="_v"),
                                            right=anchor,
                                        ),
                                    )],
                                ),
                                SQLLambda(param="_v", body=SQLCast(
                                    expression=SQLIdentifier(name="_v"),
                                    target_type="DOUBLE",
                                    try_cast=True,
                                )),
                            ],
                        )
                        aggregate = SQLFunctionCall(
                            name="list_aggregate",
                            args=[deviations, SQLLiteral(value=_list_agg)],
                        )
                        if _list_agg == "median":
                            return SQLBinaryOp(
                                operator="+",
                                left=SQLCast(
                                    expression=anchor, target_type="DECIMAL(38, 8)", try_cast=True,
                                ),
                                right=SQLCast(
                                    expression=aggregate, target_type="DECIMAL(38, 8)", try_cast=True,
                                ),
                            )
                        return SQLCast(
                            expression=aggregate, target_type="DECIMAL(38, 8)", try_cast=True,
                        )
                    cast_source = SQLFunctionCall(
                        name="list_transform",
                        args=[source_sql, SQLLambda(param="_v", body=SQLCast(
                            expression=SQLIdentifier(name="_v"),
                            target_type="DOUBLE",
                            try_cast=True,
                        ))],
                    )
                    # Remaining numeric aggregates (median, stddev, variance,
                    # product) declare Decimal result types in CQL §20; type
                    # the DOUBLE computation as DECIMAL(38,8).
                    return SQLCast(
                        expression=SQLFunctionCall(
                            name="list_aggregate",
                            args=[cast_source, SQLLiteral(value=_list_agg)],
                        ),
                        target_type="DECIMAL(38, 8)",
                        try_cast=True,
                    )

        return None  # Fall through to standard translation

    # ── Parameterized function handlers ───────────────────────────────────

    def _translate_first_last_over_retrieve(self, retrieve, first: bool) -> SQLExpression:
        """Translate First/Last over a bare retrieve (CQL §22.12/§22.16).

        ``First([Observation])`` — the retrieve lowers to a CTE placeholder;
        extracting from the placeholder directly references the CTE as a bare
        column.  Build a per-patient correlated subquery over the CTE, the
        same strategy the aggregate path uses for Count([X]).  CQL First/Last
        return the first/last element of the (unordered) retrieve result and
        null when the list is empty; list_extract over an empty list yields
        NULL, matching that contract.
        """
        placeholder = self.translate(retrieve, usage=ExprUsage.LIST)
        _outer_pid = self._correlation_patient_alias()
        extracted = SQLFunctionCall(
            name="list_extract",
            args=[
                SQLFunctionCall(
                    name="list",
                    args=[SQLQualifiedIdentifier(parts=["_agg_src", "resource"])],
                ),
                SQLLiteral(value=1 if first else -1),
            ],
        )
        return SQLSubquery(query=SQLSelect(
            columns=[extracted],
            from_clause=SQLAlias(expr=placeholder, alias="_agg_src"),
            where=SQLBinaryOp(
                operator="=",
                left=SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"]),
                right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
            ),
        ))

    def _definition_resource_cte_name(self, name: str) -> Optional[str]:
        """CTE name when *name* references a resource-backed (RESOURCE_ROWS)
        named definition (e.g. ``define ObsList: [Observation]`` or included
        ``Helper."Encs"``)."""
        symbol = self.context.lookup_symbol(name)
        if symbol is not None and getattr(symbol, "symbol_type", None) != "definition":
            return None
        if symbol is None:
            # Promoted / sibling / included definitions (e.g. `"Helper.Encs"`,
            # CR-003) live in `definition_meta` rather than the active lexical
            # symbol scope.
            if (
                name not in getattr(self.context, "promoted_definitions", {})
                and name not in self.context.definition_meta
            ):
                return None
        meta = self.context.definition_meta.get(name)
        if meta is None or not getattr(meta, "has_resource", False):
            return None
        # Only row-list (RESOURCE_ROWS) definitions expose a per-patient
        # element LIST. Scalar defines whose expression merely *contains* a
        # Retrieve (e.g. ``define Fam: First([Patient]).name.family``) also
        # set has_resource, but must NOT be list-indexed as resource rows —
        # doing so turned ``Fam[3]`` (CQL §17.6 string indexer) into
        # list_extract over a one-element resource list (always NULL for
        # index > 0).
        if getattr(meta, "shape", None) is not RowShape.RESOURCE_ROWS:
            return None
        return name

    def _definition_resource_rows_list(self, name: str) -> Optional[SQLExpression]:
        """Correlated per-patient element LIST subquery for a RESOURCE_ROWS
        definition (e.g. ``(SELECT list(sub.resource) FROM "ObsList" AS sub
        WHERE sub.patient_id = _pt.patient_id)``). Returns None when *name*
        is not a resource-backed definition. Used by list-position consumers
        (Indexer, method-form first()/last()) so the alias surfaces the whole
        list instead of a scalarized row (CQL 1.5 Appendix B Property/Query).

        FHIR4-109: shared with every other consumer of the same define
        (`_share_define_list`) — this aggregate was built once per consumer,
        and it runs over a CTE whose row order is undefined, so two indexers of
        the same resource define each got their own permutation of the list
        (measured 87/200 executions disagreeing at ``threads=8``).
        """
        cte_name = self._definition_resource_cte_name(name)
        if cte_name is None:
            return None
        _outer_pid = self._correlation_patient_alias()
        inline = SQLSubquery(query=SQLSelect(
            columns=[SQLFunctionCall(
                name="list",
                args=[SQLQualifiedIdentifier(parts=["sub", "resource"])],
            )],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=cte_name, quoted=True), alias="sub"
            ),
            where=SQLBinaryOp(
                operator="=",
                left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
            ),
        ))
        share = getattr(self, "_share_define_list", None)
        if share is not None:
            shared = share((name, "resource"), inline)
            if shared is not None:
                return shared
        return inline

    def _translate_first_last_over_cte(
        self, cte_name: str, first: bool, define_name: str | None = None
    ) -> SQLExpression:
        """First/Last over a resource-backed definition CTE (CQL Appendix B).

        Mirrors :meth:`_translate_first_last_over_retrieve` but sources the
        definition's CTE directly, so ``First(ObsList)`` extracts the first
        element of the per-patient resource list instead of a scalarized
        LIMIT-1 row.

        FHIR4-109: the ``list(<rows>.resource)`` aggregate is materialized ONCE
        per define (`_share_define_list`), like every other positional consumer
        of it, so two First/Last consumers cannot see two different
        permutations of the same define. Sharing is achieved by REUSING
        ``_definition_resource_rows_list`` — the same per-patient list the
        Indexer path uses — rather than building a fourth copy of the aggregate.
        ``define_name`` is required to key it; without it the historical inline
        shape is kept.
        """
        if define_name is not None:
            rows_list = self._definition_resource_rows_list(define_name)
            if rows_list is not None:
                return SQLFunctionCall(
                    name="list_extract",
                    args=[rows_list, SQLLiteral(value=1 if first else -1)],
                )
        _outer_pid = self._correlation_patient_alias()
        extracted = SQLFunctionCall(
            name="list_extract",
            args=[
                SQLFunctionCall(
                    name="list",
                    args=[SQLQualifiedIdentifier(parts=["_agg_src", "resource"])],
                ),
                SQLLiteral(value=1 if first else -1),
            ],
        )
        return SQLSubquery(query=SQLSelect(
            columns=[extracted],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=cte_name, quoted=True), alias="_agg_src"
            ),
            where=SQLBinaryOp(
                operator="=",
                left=SQLQualifiedIdentifier(parts=["_agg_src", "patient_id"]),
                right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
            ),
        ))

    def _translate_coalesce(self, args: list) -> SQLExpression:
        """Translate CQL Coalesce with type compatibility handling.

        CQL §Coalesce returns the first non-null argument. When called with a
        single list argument, returns the first non-null element.

        The signature list is CLOSED and asymmetric (CQL 1.5 §4.1 / 2.0
        Appendix B, identical in both): four scalar overloads of 2, 3, 4 and 5
        arguments, plus one unbounded ``Coalesce<T>(arguments List<T>) T``.
        The spec's own example spells out the consequence — "more than 5
        inputs must be represented as list" — and the official fixture
        ``CqlNullologicalOperatorsTest.xml::CoalesceMoreThanFiveArgs`` marks
        that call ``invalid="semantic"``. A sixth SCALAR argument therefore
        matches no overload (FHIR4-44; this supersedes the CQL-08
        "variadic, no upper bound" reading).
        """
        # Arity is a property of the CQL invocation, so it is checked on the
        # authored argument count BEFORE the single-list expansion below: one
        # list argument that expands to six SQL COALESCE arguments is the
        # List<T> overload, not a six-scalar call.
        _validate_coalesce_scalar_arity(len(args))

        def _coalesce_query_list(source: SQLSelect) -> SQLSubquery:
            if not source.columns:
                return SQLSubquery(query=SQLSelect(columns=[SQLNull()], limit=1))
            first_col = source.columns[0]
            if isinstance(first_col, tuple):
                first_expr = first_col[0]
            elif isinstance(first_col, SQLAlias):
                first_expr = first_col.expr
            else:
                first_expr = first_col
            value_alias = "__cql_coalesce_value"
            projected = SQLSelect(
                columns=[SQLAlias(expr=first_expr, alias=value_alias)],
                from_clause=source.from_clause,
                joins=source.joins,
                where=source.where,
                group_by=source.group_by,
                having=source.having,
                order_by=source.order_by,
                limit=source.limit,
                distinct=source.distinct,
            )
            value_ref = SQLQualifiedIdentifier(parts=["_cql_coalesce_source", value_alias])
            return SQLSubquery(query=SQLSelect(
                columns=[value_ref],
                from_clause=SQLAlias(
                    expr=SQLSubquery(query=projected),
                    alias="_cql_coalesce_source",
                ),
                where=SQLUnaryOp(operator="IS NOT NULL", operand=value_ref, prefix=False),
                limit=1,
            ))

        # Single list argument: reduce to first non-null element
        if len(args) == 1 and isinstance(args[0], SQLArray):
            # Expand list elements into COALESCE arguments
            args = args[0].elements
        elif len(args) == 1 and _is_list_returning_sql(args[0]):
            return SQLFunctionCall(name="Coalesce", args=args)
        elif len(args) == 1 and isinstance(args[0], SQLSubquery) and isinstance(args[0].query, SQLSelect):
            return _coalesce_query_list(args[0].query)
        elif len(args) == 1 and isinstance(args[0], SQLSelect):
            return _coalesce_query_list(args[0])
        elif len(args) < 2:
            raise TranslationError(
                "Coalesce scalar overload requires 2 or more arguments; "
                "use Coalesce({ ... }) for list input"
            )

        # Empty argument list → null
        if not args:
            return SQLLiteral(value=None)

        # Always cast fhirpath_date() (returns DATE) to VARCHAR for type
        # compatibility — CQL datetime literals are now VARCHAR ISO 8601 strings.
        # This avoids "Cannot mix VARCHAR and DATE in COALESCE" errors.
        def _needs_varchar_cast(a):
            if isinstance(a, SQLFunctionCall):
                fn = (a.name or "").lower()
                if fn == "fhirpath_date":
                    return True
            if isinstance(a, SQLCast) and a.target_type == "DATE":
                return True
            return False

        if any(_needs_varchar_cast(a) for a in args):
            args = [
                SQLCast(expression=a, target_type="VARCHAR") if _needs_varchar_cast(a) else a
                for a in args
            ]

        def _is_boolean_expr(a):
            if isinstance(a, SQLLiteral) and isinstance(a.value, bool):
                return True
            if isinstance(a, SQLFunctionCall) and a.name in ("fhirpath_bool", "IsTrue", "IsFalse"):
                return True
            if isinstance(a, SQLBinaryOp) and a.operator in {"=", "!=", "<>", "<", "<=", ">", ">=", "AND", "OR", "XOR"}:
                return True
            if isinstance(a, SQLCast) and str(a.target_type or "").upper() == "BOOLEAN":
                return True
            if isinstance(a, SQLSubquery) and isinstance(a.query, SQLSelect):
                fc = a.query.from_clause
                from_id = fc.expr if isinstance(fc, SQLAlias) else fc
                if isinstance(from_id, SQLIdentifier) and from_id.quoted:
                    _m = self.context.get_definition_meta(from_id.name)
                    if _m is not None and _m.cql_type == "Boolean":
                        return True
            return False

        if any(_is_boolean_expr(a) for a in args):
            def _cast_to_boolean(a):
                if isinstance(a, SQLFunctionCall) and a.name in ("fhirpath_text", "fhirpath_scalar"):
                    return SQLFunctionCall(name="fhirpath_bool", args=a.args)
                return a
            args = [_cast_to_boolean(a) for a in args]

        def _is_numeric_expr(a):
            if isinstance(a, SQLFunctionCall) and (a.name or "").upper() == "TRY" and a.args:
                return _is_numeric_expr(a.args[0])
            # TruncatedDivide lowers to TRUNC(cqlDivide(...)); unwrap TRUNC
            # so the DECIMAL(38,8) core participates in numeric normalization.
            if isinstance(a, SQLFunctionCall) and (a.name or "").upper() == "TRUNC" and a.args:
                return _is_numeric_expr(a.args[0])
            # cqlDivide returns DECIMAL(38,8) (exact CQL Decimal division);
            # DuckDB cannot implicitly mix VARCHAR with DECIMAL in COALESCE,
            # so it must participate in the numeric (DOUBLE) normalization.
            if isinstance(a, SQLFunctionCall) and a.name == "cqlDivide":
                return True
            if isinstance(a, SQLCast) and a.target_type == "DOUBLE":
                return True
            if isinstance(a, SQLCast) and a.target_type.startswith("DECIMAL"):
                return True
            if isinstance(a, SQLBinaryOp) and a.operator in ("+", "-", "*", "/"):
                return True
            if isinstance(a, SQLLiteral) and not isinstance(a.value, bool) and isinstance(a.value, (int, float)):
                return True
            return False

        if any(_is_numeric_expr(a) for a in args):
            def _cast_to_double(a):
                if _is_numeric_expr(a):
                    return a
                if isinstance(a, SQLFunctionCall) and a.name in ('fhirpath_text', 'fhirpath_scalar'):
                    # cql_quantity_value is a SQL macro defined in clinical.py;
                    # using it here keeps the emitted SQL DRY and audit-safe.
                    return SQLCast(
                        expression=SQLFunctionCall(name="cql_quantity_value", args=[a]),
                        target_type="DOUBLE",
                        try_cast=True,
                    )
                if isinstance(a, (SQLIdentifier, SQLQualifiedIdentifier)):
                    return SQLCast(expression=a, target_type="DOUBLE", try_cast=True)
                return a
            args = [_cast_to_double(a) for a in args]

        return SQLFunctionCall(name="COALESCE", args=args)

    @staticmethod
    def _count_non_null(filtered: SQLExpression) -> SQLExpression:
        """``COALESCE(len(filtered), 0)`` — finish a Count over a list VALUE.

        A null list counts 0 (official ``CountNullSource``): a stored null list define must not
        surface NULL (FHIR4-75).
        """
        return SQLFunctionCall(
            name="COALESCE", args=[SQLFunctionCall(name="len", args=[filtered]), SQLLiteral(value=0)]
        )

    def _is_static_null_operand(self, sql_expr: SQLExpression) -> bool:
        """True when ``sql_expr`` is statically NULL (a null literal or the typed-null CASE of
        ``(null as T)``)."""
        return isinstance(sql_expr, SQLNull) or bool(self._is_static_null_case(sql_expr))

    def _case_as_list(self, node: SQLExpression) -> Optional[SQLExpression]:
        """The LIST behind an ``if``/``case`` whose branches are lists, else ``None``.

        PR #93 review: a CASE does not look list-returning, but each arm may be one. An
        arm that lowers to the scalar ``fhirpath_text`` (the FIRST node of a multi-valued
        navigation) is promoted to the list projection first. If any arm is not a list the
        CASE is one value and the caller applies the singleton rule.
        """
        from ...translator.expressions._utils import _promote_fhirpath_text_list

        if isinstance(node, SQLFunctionCall) and node.name.upper() == "COALESCE":
            lists = [self._case_as_list(arg) for arg in node.args]
            if lists and all(item is not None for item in lists):
                return SQLFunctionCall(name=node.name, args=lists, distinct=getattr(node, "distinct", False))
            return None
        if not isinstance(node, SQLCase):
            return None
        promoted = [_promote_fhirpath_text_list(when[1]) for when in node.when_clauses]
        promoted.append(_promote_fhirpath_text_list(node.else_clause))
        if not promoted or not all(_is_list_returning_sql(arm) for arm in promoted):
            return None
        return SQLCase(
            when_clauses=[(when[0], arm) for when, arm in zip(node.when_clauses, promoted[:-1])],
            else_clause=promoted[-1],
        )

    @staticmethod
    def _is_selected_element(node: SQLExpression) -> bool:
        """True for a subquery (or select) whose single column is a `list_extract`."""
        inner = node.query if isinstance(node, SQLSubquery) else node
        if not isinstance(inner, SQLSelect) or len(inner.columns) != 1:
            return False
        column = inner.columns[0]
        column = column.expr if isinstance(column, SQLAlias) else column
        return isinstance(column, SQLFunctionCall) and column.name.lower() == "list_extract"

    @staticmethod
    def _singleton_count(element: SQLExpression) -> SQLExpression:
        """``Count`` of one value: 0 when it is null, else 1 (§5.5.1 `T -> List<T>` promotion)."""
        return SQLCase(
            when_clauses=[(SQLUnaryOp(operator="IS NULL", operand=element, prefix=False), SQLLiteral(value=0))],
            else_clause=SQLLiteral(value=1),
        )

    @staticmethod
    def _indexed_element_navigation(node: SQLExpression) -> Optional[SQLExpression]:
        """The indexed ELEMENT a navigation counts over, when its source is one.

        AMUX-271 #3: `Count("Names"[0].family)` navigates ONE element. The CQL indexer
        answers null for an element that does not exist, a navigation of null is null,
        and Count of that single value is the null test of the §5.5.1 list promotion —
        0. It answered NULL: `array_length` of the null navigation.
        """
        if (
            isinstance(node, SQLFunctionCall)
            and node.name in ("fhirpath_text", "fhirpath_scalar", "fhirpath", "from_json")
            and node.args
        ):
            inner = node.args[0]
            if isinstance(inner, SQLFunctionCall) and inner.name in ("fhirpath", "from_json") and inner.args:
                inner = inner.args[0]
            if isinstance(inner, SQLFunctionCall) and inner.name.upper() == "LIST_EXTRACT":
                return inner
        return None

    def _count_navigation(self, node: SQLExpression) -> SQLExpression:
        """``len(<navigation>)``; 0 when the indexed element it navigates does not exist."""
        element = self._indexed_element_navigation(node)
        if element is not None:
            return SQLCase(
                when_clauses=[(SQLUnaryOp(operator="IS NULL", operand=element, prefix=False), SQLLiteral(value=0))],
                else_clause=SQLFunctionCall(name="len", args=[node]),
            )
        return SQLFunctionCall(name="len", args=[node])

    def _translate_count(self, args: list) -> SQLExpression:
        """Translate CQL Count to SQL."""
        # FHIR4-75: a statically null list has no elements — Count is 0
        # (official CountNullSource). The typed-null CASE otherwise fell
        # through to the row aggregate `COUNT(CASE ...)`, which breaks
        # population SQL (patient_id outside GROUP BY).
        if args and self._is_static_null_operand(args[0]):
            return SQLLiteral(value=0)
        if args and isinstance(args[0], SQLFunctionCall) and args[0].name in ('fhirpath_text', 'fhirpath_scalar'):
            # fhirpath_text returns only the FIRST element of a multi-valued
            # path, and json_array_length over that scalar text is always
            # 0/NULL. Count must see the full element list: swap in the
            # list-returning fhirpath UDF and take its array_length
            # (NULL resource -> NULL list -> NULL, matching CQL Count(null)).
            _indexed = self._indexed_element_navigation(args[0])
            if _indexed is not None:
                return self._count_navigation(self._coerce_fhirpath_text_to_list(args[0]))
            # Appendix B 11.4 Count: "If the list is null, the result is 0."
            return SQLFunctionCall(
                name="COALESCE",
                args=[
                    SQLFunctionCall(
                        name="array_length",
                        args=[self._coerce_fhirpath_text_to_list(args[0])],
                    ),
                    SQLLiteral(value=0),
                ],
            )

        use_distinct = False
        if args and isinstance(args[0], SQLFunctionCall) and args[0].name in ('ARRAY_DISTINCT', 'distinct'):
            args = args[0].args
            use_distinct = True

        # list_distinct(subquery) from _translate_distinct_expression —
        # use len() to count elements of the already-deduplicated list.
        # This avoids wrapping with COUNT() which breaks when the inner
        # subquery contains LIST() aggregates (e.g., in WHERE clauses).
        if args and isinstance(args[0], SQLFunctionCall) and args[0].name == 'list_distinct':
            return SQLFunctionCall(name="len", args=args)

        if args and _is_list_returning_sql(args[0]):
            return self._count_navigation(args[0])

        if args and self._is_selected_element(args[0]):
            # `First(..)`/`Last(..)` over a retrieve is a subquery whose ONE column
            # is `list_extract(list(..), 1)`: a single element, selected (AMUX-275 #1).
            return self._singleton_count(args[0])

        if args and not use_distinct:
            inner = args[0]
            if isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect):
                inner_sel = inner.query
                if inner_sel.from_clause:
                    count_select = SQLSelect(
                        columns=[SQLFunctionCall(name="COUNT", args=[SQLIdentifier(name="*")])],
                        from_clause=inner_sel.from_clause,
                        joins=inner_sel.joins,
                        where=inner_sel.where,
                    )
                    return SQLSubquery(query=count_select)

        if use_distinct:
            inner = args[0] if args else None
            if isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect):
                inner_sel = inner.query
                if inner_sel.from_clause:
                    count_select = SQLSelect(
                        columns=[SQLFunctionCall(name="COUNT", args=[SQLIdentifier(name="*")])],
                        from_clause=SQLSelect(
                            columns=inner_sel.columns if inner_sel.columns else [SQLIdentifier(name="*")],
                            from_clause=inner_sel.from_clause,
                            joins=inner_sel.joins,
                            where=inner_sel.where,
                            distinct=True,
                        ),
                    )
                    return SQLSubquery(query=count_select)
            func_name = "system.main.count"
            return SQLFunctionCall(name=func_name, args=args, distinct=use_distinct)

        # WP-61 item 1: what reaches here is ONE value per patient, not a list
        # (`Count("Names"[0])` — an element of a stored-list define's one-row
        # lookup). CQL 1.5 §5.5.1 promotes it to `{ x }`, so Count is the null
        # test of `_singleton_aggregate`. The raw `COUNT(x)` is a row aggregate
        # over the patient rows: a GROUP BY binder error when `x` is correlated,
        # and a corpus-wide count when it is not.
        if args and not _is_list_returning_sql(args[0]) and not use_distinct:
            # An `if`/`case` whose branches are LISTS is a list (PR #93 review): the
            # CASE itself does not look list-returning, but each arm is one.
            _case_list = self._case_as_list(args[0])
            if _case_list is not None:
                return SQLFunctionCall(name="len", args=[_case_list])
            return self._singleton_count(args[0])
        return SQLFunctionCall(name="COUNT", args=args, distinct=False)

    def _translate_empty_source(self, source_ast: Any, negated: bool = False) -> SQLExpression:
        """CQL 1.5 §Empty: true when the list has no (non-null) element.

        Shared by ``empty(X)``, ``X.empty()``, ``X is empty`` and ``X is not empty`` — the
        operator did not exist and every spelling failed (a Catalog Error for the call forms,
        an unknown-type error for ``is empty``, a ParseError for ``is not empty``).

        A list VALUE answers ``list_count(x) = 0``: a null list stays null, as the spec says. A
        row-shaped source (a query, a retrieve, an element-rows define) answers ``NOT EXISTS``.
        """
        from ...parser.ast_nodes import BinaryExpression, ExistsExpression, ListExpression
        from ...parser.ast_nodes import ListTypeSpecifier

        is_value = isinstance(source_ast, ListExpression) or (
            isinstance(source_ast, BinaryExpression)
            and source_ast.operator == "as"
            and isinstance(source_ast.right, ListTypeSpecifier)
        )
        if not is_value:
            is_value = self._stored_list_define_name(source_ast) is not None
        value: Optional[SQLExpression] = None
        if not is_value:
            # WP-37: a list VALUE that arrives through a function or a parameter is read by
            # content too. `NOT exists(X)` below answers TRUE for a null list, where the
            # spec (and every spelling above) says null.
            value = self._functional_list_value(source_ast)
            is_value = value is not None
        if is_value:
            source = value if value is not None else self.translate(source_ast, usage=ExprUsage.SCALAR)
            empty_test = SQLBinaryOp(
                operator="=",
                left=SQLFunctionCall(name="list_count", args=[source]),
                right=SQLLiteral(value=0),
            )
            if negated:
                return SQLUnaryOp(operator="NOT", operand=empty_test, prefix=True)
            return empty_test
        exists_sql = self._translate_exists_expression(ExistsExpression(source=source_ast))
        if negated:
            return exists_sql
        return SQLUnaryOp(operator="NOT", operand=exists_sql, prefix=True)

    def _functional_list_value(self, source_ast: Any) -> Optional[SQLExpression]:
        """The list VALUE of a list parameter or a list-valued function result, else None.

        Only pure expressions are probed — a list parameter (WP-33), a function call,
        ``distinct``, a list set operation — because translating one has no row-source
        side effect. Whatever is not a list value (a function over a query's rows)
        answers None and keeps the ``NOT EXISTS`` reading of the caller.
        """
        from ...parser.ast_nodes import BinaryExpression, DistinctExpression, FunctionRef

        if self._parameter_list_reference_ast(source_ast) is not None:
            candidate = self.translate(source_ast, usage=ExprUsage.SCALAR)
            return self._list_value_of_existence_source(candidate)
        is_set_operation = (
            isinstance(source_ast, BinaryExpression)
            and getattr(source_ast, "operator", None) in ("union", "intersect", "except", "|")
        )
        if not isinstance(source_ast, (FunctionRef, DistinctExpression)) and not is_set_operation:
            return None
        candidate = self.translate(source_ast, usage=ExprUsage.SCALAR)
        list_value = self._list_value_of_existence_source(candidate)
        if list_value is None and isinstance(source_ast, DistinctExpression) and _is_null_expression(
            candidate
        ):
            # `distinct` folds a null list to NULL when it is translated: it is still a null LIST.
            return candidate
        return list_value

    def _translate_empty_pre(self, func: FunctionRef, translator) -> Optional[SQLExpression]:
        """Pre-translate CQL ``empty(argument List<T>)`` (needs the AST argument)."""
        if len(func.arguments) == 1:
            return self._translate_empty_source(func.arguments[0])
        return None

    def _translate_exists_func(self, args: list) -> SQLExpression:
        """Translate CQL exists() function."""
        if len(args) >= 1:
            return self._translate_exists(args[0], negated=False)
        self.context.warnings.add_semantics(
            message="exists() called without arguments, using FALSE fallback",
            suggestion="Check that the source expression resolves to a valid CTE",
        )
        return SQLLiteral(value=False)

    def _translate_not_exists_func(self, args: list) -> SQLExpression:
        """Translate CQL not exists() function."""
        if len(args) >= 1:
            return self._translate_exists(args[0], negated=True)
        return SQLLiteral(value=False)

    def _translate_substring(self, args: list) -> SQLExpression:
        """Translate CQL Substring (0-indexed) to SQL SUBSTRING (1-indexed).

        Uses ``system.substring`` to bypass the CQL ``Substring`` macro which
        only accepts 2 arguments.

        CQL §17.7: If startIndex < 0 or > Length(string), the result is null.
        """
        if len(args) >= 2:
            start_index = SQLBinaryOp(operator="+", left=args[1], right=SQLLiteral(value=1))
            if len(args) >= 3:
                substr = SQLFunctionCall(name="system.substring", args=[args[0], start_index, args[2]])
            else:
                substr = SQLFunctionCall(name="system.substring", args=[args[0], start_index])
            invalid_start = SQLBinaryOp(left=args[1], operator="<", right=SQLLiteral(value=0))
            # Official fixtures CqlStringOperatorsTest.xml: SubstringAB2
            # pins Substring('ab', 2) -> null (start == length of a
            # NON-EMPTY string is past the end); SubstringEmptyAnd0 pins
            # Substring('', 0) -> ''. d3-SKEPTIC v0.0.26: the delta's
            # "start == Length yields empty string" reading generalized the
            # empty-string fixture to all strings.
            _len_call = SQLFunctionCall(name="system.length", args=[args[0]])
            # NOT(start=0 AND length=0) == (start != 0 OR length != 0)
            past_end = SQLBinaryOp(
                operator="AND",
                left=SQLBinaryOp(left=args[1], operator=">=", right=_len_call),
                right=SQLBinaryOp(
                    operator="OR",
                    left=SQLBinaryOp(left=args[1], operator="!=", right=SQLLiteral(value=0)),
                    right=SQLBinaryOp(left=_len_call, operator="!=", right=SQLLiteral(value=0)),
                ),
            )
            condition = SQLBinaryOp(operator="OR", left=invalid_start, right=past_end)
            if len(args) >= 3:
                condition = SQLBinaryOp(
                    operator="OR",
                    left=condition,
                    right=SQLBinaryOp(left=args[2], operator="<", right=SQLLiteral(value=0)),
                )
            return SQLCase(when_clauses=[(condition, SQLNull())], else_clause=substr)
        return args[0] if args else SQLNull()

    def _translate_startswith(self, args: list) -> SQLExpression:
        """Translate CQL StartsWith."""
        if len(args) >= 2:
            return SQLFunctionCall(name="StartsWith", args=[args[0], args[1]])
        return SQLLiteral(value=False)

    def _translate_endswith(self, args: list) -> SQLExpression:
        """Translate CQL EndsWith."""
        if len(args) >= 2:
            return SQLFunctionCall(name="EndsWith", args=[args[0], args[1]])
        return SQLLiteral(value=False)

    def _translate_contains_func(self, args: list) -> SQLExpression:
        """Translate CQL Contains function (string) to SQL strpos."""
        if len(args) >= 2:
            return SQLBinaryOp(
                operator=">",
                left=SQLFunctionCall(name="strpos", args=[args[0], args[1]]),
                right=SQLLiteral(value=0),
            )
        return SQLLiteral(value=False)

    def _translate_positionof(self, args: list) -> SQLExpression:
        """Translate CQL PositionOf (0-based) to DuckDB strpos (1-based)."""
        if len(args) >= 2:
            strpos_result = SQLFunctionCall(name="strpos", args=[args[1], args[0]])
            return SQLCase(
                when_clauses=[(
                    SQLBinaryOp(operator="=", left=strpos_result, right=SQLLiteral(value=0)),
                    SQLLiteral(value=-1),
                )],
                else_clause=SQLBinaryOp(operator="-", left=strpos_result, right=SQLLiteral(value=1)),
            )
        return SQLLiteral(value=-1)

    def _translate_lastpositionof(self, args: list) -> SQLExpression:
        """Translate CQL LastPositionOf (0-based) using the registered macro."""
        if len(args) >= 2:
            # Use the registered LastPositionOf macro (handles null, 0-based)
            return SQLFunctionCall(name="LastPositionOf", args=[args[0], args[1]])
        return SQLLiteral(value=-1)

    def _translate_abs(self, args: list) -> SQLExpression:
        """Translate CQL Abs through TRY so overflow returns null."""
        if not args:
            return SQLNull()
        return SQLFunctionCall(
            name="TRY",
            args=[SQLFunctionCall(name="system.abs", args=[args[0]])],
        )

    @staticmethod
    def _static_integral_expr_type(node: Any) -> Optional[str]:
        """Statically infer Integer/Long for literal arithmetic trees.

        Walks literals, unary +/-, and binary + - * so typed Abs narrowing
        (CQL §16.1) can apply to any statically integral operand, not just
        bare literals. Returns "Integer", "Long" or None.
        """
        if isinstance(node, Literal):
            if isinstance(node.value, bool):
                return None
            name = str(getattr(node, "type", "") or "").split(".")[-1]
            return name if name in ("Integer", "Long") else None
        if isinstance(node, UnaryExpression) and getattr(node, "operator", None) in ("+", "-"):
            return FunctionsMixin._static_integral_expr_type(node.operand)
        if isinstance(node, BinaryExpression) and getattr(node, "operator", None) in ("+", "-", "*"):
            left = FunctionsMixin._static_integral_expr_type(node.left)
            right = FunctionsMixin._static_integral_expr_type(node.right)
            if left is None or right is None:
                return None
            return "Long" if "Long" in (left, right) else "Integer"
        return None

    def _translate_abs_pre(self, func: FunctionRef, translator) -> Optional[SQLExpression]:
        """Pre-translate CQL Abs with typed Integer/Long narrowing.

        CQL §16.1: Abs(Integer)→Integer, Abs(Long)→Long; "if the absolute
        value cannot be represented (e.g. Abs(minimum Integer)), the result
        is null." TRY_CAST to the operand's CQL integral type nulls
        out-of-extent results for ANY statically integral operand (e.g.
        ``Abs(-2147483648 - 0)`` → NULL), not just the literal shapes
        guarded in Step 2b. Returns None to fall through to the generic
        dispatch when the operand type is not statically integral.
        """
        if not func.arguments or len(func.arguments) != 1:
            return None
        raw_arg = func.arguments[0]
        # Bare literals / unary-minus literals / minimum-FunctionRef forms
        # are handled exactly by the Step 2b guards (literal NULL); only
        # computed integral arithmetic trees need the typed narrowing here.
        if isinstance(raw_arg, (Literal, UnaryExpression)):
            return None
        if isinstance(raw_arg, FunctionRef):
            return None
        static_type = self._static_integral_expr_type(raw_arg)
        if static_type is None:
            return None
        arg_sql = self.translate(raw_arg, usage=ExprUsage.SCALAR)
        if _is_quantity_expression(arg_sql) or self._is_cql_quantity_expr(raw_arg):
            return None
        return SQLCast(
            expression=SQLFunctionCall(name="TRY", args=[
                SQLFunctionCall(name="system.abs", args=[arg_sql])
            ]),
            target_type="INTEGER" if static_type == "Integer" else "BIGINT",
            try_cast=True,
        )

    def _translate_log(self, args: list) -> SQLExpression:
        """Translate CQL Log(value, base).

        CQL §16.11: Returns null for invalid inputs (negative, base=1).
        Uses ``system.log`` with DuckDB's base-first argument order and wraps in
        TRY() to return null on out-of-range errors.
        """
        if len(args) != 2:
            raise TranslationError("CQL Log requires exactly two arguments: Log(value, base)")
        # CQL: Log(value, base) → DuckDB: TRY(system.log(base, value)).
        # CQL signature is Log(argument Decimal, base Decimal) Decimal —
        # the result is a Decimal at the implementation scale (8).
        return SQLCast(
            expression=SQLFunctionCall(name="TRY", args=[
                SQLFunctionCall(name="system.log", args=[args[1], args[0]])
            ]),
            target_type="DECIMAL(38, 8)",
            try_cast=True,
        )

    def _translate_exp(self, args: list) -> SQLExpression:
        """Translate CQL Exp through the parity-aligned math UDF.

        CQL signature is ``Exp(argument Decimal) Decimal`` — the result is
        a Decimal at the implementation scale (8), not a DOUBLE
        (CQL-01 exact-Decimal arithmetic doctrine).
        """
        if not args:
            return SQLNull()
        return SQLCast(
            expression=SQLFunctionCall(name="mathExp", args=[
                SQLCast(expression=args[0], target_type="VARCHAR")
            ]),
            target_type="DECIMAL(38, 8)",
            try_cast=True,
        )

    def _translate_ln(self, args: list) -> SQLExpression:
        """Translate CQL Ln (§16.12) through the parity-aligned math UDF.

        CQL signature is ``Ln(argument Decimal) Decimal`` — Integer/Long
        operands are implicitly converted to Decimal and the result is a
        Decimal at the implementation scale (8), not a DOUBLE.
        """
        if not args:
            return SQLNull()
        return SQLCast(
            expression=SQLFunctionCall(name="mathLn", args=[
                SQLCast(expression=args[0], target_type="VARCHAR")
            ]),
            target_type="DECIMAL(38, 8)",
            try_cast=True,
        )

    def _translate_power(self, args: list) -> SQLExpression:
        """Translate CQL Power through the parity-aligned math UDF.

        Fallback when the pre-translate hook could not determine operand
        types (e.g. dynamic operands): the Double overload (§Power
        ^(Double, Double) Double) with the Double's range, through
        ``_sql_double_power``.
        """
        if len(args) != 2:
            return SQLNull()
        left_arg = self._fhirpath_number_projection(args[0]) or args[0]
        right_arg = self._fhirpath_number_projection(args[1]) or args[1]
        return _sql_double_power(left_arg, right_arg)

    def _translate_power_pre(self, func: FunctionRef, translator) -> Optional[SQLExpression]:
        """Pre-translate CQL Power(Integer/Long/Decimal, Integer/Long/Decimal).

        CQL §16 Power signatures:
          ^(Integer, Integer) Integer
          ^(Long, Long) Long
          ^(Decimal, Decimal) Decimal
        "If the result of the operation cannot be represented, the result
        is null."

        The infix `^` translator at `_operators.py` already applies
        type-specific casting; this hook brings the function form
        ``Power(left, right)`` to parity. Without this hook, the function
        form answered from the Double-ranged fallback (``Power(2, 100)`` =
        1.27e30 instead of NULL, because the Integer result max is
        2^31-1 and the Decimal one 10^20 - 10^-8).

        Returns None to fall through to the generic rename-based dispatch
        (which calls ``_translate_power``) when operand types cannot be
        statically determined.
        """
        if not func.arguments or len(func.arguments) != 2:
            return None
        left_cql_type = _infer_static_numeric_type(func.arguments[0])
        right_cql_type = _infer_static_numeric_type(func.arguments[1])
        operand_types = {left_cql_type, right_cql_type} - {None}
        if not operand_types:
            # Dynamic operands — fall back to DOUBLE emission.
            return None
        # Translate operands to SQL.
        left_sql = self.translate(func.arguments[0], usage=ExprUsage.SCALAR)
        right_sql = self.translate(func.arguments[1], usage=ExprUsage.SCALAR)
        left_arg = self._fhirpath_number_projection(left_sql) or left_sql
        right_arg = self._fhirpath_number_projection(right_sql) or right_sql
        power_core = SQLFunctionCall(name="mathPower", args=[
            SQLCast(expression=left_arg, target_type="VARCHAR"),
            SQLCast(expression=right_arg, target_type="VARCHAR"),
        ])
        # Same result-type rule as the infix `^` (`_power_target_sql_type`).
        target_sql_type = _power_target_sql_type(
            func.arguments[0], func.arguments[1], partial_unknown_is_double=True,
        )
        if target_sql_type is None:
            # Both operand types unknown — the Double overload.
            return _sql_double_power(left_arg, right_arg)
        return SQLCast(
            expression=power_core,
            target_type=target_sql_type,
            try_cast=True,
        )

    def _translate_scalar_min(self, args: list) -> SQLExpression:
        """Translate CQL scalar Min (2-arg) to DuckDB LEAST."""
        folded = self._fold_uncertain_scalar_minmax(args, "Min")
        if folded is not None:
            return folded
        return SQLFunctionCall(name="LEAST", args=args)

    def _translate_scalar_max(self, args: list) -> SQLExpression:
        """Translate CQL scalar Max (2-arg) to DuckDB GREATEST."""
        folded = self._fold_uncertain_scalar_minmax(args, "Max")
        if folded is not None:
            return folded
        return SQLFunctionCall(name="GREATEST", args=args)

    def _fold_uncertain_scalar_minmax(self, args: list, op: str) -> Optional[SQLExpression]:
        """CQL-21 HISTORIAN QA-003: scalar Min/Max over uncertainty-capable
        (§22.21 VARCHAR age/duration) operands.

        DuckDB LEAST/GREATEST cannot mix VARCHAR and numeric types and
        compares VARCHAR lexicographically; route through the
        interval-aware cqlUncertainMin/cqlUncertainMax UDFs instead,
        casting non-uncertain operands to VARCHAR.
        """
        from ._operators import _is_uncertain_between_sql, _unwrap_cast

        if not any(_is_uncertain_between_sql(a) for a in args):
            return None

        def _as_varchar(a: SQLExpression) -> SQLExpression:
            unwrapped = _unwrap_cast(a)
            if isinstance(unwrapped, SQLLiteral) and isinstance(unwrapped.value, (int, float)):
                return SQLCast(
                    expression=SQLLiteral(value=str(unwrapped.value)),
                    target_type="VARCHAR",
                )
            if not _is_uncertain_between_sql(a):
                return SQLCast(expression=a, target_type="VARCHAR")
            return a

        folded = _as_varchar(args[0])
        for arg in args[1:]:
            folded = SQLFunctionCall(
                name=f"cqlUncertain{op}",
                args=[folded, _as_varchar(arg)],
            )
        return folded

    def _translate_simple_aggregate(self, sql_name: str, args: list) -> SQLExpression:
        """Translate a simple CQL aggregate (Sum, Avg) to SQL."""
        # FHIR4-75: a statically null list has no elements — the result is null, never the row
        # aggregate `SUM(NULL)` over the patient table.
        if args and self._is_static_null_operand(args[0]):
            return SQLNull()
        return SQLFunctionCall(name=sql_name, args=args)

    @staticmethod
    def _coerce_fhirpath_text_to_list(expr: SQLExpression) -> SQLExpression:
        """Rewrite ``fhirpath_text(src, path)`` to the list-returning ``fhirpath`` UDF.

        ``fhirpath_text`` returns only the FIRST element of a multi-valued
        path (CQL 1.5 Appendix B Property returns all elements of a 0..*
        element). List consumers (First/Last/Count) must operate on the full
        element list, so swap in the list-returning ``fhirpath`` UDF with the
        same arguments.

        Also handles the subquery-wrapped shape
        ``(SELECT fhirpath_text(r.resource, p) FROM <rows CTE> ...)``
        (property access over a multi-value definition): swap the inner UDF
        AND aggregate with list() — the source CTE has one row per element,
        and without the aggregation LIST_EXTRACT string-slices the scalar
        VARCHAR (CMS136 "First ADHD Medication Prescribed...": date
        '2026-...' -> '2').
        """
        if (
            isinstance(expr, SQLFunctionCall)
            and expr.name in ("fhirpath_text", "fhirpath_scalar")
            and expr.args
        ):
            return SQLFunctionCall(name="fhirpath", args=list(expr.args))
        if (
            isinstance(expr, SQLSubquery)
            and isinstance(expr.query, SQLSelect)
            and len(expr.query.columns or []) == 1
            and not expr.query.group_by
        ):
            _c0 = expr.query.columns[0]
            _c0e = _c0.expr if isinstance(_c0, SQLAlias) else _c0
            if (
                isinstance(_c0e, SQLFunctionCall)
                and _c0e.name in ("fhirpath_text", "fhirpath_scalar")
                and _c0e.args
            ):
                # `fhirpath` returns a LIST per row; the list() AGGREGATE
                # would collect those into a list-of-lists (LIST_EXTRACT
                # then returned the first row's LIST, not a scalar — CMS136
                # IPSD became ['2026-01-01'] and downstream temporal parses
                # failed on '[2026-01-01]'). Flatten: First/Last select from
                # the per-patient element list.
                _agg = SQLFunctionCall(
                    name="flatten",
                    args=[SQLFunctionCall(
                        name="list",
                        args=[SQLFunctionCall(name="fhirpath", args=list(_c0e.args))],
                    )],
                )
                from ..types import SQLSelect as _Sel, SQLAlias as _Al
                _new_col = (
                    SQLAlias(expr=_agg, alias=_c0.alias)
                    if isinstance(_c0, SQLAlias)
                    else _agg
                )
                return SQLSubquery(query=_Sel(
                    columns=[_new_col],
                    from_clause=expr.query.from_clause,
                    where=expr.query.where,
                    joins=expr.query.joins,
                    order_by=expr.query.order_by,
                    limit=expr.query.limit,
                    distinct=expr.query.distinct,
                ))
        return expr

    @staticmethod
    def _json_list_source_for_extract(source: SQLExpression) -> SQLExpression:
        """Iteration 9 QA-014: expand/collapse UDF forms return a JSON
        array STRING — LIST_EXTRACT would character-slice the text
        (First(collapse ...) -> '['). Parse to a DuckDB list first."""
        if (
            isinstance(source, SQLFunctionCall)
            and source.name in (
                "expand", "expand1", "expand_points", "expand_points1",
                "collapse_intervals", "collapse_intervals_per",
            )
        ):
            return SQLFunctionCall(
                name="from_json",
                args=[source, SQLLiteral(value='["VARCHAR"]')],
            )
        return source

    def _translate_first(self, args: list) -> SQLExpression:
        """Translate CQL First to DuckDB LIST_EXTRACT(list, 1)."""
        self._reject_scalar_string_list_function_arg(args, "First")
        if args:
            source = self._coerce_fhirpath_text_to_list(args[0])
            source = self._json_list_source_for_extract(source)
            return SQLFunctionCall(name="LIST_EXTRACT", args=[source, SQLLiteral(value=1)])
        return SQLNull()

    def _translate_last(self, args: list) -> SQLExpression:
        """Translate CQL Last to DuckDB LIST_EXTRACT(list, -1)."""
        self._reject_scalar_string_list_function_arg(args, "Last")
        if args:
            source = self._coerce_fhirpath_text_to_list(args[0])
            source = self._json_list_source_for_extract(source)
            return SQLFunctionCall(name="LIST_EXTRACT", args=[source, SQLLiteral(value=-1)])
        return SQLNull()

    def _translate_first_last_list_define_pre(self, func: "FunctionRef", translator) -> Optional[SQLExpression]:
        """Pre-translate First/Last over a List-typed define reference.

        CQL-18 HISTORIAN QA-001: a PATIENT_SCALAR List-typed define stores
        one row whose value column is the element list. The generic argument
        path coerces the reference subquery to "element rows" (list([value]))
        which would nest list-in-list and return the whole list from
        LIST_EXTRACT. Translate the reference as a scalar (the list itself)
        and index into it (CQL 1.5 §10.8/§10.9).
        """
        if not func.arguments:
            return None
        arg = func.arguments[0]
        if not isinstance(arg, Identifier) and not is_included_library_property(arg, self.context):
            return None
        # FHIR4-70: a multi-row ELEMENT-ROWS define (`define Ids: ([Condition]
        # C return C.id) X`, RowShape.PATIENT_MULTI_VALUE) is the mirror case
        # of the stored-list define below: one CTE ROW PER ELEMENT rather than
        # one row holding the whole list. The generic argument path lowered it
        # to the scalar lookup `(SELECT sub.value ... LIMIT 1)` and
        # LIST_EXTRACT CHARACTER-SLICED that VARCHAR ('c1' -> 'c'/'1') — a
        # SILENT WRONG ANSWER. Materialize the whole per-patient element list
        # (FHIR4-65 doctrine: the CONSUMER materializes, the define keeps its
        # row CTE) and index into it. A list-valued define must never reach
        # the string Indexer (CQL-12 EXPLORER `_is_string_index_source`).
        _multi_row = self._multi_row_define_list(arg)
        if _multi_row is not None:
            idx = 1 if func.name.lower() == "first" else -1
            return SQLFunctionCall(
                name="LIST_EXTRACT", args=[_multi_row, SQLLiteral(value=idx)]
            )
        stored_ref = self._stored_list_define_ref(arg)
        if stored_ref is None:
            return None
        def_name, _meta = stored_ref
        src = self.translate(arg, usage=ExprUsage.SCALAR)
        # Iteration 7 QA-011: expand/collapse stored-list defines hold a
        # JSON array STRING in the CTE value column — LIST_EXTRACT would
        # character-slice the JSON text. Parse to a list first.
        _def_ast = getattr(self.context, "_definition_cql_asts", {}).get(def_name)
        if (
            isinstance(_def_ast, FunctionRef)
            and (_def_ast.name or "").lower() in ("expand", "collapse")
        ):
            src = SQLFunctionCall(
                name="from_json",
                args=[src, SQLLiteral(value='["VARCHAR"]')],
            )
        idx = 1 if func.name.lower() == "first" else -1
        return SQLFunctionCall(name="LIST_EXTRACT", args=[src, SQLLiteral(value=idx)])

    def _reject_scalar_string_list_function_arg(self, args: list, formal: str) -> None:
        """Reject a statically String-typed argument to a list-only function.

        CQL 1.5 §10.8 First / §10.9 Last have the single signature
        ``First(argument List<T>)``; String is a scalar type (§4.2.1) with no
        implicit list conversion. Passing a bare String must fail at
        translation time — silently slicing it as a character list
        (LIST_EXTRACT('final', 1) -> 'f') is a wrong answer.
        """
        if args and isinstance(args[0], SQLLiteral) and isinstance(args[0].value, str):
            raise TranslationError(
                f"CQL {formal} requires a list argument "
                f"(CQL 1.5 §10.8/§10.9 {formal}(argument List<T>)); "
                f"got the String '{args[0].value}'. Strings are scalar, not lists."
            )

    def _translate_singletonfrom(self, args: list) -> SQLExpression:
        """Translate CQL SingletonFrom."""
        if args:
            # B14 follow-up: the method-form guard ('abc'.singletonFrom())
            # existed but the keyword form (`singleton from 'abc'`) fell
            # through to array_length(STRING_LITERAL, ...) — an opaque DuckDB
            # BinderException instead of a typed error.
            self._reject_scalar_string_list_function_arg(args, "SingletonFrom")
            return self._apply_singleton_from(args[0])
        return SQLNull()

    def _translate_singleton_list_define_pre(self, func: "FunctionRef", translator) -> Optional[SQLExpression]:
        """Pre-translate SingletonFrom over a List-typed stored-list define reference.

        CQL-19 HISTORIAN QA-002: `singleton from G` where
        `define G: Patient.name.given` stores ONE row per patient whose value
        column IS the element list. The generic path lowers the reference to
        a single-column value subquery, and `_apply_singleton_from`'s
        subquery branch counts CTE ROWS (always 1) instead of list ELEMENTS —
        silently returning the whole list (3 elements) instead of the CQL 1.5
        §20.30 run-time error, and [] instead of null for the empty case.
        Translate the reference as a scalar (the element list itself) and
        apply the element-cardinality CASE (0 -> null, 1 -> element,
        >1 -> typed SingletonFrom error).
        """
        if not func.arguments:
            return None
        arg = func.arguments[0]
        if not isinstance(arg, Identifier):
            return None
        meta = self.context.definition_meta.get(arg.name)
        if not (
            meta is not None
            and not meta.has_resource
            and getattr(meta, "stores_list_value", False)
        ):
            return None
        src = self.translate(arg, usage=ExprUsage.SCALAR)
        return self._apply_singleton_from_list_value(src)

    def _translate_message(self, args: list, severity_was_identifier: bool = False) -> SQLExpression:
        """Translate CQL Message (§22.15) — return source or raise on Error severity.

        Message(source, condition, code, severity, message) — if severity is
        the literal 'Error', raise at runtime via the CQLMessage UDF.

        ``severity_was_identifier``: True when the severity argument was
        written as an identifier in the CQL source (e.g. ``ErrorLevel``
        referencing ``define ErrorLevel: 'Error'``). Per the CQL-22
        doctrine, such severities must reach ``CQLMessage`` (runtime
        evaluation) rather than being folded to the bare source — even
        when the V22-QA-001 scalar-define inlining resolved them to a
        string literal at translation time.
        """
        if not args:
            return SQLNull()
        if len(args) < 5:
            return args[0]

        source, condition, _, severity, _ = args[:5]
        if isinstance(condition, SQLLiteral) and condition.value is False:
            return source
        if isinstance(condition, SQLNull):
            return source
        if isinstance(severity, SQLIdentifier):
            severity = SQLParameterRef(name=severity.name)
            args = [source, condition, args[2], severity, args[4]]
        if (
            not severity_was_identifier
            and isinstance(severity, SQLLiteral)
            and str(severity.value).lower() != 'error'
        ):
            return source

        return SQLFunctionCall(name="CQLMessage", args=args[:5])

    def _validate_message_signature_args(self, arg_nodes: list) -> None:
        """Reject statically invalid CQL Message operands before SQL lowering.

        Per CQL v1.5.3 Appendix B §13.1: "The code provides a coded
        representation of the error. Note that this is a token (like a string
        or integer), not a terminology Code." The ``code`` slot therefore
        accepts any scalar token (String, Integer, Long, Decimal, Boolean,
        Date, DateTime, Time) — the runtime CQLMessage macro CASTs the value
        to VARCHAR. ``severity`` and ``message`` remain String per spec.

        Per the fixed 5-arg signature
        ``Message(source T, condition Boolean, code String, severity String,
        message String) T``, more than 5 operands is an authoring error and
        must be rejected rather than silently truncated.
        """
        if len(arg_nodes) > 5:
            raise TranslationError(
                f"CQL Message accepts at most 5 arguments (source, condition, "
                f"code, severity, message); got {len(arg_nodes)}"
            )
        if len(arg_nodes) >= 2:
            condition_type = self._infer_static_cql_type_for_logical_operand(arg_nodes[1])
            normalized = str(condition_type or "Any").replace("System.", "")
            if not (
                normalized in {"Any", "Boolean"}
                or (normalized.startswith("Choice<") and "Boolean" in normalized)
            ):
                raise TranslationError(
                    f"CQL Message condition argument must be Boolean; got {condition_type}"
                )

        # code (index 2): spec calls this "a token (like a string or integer)".
        # Any statically-known scalar is acceptable; runtime CAST handles
        # stringification. We only reject List-typed operands because they
        # cannot be tokenized into a single coded value.
        if len(arg_nodes) > 2 and not self._is_static_string_operand(arg_nodes[2]):
            code_type = self._infer_static_cql_type_for_logical_operand(arg_nodes[2])
            code_normalized = str(code_type or "Any").replace("System.", "")
            if code_normalized.startswith("List<") or code_normalized == "List":
                raise TranslationError(
                    f"CQL Message code argument must be a scalar token; got {code_type}"
                )

        for index, label in ((3, "severity"), (4, "message")):
            if len(arg_nodes) <= index:
                continue
            if self._is_static_string_operand(arg_nodes[index]):
                continue
            arg_type = self._infer_static_cql_type_for_logical_operand(arg_nodes[index])
            raise TranslationError(
                f"CQL Message {label} argument must be String; got {arg_type}"
            )

    def _translate_quantity_constructor(self, args: list) -> SQLExpression:
        """Translate CQL Quantity(value, unit) constructor."""
        if len(args) >= 2:
            value_arg = args[0]
            unit_arg = args[1]
            if isinstance(value_arg, SQLFunctionCall) and value_arg.name in ('fhirpath_text', 'fhirpath_scalar'):
                value_arg = SQLCast(expression=value_arg, target_type="DOUBLE", try_cast=True)
            return SQLFunctionCall(
                name="parse_quantity",
                args=[SQLFunctionCall(
                    name="json_object",
                    args=[
                        SQLLiteral(value="value"), value_arg,
                        SQLLiteral(value="unit"), unit_arg,
                        SQLLiteral(value="system"), SQLLiteral(value="http://unitsofmeasure.org"),
                    ],
                )],
            )
        return SQLNull()

    def _translate_maximum_func(self, args: list) -> SQLExpression:
        """Translate CQL maximum(Type) — max value for a type (parameterized path)."""
        return SQLNull()

    def _translate_minimum_func(self, args: list) -> SQLExpression:
        """Translate CQL minimum(Type) — min value for a type (parameterized path)."""
        return SQLNull()

    def _translate_maximum_pre(self, func: FunctionRef, translator) -> Optional[SQLExpression]:
        """Pre-translate CQL maximum(Type) — needs raw CQL AST for type name."""
        _MAX_VALUES = {
            "datetime": "9999-12-31T23:59:59.999Z",
            "date": "9999-12-31",
            "time": "T23:59:59.999",
            # Typed raw SQL so DuckDB performs true INT32/INT64 arithmetic
            # (untyped literals promote to BIGINT/DECIMAL, silently producing
            # out-of-range Integer/Long results instead of overflow).
            "integer": (2147483647, "integer"),
            "long": (9223372036854775807, "long"),
            "decimal": ("99999999999999999999.99999999", "decimal"),
            "quantity": ("99999999999999999999.99999999", "quantity"),
        }
        if func.arguments:
            type_arg = func.arguments[0]
            if isinstance(type_arg, (NamedTypeSpecifier, Identifier)):
                raw_type_name = type_arg.name
                type_name = raw_type_name.split(".")[-1].lower()
                val = _MAX_VALUES.get(type_name)
                if val is not None:
                    if isinstance(val, tuple) and val[1] == "decimal":
                        # Numeric (not string) literal so '+' dispatch treats
                        # the extent as numeric arithmetic, not concatenation.
                        from decimal import Decimal as _D
                        return SQLLiteral(
                            value=_D(val[0]),
                            raw_sql=val[0],
                            sql_type="decimal",
                        )
                    if isinstance(val, tuple) and val[1] == "integer":
                        return SQLLiteral(
                            value=val[0],
                            raw_sql=f"CAST({val[0]} AS INTEGER)",
                            sql_type="integer",
                        )
                    if isinstance(val, tuple) and val[1] == "long":
                        return SQLLiteral(
                            value=val[0],
                            raw_sql=f"CAST({val[0]} AS BIGINT)",
                            sql_type="integer",
                        )
                    if isinstance(val, tuple) and val[1] == "quantity":
                        result = SQLFunctionCall(
                            name="json_object",
                            args=[
                                SQLLiteral(value="value"),
                                SQLCast(
                                    expression=SQLLiteral(value=val[0]),
                                    target_type="DECIMAL(38,8)",
                                ),
                                SQLLiteral(value="unit"),
                                SQLLiteral(value="1"),
                                SQLLiteral(value="code"),
                                SQLLiteral(value="1"),
                                SQLLiteral(value="system"),
                                SQLLiteral(value="http://unitsofmeasure.org"),
                            ],
                        )
                        result.result_type = "Quantity"
                        return result
                    return SQLLiteral(value=val)
                raise TranslationError(f"The Maximum operator is not defined for type {raw_type_name}")
        return SQLNull()

    def _translate_minimum_pre(self, func: FunctionRef, translator) -> Optional[SQLExpression]:
        """Pre-translate CQL minimum(Type) — needs raw CQL AST for type name."""
        _MIN_VALUES = {
            "datetime": "0001-01-01T00:00:00.000Z",
            "date": "0001-01-01",
            "time": "T00:00:00.000",
            "integer": (-2147483648, "integer"),
            "long": (-9223372036854775808, "long"),
            "decimal": ("-99999999999999999999.99999999", "decimal"),
            "quantity": ("-99999999999999999999.99999999", "quantity"),
        }
        if func.arguments:
            type_arg = func.arguments[0]
            if isinstance(type_arg, (NamedTypeSpecifier, Identifier)):
                raw_type_name = type_arg.name
                type_name = raw_type_name.split(".")[-1].lower()
                val = _MIN_VALUES.get(type_name)
                if val is not None:
                    if isinstance(val, tuple) and val[1] == "decimal":
                        from decimal import Decimal as _D
                        return SQLLiteral(
                            value=_D(val[0]),
                            raw_sql=val[0],
                            sql_type="decimal",
                        )
                    if isinstance(val, tuple) and val[1] == "integer":
                        return SQLLiteral(
                            value=val[0],
                            raw_sql=f"CAST({val[0]} AS INTEGER)",
                            sql_type="integer",
                        )
                    if isinstance(val, tuple) and val[1] == "long":
                        return SQLLiteral(
                            value=val[0],
                            raw_sql=f"CAST({val[0]} AS BIGINT)",
                            sql_type="integer",
                        )
                    if isinstance(val, tuple) and val[1] == "quantity":
                        result = SQLFunctionCall(
                            name="json_object",
                            args=[
                                SQLLiteral(value="value"),
                                SQLCast(
                                    expression=SQLLiteral(value=val[0]),
                                    target_type="DECIMAL(38,8)",
                                ),
                                SQLLiteral(value="unit"),
                                SQLLiteral(value="1"),
                                SQLLiteral(value="code"),
                                SQLLiteral(value="1"),
                                SQLLiteral(value="system"),
                                SQLLiteral(value="http://unitsofmeasure.org"),
                            ],
                        )
                        result.result_type = "Quantity"
                        return result
                    return SQLLiteral(value=val)
                raise TranslationError(f"The Minimum operator is not defined for type {raw_type_name}")
        return SQLNull()

    def _translate_flatten_pre(self, func, translator) -> "Optional[SQLExpression]":
        """Pre-translate CQL Flatten() over dynamic FHIR list properties.

        CQL-18 SKEPTIC relaunch QA-006: `flatten { Patient.name.given }` lowers
        the dynamic operand to scalar fhirpath_text (first-node truncation), so
        the wrapping SQLArray is one nesting level short and DuckDB's flatten()
        gets a VARCHAR[] instead of VARCHAR[][]. CQL 1.5 §10.7 requires the
        full List<List<T>>. Promote fhirpath_text operands (and array elements)
        to their list-valued projections before flattening.

        QA-020 (iter 3, 2026-09-28): Query/retrieve-shaped operands
        (`flatten((from [Observation] O return O.component.code.coding))`)
        lower rows-shaped (scalar per-row projections), giving flatten() a
        flat T[] instead of T[][]. Materialize them through the CQL-19
        EXPLORER `_list_operator_full_list_source` machinery first (LIST-
        aggregated per-patient subquery over the list-valued per-row
        projections), then flatten.
        """
        from ...translator.expressions._utils import _promote_fhirpath_text_list
        from ...translator.types import SQLArray, SQLFunctionCall
        if not func.arguments:
            return None
        arg_node = func.arguments[0]
        # QA-020: retrieve/query-shaped sources need the per-patient LIST
        # materialization so flatten() receives the nested T[][] shape.
        try:
            full_list = self._list_operator_full_list_source(arg_node)
        except Exception:
            full_list = None
        if full_list is not None:
            full_list = self._promote_fhirpath_text_deep(full_list)
            return SQLFunctionCall(name="flatten", args=[full_list])
        arg_sql = translator.translate(arg_node)
        if isinstance(arg_sql, SQLArray):
            promoted_elements = [
                _promote_fhirpath_text_list(element) for element in arg_sql.elements
            ]
            arg_sql = SQLArray(elements=promoted_elements)
        else:
            arg_sql = _promote_fhirpath_text_list(arg_sql)
        return SQLFunctionCall(name="flatten", args=[arg_sql])

    @staticmethod
    def _promote_fhirpath_text_deep(node):
        """QA-020 helper: rewrite 2-arg ``fhirpath_text`` calls in the VALUE
        positions of a materialized SQL tree to their list-valued
        ``from_json(fhirpath(...), '["VARCHAR"]')`` projections.

        The CQL-19 `_list_operator_full_list_source` machinery aggregates
        per-ROW projections with ``list()``; when the query return clause
        lowers to scalar ``fhirpath_text`` the aggregate yields a flat T[]
        instead of T[][]. Promoting each per-row projection to the
        list-valued form restores the nesting DuckDB's ``flatten()`` needs.

        FHIR4-56: the walk is a VALUE-position walk, never a blind recursion.
        A predicate is not a value — promoting ``fhirpath_text`` inside a
        WHERE/ON/HAVING/ORDER BY/grouping slot hands a LIST to a consumer that
        needs one scalar, which is how
        ``STR_SPLIT(from_json(fhirpath(...)), '/')`` (NHSNAcuteCare /
        NHSNGlycemicControl) and ``fhirpath_text(JSON[], 'reference')``
        (CMS986) became Binder Errors. Only projection slots are promoted:
        SELECT columns, their transparent wrappers (alias, COALESCE, cast,
        CASE results, list/struct-preserving calls) and FROM-subqueries.
        """
        from ...translator.expressions._utils import _promote_fhirpath_text_list
        from ...translator.types import (
            SQLAlias,
            SQLCase,
            SQLCast,
            SQLFunctionCall,
            SQLSelect,
            SQLSubquery,
            SQLUnion,
        )

        node = _promote_fhirpath_text_list(node)
        if isinstance(node, SQLFunctionCall):
            node.args = [
                FunctionsMixin._promote_fhirpath_text_deep(a) for a in node.args
            ]
        elif isinstance(node, SQLSubquery):
            node.query = FunctionsMixin._promote_fhirpath_text_deep(node.query)
        elif isinstance(node, SQLSelect):
            # PROJECTION slots only. `where` / `having` / `order_by` /
            # `group_by` / join ON-conditions are predicates: the value they
            # carry never becomes a flattened element, and every scalar
            # consumer that lives there (STR_SPLIT, LIST_EXTRACT, comparisons)
            # breaks when handed a list.
            node.columns = [
                (
                    SQLAlias(
                        expr=FunctionsMixin._promote_fhirpath_text_deep(c.expr),
                        alias=c.alias,
                    )
                    if isinstance(c, SQLAlias)
                    else FunctionsMixin._promote_fhirpath_text_deep(c)
                )
                for c in node.columns
            ]
            if node.from_clause is not None:
                fc = node.from_clause
                if isinstance(fc, SQLAlias):
                    fc.expr = FunctionsMixin._promote_fhirpath_text_deep(fc.expr)
                else:
                    node.from_clause = FunctionsMixin._promote_fhirpath_text_deep(fc)
            for join in node.joins or []:
                if isinstance(join.table, SQLAlias):
                    join.table.expr = FunctionsMixin._promote_fhirpath_text_deep(
                        join.table.expr
                    )
                else:
                    join.table = FunctionsMixin._promote_fhirpath_text_deep(join.table)
        elif isinstance(node, SQLCast):
            # EXP1-002: SQLCast's field is `expression` (not `operand`).
            node.expression = FunctionsMixin._promote_fhirpath_text_deep(node.expression)
        elif isinstance(node, SQLCase):
            # Simple-CASE operand and THEN results are value positions; the
            # WHEN conditions are predicates.
            if node.operand is not None:
                node.operand = FunctionsMixin._promote_fhirpath_text_deep(node.operand)
            node.when_clauses = [
                (cond, FunctionsMixin._promote_fhirpath_text_deep(res))
                for cond, res in node.when_clauses
            ]
            if node.else_clause is not None:
                node.else_clause = FunctionsMixin._promote_fhirpath_text_deep(
                    node.else_clause
                )
        elif isinstance(node, SQLUnion):
            # EXP1-002: SQLUnion carries `operands` (not left/right).
            node.operands = [
                FunctionsMixin._promote_fhirpath_text_deep(op)
                for op in node.operands
            ]
        return node

    def _translate_precision_pre(self, func, translator) -> "Optional[SQLExpression]":
        """Pre-translate CQL Precision() — preserve raw Decimal trailing zeros.

        CQL §22.24: Precision returns the number of digits of precision.
        For Decimal literals, trailing zeros are significant:
        Precision(1.58700) = 5, not 3.
        """
        from ...parser.ast_nodes import Literal as _ASTLiteral
        if func.arguments:
            arg = func.arguments[0]
            # Decimal literal with raw_str: pass the raw string to preserve
            # trailing zeros that Python float() would strip.
            if (isinstance(arg, _ASTLiteral)
                    and getattr(arg, 'type', None) in ('Decimal', 'Integer', 'Long')):
                # Numeric literals must reach CQLPrecision as VARCHAR text:
                # the native UDF is VARCHAR-typed and a raw INTEGER literal
                # raises a BinderException on the native path (while the
                # Python path silently duck-types it), diverging engines.
                raw = getattr(arg, 'raw_str', None) or str(getattr(arg, 'value', ''))
                return SQLFunctionCall(
                    name="CQLPrecision",
                    args=[SQLLiteral(value=raw)],
                )
        # Fall through: let the normal rename handle it
        return None

    @staticmethod
    def _collapse_interval_point_kind(arg: object) -> str | None:
        candidate = arg
        if isinstance(candidate, ListExpression):
            interval_elements = [
                element for element in candidate.elements
                if isinstance(element, Interval)
            ]
            if not interval_elements:
                return None
            candidate = interval_elements[0]
        if not isinstance(candidate, Interval):
            return None
        bounds = [candidate.low, candidate.high]
        if any(isinstance(bound, Quantity) for bound in bounds):
            return "quantity"
        if any(isinstance(bound, (DateTimeLiteral, TimeLiteral)) for bound in bounds):
            return "temporal"
        if any(
            isinstance(bound, Literal)
            and (
                bound.type in {"Integer", "Long", "Decimal"}
                or isinstance(bound.value, (int, float))
            )
            for bound in bounds
        ):
            return "numeric"
        return None

    @staticmethod
    def _collapse_per_incompatible(arg: object, per: object) -> bool:
        if not isinstance(per, Quantity):
            return False
        kind = FunctionsMixin._collapse_interval_point_kind(arg)
        if kind is None:
            return False
        unit = (per.unit or "").strip().lower()
        default_unit = unit in {"", "1"}
        temporal_units = {
            "year", "years", "a",
            "month", "months", "mo",
            "week", "weeks", "wk",
            "day", "days", "d",
            "hour", "hours", "h",
            "minute", "minutes", "min",
            "second", "seconds", "s",
            "millisecond", "milliseconds", "ms",
        }
        if kind == "numeric":
            return not default_unit
        if kind == "temporal":
            return unit not in temporal_units
        if kind == "quantity":
            return default_unit or unit in temporal_units
        return False

    def _translate_collapse(self, func: FunctionRef, args: list) -> SQLExpression:
        """Translate CQL Collapse to collapse_intervals UDF."""
        if len(func.arguments) > 1 and self._collapse_per_incompatible(func.arguments[0], func.arguments[1]):
            return SQLNull()
        arg = args[0]
        if (
            isinstance(arg, SQLQualifiedIdentifier)
            and len(arg.parts) == 2
            and self.context.query_builder
        ):
            alias_name, col_name = arg.parts
            for (cte_name, _), ref in self.context.query_builder.cte_references.items():
                if ref.alias == alias_name:
                    outer_pid = (
                        self._correlation_patient_alias()
                    )
                    arg = SQLSubquery(query=SQLSelect(
                        columns=[SQLFunctionCall(
                            name="json_group_array",
                            args=[SQLIdentifier(name=col_name)],
                        )],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=cte_name, quoted=True),
                            alias="_collapse_sub",
                        ),
                        where=SQLBinaryOp(
                            operator="=",
                            left=SQLQualifiedIdentifier(parts=["_collapse_sub", "patient_id"]),
                            right=SQLQualifiedIdentifier(parts=[outer_pid, "patient_id"]),
                        ),
                    ))
                    break
        if len(args) > 1:
            # CQL 1.5 §9 Collapse(argument, per): `per` only widens the merge
            # window (each interval's end is extended by `per` for the
            # overlap/meets decision); the output intervals keep their
            # ORIGINAL boundaries. Lowering through expand() truncated bounds
            # to the per grid and corrupted results (QA-002) — route to the
            # dedicated collapse_intervals_per UDF instead.
            if isinstance(arg, SQLSubquery):
                # Subqueries produce a json_group_array VARCHAR scalar —
                # EXCEPT list-typed sources, which return a DuckDB list and
                # must serialize via to_json before the JSON-array-string
                # UDF: (a) CSE union-chain value-CTE lookups carry
                # result_type List<Any>; (b) definition-reference lookups
                # `SELECT sub.value FROM "<Define>" ...` whose define is
                # List-typed (meta.cql_type) — CMS136 rolloutIntervals over
                # "ADHD Medications Taken on IPSD...".
                _rt = getattr(arg, "result_type", None)
                if _rt and str(_rt).startswith("List"):
                    arg = SQLFunctionCall(name="to_json", args=[arg])
                else:
                    # Bare definition-value lookups (`SELECT sub.value FROM
                    # "<CTE>" ...`): the value column's physical type is not
                    # statically known here (definition_meta/symbol may be
                    # out of scope — CMS136). Rewrite the projection with a
                    # runtime typeof discriminator: DuckDB lists serialize
                    # via to_json; VARCHAR JSON-array strings pass through.
                    _q = arg.query
                    if (
                        isinstance(_q, SQLSelect)
                        and len(_q.columns or []) == 1
                        and isinstance(_q.from_clause, SQLAlias)
                        and isinstance(_q.from_clause.expr, SQLIdentifier)
                        and _q.from_clause.expr.quoted
                        and not _q.joins
                        and not _q.group_by
                    ):
                        _c0 = _q.columns[0]
                        _c0e = _c0.expr if isinstance(_c0, SQLAlias) else _c0
                        if (
                            isinstance(_c0e, SQLQualifiedIdentifier)
                            and len(_c0e.parts) == 2
                            and _c0e.parts[0] == _q.from_clause.alias
                            and _c0e.parts[1] == "value"
                        ):
                            from ..types import SQLCase as _SQLCase2
                            _val = SQLQualifiedIdentifier(parts=[_c0e.parts[0], "value"])
                            arg = SQLSubquery(query=SQLSelect(
                                columns=[_SQLCase2(
                                    when_clauses=[(
                                        SQLBinaryOp(
                                            left=SQLFunctionCall(name="ends_with", args=[
                                                SQLFunctionCall(name="typeof", args=[_val]),
                                                SQLLiteral(value="[]"),
                                            ]),
                                            operator="=",
                                            right=SQLLiteral(value=True),
                                        ),
                                        SQLFunctionCall(name="to_json", args=[_val]),
                                    )],
                                    else_clause=_val,
                                )],
                                from_clause=_q.from_clause,
                                where=_q.where,
                                limit=_q.limit,
                            ))
            elif _is_list_returning_sql(arg):
                arg = SQLFunctionCall(name="to_json", args=[arg])
            elif isinstance(arg, SQLArray):
                arg = SQLFunctionCall(name="to_json", args=[arg])
            return SQLFunctionCall(name="collapse_intervals_per", args=[arg, args[1]])
        if _is_list_returning_sql(arg):
            arg = SQLFunctionCall(name="to_json", args=[arg])
        return SQLFunctionCall(name="collapse_intervals", args=[arg])

    def _translate_expand(self, func: FunctionRef) -> Optional[SQLExpression]:
        """Translate CQL Expand.

        For integer list-of-intervals with a single element, uses DuckDB's
        native ``generate_series`` + ``list_transform`` for efficient expansion
        that returns a proper DuckDB list (compatible with UNNEST).

        For single-interval overloads, routes to ``expand_points`` UDFs.
        For other list-of-intervals (dates, etc.), routes to ``expand`` UDFs.

        CQL §19.25.
        """
        if not func.arguments:
            return None

        first_arg = self.translate(func.arguments[0], usage=ExprUsage.SCALAR)

        from ...parser.ast_nodes import Interval as CQLInterval, ListExpression, Literal
        ast_arg = func.arguments[0]
        if isinstance(ast_arg, Literal) and ast_arg.value is None:
            return SQLNull()
        is_single_interval = isinstance(ast_arg, CQLInterval)
        if not is_single_interval:
            # CQL-15 EXPLORER QA-001: an interval-typed SQL operand (e.g.
            # First/Last/indexer selection over an interval list lowering
            # to LIST_EXTRACT) selects the single-interval overload
            # (List<T> of points) rather than the list-of-intervals one.
            is_single_interval = self._is_fhir_interval_expression(first_arg)

        if is_single_interval:
            # Single-interval overload → expand_points UDF (accepts VARCHAR)
            fn_name = "expand_points" if len(func.arguments) > 1 else "expand_points1"
            # QA-D03-002: `expand Interval<T>` is `List<T>` (CQL 1.5 §19.10),
            # so the JSON elements are numbers for a numeric point type and ISO
            # text for a temporal/Quantity one. Record which, so the ONE
            # coercion helper can parse the array with the right element type.
            element_type = _expand_point_element_sql_type(
                self._static_structural_type_name(ast_arg)
            )
            if len(func.arguments) > 1:
                per_arg = self.translate(func.arguments[1], usage=ExprUsage.SCALAR)
                result = SQLFunctionCall(name=fn_name, args=[first_arg, per_arg])
            else:
                result = SQLFunctionCall(name=fn_name, args=[first_arg])
            result.json_list_element_type = element_type
            return result

        # { Interval[low, high] } with no per: the point type and the
        # documented cap decide (`_expand_without_per_lowering`).
        if (
            isinstance(ast_arg, ListExpression)
            and len(ast_arg.elements) == 1
            and isinstance(ast_arg.elements[0], CQLInterval)
            and len(func.arguments) == 1
        ):
            lowered = self._expand_without_per_lowering(ast_arg.elements[0])
            if lowered is not None:
                return lowered

        # General list-of-intervals → expand UDF (accepts VARCHAR[])
        from ...translator.types import SQLArray
        if not isinstance(first_arg, SQLArray) and not (
            isinstance(first_arg, SQLFunctionCall)
            and first_arg.name
            and first_arg.name.startswith("list_")
        ):
            first_arg = SQLFunctionCall(name="list_value", args=[first_arg])
        fn_name = "expand" if len(func.arguments) > 1 else "expand1"

        if len(func.arguments) > 1:
            per_arg = self._translate_expand_per(func.arguments[1])
            return SQLFunctionCall(name=fn_name, args=[first_arg, per_arg])
        return SQLFunctionCall(name=fn_name, args=[first_arg])

    def _translate_expand_per(self, per_ast: Any) -> SQLExpression:
        """The ``per`` of ``expand``, typed for the engines.

        The engines take the interval point type's Quantity (a JSON object),
        never a bare SQL number. The ``per`` KEYWORD form already lowers a
        number to the unitless Quantity (``Quantity(value=2.0, unit="")``,
        parser ``_parse_per_value``); the function form ``expand(list, 2)``
        reached them as ``expand(VARCHAR[], INTEGER_LITERAL)`` and did not
        bind on either engine (QA-D07-003). A number in the function form is
        therefore lowered exactly as the keyword form lowers it.
        """
        per_sql = self.translate(per_ast, usage=ExprUsage.SCALAR)
        if isinstance(per_ast, Quantity) or _infer_static_numeric_type(per_ast) is None:
            return per_sql
        per_value = _static_numeric_value(per_ast)
        if per_value is None:
            return per_sql
        # The value travels as the AUTHORED fixed-point text, never through
        # the float (`1e+20` in the JSON, REV2B-006): a JSON number token
        # may carry any number of digits and both engines read it as a
        # real, so no exponent is ever written (GLOBAL_RULES).
        try:
            per_text = format(Decimal(_bound_decimal_text(per_ast)), "f")
        except InvalidOperation:
            return per_sql
        return SQLFunctionCall(
            name="parse_quantity",
            args=[SQLLiteral(value=(
                '{"value": ' + per_text + ', "unit": "", "system": "http://unitsofmeasure.org"}'
            ))],
        )

    def _expand_without_per_lowering(self, interval_ast: Any) -> Optional[SQLExpression]:
        """``expand { Interval[low, high] }`` with no ``per``.

        CQL 1.5 §9.10 Expand has only the ``per`` overload ("the set of
        intervals of size per"); the one-argument form is the later shorthand
        (cql-tests cbba01a ``ExpandInterval``: Integer unit intervals) that
        steps by the point type's default unit. This lowering owns the case:

        * Integer or Long bounds with STATIC values keep the exact-integer
          ``generate_series`` path (``ExpandIntegerInterval``).
        * Integer or Long bounds whose VALUE is only known at run time
          (``Coalesce(1, 2)``, a parameter, a function call) go to the
          engines' bounded ``expand1``: ``generate_series`` has no cap and
          materialised 2,000,000 intervals for ``Interval[Coalesce(1, 2),
          2000000]`` where ``Interval[1 + 1, 2000000]`` was refused
          (REV2B-001). The engines refuse past ``EXPAND_MAX_POINTS`` with
          their typed error (``ExpandLimitError`` / ``ThrowExpandLimit``).
        * Any other TEMPORAL bound (Date/DateTime/Time) goes to the engine's
          ``expand1``, whose default step is the coarsest boundary precision
          (CQL 1.5 §9.10 Expand: "If the per argument is null, a per value
          will be constructed based on the coarsest precision of the
          boundaries of the intervals in the input set"): the old path cast
          the bound texts to INTEGER, answered NULL and never looked at the
          point type (QA-D07-002).
        * The documented 10,000-point cap is a REFUSAL, never a truncation:
          a static width past ``EXPAND_MAX_POINTS`` is a typed
          ``TranslationError`` naming the cap and the remedy (``Interval[0,
          19999999]`` once returned 20,000,000 elements in 28 s, +4.3 GB).
          A width only known at run time is left to the engines' own cap.

        Returns None for a static Quantity interval (the general ``expand1``
        path, which owns that point type).
        """
        if interval_ast.low is None or interval_ast.high is None:
            return None
        bounds = (interval_ast.low, interval_ast.high)
        numeric_types = [_infer_static_numeric_type(bound) for bound in bounds]
        temporal_infos = [self._static_temporal_precision_info(bound) for bound in bounds]
        from ...translator.type_map import infer_cql_type_compat

        # Each bound's type is its static numeric type when it has one, else
        # the type the type map infers for it. A MIXED pair (`Interval[1,
        # duration in days between ...]`, CMS871) is an Integer interval too:
        # demanding both-or-neither here sent it to the untyped general path.
        bound_types = [
            bound_type
            if bound_type is not None
            else self._bare_cql_type_name(infer_cql_type_compat(self.context, bound))
            for bound, bound_type in zip(bounds, numeric_types)
        ]
        is_integer_interval = all(
            bound_type in ("Integer", "Long") for bound_type in bound_types
        )
        if is_integer_interval:
            low_value = _static_numeric_value(interval_ast.low)
            high_value = _static_numeric_value(interval_ast.high)
            if low_value is None or high_value is None:
                # REV2B-001: `generate_series` is uncapped; a bound whose
                # value is only known at run time takes the engines' bounded
                # expand, exactly like the other run-time widths.
                return self._expand_engine_default(
                    interval_ast, null_when_inverted=True
                )
            if not interval_ast.low_closed:
                low_value += 1
            if not interval_ast.high_closed:
                high_value -= 1
            width = int(high_value - low_value + 1)
            if width > EXPAND_MAX_POINTS:
                raise TranslationError(_expand_cap_error(_interval_cql_text(interval_ast), width))
            return self._expand_integer_series(interval_ast)
        if all(info is not None for info in temporal_infos):
            # The `T` makes a day-precision literal (`@2024-01-01T`) a
            # DateTime, the same test `_is_engine_routed_mixed_precision_
            # interval_membership` applies in `_operators.py`.
            is_time = [
                isinstance(bound, TimeLiteral)
                or (isinstance(bound, DateTimeLiteral) and str(bound.value).startswith("T"))
                for bound in bounds
            ]
            if is_time[0] != is_time[1]:
                return None
            coarsest_rank = min(info[0] for info in temporal_infos if info is not None)
            count = _static_temporal_point_count(
                str(interval_ast.low.value), str(interval_ast.high.value), coarsest_rank,
            )
            if count is not None and count > EXPAND_MAX_POINTS:
                raise TranslationError(_expand_cap_error(_interval_cql_text(interval_ast), count))
            return self._expand_engine_default(interval_ast)
        if _is_decimal_point_interval(numeric_types):
            # The point type is Decimal (an Integer bound promotes, CQL 1.5
            # §Arithmetic Operators header / §Interval: the point type of
            # mixed bounds is the wider one), so the Decimal rule applies:
            # the engines' default Decimal unit is the type's step, 10^-8.
            # `Interval[1.0, 3]` matched neither branch and reached the
            # engines as a Decimal-low / Integer-high pair, which they
            # answered `[]` (REV2B-003).
            low_text = _bound_decimal_text(interval_ast.low)
            high_text = _bound_decimal_text(interval_ast.high)
            count = _static_decimal_point_count(low_text, high_text)
            if count is not None and count > EXPAND_MAX_POINTS:
                raise TranslationError(_expand_cap_error(_interval_cql_text(interval_ast), count))
            return self._expand_engine_default(interval_ast)
        return None

    def _expand_interval_list_sql(self, interval_ast: Any) -> SQLFunctionCall:
        """``[intervalFromBounds(low, high, lowClosed, highClosed)]`` for a literal interval."""
        low_sql = self.translate(interval_ast.low, usage=ExprUsage.SCALAR)
        high_sql = self.translate(interval_ast.high, usage=ExprUsage.SCALAR)
        return SQLFunctionCall(
            name="list_value",
            args=[SQLFunctionCall(
                name="intervalFromBounds",
                args=[
                    SQLCast(expression=low_sql, target_type="VARCHAR"),
                    SQLCast(expression=high_sql, target_type="VARCHAR"),
                    SQLLiteral(value=interval_ast.low_closed),
                    SQLLiteral(value=interval_ast.high_closed),
                ],
            )],
        )

    def _expand_engine_default(
        self, interval_ast: Any, null_when_inverted: bool = False
    ) -> SQLFunctionCall:
        """The engines' one-argument ``expand``: the point type's default unit.

        ``null_when_inverted`` (Integer bounds whose values are only known at
        run time) writes the interval through a ``CASE`` that answers NULL
        when the low bound is greater than the high one. ``Interval[1, -3]``
        is a null interval (CQL 1.5 §2.5.8 / §Interval: an interval whose low
        boundary is greater than its high boundary is null) and a null
        ELEMENT contributes nothing to an expansion (§Expand; the engines
        exclude it). ``intervalFromBounds`` itself REFUSES an inverted pair by
        doctrine, and the former ``generate_series`` path answered ``[]`` for
        it: CMS871 expands ``Interval[1, duration in days between start of
        E.period and end of E.period]`` over every encounter, duration 0 or
        negative for a same-day stay. A null BOUND is untouched (the half-open
        interval still reaches the engine).
        """
        interval_sql = self._expand_interval_list_sql(interval_ast)
        if null_when_inverted:
            from ...translator.types import SQLCase

            low_sql = self.translate(interval_ast.low, usage=ExprUsage.SCALAR)
            high_sql = self.translate(interval_ast.high, usage=ExprUsage.SCALAR)
            low_num = SQLCast(expression=low_sql, target_type="DOUBLE", try_cast=True)
            high_num = SQLCast(expression=high_sql, target_type="DOUBLE", try_cast=True)
            interval_sql.args = [
                SQLCase(
                    when_clauses=[(SQLBinaryOp(operator="<=", left=low_num, right=high_num),
                                   interval_sql.args[0])],
                )
            ]
        return SQLFunctionCall(name="expand1", args=[interval_sql])

    def _expand_integer_series(self, interval_ast: Any) -> SQLFunctionCall:
        """Exact Integer expansion through ``generate_series`` (no binary64 step)."""
        low_sql = self.translate(interval_ast.low, usage=ExprUsage.SCALAR)
        high_sql = self.translate(interval_ast.high, usage=ExprUsage.SCALAR)
        # Adjust for open bounds: integer [1, 10) → generate_series(1, 9)
        if not interval_ast.low_closed:
            low_sql = SQLBinaryOp(operator="+", left=low_sql, right=SQLLiteral(value=1))
        if not interval_ast.high_closed:
            high_sql = SQLBinaryOp(operator="-", left=high_sql, right=SQLLiteral(value=1))
        # Ensure integer type for generate_series (cqlDurationBetween returns VARCHAR)
        low_sql = SQLCast(expression=low_sql, target_type="INTEGER", try_cast=True)
        high_sql = SQLCast(expression=high_sql, target_type="INTEGER", try_cast=True)
        series = SQLFunctionCall(name="generate_series", args=[low_sql, high_sql])
        lambda_param = SQLIdentifier(name="x")
        lambda_body = SQLFunctionCall(
            name="intervalFromBounds",
            args=[
                SQLCast(expression=lambda_param, target_type="VARCHAR"),
                SQLCast(expression=SQLIdentifier(name="x"), target_type="VARCHAR"),
                SQLLiteral(value=True),
                SQLLiteral(value=True),
            ],
        )
        return SQLFunctionCall(
            name="list_transform",
            args=[series, SQLLambda(param="x", body=lambda_body)],
        )

    def _translate_type_conversion(self, name: str, args: List[SQLExpression]) -> SQLExpression:
        """Translate a CQL type conversion function."""
        name_lower = name.lower()
        type_map = {
            "toboolean": "BOOLEAN",
            "tostring": "VARCHAR",
            "tointeger": "INTEGER",
            "todecimal": "DOUBLE",
            "todate": "DATE",
            "todatetime": "TIMESTAMP",
            "totime": "TIME",
        }

        target_type = type_map.get(name_lower)
        if target_type and args:
            # ToTime needs special handling — use the macro which strips 'T' prefix
            if name_lower == "totime":
                return SQLFunctionCall("ToTime", args)
            # ToString(Quantity): CQL §22.31 — format as "<value> '<unit>'"
            if name_lower == "tostring":
                arg = args[0]
                # EXP1-003: route on SQL AST SHAPE, never on rendered SQL
                # text — the old `'Quantity' in arg.to_sql()` sniff (a)
                # crashed on placeholder-bearing args and (b) misrouted any
                # string literal containing the word "Quantity" (e.g.
                # ToString('Order Quantity')) into QuantityToString.
                if _is_ratio_expression(arg):
                    return SQLFunctionCall("RatioToString", args)
                if (
                    isinstance(arg, SQLFunctionCall)
                    and arg.name
                    and arg.name.lower() in ("parse_quantity", "quantityadd",
                                             "quantitysubtract", "quantitymultiply",
                                             "quantitydivide", "quantityconvert")
                ):
                    return SQLFunctionCall("QuantityToString", args)
                return SQLFunctionCall("ToString", args)
            if name_lower in ('todatetime', 'todate'):
                macro_name = "ToDateTime" if name_lower == "todatetime" else "ToDate"
                return SQLFunctionCall(macro_name, args)
            if name_lower in ("toboolean", "tointeger", "todecimal"):
                macro_name = {
                    "toboolean": "ToBoolean",
                    "tointeger": "ToInteger",
                    "todecimal": "ToDecimal",
                }[name_lower]
                return SQLFunctionCall(name=macro_name, args=args)
            # Use TRY_CAST to avoid Conversion Errors.
            return SQLCast(expression=args[0], target_type=target_type, try_cast=True)

        return args[0] if args else SQLNull()

    def _translate_exists(self, source: SQLExpression, negated: bool = False) -> SQLExpression:
        """Translate an exists expression."""
        if negated:
            return SQLUnaryOp(operator="IS NULL", operand=source, prefix=False)
        return SQLUnaryOp(operator="IS NOT NULL", operand=source, prefix=False)

    def _build_correlated_exists(self, cte_name: str) -> SQLExpression:
        """
        Build a correlated EXISTS subquery for a CTE reference.

        In population context, EXISTS subqueries must correlate the CTE's patient_id
        with the outer query's patient context to avoid cross-patient data leakage.

        Args:
            cte_name: The name of the CTE to reference.

        Returns:
            SQLExists with correlated WHERE clause if in population context,
            otherwise a simple EXISTS.
        """
        # Build the subquery: SELECT 1 FROM "CTE" sub WHERE sub.patient_id = outer.patient_id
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

        meta = self.context.get_definition_meta(cte_name)
        if (meta and meta.is_scalar_boolean) or (
            meta is None and self._is_forward_ref_value_boolean(cte_name)
        ):
            correlation_where = SQLBinaryOp(
                operator="AND",
                left=correlation_where,
                right=SQLBinaryOp(
                    operator="IS NOT",
                    left=SQLQualifiedIdentifier(parts=["sub", "value"]),
                    right=SQLNull(),
                ),
            )

        # Use SQLAlias for the FROM clause to enable correlation detection
        # Note: No LIMIT 1 - EXISTS stops at first match anyway
        exists_select = SQLSelect(
            columns=[SQLLiteral(value=1)],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=cte_name, quoted=True),
                alias="sub",
            ),
            where=correlation_where,
        )

        return SQLExists(subquery=SQLSubquery(query=exists_select))

    @staticmethod
    def _strip_aggregates_for_exists(select: "SQLSelect") -> "SQLSelect":
        """Replace aggregate columns with ``SELECT 1`` for EXISTS subqueries.

        Aggregate functions like ``list()`` always produce exactly one output
        row even when the input set is empty.  This breaks ``NOT EXISTS``
        checks because the subquery returns a row regardless of input.
        Since EXISTS only needs to know whether any rows match, we can
        safely replace aggregate column lists with a literal ``1``.
        """
        _AGGREGATE_NAMES = frozenset({"list", "count", "sum", "avg", "min", "max",
                                       "string_agg", "array_agg", "group_concat"})
        if not isinstance(select, SQLSelect) or not select.columns:
            return select
        has_aggregate = False
        for col in select.columns:
            expr = col.expr if isinstance(col, SQLAlias) else col
            if (
                isinstance(expr, SQLFunctionCall)
                and expr.name.upper() == "COALESCE"
                and expr.args
            ):
                expr = expr.args[0]
            if isinstance(expr, SQLFunctionCall) and expr.name.lower() in _AGGREGATE_NAMES:
                has_aggregate = True
                break
        if has_aggregate:
            return SQLSelect(
                columns=[SQLLiteral(value=1)],
                from_clause=select.from_clause,
                joins=select.joins,
                where=select.where,
                group_by=select.group_by,
                having=select.having,
                order_by=select.order_by,
                limit=select.limit,
                distinct=select.distinct,
                distinct_on=select.distinct_on,
            )
        return select

    def _add_patient_id_correlation_to_exists(self, select: "SQLSelect") -> "SQLSelect":
        """Add patient_id correlation to an EXISTS subquery's inner SELECT.

        When an ``exists`` wraps a query whose FROM clause is backed by a CTE
        (or UNION of CTEs), the inner query must be correlated with the outer
        query's patient context to prevent cross-patient data leakage.

        The ``with/such that`` code-path already adds this correlation
        (see ``_translate_query``).  This helper covers the ``exists(query)``
        code-path which previously did not.
        """
        from ...translator.placeholder import RetrievePlaceholder

        # Determine the outer alias to correlate against. WP-43: an alias bound to
        # each ELEMENT of a list source has no patient_id; correlate to the row
        # alias recorded for it, or to the enclosing patient.
        outer_alias = self._correlation_patient_alias()
        if not outer_alias and self.context.is_patient_context():
            # translate_library() builds patient-scalar CTE bodies before the
            # surrounding FROM _patients AS _pt wrapper exists.  Use the same
            # deferred alias expected by cte_manager so scalar subqueries such
            # as singleton-from(query) are still correlated per patient.
            outer_alias = "_pt"
        if not outer_alias:
            return select

        # Extract inner alias from FROM clause
        from_clause = select.from_clause
        if not isinstance(from_clause, SQLAlias):
            return select
        inner_alias = from_clause.alias
        if not inner_alias or inner_alias == outer_alias:
            return select

        # Check if the FROM source is CTE-backed (has patient_id column)
        def _is_cte_backed(expr):
            if isinstance(expr, SQLAlias):
                return _is_cte_backed(expr.expr)
            if isinstance(expr, SQLIdentifier) and expr.quoted:
                return True
            if isinstance(expr, RetrievePlaceholder):
                return True
            if isinstance(expr, SQLUnion):
                return True
            if isinstance(expr, SQLSubquery):
                inner = expr.query
                if isinstance(inner, SQLSelect) and inner.from_clause:
                    return _is_cte_backed(inner.from_clause)
                if isinstance(inner, SQLUnion):
                    return True
            return False

        if not _is_cte_backed(from_clause):
            return select

        # Check if patient_id correlation is already present (avoid duplicates)
        def _has_patient_id_corr(where_expr):
            if isinstance(where_expr, SQLBinaryOp):
                if where_expr.operator == "=":
                    left_str = _qual_id_str(where_expr.left)
                    right_str = _qual_id_str(where_expr.right)
                    if left_str and right_str:
                        if "patient_id" in left_str and "patient_id" in right_str:
                            return True
                if where_expr.operator == "AND":
                    return _has_patient_id_corr(where_expr.left) or _has_patient_id_corr(where_expr.right)
            return False

        def _qual_id_str(expr):
            if isinstance(expr, SQLQualifiedIdentifier):
                return ".".join(str(p) for p in expr.parts)
            return None

        if select.where and _has_patient_id_corr(select.where):
            return select

        # Add: inner_alias.patient_id = outer_alias.patient_id
        patient_corr = SQLBinaryOp(
            left=SQLQualifiedIdentifier(parts=[inner_alias, "patient_id"]),
            operator="=",
            right=SQLQualifiedIdentifier(parts=[outer_alias, "patient_id"]),
        )
        new_where = (
            SQLBinaryOp(left=select.where, operator="AND", right=patient_corr)
            if select.where
            else patient_corr
        )
        return SQLSelect(
            columns=select.columns,
            from_clause=select.from_clause,
            where=new_where,
            joins=getattr(select, 'joins', None),
            group_by=getattr(select, 'group_by', None),
            having=getattr(select, 'having', None),
            order_by=getattr(select, 'order_by', None),
            limit=getattr(select, 'limit', None),
            distinct=getattr(select, 'distinct', None),
        )

    def _get_operand_resource_type(self, operand: SQLExpression) -> Optional[str]:
        """Extract resource type from a union operand if determinable."""
        if isinstance(operand, RetrievePlaceholder):
            return operand.resource_type
        if isinstance(operand, SQLSubquery):
            inner = operand.query if hasattr(operand, 'query') else None
            if isinstance(inner, RetrievePlaceholder):
                return inner.resource_type
            if isinstance(inner, SQLSelect) and inner.from_clause:
                from_clause = inner.from_clause
                if isinstance(from_clause, SQLIdentifier) and from_clause.quoted:
                    name = from_clause.name
                    if ":" in name:
                        return name.split(":")[0].strip()
        if isinstance(operand, SQLIdentifier) and operand.quoted:
            name = operand.name
            if ":" in name:
                return name.split(":")[0].strip()
        return None

    def _check_union_disjointness(self, operands: List[SQLExpression]) -> bool:
        """Check if all union operands reference different resource types."""
        resource_types = [self._get_operand_resource_type(op) for op in operands]
        all_known = all(rt is not None for rt in resource_types)
        if not all_known or len(resource_types) < 2:
            return False
        return len(set(resource_types)) == len(resource_types)

    def _extract_subqueries_from_union(self, expr: SQLExpression) -> List[SQLExpression]:
        """
        Recursively extract subqueries from nested jsonConcat expressions.

        Args:
            expr: SQL expression that might be jsonConcat with subquery args

        Returns:
            List of SQLSubquery objects found, or empty list if not extractable
        """
        if isinstance(expr, SQLSubquery):
            return [expr]

        if isinstance(expr, SQLFunctionCall) and expr.name.lower() == "jsonconcat":
            left_subs = self._extract_subqueries_from_union(expr.args[0]) if len(expr.args) > 0 else []
            right_subs = self._extract_subqueries_from_union(expr.args[1]) if len(expr.args) > 1 else []
            return left_subs + right_subs

        if isinstance(expr, SQLUnion):
            # Already a union, extract all subquery operands
            result = []
            for op in expr.operands:
                if isinstance(op, SQLSubquery):
                    result.append(op)
            return result

        # Wrap row-producing set operations (INTERSECT, EXCEPT) in a
        # subquery so they can participate in UNION composition.
        # Normalize operands: strip patient_id correlation added by
        # SCALAR-context translation, since in UNION context each branch
        # must produce ALL rows independently.
        if isinstance(expr, (SQLIntersect, SQLExcept)):
            normalized_ops = [self._normalize_set_operand_for_union(op) for op in expr.operands]
            return [SQLSubquery(query=type(expr)(operands=normalized_ops))]

        return []  # Cannot extract - not a union-compatible expression

    @staticmethod
    def _normalize_set_operand_for_union(op: SQLExpression) -> SQLExpression:
        """Strip patient_id correlation from a set operation operand.

        When ExpressionRefs are translated in SCALAR context, they gain
        ``WHERE sub.patient_id = <alias>.patient_id``.  In UNION context
        that correlation is invalid (there is no outer ``FROM _patients``).
        This helper widens the subquery to ``SELECT * FROM "CTE"`` and
        removes the correlation filter.
        """
        if isinstance(op, SQLSubquery) and isinstance(op.query, SQLSelect):
            inner = op.query
            where = inner.where
            if where is not None and _is_patient_id_correlation(where):
                from_clause = inner.from_clause
                if isinstance(from_clause, SQLAlias) and isinstance(from_clause.expr, SQLIdentifier):
                    from_ident = from_clause.expr
                elif isinstance(from_clause, SQLIdentifier):
                    from_ident = from_clause
                else:
                    return op
                return SQLSubquery(query=SQLSelect(
                    columns=[SQLIdentifier(name="*")],
                    from_clause=from_ident,
                ))
        return op

    def _translate_age_function(
        self,
        name: str,
        args: list[SQLExpression],
        *,
        birth_date: SQLExpression | None = None,
    ) -> SQLExpression:
        """Translate AgeInYears/AgeInMonths/etc. per CQL §Age.

        Age operators are defined in terms of a duration calculation, so
        they delegate to cqlDurationBetween (§22.21 semantics): a partial
        birthDate below the operator precision yields an uncertainty
        interval rather than a crisp day-1-based value. AgeInYears and
        AgeInMonths use Today(); finer precisions use Now().

        CQL 1.5 §22.21 defines ``AgeInYears()`` with NO argument: it is the
        age of the patient in context. ``birth_date`` is for the METHOD
        spelling over another Patient (``P.ageInYears()``, WP-29) and is
        never filled from ``args``.
        """
        name_lower = name.lower()

        # WP-29: the one-argument FUNCTION spelling `AgeInYears(birthDate)` is
        # not a CQL operator either. It used to be accepted silently and
        # answered the plausible thing (the age of that date today).
        if args:
            from ...errors import TranslationError as _TE

            _display = "AgeIn" + name_lower[5:].title()
            raise _TE(
                f"CQL '{_display}' takes no argument: {_display}() is the age of "
                f"the patient today. {_display}(birthDate) is not a CQL operator; "
                f"the age of a given birth date today is "
                f"Calculate{_display}(birthDate)."
            )

        # Map to cqlDurationBetween precision units
        unit_map = {
            "ageinyears": "year",
            "ageinmonths": "month",
            "ageinweeks": "week",
            "ageindays": "day",
            "ageinhours": "hour",
            "ageinminutes": "minute",
            "ageinseconds": "second",
            "age": "year",
        }
        unit = unit_map.get(name_lower, "year")

        if birth_date is None:
            # Use the current Patient columns folded into _patients.
            self.context._needs_demographics = True
            _outer_pid = self._correlation_patient_alias()
            if _outer_pid == "_pt":
                birth_date = SQLQualifiedIdentifier(parts=["_pt", "birth_date"])
            else:
                birth_date = SQLSubquery(query=SQLSelect(
                    columns=[SQLQualifiedIdentifier(parts=["_pd", "birth_date"])],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name="_patients"),
                        alias="_pd",
                    ),
                    where=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["_pd", "patient_id"]),
                        right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                    ),
                    limit=1,
                ))

        if name_lower in ("ageinhours", "ageinminutes", "ageinseconds"):
            current_reference: SQLExpression = SQLRaw(
                "STRFTIME(CURRENT_TIMESTAMP, '%Y-%m-%dT%H:%M:%S')"
            )
        else:
            current_reference = SQLCast(
                expression=SQLFunctionCall(name="CURRENT_DATE", args=[]),
                target_type="VARCHAR",
            )

        age_call = SQLFunctionCall(
            name="cqlDurationBetween",
            args=[
                SQLCast(expression=birth_date, target_type="VARCHAR"),
                current_reference,
                SQLLiteral(value=unit),
            ],
        )
        # S22f-promotion (design seam A): this call derives from the
        # context patient's birthDate — attach the property provenance
        # so the audit wrapper can emit audit_patient_property instead
        # of a bare audit_leaf (the _audit_target attribute protocol).
        # S22f-promotion (design seam A): record the context-patient
        # property read in the TRANSLATION CONTEXT (keyed by the define
        # being translated) — node-level Python attributes do not
        # survive the operator-mixin rebuilds, the context does.
        # REVIEW FIX 2: only when the value is the DIRECT _pt column —
        # the _pd-correlated subquery built under non-_pt outer aliases
        # (query scopes like exists([Obs] O where AgeInYearsAt(...)))
        # does not survive into the define's audit CTE (binder error);
        # those defines keep their pre-campaign behavior.
        current_def = getattr(self.context, "_current_definition", None)
        if current_def and isinstance(birth_date, SQLQualifiedIdentifier) and birth_date.parts[:1] == ["_pt"]:
            props = getattr(self.context, "_patient_property_defs", None)
            if props is None:
                props = {}
                self.context._patient_property_defs = props
            # S26 (item 7): 3-tuple (attr, value SQL, deriving operator)
            # — the operator feeds the explain-seam property leaf;
            # older 2-tuple readers index positionally-safe.
            props.setdefault(current_def, ("birthDate", birth_date, "AgeIn" + unit.capitalize() + ("s" if not unit.endswith("s") else "")))
        return age_call

    def _translate_age_at_function(
        self,
        name: str,
        args: list[SQLExpression],
        *,
        birth_date: SQLExpression | None = None,
    ) -> SQLExpression:
        """
        Translate age calculation functions with explicit as_of date.

        CQL 1.5 section 22.21: ``AgeInYearsAt(asOf DateTime)`` takes ONE argument
        and is the age of the patient in context at that date. It lowers to the
        ``CalculateAgeInYearsAt(birthDate, asOf)`` UDF with the context
        patient's birth date. Any other arity is a typed ``TranslationError``
        (WP-27): ``AgeInYearsAt(birthDate, asOf)`` is not a CQL operator.

        ``birth_date`` overrides the context patient's birth date; the METHOD
        spelling over another Patient passes that patient's birth date
        (``P.ageInYearsAt(asOf)``, WP-29).

        In population mode this function uses birthday-aware age calculation
        from current Patient columns folded into the _patients CTE.
        """
        # Map function names to UDF names (proper casing)
        udf_name_map = {
            "ageinyearsat": "AgeInYearsAt",
            "ageinmonthsat": "AgeInMonthsAt",
            "ageinweeksat": "AgeInWeeksAt",
            "ageindaysat": "AgeInDaysAt",
            "ageinhoursat": "AgeInHoursAt",
            "ageinminutesat": "AgeInMinutesAt",
            "ageinsecondsat": "AgeInSecondsAt",
        }

        udf_name = udf_name_map.get(name.lower(), "AgeInYearsAt")

        # CQL passes ONE argument, the as-of date; the patient is the one in
        # context, whose birth date comes from the _patients CTE.
        if len(args) == 1:
            # Use current Patient columns folded into _patients for birthday-aware
            # age calculation. CQL §AgeAt: shorthand for CalculateAgeIn...At,
            # a duration calculation — the CalculateAgeIn*At UDFs implement
            # §22.21 uncertainty semantics (interval JSON for partial
            # birthDates) with the negative-age null convention.
            if birth_date is None:
                self.context._needs_demographics = True
            calc_udf_map = {
                "ageinyearsat": "CalculateAgeInYearsAt",
                "ageinmonthsat": "CalculateAgeInMonthsAt",
                "ageinweeksat": "CalculateAgeInWeeksAt",
                "ageindaysat": "CalculateAgeInDaysAt",
                "ageinhoursat": "CalculateAgeInHoursAt",
                "ageinminutesat": "CalculateAgeInMinutesAt",
                "ageinsecondsat": "CalculateAgeInSecondsAt",
            }
            calc_udf_name = calc_udf_map.get(name.lower(), "CalculateAgeInYearsAt")

            if birth_date is None:
                _outer_pid = self._correlation_patient_alias()
                if _outer_pid == "_pt":
                    birth_date = SQLQualifiedIdentifier(parts=["_pt", "birth_date"])
                else:
                    birth_date = SQLSubquery(query=SQLSelect(
                        columns=[SQLQualifiedIdentifier(parts=["_pd", "birth_date"])],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name="_patients"),
                            alias="_pd",
                        ),
                        where=SQLBinaryOp(
                            operator="=",
                            left=SQLQualifiedIdentifier(parts=["_pd", "patient_id"]),
                            right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                        ),
                        limit=1,
                    ))
            age_at_call = SQLFunctionCall(
                name=calc_udf_name,
                args=[
                    SQLCast(expression=birth_date, target_type="VARCHAR"),
                    SQLCast(expression=args[0], target_type="VARCHAR"),
                ],
            )
            # S22f-promotion seam A (see _translate_age_function) —
            # review fix 2: direct _pt column only (see there).
            current_def = getattr(self.context, "_current_definition", None)
            if current_def and isinstance(birth_date, SQLQualifiedIdentifier) and birth_date.parts[:1] == ["_pt"]:
                props = getattr(self.context, "_patient_property_defs", None)
                if props is None:
                    props = {}
                    self.context._patient_property_defs = props
                # S26 (item 7): 3-tuple (attr, value SQL, deriving operator).
                props.setdefault(current_def, ("birthDate", birth_date, calc_udf_name))
            return age_at_call
        # WP-27: CQL 1.5 section 22.21 defines `AgeInYearsAt(asOf DateTime)` - ONE
        # argument, the as-of date; the patient is the one in context. The
        # branches that used to be here took the DuckDB UDF's calling convention
        # `(patient_resource, as_of_date)` for a CQL signature. An author's
        # `AgeInYearsAt(Patient.birthDate, @2020)` therefore handed a DATE where
        # the patient resource was expected and answered null for every patient
        # (the Python UDF crashed instead), and `AgeInYearsAt()` answered null.
        # Neither is a CQL operator, so both are typed errors.
        from ...errors import TranslationError as _TE

        if args:
            raise _TE(
                f"CQL '{udf_name}' takes one argument, the as-of date: "
                f"{udf_name}(asOf) is the age of the patient in context at that "
                f"date. {udf_name}(birthDate, asOf) is not a CQL operator. To age "
                f"any birth date use Calculate{udf_name}(birthDate, asOf)."
            )
        raise _TE(
            f"CQL '{udf_name}' takes one argument, the as-of date: "
            f"{udf_name}(asOf) is the age of the patient in context at that "
            f"date. It has no zero-argument form; the patient's age today is "
            f"{udf_name[:-2]}()."
        )
