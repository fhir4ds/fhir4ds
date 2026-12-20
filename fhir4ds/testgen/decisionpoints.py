"""Decision-point extraction over the parsed CQL AST (AMUX-309, plan §5.1).

A *decision point* is a place in a CQL definition where evaluation can take
one of finitely many observable directions: a comparison, an ``exists``, an
``and``/``or``/``xor``/``not`` arm, a temporal boundary comparison, or a
population-exclusion criterion. Extraction is purely static: it consumes the
AST produced by ``fhir4ds.cql.parser.parse_cql`` and never touches the
translator or a database.

Honesty rules (plan §5.1, INV-D):

- constructs the visitor does not understand inside a definition become
  ``unsupported`` marker decisions, never crashes;
- ids are stable under unrelated edits (structural-path based);
- every decision records whether its operands can be null in principle
  (any non-literal operand can, in v0's conservative model).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from fhir4ds.cql.parser import ast_nodes as ast
from fhir4ds.cql.parser import parse_cql

#: Comparison/temporal operators that constitute a ComparisonDecision.
COMPARISON_OPERATORS = frozenset(
    {
        "=",
        "!=",
        "~",
        "!~",
        "<",
        ">",
        "<=",
        ">=",
        "in",
        "contains",
        "before",
        "after",
        "on or before",
        "on or after",
        "starts",
        "ends",
        "properly includes",
        "includes",
        "included in",
        "during",
    }
)

#: Temporal/interval operators (boundary mutations care about these).
TEMPORAL_OPERATORS = frozenset({"before", "after", "on or before", "on or after", "during", "in"})

CONNECTIVE_OPERATORS = frozenset({"and", "or", "xor"})

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class OperandDescriptor:
    """A conservative static description of one comparison operand."""

    kind: str  # literal | null | path | function | other
    detail: str  # literal text, path text or function name
    nullable: bool  # True when the operand is data-derived (can be null)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "detail": self.detail, "nullable": self.nullable}


@dataclass(frozen=True)
class DecisionPoint:
    """One extracted decision point (plan §5.1)."""

    id: str
    kind: str  # comparison | exists | connective_arm | unsupported
    library: str
    definition: str
    population: str | None  # population label when the definition is one
    path: str  # structural path from the definition root
    operator: str | None = None
    left: OperandDescriptor | None = None
    right: OperandDescriptor | None = None
    resource_type: str | None = None  # retrieve type when statically known
    arm_role: str | None = None  # left/right/operand for connective arms
    nullable_operands: bool = False
    supported: bool = True
    reason: str | None = None  # why unsupported / why unknown in coverage

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "library": self.library,
            "definition": self.definition,
            "population": self.population,
            "operator": self.operator,
            "path": self.path,
            "left": self.left.to_dict() if self.left else None,
            "right": self.right.to_dict() if self.right else None,
            "resource_type": self.resource_type,
            "arm_role": self.arm_role,
            "nullable_operands": self.nullable_operands,
            "supported": self.supported,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class DecisionPointSet:
    """Versioned envelope over the decision points of one or more libraries."""

    schema: int = SCHEMA_VERSION
    points: tuple[DecisionPoint, ...] = ()
    # "library::definition" -> resource types its retrieves mention (static).
    definition_types: dict[str, tuple[str, ...]] = field(default_factory=dict)
    main_library: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "main_library": self.main_library,
            "count": len(self.points),
            "decision_points": [p.to_dict() for p in self.points],
            "definition_types": {k: list(v) for k, v in sorted(self.definition_types.items())},
        }

    def by_id(self) -> dict[str, DecisionPoint]:
        return {p.id: p for p in self.points}


def _stable_id(library: str, definition: str, path: str) -> str:
    digest = hashlib.sha1(f"{library}\x1f{definition}\x1f{path}".encode()).hexdigest()
    return f"dp-{digest[:16]}"


def _describe_operand(node: Any) -> OperandDescriptor:
    if isinstance(node, ast.Literal):
        value_type = getattr(node, "value_type", None) or "literal"
        if getattr(node, "value", None) is None:
            return OperandDescriptor("null", "null", True)
        return OperandDescriptor("literal", f"{getattr(node, 'value', '')!r}<{value_type}>", False)
    path_text = _operand_path_text(node)
    if path_text is not None:
        return OperandDescriptor("path", path_text, True)
    if isinstance(node, ast.FunctionRef):
        return OperandDescriptor("function", str(getattr(node, "name", "function")), True)
    if isinstance(node, ast.MethodInvocation):
        return OperandDescriptor("function", str(getattr(node, "method", "method")), True)
    if isinstance(node, ast.Retrieve):
        return OperandDescriptor("retrieve", str(getattr(node, "type", "retrieve")), True)
    if isinstance(node, ast.Query):
        return OperandDescriptor("query", "query", True)
    return OperandDescriptor("other", type(node).__name__, True)


def _retrieve_type(node: Any) -> str | None:
    """The resource type of the nearest enclosing retrieve, when discoverable."""
    if isinstance(node, ast.Retrieve):
        return str(getattr(node, "type", None) or "") or None
    return None


def _operand_path_text(node: Any) -> str | None:
    """Dot-joined path text for an operand (Property chain or Identifier)."""

    def text_of(n: Any) -> str | None:
        if isinstance(n, ast.Property):
            head = text_of(n.source) if getattr(n, "source", None) is not None else None
            tail = str(getattr(n, "path", "") or "")
            return f"{head}.{tail}" if head else tail
        if isinstance(n, ast.Identifier):
            return str(getattr(n, "name", ""))
        if isinstance(n, ast.QualifiedIdentifier):
            parts = getattr(n, "parts", None) or []
            return ".".join(map(str, parts))
        return None

    return text_of(node)


def _operand_scope_node(node: Any) -> Any:
    """The scope/alias node an operand resolves against, when present."""

    if isinstance(node, ast.Property) and getattr(node, "source", None) is not None:
        return node.source
    return None


class _Visitor:
    def __init__(self, library: str, definition: str, population: str | None):
        self.library = library
        self.definition = definition
        self.population = population
        self.points: list[DecisionPoint] = []
        self._retrieve_stack: list[str | None] = []
        self._alias_types: dict[str, str] = {}

    # -- helpers ---------------------------------------------------------
    def _point(self, path: str, **kwargs: Any) -> None:
        self.points.append(
            DecisionPoint(
                id=_stable_id(self.library, self.definition, path),
                library=self.library,
                definition=self.definition,
                population=self.population,
                path=path,
                **kwargs,
            )
        )

    def visit(self, node: Any, path: str) -> None:
        if node is None or not isinstance(node, ast.ASTNode):
            return
        if isinstance(node, ast.Retrieve):
            self._retrieve_stack.append(_retrieve_type(node))
            try:
                self._visit_children(node, path)
            finally:
                self._retrieve_stack.pop()
            return
        if isinstance(node, ast.BinaryExpression):
            operator = str(getattr(node, "operator", ""))
            left, right = node.left, node.right
            resource_type = (
                self._current_retrieve_type(left)
                or self._current_retrieve_type(right)
                or self._current_retrieve_type()
            )
            if operator in COMPARISON_OPERATORS:
                left_desc = _describe_operand(left)
                right_desc = _describe_operand(right)
                self._point(
                    path,
                    kind="comparison",
                    operator=operator,
                    left=left_desc,
                    right=right_desc,
                    resource_type=resource_type,
                    nullable_operands=left_desc.nullable or right_desc.nullable,
                )
            elif operator in CONNECTIVE_OPERATORS:
                self._point(
                    path,
                    kind="connective_arm",
                    operator=operator,
                    arm_role="left",
                    resource_type=resource_type,
                )
                self._point(
                    f"{path}.arm.right",
                    kind="connective_arm",
                    operator=operator,
                    arm_role="right",
                    resource_type=resource_type,
                )
            self.visit(left, f"{path}.left")
            self.visit(right, f"{path}.right")
            return
        if isinstance(node, ast.UnaryExpression):
            operator = str(getattr(node, "operator", ""))
            if operator == "not":
                self._point(
                    path,
                    kind="connective_arm",
                    operator="not",
                    arm_role="operand",
                    resource_type=self._current_retrieve_type(),
                )
            self.visit(node.operand, f"{path}.operand")
            return
        if isinstance(node, ast.ExistsExpression):
            self._point(
                path,
                kind="exists",
                operator="exists",
                resource_type=self._current_retrieve_type(),
            )
            self.visit(node.source, f"{path}.source")
            return
        if isinstance(node, ast.Query):
            sources = node.source if isinstance(node.source, list) else [node.source]
            saved_aliases = dict(self._alias_types)
            for src in sources:
                if isinstance(src, ast.QuerySource) and src.alias:
                    rtype = _retrieve_type(src.expression)
                    if rtype:
                        self._alias_types[src.alias] = rtype
            if node.where is not None:
                self.visit(node.where.expression, f"{path}.where")
            for i, clause in enumerate(node.with_clauses or []):
                self._point(
                    f"{path}.with[{i}]",
                    kind="exists",
                    operator="without" if clause.is_without else "with",
                    resource_type=_retrieve_type(clause.expression),
                )
                self.visit(clause.such_that, f"{path}.with[{i}].such_that")
            for i, src in enumerate(sources):
                self.visit(src, f"{path}.source[{i}]")
            self._alias_types = saved_aliases
            if node.return_clause is not None:
                self.visit(node.return_clause.expression, f"{path}.return")
            self._visit_children_extra(node, path)
            return
        # Unsupported-but-named constructs get honest markers only where a
        # decision is plausibly hidden: conditionals and case items.
        if isinstance(node, ast.ConditionalExpression):
            self._point(
                path,
                kind="unsupported",
                supported=False,
                reason="conditional (if) branches are not classified in v0",
                resource_type=self._current_retrieve_type(),
            )
        self._visit_children(node, path)

    def _visit_children_extra(self, node: Any, path: str) -> None:
        if node.aggregate is not None:
            self.visit(node.aggregate.expression, f"{path}.aggregate")
        for i, clause in enumerate(node.let_clauses or []):
            self.visit(clause.expression, f"{path}.let[{i}]")

    def _visit_children(self, node: Any, path: str) -> None:
        import dataclasses

        for f in dataclasses.fields(node):
            value = getattr(node, f.name)
            if isinstance(value, ast.ASTNode):
                self.visit(value, f"{path}.{f.name}")
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, ast.ASTNode):
                        self.visit(item, f"{path}.{f.name}[{i}]")

    def _current_retrieve_type(self, node: Any = None) -> str | None:
        if self._retrieve_stack:
            return self._retrieve_stack[-1]
        scope = _operand_scope_node(node) if node is not None else None
        if isinstance(scope, ast.Identifier):
            alias = str(getattr(scope, "name", ""))
            if alias in self._alias_types:
                return self._alias_types[alias]
        return None


def extract_decision_points(
    library_source: str,
    *,
    library_name: str = "Main",
    populations: dict[str, str] | None = None,
) -> DecisionPointSet:
    """Extract decision points from one CQL library source.

    ``populations`` maps a population label (e.g. ``"ipp"``,
    ``"denominator"``, ``"denominator-exclusion"``) to the CQL define name
    that implements it; decision points inside those definitions are tagged.
    """

    library = parse_cql(library_source)
    populations = populations or {}
    define_to_population = {v: k for k, v in populations.items()}
    points: list[DecisionPoint] = []
    definition_types: dict[str, tuple[str, ...]] = {}
    for statement in library.statements:
        if isinstance(statement, ast.FunctionDefinition):
            continue
        if not isinstance(statement, ast.Definition):
            continue
        visitor = _Visitor(
            library_name,
            statement.name,
            define_to_population.get(statement.name),
        )
        visitor.visit(statement.expression, "e")
        points.extend(visitor.points)
        types = tuple(sorted(_retrieve_types(statement.expression)))
        if types:
            definition_types[f"{library_name}::{statement.name}"] = types
    return DecisionPointSet(
        points=tuple(points), definition_types=definition_types, main_library=library_name
    )


def _retrieve_types(node: Any) -> set[str]:
    """Resource types of every ``Retrieve`` under ``node`` (static, order-free)."""
    found: set[str] = set()
    seen: set[int] = set()

    def walk(current: Any) -> None:
        if id(current) in seen:
            return
        seen.add(id(current))
        if isinstance(current, ast.Retrieve):
            if current.type:
                found.add(str(current.type))
            return
        if isinstance(current, (list, tuple)):
            for item in current:
                walk(item)
        elif hasattr(current, "__dataclass_fields__"):
            for name in current.__dataclass_fields__:
                walk(getattr(current, name))

    walk(node)
    return found


def extract_from_measure_workspace(
    main_source: str,
    include_sources: dict[str, str] | None = None,
    *,
    main_name: str = "Main",
    populations: dict[str, str] | None = None,
) -> DecisionPointSet:
    """Extract over the main library plus its includes (id-namespaced)."""

    include_sources = include_sources or {}
    main_points = extract_decision_points(
        main_source, library_name=main_name, populations=populations
    )
    points = list(main_points.points)
    definition_types = dict(main_points.definition_types)
    for name, source in sorted(include_sources.items()):
        included = extract_decision_points(source, library_name=name)
        points.extend(included.points)
        definition_types.update(included.definition_types)
    return DecisionPointSet(
        points=tuple(points), definition_types=definition_types, main_library=main_name
    )
