"""Property access translation: FHIR property navigation and choice types."""
from __future__ import annotations

import json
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
    Retrieve,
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
from ...translator.expressions._utils import identifier_binds_a_query_alias
from ...translator.placeholder import RetrievePlaceholder
from ...translator.expressions._refstrategy import _RefKind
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
from ...translator.expressions._utils import (
    BINARY_OPERATOR_MAP,
    UNARY_OPERATOR_MAP,
    _is_list_returning_sql,
    _contains_sql_subquery,
    _ensure_scalar_body,
    _get_qicore_extension_fhirpath,
    _resolve_library_code_constant,
    is_included_library_property,
    names_library_definition,
    source_iterates_resource_rows,
)

if TYPE_CHECKING:
    from ...translator.context import SQLTranslationContext

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# FHIR-to-System primitive `.value` accessor (CQL 1.5 data-model access)
#
# In CQL, navigating a FHIR primitive element yields the FHIR-typed wrapper;
# the System value is extracted with the `.value` accessor (the canonical
# FHIRHelpers pattern, e.g. ``period."start".value`` in the bundled
# FHIRHelpers.cql). FHIRPath itself has no `.value` key on primitive scalars,
# so a path literal like ``birthDate.value`` evaluates to empty. When a
# `.value` segment follows a FHIR-primitive-typed accumulated path, the
# segment is an identity mapping and must be dropped from the emitted
# FHIRPath path. The decision is data-driven from the generated FHIR model
# metadata (models/r4/path2Type.json), keyed by resource-qualified path.
# ---------------------------------------------------------------------------
_FHIR_PRIMITIVE_TYPES = frozenset({
    "base64Binary", "boolean", "canonical", "code", "date", "dateTime",
    "decimal", "id", "instant", "integer", "markdown", "oid", "positiveInt",
    "string", "time", "unsignedInt", "uri", "url", "uuid", "integer64",
})

_FHIR_PRIMITIVE_LOWERCASE = frozenset(
    name.lower() for name in _FHIR_PRIMITIVE_TYPES
)

_PATH2TYPE_CACHE: Optional[Dict[str, str]] = None


def _load_path2type() -> Dict[str, str]:
    global _PATH2TYPE_CACHE
    if _PATH2TYPE_CACHE is None:
        from pathlib import Path as _Path
        try:
            metadata_path = (
                _Path(__file__).resolve().parents[3]
                / "fhirpath" / "models" / "r4" / "path2Type.json"
            )
            with open(metadata_path, encoding="utf-8") as fh:
                _PATH2TYPE_CACHE = json.load(fh)
        except (OSError, ValueError):
            _PATH2TYPE_CACHE = {}
    return _PATH2TYPE_CACHE


def _strip_primitive_value_segments(
    resource_type: Optional[str], path: str
) -> str:
    """Drop ``.value`` segments that follow a FHIR-primitive-typed prefix.

    Conservative: paths containing function calls, quoted literals, or
    bracket indexing are returned unchanged; unknown prefixes are returned
    unchanged (metadata miss keeps current behavior).
    """
    if not resource_type or not path or path == "value":
        return path
    if "(" in path or "'" in path or '"' in path or "[" in path:
        return path
    path2type = _load_path2type()
    if not path2type:
        return path
    output: List[str] = []
    for segment in path.split("."):
        if segment == "value" and output:
            prefix = ".".join(output)
            element_type = path2type.get(f"{resource_type}.{prefix}")
            if element_type in _FHIR_PRIMITIVE_TYPES:
                continue
        output.append(segment)
    return ".".join(output)


#: One path segment of a fused navigation (an identifier, never SQL or FHIRPath syntax).
_NAVIGATION_SEGMENT = _re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: A decimal literal rendered as FHIRPath text.
_NAVIGATION_NUMBER = _re.compile(r"-?[0-9]+(\.[0-9]+)?")


