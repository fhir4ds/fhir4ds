"""Shared SQL AST utility helpers for expression translation.

Also provides module-level constants (BINARY_OPERATOR_MAP, etc.) that are
imported by mixin modules to avoid circular imports with the package __init__.
"""
from __future__ import annotations

from typing import Any, Optional

from ...translator.types import (
    SQLAlias,
    SQLArray,
    SQLBinaryOp,
    SQLCase,
    SQLCast,
    SQLExists,
    SQLFunctionCall,
    SQLIdentifier,
    SQLInterval,
    SQLNamedArg,
    SQLQualifiedIdentifier,
    SQLSelect,
    SQLSubquery,
    SQLUnaryOp,
)
from ...translator.fhirpath_builder import escape_fhirpath_string_literal
from ....fhirpath.duckdb.fhir_types_generated import FHIR_TYPES as _FHIR_R4_TYPES

_FHIR_R4_TYPE_NAMES = frozenset(_FHIR_R4_TYPES)
_FHIR_R4_TYPE_NAMES_BY_LOWER = {
    type_name.lower(): type_name for type_name in _FHIR_R4_TYPE_NAMES
}

try:
    from ...translator.types import SQLList
except ImportError:
    SQLList = None  # type: ignore[assignment,misc]


def _json_array_text_from_fhirpath(node):
    """Re-serialise a list-valued FHIRPath navigation into JSON array TEXT.

    ``fhirpath()`` returns ``VARCHAR[]`` (one JSON text per node), which cannot
    be fed back into another ``fhirpath`` call — the UDF takes a single JSON
    document. Chained navigations therefore need the list re-serialised:
    ``COALESCE('[' || array_to_string(<list>, ',') || ']', '[]')``.
    """
    from ...translator.types import SQLLiteral

    # NOTE: ``concat(...)`` would resolve to the CQL ``Concat`` macro on a
    # registered connection (2-arg VARCHAR only), so build the text with the
    # SQL concatenation operator instead.
    body = SQLBinaryOp(
        operator="||",
        left=SQLBinaryOp(
            operator="||",
            left=SQLLiteral(value="["),
            right=SQLFunctionCall(
                name="array_to_string",
                args=[node, SQLLiteral(value=",")],
            ),
        ),
        right=SQLLiteral(value="]"),
    )
    return SQLFunctionCall(name="COALESCE", args=[body, SQLLiteral(value="[]")])


def _is_json_array_source(node) -> bool:
    """True when *node* materialises a JSON ARRAY of resources.

    Query-valued bindings (``let claim: ([Claim] C where ...)``) are lowered to
    a single-column subquery that builds the array with
    ``'[' || string_agg(<resource col>, ',') || ']'``. Only such sources hold
    MULTIPLE resources, so only they need the trail promoted to the full node
    list — a scalar resource column already navigates correctly with
    ``fhirpath_text``.
    """
    def _has_string_agg(n) -> bool:
        if n is None:
            return False
        name = getattr(n, "name", None)
        if isinstance(name, str) and name.lower() == "string_agg":
            return True
        if isinstance(n, (list, tuple)):
            return any(_has_string_agg(x) for x in n)
        for f in getattr(n, "__dataclass_fields__", {}) or ():
            if _has_string_agg(getattr(n, f, None)):
                return True
        return False

    query = node.query if isinstance(node, SQLSubquery) else node
    if not isinstance(query, SQLSelect):
        return False
    return _has_string_agg(query.columns)


def _promote_source_trail(node):
    """Promote the SOURCE TRAIL of a list operand to the list-returning UDF.

    A list operand's trail is often built from scalar ``fhirpath_text``
    navigations wrapped in a filtering CASE, e.g. CQMCommon.claimDiagnosis::

        let claimItem: (claim.item I where I.encounter.references(E))
        ...
        claimItem.diagnosisSequence

    lowers to ``fhirpath_text(CASE WHEN <encounter matches> THEN
    fhirpath_text(claims, 'item') ELSE NULL END, 'diagnosisSequence')``.
    ``fhirpath_text`` keeps only the FIRST node, so every claim after the first
    (and every item/diagnosis after the first) was silently dropped — leaving
    the claimDiagnosis POA arms FALSE for CMS1028's Numerator and CMS1017's
    fall-POA.

    The trail step is rewritten into JSON array text built from the
    list-returning ``fhirpath`` navigation so the enclosing path sees every
    node.
    """
    if (
        isinstance(node, SQLFunctionCall)
        and node.name == "fhirpath_text"
        and len(node.args) == 2
        and _is_json_array_source(node.args[0])
    ):
        inner = _promote_source_trail(node.args[0])
        return _json_array_text_from_fhirpath(
            SQLFunctionCall(name="fhirpath", args=[inner, node.args[1]])
        )
    if isinstance(node, SQLCase):
        return SQLCase(
            when_clauses=[
                (_promote_source_trail(when), _promote_source_trail(then))
                for when, then in node.when_clauses
            ],
            else_clause=_promote_source_trail(node.else_clause),
        )
    return node


def _json_array_text_from_list_values(node):
    """Re-serialise a LIST VALUE (``VARCHAR[]``) as JSON array TEXT, element by element.

    Differs from :func:`_json_array_text_from_fhirpath` in what an ELEMENT is. The
    ``fhirpath()`` UDF yields one JSON TEXT per node, so raw concatenation is already
    valid JSON. A list built by ``list_transform(…, e -> fhirpath_text(e, 'value'))``
    holds RAW primitive text instead (``hello``, ``true``), and raw concatenation
    produced ``[hello,true]`` — not JSON, so the navigation silently answered nothing
    (``fhirpath_scalar: invalid JSON resource``). Each element is therefore embedded
    verbatim when it already parses as JSON and encoded as a JSON string otherwise, which
    is correct for both representations.
    """
    from ...translator.types import SQLLambda as _SQLLambda
    from ...translator.types import SQLLiteral

    param = "_jv"
    element = SQLIdentifier(name=param)
    as_text = SQLCast(expression=element, target_type="VARCHAR")
    body = SQLCase(
        when_clauses=[
            (
                SQLFunctionCall(name="json_valid", args=[as_text]),
                as_text,
            )
        ],
        else_clause=SQLFunctionCall(name="to_json", args=[element]),
    )
    joined = SQLFunctionCall(
        name="array_to_string",
        args=[
            SQLFunctionCall(name="list_transform", args=[node, _SQLLambda(param=param, body=body)]),
            SQLLiteral(value=","),
        ],
    )
    array_text = SQLBinaryOp(
        operator="||",
        left=SQLBinaryOp(operator="||", left=SQLLiteral(value="["), right=joined),
        right=SQLLiteral(value="]"),
    )
    return SQLFunctionCall(name="COALESCE", args=[array_text, SQLLiteral(value="[]")])


def _is_duckdb_list_sql(node) -> bool:
    """True when *node* is a BARE SQL expression whose VALUE is a DuckDB LIST.

    Two narrowings matter:

    * ``_is_list_returning_sql`` describes CQL SHAPE, not SQL type: ``expand`` /
      ``collapse_intervals`` / ``cqlChildren`` are CQL lists that travel as a JSON array
      TEXT (VARCHAR), and navigating that text is already a valid ``fhirpath`` document.
    * a SUBQUERY is excluded on purpose. A list-valued subquery is a value source the
      operator lowerings already handle element by element (CMS190's
      ``encounterDiagnosis().code in <valueset>`` unnests the returned Conditions and
      tests each code); re-serialising it here replaced that lowering and changed the
      measure's answer. A bare list EXPRESSION (``list_transform(...)``, ``from_json(...)``,
      a list literal) has no such lowering — DuckDB cannot pass it to ``fhirpath`` at all.
    """
    if node is None:
        return False
    if isinstance(node, SQLArray):
        return True
    if isinstance(node, SQLCast) and str(node.target_type).endswith("[]"):
        return True
    if isinstance(node, SQLFunctionCall):
        if node.name.upper() == "COALESCE":
            return any(_is_duckdb_list_sql(arg) for arg in node.args)
        if node.name == "from_json" and len(node.args) >= 2:
            spec = getattr(node.args[1], "value", None)
            return isinstance(spec, str) and spec.lstrip().startswith("[")
        return node.name in (
            "list_transform", "list_filter", "list_sort", "list_distinct",
            "list_concat", "list_intersect", "list_reverse", "list_slice",
            "list_value", "list", "flatten", "str_split", "STR_SPLIT",
            "string_split", "Distinct", '"Distinct"', "Skip", "Take", "Tail",
            "Head", "TailN", "Slice", "CQLListDistinctEq", "CQLListExceptEq",
            "CQLListIntersectEq",
        )
    return False


