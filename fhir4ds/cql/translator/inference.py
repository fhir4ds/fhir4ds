"""
Inference mixin for CQLToSQLTranslator.

This module contains methods responsible for type inference, cardinality
inference, row-shape inference, topological sorting of definitions, and
resource-column detection during CQL-to-SQL translation.
The ``InferenceMixin`` class is intended to be used as a mixin with
``CQLToSQLTranslator`` and relies on attributes (``self._context``,
``self._retrieve_ctes``, etc.) initialised by the translator's ``__init__``.
"""

from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

_logger = logging.getLogger(__name__)

from ..errors import TranslationError
from ..parser.ast_nodes import (
    Definition,
    Expression,
    FunctionDefinition,
    FunctionRef,
    Library,
    MethodInvocation,
)
from ..translator.types import (
    CTEDefinition,
    SQLSelect,
)

if TYPE_CHECKING:
    from ..translator.types import SQLExpression


# Data-driven FHIR R4 primitive/complex type name → CQL/System type mapping
# (FHIR R4 modelinfo).  Used for type inference and for `is`/`as` runtime
# type checks so FHIR string-family primitives (code, id, uri, ...) satisfy
# `is String` / `is FHIR.string` per the CQL FHIR model mapping appendix.
FHIR_TYPE_TO_CQL_TYPE: Dict[str, str] = {
    "boolean": "Boolean",
    "integer": "Integer",
    "positiveInt": "Integer",
    "unsignedInt": "Integer",
    "integer64": "Long",
    "decimal": "Decimal",
    "string": "String",
    "code": "String",
    "id": "String",
    "markdown": "String",
    "oid": "String",
    "uri": "String",
    "url": "String",
    "uuid": "String",
    "canonical": "String",
    "base64Binary": "String",
    "date": "Date",
    "dateTime": "DateTime",
    "instant": "DateTime",
    "time": "Time",
    "Quantity": "Quantity",
    "Ratio": "Ratio",
    "CodeableConcept": "Concept",
    "Coding": "Code",
}


#: Element types that must keep ``List<Any>``: they have no meaningful CQL
#: definition type (``Any``/``Object``) or are structural backbone containers
#: whose list element type says nothing a consumer can use.
_UNLISTABLE_ELEMENT_TYPES = frozenset({"Any", "Object", "BackboneElement"})

#: Operator spellings of a CQL set operation (keyword and symbolic forms). Used
#: by ``_navigation_list_element_type`` to decide whether argument typing may
#: answer for a definition body.
_SET_OPERATOR_SPELLINGS = frozenset({"union", "|", "intersect", "except"})


def _bare_type_name(type_name: Any) -> str:
    """The last segment of a possibly model-qualified type name (``FHIR.HumanName`` → ``HumanName``)."""
    return str(type_name or "").strip().split(".")[-1]


def _list_element_types_match(declared: str, target: str) -> bool:
    """Whether ``declared`` (a list ELEMENT type) conforms to ``target`` for WP-34.

    Only what a LIST CAST needs to decide "is this the identity?" — the element
    types are the same after dropping a ``System.``/``FHIR.`` model qualifier
    and mapping an FHIR primitive name to its CQL type (``FHIR.string`` and
    ``String`` are the same element). A ``List<Any>`` TARGET accepts any element
    (``X as List<Any>`` is the identity for every list, exactly as
    ``_list_cast_source`` reads it), but an ``Any`` DECLARATION says nothing and
    is refused by the caller before it gets here.

    DELIBERATELY NARROWER than ``_structural_type_conforms`` (the lowering's
    arbiter): it has no subtype lattice, no ``Choice``/``Tuple``/``Vocabulary``
    special cases, and no nested List/Interval recursion. The asymmetry is safe
    in one direction only — "not unwrapped" preserves today's answer (an
    untyped classification), so a case this misses can never produce a WRONG
    ``DefinitionMeta``. Do not loosen it to make a case type; loosen it only
    with a measurement that shows the meta is truthful for it.
    """
    target_element = _bare_type_name(target)
    if target_element in ("Any", "any"):
        return True
    declared_element = _bare_type_name(declared)
    canonical = (
        FHIR_TYPE_TO_CQL_TYPE.get(declared_element, declared_element),
        FHIR_TYPE_TO_CQL_TYPE.get(target_element, target_element),
    )
    return canonical[0] == canonical[1]


def fhir_type_names_for_cql_type(cql_type: str) -> List[str]:
    """FHIR primitive type names whose values are of the given CQL type."""
    return [
        fhir_name
        for fhir_name, cql_name in FHIR_TYPE_TO_CQL_TYPE.items()
        if cql_name == cql_type
    ]