class PropertyMixin:
    """Mixin providing FHIR property access and choice-type translations."""

    def _fold_static_clinical_property(self, prop: Property) -> Optional[SQLExpression]:
        """Fold ``<clinical>.member`` when the source is a static Code/Concept.

        Returns None when the source is not a statically-known clinical value
        so dynamic FHIR property navigation is unaffected.
        """
        value = self._static_clinical_value_object(prop.source)
        if not isinstance(value, dict):
            return None
        path = prop.path
        if isinstance(value.get("codes"), list):
            # Concept members: codes (List<Code>) and display. Emit a SQL
            # list of structured Code JSON values so list-aware consumers
            # (Count, in, distinct) see List<Code>, not a JSON text scalar.
            if path == "codes":
                return SQLArray(elements=[
                    SQLLiteral(value=json.dumps(code, separators=(",", ":")))
                    for code in value["codes"]
                    if isinstance(code, dict)
                ])
            if path in value and value[path] is not None:
                return SQLLiteral(value=value[path])
            if path == "display":
                return SQLNull()
            return None
        # Code members: code, system, version, display.
        if path in ("code", "system", "version", "display"):
            if value.get(path) is not None:
                return SQLLiteral(value=value[path])
            return SQLNull()
        return None

    @staticmethod
    def _arg_involves_query(node: Any) -> bool:
        """Return True if *node* is or transitively wraps a CQL Query.

        This is used to decide whether a CQL aggregate function call
        (Min, Max, …) will produce an SQL aggregate that must be wrapped
        in a scalar subquery.
        """
        from ...parser.ast_nodes import Query as CQLQuery, Property as CQLProperty
        if isinstance(node, CQLQuery):
            return True
        if isinstance(node, CQLProperty):
            return PropertyMixin._arg_involves_query(node.source)
        return False

    def _resource_rows_navigation(
        self, source_name: str, full_path: str, boolean_context: bool
    ) -> SQLExpression:
        """Navigate a (possibly dotted) property path over a row-set define CTE.

        The source definition has multiple resource rows per patient. For a
        multi-valued element path (CQL 1.5 Appendix B Property/Query
        semantics), navigation yields the flattened List of ALL matching
        nodes across rows — aggregate the per-row list projections per
        patient instead of truncating to the first row's first node
        (CQL-18 HISTORIAN QA-004).
        """
        _res_type = self._infer_resource_type_from_definition_name(source_name)
        _schema = getattr(self.context, "fhir_schema", None)
        _multi = (
            _res_type is not None
            and _schema is not None
            and _schema.is_multi_valued_element(_res_type, full_path)
        )
        _outer_pid = self._correlation_patient_alias()
        if _multi:
            _elem_type = ""
            if _schema is not None:
                _elem_type = (_schema.get_element_type(_res_type, full_path) or "")
            # Unknown leaf types occur only for paths deeper than the
            # schema element table (e.g. component.code.coding.code); those
            # leaves are FHIR primitives, so default to VARCHAR.
            _json_type = (
                '["VARCHAR"]'
                if _elem_type == ""
                or _elem_type.lower() in _FHIR_PRIMITIVE_LOWERCASE
                or _elem_type.lower() == "xhtml"
                else '["JSON"]'
            )
            navigation_subquery = SQLSubquery(query=SQLSelect(
                columns=[SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(
                            name="flatten",
                            args=[SQLFunctionCall(
                                name="LIST",
                                args=[SQLFunctionCall(
                                    name="from_json",
                                    args=[
                                        SQLFunctionCall(
                                            name="fhirpath",
                                            args=[
                                                SQLQualifiedIdentifier(parts=["_rr", "resource"]),
                                                SQLLiteral(value=full_path),
                                            ],
                                        ),
                                        SQLLiteral(value=_json_type),
                                    ],
                                )],
                            )],
                        ),
                        SQLArray(elements=[]),
                    ],
                )],
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name=source_name, quoted=True),
                    alias="_rr",
                ),
                where=SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=["_rr", "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                ),
            ))
            # CQL-18 EXPLORER QA-001: mark the subquery as storing a whole
            # per-patient element LIST so a bare define over this navigation
            # (`define CC: Obs.component.code.coding.code`) is wrapped as a
            # PATIENT_SCALAR stored-list CTE instead of falling into the
            # PATIENT_MULTI_VALUE CTE path, which drops the outer-patient
            # correlation (`_pt` -> `_rr` alias rewrite) and keeps the
            # LIST() aggregate without GROUP BY patient_id (BinderException).
            navigation_subquery.stores_patient_list = True
            return navigation_subquery
        # Source has multiple rows per patient — use a correlated
        # subquery to extract the property from each row in the CTE.
        # list_apply() cannot be used here because the CTE reference
        # resolves to a single JOIN row (j1.resource), not a DuckDB LIST.
        func_name = self._infer_fhirpath_func_for_property(full_path, boolean_context)
        return SQLSubquery(query=SQLSelect(
            columns=[SQLFunctionCall(
                name=func_name,
                args=[
                    SQLQualifiedIdentifier(parts=["_rr", "resource"]),
                    SQLLiteral(value=full_path),
                ],
            )],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=source_name, quoted=True),
                alias="_rr",
            ),
            where=SQLBinaryOp(
                operator="=",
                left=SQLQualifiedIdentifier(parts=["_rr", "patient_id"]),
                right=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
            ),
        ))

    def _infer_source_shape(self, source: Any) -> RowShape:
        """
        Infer the shape of a property's source expression.

        Args:
            source: The source AST node (Retrieve, Identifier, etc.)

        Returns:
            RowShape indicating what the source produces.
        """
        from ...parser.ast_nodes import Retrieve

        if source is None:
            return RowShape.UNKNOWN

        # Retrieve always produces RESOURCE_ROWS
        if isinstance(source, Retrieve):
            return RowShape.RESOURCE_ROWS

        # Check if it's an identifier referencing a known definition
        if isinstance(source, Identifier):
            name = source.name
            # Look up definition metadata
            meta = self.context.definition_meta.get(name)
            if meta:
                return meta.shape
            # Check if it's an alias with known shape info
            if self.context.is_alias(name):
                symbol = self.context.lookup_symbol(name)
                if symbol and hasattr(symbol, 'shape'):
                    return symbol.shape

        return RowShape.UNKNOWN

    def _infer_fhirpath_func_for_property(self, path: str, boolean_context: bool) -> str:
        """Infer the appropriate fhirpath UDF using FHIR schema when available."""
        if boolean_context:
            return "fhirpath_bool"
        schema = getattr(self.context, 'fhir_schema', None) if self.context else None
        if schema:
            # Try to find the resource type from context for schema lookup
            resource_type = getattr(self.context, '_current_resource_type', None)
            if resource_type:
                udf = schema.get_udf_for_element(resource_type, path)
                if udf:
                    return udf
            # If no resource type, try all loaded resource types
            for rt in sorted(schema.resources.keys()):
                udf = schema.get_udf_for_element(rt, path)
                if udf:
                    return udf
        return "fhirpath_text"

    def _handle_scalar_property(
        self,
        source_sql: SQLExpression,
        path: str,
        boolean_context: bool
    ) -> SQLExpression:
        """
        Handle property access on a scalar source.

        Uses simple fhirpath call since source is single-valued.

        Args:
            source_sql: The translated source SQL expression
            path: The FHIRPath property path
            boolean_context: Whether this is in a boolean context

        Returns:
            SQL expression for the property access
        """
        func_name = self._infer_fhirpath_func_for_property(path, boolean_context)

        result = self._flatten_fhirpath_source(source_sql, path, func_name)
        return result

    def _handle_resource_rows_property(
        self,
        source: Any,
        source_sql: SQLExpression,
        path: str,
        boolean_context: bool
    ) -> SQLExpression:
        """
        Handle property access on a multi-row source using list_apply.

        When the source has multiple rows per patient, we need to apply
        the fhirpath function to each row and collect results.

        Args:
            source: The source AST node
            source_sql: The translated source SQL expression
            path: The FHIRPath property path
            boolean_context: Whether this is in a boolean context

        Returns:
            SQL expression using list_apply for row-by-row property extraction
        """
        func_name = self._infer_fhirpath_func_for_property(path, boolean_context)

        # Build: list_apply(source, x -> fhirpath_text(x, 'path'))
        # This applies fhirpath to each element in the source list
        return SQLFunctionCall(
            name="list_apply",
            args=[
                source_sql,
                SQLLambda(
                    param="x",
                    body=SQLFunctionCall(
                        name=func_name,
                        args=[SQLIdentifier(name="x"), SQLLiteral(value=path)],
                    ),
                ),
            ],
        )

    def _translate_property(self, prop: Property, usage: ExprUsage = ExprUsage.LIST) -> SQLExpression:
        """Translate a CQL property access to SQL (using fhirpath UDFs).

        ``usage`` propagates from the dispatcher (the legacy boolean_context
        only carried one bit; usage carries four states — LIST, SCALAR,
        BOOLEAN, EXISTS — which the cross-library branch needs to distinguish
        scalar references from query-source positions). Internal helpers
        below this point still take ``boolean_context`` as a bool; we derive
        it once here so they don't all need to change.

        FHIR4-91: the RESULT is then MARKED when the source is a single element (see
        ``_scalar_navigation_projection``).
        """
        result = self._scalar_navigation_projection(
            prop, self._translate_property_core(prop, usage)
        )
        # FHIR4-104: a single-valued FHIR boolean property (`Patient.active`,
        # `First([Patient]).active`) carries a CQL Boolean value, not a VARCHAR
        # string. Upgrading `fhirpath_text` -> `fhirpath_bool` keeps define and
        # inline spellings SQL-type-identical (`BOOLEAN`) and avoids VARCHAR vs
        # BOOLEAN binder errors in `Coalesce`, `CASE`, `union`, and `in { true }`.
        if (
            isinstance(result, SQLFunctionCall)
            and result.name == "fhirpath_text"
            and len(result.args) == 2
        ):
            from ..argument_types import argument_type
            from ..overload import NamedType

            arg_t = argument_type(self.context, prop)
            if (
                isinstance(arg_t, NamedType)
                and arg_t.namespace == "FHIR"
                and arg_t.name == "boolean"
            ):
                bool_call = SQLFunctionCall(name="fhirpath_bool", args=list(result.args))
                if getattr(result, "scalar_navigation", False):
                    bool_call.scalar_navigation = True
                return bool_call
        return result

    def _scalar_navigation_projection(self, prop: Property, result: SQLExpression) -> SQLExpression:
        """FHIR4-91: a navigation over ONE element is a SCALAR, and says so.

        ``"Rows"[1].id``, ``First("Rows").id`` and ``(singleton from "Rows").id`` navigate a
        single selected element, so the accessor is a scalar and the definition holds a
        scalar (CQL 1.5 §17.6 Indexer returns ``T``, not ``List<T>``).

        Three layers keyed on the node NAME/type alone and mistook it for a multi-valued FHIR
        property — and the value looked right (``'c2'``) inside a one-element list, which is
        exactly how it hid:

        * the define-materialisation heuristic in ``translator.py`` rewrapped the bare
          ``fhirpath_text`` body as ``from_json(fhirpath(...), '["VARCHAR"]')``, filing the
          define ``List<Any>`` + ``stores_list_value``;
        * the CQL-18 list-operator promotions (``_promote_fhirpath_text_list``) did the same
          to operands, so ``Length("Rows"[1].id)`` was the LIST length (1) instead of 2;
        * the FHIR4-72 hoist moved the operand into a value CTE typed ``List<Any>``, routing
          ``"Rows"[1].id = 'c2'`` to the LIST equality macro over a VARCHAR
          (``BinderException: array_length(VARCHAR)``).

        The fix is ONE marker on the scalar accessor (``scalar_navigation``) that every one of
        those sites honours, plus the META typed from the same cardinality rule in
        ``inference.py::_single_element_cql_type`` (a define that selects one element is typed
        as that element, ``String`` here, not ``List<Any>``/``Any``). The value expression is
        NOT reshaped: an earlier revision wrapped it in ``CAST(... AS VARCHAR)`` to hide the
        bare ``fhirpath_text`` from the heuristic, which became dead weight once the metadata
        was typed and has been deleted.
        """
        from ._utils import _navigation_source_is_single_element

        if not (
            isinstance(result, SQLFunctionCall)
            and result.name == "fhirpath_text"
            and len(result.args) == 2
        ):
            return result
        if not _navigation_source_is_single_element(prop.source):
            return result
        # FHIR4-111: the SELECTOR decides how many elements; the TAIL decides whether
        # each of them is a list. `First(X).family` is a String, `First(X).given` is a
        # List<String>, and an UNKNOWN tail keeps the list (dropping elements is a wrong
        # answer; an unexpected list is a loud misuse).
        from ._utils import _navigation_tail_is_multi_valued

        if _navigation_tail_is_multi_valued(
            self.context, prop, getattr(self, "_infer_cql_type", None)
        ) is not False:
            return result
        result.scalar_navigation = True
        return result

    def _navigate_retrieve_query_source(self, prop: Property, usage: ExprUsage) -> Optional[SQLExpression]:
        """`<retrieve query>.path` lowered as that query returning `alias.path`.

        Applies only to the simple shape: ONE source that is a retrieve, a `where`
        (optional), no let / relationship / `with` / aggregate, and either no return or
        a return of the alias itself. The source may be written inline or be the body of
        a library-defined function (function form or fluent form). Anything else returns
        ``None`` and keeps its previous handling.
        """
        from ...parser.ast_nodes import (
            FunctionRef, Identifier, MethodInvocation, Property as _Property, Query,
            QuerySource, Retrieve, ReturnClause,
        )

        simple = self._navigable_retrieve_query(prop.source)
        if simple is None:
            return None
        sources, query, library, alias, returned = simple
        navigated = Query(
            source=[sources[0]],
            where=query.where,
            return_clause=ReturnClause(
                expression=_Property(source=Identifier(name=alias), path=prop.path),
                distinct=returned.distinct if returned is not None else False,
            ),
            sort=query.sort,
        )
        # Always lowered as the per-patient LIST, whatever usage the caller asked for: a
        # navigation of a list is a list (Developer's Guide 13.1). Under SCALAR usage the
        # query lost its patient predicate and every patient read the whole corpus
        # (`Count([Observation].pick().id)` answered 3/3/3 where the answer is 2/1/0).
        with self.context.inlined_library(library):
            translated = self.translate(navigated, usage=ExprUsage.LIST)
        if usage == ExprUsage.SCALAR and translated is not None:
            # AMUX-281 (R3): a SCALAR consumer of the navigation (a comparison operand,
            # Coalesce, ...) lowered the query to an UNCORRELATED scalar subquery, so
            # `[Observation].one().status = 'final'` read whichever row the whole corpus
            # held — TRUE for every patient, including patients with no such observation.
            # Developer's Guide 4.8 (Promotion and Demotion): an operation that expects a
            # singleton and is passed a list demotes it "using singleton from" — the rows
            # branch here adds the patient correlation (`_add_patient_id_correlation_to_
            # exists`) and yields null for 0 elements, the element for exactly 1, and the
            # pinned NULL adjudication for >1 (see `_apply_singleton_from`).
            return self._apply_singleton_from(translated)
        return translated

    def _navigable_retrieve_query(self, source: Any) -> Optional[tuple]:
        """The simple retrieve query a navigation over ``source`` lowers through.

        Returns ``(sources, query, library, alias, return_clause)`` when ``source`` is (or
        expands to) a simple query over ONE retrieve (``_utils.simple_retrieve_query``).
        ``_infer_row_shape`` asks the same question of the un-expanded body, so the define
        is materialised as the per-patient list this lowering produces.
        """
        from ...parser.ast_nodes import Query
        from ._utils import simple_retrieve_query

        query, library = self._query_valued_source(source)
        if query is not None:
            query = self._transparent_wrapper_inner_query(query) or query
        simple = simple_retrieve_query(query)
        if simple is None:
            return None
        sources, alias, returned = simple
        return sources, query, library, alias, returned

    def _call_is_overloaded(self, name: str, library: Optional[str] = None) -> bool:
        """True when more than one overload of ``name`` is declared (locally, or in ``library``)."""
        if library is not None:
            overloads = (getattr(self.context.includes.get(library), "function_overloads", None) or {}).get(name, [])
        else:
            overloads = (getattr(self.context, "_function_overloads", None) or {}).get(name, [])
        return len(overloads) > 1

    def _query_valued_source(self, source: Any) -> tuple:
        """``(query_ast, library_alias)`` for a source that is, or expands to, a Query."""
        from ...parser.ast_nodes import FunctionRef, MethodInvocation, Query, Retrieve

        if isinstance(source, Query):
            # `(from … return X)` arrives as the parser's transparent wrapper (FHIR4-115);
            # the clauses are the inner query's.
            return (self._transparent_wrapper_inner_query(source) or source), None
        if isinstance(source, FunctionRef):
            if self._call_is_overloaded(source.name):
                # An overloaded name is resolved by argument type when the call is lowered
                # elsewhere; this lowering does not pick an overload, so it stays out.
                return None, None
            expanded, library = self._expand_user_function_ast(source)
            if library is not None and self._call_is_overloaded(source.name, library):
                return None, None
            return (expanded, library) if isinstance(expanded, Query) else (None, None)
        if isinstance(source, MethodInvocation) and isinstance(source.source, Identifier) and (
            source.source.name in (getattr(self.context, "includes", None) or {})
        ) and not identifier_binds_a_query_alias(self.context, source.source):
            # Function form of an included library's function: `Helper.pick([Observation]).id`.
            expanded, library = self._expand_user_function_ast(source)
            return (expanded, library) if isinstance(expanded, Query) else (None, None)
        if isinstance(source, MethodInvocation) and isinstance(source.source, (Retrieve, Query)):
            # AMUX-282c: resolve the overload with the RECEIVER's resource type. The
            # main method path (_translate_method_invocation) passes it; passing None
            # here made `get_function` skip overload matching entirely, so the
            # LAST-DECLARED overload's body won (`[Observation].len().id` ran the
            # List<FHIR.Patient> body over the observations and DROPPED the
            # Observation overload's where clause — a silent wrong answer).
            overload = self._cql_fluent_overload_on_retrieve(
                source.method,
                self._fluent_receiver_resource_type(source.source),
                source.arguments,
                allow_status_filter=True,
            )
            if overload is not None:
                expanded = self._expand_fluent_on_retrieve(source, overload)
                if isinstance(expanded, Query):
                    return expanded, overload.library_name
        return None, None

    def _fluent_receiver_resource_type(self, receiver: Any) -> Optional[str]:
        """The resource type name of a fluent receiver that is a Retrieve (or a simple
        query over one), for overload resolution (`_match_overload`'s declared
        receiver-type pass). None when it cannot be determined statically."""
        from ._utils import simple_retrieve_query

        node = receiver
        if isinstance(node, Query):
            node = self._transparent_wrapper_inner_query(node) or node
            simple = simple_retrieve_query(node)
            if simple is None:
                return None
            sources, _alias, _returned = simple
            node = sources[0].expression if sources else None
        if isinstance(node, Retrieve):
            return getattr(node, "type", None)
        return None

    def _translate_property_core(
        self, prop: Property, usage: ExprUsage = ExprUsage.LIST
    ) -> SQLExpression:
        """Translate a CQL property access to SQL (the accessor itself).

        See ``_translate_property`` for the ``usage`` contract and the FHIR4-91 post-step.
        """
        boolean_context = usage in (ExprUsage.BOOLEAN, ExprUsage.EXISTS)
        path = prop.path
        source = prop.source

        # QA-004 (CQL §11): ``[Resource].field`` as a query source is a
        # spec-valid form, but the current translator does not implement
        # the implied "retrieve-then-navigate" expansion. Without this
        # guard the emitted SQL references the resource type name as a
        # scalar column (``fhirpath_text("Observation", '...')``) and
        # DuckDB raises an opaque Binder Error. Fail fast with a typed,
        # actionable TranslationError instead. Authors should rewrite to
        # ``exists ([Resource] R where R.field ...)`` which is supported.
        from ...parser.ast_nodes import Retrieve as _RetrieveForGuard
        if isinstance(source, _RetrieveForGuard):
            from ...errors import TranslationError as _TE
            resource_type = getattr(source, 'type', '<unknown>')
            raise _TE(
                f"The CQL form `[Resource].field` (retrieve-then-navigate as a "
                f"query source) is not supported. Cannot translate "
                f"`[{resource_type}].{path}`. Rewrite using an explicit alias: "
                f"`exists ([{resource_type}] R where R.{path} ...)`."
            )

        # CQL-19 HISTORIAN QA-004: same guard for navigation over a UNION of
        # retrieves (`([A] union [B]).field`). Without it the union lowers to
        # resource-type identifiers inside fhirpath_text and DuckDB raises an
        # opaque Binder Error ("Referenced column <Type> not found"). Fail
        # fast with the same typed, actionable TranslationError.
        from ...parser.ast_nodes import BinaryExpression as _BinExprForGuard

        def _union_retrieve_type(node):
            if isinstance(node, _RetrieveForGuard):
                return getattr(node, 'type', None)
            if isinstance(node, _BinExprForGuard) and (getattr(node, "operator", "") or "").strip().lower() in {"union", "|"}:
                left_type = _union_retrieve_type(node.left)
                if left_type:
                    return left_type
                return _union_retrieve_type(node.right)
            return None

        _union_type = _union_retrieve_type(source) if isinstance(source, _BinExprForGuard) else None
        if _union_type:
            from ...errors import TranslationError as _TE
            raise _TE(
                f"The CQL form `(<retrieve> union <retrieve>).field` "
                f"(navigate over a resource union) is not supported. Cannot "
                f"translate `([{_union_type}] union ...).{path}`. Rewrite using "
                f"an explicit query alias over each retrieve."
            )

        # AMUX-275 #2: a navigation over a QUERY-valued source (`(<query>).id`, a
        # query-bodied function called on a bare retrieve) is the same query returning
        # the property: CQL 1.5 Developer's Guide 13.1 (Path Traversal) — a property of
        # a list is the list of that property. The source was translated on its own, as
        # a SCALAR subquery: "More than one row returned by a subquery".
        navigated = self._navigate_retrieve_query_source(prop, usage)
        if navigated is not None:
            return navigated

        # FHIR4-107: `<navigation>.where(<field> = <literal>)` and whatever
        # follows it is ONE FHIRPath navigation on the resource. Lowered step
        # by step, the criterion became a bare SQL column (alias-less
        # spelling: `Referenced column "url" not found`) or filtered nothing
        # (alias spelling: it kept the FIRST element whenever ANY matched).
        fused = self._translate_filtered_navigation_property(prop, boolean_context)
        if fused is not None:
            return fused

        # CQL-02 QA-003: fold member access on statically-known clinical
        # values (Code/Concept literals, named codes/concepts, ToConcept).
        # Structured clinical list members such as Concept.codes are
        # List<Code>; routing them through fhirpath_text returns only the
        # FIRST element instead of the list.
        static_clinical = self._fold_static_clinical_property(prop)
        if static_clinical is not None:
            return static_clinical

        # CQL-03 QA-001/QA-005: temporal component property accessors
        # (`X.month`, `X.hour`, `X.timezoneOffset`) on temporal-typed sources
        # are the same operator as `month from X` (CQL 1.5 §09-b) and must
        # route through dateComponent, not FHIRPath text navigation.
        temporal_component = self._translate_temporal_component_property(prop)
        if temporal_component is not None:
            return temporal_component

        # Extension property mapping: use context's versioned paths
        source_name = source.name if isinstance(source, Identifier) else None
        ext_paths_map = self.context.extension_paths or {}
        if source_name and source_name in ext_paths_map:
            ext_paths = ext_paths_map[source_name]
            if path in ext_paths:
                path = ext_paths[path]

        # QICore extension property resolution: properties defined as FHIR extensions
        _ext_fhirpath = _get_qicore_extension_fhirpath(
            self.context.profile_registry, self.context.resource_type, path
        )
        if _ext_fhirpath is not None:
            path = _ext_fhirpath

        # Component filter query without return clause:
        # CQL: (singleton from (X.component C where C.code ~ "Systolic")).value
        # The outer .value is the implicit return path for the component query.
        if isinstance(source, UnaryExpression):
            op = source.operator.lower() if isinstance(source.operator, str) else source.operator
            if op == "singleton from" and isinstance(source.operand, Query):
                inner_q = source.operand
                if (not inner_q.return_clause
                        and self._is_component_filter_query_no_return(inner_q)):
                    return self._translate_component_filter_with_outer_path(
                        inner_q, path)

        # WP-61 item 3: navigation directly off a stored-list define of complex elements
        # (`define "Names": Patient.name` + `"Names".family`, local or included). The
        # define's one-row lookup holds the element list (`VARCHAR[]`); it was handed to
        # `fhirpath` as if it were one JSON document (`fhirpath(VARCHAR[], STRING)` — a
        # binder error). CQL navigates every element, so the list is re-serialised as JSON
        # array TEXT (the form `fhirpath` takes) and the navigation runs over it.
        _stored_list_name = (
            self._stored_list_define_name(source)
            if isinstance(source, (Identifier, Property)) and not self.context.is_alias(getattr(source, "name", None))
            else None
        )
        if _stored_list_name is not None:
            from ...translator.context import RowShape as _RowShapeForList
            from ._utils import _json_array_text_from_list_values, _navigation_tail_is_multi_valued

            _sl_meta = self.context.definition_meta.get(_stored_list_name)
            _sl_type = str(getattr(_sl_meta, "cql_type", "") or "")
            _sl_elem = _sl_type[5:-1] if _sl_type.startswith("List<") and _sl_type.endswith(">") else ""
            _sl_complex = _sl_elem not in {"", "String", "Integer", "Long", "Decimal", "Boolean", "Date", "DateTime", "Time"}
            _tail_scalar = _navigation_tail_is_multi_valued(self.context, prop, getattr(self, "_infer_cql_type", None)) is False
            if _sl_complex:
                _list_value = self.translate(source, usage=ExprUsage.SCALAR)
                _navigated = SQLFunctionCall(
                    name="fhirpath_bool" if boolean_context else "fhirpath",
                    args=[
                        _json_array_text_from_list_values(_list_value),
                        SQLLiteral(value=path),
                    ],
                )
                if boolean_context or _tail_scalar:
                    return _navigated
                return SQLFunctionCall(name="from_json", args=[_navigated, SQLLiteral(value='["VARCHAR"]')])

        # Handle choice types (value[x], effective[x], onset[x], etc.)
        is_choice_type = path.endswith("[x]") or self._is_choice_type_path(path)

        # Check column registry first for precomputed columns
        if isinstance(source, Identifier) and not self.context.is_alias(source.name):
            source_name = source.name
            if source_name not in self.context.includes:
                # Try column registry lookup
                col_name = self.context.column_registry.lookup(source_name, path)
                if col_name:
                    # Get the JOIN alias for this CTE
                    if self.context.query_builder:
                        meta = self.context.definition_meta.get(source_name)
                        shape = meta.shape if meta else RowShape.UNKNOWN
                        alias = self.context.query_builder.track_cte_reference(
                            source_name,
                            usage=ExprUsage.SCALAR,
                            shape=shape
                        )
                        return SQLQualifiedIdentifier(parts=[alias, col_name])

        # CQL-18 HISTORIAN QA-004: collapse a Property chain (e.g.
        # O.component.code.code) rooted at a row-set define into a single
        # navigation handled at the OUTERMOST property. Navigating segment
        # by segment chains fhirpath over a scalar subquery and loses all
        # but the first row's first node.
        if isinstance(source, Property) and not is_choice_type:
            _chain_parts = [path]
            _chain_node = source
            while isinstance(_chain_node, Property):
                _chain_parts.insert(0, _chain_node.path)
                _chain_node = _chain_node.source
            if (
                isinstance(_chain_node, Identifier)
                and not self.context.is_alias(_chain_node.name)
                and (
                    _chain_node.name not in self.context.includes
                    or names_library_definition(self.context, _chain_node.name)
                )
                and self._infer_source_shape(_chain_node) == RowShape.RESOURCE_ROWS
            ):
                return self._resource_rows_navigation(
                    _chain_node.name, ".".join(_chain_parts), boolean_context
                )

        # Shape-aware handling for Identifier sources referencing definitions
        if isinstance(source, Identifier) and not self.context.is_alias(source.name):
            source_name = source.name
            # Skip if this is an included library reference (handled below);
            # a same-named local define shadows the include alias (PR63-REV-006 / WP-59).
            if not is_included_library_property(prop, self.context):
                source_shape = self._infer_source_shape(source)
                if source_shape == RowShape.RESOURCE_ROWS:
                    return self._resource_rows_navigation(source_name, path, boolean_context)
                elif source_shape == RowShape.PATIENT_SCALAR:
                    # Source is scalar per patient - use simple fhirpath call
                    source_sql = self.translate(source, usage=ExprUsage.SCALAR)
                    if is_choice_type:
                        return self._translate_choice_type_property_from_source(source_sql, path, boolean_context)
                    return self._handle_scalar_property(source_sql, path, boolean_context)

        # Handle ParameterPlaceholder source (from function inlining)
        # The placeholder carries a SQL expression (e.g., SQLIdentifier("BetaBlockerOrdered"))
        # which references a query alias — we need to access .resource on it for fhirpath calls.
        # But if the SQL is already a function call (e.g., fhirpath_text result), it's a scalar
        # value and should NOT have .resource appended.
        if isinstance(source, ParameterPlaceholder):
            source_sql = source.sql_expr

            from ...translator.ast_utils import ast_get_name

            table_name = ast_get_name(source_sql)

            if isinstance(source_sql, SQLIdentifier):
                if source_sql.name.startswith('_lt_'):
                    # Lambda parameter — scalar JSON value, NOT a table row.
                    # Use directly as fhirpath source without .resource.
                    if is_choice_type:
                        return self._translate_choice_type_property_from_source(source_sql, path, boolean_context)
                    return self._make_fhirpath_call(source_sql, path, boolean_context)
                resource_col = SQLQualifiedIdentifier(parts=[source_sql.name, "resource"])
            elif isinstance(source_sql, SQLFunctionCall):
                # Already a function call result (scalar) — use flatten to combine paths
                func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                return self._flatten_fhirpath_source(source_sql, path, func_name)
            elif isinstance(source_sql, SQLCase):
                # A type assertion on an inlined choice parameter lowers to a
                # CASE expression, e.g. ``choice as Procedure``.  The CASE
                # yields either the chosen resource JSON or NULL, so property
                # navigation can apply directly to that scalar JSON expression.
                if is_choice_type:
                    return self._translate_choice_type_property_from_source(
                        source_sql, path, boolean_context
                    )
                return self._make_fhirpath_call(source_sql, path, boolean_context)
            elif isinstance(source_sql, RetrievePlaceholder):
                # Fluent receiver bound to a bare retrieve
                # (``([MedicationRequest: "VS"]).isMedicationOrder()`` —
                # CMS136). The placeholder is rows-shaped and resolves to a
                # retrieve CTE; inside a query scope the receiver is already
                # aliased (e.g. ``AtomoxetineMed``), so navigate that alias
                # — mirroring the SQLSelect branch above.
                if self.context.resource_alias:
                    resource_col = SQLQualifiedIdentifier(
                        parts=[self.context.resource_alias, "resource"]
                    )
                else:
                    from ...errors import TranslationError as _TE
                    raise _TE(
                        message=(
                            f"Property '{path}' on an un-aliased retrieve-typed "
                            f"function parameter; bind the fluent call result "
                            f"to a query alias (e.g. '(...) X return X.{path}')"
                        )
                    )
            elif isinstance(source_sql, (SQLSelect, SQLSubquery, SQLUnion, SQLIntersect, SQLExcept)):
                # The parameter resolved to a full query expression, but we
                # are inside a query scope where the source is already aliased
                # (e.g., IschemicStrokeEncounter).  Use that alias instead of
                # creating a dangling _param_src reference.
                if self.context.resource_alias:
                    resource_col = SQLQualifiedIdentifier(
                        parts=[self.context.resource_alias, "resource"]
                    )
                else:
                    # Wrap in a scalar subquery so the alias is properly scoped
                    inner = source_sql
                    if isinstance(inner, SQLSelect):
                        inner = SQLSubquery(query=inner)
                    elif not isinstance(inner, SQLSubquery):
                        inner = SQLSubquery(query=inner)
                    alias_name = "_param_src"
                    fhirpath_func = "fhirpath_bool" if boolean_context else "fhirpath_text"
                    return SQLSubquery(query=SQLSelect(
                        columns=[SQLFunctionCall(
                            name=fhirpath_func,
                            args=[
                                SQLQualifiedIdentifier(parts=[alias_name, "resource"]),
                                SQLLiteral(value=path),
                            ],
                        )],
                        from_clause=SQLAlias(expr=inner, alias=alias_name),
                    ))
            elif table_name:
                resource_col = SQLQualifiedIdentifier(parts=[table_name, "resource"])
            else:
                raise ValueError(
                    f"Cannot extract table name from ParameterPlaceholder "
                    f"source_sql of type {type(source_sql).__name__}"
                )

            if is_choice_type:
                return self._translate_choice_type_property(resource_col, path, boolean_context)
            return self._make_fhirpath_call(resource_col, path, boolean_context)

        if source is None:
            # Implicit source - use current context
            if self.context.resource_alias:
                # Property access on current resource - build proper qualified identifier
                resource_col = SQLQualifiedIdentifier(parts=[self.context.resource_alias, "resource"])
                if is_choice_type:
                    return self._translate_choice_type_property(resource_col, path, boolean_context)
                return self._make_fhirpath_call(resource_col, path, boolean_context)
            else:
                # No current resource - treat as simple property
                return SQLIdentifier(name=path)

        # Check if source is an included library reference (e.g., AdultOutpatientEncounters."Qualifying Encounters")
        # A query alias or local define of the same name shadows the include alias (PR63-REV-006 / WP-59).
        if isinstance(source, Identifier) and is_included_library_property(prop, self.context):
            source_name = source.name
            if True:
                # Raise early for references to unresolved includes (QA8-001)
                if self.context.is_include_unresolved(source_name):
                    from ...errors import TranslationError
                    raise TranslationError(
                        message=(
                            f"Reference to included library '{source_name}' "
                            f"cannot be resolved: no library_loader was "
                            f"configured. Provide a library_loader to "
                            f"CQLToSQLTranslator to resolve include "
                            f"references like '{source_name}.{path}'."
                        ),
                    )

                # Check if this is a well-known library code constant (QICoreCommon, etc.)
                resolved = _resolve_library_code_constant(source_name, path, context=self.context)
                if resolved is not None:
                    return SQLLiteral(value=resolved)

                # This is a reference to a definition in an included library
                # Treat as a qualified identifier: LibraryName.DefinitionName
                full_name = f"{source_name}.{path}"
                # Cross-library define reference. Behavior depends on usage:
                # - BOOLEAN/EXISTS: emit EXISTS (truth test).
                # - SCALAR: emit correlated scalar subquery + LIMIT 1.
                # - LIST: preserve legacy SELECT * (query source / identity
                #   passthrough). Mutating this path regressed DQM (revert 06544fbf).
                meta = self.context.get_definition_meta(full_name)
                if meta and meta.is_scalar_boolean:
                    return self._build_promoted_definition_lookup(full_name, usage)
                if usage in (ExprUsage.BOOLEAN, ExprUsage.EXISTS):
                    if usage == ExprUsage.BOOLEAN:
                        meta = self.context.get_definition_meta(full_name)
                        _strat = self._classify_definition_ref(full_name, usage, meta)
                        if _strat.kind == _RefKind.CORRELATED_SCALAR:
                            return self._build_boolean_value_lookup(full_name, _strat.column, meta)
                    return self._build_correlated_exists(full_name)
                if usage == ExprUsage.SCALAR:
                    meta = self.context.get_definition_meta(full_name)
                    strategy = self._classify_definition_ref(full_name, usage, meta)
                    if strategy.kind == _RefKind.EXISTS:
                        return self._build_correlated_exists(full_name)
                    _outer_pid_alias = (
                        self._correlation_patient_alias()
                    )
                    subquery = SQLSubquery(query=SQLSelect(
                        columns=[SQLQualifiedIdentifier(parts=["sub", strategy.column])],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=full_name, quoted=True),
                            alias="sub",
                        ),
                        where=SQLBinaryOp(
                            operator="=",
                            left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                            right=SQLQualifiedIdentifier(parts=[_outer_pid_alias, "patient_id"]),
                        ),
                        limit=1,
                    ))
                    if meta and meta.sql_result_type:
                        subquery.result_type = meta.sql_result_type
                    return subquery
                # usage == LIST (default): SELECT * identity passthrough.
                return SQLSubquery(query=SQLSelect(
                    columns=[SQLIdentifier(name="*")],
                    from_clause=SQLIdentifier(name=full_name, quoted=True)
                ))

        # Check if source is an alias with a stored SQL expression
        if isinstance(source, Identifier):
            source_name = source.name
            if self.context.is_alias(source_name):
                symbol = self.context.lookup_symbol(source_name)
                # Use getattr to safely get sql_expr (different SymbolInfo classes exist)
                sql_expr_val = getattr(symbol, 'sql_expr', None) if symbol else None
                # Also check sql_ref for translator.py SymbolInfo
                if not sql_expr_val:
                    sql_expr_val = getattr(symbol, 'sql_ref', None) if symbol else None

                # Check if this is a table alias (alias pointing to a CTE table reference)
                table_alias = getattr(symbol, 'table_alias', None) if symbol else None
                cte_name = getattr(symbol, 'cte_name', None) if symbol else None

                if table_alias:
                    # This alias points to a CTE table reference or element-unnest table.
                    # Only an element-column alias (not backed by a CTE and not iterating
                    # resource rows) exposes the element directly as column `table_alias`;
                    # a CTE alias (e.g. CMS832 tuple-returning CTE `LabTests`) carries
                    # `(patient_id, resource)` and must fall through to the CTE/tuple paths
                    # below rather than passing the whole table row STRUCT to `fhirpath_text`.
                    resource_col = SQLQualifiedIdentifier(parts=[table_alias, "resource"])
                    source_ast = self.context.get_alias_source_ast(source_name)
                    if (
                        not cte_name
                        and not self._iterates_resource_rows(source_ast)
                        and (
                            self._static_tuple_field_type(source_ast, path)
                            or self._elements_are_typed(source_ast)
                        )
                    ):
                        func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                        return SQLFunctionCall(
                            name=func_name,
                            args=[
                                SQLIdentifier(name=table_alias),
                                SQLLiteral(value=path),
                            ],
                        )

                    # Check if the CTE has a precomputed column for this path
                    if cte_name:
                        col_name = self.context.column_registry.lookup(cte_name, path)
                        if col_name:
                            return SQLQualifiedIdentifier(parts=[table_alias, col_name])

                    # Check if the CTE returns a tuple (to_json(struct_pack(...))).
                    # CQL tuples are NOT FHIR resources — fhirpath_text cannot
                    # evaluate on them.  Use json_extract_string instead.
                    if cte_name and self._is_tuple_returning_definition(cte_name):
                        return SQLFunctionCall(
                            name="json_extract_string",
                            args=[resource_col, SQLLiteral(value=f"$.{path}")],
                        )

                    # Use fhirpath on the resource column.
                    # NOTE: dateTime properties (effectiveDateTime, recordedDate,
                    # etc.) must use fhirpath_text so that full timestamp
                    # precision is preserved for temporal operators like
                    # ``during``.  Precision-aware operators (``during day of``)
                    # apply their own CAST to DATE when needed.
                    func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"

                    result = SQLFunctionCall(
                        name=func_name,
                        args=[
                            SQLQualifiedIdentifier(parts=[table_alias, "resource"]),
                            SQLLiteral(value=path)
                        ],
                    )
                    return result

                # Check if this is a union expression marker
                union_expr = getattr(symbol, 'union_expr', None) if symbol else None
                if sql_expr_val == "__UNION__" and union_expr is not None:
                    # Handle property access on a union - apply fhirpath to each operand and COALESCE
                    func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                    coalesce_args = []
                    for operand in union_expr.operands:
                        coalesce_args.append(SQLFunctionCall(
                            name=func_name,
                            args=[operand, SQLLiteral(value=path)],
                        ))
                    return SQLFunctionCall(name="COALESCE", args=coalesce_args)
                elif sql_expr_val == "__UNION_CASE__" and union_expr is not None:
                    # Handle property access on a CASE containing a union
                    # Apply fhirpath to each UNION operand and COALESCE
                    func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                    coalesce_args = []

                    # Check if union_expr is a structured SQLCase or a RawSQLExpression
                    if isinstance(union_expr, SQLCase):
                        for condition, result in union_expr.when_clauses:
                            if isinstance(result, SQLUnion):
                                for operand in result.operands:
                                    coalesce_args.append(SQLFunctionCall(
                                        name=func_name,
                                        args=[operand, SQLLiteral(value=path)],
                                    ))
                            else:
                                # Non-union result - apply fhirpath directly
                                coalesce_args.append(SQLFunctionCall(
                                    name=func_name,
                                    args=[result, SQLLiteral(value=path)],
                                ))
                    else:
                        # union_expr is a RawSQLExpression - just use it directly
                        # This won't fix the invalid SQL, but it will at least not crash
                        return SQLFunctionCall(
                            name=func_name,
                            args=[union_expr, SQLLiteral(value=path)],
                        )

                    return SQLFunctionCall(name="COALESCE", args=coalesce_args)


                # Handle alias with ast_expr but no sql_expr (e.g., inlined function query aliases)
                if not sql_expr_val and symbol and hasattr(symbol, 'ast_expr') and symbol.ast_expr:
                    ast_expr = symbol.ast_expr
                    if isinstance(ast_expr, SQLIdentifier) and not ast_expr.quoted:
                        if ast_expr.name.startswith('_lt_'):
                            # Lambda parameter — scalar JSON value, NOT a table row.
                            # Property access should apply fhirpath directly to the value
                            # without appending .resource.
                            if is_choice_type:
                                return self._translate_choice_type_property_from_source(ast_expr, path, boolean_context)
                            return self._make_fhirpath_call(ast_expr, path, boolean_context)
                        # Unquoted identifier (outer alias) — needs .resource for fhirpath
                        resource_col = SQLQualifiedIdentifier(parts=[ast_expr.name, "resource"])
                        if is_choice_type:
                            return self._translate_choice_type_property_from_source(resource_col, path, boolean_context)
                        return self._make_fhirpath_call(resource_col, path, boolean_context)

                if sql_expr_val:
                    # Check if the expression is a list operation (needs extraction for scalar use) - fixes B5
                    # First try AST-based check if we have it
                    from ...translator import ast_utils
                    if symbol and hasattr(symbol, 'ast_expr') and symbol.ast_expr:
                        from ...translator.ast_utils import (
                            ast_is_list_operation,
                            ast_is_boolean_result,
                        )
                        is_list_expr = ast_is_list_operation(symbol.ast_expr)
                        is_boolean_result = ast_is_boolean_result(symbol.ast_expr)

                        # Build source_ast from symbol.ast_expr
                        if is_list_expr and not is_boolean_result:
                            source_ast = SQLFunctionCall(name="list_extract", args=[symbol.ast_expr, SQLLiteral(value=1)])
                        else:
                            source_ast = symbol.ast_expr

                        # Check if ast_expr is a CTE or alias identifier (needs .resource)
                        if (isinstance(source_ast, SQLIdentifier)
                                and '.' not in source_ast.name
                                and not source_ast.name.endswith('.resource')):
                            if source_ast.quoted:
                                source_ast = SQLIdentifier(name=f'"{source_ast.name}".resource')
                            elif self.context.is_alias(source_ast.name):
                                source_ast = SQLQualifiedIdentifier(parts=[source_ast.name, "resource"])

                        # CRITICAL: Check if the source is already a fhirpath call (AST-based
                        # check). EXP1-001: `source_sql` is UNBOUND on this path (assigned only
                        # in the raw-source branch below / in other callers) — reading it
                        # raised UnboundLocalError. `source_ast` IS the source expression here.
                        if isinstance(source_ast, SQLFunctionCall) and source_ast.name and source_ast.name.startswith('fhirpath_'):
                            existing_func_type = ast_utils.infer_fhirpath_type_from_ast(source_ast)
                            existing_resource = source_ast.args[0] if source_ast.args and len(source_ast.args) >= 2 else None
                            existing_path = source_ast.args[1].value if (source_ast.args and len(source_ast.args) >= 2
                                                                        and hasattr(source_ast.args[1], 'value')) else None
                            new_path = _strip_primitive_value_segments(
                                self._current_resource_type(),
                                f"{existing_path}.{path}" if existing_path else path,
                            )
                            func_name = f"fhirpath_{existing_func_type}"
                            return SQLFunctionCall(
                                name=func_name,
                                args=[existing_resource, SQLLiteral(value=new_path)]
                            )

                        if is_choice_type:
                            return self._translate_choice_type_property_from_source(source_ast, path, boolean_context)
                        func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                        return self._flatten_fhirpath_source(source_ast, path, func_name)
                    else:
                        # Legacy string fallback — no ast_expr available
                        logger.warning("Property translation using string fallback (no ast_expr) for sql_expr: %.80s", sql_expr_val)
                        # Try to check the source_sql AST node first if available
                        from ...translator.ast_utils import ast_is_list_operation
                        source_sql_node = getattr(symbol, 'sql_expr_ast', None) if symbol else None
                        if source_sql_node is not None:
                            is_list_expr = ast_is_list_operation(source_sql_node)
                        else:
                            is_list_expr = any(op in sql_expr_val for op in ['list_filter', 'jsonConcat', 'list_apply'])
                        is_boolean_result = any(op in sql_expr_val for op in ['> 0', '>= 0', '= 0', '< 0', '<= 0', '!= 0', '<> 0'])

                        # Build source_sql as an AST node rather than SQLRaw where possible
                        raw_source = SQLRaw(raw_sql=sql_expr_val)
                        if is_list_expr and not is_boolean_result:
                            raw_source = SQLFunctionCall(
                                name="list_extract",
                                args=[raw_source, SQLLiteral(value=1)],
                            )
                        elif (sql_expr_val.startswith('"') and sql_expr_val.endswith('"')
                              and '.' not in sql_expr_val):
                            # Quoted CTE name — use qualified identifier for .resource
                            cte_name = sql_expr_val.strip('"')
                            raw_source = SQLQualifiedIdentifier(parts=[cte_name, "resource"])

                        # CRITICAL: Check if the source is already a fhirpath call (AST-based
                        # check). EXP1-001: `source_sql` is assigned from `raw_source` only
                        # AFTER this check on this path — use `raw_source` directly.
                        if isinstance(raw_source, SQLFunctionCall) and raw_source.name and raw_source.name.startswith('fhirpath_'):
                            existing_func_type = ast_utils.infer_fhirpath_type_from_ast(raw_source)
                            existing_resource = raw_source.args[0] if raw_source.args and len(raw_source.args) >= 2 else None
                            existing_path = raw_source.args[1].value if (raw_source.args and len(raw_source.args) >= 2
                                                                        and hasattr(raw_source.args[1], 'value')) else None
                            new_path = _strip_primitive_value_segments(
                                self._current_resource_type(),
                                f"{existing_path}.{path}" if existing_path else path,
                            )
                            func_name = f"fhirpath_{existing_func_type}"
                            return SQLFunctionCall(
                                name=func_name,
                                args=[existing_resource, SQLLiteral(value=new_path)]
                            )

                        source_sql = raw_source
                        if is_choice_type:
                            return self._translate_choice_type_property_from_source(source_sql, path, boolean_context)
                        func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                        return self._flatten_fhirpath_source(source_sql, path, func_name)

        # Handle AliasRef source — resolve alias to its .resource column
        if isinstance(source, AliasRef):
            alias_name = source.name
            if self.context.is_alias(alias_name):
                symbol = self.context.lookup_symbol(alias_name)

                # Check table_alias first (set by _translate_query_on_alias for
                # inlined fluent function queries like hospitalizationWithObservation).
                table_alias = getattr(symbol, 'table_alias', None) if symbol else None
                _ar_cte = getattr(symbol, 'cte_name', None) if symbol else None
                if table_alias:
                    resource_col = SQLQualifiedIdentifier(parts=[table_alias, "resource"])
                    source_ast = self.context.get_alias_source_ast(alias_name)
                    if (
                        not _ar_cte
                        and not self._iterates_resource_rows(source_ast)
                        and (
                            self._static_tuple_field_type(source_ast, path)
                            or self._elements_are_typed(source_ast)
                        )
                    ):
                        func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                        return SQLFunctionCall(
                            name=func_name,
                            args=[
                                SQLIdentifier(name=table_alias),
                                SQLLiteral(value=path),
                            ],
                        )
                    if _ar_cte:
                        col_name = self.context.column_registry.lookup(_ar_cte, path)
                        if col_name:
                            return SQLQualifiedIdentifier(parts=[table_alias, col_name])
                    func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
                    result = SQLFunctionCall(
                        name=func_name,
                        args=[resource_col, SQLLiteral(value=path)],
                    )
                    if is_choice_type:
                        return self._translate_choice_type_property(resource_col, path, boolean_context)
                    return result

                ast_expr = getattr(symbol, 'ast_expr', None) if symbol else None
                if isinstance(ast_expr, SQLIdentifier):
                    # Alias points to an identifier — need .resource for fhirpath
                    resource_col = SQLQualifiedIdentifier(parts=[ast_expr.name, "resource"])
                    if is_choice_type:
                        return self._translate_choice_type_property(resource_col, path, boolean_context)
                    return self._make_fhirpath_call(resource_col, path, boolean_context)
                elif isinstance(ast_expr, SQLFunctionCall):
                    # Already a function result — chain fhirpath
                    return self._make_fhirpath_call(ast_expr, path, boolean_context)

        # Unwrap 'as' type-cast to find the underlying alias for resource qualification.
        # CQL `(X as Type).property` has source=BinaryExpression('as', left=Identifier(X), ...)
        # which misses the Identifier alias handler above, but the inner Identifier IS an alias.
        _as_inner = source
        if isinstance(source, BinaryExpression) and source.operator == "as":
            _as_inner = source.left
            # FHIR-to-System `.value` accessor on an explicitly FHIR-primitive
            # `as` cast is an identity mapping (CQL 1.5 data-model access):
            # `(O.value as FHIR.string).value` == `O.value as FHIR.string`.
            # The cast translation already yields the System scalar; wrapping
            # it in another fhirpath navigation for `value` returns empty.
            if path == "value":
                _as_target = getattr(source.right, "name", None)
                if isinstance(_as_target, str):
                    # Cast targets are model-qualified (e.g. "FHIR.string");
                    # the bare type name carries the primitive-ness.
                    _bare_target = _as_target.rsplit(".", 1)[-1].lower()
                    if _bare_target in _FHIR_PRIMITIVE_LOWERCASE:
                        return self.translate(source, usage=ExprUsage.SCALAR)

        if isinstance(_as_inner, Identifier) and self.context.is_alias(_as_inner.name):
            sym = self.context.lookup_symbol(_as_inner.name)
            ta = getattr(sym, 'table_alias', None) if sym else None
            if ta:
                resource_col = SQLQualifiedIdentifier(parts=[ta, "resource"])
                if is_choice_type:
                    return self._translate_choice_type_property(resource_col, path, boolean_context)
                return self._make_fhirpath_call(resource_col, path, boolean_context)
            # Also check cte_name path
            cte = getattr(sym, 'cte_name', None) if sym else None
            if cte:
                meta = self.context.get_definition_meta(cte)
                col = "resource" if (meta and meta.has_resource) else self._get_definition_value_column(cte)
                resource_col = SQLQualifiedIdentifier(parts=[_as_inner.name, col])
                if is_choice_type:
                    return self._translate_choice_type_property(resource_col, path, boolean_context)
                return self._make_fhirpath_call(resource_col, path, boolean_context)

        # Handle ParameterPlaceholder from function inlining wrapped in 'as' cast.
        # ParameterPlaceholder carries an sql_expr that may be a bare alias identifier.
        if isinstance(_as_inner, ParameterPlaceholder) and _as_inner is not source:
            pp_sql = _as_inner.sql_expr
            if isinstance(pp_sql, SQLIdentifier) and self.context.is_alias(pp_sql.name):
                sym = self.context.lookup_symbol(pp_sql.name)
                ta = getattr(sym, 'table_alias', None) if sym else None
                if ta:
                    resource_col = SQLQualifiedIdentifier(parts=[ta, "resource"])
                    if is_choice_type:
                        return self._translate_choice_type_property(resource_col, path, boolean_context)
                    return self._make_fhirpath_call(resource_col, path, boolean_context)

        # CRITICAL: The source must be translated with SCALAR context
        # because FHIRPath functions need a single resource, not a collection.
        source_sql = self.translate(source, usage=ExprUsage.SCALAR)

        if is_choice_type:
            # Handle choice type with COALESCE
            return self._translate_choice_type_property_from_source(source_sql, path, boolean_context)

        # Determine the appropriate fhirpath function
        if boolean_context:
            func_name = "fhirpath_bool"
        else:
            # Default to text (most common)
            func_name = "fhirpath_text"

        # Build the FHIRPath expression
        if isinstance(source_sql, SQLIdentifier):
            source_str = source_sql.name
            # Check if it's a resource column reference
            if "." in source_str and (source_str.endswith(".resource") or source_str.endswith(".data")):
                return SQLFunctionCall(
                    name=func_name,
                    args=[SQLIdentifier(name=source_str), SQLLiteral(value=path)],
                )
            # Check if it's a quoted definition reference (CTE name)
            # In that case, use the resource column from that CTE
            elif source_sql.quoted:
                # This is a definition CTE reference - use its resource column
                return SQLFunctionCall(
                    name=func_name,
                    args=[SQLIdentifier(name=f'"{source_str}".resource'), SQLLiteral(value=path)],
                )
            else:
                # Property access on a non-resource - could be alias
                # If the identifier is a known query alias, it represents a CTE/subquery row
                # with (patient_id, resource) columns — qualify with .resource for fhirpath
                if self.context.is_alias(source_str):
                    resource_col = SQLQualifiedIdentifier(parts=[source_str, "resource"])
                    if is_choice_type:
                        return self._translate_choice_type_property_from_source(resource_col, path, boolean_context)
                    return SQLFunctionCall(
                        name=func_name,
                        args=[resource_col, SQLLiteral(value=path)],
                    )
                return SQLFunctionCall(
                    name=func_name,
                    args=[SQLIdentifier(name=source_str), SQLLiteral(value=path)],
                )

        # Check if source is a SQLSubquery referencing a definition CTE
        # e.g., (SELECT * FROM "Definition") - we need to use resource column
        if isinstance(source_sql, SQLSubquery) and isinstance(source_sql.query.from_clause, SQLIdentifier):
            from_name = source_sql.query.from_clause.name
            normalized_name = from_name.strip('"')

            # Check if this CTE is being tracked for JOIN conversion
            if self.context.query_builder:
                ref = self.context.query_builder.get_cte_reference(normalized_name)
                if ref:
                    # CTE is being JOINed - use column reference instead of subquery
                    if path == "resource":
                        return SQLQualifiedIdentifier(parts=[ref.alias, "resource"])
                    else:
                        return SQLFunctionCall(
                            name=func_name,
                            args=[
                                SQLQualifiedIdentifier(parts=[ref.alias, "resource"]),
                                SQLLiteral(value=path)
                            ]
                        )

            # Check if it's a quoted CTE reference (fallback - not being JOINed)
            if source_sql.query.from_clause.quoted:
                # Use the resource column from the CTE
                resource_col = f'"{from_name}".resource'
                return SQLFunctionCall(
                    name=func_name,
                    args=[SQLIdentifier(name=resource_col), SQLLiteral(value=path)],
                )

        # Check if source is SQLUnion - need special handling for scalar context
        if isinstance(source_sql, SQLUnion):
            # SQLUnion in scalar context is invalid SQL
            # We need to convert each operand and then combine
            # For fhirpath_text on a union, we need to apply to each subquery
            # and combine with COALESCE (first non-null result wins)
            coalesce_args = []
            for operand in source_sql.operands:
                coalesce_args.append(SQLFunctionCall(
                    name=func_name,
                    args=[operand, SQLLiteral(value=path)],
                ))
            return SQLFunctionCall(name="COALESCE", args=coalesce_args)

        # Narrow SELECT * subqueries to SELECT resource before passing to fhirpath.
        # CQL queries without return clauses produce SELECT * which returns all
        # columns (patient_id, resource, etc.) but fhirpath functions expect a
        # single JSON resource value.
        source_sql = self._narrow_to_resource_column(source_sql)


        # Flatten nested fhirpath calls: fhirpath_X(fhirpath_text(res, 'a'), 'b')
        # → fhirpath_X(res, 'a.b').  fhirpath_text extracts a sub-object as text;
        # chaining another fhirpath on that text is fragile (the UDF may receive a
        # string instead of JSON).  Combining paths into a single call is both
        # correct and more efficient.
        flattened = self._flatten_fhirpath_source(source_sql, path, func_name)
        # If flattening happened, the inner resource arg will differ from source_sql
        if flattened.args[0] is not source_sql:
            return flattened

        # Tuple property access: CQL tuples are translated to
        # to_json(struct_pack(...)) which produces plain JSON, not FHIR resources.
        # fhirpath_text cannot evaluate on non-FHIR JSON, so use
        # json_extract_string instead.
        if self._is_tuple_json_source(source_sql) or self._source_is_tuple_typed(prop):
            # List-valued tuple fields (e.g. USCoreCommon race().detailed —
            # `detailed: (E.exts('detailed')) d return d.value as FHIR.Coding`)
            # serialize into the tuple JSON as a JSON ARRAY. json_extract_string
            # returns that array as one VARCHAR, so list consumers (union with a
            # list literal — SDE `codes: { E.ombCategory } union E.detailed`)
            # mix VARCHAR[] and VARCHAR arms and DuckDB binder-fails
            # (CMS1154). When the serialized field value is list-shaped,
            # parse it back to a DuckDB list.
            # ... or the field is STATICALLY a list of primitives (a tuple reached
            # through a query alias is not a bare json_object source).
            _typed_list_element = self._tuple_field_numeric_cast(prop, path, list_element=True)
            if self._tuple_json_field_is_list(source_sql, path) or _typed_list_element is not None:
                from ..types import SQLArray as _TupArr
                # QA-D03-003: a list field of Integer/Decimal/Boolean elements is
                # parsed back as that type. The blanket `["VARCHAR"]` cast turned
                # `{ 1, 2, 3 }` into `['1', '2', '3']`, and element equality against
                # a typed needle (`... contains 2`) was FALSE (CQL 1.5 §10.1).
                _elem_type = _typed_list_element
                _list_type = SQLLiteral(value=f'["{_elem_type}"]') if _elem_type else SQLLiteral(value='["VARCHAR"]')
                return SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(
                            name="from_json",
                            args=[
                                SQLFunctionCall(
                                    name="json_extract_string",
                                    args=[source_sql, SQLLiteral(value=f"$.{path}")],
                                ),
                                _list_type,
                            ],
                        ),
                        _TupArr(elements=[]),
                    ],
                )
            _field_sql = SQLFunctionCall(
                name="json_extract_string",
                args=[source_sql, SQLLiteral(value=f"$.{path}")],
            )
            _field_cast = self._tuple_field_numeric_cast(prop, path)
            if _field_cast is not None:
                # CR-015: `json_extract_string` yields VARCHAR. A tuple field that is
                # a CQL Integer/Long/Decimal keeps that type here, so arithmetic on it
                # binds and stays exact (the json_object projection preserved it before).
                return SQLCast(expression=_field_sql, target_type=_field_cast, try_cast=True)
            return _field_sql

        # Complex source expression. A statically typed list field of primitives
        # (a stored tuple define's `T.a` where `a: { 1, 2, 3 }`) names the element
        # type its list projection is parsed back as (QA-D03-003); the default
        # stays VARCHAR.
        _navigated = SQLFunctionCall(
            name=func_name,
            args=[source_sql, SQLLiteral(value=path)],
        )
        _elem_type = self._tuple_field_numeric_cast(prop, path, list_element=True)
        if _elem_type is not None:
            _navigated.json_list_element_type = _elem_type
        return _navigated

    # Well-known FHIR choice type element base names used when effective[x]
    # or similar [x]-suffixed paths appear in CQL. Only used for explicit [x].
    _KNOWN_CHOICE_PATHS = {"effective", "onset", "abatement", "performed",
                           "medication", "timing", "occurred", "serviced"}

    def _is_choice_type_path(self, path: str) -> bool:
        """
        Check if a path is a known choice type element.
        
        Uses FHIRSchemaRegistry for accurate type checking.
        Requires registry to be available in context.
        """
        # Quick check: if path ends with [x], it's definitely a choice type
        if path.endswith("[x]"):
            return True
            
        # Extract base path and resource type
        base_path = path.replace("[x]", "")
        resource_type = getattr(self.context, 'resource_type', None)
        
        # Use registry if available
        if resource_type and hasattr(self.context, 'fhir_schema') and self.context.fhir_schema:
            if self.context.fhir_schema.is_choice_element(resource_type, base_path):
                return True
        
        # Fallback: only treat paths with explicit [x] suffix or known temporal
        # choice types as choice. Simple properties like "value" are handled
        # by the FHIRPath UDF's choice type fallback.
        return base_path in self._KNOWN_CHOICE_PATHS

    def _get_choice_types_for_resource(self, resource_type: Optional[str], path: str) -> List[str]:
        """
        Get valid choice types for a specific resource and path.
        
        Uses FHIRSchemaRegistry to query actual FHIR StructureDefinitions.

        Args:
            resource_type: The FHIR resource type (e.g., "Observation", "Condition")
            path: The property path (may include [x] suffix)

        Returns:
            List of choice type suffixes to try for COALESCE
        """
        base_path = path.replace("[x]", "")

        # Try registry first
        if resource_type and hasattr(self.context, 'fhir_schema') and self.context.fhir_schema:
            types = self.context.fhir_schema.get_choice_types(resource_type, base_path)
            if types:
                return types

        # Fallback: use generated FHIR type data for choice type resolution
        try:
            from fhir4ds.fhirpath.duckdb.fhir_types_generated import CHOICE_TYPES
            choice_key = f"{resource_type}.{base_path}" if resource_type else None
            if choice_key and choice_key in CHOICE_TYPES:
                field_names = CHOICE_TYPES[choice_key]
                suffixes = []
                for fn in field_names:
                    if fn.startswith(base_path):
                        suffix = fn[len(base_path):]
                        if suffix:
                            suffixes.append(suffix)
                if suffixes:
                    return suffixes
        except ImportError:
            pass

        return []

    def _translate_choice_type_property(self, resource_col: SQLExpression, path: str, boolean_context: bool) -> SQLExpression:
        """Translate a choice type property using COALESCE."""
        # Get the base path (without [x])
        base_path = path.replace("[x]", "")

        # Get resource-specific choice types
        resource_type = getattr(self.context, 'resource_type', None)
        type_suffixes = self._get_choice_types_for_resource(resource_type, path)

        # Build COALESCE of determined types
        coalesce_args = []
        for suffix in type_suffixes:
            full_path = f"{base_path}{suffix}"
            fhirpath_call = SQLFunctionCall(
                name="fhirpath_text",
                args=[resource_col, SQLLiteral(value=full_path)],
            )
            coalesce_args.append(fhirpath_call)

        if not coalesce_args:
            # Fallback: let UDF resolve choice type at runtime
            return SQLFunctionCall(
                name="fhirpath_text",
                args=[resource_col, SQLLiteral(value=base_path)],
            )

        return SQLFunctionCall(name="COALESCE", args=coalesce_args)

    def _translate_choice_type_property_from_source(self, source_sql: SQLExpression, path: str, boolean_context: bool) -> SQLExpression:
        """Translate a choice type property from a source expression."""
        base_path = path.replace("[x]", "")

        # Handle SQLUnion specially - need to apply fhirpath to each operand
        if isinstance(source_sql, SQLUnion):
            # For each operand, recursively call this method with the same path
            # Then combine with COALESCE
            coalesce_args = []
            for operand in source_sql.operands:
                coalesce_args.append(
                    self._translate_choice_type_property_from_source(operand, path, boolean_context)
                )
            return SQLFunctionCall(name="COALESCE", args=coalesce_args)

        # Check if source is a SQLSubquery referencing a definition CTE
        # In that case, use the resource column from that CTE
        actual_source = source_sql
        if isinstance(source_sql, SQLSubquery) and isinstance(source_sql.query.from_clause, SQLIdentifier):
            if source_sql.query.from_clause.quoted:
                from_name = source_sql.query.from_clause.name
                actual_source = SQLIdentifier(name=f'"{from_name}".resource')
        elif isinstance(source_sql, SQLIdentifier):
            # Check if it's a quoted definition reference (CTE name) without .resource
            if source_sql.quoted and not source_sql.name.endswith('.resource'):
                actual_source = SQLIdentifier(name=f'"{source_sql.name}".resource')

        # Get resource-specific choice types
        resource_type = getattr(self.context, 'resource_type', None)
        type_suffixes = self._get_choice_types_for_resource(resource_type, path)

        coalesce_args = []
        for suffix in type_suffixes:
            full_path = f"{base_path}{suffix}"
            fhirpath_call = self._flatten_fhirpath_source(
                actual_source, full_path, "fhirpath_text"
            )
            coalesce_args.append(fhirpath_call)

        if not coalesce_args:
            # Fallback: let UDF resolve choice type at runtime
            return self._flatten_fhirpath_source(
                actual_source, base_path, "fhirpath_text"
            )

        return SQLFunctionCall(name="COALESCE", args=coalesce_args)

    @staticmethod
    def _tuple_json_field_is_list(sql: SQLExpression, field_name: str) -> bool:
        """Whether a tuple-JSON expression's serialized value for *field_name*
        is list-shaped (list_transform / Distinct / jsonConcat / list subquery).

        Used to decide whether property access on the tuple field must parse
        the extracted JSON array back into a DuckDB list.
        """
        from ..types import SQLFunctionCall as _FC, SQLLiteral as _Lit, SQLSubquery as _Sub, SQLSelect as _Sel

        inner = None
        if isinstance(sql, _FC) and sql.name == "json_object":
            inner = sql
        elif isinstance(sql, _Sub) and isinstance(sql.query, _Sel):
            col = sql.query.columns[0] if sql.query.columns else None
            if getattr(col, "expr", None) is not None and isinstance(col.expr, _FC) and col.expr.name == "json_object":
                inner = col.expr
        if inner is None:
            return False
        args = inner.args or []
        for i in range(0, len(args) - 1, 2):
            key = args[i]
            if isinstance(key, _Lit) and key.value == field_name:
                from ._utils import _is_list_returning_sql
                return _is_list_returning_sql(args[i + 1])
        return False

    def _iterates_resource_rows(self, source_ast: Any) -> bool:
        """Whether a query source iterates table ROWS that carry a `resource` column.

        Delegates directly to the single source-kind rule in ``_utils.py``
        (:func:`source_iterates_resource_rows`, PR63-REV-004 / WP-59).
        """
        return source_iterates_resource_rows(source_ast, self.context)

    def _elements_are_typed(self, source_ast: Any) -> bool:
        """Whether a query source is statically a LIST of typed JSON ELEMENTS (a list of
        FHIR types, or of tuples): its alias is one JSON element, so a property of it is
        navigation over the element column — `fhirpath_text(<alias>, path)`.

        `_static_tuple_field_type` already recognises tuple elements of a list literal,
        a query or a define. It does not recognise a NAVIGATION nor a set operation of
        navigations, so `from (Patient.name union Patient.name) N where N.family = …`
        fell through to resource navigation (`fhirpath_text(N.resource, …)`, a column
        that does not exist) where the single-navigation spelling answered correctly.

        Two facts are needed and neither alone is enough. To the typing layer a RETRIEVE
        is also "a list of typed elements", while its alias is a table row — so the
        AUTHORED shape decides rows or elements first (`_iterates_resource_rows`). And the
        element TYPE cannot decide it either: `distinct [Observation]` is a list of the
        same resource type as `[Observation]`, stored as JSON values.
        """
        from ..argument_types import argument_type
        from ..overload import ListType, NamedType, TupleType

        if self._iterates_resource_rows(source_ast):
            return False
        element = argument_type(self.context, source_ast)
        if not isinstance(element, ListType):
            return False
        return isinstance(element.element, (NamedType, TupleType))

    def _source_is_tuple_typed(self, node: Any) -> bool:
        """Whether the property's SOURCE is statically a CQL tuple — by TYPE.

        `_is_tuple_json_source` decides by the lowered SQL SHAPE (a `json_object`, or a
        subquery whose first column is one). That misses a tuple reached through a list
        value: `First(from {1, 2, 3} N return Tuple { v: N, w: N + 1 }).w` and
        `(singleton from (from {1} N return Tuple { v: N, w: N + 1 })).w` lower to
        `list_extract(...)` / `CASE ... list_extract(...) END`, so `.w` was lowered as
        navigation on a FHIR RESOURCE (`fhirpath`) and answered a one-element list instead
        of the element. The typing layer already answers `TupleType` for them.

        Asked only for a property on a function/element-selection result, so the
        `alias.field` path inside queries does not pay for type inference on every navigation.
        """
        from ...parser.ast_nodes import (
            FirstExpression as _FirstExpr,
            FunctionRef as _FunctionRef,
            IndexerExpression as _IndexerExpr,
            LastExpression as _LastExpr,
            MethodInvocation as _MethodInv,
            SingletonExpression as _SingletonExpr,
            UnaryExpression as _UnaryExpr,
        )
        from ..argument_types import argument_type
        from ..overload import TupleType

        source = getattr(node, "source", None)
        is_singleton_unary = (
            isinstance(source, _UnaryExpr)
            and str(getattr(source, "operator", "")).lower() == "singleton from"
        )
        if not is_singleton_unary and not isinstance(
            source,
            (_FunctionRef, _SingletonExpr, _FirstExpr, _LastExpr, _IndexerExpr, _MethodInv),
        ):
            return False
        return isinstance(argument_type(self.context, source), TupleType)

    def _tuple_field_numeric_cast(self, prop, path: str, *, list_element: bool = False) -> Optional[str]:
        """SQL type of a statically-typed numeric TUPLE field, else ``None`` (CR-015).

        ``argument_type`` types ``First(...).w`` / ``(singleton from ...).w`` from
        the tuple; a System Integer / Long / Decimal element is cast out of the VARCHAR that
        ``json_extract_string`` returns. Decimal keeps the implementation scale (8).

        With ``list_element`` the field is a ``List<T>`` and the SQL type is the one its
        ELEMENTS are parsed back as (``from_json(..., '["<type>"]')``); a Boolean list
        element is typed too (QA-D03-003).
        """
        from ..argument_types import argument_type
        from ..overload import ListType, NamedType, TupleType

        source = getattr(prop, "source", None)
        # `argument_type` answers None for a source it cannot type; an exception
        # is a typing defect and must surface.
        tuple_type = argument_type(self.context, source)
        if not isinstance(tuple_type, TupleType):
            return None
        for element_name, element_type in tuple_type.elements:
            if element_name != path:
                continue
            if list_element:
                if not isinstance(element_type, ListType) or not isinstance(element_type.element, NamedType):
                    return None
                element_type = element_type.element
            elif not isinstance(element_type, NamedType):
                return None
            if element_type.namespace not in (None, "System"):
                return None
            types = {
                "Integer": "INTEGER",
                "Long": "BIGINT",
                "Decimal": "DECIMAL(38,8)",
            }
            if list_element:
                # A list's `from_json` element type: Boolean too, and a decimal
                # list element as DOUBLE (the exact scale belongs to the scalar path).
                types["Boolean"] = "BOOLEAN"
                types["Decimal"] = "DOUBLE"
            return types.get(element_type.name)
        return None

    @staticmethod
    def _is_tuple_json_source(sql: SQLExpression) -> bool:
        """Check if an SQL expression produces a CQL tuple (json_object(...) or to_json(struct_pack(...))).

        CQL tuples are NOT FHIR resources, so fhirpath_text cannot evaluate
        on them.  Property access on tuples must use json_extract_string instead.
        """
        # Direct: json_object(...) — new tuple translation
        if (isinstance(sql, SQLFunctionCall) and sql.name == "json_object"):
            return True

        # Direct: to_json(struct_pack(...)) — legacy tuple translation
        if (isinstance(sql, SQLFunctionCall)
                and sql.name == "to_json"
                and sql.args
                and isinstance(sql.args[0], SQLFunctionCall)
                and sql.args[0].name == "struct_pack"):
            return True

        # Subquery wrapping a tuple: (SELECT json_object/to_json(struct_pack(...)) FROM ...)
        inner = None
        if isinstance(sql, SQLSubquery) and isinstance(sql.query, SQLSelect):
            inner = sql.query
        elif isinstance(sql, SQLSelect):
            inner = sql

        if inner and inner.columns and len(inner.columns) >= 1:
            col = inner.columns[0]
            if isinstance(col, SQLAlias):
                col = col.expr
            if isinstance(col, SQLFunctionCall) and col.name == "json_object":
                return True
            if (isinstance(col, SQLFunctionCall)
                    and col.name == "to_json"
                    and col.args
                    and isinstance(col.args[0], SQLFunctionCall)
                    and col.args[0].name == "struct_pack"):
                return True

        return False

    def _is_tuple_returning_definition(self, def_name: str) -> bool:
        """Check if a definition returns a CQL tuple.

        Examines the CQL AST to detect return clauses with TupleExpression,
        including patterns like First(Query(...return Tuple...)).
        """
        from ...parser.ast_nodes import (
            Query as CQLQuery, FunctionRef, TupleExpression,
        )
        if not hasattr(self.context, '_definition_cql_asts'):
            return False
        cql_ast = self.context._definition_cql_asts.get(def_name)
        if cql_ast is None:
            return False

        def _has_tuple_return(node) -> bool:
            if isinstance(node, CQLQuery) and node.return_clause:
                ret_expr = node.return_clause.expression
                if isinstance(ret_expr, TupleExpression):
                    return True
            if isinstance(node, FunctionRef) and getattr(node, 'name', '') in ('First', 'Last'):
                for arg in (getattr(node, 'arguments', None) or []):
                    if _has_tuple_return(arg):
                        return True
            return False

        return _has_tuple_return(cql_ast)

    @staticmethod
    def _narrow_to_resource_column(sql: SQLExpression) -> SQLExpression:
        """Narrow a multi-column SELECT/subquery to just the resource column.

        CQL queries without a return clause produce SELECT * which returns all
        table columns (patient_id, resource, etc.). When such a query is used
        as an argument to fhirpath functions, only the ``resource`` column is
        needed.  This method rewrites the SELECT list to ``resource`` while
        preserving FROM, WHERE, JOINs and other clauses.
        """

        def _is_star(sel: SQLSelect) -> bool:
            if not sel.columns:
                return True
            if (len(sel.columns) == 1
                    and isinstance(sel.columns[0], SQLIdentifier)
                    and sel.columns[0].name == '*'):
                return True
            # Explicit resource-row projections (e.g. SELECT patient_id,
            # resource FROM <cte> WHERE ...) are the same shape as SELECT *
            # for row CTEs and must be narrowed the same way; otherwise the
            # 2-column subquery reaches fhirpath functions and DuckDB raises
            # "Subquery returns 2 columns - expected 1".
            if sel.columns and all(
                isinstance(c, SQLIdentifier) and c.name in ("patient_id", "resource")
                for c in sel.columns
            ) and any(
                isinstance(c, SQLIdentifier) and c.name == "resource"
                for c in sel.columns
            ):
                return True
            return False

        def _get_from_alias(from_clause: Optional[SQLExpression]) -> Optional[str]:
            if isinstance(from_clause, SQLAlias):
                return from_clause.alias
            if isinstance(from_clause, SQLIdentifier):
                return from_clause.name.strip('"') if from_clause.quoted else from_clause.name
            return None

        def _rewrite(sel: SQLSelect) -> SQLSelect:
            alias = _get_from_alias(sel.from_clause)
            if alias:
                resource_col: SQLExpression = SQLQualifiedIdentifier(parts=[alias, "resource"])
            else:
                resource_col = SQLIdentifier(name="resource")
            return SQLSelect(
                columns=[resource_col],
                from_clause=sel.from_clause,
                joins=sel.joins,
                where=sel.where,
                group_by=sel.group_by,
                having=sel.having,
                order_by=sel.order_by,
                limit=sel.limit,
                distinct=sel.distinct,
            )

        if isinstance(sql, SQLSelect) and _is_star(sql):
            return _rewrite(sql)

        if isinstance(sql, SQLSubquery) and isinstance(sql.query, SQLSelect) and _is_star(sql.query):
            return SQLSubquery(query=_rewrite(sql.query))

        return sql

    def _current_resource_type(self) -> Optional[str]:
        if not self.context:
            return None
        return (
            getattr(self.context, "_current_resource_type", None)
            or getattr(self.context, "resource_type", None)
        )

    def _resource_type_for_resource_ref(self, sql_expr: SQLExpression) -> Optional[str]:
        """Resolve the FHIR resource type behind a ``<alias>.resource``
        column reference by walking the alias's registered source AST down
        to its Retrieve node."""
        if not self.context:
            return None
        alias: Optional[str] = None
        if isinstance(sql_expr, SQLQualifiedIdentifier):
            parts = [getattr(p, "name", p) for p in sql_expr.parts]
            if len(parts) >= 2 and str(parts[-1]) == "patient_resource":
                # Patient-context singleton column (from the 'Patient'
                # identifier resolution): its FHIR resource type is the
                # declared context type, enabling primitive .value stripping.
                context_type = getattr(self.context, "context_type", None)
                if context_type and context_type != "Unfiltered":
                    return context_type
                return None
            if len(parts) >= 2 and str(parts[-1]) in ("resource", "data"):
                alias = str(parts[0])
        elif isinstance(sql_expr, SQLIdentifier) and sql_expr.name.endswith(".resource"):
            alias = sql_expr.name[: -len(".resource")]
        if not alias:
            return None
        node = self.context.get_alias_source_ast(alias)
        depth = 0
        while node is not None and not isinstance(node, Retrieve) and depth < 12:
            node = getattr(node, "source", None) or getattr(node, "expression", None)
            depth += 1
        if isinstance(node, Retrieve):
            return getattr(node, "type", None)
        return getattr(self.context, "_alias_resource_types", {}).get(alias) or None

    def _flatten_fhirpath_source(self, source_sql: SQLExpression, path: str, func_name: str) -> SQLFunctionCall:
        """Build a fhirpath call, flattening nested fhirpath chains.

        If *source_sql* is already a ``fhirpath_*`` call like
        ``fhirpath_text(resource, 'a')``, and we want to build
        ``fhirpath_X(source_sql, 'b')``, flatten to
        ``fhirpath_X(resource, 'a.b')``.  This avoids passing a scalar text
        value where a JSON resource is expected (which causes ``from_json`` to
        crash on non-JSON strings like datetimes).
        """
        _FHIRPATH_FUNCS = frozenset({
            "fhirpath_text", "fhirpath_json", "fhirpath", "fhirpath_bool",
            "fhirpath_date", "fhirpath_number",
        })
        if (isinstance(source_sql, SQLFunctionCall)
                and source_sql.name in _FHIRPATH_FUNCS
                and len(source_sql.args) >= 2
                and isinstance(source_sql.args[1], SQLLiteral)):
            inner_path = source_sql.args[1].value
            # Flatten dot-paths including those with FHIRPath functions like
            # .where() — e.g. extension.where(url='...').value is valid FHIRPath
            if isinstance(inner_path, str):
                resource_type = (
                    self._current_resource_type()
                    or self._resource_type_for_resource_ref(source_sql.args[0])
                )
                combined = _strip_primitive_value_segments(
                    resource_type,
                    f"{inner_path}.{path}",
                )
                return SQLFunctionCall(
                    name=func_name,
                    args=[source_sql.args[0], SQLLiteral(value=combined)],
                )
        # FHIR4-111 item 4: a navigation over a LIST VALUE is one navigation of the whole
        # list, not a navigation of a DuckDB list as if it were a JSON document.
        # `(… return E.value).value` lowered to `fhirpath(VARCHAR[], 'value')`, which
        # DuckDB rejects outright (`No function matches … fhirpath(VARCHAR[], VARCHAR)`).
        # The list is re-serialised as JSON array TEXT — the form `fhirpath` takes — and
        # the navigation runs over every element, which is exactly CQL's per-element
        # property access. `.value` on an array of primitives is the identity the CQL
        # FHIR-primitive accessor is.
        from ._utils import _is_duckdb_list_sql, _json_array_text_from_list_values

        if _is_duckdb_list_sql(source_sql):
            return SQLFunctionCall(
                name="fhirpath_bool" if func_name == "fhirpath_bool" else "fhirpath",
                args=[_json_array_text_from_list_values(source_sql), SQLLiteral(value=path)],
            )
        return SQLFunctionCall(
            name=func_name,
            args=[source_sql, SQLLiteral(value=path)],
        )

    def _make_fhirpath_call(self, resource_col: SQLExpression, path: str, boolean_context: bool) -> SQLExpression:
        """Create a fhirpath UDF call, flattening nested fhirpath chains."""
        func_name = "fhirpath_bool" if boolean_context else "fhirpath_text"
        return self._flatten_fhirpath_source(resource_col, path, func_name)

    # ------------------------------------------------------------------
    # A filtered navigation is ONE navigation (FHIR4-107)
    # ------------------------------------------------------------------

    def _property_chain(self, expr: Any) -> Tuple[Any, list[str]]:
        """``A.b.c`` -> ``(A, ['b', 'c'])``; anything else -> ``(expr, [])``."""
        segments: list[str] = []
        while isinstance(expr, Property):
            segments.append(expr.path)
            expr = expr.source
        segments.reverse()
        return expr, segments

    def _filtered_navigation(self, node: Any) -> tuple[SQLExpression, str] | None:
        """``<path>.where(<predicate>)`` evaluated ONCE on the resource it starts from.

        ``node`` is a query whose only clause is a ``where`` over a plain property chain
        rooted at a resource (``Patient.extension A where A.url = '...'``, with or without
        an alias), optionally wrapped in ``First``/``Last``/``singleton from``. Returns the
        resource's SQL and the FHIRPath navigation, or None for any other shape, in which
        case the caller keeps the general lowering.

        FHIR4-107: without this the query lowered each step separately. The criterion
        ``url = '...'`` became a bare SQL column (``Binder Error: Referenced column "url"
        not found``), and the alias spelling answered with the FIRST extension whenever ANY
        matched, because the filter ran on the un-filtered collection.
        """
        position = ""
        # FHIR4-111 item 3: `select(<field>)` is a FHIRPath function over the same
        # navigation, so folding it here gives EVERY consumer (property tail, `exists`,
        # `count`, the list form) one call. Lowered separately the projection became
        # `LIST_SELECT(<list>, value)` and resolved `value` as a bare SQL column.
        projections: list[str] = []
        while isinstance(node, (FunctionRef, MethodInvocation)):
            # ``First(X)`` and ``X.first()`` are the same expression; so are Last/last.
            if isinstance(node, FunctionRef):
                name = node.name.lower()
                inner = node.arguments[0] if len(node.arguments) == 1 else None
                arguments = node.arguments
            else:
                name = node.method.lower()
                inner = node.source if not node.arguments else None
                arguments = node.arguments
            if name == "select":
                projection = (
                    self._navigation_projection_text(arguments[0])
                    if len(arguments) == 1
                    else None
                )
                if projection is None or not isinstance(node, MethodInvocation):
                    return None
                projections.append(f".select({projection})")
                node = node.source
                continue
            if name == "first" or name == "singleton from" or name == "singletonfrom":
                position = ".first()"
            elif name == "last":
                position = ".last()"
            else:
                return None
            if inner is None:
                return None
            node = inner
        if not isinstance(node, Query) or node.where is None:
            return None
        # Any other clause makes the query more than a filter.
        if any(
            getattr(node, _clause, None)
            for _clause in (
                "return_clause", "sort", "with_clauses", "let_clauses", "relationships", "aggregate",
            )
        ):
            return None
        source = node.source
        if isinstance(source, list):
            if len(source) != 1:
                return None
            source = source[0]
        if not isinstance(source, QuerySource):
            return None
        root, segments = self._property_chain(source.expression)
        if not segments:
            return None
        root_sql = self._navigation_root_sql(root)
        if root_sql is None:
            return None
        predicate = self._filtered_navigation_predicate(
            node.where.expression, source.alias or "$this"
        )
        if predicate is None:
            return None
        # Outermost wrapper first when unwound, so read them back in reverse.
        suffix = "".join(reversed(projections))
        return root_sql, ".".join(segments) + f".where({predicate})" + suffix + position

    def _navigation_root_sql(self, root: Any) -> SQLExpression | None:
        """The resource a filtered navigation starts from.

        The context resource (``Patient``) or an alias of a retrieve (``C`` in
        ``[Coverage] C where ...``). An alias bound to an expression is not a resource
        column, so it is left to the general lowering.
        """
        if not isinstance(root, Identifier) or root.quoted:
            return None
        if root.name in (getattr(self.context, "includes", None) or {}):
            return None
        symbol = self.context.resolve_symbol(root.name)
        if symbol is not None and symbol.symbol_type == "alias":
            if symbol.table_alias:
                return SQLQualifiedIdentifier(parts=[symbol.table_alias, "resource"])
            return None
        return self.translate(root, usage=ExprUsage.SCALAR)

    def _filtered_navigation_predicate(self, criterion: Any, alias: str) -> str | None:
        """A ``where`` criterion as FHIRPath text; None when it needs more than FHIRPath.

        Only a field of the filtered element compared with a literal is rendered
        (``url = '…'``, ``system != '…'``), combined with ``and`` / ``or`` / ``not``.
        The field is spelled against the element itself, so the same text serves the
        alias and the alias-less spelling.
        """
        comparison = self._navigation_comparison(criterion, alias)
        if comparison is not None:
            return "{} {} {}".format(*comparison)
        equivalence = self._navigation_equivalence(criterion, alias)
        if equivalence is not None:
            return equivalence
        if not isinstance(criterion, BinaryExpression):
            operator = (getattr(criterion, "operator", "") or "").strip().lower()
            if isinstance(criterion, UnaryExpression) and operator == "not":
                return self._negated_navigation_predicate(criterion.operand, alias)
            return None
        operator = (criterion.operator or "").strip().lower()
        if operator in ("and", "or"):
            left = self._filtered_navigation_predicate(criterion.left, alias)
            right = self._filtered_navigation_predicate(criterion.right, alias)
            return f"({left}) {operator} ({right})" if left and right else None
        return None

    def _navigation_equivalence(self, node: Any, alias: str) -> str | None:
        """``<field> ~ '<string>'`` / ``!~`` as a FHIRPath equivalence predicate.

        FHIR4-111 item 6. FHIR4-107 deliberately left ``~``/``!~`` unrendered, which kept
        the step-by-step lowering: a Binder Error in the alias-less spelling and the FIRST
        element's answer in the alias spelling. CQL 1.5 §Equivalent for Strings is
        case-insensitive WITH whitespace normalized (the SQL lowering is
        ``trim(regexp_replace(lower(x), '\\s+', ' '))``); FHIRPath ``~`` is case-insensitive
        but does NOT normalize whitespace. Rendering the field through the same two
        normalizations FHIRPath can express (collapse runs to one space, then trim) makes
        the two definitions agree, and the equivalence operator supplies the case folding.

        Only STRING literals are rendered: CQL's other ``~`` signatures (Quantity tolerance,
        Code/Concept) have no FHIRPath equivalent here, so those keep the previous lowering.
        """
        if not isinstance(node, BinaryExpression):
            return None
        operator = (node.operator or "").strip().lower()
        if operator not in ("~", "!~"):
            return None
        field = self._navigation_field(node.left, alias)
        literal = self._navigation_string_literal(node.right)
        if field is None or literal is None:
            field = self._navigation_field(node.right, alias)
            literal = self._navigation_string_literal(node.left)
        if field is None or literal is None:
            return None
        normalized = " ".join(literal.split())
        from ...translator.fhirpath_builder import escape_fhirpath_string_literal

        rendered_literal = f"'{escape_fhirpath_string_literal(normalized)}'"
        normalized_field = f"{field}.replaceMatches('\\\\s+', ' ').trim()"
        return f"{normalized_field} {operator} {rendered_literal}"

    def _navigation_string_literal(self, node: Any) -> str | None:
        """A string ``Literal``'s VALUE (unquoted); None for any other literal."""
        if not isinstance(node, Literal):
            return None
        kind = (getattr(node, "type", None) or "").lower()
        if isinstance(node.value, str) and kind in ("string", ""):
            return node.value
        return None

    def _negated_navigation_predicate(self, node: Any, alias: str) -> str | None:
        """``not (<criterion>)`` by negating the criterion itself.

        The negation is rewritten rather than spelled ``not(...)``: FHIRPath ``not`` is a
        function of a singleton, and inside ``where`` the engine answers nothing for it.
        """
        if isinstance(node, UnaryExpression) and (node.operator or "").strip().lower() == "not":
            return self._filtered_navigation_predicate(node.operand, alias)
        comparison = self._navigation_comparison(node, alias)
        if comparison is not None:
            field, operator, literal = comparison
            return f"{field} {'=' if operator == '!=' else '!='} {literal}"
        if isinstance(node, BinaryExpression):
            operator = (node.operator or "").strip().lower()
            if operator in ("and", "or"):
                left = self._negated_navigation_predicate(node.left, alias)
                right = self._negated_navigation_predicate(node.right, alias)
                flipped = "or" if operator == "and" else "and"
                return f"({left}) {flipped} ({right})" if left and right else None
        return None

    def _navigation_comparison(self, node: Any, alias: str) -> tuple[str, str, str] | None:
        """``<field> = <literal>`` with the literal on either side as ``(field, op, literal)``."""
        if not isinstance(node, BinaryExpression):
            return None
        operator = (node.operator or "").strip().lower()
        if operator not in ("=", "!=", "<>"):
            return None
        field = self._navigation_field(node.left, alias)
        literal = self._navigation_literal(node.right)
        if field is None or literal is None:
            field = self._navigation_field(node.right, alias)
            literal = self._navigation_literal(node.left)
        if field is None or literal is None:
            return None
        return field, "!=" if operator == "<>" else operator, literal

    def _navigation_field(self, node: Any, alias: str) -> str | None:
        """A property of the filtered element: ``url``, ``coding.code``, ``$this.url``."""
        if isinstance(node, Identifier) and not node.quoted:
            # Unqualified fields are relative to the element in FHIRPath `where`, which is
            # exactly what the alias-less CQL spelling means.
            return node.name if alias == "$this" else None
        root, segments = self._property_chain(node)
        if not isinstance(root, Identifier) or root.name != alias or not segments:
            return None
        if any(not _NAVIGATION_SEGMENT.fullmatch(segment) for segment in segments):
            return None
        return ".".join(segments)

    def _navigation_literal(self, node: Any) -> str | None:
        """A CQL literal as FHIRPath text; None for anything that is not a literal."""
        if not isinstance(node, Literal):
            return None
        value = node.value
        kind = (getattr(node, "type", None) or "").lower()
        if isinstance(value, bool) or kind == "boolean":
            return "true" if value is True or value == "true" else "false"
        if kind == "string" and isinstance(value, str):
            from ...translator.fhirpath_builder import escape_fhirpath_string_literal

            return f"'{escape_fhirpath_string_literal(value)}'"
        if isinstance(value, (int, float)) and kind in ("integer", "long", "decimal"):
            return repr(value)
        if kind == "decimal" and _NAVIGATION_NUMBER.fullmatch(str(value)):
            return str(value)
        return None

    def _filtered_navigation_list(self, node: Any) -> SQLFunctionCall | None:
        """The filtered navigation as the list-returning ``fhirpath`` UDF."""
        split = self._filtered_navigation(node)
        if split is None:
            return None
        root_sql, navigation = split
        call = SQLFunctionCall(name="fhirpath", args=[root_sql, SQLLiteral(value=navigation)])
        # FHIR4-111 item 1: the caller (a define body, `_translate_query`) must know the
        # result is the LIST of matching elements, not a row query.
        call.filtered_navigation_list = True
        return call

    def _navigation_projection_text(self, node: Any) -> str | None:
        """A ``select(…)`` projection as FHIRPath text: ``value``, ``coding.code``, ``$this``."""
        if isinstance(node, Identifier) and not node.quoted:
            if node.name == "$this":
                return "$this"
            return node.name if _NAVIGATION_SEGMENT.fullmatch(node.name) else None
        root, segments = self._property_chain(node)
        if not isinstance(root, Identifier) or not segments:
            return None
        if any(not _NAVIGATION_SEGMENT.fullmatch(segment) for segment in segments):
            return None
        return ".".join(segments)

    def _translate_filtered_navigation_property(
        self, prop: Property, boolean_context: bool
    ) -> SQLExpression | None:
        """``<filtered navigation>.a.b`` (also around ``First``/``Last``) as ONE navigation."""
        segments: list[str] = []
        node: Any = prop
        while isinstance(node, Property):
            segments.append(node.path)
            node = node.source
        segments.reverse()
        split = self._filtered_navigation(node)
        if split is None:
            return None
        root_sql, navigation = split
        call: SQLExpression = SQLFunctionCall(
            name="fhirpath_text", args=[root_sql, SQLLiteral(value=navigation)]
        )
        for index, segment in enumerate(segments):
            call = self._make_fhirpath_call(
                call, segment, boolean_context and index == len(segments) - 1
            )
        return call

    def _translate_filtered_navigation_exists(self, source: Any) -> SQLExpression | None:
        """``exists (<filtered navigation>.a.b)`` as one ``fhirpath_bool``."""
        segments: list[str] = []
        node: Any = source
        while isinstance(node, Property):
            segments.append(node.path)
            node = node.source
        segments.reverse()
        split = self._filtered_navigation(node)
        if split is None:
            return None
        root_sql, navigation = split
        if segments:
            navigation += "." + ".".join(segments)
        return SQLFunctionCall(
            name="fhirpath_bool", args=[root_sql, SQLLiteral(value=f"{navigation}.exists()")]
        )