def _navigation_source_is_single_element(source) -> bool:
    """True when a navigation source statically yields AT MOST ONE element.

    ``X[i]`` (Indexer), ``First(X)``, ``Last(X)`` and ``singleton from X`` select one element
    (or null) out of a collection, so a property access over one of them is a SCALAR
    navigation: ``"Rows"[1].id`` is the id of ONE resource, exactly as ``Patient.gender`` is
    one value. CQL 1.5 §17.6 Indexer returns ``T``, not ``List<T>``.

    Two independent classifiers assumed "navigation body ⇒ multi-valued FHIR element" and
    mistyped every such define (FHIR4-91):

    * the define-materialisation heuristic in ``translator.py`` treats a bare 2-arg
      ``fhirpath_text`` body as a dynamic multi-valued property and rewraps it as the list
      projection ``from_json(fhirpath(...), '["VARCHAR"]')`` (``List<Any>`` plus
      ``stores_list_value``), so ``"Rows"[1].id`` projected ``['c2']`` instead of ``'c2'``;
    * ``_is_list_typed_ast`` (``_temporal_intervals.py``) claimed the same navigation as a
      list OPERAND, so ``"Rows"[1].id = 'c2'`` lowered to a LIST comparison over a VARCHAR
      and raised ``BinderException: array_length(VARCHAR)``.

    Both callers consult THIS predicate, so one definition of "single element" serves them.
    """
    from ...parser.ast_nodes import (
        FirstExpression,
        FunctionRef,
        IndexerExpression,
        LastExpression,
        MethodInvocation,
        SingletonExpression,
        UnaryExpression,
    )

    if isinstance(
        source, (IndexerExpression, FirstExpression, LastExpression, SingletonExpression)
    ):
        return True
    if isinstance(source, UnaryExpression):
        operator = (getattr(source, "operator", "") or "").strip().lower()
        if operator in {"singleton from", "singletonfrom"}:
            return True
    # FHIR4-111 item 2: the METHOD spelling `X.first()` / `X.last()` / `X.singletonFrom()`
    # selects one element exactly as the function spelling does, so a navigation over it is
    # a SCALAR. Without this the define-materialisation heuristic in ``translator.py``
    # rewrapped the fused navigation as a stored list, and
    # `Patient.extension.where(url = '…').first().url` answered `['http://x']` / `[]`
    # instead of `'http://x'` / `null`.
    if isinstance(source, MethodInvocation) and not getattr(source, "arguments", None):
        method = (getattr(source, "method", "") or "").strip().lower()
        if method in {"singletonfrom", "first", "last"}:
            return True
    if isinstance(source, FunctionRef):
        # ``singleton from X`` parses as a UnaryExpression; the FUNCTION spellings
        # (``SingletonFrom(X)``, ``First(X)``, ``Last(X)``) arrive as FunctionRef.
        name = (getattr(source, "name", "") or "").strip().lower()
        if name in {"singletonfrom", "first", "last"}:
            return True
    return False


def _navigation_selector_collection(source):
    """The collection a single-element SELECTOR selects FROM, else ``None``.

    ``First(X)`` / ``X.first()`` / ``X[i]`` / ``singleton from X`` all collapse X to
    one element, and what that element IS determines the shape of what follows.
    """
    from ...parser.ast_nodes import (
        FunctionRef,
        IndexerExpression,
        MethodInvocation,
        UnaryExpression,
    )

    if isinstance(source, IndexerExpression):
        return getattr(source, "source", None)
    if isinstance(source, UnaryExpression):
        operator = (getattr(source, "operator", "") or "").strip().lower()
        if operator in {"singleton from", "singletonfrom"}:
            return getattr(source, "operand", None)
        return None
    if isinstance(source, MethodInvocation):
        method = (getattr(source, "method", "") or "").strip().lower()
        if method in {"first", "last", "singletonfrom"} and not getattr(
            source, "arguments", None
        ):
            return getattr(source, "source", None)
        return None
    if isinstance(source, FunctionRef):
        name = (getattr(source, "name", "") or "").strip().lower()
        arguments = getattr(source, "arguments", []) or []
        if name in {"first", "last", "singletonfrom"} and len(arguments) == 1:
            return arguments[0]
    return None


def resolve_definition_ref_name(node: Any, context: Any) -> Optional[str]:
    """Return the canonical definition name referenced by *node*, or ``None``.

    Handles all three CQL AST spellings of a definition reference:
    - ``Identifier(name)`` -> ``name`` (when not shadowed by a query alias or ``let``)
    - ``QualifiedIdentifier(parts)`` -> ``".".join(parts)``
    - ``Property(source=Identifier(alias), path=name)`` when ``alias`` is an
      included library in ``context.includes`` -> ``f"{alias}.{name}"``

    Never falls back to stripping a library prefix (which could collide with a
    same-named local definition).
    """
    from ...parser.ast_nodes import Identifier, Property, QualifiedIdentifier

    if isinstance(node, Identifier):
        if context is not None:
            if context.is_alias(node.name):
                return None
            if node.name in getattr(context, "let_variables", {}):
                return None
        return node.name
    if isinstance(node, QualifiedIdentifier) and node.parts:
        return ".".join(node.parts)
    if (
        isinstance(node, Property)
        and isinstance(node.source, Identifier)
        and node.path
        and context is not None
        and node.source.name in getattr(context, "includes", {})
    ):
        return f"{node.source.name}.{node.path}"
    return None


def is_value_shaped_scalar_ref(context: Any, name: str) -> bool:
    """True when *name* names a define that holds ONE non-Boolean value (forward ref).

    Same traversal as :func:`is_value_shaped_boolean_ref` without the Boolean
    requirement, for consumers that must hand such a define's value through
    uncast (a Boolean test on a String / Integer define answers FALSE).
    """
    return not is_value_shaped_boolean_ref(context, name) and _is_value_shaped_ref(
        context, name, set(), require_boolean=False
    )


def is_value_shaped_boolean_ref(
    context: Any,
    name: str,
    _visited: Optional[set] = None,
) -> bool:
    """True when forward-referenced definition *name* will be a value-bearing Boolean CTE.

    Inspects ``context._definition_cql_asts`` (populated for all library
    definitions before Phase 1 translates any body), following direct alias
    chains (``Identifier``, ``QualifiedIdentifier``, included-library ``Property``).
    Returns True only when the resolved AST is a value-shaped Boolean
    (single-element Boolean selector, single-valued FHIR ``boolean`` leaf, or
    ``as Boolean`` cast of one), never for non-Boolean scalar defines such as
    ``First({'hello'})`` or ``First({0})``.
    """
    return _is_value_shaped_ref(context, name, set() if _visited is None else _visited, True)


def _is_value_shaped_ref(
    context: Any, name: str, _visited: set, require_boolean: bool
) -> bool:
    from ...translator.context import RowShape

    if context is None or not name:
        return False
    if name in _visited:
        return False
    _visited.add(name)

    meta = context.get_definition_meta(name)
    if meta is not None:
        if meta.has_resource or getattr(meta, "stores_list_value", False):
            return False
        if meta.shape not in (RowShape.PATIENT_SCALAR, RowShape.UNKNOWN):
            return False
        if str(meta.cql_type) in ("", "Any"):
            return False
        if require_boolean:
            return bool(meta.projects_value and meta.cql_type == "Boolean")
        return meta.cql_type != "Boolean"

    cql_asts = getattr(context, "_definition_cql_asts", None) or {}
    cql_ast = cql_asts.get(name)
    if cql_ast is None:
        return False

    # Follow direct alias chains (`define FwdAlias: SingOverlaps`, `H.SingOverlaps`).
    target_ref = resolve_definition_ref_name(cql_ast, context)
    if target_ref is not None and target_ref != name:
        return _is_value_shaped_ref(context, target_ref, _visited, require_boolean)

    from ...parser.ast_nodes import Property as _CQLProperty
    from ..argument_types import argument_type
    from ..overload import NamedType
    from ..type_map import infer_cql_type_compat

    # Single-valued FHIR boolean leaf (`Patient.active`, `First([Patient]).active`).
    if isinstance(cql_ast, _CQLProperty):
        arg_t = argument_type(context, cql_ast)
        if isinstance(arg_t, NamedType) and arg_t.namespace == "FHIR":
            if not require_boolean and arg_t.name[0].islower() and "/" not in arg_t.name:
                return True  # any single-valued primitive leaf
            if arg_t.name == "boolean":
                return True
        if _navigation_source_is_single_element(cql_ast.source):
            schema = getattr(context, "fhir_schema", None)
            src_col = _navigation_selector_collection(cql_ast.source)
            if schema is not None and src_col is not None:
                listed = str(infer_cql_type_compat(context, src_col))
                if listed.startswith("List<") and listed.endswith(">"):
                    elem = listed[len("List<") : -1].split(".")[-1]
                    stepped = schema.get_element_type(elem, cql_ast.path)
                    if stepped is not None and str(stepped).split(".")[-1] == "boolean":
                        return True
        return False

    # Single-element selector (`singleton from`, `First`, `Last`, `X[i]`, `.first()`).
    if _navigation_source_is_single_element(cql_ast):
        inferred = str(infer_cql_type_compat(context, cql_ast))
        if not require_boolean:
            return True
        if inferred == "Boolean":
            return True
        src_col = _navigation_selector_collection(cql_ast)
        if src_col is not None:
            listed = str(infer_cql_type_compat(context, src_col))
            if listed.startswith("List<") and listed.endswith(">"):
                elem = listed[len("List<") : -1].split(".")[-1]
                if elem in ("Boolean", "boolean"):
                    return True
        return False

    return False