class InferenceMixin:
    """Mixin providing inference methods for CQLToSQLTranslator."""

    def _topological_sort_ast_definitions(self, library: Library) -> List[Definition]:
        """
        Sort Definition AST nodes in dependency order before translation.

        This ensures that definitions are translated in an order where
        dependencies come before dependents, preventing forward reference
        issues during translation.

        Args:
            library: The parsed CQL library AST.

        Returns:
            List of Definition AST nodes in dependency order.

        Raises:
            TranslationError: If a cyclic dependency is detected.
        """
        from collections import deque

        # Collect all definition nodes
        definitions = [
            stmt for stmt in library.statements if isinstance(stmt, Definition)
        ]

        if not definitions:
            return []

        # Build name set and mapping
        def_names = {d.name for d in definitions}
        name_to_def = {d.name: d for d in definitions}

        # Build dependency graph: name -> set of names it depends on
        dependencies: Dict[str, Set[str]] = {}
        for defn in definitions:
            deps = self._extract_definition_dependencies(
                defn.expression, def_names, _current_name=defn.name)
            dependencies[defn.name] = deps

        # Kahn's algorithm for topological sort
        # Calculate in-degree (number of dependencies each definition has)
        in_degree = {name: len(deps) for name, deps in dependencies.items()}

        # Build reverse adjacency (what depends on this)
        dependents: Dict[str, List[str]] = {name: [] for name in def_names}
        for name, deps in dependencies.items():
            for dep in deps:
                if dep in dependents:
                    dependents[dep].append(name)

        # Start with definitions that have no dependencies
        queue = deque([name for name, degree in in_degree.items() if degree == 0])
        result_names = []

        while queue:
            # Sort queue for deterministic output (convert to list, sort, convert back)
            sorted_queue = sorted(queue)
            queue = deque(sorted_queue)
            current = queue.popleft()
            result_names.append(current)

            # Reduce in-degree for dependents
            for dependent in dependents[current]:
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    queue.append(dependent)

        # Check for cycles
        if len(result_names) != len(def_names):
            remaining = def_names - set(result_names)
            raise TranslationError(
                f"Cyclic dependency detected among definitions: {remaining}"
            )

        # Return Definition objects in sorted order
        return [name_to_def[name] for name in result_names]

    def _topological_sort_definitions(
        self, library: Library, definitions: Dict[str, SQLExpression]
    ) -> List[str]:
        """
        Sort definitions in dependency order using topological sort.

        Definitions that reference other definitions must come after
        their dependencies.

        Args:
            library: The parsed CQL library AST.
            definitions: Dictionary of definition names to SQL expressions.

        Returns:
            List of definition names in dependency order.
        """
        # Build dependency graph
        dependencies: Dict[str, Set[str]] = {}
        definition_names = set(definitions.keys())

        # Collect function bodies for transitive dependency detection.
        # When a definition calls a function, we must also trace through
        # the function body to find definition references introduced by inlining.
        function_bodies: Dict[str, Expression] = {}
        for statement in library.statements:
            if isinstance(statement, FunctionDefinition) and statement.expression:
                function_bodies[statement.name] = statement.expression
        # Also collect from included libraries
        for lib_alias, lib_info in self._context.includes.items():
            if hasattr(lib_info, 'functions'):
                for fname, fdef in lib_info.functions.items():
                    if hasattr(fdef, 'expression') and fdef.expression:
                        function_bodies[fname] = fdef.expression
                        function_bodies[f"{lib_alias}.{fname}"] = fdef.expression

        # Extract dependencies from each definition's expression
        for statement in library.statements:
            if isinstance(statement, Definition):
                name = statement.name
                deps = self._extract_definition_dependencies(
                    statement.expression, definition_names,
                    function_bodies=function_bodies,
                    _current_name=name,
                )
                dependencies[name] = deps

        # Kahn's algorithm for topological sort
        # Calculate in-degree (number of definitions that depend on each)
        in_degree: Dict[str, int] = {name: 0 for name in definition_names}
        for name, deps in dependencies.items():
            for dep in deps:
                if dep in in_degree:
                    in_degree[name] += 1

        # Build reverse adjacency (what depends on this)
        dependents: Dict[str, List[str]] = {name: [] for name in definition_names}
        for name, deps in dependencies.items():
            for dep in deps:
                if dep in dependents:
                    dependents[dep].append(name)

        # Start with definitions that have no dependencies
        queue = [name for name, degree in in_degree.items() if degree == 0]
        result = []

        while queue:
            # Sort queue for deterministic output
            queue.sort()
            current = queue.pop(0)
            result.append(current)

            # Reduce in-degree for dependents
            for dependent in dependents[current]:
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    queue.append(dependent)

        # Check for cycles (should not happen with valid CQL)
        if len(result) != len(definition_names):
            # Return in declaration order as fallback
            result = []
            for statement in library.statements:
                if isinstance(statement, Definition):
                    result.append(statement.name)

        return result

    def _extract_definition_dependencies(
        self, expr: Expression, definition_names: Set[str],
        function_bodies: Optional[Dict[str, Expression]] = None,
        _visited_functions: Optional[Set[str]] = None,
        _current_name: Optional[str] = None,
    ) -> Set[str]:
        """
        Extract definition names referenced in an expression.

        Also traces through function bodies to detect transitive dependencies
        introduced by function inlining (e.g., a function that references
        a definition not directly visible in the caller's AST).

        Args:
            expr: The expression to analyze.
            definition_names: Set of all valid definition names.
            function_bodies: Map of function names to their body expressions.
            _visited_functions: Guard against infinite recursion in function bodies.
            _current_name: Name of the definition being analyzed (if any) —
                qualified ``Lib."X"`` refs matching it are excluded as
                self-dependencies (they target the included library's CTE).

        Returns:
            Set of definition names referenced in the expression.
        """
        deps = set()
        if function_bodies is None:
            function_bodies = {}
        if _visited_functions is None:
            _visited_functions = set()

        from ..parser.ast_nodes import Identifier, QualifiedIdentifier

        if isinstance(expr, Identifier):
            if expr.name in definition_names:
                deps.add(expr.name)
        elif isinstance(expr, QualifiedIdentifier):
            # Could be a qualified reference like Library.Definition
            if len(expr.parts) == 1 and expr.parts[0] in definition_names:
                deps.add(expr.parts[0])
            elif len(expr.parts) == 2 and expr.parts[1] in definition_names:
                # Library.Definition reference. A qualified reference always
                # targets the INCLUDED library's CTE ("Alias.Name"), never the
                # local definition of the same name — treating it as a local
                # dependency made a local define that shadows an included
                # definition look like a self-cycle ("Cyclic dependency
                # detected").
                if expr.parts[1] != _current_name:
                    deps.add(expr.parts[1])

        # Trace through function bodies for transitive dependencies
        if isinstance(expr, FunctionRef) and function_bodies:
            func_name = expr.name
            # Try both unqualified and qualified names
            body = function_bodies.get(func_name)
            if body is None and '.' in func_name:
                body = function_bodies.get(func_name.split('.', 1)[1])
            if body is not None and func_name not in _visited_functions:
                _visited_functions.add(func_name)
                deps.update(self._extract_definition_dependencies(
                    body, definition_names, function_bodies, _visited_functions,
                    _current_name,
                ))

        # Also trace fluent function calls (MethodInvocation)
        if isinstance(expr, MethodInvocation) and function_bodies:
            method_name = expr.method
            body = function_bodies.get(method_name)
            if body is not None and method_name not in _visited_functions:
                _visited_functions.add(method_name)
                deps.update(self._extract_definition_dependencies(
                    body, definition_names, function_bodies, _visited_functions,
                    _current_name,
                ))

        # Recursively check child expressions
        for child in self._get_child_expressions(expr):
            deps.update(self._extract_definition_dependencies(
                child, definition_names, function_bodies, _visited_functions,
                _current_name,
            ))

        return deps

    def _get_child_expressions(self, expr: Expression) -> List[Expression]:
        """
        Get child expressions from an AST node.

        Args:
            expr: The expression to get children from.

        Returns:
            List of child expressions.
        """
        children = []

        # Common attributes that may contain single Expression values
        expr_attrs = [
            'left', 'right', 'operand', 'operand_left', 'operand_right',
            'source', 'condition', 'then_expr', 'else_expr',
            'low', 'high', 'expression', 'when', 'then',
            'where',  # Query where clause
            'return_clause',  # Query return clause
            'sort',  # Query sort clause
            'aggregate',  # Query aggregate clause
            'such_that',  # WithClause such_that
            'initializer',  # AggregateExpression initializer
            'index',  # IndexerExpression index
            'count',  # Skip/TakeExpression count
            'comparand',  # CaseExpression comparand (case X when...)
        ]

        for attr in expr_attrs:
            if hasattr(expr, attr):
                value = getattr(expr, attr)
                if value is not None:
                    if isinstance(value, Expression):
                        children.append(value)
                    elif hasattr(value, 'expression'):
                        # Handle AST nodes like WhereClause, ReturnClause, SortClause
                        # that have an expression attribute but are not Expression instances
                        child_expr = getattr(value, 'expression')
                        if child_expr is not None and isinstance(child_expr, Expression):
                            children.append(child_expr)

        # Attributes that contain lists of expressions or AST nodes with expressions
        list_attrs = [
            'arguments', 'elements',  # Function arguments, list elements
            'with_clauses', 'let_clauses', 'relationships',  # Query clauses
            'case_items',  # CaseExpression items (CaseItem when/then)
        ]

        for attr in list_attrs:
            if hasattr(expr, attr):
                value = getattr(expr, attr)
                if value is not None:
                    if isinstance(value, list):
                        for item in value:
                            if isinstance(item, Expression):
                                children.append(item)
                            elif hasattr(item, "name") and hasattr(item, "type"):
                                # S23-1 dependency-order fix: the parser
                                # stores TupleElement VALUE expressions in
                                # the .type field — without this walk the
                                # topological sort misses Tuple-member
                                # define references (Tuple { x: "Other" })
                                # and emits the consumer CTE BEFORE its
                                # dependency (DuckDB: Table "Other" does
                                # not exist).
                                item_value = getattr(item, "type")
                                if item_value is not None and isinstance(item_value, Expression):
                                    children.append(item_value)
                            if hasattr(item, 'when') and hasattr(item, 'then'):
                                # CaseItem: when/then are Expressions
                                children.append(item.when)
                                children.append(item.then)
                            if hasattr(item, 'expression'):
                                # Handle AST nodes like QuerySource, WithClause, LetClause
                                child_expr = getattr(item, 'expression')
                                if isinstance(child_expr, Expression):
                                    children.append(child_expr)
                                # Also check for such_that in WithClause
                                if hasattr(item, 'such_that'):
                                    such_that = getattr(item, 'such_that')
                                    if isinstance(such_that, Expression):
                                        children.append(such_that)

        # Handle Query.source specially - can be QuerySource or list of QuerySource
        # QuerySource is an ASTNode with an expression attribute, not an Expression
        if hasattr(expr, 'source'):
            source = getattr(expr, 'source')
            if source is not None:
                if isinstance(source, Expression):
                    children.append(source)
                elif hasattr(source, 'expression'):
                    # QuerySource or similar AST node
                    child_expr = getattr(source, 'expression')
                    if isinstance(child_expr, Expression):
                        children.append(child_expr)
                elif isinstance(source, list):
                    for item in source:
                        if isinstance(item, Expression):
                            children.append(item)
                        elif hasattr(item, 'expression'):
                            child_expr = getattr(item, 'expression')
                            if isinstance(child_expr, Expression):
                                children.append(child_expr)

        return children

    def _definition_result_is_list_returning(self, result: Any) -> bool:
        """CQL-18 EXPLORER QA-004: True when a definition's translated SQL
        result is a list-returning expression (e.g. ``list_distinct`` over a
        stored-list alias reference). Combined with PATIENT_SCALAR shape and
        a List<...> CQL type, this proves the define's CTE value column
        stores a whole per-patient element list (CQL 1.5 App B §10.x).
        """
        from .expressions._utils import _is_list_returning_sql
        return _is_list_returning_sql(result)

    # ------------------------------------------------------------------
    # WP-34: the CLASSIFICATION view — a conforming list cast of a reference
    # is the reference
    # ------------------------------------------------------------------

    def _list_cast_reference(self, node: Any) -> Any:
        """The reference a CONFORMING, non-strict ``X as List<T>`` does not change, else None.

        ``as`` is a type ASSERTION, not a conversion (CQL 1.5 §"as"): when the
        reference's own declared type is a KNOWN list whose element conforms to
        ``T``, the cast's value IS the reference — ``"G" as List<String>`` over a
        ``List<String>`` define adds nothing, the list is the same list. Its
        sibling in the lowering layer
        (``expressions/_operators.py::_list_cast_source``, WP-20) takes the same
        consumer's view of the same cast for the same reason: a consumer reads
        the list either way, so it must be CLASSIFIED as the list either way.

        ``None`` — keep the cast — for a strict ``cast`` (it must still raise on
        a mismatch, so it is not the identity), for anything that is not a
        DEFINE reference, for a declared type that is not a KNOWN list
        (``List<Any>`` says nothing about the elements, so nothing can conform),
        and for a target the declaration does not conform to (``"G" as
        List<Integer>`` over a ``List<String>`` define is NULL at run time, never
        the list).

        DEFINES ONLY on purpose: a PARAMETER reference as a query source is the
        same anti-pattern ("a parameter now stands where a define used to") but a
        different mechanism, owned by its own card (WP-32/WP-33). Widening this
        rule to parameters would claim behaviour those cards have to measure.

        An inline NAVIGATION is not claimed either: it has no declared type, and
        its own schema answer already exists (``_navigation_list_element_type``,
        FHIR4-89).
        """
        from ..parser.ast_nodes import (
            BinaryExpression as _Binary,
            Identifier as _Identifier,
            ListTypeSpecifier as _ListTypeSpecifier,
            NamedTypeSpecifier as _NamedTypeSpecifier,
        )

        if not (
            isinstance(node, _Binary)
            and str(getattr(node, "operator", "") or "") == "as"
            and not getattr(node, "strict", False)
        ):
            return None
        if not isinstance(node.right, _ListTypeSpecifier):
            return None
        # Only a NAMED element type can be compared with a declared one. A
        # nested List/Interval/Choice/Tuple target has no established
        # definition-type spelling here, so it keeps today's answer.
        element_spec = getattr(node.right, "element_type", None)
        if not isinstance(element_spec, _NamedTypeSpecifier):
            return None
        target_element = getattr(element_spec, "name", None)
        if not target_element:
            return None
        # A DEFINE reference (a parameter is a different mechanism, WP-32/WP-33;
        # an inline navigation has no declared type).
        reference = node.left
        if not isinstance(reference, _Identifier):
            return None
        if not self._is_definition_reference(reference):
            return None
        declared = str(self._infer_cql_type(reference))
        if not (declared.startswith("List<") and declared.endswith(">")):
            return None
        declared_element = declared[len("List<") : -1].strip()
        if _bare_type_name(declared_element) in ("", "Any", "any"):
            return None
        if not _list_element_types_match(declared_element, target_element):
            return None
        return reference

    def _is_definition_reference(self, reference: Any) -> bool:
        """Whether an ``Identifier`` names a DEFINITION (not a parameter) in this library.

        ``definition_meta`` is populated in declaration order, so a reference to
        a LATER define is answered from the notation the translator already keeps
        for forward references (``_definition_ast``). A parameter is a name in
        ``context.parameters`` and is deliberately NOT a definition here.
        """
        name = str(getattr(reference, "name", "") or "")
        if not name:
            return False
        if name in (getattr(self._context, "definition_meta", None) or {}):
            return True
        return self._definition_ast(name) is not None

    def _classification_view(self, ast_node: Any) -> Any:
        """The AST to CLASSIFY: ``ast_node``, or a copy with a conforming list cast unwrapped.

        WP-34. A query whose single source is ``("G" as List<String>)`` — the
        identity on a ``List<String>`` define — was classified by that SOURCE
        node: ``_infer_row_shape`` could not type the cast (``UNKNOWN``),
        ``type_map.infer_cql_type_compat`` could not either (``List<Any>``), and
        every downstream consumer that consults ``DefinitionMeta`` then behaved
        differently for the cast spelling than for the identical bare one
        (``from "G" Y return Y`` is ``PATIENT_MULTI_VALUE`` / ``List<String>``).

        This returns the AST a CLASSIFIER should read, with that one cast
        replaced by the reference it does not change. It is a SHALLOW copy of
        the query nodes on the path — the expression that is emitted (and hence
        the value) is untouched: ``definition.expression`` is never mutated, so
        the cast stays in the lowered SQL. Callers pass the result to
        ``_infer_row_shape`` / ``_infer_cql_type`` ONLY.
        """
        from ..parser.ast_nodes import Query as _Query
        from .expressions._query import QueryMixin

        if not isinstance(ast_node, _Query):
            return ast_node
        # The parser wraps a `from`-led body in a TRANSPARENT outer query whose
        # sole source expression is the query carrying the clauses (FHIR4-115),
        # so the cast is the INNER query's source. Descend exactly that wrapper.
        wrapper = QueryMixin._is_transparent_query_wrapper(ast_node)
        node = ast_node.source.expression if wrapper else ast_node
        if not isinstance(node, _Query):
            return ast_node
        source = node.source
        if isinstance(source, (list, tuple)):
            return ast_node
        expression = getattr(source, "expression", None)
        reference = self._list_cast_reference(expression)
        if reference is None:
            return ast_node
        view = copy.copy(node)
        view.source = copy.copy(source)
        view.source.expression = reference
        if not wrapper:
            return view
        outer = copy.copy(ast_node)
        outer.source = copy.copy(ast_node.source)
        outer.source.expression = view
        return outer

    @staticmethod
    def _is_empty_test(ast_node: Any) -> bool:
        """True for the three spellings of the CQL 1.5 §Empty operator."""
        from ..parser.ast_nodes import FunctionRef, MethodInvocation, UnaryExpression

        if isinstance(ast_node, UnaryExpression):
            return str(ast_node.operator).lower() in ("is empty", "is not empty")
        if isinstance(ast_node, FunctionRef):
            return str(ast_node.name or "").lower() == "empty"
        return isinstance(ast_node, MethodInvocation) and str(
            ast_node.method or ""
        ).lower() == "empty"

    def _navigation_lowers_as_retrieve_query(self, source: Any) -> bool:
        """True when a navigation over ``source`` is lowered as a simple query returning the
        property (AMUX-275 #2): ``source`` is such a query, or a call to a function whose
        BODY is one (the lowered form substitutes the argument; the shape is the body's)."""
        from .expressions._utils import simple_retrieve_query
        from ..parser.ast_nodes import Query

        if isinstance(source, Query):
            inner = getattr(getattr(source, "source", None), "expression", None)
            if isinstance(inner, Query):
                source = inner
            return simple_retrieve_query(source) is not None
        from ..parser.ast_nodes import Query as _Query, Retrieve as _Retrieve

        name, argument = None, None
        if isinstance(source, FunctionRef):
            name = source.name.rsplit(".", 1)[-1]
            argument = source.arguments[0] if source.arguments else None
        elif isinstance(source, MethodInvocation):
            name, argument = source.method, source.source
        # The same conditions the lowering has: the argument is a retrieve or a query (a
        # define identifier is not navigated), and the call is not overloaded (the lowering
        # resolves overloads by argument type; picking one body here could disagree).
        if (
            not name
            or getattr(self, "_context", None) is None
            or not isinstance(argument, (_Query, _Retrieve))
            or len(getattr(self._context, "function_overloads", {}).get(name, []) or []) > 1
        ):
            return False
        body = None
        func_info = self._context.get_function(name)
        if func_info is not None:
            body = getattr(func_info, "expression", None)
        else:
            for lib_info in (getattr(self._context, "includes", None) or {}).values():
                candidate = (getattr(lib_info, "functions", None) or {}).get(name)
                if candidate is not None:
                    body = getattr(candidate, "expression", None)
                    break
        return simple_retrieve_query(body, require_retrieve=False) is not None

    def _infer_row_shape(self, ast_node: Any, _visited: set | None = None) -> "RowShape":
        """
        Infer the row shape of an expression from its AST.

        Determines what an expression produces in terms of rows per patient:
        - PATIENT_SCALAR: Exactly 1 row per patient (boolean, number, string)
        - RESOURCE_ROWS: Many rows per patient (one per resource)
        - UNKNOWN: Forward reference or complex expression

        Args:
            ast_node: The AST node to analyze.
            _visited: Set of definition names already visited (cycle guard).

        Returns:
            RowShape enum value indicating the row shape.
        """
        from ..translator.context import RowShape
        from ..parser.ast_nodes import (
            Retrieve, ExistsExpression, FirstExpression, LastExpression,
            SingletonExpression, FunctionRef, Property, BinaryExpression,
            ConditionalExpression, UnaryExpression, Identifier, Query,
            MethodInvocation, QualifiedIdentifier, Literal, Interval,
            ListExpression, DistinctExpression,
        )

        if ast_node is None:
            return RowShape.UNKNOWN

        if _visited is None:
            _visited = set()

        # Literal values (true, false, 42, 'hello') are patient-independent scalars
        if isinstance(ast_node, Literal):
            return RowShape.PATIENT_SCALAR

        # Interval expressions are scalar values (one interval per patient)
        if isinstance(ast_node, Interval):
            return RowShape.PATIENT_SCALAR

        # CQL list literals are scalar collection values: one list per patient.
        if isinstance(ast_node, ListExpression):
            return RowShape.PATIENT_SCALAR

        # Retrieve always produces RESOURCE_ROWS
        if isinstance(ast_node, Retrieve):
            return RowShape.RESOURCE_ROWS

        # Existence check produces scalar boolean
        if isinstance(ast_node, ExistsExpression):
            return RowShape.PATIENT_SCALAR

        # CQL 1.5 §Empty (`empty(X)`, `X.empty()`, `X is [not] empty`) is a
        # per-patient Boolean whatever its source: a method call over a
        # multi-row source must not inherit the source's row shape.
        if self._is_empty_test(ast_node):
            return RowShape.PATIENT_SCALAR

        if isinstance(ast_node, DistinctExpression):
            source_shape = self._infer_row_shape(ast_node.source, _visited)
            if source_shape == RowShape.PATIENT_SCALAR:
                return RowShape.PATIENT_SCALAR
            return source_shape

        # First/Last/singleton produce scalar (single resource or value)
        if isinstance(ast_node, (FirstExpression, LastExpression, SingletonExpression)):
            return RowShape.PATIENT_SCALAR

        # Aggregate functions produce scalar
        if isinstance(ast_node, FunctionRef):
            func_name = ast_node.name.lower() if hasattr(ast_node, 'name') else ''
            if func_name in ('count', 'sum', 'avg', 'min', 'max', 'allaretrue',
                            'anyistrue', 'allarefalse', 'anyisfalse'):
                return RowShape.PATIENT_SCALAR
            # First/Last/Singleton functions produce scalar (single value)
            if func_name in ('first', 'last', 'singleton', 'singletonfrom'):
                return RowShape.PATIENT_SCALAR
            if func_name in ('flatten', 'distinct'):
                return RowShape.PATIENT_SCALAR
            # CQL 2.0 list-subsetting functions store ONE row per patient
            # whose value is the sub-list (d3-EXPLORER QA-D3E-002).
            if func_name in ('head', 'tail', 'skip', 'take', 'slice'):
                return RowShape.PATIENT_SCALAR
            # Constructor functions that produce scalar values
            if func_name in ('datetime', 'date', 'time', 'now', 'today', 'timeofdayvalue',
                            'tointeger', 'todecimal', 'tostring', 'toboolean',
                            'tolong', 'todate', 'todatetime', 'totime',
                            'toquantity', 'toratio', 'toconcept',
                            'abs', 'ceiling', 'floor', 'truncate', 'round',
                            'length', 'indexof', 'substring', 'lower', 'upper',
                            'combine', 'concatenate'):
                return RowShape.PATIENT_SCALAR
            # distinct(X) preserves shape of argument
            if func_name == 'distinct' and ast_node.arguments:
                return self._infer_row_shape(ast_node.arguments[0], _visited)

        # MethodInvocation:
        # 1. Library-qualified call (`Helper.SimpleObs()`) — infer from the
        #    included function's body rather than the library alias `Helper`.
        # 2. Fluent function call (`.isProcedurePerformed()`, `.first(1)`, `.nth(1)`):
        #    inherit source shape by default, EXCEPT when a library-defined fluent
        #    function selects a single element (IndexerExpression / First / Last /
        #    SingletonExpression body) or built-in `.first()`/`.last()`/`singletonFrom()`
        #    (WP-59 Item 4: `(from {5,6,7} N return N).first(1)` is a scalar, not a
        #    multi-row list that wraps `6` into `[6]`).
        if isinstance(ast_node, MethodInvocation):
            from ..parser.ast_nodes import (
                IndexerExpression as _IdxExpr,
                SingletonExpression as _SingExpr,
                UnaryExpression,
            )
            from .expressions._utils import (
                identifier_binds_a_query_alias,
                names_library_definition,
            )

            method_lower = (getattr(ast_node, "method", "") or "").lower()
            src = ast_node.source
            if (
                isinstance(src, Identifier)
                and src.name in (getattr(self._context, "includes", None) or {})
                and not identifier_binds_a_query_alias(self._context, src)
                and not names_library_definition(self._context, src.name)
            ):
                lib_info = self._context.includes.get(src.name)
                lib_func = (
                    lib_info.functions.get(ast_node.method)
                    if lib_info is not None and hasattr(lib_info, "functions")
                    else None
                )
                if lib_func is not None and getattr(lib_func, "expression", None) is not None:
                    visit_key = f"__inc_fn__:{src.name}.{ast_node.method}"
                    if visit_key not in _visited:
                        _visited.add(visit_key)
                        return self._infer_row_shape(lib_func.expression, _visited)
            else:
                # Check library-defined fluent function whose body selects a single
                # element (e.g. `define fluent function first(xs List<Integer>, n Integer): xs[n]`).
                func_info = self._context.get_function(ast_node.method)
                if func_info is None and hasattr(self._context, "includes"):
                    for _lib_info in self._context.includes.values():
                        if ast_node.method in getattr(_lib_info, "functions", {}):
                            func_info = _lib_info.functions[ast_node.method]
                            break
                if func_info is not None:
                    fn_body = getattr(func_info, "expression", None)
                    if (
                        isinstance(fn_body, (_IdxExpr, FirstExpression, LastExpression, _SingExpr))
                        or (
                            isinstance(fn_body, UnaryExpression)
                            and str(getattr(fn_body, "operator", "")).lower() == "singleton from"
                        )
                    ):
                        return RowShape.PATIENT_SCALAR
                elif method_lower in ("first", "last", "singletonfrom") and not getattr(
                    ast_node, "arguments", None
                ):
                    return RowShape.PATIENT_SCALAR
            return self._infer_row_shape(ast_node.source, _visited)

        # Property access on RESOURCE_ROWS produces PATIENT_MULTI_VALUE (projection)
        if isinstance(ast_node, Property):
            # Library-qualified definition references like CQMCommon."Inpatient Encounter"
            # are parsed as Property(source=Identifier("CQMCommon"), path="Inpatient Encounter").
            # Resolve using the prefixed name in definition_meta.
            if isinstance(ast_node.source, Identifier) and ast_node.path:
                prefixed = f"{ast_node.source.name}.{ast_node.path}"
                meta = self._context.definition_meta.get(prefixed)
                if meta:
                    return meta.shape
                if hasattr(self._context, 'expression_definitions'):
                    ast_def = self._context.expression_definitions.get(prefixed)
                    if ast_def is not None:
                        if prefixed in _visited:
                            return RowShape.UNKNOWN
                        _visited.add(prefixed)
                        return self._infer_row_shape(ast_def, _visited)
            # AMUX-275 #2: a navigation over a simple retrieve query (inline, or the
            # body of a function) is lowered as that query returning the property — a
            # per-patient list, whatever the call node's own shape.
            if self._navigation_lowers_as_retrieve_query(ast_node.source):
                return RowShape.PATIENT_MULTI_VALUE
            source_shape = self._infer_row_shape(ast_node.source, _visited)
            if source_shape == RowShape.RESOURCE_ROWS:
                return RowShape.PATIENT_MULTI_VALUE
            return source_shape

        # Binary expressions
        if isinstance(ast_node, BinaryExpression):
            op = getattr(ast_node, 'operator', '').lower()

            # Comparison and temporal operators produce scalar boolean
            if op in ('=', '!=', '<>', '<', '>', '<=', '>=',
                      'and', 'or', 'xor', 'implies',
                      'on or before', 'on or after', 'before', 'after',
                      'starts', 'ends', 'during', 'overlaps', 'in',
                      '~', '!~', 'equivalent', 'not equivalent',
                      'same or before', 'same or after',
                      'includes', 'included in',
                      'properly includes', 'properly included in',
                      'meets', 'meets before', 'meets after',
                      'contains', 'precision of'):
                return RowShape.PATIENT_SCALAR
            # Precision-qualified same operators: "same or before month of", etc.
            if op.startswith('same '):
                return RowShape.PATIENT_SCALAR

            # Set operations: shape depends on operand shapes
            if op in ('union', 'intersect', 'except'):
                left_shape = self._infer_row_shape(ast_node.left, _visited)
                right_shape = self._infer_row_shape(ast_node.right, _visited)
                # If either side is RESOURCE_ROWS, result is RESOURCE_ROWS
                if left_shape == RowShape.RESOURCE_ROWS or right_shape == RowShape.RESOURCE_ROWS:
                    return RowShape.RESOURCE_ROWS
                # If either side is PATIENT_MULTI_VALUE, result is PATIENT_MULTI_VALUE
                if left_shape == RowShape.PATIENT_MULTI_VALUE or right_shape == RowShape.PATIENT_MULTI_VALUE:
                    return RowShape.PATIENT_MULTI_VALUE
                # Scalar CQL list set operators produce a scalar list value.
                left_type = self._infer_cql_type(ast_node.left)
                right_type = self._infer_cql_type(ast_node.right)
                if left_type.startswith("List<") or right_type.startswith("List<"):
                    return RowShape.PATIENT_SCALAR
                return RowShape.RESOURCE_ROWS

            if op in ('+', '-', '*', '/', 'div', 'mod'):
                return RowShape.PATIENT_SCALAR

        # Conditional: if either branch is RESOURCE_ROWS, result is RESOURCE_ROWS
        if isinstance(ast_node, ConditionalExpression):
            then_shape = self._infer_row_shape(ast_node.then_expr, _visited)
            else_shape = self._infer_row_shape(ast_node.else_expr, _visited)
            if then_shape == RowShape.RESOURCE_ROWS or else_shape == RowShape.RESOURCE_ROWS:
                return RowShape.RESOURCE_ROWS
            return RowShape.PATIENT_SCALAR

        # Unary NOT produces scalar boolean
        if isinstance(ast_node, UnaryExpression):
            op = getattr(ast_node, 'operator', '').lower()
            if op in ('not', 'is null', 'is not null'):
                return RowShape.PATIENT_SCALAR

        # Check if it's an identifier referencing a known definition
        if isinstance(ast_node, Identifier):
            meta = self._context.definition_meta.get(ast_node.name)
            if meta:
                return meta.shape
            if hasattr(self._context, 'expression_definitions'):
                ast_def = self._context.expression_definitions.get(ast_node.name)
                if ast_def is not None:
                    if ast_node.name in _visited:
                        return RowShape.UNKNOWN
                    _visited.add(ast_node.name)
                    return self._infer_row_shape(ast_def, _visited)

        # Library-qualified reference (e.g., CQMCommon."Inpatient Encounter")
        if isinstance(ast_node, QualifiedIdentifier) and ast_node.parts:
            prefixed_name = ".".join(ast_node.parts)
            meta = self._context.definition_meta.get(prefixed_name)
            if meta:
                return meta.shape
            # Try without prefix (first part is library alias)
            if len(ast_node.parts) >= 2:
                short_name = ".".join(ast_node.parts[1:])
                meta = self._context.definition_meta.get(short_name)
                if meta:
                    return meta.shape
            if hasattr(self._context, 'expression_definitions'):
                ast_def = self._context.expression_definitions.get(prefixed_name)
                if ast_def is not None:
                    if prefixed_name in _visited:
                        return RowShape.UNKNOWN
                    _visited.add(prefixed_name)
                    return self._infer_row_shape(ast_def, _visited)

        # Query with return clause: shape depends on what's returned
        # Query without return clause inherits shape from source
        if isinstance(ast_node, Query):
            # Iteration 8 QA-013: an aggregate clause folds the source
            # rows into ONE value per patient (CQL 1.5 §19.27) — scalar
            # shape, regardless of the source's rows shape.
            if getattr(ast_node, "aggregate", None) is not None:
                return RowShape.PATIENT_SCALAR
            if ast_node.return_clause:
                from ..parser.ast_nodes import TupleExpression
                ret_expr = ast_node.return_clause.expression
                if isinstance(ret_expr, TupleExpression):
                    # Tuple returns produce multi-field rows that downstream
                    # code accesses with fhirpath_text(resource, 'field').
                    # Classify as RESOURCE_ROWS so the CTE stores
                    # (patient_id, resource) with JSON data.
                    return RowShape.RESOURCE_ROWS
                if isinstance(ret_expr, Identifier):
                    sources = ast_node.source if isinstance(ast_node.source, list) else [ast_node.source]
                    for source in sources:
                        if hasattr(source, "alias") and source.alias == ret_expr.name:
                            source_expr = getattr(source, "expression", source)
                            source_shape = self._infer_row_shape(source_expr, _visited)
                            if source_shape in (
                                RowShape.RESOURCE_ROWS,
                                RowShape.PATIENT_MULTI_VALUE,
                            ):
                                return source_shape
                            # FHIR4-92: a LIST source binds its alias to ONE ELEMENT at a
                            # time (CQL 1.5 §Query), so `return <alias>` is one row per
                            # ELEMENT. Inheriting the list's own "one list per patient"
                            # shape sent the element rows into cte_manager's SCALAR path,
                            # whose value column is a single-row subquery — a `List<T>`
                            # define that could only ever hold one element (and raised
                            # "More than one row returned by a subquery" for any list with
                            # more than one).
                            if self._query_source_contributes_elements(source_expr, _visited):
                                return RowShape.PATIENT_MULTI_VALUE
                            return source_shape
                if self._query_return_expr_is_resource(ast_node, ret_expr, _visited):
                    return RowShape.RESOURCE_ROWS
                return RowShape.PATIENT_MULTI_VALUE
            # Without return clause, shape comes from source
            if ast_node.source:
                if isinstance(ast_node.source, list) and ast_node.source:
                    return self._infer_row_shape(ast_node.source[0].expression, _visited)
                elif hasattr(ast_node.source, 'expression'):
                    return self._infer_row_shape(ast_node.source.expression, _visited)
            return RowShape.RESOURCE_ROWS  # Default for queries

        # Default: unknown
        return RowShape.UNKNOWN

    def _cte_has_resource_column(self, cte: CTEDefinition) -> bool:
        """
        Check if CTE includes a resource column.

        Args:
            cte: The CTE definition to check.

        Returns:
            True if the CTE includes a 'resource' column, False otherwise.
        """
        if hasattr(cte, 'columns') and cte.columns:
            return 'resource' in [c.lower() for c in cte.columns]
        # Check query AST for resource column
        from ..translator import ast_utils
        if hasattr(cte, 'query') and isinstance(cte.query, SQLSelect):
            return ast_utils.select_has_column(cte.query, "resource")
        return False

    def _cte_has_resource_column_ast(self, ast) -> bool:
        """
        Check if an AST expression includes a resource column by walking the AST.

        This is used during Phase 1 translation when to_sql() cannot be called
        because placeholders haven't been resolved yet.

        Args:
            ast: The SQL AST to check.

        Returns:
            True if the AST includes a 'resource' column reference.
        """
        from ..translator.types import (
            SQLSelect, SQLAlias, SQLIdentifier, SQLFunctionCall,
            SQLBinaryOp, SQLCase, SQLSubquery, SQLUnion, SQLCast,
            SQLLambda, SQLList, SQLArray, SQLJoin
        )
        from ..translator.placeholder import RetrievePlaceholder

        if ast is None:
            return False

        # RetrievePlaceholder always produces a resource column
        if isinstance(ast, RetrievePlaceholder):
            return True

        # DeferredTemplateSubstitution wraps a retrieve — resource column present
        if hasattr(ast, '_resource_expr'):
            return True

        # Check if this is an identifier named 'resource'
        if isinstance(ast, SQLIdentifier):
            if ast.name.lower() == 'resource':
                return True
            # Check for column references like "table.resource"
            if '.' in ast.name and ast.name.lower().endswith('.resource'):
                return True
            return False

        # Check SQLAlias for resource column
        if isinstance(ast, SQLAlias):
            if ast.alias and ast.alias.lower() == 'resource':
                return True
            return self._cte_has_resource_column_ast(ast.expr)

        # Check SQLSelect columns
        if isinstance(ast, SQLSelect):
            for col in ast.columns:
                if isinstance(col, tuple):
                    # (expr, alias) tuple
                    if col[1] and col[1].lower() == 'resource':
                        return True
                    if self._cte_has_resource_column_ast(col[0]):
                        return True
                elif isinstance(col, SQLAlias):
                    if col.alias and col.alias.lower() == 'resource':
                        return True
                    if self._cte_has_resource_column_ast(col.expr):
                        return True
                elif self._cte_has_resource_column_ast(col):
                    return True
            # Check from_clause, joins, etc.
            if ast.from_clause and self._cte_has_resource_column_ast(ast.from_clause):
                return True
            if ast.joins:
                for join in ast.joins:
                    if self._cte_has_resource_column_ast(join):
                        return True
            if ast.where and self._cte_has_resource_column_ast(ast.where):
                return True
            return False

        # Check SQLFunctionCall arguments
        if isinstance(ast, SQLFunctionCall):
            for arg in ast.args:
                if self._cte_has_resource_column_ast(arg):
                    return True
            return False

        # Check SQLBinaryOp
        if isinstance(ast, SQLBinaryOp):
            return (self._cte_has_resource_column_ast(ast.left) or
                    self._cte_has_resource_column_ast(ast.right))

        # Check SQLCase
        if isinstance(ast, SQLCase):
            for cond, result in ast.when_clauses:
                if self._cte_has_resource_column_ast(cond) or self._cte_has_resource_column_ast(result):
                    return True
            if ast.else_clause and self._cte_has_resource_column_ast(ast.else_clause):
                return True
            return False

        # Check SQLSubquery
        if isinstance(ast, SQLSubquery):
            return self._cte_has_resource_column_ast(ast.query)

        # Check SQLUnion
        if isinstance(ast, SQLUnion):
            for op in ast.operands:
                if self._cte_has_resource_column_ast(op):
                    return True
            return False

        # Check SQLCast
        if isinstance(ast, SQLCast):
            return self._cte_has_resource_column_ast(ast.expression)

        # Check SQLLambda
        if isinstance(ast, SQLLambda):
            return self._cte_has_resource_column_ast(ast.body)

        # Check SQLList
        if isinstance(ast, SQLList):
            for item in ast.items:
                if self._cte_has_resource_column_ast(item):
                    return True
            return False

        # Check SQLArray
        if isinstance(ast, SQLArray):
            for elem in ast.elements:
                if self._cte_has_resource_column_ast(elem):
                    return True
            return False

        # Check SQLJoin
        if isinstance(ast, SQLJoin):
            if self._cte_has_resource_column_ast(ast.table):
                return True
            if ast.on_condition and self._cte_has_resource_column_ast(ast.on_condition):
                return True
            return False

        return False

    def _detect_quantity_fields(self, ast_node) -> Optional[set]:
        """Detect tuple field names that carry Quantity values.

        Inspects return clauses with ``TupleExpression`` and checks each
        element's expression for ``as Quantity`` casts (directly or through
        let-clause aliases).  Returns a set of field names, or ``None``
        if the definition doesn't have a Tuple return clause.
        """
        from ..parser.ast_nodes import (
            Query, TupleExpression, BinaryExpression,
            Identifier, NamedTypeSpecifier, Quantity as QuantityLiteral,
        )
        if not isinstance(ast_node, Query):
            return None
        if not ast_node.return_clause:
            return None
        ret_expr = ast_node.return_clause.expression
        if not isinstance(ret_expr, TupleExpression):
            return None
        # Build let-clause lookup for this query
        let_map: dict = {}
        for lc in (ast_node.let_clauses or []):
            if hasattr(lc, 'alias') and hasattr(lc, 'expression'):
                let_map[lc.alias] = lc.expression
        qty_fields: set = set()
        for elem in ret_expr.elements:
            name = elem.name if hasattr(elem, 'name') else None
            # TupleElement uses .type for the value expression
            expr = elem.type if hasattr(elem, 'type') else None
            if not name or not expr:
                continue
            if self._is_quantity_ast_expr(expr, let_map):
                qty_fields.add(name)
        return qty_fields if qty_fields else None

    @staticmethod
    def _property_chain_parts(ast_node: Any) -> tuple[Optional[str], list[str]]:
        """Return the root identifier and property path parts for a chain."""
        from ..parser.ast_nodes import Identifier, Property

        parts: list[str] = []
        current = ast_node
        while isinstance(current, Property):
            parts.append(current.path)
            current = current.source
        if isinstance(current, Identifier):
            parts.reverse()
            return current.name, parts
        return None, []

    @staticmethod
    def _fhir_type_to_cql_type(fhir_type: Optional[str]) -> Optional[str]:
        if not fhir_type:
            return None
        return FHIR_TYPE_TO_CQL_TYPE.get(fhir_type)

    def _infer_fhir_property_type(self, resource_type: str, path: str) -> Optional[str]:
        """Infer CQL type for a FHIR property path from schema metadata."""
        schema = getattr(self._context, "fhir_schema", None)
        if schema is None:
            return None
        cql_type = self._fhir_type_to_cql_type(schema.get_element_type(resource_type, path))
        if cql_type is not None:
            return cql_type

        if "." not in path:
            return None
        head, tail = path.split(".", 1)
        if schema.get_element_type(resource_type, head) == "Quantity":
            return {
                "value": "Decimal",
                "unit": "String",
                "system": "String",
                "code": "String",
                "comparator": "String",
            }.get(tail)
        return None

    def _infer_query_return_property_type(self, query: Any, return_expr: Any) -> Optional[str]:
        """Infer property return type for simple aliased FHIR retrieve queries."""
        from ..parser.ast_nodes import QuerySource, Retrieve

        sources = query.source
        if not isinstance(sources, list):
            sources = [sources]
        alias_resource_types: dict[str, str] = {}
        for source in sources:
            if (
                isinstance(source, QuerySource)
                and source.alias
                and isinstance(source.expression, Retrieve)
            ):
                alias_resource_types[source.alias] = source.expression.type

        root_name, path_parts = self._property_chain_parts(return_expr)
        if not root_name or not path_parts:
            return None
        resource_type = alias_resource_types.get(root_name)
        if not resource_type:
            return None
        return self._infer_fhir_property_type(resource_type, ".".join(path_parts))

    def _is_fhir_resource_type(self, cql_type: Optional[str]) -> bool:
        """Return True when a CQL type name denotes a FHIR resource/profile."""
        if not cql_type:
            return False
        type_name = str(cql_type).strip()
        if type_name.startswith("List<") and type_name.endswith(">"):
            type_name = type_name[len("List<"):-1].strip()
        bare = type_name.split(".")[-1] if "." in type_name else type_name
        if bare == "Resource":
            return True

        registry = getattr(self._context, "profile_registry", None)
        if registry is not None and registry.resolve_named_profile(bare) is not None:
            return True

        schema = getattr(self._context, "fhir_schema", None)
        return bool(schema is not None and bare in getattr(schema, "resources", {}))

    def _definition_ast(self, name: str) -> Any:
        cql_asts = getattr(self._context, "_definition_cql_asts", {})
        ast_node = cql_asts.get(name)
        if ast_node is not None:
            return ast_node
        expr_defs = getattr(self._context, "expression_definitions", {})
        ast_def = expr_defs.get(name)
        if ast_def is None:
            return None
        return ast_def.expression if hasattr(ast_def, "expression") else ast_def

    def _query_alias_sources(self, query: Any) -> dict[str, Any]:
        from ..parser.ast_nodes import QuerySource

        sources = query.source if isinstance(query.source, list) else [query.source]
        alias_sources: dict[str, Any] = {}
        for source in sources:
            if isinstance(source, QuerySource) and source.alias:
                alias_sources[source.alias] = source.expression
        return alias_sources

    def _query_source_contributes_elements(
        self, source_expr: Any, _visited: set | None = None
    ) -> bool:
        """True when a query source is a LIST whose alias names one ELEMENT at a time.

        CQL 1.5 §Query binds a source alias to each ELEMENT of the source collection, so
        ``return <alias>`` over a list source is ONE ROW PER ELEMENT — not the source's own
        "one list value per patient" shape (FHIR4-92).

        The discriminators are the ones the rest of the translator already uses: a list
        LITERAL, or a define whose ``DefinitionMeta.stores_list_value`` is set (CQL-18
        doctrine — never decide this from ``List<`` typing or from SQL text). A RETRIEVE and
        a ``PATIENT_MULTI_VALUE`` define are rows already and are handled by the caller; a
        plain scalar source genuinely contributes ONE value and is left alone.
        """
        from ..parser.ast_nodes import (
            FunctionRef as _FunctionRef,
            Identifier as _Identifier,
            ListExpression as _ListExpression,
            Property as _Property,
            QualifiedIdentifier as _QualifiedIdentifier,
        )

        if isinstance(source_expr, _ListExpression):
            return True

        # QA-D03-009 (v0.0.30): `ToChars(String)` returns `List<String>`, so
        # `from ToChars('aba') ch where ch = 'a' return all ch` iterates its
        # character elements one per row (not a single scalar row).
        if (
            isinstance(source_expr, _FunctionRef)
            and (source_expr.name or "").lower() == "tochars"
        ):
            return True

        # FHIR4-128: a reference to a list-typed PARAMETER is a LIST VALUE, the same
        # shape a list literal is. It is not a define, so it has no
        # ``DefinitionMeta.stores_list_value`` to ask — the DECLARED type answers, and
        # it is the same answer the expression layer uses to bind the alias to an
        # ELEMENT. Without it the query's shape stayed UNKNOWN, so
        # ``from "P" X where ... return X`` was wrapped as a per-patient SCALAR and a
        # multi-element list raised "More than one row returned by a subquery".
        if (
            isinstance(source_expr, _Identifier)
            and self._context.is_list_typed_parameter(source_expr.name)
        ):
            return True

        names: list[str] = []
        if isinstance(source_expr, _Identifier):
            names.append(source_expr.name)
        elif isinstance(source_expr, _QualifiedIdentifier) and source_expr.parts:
            names.append(".".join(source_expr.parts))
            names.append(source_expr.parts[-1])
        elif (
            isinstance(source_expr, _Property)
            and isinstance(source_expr.source, _Identifier)
            and source_expr.path
        ):
            # Library-qualified definition reference: CQMCommon."Some Def"
            names.append(f"{source_expr.source.name}.{source_expr.path}")

        if not names:
            return False

        _seen = set(_visited) if _visited else set()
        for name in names:
            meta = self._context.definition_meta.get(name)
            if meta is not None:
                return bool(getattr(meta, "stores_list_value", False))
            # Forward reference: decide from the definition's own AST.
            if name in _seen:
                return False
            _seen.add(name)
            ast_def = self._definition_ast(name)
            if ast_def is not None and self._query_source_contributes_elements(
                ast_def, _seen
            ):
                return True
        return False

    def _definition_tuple_field_type(
        self,
        definition_name: str,
        field_name: str,
        visited: Set[str],
    ) -> Optional[str]:
        """Infer the type of a tuple field returned by a named definition."""
        from ..parser.ast_nodes import FunctionRef, Identifier, Query, TupleExpression

        key = f"{definition_name}.{field_name}"
        if key in visited:
            return None
        visited.add(key)

        ast_node = self._definition_ast(definition_name)
        if ast_node is None:
            return None

        if isinstance(ast_node, Identifier):
            return self._definition_tuple_field_type(ast_node.name, field_name, visited)

        if isinstance(ast_node, FunctionRef) and ast_node.name.lower() in ("first", "last"):
            args = getattr(ast_node, "arguments", []) or []
            if args:
                ast_node = args[0]

        if not isinstance(ast_node, Query) or ast_node.return_clause is None:
            return None

        ret_expr = ast_node.return_clause.expression
        if not isinstance(ret_expr, TupleExpression):
            return None

        alias_sources = self._query_alias_sources(ast_node)
        for element in ret_expr.elements:
            if getattr(element, "name", None) != field_name:
                continue
            field_expr = getattr(element, "type", None)
            return self._infer_expr_type_in_query(field_expr, alias_sources, visited)
        return None

    def _infer_expr_type_in_query(
        self,
        expr: Any,
        alias_sources: dict[str, Any],
        visited: Set[str],
    ) -> str:
        """Infer a CQL type for an expression with query aliases in scope."""
        from ..parser.ast_nodes import Identifier, Property, Retrieve

        if isinstance(expr, Retrieve):
            return getattr(expr, "type", "Resource") or "Resource"

        if isinstance(expr, Identifier):
            source_expr = alias_sources.get(expr.name)
            if source_expr is not None:
                return self._infer_expr_type_in_query(source_expr, {}, visited)
            meta = self._context.definition_meta.get(expr.name)
            if meta and meta.cql_type and meta.cql_type != "Any":
                return meta.cql_type
            if expr.name not in visited:
                ast_node = self._definition_ast(expr.name)
                if ast_node is not None:
                    visited.add(expr.name)
                    return self._infer_cql_type(ast_node)
            return self._infer_cql_type(expr)

        if isinstance(expr, Property) and isinstance(expr.source, Identifier):
            source_expr = alias_sources.get(expr.source.name)
            if source_expr is not None:
                source_type = self._infer_expr_type_in_query(source_expr, {}, visited)
                if self._is_fhir_resource_type(source_type):
                    fhir_type = self._infer_fhir_property_type(
                        source_type[5:-1] if source_type.startswith("List<") else source_type,
                        expr.path,
                    )
                    if fhir_type:
                        return fhir_type
                if isinstance(source_expr, Identifier):
                    tuple_type = self._definition_tuple_field_type(
                        source_expr.name,
                        expr.path,
                        visited,
                    )
                    if tuple_type:
                        return tuple_type
            return self._infer_cql_type(expr)

        return self._infer_cql_type(expr)

    def _query_return_expr_is_resource(
        self,
        query: Any,
        return_expr: Any,
        visited: Set[str],
    ) -> bool:
        """Return True if a query return expression should be materialized as resource."""
        from ..parser.ast_nodes import Identifier, Property, TupleExpression

        if isinstance(return_expr, TupleExpression):
            return True

        alias_sources = self._query_alias_sources(query)

        if isinstance(return_expr, Identifier):
            for let_clause in getattr(query, "let_clauses", []) or []:
                if getattr(let_clause, "alias", None) == return_expr.name:
                    return self._is_fhir_resource_type(
                        self._infer_expr_type_in_query(let_clause.expression, alias_sources, visited)
                    )
            source_expr = alias_sources.get(return_expr.name)
            if source_expr is not None:
                return self._is_fhir_resource_type(
                    self._infer_expr_type_in_query(source_expr, {}, visited)
                )

        if isinstance(return_expr, Property) and isinstance(return_expr.source, Identifier):
            source_expr = alias_sources.get(return_expr.source.name)
            if isinstance(source_expr, Identifier):
                field_type = self._definition_tuple_field_type(
                    source_expr.name,
                    return_expr.path,
                    visited,
                )
                if field_type and self._is_fhir_resource_type(field_type):
                    return True

        return self._is_fhir_resource_type(
            self._infer_expr_type_in_query(return_expr, alias_sources, visited)
        )

    @staticmethod
    def _static_numeric_literal_value(ast_node: Any) -> int | float | None:
        from ..parser.ast_nodes import Literal, UnaryExpression

        if isinstance(ast_node, Literal) and isinstance(ast_node.value, (int, float)) and not isinstance(ast_node.value, bool):
            return ast_node.value
        if isinstance(ast_node, UnaryExpression) and ast_node.operator in {"+", "-"}:
            inner = InferenceMixin._static_numeric_literal_value(ast_node.operand)
            if inner is None:
                return None
            return -inner if ast_node.operator == "-" else inner
        return None

    def _infer_cql_type(self, ast_node: Any) -> str:
        """
        Infer the CQL type of an expression.

        Thin wrapper over the compat inference function in ``type_map``
        (the lowering-authority type source, shared with the frozen
        expression-layer classifiers). Semantics are preserved
        byte-for-byte from the pre-consolidation implementation; see
        ``type_map.infer_cql_type_compat`` for the documented divergence
        set versus the facade-authority ``TypeMapBuilder``.

        Args:
            ast_node: The AST node to analyze.

        Returns:
            CQL type string (e.g., "Boolean", "Integer", "List<Condition>").
        """
        from .type_map import infer_cql_type_compat

        return infer_cql_type_compat(self._context, ast_node)

    def _navigation_list_element_type(self, ast_node: Any) -> Optional[str]:
        """CQL element type of a stored-list FHIR navigation definition, or ``None``.

        The single place that turns the FHIR schema's multi-valued metadata into
        definition typing (FHIR4-89). ``_navigation_list_element_type`` answers
        only for a navigation ``Property`` body (or a set operation over them)
        whose schema path is multi-valued, and returns the element type in the
        same spelling every other definition type uses — ``string`` renders as
        ``String`` via the canonical ``FHIR_TYPE_TO_CQL_TYPE`` table, a complex
        type keeps its FHIR name (``HumanName``).

        ``None`` means "keep ``List<Any>``": a single-valued path (typing it as a
        list would disagree with its physical scalar shape), an untypeable chain
        (``First([Patient]).name.family`` — the chain root is not a FHIR type
        name), a choice/tuple/interval element, or a body that is not navigation
        at all. The gate is deliberately narrow so it can only ever REPLACE the
        ``List<Any>`` placeholder, never a type inferred elsewhere.
        """
        from ..parser.ast_nodes import (
            BinaryExpression as _NavBinary,
            Property as _NavProperty,
        )

        is_navigation = isinstance(ast_node, _NavProperty)
        if not is_navigation and isinstance(ast_node, _NavBinary):
            # ``_set_type`` (argument typing) already answers only when both
            # operands are typed identically, so a heterogeneous union keeps
            # ``List<Any>`` here too.
            is_navigation = str(ast_node.operator).lower() in _SET_OPERATOR_SPELLINGS
        if not is_navigation:
            return None

        from .argument_types import argument_type
        from .overload import ListType, NamedType

        cql_type = argument_type(self._context, ast_node)
        if not isinstance(cql_type, ListType):
            return None
        element = cql_type.element
        if not isinstance(element, NamedType):
            # Choice<T...> / Interval<T> / Tuple{...} elements are not a plain
            # ``List<Named>`` and have no established definition-type spelling.
            return None
        name = element.name
        if not name or name in _UNLISTABLE_ELEMENT_TYPES:
            return None
        return FHIR_TYPE_TO_CQL_TYPE.get(name, name)

    def _navigation_scalar_cql_type(self, ast_node: Any) -> Optional[str]:
        """CQL type of a SINGLE-VALUED navigation definition (WP-49), or ``None``.

        ``define "Gen": Patient.gender`` holds a String in CQL: the path is 0..1 in the
        FHIR schema. Its physical value is a one-element list, which is why FHIR4-89 left
        the definition ``List<Any>`` (typing it ``List<String>`` would disagree with the
        scalar payload). ``List<Any>`` is not neutral, though: a define built on it
        (``if Patient.active then "Gen" else 'none'``) infers ``Any``, and ``Any`` is read
        as a RESOURCE type by the definition materialisation.

        Answers only for a navigation ``Property`` body whose argument type is a
        single FHIR primitive (lower-case in the schema: ``code``, ``boolean``, ``date``...)
        with a CQL spelling in ``FHIR_TYPE_TO_CQL_TYPE``. Complex types (``CodeableConcept``
        is CamelCase), choices, and paths that do not resolve keep ``List<Any>``. Like
        ``_navigation_list_element_type`` this can only REPLACE the ``List<Any>`` / ``Any`` placeholder, never a type inferred elsewhere.
        """
        from ..parser.ast_nodes import Identifier as _NavIdentifier, Property as _NavProperty

        # An alias of the navigation (`define "B2": "B"`, `define "B": Patient.birthDate`)
        # IS that navigation (CQL 1.5.3 §4: a named expression is its expression); follow
        # the chain of bare identifiers, with a bound so a cycle cannot loop.
        definitions = getattr(self._context, "_definition_cql_asts", {}) or {}
        hops = 0
        while isinstance(ast_node, _NavIdentifier) and hops < 16:
            if ast_node.name not in definitions or self._context.is_alias(ast_node.name):
                return None
            ast_node = definitions[ast_node.name]
            hops += 1
        if not isinstance(ast_node, _NavProperty):
            return None
        from .argument_types import argument_type
        from .overload import ChoiceType, NamedType

        def _primitive(name: str) -> str | None:
            # FHIR primitives are lower-case (`code`, `boolean`, `date`); complex types are
            # CamelCase (`CodeableConcept`). Only a primitive has a plain CQL scalar spelling.
            if not name or not name[0].islower() or "/" in name:
                return None
            return FHIR_TYPE_TO_CQL_TYPE.get(name)

        cql_type = argument_type(self._context, ast_node)
        if isinstance(cql_type, ChoiceType):
            # WP-24 (first half): a CHOICE element is still ONE value when the path is
            # single-valued (`Patient.deceased` is 0..1). Its element type is the choice
            # itself; filed `List<Any>` every scalar consumer read a one-element list and
            # answered silently wrong (`"D" is Boolean` was False for a patient whose
            # deceasedBoolean is true).
            choices = []
            for choice in cql_type.choices:
                if not isinstance(choice, NamedType) or choice.namespace != "FHIR":
                    return None
                rendered = _primitive(choice.name or "")
                if rendered is None:
                    return None
                choices.append(rendered)
            return f"Choice<{', '.join(choices)}>" if choices else None
        if not isinstance(cql_type, NamedType) or cql_type.namespace != "FHIR":
            return None
        return _primitive(cql_type.name or "")

    def _single_element_cql_type(self, ast_node: Any) -> Optional[str]:
        """CQL type of an expression that selects ONE element (FHIR4-91), or ``None``.

        CQL 1.5 §17.6 ``Indexer(source List<T>, index Integer) T`` returns ONE element, and
        ``First`` / ``Last`` / ``singleton from`` are the same cardinality class — so
        ``"Given"[0]``, ``First("Rows")`` and ``(singleton from X)`` each hold ONE value, and
        a navigation over one of them (``"Rows"[1].id``) holds one value of that PATH's type.

        The type comes from where every other definition type comes from: this module's own
        ``_infer_cql_type`` for the source collection, then the canonical
        ``FHIR_TYPE_TO_CQL_TYPE`` table, stepping a navigation leaf through the FHIR schema.
        ``None`` means "leave the caller's inference alone": an untypeable source (a chain
        root that is not a typed collection) or an unresolvable schema path.

        Why it matters: mistyping these defines as ``List<Any>`` (or as ``Any``, which the
        definition materialisation reads as a RESOURCE type) made every META-consulting
        consumer measure a list — ``Length(<alias of X[0]>)`` answered the one-element list
        length (1) while the inline spelling answered the String length (2).
        """
        from ..parser.ast_nodes import (
            FirstExpression as _NavFirst,
            FunctionRef as _NavFunctionRef,
            IndexerExpression as _NavIndexer,
            LastExpression as _NavLast,
            MethodInvocation as _NavMethodInvocation,
            Property as _NavProperty,
            SingletonExpression as _NavSingleton,
            UnaryExpression as _NavUnary,
        )
        from .expressions._utils import _navigation_source_is_single_element

        schema = getattr(self._context, "fhir_schema", None)

        def _source_collection(source: Any) -> Optional[Any]:
            """The collection expression *source* selects one element FROM."""
            if isinstance(source, (_NavIndexer, _NavFirst, _NavLast, _NavSingleton)):
                return getattr(source, "source", None)
            if isinstance(source, _NavUnary):
                return getattr(source, "operand", None)
            if isinstance(source, _NavMethodInvocation):
                # FHIR4-111 item 2: `X.first()` is `First(X)`.
                return getattr(source, "source", None) if not getattr(
                    source, "arguments", None
                ) else None
            if isinstance(source, _NavFunctionRef):
                arguments = getattr(source, "arguments", []) or []
                return arguments[0] if len(arguments) == 1 else None
            return None

        def _element_cql_type(source: Any) -> Optional[str]:
            collection = _source_collection(source)
            if collection is None:
                return None
            listed = str(self._infer_cql_type(collection))
            if not (listed.startswith("List<") and listed.endswith(">")):
                return None
            element = listed[len("List<") : -1].split(".")[-1]
            if element in _UNLISTABLE_ELEMENT_TYPES:
                # An UNTYPED list define — a query over a list source
                # (`define Lit: ({'c2'}) X`) is filed `List<Any>` by the
                # query-list branch even though its own body infers
                # `List<String>`. Ask the body before giving up, so the
                # element of an indexed untyped define is still typed.
                from ..parser.ast_nodes import Identifier as _NavIdentifier

                if isinstance(collection, _NavIdentifier):
                    definitions = getattr(self._context, "_definition_cql_asts", None) or {}
                    body = definitions.get(collection.name)
                    if body is not None and body is not collection:
                        body_listed = str(self._infer_cql_type(body))
                        if body_listed.startswith("List<") and body_listed.endswith(">"):
                            element = body_listed[len("List<") : -1].split(".")[-1]
            if not element or element in _UNLISTABLE_ELEMENT_TYPES:
                return None
            typed = FHIR_TYPE_TO_CQL_TYPE.get(element, element)
            return typed

        if isinstance(ast_node, _NavProperty) and _navigation_source_is_single_element(
            ast_node.source
        ):
            # FHIR4-111: a single-element SELECTOR does not make the navigation
            # single-valued — the TAIL's cardinality does. `First(Patient.name).given`
            # is List<String> (0..*), so it must be typed by the ordinary list path;
            # leaving this typed as the element would contradict the stored list.
            from .expressions._utils import _navigation_tail_is_multi_valued

            if _navigation_tail_is_multi_valued(
                self._context, ast_node, self._infer_cql_type
            ) is not False:
                return None
            element = _element_cql_type(ast_node.source)
            path = getattr(ast_node, "path", None)
            if not element or not path:
                return element
            stepped = (
                schema.get_element_type(element, path) if schema is not None else None
            )
            if stepped is None:
                return None
            leaf = str(stepped).split(".")[-1]
            leaf_type = FHIR_TYPE_TO_CQL_TYPE.get(leaf, leaf)
            return leaf_type
        if _navigation_source_is_single_element(ast_node):
            return _element_cql_type(ast_node)
        return None

    def _infer_cardinality(self, ast_node: Any) -> str:
        """
        Infer cardinality: 0..1, 1, or 0..*

        Args:
            ast_node: The AST node to analyze.

        Returns:
            Cardinality string.
        """
        from ..parser.ast_nodes import ExistsExpression
        from ..translator.context import RowShape

        shape = self._infer_row_shape(ast_node)

        if shape == RowShape.RESOURCE_ROWS:
            return "0..*"
        elif shape == RowShape.PATIENT_SCALAR:
            # Check if it's guaranteed to have a value
            if isinstance(ast_node, ExistsExpression):
                return "1"  # exists always returns true or false
            return "0..1"
        else:
            return "0..*"
