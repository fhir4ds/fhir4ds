"""Query translation mixin for CQL to SQL."""
from __future__ import annotations

import copy
import dataclasses
from collections import Counter
from typing import TYPE_CHECKING, Any, Optional, Tuple

from ...parser.ast_nodes import (
    BinaryExpression,
    QualifiedIdentifier,
    ChoiceTypeSpecifier,
    CodeSelector,
    DateTimeLiteral,
    FunctionRef,
    Identifier,
    InstanceExpression,
    Interval,
    IntervalTypeSpecifier,
    ListExpression,
    ListTypeSpecifier,
    Literal,
    MethodInvocation,
    NamedTypeSpecifier,
    Property,
    Quantity,
    Query,
    QuerySource,
    Retrieve,
    TimeLiteral,
    TupleExpression,
    TupleTypeSpecifier,
    UnaryExpression,
)
from ...errors import TranslationError
from ...translator.context import ExprUsage, RowShape
from ...translator.function_inliner import ParameterPlaceholder
from ...translator.placeholder import (
    RetrievePlaceholder,
    contains_placeholder,
    find_all_placeholders,
)
from ...translator.types import (
    SQLAlias,
    SQLArray,
    SQLBinaryOp,
    SQLCase,
    SQLCast,
    SQLExists,
    SQLExpression,
    SQLFunctionCall,
    SQLIdentifier,
    SQLJoin,
    SQLLambda,
    SQLLambda2,
    SQLLiteral,
    SQLNull,
    SQLQualifiedIdentifier,
    SQLRaw,
    SQLRecursiveFold,
    SQLSelect,
    SQLStructFieldAccess,
    SQLSubquery,
    SQLUnaryOp,
    SQLUnion,
    SQLIntersect,
    SQLExcept,
)
from ...translator.expressions._utils import (
    JSON_LIST_SOURCE_FUNCS,
    _canonical_fhir_r4_type_name,
    _coerce_json_list_source,
    _contains_sql_subquery,
    _ensure_scalar_body,
    _fold_accumulator_sql_type,
    _fold_anchor_sql,
    _fold_body_accumulator_sql_type,
    _fold_list_start_sql,
    _fold_start_is_typed_list,
    _is_list_returning_sql,
    _unwrap_non_strict_list_cast,
    is_element_list_set_operation,
    is_included_library_property,
)

# CQL 1.5 Appendix B aggregate functions whose result type IS their argument's
# element type (Min/Max/Sum/Avg/Median/Mode/Product/StdDev/Variance/…).
# `Count` and the AllTrue/AnyTrue family are excluded on purpose: they answer
# Integer/Boolean regardless of the element type.
_ELEMENT_TYPED_AGGREGATES = frozenset({
    "min",
    "max",
    "sum",
    "avg",
    "average",
    "median",
    "mode",
    "product",
    "stddev",
    "populationstddev",
    "variance",
    "populationvariance",
    "geometricmean",
})

# Spec-published FHIR resource types (valueset-resource-types R4-R6 superset)
# used to validate CQL retrieve primary source types at translation time.
# Lazily imported to avoid a hard cql -> viewdef package dependency.
_SPEC_RETRIEVE_RESOURCE_TYPES: frozenset = frozenset()


def _spec_resource_types() -> frozenset:
    global _SPEC_RETRIEVE_RESOURCE_TYPES
    if not _SPEC_RETRIEVE_RESOURCE_TYPES:
        from ....viewdef.metadata import KNOWN_FHIR_RESOURCE_TYPES
        _SPEC_RETRIEVE_RESOURCE_TYPES = KNOWN_FHIR_RESOURCE_TYPES
    return _SPEC_RETRIEVE_RESOURCE_TYPES


def _retrieve_resource_type_from_cte_name(cte_name: Optional[str]) -> Optional[str]:
    """The FHIR resource type a RETRIEVE CTE name denotes, else ``None``.

    Retrieve CTEs are named ``"<ResourceType>: <terminology>"`` (phase 2 adds the
    profile in parentheses); a definition/pre-computed CTE has no such prefix.
    Used to recover the resource type of an alias whose query source is a
    MethodInvocation, where no receiver type can be inferred.
    """
    if not cte_name:
        return None
    prefix, sep, _rest = cte_name.partition(": ")
    if not sep:
        return None
    return prefix if prefix in _spec_resource_types() else None

if TYPE_CHECKING:
    from ...translator.context import SQLTranslationContext
    from ...translator.expressions import ExpressionTranslator


_CANONICAL_URL_SCHEMES = ("http://", "https://", "urn:")


def _is_canonical_url_reference(name: str) -> bool:
    """Return True if ``name`` is shaped like a canonical URL or URN."""
    return name.strip().lower().startswith(_CANONICAL_URL_SCHEMES)


def _validate_unresolved_retrieve_terminology(
    reference: str,
    resource_type: Optional[str],
    context,
    *,
    is_string_literal: bool = False,
) -> None:
    """Fail loudly when an unresolved retrieve terminology operand is empty or a canonical URL.

    Per CQL 1.5.3 / 2.0 (Author's Guide §Retrieves; Developer's Guide §Identifier
    Resolution; Language Semantics §Retrieves; Appendix A `retrieve`), the
    ``: terminology`` slot accepts only declared terminology (valueset, code,
    codesystem) or code expressions — never an empty string, never a FHIR profile
    canonical, and never an undeclared URL. Passing an empty string silently drops
    the filter (over-inclusion), and passing an unresolved URL through to
    ``in_valueset`` silently answers 0 rows (WP-56).
    """
    cleaned = reference.strip()
    retrieve_label = (
        f"[{resource_type}: {reference!r}]" if resource_type else repr(reference)
    )
    if not cleaned:
        raise TranslationError(
            f"Empty terminology reference {reference!r} in retrieve {retrieve_label}: "
            f"specify a declared valueset, code, or codesystem identifier."
        )

    if not _is_canonical_url_reference(cleaned):
        return

    registry = getattr(context, "profile_registry", None)
    models_in_scope = (
        context.models_in_scope() if hasattr(context, "models_in_scope") else None
    )
    profile_info = (
        registry.lookup_profile_url(cleaned, preferred_models=models_in_scope)
        if registry is not None
        else None
    )
    if profile_info is not None:
        base_type, type_alias = profile_info
        if type_alias and base_type and type_alias != base_type:
            hint = (
                f" Use the profiled type [{type_alias}] in the retrieve type "
                f"position (with an appropriate `using` declaration) instead of "
                f"placing a profile canonical in the terminology position."
            )
        elif base_type:
            hint = (
                f" Use the type [{base_type}] in the retrieve type position "
                f"instead of placing a profile canonical in the terminology position."
            )
        else:
            hint = (
                " Specify FHIR profiles in the retrieve type position via `using` "
                "instead of placing a profile canonical in the terminology position."
            )
        raise TranslationError(
            f"Unresolvable terminology reference {reference!r} in retrieve "
            f"{retrieve_label}: {reference!r} is a known FHIR profile canonical, "
            f"not a declared valueset or code.{hint}"
        )

    cleaned_base = cleaned.split("#", 1)[0].split("|", 1)[0]
    matching_vs = sorted(
        vs_name
        for vs_name, vs_url in getattr(context, "valuesets", {}).items()
        if isinstance(vs_url, str) and vs_url.split("|", 1)[0] == cleaned_base
    )
    if is_string_literal:
        reason = (
            f"String literal canonical URL {reference!r} cannot be used directly "
            f"in retrieve terminology position {retrieve_label}."
        )
    else:
        reason = (
            f"Unresolvable canonical URL {reference!r} in retrieve terminology "
            f"position {retrieve_label}: it matches no declared valueset, code, "
            f"or codesystem in scope."
        )
    if matching_vs:
        suggestion = (
            f' Did you mean the declared valueset "{matching_vs[0]}"? '
            f'Reference it by its declared quoted identifier (e.g., '
            f'[{resource_type or "Resource"}: "{matching_vs[0]}"]).'
        )
    else:
        suggestion = (
            f" Declare it with `valueset \"<Name>\": '{cleaned}'` "
            f"(or `code` / `codesystem`) and reference it by its declared "
            f"quoted identifier."
        )
    raise TranslationError(f"{reason}{suggestion}")


def _resolve_retrieve_code_selector(
    selector: CodeSelector,
    context,
    resource_type: Optional[str] = None,
) -> str:
    """Resolve a ``Code '...' from "..."`` selector in a retrieve terminology slot.

    Rejects an undeclared canonical URL or empty string in ``selector.system``
    rather than letting it leak into ``urn:cql:code:<url>|<code>`` (0 rows).
    """
    system_name = selector.system
    if isinstance(system_name, str) and system_name in context.codesystems:
        cs_url = context.codesystems[system_name]
    else:
        if isinstance(system_name, str):
            _validate_unresolved_retrieve_terminology(
                system_name, resource_type, context
            )
        cs_url = system_name
    return f"urn:cql:code:{cs_url}|{selector.code}"


def _extract_code_ref_name(expr) -> Optional[str]:
    """Extract the declared code identifier name from a retrieve code operand."""
    if isinstance(expr, Identifier):
        return expr.name
    if isinstance(expr, Property) and isinstance(
        getattr(expr, "source", None), Identifier
    ):
        return expr.path
    if isinstance(expr, QualifiedIdentifier) and expr.parts:
        return expr.parts[-1]
    return None


def _validate_retrieve_list_terminology(
    list_expr: ListExpression,
    resource_type: Optional[str],
    context,
) -> None:
    """Validate elements of a list literal in a retrieve terminology slot, then reject it.

    QA-D08-006 (v0.0.30): inspect each element first so unresolvable canonical
    URLs / empty strings / profile canonicals surface the specific WP-56
    diagnostic, then raise a typed ``TranslationError`` rather than falling
    through to ``str(list_expr)`` and leaking Python AST ``repr()`` into SQL.
    """
    for elem in list_expr.elements or []:
        if isinstance(elem, CodeSelector):
            _resolve_retrieve_code_selector(
                elem, context, resource_type=resource_type
            )
        elif isinstance(elem, Literal) and isinstance(elem.value, str):
            _validate_unresolved_retrieve_terminology(
                elem.value, resource_type, context, is_string_literal=True
            )
        else:
            elem_name = _extract_code_ref_name(elem)
            if elem_name is None:
                raise TranslationError(
                    f"Unsupported element {type(elem).__name__} in retrieve "
                    f"terminology list for [{resource_type or 'Resource'}]: "
                    "use a declared valueset, code, or codesystem identifier."
                )
            if (
                elem_name not in context.valuesets
                and elem_name not in context.codes
            ):
                _validate_unresolved_retrieve_terminology(
                    elem_name, resource_type, context
                )
    raise TranslationError(
        f"Inline list literal in retrieve terminology position for "
        f"[{resource_type or 'Resource'}] is not supported: declare a "
        f"`valueset` or `code` and reference it by its quoted identifier."
    )


def resolve_retrieve_terminology(
    terminology,
    context,
    resource_type: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], bool]:
    """Resolve a retrieve's primary terminology AST node to ``(valueset, code_property, equivalent)``.

    Shared by ``_translate_retrieve`` (``_query.py``) and
    ``_retrieve_promotion_source`` (``translator.py``) so primary-filter
    resolution and unresolvable-canonical validation cannot drift.
    """
    valueset: Optional[str] = None
    code_property: Optional[str] = None
    equivalent_terminology = False

    if terminology is None:
        return None, None, False

    valueset_name: Optional[str] = None
    is_string_literal = False

    if isinstance(terminology, str):
        valueset_name = terminology
    elif isinstance(terminology, CodeSelector):
        valueset = _resolve_retrieve_code_selector(
            terminology, context, resource_type=resource_type
        )
    elif isinstance(terminology, Identifier):
        valueset_name = terminology.name
    elif isinstance(terminology, Literal) and isinstance(terminology.value, str):
        valueset_name = terminology.value
        is_string_literal = True
    elif isinstance(terminology, Property) and isinstance(
        getattr(terminology, "source", None), Identifier
    ):
        # Library-qualified code/valueset reference in a retrieve:
        # [Task: USQualityCoreCommon."Fulfill"]. The include handler merges
        # included libraries' codes and valuesets into this context BY NAME,
        # so the qualified form resolves through the last path segment.
        valueset_name = terminology.path
    elif isinstance(terminology, QualifiedIdentifier) and terminology.parts:
        valueset_name = terminology.parts[-1]
    elif isinstance(terminology, ListExpression):
        _validate_retrieve_list_terminology(terminology, resource_type, context)
    elif isinstance(terminology, BinaryExpression) and terminology.operator in (
        "in",
        "~",
        "=",
        "contains",
        "~in",
        "~contains",
    ):
        # Handle: [Resource: codePath in "ValueSet Name"]
        # Handle: [Resource: code = "Code Name"]
        # Handle: [Resource: codePath contains "Code Name"]
        # CQL 2.0 (FHIR-31392/31675): [Resource: codePath ~in "VS"]
        #   — equivalent-based ValueSet membership on the path.
        # CQL 2.0 (FHIR-31392): [Resource: codePath ~contains "Code"]
        #   — the element at codePath equivalently-contains the declared code.
        equivalent_terminology = terminology.operator in ("~in", "~contains")
        left = terminology.left
        if isinstance(left, Identifier):
            code_property = left.name
        right = terminology.right
        if terminology.operator == "~contains":
            if isinstance(right, CodeSelector):
                valueset = _resolve_retrieve_code_selector(
                    right, context, resource_type=resource_type
                )
            else:
                right_name = _extract_code_ref_name(right)
                code_info = context.codes.get(right_name) if right_name else None
                if code_info:
                    cs_name = code_info.get("codesystem", "")
                    cs_url = context.codesystems.get(cs_name, cs_name)
                    code_val = code_info.get("code", "")
                    valueset = f"urn:cql:code:{cs_url}|{code_val}"
                else:
                    if isinstance(right, Literal) and isinstance(right.value, str):
                        _validate_unresolved_retrieve_terminology(
                            right.value, resource_type, context, is_string_literal=True
                        )
                    elif right_name is not None:
                        _validate_unresolved_retrieve_terminology(
                            right_name, resource_type, context
                        )
                    raise TranslationError(
                        f"Retrieve '~contains' comparator requires a declared "
                        f"code reference on the right side; got "
                        f"{right!r}. Declare it with `code \"name\": 'value' "
                        f"from \"CodeSystem\"` and reference it by quoted "
                        f"identifier: [Resource: path ~contains \"name\"]."
                    )
        elif isinstance(right, CodeSelector):
            valueset = _resolve_retrieve_code_selector(
                right, context, resource_type=resource_type
            )
        else:
            if isinstance(right, Identifier):
                valueset_name = right.name
            elif isinstance(right, Literal) and isinstance(right.value, str):
                valueset_name = right.value
                is_string_literal = True
            elif isinstance(right, Property) and isinstance(
                getattr(right, "source", None), Identifier
            ):
                valueset_name = right.path
            elif isinstance(right, QualifiedIdentifier) and right.parts:
                valueset_name = right.parts[-1]
            elif isinstance(right, ListExpression):
                _validate_retrieve_list_terminology(right, resource_type, context)
            else:
                raise TranslationError(
                    f"Unsupported terminology operand {type(right).__name__} in "
                    f"retrieve [{resource_type or 'Resource'}]: expected a declared "
                    "valueset, code, codesystem, or Code selector."
                )
            # QA-019 (iter 3, 2026-09-28): right operand naming a declared
            # CODESYSTEM means the LEFT operand is the code VALUE — resolve to
            # direct-code membership instead of the in_valueset path.
            if (
                not is_string_literal
                and valueset_name is not None
                and valueset_name not in context.valuesets
                and valueset_name not in context.codes
            ):
                cs_url = context.codesystems.get(valueset_name)
                if cs_url is not None:
                    left_value = (
                        left.value
                        if isinstance(left, Literal)
                        else getattr(left, "name", None)
                    )
                    if isinstance(left_value, str):
                        valueset = f"urn:cql:code:{cs_url}|{left_value}"
                        code_property = None
                        valueset_name = None
    else:
        raise TranslationError(
            f"Unsupported retrieve terminology expression {type(terminology).__name__} "
            f"in [{resource_type or 'Resource'}]: expected a declared valueset, code, "
            "codesystem, Code selector, or `<path> in/~/=/contains <terminology>` filter."
        )

    if valueset is None and valueset_name is not None:
        if is_string_literal:
            _validate_unresolved_retrieve_terminology(
                valueset_name, resource_type, context, is_string_literal=True
            )
            valueset = valueset_name
        else:
            valueset = context.valuesets.get(valueset_name, None)
            if valueset is None:
                code_info = context.codes.get(valueset_name)
                if code_info:
                    cs_name = code_info.get("codesystem", "")
                    cs_url = context.codesystems.get(cs_name, cs_name)
                    code_val = code_info.get("code", "")
                    valueset = f"urn:cql:code:{cs_url}|{code_val}"
                else:
                    _validate_unresolved_retrieve_terminology(
                        valueset_name, resource_type, context
                    )
                    valueset = valueset_name

    # If it's not already a URL, apply the legacy default prefix for short names
    if valueset and not valueset.startswith("http") and not valueset.startswith("urn:"):
        from ..retrieve_config import VALUESET_PREFIX_CONFIG

        default_prefix = VALUESET_PREFIX_CONFIG.get(
            "default_prefix", "http://cts.nlm.nih.gov/fhir/ValueSet/"
        )
        valueset = f"{default_prefix}{valueset}"

    return valueset, code_property, equivalent_terminology


def resolve_additional_retrieve_filter(
    mf, context, resource_type: Optional[str] = None
) -> tuple:
    """Resolve one CQL 2.0 multi-filter retrieve filter to (kind, target).

    kind: 'in' (exact ValueSet membership), '~in' (equivalent membership),
    'code' (exact direct-code), '~code' (equivalent direct-code). target:
    ValueSet URL or ``urn:cql:code:<system>|<code>``.

    Shared by the retrieve translation (``_query.py``) AND the
    function-promotion pre-scan (``translator.py::
    _retrieve_promotion_source``) so both encode additional filters onto
    the valueset key identically — a divergence keys a promoted function
    against the UNFILTERED CTE name (AMUX-152 #7).
    """
    operand = mf.terminology
    code_target = None
    valueset_target = None

    if isinstance(operand, CodeSelector):
        code_target = _resolve_retrieve_code_selector(
            operand, context, resource_type=resource_type
        )
    else:
        is_string_literal = False
        if isinstance(operand, Identifier):
            name = operand.name
        elif isinstance(operand, Literal) and isinstance(operand.value, str):
            name = operand.value
            is_string_literal = True
        elif isinstance(operand, QualifiedIdentifier) and operand.parts:
            name = operand.parts[-1]
        elif isinstance(operand, Property) and isinstance(
            getattr(operand, "source", None), Identifier
        ):
            name = operand.path
        elif isinstance(operand, ListExpression):
            _validate_retrieve_list_terminology(operand, resource_type, context)
        else:
            raise TranslationError(
                f"Unsupported additional retrieve terminology operand "
                f"{type(operand).__name__} in [{resource_type or 'Resource'}]: "
                "expected a declared valueset, code, or Code selector."
            )
        code_info = None if is_string_literal else context.codes.get(name)
        if code_info:
            cs_name = code_info.get("codesystem", "")
            cs_url = context.codesystems.get(cs_name, cs_name)
            code_target = f"urn:cql:code:{cs_url}|{code_info.get('code', '')}"
        elif not is_string_literal and name in context.valuesets:
            valueset_target = context.valuesets[name]
        else:
            _validate_unresolved_retrieve_terminology(
                name,
                resource_type,
                context,
                is_string_literal=is_string_literal,
            )
            # Unknown non-URL name: mirror the primary-filter fallback —
            # apply the legacy default prefix.
            from ..retrieve_config import VALUESET_PREFIX_CONFIG

            default_prefix = VALUESET_PREFIX_CONFIG.get(
                "default_prefix", "http://cts.nlm.nih.gov/fhir/ValueSet/"
            )
            valueset_target = f"{default_prefix}{name}"

    comparator = mf.comparator
    if comparator in ("=", "contains"):
        if code_target is not None:
            return "code", code_target
        return "in", valueset_target
    if comparator in ("~", "~contains"):
        if code_target is not None:
            return "~code", code_target
        return "~in", valueset_target
    # 'in' / '~in'
    if code_target is not None:
        return ("code" if comparator == "in" else "~code"), code_target
    return comparator, valueset_target


def _demoted_rows_source_cte(sql_expr) -> "str | None":
    """Recognize the scalar LIMIT-1 demotion of a RESOURCE_ROWS definition.

    Shape (built at the definition-reference boundary, ``_core.py`` scalar
    context):

        (SELECT sub.resource FROM "<CTE>" AS sub
         WHERE sub.patient_id = <X>.patient_id LIMIT 1)

    Returns the quoted CTE name when *sql_expr* matches exactly, else None.
    Used by the query-source assembly to rehydrate fluent-call sources over
    RESOURCE_ROWS definitions to row iteration.
    """
    if not isinstance(sql_expr, SQLSubquery):
        return None
    q = sql_expr.query
    if not isinstance(q, SQLSelect):
        return None
    if q.limit != 1 or q.joins or q.group_by or q.having or q.order_by or q.distinct:
        return None
    cols = q.columns or []
    if len(cols) != 1:
        return None
    c0 = cols[0].expr if isinstance(cols[0], SQLAlias) else cols[0]
    if not (
        isinstance(c0, SQLQualifiedIdentifier)
        and len(c0.parts) == 2
        and c0.parts[0] == "sub"
    ):
        return None
    fc = q.from_clause
    if not (
        isinstance(fc, SQLAlias)
        and isinstance(fc.expr, SQLIdentifier)
        and fc.expr.quoted
        and fc.alias == "sub"
    ):
        return None
    w = q.where
    if not (
        isinstance(w, SQLBinaryOp)
        and w.operator == "="
        and isinstance(w.left, SQLQualifiedIdentifier)
        and list(w.left.parts) == ["sub", "patient_id"]
        and isinstance(w.right, SQLQualifiedIdentifier)
        and w.right.parts
        and w.right.parts[-1] == "patient_id"
    ):
        return None
    return fc.expr.name


def _nested_query_source_is_a_list_literal(nested_query) -> bool:
    """True when a nested query's own source is a LIST LITERAL.

    QA-D03-006 narrows to this shape on purpose. A nested query source whose
    rows carry PATIENT correlation (a retrieve body, a query over a define)
    already lowers correctly — its `where` is pushed into the correlated inner
    select — and rerouting it through the element-iteration path would DROP the
    `patient_id` correlation and answer with every patient's rows. Only the
    patient-independent list-literal body needs the element binding.
    """
    sources = getattr(nested_query, "source", None)
    if isinstance(sources, list):
        if len(sources) != 1:
            return False
        sources = sources[0]
    expression = getattr(sources, "expression", sources)
    if isinstance(expression, ListExpression):
        return True
    # `( <query> ) Alias` wrapper: descend the single transparent level.
    return isinstance(expression, Query) and _nested_query_source_is_a_list_literal(expression)


def _is_iterable_list_source(source_expr) -> bool:
    """True when *source_expr* is a one-row scalar LIST projection.

    Shape: ``(SELECT list(<element>) FROM ... )`` — the single-column aggregate
    projection a fluent function's query body lowers to, and the shape a LIST
    aggregation generally takes. ``COALESCE(list(...), <empty list>)`` wrappers
    count as well (the ``{ <query> }`` list-selector lowering uses them).

    Deliberately narrow:

    * JSON-array **text** sources (``expand(...)``, ``collapse_intervals(...)``)
      are plain ``VARCHAR`` function calls, not subqueries — ``UNNEST`` on them
      is not a list iteration, and their own lowering paths already handle
      element iteration.
    * Bare list macros (``from_json``, ``list_transform``) are handled by their
      own branches (early list-transform, return-clause transform).

    Only this aggregate-projection shape is claimed, so the per-element
    iteration added in FHIR4-60 cannot silently reroute the retrieve/set-op
    row sources (which are ``SELECT`` row shapes, never list projections).
    """
    if not isinstance(source_expr, SQLSubquery):
        return False
    inner = source_expr.query
    if not isinstance(inner, SQLSelect) or not inner.columns:
        return False
    if len(inner.columns) != 1:
        return False
    col = inner.columns[0]
    return _is_list_projection_expr(col.expr if isinstance(col, SQLAlias) else col)


def _is_list_projection_expr(expr) -> bool:
    """True for ``list(...)`` and ``COALESCE(list(...), <empty list>)``."""
    if isinstance(expr, SQLFunctionCall):
        if expr.name in ("list", "LIST"):
            return True
        if expr.name.upper() == "COALESCE" and expr.args:
            return _is_list_projection_expr(expr.args[0])
    return False


def _ordered_list_projection(body: SQLExpression, order_by) -> SQLExpression:
    """``COALESCE(list(<body> ORDER BY …), [])`` — an ordered list projection (CR-007).

    ``list()`` is an aggregate, so over an EMPTY element set it yields SQL NULL. A CQL
    query over an empty list is the EMPTY LIST, which is what the unordered
    ``list_transform`` lowering answers; an unordered ``list(x)`` projection keeps its
    historical NULL. ``list_extract([], 1)`` is still NULL, so First/Last keep their
    empty-list semantics.
    """
    if not order_by:
        return SQLFunctionCall(name="list", args=[body])
    return SQLFunctionCall(
        name="COALESCE",
        args=[
            SQLFunctionCall(name="list", args=[body], order_by=order_by),
            SQLArray(elements=[]),
        ],
    )


def _references_qualified(expr, alias: str, column: str) -> bool:
    """True when `expr` references `<alias>.<column>` anywhere."""
    from ...translator.types import SQLQualifiedIdentifier

    stack = [expr]
    seen = set()
    while stack:
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, SQLQualifiedIdentifier):
            if node.parts[:2] == [alias, column]:
                return True
            continue
        if isinstance(node, (list, tuple)):
            stack.extend(node)
            continue
        if hasattr(node, "__dataclass_fields__"):
            for f in node.__dataclass_fields__:
                stack.append(getattr(node, f, None))
    return False


#: Hidden column the listified tuple projection carries the resource id in,
#: the final ORDER BY key of a list built from a ``sort by`` query.
_LIST_SORT_ID = "__sid"
#: Alias of the row projection a sort key reads the tuple field back from.
_LIST_PROJ = "__fhir4ds_proj"


def _relationship_start_key(node, aliases):
    """Identify the start of an argument-free fluent call on a relationship row."""
    if isinstance(node, UnaryExpression) and node.operator == "start of":
        call = node.operand
        if (
            isinstance(call, MethodInvocation) and not call.arguments
            and isinstance(call.source, Identifier) and call.source.name in aliases
        ):
            return call.source.name, call.method
    return None


def _relationship_start_comparison(node, aliases):
    """Find a comparison that already evaluates both projected bounds."""
    if not isinstance(node, BinaryExpression) or node.operator not in ("~", "!~"):
        return None
    bounds = []
    for argument in (node.left, node.right):
        if (
            not isinstance(argument, FunctionRef) or argument.name.lower() != "date"
            or len(argument.arguments) != 1
        ):
            return None
        bound = argument.arguments[0]
        if _relationship_start_key(bound, aliases) is None:
            return None
        bounds.append(bound)
    return bounds


def _closed_relationship_lambda(body, parameter):
    """Check that a lambda body has no table captures or subqueries."""
    pending = [body]
    while pending:
        node = pending.pop()
        if isinstance(node, (list, tuple)):
            pending.extend(node)
        elif isinstance(node, (SQLRaw, SQLQualifiedIdentifier, SQLSelect, SQLSubquery, SQLExists)):
            return False
        elif isinstance(node, SQLIdentifier) and node.name != parameter:
            return False
        elif isinstance(node, SQLLiteral) and node.raw_sql is not None:
            return False
        elif isinstance(node, SQLExpression):
            pending.extend(vars(node).values())
    return True


def _sort_key_of_tuple_projection(select, name):
    """The SQL expression behind tuple element *name* in a ``return { ... }`` projection.

    CQL §19.29: a ``sort by`` expression is evaluated in the scope of the
    query result, so for ``[R] X return all {a: ..., b: ...} sort by b`` the
    key is the ``b`` expression. The result is ONE ``json_object`` column, so
    the plain-column lookup finds nothing — and the sort used to be dropped
    silently, leaving the order of such a query to the query plan.
    """
    import copy

    from ...translator.types import SQLFunctionCall, SQLLiteral

    if len(select.columns) != 1:
        return None
    column = select.columns[0]
    expr = column.expr if isinstance(column, SQLAlias) else column
    if not (isinstance(expr, SQLFunctionCall) and expr.name == "json_object"):
        return None
    args = expr.args
    for index in range(0, len(args) - 1, 2):
        key = args[index]
        if isinstance(key, SQLLiteral) and key.value == name:
            if select.distinct:
                # A DISTINCT select may only be ordered by expressions over
                # its projected columns.
                return SQLFunctionCall(
                    name="json_extract_string",
                    args=[copy.deepcopy(expr), SQLLiteral(value=f"$.{name}")],
                )
            return copy.deepcopy(args[index + 1])
    return None


def _tuple_field_text(tuple_expr, path_arg):
    """SQL text of the tuple field that ``json_extract_string(<tuple>, path)`` reads, or None."""
    from ...translator.types import SQLFunctionCall, SQLLiteral

    if not (
        isinstance(tuple_expr, SQLFunctionCall)
        and tuple_expr.name == "json_object"
        and isinstance(path_arg, SQLLiteral)
    ):
        return None

    text = str(path_arg.value)
    key = text[2:] if text.startswith("$.") else None
    args = tuple_expr.args
    for index in range(0, len(args) - 1, 2):
        field = args[index]
        if isinstance(field, SQLLiteral) and field.value == key:
            return args[index + 1].to_sql()
    return None


def _sort_key_of_projected_field(sort_expr, field_text, path_arg):
    """``start of <field>`` / ``end of <field>`` evaluated on the projected tuple field.

    CMS136 sorts by ``start of X.medicationRequestPeriod()`` while the
    projected field is ``period: X.medicationRequestPeriod()`` — the same
    (very large) expression in both. Reading the bound off the projected field
    is the same value at a fraction of the SQL and of the per-row work.
    """
    from ...translator.types import SQLFunctionCall, SQLQualifiedIdentifier

    if field_text is None:
        return None
    text = sort_expr.to_sql()
    for name in ("intervalStart", "intervalEnd"):
        prefix = f"{name}("
        if text.startswith(prefix) and text.endswith(")"):
            inner = text[len(prefix):-1]
            if inner in (field_text, f"CAST({field_text} AS VARCHAR)"):
                return SQLFunctionCall(name=name, args=[SQLFunctionCall(
                    name="json_extract_string",
                    args=[SQLQualifiedIdentifier(parts=[_LIST_PROJ, "v"]), path_arg],
                )])
    return None


def _remove_duplicate_sort_fields(tuple_expr, path_arg, reused_sort_keys):
    """Drop tuple fields already evaluated as sort keys over the projected field."""
    if (
        not reused_sort_keys
        or tuple_expr.name != "json_object"
        or len(tuple_expr.args) % 2
        or not isinstance(path_arg, SQLLiteral)
        or not isinstance(path_arg.value, str)
    ):
        return tuple_expr
    pairs = list(zip(tuple_expr.args[::2], tuple_expr.args[1::2], strict=True))
    if not all(isinstance(key, SQLLiteral) and isinstance(key.value, str) for key, _ in pairs):
        return tuple_expr
    names = {key.value for key, _ in pairs}
    field = path_arg.value[2:]
    if not field.isidentifier() or field not in names or len(names) != len(pairs):
        return tuple_expr
    args = [
        entry
        for key, value in pairs
        if key.value == field or value not in reused_sort_keys
        for entry in (key, value)
    ]
    return dataclasses.replace(tuple_expr, args=args)


def _fold_array_read(node: object, resource: SQLQualifiedIdentifier) -> str | None:
    """Recognize the standard decoding of a direct resource navigation."""
    if (
        not isinstance(node, SQLFunctionCall)
        or node.name != "from_json"
        or node.distinct
        or node.order_by
        or len(node.args) != 2
        or node.args[1] != SQLLiteral('["VARCHAR"]')
    ):
        return None
    navigation = node.args[0]
    if (
        not isinstance(navigation, SQLFunctionCall)
        or navigation.name != "fhirpath"
        or navigation.distinct
        or navigation.order_by
        or len(navigation.args) != 2
        or navigation.args[0] != resource
    ):
        return None
    path = navigation.args[1]
    if (
        isinstance(path, SQLLiteral)
        and path.raw_sql is None
        and isinstance(path.value, str)
        and all(part.isascii() and part.isalnum() and part[0].isalpha() for part in path.value.split("."))
    ):
        return path.value
    return None


def _project_repeated_fold_reads(select: SQLSelect) -> SQLSelect:
    """Expose repeated array reads on the fold's existing resource rows."""
    source = select.from_clause
    if (
        select.joins
        or select.group_by
        or select.having
        or select.distinct
        or select.distinct_on
        or not isinstance(source, SQLAlias)
        or not isinstance(source.expr, SQLSubquery)
    ):
        return select
    rows = source.expr.query
    if (
        not isinstance(rows, SQLSelect)
        or not isinstance(rows.from_clause, SQLIdentifier)
        or rows.columns != [SQLIdentifier("patient_id"), SQLIdentifier("resource")]
        or rows.joins
        or rows.group_by
        or rows.having
        or rows.order_by
        or rows.limit is not None
        or rows.distinct
        or rows.distinct_on
    ):
        return select

    # Nested queries and lambda bodies have their own name resolution.
    boundaries = (SQLSelect, SQLSubquery, SQLExists, SQLLambda, SQLLambda2)
    resource = SQLQualifiedIdentifier([source.alias, "resource"])
    counts = Counter()
    reads = {}
    samples = {}
    pending = [select.columns]
    while pending:
        node = pending.pop()
        if isinstance(node, (list, tuple)):
            pending.extend(reversed(node))
        elif isinstance(node, SQLExpression) and not isinstance(node, boundaries):
            path = _fold_array_read(node, resource)
            if path is None:
                pending.extend(vars(node).values())
            else:
                counts[path] += 1
                reads[id(node)] = path
                samples.setdefault(path, node)
    projected = {}
    for path, count in counts.items():
        if count < 4:
            continue
        read = samples[path]
        navigation = dataclasses.replace(
            read.args[0], args=[SQLIdentifier("resource"), read.args[0].args[1]]
        )
        projected[path] = SQLAlias(
            dataclasses.replace(read, args=[navigation, read.args[1]]),
            f"__fold_input_{len(projected)}",
        )
    if not projected:
        return select

    memo = {}

    def substitute(node: Any) -> Any:
        if not isinstance(node, (SQLExpression, list, tuple)) or isinstance(node, boundaries):
            return node
        key = id(node)
        if key in memo:
            return memo[key]
        replacement = projected.get(reads.get(key))
        result = node
        if replacement is not None:
            result = SQLQualifiedIdentifier([source.alias, replacement.alias])
        elif isinstance(node, (list, tuple)):
            children = [substitute(child) for child in node]
            if any(child is not original for child, original in zip(children, node, strict=True)):
                result = tuple(children) if isinstance(node, tuple) else children
        else:
            for field, child in vars(node).items():
                rewritten = substitute(child)
                if rewritten is not child:
                    if result is node:
                        result = copy.copy(node)
                    setattr(result, field, rewritten)
        memo[key] = result
        return result

    # Only the FHIRPath array read moves. Its consumers keep their original
    # conditional scope, including singleton cardinality checks.
    projected_rows = dataclasses.replace(rows, columns=[*rows.columns, *projected.values()])
    projected_source = dataclasses.replace(
        source, expr=dataclasses.replace(source.expr, query=projected_rows)
    )
    return dataclasses.replace(
        select, from_clause=projected_source, columns=substitute(select.columns),
    )


def _listify_tuple_projection(node, *, share_array_reads: bool = True):
    """Turn a SCALAR tuple-field extraction into a LIST projection.

    ``(<tuple query>).field`` lowers to
    ``json_extract_string((SELECT json_object(...) FROM ...), '$.field')`` —
    a scalar subquery that silently keeps ONE row of a multi-row query (DuckDB
    returns the first). For an aggregate source that loses every medication but
    one: CMS136 `a46db6aa` has two atomoxetine requests (209-day and 1-day
    supply) and only the 1-day period survived, so the cumulative duration was
    1 day instead of 210.

    Rewrite to ``(SELECT list(json_extract_string(t.v, '$.field')) FROM
    (<query>) AS t)`` when the extraction wraps an unlimited multi-row tuple
    projection. The query's ``sort by`` orders that list.
    """
    from ...translator.types import (
        SQLAlias, SQLFunctionCall, SQLLiteral, SQLQualifiedIdentifier, SQLSelect,
        SQLSubquery,
    )

    if not (isinstance(node, SQLFunctionCall)
            and node.name in ("json_extract_string", "json_extract")
            and node.args):
        return node
    inner = node.args[0]
    if not (isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect)):
        return node
    sel = inner.query
    if sel.limit is not None:
        return node
    cols = sel.columns or []
    if len(cols) != 1:
        return node
    col = cols[0]
    col_expr = col.expr if isinstance(col, SQLAlias) else col
    is_tuple = (
        isinstance(col_expr, SQLFunctionCall)
        and col_expr.name in ("json_object", "to_json")
    )
    if not is_tuple:
        return node
    path_arg = node.args[1] if len(node.args) > 1 else None
    if path_arg is None:
        return node
    aliased = SQLAlias(expr=col_expr, alias="v")
    inner_columns = [aliased]
    #: Sort keys read off the projected field need the tuple one level up.
    outer_columns: list = []
    aggregate_order: list = []
    sort_items = list(sel.order_by or [])
    if sort_items and not sel.distinct and not sel.group_by:
        # ``(<query> sort by K).field``: the list must come out in the query's
        # order, so the sort keys ride along as hidden columns and order the
        # aggregate (an ORDER BY on the derived table alone is not something
        # SQL promises an aggregate it feeds). Ties on K are broken by the
        # resource id — the key ``sort by`` itself appends — because a list()
        # over equal keys is otherwise in query-plan order, which differs
        # between DuckDB builds (CMS136: two requests with one authored date
        # produced different medication periods on duckdb-wasm).
        field_text = _tuple_field_text(col_expr, path_arg)
        reused_sort_keys = []
        for index, (sort_expr, direction) in enumerate(sort_items):
            name = f"__s{index}"
            bound_of_field = _sort_key_of_projected_field(sort_expr, field_text, path_arg)
            if bound_of_field is None:
                inner_columns.append(SQLAlias(expr=sort_expr, alias=name))
            else:
                outer_columns.append(SQLAlias(expr=bound_of_field, alias=name))
                reused_sort_keys.append(sort_expr)
            aggregate_order.append(
                (SQLQualifiedIdentifier(parts=["t", name]), direction)
            )
        aliased.expr = _remove_duplicate_sort_fields(col_expr, path_arg, reused_sort_keys)
        from_alias = (
            sel.from_clause.alias if isinstance(sel.from_clause, SQLAlias) else None
        )
        if (
            from_alias
            and f"{from_alias}.resource" in col_expr.to_sql()
            and not any("$.id" in sort_expr.to_sql() for sort_expr, _ in sort_items)
        ):
            inner_columns.append(SQLAlias(
                expr=SQLFunctionCall(
                    name="json_extract_string",
                    args=[
                        SQLQualifiedIdentifier(parts=[from_alias, "resource"]),
                        SQLLiteral(value="$.id"),
                    ],
                ),
                alias=_LIST_SORT_ID,
            ))
            aggregate_order.append(
                (SQLQualifiedIdentifier(parts=["t", _LIST_SORT_ID]), "ASC NULLS LAST")
            )
    new_inner = SQLSelect(
        columns=inner_columns,
        from_clause=sel.from_clause,
        where=sel.where,
        joins=sel.joins,
        group_by=sel.group_by,
        having=sel.having,
        distinct=sel.distinct,
    )
    if outer_columns:
        if share_array_reads:
            new_inner = _project_repeated_fold_reads(new_inner)
        new_inner = SQLSelect(
            columns=[
                SQLQualifiedIdentifier(parts=[_LIST_PROJ, "v"]),
                *outer_columns,
                *(
                    SQLQualifiedIdentifier(parts=[_LIST_PROJ, column.alias])
                    for column in inner_columns[1:]
                ),
            ],
            from_clause=SQLAlias(expr=SQLSubquery(query=new_inner), alias=_LIST_PROJ),
        )
    list_call = SQLFunctionCall(
        name="list",
        args=[SQLFunctionCall(
            name="json_extract_string",
            args=[
                SQLQualifiedIdentifier(parts=["t", "v"]),
                path_arg,
            ],
        )],
        order_by=aggregate_order or None,
    )
    return SQLSubquery(query=SQLSelect(
        columns=[list_call],
        from_clause=SQLAlias(expr=SQLSubquery(query=new_inner), alias="t"),
    ))


def _correlate_inlined_aggregate_source(
    node, select_has_patient_id, outer_pid: str, _depth: int = 0
):
    """Patient-correlate an aggregate source that is an INLINED row query.

    A CQL query used as a define becomes a CTE and consumers add
    ``"<CTE>".patient_id = _pt.patient_id``. When the same query is inlined —
    e.g. ``(<tuple query>).period`` fed to ``rolloutIntervals()`` — there is no
    boundary to carry that predicate, so the aggregate iterated every patient's
    rows. CMS136: each drug arm's period list contained ALL patients'
    medications, and the roll-out chain turned one 90-day supply into 210 days.

    Walks down ``from_clause`` subqueries (a list projection wraps the row
    query one level deeper) until it finds the row-scoped SELECT to correlate.
    """
    from ...translator.types import SQLAlias, SQLIdentifier, SQLSelect, SQLSubquery

    if node is None or _depth > 4:
        return node
    target = node
    if hasattr(target, "args") and target.args:
        inner = target.args[0]
        if isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect):
            target = inner
    if not (isinstance(target, SQLSubquery) and isinstance(target.query, SQLSelect)):
        return node
    sel = target.query
    frm = sel.from_clause
    if not isinstance(frm, SQLAlias) or not frm.alias:
        return node
    alias = frm.alias
    inner_expr = frm.expr
    row_scoped = False
    if isinstance(inner_expr, SQLSubquery) and isinstance(inner_expr.query, SQLSelect):
        row_scoped = select_has_patient_id(inner_expr.query)
    elif isinstance(inner_expr, SQLIdentifier) and inner_expr.quoted:
        row_scoped = True
    if row_scoped:
        if not _references_qualified(sel.where, alias, "patient_id"):
            sel.where = _patient_correlated_where(sel.where, alias, outer_pid)
        return node
    # Not row-shaped at this level: descend into the FROM subquery (list
    # projection over a row query) and correlate there.
    if isinstance(inner_expr, (SQLSubquery, SQLSelect)):
        _correlate_inlined_aggregate_source(
            inner_expr if not isinstance(inner_expr, SQLSelect) else SQLSubquery(query=inner_expr),
            select_has_patient_id,
            outer_pid,
            _depth + 1,
        )
    return node


def _row_source_alias(select, fallback: str) -> str:
    """The alias the ROW source of *select* answers to (its FROM alias).

    ``_patient_correlated_where`` qualifies a column of the select's row source, so the name it
    takes must be the alias that source is bound to. A consumer's own alias for the select's
    RESULT is a different name and is not in scope in the select's WHERE: FHIR4-97 correlated a
    fold source whose inner query supplies rows under ``C`` with the fold's query alias ``X``,
    emitting ``X.patient_id = _pt.patient_id`` (``Referenced table "X" not found``). The
    multi-column rows branch below has always read the alias from ``from_clause``; this keeps the
    value-projection branch on the same rule.
    """
    from_clause = getattr(select, "from_clause", None)
    if isinstance(from_clause, SQLAlias) and from_clause.alias:
        return from_clause.alias
    if isinstance(from_clause, SQLIdentifier) and from_clause.name:
        return from_clause.name
    return fallback


def _patient_correlated_where(existing_where, row_alias: str, outer_pid: str):
    """AND a patient correlation predicate onto an existing WHERE.

    Iteration 8 QA-013: per-patient element lists materialized from rows
    sources (aggregate folds over retrieves) must filter rows to the
    outer patient context (`<row_alias>.patient_id = <outer>.patient_id`)
    so elements do not leak across patients.
    """
    correlation = SQLBinaryOp(
        operator="=",
        left=SQLQualifiedIdentifier(parts=[row_alias, "patient_id"]),
        right=SQLQualifiedIdentifier(parts=[outer_pid, "patient_id"]),
    )
    if existing_where is None:
        return correlation
    return SQLBinaryOp(operator="AND", left=existing_where, right=correlation)


def _fold_marker_swap(node: SQLExpression, context: SQLTranslationContext) -> SQLExpression:
    """Copy a fold source and replace its retrieve placeholders before rendering.

    Traverse containers and dataclass fields so retrieves inside nested
    predicates and projections register their markers too.
    """
    memo: dict[int, Any] = {}

    def swap(value: Any) -> tuple[Any, bool]:
        key = id(value)
        if key in memo:
            return memo[key], True

        shareable = True
        if isinstance(value, RetrievePlaceholder):
            if not hasattr(context, "_fold_marker_placeholders"):
                context._fold_marker_placeholders = []
            placeholders = context._fold_marker_placeholders
            for index, existing in enumerate(placeholders):
                if existing.key == value.key:
                    break
            else:
                index = len(placeholders)
                placeholders.append(value)
            result = SQLIdentifier(name=f"__f4ds_ph_{index}__")
        elif isinstance(value, (list, tuple)):
            children = [swap(child) for child in value]
            result = [child for child, _ in children]
            if isinstance(value, tuple):
                result = tuple(result)
            shareable = all(reusable for _, reusable in children)
        elif isinstance(value, dict):
            result = {}
            for name, child in value.items():
                rewritten, reusable = swap(child)
                result[name] = rewritten
                shareable &= reusable
        elif dataclasses.is_dataclass(value):
            # Correlating the fold can modify a SELECT after this pass. Keep
            # each occurrence of that SELECT and its ancestors independent.
            shareable = not isinstance(value, SQLSelect)
            result = copy.copy(value)
            for name, child in vars(value).items():
                rewritten, reusable = swap(child)
                setattr(result, name, rewritten)
                shareable &= reusable
        else:
            return value, True

        if shareable:
            memo[key] = result
        return result, shareable

    return swap(node)[0]


def _fold_sql(
    *, start_sql: str, items_sql: str, body_sql: str, current: list[tuple[str, str]]
) -> str:
    """A CQL ``aggregate`` fold as a recursive CTE whose recursive term reads ONLY the working
    table (WP-11).

    The working table carries the accumulator (``__acc``), the step number (``__rn``), the whole
    element list (``__items``) and the element the row's step consumes: one ``(column, template)``
    per source alias in ``current``, where the template names its element with ``{seed}`` (the
    list) and ``{step}`` (its 1-based position). Each is a plain column of the working table, so
    the body's arithmetic keeps its overflow guard.
    The recursive term is a filter and a projection over ``__fold``: no join with a second table,
    no ``unnest`` and no window inside the recursion.

    The first shape joined the working table to a second table built by an ``unnest`` of the
    (correlated) source and a ``ROW_NUMBER()`` window, and nothing guaranteed that join's build
    side was complete when the recursion read it. On duckdb-python 1.5.6 the same SQL then
    answered NULL (the anchor-only row survives when the element list comes back empty) or a
    truncated list in about half of its executions at ``threads=4`` and in 3-9% at the default
    thread count, and was always right at ``threads=1``.
    """
    return (
        f"(WITH RECURSIVE __fold(__acc, __rn, __items, {', '.join(c for c, _ in current)}) AS ("
        f"SELECT __seed0.__acc, __seed0.__rn, __seed0.__items, "
        f"{', '.join(tpl.format(seed='__seed0.__items', step='1') for _, tpl in current)} "
        f"FROM (SELECT {start_sql} AS __acc, CAST(0 AS BIGINT) AS __rn, {items_sql} AS __items) "
        f"AS __seed0 "
        f"UNION ALL "
        f"SELECT {body_sql}, __fold.__rn + 1, __fold.__items, "
        f"{', '.join(tpl.format(seed='__fold.__items', step='__fold.__rn + 2') for _, tpl in current)} "
        f"FROM __fold WHERE __fold.__rn < len(__fold.__items)"
        f") SELECT __acc FROM __fold ORDER BY __rn DESC LIMIT 1)"
    )


#: Column template of the element a single-source fold consumes in its current step.
_FOLD_CUR_SINGLE = "list_extract({seed}, {step})"
#: Column templates of the elements a multi-source fold consumes (one struct field per alias).
_FOLD_CUR_MULTI = "struct_extract(list_extract({seed}, {step}), '{alias}')"


def _select_unnests_only(select) -> bool:
    """True when a select's FROM is a derived table that only UNNESTs an expression.

    Such a source (`SELECT X FROM (SELECT unnest([1, 2, 3]) AS X) AS _list`) comes from a
    list literal: it has no patient column, so a patient correlation on it cannot bind.
    """
    from_clause = getattr(select, "from_clause", None)
    if isinstance(from_clause, SQLAlias):
        from_clause = from_clause.expr
    if isinstance(from_clause, SQLSubquery):
        from_clause = from_clause.query
    if not isinstance(from_clause, SQLSelect):
        return False
    columns = [c.expr if isinstance(c, SQLAlias) else c for c in (from_clause.columns or [])]
    return bool(columns) and all(
        isinstance(c, SQLFunctionCall) and c.name == "unnest" for c in columns
    )


def _fold_accumulator_type(context: Any, agg: Any) -> str | None:
    """SQL type of a scalar fold's accumulator column, from the CQL types of its starting value
    and its body (FHIR4-76). The expression layer has no ``_infer_cql_type``: the
    lowering-authority inference is the standalone function over the shared context."""
    from ...translator.type_map import infer_cql_type_compat

    return _fold_accumulator_sql_type(
        infer_cql_type_compat(context, agg.starting),
        infer_cql_type_compat(context, agg.expression),
    )


def _fold_start_cql_type(context: Any, agg: Any) -> str | None:
    """The CQL type of a fold accumulator, taken from its starting value (FHIR4-83).

    The fold binds the accumulator alias to ``__fold.__acc``; without its CQL type the
    arithmetic dispatch cannot see that the accumulator is a Quantity, so
    ``aggregate R starting 0 'mg': R + 1 'mg'`` lowered the step to ``dateAddQuantity``
    ("the other operand is a Quantity, so the accumulator must be a date") and every
    step answered NULL instead of ``3 'mg'``.
    """
    from ...translator.type_map import infer_cql_type_compat

    if agg.starting is None:
        return None
    return infer_cql_type_compat(context, agg.starting)


def _fold_element_cql_type(translator: Any, query: Any, alias: str) -> str | None:
    """The CQL type of a fold source's element, when it is statically a Quantity (FHIR4-83).

    The element alias is a working-table column of the fold; without a CQL type the
    arithmetic dispatch cannot tell a Quantity element from a temporal one, so
    ``aggregate R starting 0 'mg': R + X`` over ``{1 'g', 2 'g'}`` lowered to
    ``dateAddQuantity`` and answered NULL. Only a STATICALLY Quantity-typed element is
    declared here: a resource element must keep its alias untyped (resource property
    navigation depends on that), and an unknown element type stays unknown.
    """
    sources = getattr(query, "source", None) or []
    if not isinstance(sources, list):
        sources = [sources]
    for source in sources:
        if not isinstance(source, QuerySource) or getattr(source, "alias", None) != alias:
            continue
        static = translator._static_structural_type_name(
            getattr(source, "expression", None)
        )
        if static == "Quantity":
            return "Quantity"
        if isinstance(static, str) and static.startswith("List<") and static.endswith(">"):
            if static[len("List<") : -1] == "Quantity":
                return "Quantity"
        return None
    return None


def _fold_body_cql_type(translator: Any, agg: Any) -> str | None:
    """The CQL type of a fold accumulator that has NO starting value, from its BODY (FHIR4-84).

    With no anchor there is nothing else to type the accumulator from, and the accumulator's
    type IS the body's type: the body's result is what the next step reads. The translator's
    static inference is used rather than ``infer_cql_type_compat`` because the canonical
    no-start shape is ``Coalesce(R, <default>) <op> …`` (CQL 1.5 §Aggregate Queries: "if no
    starting clause is specified, the aggregation result is initially null, and Coalesce must
    be used to provide the default value"), and only the translator's inference knows that a
    Coalesce's type is the common type of its arguments — the compat port has no Coalesce rule
    and answers Any, which left the anchor untyped and every step cast to it.
    """
    infer = getattr(translator, "_infer_static_cql_type_for_logical_operand", None)
    static = infer(agg.expression) if infer is not None else None
    if not static or static == "Any":
        from ...translator.type_map import infer_cql_type_compat

        static = infer_cql_type_compat(translator.context, agg.expression)
    return static


def _is_list_value_source_sql(node: Any) -> bool:
    """True when a query source's SQL is the collection ITSELF, so the alias names its ELEMENTS.

    Two spellings reach the source hook with the list as a plain value: a list LITERAL
    (``[1, 2, 3]``) and the typed-EMPTY list (``CAST([] AS INTEGER[])``, the node an authored
    ``{} as List<Integer>`` lowers to). Both are sources whose elements the query iterates
    (CQL 1.5 §Query); leaving the cast form unwrapped put a bare
    ``FROM (CAST([] AS INTEGER[]))`` in the select, which DuckDB rejects
    (``Parser Error: syntax error at or near \")\"``) — the empty list parameter's failure
    (FHIR4-128).
    """
    if isinstance(node, SQLArray):
        return True
    return (
        isinstance(node, SQLCast)
        and str(node.target_type or "").endswith("[]")
        and isinstance(node.expression, SQLArray)
    )


def _fold_quote_ident(name: Any) -> str:
    """A definition/column name as a quoted SQL identifier (the fold SQL is composed as text)."""
    return '"' + str(name).replace('"', '""') + '"'


def _source_contributes_a_list(
    node: Any, ast_expr: Any, definition_meta: Any, context: Any = None
) -> bool:
    """True when a multi-source query source contributes LIST elements, not patient-keyed rows.

    ``<alias>.patient_id`` is a ROW column reference; a LIST source's alias names the unnested
    ELEMENT (`unnest([1, 2, 3]) AS N`), so a patient-id correlation on it cannot bind. FHIR4-98:
    a multi-source fold over an INCLUDED list define died with `Referenced table "N" not found`
    because the include path injected `C.patient_id = N.patient_id` into the source select — and
    the WHERE-push then moved that predicate INSIDE the derived select, where the fold's own
    metadata classification could no longer see a plain definition table.

    A list LITERAL is a list; so is a stored-list DEFINE (``DefinitionMeta.stores_list_value``,
    the single discriminator — CQL-18 / FHIR4-86-87: never decide this from the SQL text). A
    definition whose elements are ROWs (``has_resource``, a query define) keeps its correlation.
    """
    from ...parser.ast_nodes import ListExpression as _ListExpression

    if isinstance(ast_expr, _ListExpression):
        return True
    # WP-42: an element-list set operation (`{1, 2} union {2, 3}`) contributes elements
    # exactly as a list literal does.
    from ._utils import is_element_list_set_operation as _is_element_list_set_op

    if _is_element_list_set_op(ast_expr, definition_meta, context=context):
        return True
    if isinstance(node, SQLSubquery):
        node = node.query
    if isinstance(node, SQLFunctionCall) and node.name == "unnest" and node.args:
        node = node.args[0]
    if isinstance(node, SQLSubquery):
        node = node.query
    if not isinstance(node, SQLSelect):
        return False
    definition_name = _fold_source_definition_name(node)
    if definition_name is None:
        return False
    meta = definition_meta.get(definition_name)
    return bool(meta is not None and getattr(meta, "stores_list_value", False))


def _element_source_item(source_expr, alias: str, definition_meta: Any):
    """The FROM item that binds *alias* to each ELEMENT of a LIST-valued query source.

    CQL 1.5 §Query binds a source alias to each ELEMENT of the source collection, so a source
    that contributes a list must expose those elements as the alias' COLUMN. Two shapes reach
    here (FHIR4-96):

    * a list LITERAL / list-valued expression, already unnested as ``unnest(<array>)``. Putting
      that call in the FROM as ``AS A`` makes ``A`` a ``STRUCT(unnest T)`` — DuckDB names the
      unnested value with a column called ``unnest`` — so every alias reference binder-failed
      (``Table "A" does not have a column named "patient_id"``, and even ``where A > 1``:
      ``Cannot compare values of type STRUCT(unnest INTEGER)``);
    * a stored-list DEFINE, whose CTE is ONE row per patient holding the WHOLE list. ``AS A``
      then names a ROW, so a two-source query crossed two rows instead of the elements and
      answered the CONCATENATED list — a plausible number over the wrong multiplicity.

    Returns ``(SQLAlias(expr=<derived select>, alias=alias), has_patient_key)`` exposing
    ``<alias>`` as the element column, or None when the source is not one of these shapes.
    ``has_patient_key`` says whether the derived select ALSO carries the source's patient key
    column, i.e. whether ``<alias>.patient_id`` binds — the per-patient correlation between two
    such sources (WP-35) depends on it, and a list LITERAL has no patient to belong to.
    """
    if not alias:
        return None
    source = source_expr.expr if isinstance(source_expr, SQLAlias) else source_expr

    if isinstance(source, SQLFunctionCall) and (source.name or "").lower() == "unnest":
        inner = SQLSelect(
            columns=[SQLAlias(expr=SQLIdentifier(name="unnest"), alias=alias)],
            from_clause=source,
        )
        return SQLAlias(expr=SQLSubquery(query=inner), alias=alias), False

    if isinstance(source, SQLSubquery):
        source = source.query
    if not isinstance(source, SQLSelect):
        return None
    # Only a PLAIN definition row (`SELECT * FROM "<CTE>"`) is re-read as elements; a select
    # carrying its own clauses is someone else's projection and is left alone.
    if (
        source.where is not None
        or source.joins
        or source.group_by
        or source.having
        or source.order_by
        or source.limit is not None
        or source.distinct
    ):
        return None
    if len(source.columns or []) != 1:
        return None
    only_column = source.columns[0]
    if not (isinstance(only_column, SQLIdentifier) and only_column.name == "*"):
        return None
    definition_name = _fold_source_definition_name(source)
    if definition_name is None:
        return None
    meta = definition_meta.get(definition_name)
    if meta is None or not getattr(meta, "stores_list_value", False):
        return None
    value_col = getattr(meta, "value_column", "value") or "value"
    key_col = getattr(meta, "patient_key_col", "patient_id") or "patient_id"
    row = "__src"
    columns = [
        SQLAlias(
            expr=SQLFunctionCall(
                name="unnest",
                args=[SQLQualifiedIdentifier(parts=[row, value_col])],
            ),
            alias=alias,
        )
    ]
    if key_col != value_col:
        columns.append(SQLQualifiedIdentifier(parts=[row, key_col]))
    inner = SQLSelect(
        columns=columns,
        from_clause=SQLAlias(
            expr=SQLIdentifier(name=definition_name, quoted=True),
            alias=row,
        ),
    )
    return SQLAlias(expr=SQLSubquery(query=inner), alias=alias), key_col != value_col


def _fold_source_definition_name(select: Any, _depth: int = 0):
    """The definition CTE a fold source's FROM ultimately reads, else None.

    ``SELECT * FROM "D" [AS a]`` is the plain form, but the query layer wraps a stored-list
    define in a derived table of its own (an ``unnest`` expansion) when the query has a
    ``where`` or ``return`` clause — the fold must still recognize the definition behind that
    wrapper, because it applies the query's ``where`` to the ELEMENTS itself.
    """
    if not isinstance(select, SQLSelect) or _depth > 2:
        return None
    from_clause = select.from_clause
    table = from_clause.expr if isinstance(from_clause, SQLAlias) else from_clause
    if isinstance(table, SQLSubquery):
        table = table.query
    if isinstance(table, SQLSelect):
        return _fold_source_definition_name(table, _depth + 1)
    if isinstance(table, SQLIdentifier) and table.quoted:
        return table.name
    return None


def _fold_source_element_sql(
    source: Any, definition_meta: Any, outer_pid: str, *, where_is_reapplied: bool = False
):
    """The element LIST a fold iterates when its source names a DEFINITION (FHIR4-86/87).

    A fold source is not always a list, and a definition CTE is not always a rows table.
    ``DefinitionMeta`` is the single discriminator (CQL-18 doctrine: never an SQL-text guess):

    * **resource rows** (``has_resource``): one row per resource, so the elements are the
      patient's resources as JSON text — exactly what a retrieve contributes (FHIR4-78);
    * **stored list** (``stores_list_value``): the value column holds the patient's WHOLE
      element list, so the list IS the elements;
    * **value rows** (a query define: ``PATIENT_MULTI_VALUE``): one element per row in the
      value column.

    Deciding from the SQL text alone sent every shape down the rows path, so a stored list was
    read through a ``.resource`` column it does not have (FHIR4-86: `Binder Error: Referenced
    table "N" not found`), and a LIST-valued define used as one source of a multi-source fold
    was wrapped as ONE element (FHIR4-87), which is the wrong multiplicity with no error.

    Returns ``(array_sql, elements_are_json)``, or None when ``source`` is not a definition
    table reference (the caller keeps its own list/scalar rules).

    ``where_is_reapplied`` says the fold translates the query's own ``where`` against the
    ELEMENTS itself, so a predicate the query layer already attached to this source select is
    the same predicate and can be left behind with the select. Without it a source select that
    carries a ``where`` is not claimed — dropping an unrelated predicate would change the
    answer instead of failing.
    """
    select = source
    if isinstance(select, SQLAlias):
        select = select.expr
    if isinstance(select, SQLSubquery):
        select = select.query
    if not isinstance(select, SQLSelect):
        return None
    if (select.where is not None and not where_is_reapplied) or (
        select.joins
        or select.group_by
        or select.having
        or select.order_by
        or select.limit is not None
        or select.distinct
    ):
        return None
    columns = select.columns or []
    if len(columns) != 1 or not isinstance(columns[0], SQLIdentifier):
        return None
    if columns[0].name != "*":
        return None
    cte_name = _fold_source_definition_name(select)
    if cte_name is None:
        return None
    meta = definition_meta.get(cte_name)
    if meta is None:
        return None
    cte = _fold_quote_ident(cte_name)
    column = _fold_quote_ident(getattr(meta, "value_column", "value") or "value")
    key = _fold_quote_ident(getattr(meta, "patient_key_col", "patient_id") or "patient_id")
    correlation = f"{cte}.{key} = {outer_pid}.{key}"
    if getattr(meta, "has_resource", False):
        return (
            f"(SELECT COALESCE(list_transform(list({cte}.{column}), "
            f"lambda __agg_e: CAST(__agg_e AS VARCHAR)), []) "
            f"FROM {cte} WHERE {correlation})",
            True,
        )
    if getattr(meta, "stores_list_value", False):
        return f"(SELECT {cte}.{column} FROM {cte} WHERE {correlation})", False
    is_list = getattr(meta, "shape", None) == RowShape.PATIENT_MULTI_VALUE or str(
        getattr(meta, "cql_type", "") or ""
    ).startswith("List<")
    if is_list:
        return (
            f"(SELECT COALESCE(list({cte}.{column}), []) FROM {cte} WHERE {correlation})",
            False,
        )
    return None


def _push_where_into_derived_source(select_node) -> bool:
    """EXP2-008: push a translated query WHERE into a derived-table source.

    With-clause chains produce rows sources shaped
    ``SELECT ... FROM (SELECT * FROM "T" AS E WHERE EXISTS(...)) AS R``;
    the query's own WHERE was translated against the PRIMARY source alias
    (E), which binds only INSIDE the derived select. Attaching it beside
    the derived table binder-fails ("Referenced table E not found"). On
    success the where is ANDed into the inner select and
    ``select_node.where`` is cleared. Returns False (where left in place)
    when the FROM is not a derived select.
    """
    where = select_node.where
    if where is None:
        return False
    frm = select_node.from_clause
    target = None
    if (
        isinstance(frm, SQLAlias)
        and isinstance(frm.expr, SQLSubquery)
        and isinstance(frm.expr.query, SQLSelect)
    ):
        target = frm.expr.query
    elif isinstance(frm, SQLAlias) and isinstance(frm.expr, SQLSelect):
        target = frm.expr
    if target is None:
        return False
    if target.where is not None:
        target.where = SQLBinaryOp(operator="AND", left=target.where, right=where)
    else:
        target.where = where
    select_node.where = None
    return True
    if existing_where is None:
        return correlation
    return SQLBinaryOp(
        operator="AND", left=existing_where, right=correlation
    )


def _src_list_projection_is_list_valued(source_expr) -> bool:
    """True when a query-source SQL subquery projects a LIST value.

    Iteration 12: the `{ <query> }` list selector (iteration 10 QA-017)
    lowers to ``SELECT COALESCE(list(...), []) FROM (...)`` — a scalar
    LIST subquery. Such sources UNNEST like array sources.
    """
    from ._utils import _is_list_valued_projection

    if not isinstance(source_expr, SQLSubquery) or not isinstance(source_expr.query, SQLSelect):
        return False
    if not source_expr.query.columns:
        return False
    first = source_expr.query.columns[0]
    expr = first.expr if isinstance(first, SQLAlias) else first
    return _is_list_valued_projection(expr)


def _is_tuple_list_field_source(node) -> bool:
    """True for the tuple-list-field property projection shape.

    ``Tuple { days: { Tuple { ... }, ... } }.days`` lowers (via
    ``_translate_property``'s list-valued tuple-field branch) to::

        COALESCE(from_json(json_extract_string(<tuple json>, '$.days'),
                           '["VARCHAR"]'), [])

    — a DuckDB ``VARCHAR[]`` of element JSON texts. When used as a query
    source with an alias, it must UNNEST like array sources so the alias
    iterates elements; without this, WHERE/RETURN clauses inline the whole
    list into ``fhirpath(VARCHAR[], ...)`` calls, which binder-fail
    (d3-SKEPTIC v0.0.26 carry-in 2).
    """
    if not (isinstance(node, SQLFunctionCall) and node.name == "COALESCE" and len(node.args) == 2):
        return False
    inner = node.args[0]
    if not (isinstance(inner, SQLFunctionCall) and inner.name == "from_json" and len(inner.args) == 2):
        return False
    type_arg = inner.args[1]
    return (
        isinstance(type_arg, SQLLiteral)
        and type_arg.value == '["VARCHAR"]'
    )


def _demote_audit_struct_to_bool(expr: SQLExpression) -> SQLExpression:
    """Extract .result from audit-struct expressions so they can be used as SQL WHERE predicates.

    Audit macros (audit_and, audit_or, audit_not, audit_leaf) return
    STRUCT(result BOOLEAN, evidence ...) which DuckDB cannot use as a boolean
    predicate in WHERE/CASE WHEN clauses.  This helper wraps any audit macro call
    in a SQLStructFieldAccess(.result) so the expression yields a plain BOOLEAN.

    Uses SQLStructFieldAccess (a proper AST node) rather than SQLRaw so that
    Phase 3 placeholder resolution can still traverse into the expression.

    QA-016 fix: when the audit_xxx chain contains an audit_leaf wrapping a
    complex argument (EXISTS subquery or non-trivial function call like
    intervalContains/coding_matches), the shallow struct_extract form would
    leave the chain's macros intact. When that demoted expression lives in
    the WHERE clause of a correlated EXISTS subquery (a common pattern
    emitted from with-such-that, retrieve filters, and CTE body WHERE
    clauses), DuckDB's binder fails with "Need named argument for struct
    pack" expanding the surviving macros. In that case, fully eliminate the
    macros via _fully_demote_audit_to_bool instead. The audit evidence is
    preserved by the outer per-patient audit CTE in cte_manager.py.

    Recurses through SQL AND/OR, CASE WHEN conditions, NOT, and subqueries
    so that compound expressions that mix audit structs with plain booleans
    are handled correctly.
    """
    if isinstance(expr, SQLFunctionCall) and expr.name.startswith("audit_"):
        # QA-016: detect the complex-leaf trigger pattern; if present, fully
        # eliminate the audit macros. Otherwise, preserve the shallow
        # struct_extract form (which preserves more information for
        # downstream paths that consume the struct shape).
        if _audit_chain_has_complex_leaf(expr):
            return _fully_demote_audit_to_bool(expr)
        return SQLStructFieldAccess(expr=expr, field_name="result")
    if isinstance(expr, SQLBinaryOp) and expr.operator in ("AND", "OR"):
        new_left = _demote_audit_struct_to_bool(expr.left)
        new_right = _demote_audit_struct_to_bool(expr.right)
        if new_left is not expr.left or new_right is not expr.right:
            return SQLBinaryOp(left=new_left, operator=expr.operator, right=new_right)
    if isinstance(expr, SQLUnaryOp) and expr.operator == "NOT":
        new_operand = _demote_audit_struct_to_bool(expr.operand)
        if new_operand is not expr.operand:
            return SQLUnaryOp(operator="NOT", operand=new_operand)
    if isinstance(expr, SQLCase):
        changed = False
        new_whens = []
        for cond, result in expr.when_clauses:
            new_cond = _demote_audit_struct_to_bool(cond)
            if new_cond is not cond:
                changed = True
            new_whens.append((new_cond, result))
        if changed:
            return SQLCase(when_clauses=new_whens, else_clause=expr.else_clause)
    return expr


def _audit_chain_has_complex_leaf(expr: SQLExpression) -> bool:
    """Return True if an audit_xxx chain contains an audit_leaf whose argument
    is a SQLExists subquery or a non-trivial SQLFunctionCall.

    This is the QA-016 trigger pattern that causes DuckDB's binder to fail
    with "Need named argument for struct pack" when the chain is expanded
    inside a WHERE clause of a correlated EXISTS subquery.
    """
    from ...translator.types import SQLExists, SQLFunctionCall, SQLUnaryOp
    if not isinstance(expr, SQLFunctionCall):
        return False
    if expr.name == "audit_leaf":
        if not expr.args:
            return False
        arg = expr.args[0]
        if isinstance(arg, SQLExists):
            return True
        if isinstance(arg, SQLUnaryOp):
            return _audit_chain_has_complex_leaf(arg.operand) or _is_complex_function_arg(arg.operand)
        return _is_complex_function_arg(arg)
    if expr.name in {"audit_and", "audit_or", "audit_or_all", "audit_not"}:
        return any(_audit_chain_has_complex_leaf(a) for a in expr.args)
    return False


def _is_complex_function_arg(arg: SQLExpression) -> bool:
    """Return True if `arg` is a SQLFunctionCall that is NOT a trivial
    comparison/equality primitive (i.e., would trigger DuckDB's binder bug
    when nested inside an audit_leaf in a correlated-EXISTS-WHERE context).
    """
    from ...translator.types import SQLFunctionCall
    if not isinstance(arg, SQLFunctionCall):
        return False
    # All SQLFunctionCalls except trivial comparison-shaped ones count.
    # We include any function call here because the binder bug trigger
    # is broad: intervalContains, coding_matches, list_contains, in_valueset,
    # and even math/comparison expressions when nested deep enough.
    return True


def _fully_demote_audit_to_bool(expr: SQLExpression) -> SQLExpression:
    """Recursively eliminate all audit_and/audit_or/audit_not/audit_leaf macros
    from a boolean SQL expression, replacing each with its underlying boolean.

    Used in QA-016 fix at narrow call sites where the boolean expression is
    going INTO the WHERE clause of a correlated EXISTS subquery. In that
    context, DuckDB's binder fails with "Need named argument for struct
    pack" when expanding audit macros into struct_pack calls if the chain
    has children referencing multiple correlation depths.

    The audit evidence (the whole point of the macros) is preserved by the
    OUTER audit CTE infrastructure in cte_manager.py: the outer definition
    (e.g., Numerator) is wrapped as `audit_leaf(EXISTS(...))` at the
    per-patient level, and its `_audit_result` column carries the evidence.
    The inner WHERE-clause audit macros were redundant — they would have
    produced duplicate evidence that the outer CTE already captures.

    DO NOT use this in places where the audit struct shape must be
    preserved (e.g., the OUTER audit CTE's `_audit_result` column, evidence
    collection subqueries, or any context where the struct is the value
    being computed rather than a boolean filter).
    """
    from ...translator.types import (
        SQLAlias, SQLBinaryOp, SQLCase, SQLExists, SQLFunctionCall,
        SQLSelect, SQLStructFieldAccess, SQLSubquery, SQLUnaryOp,
    )
    if isinstance(expr, SQLFunctionCall) and expr.name == "audit_leaf":
        if expr.args:
            return _fully_demote_audit_to_bool(expr.args[0])
        return expr
    if isinstance(expr, SQLFunctionCall) and expr.name in {"audit_and", "audit_or", "audit_or_all"}:
        if len(expr.args) >= 2:
            left = _fully_demote_audit_to_bool(expr.args[0])
            right = _fully_demote_audit_to_bool(expr.args[1])
            op = "OR" if expr.name in {"audit_or", "audit_or_all"} else "AND"
            return SQLBinaryOp(left=left, operator=op, right=right)
        return expr
    if isinstance(expr, SQLFunctionCall) and expr.name == "audit_not":
        if expr.args:
            return SQLUnaryOp(operator="NOT", operand=_fully_demote_audit_to_bool(expr.args[0]))
        return expr
    if isinstance(expr, SQLFunctionCall) and expr.name == "audit_comparison":
        return SQLStructFieldAccess(expr=expr, field_name="result")
    if isinstance(expr, SQLFunctionCall):
        new_args = [_fully_demote_audit_to_bool(a) for a in expr.args] if expr.args else expr.args
        new_ob = (
            [(_fully_demote_audit_to_bool(o_expr), o_dir) for o_expr, o_dir in expr.order_by]
            if expr.order_by
            else expr.order_by
        )
        args_changed = bool(expr.args) and any(na is not oa for na, oa in zip(new_args, expr.args))
        ob_changed = bool(expr.order_by) and any(
            no[0] is not oo[0] for no, oo in zip(new_ob, expr.order_by)
        )
        if args_changed or ob_changed:
            return SQLFunctionCall(
                name=expr.name,
                args=new_args,
                distinct=expr.distinct,
                order_by=new_ob,
            )
        return expr
    if isinstance(expr, SQLBinaryOp):
        new_left = _fully_demote_audit_to_bool(expr.left)
        new_right = _fully_demote_audit_to_bool(expr.right)
        if new_left is not expr.left or new_right is not expr.right:
            return SQLBinaryOp(left=new_left, operator=expr.operator, right=new_right)
        return expr
    if isinstance(expr, SQLUnaryOp):
        new_operand = _fully_demote_audit_to_bool(expr.operand)
        if new_operand is not expr.operand:
            return SQLUnaryOp(operator=expr.operator, operand=new_operand, prefix=expr.prefix)
        return expr
    if isinstance(expr, SQLCase):
        changed = False
        new_whens = []
        for cond, result in expr.when_clauses:
            new_cond = _fully_demote_audit_to_bool(cond)
            if new_cond is not cond:
                changed = True
            new_whens.append((new_cond, result))
        new_else = _fully_demote_audit_to_bool(expr.else_clause) if expr.else_clause else None
        if new_else is not expr.else_clause:
            changed = True
        if changed:
            return SQLCase(when_clauses=new_whens, else_clause=new_else)
        return expr
    if isinstance(expr, SQLExists):
        new_sub = _fully_demote_audit_to_bool(expr.subquery)
        if new_sub is not expr.subquery:
            return SQLExists(subquery=new_sub)
        return expr
    if isinstance(expr, SQLSubquery):
        new_q = _fully_demote_audit_to_bool(expr.query)
        if new_q is not expr.query:
            return SQLSubquery(query=new_q)
        return expr
    if isinstance(expr, SQLAlias):
        new_e = _fully_demote_audit_to_bool(expr.expr)
        if new_e is not expr.expr:
            return SQLAlias(expr=new_e, alias=expr.alias)
        return expr
    return expr


def _deep_demote_audit_in_sql(
    node: SQLExpression, demote_projections: bool = False
) -> SQLExpression:
    """Recursively walk an entire SQL AST and demote audit structs in boolean contexts.

    For non-boolean CTEs (RESOURCE_ROWS, PATIENT_MULTI_VALUE), the translator
    may leak audit macros into WHERE clauses and CASE WHEN conditions. This
    walker strips those audit structs so they evaluate as plain booleans.

    ``demote_projections`` (FHIR4-104) additionally strips audit macros from
    SELECT *projection columns*, for a CTE whose ``value`` column must hold a
    plain value (a value-bearing Boolean define in full audit mode lowers a
    comparison inside it to an audit struct, which no consumer can cast).
    """
    # SQLSelect.columns can contain either SQLExpression nodes or (expr, alias)
    # tuples (both are valid per types.py).  Handle the tuple case so that
    # CASE WHEN conditions inside tuple-form columns are reached by the walker.
    if isinstance(node, tuple) and len(node) == 2:
        expr, alias = node
        new_expr = _deep_demote_audit_in_sql(expr, demote_projections)
        if demote_projections:
            new_expr = _fully_demote_audit_to_bool(new_expr)
        if new_expr is not expr:
            return (new_expr, alias)
        return node
    from ...translator.types import SQLArray, SQLList
    if isinstance(node, (SQLArray, SQLList)) and demote_projections:
        # A list literal of comparisons (`First({ 1 = 1, 2 = 3 })`) holds an
        # audit struct per element in full audit mode.
        old_elements = list(getattr(node, "elements", []) or [])
        new_elements = [
            _fully_demote_audit_to_bool(_deep_demote_audit_in_sql(e, True)) for e in old_elements
        ]
        if any(n is not o for n, o in zip(new_elements, old_elements)):
            return type(node)(elements=new_elements)
        return node
    if isinstance(node, SQLSelect):
        # First, deep-walk the WHERE to fix nested CASE WHEN conditions that
        # contain audit structs (e.g. CAST(CASE WHEN audit_not(...) THEN ...
        # END AS TIMESTAMP) inside comparisons).  Then demote the top-level
        # to boolean for the WHERE predicate.
        new_where = node.where
        if new_where:
            new_where = _deep_demote_audit_in_sql(new_where, demote_projections)
            new_where = _demote_audit_struct_to_bool(new_where)
        new_from = (
            _deep_demote_audit_in_sql(node.from_clause, demote_projections)
            if node.from_clause
            else None
        )
        changed = (new_where is not node.where) or (new_from is not node.from_clause)
        new_cols = []
        for c in node.columns or []:
            nc = _deep_demote_audit_in_sql(c, demote_projections)
            if nc is not c:
                changed = True
            new_cols.append(nc)
        new_joins = []
        for j in node.joins or []:
            nj = _deep_demote_audit_in_sql(j, demote_projections)
            if nj is not j:
                changed = True
            new_joins.append(nj)
        if changed:
            return SQLSelect(
                columns=new_cols,
                from_clause=new_from,
                where=new_where,
                group_by=node.group_by,
                having=node.having,
                order_by=node.order_by,
                limit=node.limit,
                joins=new_joins,
                distinct=node.distinct,
                distinct_on=node.distinct_on,
            )
        return node
    if isinstance(node, SQLSubquery):
        new_q = _deep_demote_audit_in_sql(node.query, demote_projections)
        if new_q is not node.query:
            return SQLSubquery(query=new_q)
        return node
    if isinstance(node, SQLAlias):
        new_e = _deep_demote_audit_in_sql(node.expr, demote_projections)
        if new_e is not node.expr:
            return SQLAlias(expr=new_e, alias=node.alias)
        return node
    if isinstance(node, SQLJoin):
        new_t = _deep_demote_audit_in_sql(node.table, demote_projections)
        new_on = _demote_audit_struct_to_bool(node.on_condition) if node.on_condition else None
        if new_t is not node.table or new_on is not node.on_condition:
            return SQLJoin(join_type=node.join_type, table=new_t, on_condition=new_on)
        return node
    if isinstance(node, (SQLUnion, SQLIntersect, SQLExcept)):
        cls = type(node)
        new_ops = []
        changed = False
        for op in node.operands:
            new_op = _deep_demote_audit_in_sql(op, demote_projections)
            if new_op is not op:
                changed = True
            new_ops.append(new_op)
        if changed:
            kwargs = {"operands": new_ops}
            if isinstance(node, SQLUnion):
                kwargs["distinct"] = node.distinct
            return cls(**kwargs)
        return node
    if isinstance(node, SQLCase):
        if demote_projections:
            changed = False
            new_whens = []
            for cond, res in node.when_clauses:
                nc = _demote_audit_struct_to_bool(_deep_demote_audit_in_sql(cond, True))
                nr = _deep_demote_audit_in_sql(res, True)
                if nc is not cond or nr is not res:
                    changed = True
                new_whens.append((nc, nr))
            new_else = _deep_demote_audit_in_sql(node.else_clause, True) if node.else_clause is not None else None
            if new_else is not node.else_clause:
                changed = True
            if changed:
                return SQLCase(when_clauses=new_whens, else_clause=new_else, operand=node.operand)
            return node
        return _demote_audit_struct_to_bool(node)
    if isinstance(node, SQLExists):
        new_sub = _deep_demote_audit_in_sql(node.subquery, demote_projections)
        if new_sub is not node.subquery:
            return SQLExists(subquery=new_sub)
        return node
    from ...translator.types import SQLStructFieldAccess
    if isinstance(node, SQLStructFieldAccess):
        return node
    # Recurse into expression nodes that can contain nested CASE / audit structs.
    if isinstance(node, SQLCast):
        new_inner = _deep_demote_audit_in_sql(node.expression, demote_projections)
        if new_inner is not node.expression:
            return SQLCast(expression=new_inner, target_type=node.target_type, try_cast=node.try_cast)
        return node
    if isinstance(node, SQLFunctionCall):
        if demote_projections and node.name in {
            "audit_and",
            "audit_or",
            "audit_or_all",
            "audit_not",
            "audit_leaf",
            "audit_comparison",
        }:
            if node.name == "audit_comparison" and node.args:
                return _fully_demote_audit_to_bool(
                    _deep_demote_audit_in_sql(node.args[0], True)
                )
            return _fully_demote_audit_to_bool(_deep_demote_audit_in_sql(node, False))
        if node.args or node.order_by:
            changed = False
            new_args = []
            for a in (node.args or []):
                na = _deep_demote_audit_in_sql(a, demote_projections)
                if na is not a:
                    changed = True
                new_args.append(na)
            new_ob = None
            if node.order_by:
                new_ob = []
                for o_expr, o_dir in node.order_by:
                    no = _deep_demote_audit_in_sql(o_expr, demote_projections)
                    if no is not o_expr:
                        changed = True
                    new_ob.append((no, o_dir))
            if changed:
                return SQLFunctionCall(
                    name=node.name,
                    args=new_args,
                    distinct=node.distinct,
                    order_by=new_ob if node.order_by else node.order_by,
                )
        return node
    if isinstance(node, SQLBinaryOp):
        new_left = _deep_demote_audit_in_sql(node.left, demote_projections)
        new_right = _deep_demote_audit_in_sql(node.right, demote_projections)
        if new_left is not node.left or new_right is not node.right:
            return SQLBinaryOp(left=new_left, operator=node.operator, right=new_right)
        return node
    if isinstance(node, SQLUnaryOp):
        new_operand = _deep_demote_audit_in_sql(node.operand, demote_projections)
        if new_operand is not node.operand:
            return SQLUnaryOp(operator=node.operator, operand=new_operand, prefix=node.prefix)
        return node
    return node


import re as _re


def _find_matching_paren(s: str, start: int) -> int:
    """Find the closing paren matching the open paren at *start*.

    String-literal aware (external review EXP2-010): parentheses inside
    '...' literals are data, not structure. Clinical text routinely
    carries unbalanced parens ("pain (chronic", "resolved)"), which the
    naive counter mis-reads — an early ')' truncated the match and
    produced structurally corrupt SQL, while an unclosed '(' silently
    skipped the demotion entirely (audit STRUCT flowing into a boolean
    context). Doubled '' escapes are honored.
    """
    depth = 0
    in_string = False
    i = start
    while i < len(s):
        ch = s[i]
        if in_string:
            if ch == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    i += 2  # escaped quote — stay in string
                    continue
                in_string = False
        elif ch == "'":
            in_string = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


_CASE_WHEN_AUDIT_RE = _re.compile(r"CASE\s+WHEN\s+(audit_\w+)\(")
# Named-arg pattern: `:= audit_xxx(` inside struct_pack or similar
_NAMED_ARG_AUDIT_RE = _re.compile(r":=\s+(audit_\w+)\(")
# CASE result branch: `THEN audit_xxx(` or `ELSE audit_xxx(`
_CASE_RESULT_AUDIT_RE = _re.compile(r"(?:THEN|ELSE)\s+(audit_\w+)\(")
# SQL boolean operators: `AND audit_xxx(`, `OR audit_xxx(`
_BOOL_OP_AUDIT_RE = _re.compile(r"(?:AND|OR)\s+(audit_\w+)\(")


def _demote_audit_at_pattern(sql: str, pattern: "_re.Pattern[str]", group: int = 1) -> str:
    """Wrap ``audit_xxx(...)`` calls matched by *pattern* in ``struct_extract(..., 'result')``."""
    offset = 0
    while True:
        m = pattern.search(sql, offset)
        if not m:
            break
        func_name_start = m.start(group)
        open_paren = func_name_start + len(m.group(group))  # right after the name
        close_paren = _find_matching_paren(sql, open_paren)
        if close_paren < 0:
            offset = m.end()
            continue
        audit_call = sql[func_name_start : close_paren + 1]
        replacement = f"struct_extract({audit_call}, 'result')"
        sql = sql[:func_name_start] + replacement + sql[close_paren + 1 :]
        offset = func_name_start + len(replacement)
    return sql


def demote_audit_in_text(sql: str) -> str:
    """Text-level post-processing to fix bare ``audit_xxx(...)`` calls.

    After the AST is serialised to SQL text, some expressions may still
    contain bare audit macro calls that return STRUCTs instead of BOOLEANs.

    Handled patterns:
    * ``CASE WHEN audit_xxx(...)``  — boolean predicate context
    * ``:= audit_xxx(...)``        — named arg inside struct_pack
    """
    sql = _demote_audit_at_pattern(sql, _CASE_WHEN_AUDIT_RE)
    sql = _demote_audit_at_pattern(sql, _NAMED_ARG_AUDIT_RE)
    sql = _demote_audit_at_pattern(sql, _CASE_RESULT_AUDIT_RE)
    sql = _demote_audit_at_pattern(sql, _BOOL_OP_AUDIT_RE)
    return sql


def _wrap_as_json_array_agg(sql: SQLExpression) -> SQLExpression:
    """Wrap a collection query to aggregate all rows into a JSON array string.

    When a let-clause expression is a Query/Retrieve (returns multiple rows),
    the scalar translation picks one row arbitrarily.  This wrapper changes the
    query to aggregate ALL matching rows into a JSON array string so that
    downstream fhirpath() calls can navigate each element per FHIRPath
    collection semantics.

    Handles two column forms:
    - SELECT * → aggregate alias.resource
    - SELECT list(expr) → aggregate expr directly (replace list with string_agg)
    """
    inner_select = None
    if isinstance(sql, SQLSubquery) and isinstance(sql.query, SQLSelect):
        inner_select = sql.query
    elif isinstance(sql, SQLSelect):
        inner_select = sql

    if inner_select is None:
        return sql

    agg_target = None

    # Case 1: SELECT * → aggregate alias.resource
    _is_star = (
        not inner_select.columns
        or (
            len(inner_select.columns) == 1
            and isinstance(inner_select.columns[0], SQLIdentifier)
            and inner_select.columns[0].name == '*'
        )
    )
    if _is_star:
        from_alias = None
        if isinstance(inner_select.from_clause, SQLAlias):
            from_alias = inner_select.from_clause.alias
        agg_target = (
            SQLQualifiedIdentifier(parts=[from_alias, "resource"])
            if from_alias
            else SQLIdentifier(name="resource")
        )

    # Case 2: SELECT list(expr) [or COALESCE(list(expr ORDER BY …), [])] → aggregate expr
    if agg_target is None and inner_select.columns:
        col0 = inner_select.columns[0]
        if isinstance(col0, SQLFunctionCall) and col0.name.upper() == "COALESCE" and col0.args:
            col0 = col0.args[0]
        if (
            isinstance(col0, SQLFunctionCall)
            and col0.name == "list"
            and col0.args
        ):
            agg_target = col0.args[0]

    if agg_target is None:
        return sql

    # Build: COALESCE('[' || string_agg(agg_target, ',') || ']', '[]')
    agg_expr = SQLFunctionCall(
        name="COALESCE",
        args=[
            SQLBinaryOp(
                left=SQLBinaryOp(
                    left=SQLLiteral(value="["),
                    operator="||",
                    right=SQLFunctionCall(
                        name="string_agg",
                        args=[agg_target, SQLLiteral(value=",")],
                    ),
                ),
                operator="||",
                right=SQLLiteral(value="]"),
            ),
            SQLLiteral(value="[]"),
        ],
    )

    new_select = SQLSelect(
        columns=[agg_expr],
        from_clause=inner_select.from_clause,
        joins=inner_select.joins,
        where=inner_select.where,
    )

    if isinstance(sql, SQLSubquery):
        return SQLSubquery(query=new_select)
    return new_select


class QueryMixin:
    """Query translation methods."""

    _CLINICAL_CQL_TYPES = {
        "code": "Code",
        "concept": "Concept",
        "valueset": "ValueSet",
        "codesystem": "CodeSystem",
        "vocabulary": "Vocabulary",
    }
    _VOCABULARY_SUBTYPES = {"ValueSet", "CodeSystem"}

    @staticmethod
    def _quantity_literal_preserving_sql(qty: Quantity) -> SQLLiteral:
        """Return raw Quantity JSON with authored integer/decimal spelling."""
        import json as _json

        result = SQLLiteral(
            value=_json.dumps(
                {
                    "value": qty.value,
                    "unit": qty.unit,
                    "system": "http://unitsofmeasure.org",
                }
            )
        )
        result.result_type = "Quantity"
        return result

    def _preserve_quantity_literals_in_array(
        self,
        source_expr: SQLExpression,
        source_ast: Any,
    ) -> SQLExpression:
        """Keep raw Quantity literals when a literal list becomes a query source.

        The normal Quantity literal path canonicalizes through parse_quantity().
        Native C++ parse_quantity serializes integer JSON numbers as ``1.0``,
        which is fine for most Quantity arithmetic but loses the authored
        precision needed by predecessor/successor through query aliases.
        """
        if not isinstance(source_expr, SQLArray) or not isinstance(source_ast, ListExpression):
            return source_expr
        if len(source_expr.elements) != len(source_ast.elements):
            return source_expr
        changed = False
        elements = []
        for sql_element, ast_element in zip(source_expr.elements, source_ast.elements):
            if isinstance(ast_element, Quantity):
                elements.append(self._quantity_literal_preserving_sql(ast_element))
                changed = True
            else:
                elements.append(sql_element)
        return SQLArray(elements=elements) if changed else source_expr

    def _static_clinical_type(self, node: Any) -> Optional[str]:
        """Return a statically known CQL clinical type for terminology values."""
        from ...parser.ast_nodes import InstanceExpression as _InstExpr
        from ...parser.ast_nodes import QualifiedIdentifier as _QualifiedIdentifier

        if isinstance(node, CodeSelector):
            return "Code"

        if isinstance(node, BinaryExpression):
            operator = node.operator.lower() if isinstance(node.operator, str) else node.operator
            if operator == "as":
                target = node.right
                target_name = None
                if isinstance(target, NamedTypeSpecifier):
                    target_name = target.name
                elif isinstance(target, Identifier):
                    target_name = target.name
                if target_name:
                    bare_target = self._bare_cql_type_name(target_name)
                    source_type = self._static_clinical_type(node.left)
                    if source_type is None:
                        return None
                    if bare_target == "Any":
                        return source_type
                    target_type = self._CLINICAL_CQL_TYPES.get((bare_target or "").lower())
                    if target_type and self._clinical_type_matches(source_type, target_type):
                        return source_type
                    return None
            if operator == "convert":
                target = node.right
                target_name = None
                if isinstance(target, NamedTypeSpecifier):
                    target_name = target.name
                elif isinstance(target, Identifier):
                    target_name = target.name
                if target_name:
                    bare_target = self._bare_cql_type_name(target_name)
                    source_type = self._static_clinical_type(node.left)
                    if bare_target == "Any":
                        return source_type
                    target_type = self._CLINICAL_CQL_TYPES.get((bare_target or "").lower())
                    if target_type is not None:
                        return target_type

        if isinstance(node, UnaryExpression) and node.operator == "singleton from":
            return self._static_clinical_type(node.operand)

        if isinstance(node, Query) and node.return_clause is not None:
            returned = node.return_clause.expression
            if isinstance(returned, Identifier):
                for let_clause in node.let_clauses:
                    if let_clause.alias == returned.name:
                        return self._static_clinical_type(let_clause.expression)
            return self._static_clinical_type(returned)

        if isinstance(node, _InstExpr):
            bare = self._bare_cql_type_name(node.type)
            return self._CLINICAL_CQL_TYPES.get((bare or "").lower())

        if isinstance(node, Identifier):
            meta = self.context.definition_meta.get(node.name)
            if meta and meta.cql_type:
                bare = self._bare_cql_type_name(meta.cql_type)
                clinical_type = self._CLINICAL_CQL_TYPES.get((bare or "").lower())
                if clinical_type is not None:
                    source = self._definition_source_ast(node.name, node)
                    if source is not None:
                        source_type = self._static_clinical_type(source)
                        if (
                            source_type in self._VOCABULARY_SUBTYPES
                            and clinical_type == "Vocabulary"
                        ):
                            return source_type
                    return clinical_type
            symbol = self.context.lookup_symbol(node.name)
            if symbol and getattr(symbol, "cql_type", None):
                bare = self._bare_cql_type_name(getattr(symbol, "cql_type", None))
                clinical_type = self._CLINICAL_CQL_TYPES.get((bare or "").lower())
                if clinical_type is not None:
                    return clinical_type
            if node.name in self.context.valuesets:
                return "ValueSet"
            if node.name in self.context.codesystems:
                return "CodeSystem"
            code_info = self.context.codes.get(node.name)
            if code_info:
                return "Concept" if code_info.get("is_concept") else "Code"

        if isinstance(node, _QualifiedIdentifier) and node.parts:
            if node.parts[0] in self.context.codesystems and len(node.parts) > 1:
                return "Code"
            code_info = self.context.codes.get(node.parts[-1])
            if code_info:
                return "Concept" if code_info.get("is_concept") else "Code"

        if isinstance(node, Property):
            if isinstance(node.source, Identifier) and node.source.name in self.context.includes:
                code_info = self.context.codes.get(node.path)
                if code_info:
                    return "Concept" if code_info.get("is_concept") else "Code"

        if isinstance(node, ParameterPlaceholder):
            return self._static_clinical_type_from_sql(node.sql_expr)

        return None

    def _static_clinical_type_from_sql(self, expr: SQLExpression) -> Optional[str]:
        """Infer clinical type from a pre-translated literal placeholder."""
        import json as _json

        if not isinstance(expr, SQLLiteral) or not isinstance(expr.value, str):
            return None
        text = expr.value.strip()
        if "|" in text and not text.startswith("{"):
            return "Code"
        if not text.startswith("{"):
            return None
        try:
            data = _json.loads(text)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        if isinstance(data.get("codes"), list):
            return "Concept"
        resource_type = data.get("resourceType")
        if resource_type in ("ValueSet", "CodeSystem"):
            return resource_type
        if "id" in data and "code" not in data:
            return "Vocabulary"
        if "code" in data:
            return "Code"
        return None

    def _clinical_type_matches(self, actual_type: str, target_type: str) -> bool:
        """Return true when actual CQL clinical type conforms to target type."""
        actual = self._CLINICAL_CQL_TYPES.get(actual_type.lower(), actual_type)
        target = self._CLINICAL_CQL_TYPES.get(target_type.lower(), target_type)
        if target == "Vocabulary":
            return actual in self._VOCABULARY_SUBTYPES
        return actual == target

    @staticmethod
    def _split_top_level_type_args(text: str) -> list[str]:
        """Split comma-separated type arguments without splitting nested types."""
        parts: list[str] = []
        start = 0
        angle_depth = 0
        brace_depth = 0
        for idx, char in enumerate(text):
            if char == "<":
                angle_depth += 1
            elif char == ">":
                angle_depth = max(0, angle_depth - 1)
            elif char == "{":
                brace_depth += 1
            elif char == "}":
                brace_depth = max(0, brace_depth - 1)
            elif char == "," and angle_depth == 0 and brace_depth == 0:
                part = text[start:idx].strip()
                if part:
                    parts.append(part)
                start = idx + 1
        tail = text[start:].strip()
        if tail:
            parts.append(tail)
        return parts

    @staticmethod
    def _split_top_level_field(text: str) -> tuple[str, str] | None:
        """Split ``name: Type`` for tuple type fields at the top-level colon."""
        angle_depth = 0
        brace_depth = 0
        for idx, char in enumerate(text):
            if char == "<":
                angle_depth += 1
            elif char == ">":
                angle_depth = max(0, angle_depth - 1)
            elif char == "{":
                brace_depth += 1
            elif char == "}":
                brace_depth = max(0, brace_depth - 1)
            elif char == ":" and angle_depth == 0 and brace_depth == 0:
                name = text[:idx].strip()
                value = text[idx + 1:].strip()
                if name and value:
                    return name, value
                return None
        return None

    def _normalize_structural_type_name(self, type_name: str) -> str:
        """Normalize namespaces inside structural type names for comparison."""
        name = str(type_name).strip()
        if name.startswith("List<") and name.endswith(">"):
            inner = self._normalize_structural_type_name(name[len("List<"):-1])
            return f"List<{inner}>"
        if name.startswith("Interval<") and name.endswith(">"):
            inner = self._normalize_structural_type_name(name[len("Interval<"):-1])
            return f"Interval<{inner}>"
        if name.startswith("Choice<") and name.endswith(">"):
            choices = [
                self._normalize_structural_type_name(part)
                for part in self._split_top_level_type_args(name[len("Choice<"):-1])
            ]
            return f"Choice<{', '.join(choices)}>"
        if name.startswith("Tuple {") and name.endswith("}"):
            inner = name[len("Tuple {"):-1].strip()
            fields = []
            for part in self._split_top_level_type_args(inner):
                field = self._split_top_level_field(part)
                if field is None:
                    continue
                field_name, field_type = field
                fields.append(
                    f"{field_name}: {self._normalize_structural_type_name(field_type)}"
                )
            return f"Tuple {{ {', '.join(fields)} }}"
        return self._bare_cql_type_name(name) or name

    def _tuple_type_elements_from_name(self, type_name: str) -> dict[str, str] | None:
        name = self._normalize_structural_type_name(type_name)
        if not (name.startswith("Tuple {") and name.endswith("}")):
            return None
        inner = name[len("Tuple {"):-1].strip()
        result: dict[str, str] = {}
        if not inner:
            return result
        for part in self._split_top_level_type_args(inner):
            field = self._split_top_level_field(part)
            if field is None:
                return None
            field_name, field_type = field
            result[field_name] = field_type
        return result

    def _type_specifier_name(self, specifier: Any) -> str:
        """Return a stable CQL type name for supported structural specifiers."""
        if isinstance(specifier, NamedTypeSpecifier):
            return specifier.name
        if isinstance(specifier, ListTypeSpecifier):
            return f"List<{self._type_specifier_name(specifier.element_type)}>"
        if isinstance(specifier, IntervalTypeSpecifier):
            return f"Interval<{self._type_specifier_name(specifier.point_type)}>"
        if isinstance(specifier, ChoiceTypeSpecifier):
            choices = ", ".join(
                self._type_specifier_name(choice)
                for choice in specifier.choices
            )
            return f"Choice<{choices}>"
        if isinstance(specifier, TupleTypeSpecifier):
            elements = ", ".join(
                f"{element.name}: {self._type_specifier_name(element.type)}"
                for element in specifier.elements
            )
            return f"Tuple {{ {elements} }}"
        return str(specifier)

    def _ensure_known_type_specifier_target(self, specifier: Any, operator: str) -> None:
        """Validate named leaves inside composite CQL type specifiers."""
        if isinstance(specifier, NamedTypeSpecifier):
            self._ensure_known_named_type_target(specifier.name, operator)
            return
        if isinstance(specifier, ListTypeSpecifier):
            self._ensure_known_type_specifier_target(specifier.element_type, operator)
            return
        if isinstance(specifier, IntervalTypeSpecifier):
            self._ensure_known_type_specifier_target(specifier.point_type, operator)
            return
        if isinstance(specifier, ChoiceTypeSpecifier):
            for choice in specifier.choices:
                self._ensure_known_type_specifier_target(choice, operator)
            return
        if isinstance(specifier, TupleTypeSpecifier):
            for element in specifier.elements:
                self._ensure_known_type_specifier_target(element.type, operator)
            return

    def _static_structural_type_name(self, node: Any, _depth: int = 0) -> Optional[str]:
        """Infer exact CQL structural type when it is known before SQL execution.

        ``_depth`` bounds the AGGREGATE route this method takes through a
        define reference (``define A: Max(B)``): a mutually recursive define
        pair would otherwise recurse forever. Other branches keep their
        historical (unguarded) recursion.
        """
        if _depth > 12:
            return None
        if isinstance(node, UnaryExpression):
            operator = node.operator.lower() if isinstance(node.operator, str) else node.operator
            if operator == "singleton from":
                operand_type = self._static_structural_type_name(node.operand, _depth + 1)
                if operand_type and operand_type.startswith("List<") and operand_type.endswith(">"):
                    return operand_type[5:-1]
                return operand_type
        if isinstance(node, DateTimeLiteral):
            if node.value.startswith("T"):
                return "Time"
            return "DateTime" if "T" in node.value else "Date"
        if isinstance(node, TimeLiteral):
            return "Time"
        if isinstance(node, Quantity):
            return "Quantity"
        if isinstance(node, InstanceExpression):
            bare = self._bare_cql_type_name(node.type)
            return bare
        if isinstance(node, TupleExpression):
            elements = []
            for element in node.elements:
                element_type = self._static_structural_type_name(element.type) or "Any"
                elements.append(f"{element.name}: {element_type}")
            return f"Tuple {{ {', '.join(elements)} }}"
        if isinstance(node, CodeSelector):
            return "Code"
        if isinstance(node, Literal):
            if node.value is None:
                return None
            literal_type = getattr(node, "type", None)
            if literal_type:
                return literal_type
            if isinstance(node.value, bool):
                return "Boolean"
            if isinstance(node.value, int):
                return "Integer"
            if isinstance(node.value, float):
                return "Decimal"
            if isinstance(node.value, str):
                return "String"
        if isinstance(node, ListExpression):
            element_types = [
                self._static_structural_type_name(element)
                for element in node.elements
            ]
            known = [item for item in element_types if item is not None]
            if not known:
                return "List<Any>"
            first = known[0]
            if all(item == first for item in known):
                return f"List<{first}>"
            return "List<Any>"
        if isinstance(node, Interval):
            point_types = []
            if node.low is not None:
                point_types.append(self._static_structural_type_name(node.low))
            if node.high is not None:
                point_types.append(self._static_structural_type_name(node.high))
            known = [item for item in point_types if item is not None]
            if not known:
                return "Interval<Any>"
            first = known[0]
            if all(item == first for item in known):
                return f"Interval<{first}>"
            return "Interval<Any>"
        if isinstance(node, FunctionRef):
            # An aggregate returns its argument's ELEMENT type (CQL 1.5
            # Appendix B). Typing it here is what routes a comparison between
            # a quantity aggregate and a static Quantity literal through
            # `quantity_compare`: without it `Max(<quantity list>) > 300 '1'`
            # compared a Quantity JSON VARCHAR against an INTEGER_LITERAL
            # (DuckDB Binder Error) and, through a define alias, silently
            # answered FALSE (TRY_CAST(<quantity JSON> AS DOUBLE) -> NULL).
            _aggregate_name = (node.name or "").lower()
            if _aggregate_name in _ELEMENT_TYPED_AGGREGATES:
                if _depth >= 4:  # `define A: Max(B)` / `define B: Max(A)`
                    return None
                _aggregate_args = getattr(node, "arguments", None) or []
                if len(_aggregate_args) == 1:
                    _element_type = self._static_structural_type_name(
                        _aggregate_args[0], _depth + 1
                    )
                    if _element_type and _element_type.startswith("List<") and _element_type.endswith(">"):
                        _element_type = _element_type[5:-1]
                    if _element_type and _element_type != "Any":
                        return _element_type
                return None
            return {
                "toboolean": "Boolean",
                "tointeger": "Integer",
                "tolong": "Long",
                "todecimal": "Decimal",
                "tostring": "String",
                "todate": "Date",
                "todatetime": "DateTime",
                "totime": "Time",
                "toquantity": "Quantity",
                "toratio": "Ratio",
                "toconcept": "Concept",
                "date": "Date",
                "datetime": "DateTime",
                "time": "Time",
                "today": "Date",
                "now": "DateTime",
                "timeofday": "Time",
                "abs": "Decimal",
                "ceiling": "Integer",
                "floor": "Integer",
                "exp": "Decimal",
                "log": "Decimal",
                "ln": "Decimal",
            }.get(node.name.lower())
        if isinstance(node, Query):
            sources = node.source if isinstance(node.source, list) else [node.source]
            if node.return_clause and getattr(node.return_clause, "expression", None) is not None:
                returned = node.return_clause.expression
                if isinstance(returned, Identifier):
                    for source in sources:
                        if isinstance(source, QuerySource) and source.alias == returned.name:
                            return self._static_structural_type_name(
                                source.expression, _depth + 1
                            )
                return self._static_structural_type_name(returned, _depth + 1)
            if len(sources) == 1 and isinstance(sources[0], QuerySource):
                source_type = self._static_structural_type_name(
                    sources[0].expression, _depth + 1
                )
                if source_type and source_type.startswith("List<") and source_type.endswith(">"):
                    return source_type[5:-1]
                return source_type
        if isinstance(node, BinaryExpression):
            operator = node.operator.lower() if isinstance(node.operator, str) else node.operator
            if operator == "as":
                target = node.right
                if isinstance(target, NamedTypeSpecifier):
                    bare_target = target.name.split(".")[-1]
                    source_type = self._static_structural_type_name(node.left)
                    if bare_target == "Any":
                        return source_type
                    if (
                        bare_target == "Vocabulary"
                        and source_type in self._VOCABULARY_SUBTYPES
                    ):
                        return source_type
                    return target.name
                if isinstance(target, Identifier):
                    bare_target = target.name.split(".")[-1]
                    source_type = self._static_structural_type_name(node.left)
                    if bare_target == "Any":
                        return source_type
                    if (
                        bare_target == "Vocabulary"
                        and source_type in self._VOCABULARY_SUBTYPES
                    ):
                        return source_type
                    return target.name
                if isinstance(target, (ListTypeSpecifier, IntervalTypeSpecifier, ChoiceTypeSpecifier, TupleTypeSpecifier)):
                    target_name = self._type_specifier_name(target)
                    source_type = self._static_structural_type_name(node.left)
                    if source_type and self._structural_type_conforms(source_type, target_name):
                        return source_type
                    return target_name
            if operator == "convert":
                target = node.right
                if isinstance(target, NamedTypeSpecifier):
                    bare_target = self._bare_cql_type_name(target.name)
                    if bare_target == "Any":
                        return self._static_structural_type_name(node.left)
                    return target.name
                if isinstance(target, Identifier):
                    bare_target = self._bare_cql_type_name(target.name)
                    if bare_target == "Any":
                        return self._static_structural_type_name(node.left)
                    return target.name
                if isinstance(target, (ListTypeSpecifier, IntervalTypeSpecifier, ChoiceTypeSpecifier, TupleTypeSpecifier)):
                    return self._type_specifier_name(target)
        if isinstance(node, Identifier):
            if node.name in self.context.valuesets:
                return "ValueSet"
            if node.name in self.context.codesystems:
                return "CodeSystem"
            code_info = self.context.codes.get(node.name)
            if code_info:
                return "Concept" if code_info.get("is_concept") else "Code"
            meta = self.context.definition_meta.get(node.name)
            if meta and meta.cql_type and meta.cql_type != "Any":
                return meta.cql_type
            ast_def = self._definition_source_ast(node.name, node)
            if ast_def is not None and ast_def is not node:
                return self._static_structural_type_name(ast_def, _depth + 1)
        if isinstance(node, Property) and isinstance(node.source, Identifier):
            source_ast = self.context.get_alias_source_ast(node.source.name)
            field_type = self._static_tuple_field_type(source_ast, node.path)
            if field_type:
                return field_type
        return None

    def _static_tuple_field_type(
        self,
        source_ast: Any,
        field_name: str,
        _depth: int = 0,
    ) -> Optional[str]:
        """Infer a tuple field type from a static query/list source."""
        if source_ast is None or _depth > 6:
            return None
        if isinstance(source_ast, ListExpression):
            field_types = [
                self._static_tuple_field_type(element, field_name, _depth + 1)
                for element in source_ast.elements
            ]
            known = [field_type for field_type in field_types if field_type]
            if not known:
                return None
            first = known[0]
            if all(field_type == first for field_type in known):
                return first
            return None
        if isinstance(source_ast, TupleExpression):
            for element in source_ast.elements:
                if element.name != field_name:
                    continue
                static_type = self._static_structural_type_name(element.type)
                if static_type:
                    return static_type
                inferred_type = self._infer_cql_type(element.type)
                return inferred_type if inferred_type != "Any" else None
        if isinstance(source_ast, Query):
            ret_expr = (
                source_ast.return_clause.expression
                if source_ast.return_clause is not None
                else None
            )
            if isinstance(ret_expr, TupleExpression):
                return self._static_tuple_field_type(ret_expr, field_name, _depth + 1)
            if isinstance(ret_expr, Identifier):
                sources = source_ast.source if isinstance(source_ast.source, list) else [source_ast.source]
                for source in sources:
                    if isinstance(source, QuerySource) and source.alias == ret_expr.name:
                        return self._static_tuple_field_type(source.expression, field_name, _depth + 1)
        if isinstance(source_ast, Identifier):
            meta = self.context.definition_meta.get(source_ast.name)
            if meta and meta.quantity_fields and field_name in meta.quantity_fields:
                return "Quantity"
            # InferenceMixin lives on CQLToSQLTranslator; the embedded
            # ExpressionTranslator may not carry it (it8: reachable now that
            # stored-list define alias sources are recorded).
            _fn = getattr(self, "_definition_tuple_field_type", None)
            field_type = _fn(source_ast.name, field_name, set()) if _fn else None
            return field_type if field_type and field_type != "Any" else None
        return None

    def _is_static_non_null_structural_value(self, node: Any) -> bool:
        """Return true for AST values whose non-nullness is compile-time known."""
        if isinstance(node, (Quantity, DateTimeLiteral, TimeLiteral, ListExpression, Interval, InstanceExpression, TupleExpression, CodeSelector)):
            return True
        if isinstance(node, Literal):
            return node.value is not None
        if isinstance(node, Identifier):
            if (
                node.name in self.context.valuesets
                or node.name in self.context.codesystems
                or node.name in self.context.codes
            ):
                return True
            ast_defs = getattr(self.context, "_definition_cql_asts", {})
            ast_def = ast_defs.get(node.name)
            if ast_def is not None and ast_def is not node:
                return self._is_static_non_null_structural_value(ast_def)
        return False

    def _definition_ast_for_identifier(self, node: Any) -> Optional[Any]:
        if isinstance(node, Identifier):
            ast_def = self._definition_source_ast(node.name, node)
            if ast_def is not None and ast_def is not node:
                return ast_def
        return None

    def _definition_source_ast(self, name: str, current: Any = None) -> Optional[Any]:
        """Return the original CQL AST for a definition when available."""
        ast_defs = getattr(self.context, "_definition_cql_asts", {})
        ast_def = ast_defs.get(name)
        if ast_def is None:
            ast_def = self.context.expression_definitions.get(name)
        if ast_def is current:
            return None
        return ast_def

    def _is_static_clinical_definition(self, node: Any, depth: int = 0) -> bool:
        """True when a definition body is a static clinical literal value.

        CQL-02 QA-004: such definitions are library constants (no retrieve,
        query, or patient-data dependency) and must be inlined at reference
        sites rather than emitted as patient-correlated CTE lookups.
        """
        if depth > 8:
            return False
        if isinstance(node, CodeSelector):
            return True
        if isinstance(node, InstanceExpression) and self._bare_cql_type_name(
            node.type
        ) in ("Code", "Concept"):
            return True
        if isinstance(node, Identifier):
            if (
                node.name in self.context.valuesets
                or node.name in self.context.codesystems
                or node.name in self.context.codes
            ):
                return True
            nested = self._definition_source_ast(node.name)
            if nested is not None and nested is not node:
                return self._is_static_clinical_definition(nested, depth + 1)
        return False

    def _is_static_temporal_definition(self, node: Any, depth: int = 0) -> bool:
        """True when a definition body is a static temporal literal value.

        CQL-03 QA-002: temporal literal defines (Date/DateTime/Time
        literals, including through define-alias chains) are library
        constants with no retrieve/query dependency. Inlining them at
        reference sites avoids patient-correlated CTE lookups against
        literal CTEs that have no patient_id column (Binder error
        end-to-end), mirroring the CQL-02 static clinical inlining.
        """
        if depth > 8:
            return False
        if isinstance(node, (DateTimeLiteral, TimeLiteral)):
            return True
        if isinstance(node, Identifier):
            nested = self._definition_source_ast(node.name)
            if nested is not None and nested is not node:
                return self._is_static_temporal_definition(nested, depth + 1)
        return False

    def _is_static_scalar_literal_definition(self, node: Any, depth: int = 0) -> bool:
        """True when a definition body is a static scalar literal value.

        V22-QA-001 (Domain 3 HISTORIAN, 2026-11-06): scalar literal
        defines (Integer/Decimal/String/Boolean/Long/null ``Literal``
        nodes, including through define-alias chains) are library
        constants with no retrieve/query dependency. Without inlining,
        every reference emits a patient-correlated lookup against a
        literal CTE that has no ``patient_id`` column — Binder error
        end-to-end for any library like ``define N: 0.1; define M: N +
        0.2``. Mirrors the CQL-02 clinical / CQL-03 temporal inlining.
        """
        return self._is_pure_static_scalar_expression(node, depth)

    def _is_pure_static_scalar_expression(self, node: Any, depth: int = 0) -> bool:
        """True for expression trees composed ONLY of scalar literals.

        Accepted: String/Boolean/null Literals, Quantity literals, and
        ListExpressions of Literals, plus define-alias chains to those.
        NOT accepted: bare Integer/Decimal/Long Literals — CQL-01 pins
        alias-chain arithmetic semantics (DECIMAL(28,8) scale, DECIMAL(38,0)
        wide-compute + narrow, Long typing) that ride the definition-alias
        subquery cast path in ``_operators.py``; inlining a numeric alias
        would silently reroute it onto the literal exact-fold path. Also
        rejected: Binary/Unary expressions, retrieves, queries, properties,
        function calls — those keep their CTE semantics (DQM lowering
        routes must not change).
        """
        if depth > 8:
            return False
        if isinstance(node, Literal):
            if isinstance(node.value, bool) or node.value is None:
                return True
            if isinstance(node.value, str):
                return True
            # Numeric literals: keep the alias-subquery cast path.
            return False
        if isinstance(node, Quantity):
            return True
        if isinstance(node, ListExpression):
            # Inside a list, bare numeric Literals are fine — stored-list
            # consumers (Sum/Count/...) have no CQL-01 arithmetic-cast
            # doctrine tied to the alias-subquery shape.
            return all(
                isinstance(e, Literal)
                or self._is_pure_static_scalar_expression(e, depth + 1)
                for e in node.elements
            )
        if isinstance(node, Identifier):
            nested = self._definition_source_ast(node.name)
            if nested is not None and nested is not node:
                return self._is_pure_static_scalar_expression(nested, depth + 1)
        return False

    def _static_conversion_source_node(self, node: Any) -> Optional[Any]:
        """Return the definition body for conversion operands that are safe to inline.

        Expression-level translation commonly turns definition references into
        patient-correlated CTE lookups. That is correct for data-dependent
        definitions, but literal/static aliases used by conversion operators
        should retain their scalar expression shape.
        """
        source = self._definition_ast_for_identifier(node)
        if source is not None and self._is_static_conversion_inline_candidate(source):
            return source
        return None

    def _is_static_conversion_inline_candidate(self, node: Any, depth: int = 0) -> bool:
        """True when *node* is a scalar expression with no retrieve/query dependency."""
        if depth > 8:
            return False
        if isinstance(node, (Literal, Quantity, DateTimeLiteral, TimeLiteral, CodeSelector)):
            return True
        if isinstance(node, InstanceExpression):
            return True
        if isinstance(node, Identifier):
            if (
                node.name in self.context.valuesets
                or node.name in self.context.codesystems
                or node.name in self.context.codes
            ):
                return True
            source = self._definition_ast_for_identifier(node)
            return (
                source is not None
                and self._is_static_conversion_inline_candidate(source, depth + 1)
            )
        if isinstance(node, FunctionRef):
            static_functions = {
                "canconvertquantity",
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
                "date",
                "datetime",
                "time",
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
            if node.name.lower() not in static_functions:
                return False
            return all(
                self._is_static_conversion_inline_candidate(arg, depth + 1)
                for arg in (node.arguments or [])
            )
        if isinstance(node, BinaryExpression):
            operator = node.operator.lower() if isinstance(node.operator, str) else node.operator
            if operator in {"as", "convert"}:
                return self._is_static_conversion_inline_candidate(node.left, depth + 1)
            return (
                self._is_static_conversion_inline_candidate(node.left, depth + 1)
                and self._is_static_conversion_inline_candidate(node.right, depth + 1)
            )
        if isinstance(node, UnaryExpression):
            return self._is_static_conversion_inline_candidate(node.operand, depth + 1)
        if isinstance(node, ListExpression):
            return all(
                self._is_static_conversion_inline_candidate(item, depth + 1)
                for item in node.elements
            )
        if isinstance(node, Interval):
            return all(
                item is None or self._is_static_conversion_inline_candidate(item, depth + 1)
                for item in (node.low, node.high)
            )
        if isinstance(node, TupleExpression):
            return all(
                self._is_static_conversion_inline_candidate(element.type, depth + 1)
                for element in node.elements
            )
        return False

    def _structural_type_conforms(self, actual_type: str, target_type: str) -> bool:
        """Return true when a statically known CQL type conforms to a target."""
        actual = self._normalize_structural_type_name(actual_type)
        target = self._normalize_structural_type_name(target_type)
        if target in ("Any", "any"):
            return True
        if target == "Vocabulary" and actual in self._VOCABULARY_SUBTYPES:
            return True
        if actual.startswith("Choice<") and actual.endswith(">") and target.startswith("Choice<") and target.endswith(">"):
            actual_choices = self._split_top_level_type_args(actual[len("Choice<"):-1])
            target_choices = self._split_top_level_type_args(target[len("Choice<"):-1])
            return all(
                any(self._structural_type_conforms(actual_choice, target_choice) for target_choice in target_choices)
                for actual_choice in actual_choices
            )
        if target.startswith("Choice<") and target.endswith(">"):
            choices = self._split_top_level_type_args(target[len("Choice<"):-1])
            return any(self._structural_type_conforms(actual, choice) for choice in choices)
        if actual.startswith("Choice<") and actual.endswith(">"):
            return False
        if actual == target:
            return True
        if actual.startswith("List<") and target.startswith("List<"):
            actual_inner = actual[len("List<"):-1]
            target_inner = target[len("List<"):-1]
            return self._structural_type_conforms(actual_inner, target_inner)
        if actual.startswith("Interval<") and target.startswith("Interval<"):
            actual_inner = actual[len("Interval<"):-1]
            target_inner = target[len("Interval<"):-1]
            return self._structural_type_conforms(actual_inner, target_inner)
        actual_tuple = self._tuple_type_elements_from_name(actual)
        target_tuple = self._tuple_type_elements_from_name(target)
        if actual_tuple is not None and target_tuple is not None:
            for field_name, target_field_type in target_tuple.items():
                actual_field_type = actual_tuple.get(field_name)
                if actual_field_type is None:
                    return False
                if not self._structural_type_conforms(actual_field_type, target_field_type):
                    return False
            return True
        return False

    def _translate_retrieve(self, node, boolean_context: bool = False, list_context: bool = True) -> SQLExpression:
        """
        Handle: [Condition: "Diabetes"], [Observation: "Lab Value"]

        Returns a placeholder that will be resolved to a CTE reference after CTEs are built.

        Args:
            node: The Retrieve AST node
            boolean_context: Ignored (placeholder handles all contexts)
            list_context: Ignored (placeholder handles all contexts)

        Returns:
            RetrievePlaceholder for the retrieve
        """
        # Get resource type (e.g., "Condition", "Observation")
        resource_type = getattr(node, 'type', None)
        if not resource_type:
            return SQLNull()

        # Normalize resource type (e.g., USCoreBloodPressureProfile -> Observation)
        profile_url = None
        registry = self.context.profile_registry
        _profile_name = resource_type
        # Model-QUALIFIED retrieves ([USQualityCore.MedicationRequest]) resolve
        # through the profiled model's registry entry FIRST so they carry the
        # model's profile URL (and meta.profile filter); unqualified/plain-FHIR
        # retrieves keep the existing bare-name/base-type semantics.
        _model_qualifier = getattr(node, "model", None)
        resolved = None
        if _model_qualifier and _model_qualifier not in ("FHIR", "System"):
            # FHIR4-116. CQL 1.5.3 (May 2019 STU4) Developer's Guide 3.2 "Multiple Data
            # Models": "If the class name has a qualifier, then the qualifier specifies the
            # model to be searched, and only that model is used to attempt a resolution. If
            # the qualifier specifies the name of a model that cannot be found in the current
            # library, an error is thrown that the referenced model cannot be found. [...]
            # If no exact match is found, an error is thrown that the qualified class name
            # cannot be resolved." The qualifier used to be decoration: a miss here fell
            # through to the NAMESPACE-BLIND name lookup and then to the bare base type, so
            # `[BogusModel.Observation]` returned every Observation and
            # `[USQualityCore.ConditionProblemsHealthConcerns]` filtered on a QI-Core URL.
            # The library whose code is being translated (the INCLUDED library
            # while its body is inlined), never the caller's declarations.
            declared = self.context.models_in_scope()
            if _model_qualifier not in declared:
                raise TranslationError(
                    f"Data model '{_model_qualifier}' in retrieve "
                    f"[{_model_qualifier}.{resource_type}] cannot be found: this library "
                    f"does not declare it. Reference it with a `using` declaration "
                    f"(declared: {', '.join(sorted(declared)) or 'none'})."
                )
            resolved = registry.resolve_qualified_profile(_model_qualifier, resource_type)
            if resolved is None:
                # no profiled class of that name in that model: the class is the base
                # FHIR type (e.g. [USQualityCore.Encounter]), which must itself exist
                schema = getattr(self.context, "fhir_schema", None)
                known = set(getattr(schema, "resources", {}) or {}) | _spec_resource_types()
                if resource_type not in known:
                    raise TranslationError(
                        f"Qualified type '{_model_qualifier}.{resource_type}' in retrieve "
                        f"[{_model_qualifier}.{resource_type}] cannot be resolved: the "
                        f"'{_model_qualifier}' data model declares no class "
                        f"'{resource_type}'."
                    )
        else:
            resolved = registry.resolve_named_profile(resource_type)
        if resolved is not None:
            resource_type, profile_url = resolved


        # Reject unknown resource types at translation time (BUGFIX-002/U1):
        # an unrecognized type would otherwise lower to an empty CTE
        # (`WHERE r.resourceType = '<type>'`) and silently evaluate to
        # false/empty in boolean contexts. Accept the spec-published
        # resource-type value set (viewdef metadata) plus any resource
        # loaded in the active FHIR schema registry (custom schemas).
        schema = getattr(self.context, "fhir_schema", None)
        schema_types = set(getattr(schema, "resources", {}) or {})
        if (
            resource_type not in _spec_resource_types()
            and resource_type not in schema_types
        ):
            # TranslationError is imported at module level (line 32); a local
            # import here would shadow it and break other raises in this
            # function scope (UnboundLocalError).
            raise TranslationError(
                f"Unknown FHIR resource type '{resource_type}' in retrieve "
                f"[{resource_type}]. Use a resource type from the FHIR "
                f"specification or load a custom schema containing it."
            )

        # Get terminology filter if present (shared with translator.py's
        # _retrieve_promotion_source so resolution and unresolvable-canonical
        # validation stay in lockstep).
        terminology = getattr(node, "terminology", None)
        valueset, code_property, equivalent_terminology = resolve_retrieve_terminology(
            terminology, self.context, resource_type=resource_type
        )

        # Return placeholder. CQL 2.0 equivalent-terminology retrieves
        # (`code ~in "VS"` / `path ~contains "Code"`) carry a leading '~'
        # marker on the valueset string so retrieve keys (built from this
        # string) distinguish exact vs equivalent membership CTEs; the
        # marker is stripped in build_retrieve_cte.
        marked_valueset = f"~{valueset}" if equivalent_terminology and valueset else valueset
        # CQL 2.0 multi-filter retrieves (FHIR-31397): resolve each
        # additional comma-separated filter to a (kind, target) and encode
        # it onto the valueset string so retrieve keys/CTEs distinguish
        # filtered retrieves (decoded into ANDed WHERE predicates in
        # build_retrieve_cte).
        for mf in getattr(node, "additional_filters", None) or []:
            kind, target = self._resolve_additional_retrieve_filter(
                mf, resource_type=resource_type
            )
            from ..cte_builder import encode_retrieve_filter
            marked_valueset = (marked_valueset or "") + encode_retrieve_filter(
                mf.property, kind, target
            )
        # Return placeholder
        return RetrievePlaceholder(
            resource_type=resource_type,
            valueset=marked_valueset or None,
            profile_url=profile_url,
            code_property=code_property,
        )

    def _resolve_additional_retrieve_filter(
        self, mf, resource_type: Optional[str] = None
    ) -> tuple:
        """Resolve one CQL 2.0 multi-filter retrieve filter to (kind, target).

        kind: 'in' (exact ValueSet membership), '~in' (equivalent
        membership), 'code' (exact direct-code), '~code' (equivalent
        direct-code). target: ValueSet URL or ``urn:cql:code:<system>|<code>``.
        """
        return resolve_additional_retrieve_filter(
            mf, self.context, resource_type=resource_type
        )

    def _translate_query_source(self, node, boolean_context: bool = False) -> SQLExpression:
        """Handle: [Condition: "Diabetes"] D (the source with alias)"""
        return self.translate(node.expression, boolean_context)

    # ------------------------------------------------------------------
    # Let-clause processing with CTE promotion
    # ------------------------------------------------------------------

    # Minimum reference count to promote a let variable to a CTE.
    # Below this threshold, the let expression is inlined at every reference.
    _LET_CTE_THRESHOLD = 3

    def _count_let_refs(self, ast_node, var_name: int) -> int:
        """Count how many times *var_name* appears as an Identifier in an AST subtree."""
        return self._count_let_refs_many(ast_node, {var_name}).get(var_name, 0)

    def _count_let_refs_many(self, ast_node, var_names: set[str]) -> dict[str, int]:
        """Count Identifier references for multiple let variables in one AST walk."""
        if not var_names:
            return {}

        counts = {name: 0 for name in var_names}
        # Use a stack to avoid recursion on deep ASTs
        stack = [ast_node]
        while stack:
            n = stack.pop()
            if n is None:
                continue
            if isinstance(n, Identifier) and id(n) != id(ast_node):
                # Use object identity on the `name` field isn't reliable
                # because Identifier may be subclassed; compare by name.
                name = getattr(n, 'name', None)
                if name in counts:
                    counts[name] += 1
                continue
            # Recurse into common AST node children
            for child in self._ast_children(n):
                stack.append(child)
        return counts

    @staticmethod
    def _ast_children(node) -> list:
        """Yield direct children of an AST node for tree walking."""
        children = []
        if hasattr(node, '__dataclass_fields__'):
            for f in node.__dataclass_fields__:
                v = getattr(node, f, None)
                if isinstance(v, list):
                    children.extend(v)
                elif hasattr(v, '__dataclass_fields__'):
                    children.append(v)
        # Handle tuple children (e.g., SQLCase when_clauses)
        return children

    def _rewrite_outer_aliases(self, ast_node, new_alias: str):
        """Rewrite outer-scope references in a SQL AST subtree for CTE bodies.

        When a let variable is promoted to a CTE, its expression may contain
        references that are only valid in the outer query scope:

        1. ``_pt`` qualified identifiers (the ``_patients`` table alias) are
           rewritten to use *new_alias* (the resource alias available in the
           CTE body's FROM clause).
        2. ``_lt_X`` identifiers (lambda parameters for let variable ``X``)
           are replaced with the stored let-variable expression, making the
           CTE body self-contained.

        Returns (rewritten_node, resolved_lets set).
        Returns (None, set) if an unresolvable ``_lt_`` reference is found
        (caller should fall back to inline).
        """
        if ast_node is None or not hasattr(ast_node, '__dataclass_fields__'):
            return ast_node, set()
        stack = [ast_node]
        unresolved = False
        resolved_lets = set()

        def _try_replace_lt(ref_node):
            """If ref_node is an _lt_ identifier, return replacement or set unresolved."""
            nonlocal unresolved
            if isinstance(ref_node, SQLIdentifier) and ref_node.name.startswith("_lt_"):
                let_name = ref_node.name[4:]
                if let_name in self.context.let_variables:
                    replacement = self.context.let_variables[let_name]
                    if isinstance(replacement, SQLSubquery):
                        # Check if the referenced let CTE has a _row_key column
                        _lt_cte_name, _match_res = self._let_lookup_info(replacement)
                        if _lt_cte_name:
                            return self._make_let_cte_lookup(
                                _lt_cte_name,
                                new_alias,
                                match_resource=_match_res,
                            )
                    resolved_lets.add(let_name)
                    return replacement
                else:
                    unresolved = True
            return None  # not an _lt_ ref

        while stack:
            n = stack.pop()
            if n is None or not hasattr(n, '__dataclass_fields__'):
                continue
            for f in n.__dataclass_fields__:
                v = getattr(n, f, None)
                if v is None:
                    continue
                # Case 1: _pt.col -> new_alias.col
                if isinstance(v, SQLQualifiedIdentifier) and v.parts and v.parts[0] == "_pt":
                    object.__setattr__(v, 'parts', [new_alias] + list(v.parts[1:]))
                # Case 2: direct field is _lt_ identifier
                elif isinstance(v, SQLIdentifier):
                    repl = _try_replace_lt(v)
                    if repl is not None:
                        setattr(n, f, repl)
                # Case 3: list — scan items for _lt_ identifiers AND recurse
                elif isinstance(v, list):
                    for i, item in enumerate(v):
                        if isinstance(item, SQLIdentifier):
                            repl = _try_replace_lt(item)
                            if repl is not None:
                                v[i] = repl
                        elif isinstance(item, SQLQualifiedIdentifier) and item.parts and item.parts[0] == "_pt":
                            object.__setattr__(item, 'parts', [new_alias] + list(item.parts[1:]))
                        elif item is not None and hasattr(item, '__dataclass_fields__'):
                            stack.append(item)
                        elif isinstance(item, tuple):
                            stack.extend(item)
                # Case 4: nested dataclass
                elif hasattr(v, '__dataclass_fields__'):
                    stack.append(v)
                elif isinstance(v, tuple):
                    stack.extend(v)
        if unresolved:
            return None, resolved_lets
        return ast_node, resolved_lets

    def _resource_row_key_expr(self, source_alias: str) -> SQLExpression:
        """Build a stable per-resource key expression for row-correlated CTE lookups."""
        resource_expr = SQLQualifiedIdentifier(parts=[source_alias, "resource"])
        resource_id = SQLFunctionCall(
            name="fhirpath_text",
            args=[resource_expr, SQLLiteral(value="id")],
        )
        if self.context._alias_resource_types.get(source_alias):
            return SQLFunctionCall(
                name="COALESCE",
                args=[
                    resource_id,
                    SQLCast(expression=resource_expr, target_type="VARCHAR"),
                ],
            )

        typed_id = SQLBinaryOp(
            left=SQLBinaryOp(
                left=SQLFunctionCall(
                    name="fhirpath_text",
                    args=[resource_expr, SQLLiteral(value="resourceType")],
                ),
                operator="||",
                right=SQLLiteral(value="/"),
            ),
            operator="||",
            right=resource_id,
        )
        return SQLFunctionCall(
            name="COALESCE",
            args=[
                typed_id,
                SQLCast(expression=resource_expr, target_type="VARCHAR"),
            ],
        )

    def _sql_references_column(self, node: SQLExpression | None, column_name: str) -> bool:
        """Return True when a SQL AST subtree references *column_name*."""
        stack = [node]
        while stack:
            current = stack.pop()
            if current is None:
                continue
            if isinstance(current, SQLIdentifier) and current.name == column_name:
                return True
            if isinstance(current, SQLQualifiedIdentifier) and current.parts:
                if any(part == column_name for part in current.parts):
                    return True
            if isinstance(current, tuple):
                stack.extend(current)
                continue
            if isinstance(current, list):
                stack.extend(current)
                continue
            if not hasattr(current, "__dataclass_fields__"):
                continue
            for field_name in current.__dataclass_fields__:
                stack.append(getattr(current, field_name, None))
        return False

    def _let_lookup_info(self, lookup: SQLExpression) -> tuple[str | None, bool]:
        """Extract the CTE name and row-key usage from a let lookup subquery."""
        if not isinstance(lookup, SQLSubquery) or not isinstance(lookup.query, SQLSelect):
            return None, False
        from_clause = lookup.query.from_clause
        cte_name = None
        if (
            isinstance(from_clause, SQLAlias)
            and isinstance(from_clause.expr, SQLIdentifier)
        ):
            cte_name = from_clause.expr.name
        return cte_name, self._sql_references_column(lookup.query.where, "_row_key")

    def _generate_let_cte_name(self, let_name: str) -> str:
        """Generate a deterministic let CTE name unique to the current definition.

        A definition may inline the SAME fluent function more than once
        (CMS156 "High Risk Medications with Average Daily Dose Criteria"
        calls averageDailyDose for both the digoxin and doxepin branches) —
        each inline promotes its own `timing`/`dosage`/... lets. Keying the
        CTE name by (definition, let name) alone made the second inline's
        promotion OVERWRITE the first's CTE body, so the first branch's
        row-keyed lookups resolved against the WRONG branch's retrieve
        (digoxin lookups hit doxepin rows -> per-row NULLs -> the avg-dose
        filter silently dropped every row). Include a per-(definition, let)
        occurrence counter so every promotion site gets its own CTE.
        """
        import hashlib

        scope_name = self.context._current_definition or "__unknown__"
        safe_scope = _re.sub(r"[^A-Za-z0-9_]+", "_", scope_name).strip("_") or "scope"
        safe_let = _re.sub(r"[^A-Za-z0-9_]+", "_", let_name).strip("_") or "let"
        _occ_counts = self.context._let_cte_promotion_counts
        _occ = _occ_counts.get((scope_name, let_name), 0) + 1
        _occ_counts[(scope_name, let_name)] = _occ
        name_hash = hashlib.md5(f"{scope_name}:{let_name}:{_occ}".encode()).hexdigest()[:6]
        return f"_let_{safe_scope[:32]}_{safe_let[:24]}_{name_hash}"

    def _make_let_cte_lookup(self, cte_name: str, source_alias: str,
                              match_resource: bool = False) -> SQLExpression:
        """Build a correlated lookup into a promoted let-variable CTE."""
        where_cond = SQLBinaryOp(
            left=SQLQualifiedIdentifier(parts=["_lv", "patient_id"]),
            operator="=",
            right=SQLQualifiedIdentifier(parts=[source_alias, "patient_id"]),
        )
        if match_resource:
            where_cond = SQLBinaryOp(
                left=where_cond,
                operator="AND",
                right=SQLBinaryOp(
                    left=SQLQualifiedIdentifier(parts=["_lv", "_row_key"]),
                    operator="=",
                    right=self._resource_row_key_expr(source_alias),
                ),
            )
        return SQLSubquery(query=SQLSelect(
            columns=[SQLIdentifier(name="value")],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=cte_name, quoted=True),
                alias="_lv",
            ),
            where=where_cond,
        ))

    def _make_function_cte_lookup(self, cte_name: str, source_alias: str,
                                   func_name: Optional[str] = None,
                                   *, match_resource: bool = False) -> SQLExpression:
        """Look up a promoted function output within the current patient."""
        resource = SQLQualifiedIdentifier(parts=[source_alias, "resource"])
        key_column = "_resource_key" if match_resource else "_row_key"
        key = (
            SQLCast(expression=resource, target_type="VARCHAR")
            if match_resource
            else SQLFunctionCall(name="fhirpath_text", args=[resource, SQLLiteral("id")])
        )
        comparison = "IS NOT DISTINCT FROM" if match_resource else "="
        where_cond = SQLBinaryOp(
            left=SQLBinaryOp(
                left=SQLQualifiedIdentifier(parts=["_fv", "patient_id"]),
                operator=comparison,
                right=SQLQualifiedIdentifier(parts=[source_alias, "patient_id"]),
            ),
            operator="AND",
            right=SQLBinaryOp(
                left=SQLQualifiedIdentifier(parts=["_fv", key_column]),
                operator=comparison,
                right=key,
            ),
        )
        lookup = SQLSubquery(query=SQLSelect(
            columns=[SQLIdentifier(name="value")],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=cte_name, quoted=True),
                alias="_fv",
            ),
            where=where_cond,
            # Exact duplicates of the same patient and payload produce
            # the same value, so collapse them at the scalar lookup.
            distinct=match_resource,
        ))
        # List-valued promoted functions (e.g. encounterDiagnosis()) store a
        # LIST in the CTE value column. Consumers (in_valueset's list guard,
        # list operators) need to know the lookup is list-returning — tag the
        # result_type so `_is_list_returning_sql` sees through the
        # scalar-shaped subquery (CMS0334 `in_valueset(JSON[], ...)` binder
        # error). Detection: (1) the built promotion CTE body's value
        # expression, when already built; (2) the function's CQL body AST —
        # set-operation bodies are list-valued — for lookups emitted BEFORE
        # the CTE body is built.
        from ._utils import _is_list_returning_sql
        _is_list = False
        for _fn_ctes in getattr(self.context, "_function_promotion_ctes", {}).values():
            _body = _fn_ctes.get(cte_name)
            if isinstance(_body, SQLSelect) and _body.columns:
                _col = _body.columns[0]
                _col_expr = _col.expr if isinstance(_col, SQLAlias) else _col
                _is_list = _is_list_returning_sql(_col_expr)
                break
        if not _is_list and func_name:
            inliner = getattr(self.context, "function_inliner", None)
            if inliner is not None:
                from ...parser.ast_nodes import BinaryExpression as _BinExpr, Query as _QueryAST
                for _fdef in list(getattr(inliner, "_functions", {}).values()):
                    _fname = getattr(_fdef, "name", None)
                    if _fname is None or _fname.rsplit(".", 1)[-1] != func_name.rsplit(".", 1)[-1]:
                        continue
                    _body_ast = getattr(_fdef, "body", None)
                    if (
                        isinstance(_body_ast, _BinExpr)
                        and (getattr(_body_ast, "operator", "") or "").strip().lower()
                        in {"union", "|", "intersect", "except"}
                    ):
                        # Set-operation bodies are list-valued (CQL-19 union
                        # doctrine).
                        _is_list = True
                        break
                    if isinstance(_body_ast, _QueryAST):
                        # A CQL query body makes the function list-valued
                        # (one result element per source element; e.g.
                        # CQMCommon.encounterDiagnosis).
                        _is_list = True
                        break
        if _is_list:
            lookup.result_type = "List<Any>"
        return lookup

    def _translate_relationship_condition(self, condition, aliases):
        if condition is None:
            return SQLLiteral(True)
        if not self.context.audit_mode:
            bound = self._bind_relationship_comparison(condition, aliases)
            if bound is not None:
                return bound
        return self.translate(condition, usage=ExprUsage.BOOLEAN)

    def _bind_relationship_comparison(self, condition, aliases):
        """Reuse repeated interval starts inside the conjunction that tests them."""
        if not isinstance(condition, BinaryExpression):
            return None
        if condition.operator == "or":
            left = self._bind_relationship_comparison(condition.left, aliases)
            right = self._bind_relationship_comparison(condition.right, aliases)
            if left is None and right is None:
                return None
            self._validate_boolean_operand(condition.left, "or")
            self._validate_boolean_operand(condition.right, "or")
            return SQLBinaryOp(
                "OR",
                left if left is not None else self.translate(condition.left, usage=ExprUsage.BOOLEAN),
                right if right is not None else self.translate(condition.right, usage=ExprUsage.BOOLEAN),
            )

        comparison = condition
        checks = []
        while isinstance(comparison, BinaryExpression) and comparison.operator == "and":
            check = comparison.right
            if (
                not isinstance(check, BinaryExpression) or check.operator != "during"
                or _relationship_start_key(check.left, aliases) is None
                or not isinstance(check.right, Identifier)
            ):
                break
            symbol = self.context.lookup_symbol(check.right.name)
            if symbol is None or symbol.symbol_type != "parameter":
                break
            checks.append(check)
            comparison = comparison.left
        if not checks:
            return None

        prefix = None
        if isinstance(comparison, BinaryExpression) and comparison.operator == "and":
            prefix = comparison.left
            comparison = comparison.right
        bounds = _relationship_start_comparison(comparison, aliases)
        if bounds is None:
            return None
        by_key = {_relationship_start_key(bound, aliases): bound for bound in bounds}
        if len(by_key) != len(bounds) or any(
            _relationship_start_key(check.left, aliases) not in by_key for check in checks
        ):
            return None

        parameter = "_relationship_values"
        positions = {key: i for i, key in enumerate(by_key, start=1)}
        uses = [*bounds, *(check.left for check in checks)]
        references = {
            id(bound): SQLFunctionCall("struct_extract", [
                SQLIdentifier(parameter),
                SQLLiteral(positions[_relationship_start_key(bound, aliases)]),
            ])
            for bound in uses
        }
        suffix = comparison
        for check in reversed(checks):
            suffix = BinaryExpression(operator="and", left=suffix, right=check)
        original = getattr(self, "_relationship_bound_starts", None)
        self._relationship_bound_starts = references
        try:
            body = self.translate(suffix, usage=ExprUsage.BOOLEAN)
        finally:
            self._relationship_bound_starts = original
        if not _closed_relationship_lambda(body, parameter):
            return None

        row = SQLFunctionCall("row", [
            self.translate(bound, usage=ExprUsage.SCALAR) for bound in bounds
        ])
        binding = SQLFunctionCall("list_extract", [
            SQLFunctionCall("list_transform", [
                SQLFunctionCall("list_value", [row]), SQLLambda(parameter, body),
            ]),
            SQLLiteral(1),
        ])
        if prefix is None:
            return binding
        self._validate_boolean_operand(prefix, "and")
        return SQLBinaryOp("AND", self.translate(prefix, usage=ExprUsage.BOOLEAN), binding)

    def _process_let_clauses(self, let_clauses: list, node=None) -> None:
        """Translate let clauses and register them in context.let_variables.

        For let variables referenced >= _LET_CTE_THRESHOLD times in the body
        (WHERE + RETURN), promotes the variable to a CTE and registers a
        lightweight lookup subquery instead of the full expression.

        Each variable is registered immediately so that subsequent let clauses
        in the same batch can reference earlier ones.
        """
        # Phase 1: count effective references for each let variable.
        # A let referenced only once directly may still be expanded many times
        # through downstream lets.  Walk the let chain backwards so promotion
        # decisions reflect the final inlined cost, not just direct mentions.
        ref_counts = {}
        if node is not None:
            let_names = {let_clause.alias for let_clause in let_clauses}
            body_ref_counts = {name: 0 for name in let_names}
            let_deps = {name: {} for name in let_names}

            if hasattr(node, 'where') and node.where:
                where_counts = self._count_let_refs_many(node.where, let_names)
                for name, count in where_counts.items():
                    body_ref_counts[name] += count
            if hasattr(node, 'return_clause') and node.return_clause:
                return_counts = self._count_let_refs_many(node.return_clause, let_names)
                for name, count in return_counts.items():
                    body_ref_counts[name] += count

            for let_clause in let_clauses:
                deps = let_deps[let_clause.alias]
                dep_counts = self._count_let_refs_many(let_clause.expression, let_names)
                for dep_name, dep_count in dep_counts.items():
                    if dep_name == let_clause.alias:
                        continue
                    if dep_count:
                        deps[dep_name] = dep_count

            ref_counts = dict(body_ref_counts)
            for let_clause in reversed(let_clauses):
                name = let_clause.alias
                multiplier = ref_counts.get(name, 0)
                if multiplier <= 0:
                    continue
                for dep_name, dep_count in let_deps.get(name, {}).items():
                    ref_counts[dep_name] = ref_counts.get(dep_name, 0) + (
                        multiplier * dep_count
                    )

        # The enclosing query's iteration alias — lets belong to THIS
        # query's row scope, not to whatever transient resource_alias the
        # let expression's own translation left behind (fluent-function
        # inlining leaks internal aliases like O1 — CMS156: the let CTE
        # body then read the RAW retrieve CTE, dropping the fluent filter,
        # and lookups correlated to the invisible O1).
        _q_src = getattr(node, "source", None) if node is not None else None
        if isinstance(_q_src, list):
            _q_src = _q_src[0] if _q_src else None
        _q_alias = getattr(_q_src, "alias", None) if _q_src is not None else None

        # Phase 2: translate each let clause and decide inline vs CTE.
        for let_clause in let_clauses:
            let_name = let_clause.alias
            # Keep the let's CQL AST around so static type inference (e.g.
            # `_is_cql_quantity_expr`) can look THROUGH let aliases: the
            # CMS156 averageDailyDose body binds `MedicationStrength` to
            # `Order.getMedicationCode().medicationStrengthPerUnit()` (a
            # Quantity); without the AST the alias fell to the scalar DOUBLE
            # path and TRY_CAST(<Quantity JSON> AS DOUBLE) NULLed the product.
            self.context._let_clause_asts[let_name] = let_clause.expression
            _is_coll = isinstance(let_clause.expression, (Query, Retrieve))
            if _is_coll:
                self.context._let_clause_collection = True
            try:
                let_expr_sql = self.translate(let_clause.expression, usage=ExprUsage.SCALAR)
            finally:
                # Reset even on exception: a leaked True flag misclassifies
                # every later let translation as a collection (EXP2-009).
                if _is_coll:
                    self.context._let_clause_collection = False
            if _is_coll:
                let_expr_sql = _wrap_as_json_array_agg(let_expr_sql)

            # Decide: promote to CTE or inline?
            # Subquery-bearing lets are promoted even at ONE reference when
            # they are used in the query body: correlated subqueries cannot
            # survive inside elementwise (lambda/unnest) return expressions —
            # DuckDB forbids correlated subqueries in lambda bodies, and the
            # lookup's correlation alias does not exist in the lambda scope
            # (CMS136 "ADHD Medications Taken on IPSD...": the
            # IPSDAndContinuationMaintenancePhase let inlines `Interval["IPSD",
            # ...]` bounds whose patient-scalar lookups correlate to the
            # query alias, which lowered to an unnest lambda).
            if (
                (
                    ref_counts.get(let_name, 0) >= self._LET_CTE_THRESHOLD
                )
                and self.context.resource_alias
                and not _is_coll  # collection-typed lets can't be promoted
            ):
                self._promote_let_to_cte(let_name, let_expr_sql, query_alias=_q_alias)
            else:
                self.context.let_variables[let_name] = let_expr_sql

    def _promote_let_to_cte(
        self, let_name: str, let_expr_sql: SQLExpression,
        query_alias: Optional[str] = None,
    ) -> None:
        """Promote a let variable to a CTE and register a lookup expression."""
        # Prefer the enclosing query's iteration alias: the let CTE body and
        # its lookups must correlate to the query's OWN row scope. A leaked
        # fluent-body resource_alias (O1) points at the raw retrieve CTE —
        # dropping the fluent filter from the let body (CMS156).
        def _resolve_cte(cand_alias):
            if not cand_alias:
                return None
            _sym = self.context.lookup_symbol(cand_alias)
            _cte = getattr(_sym, "cte_name", None) if _sym else None
            if not _cte or _cte == cand_alias:
                return None
            # The CTE must be a REAL define/retrieve CTE — barrier aliases
            # inside fluent bodies register self-referencing cte_names that
            # do not exist as tables (CMS156 OrderMedication2).
            if _cte in self.context.definition_meta:
                return _cte
            if _sym and getattr(_sym, "table_alias", None) == cand_alias:
                return _cte
            return None

        # Prefer the alias the LET EXPRESSION'S OWN SQL actually
        # references: the let body was translated against whichever scope
        # held its receiver references. A leaked fluent-body resource_alias
        # (O1/OrderMedication1 -> raw retrieve CTE, CMS156) is NOT what the
        # body references — the body references the ENCLOSING query's
        # iteration alias; conversely CMS1218's lets reference the current
        # resource_alias (EncounterWithSurgery), and correlating them to the
        # outer query_alias (Visit) dangles at the lookup sites.
        def _sql_uses_alias(node, alias_name: str) -> bool:
            if not alias_name:
                return False
            stack = [node]
            seen = set()
            while stack:
                cur = stack.pop()
                if cur is None or id(cur) in seen:
                    continue
                seen.add(id(cur))
                if isinstance(cur, SQLQualifiedIdentifier):
                    if cur.parts and cur.parts[0] == alias_name:
                        return True
                    continue
                if isinstance(cur, (list, tuple)):
                    stack.extend(cur)
                    continue
                if not hasattr(cur, "__dataclass_fields__"):
                    continue
                for _fn in cur.__dataclass_fields__:
                    stack.append(getattr(cur, _fn, None))
            return False

        _ra = self.context.resource_alias
        _ra_cte = _resolve_cte(_ra)
        _qa_cte = _resolve_cte(query_alias)
        if _ra_cte and _sql_uses_alias(let_expr_sql, _ra):
            cte_name = _ra_cte
            alias = _ra
        elif _qa_cte and _sql_uses_alias(let_expr_sql, query_alias):
            cte_name = _qa_cte
            alias = query_alias
        elif _ra_cte:
            cte_name = _ra_cte
            alias = _ra
        else:
            cte_name = _qa_cte
            alias = query_alias or _ra

        if not cte_name:
            # Can't determine source — fall back to inline
            self.context.let_variables[let_name] = let_expr_sql
            return

        if (
            getattr(self.context, "_building_function_promotion_cte", False)
            and self._references_foreign_table_alias(let_expr_sql, alias)
        ):
            self.context.let_variables[let_name] = let_expr_sql
            return

        # Fix outer-scope references in let_expr_sql.
        # Inside the CTE body, only {alias} is available as a table alias.
        # Expressions translated in the outer query scope may reference:
        #  - _pt (the _patients table alias) -> rewrite to alias
        #  - _lt_X (lambda parameters for other let vars) -> substitute expressions
        # If any _lt_ reference can't be resolved, fall back to inline.
        fixed_expr, _resolved = self._rewrite_outer_aliases(let_expr_sql, alias)
        if fixed_expr is None:
            self.context.let_variables[let_name] = let_expr_sql
            return

        # A query source that is a FLUENT CALL over a retrieve
        # (`([MedicationRequest: VS]).moreThanOneOrder() AntiInfectives`)
        # iterates exactly the retrieve's resource rows, but the receiver is a
        # MethodInvocation, so `_extract_query_source_resource_type` cannot name
        # a resource type and the alias never lands in `_alias_resource_types`.
        # The bound CTE name still names the retrieve, so record the type from
        # it: without it the promoted let CTE below claims to be PATIENT-only
        # (no `_row_key`), and a SIBLING let that consumes it
        # (`timing: dosage.timing`) lowers to
        #     (SELECT value FROM "_let_…_dosage" WHERE patient_id = <alias>.patient_id)
        # which returns one row per order of the patient — a multi-row scalar
        # subquery (`_let_…_timing` and, through it, CMS156 "Two High Risk
        # Medications with Prolonged Duration" / "Numerator 1" / "Numerator 3").
        # Recording the type also keeps `_resource_row_key_expr` on ONE branch
        # (plain `id`) for both the CTE column and every later lookup; the two
        # branches render different keys (`Type/id` vs `id`) and a mismatch would
        # silently NULL the value instead of raising.
        if not self.context._alias_resource_types.get(alias):
            _retrieve_rt = _retrieve_resource_type_from_cte_name(cte_name)
            if _retrieve_rt:
                self.context._alias_resource_types[alias] = _retrieve_rt

        # Check if source CTE has a resource column.  Patient-only lookups are
        # ambiguous for multi-row resource sources, so resource-backed CTEs add
        # a row key derived from resourceType/id with full-resource fallback.
        meta = self.context.definition_meta.get(cte_name)
        _has_resource = bool(
            (meta.has_resource if meta else False)
            or self.context._alias_resource_types.get(alias)
        )

        let_cte_name = self._generate_let_cte_name(let_name)
        columns = [
            SQLQualifiedIdentifier(parts=[alias, "patient_id"]),
        ]
        if _has_resource:
            columns.append(SQLAlias(
                expr=self._resource_row_key_expr(alias),
                alias="_row_key",
            ))
        columns.append(SQLAlias(expr=fixed_expr, alias="value"))

        let_cte_body = SQLSelect(
            columns=columns,
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=cte_name, quoted=True),
                alias=alias,
            ),
        )

        # Register the CTE grouped by the current definition name.
        # This allows injection right before the definition's CTE,
        # so the let-variable CTE can reference earlier definition CTEs.
        def_name = self.context._current_definition
        if def_name is None:
            def_name = "__unknown__"
        if def_name not in self.context._let_variable_ctes:
            self.context._let_variable_ctes[def_name] = {}
        self.context._let_variable_ctes[def_name][let_cte_name] = let_cte_body

        # Register a lightweight lookup expression
        lookup = self._make_let_cte_lookup(let_cte_name, alias, match_resource=_has_resource)
        self.context.let_variables[let_name] = lookup

    @staticmethod
    def _references_foreign_table_alias(node: SQLExpression, allowed_alias: str) -> bool:
        """Detect aliases that would be out of scope in a promoted let CTE."""
        allowed = {allowed_alias.lower(), "_pt"}
        stack = [node]
        seen = set()
        while stack:
            current = stack.pop()
            if current is None:
                continue
            current_id = id(current)
            if current_id in seen:
                continue
            seen.add(current_id)
            if isinstance(current, SQLQualifiedIdentifier):
                if current.parts:
                    alias = current.parts[0].lower()
                    if alias not in allowed and not alias.startswith("_lt_"):
                        return True
                continue
            if isinstance(current, (list, tuple)):
                stack.extend(current)
                continue
            if not hasattr(current, "__dataclass_fields__"):
                continue
            for field_name in current.__dataclass_fields__:
                stack.append(getattr(current, field_name, None))
        return False

    def _try_set_op_source(self, src_expr, alias, node, usage):
        """Handle Query sources that are set operations (intersect/union/except).

        CQL pattern:
            ( "Definition A" intersect "Definition B" ) Alias
              where Alias.someProperty ...

        Each operand must select (patient_id, <col>) from its CTE so the
        set operation produces iterable rows.  The generic SCALAR translation
        path would add per-patient correlation and LIMIT 1 which is wrong here.

        Only handles operands that are RESOURCE_ROWS definitions (have a
        resource column).  Non-resource definitions (scalar values) fall
        through to the standard translation path.

        Returns the SQLIntersect/SQLUnion/SQLExcept expression, or None if
        the source is not a set operation we can handle.
        """
        if not isinstance(src_expr, BinaryExpression):
            return None
        op = getattr(src_expr, 'operator', '')
        if not isinstance(op, str):
            return None
        op_lower = op.lower()
        if op_lower not in ('intersect', 'union', 'except', '|'):
            return None
        # WP-45: a set operation over element LISTS (`from ("Givens" union "Families")
        # N`) is ONE list value, and the query iterates its elements. A row-level set
        # operation over the defines' CTE rows would make every element a ROW whose
        # resource column holds the whole stored list — and, without the per-patient
        # predicate, answer every patient from every patient's list. The source hook
        # and the alias binding already know this source kind; leave it to them.
        from ._utils import is_element_list_set_operation as _is_element_list_set_op

        if _is_element_list_set_op(
            src_expr, self.context.definition_meta, context=self.context
        ):
            return None

        def _definition_has_resource_rows(name: str, visited: set[str] | None = None) -> bool:
            """Return whether a definition is resource-row shaped, including forward refs."""
            if visited is None:
                visited = set()
            if name in visited:
                return False
            visited.add(name)

            meta = self.context.definition_meta.get(name)
            if meta is not None:
                return meta.has_resource and meta.shape == RowShape.RESOURCE_ROWS

            ast_defs = getattr(self.context, "_definition_cql_asts", {})
            cql_ast = ast_defs.get(name)
            if cql_ast is None:
                expr_defs = getattr(self.context, "expression_definitions", {})
                cql_ast = expr_defs.get(name)
                if hasattr(cql_ast, "expression"):
                    cql_ast = cql_ast.expression
            if cql_ast is None:
                return False

            def _expr_has_resource_rows(expr) -> bool:
                if isinstance(expr, Retrieve):
                    return True
                if isinstance(expr, Identifier):
                    return _definition_has_resource_rows(expr.name, visited)
                if isinstance(expr, Property) and isinstance(expr.source, Identifier):
                    prefixed = f"{expr.source.name}.{expr.path}"
                    return _definition_has_resource_rows(prefixed, visited)
                if isinstance(expr, QuerySource):
                    return _expr_has_resource_rows(expr.expression)
                if isinstance(expr, Query):
                    if expr.return_clause is not None:
                        ret_expr = getattr(expr.return_clause, "expression", expr.return_clause)
                        sources = expr.source if isinstance(expr.source, list) else [expr.source]
                        if isinstance(ret_expr, Identifier):
                            for source in sources:
                                if isinstance(source, QuerySource) and source.alias == ret_expr.name:
                                    return _expr_has_resource_rows(source.expression)
                        return False
                    source = expr.source[0] if isinstance(expr.source, list) and expr.source else expr.source
                    return _expr_has_resource_rows(source)
                if isinstance(expr, BinaryExpression):
                    nested_op = getattr(expr, "operator", "")
                    if isinstance(nested_op, str) and nested_op.lower() in ("intersect", "union", "except"):
                        return (
                            _expr_has_resource_rows(expr.left)
                            or _expr_has_resource_rows(expr.right)
                        )
                return False

            return _expr_has_resource_rows(cql_ast)

        def _build_operand(expr_node):
            """Build a SELECT patient_id, resource FROM "CTE" subquery for a set operand."""
            expr_node = _unwrap_non_strict_list_cast(expr_node)
            define_name = None
            is_included_define = False
            if isinstance(expr_node, Identifier):
                if hasattr(self.context, '_definition_names') and expr_node.name in self.context._definition_names:
                    define_name = expr_node.name
            elif is_included_library_property(expr_node, self.context):
                prefixed = f"{expr_node.source.name}.{expr_node.path}"
                if prefixed in self.context.definition_meta:
                    define_name = prefixed
                    is_included_define = True

            if define_name is not None:
                _meta = self.context.definition_meta.get(define_name)
                if (
                    (not is_included_define and _definition_has_resource_rows(define_name))
                    or (is_included_define and _meta is not None and getattr(_meta, "has_resource", False))
                ):
                    return SQLSubquery(query=SQLSelect(
                        columns=[
                            SQLIdentifier(name="patient_id"),
                            SQLIdentifier(name="resource"),
                        ],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=define_name, quoted=True),
                            alias="sub",
                        ),
                    ))
                # WP-59 Item 2: a stored-list define (e.g. `define "A": distinct [Observation]`
                # or `Helper."Names"`) holds ONE row per patient whose value column is a
                # DuckDB list. In a mixed set operation alongside a row retrieve
                # (`"A" union [Observation]`), unnest the stored list into
                # `(patient_id, CAST(unnest(sub.<val_col>) AS VARCHAR) AS resource)` so both
                # operands produce matching `(patient_id, resource)` rows instead of mixing
                # `VARCHAR[]` with `VARCHAR`/`JSON`.
                if (
                    _meta is not None
                    and getattr(_meta, "stores_list_value", False)
                    and not getattr(_meta, "has_resource", False)
                ):
                    _val_col = getattr(_meta, "value_column", None) or "value"
                    return SQLSubquery(query=SQLSelect(
                        columns=[
                            SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                            SQLAlias(
                                expr=SQLCast(
                                    expression=SQLFunctionCall(
                                        name="unnest",
                                        args=[SQLQualifiedIdentifier(parts=["sub", _val_col])],
                                    ),
                                    target_type="VARCHAR",
                                ),
                                alias="resource",
                            ),
                        ],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=define_name, quoted=True),
                            alias="sub",
                        ),
                    ))
                # Value-column defines (e.g. First(...) date defines —
                # CMS137 "Treatment Initiation With ... Dates"): project
                # the define's VALUE column as the operand's element
                # column. Review MEDIUM-5: reading `.resource` on value
                # defines fed raw resource JSON into temporal casts.
                if _meta is not None:
                    _val_col = getattr(_meta, "value_column", None) or "value"
                    return SQLSubquery(query=SQLSelect(
                        columns=[
                            SQLIdentifier(name="patient_id"),
                            SQLAlias(
                                expr=SQLIdentifier(name=_val_col),
                                alias="resource",
                            ),
                        ],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=define_name, quoted=True),
                            alias="sub",
                        ),
                    ))
                # Non-resource definitions: fall through
                return None
            # Bare retrieves as union operands (CMS137):
            # ([Procedure: "VS"]) union ... — the retrieve translates to its
            # CTE reference; project (patient_id, resource) from it.
            if isinstance(expr_node, Retrieve):
                _rt_sql = self.translate(expr_node, usage=ExprUsage.LIST)
                _rt_from = _rt_sql
                if isinstance(_rt_from, SQLSubquery):
                    _rt_from = _rt_from.query
                return SQLSubquery(query=SQLSelect(
                    columns=[
                        SQLIdentifier(name="patient_id"),
                        SQLIdentifier(name="resource"),
                    ],
                    from_clause=SQLAlias(expr=_rt_from, alias="sub"),
                ))
            # Fluent-call operands (CMS137 ([Procedure: "VS"]).isProcedurePerformed()):
            # translate to rows form; accept selects that already carry
            # (patient_id, resource) columns — the fluent body is a filtered
            # query over the retrieve.
            if isinstance(expr_node, MethodInvocation):
                try:
                    _mi_sql = self.translate(expr_node, usage=ExprUsage.LIST)
                except TranslationError:
                    # A static CQL validation error must reach the caller; only
                    # shape/dialect surprises fall back to the generic path.
                    raise
                except Exception:  # noqa: BLE001 - fall back to generic path
                    _mi_sql = None
                _mi_inner = _mi_sql.query if isinstance(_mi_sql, SQLSubquery) and isinstance(_mi_sql.query, SQLSelect) else _mi_sql
                if isinstance(_mi_inner, SQLSelect) and _mi_inner.columns:
                    _col_names = []
                    for c in _mi_inner.columns:
                        e = c.expr if isinstance(c, SQLAlias) else c
                        if isinstance(e, SQLIdentifier):
                            _col_names.append(e.name)
                        elif isinstance(e, SQLQualifiedIdentifier):
                            _col_names.append(e.parts[-1])
                        else:
                            _col_names.append(None)
                    if _col_names == ["patient_id", "resource"]:
                        return SQLSubquery(query=SQLSelect(
                            columns=[
                                SQLIdentifier(name="patient_id"),
                                SQLIdentifier(name="resource"),
                            ],
                            from_clause=_mi_inner.from_clause,
                            where=_mi_inner.where,
                            joins=_mi_inner.joins,
                            distinct=_mi_inner.distinct,
                            limit=_mi_inner.limit,
                        ))
                    if len(_mi_inner.columns) == 1:
                        # Single projection with patient rows — re-project
                        # with the source alias's patient_id. A bare `*`
                        # projection cannot be aliased (`* AS resource` is
                        # invalid SQL) — use the FROM alias's resource
                        # column instead.
                        _mi_alias = None
                        if isinstance(_mi_inner.from_clause, SQLAlias):
                            _mi_alias = _mi_inner.from_clause.alias
                        if _mi_alias:
                            _first = _mi_inner.columns[0]
                            _first_expr = _first.expr if isinstance(_first, SQLAlias) else _first
                            if (
                                isinstance(_first_expr, SQLIdentifier)
                                and _first_expr.name == "*"
                            ):
                                _value_expr = SQLQualifiedIdentifier(
                                    parts=[_mi_alias, "resource"]
                                )
                            else:
                                _value_expr = _first_expr
                            return SQLSubquery(query=SQLSelect(
                                columns=[
                                    SQLQualifiedIdentifier(parts=[_mi_alias, "patient_id"]),
                                    SQLAlias(expr=_value_expr, alias="resource"),
                                ],
                                from_clause=_mi_inner.from_clause,
                                where=_mi_inner.where,
                                joins=_mi_inner.joins,
                                distinct=_mi_inner.distinct,
                                limit=_mi_inner.limit,
                            ))
                return None
            # For nested set operations, recurse
            if isinstance(expr_node, BinaryExpression):
                nested_op = getattr(expr_node, 'operator', '')
                if isinstance(nested_op, str) and nested_op.lower() in ('intersect', 'union', 'except', '|'):
                    nested = self._try_set_op_source(expr_node, alias, node, usage)
                    if nested is not None:
                        return SQLSubquery(query=nested) if not isinstance(nested, SQLSubquery) else nested
            return None

        left_op = _build_operand(src_expr.left)
        right_op = _build_operand(src_expr.right)
        if left_op is None or right_op is None:
            return None

        if op_lower == 'intersect':
            return SQLIntersect(operands=[left_op, right_op])
        elif op_lower in ('union', '|'):
            return SQLUnion(operands=[left_op, right_op])
        else:
            return SQLExcept(operands=[left_op, right_op])

    def _try_method_invocation_list_source(
        self, source_expr_node, alias, node, usage: ExprUsage,
    ):
        """Handle Query sources that are MethodInvocation (fluent function)
        calls returning lists.

        CQL pattern:
            (Alias.fluentFunction()) QueryAlias where conditions

        When a fluent function returns a list (its body is a Query with a
        return clause containing a sub-Query iterating over a backbone array
        on a let variable), we must UNNEST the result so the outer WHERE
        conditions apply per-element rather than on a scalar collapse.

        Returns translated SQL or None if this is not a matching pattern.
        """
        if not isinstance(source_expr_node, MethodInvocation):
            return None

        # Try to expand via FunctionInliner
        inliner = self.context.function_inliner
        if not inliner:
            return None

        expanded = inliner.expand_function(
            source_expr_node.method,
            source_expr_node.source,
            source_expr_node.arguments,
        )
        if not isinstance(expanded, Query):
            return None
        if not hasattr(expanded, 'return_clause') or not expanded.return_clause:
            return None

        # The expanded body must be a Query with a return clause whose
        # expression is itself a sub-Query iterating over a backbone array.
        return_expr = expanded.return_clause.expression
        if not isinstance(return_expr, Query):
            return None

        inner_source_node = return_expr.source
        if isinstance(inner_source_node, QuerySource):
            inner_source_expr = inner_source_node.expression
            inner_alias = inner_source_node.alias
        else:
            return None

        # The inner source should be a Property on an Identifier (let variable)
        if not isinstance(inner_source_expr, Property):
            return None
        prop_source = inner_source_expr.source
        prop_path = inner_source_expr.path
        prop_source_name = getattr(prop_source, 'name', None)
        if not prop_source_name or not prop_path:
            return None

        # ── Set up scope for the expanded body ──────────────────────
        self.context.push_scope()
        _saved_ra_outer = self.context.resource_alias
        try:

            expanded_alias = getattr(expanded.source, 'alias', None)
            expanded_source = getattr(expanded.source, 'expression', None)

            # When the expanded source is a ParameterPlaceholder (from the old
            # SQL-level inlining path for double-inlined fluent functions like
            # isDiagnosisPresentOnAdmission → claimDiagnosis), the .name is the
            # CQL parameter name (e.g., 'encounter'), not the outer query alias
            # (e.g., 'EncounterWithSurgery').  Extract the actual SQL alias from
            # the carried sql_expr instead.
            from ...translator.function_inliner import ParameterPlaceholder
            if isinstance(expanded_source, ParameterPlaceholder):
                _sql = expanded_source.sql_expr
                if isinstance(_sql, SQLQualifiedIdentifier) and _sql.parts:
                    exp_source_name = _sql.parts[0]
                elif isinstance(_sql, SQLIdentifier):
                    exp_source_name = _sql.name
                else:
                    exp_source_name = expanded_source.name
            else:
                exp_source_name = getattr(expanded_source, 'name', None)

            if exp_source_name and expanded_alias:
                if expanded_alias != exp_source_name:
                    _sym = self.context.lookup_symbol(exp_source_name)
                    _cte = (
                        getattr(_sym, 'cte_name', None)
                        or getattr(_sym, 'table_alias', None)
                        or exp_source_name
                    ) if _sym else exp_source_name
                    self.context.add_alias(
                        expanded_alias,
                        table_alias=exp_source_name,
                        cte_name=_cte,
                    )
                    if exp_source_name in self.context._alias_resource_types:
                        self.context._alias_resource_types[expanded_alias] = (
                            self.context._alias_resource_types[exp_source_name]
                        )
                self.context.resource_alias = exp_source_name

            # Process let clauses from the expanded body
            if hasattr(expanded, 'let_clauses') and expanded.let_clauses:
                self._process_let_clauses(expanded.let_clauses, node=expanded)

            # Check that the property source resolves to a let variable
            if prop_source_name not in self.context.let_variables:
                return None

            let_sql = self.context.let_variables[prop_source_name]

            # ── Build UNNEST from the backbone array ────────────────────
            _lt_param = f"_lt_{alias}"

            _fhirpath_call = SQLFunctionCall(
                name="fhirpath",
                args=[let_sql, SQLLiteral(value=prop_path)],
            )
            _unnest_expr = SQLFunctionCall(
                name="unnest",
                args=[SQLFunctionCall(
                    name="from_json",
                    args=[_fhirpath_call, SQLLiteral(value='["VARCHAR"]')],
                )],
            )

            # Register aliases: both the outer alias (e.g. MajorFallOccurred)
            # and the inner alias (e.g. D) map to the same UNNEST'd element.
            self.context.add_alias(alias, ast_expr=SQLIdentifier(name=_lt_param))
            if inner_alias and inner_alias != alias:
                self.context.add_alias(
                    inner_alias, ast_expr=SQLIdentifier(name=_lt_param),
                )

            # Process inner let clauses (from the return sub-query) if any
            if hasattr(return_expr, 'let_clauses') and return_expr.let_clauses:
                self._process_let_clauses(return_expr.let_clauses, node=return_expr)

            # Translate inner WHERE (from return sub-query, e.g. D.sequence in ...)
            _inner_where = None
            if return_expr.where:
                _inner_where = self.translate(
                    return_expr.where, usage=ExprUsage.BOOLEAN,
                )

            # Translate outer WHERE (from the main query, e.g. Alias.onAdmission ...)
            _outer_where = None
            if node.where:
                _outer_where = self.translate(
                    node.where, usage=ExprUsage.BOOLEAN,
                )

            # Process outer RETURN clause if any
            _return_expr_sql = SQLIdentifier(name=_lt_param)
            if node.return_clause:
                _return_expr_sql = self.translate(
                    node.return_clause, usage=ExprUsage.SCALAR,
                )

            _mi_order_by = (
                self._build_per_element_order_by(
                    node,
                    alias,
                    _lt_param,
                    source_expr_node,
                    body_sql=_return_expr_sql,
                    elements_are_text=True,
                )
                or None
            )

        finally:
            # CR-017: restore scope state even when a TranslationError is raised
            # inside the where / return / sort translation (EXP2-009 doctrine).
            self.context.resource_alias = _saved_ra_outer
            self.context.pop_scope()

        _return_expr_sql = _ensure_scalar_body(_return_expr_sql)

        # ── Combine WHERE conditions ────────────────────────────────
        _combined_where = _inner_where
        if _outer_where:
            if _combined_where:
                _combined_where = SQLBinaryOp(
                    left=_combined_where,
                    operator="AND",
                    right=_outer_where,
                )
            else:
                _combined_where = _outer_where

        # Demote audit structs to plain booleans for WHERE clause usage
        if _combined_where:
            _combined_where = _demote_audit_struct_to_bool(_combined_where)

        # ── Build the final SQL ─────────────────────────────────────
        # Inner: SELECT unnest(from_json(fhirpath(...), '["VARCHAR"]')) AS _lt_Alias
        _inner = SQLSelect(
            columns=[SQLAlias(expr=_unnest_expr, alias=_lt_param)],
        )

        if usage == ExprUsage.BOOLEAN or usage == ExprUsage.EXISTS:
            # For EXISTS/BOOLEAN: produce a SELECT that the exists handler
            # wraps in EXISTS(...)
            return SQLSelect(
                columns=[SQLLiteral(value=1)],
                from_clause=SQLAlias(
                    expr=SQLSubquery(query=_inner), alias="_lt_unnest",
                ),
                where=_combined_where,
            )

        # For SCALAR: produce list aggregation
        result = SQLSubquery(query=SQLSelect(
            columns=[_ordered_list_projection(_return_expr_sql, _mi_order_by)],
            from_clause=SQLAlias(
                expr=SQLSubquery(query=_inner), alias="_lt_unnest",
            ),
            where=_combined_where,
        ))

        return result

    def _should_iterate_list_source(self, node, source_expr, alias) -> bool:
        """True when *node*'s LIST-valued *source_expr* must iterate elements.

        Single gate for both source paths that can produce a one-row scalar LIST
        projection (a ``ParameterPlaceholder`` from function inlining, and a
        nested call expanded in place). Requires an iteration alias and a clause
        that can reference it — without one the list value itself is the result,
        so unnesting would only cost a round trip. Queries with ``sort`` are
        left on their existing lowering: element order must not be silently
        dropped (``list()`` is an aggregate, so it cannot carry the ORDER BY).
        """
        return bool(
            alias
            and (node.where or node.return_clause)
            and not getattr(node, 'sort', None)
            and _is_iterable_list_source(source_expr)
        )

    def _sort_key_is_element_alias(self, name: str) -> bool:
        """True when query alias ``name`` is bound to each ELEMENT of its source (WP-47)."""
        from ._utils import alias_is_bound_to_elements

        return alias_is_bound_to_elements(self.context, name)

    def _translate_query_over_list_source(
        self, node, source_expr, alias: str, usage: ExprUsage, source_ast=None,
    ) -> SQLExpression:
        """Translate a Query whose source is a per-row scalar LIST value.

        CQL 1.5 §Query: the source alias binds to EACH ELEMENT of the source
        collection. A query source can lower to a one-row scalar LIST
        projection — ``(SELECT list(<elem>) FROM ... )`` — when it is a fluent
        function call whose body is a query with a ``return`` clause (FHIR4-60:
        ``FHIRCommon.verified(conditions List<FHIR.Condition>)``'s body
        ``conditions C where C.verificationStatus ...``, inlined as an argument
        of ``Encounter.encounterDiagnosis()``). Binding the alias to that LIST
        made every ``<alias>.<property>`` access a list-valued
        ``fhirpath_text(JSON[], 'verificationStatus')`` call, which has no
        matching signature — the whole measure failed to BIND.

        The fix iterates ONE ELEMENT PER ROW (``UNNEST``) and rebuilds the
        query result as a single-column ``list(...)`` projection, so:

        * ``<alias>.<property>`` lowers to a per-element
          ``fhirpath_text(_lt_<alias>, '<property>')`` scalar (correct);
        * the query stays a ONE-COLUMN scalar value, so scalar consumers
          (``in_valueset(...)``, ``coding_matches(...)``) keep working — a
          ``patient_id``/``resource`` row projection here is rejected with
          ``Subquery returns 2 columns - expected 1`` (the failed prototype).

        Usage handling mirrors the Children()/Descendants() list-source
        branch: ``BOOLEAN`` yields ``array_length(<list>) > 0``; ``EXISTS``
        yields the list subquery, which ``_strip_aggregates_for_exists``
        rewrites to ``SELECT 1`` before it becomes an ``EXISTS`` (an aggregate
        projection always emits one row, so leaving ``list(...)`` in place
        would make ``EXISTS`` unconditionally true).
        """
        _lt_param = f"_lt_{alias}"
        self.context.push_scope()
        try:
            self.context.add_alias(
                alias, ast_expr=SQLIdentifier(name=_lt_param), source_ast=source_ast
            )
            self.context.add_alias(
                "$this", ast_expr=SQLIdentifier(name=_lt_param), source_ast=source_ast
            )
            if hasattr(node, 'let_clauses') and node.let_clauses:
                self._process_let_clauses(node.let_clauses, node=node)

            _where = None
            if node.where:
                _where = _demote_audit_struct_to_bool(
                    self.translate(node.where, usage=ExprUsage.BOOLEAN)
                )

            _body: SQLExpression = SQLIdentifier(name=_lt_param)
            if node.return_clause:
                _body = self.translate(node.return_clause, usage=ExprUsage.SCALAR)

            # CQL §19.29: a sort clause orders the RESULT, and the result here
            # is a LIST value — `list()` is an aggregate, so a trailing ORDER
            # BY cannot carry it. An ORDERED aggregate can
            # (`list(<body> ORDER BY <key>)`), which preserves the order by
            # construction instead of dropping the clause.
            _order_by = self._build_per_element_order_by(
                node, alias, _lt_param, source_ast, body_sql=_body, elements_are_text=False
            )
        finally:
            # Pop even on exception: a leaked scope corrupts alias resolution
            # for every later translation in this library.
            self.context.pop_scope()

        _body = _ensure_scalar_body(_body)
        _unnest_from = SQLAlias(
            expr=SQLSubquery(query=SQLSelect(columns=[SQLAlias(
                expr=SQLFunctionCall(name="unnest", args=[source_expr]),
                alias=_lt_param,
            )])),
            alias="_lt_unnest",
        )
        # No trailing ORDER BY: list() is an aggregate. An ORDERED list
        # aggregate carries the sort instead (see above).
        _list_expr = _ordered_list_projection(_body, list(_order_by) or None)
        result: SQLExpression = SQLSubquery(query=SQLSelect(
            columns=[_list_expr],
            from_clause=_unnest_from,
            where=_where,
        ))

        if usage == ExprUsage.BOOLEAN:
            return SQLBinaryOp(
                left=SQLFunctionCall(name="array_length", args=[result]),
                operator=">",
                right=SQLLiteral(value=0),
            )
        return result

    def _numeric_sort_cast_target(self, cql_type: Any) -> Optional[str]:
        """Return the DuckDB numeric cast target for a statically numeric CQL/FHIR type."""
        from ..overload import ListType, NamedType

        if isinstance(cql_type, ListType):
            cql_type = cql_type.element
        if not isinstance(cql_type, NamedType):
            return None
        bare = (cql_type.name or "").rsplit(".", 1)[-1].lower()
        if bare in ("integer", "positiveint", "unsignedint"):
            return "INTEGER"
        if bare in ("long", "integer64"):
            return "BIGINT"
        if bare == "decimal":
            return "DECIMAL(38, 8)"
        return None

    def _build_per_element_order_by(
        self,
        node: Query,
        alias: str,
        lt_param: str,
        source_expr_node: Any,
        *,
        body_sql: Optional[SQLExpression] = None,
        elements_are_text: bool = False,
    ) -> list[tuple]:
        """Build ``list(... ORDER BY k1 d1, k2 d2)`` items inside a per-element UNNEST scope.

        WP-59 Item 3 (PR63-REV-003 / PR63-REV-009): evaluates EVERY sort key with its
        own direction and CQL null ordering (``ASC NULLS LAST``, ``DESC NULLS FIRST``)
        inside the element scope, resolving bare ``sort asc/desc`` and ``$this`` against
        the query's RETURN expression when present (CQL §19.29), resolving bare result
        fields and tuple return fields, and casting text-transported numeric FHIR values
        to their numeric SQL type so ``9`` orders before ``10`` instead of
        lexicographically (``'10' < '9'``).
        """
        import copy as _copy
        from ..argument_types import argument_type

        sort_clause = getattr(node, "sort", None)
        if sort_clause is None or not getattr(sort_clause, "by", None):
            return []

        element_num_cast = None
        if elements_are_text and source_expr_node is not None:
            element_num_cast = self._numeric_sort_cast_target(
                argument_type(self.context, source_expr_node)
            )
        ret_clause = getattr(node, "return_clause", None)
        _query_lets = {
            lc.alias
            for lc in (getattr(node, "let_clauses", None) or [])
            if getattr(lc, "alias", None)
        }
        ret_expr = getattr(ret_clause, "expression", ret_clause) if ret_clause is not None else None

        order_by: list[tuple] = []
        for sort_item in sort_clause.by:
            sort_expr = getattr(sort_item, "expression", None)
            key_name = getattr(sort_expr, "name", None) if isinstance(sort_expr, Identifier) else None
            key_sql: Optional[SQLExpression] = None
            if sort_expr is None or key_name == "$this":
                if ret_clause is not None and body_sql is not None:
                    key_sql = body_sql
                    if (
                        isinstance(key_sql, SQLFunctionCall)
                        and key_sql.name in ("fhirpath_text", "fhirpath_scalar", "json_extract_string")
                        and ret_expr is not None
                    ):
                        ret_cast = self._numeric_sort_cast_target(
                            argument_type(self.context, ret_expr)
                        )
                        if ret_cast is not None:
                            key_sql = SQLCast(
                                expression=key_sql, target_type=ret_cast, try_cast=True
                            )
                else:
                    key_sql = SQLIdentifier(name=lt_param)
                    if element_num_cast is not None:
                        key_sql = SQLCast(
                            expression=key_sql, target_type=element_num_cast, try_cast=True
                        )
            elif key_name is not None and key_name in _query_lets:
                # `sort by <let>` names a value computed per element (CR-005). The
                # let's SQL is in scope where the list's ORDER BY is evaluated (the
                # same element scope the let was translated in).
                key_sql = self.context.let_variables.get(key_name)
                if key_sql is None:
                    key_sql = SQLIdentifier(name=key_name)
            elif key_name == alias:
                key_sql = SQLIdentifier(name=lt_param)
                if element_num_cast is not None:
                    key_sql = SQLCast(
                        expression=key_sql, target_type=element_num_cast, try_cast=True
                    )
            else:
                resolved_expr = self._resolve_sort_through_tuple_return(sort_expr, node)
                if resolved_expr is sort_expr:
                    resolved_expr = _copy.deepcopy(sort_expr)
                    resolved_expr = self._qualify_sort_identifiers(
                        resolved_expr, alias, local_lets=_query_lets
                    )
                else:
                    resolved_expr = _copy.deepcopy(resolved_expr)
                key_sql = self.translate(resolved_expr, usage=ExprUsage.SCALAR)
                if (
                    isinstance(key_sql, SQLFunctionCall)
                    and key_sql.name in ("fhirpath_text", "fhirpath_scalar", "json_extract_string")
                ):
                    key_cast = self._numeric_sort_cast_target(
                        argument_type(self.context, resolved_expr)
                    )
                    if key_cast is None:
                        # CR-014: an alias over a BackboneElement is untyped, so
                        # `C.valueQuantity.value` has no static type. Re-root the
                        # chain on the element's own SOURCE (`O.component`), which
                        # the FHIR path table types, and ask again.
                        key_cast = self._rerooted_sort_key_numeric_cast(
                            resolved_expr, alias, source_expr_node
                        )
                    if key_cast is not None:
                        key_sql = SQLCast(
                            expression=key_sql, target_type=key_cast, try_cast=True
                        )
            if key_sql is None:
                continue
            direction = (getattr(sort_item, "direction", None) or "asc").upper()
            order = "ASC" if direction in ("ASC", "ASCENDING") else "DESC"
            nulls = "NULLS LAST" if order == "ASC" else "NULLS FIRST"
            order_by.append((key_sql, f"{order} {nulls}"))
        return order_by

    def _rerooted_sort_key_type(self, expr: Any, alias: str, source_expr_node: Any) -> Any:
        """Re-root an alias-relative sort key on the alias's SOURCE (CR-014).

        ``C.valueQuantity.value`` where ``C`` ranges over ``O.component`` becomes
        ``O.component.valueQuantity.value`` — a chain that starts at a FHIR-typed
        navigation the path table can type. Returns ``None`` when the key is not a
        property chain that terminates in *alias*.
        """
        from ...parser.ast_nodes import Identifier as _CqlIdentifier, Property as _CqlProperty

        parts: list = []
        node = expr
        while isinstance(node, _CqlProperty):
            parts.append(node.path)
            node = node.source
        if not isinstance(node, _CqlIdentifier) or node.name != alias or not parts:
            return None
        re_rooted = source_expr_node
        for part in reversed(parts):
            re_rooted = _CqlProperty(source=re_rooted, path=part)
        return re_rooted

    def _rerooted_sort_key_numeric_cast(self, expr: Any, alias: str, source_expr_node: Any) -> Optional[str]:
        """DuckDB numeric cast for a re-rooted sort key, or ``None`` (CR-014).

        `_lookup` keys a FHIR path table entry by its FULL resource-relative path
        (``Observation.component.valueQuantity.value``), while `_navigation_type` walks
        one segment at a time and stops at a segment the schema does not list on its
        own (``Observation.component``). Ask the full path directly, then step the last
        segment against its parent's datatype (``Quantity.value``).
        """
        from ..argument_types import _definition_type, _lookup, _path2type, _root_type
        from ..overload import ListType, NamedType, fhir_system_name
        from ..type_map import property_chain_parts

        re_rooted = self._rerooted_sort_key_type(expr, alias, source_expr_node)
        if re_rooted is None:
            return None
        root, parts = property_chain_parts(re_rooted)
        if not root:
            return None
        root_type = _root_type(self.context, root)
        if root_type is None:
            # the chain may start at a DEFINE alias (`"O".component`); its declared
            # type names the resource the path is relative to
            declared = _definition_type(self.context, root)
            if isinstance(declared, ListType):
                declared = declared.element
            root_type = declared if isinstance(declared, NamedType) else None
        if root_type is None or not parts:
            return None
        stepped, _multi = _lookup(self.context, root_type.name, ".".join(parts), None)
        if stepped is None and len(parts) >= 2:
            parent, _pm = _lookup(self.context, root_type.name, ".".join(parts[:-1]), None)
            if isinstance(parent, str):
                stepped = _path2type().get(f"{parent}.{parts[-1]}")
        if not isinstance(stepped, str):
            return None
        system_name = (fhir_system_name(stepped) or "").replace("System.", "")
        if not system_name:
            return None
        return self._numeric_sort_cast_target(NamedType(system_name, "System"))

    def _wrap_stored_list_cte_source(
        self,
        cte_name: str,
        alias: str,
        source_expr_node: Any,
        node: Query,
    ) -> Optional[SQLSelect]:
        """Unnest a stored-list CTE (local or included) into ``(value, patient_id)`` rows.

        WP-59 Item 2b: both local stored-list defines (`define "L": Patient.name`) and
        included-library stored-list defines (`Helper."Names"`) store ONE row per patient
        whose ``value`` column holds the whole element list (`DefinitionMeta.stores_list_value`).
        Previously only local defines (bare `SQLIdentifier`) went through this expansion;
        included defines lowered to `SQLSubquery(SELECT * FROM "Helper.Names")` and fell into
        `SELECT * FROM "Helper.Names" AS N`, making `N.family` emit `fhirpath_text(N.resource, ...)`
        (column does not exist).
        """
        meta = self.context.definition_meta.get(cte_name)
        if not (
            meta is not None
            and not meta.has_resource
            and getattr(meta, "stores_list_value", False)
            and (node.where or node.return_clause or node.sort or node.let_clauses)
        ):
            return None
        val_col = getattr(meta, "value_column", None) or "value"
        wrapped = SQLSelect(
            columns=[SQLIdentifier(name="*")],
            from_clause=SQLAlias(
                expr=SQLSubquery(query=SQLSelect(
                    columns=[
                        SQLAlias(
                            expr=SQLFunctionCall(
                                name="unnest",
                                args=[SQLQualifiedIdentifier(parts=["_slv", val_col])],
                            ),
                            alias="value",
                        ),
                        SQLQualifiedIdentifier(parts=["_slv", "patient_id"]),
                    ],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name=cte_name, quoted=True),
                        alias="_slv",
                    ),
                    # AMUX-271 #6: the stored list belongs to ONE patient. Without this
                    # predicate the query iterated every patient's elements
                    # (`("Names") N return N.family` answered with the whole corpus's
                    # families for each patient).
                    where=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["_slv", "patient_id"]),
                        right=SQLQualifiedIdentifier(
                            parts=[self._correlation_patient_alias(include_resource_alias=False), "patient_id"]
                        ),
                    ),
                )),
                alias=alias,
            ),
        )
        self.context.add_alias(
            alias,
            ast_expr=SQLQualifiedIdentifier(parts=[alias, "value"]),
            source_ast=source_expr_node,
        )
        return wrapped

    def _try_backbone_array_on_definition(
        self, src_expr, alias, node, usage: ExprUsage,
    ):
        """Handle queries iterating over backbone arrays from definitions.

        CQL pattern:
            "DefinitionName".backboneProperty Alias where ... return ...

        Also handles ParameterPlaceholder sources from function inlining:
            ParameterPlaceholder(sql_expr).backboneProperty Alias where ...

        The property is a multi-valued BackboneElement (e.g., Encounter.location).
        We UNNEST the array so each element is iterable with the given alias.

        Returns translated SQL or None if this is not a backbone array pattern.
        """
        if not isinstance(src_expr, Property):
            return None
        prop_source = src_expr.source
        prop_path = src_expr.path

        # Determine whether the source is a definition Identifier or a
        # ParameterPlaceholder from function inlining.  Both carry enough
        # information to detect backbone arrays and generate UNNEST.
        _is_placeholder = isinstance(prop_source, ParameterPlaceholder)
        _is_definition = isinstance(prop_source, Identifier)

        if not (_is_definition or _is_placeholder) or not prop_path:
            return None

        # For Identifiers, verify it references a known definition
        if _is_definition:
            def_name = prop_source.name
            if not hasattr(self.context, '_definition_names') or def_name not in self.context._definition_names:
                return None

        if not self.context.fhir_schema:
            return None

        # Determine resource type of the source
        _src_rt = None
        if _is_definition:
            def_name = prop_source.name
            _src_rt = self.context._alias_resource_types.get(def_name)
            if not _src_rt:
                meta = self.context.definition_meta.get(def_name)
                if meta and hasattr(meta, 'resource_type') and meta.resource_type:
                    _src_rt = meta.resource_type
        elif _is_placeholder:
            # Extract alias name from the SQL expression to look up resource type
            pp_sql = prop_source.sql_expr
            _pp_alias = None
            if isinstance(pp_sql, SQLIdentifier):
                _pp_alias = pp_sql.name
            elif isinstance(pp_sql, SQLQualifiedIdentifier) and pp_sql.parts:
                _pp_alias = pp_sql.parts[0]
            if _pp_alias:
                _src_rt = self.context._alias_resource_types.get(_pp_alias)
                if not _src_rt:
                    # Check definition meta for the alias
                    sym = self.context.lookup_symbol(_pp_alias) if hasattr(self.context, 'lookup_symbol') else None
                    cte_name = getattr(sym, 'cte_name', None) if sym else None
                    if cte_name:
                        meta = self.context.definition_meta.get(cte_name)
                        if meta and hasattr(meta, 'resource_type') and meta.resource_type:
                            _src_rt = meta.resource_type

        # Validate that the candidate resource type actually has the backbone
        # property.  Alias-based lookups can return a stale/wrong type (e.g.
        # Procedure instead of Encounter) because _alias_resource_types is
        # populated incrementally and may be polluted from earlier queries.
        # If the candidate fails, clear it so the fallback scan can try.
        if _src_rt:
            _cand_def = self.context.fhir_schema.resources.get(_src_rt)
            if _cand_def:
                _cand_elem = _cand_def.elements.get(f"{_src_rt}.{prop_path}")
                if not (
                    _cand_elem
                    and _cand_elem.cardinality
                    and _cand_elem.cardinality.endswith('*')
                    and 'BackboneElement' in _cand_elem.types
                ):
                    _src_rt = None  # Wrong type; fall through to scan
            else:
                _src_rt = None

        if not _src_rt:
            # Fallback: check all resource types for this backbone property
            for _rt_name, _rt_def in self.context.fhir_schema.resources.items():
                _felem = _rt_def.elements.get(f"{_rt_name}.{prop_path}")
                if (
                    _felem
                    and _felem.cardinality
                    and _felem.cardinality.endswith('*')
                    and 'BackboneElement' in _felem.types
                ):
                    _src_rt = _rt_name
                    break
        if not _src_rt:
            return None

        # ── This IS a backbone array on a definition. Generate UNNEST. ──
        _lt_param = f"_lt_{alias}"

        # Register alias so WHERE/RETURN/SORT can reference the backbone element
        self.context.push_scope()
        try:
            self.context.add_alias(
                alias, ast_expr=SQLIdentifier(name=_lt_param), source_ast=src_expr
            )
            self.context.add_alias(
                "$this", ast_expr=SQLIdentifier(name=_lt_param), source_ast=src_expr
            )

            # Process LET clauses
            if hasattr(node, 'let_clauses') and node.let_clauses:
                self._process_let_clauses(node.let_clauses, node=node)
            _ba_where = None
            if node.where:
                _ba_where = _demote_audit_struct_to_bool(self.translate(node.where, usage=ExprUsage.BOOLEAN))

            # Process RETURN clause
            _ba_return = SQLIdentifier(name=_lt_param)
            if node.return_clause:
                _ba_return = self.translate(node.return_clause, usage=ExprUsage.SCALAR)

            # Process SORT clause via the shared per-element builder so bare
            # `sort ascending`/`sort descending` (CMS996 ED Departure) and
            # multi-key/DESC NULLS FIRST sorts all carry ORDER BY on list().
            _ba_order_by = (
                self._build_per_element_order_by(
                    node,
                    alias,
                    _lt_param,
                    src_expr,
                    body_sql=_ba_return,
                    elements_are_text=True,
                )
                or None
            )
        finally:
            self.context.pop_scope()

        _ba_return = _ensure_scalar_body(_ba_return)

        if _is_placeholder:
            # ParameterPlaceholder path: the resource is already available as
            # an SQL expression.  UNNEST directly from it without a CTE lookup
            # or patient_id correlation.
            pp_sql = prop_source.sql_expr
            if isinstance(pp_sql, SQLIdentifier):
                _resource_col = SQLQualifiedIdentifier(parts=[pp_sql.name, "resource"])
            elif isinstance(pp_sql, SQLQualifiedIdentifier):
                _resource_col = pp_sql
            else:
                _resource_col = pp_sql

            _fhirpath_call = SQLFunctionCall(
                name="fhirpath",
                args=[_resource_col, SQLLiteral(value=prop_path)],
            )
            _unnest_expr = SQLFunctionCall(
                name="unnest",
                args=[SQLFunctionCall(
                    name="from_json",
                    args=[_fhirpath_call, SQLLiteral(value='["VARCHAR"]')],
                )],
            )

            _inner = SQLSelect(
                columns=[SQLAlias(expr=_unnest_expr, alias=_lt_param)],
            )

            result = SQLSubquery(query=SQLSelect(
                columns=[_ordered_list_projection(_ba_return, _ba_order_by)],
                from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_lt_unnest"),
                where=_ba_where,
            ))

            if usage == ExprUsage.BOOLEAN:
                return SQLBinaryOp(
                    left=SQLFunctionCall(name="array_length", args=[result]),
                    operator=">",
                    right=SQLLiteral(value=0),
                )
            return result

        # Definition Identifier path: use CTE lookup with patient_id correlation
        def_name = prop_source.name
        _bb_src = f"_bb_{alias}"

        _fhirpath_call = SQLFunctionCall(
            name="fhirpath",
            args=[
                SQLQualifiedIdentifier(parts=[_bb_src, "resource"]),
                SQLLiteral(value=prop_path),
            ],
        )
        _unnest_expr = SQLFunctionCall(
            name="unnest",
            args=[SQLFunctionCall(
                name="from_json",
                args=[_fhirpath_call, SQLLiteral(value='["VARCHAR"]')],
            )],
        )

        # Build patient_id correlation
        _outer_alias = self._correlation_patient_alias()
        _patient_corr = SQLBinaryOp(
            left=SQLQualifiedIdentifier(parts=[_bb_src, "patient_id"]),
            operator="=",
            right=SQLQualifiedIdentifier(parts=[_outer_alias, "patient_id"]),
        )

        # Combine WHERE: patient_id correlation AND backbone element conditions
        _full_where = _patient_corr
        if _ba_where:
            _full_where = SQLBinaryOp(
                left=_patient_corr, operator="AND", right=_ba_where,
            )

        # Inner query: SELECT unnest(...) AS _lt_Alias
        #              FROM "Definition" AS _bb_Alias
        #              WHERE patient_id correlation
        _inner = SQLSelect(
            columns=[SQLAlias(expr=_unnest_expr, alias=_lt_param)],
            from_clause=SQLAlias(
                expr=SQLIdentifier(name=def_name, quoted=True),
                alias=_bb_src,
            ),
            where=_patient_corr,
        )

        # Outer query: SELECT list(return_expr) FROM (_inner) WHERE conditions
        result = SQLSubquery(query=SQLSelect(
            columns=[_ordered_list_projection(_ba_return, _ba_order_by)],
            from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_bb_unnest"),
            where=_ba_where,
        ))

        if usage == ExprUsage.BOOLEAN:
            return SQLBinaryOp(
                left=SQLFunctionCall(name="array_length", args=[result]),
                operator=">",
                right=SQLLiteral(value=0),
            )

        return result

    @staticmethod
    def _extract_pp_base(pp_sql) -> str | None:
        """Extract the base table/CTE name from a ParameterPlaceholder's sql_expr.

        Handles:
        - SQLQualifiedIdentifier(["X", "resource"]) → "X"
        - SQLIdentifier("X") → "X" (unless lambda _lt_*)

        Does NOT unwrap SQLSubquery — those need a proper FROM clause with alias,
        not the inline alias-mapping path of _translate_query_on_alias.
        """
        if isinstance(pp_sql, SQLQualifiedIdentifier) and len(pp_sql.parts) >= 1:
            return pp_sql.parts[0] if isinstance(pp_sql.parts[0], str) else None
        if isinstance(pp_sql, SQLIdentifier):
            if not pp_sql.name.startswith('_lt_'):
                return pp_sql.name
            return None
        return None

    def _translate_query_on_alias(
        self, node, source_name: str, inner_alias: str | None,
    ) -> SQLExpression:
        """Translate a CQL Query whose source is a known query alias.

        When a fluent function is inlined, the body may have
        ``TheEncounter Visit return ...`` where ``TheEncounter`` resolves to
        an alias already in scope (e.g., from a ``with`` clause).  In that
        case we must NOT create a ``FROM alias`` subquery.  Instead we
        register the inner alias and translate let/where/return directly.

        ``source_name`` is the SQL table/CTE name that is valid in the
        current SQL scope.  ``inner_alias`` is the CQL alias that the body
        uses to reference the source (e.g., "Visit", "InptEncounter").
        """
        alias = inner_alias or source_name
        _sym = self.context.lookup_symbol(source_name)

        # Detect lambda scalar: symbol bound to a direct SQL expression (not a table/CTE).
        # This occurs in aggregate clause bodies where the source alias is bound to a
        # lambda parameter (e.g., M → _agg_y via add_alias(M, ast_expr=SQLIdentifier('_agg_y'))).
        _is_lambda_scalar = (
            _sym is not None
            and getattr(_sym, 'ast_expr', None) is not None
            and getattr(_sym, 'table_alias', None) is None
            and getattr(_sym, 'cte_name', None) is None
        )

        # Register inner CQL alias mapping to the real SQL table name
        if alias != source_name:
            if _is_lambda_scalar:
                # Source is a lambda scalar — bind inner alias directly to the
                # same SQL expression so that property accesses on it resolve
                # to the lambda parameter (e.g., _agg_y), not to M.resource.
                self.context.add_alias(alias, ast_expr=_sym.ast_expr)
            else:
                _cte = (
                    getattr(_sym, 'cte_name', None)
                    or getattr(_sym, 'table_alias', None)
                    or source_name
                ) if _sym else source_name
                self.context.add_alias(
                    alias,
                    table_alias=source_name,
                    cte_name=_cte,
                )
                if source_name in self.context._alias_resource_types:
                    self.context._alias_resource_types[alias] = (
                        self.context._alias_resource_types[source_name]
                    )
        elif not _sym:
            # Source name not found in scope (barrier).  Register it so
            # property access (e.g., Visit.period) can resolve correctly.
            self.context.add_alias(
                alias,
                table_alias=source_name,
                cte_name=source_name,
            )

        # Use the real SQL table name as resource_alias so that generated
        # SQL references (e.g., fhirpath(X.resource, ...)) point to a valid
        # table, not to the CQL-level alias which has no FROM clause.
        # For lambda scalars, resource_alias is not changed (no SQL table exists).
        _saved_resource_alias = self.context.resource_alias
        if not _is_lambda_scalar:
            self.context.resource_alias = source_name

        # Process let clauses
        if hasattr(node, 'let_clauses') and node.let_clauses:
            self._process_let_clauses(node.let_clauses, node=node)

        # Process return clause and/or WHERE.
        # When both WHERE and RETURN exist (e.g., inlined fluent function
        # ``EncounterList Visit where Diagnosis.isActive() return overlap``),
        # the WHERE acts as a guard: rows that fail the filter are excluded.
        # Wrap the RETURN in a CASE so filtered-out rows produce NULL.
        if hasattr(node, 'return_clause') and node.return_clause:
            return_sql = self.translate(node.return_clause, usage=ExprUsage.SCALAR)
            if hasattr(node, 'where') and node.where:
                where_sql = _demote_audit_struct_to_bool(self.translate(node.where, usage=ExprUsage.BOOLEAN))
                result = SQLCase(
                    when_clauses=[(where_sql, return_sql)],
                    else_clause=SQLNull(),
                )
            else:
                result = return_sql
        elif hasattr(node, 'where') and node.where:
            where_sql = _demote_audit_struct_to_bool(self.translate(node.where, usage=ExprUsage.BOOLEAN))
            result = SQLCase(
                when_clauses=[(
                    where_sql,
                    SQLQualifiedIdentifier(parts=[source_name, "resource"]),
                )],
                else_clause=SQLNull(),
            )
        else:
            result = SQLQualifiedIdentifier(parts=[source_name, "resource"])

        self.context.resource_alias = _saved_resource_alias
        return result

    def _translate_where_clause(self, node, boolean_context: bool = False) -> SQLExpression:
        """Handle WhereClause by translating its inner expression."""
        return self.translate(node.expression, boolean_context=True)

    def _translate_return_clause(self, node, boolean_context: bool = False) -> SQLExpression:
        """Handle ReturnClause by translating its inner expression."""
        return self.translate(node.expression, boolean_context=False)

    def _resource_type_kind_for_static_check(self, type_name: Optional[str]) -> tuple[Optional[str], bool, bool]:
        """Return (base_type, is_base_resource, is_named_profile) for a CQL type."""
        bare_type = self._bare_cql_type_name(type_name)
        if not bare_type:
            return None, False, False
        if bare_type == "Resource":
            return "Resource", True, False

        registry = getattr(self.context, "profile_registry", None)
        if registry is not None:
            negation = registry.get_negation_info(bare_type)
            if negation is not None:
                return negation[0], False, True
            resolved = registry.resolve_named_profile(bare_type)
            if resolved is not None:
                return resolved[0], False, True

        schema = getattr(self.context, "fhir_schema", None)
        if schema is not None and bare_type in getattr(schema, "resources", {}):
            return bare_type, True, False
        return None, False, False

    def _static_resource_type_check_result(
        self,
        left_operand: Any,
        target_type: str,
    ) -> Optional[bool]:
        """Resolve a resource/profile `is` check when the source type is known."""
        source_type = self._infer_resource_type_from_cql_expr(left_operand)
        source_bare = self._bare_cql_type_name(source_type)
        target_bare = self._bare_cql_type_name(target_type)
        if not source_bare or not target_bare:
            return None

        if target_bare == "Resource":
            return True
        if source_bare == target_bare:
            return True

        source_base, source_is_base_resource, _source_is_profile = (
            self._resource_type_kind_for_static_check(source_bare)
        )
        target_base, target_is_base_resource, _target_is_profile = (
            self._resource_type_kind_for_static_check(target_bare)
        )

        # A named profile is a subtype of its base resource type, so a
        # LaboratoryResultObservation source is always an Observation.
        if target_is_base_resource and source_base == target_bare:
            return True

        # Different base resources are mutually exclusive.  This safely prunes
        # branches such as Procedure source vs. Observation-profile target.
        if source_base and target_base and source_base != target_base:
            return False

        if (
            source_is_base_resource
            and target_is_base_resource
            and source_bare != target_bare
        ):
            return False

        return None

    def _extract_fhirpath_value_call(
        self,
        expr: SQLExpression,
    ) -> Optional[tuple[SQLExpression, str]]:
        """Return ``(resource, path)`` for direct FHIRPath scalar UDF calls."""
        if not isinstance(expr, SQLFunctionCall):
            return None
        if expr.name not in {
            "fhirpath_text",
            "fhirpath_number",
            "fhirpath_bool",
            "fhirpath_date",
            "fhirpath_timestamp",
            "fhirpath_json",
        }:
            return None
        if len(expr.args) < 2:
            return None
        path_arg = expr.args[1]
        if not isinstance(path_arg, SQLLiteral) or not isinstance(path_arg.value, str):
            return None
        return expr.args[0], path_arg.value

    def _fhirpath_type_name_check(
        self,
        expr: SQLExpression,
        bare_type: str,
        fhir_qualified: bool = False,
    ) -> Optional[SQLExpression]:
        """Build a FHIRPath type().name check for direct FHIR value extracts."""
        canonical_type = _canonical_fhir_r4_type_name(bare_type)
        if canonical_type is None:
            return None
        extracted = self._extract_fhirpath_value_call(expr)
        if extracted is None:
            return None
        resource_expr, path = extracted
        type_name = SQLFunctionCall(
            name="fhirpath_text",
            args=[resource_expr, SQLLiteral(value=f"({path}).type().name")],
        )
        lowered = SQLFunctionCall(
            name="LOWER",
            args=[SQLCast(expression=type_name, target_type="VARCHAR")],
        )
        type_match = SQLBinaryOp(
            operator="=",
            left=lowered,
            right=SQLLiteral(value=canonical_type.lower()),
        )
        # CQL FHIR model mapping: FHIR primitives of the same System type
        # satisfy `is T` (FHIR.code/id/uri/... are System.String).  Extend
        # the accepted runtime type().name set data-driven from modelinfo.
        from ...translator.inference import fhir_type_names_for_cql_type
        _cql_name_by_lower = {
            "boolean": "Boolean", "integer": "Integer", "long": "Long",
            "decimal": "Decimal", "string": "String", "date": "Date",
            "datetime": "DateTime", "instant": "DateTime", "time": "Time",
        }
        _cql_family = _cql_name_by_lower.get(bare_type.lower())
        if _cql_family is not None and not fhir_qualified:
            for _fhir_name in fhir_type_names_for_cql_type(_cql_family):
                _name_lower = _fhir_name.lower()
                if _name_lower != canonical_type.lower():
                    type_match = SQLBinaryOp(
                        operator="OR",
                        left=type_match,
                        right=SQLBinaryOp(
                            operator="=",
                            left=lowered,
                            right=SQLLiteral(value=_name_lower),
                        ),
                    )
        shape_check = self._fhir_coding_shape_check(
            SQLCast(expression=expr, target_type="VARCHAR"),
            canonical_type,
        )
        if shape_check is not None:
            ambiguous_complex_type = SQLBinaryOp(
                operator="OR",
                left=SQLBinaryOp(
                    operator="=",
                    left=lowered,
                    right=SQLLiteral(value="element"),
                ),
                right=SQLBinaryOp(
                    operator="=",
                    left=lowered,
                    right=SQLLiteral(value="backboneelement"),
                ),
            )
            type_match = SQLBinaryOp(
                operator="OR",
                left=type_match,
                right=SQLBinaryOp(
                    operator="AND",
                    left=ambiguous_complex_type,
                    right=shape_check,
                ),
            )
        return SQLBinaryOp(
            operator="AND",
            left=SQLBinaryOp(operator="IS NOT", left=type_name, right=SQLNull()),
            right=type_match,
        )

    def _fhir_coding_shape_check(
        self,
        text_value: SQLExpression,
        canonical_type: str,
    ) -> Optional[SQLExpression]:
        """Return a backend-parity fallback for native Coding reflection gaps."""
        if canonical_type.lower() != "coding":
            return None

        def _json_string(path: str) -> SQLExpression:
            return SQLFunctionCall(
                name="json_extract_string",
                args=[text_value, SQLLiteral(value=path)],
            )

        def _present(value: SQLExpression) -> SQLExpression:
            return SQLBinaryOp(operator="IS NOT", left=value, right=SQLNull())

        shape = SQLBinaryOp(
            operator="OR",
            left=_present(_json_string("$.system")),
            right=_present(_json_string("$.code")),
        )

        is_json = SQLFunctionCall(
            name="starts_with",
            args=[
                SQLFunctionCall(name="LTRIM", args=[text_value]),
                SQLLiteral(value="{"),
            ],
        )
        return SQLCase(
            when_clauses=[(is_json, shape)],
            else_clause=SQLLiteral(value=False),
        )

    def _is_cql_structural_list_expr(self, expr: SQLExpression) -> bool:
        """Return true when SQL produces a Children()/Descendants() list."""
        if isinstance(expr, SQLCast):
            return self._is_cql_structural_list_expr(expr.expression)
        if isinstance(expr, SQLCase):
            branch_values = [result for _, result in expr.when_clauses]
            if expr.else_clause is not None:
                branch_values.append(expr.else_clause)
            return any(self._is_cql_structural_list_expr(item) for item in branch_values)
        if isinstance(expr, SQLFunctionCall):
            name = expr.name.lower()
            if name in {"cqlchildren", "cqldescendants"}:
                return True
        return False

    def _is_cql_structural_item_expr(self, expr: SQLExpression) -> bool:
        """Return true when SQL produces one item from Children()/Descendants()."""
        if isinstance(expr, SQLCast):
            return self._is_cql_structural_item_expr(expr.expression)
        if isinstance(expr, SQLCase):
            branch_values = [result for _, result in expr.when_clauses]
            if expr.else_clause is not None:
                branch_values.append(expr.else_clause)
            return any(self._is_cql_structural_item_expr(item) for item in branch_values)
        if isinstance(expr, SQLFunctionCall):
            name = expr.name.lower()
            if name in {"list_extract", "array_extract", "elementat", "singletonfrom"} and expr.args:
                return self._is_cql_structural_list_expr(expr.args[0])
        return False

    def _alias_is_element_value(self, alias_name: str) -> bool:
        """True when the alias iterates element values, not resource rows.

        Query sources over list literals (``from {1,2,3} N``) and over
        Children()/Descendants() results (``exists (Descendants(X) D ...)``)
        bind the alias to each *element* value via UNNEST, not to a table
        row with a ``resource`` column.  Qualifying such aliases with
        ``.resource`` produces invalid SQL ("Referenced table N not found").

        FHIR4-128: a reference to a list-typed PARAMETER is the same kind of
        source — its value IS a list, so the alias names one ELEMENT (the
        parameter is not a define, so it carries no ``stores_list_value``
        metadata to ask).
        """
        from ...parser.ast_nodes import ListExpression as _ListExpr, FunctionRef as _FnRef, Query as _QueryExpr
        source_ast = self.context.get_alias_source_ast(alias_name)
        if isinstance(source_ast, _ListExpr):
            return True
        if (
            isinstance(source_ast, Identifier)
            and self.context.is_list_typed_parameter(source_ast.name)
        ):
            return True
        if isinstance(source_ast, _QueryExpr):
            # Nested query source (``[X] x return e a where a is T``): the
            # alias iterates the inner query's return values, not rows with a
            # ``resource`` column.
            return True
        if isinstance(source_ast, _FnRef) and source_ast.name.lower() in {
            "children", "descendants", "descendents",
        }:
            return True
        return False

    @staticmethod
    def _cql_typed_value_expected_tags(bare_type: str) -> tuple[str, ...]:
        return {
            "boolean": ("Boolean",),
            "integer": ("Integer",),
            "long": ("Long",),
            "decimal": ("Decimal",),
            "string": ("String",),
            "date": ("Date",),
            "datetime": ("DateTime",),
            "time": ("Time",),
        }.get(bare_type.lower(), ())

    def _cql_typed_value_tag_condition(self, text_value: SQLExpression) -> SQLExpression:
        return SQLFunctionCall(
            name="starts_with",
            args=[
                SQLFunctionCall(name="LTRIM", args=[text_value]),
                SQLLiteral(value='{"__fhir4ds_cql_type"'),
            ],
        )

    def _cql_typed_value_type_check(
        self,
        expr: SQLExpression,
        bare_type: str,
    ) -> Optional[SQLExpression]:
        """Build a type check for one item emitted by Children()/Descendants()."""
        # Element-value aliases over Children()/Descendants() sources carry
        # one tagged item per row (via UNNEST), even though the SQL shape is
        # a bare column identifier.
        if isinstance(expr, SQLIdentifier):
            from ...parser.ast_nodes import FunctionRef as _FnRef
            _name = expr.name
            if _name.startswith("_lt_"):
                _name = _name[len("_lt_"):]
            source_ast = self.context.get_alias_source_ast(_name)
            if not (
                isinstance(source_ast, _FnRef)
                and source_ast.name.lower() in {"children", "descendants", "descendents"}
            ):
                if not self._is_cql_structural_item_expr(expr):
                    return None
        elif not self._is_cql_structural_item_expr(expr):
            return None
        expected_tags = self._cql_typed_value_expected_tags(bare_type)
        if not expected_tags:
            return None
        text_value = SQLCast(expression=expr, target_type="VARCHAR")
        tag_type = SQLFunctionCall(
            name="json_extract_string",
            args=[text_value, SQLLiteral(value="$.__fhir4ds_cql_type")],
        )
        type_match: Optional[SQLExpression] = None
        for expected in expected_tags:
            check = SQLBinaryOp(
                operator="=",
                left=tag_type,
                right=SQLLiteral(value=expected),
            )
            type_match = check if type_match is None else SQLBinaryOp(operator="OR", left=type_match, right=check)
        if type_match is None:
            return None
        return SQLBinaryOp(
            operator="AND",
            left=self._cql_typed_value_tag_condition(text_value),
            right=type_match,
        )

    def _cql_typed_value_as_value(
        self,
        expr: SQLExpression,
        bare_type: str,
    ) -> Optional[SQLExpression]:
        """Return a typed SQL value for one Children()/Descendants() item."""
        type_check = self._cql_typed_value_type_check(expr, bare_type)
        if type_check is None:
            return None
        text_value = SQLCast(expression=expr, target_type="VARCHAR")
        raw_value = SQLFunctionCall(
            name="json_extract_string",
            args=[text_value, SQLLiteral(value="$.value")],
        )
        lower_type = bare_type.lower()
        if lower_type == "boolean":
            typed_value: SQLExpression = SQLCast(expression=raw_value, target_type="BOOLEAN", try_cast=True)
        elif lower_type == "integer":
            typed_value = SQLCast(expression=raw_value, target_type="INTEGER", try_cast=True)
        elif lower_type == "long":
            typed_value = SQLCast(expression=raw_value, target_type="BIGINT", try_cast=True)
        elif lower_type == "decimal":
            typed_value = SQLCast(expression=raw_value, target_type="DOUBLE", try_cast=True)
        elif lower_type == "string":
            typed_value = raw_value
        elif lower_type in {"date", "datetime", "time"}:
            typed_value = raw_value
        else:
            return None
        return SQLCase(when_clauses=[(type_check, typed_value)], else_clause=SQLNull())

    def _clinical_json_type_check(
        self,
        expr: SQLExpression,
        bare_type: str,
    ) -> Optional[SQLExpression]:
        """Build a runtime Code/Concept shape check for JSON clinical values."""
        target = self._CLINICAL_CQL_TYPES.get(bare_type.lower())
        if target not in {"Code", "Concept"}:
            return None
        text_value = SQLCast(expression=expr, target_type="VARCHAR")
        is_json = SQLFunctionCall(
            name="starts_with",
            args=[
                SQLFunctionCall(name="LTRIM", args=[text_value]),
                SQLLiteral(value="{"),
            ],
        )
        has_code = SQLBinaryOp(
            operator="IS NOT",
            left=SQLFunctionCall(
                name="json_extract_string",
                args=[text_value, SQLLiteral(value="$.code")],
            ),
            right=SQLNull(),
        )
        has_quantity_value = SQLBinaryOp(
            operator="IS NOT",
            left=SQLFunctionCall(
                name="json_extract_string",
                args=[text_value, SQLLiteral(value="$.value")],
            ),
            right=SQLNull(),
        )
        not_quantity = SQLUnaryOp(operator="NOT", operand=has_quantity_value)
        code_match = SQLBinaryOp(operator="AND", left=has_code, right=not_quantity)

        has_cql_concept_code = SQLBinaryOp(
            operator="IS NOT",
            left=SQLFunctionCall(
                name="json_extract_string",
                args=[text_value, SQLLiteral(value="$.codes[0].code")],
            ),
            right=SQLNull(),
        )
        has_fhir_codeable_concept_code = SQLBinaryOp(
            operator="IS NOT",
            left=SQLFunctionCall(
                name="json_extract_string",
                args=[text_value, SQLLiteral(value="$.coding[0].code")],
            ),
            right=SQLNull(),
        )
        concept_match = SQLBinaryOp(
            operator="OR",
            left=has_cql_concept_code,
            right=has_fhir_codeable_concept_code,
        )
        match = code_match if target == "Code" else concept_match
        return SQLCase(
            when_clauses=[(is_json, match)],
            else_clause=SQLLiteral(value=False),
        )

    def _cql_structural_list_type_check(
        self,
        expr: SQLExpression,
        type_name: str,
    ) -> Optional[SQLExpression]:
        """Build a List<T> type check for Children()/Descendants() results."""
        if not self._is_cql_structural_list_expr(expr):
            return None
        normalized = self._normalize_structural_type_name(type_name)
        if not (normalized.startswith("List<") and normalized.endswith(">")):
            return None

        not_null = SQLBinaryOp(operator="IS NOT", left=expr, right=SQLNull())
        inner_type = normalized[len("List<"):-1]
        if inner_type in ("Any", "any"):
            return not_null

        expected_tags = self._cql_typed_value_expected_tags(inner_type)
        if not expected_tags:
            return None

        item = SQLIdentifier(name="_cql_item")
        text_value = SQLCast(expression=item, target_type="VARCHAR")
        tag_type = SQLFunctionCall(
            name="json_extract_string",
            args=[text_value, SQLLiteral(value="$.__fhir4ds_cql_type")],
        )
        type_match: Optional[SQLExpression] = None
        for expected in expected_tags:
            check = SQLBinaryOp(
                operator="=",
                left=tag_type,
                right=SQLLiteral(value=expected),
            )
            type_match = check if type_match is None else SQLBinaryOp(operator="OR", left=type_match, right=check)
        if type_match is None:
            return None

        item_matches = SQLCase(
            when_clauses=[(self._cql_typed_value_tag_condition(text_value), type_match)],
            else_clause=SQLLiteral(value=False),
        )
        invalid_item = SQLBinaryOp(
            operator="AND",
            left=SQLBinaryOp(operator="IS NOT", left=item, right=SQLNull()),
            right=SQLUnaryOp(operator="NOT", operand=item_matches),
        )
        invalid_items = SQLFunctionCall(
            name="list_filter",
            args=[expr, SQLLambda(param="_cql_item", body=invalid_item)],
        )
        no_invalid_items = SQLBinaryOp(
            operator="=",
            left=SQLFunctionCall(
                name="array_length",
                args=[invalid_items, SQLLiteral(value=1)],
            ),
            right=SQLLiteral(value=0),
        )
        return SQLCase(
            when_clauses=[(not_null, no_invalid_items)],
            else_clause=SQLLiteral(value=False),
        )

    def _fhirpath_primitive_type_check(
        self,
        expr: SQLExpression,
        bare_type: str,
    ) -> Optional[SQLExpression]:
        """Build a runtime primitive type check for direct FHIRPath values."""
        extracted = self._extract_fhirpath_value_call(expr)
        if extracted is None:
            return None
        resource_expr, path = extracted
        expected_names = {
            "boolean": ("boolean",),
            "integer": ("integer",),
            "long": ("long", "integer64"),
            "decimal": ("decimal",),
            "string": ("string",),
            "date": ("date",),
            "datetime": ("datetime",),
            "instant": ("instant",),
            "time": ("time",),
        }.get(bare_type.lower())
        if not expected_names:
            return None
        # CQL FHIR model mapping: FHIR primitives of the same System type
        # satisfy `is T` (e.g. FHIR.code/id/uri are System.String).  Extend
        # the accepted runtime type().name values data-driven from the
        # modelinfo mapping rather than a per-field list.
        from ...translator.inference import fhir_type_names_for_cql_type
        _cql_canonical = {
            "boolean": "Boolean",
            "integer": "Integer",
            "long": "Long",
            "decimal": "Decimal",
            "string": "String",
            "date": "Date",
            "datetime": "DateTime",
            "instant": "DateTime",
            "time": "Time",
        }.get(bare_type.lower())
        if _cql_canonical is not None:
            expected_names = tuple(dict.fromkeys(
                list(expected_names)
                + [n.lower() for n in fhir_type_names_for_cql_type(_cql_canonical)]
            ))

        type_name = SQLFunctionCall(
            name="fhirpath_text",
            args=[resource_expr, SQLLiteral(value=f"({path}).type().name")],
        )
        lowered = SQLFunctionCall(
            name="LOWER",
            args=[SQLCast(expression=type_name, target_type="VARCHAR")],
        )
        match: Optional[SQLExpression] = None
        for expected in expected_names:
            check = SQLBinaryOp(
                operator="=",
                left=lowered,
                right=SQLLiteral(value=expected),
            )
            match = check if match is None else SQLBinaryOp(operator="OR", left=match, right=check)
        if match is None:
            return None
        not_null = SQLBinaryOp(operator="IS NOT", left=type_name, right=SQLNull())
        return SQLBinaryOp(operator="AND", left=not_null, right=match)

    def _fhirpath_primitive_as_value(
        self,
        expr: SQLExpression,
        bare_type: str,
    ) -> Optional[SQLExpression]:
        """Return the typed SQL value for a direct FHIRPath primitive `as`."""
        extracted = self._extract_fhirpath_value_call(expr)
        if extracted is None:
            return None
        resource_expr, path = extracted
        text_value = SQLFunctionCall(
            name="fhirpath_text",
            args=[resource_expr, SQLLiteral(value=path)],
        )
        lower_type = bare_type.lower()
        if lower_type == "boolean":
            return SQLFunctionCall(
                name="fhirpath_bool",
                args=[resource_expr, SQLLiteral(value=path)],
            )
        if lower_type == "integer":
            return SQLCast(expression=text_value, target_type="INTEGER", try_cast=True)
        if lower_type == "long":
            return SQLCast(expression=text_value, target_type="BIGINT", try_cast=True)
        if lower_type == "decimal":
            return SQLCast(expression=text_value, target_type="DOUBLE", try_cast=True)
        if lower_type == "string":
            return text_value
        return None

    def _translate_is_type_check(self, expr: BinaryExpression) -> SQLExpression:
        """Translate CQL `is` type-check operator to SQL.

        CQL: ``Order is MedicationRequest`` — checks if the resource is of a given type.
        CQL: ``Order is MedicationNotRequested`` — checks if the resource conforms to a named profile.
        CQL: ``Order is Interval<DateTime>`` — checks if the value is a Period JSON.

        Strategies based on type_name:
        1. CQL primitive types (DateTime, String, etc.) — value is a bare string,
           not a JSON object.  Check: NOT starts_with(LTRIM(value), '{')
        1b. Interval types (Interval<DateTime>, Interval<Quantity>) — Period/Range JSON.
        2. CQL/FHIR complex data types without resourceType (Quantity, Timing) —
           JSON object distinguished by unique fields.
        3. Named profiles — check meta.profile array.
        4. FHIR resource types — check $.resourceType field.
        """
        if isinstance(expr.right, IntervalTypeSpecifier):
            type_name = self._type_specifier_name(expr.right)
            self._ensure_known_type_specifier_target(expr.right, "is")
        elif isinstance(expr.right, ListTypeSpecifier):
            type_name = self._type_specifier_name(expr.right)
            self._ensure_known_type_specifier_target(expr.right, "is")
        elif isinstance(expr.right, (ChoiceTypeSpecifier, TupleTypeSpecifier)):
            type_name = self._type_specifier_name(expr.right)
            self._ensure_known_type_specifier_target(expr.right, "is")
        else:
            type_name = expr.right.name
            self._ensure_known_named_type_target(type_name, "is")

        # Strip FHIR/CQL namespace prefix for type matching
        bare_type = type_name.split(".")[-1] if "." in type_name else type_name

        if bare_type in ("Any", "any"):
            left = self.translate(expr.left, usage=ExprUsage.SCALAR)
            return SQLBinaryOp(
                operator="IS NOT",
                left=left,
                right=SQLNull(),
            )

        static_type = self._static_structural_type_name(expr.left)
        # Static inference is at System-type granularity (e.g. String for a
        # FHIR.code element); FHIR-qualified targets (FHIR.code, FHIR.string)
        # test the FHIR-level runtime type, so skip the static shortcut.
        if static_type and str(type_name).startswith("FHIR."):
            static_type = None
        if static_type:
            normalized_static_type = self._normalize_structural_type_name(static_type)
            normalized_target_type = self._normalize_structural_type_name(type_name)
            choice_needs_runtime_check = (
                normalized_static_type.startswith("Choice<")
                and not normalized_target_type.startswith("Choice<")
            )
            if not choice_needs_runtime_check:
                if self._structural_type_conforms(static_type, type_name):
                    if self._is_static_non_null_structural_value(expr.left):
                        return SQLLiteral(value=True)
                    source_node = self._definition_ast_for_identifier(expr.left) or expr.left
                    left = self.translate(source_node, usage=ExprUsage.SCALAR)
                    return SQLBinaryOp(operator="IS NOT", left=left, right=SQLNull())
                return SQLLiteral(value=False)

        if isinstance(expr.right, ChoiceTypeSpecifier):
            combined: Optional[SQLExpression] = None
            for choice in expr.right.choices:
                check = self._translate_is_type_check(
                    BinaryExpression(operator="is", left=expr.left, right=choice)
                )
                combined = check if combined is None else SQLBinaryOp(operator="OR", left=combined, right=check)
            return combined if combined is not None else SQLLiteral(value=False)

        _PRIMITIVE_TYPES = {
            "DateTime", "dateTime", "Date", "date", "Time", "time",
            "String", "string", "Boolean", "boolean", "Integer", "integer",
            "Long", "long", "Decimal", "decimal", "instant",
        }
        if bare_type in _PRIMITIVE_TYPES and isinstance(expr.left, Identifier):
            meta = self.context.definition_meta.get(expr.left.name)
            meta_type = self._bare_cql_type_name(getattr(meta, "cql_type", None)) if meta else None
            if meta_type is None:
                symbol = self.context.lookup_symbol(expr.left.name)
                if symbol and getattr(symbol, "symbol_type", None) == "parameter":
                    meta_type = self._bare_cql_type_name(getattr(symbol, "cql_type", None))
            if meta_type in _PRIMITIVE_TYPES:
                left = self.translate(expr.left, usage=ExprUsage.SCALAR)
                if meta_type.lower() == bare_type.lower():
                    return SQLBinaryOp(operator="IS NOT", left=left, right=SQLNull())
                return SQLLiteral(value=False)

        if isinstance(expr.left, Quantity):
            return SQLLiteral(value=bare_type in ("Quantity", "quantity"))

        # Static resolution for aliases bound to `as`-cast query sources
        # (``[X] x return e as T a where a is T2``): the as-cast target type
        # is known at translate time.  Per CQL 1.5 §As, a run-time mismatch
        # yields null and ``null is T2`` is false, so a conforming target
        # reduces to a null check on the cast result; a non-conforming one
        # is statically false.
        if isinstance(expr.left, Identifier):
            _src_ast = self.context.get_alias_source_ast(expr.left.name)
            if isinstance(_src_ast, Query) and _src_ast.return_clause is not None:
                _ret = _src_ast.return_clause.expression
                if (
                    isinstance(_ret, BinaryExpression)
                    and str(getattr(_ret, "operator", "")).lower() == "as"
                ):
                    _target = _ret.right
                    _tname = None
                    if isinstance(_target, NamedTypeSpecifier):
                        _tname = _target.name
                    elif isinstance(_target, Identifier):
                        _tname = _target.name
                    if _tname:
                        _static = self._static_structural_type_name(_ret) or _tname
                        # FHIR string-family primitives satisfy the unqualified
                        # System type (e.g., `x as FHIR.string` then `is String`).
                        from ..inference import fhir_type_names_for_cql_type
                        _bare_family = fhir_type_names_for_cql_type(type_name)
                        _family_match = _tname in _bare_family or (
                            "." in _tname and _tname.split(".")[-1] in _bare_family
                        )
                        if (
                            self._structural_type_conforms(_static, type_name)
                            or _family_match
                        ):
                            _left = self.translate(expr.left, usage=ExprUsage.SCALAR)
                            return SQLBinaryOp(
                                operator="IS NOT", left=_left, right=SQLNull()
                            )
                        return SQLLiteral(value=False)

        if isinstance(expr.left, Literal) and bare_type not in _PRIMITIVE_TYPES:
            return SQLLiteral(value=False)

        # --- Strategy 0: Compile-time clinical type resolution ---
        # CQL clinical values (Code, Concept, ValueSet, CodeSystem) often lower
        # to JSON/VARCHAR literals. Resolve their type identity before generic
        # FHIR resourceType probing, which only applies to FHIR resources.
        clinical_target = (
            None if str(type_name).startswith("FHIR.")
            else self._CLINICAL_CQL_TYPES.get(bare_type.lower())
        )
        clinical_source = self._static_clinical_type(expr.left)
        if clinical_target is not None and clinical_source is not None:
            return SQLLiteral(
                value=self._clinical_type_matches(clinical_source, clinical_target)
            )

        static_resource_check = self._static_resource_type_check_result(expr.left, type_name)
        if static_resource_check is not None:
            return SQLLiteral(value=static_resource_check)

        left = self.translate(expr.left, usage=ExprUsage.SCALAR)
        resource_expr = left

        # When resource_expr is a bare table/CTE alias (SQLIdentifier), qualify
        # with .resource so json_extract_string accesses the JSON resource column
        # rather than the DuckDB row struct.  This commonly occurs when a fluent
        # function parameter placeholder resolves to a query-source alias.
        from ...translator.types import SQLIdentifier as _SQLId, SQLQualifiedIdentifier as _SQLQId
        if isinstance(resource_expr, _SQLId) and not isinstance(resource_expr, _SQLQId):
            alias_name = resource_expr.name
            symbol = self.context.lookup_symbol(alias_name)
            if (
                symbol
                and getattr(symbol, 'table_alias', None)
                and not self._alias_is_element_value(alias_name)
            ):
                resource_expr = _SQLQId(parts=[alias_name, "resource"])

        cql_structural_list_check = self._cql_structural_list_type_check(resource_expr, type_name)
        if cql_structural_list_check is not None:
            return cql_structural_list_check

        # FHIR-qualified primitive targets (FHIR.code, FHIR.string) test the
        # FHIR runtime type; do not conflate FHIR.code with the CQL clinical
        # Code type, which has a different JSON shape.
        clinical_runtime_check = (
            None if str(type_name).startswith("FHIR.")
            else self._clinical_json_type_check(resource_expr, bare_type)
        )
        if clinical_runtime_check is not None:
            return clinical_runtime_check

        fhirpath_type_check = self._fhirpath_type_name_check(
            resource_expr, bare_type,
            fhir_qualified=str(type_name).startswith("FHIR."),
        )
        if fhirpath_type_check is not None:
            return fhirpath_type_check

        # Strip FHIR/CQL namespace prefix for type matching
        bare_type = type_name.split(".")[-1] if "." in type_name else type_name

        # --- Strategy 1: CQL primitive types (bare string values) ---
        if bare_type in _PRIMITIVE_TYPES:
            # Quick check: if the left operand is a CQL literal with a known type
            # that doesn't match the target, return false immediately.
            # CQL `is` is a type check: '5' is Integer → false (String ≠ Integer).
            from ...parser.ast_nodes import Literal as _ASTLiteral
            if isinstance(expr.left, _ASTLiteral):
                _lit_type = getattr(expr.left, 'type', None)
                if _lit_type:
                    _lit_type_lower = _lit_type.lower()
                    _bare_lower = bare_type.lower()
                    _LIT_TYPE_MAP = {
                        'string': {'string'},
                        'integer': {'integer'},
                        'long': {'long'},
                        'decimal': {'decimal'},
                        'boolean': {'boolean'},
                    }
                    _lit_types = _LIT_TYPE_MAP.get(_lit_type_lower)
                    if _lit_types is not None and _bare_lower not in _lit_types:
                        return SQLLiteral(value=False)
                    if _lit_types is not None and _bare_lower in _lit_types:
                        return SQLLiteral(value=True)

            fhirpath_type_check = self._fhirpath_primitive_type_check(resource_expr, bare_type)
            if fhirpath_type_check is not None:
                return fhirpath_type_check

            cql_typed_value_check = self._cql_typed_value_type_check(resource_expr, bare_type)
            if cql_typed_value_check is not None:
                return cql_typed_value_check

            # CQL `is` checks the *type* of the value, not just its format.
            # When the SQL value has a concrete type (INTEGER, DOUBLE, BOOLEAN, DATE, TIMESTAMP),
            # check typeof() against the expected CQL type. When the value is VARCHAR (FHIR JSON
            # extraction), fall back to the not-JSON-object format check.
            _CQL_TYPE_TO_SQL_TYPES = {
                "Integer": ("INTEGER", "SMALLINT", "TINYINT"),
                "integer": ("INTEGER", "SMALLINT", "TINYINT"),
                "Long": ("BIGINT",),
                "long": ("BIGINT",),
                "Decimal": ("DOUBLE", "FLOAT", "DECIMAL"),
                "decimal": ("DOUBLE", "FLOAT", "DECIMAL"),
                "Boolean": ("BOOLEAN",),
                "boolean": ("BOOLEAN",),
                "Date": ("DATE",),
                "date": ("DATE",),
                "DateTime": ("TIMESTAMP", "TIMESTAMP WITH TIME ZONE"),
                "dateTime": ("TIMESTAMP", "TIMESTAMP WITH TIME ZONE"),
                "instant": ("TIMESTAMP", "TIMESTAMP WITH TIME ZONE"),
                "String": ("VARCHAR",),
                "string": ("VARCHAR",),
            }
            expected_sql_types = _CQL_TYPE_TO_SQL_TYPES.get(bare_type)
            cast_expr = SQLCast(expression=resource_expr, target_type="VARCHAR")
            is_not_json = SQLUnaryOp(
                operator="NOT",
                operand=SQLFunctionCall(
                    name="starts_with",
                    args=[
                        SQLFunctionCall(name="LTRIM", args=[cast_expr]),
                        SQLLiteral(value="{"),
                    ],
                ),
            )
            not_null = SQLBinaryOp(
                operator="IS NOT",
                left=resource_expr,
                right=SQLNull(),
            )
            if expected_sql_types and bare_type not in ("String", "string", "Time", "time"):
                # Build typeof-based check: when typeof(x) is a concrete non-VARCHAR type,
                # check it matches. When VARCHAR, use not-JSON format check (FHIR fallback).
                # DuckDB typeof() may return parameterized names (e.g., 'DECIMAL(2,1)'),
                # so use starts_with for types that have precision/scale suffixes.
                _PARAMETERIZED_TYPES = {"DECIMAL"}
                typeof_call = SQLFunctionCall(name="typeof", args=[resource_expr])
                type_checks = []
                for t in expected_sql_types:
                    if t in _PARAMETERIZED_TYPES:
                        type_checks.append(SQLFunctionCall(
                            name="starts_with",
                            args=[typeof_call, SQLLiteral(value=t)],
                        ))
                    else:
                        type_checks.append(SQLBinaryOp(
                            operator="=",
                            left=typeof_call,
                            right=SQLLiteral(value=t),
                        ))
                type_match = type_checks[0]
                for tc in type_checks[1:]:
                    type_match = SQLBinaryOp(operator="OR", left=type_match, right=tc)
                if bare_type in ("Integer", "integer", "Long", "long", "Decimal", "decimal", "Boolean", "boolean"):
                    return SQLBinaryOp(operator="AND", left=not_null, right=type_match)
                # For VARCHAR values (FHIR polymorphic), use the not-JSON heuristic
                is_varchar = SQLBinaryOp(
                    operator="=",
                    left=SQLFunctionCall(name="typeof", args=[resource_expr]),
                    right=SQLLiteral(value="VARCHAR"),
                )
                combined = SQLBinaryOp(
                    operator="OR",
                    left=type_match,
                    right=SQLBinaryOp(operator="AND", left=is_varchar, right=is_not_json),
                )
                return SQLBinaryOp(operator="AND", left=not_null, right=combined)
            else:
                # String/Time types: not-JSON check is sufficient
                return SQLBinaryOp(operator="AND", left=not_null, right=is_not_json)

        # --- Strategy 1b: Interval types (Interval<DateTime>, Interval<Quantity>) ---
        # CQL `is Interval<DateTime>` checks if the value is a Period JSON
        # (has $.start or $.end fields). CQL `is Interval<Quantity>` checks
        # if the value is a Range JSON (has $.low or $.high fields).
        _interval_type = None
        if bare_type.startswith("Interval<") and bare_type.endswith(">"):
            _inner = bare_type[len("Interval<"):-1]
            # Normalize inner type (strip FHIR./System. prefix)
            _inner_bare = _inner.split(".")[-1] if "." in _inner else _inner
            if _inner_bare in ("DateTime", "dateTime", "Date", "date", "instant"):
                _interval_type = "datetime"
            elif _inner_bare in ("Quantity", "quantity"):
                _interval_type = "quantity"
        if _interval_type == "datetime":
            # Period JSON: {"start": "...", "end": "..."} or internal CQL
            # interval JSON: {"low": "...", "high": "..."}.
            # Emit a SQL macro call (cql_value_is_interval_like) instead of
            # the inline CASE — the macro is globally resolvable from any
            # scope, including audit pre-compute CTEs that copy expression
            # fragments verbatim. See clinical.py for the macro definition.
            return SQLFunctionCall(
                name="cql_value_is_interval_like",
                args=[resource_expr],
            )
        if _interval_type == "quantity":
            # Range JSON: {"low": {...}, "high": {...}}
            # cql_value_is_range uses CASE WHEN to guard json_extract_string
            # — DuckDB doesn't short-circuit AND, so bare strings would
            # crash json_extract. The CASE ELSE FALSE matches the prior
            # ``is_json AND has_low_or_high`` semantics for all inputs
            # (NULL → FALSE in both).
            return SQLFunctionCall(
                name="cql_value_is_range",
                args=[resource_expr],
            )

        # --- Strategy 2: Complex data types without resourceType ---
        if bare_type in ("Period", "period"):
            # Period JSON: {"start": "...", "end": "..."}.
            # cql_value_is_period uses CASE WHEN to guard json_extract_string
            # — DuckDB doesn't short-circuit AND, so bare date strings would
            # crash json_extract.
            return SQLFunctionCall(
                name="cql_value_is_period",
                args=[resource_expr],
            )

        if bare_type in ("Range", "range"):
            # Range JSON: {"low": {...}, "high": {...}}.
            # cql_value_is_range uses CASE WHEN to guard json_extract_string.
            return SQLFunctionCall(
                name="cql_value_is_range",
                args=[resource_expr],
            )

        if bare_type in ("Quantity", "quantity"):
            # Quantity JSON has a "value" field. Use CASE WHEN to guard
            # json_extract_string from bare string values.
            is_json = SQLFunctionCall(
                name="starts_with",
                args=[
                    SQLFunctionCall(name="LTRIM", args=[resource_expr]),
                    SQLLiteral(value="{"),
                ],
            )
            return SQLCase(
                when_clauses=[(is_json, SQLBinaryOp(
                    operator="IS NOT",
                    left=SQLFunctionCall(
                        name="json_extract_string",
                        args=[resource_expr, SQLLiteral(value="$.value")],
                    ),
                    right=SQLNull(),
                ))],
                else_clause=SQLLiteral(value=False),
            )

        if bare_type in ("Ratio", "ratio"):
            is_json = SQLFunctionCall(
                name="starts_with",
                args=[
                    SQLFunctionCall(name="LTRIM", args=[resource_expr]),
                    SQLLiteral(value="{"),
                ],
            )
            has_numerator_denominator = SQLBinaryOp(
                operator="AND",
                left=SQLBinaryOp(
                    operator="IS NOT",
                    left=SQLFunctionCall(
                        name="json_extract",
                        args=[resource_expr, SQLLiteral(value="$.numerator")],
                    ),
                    right=SQLNull(),
                ),
                right=SQLBinaryOp(
                    operator="IS NOT",
                    left=SQLFunctionCall(
                        name="json_extract",
                        args=[resource_expr, SQLLiteral(value="$.denominator")],
                    ),
                    right=SQLNull(),
                ),
            )
            return SQLCase(
                when_clauses=[(is_json, has_numerator_denominator)],
                else_clause=SQLLiteral(value=False),
            )

        if bare_type in ("Timing", "timing"):
            # Timing JSON: has "event" or "repeat" field
            return SQLBinaryOp(
                operator="AND",
                left=SQLFunctionCall(
                    name="starts_with",
                    args=[
                        SQLFunctionCall(name="LTRIM", args=[resource_expr]),
                        SQLLiteral(value="{"),
                    ],
                ),
                right=SQLBinaryOp(
                    operator="OR",
                    left=SQLBinaryOp(
                        operator="IS NOT",
                        left=SQLFunctionCall(
                            name="json_extract_string",
                            args=[resource_expr, SQLLiteral(value="$.event")],
                        ),
                        right=SQLNull(),
                    ),
                    right=SQLBinaryOp(
                        operator="IS NOT",
                        left=SQLFunctionCall(
                            name="json_extract_string",
                            args=[resource_expr, SQLLiteral(value="$.repeat")],
                        ),
                        right=SQLNull(),
                    ),
                ),
            )

        # --- Strategy 3: Named profiles ---
        # Negation profiles (e.g. MedicationNotRequested) share a base FHIR
        # type with their positive counterpart (MedicationRequest).  The CQL
        # ``is`` check must distinguish them using the negation indicator
        # field (e.g. doNotPerform) recorded in the profile registry.
        registry = getattr(self.context, 'profile_registry', None)
        if registry is not None:
            negation = registry.get_negation_info(type_name)
            if negation is not None:
                base_type, neg_filter = negation
                resource_type_expr = SQLFunctionCall(
                    name="json_extract_string",
                    args=[resource_expr, SQLLiteral("$.resourceType")],
                )
                type_check = SQLBinaryOp(
                    operator="=", left=resource_type_expr, right=SQLLiteral(base_type)
                )
                if neg_filter == "doNotPerform":
                    neg_check = SQLBinaryOp(
                        operator="=",
                        left=SQLFunctionCall(
                            name="fhirpath_bool",
                            args=[resource_expr, SQLLiteral("doNotPerform")],
                        ),
                        right=SQLLiteral(True),
                    )
                elif neg_filter == "status_not_done":
                    neg_check = SQLBinaryOp(
                        operator="=",
                        left=SQLFunctionCall(
                            name="fhirpath_text",
                            args=[resource_expr, SQLLiteral("status")],
                        ),
                        right=SQLLiteral("not-done"),
                    )
                elif neg_filter == "status_cancelled":
                    neg_check = SQLBinaryOp(
                        operator="=",
                        left=SQLFunctionCall(
                            name="fhirpath_text",
                            args=[resource_expr, SQLLiteral("status")],
                        ),
                        right=SQLLiteral("cancelled"),
                    )
                else:
                    neg_check = None
                if neg_check is not None:
                    return SQLBinaryOp(operator="AND", left=type_check, right=neg_check)
                return type_check

            # Non-negation named profile: resolve to base type for
            # resourceType check below.
            resolved = registry.resolve_named_profile(type_name)
            if resolved is not None:
                type_name = resolved[0]

        # --- Strategy 3b: CQL Vocabulary abstract type (§2.1) ---
        # Vocabulary is a supertype of ValueSet and CodeSystem.
        if bare_type == "Vocabulary":
            resource_type_expr = SQLFunctionCall(
                name="json_extract_string",
                args=[resource_expr, SQLLiteral("$.resourceType")],
            )
            return SQLBinaryOp(
                operator="OR",
                left=SQLBinaryOp(
                    operator="=", left=resource_type_expr, right=SQLLiteral("ValueSet"),
                ),
                right=SQLBinaryOp(
                    operator="=", left=resource_type_expr, right=SQLLiteral("CodeSystem"),
                ),
            )

        # --- Strategy 4: FHIR resource types ---
        resource_type_expr = SQLFunctionCall(
            name="json_extract_string",
            args=[resource_expr, SQLLiteral("$.resourceType")],
        )
        return SQLBinaryOp(
            operator="=", left=resource_type_expr, right=SQLLiteral(type_name)
        )

    def _translate_named_type_specifier(self, node, boolean_context: bool = False) -> SQLExpression:
        """Handle NamedTypeSpecifier - type references like FHIR.dateTime."""
        # Type specifiers don't produce SQL, return null
        return SQLNull()

    def _translate_list_type_specifier(self, node, boolean_context: bool = False) -> SQLExpression:
        """Handle ListTypeSpecifier - list type references."""
        return SQLNull()

    def _translate_interval_type_specifier(self, node, boolean_context: bool = False) -> SQLExpression:
        """Handle IntervalTypeSpecifier - interval type references."""
        return SQLNull()

    @staticmethod
    def _is_transparent_query_wrapper(query) -> bool:
        """True when a ``Query`` contributes NOTHING but an alias binding.

        Two AST shapes wrap a definition body that is itself a query, and both
        are transparent — the value of the wrapper IS the value of its sole
        source expression:

        * the PARSER's wrapper for a ``from``-led body.  ``parse_query`` enters
          ``parse_query_source`` → ``parse_primary_expression`` → the own
          ``from`` branch, so ``define D: from ({1,2}) X return X`` arrives as
          ``Query(alias='', …)`` whose single source expression is the query
          that carries the ``return``;
        * the alias-only wrapper a user can write, ``( <query> ) X``, which
          applies no clause of its own.

        A wrapper with ANY clause of its own is not transparent: it changes the
        value (``where``/``aggregate``/``sort``/``let``/``with``) or produces a
        new one (``return``), and its source query is then an INNER query whose
        DISTINCT would leak (see ``_return_clause_is_distinct``).
        """
        from ...parser.ast_nodes import Query as _QueryAST

        if not isinstance(query, _QueryAST):
            return False
        if query.return_clause is not None or query.where is not None:
            return False
        if query.sort is not None or query.aggregate is not None:
            return False
        if query.let_clauses or query.with_clauses or query.relationships:
            return False
        return not isinstance(query.source, (list, tuple))

    def _matches_definition_root(self, root_ast, node) -> bool:
        """True when *node* is *root_ast*, or the query a transparent wrapper wraps."""
        if root_ast is node:
            return True
        if not self._is_transparent_query_wrapper(root_ast):
            return False
        return getattr(root_ast.source, "expression", None) is node

    def _is_definition_root_query(self, node) -> bool:
        """True when ``node`` IS the query that defines a definition's value.

        Two questions, both about the same thing — *is this select the one that
        materialises a define's value?* — because a define is evaluated in two
        places:

        * the CURRENT definition's root AST, which is what
          ``root_ast is node`` answered.  The parser wraps a ``from``-led
          definition body in a transparent outer query
          (``_is_transparent_query_wrapper``), so the query that actually
          carries the ``return`` clause is never identity-equal to the root AST
          and the wrapper is descended exactly ONE level, and only when it is
          transparent.  A genuinely nested query keeps the suppression.
        * the body of ANY other definition, because consumers INLINE a define's
          body instead of reading its CTE — ``Count("<query define>")``
          re-translates the body into the aggregate's source, and the CTE the
          implicit default already de-duplicated is not what the consumer sees.
          Without this half the de-duplicated LENGTH is invisible, which is
          precisely the CMS136 ``fcd9a2f3`` ``Count(…) >= 2`` shape this rule
          exists to protect (two same-day encounters must collapse to one, or
          Numerator flips to true).

        The inlined body's select is still the DEFINE's select — it materialises
        that define's value list — so the DISTINCT lands at a materialisation
        boundary either way.  What stays suppressed is the CMS56 shape: a query
        that is an OPERAND (``exists( (…) THAProcedure return … ) TotalHip with
        … )``), which is nobody's definition body.
        """
        asts = getattr(self.context, "_definition_cql_asts", None)
        if not asts:
            return False
        current_definition = getattr(self.context, "_current_definition", None)
        root_ast = asts.get(current_definition) if current_definition else None
        if self._matches_definition_root(root_ast, node):
            return True
        return any(
            self._matches_definition_root(other, node)
            for other in asts.values()
            if other is not root_ast
        )

    def _return_clause_is_distinct(self, node) -> bool:
        """True when this query's ``return`` de-duplicates its tuples.

        CQL 1.5 §Query: ``return all`` keeps duplicates, while ``return`` and
        ``return distinct`` eliminate them.  The IMPLICIT default of a plain
        ``return`` is honoured only where a DEFINE's value is produced — its own
        CTE (``SELECT DISTINCT patient_id, value``) or the select a consumer
        inlines that CTE's body into.  A query that is merely an OPERAND keeps
        the suppression: its DISTINCT would ride into scalar property
        extractions — ``intervalStart((SELECT DISTINCT …))`` over a multi-row set
        changes shape and breaks ``with … such that`` correlation (CMS56 54/58,
        QI gate 46/47).  An EXPLICIT ``return distinct`` always de-duplicates,
        even nested (CMS506 counts distinct opioid medications inside a where
        clause).

        The definition root is recognised THROUGH the parser's transparent
        wrapper (``_is_definition_root_query``), which is what makes the
        implicit default fire for a ``from``-led query define at all (FHIR4-112).
        De-duplication still lands where the define MATERIALISES — the wrapper
        contributes no select of its own, so the DISTINCT is emitted on the
        definition's body select, never on a nested query that is merely an
        operand of some larger expression.

        Single source of truth for both the single-source and multi-source
        query lowering paths.
        """
        return_clause = getattr(node, "return_clause", None)
        if return_clause is None:
            return False
        if getattr(return_clause, "explicit_distinct", False):
            return True
        if not getattr(return_clause, "distinct", False):
            return False
        return self._is_definition_root_query(node)

    def _return_clause_deduplicates(self, node) -> bool:
        """FHIR4-115: does THIS query's own ``return`` clause eliminate duplicates?

        The LOCAL question, with no root scoping. ``_return_clause_is_distinct`` answers a different
        one — *where may a DISTINCT be emitted* (a materialisation boundary, FHIR4-112) — and it is
        deliberately False for an inline query, because an inner ``SELECT DISTINCT`` is the shape
        that once cost CMS56 58/58 -> 54/58. A consumer that BUILDS the list itself can apply the
        de-duplication at its own boundary, and needs to know whether the spec asks for it.

        The parser wraps a ``from``-led query in a TRANSPARENT outer query whose sole source is the
        query carrying the ``return`` (``_is_transparent_query_wrapper``), so
        ``Count(from ({1,1,2,3,3}) D return D)`` reaches the aggregate as
        ``Query(return_clause=None) -> Query(return_clause=…)``.  Asking only the outer node
        answered "no de-duplication" for every ``from``-led spelling, which is the shape the
        corpus writes.  The wrapper's value IS its inner query's value, so the question is
        inherited through exactly one transparent wrapper — the same one-level descent
        ``_is_definition_root_query`` makes, and a wrapper with any clause of its own still
        answers for itself only.
        """
        clause = getattr(node, "return_clause", None)
        if clause is None:
            inner = self._transparent_wrapper_inner_query(node)
            if inner is None:
                return False
            return self._return_clause_deduplicates(inner)
        return bool(getattr(clause, "explicit_distinct", False) or getattr(clause, "distinct", False))

    def _transparent_wrapper_inner_query(self, node):
        """The query a transparent wrapper wraps, or None (FHIR4-115).

        ``_is_transparent_query_wrapper`` owns the definition of "transparent"; this returns the
        inner node so callers can ask questions about the query that actually carries the clauses.
        """
        if not self._is_transparent_query_wrapper(node):
            return None
        inner = getattr(getattr(node, "source", None), "expression", None)
        if inner is None or inner is node:
            return None
        return inner

    def _dedup_query_result_list(self, node, list_sql):
        """FHIR4-115: apply a de-duplicating query's ``return`` at the LIST boundary.

        THE boundary rule.  CQL 1.5.3 (Author's Guide, Queries -> Shaping): "By default, a query
        returns a list of distinct results, suppressing duplicates."  A query's RESULT is a list,
        so the de-duplication belongs to whoever builds that list — never to an inner
        ``SELECT DISTINCT`` (the CMS56 shape: ``intervalStart((SELECT DISTINCT …))`` over a
        multi-row set changes what a scalar subquery answers).

        FHIR4-112 put the rule at the two places a define's value is MATERIALISED.  A query that is
        consumed directly as a list is materialised by its CONSUMER instead — ``Count(from
        ({1,1,2,3,3}) D return D)`` — so this helper is called by each consumer that turns a query's
        rows into a list.  ``list_sql`` must already BE the list; the de-duplication is applied on
        top of it, using the CQL-equality ``"Distinct"`` macro (FHIR4-118) because ``{100 'cm',
        1 'm'}`` is ONE element: a hash would keep both.

        ``return all`` and every non-query source pass through untouched, and a statically-null list
        stays null (the macro's own ``CASE WHEN lst IS NULL THEN NULL``).
        """
        if list_sql is None:
            return None
        if not self._return_clause_deduplicates(node):
            return list_sql
        return SQLFunctionCall(name='"Distinct"', args=[list_sql])

    @staticmethod
    def _value_projection_column(select) -> Tuple[bool, Any]:
        """Detect a query source whose inner select projects a VALUE.

        CQL 1.5 §Query: the alias of a query source binds to each ELEMENT of the
        source's result.  When the source is itself a query whose ``return``
        projects a computed value — ``( (... ) C return C.id ) X`` — each row of
        the source IS that value, so ``X`` denotes the projected EXPRESSION, not
        a resource row and not a transient column name.

        Returns ``(is_value_projection, projection_expr)``.  Row-shaped
        projections (``SELECT *`` / ``<alias>.resource``) are not value
        projections: they keep row semantics (``X.<property>`` ->
        ``X.resource`` navigation).
        """
        if select is None or not getattr(select, "columns", None):
            return False, None
        first = select.columns[0]
        first_expr = first.expr if isinstance(first, SQLAlias) else first
        is_row_shape = (
            isinstance(first_expr, SQLIdentifier) and first_expr.name in ("*", "resource")
        ) or (
            isinstance(first_expr, SQLQualifiedIdentifier)
            and first_expr.parts
            and first_expr.parts[-1] == "resource"
        )
        return (not is_row_shape), first_expr

    def _bind_value_projection_alias(self, alias: str, value_expr, source_ast, row_alias: Optional[str] = None) -> None:
        """Bind a query alias to the VALUE its source projects (CQL 1.5 §Query).

        FHIR4-66/68: the alias must resolve to the projection EXPRESSION, not to
        a column named after the alias.  A name-based binding is invalidated by
        every downstream SQL rewrite that renames the projection column — the
        definition wrap relabels a list define's single column to ``value``
        (``CTEManager._wrap_definition_cte``), which turned ``where X = 'c2'``
        into ``WHERE X = 'c2'`` over a select that no longer has an ``X``
        column (``Binder Error: Referenced column "X" not found``).  Registering
        the expression keeps WHERE/RETURN/let references and property access
        (``X.coding``) correct whatever the surrounding SQL does to the column
        name, and it lets patient correlation reach the source's own FROM alias
        instead of a derived-table alias.

        A BARE column reference (``SELECT value FROM "_fn_" ...`` — the
        promoted-function scalar lookup) is NOT rebound: the column has no row
        scope of its own, so property access on it would be re-pointed at a
        non-existent ``<column>.resource``.  Such sources keep the registration
        their shape was built for.

        ``row_alias`` (WP-25): the FROM alias whose rows carry ``patient_id``
        once the source is flattened.  The alias names an ELEMENT, so
        ``<alias>.patient_id`` is never a column; the context-resource navigation
        (``Patient.gender``) in the outer WHERE or a LET is correlated through the
        row alias recorded here.  Omitted when the flatten RENAMED the inner alias
        to this one — then the alias names the row too and ``<alias>.patient_id``
        binds.
        """
        if isinstance(value_expr, SQLIdentifier):
            self.context.add_alias(alias, table_alias=alias, source_ast=source_ast)
        else:
            self.context.add_alias(alias, ast_expr=value_expr, source_ast=source_ast)
            # Mark the binding as VALUE-valued.  Consumers that coerce a bare
            # alias to the resource it iterates (``_ensure_resource_to_interval``
            # and friends) must skip a value binding: it is not a FHIR resource,
            # and extracting a property from the projected value answers NULL
            # for every patient (FHIR4-48's ``with ... such that``).
            _value_symbol = self.context.lookup_symbol(alias)
            if _value_symbol is not None:
                _value_symbol.is_value_projection = True
                if row_alias is not None:
                    _value_symbol.patient_row_alias = row_alias

    @staticmethod
    def _flattened_source_row_alias(select) -> Optional[str]:
        """The alias whose rows carry ``patient_id`` once a nested source is flattened (WP-25).

        Only the placeholder path calls this, and there the nested query's own FROM is
        the retrieve's: an aliased, patient-keyed table kept as it is, so that FROM's
        alias is the row alias and ``<row alias>.patient_id`` is the row's patient.
        None when the FROM carries no alias to name.
        """
        from_clause = getattr(select, "from_clause", None)
        if isinstance(from_clause, SQLAlias) and from_clause.alias:
            return from_clause.alias
        return None

    def _sort_tie_break(self, node: Any, result: Any) -> list[tuple[Any, str]]:
        """Final ORDER BY keys of a row-producing ``sort by`` over resource rows.

        CQL 1.5 leaves the order of equal sort keys undefined, and DuckDB's tie
        order follows the query plan: the SAME translated SQL returned the two
        MedicationRequests of CMS136 (US-Core 2025) that share an authored date
        in source order on desktop and in the other order on duckdb-wasm, so an
        order-dependent ``aggregate`` produced different intervals. Keys that
        exist in the data give every engine one answer. The first is the
        resource id (the tie-break ``_lists.py`` already uses for First/Last
        over a sorted query); the resource text follows, so the rule is total
        even when a retrieve spans resource types and two rows share an id.
        Only resource-row sources get it, and never together with DISTINCT or
        GROUP BY, where DuckDB rejects an ORDER BY on a column that is not
        projected or grouped.
        """
        sources = node.source if isinstance(node.source, list) else [node.source]
        source = sources[0] if sources else None
        expression = getattr(source, "expression", None)
        if isinstance(expression, Retrieve):
            resource_rows = True
        elif isinstance(expression, Identifier):
            meta = self.context.definition_meta.get(expression.name)
            resource_rows = bool(
                meta and meta.has_resource and meta.shape == RowShape.RESOURCE_ROWS
            )
        else:
            resource_rows = False
        if (
            not resource_rows
            or getattr(result, "distinct", False)
            or getattr(result, "group_by", None)
        ):
            return []
        from_clause = result.from_clause
        alias = getattr(from_clause, "alias", None)
        if not isinstance(from_clause, SQLAlias) or not alias:
            return []
        resource = SQLQualifiedIdentifier(parts=[alias, "resource"])
        resource_id = SQLFunctionCall(
            name="json_extract_string", args=[resource, SQLLiteral(value="$.id")]
        )
        return [
            (resource_id, "ASC NULLS LAST"),
            (SQLCast(expression=resource, target_type="VARCHAR"), "ASC NULLS LAST"),
        ]

    @staticmethod
    def _query_declared_aliases(node) -> set:
        """The aliases a query's own SOURCE and `with`/`without` clauses declare."""
        from ...parser.ast_nodes import Query as _QueryAST, QuerySource, WithClause

        sources = node.source if isinstance(node.source, list) else [node.source]
        names = {
            alias
            for source in sources
            if isinstance(source, QuerySource)
            for alias in [getattr(source, "alias", None)]
            if alias
        }
        for clause in getattr(node, "with_clauses", None) or []:
            if isinstance(clause, WithClause) and getattr(clause, "alias", None):
                names.add(clause.alias)
        return names

    def _isolate_nested_query_aliases(self, node):
        """WP-61 item 7: an inner query's aliases do not overwrite an outer query's.

        CQL scopes a query's aliases to that query. Translated in one symbol
        scope, `from [Observation] X where exists(from {1, 2} X where X = 2)`
        re-registered `X` for the inner query and the outer `X.id` then read the
        inner list element (`fhirpath_text(STRUCT(...), ...)` — a binder error).
        When an alias of THIS query is already bound by an ENCLOSING query, the
        inner alias is renamed here, in the clauses that are evaluated inside it
        (where / let / such that / return / sort / aggregate). The source
        EXPRESSIONS are left alone: they are evaluated in the enclosing scope,
        where the outer alias is the one they mean.
        """
        from ...parser.ast_nodes import Identifier, Query as _QueryAST, QuerySource, WithClause

        stack = getattr(self, "_query_alias_stack", None)
        if not stack:
            return node
        enclosing = set().union(*stack) if stack else set()
        declared = self._query_declared_aliases(node)
        colliding = {name for name in declared if name in enclosing}
        if not colliding:
            return node

        used = set(enclosing) | set(declared)
        renames = {}
        for name in sorted(colliding):
            n = 2
            while f"{name}__{n}" in used or self.context.is_alias(f"{name}__{n}"):
                n += 1
            renames[name] = f"{name}__{n}"
            used.add(f"{name}__{n}")

        import copy

        node = copy.deepcopy(node)
        sources = node.source if isinstance(node.source, list) else [node.source]
        # A `with … such that` alias is in scope ONLY inside its own `such that`
        # (CQL 1.5 §Query with). Elsewhere in the query the same name means the
        # ENCLOSING query's alias, so it must not follow the rename (AMUX-271 #4:
        # renaming it made `return O.id` reference a `with` alias no FROM table
        # ever had — `Referenced column "O__2"`).
        _with_only = {
            clause.alias
            for clause in node.with_clauses or []
            if isinstance(clause, WithClause)
        } - {source.alias for source in sources if isinstance(source, QuerySource)}
        for source in sources:
            if isinstance(source, QuerySource) and source.alias in renames:
                source.alias = renames[source.alias]
        for clause in node.with_clauses or []:
            if isinstance(clause, WithClause) and clause.alias in renames:
                clause.alias = renames[clause.alias]

        def _rename(expr, _names=renames) -> None:
            if expr is None or isinstance(expr, (str, int, float, bool)):
                return
            if isinstance(expr, (list, tuple)):
                for item in expr:
                    _rename(item, _names)
                return
            if not hasattr(expr, "__dict__"):
                return
            if isinstance(expr, _QueryAST) and expr is not node:
                # A deeper query that declares the same name shadows it completely.
                if self._query_declared_aliases(expr) & set(renames):
                    return
            if isinstance(expr, Identifier) and expr.name in _names:
                expr.name = _names[expr.name]
            for value in list(vars(expr).values()):
                _rename(value, _names)

        _outside_with = {name: new for name, new in renames.items() if name not in _with_only}
        for attr in ("where", "let_clauses", "relationships", "return_clause", "sort", "aggregate"):
            _rename(getattr(node, attr, None), _outside_with)
        # A `with [..] A such that <cond>` declares A here too: its condition is
        # evaluated inside this query and must follow the rename (PR #93 review).
        # Only `such_that` — the clause's source EXPRESSION is the enclosing scope's.
        for clause in node.with_clauses or []:
            if isinstance(clause, WithClause):
                _rename(getattr(clause, "such_that", None))
        return node

    def _translate_query(self, node, usage: ExprUsage = ExprUsage.LIST) -> SQLExpression:
        """Entry point: alias isolation (WP-61 item 7) around the query lowering."""
        node = self._isolate_nested_query_aliases(node)
        stack = self.__dict__.setdefault("_query_alias_stack", [])
        stack.append(self._query_declared_aliases(node))
        try:
            return self._translate_query_body(node, usage)
        finally:
            stack.pop()

    def _translate_query_body(self, node, usage: ExprUsage = ExprUsage.LIST) -> SQLExpression:
        """
        Handle CQL Query expressions:
        - [Condition: "Diabetes"] D where D.status = 'confirmed'
        - [Encounter] E with [Condition] C such that C.subject = E.subject
        """
        # For backward compatibility with old callers
        if isinstance(usage, bool):
            usage = ExprUsage.BOOLEAN if usage else ExprUsage.LIST

        # FHIR4-111 item 1: a BARE filtered navigation is ONE navigation.
        #
        # FHIR4-107 fused the PROPERTY tails (`Patient.extension.where(url = '…').value`),
        # which are lowered by the property translator. A define whose whole body IS the
        # query (`define X: Patient.extension.where(url = '…')`) arrives here instead, and
        # the step-by-step lowering made the criterion a bare SQL column
        # (`Binder Error: Referenced column "url" not found`) — or, with an alias, applied
        # the filter to the FIRST element and answered the whole collection. The value is
        # the LIST of matching elements, so the list-returning `fhirpath` form is used and
        # the caller keeps whatever it does with a list.
        _filtered_navigation = self._filtered_navigation_list(node)
        if _filtered_navigation is not None:
            return _filtered_navigation

        # Handle multi-source queries (source is a list)
        _multi_source_done = False  # set True when multi-source handler builds the full result
        _multi_source_info = []  # (alias, from_sql) tuples for aggregate handler
        if isinstance(node.source, list):
            # For multi-source queries, translate each source and cross-join
            # This is a simplification - proper handling needs correlated subqueries
            if len(node.source) == 1:
                # Check if single source is a known alias (e.g., from WITH clause
                # or fluent function inlining).  Extract the source expression node
                # to avoid premature translation that would produce FROM alias.
                _src0 = node.source[0]
                _src0_expr = _src0.expression if isinstance(_src0, QuerySource) else _src0
                _src0_name = getattr(_src0_expr, 'name', None)
                _src0_alias = getattr(_src0, 'alias', None) if isinstance(_src0, QuerySource) else getattr(_src0, 'alias', None)

                # Detect if source is a known alias.  This covers two cases:
                # 1. Identifier("InpatientEncounter") — direct alias reference
                # 2. ParameterPlaceholder with sql_expr referencing an alias
                #    (from fluent function inlining)
                _src0_is_alias = False
                _src0_alias_name = None  # the actual alias name in context
                if (
                    _src0_name
                    and isinstance(_src0_expr, Identifier)
                    and not getattr(_src0_expr, 'retrieve', None)
                    and self.context.is_alias(_src0_name)
                ):
                    _src0_is_alias = True
                    _src0_alias_name = _src0_name
                elif isinstance(_src0_expr, ParameterPlaceholder):
                    # ParameterPlaceholder comes from fluent function inlining.
                    # Only take the alias path when the sql_expr is a direct
                    # resource reference like SQLQualifiedIdentifier(["X", "resource"])
                    # or a plain SQLIdentifier.  List-typed params (e.g., fhirpath
                    # calls returning arrays) must go through the normal FROM path.
                    # Lambda parameters (_lt_*) are scalar JSON values inside
                    # list_transform — they are NOT table/CTE references and must
                    # NOT be routed through the alias path (which would append
                    # ".resource" via _translate_query_on_alias).
                    _pp_base = self._extract_pp_base(_src0_expr.sql_expr)
                    if _pp_base:
                        _src0_alias_name = _pp_base
                        _src0_is_alias = True

                if _src0_is_alias and _src0_alias_name:
                    # Source is a known alias — don't create FROM clause.
                    return self._translate_query_on_alias(
                        node, _src0_alias_name, _src0_alias,
                    )

                # ── Backbone array on definition reference ──────────────
                # CQL: "Definition".backboneArray Alias where ... return ...
                # The property accesses a multi-valued BackboneElement on a
                # CTE.  We must UNNEST the array so each element is iterable.
                _bb_done = self._try_backbone_array_on_definition(
                    _src0_expr, _src0_alias, node, usage,
                )
                if _bb_done is not None:
                    return _bb_done

                source_expr = self.translate(_src0_expr, usage=ExprUsage.LIST)
                source_expr = self._preserve_quantity_literals_in_array(
                    source_expr,
                    _src0_expr,
                )
                alias = _src0_alias
                # QA-014/QA-017: List literals used as query sources need
                # unnesting AND proper alias binding so WHERE/RETURN can
                # reference the iteration variable (e.g., ``from {1,2,3} X
                # where X > 1``).  Wrap in a SELECT so the alias becomes a
                # column name that downstream clauses can reference.
                if isinstance(source_expr, SQLArray) and alias:
                    _unnest_call = SQLFunctionCall(name="unnest", args=[source_expr])
                    _inner = SQLSelect(columns=[SQLAlias(expr=_unnest_call, alias=alias)])
                    source_expr = SQLSelect(
                        columns=[SQLIdentifier(name=alias)],
                        from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_list"),
                    )
                    self.context.add_alias(alias, table_alias=alias, source_ast=_src0_expr)
                elif (
                    alias
                    and isinstance(_src0_expr, ListExpression)
                    and isinstance(source_expr, SQLSubquery)
                    and isinstance(source_expr.query, SQLSelect)
                    and source_expr.query.columns
                    and _src_list_projection_is_list_valued(source_expr)
                ):
                    # Iteration 12 (f1/f8): `{ <query> }` list-selector source —
                    # the selector lowers to a scalar LIST subquery (iteration
                    # 10 QA-017). UNNEST it like an array source so the alias
                    # iterates the query's result elements.
                    _unnest_call = SQLFunctionCall(name="unnest", args=[source_expr])
                    _inner = SQLSelect(columns=[SQLAlias(expr=_unnest_call, alias=alias)])
                    source_expr = SQLSelect(
                        columns=[SQLIdentifier(name=alias)],
                        from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_list"),
                    )
                    self.context.add_alias(alias, table_alias=alias, source_ast=_src0_expr)
                elif (
                    alias
                    and isinstance(source_expr, SQLFunctionCall)
                    and source_expr.name.lower() in ("cqlchildren", "cqldescendants")
                ):
                    # Children()/Descendants() sources list structural items;
                    # UNNEST them so WHERE/RETURN iterate one item per row
                    # under the alias (CQL §22.9/§22.10).
                    _unnest_call = SQLFunctionCall(name="unnest", args=[source_expr])
                    _inner = SQLSelect(columns=[SQLAlias(expr=_unnest_call, alias=alias)])
                    source_expr = SQLSelect(
                        columns=[SQLIdentifier(name=alias)],
                        from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_list"),
                    )
                    self.context.add_alias(alias, table_alias=alias, source_ast=_src0_expr)
                elif (
                    alias
                    and isinstance(_src0_expr, Query)
                    and isinstance(source_expr, SQLSubquery)
                    and isinstance(source_expr.query, SQLSelect)
                    and source_expr.query.columns
                    and isinstance(source_expr.query.from_clause, SQLAlias)
                    and source_expr.query.from_clause.alias
                ):
                    # Nested query source (CQL 1.5 §Query: the query source may
                    # be any expression; the alias binds to each element of its
                    # result).  Preserve the inner query's projection — one row
                    # per element under the alias — instead of flattening the
                    # source to its underlying CTE (which discarded the inner
                    # return expression).  patient_id is carried through so
                    # per-patient correlation keeps working.
                    _inner_sel = source_expr.query
                    _first_col = _inner_sel.columns[0]
                    _first_expr = (
                        _first_col.expr if isinstance(_first_col, SQLAlias) else _first_col
                    )
                    source_expr = SQLSelect(
                        columns=[
                            SQLAlias(expr=_first_expr, alias=alias),
                        ],
                        from_clause=_inner_sel.from_clause,
                        where=_inner_sel.where,
                        joins=_inner_sel.joins,
                        group_by=_inner_sel.group_by,
                        having=_inner_sel.having,
                        order_by=_inner_sel.order_by,
                        limit=_inner_sel.limit,
                        distinct=_inner_sel.distinct,
                    )
                    # A nested query that projects a VALUE binds the alias to
                    # that value (FHIR4-66/68); row-shaped sources keep row
                    # semantics.
                    _vp_is_value, _vp_expr = self._value_projection_column(_inner_sel)
                    if _vp_is_value:
                        self._bind_value_projection_alias(alias, _vp_expr, _src0_expr)
                    else:
                        self.context.add_alias(alias, table_alias=alias, source_ast=_src0_expr)
                elif isinstance(source_expr, SQLArray):
                    source_expr = SQLFunctionCall(name="unnest", args=[source_expr])
            else:
                # Multiple sources: CQL ``from A a, B b where cond return a``
                # Sources are plain QuerySource(alias, expression) nodes.
                # The outer from-query node carries the where/return/let clauses.
                from ...parser.ast_nodes import (
                    QuerySource as _QS,
                    Query as _CQLQuery,
                    WhereClause as _WC,
                    ListExpression as _ListExpr,
                )

                def _unwrap_source(src):
                    """Extract (alias, expression_node) from a source.

                    Handles both:
                    - Plain QuerySource(alias, Identifier/Retrieve)
                    - Legacy QuerySource('', Query(source=QS(alias, expr)))
                    """
                    if isinstance(src, _QS):
                        inner = src.expression
                        if isinstance(inner, _CQLQuery):
                            # Legacy wrapped format
                            qs = inner.source
                            if isinstance(qs, list) and len(qs) == 1:
                                qs = qs[0]
                            if isinstance(qs, _QS):
                                return qs.alias, qs.expression
                            return getattr(src, 'alias', None), qs
                        return src.alias, inner
                    return getattr(src, 'alias', None), src

                # --- 1. Translate the primary source (source[0]) ---
                alias, _pi_expr = _unwrap_source(node.source[0])
                # WP-20/WP-34/WP-36: see the single-source branch.
                _pi_expr = self._list_cast_source(_pi_expr, inline=True) or _pi_expr

                # Translate definition reference as CTE FROM clause
                if isinstance(_pi_expr, Identifier) and _pi_expr.name in self.context._definition_names:
                    cte_name = _pi_expr.name
                    source_expr = SQLSelect(
                        columns=[SQLIdentifier(name="*")],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=cte_name, quoted=True),
                            alias=alias,
                        ),
                    )
                    self.context.add_alias(alias, table_alias=alias, cte_name=cte_name)
                else:
                    # LIST, not SCALAR: a FROM source iterates rows. SCALAR
                    # lowers define references (incl. library-qualified ones
                    # like VTE."Qualifying Encounter" Q) to a LIMIT-1
                    # correlated subquery whose correlation alias is the
                    # alias UNDER DEFINITION here — self-referential SQL
                    # (CMS-DEF-01A). LIST emits SELECT * FROM "CTE".
                    source_expr = self.translate(_pi_expr, usage=ExprUsage.LIST)
                    source_expr = self._preserve_quantity_literals_in_array(
                        source_expr,
                        _pi_expr,
                    )
                    # List literals / array expressions must be unnested for FROM clause
                    if isinstance(source_expr, SQLArray) or (
                        isinstance(source_expr, SQLFunctionCall)
                        and _is_list_returning_sql(source_expr)
                    ):
                        source_expr = SQLFunctionCall(name="unnest", args=[source_expr])
                    if alias:
                        self.context.add_alias(alias, table_alias=alias, source_ast=_pi_expr)

                # FHIR4-96: a source that contributes ELEMENTS (a list literal, a list-valued
                # expression, or a stored-list define) binds its alias to each element, so the
                # FROM item must expose the alias as a COLUMN. `_list_sources` carries that
                # decision — and only that decision — for the correlation/projection rules
                # below; everything else keeps the row shape it had.
                _list_sources: set[str] = set()
                # Element sources whose derived item ALSO exposes the patient key column —
                # a per-patient stored-list define (`SELECT unnest(...) AS A, __src.patient_id`).
                # A list LITERAL is in `_list_sources` but NOT here: it has no patient to belong
                # to, so correlating it would be meaningless.
                _list_sources_with_patient_key: set[str] = set()
                _from_items: dict[str, SQLAlias] = {}

                def _register_element_source(src_expr, src_alias):
                    registered = _element_source_item(
                        src_expr, src_alias, self.context.definition_meta
                    )
                    if registered is None:
                        return
                    item, has_patient_key = registered
                    _list_sources.add(src_alias)
                    _from_items[src_alias] = item
                    if has_patient_key:
                        _list_sources_with_patient_key.add(src_alias)
                    # The alias IS the element column: reference it bare, never
                    # `<alias>.resource` / `<alias>.value` (a row column the element
                    # does not have).
                    self.context.add_alias(
                        src_alias,
                        table_alias=src_alias,
                        ast_expr=SQLIdentifier(name=src_alias),
                    )

                if alias:
                    _register_element_source(source_expr, alias)

                # --- 2. Build a single EXISTS with all secondary sources ---
                # Only the LAST source carries WHERE/RETURN/LET; intermediate
                # sources are plain alias+definition wrappers.  Put all secondary
                # sources in one EXISTS using CROSS JOINs so every alias is
                # visible to the WHERE clause.
                _multi_return_alias = None
                _multi_return_ast = None  # Non-alias return expression AST node
                _sec_infos: list = []  # (alias, from_sql, cte_name, ast_expr)

                for _sec in node.source[1:]:
                    _sec_alias, _sec_expr_node = _unwrap_source(_sec)
                    # WP-20/WP-34/WP-36: see the single-source branch.
                    _sec_expr_node = self._list_cast_source(_sec_expr_node, inline=True) or _sec_expr_node

                    # Build FROM expression for this secondary source
                    if isinstance(_sec_expr_node, Identifier) and _sec_expr_node.name in self.context._definition_names:
                        _sec_from_sql = SQLSubquery(query=SQLSelect(
                            columns=[SQLIdentifier(name="*")],
                            from_clause=SQLIdentifier(name=_sec_expr_node.name, quoted=True),
                        ))
                        _sec_cte_name = _sec_expr_node.name
                    else:
                        _sec_from_sql = self.translate(_sec_expr_node, usage=ExprUsage.LIST)
                        _sec_from_sql = self._preserve_quantity_literals_in_array(
                            _sec_from_sql,
                            _sec_expr_node,
                        )
                        _sec_cte_name = None
                        # List literals / array expressions must be unnested for FROM clause
                        if isinstance(_sec_from_sql, SQLArray) or (
                            isinstance(_sec_from_sql, SQLFunctionCall)
                            and _is_list_returning_sql(_sec_from_sql)
                        ):
                            _sec_from_sql = SQLFunctionCall(name="unnest", args=[_sec_from_sql])

                    _sec_infos.append((_sec_alias, _sec_from_sql, _sec_cte_name, _sec_expr_node))
                    if _sec_alias:
                        _register_element_source(_sec_from_sql, _sec_alias)

                # Save multi-source info for aggregate handler
                _multi_source_info.append((alias, source_expr))
                for _sa, _sf, _, _ in _sec_infos:
                    _multi_source_info.append((_sa, _sf))

                # Capture RETURN expression from the outer from-query node
                if node.return_clause:
                    _ret_expr = (
                        node.return_clause.expression
                        if hasattr(node.return_clause, 'expression')
                        else node.return_clause
                    )
                    if isinstance(_ret_expr, Identifier):
                        _multi_return_alias = _ret_expr.name
                    else:
                        _multi_return_ast = _ret_expr

                if _sec_infos:
                    # Build subquery: push scope, register ALL secondary
                    # aliases, translate LET + WHERE + RETURN, then pop scope.
                    self.context.push_scope()
                    _saved_ra = self.context.resource_alias
                    _multi_return_sql = None
                    _multi_return_alias_is_let = False
                    try:
                        for _sa, _, _scn, _ in _sec_infos:
                            if _sa in _list_sources:
                                # FHIR4-96: an element source's alias is the element column
                                # itself; registering it as a CTE row would make `<alias>`
                                # read `<alias>.value` / `<alias>.resource`.
                                self.context.add_alias(
                                    _sa,
                                    table_alias=_sa,
                                    ast_expr=SQLIdentifier(name=_sa),
                                )
                                continue
                            self.context.add_alias(
                                _sa, table_alias=_sa, cte_name=_scn,
                            )
                        # Set resource_alias to last secondary (owns WHERE)
                        self.context.resource_alias = _sec_infos[-1][0]

                        # Translate LET clauses from the outer from-query node
                        if node.let_clauses:
                            for _lc in node.let_clauses:
                                _is_coll = isinstance(_lc.expression, (Query, Retrieve))
                                if _is_coll:
                                    self.context._let_clause_collection = True
                                try:
                                    _let_sql = self.translate(_lc.expression, usage=ExprUsage.SCALAR)
                                finally:
                                    if _is_coll:
                                        self.context._let_clause_collection = False
                                if _is_coll:
                                    _let_sql = _wrap_as_json_array_agg(_let_sql)
                                self.context.let_variables[_lc.alias] = _let_sql

                        # Translate WHERE condition from the outer from-query node
                        _sec_where_sql = None
                        if node.where:
                            _where_node = node.where
                            _where_expr = (
                                _where_node.expression
                                if isinstance(_where_node, _WC)
                                else _where_node
                            )
                            _sec_where_sql = _demote_audit_struct_to_bool(self.translate(_where_expr, usage=ExprUsage.BOOLEAN))

                        # Translate computed RETURN expression (inside scope where all aliases + let vars are visible)
                        if _multi_return_ast is not None:
                            _multi_return_sql = self.translate(_multi_return_ast, usage=ExprUsage.SCALAR)
                        elif _multi_return_alias is not None and _multi_return_alias in self.context.let_variables:
                            # Return references a LET variable — use its translated SQL directly
                            _multi_return_sql = self.context.let_variables[_multi_return_alias]
                            _multi_return_alias_is_let = True
                    finally:
                        self.context.resource_alias = _saved_ra
                        self.context.pop_scope()

                    # Build FROM clause: first secondary, then CROSS JOINs
                    _outer_alias = alias or self.context.resource_alias or "_pt"
                    _first_alias, _first_from, _, _ = _sec_infos[0]
                    _from_clause = _from_items.get(
                        _first_alias, SQLAlias(expr=_first_from, alias=_first_alias)
                    )
                    _joins: list = []
                    for _sa, _sf, _, _ in _sec_infos[1:]:
                        _joins.append(SQLJoin(
                            join_type="CROSS JOIN",
                            table=_from_items.get(_sa, SQLAlias(expr=_sf, alias=_sa)),
                            on_condition=None,
                        ))

                    # Patient-id correlations — never for a source WITHOUT a patient key
                    # (FHIR4-98, FHIR4-96, WP-35). `<alias>.patient_id` is a ROW column reference:
                    # a list source's alias names the unnested ELEMENT, so the predicate can only
                    # bind when the element item ALSO carries the key column — i.e. when the source
                    # is a per-patient stored-list DEFINE (`_element_source_item` keeps
                    # `__src.patient_id` for exactly that reason). A list LITERAL has no patient to
                    # belong to and gets no predicate.
                    #
                    # WP-35: EVERY key-carrying source is tied to the FIRST such source. A
                    # multi-source query over two per-patient lists with no tie between them is a
                    # CROSS-PATIENT LEAK — `from "G" Y, "Ids" Z return Y` (navigation define x
                    # element-rows define) answered every name of every patient. The parent commit
                    # had this tie (`Z.patient_id = Y.patient_id`); FHIR4-96 dropped it when the
                    # primary list source started lowering through an element item (whose alias
                    # then looked like a pure element), and FHIR4-92 turned the loud symptom into
                    # a silent wrong answer. The rows x rows shape is unchanged: the first key
                    # source is the primary there, so the emitted predicates are byte-identical.
                    _source_asts = [(alias, _pi_expr)] + [
                        (info[0], info[3]) for info in _sec_infos
                    ]

                    def _source_has_patient_key(source_alias, ast):
                        if not source_alias:
                            return False
                        if source_alias in _list_sources:
                            return source_alias in _list_sources_with_patient_key
                        return not isinstance(ast, _ListExpr)

                    _all_list_sources = bool(alias) and all(
                        source_alias in _list_sources
                        for source_alias in [alias] + [info[0] for info in _sec_infos]
                    )
                    # The alias that supplies patient_id: the first ROWS-shaped source. None
                    # when every source contributes elements, in which case the select is
                    # patient-independent and nothing may be correlated to `<list>.patient_id`.
                    _row_party = next(
                        (
                            source_alias
                            for source_alias in [alias] + [info[0] for info in _sec_infos]
                            if source_alias and source_alias not in _list_sources
                        ),
                        None,
                    )
                    # WP-35: the correlation ANCHOR — the first source that actually exposes a
                    # `patient_id` column, whether it is a rows source or a per-patient list
                    # source. None when no source belongs to a patient at all.
                    _key_aliases = [
                        source_alias
                        for source_alias, source_ast in _source_asts
                        if _source_has_patient_key(source_alias, source_ast)
                    ]
                    _patient_key_party = _key_aliases[0] if _key_aliases else None
                    _aggregate_over_list_primary = (
                        _source_contributes_a_list(
                            source_expr,
                            _pi_expr,
                            self.context.definition_meta,
                            context=self.context,
                        )
                        and getattr(node, "aggregate", None) is not None
                    )
                    _conds: list = []
                    if _sec_where_sql and not (
                        isinstance(_sec_where_sql, SQLLiteral) and _sec_where_sql.value is True
                    ):
                        _conds.append(_sec_where_sql)
                    if not _aggregate_over_list_primary:
                        for _sa, _sa_ast in _source_asts[1:]:
                            if not _source_has_patient_key(_sa, _sa_ast):
                                continue
                            if _sa == _patient_key_party:
                                continue
                            _conds.append(SQLBinaryOp(
                                left=SQLQualifiedIdentifier(parts=[_sa, "patient_id"]),
                                operator="=",
                                right=SQLQualifiedIdentifier(
                                    parts=[_patient_key_party, "patient_id"]
                                ),
                            ))
                    if _conds:
                        _full_cond = _conds[0]
                        for _c in _conds[1:]:
                            _full_cond = SQLBinaryOp(left=_full_cond, operator="AND", right=_c)
                    else:
                        _full_cond = None

                    if _multi_return_sql is not None or _multi_return_alias is not None:
                        # Computed or alias return: CROSS JOIN all sources and project the return expression
                        # Build: SELECT primary.patient_id, <return_expr> AS resource|value
                        #        FROM primary CROSS JOIN sec1 CROSS JOIN sec2 ...
                        #        WHERE conditions
                        # Preserve the source column kind for alias returns so
                        # scalar set/query results stay addressable as `value`.
                        _multi_return_output_alias = "resource"
                        if _multi_return_alias_is_let:
                            _multi_return_output_alias = "value"
                        elif _multi_return_ast is not None and not isinstance(_multi_return_ast, TupleExpression):
                            _multi_return_output_alias = "value"
                        if _multi_return_sql is None:
                            # Alias return (e.g., `return GlucoseTest`): project that alias's correct column
                            # Determine if the alias's CTE uses 'resource' or 'value' column
                            if _multi_return_alias in _list_sources:
                                # FHIR4-96: an ELEMENT source's alias IS the element column;
                                # `<alias>.resource` / `<alias>.value` are row columns the
                                # element does not have.
                                _multi_return_sql = SQLIdentifier(name=_multi_return_alias)
                                _multi_return_output_alias = "value"
                            else:
                                _ret_col = "resource"
                                # Check primary source first
                                if _multi_return_alias == alias and isinstance(_pi_expr, Identifier) and _pi_expr.name in self.context._definition_names:
                                    _ret_col = self._get_definition_value_column(_pi_expr.name)
                                else:
                                    # Check secondary sources
                                    for _sa, _, _scn, _ in _sec_infos:
                                        if _sa == _multi_return_alias and _scn:
                                            _ret_col = self._get_definition_value_column(_scn)
                                            break
                                _multi_return_sql = SQLQualifiedIdentifier(parts=[_multi_return_alias, _ret_col])
                                _multi_return_output_alias = _ret_col

                        _prim_from = _from_items.get(alias) or (
                            source_expr.from_clause if isinstance(source_expr, SQLSelect) else (
                                SQLAlias(expr=source_expr, alias=alias) if alias else source_expr
                            )
                        )
                        _prim_where = None if alias in _from_items else (
                            source_expr.where if isinstance(source_expr, SQLSelect) else None
                        )
                        _prim_joins = None if alias in _from_items else (
                            source_expr.joins if isinstance(source_expr, SQLSelect) else None
                        )

                        # Add primary→secondary CROSS JOINs
                        _all_joins = list(_prim_joins or [])
                        _first_join = SQLJoin(
                            join_type="CROSS JOIN",
                            table=_from_clause,
                            on_condition=None,
                        )
                        _all_joins.append(_first_join)
                        _all_joins.extend(_joins)

                        # Combine primary WHERE with secondary conditions
                        if _prim_where and _full_cond:
                            _full_cond = SQLBinaryOp(left=_prim_where, operator="AND", right=_full_cond)
                        elif _prim_where:
                            _full_cond = _prim_where

                        _columns = [
                            SQLAlias(
                                expr=SQLCast(expression=_multi_return_sql, target_type="VARCHAR"),
                                alias=_multi_return_output_alias,
                            ),
                        ]
                        # FHIR4-96: patient_id comes from a ROW source. A list source has no
                        # such column, so a list primary takes it from the first rows-sourced
                        # peer; when EVERY source is a list the select is patient-independent
                        # and CTEManager cross-joins _patients for it.
                        # WP-35: ... unless the list source is a PER-PATIENT one, whose element
                        # item does carry the key; then it is a legitimate key party (and it is
                        # the anchor the other sources are tied to).
                        _patient_id_alias = _outer_alias
                        if _patient_id_alias in _list_sources:
                            _patient_id_alias = _row_party or _patient_key_party
                        if _patient_id_alias is not None:
                            _columns.insert(0, SQLQualifiedIdentifier(parts=[_patient_id_alias, "patient_id"]))

                        source_expr = SQLSelect(
                            columns=_columns,
                            from_clause=_prim_from,
                            where=_full_cond,
                            joins=_all_joins if _all_joins else None,
                            # FHIR4-48: CQL 1.5 §Query — `return` (without
                            # `all`) ELIMINATES DUPLICATE TUPLE RESULTS. A
                            # multi-source query yields one tuple per CROSS
                            # JOIN combination, so `from E Encounter48Hours,
                            # [Obs: Creatinine] Test ... return Encounter48Hours`
                            # produced ONE ROW PER TEST for the same encounter.
                            # Downstream that made the definition (and every
                            # promoted function CTE derived from it) non-unique
                            # on (patient_id, resource), so CMS832's
                            # `(SELECT value FROM "fn" WHERE patient_id AND
                            # _row_key)` lookups returned several rows and the
                            # measure raised DuckDB's default
                            # scalar-subquery error. `return all` and queries
                            # with no return clause are untouched, and the
                            # implicit default stays ROOT-scoped (a nested
                            # DISTINCT leaks into scalar property extractions).
                            distinct=self._return_clause_is_distinct(node),
                        )
                    elif _all_list_sources:
                        # No return clause + all list-literal sources: return
                        # cross-product as JSON tuples (CQL R1.5 §10.2 — Multi-
                        # source queries return Tuple rows when no return is
                        # specified).
                        # Build:
                        #   (SELECT list(t.v) FROM (
                        #     SELECT json_object('A', CAST(A AS VARCHAR), ...) AS v
                        #     FROM (SELECT unnest AS A FROM unnest([2,3])) _t0
                        #     CROSS JOIN (SELECT unnest AS B FROM unnest([5,6])) _t1
                        #     ORDER BY A, B
                        #   ) t)
                        # Each unnest source is exposed as a subquery whose ELEMENT column
                        # carries the CQL alias name (FHIR4-96: the element source item
                        # already does this; the literal wrap below is the same shape).
                        # ORDER BY ensures deterministic cross-product ordering.
                        _json_obj_args: list = []
                        _all_aliases = [alias] + [si[0] for si in _sec_infos]
                        for _a in _all_aliases:
                            _json_obj_args.append(SQLLiteral(value=_a))
                            _json_obj_args.append(SQLCast(
                                expression=SQLIdentifier(name=_a),
                                target_type="VARCHAR",
                            ))
                        _tuple_expr = SQLFunctionCall(
                            name="json_object", args=_json_obj_args,
                        )
                        # Wrap primary unnest: SELECT unnest AS <alias> FROM unnest(...)
                        _prim_inner = source_expr.from_clause if isinstance(source_expr, SQLSelect) else source_expr
                        _prim_wrapped = SQLSubquery(query=SQLSelect(
                            columns=[SQLAlias(
                                expr=SQLIdentifier(name="unnest"),
                                alias=alias,
                            )],
                            from_clause=_prim_inner,
                        ))
                        _prim_from_t = _from_items.get(alias) or SQLAlias(
                            expr=_prim_wrapped, alias="_t0"
                        )
                        # Wrap each secondary unnest similarly
                        _all_joins_t: list = []
                        for _idx, (_sa, _sf, _, _) in enumerate(_sec_infos):
                            _sec_wrapped = SQLSubquery(query=SQLSelect(
                                columns=[SQLAlias(
                                    expr=SQLIdentifier(name="unnest"),
                                    alias=_sa,
                                )],
                                from_clause=_sf,
                            ))
                            _all_joins_t.append(SQLJoin(
                                join_type="CROSS JOIN",
                                table=_from_items.get(_sa) or SQLAlias(
                                    expr=_sec_wrapped, alias=f"_t{_idx + 1}"
                                ),
                                on_condition=None,
                            ))
                        # Inner SELECT: rows with tuple JSON, ordered by aliases
                        _order_by = [(SQLIdentifier(name=_a), "ASC") for _a in _all_aliases]
                        _inner_select = SQLSelect(
                            columns=[SQLAlias(expr=_tuple_expr, alias="v")],
                            from_clause=_prim_from_t,
                            where=_full_cond,
                            joins=_all_joins_t if _all_joins_t else None,
                            order_by=_order_by,
                        )
                        # Outer SELECT: aggregate into list
                        _list_expr = SQLFunctionCall(
                            name="list",
                            args=[SQLQualifiedIdentifier(parts=["t", "v"])],
                        )
                        source_expr = SQLSubquery(query=SQLSelect(
                            columns=[_list_expr],
                            from_clause=SQLAlias(
                                expr=SQLSubquery(query=_inner_select),
                                alias="t",
                            ),
                        ))
                    else:
                        # No return clause + resource sources: use EXISTS pattern. An AGGREGATE
                        # query is the exception (FHIR4-98): the fold cross-joins the sources
                        # itself, so there is no primary ROW for an EXISTS to filter — and for a
                        # LIST primary the wrapper is not merely useless, it is damage: the
                        # wrapper's WHERE is pushed into the primary's derived subquery IN PLACE,
                        # and that subquery is the SAME object the fold holds in
                        # `_multi_source_info`, so the fold stops recognising a plain definition
                        # table and binder-fails (`Subquery returns 2 columns`).
                        if not _aggregate_over_list_primary:
                            _exists_sub = SQLSubquery(query=SQLSelect(
                                columns=[SQLLiteral(value=1)],
                                from_clause=_from_clause,
                                where=_full_cond,
                                joins=_joins if _joins else None,
                            ))
                            _exists_expr = SQLExists(subquery=_exists_sub)

                            if isinstance(source_expr, SQLSelect):
                                source_expr = SQLSelect(
                                    columns=source_expr.columns,
                                    from_clause=source_expr.from_clause,
                                    where=(
                                        SQLBinaryOp(left=source_expr.where, operator="AND", right=_exists_expr)
                                        if source_expr.where else _exists_expr
                                    ),
                                    joins=source_expr.joins,
                                )
                            else:
                                source_expr = SQLSelect(
                                    columns=[SQLIdentifier(name="*")],
                                    from_clause=SQLAlias(expr=source_expr, alias=alias) if alias else source_expr,
                                    where=_exists_expr,
                                )
                _multi_source_done = True
        else:
            # Single source
            # FIX #2: Check if source is a direct definition reference before translating
            # This prevents track_cte_reference from being called too early with SCALAR usage,
            # which would return j1.resource instead of the CTE name

            source_node = node.source

            # Handle QuerySource by checking its expression
            if isinstance(source_node, QuerySource):
                source_expr_node = source_node.expression
                source_alias = source_node.alias
            else:
                source_expr_node = source_node
                source_alias = getattr(source_node, 'alias', None)

            # WP-20/WP-34: a conforming `X as List<T>` IS `X` — on a list-typed
            # define reference, and on an inline navigation the schema types as a
            # list. As a QUERY SOURCE the cast must take the bare source's own
            # element iteration. Lowered to its list VALUE (a one-row lookup) the
            # query reads one row per patient instead of the elements, and
            # `Count(from ("G" as List<String>) Y return Y)` answers 1 for everyone.
            # Lowered to the inline cast's own SQL (`from_json(fhirpath(…))`, a shape
            # the return path does not know as a list source) a `where` was dropped
            # silently (WP-36). A non-conforming cast becomes a typed-null source; a
            # strict `cast` is left alone because it has to raise.
            source_expr_node = self._list_cast_source(source_expr_node, inline=True) or source_expr_node

            source_name = getattr(source_expr_node, 'name', None)

            # Check if this is a direct reference to a named definition (not a retrieve).
            # Use _definition_names (pre-registered before translation starts) rather than
            # context.definitions (populated incrementally as each definition is translated),
            # so forward references and same-pass references are both handled correctly.
            is_definition_ref = (
                source_name and
                isinstance(source_expr_node, Identifier) and
                not getattr(source_expr_node, 'retrieve', None) and
                hasattr(self.context, '_definition_names') and
                source_name in self.context._definition_names
            )

            if is_definition_ref:
                # Use CTE identifier directly - don't call translate() with SCALAR usage
                # which would trigger track_cte_reference and return j1.resource
                source_expr = SQLIdentifier(name=source_name, quoted=True)
                alias = source_alias
            elif (
                source_name
                and isinstance(source_expr_node, Identifier)
                and not getattr(source_expr_node, 'retrieve', None)
                and self.context.is_alias(source_name)
            ):
                # Source is a known query alias — use the shared helper
                return self._translate_query_on_alias(
                    node, source_name, source_alias,
                )
            elif isinstance(source_expr_node, ParameterPlaceholder):
                # ParameterPlaceholder from fluent function inlining.
                # Only take the alias path for direct resource references.
                # Lambda parameters (_lt_*) are scalar JSON values inside
                # list_transform — they must NOT be treated as table/CTE refs.
                _pp_base = self._extract_pp_base(source_expr_node.sql_expr)
                if _pp_base:
                    return self._translate_query_on_alias(
                        node, _pp_base, source_alias,
                    )
                # Fluent receiver demoted to a scalar LIMIT-1 subquery over a
                # RESOURCE_ROWS definition CTE (the receiver is translated as
                # a scalar function argument). A fluent function applies
                # ELEMENTWISE over a list receiver, so as a QUERY SOURCE the
                # alias must iterate the receiver's ROWS: rehydrate to
                # `FROM "<CTE>" AS <alias>` (CMS136 "Encounter 31 to 300
                # Days..." — the demotion projects only `resource`, so the
                # wrapper's `patient_id` projection and downstream
                # `<alias>.patient_id` correlations dangled).
                _pp_demoted = _demoted_rows_source_cte(source_expr_node.sql_expr)
                if _pp_demoted and source_alias:
                    source_expr = SQLSelect(
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name=_pp_demoted, quoted=True),
                            alias=source_alias,
                        ),
                    )
                    self.context.add_alias(
                        source_alias, table_alias=source_alias, source_ast=source_expr_node
                    )
                    alias = source_alias
                else:
                    source_expr = self.translate(source_expr_node, usage=ExprUsage.LIST)
                    source_expr = self._preserve_quantity_literals_in_array(
                        source_expr,
                        source_expr_node,
                    )
                    alias = source_alias
                    # FHIR4-60: the inlined argument lowered to a one-row
                    # scalar LIST projection instead of a row/table source
                    # (FHIRCommon.verified's `conditions C where ...` body over
                    # a fluent-call argument). Iterate its ELEMENTS, exactly as
                    # the list-literal / nested-query / Children() sources do.
                    if self._should_iterate_list_source(node, source_expr, alias):
                        return self._translate_query_over_list_source(
                            node, source_expr, alias, usage, source_expr_node,
                        )
            else:
                # Check for backbone array property on a definition
                _bb_done = self._try_backbone_array_on_definition(
                    source_expr_node, source_alias, node, usage,
                )
                if _bb_done is not None:
                    return _bb_done

                # Check for set operation (intersect/union/except) as query source.
                # These need special handling: operands should be full CTE selects
                # (patient_id + resource) without per-patient correlation, because
                # the set operation itself is the FROM clause that produces rows.
                _set_op_result = self._try_set_op_source(
                    source_expr_node, source_alias, node, usage,
                )
                if _set_op_result is not None:
                    source_expr = _set_op_result
                    alias = source_alias
                    if alias and isinstance(source_expr, (SQLUnion, SQLIntersect, SQLExcept)):
                        # Set-op sources become FROM aliases (`FROM (union)
                        # AS <alias>` in the select assembly below). Register
                        # the alias as a TABLE alias — an ast_expr registration
                        # makes `return all X` inline the union into column
                        # position (CMS137).
                        self.context.add_alias(
                            alias, table_alias=alias, source_ast=source_expr_node
                        )
                else:
                    # Check for MethodInvocation returning a list (e.g.,
                    # Alias.claimDiagnosis()) used as a query source.
                    # These need UNNEST so the outer WHERE applies per-element.
                    # FHIR4-116: an expanded function body is translated in ITS
                    # library's scope, so its model-qualified retrieves are
                    # checked against that library's `using` declarations.
                    with self.context.inlined_library(
                        self._library_of_function(
                            getattr(source_expr_node, "method", None) or ""
                        )
                    ):
                        _method_done = self._try_method_invocation_list_source(
                            source_expr_node, source_alias, node, usage,
                        )
                    if _method_done is not None:
                        return _method_done

                    source_expr = self.translate(source_expr_node, usage=ExprUsage.LIST)
                    source_expr = self._preserve_quantity_literals_in_array(
                        source_expr,
                        source_expr_node,
                    )
                    alias = source_alias
                    # Fluent-call query source over a RESOURCE_ROWS
                    # definition (CMS136: `("Qualifying Numerator
                    # Encounter".isEncounterPerformed()) ValidNumeratorEncounter
                    # where ... return ...`): generic translation demotes the
                    # RECEIVER to a scalar LIMIT-1 subquery over the
                    # definition CTE. As a QUERY SOURCE the alias must
                    # iterate the receiver ROWS (CQL fluent functions apply
                    # elementwise over list receivers) — rehydrate the
                    # demotion to `FROM "<CTE>" AS <alias>` so the inlined
                    # fluent body (already per-row in the WHERE) filters
                    # elementwise and downstream `<alias>.patient_id`
                    # correlations resolve (the demoted lateral projected
                    # only `resource`, so IPSD lookups correlated to
                    # `ValidNumeratorEncounter.patient_id` raised Binder
                    # Error "does not have a column named patient_id").
                    _demoted_cte = _demoted_rows_source_cte(source_expr)
                    if _demoted_cte and alias:
                        source_expr = SQLSelect(
                            from_clause=SQLAlias(
                                expr=SQLIdentifier(name=_demoted_cte, quoted=True),
                                alias=alias,
                            ),
                        )
                        self.context.add_alias(
                            alias, table_alias=alias, source_ast=source_expr_node
                        )
                    # QA-017: List literals as query source need unnesting AND
                    # proper alias binding when the query has WHERE/RETURN that
                    # reference the iteration variable.  Only wrap when the
                    # query actually uses the alias in a filter or projection.
                    if (
                        (
                            _is_list_value_source_sql(source_expr)
                            or is_element_list_set_operation(
                                source_expr_node,
                                self.context.definition_meta,
                                context=self.context,
                            )
                        )
                        and alias
                        and (node.where or node.return_clause or node.sort or node.let_clauses)
                    ):
                        _unnest_call = SQLFunctionCall(name="unnest", args=[source_expr])
                        _inner = SQLSelect(columns=[SQLAlias(expr=_unnest_call, alias=alias)])
                        source_expr = SQLSelect(
                            columns=[SQLIdentifier(name=alias)],
                            from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_list"),
                        )
                        self.context.add_alias(
                            alias, table_alias=alias, source_ast=source_expr_node
                        )
                    elif (
                        alias
                        and (node.where or node.return_clause)
                        and isinstance(source_expr_node, ListExpression)
                        and len(source_expr_node.elements) == 1
                        and _src_list_projection_is_list_valued(source_expr)
                    ):
                        # Iteration 12 (f1/f8): `{ <query> }` list-selector as
                        # query source — lowers to a scalar LIST subquery
                        # (iteration 10 QA-017). UNNEST it like the array
                        # source so the alias iterates the elements.
                        _unnest_call = SQLFunctionCall(name="unnest", args=[source_expr])
                        _outer_pid = self._correlation_patient_alias(include_resource_alias=False)
                        _inner = SQLSelect(columns=[
                            SQLAlias(expr=_unnest_call, alias=alias),
                            SQLAlias(
                                expr=SQLQualifiedIdentifier(parts=[_outer_pid, "patient_id"]),
                                alias="patient_id",
                            ),
                        ])
                        source_expr = SQLSelect(
                            columns=[SQLIdentifier(name=alias), SQLIdentifier(name="patient_id")],
                            from_clause=SQLAlias(expr=SQLSubquery(query=_inner), alias="_list"),
                        )
                        self.context.add_alias(
                            alias, table_alias=alias, source_ast=source_expr_node
                        )
                    elif self._should_iterate_list_source(node, source_expr, alias):
                        # FHIR4-60: the source lowers to a one-row scalar LIST
                        # projection (`(SELECT list(<elem>) FROM ... )`). CQL
                        # 1.5 §Query iterates ELEMENTS, so the alias must bind
                        # per element; binding it to the list itself made every
                        # `<alias>.<prop>` a list-valued
                        # `fhirpath_text(JSON[], ...)` call (BinderException).
                        return self._translate_query_over_list_source(
                            node, source_expr, alias, usage, source_expr_node,
                        )

        # QA-D03-006: a NESTED-query source with any clause.
        #
        # `Count(from (from {1,2,3} N return N) M where M > 1)` binds `M` to a
        # multi-row scalar subquery of the nested query's rows
        # (`(SELECT N FROM (SELECT unnest([1,2,3]) AS N) AS _list)`) → "More
        # than one row returned by a subquery used as an expression". The
        # same source WITHOUT a clause and the define spelling both work: a
        # query source binds its alias to EACH ELEMENT (CQL 1.5 §Query), and
        # without a clause nothing references the alias, so the list value is
        # the result. A nested query that lowers to a ROW projection (a
        # SQLSubquery over a single column) is therefore a list of its
        # elements — coerce it to that list and iterate them exactly as the
        # FHIR4-60 list-source path does, which also applies the where/return
        # clause per element. A `sort` clause is carried by an ORDERED list
        # aggregate (`list(x ORDER BY k)`), so the element order is preserved
        # rather than silently dropped.
        if (
            not isinstance(node.source, list)
            and alias
            and (node.where or node.return_clause or getattr(node, "sort", None))
            and isinstance(source_expr_node, Query)
            and isinstance(source_expr, SQLSubquery)
            and _nested_query_source_is_a_list_literal(source_expr_node)
        ):
            from ._utils import _coerce_query_rows_to_list

            _nested_list_source = _coerce_query_rows_to_list(source_expr)
            if _is_iterable_list_source(_nested_list_source):
                return self._translate_query_over_list_source(
                    node, _nested_list_source, alias, usage, source_expr_node,
                )

        # Register alias in context for property access
        # Store the source SQL expression so property access can use it
        # IMPORTANT: During Phase 1, we store the AST object, NOT the SQL string
        # This avoids calling to_sql() on expressions that may contain placeholders
        # Capture definition CTE name when the source is a definition reference
        _alias_cte_name = None
        if not isinstance(node.source, list):
            _src = node.source
            if isinstance(_src, QuerySource):
                _src = _src.expression
            _sn = getattr(_src, 'name', None)
            if _sn and isinstance(_src, Identifier) and hasattr(self.context, '_definition_names') and _sn in self.context._definition_names:
                _alias_cte_name = _sn
        if alias:
            # QA-017: Skip re-registration when the alias was already bound
            # by the list-literal source handler above (table_alias is set,
            # no CTE backing).
            _already_registered = False
            if not _alias_cte_name:
                _sym = self.context.lookup_symbol(alias)
                if _sym and getattr(_sym, 'table_alias', None) == alias:
                    _already_registered = True

            # Track the FHIR resource type for this alias (for fluent overload resolution)
            alias_rt = self._extract_query_source_resource_type(node)
            if alias_rt:
                self.context._alias_resource_types[alias] = alias_rt

            if not _already_registered:
                # Query sources that are set operations become FROM aliases
                # below. Register the AST here; once wrapped, table_alias will
                # let property access target <alias>.resource directly.
                if isinstance(source_expr, (SQLUnion, SQLIntersect, SQLExcept)):
                    self.context.add_alias(
                        alias,
                        ast_expr=source_expr,
                        cte_name=_alias_cte_name,
                    )
                elif isinstance(source_expr, SQLCase):
                    # Check if the SQLCase contains a SQLUnion in its THEN clauses
                    # If so, we need special handling - use type checking, NOT to_sql()
                    has_union = False
                    for condition, result in source_expr.when_clauses:
                        if isinstance(result, SQLUnion):
                            has_union = True
                            break
                        # Check for SQLSubquery containing UNION (without calling to_sql)
                        if isinstance(result, SQLSubquery) and isinstance(result.query, SQLUnion):
                            has_union = True
                            break
                    if has_union:
                        # Store the entire CASE expression but mark it for special handling
                        self.context.add_alias(alias, sql_expr="__UNION_CASE__", union_expr=source_expr)
                    else:
                        # Store the AST object - don't call to_sql() during Phase 1
                        self.context.add_alias(alias, ast_expr=source_expr, cte_name=_alias_cte_name)
                else:
                    # Store the AST object - don't call to_sql() during Phase 1
                    # Property access will handle extraction if needed
                    self.context.add_alias(alias, ast_expr=source_expr, cte_name=_alias_cte_name)

        # Start with the source query
        result = source_expr
        def _is_cte_ref(expr):
            """Check if expression is a CTE reference (SQLIdentifier with quoted name or RetrievePlaceholder)."""
            if isinstance(expr, SQLIdentifier):
                return expr.quoted or ':' in expr.name or ' ' in expr.name
            if isinstance(expr, RetrievePlaceholder):
                return True
            return False

        def _contains_cte_ref(expr):
            """Check if expression is or contains a CTE reference."""
            if isinstance(expr, SQLIdentifier):
                return expr.quoted or ':' in expr.name or ' ' in expr.name
            if isinstance(expr, RetrievePlaceholder):
                return True
            # FIX: Handle DeferredTemplateSubstitution by checking _resource_expr
            if hasattr(expr, '_resource_expr'):
                return _contains_cte_ref(expr._resource_expr)
            if isinstance(expr, SQLCase):
                for cond, then_expr in expr.when_clauses:
                    if _contains_cte_ref(then_expr):
                        return True
            if isinstance(expr, SQLFunctionCall):
                for arg in expr.args:
                    if _contains_cte_ref(arg):
                        return True
            if isinstance(expr, SQLSelect) and expr.from_clause:
                return _contains_cte_ref(expr.from_clause)
            if isinstance(expr, SQLSubquery):
                return _contains_cte_ref(expr.query)
            if isinstance(expr, (SQLUnion, SQLIntersect, SQLExcept)):
                for op in expr.operands:
                    if _contains_cte_ref(op):
                        return True
            if isinstance(expr, SQLAlias):
                return _contains_cte_ref(expr.expr)
            if isinstance(expr, SQLQualifiedIdentifier):
                for part in expr.parts:
                    if isinstance(part, str) and (':' in part or ' ' in part):
                        return True
            return False

        # Helper to extract CTE name from expression
        def _get_cte_name(expr):
            """Get the CTE name from an expression (SQLIdentifier or RetrievePlaceholder)."""
            if isinstance(expr, SQLIdentifier):
                if expr.quoted or ':' in expr.name or ' ' in expr.name:
                    return expr.name
            if isinstance(expr, RetrievePlaceholder):
                # Return the placeholder key as the CTE name
                # The key format is (resource_type, valueset) which matches CTE naming
                return expr.key
            return None

        def _extract_cte_name(expr):
            """Extract the CTE name from an expression (recursive)."""
            if isinstance(expr, SQLIdentifier):
                if expr.quoted or ':' in expr.name or ' ' in expr.name:
                    return expr.name
            if isinstance(expr, RetrievePlaceholder):
                return expr.key
            # FIX: Handle DeferredTemplateSubstitution by checking _resource_expr
            if hasattr(expr, '_resource_expr'):
                return _extract_cte_name(expr._resource_expr)
            if isinstance(expr, SQLCase):
                for cond, then_expr in expr.when_clauses:
                    name = _extract_cte_name(then_expr)
                    if name:
                        return name
            if isinstance(expr, SQLFunctionCall):
                for arg in expr.args:
                    name = _extract_cte_name(arg)
                    if name:
                        return name
            if isinstance(expr, SQLSelect) and expr.from_clause:
                return _extract_cte_name(expr.from_clause)
            if isinstance(expr, SQLSubquery):
                return _extract_cte_name(expr.query)
            if isinstance(expr, (SQLUnion, SQLIntersect, SQLExcept)):
                for op in expr.operands:
                    name = _extract_cte_name(op)
                    if name:
                        return name
            if isinstance(expr, SQLAlias):
                return _extract_cte_name(expr.expr)
            return None

        # FIX #1 from SQL_GENERATION_ISSUES.md:
        # When a query source is a CTE reference (resolved placeholder) with an alias,
        # immediately wrap it in a SELECT with proper FROM clause structure.
        # This ensures the alias is bound at the correct point in the query.
        # When multi-source handling already built a complete SQLSelect with
        # EXISTS clauses, skip CTE-ref wrapping — the result is ready to use.
        if _multi_source_done:
            result = source_expr
        elif alias and _is_cte_ref(source_expr):
            # Get the CTE name/key
            cte_key = _get_cte_name(source_expr)
            if cte_key:
                if isinstance(source_expr, RetrievePlaceholder):
                    # KEEP the placeholder in the AST — Phase 3 (resolve_placeholders)
                    # will replace it with the correct CTE name later.
                    # This ensures Phase 2 can find all placeholders and build CTEs.
                    result = SQLSelect(
                        columns=[SQLIdentifier(name="*")],
                        from_clause=SQLAlias(
                            expr=source_expr,
                            alias=alias
                        )
                    )
                    provisional_cte_name = f"{source_expr.resource_type}: {source_expr.valueset}" if source_expr.valueset else source_expr.resource_type
                    self.context.add_alias(alias, table_alias=alias, cte_name=provisional_cte_name)
                else:
                    cte_name = cte_key if isinstance(cte_key, str) else str(cte_key)
                    # v0.0.24 it7 (d3 SKEPTIC) / WP-59 Item 2b: a STORED-LIST
                    # define as a query source (`define L: {1,2}` or `Helper."Names"`).
                    _sl_wrapped = self._wrap_stored_list_cte_source(
                        cte_name, alias, source_expr_node, node
                    )
                    if _sl_wrapped is not None:
                        result = _sl_wrapped
                    else:
                        result = SQLSelect(
                            columns=[SQLIdentifier(name="*")],
                            from_clause=SQLAlias(
                                expr=SQLIdentifier(name=cte_name, quoted=True),
                                alias=alias
                            )
                        )
                        self.context.add_alias(
                            alias,
                            table_alias=alias,
                            cte_name=cte_name,
                            source_ast=source_expr_node,
                        )
        elif alias and _contains_cte_ref(source_expr) and not isinstance(source_expr, (SQLFunctionCall, SQLCase)):
            # Source contains a CTE reference (e.g., SQLCase with CTE in THEN clause)
            # or a nested RetrievePlaceholder (e.g., inside DeferredTemplateSubstitution).
            # Skip when source is a SQLFunctionCall — the function IS the expression
            # to iterate over (e.g., collapse_intervals) and should not be flattened
            # into a bare CTE reference.

            # If source_expr is a set operation (UNION/INTERSECT/EXCEPT) containing
            # CTE refs or placeholders, keep the full set operation as the FROM source.
            # Phase 3 resolve_placeholders handles these natively.
            if isinstance(source_expr, (SQLUnion, SQLIntersect, SQLExcept)):
                inner_placeholders = find_all_placeholders(source_expr)
                provisional_cte_name = None
                if inner_placeholders:
                    p0 = inner_placeholders[0]
                    provisional_cte_name = f"{p0.resource_type}: {p0.valueset}" if p0.valueset else p0.resource_type
                result = SQLSelect(
                    columns=[SQLIdentifier(name="*")],
                    from_clause=SQLAlias(
                        expr=source_expr,
                        alias=alias
                    )
                )
                # table_alias ONLY (no ast_expr): an ast_expr registration
                # makes `return all X` inline the whole set-op SQL into
                # column position (2-column union as one column — CMS137).
                # The FROM here is (patient_id, resource) rows — the same
                # shape as a retrieve CTE — so the table_alias route
                # (X.resource-style refs) is correct.
                self.context.add_alias(
                    alias,
                    table_alias=alias,
                    cte_name=provisional_cte_name,
                )
            elif contains_placeholder(source_expr):
                # Source contains unresolved placeholders. Extract the inner placeholder(s)
                # and use them directly as FROM sources so Phase 3 can resolve them to CTE names.
                # DeferredTemplateSubstitution wraps placeholders in filter expressions
                # (like list_filter) which can't be used as FROM clause sources.
                inner_placeholders = find_all_placeholders(source_expr)
                if inner_placeholders:
                    inner_placeholder = inner_placeholders[0]
                    provisional_cte_name = f"{inner_placeholder.resource_type}: {inner_placeholder.valueset}" if inner_placeholder.valueset else inner_placeholder.resource_type

                    # If source_expr is a SQLSelect/SQLSubquery with WHERE (e.g., from
                    # fluent function like isEncounterPerformed), preserve the full
                    # expression as a subquery so the WHERE clause is not lost.
                    inner_query = source_expr
                    if isinstance(inner_query, SQLSubquery):
                        inner_query = inner_query.query
                    # Nested query source whose projection is a computed VALUE
                    # (e.g., ``[X] x return e a where a is T``): the alias binds
                    # to each element VALUE (CQL 1.5 §Query), so preserve the
                    # inner projection instead of flattening to
                    # ``SELECT * FROM <cte>`` which silently discards the
                    # return expression.  Row-shaped projections
                    # (``*``/``.resource``) keep the flatten.
                    #
                    # FHIR4-66/68: this detection must run BEFORE the
                    # ``inner_query.where`` branch below.  An inner WHERE made
                    # that branch win and wrap the value projection in a
                    # derived table (``SELECT * FROM (<projection>) AS X``),
                    # whose column is unnamed and whose patient correlation then
                    # addressed the derived alias (``X.patient_id``) —
                    # ``Binder Error: Referenced table "X" not found``.
                    _proj_sel = inner_query if isinstance(inner_query, SQLSelect) else None
                    _is_value_projection, _proj_first = self._value_projection_column(_proj_sel)
                    if (
                        _is_value_projection
                        and isinstance(_proj_sel.from_clause, SQLAlias)
                        and _proj_sel.from_clause.alias
                    ):
                        result = SQLSelect(
                            columns=[
                                SQLAlias(expr=_proj_first, alias=alias),
                            ],
                            from_clause=_proj_sel.from_clause,
                            where=_proj_sel.where,
                            joins=_proj_sel.joins,
                            group_by=_proj_sel.group_by,
                            having=_proj_sel.having,
                            order_by=_proj_sel.order_by,
                            limit=_proj_sel.limit,
                            distinct=_proj_sel.distinct,
                        )
                        # WP-25: the inner FROM alias is KEPT here, so the outer alias
                        # names the element while the row (and its patient_id) is the
                        # inner alias's — record that for every correlation that must
                        # reach the row's patient (the context-resource navigation).
                        self._bind_value_projection_alias(
                            alias,
                            _proj_first,
                            source_expr_node,
                            row_alias=self._flattened_source_row_alias(_proj_sel),
                        )
                    elif isinstance(inner_query, SQLSelect) and inner_query.where:
                        result = SQLSelect(
                            columns=[SQLIdentifier(name="*")],
                            from_clause=SQLAlias(
                                expr=SQLSubquery(query=inner_query) if not isinstance(source_expr, SQLSubquery) else source_expr,
                                alias=alias
                            )
                        )
                        # Row-shaped FROM alias: property access must resolve
                        # to correlated <alias>.resource references, not the
                        # inline ast_expr subquery (which DuckDB rejects as a
                        # 2-column scalar subquery and loses correlation).
                        self.context.add_alias(alias, table_alias=alias, cte_name=provisional_cte_name)
                    else:
                        # Use the first placeholder as the FROM source
                        result = SQLSelect(
                            columns=[SQLIdentifier(name="*")],
                            from_clause=SQLAlias(
                                expr=inner_placeholder,
                                alias=alias
                            )
                        )
                        self.context.add_alias(alias, table_alias=alias, cte_name=provisional_cte_name)
                else:
                    cte_key = _extract_cte_name(source_expr)
                    result = SQLSelect(
                        columns=[SQLIdentifier(name="*")],
                        from_clause=SQLAlias(
                            expr=source_expr,
                            alias=alias
                        )
                    )
                    if isinstance(cte_key, tuple):
                        provisional_cte_name = f"{cte_key[0]}: {cte_key[1]}" if cte_key[1] else cte_key[0]
                    else:
                        provisional_cte_name = cte_key if isinstance(cte_key, str) else str(cte_key)
                    self.context.add_alias(alias, table_alias=alias, cte_name=provisional_cte_name)
            else:
                cte_key = _extract_cte_name(source_expr)
                if cte_key:
                    # Determine the CTE name
                    if isinstance(cte_key, tuple):
                        cte_name = f"{cte_key[0]}: {cte_key[1]}" if cte_key[1] else cte_key[0]
                    else:
                        cte_name = cte_key if isinstance(cte_key, str) else str(cte_key)

                    # When source_expr is an SQLSelect (or SQLSubquery wrapping one)
                    # with computed columns (e.g., from an inner query's return clause
                    # like `return date from X.effective`), preserve those columns
                    # instead of replacing with SELECT *.
                    # Note: translate() auto-wraps SQLSelect in SQLSubquery (line 345).
                    _inner_sel = None
                    if isinstance(source_expr, SQLSelect):
                        _inner_sel = source_expr
                    elif isinstance(source_expr, SQLSubquery) and isinstance(source_expr.query, SQLSelect):
                        _inner_sel = source_expr.query
                    _vp_bind = None
                    if _inner_sel is not None and not (
                        len(_inner_sel.columns) == 1
                        and isinstance(_inner_sel.columns[0], SQLIdentifier)
                        and _inner_sel.columns[0].name in ("*", "resource")
                    ):
                        from ...translator.ast_utils import replace_qualified_alias
                        from_clause = _inner_sel.from_clause
                        # Detect old alias from FROM clause
                        _old_alias = None
                        if isinstance(from_clause, SQLAlias):
                            _old_alias = from_clause.alias
                            if from_clause.alias != alias:
                                from_clause = SQLAlias(expr=from_clause.expr, alias=alias)
                        else:
                            from_clause = SQLAlias(expr=from_clause, alias=alias)
                        # When flattening, rewrite column/WHERE references from
                        # the inner alias to the outer alias so they stay valid.
                        _cols = _inner_sel.columns
                        _where = _inner_sel.where
                        if _old_alias and _old_alias != alias:
                            _cols = [replace_qualified_alias(c, _old_alias, alias) for c in _cols]
                            if _where is not None:
                                _where = replace_qualified_alias(_where, _old_alias, alias)
                        # FHIR4-66/68: a single computed VALUE column makes the
                        # alias denote that VALUE (CQL 1.5 §Query), so bind it to
                        # the expression.  Without this, `X` addressed a resource
                        # row (`X.resource = 'c2'` — Conversion Error on the JSON
                        # cast) and any reference was renamed out of existence by
                        # the definition wrap.  The projection keeps its authored
                        # (unnamed) spelling: the column name is never what
                        # downstream SQL refers to.  A BARE column projection is
                        # left on this path's own registration (it has no row
                        # scope to navigate from).
                        _vp_is_value, _ = self._value_projection_column(_inner_sel)
                        if _vp_is_value and len(_cols) == 1:
                            _vp_col = (
                                _cols[0].expr if isinstance(_cols[0], SQLAlias) else _cols[0]
                            )
                            if not isinstance(_vp_col, SQLIdentifier):
                                _vp_bind = _vp_col
                        result = SQLSelect(
                            columns=_cols,
                            from_clause=from_clause,
                            where=_where,
                            order_by=getattr(_inner_sel, 'order_by', None),
                        )
                    else:
                        # WP-59 Item 2b: included stored-list defines (`Helper."Names"`)
                        # translate to `SQLSubquery(SELECT * FROM "Helper.Names")`, landing
                        # here instead of the bare-SQLIdentifier branch above. Expand them
                        # with the same stored-list unnest helper so `N.family` reads
                        # `N.value` instead of `N.resource`.
                        _sl_wrapped = self._wrap_stored_list_cte_source(
                            cte_name, alias, source_expr_node, node
                        )
                        if _sl_wrapped is not None:
                            result = _sl_wrapped
                            _vp_bind = _sl_wrapped  # already registered alias in helper
                        else:
                            result = SQLSelect(
                                columns=[SQLIdentifier(name="*")],
                                from_clause=SQLAlias(
                                    expr=SQLIdentifier(name=cte_name, quoted=True),
                                    alias=alias
                                )
                            )
                    if _vp_bind is not None:
                        if _vp_bind is not result:
                            self._bind_value_projection_alias(alias, _vp_bind, source_expr_node)
                    else:
                        # Preserve ast_expr from any prior registration so that
                        # computed return-clause expressions (e.g., intervals from
                        # inner query return clauses) remain accessible when the
                        # alias is later referenced in temporal operators.
                        _prev_sym = self.context.lookup_symbol(alias)
                        _prev_ast = getattr(_prev_sym, 'ast_expr', None) if _prev_sym else None
                        self.context.add_alias(
                            alias,
                            table_alias=alias,
                            cte_name=cte_name,
                            ast_expr=_prev_ast,
                            source_ast=source_expr_node,
                        )

        # Set resource_alias so scalar subquery correlations (e.g., patient_id)
        # reference the correct outer alias instead of hardcoded "_pt".
        _saved_resource_alias = self.context.resource_alias
        if alias and not self.context.resource_alias:
            self.context.resource_alias = alias

        # ── Backbone array query path ──────────────────────────────
        # When a query iterates over a multi-valued backbone element
        # (e.g., Encounter.location EDLocation where ... return ...),
        # the scalar fhirpath_text() only returns the first element.
        # We must UNNEST the full array and process WHERE/RETURN/SORT
        # on the expanded rows inside a subquery.
        _backbone_array_done = False
        # Detect if WHERE clause has compound conditions (AND/OR) on backbone
        # sub-properties. Multiple conditions on different sub-properties
        # require per-element UNNEST — scalar fhirpath_text() can't correlate
        # conditions across individual backbone elements.
        _where_has_compound = False
        if node.where:
            _w = node.where
            if hasattr(_w, 'expression'):
                _w = _w.expression
            _stack = [_w]
            while _stack:
                _n = _stack.pop()
                if isinstance(_n, BinaryExpression):
                    if _n.operator in ('and', 'or'):
                        _where_has_compound = True
                        break
                    _stack.append(_n.left)
                    _stack.append(_n.right)
        if (
            not _multi_source_done
            and alias
            and isinstance(result, SQLFunctionCall)
            and result.name in ("fhirpath_text", "fhirpath", "json_extract_string", "json_extract")
            and len(result.args) >= 2
            and isinstance(result.args[1], SQLLiteral)
        ):
            _fhir_path = result.args[1].value
            _is_multi = False

            if result.name in ("json_extract_string", "json_extract") and isinstance(_fhir_path, str):
                # json_extract_string(alias.resource, '$.field') is produced when the
                # source is a tuple-returning CTE field.  When a Query iterates over
                # this field with an alias and WHERE or RETURN clause, the JSON array
                # must be unnested per-element — there is no BackboneElement schema
                # to consult for CQL tuple fields.  This also covers simple WHERE
                # exists checks (no return clause) so the gate check is not needed.
                if node.where or node.return_clause:
                    _is_multi = True
            else:
                _gate = (node.return_clause or getattr(node, 'sort', None) or _where_has_compound
                         or (node.where and getattr(self.context, '_let_clause_collection', False)))
                if _gate and isinstance(_fhir_path, str) and '.' not in _fhir_path:
                    # Existing fhirpath_text/fhirpath BackboneElement detection.
                    # Determine parent resource type from the fhirpath first arg
                    _src_rt = None
                    _arg0 = result.args[0]
                    if isinstance(_arg0, SQLQualifiedIdentifier) and _arg0.parts:
                        _base_alias = _arg0.parts[0] if isinstance(_arg0.parts[0], str) else None
                        if _base_alias:
                            _src_rt = self.context._alias_resource_types.get(_base_alias)
                    elif isinstance(_arg0, SQLIdentifier):
                        _src_rt = self.context._alias_resource_types.get(_arg0.name)

                    if _src_rt and self.context.fhir_schema:
                        _elem_key = f"{_src_rt}.{_fhir_path}"
                        _res_def = self.context.fhir_schema.resources.get(_src_rt)
                        if _res_def:
                            _elem = _res_def.elements.get(_elem_key)
                            if (_elem and _elem.cardinality and _elem.cardinality.endswith('*')
                                    and 'BackboneElement' in _elem.types):
                                _is_multi = True

                    # Fallback: when resource type is unknown (definition ref),
                    # check all loaded types for a multi-valued BackboneElement
                    if not _is_multi and not _src_rt and self.context.fhir_schema:
                        for _rt_name, _rt_def in self.context.fhir_schema.resources.items():
                            _felem = _rt_def.elements.get(f"{_rt_name}.{_fhir_path}")
                            if (
                                _felem
                                and _felem.cardinality
                                and _felem.cardinality.endswith('*')
                                and 'BackboneElement' in _felem.types
                            ):
                                _is_multi = True
                                break

            if _is_multi:
                _lt_param = f"_lt_{alias}"
                if result.name in ("json_extract_string", "json_extract"):
                    # The result is already a JSON array string — wrap directly.
                    _unnest_source = SQLFunctionCall(
                        name="from_json",
                        args=[result, SQLLiteral(value='["VARCHAR"]')],
                    )
                else:
                    _fhir_args = list(result.args)
                    _unnest_source = SQLFunctionCall(
                        name="from_json",
                        args=[
                            SQLFunctionCall(name="fhirpath", args=_fhir_args),
                            SQLLiteral(value='["VARCHAR"]'),
                        ],
                    )

                self.context.push_scope()
                try:
                    self.context.add_alias(
                        alias,
                        ast_expr=SQLIdentifier(name=_lt_param),
                        source_ast=source_expr_node,
                    )
                    self.context.add_alias(
                        "$this",
                        ast_expr=SQLIdentifier(name=_lt_param),
                        source_ast=source_expr_node,
                    )

                    # Process LET clauses in the UNNEST scope
                    if hasattr(node, 'let_clauses') and node.let_clauses:
                        self._process_let_clauses(node.let_clauses, node=node)

                    _ba_where = None
                    if node.where:
                        _ba_where = _demote_audit_struct_to_bool(self.translate(node.where, usage=ExprUsage.BOOLEAN))

                    _ba_return = SQLIdentifier(name=_lt_param)
                    if node.return_clause:
                        _ba_return = self.translate(node.return_clause, usage=ExprUsage.SCALAR)

                    _ba_order_by = self._build_per_element_order_by(
                        node,
                        alias,
                        _lt_param,
                        source_expr_node,
                        body_sql=_ba_return,
                        elements_are_text=True,
                    )
                finally:
                    # Pop even on exception: a leaked UNNEST scope corrupts
                    # alias resolution for any later translation (EXP2-009).
                    self.context.pop_scope()

                _ba_return = _ensure_scalar_body(_ba_return)
                _inner_unnest = SQLSubquery(query=SQLSelect(
                    columns=[SQLAlias(
                        expr=SQLFunctionCall(name="unnest", args=[_unnest_source]),
                        alias=_lt_param,
                    )],
                ))
                _unnest_from = SQLAlias(expr=_inner_unnest, alias="_lt_unnest")

                # WP-59 Item 3 (PR63-REV-003/009): carry EVERY sort key directly on the
                # ordered list aggregate (`list(x ORDER BY k1 d1, k2 d2)`), answering
                # `[]` (not NULL) for an empty element set (CR-007).
                result = SQLSubquery(query=SQLSelect(
                    columns=[_ordered_list_projection(
                        _ba_return, _ba_order_by or None
                    )],
                    from_clause=_unnest_from,
                    where=_ba_where,
                ))
                _backbone_array_done = True

        if _backbone_array_done:
            if usage == ExprUsage.BOOLEAN:
                self.context.resource_alias = _saved_resource_alias
                return SQLBinaryOp(
                    left=SQLFunctionCall(name="array_length", args=[result]),
                    operator=">",
                    right=SQLLiteral(value=0),
                )
            self.context.resource_alias = _saved_resource_alias
            return result

        # Detect list-source queries early: when the source is a genuine
        # DuckDB list expression (e.g., list_transform, from_json) and there's
        # an iteration alias with let clauses, ALL body processing (let,
        # where, return) must happen per-element inside a lambda scope.
        # Otherwise, let variables reference the full list instead of each element.
        # NOTE: fhirpath_text/fhirpath/collapse_intervals are NOT included here
        # because they return scalars (not arrays) and are converted to arrays
        # only in the return clause's list_transform path.
        _early_list_transform = False
        _early_lt_source = None
        _early_lt_param = None
        if (
            isinstance(result, SQLFunctionCall)
            and alias
            and _is_list_returning_sql(result)
            and (hasattr(node, 'let_clauses') and node.let_clauses)
        ):
            _early_list_transform = True
            _early_lt_source = result
            _early_lt_param = f"_lt_{alias}"
            self.context.push_scope()
            self.context.add_alias(alias, ast_expr=SQLIdentifier(name=_early_lt_param))
            # Replace result with a scalar placeholder — the actual wrapping
            # in list_transform/UNNEST happens after return clause processing.
            result = SQLIdentifier(name=_early_lt_param)

        # Process let clauses BEFORE the WHERE clause so that let-defined
        # variables (e.g., DischDisp) are available during WHERE translation.
        # Skip when multi-source handler already processed them.
        if not _multi_source_done and hasattr(node, 'let_clauses') and node.let_clauses:
            self._process_let_clauses(node.let_clauses, node=node)

        # Children()/Descendants() query sources: iterate one structural item
        # per row (CQL §22.9/§22.10) so WHERE/RETURN alias references bind to
        # each element, not the whole list.
        _structural_done = False
        if (
            not _multi_source_done
            and isinstance(result, SQLFunctionCall)
            and alias
            and (
                result.name.lower() in ("cqlchildren", "cqldescendants")
                or _is_tuple_list_field_source(result)
            )
        ):
            # Children()/Descendants() query sources iterate one structural
            # item per row (CQL §22.9/§22.10) so WHERE/RETURN alias
            # references bind to each element, not the whole list. Tuple-
            # list-field property sources (e.g. `(Tuple { days: {...} }.days)
            # D`) lower to the same list shape (VARCHAR[] of element JSON
            # texts) and iterate identically — without this, the whole list
            # was inlined into fhirpath(VARCHAR[], ...) calls
            # (BinderException; d3-SKEPTIC v0.0.26 carry-in 2).
            from ...parser.ast_nodes import FunctionRef as _FnRef, QuerySource as _QSrc
            _lt_param = f"_lt_{alias}"
            if isinstance(node.source, list) and node.source:
                _src_node = node.source[0]
            else:
                _src_node = node.source
            _src_ast = _src_node.expression if isinstance(_src_node, _QSrc) else _src_node
            self.context.push_scope()
            self.context.add_alias(
                alias,
                ast_expr=SQLIdentifier(name=_lt_param),
                source_ast=_src_ast if isinstance(_src_ast, _FnRef) else None,
            )
            try:
                _st_where = None
                if node.where:
                    _st_where = _demote_audit_struct_to_bool(
                        self.translate(node.where, usage=ExprUsage.BOOLEAN)
                    )
                _st_return: SQLExpression = SQLIdentifier(name=_lt_param)
                if node.return_clause:
                    _st_return = self.translate(node.return_clause, usage=ExprUsage.SCALAR)
            finally:
                self.context.pop_scope()
            _st_return = _ensure_scalar_body(_st_return)
            result = SQLSubquery(query=SQLSelect(
                columns=[SQLFunctionCall(name="list", args=[_st_return])],
                from_clause=SQLAlias(
                    expr=SQLSubquery(query=SQLSelect(columns=[SQLAlias(
                        expr=SQLFunctionCall(name="unnest", args=[result]),
                        alias=_lt_param,
                    )])),
                    alias="_lt_unnest",
                ),
                where=_st_where,
            ))
            _structural_done = True

        if _structural_done:
            if usage == ExprUsage.BOOLEAN:
                return SQLBinaryOp(
                    left=SQLFunctionCall(name="array_length", args=[result]),
                    operator=">",
                    right=SQLLiteral(value=0),
                )
            return result

        # CQL 1.5 §9 (Query) / Appendix B (Message): when the source is a
        # scalar fhirpath navigation (e.g. ``Patient.name N``) and the query
        # has BOTH a where and a return clause, defer the WHERE to the
        # list_transform path below so it applies per-element. Applying it
        # here as a list-level CASE wrap makes the return clause's
        # list_transform path discard it entirely — silently unfiltered
        # results and swallowed Error-severity Message raises.
        _defer_where_to_list_transform = (
            not _multi_source_done
            and alias is not None
            and isinstance(result, SQLFunctionCall)
            and (
                result.name in ("fhirpath_text", "fhirpath")
                or result.name in JSON_LIST_SOURCE_FUNCS
            )
            and (node.return_clause is not None or bool(node.sort and node.sort.by))
        )

        # Apply WHERE clause if present (skip when multi-source already handled it)
        if not _multi_source_done and node.where and not _defer_where_to_list_transform:
            # WP-42: a source that is still a bare list VALUE here (an inline navigation union,
            # `Patient.name.given union Patient.name.prefix`) was iterated by no path above, and
            # the scalar branch below wrapped `CASE WHEN <where> THEN <list> END` with the alias
            # unbound -- the `where` was lost without a word. CQL 1.5 §Query applies the clauses
            # to the ELEMENTS: iterate the list now (the wrap `_element_iteration_select`
            # recognises) and bind the alias to the element column (the FHIR4-96 marker).
            if alias and isinstance(result, SQLFunctionCall) and _is_list_returning_sql(result):
                result = SQLSelect(
                    columns=[SQLIdentifier(name=alias)],
                    from_clause=SQLAlias(
                        expr=SQLSubquery(query=SQLSelect(
                            columns=[SQLAlias(expr=SQLFunctionCall(name="unnest", args=[result]), alias=alias)],
                        )),
                        alias="_list",
                    ),
                )
                # Record the source for the alias on SymbolInfo, as the sibling hooks do:
                # a navigation on the element (`N.family` over a list of HumanName) is typed from it.
                self.context.add_alias(
                    alias,
                    table_alias=alias,
                    ast_expr=SQLIdentifier(name=alias),
                    source_ast=source_expr_node,
                )
            where_expr = _demote_audit_struct_to_bool(self.translate(node.where, usage=ExprUsage.BOOLEAN))
            if isinstance(result, SQLSelect):
                # Combine with existing WHERE
                if result.where:
                    result = SQLSelect(
                        columns=result.columns,
                        from_clause=result.from_clause,
                        where=SQLBinaryOp(
                            left=result.where,
                            operator="AND",
                            right=where_expr,
                        ),
                        group_by=result.group_by,
                        having=result.having,
                        order_by=result.order_by,
                        limit=result.limit,
                    )
                else:
                    result = SQLSelect(
                        columns=result.columns,
                        from_clause=result.from_clause,
                        where=where_expr,
                    )
            elif isinstance(result, SQLSubquery):
                # Unwrap subquery, add WHERE, rewrap
                inner = result.query
                if isinstance(inner, SQLSelect):
                    new_where = where_expr
                    if inner.where:
                        new_where = SQLBinaryOp(
                            left=inner.where,
                            operator="AND",
                            right=where_expr,
                        )
                    result = SQLSubquery(query=SQLSelect(
                        columns=inner.columns,
                        from_clause=inner.from_clause,
                        where=new_where,
                        group_by=inner.group_by,
                        having=inner.having,
                        order_by=inner.order_by,
                        limit=inner.limit,
                    ))
            else:
                # Source is an expression - need to filter based on WHERE
                # If result is a scalar (like fhirpath_text), we can't use it as a FROM clause
                # Instead, we need to evaluate the where_expr in context of the scalar result
                # For scalar sources with WHERE, the WHERE should be applied as a filter
                # on the condition, not as a table source

                # Check if result is a scalar expression (function call, literal, etc.)
                if isinstance(result, SQLCase):
                    # Check if the SQLCase contains SQLUnion in its THEN clauses
                    # If so, we need special handling to avoid UNION in scalar context
                    has_union_result = any(
                        isinstance(when_result, SQLUnion)
                        for _, when_result in result.when_clauses
                    )
                    if has_union_result:
                        # Distribute the where_expr into each branch and use COALESCE
                        # For each WHEN clause with SQLUnion, expand to individual cases
                        coalesce_args = []
                        for inner_cond, inner_result in result.when_clauses:
                            if isinstance(inner_result, SQLUnion):
                                # For each operand in the union, create a CASE
                                for operand in inner_result.operands:
                                    combined_cond = SQLBinaryOp(
                                        left=where_expr,
                                        operator="AND",
                                        right=inner_cond,
                                    )
                                    coalesce_args.append(SQLCase(
                                        when_clauses=[(combined_cond, operand)],
                                        else_clause=SQLNull(),
                                    ))
                            else:
                                # Non-union result - combine conditions normally
                                combined_cond = SQLBinaryOp(
                                    left=where_expr,
                                    operator="AND",
                                    right=inner_cond,
                                )
                                coalesce_args.append(SQLCase(
                                    when_clauses=[(combined_cond, inner_result)],
                                    else_clause=SQLNull(),
                                ))
                        # Handle the ELSE clause of the original CASE
                        if result.else_clause is not None:
                            coalesce_args.append(SQLCase(
                                when_clauses=[(where_expr, result.else_clause)],
                                else_clause=SQLNull(),
                            ))
                        result = SQLFunctionCall(name="COALESCE", args=coalesce_args)
                    else:
                        # Normal CASE without UNION - wrap normally
                        result = SQLCase(
                            when_clauses=[(where_expr, result)],
                            else_clause=SQLNull(),
                        )
                elif isinstance(result, (SQLFunctionCall, SQLLiteral, SQLBinaryOp, SQLUnaryOp)):
                    # Scalar expression with WHERE - combine into a CASE or conditional
                    # Use CASE WHEN where_expr THEN result ELSE NULL END pattern
                    result = SQLCase(
                        when_clauses=[(where_expr, result)],
                        else_clause=SQLNull(),
                    )
                elif isinstance(result, SQLSubquery):
                    # Subquery (from retrieve) - filter using list_filter pattern
                    # list_filter(subquery, condition) returns filtered array
                    # Need to wrap the where_expr as a lambda function
                    # Use SQLLambda to keep AST structure (don't call to_sql() during Phase 1)
                    result = SQLFunctionCall(
                        name="list_filter",
                        args=[
                            result,
                            SQLLambda(param="r", body=where_expr)
                        ]
                    )
                else:
                    # Determine if result is a table-like source or a scalar expression
                    # SQLIdentifier with quoted=True → CTE/table reference (valid FROM source)
                    # SQLQualifiedIdentifier (e.g., j1.value) → scalar column access
                    is_table_source = False
                    if isinstance(result, (SQLSelect, SQLUnion)):
                        is_table_source = True
                    elif isinstance(result, SQLIdentifier) and result.quoted:
                        is_table_source = True

                    if is_table_source:
                        source_alias = alias or "src"
                        result = SQLSubquery(query=SQLSelect(
                            columns=[SQLIdentifier(name=source_alias)],
                            from_clause=result,
                            where=where_expr,
                        ))
                    else:
                        # Scalar expression (QualifiedIdentifier, unquoted Identifier, etc.)
                        result = SQLCase(
                            when_clauses=[(where_expr, result)],
                            else_clause=SQLNull(),
                        )

        # After WHERE processing, check if result became a CASE with UNION in THEN
        # If so, update the alias to use __UNION_CASE__ marker
        if alias and isinstance(result, SQLCase):
            has_union_in_then = False
            for _, when_result in result.when_clauses:
                if isinstance(when_result, SQLUnion):
                    has_union_in_then = True
                    break
                # Check for SQLSubquery containing UNION (without calling to_sql)
                if isinstance(when_result, SQLSubquery) and isinstance(when_result.query, SQLUnion):
                    has_union_in_then = True
                    break
            if has_union_in_then:
                self.context.add_alias(alias, sql_expr="__UNION_CASE__", union_expr=result)

        # Handle with/without clauses (relationship queries)

        if hasattr(node, 'with_clauses') and node.with_clauses:
            # Iteration 11 QA-018: chained with-clauses where a later
            # such_that references an EARLIER with alias (CMS71-style,
            # `with E1 such that ... with V such that V.x during E1.y`)
            # require the alias bindings to stay in scope across clauses
            # AND require the later EXISTS to be nested inside the earlier
            # clause's EXISTS subquery (the earlier alias is only bound by
            # that EXISTS's FROM). Build all clauses with a shared scope,
            # then compose NESTED: clause i's EXISTS lands in clause i-1's
            # EXISTS WHERE with its patient correlation pointing at the
            # previous clause's alias (transitively linked to the outer
            # patient through clause 1). Single-with queries produce the
            # same flat shape as before (no behavioral change).
            _with_parts = []  # (exists_expr, without, alias, source_sql) per clause
            self._active_with_parts = _with_parts
            self.context.push_scope()
            try:
                _prior_with_aliases: list[str] = []
                for with_clause in node.with_clauses:
                    is_without = getattr(with_clause, 'is_without', False)
                    wc_alias = with_clause.alias
                    wc_expr = with_clause.expression
                    such_that = with_clause.such_that

                    # Engine-backlog: a LITERAL-list with/without source
                    # (`({1,2,3}) X with ({1,2}) Y such that X = Y`) iterates
                    # elements via unnest — the literal is patient-independent
                    # so no patient correlation; the element column IS the
                    # alias (same binding as the main list-literal source).
                    _wc_is_literal_list = isinstance(wc_expr, ListExpression)
                    if _wc_is_literal_list:
                        _wc_list_sql = self.translate(wc_expr, usage=ExprUsage.LIST)
                        # If the MAIN source is also a list literal and the
                        # query collapsed (no where/return), the main alias
                        # was never registered — bare `A` in such_that would
                        # resolve to the whole array. Register the element
                        # binding so `A = B` compares elements.
                        _wq_main_src = node.source[0] if isinstance(node.source, list) and node.source else node.source
                        _wq_main_expr = getattr(_wq_main_src, "expression", None) if _wq_main_src is not None else None
                        _wq_main_alias = getattr(_wq_main_src, "alias", None) if _wq_main_src is not None else None
                        if (
                            _wq_main_alias
                            and isinstance(_wq_main_expr, ListExpression)
                            and self.context.get_alias_source_ast(_wq_main_alias) is None
                        ):
                            self.context.add_alias(
                                _wq_main_alias,
                                table_alias=_wq_main_alias,
                                source_ast=_wq_main_expr,
                            )
                        _wc_inner = SQLSelect(columns=[SQLAlias(
                            expr=SQLFunctionCall(name="unnest", args=[_wc_list_sql]),
                            alias=wc_alias,
                        )])
                        _wc_from = SQLAlias(
                            expr=SQLSubquery(query=_wc_inner), alias="_wc_list",
                        )
                        self.context.add_alias(
                            wc_alias, table_alias=wc_alias, source_ast=wc_expr
                        )
                        old_resource_alias = self.context.resource_alias
                        self.context.resource_alias = wc_alias
                        try:
                            _wc_cond = self.translate(such_that, usage=ExprUsage.BOOLEAN) if such_that else SQLLiteral(value=True)
                        finally:
                            self.context.resource_alias = old_resource_alias
                        _wc_exists_sel = SQLSelect(
                            columns=[SQLLiteral(value=1)],
                            from_clause=_wc_from,
                            where=_wc_cond if not (isinstance(_wc_cond, SQLLiteral) and _wc_cond.value is True) else None,
                        )
                        _wc_exists = SQLExists(subquery=SQLSubquery(query=_wc_exists_sel))
                        if is_without:
                            _wc_exists = SQLUnaryOp(operator="NOT", operand=_wc_exists)
                        _with_parts.append((_wc_exists, is_without, wc_alias, _wc_from))
                        continue

                    # Translate the source expression for the with clause
                    # For definition references, bypass query_builder tracking to avoid
                    # picking up the outer query's tracked alias (e.g., j1.resource)
                    if isinstance(wc_expr, Identifier) and wc_expr.name in self.context._definition_names:
                        wc_source_sql = SQLSubquery(query=SQLSelect(
                            columns=[SQLIdentifier(name="*")],
                            from_clause=SQLIdentifier(name=wc_expr.name, quoted=True),
                        ))
                    else:
                        wc_source_sql = self.translate(wc_expr, usage=ExprUsage.LIST)

                    # Register alias with table_alias so property access uses
                    # wc_alias.resource for fhirpath extraction. Aliases stay
                    # registered for the remainder of the with-chain (the
                    # shared scope) so later clauses can reference them.
                    _wc_cte_name = wc_expr.name if isinstance(wc_expr, Identifier) and wc_expr.name in self.context._definition_names else None
                    self.context.add_alias(wc_alias, table_alias=wc_alias, cte_name=_wc_cte_name)
                    _prior_with_aliases.append(wc_alias)

                    # Track the FHIR resource type for the with-clause alias.
                    # Without this, fluent overload resolution on the alias
                    # (e.g. `HeartFailure.isVerified()` where HeartFailure is
                    # a [Condition: ...] with-alias) falls back to the stale
                    # ambient context.resource_type — an earlier Allergy-
                    # Intolerance retrieve's type leaked across defines and
                    # resolved the WRONG overload (allergy verification codes
                    # applied to Conditions; CMS135/144 initial populations
                    # emptied).
                    wc_rt = self._infer_resource_type_from_cql_expr(wc_expr)
                    if wc_rt:
                        self.context._alias_resource_types[wc_alias] = wc_rt

                    # Set resource_alias so Patient correlation uses the
                    # with-clause alias. The ambient context.resource_type is
                    # deliberately NOT set here: other machinery reads it with
                    # different expectations, and alias registration above is
                    # what fluent overload resolution needs.
                    old_resource_alias = self.context.resource_alias
                    self.context.resource_alias = wc_alias
                    try:
                        condition_sql = self._translate_relationship_condition(
                            such_that, {alias, wc_alias}
                        )
                    finally:
                        self.context.resource_alias = old_resource_alias

                    # Build the FROM clause for the EXISTS subquery
                    # When the with-clause expression is a scalar (e.g., a CASE
                    # expression from inlined fluent functions over sub-elements
                    # like Claim.item), wrap it in a SELECT that provides
                    # resource and patient_id columns so property access works.
                    # Correlate to THIS query's own source alias when it has
                    # one — context.resource_alias may still hold the
                    # ENCLOSING query's alias-under-definition when this query
                    # is being translated as a FROM source (CMS129: with-clause
                    # inside `Last(...) LastPSATest return ...` correlated to
                    # LastPSATest, which does not exist in the inner scope).
                    _own_src = node.source[0] if isinstance(node.source, list) and node.source else node.source
                    _own_alias = getattr(_own_src, 'alias', None) if _own_src is not None else None
                    outer_corr_alias = (
                        _own_alias or alias or "_pt"
                        if _own_alias or alias
                        else (self.context.resource_alias or "_pt")
                    )
                    if not isinstance(wc_source_sql, (SQLSelect, SQLSubquery, SQLUnion, SQLIntersect, SQLExcept, SQLIdentifier, SQLQualifiedIdentifier, SQLAlias, RetrievePlaceholder)):
                        wc_source_sql = SQLSubquery(query=SQLSelect(
                            columns=[
                                SQLAlias(expr=wc_source_sql, alias="resource"),
                                SQLAlias(
                                    expr=SQLQualifiedIdentifier(parts=[outer_corr_alias, "patient_id"]),
                                    alias="patient_id",
                                ),
                            ],
                        ))
                    wc_from = SQLAlias(expr=wc_source_sql, alias=wc_alias) if not isinstance(wc_source_sql, SQLAlias) else wc_source_sql
                    # Patient correlation: the FIRST clause correlates with the
                    # outer query alias; later clauses correlate with the
                    # previous with alias (their EXISTS nests inside it).
                    if len(_with_parts) == 0:
                        corr_target = outer_corr_alias
                    else:
                        corr_target = _with_parts[-1][2]
                    patient_corr = SQLBinaryOp(
                        left=SQLQualifiedIdentifier(parts=[wc_alias, "patient_id"]),
                        operator="=",
                        right=SQLQualifiedIdentifier(parts=[corr_target, "patient_id"]),
                    )
                    if condition_sql and not (
                        isinstance(condition_sql, SQLLiteral) and condition_sql.value is True
                    ):
                        # QA-016 fix: when the such_that condition contains an
                        # audit_leaf wrapping a complex argument (EXISTS subquery
                        # or non-trivial function call), DuckDB's binder fails
                        # with "Need named argument for struct pack" when the
                        # condition is emitted in the WHERE clause of a
                        # correlated EXISTS subquery (the with-such-that site).
                        # _fully_demote_audit_to_bool eliminates every
                        # audit_and/or/not/leaf macro in the boolean expression,
                        # producing a plain boolean that the binder can plan
                        # safely. The audit evidence (the whole point of the
                        # macros) is preserved by the OUTER audit CTE in
                        # cte_manager.py: the outer definition (Numerator) is
                        # wrapped as `audit_leaf(EXISTS(...))` at the per-patient
                        # level, and its `_audit_result` column carries the
                        # evidence. The inner with-such-that condition's audit
                        # macros would have produced duplicate evidence that the
                        # outer CTE already captures.
                        demoted_cond = _fully_demote_audit_to_bool(condition_sql)
                        full_condition = SQLBinaryOp(left=demoted_cond, operator="AND", right=patient_corr)
                    else:
                        full_condition = patient_corr

                    exists_subquery = SQLSubquery(query=SQLSelect(
                        columns=[SQLLiteral(value=1)],
                        from_clause=wc_from,
                        where=full_condition,
                    ))
                    exists_expr = SQLExists(subquery=exists_subquery) if not is_without else SQLUnaryOp(operator="NOT", operand=SQLExists(subquery=exists_subquery))
                    _with_parts.append((exists_expr, is_without, wc_alias, wc_source_sql))
            finally:
                self.context.pop_scope()

            # Compose: clause 1's EXISTS goes to the outer WHERE; clause i>1
            # nests inside clause i-1's EXISTS WHERE (before its patient_corr
            # is irrelevant — appended via AND; the previous alias binds).
            for _idx in range(1, len(_with_parts)):
                _prev_exists, _prev_without, _prev_alias = _with_parts[_idx - 1][:3]
                _this_exists = _with_parts[_idx][0]
                _prev_sel = _prev_exists.subquery if isinstance(_prev_exists, SQLExists) else _prev_exists.operand.subquery
                _inner_sel = _prev_sel.query
                _inner_where = _inner_sel.where
                if isinstance(_inner_where, SQLBinaryOp) and _inner_where.operator == "AND":
                    _new_where = SQLBinaryOp(left=_inner_where, operator="AND", right=_this_exists)
                elif _inner_where is not None:
                    _new_where = SQLBinaryOp(left=_inner_where, operator="AND", right=_this_exists)
                else:
                    _new_where = _this_exists
                _prev_sel.query = SQLSelect(
                    columns=_inner_sel.columns,
                    from_clause=_inner_sel.from_clause,
                    where=_new_where,
                    joins=_inner_sel.joins,
                    group_by=_inner_sel.group_by,
                    having=_inner_sel.having,
                    order_by=_inner_sel.order_by,
                    distinct=_inner_sel.distinct,
                    limit=_inner_sel.limit,
                )

            exists_expr = _with_parts[0][0]

            # `return all <with-alias>` (CMS156): the whole-element return
            # references the WITH-clause alias. Swap the composition: FROM =
            # the with source (aliased as the with alias); WHERE = a FLIPPED
            # EXISTS iterating the PRIMARY source, correlating to the outer
            # with alias — the such-that references both aliases and both
            # roles resolve naturally.
            from ...parser.ast_nodes import Identifier as _WithRetIdent
            _ret_node = getattr(node.return_clause, "expression", None) if getattr(node, "return_clause", None) else None
            if (
                isinstance(_ret_node, _WithRetIdent)
                and len(_with_parts) == 1
                and not _with_parts[0][1]
                and isinstance(result, SQLSelect)
                and result.from_clause is not None
            ):
                _w_alias = _with_parts[0][2]
                if _ret_node.name == _w_alias:
                    _w_src = _with_parts[0][3]
                    # Normalize the with source to a rows FROM: bare CTE
                    # identifiers / placeholders become
                    # (SELECT patient_id, resource FROM <cte>).
                    _w_from_expr = _w_src
                    if isinstance(_w_from_expr, RetrievePlaceholder):
                        # Resolve to a rows FROM at phase 3 (the placeholder
                        # becomes the CTE name inside FROM).
                        _w_from_expr = SQLSubquery(query=SQLSelect(
                            columns=[SQLIdentifier(name="patient_id"), SQLIdentifier(name="resource")],
                            from_clause=SQLAlias(expr=_w_src, alias="_ws"),
                        ))
                    elif isinstance(_w_from_expr, SQLIdentifier) and _w_from_expr.quoted:
                        _w_from_expr = SQLSubquery(query=SQLSelect(
                            columns=[SQLIdentifier(name="patient_id"), SQLIdentifier(name="resource")],
                            from_clause=SQLAlias(expr=_w_src, alias="_ws"),
                        ))
                    elif isinstance(_w_from_expr, SQLSubquery) and isinstance(_w_from_expr.query, SQLSelect):
                        # The with handler's scalar wrapper renders bare CTE
                        # identifiers as COLUMN expressions
                        # (`SELECT "CTE" AS resource, ...`) — detect and
                        # rebuild as a proper rows FROM.
                        _cols = _w_from_expr.query.columns or []
                        if (
                            len(_cols) == 2
                            and all(isinstance(c, SQLAlias) for c in _cols)
                            and isinstance(_cols[0].expr, SQLIdentifier)
                            and _cols[0].expr.quoted
                            and _cols[0].alias == "resource"
                        ):
                            _w_from_expr = SQLSubquery(query=SQLSelect(
                                columns=[SQLIdentifier(name="patient_id"), SQLIdentifier(name="resource")],
                                from_clause=SQLAlias(expr=_cols[0].expr, alias="_ws"),
                            ))
                    else:
                        _w_from_expr = SQLSubquery(query=SQLSelect(
                            columns=[
                                SQLAlias(expr=_w_from_expr, alias="resource"),
                                SQLAlias(
                                    expr=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                    alias="patient_id",
                                ),
                            ],
                        ))
                    # FLIPPED exists: iterate the primary source (result's
                    # FROM + WHERE) correlating to the outer with alias.
                    _prim_alias = None
                    if isinstance(result.from_clause, SQLAlias):
                        _prim_alias = result.from_clause.alias
                    if _prim_alias:
                        _such = _with_parts[0][0]
                        _inner_where = None
                        if isinstance(_such, SQLExists) and isinstance(_such.subquery, SQLSubquery):
                            _inner_sel = _such.subquery.query
                            _inner_where = _inner_sel.where
                        if _inner_where is not None:
                            _corr = SQLBinaryOp(
                                operator="=",
                                left=SQLQualifiedIdentifier(parts=[_prim_alias, "patient_id"]),
                                right=SQLQualifiedIdentifier(parts=[_w_alias, "patient_id"]),
                            )
                            _flip_where = (
                                SQLBinaryOp(operator="AND", left=_inner_where, right=_corr)
                                if _inner_where else _corr
                            )
                            if result.where is not None:
                                _flip_where = SQLBinaryOp(
                                    operator="AND", left=result.where, right=_flip_where,
                                )
                            _swapped = SQLSelect(
                                columns=[
                                    SQLQualifiedIdentifier(parts=[_w_alias, "resource"]),
                                    # Aggregate consumers correlate
                                    # <outer>.patient_id = _pt.patient_id over
                                    # this select — project patient_id too.
                                    SQLQualifiedIdentifier(parts=[_w_alias, "patient_id"]),
                                ],
                                from_clause=SQLAlias(expr=_w_from_expr, alias=_w_alias),
                                where=SQLExists(subquery=SQLSubquery(query=SQLSelect(
                                    columns=[SQLLiteral(value=1)],
                                    from_clause=result.from_clause,
                                    where=_flip_where,
                                ))),
                            )
                            return _swapped

            # Add to existing WHERE clause
            _wq_src0 = node.source[0] if isinstance(node.source, list) and node.source else node.source
            if isinstance(result, (SQLArray, SQLFunctionCall)) and _wq_src0 is not None:
                # Engine-backlog: a with/without query with NO where and NO
                # return collapses to the bare source list — iterate its
                # elements (unnest, same binding as the list-literal source)
                # and apply the EXISTS there; otherwise the with clause is
                # silently dropped.
                _wq_alias = getattr(_wq_src0, "alias", None) or "X"
                result = SQLSelect(
                    columns=[SQLIdentifier(name=_wq_alias)],
                    from_clause=SQLAlias(
                        expr=SQLSubquery(query=SQLSelect(columns=[SQLAlias(
                            expr=SQLFunctionCall(name="unnest", args=[result]),
                            alias=_wq_alias,
                        )])),
                        alias="_list",
                    ),
                    where=exists_expr,
                )
            elif isinstance(result, SQLSelect):
                if result.where:
                    new_where = SQLBinaryOp(left=result.where, operator="AND", right=exists_expr)
                else:
                    new_where = exists_expr
                result = SQLSelect(
                    columns=result.columns,
                    from_clause=result.from_clause,
                    where=new_where,
                    joins=result.joins,
                    group_by=result.group_by,
                    having=result.having,
                    order_by=result.order_by,
                    distinct=result.distinct,
                    limit=result.limit,
                )
            elif isinstance(result, SQLSubquery) and isinstance(result.query, SQLSelect):
                inner = result.query
                if inner.where:
                    new_where = SQLBinaryOp(left=inner.where, operator="AND", right=exists_expr)
                else:
                    new_where = exists_expr
                result = SQLSubquery(query=SQLSelect(
                    columns=inner.columns,
                    from_clause=inner.from_clause,
                    where=new_where,
                    joins=inner.joins,
                    group_by=inner.group_by,
                    having=inner.having,
                    order_by=inner.order_by,
                    distinct=inner.distinct,
                    limit=inner.limit,
                ))

        # Apply RETURN clause (or per-element SORT over a list-valued source) if present
        # (skip when multi-source already handled it)
        _has_sort_clause = bool(node.sort and node.sort.by)
        if not _multi_source_done and (node.return_clause or _has_sort_clause):
            # `return all <with-alias>` (CMS156): the whole-element return
            # references a WITH-clause alias, not the primary source. The
            # with alias's rows live inside the correlated EXISTS, so the
            # correct shape swaps the FROM to the WITH source (aliased as
            # the referenced alias) and keeps the EXISTS as the WHERE —
            # the such-that's references to both aliases resolve naturally.
            # Special case: when source is a list-producing function call
            # (e.g., collapse_intervals, fhirpath_text) or list subquery with
            # an iteration alias and a return or sort clause, iterate per element
            # (list_transform when unsorted without subqueries, or ordered UNNEST
            # + list(... ORDER BY ...) when sorted / subquery-bearing).
            _did_list_transform = False
            _is_known_list_source = False
            if alias:
                if isinstance(result, SQLFunctionCall):
                    _is_known_list_source = (
                        result.name in ("collapse_intervals", "collapse_intervals_per", "fhirpath_text", "fhirpath")
                        or result.name in JSON_LIST_SOURCE_FUNCS
                        or _is_list_returning_sql(result)
                    )
                elif (
                    isinstance(result, SQLSubquery)
                    and _is_list_returning_sql(result)
                    and _has_sort_clause
                ):
                    # CMS645/CMS646 `(...) firstEvents sort ascending`: result is
                    # already a list-valued subquery `(SELECT list(...) FROM ...)`.
                    # CR-006: also with a `return` clause — the alias iterates the
                    # source's ELEMENTS either way (CQL 1.5 §Query).
                    _is_known_list_source = True
            if _is_known_list_source:
                _lt_source = result
                _lt_elements_are_text = False
                if isinstance(result, SQLFunctionCall) and result.name in JSON_LIST_SOURCE_FUNCS:
                    # collapse_intervals / expand* return a JSON array string
                    # (VARCHAR), not a DuckDB list. Convert to a DuckDB list so
                    # list_transform / unnest can iterate per element.
                    _lt_source = _coerce_json_list_source(result)
                elif isinstance(result, SQLFunctionCall) and result.name in ("fhirpath_text", "fhirpath"):
                    # fhirpath_text returns a scalar VARCHAR.  For query
                    # iteration over sub-properties (e.g., Encounter.reasonReference D)
                    # we need the full JSON array from fhirpath(), converted to
                    # a DuckDB list so list_transform / unnest can iterate per element.
                    _fhir_args = list(result.args)
                    _lt_source = SQLFunctionCall(
                        name="from_json",
                        args=[
                            SQLFunctionCall(name="fhirpath", args=_fhir_args),
                            SQLLiteral(value='["VARCHAR"]'),
                        ],
                    )
                    _lt_elements_are_text = True
                _lt_param = f"_lt_{alias}"
                _lt_where = None
                _lt_order_by: list[tuple] = []
                self.context.push_scope()
                try:
                    self.context.add_alias(
                        alias,
                        ast_expr=SQLIdentifier(name=_lt_param),
                        source_ast=source_expr_node,
                    )
                    self.context.add_alias(
                        "$this",
                        ast_expr=SQLIdentifier(name=_lt_param),
                        source_ast=source_expr_node,
                    )
                    if getattr(node, "let_clauses", None):
                        # WP-46: the lets were first translated where the alias was
                        # still bound to the whole source (`from Patient.name.given N
                        # let m: N > 'B' where m` filtered the whole navigation). Inside
                        # this lambda scope the alias IS each element, so a let read by
                        # the where or the return is translated again, per element.
                        self._process_let_clauses(node.let_clauses, node=node)
                    _lt_body: SQLExpression = (
                        self.translate(node.return_clause, usage=ExprUsage.SCALAR)
                        if node.return_clause is not None
                        else SQLIdentifier(name=_lt_param)
                    )
                    if _defer_where_to_list_transform and node.where:
                        # Per-element WHERE in the same lambda scope as the
                        # return body (CQL 1.5 §9: where filters the
                        # elements the query returns).
                        _lt_where = _demote_audit_struct_to_bool(
                            self.translate(node.where, usage=ExprUsage.BOOLEAN)
                        )
                    if _has_sort_clause:
                        _lt_order_by = self._build_per_element_order_by(
                            node,
                            alias,
                            _lt_param,
                            source_expr_node,
                            body_sql=_lt_body,
                            elements_are_text=_lt_elements_are_text,
                        )
                finally:
                    self.context.pop_scope()

                # DuckDB does not support subqueries inside lambda expressions,
                # and CQL `sort by` requires ordered aggregation on EVERY key
                # (`list(<body> ORDER BY k1 d1, k2 d2)`, WP-59 Item 3) rather than
                # a downstream serialized-text single-key `list_sort`.
                if (
                    _lt_order_by
                    or _contains_sql_subquery(_lt_body)
                    or (_lt_where is not None and _contains_sql_subquery(_lt_where))
                ):
                    _lt_body = _ensure_scalar_body(_lt_body)
                    _inner_unnest = SQLSubquery(query=SQLSelect(
                        columns=[SQLAlias(
                            expr=SQLFunctionCall(name="unnest", args=[_lt_source]),
                            alias=_lt_param,
                        )],
                    ))
                    _unnest_from = SQLAlias(expr=_inner_unnest, alias="_lt_unnest")
                    result = SQLSubquery(query=SQLSelect(
                        columns=[_ordered_list_projection(_lt_body, _lt_order_by)],
                        from_clause=_unnest_from,
                        where=_lt_where,
                    ))
                else:
                    _lt_iter_source = _lt_source
                    if _lt_where is not None:
                        # list_filter cannot drop to NULL bodies either —
                        # filter first, then project per element.
                        _lt_iter_source = SQLFunctionCall(
                            name="list_filter",
                            args=[_lt_source, SQLLambda(param=_lt_param, body=_lt_where)],
                        )
                    result = SQLFunctionCall(
                        name="list_transform",
                        args=[_lt_iter_source, SQLLambda(param=_lt_param, body=_lt_body)]
                    )
                _did_list_transform = True

            if not _did_list_transform and node.return_clause:
                return_expr = self.translate(node.return_clause, usage=ExprUsage.SCALAR)
                # `return` de-duplicates unless spelled `return all`; the
                # implicit default is root-scoped (see
                # `_return_clause_is_distinct` for why a nested DISTINCT is
                # unsafe).
                _return_distinct = self._return_clause_is_distinct(node)
                # When early_list_transform is active, result is a lambda
                # parameter placeholder (e.g., _lt_DayNumber).  The return
                # expression already references the parameter directly, so
                # we just use return_expr as a scalar body — the wrapping
                # in list_transform / UNNEST happens after this block.
                if _early_list_transform:
                    result = return_expr
                elif isinstance(result, (SQLFunctionCall, SQLLiteral, SQLBinaryOp, SQLUnaryOp, SQLCase, SQLQualifiedIdentifier)):
                    # Scalar expression - can't use as FROM clause, just return the expression
                    result = return_expr
                elif isinstance(result, SQLIdentifier):
                    # Check if this identifier is an outer query alias vs. a CTE/table
                    # Outer aliases can't be used in FROM clauses of scalar subqueries
                    # in DuckDB (SELECT x FROM outer_alias is invalid)
                    if not result.quoted and self.context.is_alias(result.name):
                        # Alias from outer scope — return_expr already references it
                        result = return_expr
                    else:
                        result = SQLSelect(
                            columns=[return_expr],
                            from_clause=result,
                        )
                elif isinstance(result, SQLSelect):
                    # The alias (e.g., BPExam) in "FROM CTE AS BPExam" must remain visible
                    # to the return expression
                    _res_from_alias = (
                        result.from_clause.alias
                        if isinstance(result.from_clause, SQLAlias)
                        else None
                    )
                    def _sql_references_alias(node, alias_name: str) -> bool:
                        """True when the SQL tree qualifies any reference with
                        ``alias_name`` (e.g. ``Alias.resource``)."""
                        stack = [node]
                        seen = set()
                        while stack:
                            cur = stack.pop()
                            if cur is None or id(cur) in seen:
                                continue
                            seen.add(id(cur))
                            if isinstance(cur, SQLQualifiedIdentifier):
                                if cur.parts and cur.parts[0] == alias_name:
                                    return True
                                continue
                            if isinstance(cur, (list, tuple)):
                                stack.extend(cur)
                                continue
                            if not hasattr(cur, "__dataclass_fields__"):
                                continue
                            for _fn in cur.__dataclass_fields__:
                                stack.append(getattr(cur, _fn, None))
                        return False

                    if (
                        alias
                        and _res_from_alias
                        and _res_from_alias != alias
                        and not any(
                            j.alias == alias for j in (result.joins or [])
                        )
                        # Only wrap when the return expression actually
                        # references the QUERY alias — otherwise (CMS1218
                        # EncounterWithSurgery) the return may reference the
                        # source's OWN from-alias, which the derived-table
                        # wrap would hide ("Referenced table X not found").
                        and _sql_references_alias(return_expr, alias)
                    ):
                        # The return expression references the QUERY alias
                        # (e.g. `AntiInfectives.resource` from a fluent-inlined
                        # source), but the source select's FROM chain uses the
                        # fluent's internal aliases (OrderMedication1/2...).
                        # Reusing that FROM directly dangles the query-alias
                        # references. Wrap the source as a derived table
                        # aliased AS the query alias so both scopes bind
                        # (CMS156 Sum((fluent()) X let ... return all ...)).
                        result = SQLSelect(
                            columns=[return_expr],
                            from_clause=SQLAlias(
                                expr=SQLSubquery(query=result), alias=alias
                            ),
                            distinct=_return_distinct,
                        )
                    else:
                        result = SQLSelect(
                            columns=[return_expr],
                            from_clause=result.from_clause,
                            where=result.where,
                            joins=result.joins,
                            group_by=result.group_by,
                            having=result.having,
                            order_by=result.order_by,
                            limit=result.limit,
                            distinct=result.distinct or _return_distinct,
                        )
                elif isinstance(result, (SQLUnion, SQLIntersect, SQLExcept)):
                    # Set-operation source with a RETURN clause referencing
                    # the iteration alias (CMS137 `(A union B) X with ...
                    # return all X`): the alias-ref return would inline the
                    # union into column position. Rebind the alias as a
                    # TABLE alias over the set operation and re-translate
                    # the return so it projects the FROM's columns.
                    _set_alias = alias or "_set_src"
                    self.context.add_alias(_set_alias, table_alias=_set_alias)
                    _set_return = self.translate(node.return_clause, usage=ExprUsage.SCALAR)
                    # The alias machinery may still inline the SOURCE UNION
                    # object itself into the return (alias ast_expr route).
                    # Any node identical to the set-op FROM expression is
                    # the whole-element reference (`return all X`) — replace
                    # with the FROM's resource column.
                    _set_from = result

                    def _replace_setop_inline(n):
                        if n is None or n is _set_from:
                            return (
                                SQLQualifiedIdentifier(parts=[_set_alias, "resource"])
                                if n is _set_from else n
                            )
                        if isinstance(n, (list, tuple)):
                            items = [_replace_setop_inline(c) for c in n]
                            return type(n)(items) if isinstance(n, tuple) else items
                        if not hasattr(n, "__dataclass_fields__"):
                            return n
                        if isinstance(n, (SQLSubquery, SQLExists)):
                            return n
                        for f_name in n.__dataclass_fields__:
                            v = getattr(n, f_name, None)
                            nv = _replace_setop_inline(v)
                            if nv is not v:
                                try:
                                    setattr(n, f_name, nv)
                                except Exception:  # noqa: BLE001
                                    pass
                        return n

                    _set_return = _replace_setop_inline(_set_return)
                    result = SQLSelect(
                        columns=[_set_return],
                        from_clause=SQLAlias(expr=result, alias=_set_alias),
                        distinct=_return_distinct,
                    )
                elif isinstance(result, SQLSubquery):
                    result = SQLSelect(
                        columns=[return_expr],
                        from_clause=result,
                        distinct=_return_distinct,
                    )
                else:
                    # Other types - wrap in subquery
                    result = SQLSelect(
                        columns=[return_expr],
                        from_clause=SQLSubquery(result),
                        distinct=_return_distinct,
                    )

        # If early list_transform scope was activated, wrap the result
        # (which is now a per-element scalar) in list_transform or UNNEST.
        if _early_list_transform:
            self.context.pop_scope()  # pop the lambda-parameter scope
            _lt_body = result
            if _contains_sql_subquery(_lt_body):
                _lt_body = _ensure_scalar_body(_lt_body)
                _inner_unnest = SQLSubquery(query=SQLSelect(
                    columns=[SQLAlias(
                        expr=SQLFunctionCall(name="unnest", args=[_early_lt_source]),
                        alias=_early_lt_param,
                    )],
                ))
                _unnest_from = SQLAlias(expr=_inner_unnest, alias="_lt_unnest")
                result = SQLSubquery(query=SQLSelect(
                    columns=[SQLFunctionCall(name="list", args=[_lt_body])],
                    from_clause=_unnest_from,
                ))
            else:
                result = SQLFunctionCall(
                    name="list_transform",
                    args=[_early_lt_source, SQLLambda(param=_early_lt_param, body=_lt_body)]
                )

        # Apply SORT clause if present (CQL §19.29)
        if node.sort and node.sort.by:
            # EXP2-007: ALL sort keys matter — the old form consumed only
            # by[0], silently dropping secondary keys.
            def _resolve_sort_expr(sort_item):
                """Resolve one sort key to a SQL expression (or None)."""
                if not sort_item.expression:
                    if isinstance(result, SQLSelect) and result.columns:
                        col = result.columns[0]
                        return SQLIdentifier(name=col.alias) if isinstance(col, SQLAlias) else col
                    return None
                _sort_ident_name = (
                    getattr(sort_item.expression, 'name', None)
                    if isinstance(sort_item.expression, Identifier) else None
                )
                _col_aliases = (
                    {c.alias for c in result.columns if isinstance(c, SQLAlias)}
                    if isinstance(result, SQLSelect) and result.columns else set()
                )
                if _sort_ident_name and _sort_ident_name in _col_aliases:
                    return SQLIdentifier(name=_sort_ident_name)
                if _sort_ident_name and _sort_ident_name in self.context.let_variables:
                    return self.context.let_variables[_sort_ident_name]
                if (
                    _sort_ident_name
                    and isinstance(result, SQLSelect)
                    and result.columns
                ):
                    _tuple_key = _sort_key_of_tuple_projection(result, _sort_ident_name)
                    if _tuple_key is not None:
                        return _tuple_key
                if not _sort_ident_name:
                    return self.translate(sort_item.expression, usage=ExprUsage.SCALAR)
                # WP-23: a sort key that names a define whose navigation holds ONE element
                # (`sort by "Gen"`, `define Gen: Patient.gender`) is that navigation, exactly as
                # the inline spelling is. It used to reach the line below and the sort was dropped
                # without a word: invisible while the key is one value per patient (every row of a
                # patient ties), a wrong order as soon as such a key was the query's only order.
                _scalar_navigation = self._as_scalar_navigation(sort_item.expression)
                if _scalar_navigation is not None:
                    return self.translate(_scalar_navigation, usage=ExprUsage.SCALAR)
                # WP-47: the sort key IS the iteration variable of an element source
                # (`from {1, 2, 3} N sort by N desc`). The element hook's select carries the
                # element as a bare, unaliased column, so `_col_aliases` cannot see it; the
                # alias names that column and the key resolves to it.
                if _sort_ident_name and self._sort_key_is_element_alias(_sort_ident_name):
                    return SQLIdentifier(name=_sort_ident_name)
                return None  # simple identifier not in columns or let variables

            _order_items = []
            for sort_item in node.sort.by:
                direction = (getattr(sort_item, 'direction', None) or 'asc').upper()
                sort_order = 'ASC' if direction in ('ASC', 'ASCENDING') else 'DESC'
                nulls = 'NULLS LAST' if sort_order == 'ASC' else 'NULLS FIRST'
                sort_by = _resolve_sort_expr(sort_item)
                if sort_by is not None:
                    _order_items.append((sort_by, f"{sort_order} {nulls}"))

            if isinstance(result, SQLSelect):
                # Row-producing query: add ORDER BY. EXP2-007: preserve the
                # full clause set (joins/group_by/having/limit/distinct) —
                # the old reconstruction dropped them.
                if _order_items:
                    # Ties on the sort key are broken by the resource id (WP-6).
                    _order_items = _order_items + self._sort_tie_break(node, result)
                    result = SQLSelect(
                        columns=result.columns,
                        from_clause=result.from_clause,
                        where=result.where,
                        joins=result.joins,
                        group_by=result.group_by,
                        having=result.having,
                        order_by=_order_items,
                        limit=result.limit,
                        distinct=result.distinct,
                    )
            elif isinstance(result, SQLArray):
                # Literal array: use DuckDB list_sort directly. Direction comes
                # from the first sort ITEM (identifier keys do not resolve to
                # column expressions on the array path).
                _dir0 = (getattr(node.sort.by[0], 'direction', None) or 'asc').upper()
                _so0 = 'ASC' if _dir0 in ('ASC', 'ASCENDING') else 'DESC'
                _nulls0 = 'NULLS LAST' if _so0 == 'ASC' else 'NULLS FIRST'
                result = SQLFunctionCall(
                    name="list_sort",
                    args=[result, SQLLiteral(value=_so0), SQLLiteral(value=_nulls0)],
                )
            # else: non-array, non-SELECT expression — sort not applicable
            # (DQM queries produce VARCHAR results from FHIRPath; sorting is
            #  handled at a different layer for those.)

        # Apply AGGREGATE clause if present (CQL §19.27)
        # aggregate <accumulator> [starting <init>]: <expression>
        # This is a fold/reduce over the list.
        if hasattr(node, 'aggregate') and node.aggregate:
            agg = node.aggregate
            accum_name = agg.identifier   # accumulator variable name (e.g., "Result")
            source_list = result
            # Iteration 8 QA-013: when the rows source was coerced to a
            # resource-JSON element list, the lambda element param must use
            # the _lt_ prefix convention so Property access on the alias
            # routes through fhirpath (the element is a JSON string, not a
            # struct — see _translate_property's _lt_ handling).
            _agg_element_is_json = False

            def _fold_rows_source_table(node):
                """The FROM text of a rows-shaped fold source, else None (FHIR4-78).

                A retrieve is an unresolved placeholder swapped for a ``__f4ds_ph_N__`` marker
                (Phase 2 turns the marker into the quoted CTE name); a resource-rows define
                alias is ``SELECT * FROM "Define" AS a``. Lists and scalars answer None.
                """
                if isinstance(node, SQLIdentifier) and node.name.startswith("__f4ds_ph_"):
                    return node.name
                if (
                    isinstance(node, SQLSelect)
                    and not node.joins
                    and node.where is None
                    and len(node.columns) == 1
                    and isinstance(node.columns[0], SQLIdentifier)
                    and node.columns[0].name == "*"
                    and isinstance(node.from_clause, SQLAlias)
                    and isinstance(node.from_clause.expr, (SQLIdentifier, SQLQualifiedIdentifier))
                ):
                    return node.from_clause.expr.to_sql()
                return None

            def _fold_let_levels(source_aliases, base_from):
                """Translate the query's LET clauses, one derived-table level each (FHIR4-77).

                ``base_from`` is the per-row source as a FROM item whose alias is ``__l0``.
                A let reads the source aliases and the lets before it as COLUMNS of its own
                level. Returns ``[(alias, level)]`` in clause order and the FROM item that
                exposes every source column and every let.
                """
                _lets = []
                _from = base_from
                for _i, _let in enumerate(getattr(node, "let_clauses", None) or [], start=1):
                    _level = f"__l{_i - 1}"
                    self.context.push_scope()
                    try:
                        for _name in list(source_aliases) + [a for a, _ in _lets]:
                            self.context.add_alias(
                                _name, ast_expr=SQLQualifiedIdentifier(parts=[_level, _name])
                            )
                        _expr = _fold_marker_swap(
                            self.translate(_let.expression, usage=ExprUsage.SCALAR),
                            self.context,
                        )
                    finally:
                        self.context.pop_scope()
                    _from = (
                        f'(SELECT {_level}.*, ({_expr.to_sql()}) AS "{_let.alias}" '
                        f"FROM {_from}) AS __l{_i}"
                    )
                    _lets.append((_let.alias, f"__l{_i}"))
                return _lets, _from

            def _fold_where_sql(level, names):
                """The query's WHERE clause as SQL over the columns of ``level``."""
                if node.where is None:
                    return None
                self.context.push_scope()
                try:
                    for _name in names:
                        self.context.add_alias(
                            _name, ast_expr=SQLQualifiedIdentifier(parts=[level, _name])
                        )
                    _where_expr = getattr(node.where, "expression", node.where)
                    return _demote_audit_struct_to_bool(
                        self.translate(_where_expr, usage=ExprUsage.BOOLEAN)
                    ).to_sql()
                finally:
                    self.context.pop_scope()

            # FHIR4-86/87: ONE decision about what this fold source contributes as elements.
            # A definition CTE holds one of three shapes (see `_fold_source_element_sql`);
            # reading all of them as (patient_id, resource) rows made a stored list a binder
            # error and a list-valued source a single element. None means "not a definition
            # table", so the shape rules below still apply.
            # The enclosing patient alias is the correlation target of every fold source;
            # the shape branches below keep their own "_pt" spelling.
            _outer_pid = self._correlation_patient_alias(include_resource_alias=False)
            _fold_plan = _fold_source_element_sql(
                source_list,
                self.context.definition_meta,
                _outer_pid,
                where_is_reapplied=node.where is not None,
            )

            # Placeholder-shaped rows source (CMS136
            # `([MedicationRequest: "Atomoxetine"]).isMedicationOrder()
            # ...` inlined through a list-accumulator aggregate): the
            # source list IS the unresolved RetrievePlaceholder. The fold
            # branches below serialize `.to_sql()` eagerly, which raises on
            # placeholders. Materialize the per-patient resource list as a
            # subquery whose FROM keeps the placeholder as an AST node —
            # Phase 2 discovers it there, builds the retrieve CTE, and
            # resolve_placeholders swaps it in (QA-013 convention).
            if _fold_plan is None and isinstance(source_list, RetrievePlaceholder):
                _outer_pid = "_pt"
                _row_alias = alias or "__agg_row"
                _inner = SQLSelect(
                    columns=[
                        SQLFunctionCall(
                            name="COALESCE",
                            args=[
                                SQLFunctionCall(
                                    name="list_transform",
                                    args=[
                                        SQLFunctionCall(
                                            name="list",
                                            args=[SQLQualifiedIdentifier(
                                                parts=[_row_alias, "resource"]
                                            )],
                                        ),
                                        SQLLambda(
                                            param="__agg_e",
                                            body=SQLCast(
                                                expression=SQLIdentifier(name="__agg_e"),
                                                target_type="VARCHAR",
                                            ),
                                        ),
                                    ],
                                ),
                                SQLArray(elements=[]),
                            ],
                        )
                    ],
                    from_clause=SQLAlias(expr=source_list, alias=_row_alias),
                )
                _inner.where = _patient_correlated_where(
                    _inner.where, _row_alias, _outer_pid
                )
                source_list = SQLSubquery(query=_inner)
                _agg_element_is_json = True

            # Iteration 8 QA-013: a rows-shaped source (bare retrieve or
            # multi-column query: `[Observation] O aggregate T starting 0:
            # T + 1`) cannot feed list_prepend/list_reduce — `(SELECT *
            # FROM retrieve)` returns N columns and binder-fails ("Subquery
            # returns 6 columns - expected 1"). Materialize the per-patient
            # element LIST first: keep the single value column when the
            # query projects one; otherwise fold over the resource column.
            if _fold_plan is None and (
                isinstance(source_list, SQLFunctionCall)
                and source_list.name in (
                    "expand", "expand1", "expand_points", "expand_points1",
                    "collapse_intervals", "collapse_intervals_per",
                )
            ):
                # Iteration 9 QA-015: JSON-array-string list sources
                # (expand/collapse UDF output) parse to a DuckDB list before
                # list_prepend/list_reduce — a VARCHAR start over the raw
                # JSON text binder-fails (list_concat(INTEGER[], VARCHAR)).
                source_list = SQLFunctionCall(
                    name="from_json",
                    args=[source_list, SQLLiteral(value='["VARCHAR"]')],
                )
                # Elements are the JSON/point text — the element alias uses
                # the _lt_ prefix convention so Property access routes
                # through fhirpath (consistent with the retrieve fold path).
                _agg_element_is_json = True
            elif _fold_plan is None and isinstance(source_list, (SQLSelect, SQLSubquery)):
                _sel = source_list.query if isinstance(source_list, SQLSubquery) else source_list
                if isinstance(_sel, SQLSelect):
                    # Correlate against the outer patient row. NOTE: the
                    # query alias (resource_alias) is the ROW alias inside
                    # this CTE — the outer patient context is always _pt
                    # when the enclosing define projects FROM _patients.
                    _outer_pid = "_pt"
                    _row_alias = alias or "__agg_row"
                    # Determine a single projected VALUE column that is not
                    # a plain star/struct (a retrieve projects `SELECT *`).
                    _cols = _sel.columns or []
                    _value_expr = None
                    if len(_cols) == 1:
                        _c = _cols[0]
                        _inner_expr = _c.expr if isinstance(_c, SQLAlias) else _c
                        # SELECT * (star) has no expr payload we can list()
                        # per-row safely — treat as multi-column rows.
                        if not isinstance(_inner_expr, type(None)):
                            _star_shaped = (
                                getattr(_inner_expr, "name", None) == "*"
                                or isinstance(_inner_expr, SQLQualifiedIdentifier)
                                and _inner_expr.parts[-1] == "*"
                            )
                            if not _star_shaped:
                                _value_expr = _inner_expr
                    if _value_expr is not None:
                        from ._utils import _coerce_query_rows_to_list
                        # EXP2-008 class: push the query WHERE into the
                        # derived table (with-clause chains) BEFORE the
                        # rows-to-list coercion — it references the primary
                        # alias which binds only inside the derived select.
                        # A WHERE on an unnest-derived source stays in the select that
                        # reads the unnested column: DuckDB rejects
                        # `SELECT unnest(…) AS X WHERE X > 1` ("UNNEST not supported here"),
                        # and the fold's list source then binder-failed (FHIR4-77).
                        if not _select_unnests_only(_sel):
                            _push_where_into_derived_source(_sel)
                        _coerced = _coerce_query_rows_to_list(source_list)
                        if _coerced is not source_list:
                            source_list = _coerced
                            if isinstance(source_list, SQLSubquery) and isinstance(source_list.query, SQLSelect):
                                # Correlate at the PROJECTED level (where the
                                # row alias binds), not at the coercion
                                # wrapper (whose FROM alias is
                                # _cql_list_source) — EXP2-008 review finding.
                                _proj = None
                                _w_from = source_list.query.from_clause
                                if (
                                    isinstance(_w_from, SQLAlias)
                                    and isinstance(_w_from.expr, SQLSubquery)
                                    and isinstance(_w_from.expr.query, SQLSelect)
                                ):
                                    _proj = _w_from.expr.query
                                # A list-literal source (`({1, 2, 3}) X where X > 1
                                # aggregate …`) has no patient column: correlating it was
                                # a binder error (FHIR4-77).
                                if _proj is not None and not _select_unnests_only(_proj):
                                    _proj.where = _patient_correlated_where(
                                        _proj.where,
                                        _row_source_alias(_proj, _row_alias),
                                        _outer_pid,
                                    )
                                elif _proj is not None:
                                    pass
                                else:
                                    source_list.query.where = _patient_correlated_where(
                                        source_list.query.where,
                                        _row_source_alias(source_list.query, _row_alias),
                                        _outer_pid,
                                    )
                    else:
                        # Retrieve/multi-column rows: fold over the resource
                        # column of each row, patient-correlated so rows do
                        # not leak across patients. Elements are cast to
                        # VARCHAR: the retrieve CTE resource column is JSON,
                        # and list_prepend(<starting>, JSON[]) unifies the
                        # starting value to JSON, making accumulator
                        # arithmetic (`T + ...`) binder-fail on JSON.
                        _from = _sel.from_clause
                        if isinstance(_from, SQLAlias):
                            _row_alias = _from.alias
                        else:
                            # Unaliased rows source — alias it so the
                            # correlation predicate can qualify patient_id.
                            _from = SQLAlias(expr=_from, alias=_row_alias)
                        _inner = SQLSelect(
                            columns=[
                                SQLFunctionCall(
                                    name="COALESCE",
                                    args=[
                                        SQLFunctionCall(
                                            name="list_transform",
                                            args=[
                                                SQLFunctionCall(
                                                    name="list",
                                                    args=[SQLQualifiedIdentifier(
                                                        parts=[_row_alias, "resource"]
                                                    )],
                                                ),
                                                SQLLambda(
                                                    param="__agg_e",
                                                    body=SQLCast(
                                                        expression=SQLIdentifier(name="__agg_e"),
                                                        target_type="VARCHAR",
                                                    ),
                                                ),
                                            ],
                                        ),
                                        SQLArray(elements=[]),
                                    ],
                                )
                            ],
                            from_clause=_from,
                        )
                        if _sel.where is not None:
                            # External review EXP2-008: the query WHERE
                            # references the primary source alias (E), which
                            # binds only INSIDE the with-clause derived
                            # table. Push it down instead of dangling it at
                            # the derived-table level.
                            if not _push_where_into_derived_source(_sel):
                                _inner.where = _sel.where
                        _inner.where = _patient_correlated_where(
                            _inner.where, _row_alias, _outer_pid
                        )
                        source_list = SQLSubquery(query=_inner)
                        _agg_element_is_json = True

            # ── Multi-source + aggregate: recursive CTE fold ──────────
            # DuckDB's list_reduce can't handle multi-source aggregates because
            # the lambda only has (acc, elem) params but the body references
            # aliases from ALL sources.  Use a recursive CTE that cross-joins
            # all sources and folds row-by-row.
            if len(_multi_source_info) > 1:
                # Translate the starting value
                starting_sql = None
                if agg.starting is not None:
                    starting_sql = self.translate(agg.starting, usage=ExprUsage.SCALAR)

                # Build cross-join FROM clause for all sources
                _all_from_parts = []
                for idx, (_ms_alias, _ms_from) in enumerate(_multi_source_info):
                    _ms_from = _fold_marker_swap(_ms_from, self.context)
                    # A definition source contributes the elements its metadata declares
                    # (FHIR4-86/87): a stored list / value rows are LIST-shaped, so every
                    # ELEMENT joins; only resource rows are a table. Deciding from the SQL
                    # text wrapped a list-valued define as ONE element, which folded the
                    # wrong multiplicity with no error (FHIR4-87).
                    _ms_plan = _fold_source_element_sql(
                        _ms_from,
                        self.context.definition_meta,
                        self._correlation_patient_alias(include_resource_alias=False),
                        where_is_reapplied=node.where is not None,
                    )
                    _rows_table = (
                        None if _ms_plan is not None else _fold_rows_source_table(_ms_from)
                    )
                    if _ms_plan is not None:
                        _arr_sql, _plan_is_json = _ms_plan
                        _agg_element_is_json = _agg_element_is_json or _plan_is_json
                    elif _rows_table is not None:
                        # A retrieve or a resource-rows define is a TABLE (patient_id,
                        # resource), not a list. Its elements are the patient's resources
                        # as JSON text, as in the single-source rows path; wrapped in a
                        # single-element array it used to be a binder error (FHIR4-78).
                        _row = f"__ms{idx}"
                        _elements = SQLFunctionCall(
                            name="list_transform",
                            args=[
                                SQLFunctionCall(
                                    name="list",
                                    args=[SQLQualifiedIdentifier(parts=[_row, "resource"])],
                                ),
                                SQLLambda(
                                    param="__agg_e",
                                    body=SQLCast(
                                        expression=SQLIdentifier(name="__agg_e"),
                                        target_type="VARCHAR",
                                    ),
                                ),
                            ],
                        )
                        _arr_sql = (
                            f"(SELECT COALESCE({_elements.to_sql()}, []) "
                            f"FROM {_rows_table} AS {_row} "
                            f"WHERE {_patient_correlated_where(None, _row, _outer_pid).to_sql()})"
                        )
                    # Extract the array expression for proper column-named unnest
                    elif isinstance(_ms_from, SQLFunctionCall) and _ms_from.name == "unnest":
                        _arr_sql = _ms_from.args[0].to_sql()
                    elif isinstance(_ms_from, SQLArray):
                        _arr_sql = _ms_from.to_sql()
                    else:
                        # Scalar or other expression: wrap in single-element array
                        _arr_sql = f"[{_ms_from.to_sql()}]"
                    _all_from_parts.append(f"unnest({_arr_sql}) AS __t{idx}({_ms_alias})")

                _xj_from = " CROSS JOIN ".join(_all_from_parts)
                _distinct_kw = "DISTINCT " if agg.distinct else ""
                _all_aliases = [a for a, _ in _multi_source_info]

                # Translate the aggregate body with proper alias mappings. Each
                # source alias is the working table's column that holds the
                # element of the current step (a plain column reference).
                _cur_cols = [f"__c{idx}" for idx in range(len(_multi_source_info))]

                # The query's WHERE and LET clauses apply to the cross-joined rows before
                # the fold sees them. The WHERE used to be dropped here, so the fold ran over
                # rows the query had excluded (FHIR4-73: `from (…) P, (…) Q where P > 1
                # aggregate …` folded every pair). A LET was never part of the fold: its
                # expression had been translated against the whole source list, so the body
                # answered `Referenced column "X" not found` (FHIR4-77). Each LET is one
                # derived-table level over the joined rows; the WHERE reads the source
                # aliases and every let as columns of the level it filters.
                _ms_lets, _ms_rows_from = _fold_let_levels(
                    _all_aliases, f"(SELECT * FROM {_xj_from}) AS __l0"
                )
                _ms_let_names = [n for n, _ in _ms_lets]
                _let_cols = [f"__c{len(_cur_cols) + i}" for i in range(len(_ms_lets))]
                # FHIR4-84: with no starting value the accumulator has no anchor to take a
                # type from, so the type comes from the BODY (see `_fold_body_cql_type`).
                _ms_body_type = _fold_body_cql_type(self, agg) if agg.starting is None else None
                self.context.push_scope()
                try:
                    self.context.add_alias(
                        accum_name,
                        ast_expr=SQLQualifiedIdentifier(parts=["__fold", "__acc"]),
                        # FHIR4-83: the accumulator's CQL type is its starting value's
                        # type, so the body's arithmetic dispatch sees a Quantity
                        # accumulator instead of guessing "temporal" from the peer.
                        # FHIR4-84: a no-start fold's accumulator type is its BODY's.
                        cql_type=_fold_start_cql_type(self.context, agg) or _ms_body_type,
                    )
                    for _ms_alias, _cur_col in zip(_all_aliases, _cur_cols, strict=True):
                        self.context.add_alias(
                            _ms_alias,
                            ast_expr=SQLQualifiedIdentifier(parts=["__fold", _cur_col]),
                            # FHIR4-83: a statically Quantity-typed element is a
                            # Quantity operand in the body's arithmetic.
                            cql_type=_fold_element_cql_type(self, node, _ms_alias),
                        )
                    for _let_alias, _cur_col in zip(_ms_let_names, _let_cols, strict=True):
                        self.context.add_alias(
                            _let_alias,
                            ast_expr=SQLQualifiedIdentifier(parts=["__fold", _cur_col]),
                        )
                    agg_body = self.translate(agg.expression, usage=ExprUsage.SCALAR)
                finally:
                    self.context.pop_scope()

                _body_sql = agg_body.to_sql()
                _start_sql = starting_sql.to_sql() if starting_sql else "NULL"

                if _ms_lets:
                    _where_sql = _fold_where_sql("__lw", _all_aliases + _ms_let_names)
                    _rows_inner = f"(SELECT {_distinct_kw}* FROM {_ms_rows_from}) AS __lw"
                    if _where_sql:
                        _rows_item = f"(SELECT * FROM {_rows_inner} WHERE {_where_sql}) AS __d"
                    else:
                        _rows_item = f"{_rows_inner[:-len(' AS __lw')]} AS __d"
                else:
                    _where_sql = _fold_where_sql("__d", _all_aliases)
                    _rows_item = (
                        f"(SELECT {_distinct_kw}* FROM (SELECT * FROM {_xj_from}) __src) __d"
                    )
                    if _where_sql:
                        _rows_item = f"{_rows_item} WHERE {_where_sql}"

                # The cross join of the sources becomes ONE list of structs in the
                # working table; the recursive term reads nothing else (WP-11).
                _items_fields = ", ".join(f"{a} := __d.{a}" for a in _all_aliases)
                _items_fields += "".join(f', "{n}" := __d."{n}"' for n in _ms_let_names)
                _items_sql = f"(SELECT list(struct_pack({_items_fields})) FROM {_rows_item})"
                # Recursive CTE for the multi-source fold, built as an SQL string.
                # The alias bindings above are AST nodes (SQLQualifiedIdentifier),
                # so the body expression is translated through the AST pipeline.
                # A list accumulator gets a list-typed anchor (FHIR4-73). A scalar starting
                # value is cast to ITS type (FHIR4-76): the working table's accumulator column
                # takes the anchor's type and every step is cast back to it.
                if _fold_start_is_typed_list(agg):
                    _anchor_sql = _fold_list_start_sql(agg)
                elif agg.starting is not None:
                    _anchor_sql = _fold_anchor_sql(
                        _start_sql,
                        _fold_accumulator_type(self.context, agg),
                    )
                else:
                    # FHIR4-84: no starting value — the aggregation result is initially null
                    # (CQL 1.5 §Aggregate Queries) and takes its type from the BODY. The fixed
                    # BIGINT anchor this path always used truncated a Decimal body exactly as
                    # the single-source element list did; a body whose type cannot be inferred
                    # keeps it.
                    _ms_anchor_type = _fold_body_accumulator_sql_type(_ms_body_type)
                    _anchor_sql = (
                        f"CAST(NULL AS {_ms_anchor_type})"
                        if _ms_anchor_type is not None
                        else f"CAST({_start_sql} AS BIGINT)"
                    )
                result = SQLRecursiveFold(
                    _fold_sql(
                        start_sql=_anchor_sql,
                        items_sql=_items_sql,
                        body_sql=_body_sql,
                        current=[
                            (
                                cur_col,
                                _FOLD_CUR_MULTI.format(
                                    alias=a, seed="{seed}", step="{step}"
                                ),
                            )
                            for a, cur_col in zip(_all_aliases, _cur_cols, strict=True)
                        ]
                        + [
                            (
                                cur_col,
                                _FOLD_CUR_MULTI.format(
                                    alias=n, seed="{seed}", step="{step}"
                                ),
                            )
                            for n, cur_col in zip(_ms_let_names, _let_cols, strict=True)
                        ],
                    )
                )
                if _fold_start_is_typed_list(agg):
                    result.result_type = "List<Any>"
            else:
                # ── Single-source aggregate ───────────────────────────────
                # Detect typed-list starting values.
                # DuckDB's list_reduce requires the lambda body return type to
                # match the element type (VARCHAR), but a list accumulator body
                # returns VARCHAR[] — a type mismatch that causes a runtime
                # error.  Route these through the same recursive-CTE fold used
                # for multi-source aggregates so the accumulator is typed as a
                # list from the outset.  (CQL §19.27)
                from ...parser.ast_nodes import Literal as _ASTLiteral
                _starting_is_typed_list = _fold_start_is_typed_list(agg)

                # FHIR4-84: a fold with NO starting value joins the SAME working-table lowering.
                # Its accumulator is typed from the BODY — which is the accumulator's own type,
                # because the body's result is what the next step reads — the anchor is a typed
                # NULL, and the query's LET/WHERE apply to the source rows exactly as they do
                # for a fold with a start. Before this the no-start fold was the only one left on
                # `list_reduce`, whose accumulator lives INSIDE the element list and is therefore
                # cast to the ELEMENT type on every step (`Coalesce(R, 0.0) + 0.5` over {1,2,3}
                # answered 0, where the same fold with `starting 0.0` answers 1.5), and whose
                # `let` was translated against the WHOLE source list (a binder error). A body
                # whose type cannot be inferred keeps the `list_reduce` lowering.
                #
                # A starting value goes through the working table for the same reason (FHIR4-76):
                # its accumulator column takes the starting value's type, whereas list_reduce
                # carries the accumulator inside the element list and rounds every step to the
                # element type.
                _fold_body_type = (
                    _fold_body_cql_type(self, agg) if agg.starting is None else None
                )
                _no_start_sql_type = _fold_body_accumulator_sql_type(_fold_body_type)
                _accumulator_is_list = _starting_is_typed_list or str(
                    _fold_body_type or ""
                ).startswith("List<")

                if (
                    _starting_is_typed_list
                    or agg.starting is not None
                    or _no_start_sql_type is not None
                ) and alias:
                    # ── Single-source fold over typed elements: recursive CTE ──
                    # source_list is the array expression (SQLArray or SQLFunctionCall).
                    source_list = _fold_marker_swap(source_list, self.context)
                    from ...translator.ast_helpers import ASTHelpersMixin as _AHM
                    source_list = _listify_tuple_projection(
                        source_list, share_array_reads=not self.context.audit_mode,
                    )
                    source_list = _correlate_inlined_aggregate_source(
                        source_list,
                        _AHM._select_has_patient_id.__get__(self, type(self)),
                        # The aggregate body binds the element alias (e.g. "I")
                        # as resource_alias, so correlate to the PATIENT alias,
                        # which is the enclosing "_patients AS _pt" scope.
                        self._correlation_patient_alias(include_resource_alias=False),
                    )
                    if _fold_plan is not None:
                        # A definition source contributes the elements its metadata declares
                        # (FHIR4-86): its stored list, its value rows or its resources.
                        _arr_sql, _plan_is_json = _fold_plan
                        _agg_element_is_json = _agg_element_is_json or _plan_is_json
                    elif isinstance(source_list, SQLArray):
                        _arr_sql = source_list.to_sql()
                    elif isinstance(source_list, SQLFunctionCall) and source_list.name == "unnest":
                        _arr_sql = source_list.args[0].to_sql()
                    elif isinstance(source_list, SQLCast) and source_list.target_type.endswith("[]"):
                        _arr_sql = source_list.to_sql()
                    elif _is_list_returning_sql(source_list):
                        _arr_sql = source_list.to_sql()
                    else:
                        # Scalar-shaped source: the fold iterates ONE element.
                        # A NULL scalar must iterate ZERO times — CQL 1.5
                        # §19.27: an aggregate over a null/empty list does not
                        # evaluate its body, and the result is the starting
                        # value. `unnest([NULL])` fabricates one row, so the
                        # body ran once against NULL and produced a phantom
                        # element (CMS136: every drug arm whose list extraction
                        # was NULL contributed a bogus interval, and the
                        # roll-out chain turned a 90-day supply into 210 days).
                        _scalar_src_sql = source_list.to_sql()
                        _arr_sql = (
                            f"CASE WHEN {_scalar_src_sql} IS NULL "
                            f"THEN CAST([] AS VARCHAR[]) "
                            f"ELSE [{_scalar_src_sql}] END"
                        )

                    _distinct_kw = "DISTINCT " if agg.distinct else ""

                    # The element list becomes ONE column of the working table; ``distinct``
                    # keeps its place (the list is built from the de-duplicated elements).
                    _elements_from = (
                        f"(SELECT {_distinct_kw}{alias} FROM unnest({_arr_sql}) AS __t0({alias}))"
                    )
                    # A LET clause is evaluated per element, one derived-table level each,
                    # and travels beside the element in the working table (FHIR4-77). It
                    # used to be translated against the WHOLE source list, so the body
                    # multiplied the list itself (`TRY([1, 2, 3] * 2)`).
                    _ss_lets, _ss_rows_from = _fold_let_levels([alias], f"{_elements_from} AS __l0")
                    _ss_let_names = [n for n, _ in _ss_lets]
                    if _ss_lets:
                        _ss_cols = ["__c0"] + [f"__c{1 + i}" for i in range(len(_ss_lets))]
                    else:
                        _ss_cols = ["__cur"]

                    self.context.push_scope()
                    try:
                        self.context.add_alias(
                            accum_name,
                            ast_expr=SQLQualifiedIdentifier(parts=["__fold", "__acc"]),
                            # FHIR4-83: the accumulator takes its starting value's CQL
                            # type (see the multi-source fold above). FHIR4-84: a fold with
                            # no starting value has no anchor to type it, so the BODY's type
                            # is the accumulator's type (its result is what the next step
                            # reads) — which is what lets a Quantity or Decimal accumulator
                            # reach the body's arithmetic dispatch at all.
                            cql_type=_fold_start_cql_type(self.context, agg)
                            or _fold_body_type,
                        )
                        # The element alias (and every let) is a working-table column for
                        # the current step (a plain column reference).
                        self.context.add_alias(
                            alias,
                            ast_expr=SQLQualifiedIdentifier(parts=["__fold", _ss_cols[0]]),
                            # FHIR4-83: a statically Quantity-typed element is a
                            # Quantity operand in the body's arithmetic.
                            cql_type=_fold_element_cql_type(self, node, alias),
                        )
                        for _let_alias, _col in zip(_ss_let_names, _ss_cols[1:], strict=True):
                            self.context.add_alias(
                                _let_alias,
                                ast_expr=SQLQualifiedIdentifier(parts=["__fold", _col]),
                            )
                        agg_body = self.translate(agg.expression, usage=ExprUsage.SCALAR)
                    finally:
                        self.context.pop_scope()

                    _body_sql = agg_body.to_sql()
                    # FHIR4-86: over a definition source the query's WHERE filters the
                    # define's ELEMENTS (and the let values computed from them), never the
                    # source select — that select is not part of the fold any more.
                    _plan_where = (
                        _fold_where_sql("__d", [alias] + _ss_let_names)
                        if _fold_plan is not None
                        else None
                    )
                    _plan_where_suffix = f" WHERE {_plan_where}" if _plan_where else ""
                    if _starting_is_typed_list:
                        _start_sql = _fold_list_start_sql(agg)
                    elif agg.starting is not None:
                        _start_sql = _fold_anchor_sql(
                            self.translate(agg.starting, usage=ExprUsage.SCALAR).to_sql(),
                            _fold_accumulator_type(self.context, agg),
                        )
                    else:
                        # FHIR4-84: no starting value — the aggregation result is initially
                        # null (CQL 1.5 §Aggregate Queries), and the null carries the
                        # accumulator type inferred from the body.
                        _start_sql = f"CAST(NULL AS {_no_start_sql_type})"
                    if _ss_lets:
                        _items_fields = f'"{alias}" := __d."{alias}"' + "".join(
                            f', "{n}" := __d."{n}"' for n in _ss_let_names
                        )
                        _top_suffix = f" AS __l{len(_ss_lets)}"
                        assert _ss_rows_from.endswith(_top_suffix)
                        _items_sql = (
                            f"(SELECT list(struct_pack({_items_fields})) "
                            f"FROM {_ss_rows_from[:-len(_top_suffix)]} AS __d"
                            f"{_plan_where_suffix})"
                        )
                        _current = [("__c0", _FOLD_CUR_MULTI.format(
                            alias=alias, seed="{seed}", step="{step}"))] + [
                            (col, _FOLD_CUR_MULTI.format(alias=n, seed="{seed}", step="{step}"))
                            for n, col in zip(_ss_let_names, _ss_cols[1:], strict=True)
                        ]
                    else:
                        _items_sql = (
                            f"(SELECT list({alias}) FROM {_elements_from} __d"
                            f"{_plan_where_suffix})"
                        )
                        _current = [("__cur", _FOLD_CUR_SINGLE)]
                    result = SQLRecursiveFold(
                        _fold_sql(
                            start_sql=_start_sql,
                            items_sql=_items_sql,
                            body_sql=_body_sql,
                            current=_current,
                        )
                    )
                    if _accumulator_is_list:
                        result.result_type = "List<Any>"
                else:
                    # ── Single-source aggregate WITHOUT a starting value whose BODY type is
                    # unknown (or without a source alias): the list_reduce shape ──
                    if _fold_plan is not None:
                        # FHIR4-86: list_reduce reads the definition's element LIST, not the
                        # (patient_id, resource) rows it used to be handed. The query's own
                        # WHERE still filters the ELEMENTS (the inline form always did).
                        _ns_alias = alias or "__fold_e"
                        _ns_list = _fold_plan[0]
                        _ns_where = _fold_where_sql("__d", [_ns_alias]) if alias else None
                        if _ns_where:
                            _ns_list = (
                                f"(SELECT list(__d.{_ns_alias}) FROM "
                                f"(SELECT {_ns_alias} FROM unnest({_ns_list}) "
                                f"AS __t0({_ns_alias})) AS __d WHERE {_ns_where})"
                            )
                        source_list = SQLRaw(_ns_list)
                        _agg_element_is_json = _agg_element_is_json or _fold_plan[1]
                    # Apply distinct/all modifiers
                    if agg.distinct:
                        source_list = SQLFunctionCall(name="list_distinct", args=[source_list])

                    # Translate the starting value
                    starting_sql = None
                    if agg.starting is not None:
                        starting_sql = self.translate(agg.starting, usage=ExprUsage.SCALAR)

                    # Translate the aggregation expression as a lambda body
                    # The body references both the accumulator and the iteration alias
                    _agg_lambda_x = f"_agg_x"  # accumulator param
                    _agg_lambda_y = f"_agg_y"  # element param
                    # JSON-element sources use the _lt_ prefix so Property
                    # access on the alias routes through fhirpath.
                    if _agg_element_is_json and alias:
                        _agg_lambda_y = f"_lt_{alias}"

                    self.context.push_scope()
                    try:
                        # Numeric starting value over a JSON-element fold:
                        # bind the accumulator alias as a DECIMAL cast so
                        # body arithmetic (`T + <CASE int>`) binds instead of
                        # `+(VARCHAR, INTEGER)`/`+(JSON, INTEGER)`.
                        _acc_binding = SQLIdentifier(name=_agg_lambda_x)
                        _acc_binding_is_decimal = False
                        if (
                            _agg_element_is_json
                            and isinstance(agg.starting, _ASTLiteral)
                            and isinstance(agg.starting.value, (int, float))
                            and not isinstance(agg.starting.value, bool)
                        ):
                            _acc_binding = SQLCast(
                                expression=_acc_binding,
                                target_type="DECIMAL(38,8)",
                                try_cast=True,
                            )
                            _acc_binding_is_decimal = True
                        self.context.add_alias(accum_name, ast_expr=_acc_binding)
                        if alias:
                            self.context.add_alias(alias, ast_expr=SQLIdentifier(name=_agg_lambda_y))
                        agg_body = self.translate(agg.expression, usage=ExprUsage.SCALAR)
                        if _acc_binding_is_decimal:
                            # DuckDB 2.0 binder: list_reduce over a VARCHAR
                            # list requires the lambda RETURN type to share a
                            # common super type with the element type — the
                            # DECIMAL arithmetic result must transport as
                            # VARCHAR (re-cast to DECIMAL on every fold
                            # iteration via the accumulator binding above;
                            # 1.5.x coerced silently, 2.0 refuses).
                            agg_body = SQLCast(
                                expression=agg_body,
                                target_type="VARCHAR",
                                try_cast=True,
                            )
                    finally:
                        self.context.pop_scope()

                    # Build list_reduce call
                    if starting_sql is not None:
                        # Prepend starting value so list_reduce uses it as initial accumulator
                        if _agg_element_is_json:
                            # Element list is VARCHAR (JSON resource text) —
                            # align the starting value's physical type so
                            # list_prepend does not binder-fail mixing
                            # INTEGER[]/VARCHAR[]. Numeric starts cast to
                            # VARCHAR: the element list is VARCHAR[] and the
                            # fold lambda transports its (internally DECIMAL)
                            # result as VARCHAR too — keeping every list
                            # element VARCHAR is what makes duckdb 2.0's
                            # common-super-type binder accept the fold.
                            starting_sql = SQLCast(
                                expression=starting_sql,
                                target_type="VARCHAR",
                                try_cast=True,
                            )
                        source_with_start = SQLFunctionCall(
                            name="list_prepend",
                            args=[starting_sql, source_list],
                        )
                        result = SQLFunctionCall(
                            name="list_reduce",
                            args=[source_with_start, SQLLambda2(params=[_agg_lambda_x, _agg_lambda_y], body=agg_body)],
                        )
                    else:
                        # No starting value — per CQL §19.27, accumulator is initialized to null.
                        # Prepend NULL as initial value for list_reduce.
                        source_with_null = SQLFunctionCall(
                            name="list_prepend",
                            args=[SQLNull(), source_list],
                        )
                        result = SQLFunctionCall(
                            name="list_reduce",
                            args=[source_with_null, SQLLambda2(params=[_agg_lambda_x, _agg_lambda_y], body=agg_body)],
                        )

        # For boolean context, check if result exists
        if usage == ExprUsage.BOOLEAN:
            # Restore resource_alias before returning
            self.context.resource_alias = _saved_resource_alias
            # Check if result is a scalar expression (CASE, function call, etc.)
            # For scalars, use IS NOT NULL instead of array_length
            if isinstance(result, (SQLCase, SQLFunctionCall, SQLLiteral, SQLBinaryOp)):
                return SQLBinaryOp(
                    left=result,
                    operator="IS NOT",
                    right=SQLNull(),
                )
            # For array/list expressions, use array_length > 0
            return SQLBinaryOp(
                left=SQLFunctionCall(name="array_length", args=[result]),
                operator=">",
                right=SQLLiteral(value=0),
            )

        # Restore resource_alias
        self.context.resource_alias = _saved_resource_alias
        return result