def _navigation_tail_is_multi_valued(context, prop, infer_cql_type=None):
    """Is the navigation TAIL after a single-element SELECTOR multi-valued (FHIR4-111)?

    ``First(Patient.name).given`` is ``List<String>`` (``given`` is ``0..*`` on
    HumanName) while ``First(Patient.name).family`` is a ``String`` (``0..1``), and
    ``Patient.name[0].given`` is the same as the ``First`` spelling: the SELECTOR
    decides how many ELEMENTS, the TAIL decides whether each of them is a list.
    Returns ``True``/``False`` when the cardinality is knowable and ``None`` when it is
    not — callers must then PRESERVE THE LIST (dropping elements is a wrong answer; an
    unexpected list is a loud misuse).

    The owner of the tail is the ELEMENT the selector yields — the type of
    ``Patient.name`` (HumanName), NOT of Patient: the selector already collapsed the
    repetition. Two metadata sources answer it:

    * ``FHIRSchemaRegistry`` — complete for RESOURCES and prefix-walked, so it owns
      multi-segment tails such as ``First([Patient]).name.family`` (multi through the
      repeated ``name``) and ``"Rows"[1].id`` (single);
    * ``translator.datatype_cardinality`` — the datatype StructureDefinition metadata
      the registry does not load, which is what answers ``given`` / ``family`` /
      ``Extension.url``.
    """
    from ...parser.ast_nodes import BinaryExpression as _TailBinary
    from ...parser.ast_nodes import FunctionRef as _TailFunctionRef
    from ...parser.ast_nodes import Identifier as _TailIdentifier
    from ...parser.ast_nodes import MethodInvocation as _TailMethodInvocation
    from ...parser.ast_nodes import Property as _TailProperty
    from ...parser.ast_nodes import Query as _TailQuery
    from ...parser.ast_nodes import QuerySource as _TailQuerySource
    from ...parser.ast_nodes import Retrieve as _TailRetrieve
    from ...translator.datatype_cardinality import datatype_element_cardinality
    from ...translator.type_map import property_chain_parts as _chain_parts

    source = prop.source
    tail_segments = [prop.path] if prop.path else []
    while isinstance(source, _TailProperty):
        tail_segments.insert(0, getattr(source, "path", "") or "")
        source = getattr(source, "source", None)
    collection = _navigation_selector_collection(source)
    if collection is None:
        return None
    tail_segments = [segment for segment in tail_segments if segment]
    if not tail_segments:
        return None
    tail = ".".join(tail_segments)

    schema = getattr(context, "fhir_schema", None)
    owner_types: list[str] = []
    # Walk to the expression that actually NAMES the element type:
    #   * a define reference -> its BODY (`First("Names").given` must ask HumanName, not
    #     the define's honest `List<Any>` metadata);
    #   * a FILTERED NAVIGATION (`Patient.extension.where(url = '…')`) -> the source chain
    #     of the query (`…where(…).first().url` is `Extension.url`, a 0..1 element).
    definitions = getattr(context, "expression_definitions", None) or {}

    def _walk(node: Any, budget: int) -> Any:
        """Follow a define reference / a non-projecting single-source query to what NAMES
        the element.

        Returns the node the walk stopped at (including when the budget runs out), or
        ``None`` when a query has multiple sources or changes element shape (an
        ``aggregate`` or a ``return`` clause projecting anything other than the bare
        source alias).
        """
        while budget > 0 and node is not None:
            budget -= 1
            if isinstance(node, _TailIdentifier):
                body = definitions.get(node.name)
                if body is None or body is node:
                    return node
                node = body
                continue
            if isinstance(node, _TailMethodInvocation) and isinstance(node.source, _TailIdentifier):
                includes = getattr(context, "includes", None) or {}
                lib_info = includes.get(node.source.name)
                if (
                    lib_info is not None
                    and not identifier_binds_a_query_alias(context, node.source)
                    and not names_library_definition(context, node.source.name)
                ):
                    lib_func = (getattr(lib_info, "functions", None) or {}).get(node.method)
                    fn_body = getattr(lib_func, "expression", None) if lib_func is not None else None
                    if fn_body is not None and fn_body is not node:
                        node = fn_body
                        continue
            if isinstance(node, _TailFunctionRef) and "." not in (node.name or ""):
                get_fn = getattr(context, "get_function", None)
                fn_info = get_fn(node.name) if callable(get_fn) else None
                fn_body = getattr(fn_info, "expression", None) if fn_info is not None else None
                if fn_body is not None and fn_body is not node:
                    node = fn_body
                    continue
            if isinstance(node, _TailQuery):
                if getattr(node, "aggregate", None) is not None:
                    return None
                sources = getattr(node, "source", None)
                if isinstance(sources, list):
                    sources = sources[0] if len(sources) == 1 else None
                if not isinstance(sources, _TailQuerySource):
                    return None
                ret = getattr(node, "return_clause", None)
                if ret is not None:
                    ret_expr = getattr(ret, "expression", None)
                    source_alias = getattr(sources, "alias", None)
                    if not (
                        isinstance(ret_expr, _TailIdentifier)
                        and source_alias
                        and ret_expr.name == source_alias
                    ):
                        return None
                node = getattr(sources, "expression", None)
                continue
            return node
        return node

    def _set_operation_owner_type(node: Any, depth: int) -> Optional[str]:
        """Resource type named by a set operation when every leaf names the SAME type."""
        walked = _walk(node, 5)
        if isinstance(walked, _TailRetrieve):
            retrieve_type = getattr(walked, "type", None)
            return str(retrieve_type) if retrieve_type else None
        if (
            depth > 0
            and isinstance(walked, _TailBinary)
            and str(getattr(walked, "operator", "") or "").lower()
            in _SET_OPERATOR_SPELLINGS
        ):
            left_owner = _set_operation_owner_type(getattr(walked, "left", None), depth - 1)
            right_owner = _set_operation_owner_type(getattr(walked, "right", None), depth - 1)
            if left_owner is not None and left_owner == right_owner:
                return left_owner
        return None

    chain_source = _walk(collection, 5)
    if isinstance(chain_source, _TailRetrieve):
        # A resource DEFINE (`define Rows: [Condition]`): the elements are resources.
        retrieve_type = getattr(chain_source, "type", None)
        if retrieve_type:
            owner_types.append(str(retrieve_type))
    elif isinstance(chain_source, _TailBinary) and str(
        getattr(chain_source, "operator", "") or ""
    ).lower() in _SET_OPERATOR_SPELLINGS:
        # A define that is a SET OPERATION (`define U: "A" union "B"`, or nested
        # `"A" union "B" union "C"`) names the same elements as its operands. Each
        # operand is walked recursively, and this answers only when every leaf AGREES on
        # one element type: a union of different types or of projected queries keeps
        # "unknown", exactly as before this branch existed.
        set_owner = _set_operation_owner_type(chain_source, 5)
        if set_owner and set_owner not in owner_types:
            owner_types.append(set_owner)
    root_name, segments = _chain_parts(chain_source)
    root = None if root_name is None else _TailIdentifier(name=root_name)
    if isinstance(root, _TailIdentifier) and segments and schema is not None:
        element = schema.get_element_type(root.name, ".".join(segments))
        if element:
            owner_types.append(str(element))
    if infer_cql_type is not None:
        try:
            listed = str(infer_cql_type(collection))
        except Exception:  # noqa: BLE001 - typing is best effort here
            listed = ""
        if listed.startswith("List<") and listed.endswith(">"):
            owner = listed[len("List<"):-1].split("<")[0].split(".")[-1].strip()
        else:
            # A RESOURCE define is typed by the resource itself (`define Rows: [Condition]`).
            owner = listed.split("<")[0].split(".")[-1].strip()
        if owner and owner not in ("Any", "Null"):
            owner_types.append(owner)
    loaded = getattr(schema, "resources", {}) or {}
    unknown = False
    for owner in dict.fromkeys(owner_types):
        if owner in loaded:
            # A resource's element table is complete: the prefix walk answers
            # multi-segment tails authoritatively.
            return schema.is_multi_valued_element(owner, tail)
        cardinality = datatype_element_cardinality(owner, tail_segments[0])
        if cardinality is True:
            return True
        if cardinality is None or len(tail_segments) > 1:
            # Unknown datatype, or a deeper tail this table cannot step into.
            unknown = True
    return None if unknown or not owner_types else False


