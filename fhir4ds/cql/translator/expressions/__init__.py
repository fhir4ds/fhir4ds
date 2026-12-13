"""
Expression translation for CQL to SQL.

This module provides the ExpressionTranslator class that translates
CQL expressions to SQL using the DuckDB FHIRPath UDFs.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

from ...parser.ast_nodes import (
    AggregateExpression,
    AliasRef,
    AllExpression,
    NamedTypeSpecifier,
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
    Property,
    QualifiedIdentifier,
    Quantity,
    Query,
    QuerySource,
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
)

from ...translator.component_codes import get_code_to_column_mapping
from ...translator.fhirpath_builder import (
    build_coding_exists_expr,
    build_where_return_expr,
    FHIRPathBuilder,
)

from ...translator.expressions._utils import (
    BINARY_OPERATOR_MAP,
    UNARY_OPERATOR_MAP,
    _is_list_returning_sql,
    _contains_sql_subquery,
    _ensure_scalar_body,
    _get_qicore_extension_fhirpath,
    _resolve_library_code_constant,
)
from ...translator.expressions._temporal import TemporalMixin
from ...translator.expressions._query import QueryMixin
from ...translator.expressions._core import CoreMixin
from ...translator.expressions._property import PropertyMixin
from ...translator.expressions._functions import FunctionsMixin
from ...translator.expressions._operators import OperatorsMixin
from ...translator.expressions._lists import ListsMixin

if TYPE_CHECKING:
    from ...translator.context import SQLTranslationContext

COMPONENT_CODE_TO_COLUMN = get_code_to_column_mapping()

from ...translator.expressions._refstrategy import _RefKind, _RefStrategy  # noqa: E402

class ExpressionTranslator(
    TemporalMixin, QueryMixin, OperatorsMixin,
    FunctionsMixin, PropertyMixin, CoreMixin, ListsMixin,
):
    """
    Translates CQL expressions to SQL.

    Handles translation of CQL AST nodes to SQL expression objects
    using DuckDB FHIRPath UDFs for FHIR resource navigation.

    Key patterns:
    - Property access: Patient.name -> fhirpath_text($patient_resource, 'name')
    - Choice types: Use COALESCE for effective[x], value[x], onset[x]
    - Boolean context: Use fhirpath_bool() when result goes to WHERE clause
    """

    def __init__(self, context: SQLTranslationContext):
        """
        Initialize the expression translator.

        Args:
            context: The translation context for symbol resolution.
        """
        self.context = context
        self._function_registry = None
        self._handler_cache: Dict[str, Optional[Tuple[Any, str]]] = {}

    def _get_function_registry(self):
        """Return the built-in function registry, constructing it on first use."""
        if self._function_registry is None:
            self._function_registry = self._build_function_registry()
        return self._function_registry

    def _build_function_registry(self):
        """Build the FunctionTranslationRegistry with all built-in CQL functions."""
        from ...translator.function_registry import FunctionTranslationRegistry
        registry = FunctionTranslationRegistry()

        # === Simple renames: CQL name → DuckDB name, args passed through ===
        _RENAMES = {
            "length": "LENGTH",
            "upper": "UPPER",
            "lower": "LOWER",
            "replace": "REPLACE",
            "split": "STR_SPLIT",
            "sqrt": "SQRT",
            "nullif": "NULLIF",
            "median": "MEDIAN",
            "mode": "MODE",
            "variance": "VARIANCE",
            "stddev": "STDDEV",
            "populationvariance": "VAR_POP",
            "populationstddev": "STDDEV_POP",
            "stddevpop": "STDDEV_POP",
            "distinct": "list_distinct",
            "flatten": "flatten",
            # FHIR4-94: `ConvertQuantity(argument Quantity, unit String)` had no
            # lowering, so it fell through to raw pass-through and emitted the CQL
            # spelling as a SQL identifier — a Catalog Error, since the
            # implementation is registered as `quantityConvert` in BOTH engines
            # (Python is the desktop authority per FHIR4-79, the C++ bundle serves
            # the browser). Renaming here keeps one implementation and fixes the
            # desktop and WASM surfaces at once.
            "convertquantity": "quantityConvert",
        }
        for cql, sql in _RENAMES.items():
            registry.register_rename(cql, sql)

        # Precision needs special handling to preserve trailing zeros in Decimal
        # literals (CQL §22.24).  When the argument is a Decimal literal with
        # raw_str, pass the raw string so the UDF counts actual fractional digits.
        # The pre_translate intercepts Decimal literals; the rename provides the
        # fallback for all other types (DateTime, Time, etc.).
        registry.register_pre_translate("flatten", self._translate_flatten_pre)
        registry.register_pre_translate("precision", self._translate_precision_pre)
        registry.register_rename("precision", "CQLPrecision")

        # Ceiling/Floor: CQL 1.5 Appendix B — Ceiling(Decimal)/Floor(Decimal)
        # return Integer; results outside the Integer extent are null ("If
        # the result of the operation cannot be represented as an Integer,
        # the result is null"), so narrow with TRY_CAST instead of a bare
        # CEIL/FLOOR rename.
        def _ceiling_floor(sql_name: str):
            def _handler(args, ctx):
                from ...translator.types import SQLCast
                if not args:
                    from ...translator.types import SQLNull
                    return SQLNull()
                return SQLCast(
                    expression=SQLFunctionCall(name=sql_name, args=args),
                    target_type="INTEGER",
                    try_cast=True,
                )
            return _handler
        registry.register("ceiling", _ceiling_floor("CEIL"), arity=1)
        registry.register("floor", _ceiling_floor("FLOOR"), arity=1)

        # === SQL keywords that must not have parentheses ===
        from ...translator.types import SQLRaw
        registry.register("today", lambda args, ctx: SQLRaw(raw_sql="CAST(CURRENT_DATE AS VARCHAR)"), arity=0)
        registry.register(
            "now",
            lambda args, ctx: SQLRaw(
                raw_sql=(
                    # CQL 1.5 §8.9 + DateTime model: millisecond max precision,
                    # so truncate CURRENT_TIMESTAMP's microseconds to 3 digits.
                    "regexp_replace("
                    "regexp_replace(REPLACE(CAST(CURRENT_TIMESTAMP AS VARCHAR), ' ', 'T'), "
                    "'\\.([0-9]{3})[0-9]+', '.\\1'), "
                    "'([+-][0-9]{2})$', '\\1:00')"
                )
            ),
            arity=0,
        )
        registry.register(
            "timeofday",
            lambda args, ctx: SQLRaw(raw_sql="'T' || SUBSTR(CAST(CURRENT_TIME AS VARCHAR), 1, 8)"),
            arity=0,
        )

        # === Parameterized translations: need arg manipulation ===

        # Type conversions
        registry.register("toboolean", lambda args, ctx: self._translate_type_conversion("toboolean", args))
        registry.register("tostring", lambda args, ctx: self._translate_type_conversion("tostring", args))
        registry.register("tointeger", lambda args, ctx: self._translate_type_conversion("tointeger", args))
        registry.register("todecimal", lambda args, ctx: self._translate_type_conversion("todecimal", args))
        registry.register("todate", lambda args, ctx: self._translate_type_conversion("todate", args))
        registry.register("todatetime", lambda args, ctx: self._translate_type_conversion("todatetime", args))
        registry.register("totime", lambda args, ctx: self._translate_type_conversion("totime", args))

        # String functions
        registry.register("substring", lambda args, ctx: self._translate_substring(args))
        registry.register("startswith", lambda args, ctx: self._translate_startswith(args))
        registry.register("endswith", lambda args, ctx: self._translate_endswith(args))
        registry.register("contains", lambda args, ctx: self._translate_contains_func(args))
        registry.register("positionof", lambda args, ctx: self._translate_positionof(args))
        registry.register("lastpositionof", lambda args, ctx: self._translate_lastpositionof(args))
        registry.register("splitonmatches", lambda args, ctx: SQLFunctionCall(name="SplitOnMatches", args=args))

        # Math functions
        registry.register_pre_translate("abs", self._translate_abs_pre)
        registry.register("abs", lambda args, ctx: self._translate_abs(args))
        registry.register("exp", lambda args, ctx: self._translate_exp(args))
        registry.register("log", lambda args, ctx: self._translate_log(args))
        registry.register("ln", lambda args, ctx: self._translate_ln(args))
        registry.register("power", lambda args, ctx: self._translate_power(args))
        registry.register_pre_translate("power", self._translate_power_pre)

        # Scalar min/max (2-arg: LEAST/GREATEST — only after aggregate pre-check)
        registry.register("min", lambda args, ctx: self._translate_scalar_min(args))
        registry.register("max", lambda args, ctx: self._translate_scalar_max(args))

        # Statistical aggregates (non-query path: simple name map)
        registry.register("sum", lambda args, ctx: self._translate_simple_aggregate("SUM", args))
        registry.register("avg", lambda args, ctx: self._translate_simple_aggregate("AVG", args))

        # Coalesce, Count, Exists
        registry.register("coalesce", lambda args, ctx: self._translate_coalesce(args))
        registry.register("count", lambda args, ctx: self._translate_count(args))
        registry.register("exists", lambda args, ctx: self._translate_exists_func(args))
        registry.register_pre_translate("empty", self._translate_empty_pre)
        registry.register("not exists", lambda args, ctx: self._translate_not_exists_func(args))

        # List functions
        registry.register("first", lambda args, ctx: self._translate_first(args))
        registry.register("last", lambda args, ctx: self._translate_last(args))
        registry.register_pre_translate(
            "first", self._translate_first_last_list_define_pre
        )
        registry.register_pre_translate(
            "last", self._translate_first_last_list_define_pre
        )
        registry.register("singletonfrom", lambda args, ctx: self._translate_singletonfrom(args))
        registry.register_pre_translate(
            "singletonfrom", self._translate_singleton_list_define_pre
        )

        # Misc
        registry.register("message", lambda args, ctx: self._translate_message(args))
        registry.register("quantity", lambda args, ctx: self._translate_quantity_constructor(args))
        # CQL IndexOf → CQLIndexOf macro (avoids C++ FHIRPath extension conflict)
        registry.register_rename("indexof", "CQLIndexOf")

        # Maximum/Minimum need raw CQL AST to extract type name
        registry.register_pre_translate("maximum", self._translate_maximum_pre)
        registry.register_pre_translate("minimum", self._translate_minimum_pre)
        registry.register_pre_translate("time", self._translate_time_pre, arity=1)

        # Date/time constructors
        registry.register("datetime", lambda args, ctx: self._translate_datetime_constructor(args))
        registry.register("date", lambda args, ctx: self._translate_date_constructor(args))
        registry.register("time", lambda args, ctx: self._translate_time_constructor(args))

        # Duration functions
        for dur_name in ("yearsbetween", "monthsbetween", "weeksbetween", "daysbetween",
                         "hoursbetween", "minutesbetween", "secondsbetween", "millisecondsbetween"):
            _n = dur_name
            registry.register(_n, lambda args, ctx, n=_n: self._translate_duration_between_func(n, args))
        for diff_name in ("differenceinyears", "differenceinmonths", "differenceindays",
                          "differenceinhours", "differenceinminutes", "differenceinseconds"):
            _n = diff_name
            registry.register(_n, lambda args, ctx, n=_n: self._translate_difference_between_func(n, args))

        # Age functions (no reference date) — arity=None covers 0 or 1 args
        for func_name in ("age", "ageinyears", "ageinmonths", "ageinweeks", "ageindays",
                          "ageinhours", "ageinminutes", "ageinseconds"):
            _name = func_name
            registry.register(
                _name,
                lambda args, ctx, n=_name: self._translate_age_function(n, args),
            )
        # AgeAt (with reference date)
        for func_name in (
            "ageinyearsat", "ageinmonthsat", "ageinweeksat", "ageindaysat",
            "ageinhoursat", "ageinminutesat", "ageinsecondsat",
        ):
            _name = func_name
            registry.register(
                _name,
                lambda args, ctx, n=_name: self._translate_age_at_function(n, args),
            )

        # === Pre-translate strategies: need raw CQL AST (aggregates on queries) ===
        for agg_name in ("anytrue", "alltrue", "anyfalse", "allfalse",
                         "min", "max", "sum", "avg", "average", "count",
                         "median", "mode", "stddev", "variance",
                         "populationstddev", "populationvariance",
                         "stddevpop", "product", "geometricmean"):
            registry.register_pre_translate(
                agg_name,
                self._translate_aggregate_pre,
            )

        return registry

    def _is_forward_ref_boolean(self, name: str, _visited: set | None = None) -> bool:
        """Check if a forward-referenced definition produces a boolean result.

        Uses the pre-populated CQL ASTs to inspect the expression type.
        Boolean definitions produce CTEs with only ``patient_id`` (no value
        or resource column), so references must use EXISTS rather than
        ``SELECT value``.
        """
        if _visited is None:
            _visited = set()
        if name in _visited:
            return False
        _visited.add(name)
        cql_asts = getattr(self.context, '_definition_cql_asts', {})
        cql_ast = cql_asts.get(name)
        if cql_ast is None:
            return False
        from ...parser.ast_nodes import (
            ExistsExpression, BinaryExpression, UnaryExpression,
            Identifier as CQLIdentifier,
        )
        if isinstance(cql_ast, ExistsExpression):
            return True
        if isinstance(cql_ast, UnaryExpression):
            op = getattr(cql_ast, 'operator', '').lower()
            if op in ('not', 'is null', 'is not null', 'is true', 'is false'):
                return True
        if isinstance(cql_ast, BinaryExpression):
            op = getattr(cql_ast, 'operator', '').lower()
            if op in ('=', '!=', '<>', '<', '>', '<=', '>=',
                      'and', 'or', 'xor', 'implies',
                      'on or before', 'on or after', 'before', 'after',
                      'starts', 'ends', 'during', 'overlaps', 'in',
                      '~', '!~', 'equivalent', 'not equivalent',
                      'same or before', 'same or after',
                      'includes', 'included in',
                      'properly includes', 'properly included in',
                      'meets', 'meets before', 'meets after',
                      'contains'):
                return True
            # Precision-qualified same operators: "same or before month of",
            # "same month or before", "same day as", etc.
            if op.startswith('same '):
                return True
        # Identifier reference: follow the chain
        if isinstance(cql_ast, CQLIdentifier):
            return self._is_forward_ref_boolean(cql_ast.name, _visited)
        return False

    def _is_forward_ref_value_boolean(self, name: str) -> bool:
        """True when forward-referenced define *name* will be a value-bearing Boolean CTE."""
        from ._utils import is_value_shaped_boolean_ref

        return is_value_shaped_boolean_ref(self.context, name)

    def _is_forward_ref_value_scalar(self, name: str) -> bool:
        """True when forward-referenced define *name* will hold ONE non-Boolean value."""
        from ._utils import is_value_shaped_scalar_ref

        return is_value_shaped_scalar_ref(self.context, name)

    def _translate_boolean_test_operand(self, source_node: Any) -> SQLExpression:
        """Translate the operand of ``is [not] true|false`` / ``IsTrue`` / ``IsFalse``.

        Direct FHIR properties keep ``boolean_context=True`` so dynamic FHIR
        boolean fields use ``fhirpath_bool``. Definition references that hold a
        typed scalar value (``Integer``, ``String``, ``Date``, value-bearing
        ``Boolean``, etc.) translate with ``ExprUsage.SCALAR`` and
        ``boolean_context=False`` so DuckDB's ``IsTrue``/``IsFalse`` macros can
        inspect ``typeof(x) = 'BOOLEAN'`` directly without coercing non-Boolean
        scalars through ``CAST(... AS BOOLEAN)`` (CQL-08 / FHIR4-104).
        """
        from ._utils import resolve_definition_ref_name

        ref_name = resolve_definition_ref_name(source_node, self.context)
        if ref_name is not None:
            meta = self.context.get_definition_meta(ref_name)
            if meta is not None:
                if meta.is_row_presence_boolean:
                    return self.translate(source_node, usage=ExprUsage.BOOLEAN)
                if (
                    meta.shape == RowShape.PATIENT_SCALAR
                    or (meta.shape == RowShape.UNKNOWN and meta.cql_type == "Boolean")
                ) and not meta.has_resource and not getattr(meta, "stores_list_value", False):
                    return self.translate(
                        source_node, usage=ExprUsage.SCALAR, boolean_context=False
                    )
            elif self._is_forward_ref_value_boolean(ref_name) or self._is_forward_ref_value_scalar(
                ref_name
            ):
                return self.translate(
                    source_node, usage=ExprUsage.SCALAR, boolean_context=False
                )
        return self.translate(source_node, boolean_context=True)

    def _translate_null_test_operand(self, source_node: Any) -> SQLExpression:
        """Translate the operand of ``is [not] null``.

        A value-bearing single-row define (including value-bearing Boolean
        defines, UNKNOWN-shape Boolean defines, included-library definitions,
        and forward references to them) holds one row per patient with a
        nullable ``value`` column: translate with ``ExprUsage.SCALAR`` so
        ``IS [NOT] NULL`` tests the column value rather than row existence,
        while keeping query/retrieve/RESOURCE_ROWS operands on the CQL-08
        existential LIST path (FHIR4-104).
        """
        from ._utils import resolve_definition_ref_name

        # FHIR4-143: `X as List<T> is [not] null` is the null test of the LIST, exactly as the
        # bare reference spells it (WP-20). Translated as the cast, an element-rows define
        # lowered to a per-ROW value lookup with no LIMIT -- a "More than one row returned by
        # a subquery" error wherever the test is read as a value.
        if isinstance(source_node, BinaryExpression) and source_node.operator == "as" and not getattr(
            source_node, "strict", False
        ):
            unwrapped = self._list_cast_source(source_node)
            if unwrapped is not None:
                source_node = unwrapped
        null_test_usage = None
        ref_name = resolve_definition_ref_name(source_node, self.context)
        if ref_name is not None:
            meta = self.context.get_definition_meta(ref_name)
            if meta is not None:
                if (
                    meta.shape in (RowShape.PATIENT_MULTI_VALUE, RowShape.RESOURCE_ROWS)
                    and not getattr(meta, "stores_list_value", False)
                ):
                    # FHIR4-143: an element-rows define is a query value, and the null test of a
                    # query value is EXISTENTIAL (CQL-08). Emit the EXISTS here, in any position:
                    # the generic per-row value lookup has no LIMIT and reads as "More than one
                    # row returned by a subquery" once the test sits in a value projection.
                    return self._build_correlated_exists(ref_name)
                if not meta.is_row_presence_boolean and (
                    meta.shape == RowShape.PATIENT_SCALAR
                    or (meta.shape == RowShape.UNKNOWN and meta.cql_type == "Boolean")
                ):
                    null_test_usage = ExprUsage.SCALAR
            elif self._is_forward_ref_value_boolean(ref_name):
                null_test_usage = ExprUsage.SCALAR
        return self.translate(
            source_node,
            boolean_context=False,
            usage=null_test_usage,
        )

    def _get_definition_value_column(self, name: str, _visited: set | None = None) -> str:
        """Determine correct value column for a definition CTE reference.

        Uses definition_meta if available, otherwise checks CQL ASTs
        for forward references (definitions not yet translated).
        """
        if _visited is None:
            _visited = set()
        if name in _visited:
            return "resource"
        _visited.add(name)
        meta = self.context.definition_meta.get(name)
        if meta:
            if meta.has_resource:
                return "resource"
            return meta.value_column
        # Forward reference: check CQL AST for return clause
        cql_asts = getattr(self.context, '_definition_cql_asts', {})
        cql_ast = cql_asts.get(name)
        if cql_ast is not None:
            from ...parser.ast_nodes import (
                Query as CQLQuery, FunctionRef, Retrieve, Identifier as CQLIdentifier,
                BinaryExpression as CQLBinaryExpr, QuerySource, Property, TupleExpression,
            )
            # Direct Query with return clause
            if isinstance(cql_ast, CQLQuery) and cql_ast.return_clause is not None:
                ret_expr = getattr(cql_ast.return_clause, "expression", cql_ast.return_clause)
                if isinstance(ret_expr, CQLIdentifier):
                    sources = cql_ast.source if isinstance(cql_ast.source, list) else [cql_ast.source]
                    for source in sources:
                        if isinstance(source, QuerySource) and source.alias == ret_expr.name:
                            return self._trace_source_column(name, set(_visited) - {name})
                if isinstance(ret_expr, TupleExpression):
                    return "resource"
                return "value"
            # FunctionRef (First/Last) wrapping a Query with return clause
            if isinstance(cql_ast, FunctionRef):
                fn = getattr(cql_ast, 'name', '')
                if fn.lower() in ('first', 'last'):
                    args = getattr(cql_ast, 'arguments', []) or []
                    if args and isinstance(args[0], CQLQuery):
                        outer_q = args[0]
                        # Direct return clause on the query
                        if outer_q.return_clause is not None:
                            ret_expr = getattr(outer_q.return_clause, "expression", outer_q.return_clause)
                            if isinstance(ret_expr, CQLIdentifier):
                                sources = outer_q.source if isinstance(outer_q.source, list) else [outer_q.source]
                                for source in sources:
                                    if isinstance(source, QuerySource) and source.alias == ret_expr.name:
                                        return self._trace_source_column(name, set(_visited) - {name})
                            if isinstance(ret_expr, TupleExpression):
                                return "resource"
                            return "value"
                        # Return clause on the inner query (source of outer)
                        inner_src = outer_q.source
                        if isinstance(inner_src, list) and len(inner_src) == 1:
                            inner_src = inner_src[0]
                        if hasattr(inner_src, 'expression') and isinstance(inner_src.expression, CQLQuery):
                            if inner_src.expression.return_clause is not None:
                                return "value"
                        return self._trace_source_column(name, set(_visited) - {name})
                # Scalar constructor functions produce value column
                if fn.lower() in ('datetime', 'date', 'time', 'now', 'today',
                                  'tointeger', 'todecimal', 'tostring', 'toboolean',
                                  'tolong', 'todate', 'todatetime', 'totime',
                                  'toquantity', 'toratio', 'toconcept'):
                    return "value"
            # Identifier reference to another definition — follow the chain
            # to inherit the target's column (e.g., "Denominator" = "IP")
            if isinstance(cql_ast, CQLIdentifier):
                return self._get_definition_value_column(cql_ast.name, _visited)
            # Union/intersect/except of definitions — inherit RESOURCE_ROWS
            if isinstance(cql_ast, CQLBinaryExpr):
                op = getattr(cql_ast, 'operator', '').lower()
                if op in ('union', 'intersect', 'except'):
                    def _expr_value_column(expr) -> str:
                        if isinstance(expr, CQLIdentifier):
                            return self._get_definition_value_column(expr.name, _visited)
                        if isinstance(expr, Retrieve):
                            return "resource"
                        if isinstance(expr, Property) and isinstance(expr.source, CQLIdentifier):
                            return self._get_definition_value_column(
                                f"{expr.source.name}.{expr.path}", _visited
                            )
                        if isinstance(expr, CQLQuery):
                            if expr.return_clause is not None:
                                ret_expr = getattr(expr.return_clause, "expression", expr.return_clause)
                                if isinstance(ret_expr, CQLIdentifier):
                                    sources = expr.source if isinstance(expr.source, list) else [expr.source]
                                    for source in sources:
                                        if isinstance(source, QuerySource) and source.alias == ret_expr.name:
                                            return _expr_value_column(source.expression)
                                return "value"
                            source = expr.source[0] if isinstance(expr.source, list) and expr.source else expr.source
                            if isinstance(source, QuerySource):
                                return _expr_value_column(source.expression)
                            return _expr_value_column(source)
                        if isinstance(expr, CQLBinaryExpr):
                            nested_op = getattr(expr, 'operator', '').lower()
                            if nested_op in ('union', 'intersect', 'except'):
                                left_col = _expr_value_column(expr.left)
                                right_col = _expr_value_column(expr.right)
                                return "resource" if "resource" in (left_col, right_col) else "value"
                        return "value"

                    left_col = _expr_value_column(cql_ast.left)
                    right_col = _expr_value_column(cql_ast.right)
                    return "resource" if "resource" in (left_col, right_col) else "value"
            # Non-retrieve expressions (scalars, booleans) use value column
            if not isinstance(cql_ast, (Retrieve, CQLQuery)):
                return "value"
        # Also check expression_definitions for forward references
        if hasattr(self.context, 'expression_definitions') and name in self.context.expression_definitions:
            ast_def = self.context.expression_definitions[name]
            expr_ast = ast_def.expression if hasattr(ast_def, 'expression') else None
            if expr_ast is not None:
                from ...parser.ast_nodes import Retrieve as _Retrieve, Query as _Query
                if not isinstance(expr_ast, (_Retrieve, _Query)):
                    return "value"
        return "resource"

    def _classify_definition_ref(
        self,
        name: str,
        usage: ExprUsage,
        meta: Optional[DefinitionMeta],
    ) -> "_RefStrategy":
        """Single source of truth for how to resolve a CTE reference.

        Both ``_build_promoted_definition_lookup`` (promoted defines) and the
        inline ``symbol_type == "definition"`` branch of
        ``_translate_identifier`` (non-promoted defines) must call this.
        Consolidating the decision here eliminates the parity-bug class where
        one path learns a lesson (e.g. "boolean defines need EXISTS") and the
        other path misses it.

        Returns a strategy describing the safe SQL shape. Callers are still
        free to substitute a JOIN-tracked reference (Path B does this for
        LIST-context references when a ``query_builder`` is active).
        """
        # Determine if this define is "boolean-like": drops rows when false,
        # so its CTE carries only ``patient_id`` (no value/resource column).
        # Two ways to learn this: from populated meta, or via forward-ref AST
        # inspection when meta isn't populated yet.
        is_boolean_scalar = (
            meta.is_row_presence_boolean
            if meta is not None
            else self._is_forward_ref_boolean(name)
        )

        # EXISTS usage: EXISTS is the safe form (row-count semantics for
        # exists() style references).
        if usage == ExprUsage.EXISTS:
            return _RefStrategy(kind=_RefKind.EXISTS)

        # BOOLEAN usage (logical-operator operands): EXISTS is only correct
        # for row-presence boolean CTEs (is_boolean_scalar), whose CTE drops
        # rows when false. A value-bearing define (e.g. `define F: Patient
        # .active` or a value-bearing single-element Boolean define like
        # `define S: singleton from (... return <bool>)`) keeps one row per
        # patient with a TRUE/FALSE/NULL value column, so EXISTS would be
        # always-true and destroy CQL three-valued logic. Contribute the VALUE
        # instead, via a correlated scalar lookup. The same applies to
        # stored-list value defines; the caller unwraps element 1 before the
        # Boolean cast.
        if usage == ExprUsage.BOOLEAN:
            if not is_boolean_scalar:
                if meta is None and self._is_forward_ref_value_boolean(name):
                    return _RefStrategy(kind=_RefKind.CORRELATED_SCALAR, column="value")
                if meta is not None:
                    _cql_t = str(meta.cql_type or "")
                    _is_bool_capable = (
                        meta.projects_value
                        or (_cql_t == "Boolean" and meta.shape in (RowShape.PATIENT_SCALAR, RowShape.UNKNOWN))
                        or meta.has_resource
                        or getattr(meta, "stores_list_value", False)
                        or (
                            meta.shape == RowShape.PATIENT_SCALAR
                            and (
                                _cql_t in ("", "Any")
                                or (_cql_t.startswith("Choice<") and "Boolean" in _cql_t)
                            )
                        )
                    )
                    if _is_bool_capable:
                        col = "resource" if meta.has_resource else (meta.value_column or "value")
                        return _RefStrategy(kind=_RefKind.CORRELATED_SCALAR, column=col)
            return _RefStrategy(kind=_RefKind.EXISTS)

        # Non-BOOLEAN usage on a boolean-like define: must still use EXISTS,
        # because the CTE has no value/resource column to project.
        if is_boolean_scalar:
            return _RefStrategy(kind=_RefKind.EXISTS)

        # SCALAR or LIST usage on a non-boolean define: correlated subquery.
        # Pick the projection column.
        if meta and meta.has_resource:
            col = "resource"
        elif meta and not meta.has_resource and not meta.is_row_presence_boolean:
            col = meta.value_column or "value"
        else:
            col = self._get_definition_value_column(name)

        kind = _RefKind.CORRELATED_SCALAR if usage == ExprUsage.SCALAR else _RefKind.CORRELATED_LIST
        return _RefStrategy(kind=kind, column=col)

    def _trace_source_column(self, name: str, _visited: set | None = None) -> str:
        """Trace through Query sources to determine if a definition produces resources.

        For definitions that are Queries without return clauses, the output
        column is inherited from the source. This traces the chain.
        """
        if _visited is None:
            _visited = set()
        if name in _visited:
            return "value"
        _visited.add(name)

        from ...parser.ast_nodes import (
            Query as CQLQuery, Retrieve, Identifier as CQLIdentifier, FunctionRef,
            QuerySource, Property, QualifiedIdentifier, BinaryExpression, TupleExpression,
        )

        # Check CQL AST
        cql_asts = getattr(self.context, '_definition_cql_asts', {})
        cql_ast = cql_asts.get(name)
        if cql_ast is None:
            expr_defs = getattr(self.context, 'expression_definitions', {})
            ast_def = expr_defs.get(name)
            if ast_def is not None:
                cql_ast = ast_def.expression if hasattr(ast_def, 'expression') else ast_def

        if cql_ast is None:
            return "value"

        # Retrieve always produces resource
        if isinstance(cql_ast, Retrieve):
            return "resource"

        # Identifier → follow the chain
        if isinstance(cql_ast, CQLIdentifier):
            ref_meta = self.context.definition_meta.get(cql_ast.name)
            if ref_meta and ref_meta.has_resource:
                return "resource"
            return self._trace_source_column(cql_ast.name, _visited)

        def _trace_expr_column(expr) -> str:
            if isinstance(expr, Retrieve):
                return "resource"
            if isinstance(expr, CQLIdentifier):
                ref_meta = self.context.definition_meta.get(expr.name)
                if ref_meta and ref_meta.has_resource:
                    return "resource"
                return self._trace_source_column(expr.name, _visited)
            if isinstance(expr, Property) and isinstance(expr.source, CQLIdentifier):
                prefixed = f"{expr.source.name}.{expr.path}"
                ref_meta = self.context.definition_meta.get(prefixed)
                if ref_meta and ref_meta.has_resource:
                    return "resource"
                return self._trace_source_column(prefixed, _visited)
            if isinstance(expr, QualifiedIdentifier) and expr.parts:
                prefixed = ".".join(expr.parts)
                ref_meta = self.context.definition_meta.get(prefixed)
                if ref_meta and ref_meta.has_resource:
                    return "resource"
                return self._trace_source_column(prefixed, _visited)
            if isinstance(expr, CQLQuery):
                if expr.return_clause is not None:
                    ret_expr = getattr(expr.return_clause, "expression", expr.return_clause)
                    if isinstance(ret_expr, CQLIdentifier):
                        sources = expr.source if isinstance(expr.source, list) else [expr.source]
                        for source in sources:
                            if isinstance(source, QuerySource) and source.alias == ret_expr.name:
                                return _trace_expr_column(source.expression)
                    if isinstance(ret_expr, TupleExpression):
                        return "resource"
                    return "value"
                src = expr.source
                if isinstance(src, list):
                    src = src[0] if src else None
                if isinstance(src, QuerySource):
                    src = src.expression
                return _trace_expr_column(src) if src is not None else "value"
            if isinstance(expr, BinaryExpression):
                nested_op = getattr(expr, 'operator', '').lower()
                if nested_op in ('union', 'intersect', 'except'):
                    left_col = _trace_expr_column(expr.left)
                    right_col = _trace_expr_column(expr.right)
                    return "resource" if "resource" in (left_col, right_col) else "value"
            return "value"

        # First/Last select a single element, preserving the query's element column.
        if (
            isinstance(cql_ast, FunctionRef)
            and cql_ast.name.lower() in ("first", "last")
            and cql_ast.arguments
            and isinstance(cql_ast.arguments[0], CQLQuery)
        ):
            return _trace_expr_column(cql_ast.arguments[0])

        # Union/intersect/except → recurse so scalar-return query unions stay values.
        if isinstance(cql_ast, BinaryExpression):
            op = getattr(cql_ast, 'operator', '').lower()
            if op in ('union', 'intersect', 'except'):
                left_col = _trace_expr_column(cql_ast.left)
                right_col = _trace_expr_column(cql_ast.right)
                return "resource" if "resource" in (left_col, right_col) else "value"

        # Query without return clause → trace source
        if isinstance(cql_ast, CQLQuery) and cql_ast.return_clause is None:
            src = cql_ast.source
            if isinstance(src, list):
                src = src[0] if src else None
            if isinstance(src, QuerySource):
                src = src.expression
            if src is None:
                return "value"
            # Source is an Identifier referencing another definition
            if isinstance(src, CQLIdentifier):
                ref_meta = self.context.definition_meta.get(src.name)
                if ref_meta and ref_meta.has_resource:
                    return "resource"
                return self._trace_source_column(src.name, _visited)
            # Source is a Retrieve
            if isinstance(src, Retrieve):
                return "resource"
            # Source is a qualified reference (e.g., CQMCommon."Inpatient Encounter")
            if isinstance(src, Property) and isinstance(src.source, CQLIdentifier):
                prefixed = f"{src.source.name}.{src.path}"
                ref_meta = self.context.definition_meta.get(prefixed)
                if ref_meta and ref_meta.has_resource:
                    return "resource"
                return self._trace_source_column(prefixed, _visited)
            if isinstance(src, QualifiedIdentifier) and src.parts:
                prefixed = ".".join(src.parts)
                ref_meta = self.context.definition_meta.get(prefixed)
                if ref_meta and ref_meta.has_resource:
                    return "resource"
                return self._trace_source_column(prefixed, _visited)

        # Query WITH return clause that returns a source alias → trace that source
        if isinstance(cql_ast, CQLQuery) and cql_ast.return_clause is not None:
            ret_expr = cql_ast.return_clause.expression
            if isinstance(ret_expr, CQLIdentifier):
                # Return clause is an alias reference (e.g., "return Encounter48Hours")
                # Find which source this alias refers to and trace it
                sources = cql_ast.source
                if not isinstance(sources, list):
                    sources = [sources]
                for src_item in sources:
                    if isinstance(src_item, QuerySource) and src_item.alias == ret_expr.name:
                        src_expr = src_item.expression
                        if isinstance(src_expr, Retrieve):
                            return "resource"
                        if isinstance(src_expr, CQLIdentifier):
                            ref_meta = self.context.definition_meta.get(src_expr.name)
                            if ref_meta and ref_meta.has_resource:
                                return "resource"
                            return self._trace_source_column(src_expr.name, _visited)
                        if isinstance(src_expr, Property) and isinstance(src_expr.source, CQLIdentifier):
                            prefixed = f"{src_expr.source.name}.{src_expr.path}"
                            ref_meta = self.context.definition_meta.get(prefixed)
                            if ref_meta and ref_meta.has_resource:
                                return "resource"
                            return self._trace_source_column(prefixed, _visited)

        return "value"

    def translate(
        self,
        expr: Any,
        usage: ExprUsage = ExprUsage.LIST,
        *,
        boolean_context: bool = False,
        list_context: bool = False,
    ) -> SQLExpression:
        """
        Translate a CQL expression to SQL.

        Args:
            expr: The CQL AST expression to translate.
            usage: How the expression result will be used.
                - LIST: Return a collection (default CQL semantics)
                - SCALAR: Return a single value (for property access, comparisons)
                - BOOLEAN: Truth test (for WHERE, AND, OR, NOT)
                - EXISTS: Existence check (for exists() function)
            boolean_context: (Deprecated) If True, treat as BOOLEAN usage.
            list_context: (Deprecated) If True, treat as LIST usage.

        Returns:
            SQL expression appropriate for the given usage context.
        """
        # For backward compatibility, convert old boolean_context/list_context to usage
        # This allows gradual migration of callers
        # Note: This will be removed after all callers are updated
        if boolean_context:
            usage = ExprUsage.BOOLEAN
        elif list_context:
            usage = ExprUsage.LIST

        if expr is None:
            return SQLNull()

        # Dispatch based on expression type
        expr_type = type(expr).__name__

        cached_handler = self._handler_cache.get(expr_type)
        if cached_handler is None and expr_type not in self._handler_cache:
            handler = getattr(self, f"_translate_{self._camel_to_snake(expr_type)}", None)
            if handler:
                # Check if handler accepts 'usage' or 'boolean_context' parameter.
                # Use __code__.co_varnames instead of inspect.signature to avoid
                # expensive introspection that can trigger RecursionError at deep stacks.
                func_obj = getattr(handler, "__func__", handler)
                code = getattr(func_obj, "__code__", None)
                if code is not None:
                    co_vars = code.co_varnames[:code.co_argcount]
                else:
                    co_vars = ()

                if 'usage' in co_vars:
                    mode = "usage"
                elif 'boolean_context' in co_vars:
                    mode = "boolean_context"
                else:
                    mode = "none"
                cached_handler = (handler, mode)
            else:
                cached_handler = None
            self._handler_cache[expr_type] = cached_handler

        if cached_handler:
            handler, mode = cached_handler
            if mode == "usage":
                # Handler accepts usage directly
                result = handler(expr, usage)
            elif mode == "boolean_context":
                # Legacy handler - convert usage to boolean_context
                _boolean_context = usage in (ExprUsage.BOOLEAN, ExprUsage.EXISTS)
                result = handler(expr, _boolean_context)
            else:
                # Handler doesn't take context parameter
                result = handler(expr)

            # Wrap bare SQLSelect in SQLSubquery for safe use as an expression.
            # SQLSelect renders without parens; SQLSubquery adds them.
            # The CTE builder in translator.py unwraps SQLSubquery→SQLSelect
            # when it needs the bare SELECT as a CTE body.
            if isinstance(result, SQLSelect):
                result = SQLSubquery(query=result)

            return result

        # Fallback for unknown types
        raise ValueError(f"Unknown expression type: {expr_type}")



__all__ = [
    "ExpressionTranslator",
    "BINARY_OPERATOR_MAP",
    "UNARY_OPERATOR_MAP",
]