def _promote_fhirpath_text_list(node):
    """Rewrite a scalar 2-arg ``fhirpath_text(...)`` call to its list-valued
    projection ``from_json(fhirpath(...), '["VARCHAR"]')``.

    Multi-valued FHIR property operands (e.g. ``Patient.name.given``) lower to
    ``fhirpath_text``, which truncates to the FIRST matching node. CQL list
    operators (CQL 1.5 Appendix B §10.x) require the full element list, so
    list-operator dispatch must promote such operands. This mirrors the
    established repair for the ``in`` operator in ``_operators.py``
    ("the right side may be multi-valued (e.g., claimItem.diagnosisSequence)").
    """
    from ...translator.types import SQLLiteral

    # FHIR4-91: a navigation over a SINGLE element (`X[i].id`, `First(X).id`,
    # `(singleton from X).id`) is a scalar, not a dynamic multi-valued property. The
    # property translator marks it; promoting it would wrap a scalar into a one-element
    # list (`Length("Rows"[1].id)` answered 1 — the list length — instead of 2).
    if getattr(node, "scalar_navigation", False):
        return node

    if (
        isinstance(node, SQLFunctionCall)
        and node.name == "fhirpath_text"
        and len(node.args) == 2
    ):
        # QA-D03-003: a navigation whose static type is a list of Integer/Decimal/
        # Boolean is parsed back as that type; `["VARCHAR"]` made `T.a contains 2`
        # compare `'2'` with `2` and answer FALSE.
        element_type = getattr(node, "json_list_element_type", None)
        return SQLFunctionCall(
            name="from_json",
            args=[
                SQLFunctionCall(
                    name="fhirpath",
                    args=[_promote_source_trail(node.args[0]), node.args[1]],
                ),
                SQLLiteral(value=f'["{element_type}"]' if element_type else '["VARCHAR"]'),
            ],
        )
    return node


_SET_OPERATOR_SPELLINGS = frozenset({"union", "|", "intersect", "except"})


def _unwrap_non_strict_list_cast(node: Any) -> Any:
    """Unwrap non-strict ``X as List<T>`` casts (PR63-REV-007 / WP-59)."""
    from ...parser.ast_nodes import (
        BinaryExpression as _BinOp,
        ListTypeSpecifier as _ListTypeSpec,
    )

    seen: set[int] = set()
    while (
        isinstance(node, _BinOp)
        and id(node) not in seen
        and str(getattr(node, "operator", "")).lower() == "as"
        and not getattr(node, "strict", False)
        and isinstance(getattr(node, "right", None), _ListTypeSpec)
    ):
        seen.add(id(node))
        node = node.left
    return node


def is_included_library_property(prop: Any, context: Any) -> bool:
    """True when ``prop`` is ``IncludeAlias."DefineName"`` — and NOT a
    navigation off a same-named query alias or local library definition
    (PR63-REV-006 / WP-59)."""
    from ...parser.ast_nodes import Identifier as _Ident, Property as _Prop

    if context is None or not isinstance(prop, _Prop) or not isinstance(prop.source, _Ident):
        return False
    includes = getattr(context, "includes", None) or {}
    name = prop.source.name
    if name not in includes:
        return False
    if identifier_binds_a_query_alias(context, prop.source):
        return False
    if names_library_definition(context, name):
        return False
    return True


def _definition_stores_list_elements(meta: Any) -> bool:
    """True when a DefinitionMeta stores an element list (not CTE rows)."""
    return bool(
        meta is not None
        and getattr(meta, "stores_list_value", False)
        and not getattr(meta, "has_resource", False)
    )


def source_iterates_resource_rows(
    source_ast: Any,
    context: Any = None,
    *,
    definition_meta: Any = None,
) -> bool:
    """Single source-kind rule (PR63-REV-004 / WP-59): whether a query source
    iterates table ROWS (``True``) or JSON/scalar ELEMENTS (``False``).

    True for a retrieve, for a define reference that holds rows (resource rows
    or multi-row/scalar value CTEs such as CMS137 date defines), for an included
    library's row-shaped define reference (CMS108 ``VTE."Encounter..."``), and
    for any set operation with at least one row-shaped operand
    (``[Observation] union [Observation]`` or mixed ``"A" union [Observation]``).

    False for a list literal, ``null``, a list-typed parameter, a FHIR property
    navigation (``Patient.name``), a define (local or included) whose
    ``DefinitionMeta`` stores a list value without a resource column
    (``define "A": distinct [Observation]``, ``Helper."Names"``), and any set
    operation whose every operand is such an element source. Non-strict
    ``as List<T>`` casts unwrap to their underlying source (PR63-REV-007).
    Anything unrecognised counts conservatively as rows.
    """
    from ...parser.ast_nodes import (
        BinaryExpression as _BinOp,
        Identifier as _Identifier,
        ListExpression as _ListExpr,
        Literal as _Literal,
        Property as _Property,
        QuerySource as _QuerySource,
        Retrieve as _Retrieve,
    )

    if definition_meta is None and context is not None:
        definition_meta = getattr(context, "definition_meta", None)
    meta_map = definition_meta or {}

    stack = [source_ast]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if isinstance(node, _QuerySource):
            node = node.expression
        node = _unwrap_non_strict_list_cast(node)
        if node is None:
            return True
        node_id = id(node)
        if node_id in seen:
            continue
        seen.add(node_id)

        if isinstance(node, _Retrieve):
            return True
        if isinstance(node, _ListExpr):
            continue
        if isinstance(node, _Literal) and node.value is None:
            continue
        if isinstance(node, _Identifier):
            is_list_param = getattr(context, "is_list_typed_parameter", None)
            if callable(is_list_param) and is_list_param(node.name):
                continue
            if _definition_stores_list_elements(meta_map.get(node.name)):
                continue
            return True
        if isinstance(node, _Property):
            if is_included_library_property(node, context):
                prefixed = f"{node.source.name}.{node.path}"
                if _definition_stores_list_elements(meta_map.get(prefixed)):
                    continue
                return True
            continue
        if isinstance(node, _BinOp):
            if str(getattr(node, "operator", "")).lower() in _SET_OPERATOR_SPELLINGS:
                stack.append(node.right)
                stack.append(node.left)
                continue
            return True
        return True
    return False


def is_element_list_set_operation(
    source_ast: Any,
    definition_meta: Any = None,
    *,
    context: Any = None,
) -> bool:
    """True when a set operation iterates ELEMENTS because every operand is a list VALUE
    (``{1, 2} union {2, 3}``, ``"Givens" union "Prefixes"``,
    ``Patient.name union Patient.name``).

    The single source-kind rule (WP-42 / WP-45 / PR63-REV-004 / WP-59): delegates
    directly to :func:`source_iterates_resource_rows` so the query source hook,
    alias resolution, property navigation, and union lowering all agree.
    """
    from ...parser.ast_nodes import BinaryExpression as _BinOp

    unwrapped = _unwrap_non_strict_list_cast(source_ast)
    if not isinstance(unwrapped, _BinOp):
        return False
    if str(getattr(unwrapped, "operator", "")).lower() not in _SET_OPERATOR_SPELLINGS:
        return False
    return not source_iterates_resource_rows(
        unwrapped, context, definition_meta=definition_meta
    )


def names_library_definition(context: Any, name: str) -> bool:
    """True when ``name`` names a library-level declaration of the library.

    Used by the REV-009 rule: a QUOTED identifier names a library-level
    declaration, so the answer must not depend on whether a same-named query
    alias happens to be in scope. WP-62 widened this from expression defines
    to the OTHER library-level named declarations a quoted identifier can name
    — codes, codesystems, valuesets and parameters — after a caller query
    alias captured a quoted named code inside an expanded fluent body
    (``code "X": 'x' from "ST"`` + ``exists([Observation] X where ...)``) and
    silently compared against the aliased row instead of the code.
    """
    if not name:
        return False
    if name in (getattr(context, "promoted_definitions", None) or ()):
        return True
    if name in (getattr(context, "expression_definitions", None) or {}):
        return True
    if name in (getattr(context, "_definition_cql_asts", None) or {}):
        get_definition = getattr(context, "get_definition", None)
        if get_definition is None or get_definition(name) is not None:
            return True
    if name in (getattr(context, "codes", None) or {}):
        return True
    if name in (getattr(context, "codesystems", None) or {}):
        return True
    if name in (getattr(context, "valuesets", None) or {}):
        return True
    if name in (getattr(context, "parameters", None) or {}):
        return True
    get_definition = getattr(context, "get_definition", None)
    return bool(get_definition is not None and get_definition(name) is not None)


def identifier_binds_a_query_alias(context: Any, ident: Any) -> bool:
    """True when *ident* is bound by a lexical QUERY ALIAS in scope.

    REV-009 (CQL 1.5.3 §Queries / §Lexical): a **double-quoted** identifier names a
    library-level declaration — query aliases are unquoted and shadow only the unquoted
    spelling of their own name. So ``define "Obs": [Observation]`` beside an alias
    ``Obs`` leaves ``"Obs"`` pointing at the define, while the unquoted ``Obs`` keeps
    the lexical binding the QA-D08-002 aggregate-accumulator fix relies on.
    WP-62: the quoted-spelling exemption covers every library-level declaration
    (see ``names_library_definition``), so a quoted named code/parameter cannot
    be captured by a caller alias inside an expanded function body either.
    """
    name = getattr(ident, "name", None)
    if not name:
        return False
    if getattr(ident, "quoted", False) and names_library_definition(context, name):
        return False
    is_alias = getattr(context, "is_alias", None)
    return bool(is_alias is not None and is_alias(name))


def alias_is_bound_to_elements(context: Any, name: str) -> bool:
    """True when query alias ``name`` is bound to each ELEMENT of its source.

    The element-source registrations bind an alias to ONE column: a list LITERAL source
    (`from {1, 2, 3} N`), an element-list set operation, or the FHIR4-96 element marker
    (the alias registered as its own SQL identifier). Such an alias has no ``patient_id``
    and is not a row: a sort key naming it is the element column (WP-47), and patient
    correlation through it must fall back to the enclosing patient alias (WP-41/WP-43).
    A rows source (a retrieve, a resource define) answers False.
    """
    from ...parser.ast_nodes import ListExpression as _ListExpr

    if not name or not getattr(context, "is_alias", lambda _n: False)(name):
        return False
    get_src_ast = getattr(context, "get_alias_source_ast", None)
    source_ast = get_src_ast(name) if callable(get_src_ast) else None
    if isinstance(source_ast, _ListExpr) or is_element_list_set_operation(
        source_ast, getattr(context, "definition_meta", None), context=context
    ):
        return True
    symbol = context.lookup_symbol(name)
    if symbol is None:
        return False
    registered = getattr(symbol, "ast_expr", None)
    if getattr(registered, "name", None) and not getattr(registered, "parts", None):
        if registered.name == getattr(symbol, "table_alias", None):
            return True  # the FHIR4-96 element marker
    # An alias bound to no table and no CTE is a lambda's element parameter (the
    # per-element list path, `from Patient.name.given N`), never a row.
    return not getattr(symbol, "table_alias", None) and not getattr(symbol, "cte_name", None)


def _element_iteration_select(node) -> str | None:
    """The element alias when *node* is the wrap a query's clauses are applied to a LIST through.

    ``SELECT <expr> FROM (SELECT unnest(<list>) AS <alias>) AS _list [WHERE …] [ORDER BY …]`` — built by the
    list-literal hook and by the where-apply site for a source that is still a bare list VALUE (WP-42). Such a
    select iterates the ELEMENTS of one list; it is not a patient-keyed row source, so a consumer that partitions
    by ``patient_id`` or reads a ``resource`` column must take the list back (``_coerce_query_rows_to_list``)
    instead. Returns None for every other shape.
    """
    select = node.query if isinstance(node, SQLSubquery) else node
    if not isinstance(select, SQLSelect):
        return None
    frm = select.from_clause
    if not isinstance(frm, SQLAlias) or frm.alias != "_list":
        return None
    inner = frm.expr
    if not isinstance(inner, SQLSubquery) or not isinstance(inner.query, SQLSelect):
        return None
    columns = inner.query.columns
    if len(columns) != 1 or not isinstance(columns[0], SQLAlias):
        return None
    column = columns[0]
    if not isinstance(column.expr, SQLFunctionCall) or column.expr.name != "unnest":
        return None
    # ONE projected column: the element itself, or the query's `return` expression over it
    # (`SELECT N + 10 FROM (SELECT unnest(<list>) AS N) AS _list WHERE …`).
    if len(select.columns) != 1:
        return None
    return column.alias


def _is_list_returning_sql(node) -> bool:
    """Return True if *node* is an SQL expression that returns a list/array.

    Detects patterns like ``list_transform(...)``, ``list(...)``,
    ``(SELECT list(...) FROM ...)``, ``from_json(..., '["VARCHAR"]')``,
    or ``SQLArray`` literals.
    """
    if node is None:
        return False
    result_type = getattr(node, "result_type", None)
    if result_type is not None and str(result_type).lower().startswith("list<"):
        return True
    if isinstance(node, SQLArray):
        return True
    if isinstance(node, SQLCast) and node.target_type.endswith("[]"):
        return True
    if isinstance(node, SQLFunctionCall):
        if node.name.upper() == "COALESCE":
            return any(_is_list_returning_sql(arg) for arg in node.args)
        if node.name in ("list_transform", "list_filter", "list", "list_sort",
                         "list_distinct", "list_concat", "list_intersect", "flatten",
                         "str_split", "STR_SPLIT", "string_split",
                         "Distinct", '"Distinct"', "list_reverse", "list_slice",
                         "Skip", "Take", "Tail",
                         # CQL 2.0 list functions (FHIR-40612 etc.): Head/TailN/
                         # Slice are registered list-returning macros — a
                         # define of one of them must be marked stores_list_
                         # value or alias consumers nest the whole list
                         # (d3-EXPLORER QA-D3E-002: Length(HeadAlias) was 1).
                         "Head", "TailN", "Slice",
                         # FHIR4-135: ToChars(String) is a VARCHAR[] macro
                         # (characters in order, duplicates kept), so list
                         # consumers (Count/First/Last/indexer) must see a LIST =
                         # not a row aggregate over the whole value.
                         "ToChars",
                         "CQLListDistinctEq", "CQLListExceptEq",
                         "CQLListIntersectEq", "jsonConcat",
                         "cqlChildren", "cqlDescendants", "ExpandValueSet",
                         # Iteration 7 QA-011: expand/collapse UDF forms return
                         # a JSON array string (VARCHAR) holding the whole
                         # element list — one value per patient.
                         "expand", "expand1", "expand_points", "expand_points1",
                         "collapse_intervals", "collapse_intervals_per"):
            return True
        if node.name == "from_json" and len(node.args) >= 2:
            return True
        return False
    if isinstance(node, SQLSubquery):
        return _is_list_returning_sql(node.query)
    if isinstance(node, SQLSelect) and node.columns:
        col = node.columns[0]
        if isinstance(col, SQLAlias):
            return _is_list_returning_sql(col.expr)
        return _is_list_returning_sql(col)
    return False


def _is_fhir_r4_type_name(type_name: str | None) -> bool:
    """Return True when *type_name* names a generated FHIR R4 type."""
    if not type_name:
        return False
    bare = type_name.rsplit(".", 1)[-1]
    return bare in _FHIR_R4_TYPE_NAMES or bare.lower() in _FHIR_R4_TYPE_NAMES_BY_LOWER


def _canonical_fhir_r4_type_name(type_name: str | None) -> str | None:
    """Return the generated FHIR R4 spelling for *type_name*, if known."""
    if not type_name:
        return None
    bare = type_name.rsplit(".", 1)[-1]
    if bare in _FHIR_R4_TYPE_NAMES:
        return bare
    return _FHIR_R4_TYPE_NAMES_BY_LOWER.get(bare.lower())


def _rows_come_from_a_cte(expr) -> bool:
    """True when a translated expression's rows are read from a CTE / retrieve.

    A body that reads no CTE is PATIENT-INDEPENDENT: its rows are the same for
    every patient, so a list built from it is deterministic and needs neither
    the per-patient correlation a CTE scan adds nor the FHIR4-109 shared
    single-evaluation CTE. That distinction decides whether an element-rows
    define's list is built from the define's own BODY or from a scan of its rows
    CTE (`_lists._list_operator_full_list_source`, FHIR4-92).
    """
    from ...translator.types import SQLUnion

    if isinstance(expr, SQLAlias):
        return _rows_come_from_a_cte(expr.expr)
    if isinstance(expr, SQLIdentifier) and expr.quoted:
        return True
    if isinstance(expr, SQLUnion):
        return True
    if isinstance(expr, SQLSelect):
        return expr.from_clause is not None and _rows_come_from_a_cte(expr.from_clause)
    if isinstance(expr, SQLSubquery):
        inner = expr.query
        if isinstance(inner, SQLSelect) and inner.from_clause is not None:
            return _rows_come_from_a_cte(inner.from_clause)
        return isinstance(inner, SQLUnion)
    try:
        from ..placeholder import RetrievePlaceholder
    except ImportError:  # pragma: no cover - import cycle guard
        return False
    return isinstance(expr, RetrievePlaceholder)


def _is_list_valued_projection(expr) -> bool:
    """True when a projected expression already evaluates to a LIST value.

    Iteration 10 QA-017: the `{ <query> }` list selector lowers to
    ``SELECT COALESCE(list(...), [])`` — a scalar LIST projection.
    Re-coercing such a node (as many consumer sites do) would wrap
    ``list(list(...))`` and nest lists. Idempotence guard.
    """
    if isinstance(expr, SQLFunctionCall):
        if expr.name in ("list", "LIST"):
            return True
        if expr.name == "COALESCE" and expr.args:
            return _is_list_valued_projection(expr.args[0])
    return False


def _typed_list_cast_type(ast_node: Any) -> Optional[str]:
    """The element type of ``<expression> as List<T>``, else None.

    A cast to a list type only names the element type: the value is the (possibly empty or null)
    list the operand evaluates to. Used for define metadata (FHIR4-75: `({} as List<String>)`
    inferred as Any and the define was filed as a resource).
    """
    from ...parser.ast_nodes import BinaryExpression, ListTypeSpecifier

    if (
        isinstance(ast_node, BinaryExpression)
        and ast_node.operator == "as"
        and isinstance(ast_node.right, ListTypeSpecifier)
    ):
        return getattr(ast_node.right.element_type, "name", None) or "Any"
    return None


def _typed_list_cast_is_null(ast_node: Any) -> bool:
    """True for ``(null as List<T>)``."""
    from ...parser.ast_nodes import Literal

    return (
        _typed_list_cast_type(ast_node) is not None
        and isinstance(ast_node.left, Literal)
        and ast_node.left.value is None
    )


def _fold_start_is_typed_list(agg: Any) -> bool:
    """True when an aggregate starts from a typed null or empty list.

    ``aggregate R starting (null as List<T>)`` / ``starting ({} as List<T>)`` makes the accumulator
    a list, so the fold needs a list-typed anchor instead of the integer one a scalar accumulator
    gets (FHIR4-73: the multi-source fold cast every anchor to BIGINT and did not bind).
    """
    from ...parser.ast_nodes import (
        BinaryExpression,
        ListExpression,
        ListTypeSpecifier,
        Literal,
    )

    starting = agg.starting
    return (
        starting is not None
        and isinstance(starting, BinaryExpression)
        and starting.operator == "as"
        and isinstance(starting.right, ListTypeSpecifier)
        and (
            (isinstance(starting.left, Literal) and starting.left.value is None)
            or (isinstance(starting.left, ListExpression) and not starting.left.elements)
        )
    )


def _fold_list_start_sql(agg: Any) -> str:
    """The anchor of a list-accumulator fold: SQL NULL for ``null as List<T>`` and an empty list
    for ``{} as List<T>``."""
    from ...parser.ast_nodes import Literal

    if isinstance(agg.starting.left, Literal):
        return "CAST(NULL AS VARCHAR[])"
    return "CAST([] AS VARCHAR[])"


#: SQL type of a scalar fold's accumulator, by the CQL type of its starting value. A type that
#: is not listed keeps the starting value's own SQL type.
_FOLD_ACCUMULATOR_SQL_TYPES = {
    "Integer": "INTEGER",
    "Long": "BIGINT",
    "Decimal": "DECIMAL(38,8)",
    "String": "VARCHAR",
    "Boolean": "BOOLEAN",
    "Date": "VARCHAR",
    "DateTime": "VARCHAR",
    "Time": "VARCHAR",
}

#: An integral start whose body is statically a wider numeric type (FHIR4-76).
_FOLD_NUMERIC_WIDENING = {
    ("Integer", "Long"): "Long",
    ("Integer", "Decimal"): "Decimal",
    ("Long", "Decimal"): "Decimal",
}


def _list_element_sql_type(element_cql_type: str | None) -> str:
    """The DuckDB ARRAY type of a statically declared list element type (FHIR4-99).

    A ``(null as List<T>)`` definition stores the whole element list in its value column, and
    that column used to be cast to ``VARCHAR[]`` no matter what ``T`` said.  The definition's
    META was right (``List<Integer>``, fixed by FHIR4-75) while the column was text, so any
    consumer that took one element and did arithmetic with it was adding VARCHAR to a number:

        "L"[0] + 1                      -> Binder Error: '+(VARCHAR, INTEGER_LITERAL)'
        ("L") N return N + 1            -> the same

    There is no data to transport here — the list is statically null — so the only thing the
    column type can carry is the element type the cast just declared, and it should carry it.
    Element types that this translator transports as JSON TEXT (``Quantity``, ``Interval<T>``,
    ``Concept``, ``Any``, a tuple, ...) keep ``VARCHAR[]``: that is the representation their
    consumers already decode, and inventing a native type for them would change the transport
    rather than the type.  Reuses the fold-accumulator table so the two answers cannot drift.
    """
    base = str(element_cql_type or "").strip()
    if "<" in base:  # Interval<Date>, List<Integer>, Choice<...> — the JSON-text family
        return "VARCHAR[]"
    sql_type = _FOLD_ACCUMULATOR_SQL_TYPES.get(base)
    if sql_type is None:
        return "VARCHAR[]"
    return f"{sql_type}[]"


def _fold_accumulator_sql_type(
    start_cql_type: str | None, body_cql_type: str | None
) -> str | None:
    """The SQL type of a scalar fold's accumulator column (FHIR4-76).

    Every step's result is cast back to the accumulator's type, so the type must cover the
    whole CQL type of the starting value: an Integer start is INT32 (overflow then reaches the
    body's ``TRY`` guard and is null per spec), a Decimal start is DECIMAL(38,8). The first
    shape cast every multi-source start to BIGINT (``starting 0.5`` over six rows with
    ``R + 1`` answered 7, not 6.5) and carried a single-source accumulator inside the element
    list, so each step was rounded to the element type. An integral start whose body is
    statically Long or Decimal is widened: the body's type is what the steps compute, and
    truncating each step was silently wrong.
    """
    if start_cql_type is None:
        return None
    kind = _FOLD_NUMERIC_WIDENING.get((start_cql_type, body_cql_type), start_cql_type)
    return _FOLD_ACCUMULATOR_SQL_TYPES.get(kind)


def _fold_anchor_sql(starting_sql: str, sql_type: str | None) -> str:
    """The anchor (first accumulator value) of a scalar fold, cast to its accumulator type."""
    return starting_sql if sql_type is None else f"CAST({starting_sql} AS {sql_type})"


#: SQL transport of a list-typed fold accumulator that has NO starting value. A list
#: accumulator is a DuckDB list of the element TEXT form, exactly as the element lists are.
_FOLD_LIST_ACCUMULATOR_SQL_TYPE = "VARCHAR[]"

#: SQL types of a fold accumulator whose type comes from its BODY, for the CQL types whose
#: transport differs from the starting-value table (FHIR4-84). A Quantity accumulator travels
#: as its JSON text; the starting-value table has no Quantity entry because a Quantity ANCHOR
#: is written as the literal itself, which is already that text.
_FOLD_BODY_ACCUMULATOR_SQL_TYPES = {"Quantity": "VARCHAR"}


def _fold_body_accumulator_sql_type(body_cql_type: str | None) -> str | None:
    """The SQL type of a fold accumulator that has NO starting value, from the BODY (FHIR4-84).

    ``aggregate R: Coalesce(R, 0.0) + N`` has no anchor to take a type from, so the type comes
    from the fold body — which is the accumulator's own type, because the body's result is what
    the next step reads. Leaving the anchor untyped is not an option: DuckDB binds an untyped
    ``CAST(NULL AS ...)``/``NULL`` anchor as INTEGER and coerces every recursive step to it, so
    a Decimal body was truncated (`Coalesce(R, 0.0) + 0.5` over ``{1, 2, 3}`` answered 0, where
    the same fold with ``starting 0.0`` answers 1.5).

    None — an unknown or untyped body — leaves the fold on the older ``list_reduce`` lowering.
    """
    if not body_cql_type or body_cql_type == "Any":
        return None
    if body_cql_type.startswith("List<"):
        return _FOLD_LIST_ACCUMULATOR_SQL_TYPE
    if body_cql_type in _FOLD_BODY_ACCUMULATOR_SQL_TYPES:
        return _FOLD_BODY_ACCUMULATOR_SQL_TYPES[body_cql_type]
    return _FOLD_ACCUMULATOR_SQL_TYPES.get(body_cql_type)


def _is_patient_key_column(column) -> bool:
    """True when *column* is a row's patient-key column rather than its ELEMENT.

    A row-shaped select that already carries the patient key puts it FIRST — that is what
    ``cte_manager._add_patient_id`` prepends — so a consumer that reads ``columns[0]`` to find
    the element is reading the key on every one of those shapes (FHIR4-125).
    """
    if isinstance(column, SQLAlias):
        return column.alias == "patient_id"
    if isinstance(column, SQLQualifiedIdentifier):
        return bool(column.parts) and column.parts[-1] == "patient_id"
    if isinstance(column, SQLIdentifier):
        return column.name == "patient_id"
    return False


def _row_element_column(columns):
    """The ELEMENT column of a row-shaped select, or None when it is not unambiguous.

    ``columns[0]`` is the element only while the select is single-column. A multi-source
    query's ``return`` materializes ``(patient_id, <value>)`` (``_query.py``'s
    ``_multi_return_sql`` branch), so the element is the one column that is not the key.
    """
    if len(columns) < 2:
        return None
    non_keys = [c for c in columns if not _is_patient_key_column(c)]
    return non_keys[0] if len(non_keys) == 1 else None


def _coerce_query_rows_to_list(node):
    """Convert a row-producing single-column query into a scalar DuckDB list."""
    inner_select = None
    if isinstance(node, SQLSubquery) and isinstance(node.query, SQLSelect):
        inner_select = node.query
    elif isinstance(node, SQLSelect):
        inner_select = node

    if inner_select is None or not inner_select.columns:
        return node

    # FHIR4-125: a select that already carries the patient key (`(patient_id, value)`) is
    # NOT single-column, and its `columns[0]` is the KEY. Projecting that made the element
    # list hold patient ids: `Count(from "G" Y, "Ids" Z return Y)` answered 1 for a patient
    # with two names because every element was their own (deduped) patient id. The element
    # column is the one that is not the key.
    _element_col = _row_element_column(inner_select.columns)
    first_col = _element_col if _element_col is not None else inner_select.columns[0]
    if isinstance(first_col, tuple):
        first_expr = first_col[0]
    elif isinstance(first_col, SQLAlias):
        first_expr = first_col.expr
    else:
        first_expr = first_col

    # Idempotence (iteration 10 QA-017): a projection that already
    # evaluates to a LIST value needs no rows-to-list coercion.
    if _is_list_valued_projection(first_expr):
        return node

    value_alias = "__cql_list_value"

    # QA-D3E-001: a star projection (`SELECT * FROM "CTE" AS X`) cannot be
    # re-projected as `SELECT * AS __cql_list_value` — the alias renames
    # EVERY expanded column and DuckDB resolves the qualified reference to
    # the FIRST one (patient_id), so the element list silently holds
    # patient ids instead of values. Callers with schema context must
    # rewrite the star to the CTE's element column first (see the
    # count-unnest leaf loop in _functions.py); coerce never aliases a
    # star and degrades to no-op so mis-shapes fail loudly downstream.
    _first_is_star = (
        isinstance(first_expr, SQLIdentifier) and first_expr.name == "*"
    ) or (
        isinstance(first_expr, SQLQualifiedIdentifier)
        and first_expr.parts[-1] == "*"
    )
    if _first_is_star:
        return node

    # QA-D3H-001: a query used as a query source lowers to a one-row-per-
    # element projection whose WHERE/HAVING/ORDER BY may reference the
    # PROJECTED ALIAS (DuckDB allows alias references in WHERE):
    #   SELECT <cast> AS Q FROM "Observation" O WHERE Q IS NOT NULL AND ...
    # Re-projecting the column as __cql_list_value while copying the WHERE
    # verbatim drops the alias column and yields
    # "Referenced column Q not found". When any trailing clause references
    # the alias, nest the ORIGINAL select as a derived table instead and
    # project the qualified alias column — semantically equivalent and the
    # alias binding survives.
    _first_alias = first_col.alias if isinstance(first_col, SQLAlias) else None
    if _first_alias:
        def _sql_references_name(node, name: str) -> bool:
            if node is None:
                return False
            if isinstance(node, (list, tuple)):
                return any(_sql_references_name(e, name) for e in node)
            if isinstance(node, SQLIdentifier):
                return node.name == name
            if isinstance(node, SQLQualifiedIdentifier):
                return name in node.parts
            stack = [node]
            seen = set()
            while stack:
                cur = stack.pop()
                if id(cur) in seen:
                    continue
                seen.add(id(cur))
                if isinstance(cur, SQLIdentifier) and cur.name == name:
                    return True
                if isinstance(cur, SQLQualifiedIdentifier) and name in cur.parts:
                    return True
                for value in vars(cur).values():
                    if hasattr(value, "__dict__"):
                        stack.append(value)
                    elif isinstance(value, (list, tuple)):
                        stack.extend(
                            e for e in value if hasattr(e, "__dict__")
                        )
            return False

        _trailing = (inner_select.where, inner_select.having,
                     inner_select.order_by, inner_select.group_by)
        if any(_sql_references_name(clause, _first_alias) for clause in _trailing):
            _qualified = SQLQualifiedIdentifier(
                parts=["_cql_row_source", _first_alias]
            )
            return SQLSubquery(query=SQLSelect(
                columns=[SQLFunctionCall(
                    name="COALESCE",
                    args=[
                        SQLFunctionCall(name="list", args=[_qualified]),
                        SQLArray([]),
                    ],
                )],
                from_clause=SQLAlias(
                    expr=SQLSubquery(query=inner_select),
                    alias="_cql_row_source",
                ),
            ))

    # Engine-backlog: DISTINCT (the CQL default `return` de-dup at the
    # definition root) reorders rows hash-wise, scrambling list() order
    # against order-sensitive comparison. With no explicit ORDER BY, order
    # the aggregate by the element so deduped lists come out deterministic
    # (source-order for already-ordered literals, ascending otherwise).
    _order_elem = first_expr if (inner_select.distinct and not inner_select.order_by) else None
    projected = SQLSelect(
        columns=[SQLAlias(expr=first_expr, alias=value_alias)],
        from_clause=inner_select.from_clause,
        joins=inner_select.joins,
        where=inner_select.where,
        group_by=inner_select.group_by,
        having=inner_select.having,
        order_by=inner_select.order_by,
        limit=inner_select.limit,
        distinct=inner_select.distinct,
    )
    value_ref = SQLQualifiedIdentifier(parts=["_cql_list_source", value_alias])
    if _order_elem is not None:
        _list_call = SQLFunctionCall(
            name="list",
            args=[value_ref],
            order_by=[(value_ref, "ASC")],
        )
    else:
        _list_call = SQLFunctionCall(name="list", args=[value_ref])
    return SQLSubquery(query=SQLSelect(
        columns=[SQLFunctionCall(
            name="COALESCE",
            args=[
                _list_call,
                SQLArray([]),
            ],
        )],
        from_clause=SQLAlias(
            expr=SQLSubquery(query=projected),
            alias="_cql_list_source",
        ),
    ))


def _list_has_order_by(node) -> bool:
    """Return True if *node* contains a list() aggregate with ORDER BY.

    Backbone UNNEST queries produce ``list(x ORDER BY sort_key)`` which
    already sorts correctly.  Callers can use this to avoid adding a
    redundant (and incorrect) ``list_sort`` wrapper.
    """
    if node is None:
        return False
    if isinstance(node, SQLFunctionCall):
        if node.name == "list" and node.order_by:
            return True
        return False
    if isinstance(node, SQLSubquery):
        return _list_has_order_by(node.query)
    if isinstance(node, SQLSelect) and node.columns:
        col = node.columns[0]
        if isinstance(col, SQLAlias):
            return _list_has_order_by(col.expr)
        return _list_has_order_by(col)
    return False


def _contains_sql_subquery(node) -> bool:
    """Return True if *node* (an SQL AST) contains any SQLSelect / SQLSubquery."""
    if node is None:
        return False
    if isinstance(node, (SQLSelect, SQLSubquery)):
        return True
    if isinstance(node, SQLFunctionCall):
        return (
            any(_contains_sql_subquery(a) for a in node.args)
            or any(_contains_sql_subquery(k) for k, _d in (node.order_by or []))
        )
    if isinstance(node, SQLBinaryOp):
        return _contains_sql_subquery(node.left) or _contains_sql_subquery(node.right)
    if isinstance(node, SQLUnaryOp):
        return _contains_sql_subquery(node.operand)
    if isinstance(node, SQLCase):
        for cond, then in node.when_clauses:
            if _contains_sql_subquery(cond) or _contains_sql_subquery(then):
                return True
        return _contains_sql_subquery(node.else_clause)
    if isinstance(node, SQLAlias):
        return _contains_sql_subquery(node.expr)
    if isinstance(node, SQLCast):
        return _contains_sql_subquery(node.expression)
    if isinstance(node, SQLExists):
        return True
    if isinstance(node, SQLNamedArg):
        return _contains_sql_subquery(node.value)
    if isinstance(node, SQLInterval):
        return _contains_sql_subquery(node.low) or _contains_sql_subquery(node.high)
    _list_types = (SQLList,) if SQLList is not None else ()
    if isinstance(node, (SQLArray, *_list_types)):
        items = getattr(node, 'elements', None) or getattr(node, 'items', None) or []
        return any(_contains_sql_subquery(i) for i in items)
    return False


def _ensure_scalar_body(node):
    """Ensure an SQL expression is scalar (single-value) for use in list().

    When a lambda body is a subquery with multiple columns (e.g., SELECT *
    returning patient_id, resource), reduce it to a single column.
    """
    inner = node
    if isinstance(inner, SQLSubquery):
        inner = inner.query
    if isinstance(inner, SQLSelect) and inner.columns:
        has_star = any(
            isinstance(c, SQLIdentifier) and c.name == "*"
            for c in inner.columns
        )
        if has_star or len(inner.columns) > 1:
            new_select = SQLSelect(
                columns=[SQLIdentifier(name="resource")],
                from_clause=inner.from_clause,
                where=inner.where,
                joins=inner.joins,
                group_by=inner.group_by,
                having=inner.having,
                order_by=inner.order_by,
                limit=inner.limit,
                distinct=inner.distinct,
            )
            if isinstance(node, SQLSubquery):
                return SQLSubquery(query=new_select)
            return new_select
    return node


# ---------------------------------------------------------------------------
# Module-level constants shared across mixin modules
# ---------------------------------------------------------------------------

# CQL to SQL operator mappings
BINARY_OPERATOR_MAP = {
    # Arithmetic
    "+": "+",
    "-": "-",
    "*": "*",
    "/": "/",
    "div": "/",  # Integer division - handled specially
    "mod": "%",
    "^": "pow",  # Power function
    # Comparison
    "=": "=",
    "!=": "!=",
    "<>": "!=",
    "<": "<",
    "<=": "<=",
    ">": ">",
    ">=": ">=",
    # Logical
    "and": "AND",
    "or": "OR",
    "xor": "XOR",  # DuckDB supports XOR
    "implies": None,  # Handled specially: NOT A OR B
    # String
    "&": "||",  # String concatenation
    # Null handling
    "is": "IS",
    "is not": "IS NOT",
    # Membership
    "in": "IN",
    "contains": None,  # Handled specially
    # Pattern matching
    "like": "LIKE",
    "matches": "regexp_matches",  # Regex matching
    # Interval
    "properly includes": None,  # Handled specially
    "includes": None,  # Handled specially
    "overlaps": None,  # Handled specially - calls intervalOverlaps UDF
    "during": None,  # Handled specially - calls intervalContains UDF
    "before": None,  # Handled specially
    "after": None,  # Handled specially
    "starts": None,  # Handled specially
    "ends": None,  # Handled specially
    "meets": None,  # Handled specially
    "properly included in": None,
    "included in": None,
    # NOTE (FHIR4-43): there is deliberately no "properly contains" entry.
    # CQL has no such operator (the point reads are `properly includes` /
    # `properly included in`), and listing it here as "handled specially"
    # was false — no dispatch site handled it, so the raw text reached
    # DuckDB. The parser now rejects the spelling outright.
    "meets before": None,
    "meets after": None,
    "overlaps before": None,
    "overlaps after": None,
    "width": None,
    # Date/time comparison
    "same or before": None,
    "same or after": None,
    "same": None,
}

UNARY_OPERATOR_MAP = {
    "not": "NOT",
    "is null": "IS NULL",
    "is not null": "IS NOT NULL",
    "exists": None,  # Handled specially
    "-": "-",
    "+": "+",
}


def _resolve_library_code_constant(library_name: str, constant_name: str, context=None) -> Optional[str]:
    """Resolve a library code constant to its literal value.

    Resolves against the OWNING library's parsed AST first — the global
    ``context.codes`` table is populated by copying included-library codes
    under their bare names, so with two included libraries declaring the
    same code NAME (e.g. Status and FHIRCommon both declare "confirmed"),
    the global table holds whichever registered last and a qualified
    ``A."shared"`` could silently resolve to library B's code value.
    Falls back to the global table only when the library's AST is
    unavailable. Returns None if not found — caller must handle non-code
    references (e.g., definitions).
    """
    if context is not None and hasattr(context, 'includes'):
        lib_info = context.includes.get(library_name)
        if lib_info and hasattr(lib_info, 'library_ast') and lib_info.library_ast:
            for code_def in lib_info.library_ast.codes:
                if code_def.name == constant_name:
                    return code_def.code

    if context is not None and hasattr(context, 'codes'):
        code_info = context.codes.get(constant_name)
        if code_info is not None:
            return code_info.get("code")

    return None


def _get_qicore_extension_fhirpath(registry, resource_type: Optional[str], prop_name: str) -> Optional[str]:
    """Look up a QICore extension FHIRPath expression via ProfileRegistry.

    Tries resource-type-qualified lookup first (e.g. "ServiceRequest.recorded"),
    then falls back to scanning all entries matching the property name for
    cases where the resource type is unknown at translation time.

    Returns a FHIRPath string like
    ``extension.where(url='...').valueDateTime``, or None if not an extension property.
    """
    if registry is None:
        return None
    if resource_type:
        ext = registry.get_extension_info(resource_type, prop_name)
        if ext is not None:
            escaped_url = escape_fhirpath_string_literal(ext.url)
            return f"extension.where(url='{escaped_url}').value{ext.value_type}"
    for key, entry in registry._property_extensions.items():
        if key.split(".", 1)[-1] == prop_name:
            escaped_url = escape_fhirpath_string_literal(entry["url"])
            return f"extension.where(url='{escaped_url}').value{entry['value_type']}"
    return None


# Canonical set of functions returning a JSON-array-string list. Shared by
# the aggregate lowering (_functions.py) and _coerce_json_list_source — keep
# ONE definition (REV-002 drift doctrine; code review L-2, v0.0.25).
JSON_LIST_SOURCE_FUNCS = frozenset(
    {
        "collapse_intervals",
        "collapse_intervals_per",
        "expand",
        "expand1",
        "expand_points",
        "expand_points1",
    }
)

# Backwards-compatible alias for existing importers.
_JSON_LIST_SOURCE_FUNCS = JSON_LIST_SOURCE_FUNCS


def _expand_point_element_sql_type(point_type):
    """The SQL element type of the JSON array ``expand()`` produces.

    CQL 1.5 §19.10: ``expand(argument Interval<T>, per Quantity) List<T>``. The
    list travels as a JSON array, so a numeric point type must be parsed back as
    a NUMBER or a typed needle never equals its text form; Date/DateTime/Time
    and Quantity keep their JSON text (that IS the transport their consumers
    decode). ``None`` means "not statically known" — the caller then decides
    from the data at run time.
    """
    bare = str(point_type or "").strip()
    if bare.startswith("Interval<") and bare.endswith(">"):
        bare = bare[len("Interval<"):-1]
    bare = bare.split(".")[-1].strip()
    if bare in ("Integer", "Long", "Decimal"):
        return "DOUBLE"
    if bare in ("Date", "DateTime", "Time", "Quantity", "String", "Boolean"):
        return "VARCHAR"
    return None


def _coerce_json_list_source(node, element_type=None):
    """Rewrite a JSON-array-string list function call to a native DuckDB list.

    ``collapse_intervals``/``collapse_intervals_per``/``expand*`` return a JSON
    array text (VARCHAR), not a list. List consumers that call DuckDB list
    functions/macros directly (``CQLListEqualEq``, ``CQLListContainsEq``,
    ``array_length``) binder-error on the raw VARCHAR. This extends the CQL-15
    HISTORIAN JSON-list doctrine (``_JSON_LIST_FUNCS`` in ``_functions.py``,
    the LIST_EXTRACT wrap in ``_lists.py``) to the list equality/membership
    lowering sites (D3 EXPLORER 2026-11-17).

    QA-D03-002/003/004 (v0.0.29): this is the ONE place every list consumer
    must route a JSON-array source through. Half of them did
    (``in``/``contains``/``includes``/the list equalities) while
    ``Take``/``Skip``/``Tail``/``Length``/the indexer/``Distinct``/the
    aggregates/``union`` did not, so those character-sliced the text
    (``Take(expand …, 1)`` -> ``'['``) or binder-failed.

    The ELEMENT type matters as much as the coercion: ``expand`` of an
    Integer interval is ``List<Integer>`` (CQL 1.5 §19.10 ``Expand`` returns
    ``List<T>``), but a ``["VARCHAR"]`` cast turns 1 into ``'1'`` and a typed
    needle never equals it (``1 in expand Interval[1, 2] per 1`` was FALSE).
    The expand lowering annotates its call with the point type it expanded
    (``json_list_element_type``); anything still unknown decides from the
    first element's JSON type at run time.
    """
    from ...translator.types import (
        SQLBinaryOp,
        SQLCase,
        SQLFunctionCall,
        SQLLiteral,
        SQLRaw,
    )

    if not (
        isinstance(node, SQLFunctionCall) and node.name in _JSON_LIST_SOURCE_FUNCS
    ):
        # Idempotent by construction: only the UDF names above are wrapped, so
        # an already-coerced `from_json(<udf>, ...)` source falls through
        # unchanged (a second wrap would not bind).
        return node

    target = element_type or getattr(node, "json_list_element_type", None)
    if target:
        return SQLFunctionCall(
            name="from_json", args=[node, SQLLiteral(value=f'["{target}"]')]
        )
    if node.name in ("collapse_intervals", "collapse_intervals_per", "expand", "expand1"):
        # Collapse and the list-of-intervals `expand` overloads yield INTERVALS
        # (JSON objects); their text is the transport. The structure is a
        # CONSTANT: the run-time sniff below does not bind once the call
        # depends on a row (CMS871, "JSON structure must be a constant").
        return SQLFunctionCall(
            name="from_json", args=[node, SQLLiteral(value='["VARCHAR"]')]
        )
    # Dynamic point type: a numeric expansion compares numerically, a temporal
    # one keeps its ISO text.
    numeric_first = SQLBinaryOp(
        operator="IN",
        left=SQLFunctionCall(
            name="json_type",
            args=[
                SQLFunctionCall(
                    name="json_extract", args=[node, SQLLiteral(value="$[0]")]
                )
            ],
        ),
        right=SQLRaw(
            raw_sql=(
                "('UBIGINT', 'BIGINT', 'HUGEINT', 'DOUBLE', "
                "'SIGNED', 'INTEGER')"
            )
        ),
    )
    return SQLFunctionCall(
        name="from_json",
        args=[
            node,
            SQLCase(
                when_clauses=[(numeric_first, SQLLiteral(value='["DOUBLE"]'))],
                else_clause=SQLLiteral(value='["VARCHAR"]'),
            ),
        ],
    )


def simple_retrieve_query(query, require_retrieve: bool = True):
    """The ``(sources, alias, return_clause)`` of a SIMPLE query, else ``None``.

    Simple: ONE source, at most a `where`, no let / relationship / `with` / aggregate, and
    no return or a return of the alias itself. With ``require_retrieve`` the source
    expression must be a Retrieve (the expanded call); without it the source may still be
    a function parameter (the un-expanded body).
    """
    from ...parser.ast_nodes import Identifier, Query, QuerySource, Retrieve

    if not isinstance(query, Query):
        return None
    if query.let_clauses or query.relationships or query.with_clauses or query.aggregate:
        return None
    sources = query.source if isinstance(query.source, list) else [query.source]
    if len(sources) != 1 or not isinstance(sources[0], QuerySource):
        return None
    if require_retrieve and not isinstance(sources[0].expression, Retrieve):
        return None
    alias = sources[0].alias
    returned = query.return_clause
    if returned is not None and not (
        isinstance(returned.expression, Identifier) and returned.expression.name == alias
    ):
        return None
    return sources, alias, returned
