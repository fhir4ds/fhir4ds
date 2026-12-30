"""
CTE Management mixin for CQLToSQLTranslator.

This module contains methods responsible for creating, wrapping, and
normalizing Common Table Expressions (CTEs) during CQL-to-SQL translation.
The ``CTEManagerMixin`` class is intended to be used as a mixin with
``CQLToSQLTranslator`` and relies on attributes (``self._context``,
``self._retrieve_ctes``, etc.) initialised by the translator's ``__init__``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from ..translator.types import SQLExpression, SQLSelect, SQLJoin, SQLRetrieveCTE
    from ..translator.context import DefinitionMeta



def _derived_from_is_patient_independent(derived) -> bool:
    """True when a derived-table source cannot supply a ``patient_id`` column.

    Two shapes reach a definition CTE's FROM as a derived table and carry no patient key:

    * a projection with NO FROM at all — the ``_lt_unnest`` shape (d3-EXPLORER QA-D3E-003);
    * an ELEMENT source, ``SELECT unnest AS A FROM unnest(<list>)`` (FHIR4-96): the only
      "table" is an ``unnest`` function call, so the alias names an element of a list, not a
      patient's row.

    Neither may be qualified as ``<alias>.patient_id``; the definition CTE cross-joins
    ``_patients`` and projects ``_pt.patient_id`` instead.
    """
    from ..translator.types import SQLAlias, SQLFunctionCall, SQLSelect  # noqa: PLC0415

    if not isinstance(derived, SQLSelect):
        return False
    from_clause = derived.from_clause
    if from_clause is None:
        return True
    if isinstance(from_clause, SQLAlias):
        from_clause = from_clause.expr
    return isinstance(from_clause, SQLFunctionCall) and (
        (from_clause.name or "").lower() == "unnest"
    )


def _flatten_audit_tree(expr: "SQLExpression") -> "SQLExpression":
    """Flatten nested audit_or/audit_and chains into a single flat struct_pack.

    DuckDB SQL macros use textual substitution.  A 7-level nested audit_or chain
    causes each leaf expression to appear 4^6 = 4096 times in the expanded SQL,
    making the DuckDB planner hang.

    This function collects all leaf terms and generates a flat struct_pack:

        struct_pack(
            result   := term1.result OR term2.result OR ...,
            evidence := CASE WHEN term1.result THEN term1.evidence ... END
        )

    Each leaf term appears at most 2-3 times → linear expansion.
    """
    from ..translator.types import (  # noqa: PLC0415
        SQLArray, SQLAuditStruct, SQLBinaryOp, SQLCase, SQLFunctionCall,
        SQLRaw, SQLStructFieldAccess,
    )

    _OR_OPS = {"audit_or", "audit_or_all"}
    _AND_OP = "audit_and"
    _FLATTENABLE = _OR_OPS | {_AND_OP}

    if not isinstance(expr, SQLFunctionCall) or expr.name not in _FLATTENABLE:
        return expr

    top_op = expr.name

    # Collect all leaf terms by iterating the same-operator chain
    terms: list[SQLExpression] = []
    stack = [expr]
    while stack:
        node = stack.pop()
        if isinstance(node, SQLFunctionCall) and node.name == top_op:
            # Push right first so left is processed first (preserves order)
            stack.append(node.args[1])
            stack.append(node.args[0])
        else:
            terms.append(node)

    if len(terms) <= 2:
        # Nothing to flatten (would be the same as the original 2-arg macro call)
        return expr

    term_sqls = [t.to_sql() for t in terms]

    if top_op in _OR_OPS:
        # Build OR chain of .result from each term
        result_parts = [SQLStructFieldAccess(expr=t, field_name="result") for t in terms]
        result_ast: SQLExpression = result_parts[0]
        for rp in result_parts[1:]:
            result_ast = SQLBinaryOp(operator="OR", left=result_ast, right=rp)

        if top_op == "audit_or_all":
            # Concat evidence from all branches
            evidence_ast: SQLExpression = SQLFunctionCall(
                name="COALESCE",
                args=[SQLStructFieldAccess(expr=terms[0], field_name="evidence"), SQLArray()],
            )
            for t in terms[1:]:
                evidence_ast = SQLFunctionCall(
                    name="list_distinct",
                    args=[SQLFunctionCall(
                        name="list_concat",
                        args=[evidence_ast, SQLFunctionCall(
                            name="COALESCE",
                            args=[SQLStructFieldAccess(expr=t, field_name="evidence"), SQLArray()],
                        )],
                    )]
                )
        else:
            # True-branch strategy: pick the first true branch's evidence
            when_clauses = [
                (SQLStructFieldAccess(expr=t, field_name="result"),
                 SQLFunctionCall(name="COALESCE", args=[SQLStructFieldAccess(expr=t, field_name="evidence"), SQLArray()]))
                for t in terms[:-1]
            ]
            evidence_ast = SQLCase(
                when_clauses=when_clauses,
                else_clause=SQLFunctionCall(
                    name="COALESCE",
                    args=[SQLStructFieldAccess(expr=terms[-1], field_name="evidence"), SQLArray()],
                ),
            )
    else:
        # audit_and: ALL must be true; concat all evidence
        result_parts = [SQLStructFieldAccess(expr=t, field_name="result") for t in terms]
        result_ast = result_parts[0]
        for rp in result_parts[1:]:
            result_ast = SQLBinaryOp(operator="AND", left=result_ast, right=rp)
        evidence_ast = SQLFunctionCall(
            name="COALESCE",
            args=[SQLStructFieldAccess(expr=terms[0], field_name="evidence"), SQLArray()],
        )
        for t in terms[1:]:
            evidence_ast = SQLFunctionCall(
                name="list_distinct",
                args=[SQLFunctionCall(
                    name="list_concat",
                    args=[evidence_ast, SQLFunctionCall(
                        name="COALESCE",
                        args=[SQLStructFieldAccess(expr=t, field_name="evidence"), SQLArray()],
                    )],
                )]
            )

    return SQLAuditStruct(result_expr=result_ast, evidence_expr=evidence_ast)


def generate_function_cte_name(func_name: str, cql_def_name: str) -> str:
    """Generate a deterministic, collision-resistant CTE name for a promoted function.

    Uses a short hash suffix to avoid collisions from long definition names
    that would otherwise clash after truncation.

    Args:
        func_name: The CQL function name (without library prefix).
        cql_def_name: The CQL definition name of the source.

    Returns:
        A deterministic CTE name like ``_fn_funcName_defName_abc123``.
    """
    import hashlib
    safe_name = cql_def_name.replace(' ', '_').replace(':', '')
    name_hash = hashlib.md5(safe_name.encode()).hexdigest()[:6]
    return f"_fn_{func_name}_{safe_name[:32]}_{name_hash}"


def canonical_promotion_source(source_name: str, context) -> str:
    """Canonicalize a source-CTE label for promoted-function key matching.

    Retrieve CTE names are emitted by ``build_retrieve_cte`` in the
    URL-to-name canonical form (``"Type: <valueset CQL name>"`` — it
    reverse-lookups the valueset URL in ``context.valuesets``). Some alias
    registration paths, however, record the symbol ``cte_name`` in the raw
    URL form (``"Type: http://cts.nlm.nih.gov/fhir/ValueSet/<oid>"``).
    Promoted-function keys use the canonical form, so a consumer reading the
    symbol must canonicalize before the ``(func, source)`` lookup or the
    promotion silently misses (CMS2: medicationRequestPeriod's ~4,000-copy
    inline expansion survived promotion for exactly this reason).

    Canonicalization mirrors build_retrieve_cte's naming: URL segment after
    the last '/' reverse-mapped through context.valuesets.
    """
    prefix, sep, url = source_name.rpartition(": ")
    if not sep or not url.startswith("http"):
        return source_name
    valuesets = getattr(context, "valuesets", None) or {}
    for name, vs_url in valuesets.items():
        if vs_url == url:
            return f"{prefix}: {name}"
    return source_name




_AGGREGATE_FUNCTION_NAMES = frozenset({
    "list", "count", "sum", "min", "max", "avg", "string_agg",
    "bool_and", "bool_or", "array_agg", "json_group_array",
})


def _expr_contains_aggregate(node) -> bool:
    """True when the SQL subtree contains a bare aggregate function call.

    Used to decide GROUP BY when patient_id is prepended to a select whose
    value columns aggregate over the source rows.

    Subqueries are NOT entered: an aggregate inside a nested SELECT belongs to
    that subquery, not to the enclosing select. Counting it made the enclosing
    select look like an aggregate query, so ``GROUP BY patient_id`` was added
    while the value expression still correlated to the source row — DuckDB
    then rejected the correlated column ("column \\"resource\\" must appear in
    the GROUP BY clause"), which is how every ``Encounter.claimDiagnosis()``
    define (CQL 1.5 let-bound claim + nested subquery over Claim) failed
    (CMS1017).
    """
    stack = [node]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in seen:
            continue
        seen.add(id(cur))
        name = getattr(cur, "name", None)
        if isinstance(name, str) and name.lower() in _AGGREGATE_FUNCTION_NAMES:
            return True
        if isinstance(cur, (list, tuple)):
            stack.extend(cur)
            continue
        if cur is not node and type(cur).__name__ == "SQLSelect":
            continue
        for f in getattr(cur, "__dataclass_fields__", {}):
            stack.append(getattr(cur, f, None))
    return False

class CTEManagerMixin:
    """Mixin providing CTE management methods for CQLToSQLTranslator."""

    # ------------------------------------------------------------------
    # Small utility helpers
    # ------------------------------------------------------------------

    def _get_deduplicated_retrieve_ctes(self) -> List[SQLRetrieveCTE]:
        """
        Get deduplicated retrieve CTEs.

        Returns:
            List of SQLRetrieveCTE objects with duplicates removed.
        """
        return deduplicate_retrieve_ctes(self._retrieve_ctes)

    @staticmethod
    def _unique_cte_name(name: str, seen_lower: dict) -> str:
        """Return a CTE name unique under case-insensitive comparison.

        DuckDB treats CTE names case-insensitively even when double-quoted.
        If *name* collides (e.g. ``"date"`` vs ``"Date"``), append a numeric
        suffix to the later occurrence.
        """
        key = name.lower()
        if key not in seen_lower:
            seen_lower[key] = name
            return name
        suffix = 1
        while f"{name}_{suffix}".lower() in seen_lower:
            suffix += 1
        unique = f"{name}_{suffix}"
        seen_lower[unique.lower()] = unique
        return unique

    def _is_known_cte(self, cte_name: str, existing_ctes: dict = None) -> bool:
        """Check if a name refers to a registered CTE (retrieve or otherwise)."""
        if existing_ctes and cte_name in existing_ctes:
            return True
        return any(c.name == cte_name for c in self._retrieve_ctes)

    def _rewrite_cte_references(self, expr: Any, name_map: Dict[str, str]) -> Any:
        """Rewrite CTE references in a SQL AST without round-tripping through SQL strings."""
        return self._rewrite_cte_references_impl(expr, name_map, None)

    def _rewrite_cte_references_impl(self, expr: Any, name_map: Dict[str, str],
                                     _bound_aliases) -> Any:
        if expr is None or not name_map:
            return expr

        # QA-D9E-001 (v0.0.26 D9 EXPLORER): a query alias that shadows a
        # definition name (``exists ([Proc] E where E.performed ...)`` with a
        # define also named "E") must NOT be rewritten — the alias-qualified
        # reference is locally bound, not a CTE reference. Collect every
        # alias bound anywhere in this expression and skip qualified rewrites
        # whose first part matches one. Unaliased join tables keep their
        # CTE-name references rewritable (alias=None below).
        if _bound_aliases is None:
            _bound_aliases = set()

        def _collect_aliases(node, _depth: int = 0):
            # Generic walk (QA-D9E-001 doctrine, mirrors
            # _collect_defined_aliases): iterate dataclass fields so no
            # select hides behind an unhandled node type.
            if _depth > 200 or node is None:
                return
            if isinstance(node, SQLSelect):
                fc = node.from_clause
                if isinstance(fc, SQLAlias) and fc.alias:
                    _bound_aliases.add(fc.alias)
                for j in (node.joins or []):
                    if getattr(j, "alias", None):
                        _bound_aliases.add(j.alias)
            elif isinstance(node, SQLJoin):
                if getattr(node, "alias", None):
                    _bound_aliases.add(node.alias)
            for f in getattr(node, "__dataclass_fields__", {}):
                child = getattr(node, f, None)
                if isinstance(child, (list, tuple)):
                    for c in child:
                        if c is not None:
                            _collect_aliases(c, _depth + 1)
                elif child is not None:
                    _collect_aliases(child, _depth + 1)

        from ..translator.types import (
            SQLAlias,
            SQLArray,
            SQLAuditStruct,
            SQLBinaryOp,
            SQLCast,
            SQLCase,
            SQLExcept,
            SQLEvidenceItem,
            SQLExists,
            SQLExtract,
            SQLFunctionCall,
            SQLIdentifier,
            SQLInterval,
            SQLIntersect,
            SQLJoin,
            SQLLambda,
            SQLList,
            SQLNamedArg,
            SQLQualifiedIdentifier,
            SQLSelect,
            SQLStructFieldAccess,
            SQLSubquery,
            SQLUnaryOp,
            SQLUnion,
            SQLWindowFunction,
        )

        if not _bound_aliases:
            _collect_aliases(expr)

        if isinstance(expr, tuple) and len(expr) == 2:
            return (self._rewrite_cte_references_impl(expr[0], name_map, _bound_aliases), expr[1])

        if isinstance(expr, SQLIdentifier):
            if expr.quoted and expr.name in name_map:
                return SQLIdentifier(name=name_map[expr.name], quoted=True)
            return expr

        if isinstance(expr, SQLQualifiedIdentifier):
            if not expr.parts:
                return expr
            first_part = expr.parts[0]
            normalized_first = (
                first_part[1:-1]
                if isinstance(first_part, str) and first_part.startswith('"') and first_part.endswith('"')
                else first_part
            )
            if normalized_first in _bound_aliases:
                # Locally bound alias (query alias shadowing a definition
                # name) — never a CTE reference.
                return expr
            replacement = name_map.get(normalized_first)
            if replacement is None:
                return expr
            rewritten_first = (
                f'"{replacement}"'
                if isinstance(first_part, str) and first_part.startswith('"') and first_part.endswith('"')
                else replacement
            )
            return SQLQualifiedIdentifier(parts=[rewritten_first, *expr.parts[1:]])

        if isinstance(expr, SQLFunctionCall):
            return SQLFunctionCall(
                name=expr.name,
                args=[self._rewrite_cte_references_impl(arg, name_map, _bound_aliases) for arg in expr.args],
                distinct=expr.distinct,
                order_by=[
                    (self._rewrite_cte_references_impl(order_expr, name_map, _bound_aliases), direction)
                    for order_expr, direction in expr.order_by
                ] if expr.order_by else None,
            )

        if isinstance(expr, SQLBinaryOp):
            return SQLBinaryOp(
                operator=expr.operator,
                left=self._rewrite_cte_references_impl(expr.left, name_map, _bound_aliases),
                right=self._rewrite_cte_references_impl(expr.right, name_map, _bound_aliases),
            )

        if isinstance(expr, SQLUnaryOp):
            return SQLUnaryOp(
                operator=expr.operator,
                operand=self._rewrite_cte_references_impl(expr.operand, name_map, _bound_aliases),
                prefix=expr.prefix,
            )

        if isinstance(expr, SQLCase):
            return SQLCase(
                when_clauses=[
                    (
                        self._rewrite_cte_references_impl(condition, name_map, _bound_aliases),
                        self._rewrite_cte_references_impl(result, name_map, _bound_aliases),
                    )
                    for condition, result in expr.when_clauses
                ],
                else_clause=self._rewrite_cte_references_impl(expr.else_clause, name_map, _bound_aliases)
                if expr.else_clause else None,
                operand=self._rewrite_cte_references_impl(expr.operand, name_map, _bound_aliases)
                if expr.operand else None,
            )

        if isinstance(expr, SQLArray):
            return SQLArray(
                elements=[self._rewrite_cte_references_impl(elem, name_map, _bound_aliases) for elem in expr.elements]
            )

        if isinstance(expr, SQLList):
            return SQLList(
                items=[self._rewrite_cte_references_impl(item, name_map, _bound_aliases) for item in expr.items]
            )

        if isinstance(expr, SQLLambda):
            return SQLLambda(
                param=expr.param,
                body=self._rewrite_cte_references_impl(expr.body, name_map, _bound_aliases),
            )

        if isinstance(expr, SQLAlias):
            return SQLAlias(
                expr=self._rewrite_cte_references_impl(expr.expr, name_map, _bound_aliases),
                alias=expr.alias,
                implicit_alias=expr.implicit_alias,
            )

        if isinstance(expr, SQLInterval):
            return SQLInterval(
                low=self._rewrite_cte_references_impl(expr.low, name_map, _bound_aliases) if expr.low else None,
                high=self._rewrite_cte_references_impl(expr.high, name_map, _bound_aliases) if expr.high else None,
                low_closed=expr.low_closed,
                high_closed=expr.high_closed,
            )

        if isinstance(expr, SQLCast):
            return SQLCast(
                expression=self._rewrite_cte_references_impl(expr.expression, name_map, _bound_aliases),
                target_type=expr.target_type,
                try_cast=expr.try_cast,
            )

        if isinstance(expr, SQLJoin):
            return SQLJoin(
                join_type=expr.join_type,
                table=self._rewrite_cte_references_impl(expr.table, name_map, _bound_aliases),
                alias=expr.alias,
                on_condition=self._rewrite_cte_references_impl(expr.on_condition, name_map, _bound_aliases)
                if expr.on_condition else None,
            )

        if isinstance(expr, SQLSelect):
            return SQLSelect(
                columns=[
                    self._rewrite_cte_references_impl(col, name_map, _bound_aliases)
                    for col in (expr.columns or [])
                ],
                from_clause=self._rewrite_cte_references_impl(expr.from_clause, name_map, _bound_aliases)
                if expr.from_clause else None,
                joins=[
                    self._rewrite_cte_references_impl(join, name_map, _bound_aliases)
                    for join in (expr.joins or [])
                ],
                where=self._rewrite_cte_references_impl(expr.where, name_map, _bound_aliases)
                if expr.where else None,
                group_by=[
                    self._rewrite_cte_references_impl(group_expr, name_map, _bound_aliases)
                    for group_expr in expr.group_by
                ] if expr.group_by else None,
                having=self._rewrite_cte_references_impl(expr.having, name_map, _bound_aliases)
                if expr.having else None,
                order_by=[
                    (self._rewrite_cte_references_impl(order_expr, name_map, _bound_aliases), direction)
                    for order_expr, direction in expr.order_by
                ] if expr.order_by else None,
                limit=expr.limit,
                distinct=expr.distinct,
                distinct_on=expr.distinct_on,
            )

        if isinstance(expr, SQLSubquery):
            return SQLSubquery(
                query=self._rewrite_cte_references_impl(expr.query, name_map, _bound_aliases),
            )

        if isinstance(expr, SQLExists):
            return SQLExists(
                subquery=self._rewrite_cte_references_impl(expr.subquery, name_map, _bound_aliases),
            )

        if isinstance(expr, SQLUnion):
            return SQLUnion(
                operands=[self._rewrite_cte_references_impl(op, name_map, _bound_aliases) for op in expr.operands],
                distinct=expr.distinct,
            )

        if isinstance(expr, SQLIntersect):
            return SQLIntersect(
                operands=[self._rewrite_cte_references_impl(op, name_map, _bound_aliases) for op in expr.operands],
            )

        if isinstance(expr, SQLExcept):
            return SQLExcept(
                operands=[self._rewrite_cte_references_impl(op, name_map, _bound_aliases) for op in expr.operands],
            )

        if isinstance(expr, SQLExtract):
            return SQLExtract(
                extract_field=expr.extract_field,
                source=self._rewrite_cte_references_impl(expr.source, name_map, _bound_aliases)
                if expr.source else None,
            )

        if isinstance(expr, SQLNamedArg):
            return SQLNamedArg(
                name=expr.name,
                value=self._rewrite_cte_references_impl(expr.value, name_map, _bound_aliases)
                if expr.value else None,
            )

        if isinstance(expr, SQLStructFieldAccess):
            return SQLStructFieldAccess(
                expr=self._rewrite_cte_references_impl(expr.expr, name_map, _bound_aliases),
                field_name=expr.field_name,
            )

        if isinstance(expr, SQLWindowFunction):
            return SQLWindowFunction(
                function=expr.function,
                function_args=[
                    self._rewrite_cte_references_impl(arg, name_map, _bound_aliases)
                    for arg in expr.function_args
                ],
                partition_by=[
                    self._rewrite_cte_references_impl(partition_expr, name_map, _bound_aliases)
                    for partition_expr in expr.partition_by
                ],
                order_by=[
                    (self._rewrite_cte_references_impl(order_expr, name_map, _bound_aliases), direction)
                    for order_expr, direction in expr.order_by
                ],
                frame_clause=expr.frame_clause,
            )

        if isinstance(expr, SQLEvidenceItem):
            return SQLEvidenceItem(
                target=self._rewrite_cte_references_impl(expr.target, name_map, _bound_aliases),
                attribute=self._rewrite_cte_references_impl(expr.attribute, name_map, _bound_aliases),
                value=self._rewrite_cte_references_impl(expr.value, name_map, _bound_aliases),
                operator_str=expr.operator_str,
                threshold=self._rewrite_cte_references_impl(expr.threshold, name_map, _bound_aliases),
                trace=list(expr.trace),
            )

        if isinstance(expr, SQLAuditStruct):
            return SQLAuditStruct(
                result_expr=self._rewrite_cte_references_impl(expr.result_expr, name_map, _bound_aliases),
                evidence_expr=self._rewrite_cte_references_impl(expr.evidence_expr, name_map, _bound_aliases),
            )

        return expr

    # ------------------------------------------------------------------
    # Core CTE wrapping
    # ------------------------------------------------------------------

    _SCALAR_AGGREGATE_FUNCS = frozenset({
        "count", "sum", "avg", "min", "max", "median", "mode",
        "bool_and", "bool_or", "product",
        "stddev_samp", "stddev_pop", "var_samp", "var_pop",
        "any_value", "arg_min", "arg_max", "first", "last",
    })

    @classmethod
    def _is_scalar_aggregate_select(cls, select: "SQLSelect") -> bool:
        """True when a single-column SELECT projects a row aggregate.

        Such selects are per-patient scalar aggregate subqueries whose outer
        correlation (`_pt`) is intentional; the UNKNOWN-shape unwrap + alias
        rewrite in `_wrap_definition_cte` must not touch them.
        """
        from ..translator.types import SQLFunctionCall

        cols = select.columns or []
        if len(cols) != 1:
            return False

        def _contains_agg(expr) -> bool:
            if isinstance(expr, SQLFunctionCall):
                if expr.name.lower() in cls._SCALAR_AGGREGATE_FUNCS:
                    return True
                return any(_contains_agg(a) for a in (expr.args or []))
            from ..translator.types import SQLAlias as _SQLAlias, SQLCase, SQLCast
            if isinstance(expr, _SQLAlias):
                return _contains_agg(expr.expr)
            if isinstance(expr, SQLCase):
                for when, then in expr.when_clauses or []:
                    if _contains_agg(then):
                        return True
                return _contains_agg(expr.else_clause) if expr.else_clause is not None else False
            if isinstance(expr, SQLCast):
                return _contains_agg(expr.expression)
            return False

        from ..translator.types import SQLAlias as _SQLAliasCol
        return _contains_agg(cols[0].expr if isinstance(cols[0], _SQLAliasCol) else cols[0])

    def _fix_stale_pt_references(self, sql_ast: "SQLExpression", from_alias: str) -> "SQLExpression":
        """Re-anchor stale top-level ``_pt`` references for a CTE whose FROM
        is a table/subquery alias (no ``_pt`` in scope).

        Two behaviors (CMS129):
        - Nested scopes inside the FROM subquery keep their ``_pt`` refs —
          those bind to the patient context. If any exist, give them a real
          ``_pt`` by joining the patients table laterally
          (``FROM _patients _pt CROSS JOIN LATERAL (<subq>) AS <alias>``).
          Rewriting them to the FROM alias instead breaks inner correlations
          (the inner scope cannot see its own wrapper alias —
          ``PSATest.patient_id = LastPSATest.patient_id`` binder error).
        - Otherwise rewrite ONLY the top-level ``_pt.X`` refs (columns,
          WHERE, ORDER BY, HAVING) to ``<from_alias>.X``; nested subquery
          scopes are left untouched.
        """
        from ..translator.types import (
            SQLSelect, SQLAlias, SQLIdentifier, SQLJoin,
            SQLSubquery, SQLExists, SQLBinaryOp, SQLUnaryOp,
            SQLFunctionCall, SQLCase, SQLQualifiedIdentifier,
        )

        def _has_nested_pt_ref(node) -> bool:
            stack = [node]
            seen = set()
            while stack:
                cur = stack.pop()
                if cur is None or id(cur) in seen:
                    continue
                seen.add(id(cur))
                if isinstance(cur, SQLQualifiedIdentifier) and cur.parts and cur.parts[0] == "_pt":
                    return True
                if isinstance(cur, (list, tuple)):
                    stack.extend(cur)
                    continue
                for f in getattr(cur, "__dataclass_fields__", {}):
                    stack.append(getattr(cur, f, None))
            return False

        if not isinstance(sql_ast, SQLSelect):
            # Union-style operands arrive as subqueries: unwrap, fix, re-wrap.
            if isinstance(sql_ast, SQLSubquery) and isinstance(sql_ast.query, SQLSelect):
                return SQLSubquery(query=self._fix_stale_pt_references(sql_ast.query, from_alias))
            return sql_ast

        fc = sql_ast.from_clause
        # Split by FROM shape:
        # - FROM <subquery> AS a: `_pt` refs INSIDE the subquery keep their
        #   patient-context meaning — re-anchor by joining _patients laterally
        #   (rewriting them to `a` breaks them: the inner scope cannot see
        #   its own wrapper alias — CMS129).
        # - Otherwise (bare CTE reference, or subquery without internal _pt
        #   refs): deep-rewrite `_pt` -> `a`. The CTE/subquery rows are
        #   patient-keyed, so nested patient references resolve correctly
        #   through `a.patient_id` (NHSNGlycemic relies on this).
        from ..translator.types import SQLSubquery as _SubQ, SQLSelect as _SelQ
        if (
            isinstance(fc, SQLAlias)
            and isinstance(fc.expr, (_SubQ, _SelQ))
            and _has_nested_pt_ref(fc.expr)
        ):
            # The lateral now exposes its own patient_id (e.g. a rehydrated
            # rows source `SELECT patient_id, resource FROM "<CTE>" AS sub`);
            # bare top-level `patient_id` column projections would be
            # AMBIGUOUS between `_pt` and the lateral alias — qualify them
            # to `_pt.patient_id` (CMS136 "Encounter During Initiation
            # Phase" Binder Error).
            from ..translator.ast_utils import replace_qualified_alias as _rqa_nop
            _fixed_cols = []
            for _c in (sql_ast.columns or []):
                _ce = _c.expr if isinstance(_c, SQLAlias) else _c
                if isinstance(_ce, SQLIdentifier) and _ce.name == "patient_id" and not _ce.quoted:
                    if isinstance(_c, SQLAlias):
                        _fixed_cols.append(SQLAlias(
                            expr=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                            alias=_c.alias,
                        ))
                    else:
                        _fixed_cols.append(SQLQualifiedIdentifier(parts=["_pt", "patient_id"]))
                else:
                    _fixed_cols.append(_c)
            return SQLSelect(
                columns=_fixed_cols,
                from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
                joins=list(sql_ast.joins or []) + [
                    SQLJoin(join_type="CROSS JOIN LATERAL", table=fc.expr, alias=fc.alias)
                ],
                where=sql_ast.where,
                group_by=sql_ast.group_by,
                having=sql_ast.having,
                order_by=sql_ast.order_by,
                distinct=sql_ast.distinct,
                distinct_on=sql_ast.distinct_on,
                limit=sql_ast.limit,
            )

        # Patient-keyed FROM: deep-rewrite every `_pt.X` (nested scopes
        # included) to `<from_alias>.X` — the rows carry patient_id, so
        # nested patient references are correct through the alias.
        from ..translator.ast_utils import replace_qualified_alias as _rqa_deep
        return _rqa_deep(sql_ast, "_pt", from_alias)


    def _wrap_definition_cte(
        self,
        name: str,
        sql_ast: SQLExpression,
        meta: "DefinitionMeta",
    ) -> "SQLSelect":
        """
        Wrap a definition's SQL AST into a patient-scoped CTE based on its row shape.

        This is the core CTE wrapping method that uses metadata to mechanically
        determine the wrapping strategy - NO string inspection.

        Args:
            name: The definition name.
            sql_ast: The translated SQL expression AST.
            meta: The DefinitionMeta containing shape, cql_type, etc.

        Returns:
            SQLSelect AST node representing the CTE body.
        """
        from ..translator.context import RowShape
        from ..translator.types import (
            SQLSelect, SQLAlias, SQLIdentifier, SQLQualifiedIdentifier,
            SQLBinaryOp, SQLJoin, SQLUnion, SQLIntersect, SQLExcept,
            SQLStructFieldAccess, SQLSubquery, SQLCase, SQLAuditStruct, SQLArray, SQLCast
        )

        # Generate JOINs for any CTE references tracked during translation
        joins = self._generate_joins_for_definition(name)

        if meta.shape == RowShape.PATIENT_SCALAR:
            # Scalar values need to be wrapped with patient_id from _patients
            if meta.is_predicate_boolean:
                from ..translator.types import SQLFunctionCall, SQLRaw
                # audit_and/or/not/leaf/or_all are already-complete audit struct trees —
                # skip the pre-compute CTE and use them directly (they carry their own
                # result + evidence semantics).
                # audit_comparison is NOT included here: it needs the pre-compute CTE so
                # that downstream compound definitions can use EXISTS(SELECT 1 FROM precte)
                # to correctly filter patients.  Without the pre-compute CTE, the audit
                # CTE returns ALL patients and compound definitions see everyone as True.
                _audit_fn_names = {"audit_and", "audit_or", "audit_or_all", "audit_not", "audit_leaf"}
                # audit_comparison also returns a struct, so its result must be extracted
                # when it appears in a WHERE clause (e.g. in the pre-compute CTE).
                _audit_struct_names = _audit_fn_names | {"audit_comparison"}
                should_flatten_audit_expr = False

                if self._context.audit_mode and self._context.audit_expressions:
                    # Audit mode: Use a two-CTE approach.
                    #
                    # Problem: complex correlated EXISTS subqueries inside audit_leaf(EXISTS(...))
                    # cause DuckDB's query binder to hang when the SQL contains many CTEs.
                    # DuckDB can plan WHERE EXISTS(...) efficiently as a semi-join, but the
                    # same expression inside a scalar projection (audit_leaf column) triggers
                    # exponential join-ordering work.
                    #
                    # Fix: Pre-compute which patients satisfy the condition in a non-audit CTE
                    # (using the fast WHERE EXISTS semi-join path), then have the audit CTE do
                    # a simple lookup: audit_leaf(EXISTS(SELECT 1 FROM precompute WHERE ...)).
                    #
                    # If the expression is already an audit_and/audit_or tree (it carries its own
                    # struct semantics), skip the pre-compute step and use it directly.
                    audit_expr = self._correlate_exists_ast(sql_ast, outer_alias="_pt")
                    is_already_audit = (
                        isinstance(audit_expr, SQLFunctionCall)
                        and audit_expr.name in _audit_fn_names
                    )

                    # QA-D9H-001 (v0.0.26 D9 HISTORIAN): resolve the
                    # definition's transitive dependencies so referenced
                    # definitions' evidence filters merge into this meta
                    # (count-based criteria defines store theirs at their own
                    # wrap time; a `X AND (CountDef >= N)` boolean would
                    # otherwise cite every valueset member). Runs BEFORE the
                    # is_already_audit short-circuit — audit_and/or trees
                    # take that path. In POPULATION mode also adopt the
                    # transitive source resource CTEs (population evidence
                    # collection reads them from this meta); in FULL mode src
                    # stays untouched so no duplicate unfiltered Strategy-3
                    # parts are emitted beside the filtered Strategy-1 joins.
                    _src = self._resolve_source_resource_ctes(
                        sql_ast, target_meta=meta
                    )
                    if _src:
                        _mode = getattr(self._context, "audit_mode", None)
                        _mode_val = getattr(_mode, "value", _mode)
                        if _mode_val == "population":
                            _cur_src = list(getattr(meta, 'source_resource_ctes', []) or [])
                            meta.source_resource_ctes = sorted(set(_cur_src) | set(_src))

                    if not is_already_audit and hasattr(self, '_pending_precte'):
                        # Build the non-audit WHERE clause (fast semi-join)
                        where_expr = self._correlate_exists_ast(sql_ast, outer_alias="_pt")
                        is_comparison = (
                            isinstance(where_expr, SQLFunctionCall)
                            and where_expr.name == "audit_comparison"
                        )
                        if (isinstance(where_expr, SQLFunctionCall)
                                and where_expr.name in _audit_struct_names):
                            from ..translator.expressions._query import _demote_audit_struct_to_bool
                            where_expr = _demote_audit_struct_to_bool(where_expr)

                        # QA-D9S-001: capture the EXISTS row filters so audit
                        # evidence cites only criteria-satisfying resources.
                        from ..translator.ast_utils import (
                            extract_population_evidence_filters as _extract_evf,
                        )
                        _evf = _extract_evf(where_expr)
                        if _evf:
                            meta.population_evidence_filters = _evf

                        # Generate a unique pre-compute CTE name
                        # TODO: Replace with AST node substitution
                        safe_name = name.replace('"', '').replace(' ', '_').replace('.', '_')[:60]
                        precte_name = f'__pre_{safe_name}'
                        from ..translator.types import CTEDefinition

                        if is_comparison:
                            # Two-column pre-compute: evaluate audit_comparison() once via a
                            # derived table so the full struct (including comparison evidence)
                            # is retained. The outer SELECT filters to patients who satisfy
                            # the comparison and also exposes _cmp_result for evidence retrieval.
                            cmp_expr = self._correlate_exists_ast(sql_ast, outer_alias="_pt")
                            inner_select = SQLSelect(
                                columns=[
                                    SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                    SQLAlias(expr=cmp_expr, alias="_cmp_result"),
                                ],
                                from_clause=SQLAlias(
                                    expr=SQLIdentifier(name="_patients"),
                                    alias="_pt",
                                ),
                                joins=list(joins) if joins else None,
                            )
                            precte_query = SQLSelect(
                                columns=[
                                    SQLQualifiedIdentifier(parts=["_inner", "patient_id"]),
                                    SQLAlias(
                                        expr=SQLCase(
                                            when_clauses=[(
                                                SQLStructFieldAccess(
                                                    expr=SQLQualifiedIdentifier(parts=["_inner", "_cmp_result"]),
                                                    field_name="result",
                                                ),
                                                SQLQualifiedIdentifier(parts=["_inner", "_cmp_result"]),
                                            )],
                                            else_clause=SQLAuditStruct(
                                                result_expr=SQLStructFieldAccess(
                                                    expr=SQLQualifiedIdentifier(parts=["_inner", "_cmp_result"]),
                                                    field_name="result",
                                                ),
                                                evidence_expr=SQLArray(),
                                            ),
                                        ),
                                        alias="_cmp_result",
                                    ),
                                    SQLAlias(
                                        expr=SQLCast(
                                            expression=SQLStructFieldAccess(
                                                expr=SQLQualifiedIdentifier(parts=["_inner", "_cmp_result"]),
                                                field_name="result",
                                            ),
                                            target_type="BOOLEAN",
                                        ),
                                        alias="value",
                                    ),
                                ],
                                from_clause=SQLAlias(
                                    expr=SQLSubquery(query=inner_select),
                                    alias="_inner",
                                ),
                            )
                        else:
                            precte_query = SQLSelect(
                                columns=[
                                    SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                    SQLAlias(
                                        expr=SQLCast(
                                            expression=where_expr,
                                            target_type="BOOLEAN",
                                            try_cast=True,
                                        ),
                                        alias="value",
                                    ),
                                ],
                                from_clause=SQLAlias(
                                    expr=SQLIdentifier(name="_patients"),
                                    alias="_pt",
                                ),
                                joins=list(joins) if joins else None,
                            )
                        precte_query = self._rewrite_cte_references(
                            precte_query,
                            getattr(self, "_precte_name_map", {}),
                        )

                        self._pending_precte.append(
                            CTEDefinition(
                                name=f'"{precte_name}"',
                                query=precte_query,
                            )
                        )

                        # Record mapping so downstream compound pre-compute CTEs can
                        # reference this one instead of the audit-mode version.
                        if not hasattr(self, '_precte_name_map'):
                            self._precte_name_map: Dict[str, str] = {}
                        self._precte_name_map[name.strip('"')] = precte_name

                        # Track which pre-compute CTEs are comparison-based (two-column
                        # with _cmp_result) vs one-column (patient_id only).
                        if not hasattr(self, '_comparison_prectes'):
                            self._comparison_prectes: set = set()
                        if is_comparison:
                            self._comparison_prectes.add(precte_name)

                        if is_comparison:
                            # Main audit CTE: retrieve the full comparison struct from the
                            # two-column pre-compute CTE.  Patients who do NOT satisfy the
                            # comparison are absent from the pre-compute CTE; COALESCE
                            # returns an absent sentinel via audit_leaf(false) for them.
                            audit_expr = SQLRaw(
                                f'COALESCE(\n'
                                f'  (SELECT __pre._cmp_result\n'
                                f'   FROM "{precte_name}" AS __pre\n'
                                f'   WHERE __pre.patient_id = _pt.patient_id),\n'
                                f'  audit_leaf(false)\n'
                                f')'
                            )
                        else:
                            # Main audit CTE: read the nullable pre-compute value.
                            lookup = SQLRaw(
                                f'(SELECT __pre.value FROM "{precte_name}" AS __pre'
                                f' WHERE __pre.patient_id = _pt.patient_id)'
                            )
                            # S22f-promotion (design seam A): when the
                            # define derives from a context-patient
                            # property (the age family reads
                            # _pt.birth_date), carry the property leaf —
                            # audit_patient_property instead of a bare
                            # audit_leaf (which renders 'no contributing
                            # resources').
                            # Context-carried marker (survives all node
                            # rewrites): the age-family translators record
                            # _patient_property_defs[define_name].
                            _ppdefs = getattr(
                                self._context, "_patient_property_defs", None
                            ) or {}
                            patient_prop = _ppdefs.get(name.strip('"'))
                            if patient_prop is not None:
                                from ..translator.types import (
                                    SQLLiteral as _SQLLiteral,
                                    SQLQualifiedIdentifier as _SQLQI,
                                )
                                # S26 (item 7): 3-tuple (attr, value,
                                # operator) — unpack positionally-safe
                                # for the older 2-tuple shape.
                                prop_name = patient_prop[0]
                                prop_value = patient_prop[1]
                                audit_expr = SQLFunctionCall(
                                    name="audit_patient_property",
                                    args=[
                                        lookup,
                                        _SQLQI(parts=["_pt", "patient_id"]),
                                        _SQLLiteral(value=prop_name),
                                        prop_value,
                                    ],
                                )
                            else:
                                audit_expr = SQLFunctionCall(name="audit_leaf", args=[lookup])
                    else:
                        if not is_already_audit:
                            audit_expr = SQLFunctionCall(name="audit_leaf", args=[audit_expr])
                        else:
                            # Compound boolean definitions (is_already_audit=True) that skipped
                            # the pre-compute path still need a pre-compute CTE so that
                            # downstream CTEs can consume the same nullable Boolean value.
                            if hasattr(self, '_pending_precte'):
                                from ..translator.expressions._query import _fully_demote_audit_to_bool
                                from ..translator.types import CTEDefinition
                                # The value CTE needs only the Boolean. The audit macros
                                # substitute textually (audit_or/audit_and mention every
                                # operand 3-4 times), so a nested chain of depth k copied
                                # each leaf lookup ~3^k times into the plan (QA-D07-001: a
                                # 5-deep `and` chain over 2000 patients took 3.6 s and
                                # k=8 exceeded DuckDB's expression-depth limit). The
                                # macros are eliminated (each leaf once); NULL still
                                # passes through (`audit_leaf(x).result` IS `x`).
                                demoted_where = _fully_demote_audit_to_bool(audit_expr)
                                safe_name = name.replace('"', '').replace(' ', '_').replace('.', '_')[:60]
                                precte_name = f'__pre_{safe_name}'
                                precte_select = SQLSelect(
                                    columns=[
                                        SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                        SQLAlias(
                                            expr=SQLCast(
                                                expression=demoted_where,
                                                target_type="BOOLEAN",
                                                try_cast=True,
                                            ),
                                            alias="value",
                                        ),
                                    ],
                                    from_clause=SQLAlias(
                                        expr=SQLIdentifier(name="_patients"),
                                        alias="_pt",
                                    ),
                                    joins=list(joins) if joins else None,
                                )
                                precte_select = self._rewrite_cte_references(
                                    precte_select,
                                    getattr(self, "_precte_name_map", {}),
                                )
                                self._pending_precte.append(
                                    CTEDefinition(
                                        name=f'"{precte_name}"',
                                        query=precte_select,
                                    )
                                )
                                if not hasattr(self, '_precte_name_map'):
                                    self._precte_name_map: Dict[str, str] = {}
                                self._precte_name_map[name.strip('"')] = precte_name

                            should_flatten_audit_expr = True

                    precte_map = getattr(self, "_precte_name_map", {})
                    if precte_map:
                        audit_expr = self._rewrite_cte_references(audit_expr, precte_map)
                    if should_flatten_audit_expr:
                        # Flatten deeply nested audit_or/audit_and trees to avoid
                        # exponential DuckDB macro expansion (4^N per level).
                        audit_expr = _flatten_audit_tree(audit_expr)

                    evidence_parts, evidence_joins = self._collect_audit_evidence_exprs(name, sql_ast)
                    if evidence_parts:
                        # Store the resource CTE names on meta so that compound definitions
                        # (e.g. "Numerator" referencing "Has Systolic Blood Pressure Less
                        # Than 140") can collect evidence transitively via Strategy 3.
                        # The pre-compute substitution below replaces CTE references with
                        # fast filter CTEs that have no _audit_result, so evidence would
                        # otherwise be lost in compound boolean expressions.
                        subquery_ctes = [
                            s[len('<SUBQUERY:'):-1]
                            for s in evidence_parts
                            if s.startswith('<SUBQUERY:')
                        ]
                        if subquery_ctes:
                            meta.source_resource_ctes = sorted(
                                set(getattr(meta, 'source_resource_ctes', []) + subquery_ctes)
                            )

                    # Inject evidence AFTER substitution so Strategy 4's references to
                    # original audit CTEs (_audit_result) are preserved.
                    if evidence_parts:
                        audit_expr = self._inject_audit_evidence(audit_expr, evidence_parts, definition_name=name)

                    # Merge evidence JOINs with existing definition JOINs
                    all_joins = list(joins) if joins else []
                    all_joins.extend(evidence_joins)
                    from ..translator.types import SQLAuditStruct, SQLRaw, SQLSubquery
                    # Iteration 27 QA-021: the per-patient aggregation guard
                    # previously fired ONLY for bare SQLAuditStruct audit
                    # expressions. Comparison-wrapped audit expressions
                    # (COALESCE((SELECT __pre_X ...), audit_leaf(false)) from
                    # Count(alias) >= N definitions) fell through to the raw
                    # JOIN form — N evidence rows per patient made downstream
                    # scalar subqueries raise "More than one row returned by
                    # a subquery". Aggregate EVERY evidence-JOIN shape: the
                    # audited value is patient-deterministic.
                    if evidence_joins:
                        # Evidence JOINs fan out one row per joined resource
                        # row; multiple evidence-bearing definitions then
                        # cartesian in the final population SELECT (N obs x M
                        # defs rows per patient). Aggregate per patient:
                        # result is patient-deterministic (ANY_VALUE) and
                        # evidence is the distinct union across fanned rows.
                        inner = SQLSelect(
                            columns=[
                                SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                SQLAlias(expr=audit_expr, alias="_audit_result"),
                            ],
                            from_clause=SQLAlias(
                                expr=SQLIdentifier(name="_patients"),
                                alias="_pt",
                            ),
                            joins=all_joins,
                        )
                        return SQLSelect(
                            columns=[
                                SQLIdentifier(name="patient_id"),
                                SQLAlias(
                                    expr=SQLCast(
                                        expression=SQLRaw("ANY_VALUE(struct_extract(_ev._audit_result, 'result'))"),
                                        target_type="BOOLEAN",
                                    ),
                                    alias="value",
                                ),
                                SQLAlias(
                                    expr=SQLRaw(
                                        "struct_pack("
                                        "result := ANY_VALUE(struct_extract("
                                        "_ev._audit_result, 'result')), "
                                        "evidence := list_distinct(flatten("
                                        "list(struct_extract("
                                        "_ev._audit_result, 'evidence'))))"
                                        ")"
                                    ),
                                    alias="_audit_result",
                                ),
                            ],
                            from_clause=SQLAlias(
                                expr=SQLSubquery(query=inner), alias="_ev"
                            ),
                            group_by=[SQLIdentifier(name="patient_id")],
                        )
                    audit_select = SQLSelect(
                        columns=[
                            SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                            SQLAlias(expr=audit_expr, alias="_audit_result"),
                        ],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name="_patients"),
                            alias="_pt",
                        ),
                        joins=all_joins if all_joins else None,
                    )
                    return SQLSelect(
                        columns=[
                            SQLQualifiedIdentifier(parts=["_ev", "patient_id"]),
                            SQLAlias(
                                expr=SQLCast(
                                    expression=SQLStructFieldAccess(
                                        expr=SQLQualifiedIdentifier(parts=["_ev", "_audit_result"]),
                                        field_name="result",
                                    ),
                                    target_type="BOOLEAN",
                                ),
                                alias="value",
                            ),
                            SQLQualifiedIdentifier(parts=["_ev", "_audit_result"]),
                        ],
                        from_clause=SQLAlias(expr=SQLSubquery(query=audit_select), alias="_ev"),
                    )

                # In POPULATION audit mode, compute source resource CTEs for evidence collection
                if self._context.audit_mode:
                    src = self._resolve_source_resource_ctes(sql_ast, target_meta=meta)
                    if src:
                        meta.source_resource_ctes = sorted(src)

                # Correlate predicate subqueries before projecting the Boolean value.
                where_expr = self._correlate_exists_ast(sql_ast, outer_alias="_pt")
                # Audit macros and audit_comparison return structs — extract .result for WHERE clause
                from ..translator.expressions._query import _demote_audit_struct_to_bool
                where_expr = _demote_audit_struct_to_bool(where_expr)
                # QA-D9S-001: capture the EXISTS row filters so audit evidence
                # cites only criteria-satisfying resources (population mode).
                # Merge (not assign): _resolve_source_resource_ctes above may
                # already have merged filters from referenced definitions.
                if self._context.audit_mode:
                    from ..translator.ast_utils import (
                        extract_population_evidence_filters as _extract_evf,
                    )
                    _evf = _extract_evf(where_expr)
                    if _evf:
                        _cur = getattr(meta, 'population_evidence_filters', None) or {}
                        for _cte, _flt in _evf.items():
                            _cur[_cte] = _flt
                        meta.population_evidence_filters = _cur
                    # QA-D9E-001 (v0.0.26 D9 EXPLORER): a Boolean define can
                    # carry its COUNT inline under arithmetic
                    # (`(Count(...) + 0) >= 1`) — the WHERE keeps the count
                    # subquery (never converted to EXISTS), so the EXISTS
                    # extractor finds nothing. Reuse the count-unnest
                    # extractor so the criteria filters still apply and
                    # evidence cites only criteria-satisfying resources.
                    from ..translator.ast_utils import (
                        extract_population_evidence_filters_from_count as _extract_cnt_b,
                    )
                    _cnt_filters = _extract_cnt_b(where_expr)
                    if _cnt_filters:
                        _cur = getattr(meta, 'population_evidence_filters', None) or {}
                        for _cte, _flt in _cnt_filters.items():
                            _cur[_cte] = _flt
                        meta.population_evidence_filters = _cur
                return SQLSelect(
                    columns=[
                        SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                        SQLAlias(
                            expr=SQLCast(
                                expression=where_expr,
                                target_type="BOOLEAN",
                                try_cast=True,
                            ),
                            alias="value",
                        ),
                    ],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name="_patients"),
                        alias="_pt",
                    ),
                    joins=joins if joins else None,
                )
            else:
                # Non-boolean scalar: SELECT p.patient_id, <expr> AS value FROM _patients AS p
                # In audit mode, compute which RESOURCE_ROWS CTEs this scalar ultimately
                # depends on so comparison-based boolean definitions can collect evidence.
                if self._context.audit_mode:
                    src = self._resolve_source_resource_ctes(sql_ast, target_meta=meta)
                    if src:
                        meta.source_resource_ctes = sorted(src)
                    # QA-D9H-001 (v0.0.26 D9 HISTORIAN): count-based criteria
                    # defines carry their row criteria inside a COUNT-over-
                    # unnest chain, invisible to the EXISTS-based extractor.
                    # Extract them so evidence cites only criteria-satisfying
                    # resources (filters then merge upward to referencing
                    # boolean definitions via _resolve_source_resource_ctes).
                    from ..translator.ast_utils import (
                        extract_population_evidence_filters_from_count as _extract_cnt,
                    )
                    _cnt_filters = _extract_cnt(sql_ast)
                    if _cnt_filters:
                        _cur = getattr(meta, 'population_evidence_filters', None) or {}
                        for _cte, _flt in _cnt_filters.items():
                            _cur[_cte] = _flt
                        meta.population_evidence_filters = _cur
                # Check if we can use LEFT JOIN instead of scalar subquery
                if self._can_use_join_for_scalar(meta, sql_ast, joins):
                    # Use JOIN-based column reference instead of scalar subquery
                    value_expr = self._get_join_column_for_scalar(meta, sql_ast)
                    if meta.is_scalar_boolean:
                        value_expr = SQLCast(expression=value_expr, target_type="BOOLEAN", try_cast=True)
                    return SQLSelect(
                        columns=[
                            SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                            SQLAlias(expr=value_expr, alias=meta.value_column),
                        ],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name="_patients"),
                            alias="_pt",
                        ),
                        joins=joins,
                    )
                else:
                    # Fallback to scalar subquery for complex cases
                    # Normalize bare SELECT * FROM "CTE" into a correlated
                    # single-column subquery so DuckDB gets exactly one column.
                    scalar_expr = sql_ast
                    inner_sel = sql_ast
                    if isinstance(inner_sel, SQLSubquery) and isinstance(inner_sel.query, SQLSelect):
                        inner_sel = inner_sel.query
                    # Match bare CTE references: no columns, or SELECT *
                    _is_star = (
                        inner_sel.columns
                        and len(inner_sel.columns) == 1
                        and isinstance(inner_sel.columns[0], SQLIdentifier)
                        and inner_sel.columns[0].name == "*"
                    ) if isinstance(inner_sel, SQLSelect) else False
                    if (isinstance(inner_sel, SQLSelect)
                            and (not inner_sel.columns or _is_star)
                            and inner_sel.from_clause):
                        from_ref = inner_sel.from_clause
                        if isinstance(from_ref, SQLAlias):
                            from_ref = from_ref.expr
                        if isinstance(from_ref, SQLIdentifier) and from_ref.quoted:
                            target_meta = self._context.definition_meta.get(from_ref.name)
                            if target_meta:
                                val_col = target_meta.value_column or "value"
                                alias_str = inner_sel.from_clause.alias if isinstance(inner_sel.from_clause, SQLAlias) else "sub"
                                scalar_expr = SQLSubquery(query=SQLSelect(
                                    columns=[SQLIdentifier(name=val_col)],
                                    from_clause=inner_sel.from_clause,
                                    joins=inner_sel.joins,
                                    where=SQLBinaryOp(
                                        operator="=",
                                        left=SQLQualifiedIdentifier(parts=[alias_str, "patient_id"]),
                                        right=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                    ) if not inner_sel.where else SQLBinaryOp(
                                        operator="AND",
                                        left=inner_sel.where,
                                        right=SQLBinaryOp(
                                            operator="=",
                                            left=SQLQualifiedIdentifier(parts=[alias_str, "patient_id"]),
                                            right=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                        ),
                                    ),
                                    order_by=inner_sel.order_by,
                                    limit=inner_sel.limit if inner_sel.limit else 1,
                                ))
                    # When the translated expression is a multi-column SELECT
                    # (e.g., SELECT alias.patient_id, CAST(...) AS resource),
                    # strip patient_id to produce a valid single-column scalar subquery.
                    if isinstance(scalar_expr, (SQLSubquery, SQLSelect)):
                        _inner = scalar_expr.query if isinstance(scalar_expr, SQLSubquery) else scalar_expr
                        if (isinstance(_inner, SQLSelect)
                                and _inner.columns
                                and len(_inner.columns) >= 2):
                            non_pid_cols = []
                            for col in _inner.columns:
                                is_pid = False
                                col_expr = col.expr if isinstance(col, SQLAlias) else col
                                if isinstance(col_expr, SQLQualifiedIdentifier) and col_expr.parts[-1] == "patient_id":
                                    is_pid = True
                                elif isinstance(col_expr, SQLIdentifier) and col_expr.name == "patient_id":
                                    is_pid = True
                                if not is_pid:
                                    non_pid_cols.append(col)
                            if len(non_pid_cols) == 1:
                                # Add patient_id correlation to the outer
                                # _patients AS p table so the scalar subquery
                                # only returns rows for the current patient.
                                _corr_where = _inner.where
                                _corr_alias = None
                                for col in _inner.columns:
                                    col_expr = col.expr if isinstance(col, SQLAlias) else col
                                    if isinstance(col_expr, SQLQualifiedIdentifier) and col_expr.parts[-1] == "patient_id":
                                        _corr_alias = col_expr.parts[0]
                                        break
                                if not _corr_alias and isinstance(_inner.from_clause, SQLAlias):
                                    _corr_alias = _inner.from_clause.alias
                                if _corr_alias:
                                    _pid_corr = SQLBinaryOp(
                                        operator="=",
                                        left=SQLQualifiedIdentifier(parts=[_corr_alias, "patient_id"]),
                                        right=SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                                    )
                                    _corr_where = (
                                        SQLBinaryOp(left=_corr_where, operator="AND", right=_pid_corr)
                                        if _corr_where else _pid_corr
                                    )
                                trimmed_sel = SQLSelect(
                                    columns=non_pid_cols,
                                    from_clause=_inner.from_clause,
                                    joins=_inner.joins,
                                    where=_corr_where,
                                    order_by=_inner.order_by,
                                    limit=_inner.limit,
                                    group_by=_inner.group_by,
                                    distinct=_inner.distinct,
                                )
                                scalar_expr = SQLSubquery(query=trimmed_sel)
                    if meta.is_scalar_boolean:
                        scalar_expr = SQLCast(expression=scalar_expr, target_type="BOOLEAN", try_cast=True)
                    return SQLSelect(
                        columns=[
                            SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                            SQLAlias(expr=scalar_expr, alias=meta.value_column),
                        ],
                        from_clause=SQLAlias(
                            expr=SQLIdentifier(name="_patients"),
                            alias="_pt",
                        ),
                        joins=joins if joins else None,
                    )
        elif meta.shape == RowShape.PATIENT_MULTI_VALUE:
            # Unwrap SQLSubquery → SQLSelect for structural inspection
            if isinstance(sql_ast, SQLSubquery) and isinstance(sql_ast.query, SQLSelect):
                sql_ast = sql_ast.query

            # Fix stale "_pt" alias references (same issue as RESOURCE_ROWS).
            if isinstance(sql_ast, SQLSelect):
                _from_alias = None
                if isinstance(sql_ast.from_clause, SQLAlias):
                    _from_alias = sql_ast.from_clause.alias
                elif isinstance(sql_ast.from_clause, SQLIdentifier) and sql_ast.from_clause.quoted:
                    _from_alias = sql_ast.from_clause.name
                if _from_alias and _from_alias != "_pt":
                    sql_ast = self._fix_stale_pt_references(sql_ast, _from_alias)
            elif isinstance(sql_ast, (SQLUnion, SQLIntersect, SQLExcept)):
                _fixed_ops = []
                for _op in sql_ast.operands:
                    _inner = _op.query if isinstance(_op, SQLSubquery) and isinstance(_op.query, SQLSelect) else _op
                    _op_alias = None
                    if isinstance(_inner, SQLSelect):
                        if isinstance(_inner.from_clause, SQLAlias):
                            _op_alias = _inner.from_clause.alias
                        elif isinstance(_inner.from_clause, SQLIdentifier) and _inner.from_clause.quoted:
                            _op_alias = _inner.from_clause.name
                    if _op_alias and _op_alias != "_pt":
                        _fixed_ops.append(self._fix_stale_pt_references(_op, _op_alias))
                    else:
                        _fixed_ops.append(_op)
                _cls = type(sql_ast)
                if _cls == SQLUnion:
                    sql_ast = _cls(operands=_fixed_ops, distinct=sql_ast.distinct)
                else:
                    sql_ast = _cls(operands=_fixed_ops)

            # PATIENT_MULTI_VALUE: Query with RETURN clause projecting scalars
            # The AST has a FROM clause referencing a CTE that has patient_id
            # We need to ensure patient_id is in the SELECT list
            if isinstance(sql_ast, (SQLIntersect, SQLExcept)):
                # Set operations on projected values (e.g., return date from ... INTERSECT ...)
                # Each operand needs patient_id added and value column aliased
                new_operands = []
                for op in sql_ast.operands:
                    inner = op.query if isinstance(op, SQLSubquery) else op
                    if isinstance(inner, SQLSelect):
                        has_pid = self._select_has_patient_id(inner)
                        if not has_pid:
                            src_alias = self._get_source_alias(inner)
                            pid_col = SQLQualifiedIdentifier(parts=[src_alias, "patient_id"]) if src_alias else SQLIdentifier(name="patient_id")
                            val_cols = []
                            for col in inner.columns:
                                if isinstance(col, tuple):
                                    val_cols.append(col)
                                else:
                                    val_cols.append(SQLAlias(expr=col, alias="value"))
                            new_inner = SQLSelect(
                                columns=[pid_col] + val_cols,
                                from_clause=inner.from_clause,
                                where=inner.where,
                                joins=inner.joins,
                                group_by=inner.group_by,
                                having=inner.having,
                                order_by=inner.order_by,
                                distinct=inner.distinct,
                                limit=inner.limit,
                            )
                        else:
                            new_inner = inner
                        new_operands.append(SQLSubquery(query=new_inner) if isinstance(op, SQLSubquery) else new_inner)
                    else:
                        new_operands.append(op)
                if isinstance(sql_ast, SQLIntersect):
                    return SQLIntersect(operands=new_operands)
                else:
                    return SQLExcept(operands=new_operands)
            elif isinstance(sql_ast, SQLUnion):
                # UNION of multi-value definitions: normalize each operand to
                # (patient_id, value) so the actual projected values are preserved.
                # IMPORTANT: Must produce explicit columns, NOT "SELECT *", because
                # SQLUnion.to_sql() normalizes "SELECT *" to "patient_id, resource"
                # which is wrong for PATIENT_MULTI_VALUE definitions.
                new_operands = []
                for op in sql_ast.operands:
                    inner = op.query if isinstance(op, SQLSubquery) and isinstance(op.query, SQLSelect) else op
                    if isinstance(inner, SQLSelect):
                        cols = inner.columns or []
                        is_star = (len(cols) == 1 and isinstance(cols[0], SQLIdentifier) and cols[0].name == "*")
                        has_pid = self._select_has_patient_id(inner)
                        if is_star:
                            # Replace SELECT * with SELECT patient_id, value
                            # The source CTE may use "resource" instead of "value"
                            # — detect via definition_meta and alias if needed.
                            val_col_name = "value"
                            from_ref = inner.from_clause
                            if isinstance(from_ref, SQLAlias):
                                from_ref = from_ref.expr
                            if isinstance(from_ref, SQLIdentifier) and from_ref.quoted:
                                src_meta = self._context.definition_meta.get(from_ref.name)
                                if src_meta and src_meta.has_resource:
                                    val_col_name = "resource"
                            val_col: SQLExpression
                            if val_col_name == "resource":
                                val_col = SQLAlias(expr=SQLIdentifier(name="resource"), alias="value")
                            else:
                                val_col = SQLIdentifier(name="value")
                            new_inner = SQLSelect(
                                columns=[SQLIdentifier(name="patient_id"), val_col],
                                from_clause=inner.from_clause,
                                where=inner.where,
                                joins=inner.joins,
                                group_by=inner.group_by,
                                having=inner.having,
                                order_by=inner.order_by,
                                distinct=inner.distinct,
                                limit=inner.limit,
                            )
                        elif not has_pid:
                            src_alias = self._get_source_alias(inner)
                            pid_col = SQLQualifiedIdentifier(parts=[src_alias, "patient_id"]) if src_alias else SQLIdentifier(name="patient_id")
                            val_cols = []
                            for col in inner.columns:
                                if isinstance(col, tuple):
                                    val_cols.append(col)
                                else:
                                    val_cols.append(SQLAlias(expr=col, alias="value"))
                            new_inner = SQLSelect(
                                columns=[pid_col] + val_cols,
                                from_clause=inner.from_clause,
                                where=inner.where,
                                joins=inner.joins,
                                group_by=inner.group_by,
                                having=inner.having,
                                order_by=inner.order_by,
                                distinct=inner.distinct,
                                limit=inner.limit,
                            )
                        else:
                            new_inner = inner
                        new_operands.append(SQLSubquery(query=new_inner) if isinstance(op, SQLSubquery) else new_inner)
                    else:
                        new_operands.append(op)
                return SQLUnion(operands=new_operands, distinct=sql_ast.distinct)
            elif isinstance(sql_ast, SQLSelect):
                # Check if patient_id is already in columns
                has_patient_id = self._select_has_patient_id(sql_ast)
                if has_patient_id:
                    # Already has patient_id, just add JOINs if needed
                    if joins:
                        # Fix JOIN conditions: replace "_pt" alias with actual FROM alias
                        from ..translator.types import SQLAlias as SQLAlias2, SQLQualifiedIdentifier as SQLQI2
                        from_alias = None
                        if isinstance(sql_ast.from_clause, SQLAlias2):
                            from_alias = sql_ast.from_clause.alias
                        if from_alias and from_alias != "_pt":
                            fixed_joins = []
                            for j in joins:
                                on_cond = self._replace_patient_alias_in_condition(
                                    j.on_condition, "_pt", from_alias
                                )
                                fixed_joins.append(SQLJoin(
                                    join_type=j.join_type,
                                    table=j.table,
                                    alias=j.alias,
                                    on_condition=on_cond,
                                ))
                            joins = fixed_joins
                        existing = list(sql_ast.joins) if sql_ast.joins else []
                        return SQLSelect(
                            columns=sql_ast.columns,
                            from_clause=sql_ast.from_clause,
                            joins=existing + joins,
                            where=sql_ast.where,
                            group_by=sql_ast.group_by,
                            having=sql_ast.having,
                            order_by=sql_ast.order_by,
                            distinct=sql_ast.distinct,
                            limit=sql_ast.limit,
                        )
                    return sql_ast
                else:
                    # Need to add patient_id to the SELECT
                    # The patient_id should come from the source CTE (FROM clause)
                    # We need to determine the alias of the source table
                    source_alias = self._get_source_alias(sql_ast)

                    # d3-EXPLORER QA-D3E-003: a patient-INDEPENDENT
                    # derived source (`(SELECT unnest([...]) AS x)
                    # AS _lt_unnest` — a projection with NO FROM, hence no
                    # patient_id column) cannot carry `<alias>.patient_id`;
                    # projecting it binder-fails ("Values list ... does not
                    # have a column named patient_id"). Cross-join
                    # _patients and project `_pt.patient_id` instead
                    # (mirrors the list-literal define doctrine).
                    _from_alias_obj = (
                        sql_ast.from_clause
                        if isinstance(sql_ast.from_clause, SQLAlias) else None
                    )
                    _inner_derived = (
                        _from_alias_obj.expr.query
                        if _from_alias_obj is not None
                        and isinstance(_from_alias_obj.expr, SQLSubquery)
                        else None
                    )
                    _patient_independent_source = _derived_from_is_patient_independent(
                        _inner_derived
                    )
                    _pt_join = None
                    if _patient_independent_source:
                        from ..translator.types import SQLJoin as _SQLJoinD3E
                        patient_id_col = SQLQualifiedIdentifier(parts=["_pt", "patient_id"])
                        _pt_join = _SQLJoinD3E(
                            join_type="CROSS JOIN",
                            table=SQLAlias(
                                expr=SQLIdentifier(name="_patients"),
                                alias="_pt",
                            ),
                        )
                    else:
                        patient_id_col = SQLQualifiedIdentifier(parts=[source_alias, "patient_id"]) if source_alias else SQLIdentifier(name="patient_id")

                    # Alias the value column(s) as "value" for downstream references.
                    # An already-aliased column must be UNWRAPPED, never
                    # re-aliased: SQLSelect.to_sql renders a tuple column as
                    # `<expr> AS "value"`, so an SQLAlias column would emit
                    # `x AS "C" AS "value"` — a Parser Error near "AS"
                    # (FHIR4-62: a definition-root list-valued query whose
                    # source is a nested query's value projection).
                    value_columns = []
                    for col in sql_ast.columns:
                        if isinstance(col, tuple):
                            value_columns.append(col)
                        elif isinstance(col, SQLAlias):
                            value_columns.append((col.expr, "value"))
                        else:
                            value_columns.append((col, "value"))
                    new_columns = [patient_id_col] + value_columns
                    # If a value column contains an aggregate (e.g. the
                    # elementwise-return lowering's `list(...)` over the
                    # source rows), prepending the bare patient_id column
                    # makes the select a mixed aggregate query — DuckDB
                    # requires GROUP BY patient_id (CMS136 "ADHD Medications
                    # Taken on IPSD...": SELECT _pt.patient_id, list(...)).
                    _needs_group = sql_ast.group_by is None and any(
                        _expr_contains_aggregate(col) for col in value_columns
                    )
                    _group_by = (
                        [patient_id_col] if _needs_group else sql_ast.group_by
                    )
                    # Preserve the select's OWN joins (e.g. the
                    # _fix_stale_pt_references lateral re-anchor attaches
                    # the original FROM subquery as a CROSS JOIN LATERAL
                    # join — dropping it here orphans every alias reference
                    # in the value columns; CMS129).
                    _existing_joins = list(sql_ast.joins) if sql_ast.joins else []
                    if joins:
                        # Fix JOIN conditions: replace "_pt" alias with actual FROM alias
                        from ..translator.types import SQLAlias as SQLAlias3, SQLQualifiedIdentifier as SQLQI3
                        from_alias = None
                        if isinstance(sql_ast.from_clause, SQLAlias3):
                            from_alias = sql_ast.from_clause.alias
                        if from_alias and from_alias != "_pt":
                            fixed_joins = []
                            for j in joins:
                                on_cond = self._replace_patient_alias_in_condition(
                                    j.on_condition, "_pt", from_alias
                                )
                                fixed_joins.append(SQLJoin(
                                    join_type=j.join_type,
                                    table=j.table,
                                    alias=j.alias,
                                    on_condition=on_cond,
                                ))
                            joins = fixed_joins
                        existing = list(sql_ast.joins) if sql_ast.joins else []
                        if _pt_join is not None:
                            existing = [_pt_join] + existing
                        return SQLSelect(
                            columns=new_columns,
                            from_clause=sql_ast.from_clause,
                            joins=existing + joins,
                            where=sql_ast.where,
                            group_by=_group_by,
                            having=sql_ast.having,
                            order_by=sql_ast.order_by,
                            distinct=sql_ast.distinct,
                            limit=sql_ast.limit,
                        )
                    _final_joins = _existing_joins or None
                    if _pt_join is not None:
                        _final_joins = ([_pt_join] + _existing_joins) or None
                    return SQLSelect(
                        columns=new_columns,
                        from_clause=sql_ast.from_clause,
                        joins=_final_joins,
                        where=sql_ast.where,
                        group_by=_group_by,
                        having=sql_ast.having,
                        order_by=sql_ast.order_by,
                        distinct=sql_ast.distinct,
                        limit=sql_ast.limit,
                    )
            else:
                # Non-SELECT/UNION expression (e.g., SQLFunctionCall like jsonConcat).
                # Wrap with patient_id from _patients and alias the expression as "value".
                # An already-aliased expression is unwrapped first: SQLAlias renders
                # `<expr> AS <alias>`, so nesting one under the "value" alias would
                # emit `x AS q AS value` (FHIR4-62 alias-collision class).
                return SQLSelect(
                    columns=[
                        SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                        SQLAlias(
                            expr=sql_ast.expr if isinstance(sql_ast, SQLAlias) else sql_ast,
                            alias="value",
                        ),
                    ],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name="_patients"),
                        alias="_pt",
                    ),
                    joins=joins if joins else None,
                )
        elif meta.shape == RowShape.RESOURCE_ROWS:
            # Unwrap SQLSubquery → SQLSelect for structural inspection
            if isinstance(sql_ast, SQLSubquery) and isinstance(sql_ast.query, SQLSelect):
                sql_ast = sql_ast.query
            # RESOURCE_ROWS: AST already has patient_id from retrieve CTEs
            # Just ensure it's a proper SELECT and add any needed JOINs
            if isinstance(sql_ast, SQLSelect):
                has_pid = self._select_has_patient_id(sql_ast)
                if not has_pid:
                    # Status filter may have stripped patient_id (SELECT resource FROM ...).
                    # Recursively fix the inner query to re-add patient_id.
                    sql_ast = self._add_patient_id_recursive(sql_ast)

                # Tuple-returning queries produce to_json(struct_pack(...)) as
                # the data column.  Downstream code accesses it via alias.resource
                # so ensure the column is named "resource".
                sql_ast = self._normalize_nested_union_columns(sql_ast)

                # Fix stale "_pt" alias references in the entire AST BEFORE
                # _ensure_resource_column wraps with an intermediate alias.
                # During translate_library(), patient_alias is None so correlated
                # subqueries fall back to "_pt.patient_id".  PATIENT_SCALAR CTEs get
                # wrapped with FROM _patients AS p later, but RESOURCE_ROWS do not.
                # Replace "_pt" with the actual FROM alias of this CTE.
                from ..translator.types import SQLAlias, SQLQualifiedIdentifier
                from ..translator.ast_utils import replace_qualified_alias
                from_alias = None
                from_cte_name = None
                if isinstance(sql_ast.from_clause, SQLAlias):
                    from_alias = sql_ast.from_clause.alias
                    if isinstance(sql_ast.from_clause.expr, SQLIdentifier) and sql_ast.from_clause.expr.quoted:
                        from_cte_name = sql_ast.from_clause.expr.name
                elif isinstance(sql_ast.from_clause, SQLIdentifier) and sql_ast.from_clause.quoted:
                    from_alias = sql_ast.from_clause.name
                    from_cte_name = sql_ast.from_clause.name
                if from_alias and from_alias != "_pt":
                    sql_ast = self._fix_stale_pt_references(sql_ast, from_alias)
                # In audit mode, pass _audit_item through BEFORE _ensure_resource_column
                # so that the subquery wrapping can propagate it to the outer SELECT.
                if self._context.audit_mode and from_cte_name and isinstance(sql_ast, SQLSelect):
                    sql_ast = self._passthrough_audit_item(sql_ast, from_alias, from_cte_name, name)

                sql_ast = self._ensure_resource_column(sql_ast)

                if joins:
                    # Fix JOIN conditions: replace "_pt" alias with the actual FROM alias
                    if from_alias and from_alias != "_pt":
                        fixed_joins = []
                        for j in joins:
                            on_cond = self._replace_patient_alias_in_condition(
                                j.on_condition, "_pt", from_alias
                            )
                            fixed_joins.append(SQLJoin(
                                join_type=j.join_type,
                                table=j.table,
                                alias=j.alias,
                                on_condition=on_cond,
                            ))
                        joins = fixed_joins
                    existing = list(sql_ast.joins) if sql_ast.joins else []
                    return SQLSelect(
                        columns=sql_ast.columns,
                        from_clause=sql_ast.from_clause,
                        joins=existing + joins,
                        where=sql_ast.where,
                        group_by=sql_ast.group_by,
                        having=sql_ast.having,
                        order_by=sql_ast.order_by,
                        distinct=sql_ast.distinct,
                        limit=sql_ast.limit,
                    )
                return sql_ast
            elif isinstance(sql_ast, (SQLUnion, SQLExcept, SQLIntersect)):
                # Union/Except/Intersect from retrieve CTEs should carry patient_id.
                # However, when status filter wraps the source (SELECT resource FROM ...),
                # patient_id gets stripped. Detect this and re-add patient_id.
                # Also detect column count mismatches (e.g., scalar CTE + resource-row CTE
                # in population definitions) and normalize to patient_id only.

                # Fix stale "_pt" alias in each operand.
                from ..translator.ast_utils import replace_qualified_alias
                fixed_operands = []
                for op in sql_ast.operands:
                    inner_op = op
                    if isinstance(inner_op, SQLSubquery) and isinstance(inner_op.query, SQLSelect):
                        inner_op = inner_op.query
                    op_from_alias = None
                    if isinstance(inner_op, SQLSelect):
                        if isinstance(inner_op.from_clause, SQLAlias):
                            op_from_alias = inner_op.from_clause.alias
                        elif isinstance(inner_op.from_clause, SQLIdentifier) and inner_op.from_clause.quoted:
                            op_from_alias = inner_op.from_clause.name
                    if op_from_alias and op_from_alias != "_pt":
                        fixed_operands.append(replace_qualified_alias(op, "_pt", op_from_alias))
                    else:
                        fixed_operands.append(op)

                # Reconstruct the same set operation type
                if isinstance(sql_ast, SQLExcept):
                    sql_ast = SQLExcept(operands=fixed_operands)
                elif isinstance(sql_ast, SQLIntersect):
                    sql_ast = SQLIntersect(operands=fixed_operands)
                else:
                    sql_ast = SQLUnion(operands=fixed_operands, distinct=sql_ast.distinct)

                # Resolve SELECT * FROM "CTE" operands into explicit columns.
                # A UNION may mix RESOURCE_ROWS CTEs (patient_id, resource)
                # with PATIENT_MULTI_VALUE CTEs (patient_id, value).  Expand
                # the star so each operand explicitly selects the right columns,
                # promoting value → resource when needed.
                expanded_operands = []
                for op in sql_ast.operands:
                    inner = op
                    was_subquery = isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect)
                    if was_subquery:
                        inner = inner.query
                    if isinstance(inner, SQLSelect):
                        cols = inner.columns or []
                        is_star = (
                            len(cols) == 1
                            and isinstance(cols[0], SQLIdentifier)
                            and cols[0].name == "*"
                        )
                        if is_star and inner.from_clause:
                            from_ref = inner.from_clause
                            if isinstance(from_ref, SQLAlias):
                                from_ref = from_ref.expr
                            if isinstance(from_ref, SQLIdentifier) and from_ref.quoted:
                                ref_meta = self._context.definition_meta.get(from_ref.name)
                                if ref_meta and not ref_meta.has_resource:
                                    # CTE has (patient_id, value) — promote value AS resource
                                    val_col = ref_meta.value_column or "value"
                                    inner = SQLSelect(
                                        columns=[
                                            SQLIdentifier(name="patient_id"),
                                            SQLAlias(
                                                expr=SQLIdentifier(name=val_col),
                                                alias="resource",
                                            ),
                                        ],
                                        from_clause=inner.from_clause,
                                        where=inner.where,
                                        joins=inner.joins,
                                        order_by=inner.order_by,
                                        distinct=inner.distinct,
                                        limit=inner.limit,
                                    )
                                else:
                                    # CTE has (patient_id, resource) or is a retrieve CTE
                                    inner = SQLSelect(
                                        columns=[
                                            SQLIdentifier(name="patient_id"),
                                            SQLIdentifier(name="resource"),
                                        ],
                                        from_clause=inner.from_clause,
                                        where=inner.where,
                                        joins=inner.joins,
                                        order_by=inner.order_by,
                                        distinct=inner.distinct,
                                        limit=inner.limit,
                                    )
                            else:
                                # SELECT * FROM (<subquery>) AS alias: the star hides an
                                # arbitrary column list (a retrieve CTE's precomputed
                                # columns). Narrow to the resource-row shape so the
                                # branch matches its siblings — otherwise the union
                                # mixes 2-column and N-column operands and DuckDB
                                # rejects the statement ("Set operations can only apply
                                # to expressions with the same number of result
                                # columns" — CMS124 "Absence of Cervix", CMS138).
                                inner = SQLSelect(
                                    columns=[
                                        SQLIdentifier(name="patient_id"),
                                        SQLIdentifier(name="resource"),
                                    ],
                                    from_clause=inner.from_clause,
                                    where=inner.where,
                                    joins=inner.joins,
                                    order_by=inner.order_by,
                                    distinct=inner.distinct,
                                    limit=inner.limit,
                                )
                    if was_subquery:
                        inner = SQLSubquery(query=inner)
                    expanded_operands.append(inner)
                if isinstance(sql_ast, SQLExcept):
                    sql_ast = SQLExcept(operands=expanded_operands)
                elif isinstance(sql_ast, SQLIntersect):
                    sql_ast = SQLIntersect(operands=expanded_operands)
                else:
                    sql_ast = SQLUnion(operands=expanded_operands, distinct=sql_ast.distinct)

                # Ensure each operand's data column is aliased as 'resource'.
                # Tuple-returning queries produce to_json(struct_pack(...)) without
                # an alias; UNION column names come from the first operand so the
                # resulting CTE column is the raw expression text, not 'resource'.
                resource_fixed = []
                for op in sql_ast.operands:
                    inner = op
                    was_subquery = isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect)
                    if was_subquery:
                        inner = inner.query
                    if isinstance(inner, SQLSelect):
                        inner = self._ensure_resource_column(inner)
                        if was_subquery:
                            inner = SQLSubquery(query=inner)
                    resource_fixed.append(inner)
                if isinstance(sql_ast, SQLExcept):
                    sql_ast = SQLExcept(operands=resource_fixed)
                elif isinstance(sql_ast, SQLIntersect):
                    sql_ast = SQLIntersect(operands=resource_fixed)
                else:
                    sql_ast = SQLUnion(operands=resource_fixed, distinct=sql_ast.distinct)

                if isinstance(sql_ast, SQLUnion):
                    if self._union_has_column_mismatch(sql_ast):
                        return self._normalize_union_to_patient_id(sql_ast)
                    has_pid = self._union_has_patient_id(sql_ast)
                    if has_pid:
                        return sql_ast
                    else:
                        return self._add_patient_id_to_union(sql_ast)
                return sql_ast
            else:
                # Non-SELECT/UNION expression (e.g., SQLFunctionCall like jsonConcat).
                # RESOURCE_ROWS definitions need patient_id and a resource column.
                # Wrap with patient_id from _patients and alias the expression as
                # "resource" so downstream UNION normalization can find it.
                return SQLSelect(
                    columns=[
                        SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                        SQLAlias(expr=sql_ast, alias="resource"),
                    ],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name="_patients"),
                        alias="_pt",
                    ),
                    joins=joins if joins else None,
                )
        else:
            # UNKNOWN shape: Treat as PATIENT_SCALAR to ensure patient_id is present
            # CQL-20 SKEPTIC QA-004: a scalar AGGREGATE subquery (e.g.
            # AllTrue((from [Observation] O return ...)) lowering to
            # `(SELECT COALESCE(bool_and(_val), TRUE) FROM (...) AS _agg)`)
            # must keep its outer `_pt` correlation. Unwrapping it and
            # rewriting `_pt` -> the derived-table alias (`_agg`) makes the
            # correlation self-referential -> BinderException. The same holds
            # for any single-column select over a DERIVED table (its
            # projection references the derived alias; e.g. the hoisted
            # Quantity statistical-aggregate shape). Wrap both as per-patient
            # scalar value columns instead.
            def _from_is_derived(fc) -> bool:
                from ..translator.types import SQLFunctionCall as _FC
                inner = fc.expr if isinstance(fc, SQLAlias) else fc
                return isinstance(inner, (SQLSubquery, SQLSelect)) or isinstance(inner, _FC)

            if (
                isinstance(sql_ast, SQLSubquery)
                and isinstance(sql_ast.query, SQLSelect)
                and sql_ast.query.from_clause is not None
                and (
                    self._is_scalar_aggregate_select(sql_ast.query)
                    or _from_is_derived(sql_ast.query.from_clause)
                )
            ):
                return SQLSelect(
                    columns=[
                        SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                        SQLAlias(expr=sql_ast, alias=meta.value_column),
                    ],
                    from_clause=SQLAlias(
                        expr=SQLIdentifier(name="_patients"),
                        alias="_pt",
                    ),
                    joins=joins if joins else None,
                )
            # Unwrap SQLSubquery → SQLSelect for structural inspection
            if isinstance(sql_ast, SQLSubquery) and isinstance(sql_ast.query, SQLSelect):
                sql_ast = sql_ast.query
            # Fix stale "_pt" alias references in UNKNOWN-shape CTEs.
            # Same issue as RESOURCE_ROWS: expressions translator falls back to
            # "_pt" when patient_alias is None during translate_library().
            from ..translator.ast_utils import replace_qualified_alias
            if isinstance(sql_ast, SQLSelect):
                from_alias = None
                if isinstance(sql_ast.from_clause, SQLAlias):
                    from_alias = sql_ast.from_clause.alias
                elif isinstance(sql_ast.from_clause, SQLIdentifier) and sql_ast.from_clause.quoted:
                    from_alias = sql_ast.from_clause.name
                if from_alias and from_alias != "_pt":
                    sql_ast = replace_qualified_alias(sql_ast, "_pt", from_alias)

                # Check if it already has patient_id
                has_patient_id = self._select_has_patient_id(sql_ast)
                if has_patient_id:
                    if joins:
                        if from_alias and from_alias != "_pt":
                            fixed_joins = []
                            for j in joins:
                                on_cond = self._replace_patient_alias_in_condition(
                                    j.on_condition, "_pt", from_alias
                                )
                                fixed_joins.append(SQLJoin(
                                    join_type=j.join_type,
                                    table=j.table,
                                    alias=j.alias,
                                    on_condition=on_cond,
                                ))
                            joins = fixed_joins
                        existing = list(sql_ast.joins) if sql_ast.joins else []
                        return SQLSelect(
                            columns=sql_ast.columns,
                            from_clause=sql_ast.from_clause,
                            joins=existing + joins,
                            where=sql_ast.where,
                            group_by=sql_ast.group_by,
                            having=sql_ast.having,
                            order_by=sql_ast.order_by,
                            distinct=sql_ast.distinct,
                            limit=sql_ast.limit,
                        )
                    return sql_ast
            # Wrap with patient_id from _patients
            # When sql_ast is a SELECT/UNION, check if it already contains patient_id
            # and use RESOURCE_ROWS treatment (pass through) rather than scalar subquery
            from ..translator.types import SQLSubquery, SQLUnion
            if isinstance(sql_ast, (SQLSelect, SQLUnion)):
                # Fix stale "_pt" alias in unions
                if isinstance(sql_ast, SQLUnion):
                    fixed_operands = []
                    for op in sql_ast.operands:
                        inner_op = op
                        if isinstance(inner_op, SQLSubquery) and isinstance(inner_op.query, SQLSelect):
                            inner_op = inner_op.query
                        op_from_alias = None
                        if isinstance(inner_op, SQLSelect):
                            if isinstance(inner_op.from_clause, SQLAlias):
                                op_from_alias = inner_op.from_clause.alias
                            elif isinstance(inner_op.from_clause, SQLIdentifier) and inner_op.from_clause.quoted:
                                op_from_alias = inner_op.from_clause.name
                        if op_from_alias and op_from_alias != "_pt":
                            fixed_operands.append(replace_qualified_alias(op, "_pt", op_from_alias))
                        else:
                            fixed_operands.append(op)
                    sql_ast = SQLUnion(operands=fixed_operands, distinct=sql_ast.distinct)

                # Check if the inner query has patient_id — if so, treat as RESOURCE_ROWS
                if isinstance(sql_ast, SQLSelect):
                    has_pid = self._select_has_patient_id(sql_ast)
                elif isinstance(sql_ast, SQLUnion):
                    has_pid = self._union_has_patient_id(sql_ast)
                else:
                    has_pid = False

                if has_pid:
                    if joins:
                        existing = list(sql_ast.joins) if sql_ast.joins and isinstance(sql_ast, SQLSelect) else []
                        if isinstance(sql_ast, SQLSelect):
                            return SQLSelect(
                                columns=sql_ast.columns,
                                from_clause=sql_ast.from_clause,
                                joins=existing + joins,
                                where=sql_ast.where,
                                group_by=sql_ast.group_by,
                                having=sql_ast.having,
                                order_by=sql_ast.order_by,
                                distinct=sql_ast.distinct,
                                limit=sql_ast.limit,
                            )
                    return sql_ast

                # No patient_id — try to add it recursively
                if isinstance(sql_ast, SQLSelect):
                    sql_ast = self._add_patient_id_recursive(sql_ast)
                    if self._select_has_patient_id(sql_ast):
                        return sql_ast
                elif isinstance(sql_ast, SQLUnion):
                    rewritten = self._add_patient_id_to_union(sql_ast)
                    return rewritten

                # Last resort: scalar subquery wrapping
                column_expr = SQLSubquery(query=sql_ast)
            else:
                column_expr = sql_ast
            return SQLSelect(
                columns=[
                    SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                    SQLAlias(expr=column_expr, alias=meta.value_column),
                ],
                from_clause=SQLAlias(
                    expr=SQLIdentifier(name="_patients"),
                    alias="_pt",
                ),
                joins=joins if joins else None,
            )

    # ------------------------------------------------------------------
    # CTE building helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_let_cte_source(cte_body, prov_to_actual: dict):
        """Fix the FROM clause CTE name in a let-variable CTE body.

        During translation, let-variable CTEs use provisional names that embed
        valueset URLs (e.g. "MedicationRequest: http://...").  The retrieve
        optimizer later assigns display names (e.g. "MedicationRequest:
        Antidepressant Medication").  This method swaps the provisional name
        for the actual one so the generated SQL references a valid CTE.
        """
        from ..translator.types import SQLSelect, SQLAlias, SQLIdentifier
        if not isinstance(cte_body, SQLSelect):
            return cte_body
        fc = cte_body.from_clause
        if not isinstance(fc, SQLAlias) or not isinstance(fc.expr, SQLIdentifier):
            return cte_body
        provisional = fc.expr.name
        actual = prov_to_actual.get(provisional, provisional)
        if actual != provisional:
            import dataclasses as _dc
            new_ident = SQLIdentifier(name=actual, quoted=True)
            new_from = SQLAlias(expr=new_ident, alias=fc.alias)
            # dataclasses.replace preserves ALL clauses (joins, having,
            # distinct, distinct_on) — the hand-built reconstruction silently
            # dropped them (review MEDIUM-10).
            return _dc.replace(cte_body, from_clause=new_from)
        return cte_body

    @staticmethod
    def _generate_function_cte_name(func_name: str, cql_def_name: str) -> str:
        """Generate a deterministic, collision-resistant CTE name for a promoted function.

        Uses a short hash suffix to avoid collisions from long definition names
        that would otherwise clash after truncation.

        Args:
            func_name: The CQL function name (without library prefix).
            cql_def_name: The CQL definition name of the source.

        Returns:
            A deterministic CTE name like ``_fn_funcName_defName_abc123``.
        """
        return generate_function_cte_name(func_name, cql_def_name)

    @staticmethod
    def _resolve_function_cte_source(cte_body, definition_ctes: dict):
        """Fix the FROM clause CTE name in a function promotion CTE body.

        During translation, function promotion CTEs use the CQL definition
        name (e.g. "Elective Inpatient Encounter") as the FROM clause target.
        The CTE emission loop later assigns the actual quoted CTE name.
        This method swaps the provisional name for the actual one.
        """
        from ..translator.types import SQLSelect, SQLAlias, SQLIdentifier
        if not isinstance(cte_body, SQLSelect):
            return cte_body
        fc = cte_body.from_clause
        if not isinstance(fc, SQLAlias) or not isinstance(fc.expr, SQLIdentifier):
            return cte_body
        provisional = fc.expr.name
        entry = definition_ctes.get(provisional)
        if entry is None:
            # Profile-suffix tolerance: the promotion pre-scan names a source
            # retrieve WITHOUT its distinguishing profile suffix, while the
            # emitted retrieve CTE may carry one ("... (us-quality-core-
            # medicationrequest)"). Resolve to the unique suffixed spelling
            # so the fn CTE's FROM points at a CTE that actually exists
            # (CMS156: otherwise the promotion CTE is never emitted and the
            # fallback path diverges from baseline).
            prefix = provisional + " ("
            matches = [k for k in definition_ctes if k.startswith(prefix)]
            if len(matches) == 1:
                entry = definition_ctes[matches[0]]
        if entry:
            actual = entry[0].strip('"')  # (quoted_name, has_resource)
            if actual != provisional:
                new_ident = SQLIdentifier(name=actual, quoted=True)
                new_from = SQLAlias(expr=new_ident, alias=fc.alias)
                return SQLSelect(
                    columns=cte_body.columns,
                    from_clause=new_from,
                    where=cte_body.where,
                    group_by=cte_body.group_by,
                    order_by=cte_body.order_by,
                    limit=cte_body.limit,
                )
        return cte_body

    def _build_definition_cte_with_patient_id(
        self,
        name: str,
        expr: SQLExpression,
        existing_ctes: Dict[str, tuple],
    ) -> tuple:
        """
        Build a CTE for a definition that includes patient_id.

        This method now delegates to _wrap_definition_cte for AST-based wrapping,
        using DefinitionMeta to determine the wrapping strategy.

        Args:
            name: The definition name.
            expr: The translated SQL expression.
            existing_ctes: Dictionary mapping name -> (quoted_name, has_resource).

        Returns:
            Tuple of (SQLExpression AST for CTE body, boolean indicating if resource column exists).
        """
        from ..translator.context import RowShape
        from ..translator.types import SQLSelect, SQLUnion, SQLSubquery, SQLAlias, SQLIdentifier, SQLQualifiedIdentifier

        # Get metadata for this definition
        meta = self._context.definition_meta.get(name)

        if meta is not None:
            # Preserve the identity passthrough for included Boolean defines.
            # Local aliases in audit mode need their own wrapper to retain
            # the definition's evidence breadcrumbs.
            if meta.is_scalar_boolean:
                from .expressions._utils import resolve_definition_ref_name

                source_ast = self._context._definition_cql_asts.get(name)
                target_name = resolve_definition_ref_name(source_ast, self._context)
                target_meta = self._context.get_definition_meta(target_name) if target_name else None
                if (
                    target_name in existing_ctes
                    and target_meta is not None
                    and target_meta.is_scalar_boolean
                    and target_meta.is_predicate_boolean == meta.is_predicate_boolean
                    and (
                        not self._context.audit_mode
                        or any(target_name.startswith(f"{alias}.") for alias in self._context.includes)
                    )
                ):
                    return (
                        SQLSelect(from_clause=SQLIdentifier(name=target_name, quoted=True)),
                        False,
                    )
            # Gap 15: Identity definition passthrough
            # If this definition references exactly one other definition CTE
            # with the same shape, emit SELECT * FROM "target_cte" instead of
            # redundant LEFT JOIN + EXISTS wrapping.

            # Check for direct CTE reference (e.g., SDE."SDE Ethnicity" → SQLIdentifier)
            direct_ref = expr
            if isinstance(direct_ref, SQLSubquery) and isinstance(direct_ref.query, SQLSelect):
                inner = direct_ref.query
                if inner.from_clause and not inner.where and len(inner.columns or []) <= 1:
                    direct_ref = inner.from_clause
            if isinstance(direct_ref, SQLIdentifier) and direct_ref.quoted:
                target_name = direct_ref.name
                # Check both definition CTEs and retrieve CTEs
                _is_retrieve_cte = any(c.name == target_name for c in self._retrieve_ctes)
                if target_name in existing_ctes:
                    target_meta = self._context.definition_meta.get(target_name)
                    if (
                        target_meta is None
                        or target_meta.is_predicate_boolean == meta.is_predicate_boolean
                    ):
                        identity_select = SQLSelect(
                            from_clause=SQLIdentifier(name=target_name, quoted=True),
                        )
                        # Use target CTE's has_resource — the identity SELECT * inherits
                        # the target's columns, so resource presence must match the target.
                        _, target_has_resource = existing_ctes[target_name]
                        has_resource = target_has_resource
                        return (identity_select, has_resource)
                elif _is_retrieve_cte:
                    # Bare retrieve without WHERE clause (e.g., define 'X': [Condition])
                    # Retrieve CTEs always have resource columns.
                    identity_select = SQLSelect(
                        from_clause=SQLIdentifier(name=target_name, quoted=True),
                    )
                    return (identity_select, True)

            if meta.tracked_refs and len(meta.tracked_refs) == 1:
                ref_key = next(iter(meta.tracked_refs))
                target_name = ref_key[0] if isinstance(ref_key, tuple) else ref_key
                if target_name in existing_ctes:
                    target_meta = self._context.definition_meta.get(target_name)
                    # Allow identity passthrough when shapes match OR when
                    # meta.shape is UNKNOWN (stale from prior translate_library call)
                    shapes_compatible = (
                        target_meta
                        and target_meta.is_predicate_boolean == meta.is_predicate_boolean
                        and (
                            target_meta.shape == meta.shape
                            or meta.shape == RowShape.UNKNOWN
                        )
                    )
                    if shapes_compatible:
                        # Only use identity passthrough if the expression is
                        # structurally a simple CTE reference (SELECT * FROM cte,
                        # bare identifier, SELECT col FROM cte, or scalar
                        # alias.value). Complex expressions that merely
                        # *reference* one definition CTE (e.g. EXISTS queries)
                        # must NOT be short-circuited.
                        is_simple_ref = False
                        check_expr = expr
                        if isinstance(check_expr, SQLSubquery) and isinstance(check_expr.query, SQLSelect):
                            inner = check_expr.query
                            if inner.from_clause and not inner.where:
                                cols = inner.columns or []
                                if len(cols) <= 1:
                                    check_expr = inner.from_clause
                        if isinstance(check_expr, SQLSelect) and check_expr.from_clause and not check_expr.where:
                            cols = check_expr.columns or []
                            if len(cols) == 0:
                                check_expr = check_expr.from_clause
                        if isinstance(check_expr, SQLIdentifier) and check_expr.quoted:
                            is_simple_ref = True
                        if isinstance(check_expr, SQLAlias) and isinstance(check_expr.expr, SQLIdentifier):
                            is_simple_ref = True
                        # CTE reference via alias: alias.value or alias.resource
                        if isinstance(check_expr, SQLQualifiedIdentifier):
                            ref_info = next(iter(meta.tracked_refs.values()))
                            if (hasattr(ref_info, 'alias') and
                                    len(check_expr.parts) == 2 and
                                    check_expr.parts[0] == ref_info.alias and
                                    check_expr.parts[1] in ('value', 'resource')):
                                is_simple_ref = True

                        if is_simple_ref:
                            # Use target's has_resource (accounts for PATIENT_SCALAR
                            # definitions that store FHIR resources).
                            identity_select = SQLSelect(
                                from_clause=SQLIdentifier(name=target_name, quoted=True),
                            )
                            has_resource = (target_meta.has_resource if target_meta
                                            else meta.has_resource)
                            return (identity_select, has_resource)

            # Use the new AST-based wrapping approach
            wrapped_ast = self._wrap_definition_cte(name, expr, meta)
            # Fix nested UNIONs that reference CTEs with value columns.
            # to_sql() normalization hardcodes 'resource' but some CTEs use 'value'.
            wrapped_ast = self._normalize_nested_union_columns(wrapped_ast)
            # In audit mode, non-boolean CTEs may have audit macros leaked into
            # WHERE/CASE WHEN conditions from global expression translation.
            # Strip them for all shapes EXCEPT PATIENT_SCALAR Boolean (which
            # intentionally carries audit structs as its output column).
            _is_boolean_scalar = meta.is_predicate_boolean
            if self._context.audit_mode and not _is_boolean_scalar:
                from ..translator.expressions._query import _deep_demote_audit_in_sql
                wrapped_ast = _deep_demote_audit_in_sql(
                    wrapped_ast, demote_projections=bool(meta.projects_value)
                )
                # Non-audit expressions can read Boolean values from the
                # value-bearing pre-compute CTE without materializing evidence.
                precte_map = getattr(self, '_precte_name_map', {})
                if precte_map:
                    wrapped_ast = self._rewrite_cte_references(wrapped_ast, precte_map)
            # Determine has_resource from the actual wrapped AST, not just metadata.
            # The wrapping may produce (patient_id, value) even for RESOURCE_ROWS
            # shapes when the source CTE only has value columns.
            if isinstance(wrapped_ast, SQLSelect):
                has_resource = self._select_has_resource(wrapped_ast)
            else:
                has_resource = meta.shape == RowShape.RESOURCE_ROWS
            return (wrapped_ast, has_resource)

        # Fallback for definitions without metadata (should be rare)
        # Check if expression is already a proper SELECT with patient_id
        if isinstance(expr, SQLSelect):
            has_resource = self._select_has_resource(expr)
            # Use AST helper to determine if patient_id present
            if self._select_has_patient_id(expr):
                return (expr, has_resource)
            # Need to add patient_id
            wrapped = SQLSelect(
                columns=[SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                         SQLAlias(expr=SQLSubquery(query=expr), alias="value")],
                from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
            )
            return (wrapped, False)

        if isinstance(expr, SQLUnion):
            return (expr, True)  # Union from retrieves has resource

        # Default fallback
        wrapped = SQLSelect(
            columns=[SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                     SQLAlias(expr=SQLSubquery(query=expr), alias="value")],
            from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
        )
        return (wrapped, False)

    def _wrap_expression_in_select(
        self,
        expr: SQLExpression,
    ) -> "SQLSelect":
        """
        Wrap a non-SELECT expression in a SQLSelect for JOIN optimization.

        When an expression (boolean, EXISTS, comparison, etc.) has tracked JOINs,
        we need to wrap it in a SELECT statement so _build_cte_from_ast() can
        add the JOINs and convert correlated subqueries.

        Args:
            expr: The SQLExpression to wrap (e.g., SQLBinaryOp, SQLExists).

        Returns:
            SQLSelect with the expression in WHERE or SELECT clause.
        """
        from ..translator.types import (
            SQLSelect, SQLAlias, SQLIdentifier, SQLQualifiedIdentifier,
            SQLBinaryOp, SQLExists, SQLNull, SQLFunctionCall, SQLRaw
        )

        # FROM _patients AS p — the "_pt" alias is required for _pt.patient_id references
        patients_from = SQLAlias(
            expr=SQLIdentifier(name="_patients", quoted=False),
            alias="_pt"
        )

        # Check if expression is boolean-like (goes in WHERE clause)
        is_boolean = isinstance(expr, (SQLBinaryOp, SQLExists))
        if isinstance(expr, SQLBinaryOp):
            # Check if it's a boolean operator
            bool_ops = {'AND', 'OR', 'IS', 'IS NOT', '=', '!=', '<>', '<', '>', '<=', '>='}
            is_boolean = expr.operator.upper() in bool_ops

        # Audit macros return structs — extract .result for WHERE clause
        _audit_names = {"audit_and", "audit_or", "audit_or_all", "audit_not", "audit_leaf", "audit_comparison", "audit_breadcrumb", "compact_audit"}
        is_audit_struct = (
            isinstance(expr, SQLFunctionCall) and expr.name in _audit_names
        )
        if is_audit_struct:
            is_boolean = True

        if is_boolean:
            where_expr = expr
            if is_audit_struct:
                # Extract .result from the audit struct for the WHERE predicate
                from ..translator.expressions._query import _demote_audit_struct_to_bool
                where_expr = _demote_audit_struct_to_bool(where_expr)
            # Build: SELECT _pt.patient_id FROM _patients AS p WHERE <expr>
            return SQLSelect(
                columns=[SQLQualifiedIdentifier(parts=["_pt", "patient_id"])],
                from_clause=patients_from,
                where=where_expr,
                joins=[],  # JOINs will be added by _build_cte_from_ast
            )
        else:
            # Build: SELECT _pt.patient_id, <expr> AS value FROM _patients AS p
            _select = SQLSelect(
                columns=[
                    SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                    (expr, "value"),  # Tuple for aliased column
                ],
                from_clause=patients_from,
                joins=[],  # JOINs will be added by _build_cte_from_ast
            )
            return _select

    def _build_cte_from_ast(
        self,
        name: str,
        select: "SQLSelect",
        existing_ctes: Dict[str, tuple],
    ) -> Optional[tuple]:
        """
        Build a CTE from a SQLSelect AST.

        This method processes the AST directly for better optimization,
        including CTE dependency detection and scalar subquery conversion.

        Args:
            name: The definition name.
            select: The SQLSelect AST to process.
            existing_ctes: Dictionary mapping name -> (quoted_name, has_resource).

        Returns:
            Tuple of (SQLExpression AST for CTE body, boolean indicating if resource column exists),
            or None if AST processing cannot handle this case (falls back to string-based).
        """
        from ..translator.types import SQLSelect, SQLIdentifier, SQLJoin, SQLBinaryOp, SQLQualifiedIdentifier, SQLSubquery, SQLAlias, SQLRaw

        # Unwrap SQLSubquery → SQLSelect for CTE body usage
        if isinstance(select, SQLSubquery) and isinstance(select.query, SQLSelect):
            select = select.query

        # Check for CTE dependencies using AST traversal
        cte_names = set(existing_ctes.keys())
        refs = self._find_cte_references(select, cte_names)

        has_resource = self._select_has_resource(select)

        # Track CTE references in query_builder
        for ref_name in refs:
            if self._context.query_builder:
                self._context.query_builder.track_cte_reference(ref_name)

        # Determine the patient alias based on which path we'll take
        # This is needed for scalar subquery conversion (JOINs need the right alias)
        patient_alias = "_pt"  # Default: FROM patients _pt

        # Check if we have a dependency on another CTE
        dep_cte = None
        dep_has_resource = False
        for dep_name, (dep_cte_name, has_res) in existing_ctes.items():
            if dep_name in refs:
                dep_cte = dep_cte_name
                dep_has_resource = has_res
                patient_alias = "d"  # FROM dep_cte d
                break

        # If no dependency, check if this is a retrieve from resources
        if dep_cte is None and self._is_ast_retrieve(select):
            patient_alias = "r"  # FROM resources r

        # Apply AST-based scalar subquery conversion AND add JOINs from tracked references
        # This ensures JOINs are placed inside the CTE definition, not at the final SELECT
        if self._context.query_builder and self._context.query_builder.has_references():
            cte_refs = self._context.query_builder.cte_references.copy()

            # First, convert any existing subquery nodes (for legacy code)
            select = self._convert_scalar_subqueries_to_joins_ast(select, cte_refs, patient_alias)

            # Second, add JOINs for tracked references (modern approach)
            # When expressions call track_cte_reference(), they return direct alias references
            # (e.g., j1.resource), so we need to generate the actual JOINs
            select = self._add_joins_from_tracked_refs(select, cte_refs, patient_alias)

        # Now route to the appropriate handler with the converted AST

        # Get the dependent CTE info if there's a dependency
        if dep_cte is not None:
            # This definition depends on another CTE
            # We need to wrap or modify the select appropriately
            return self._wrap_ast_with_patient_id(select, dep_cte, dep_has_resource, existing_ctes)

        # No dependencies - check if this is a retrieve from resources
        if self._is_ast_retrieve(select):
            # Modify the AST to include patient_id
            return self._modify_ast_retrieve_with_patient_id(select)

        # Check if this looks like a boolean/exists expression
        if self._is_ast_boolean_expression(select):
            return self._wrap_ast_boolean_with_patient_id(select, existing_ctes)

        # Check if this is a query expression with an aliased CTE reference in FROM clause
        # These need CROSS JOIN LATERAL to properly bind the alias
        from ..translator.types import SQLAlias, SQLIdentifier as SQLId
        if select.from_clause is not None:
            is_aliased_cte_ref = False
            is_cte_ref_without_alias = False
            cte_name_for_lateral = None

            if isinstance(select.from_clause, SQLAlias):
                # This is: SELECT ... FROM "CTE Name" AS alias WHERE ...
                # Check if the underlying expression is a CTE reference (identifier with colon)
                if isinstance(select.from_clause.expr, SQLId):
                    cte_name = select.from_clause.expr.name
                    if self._is_known_cte(cte_name, existing_ctes) or cte_name.startswith('"'):
                        is_aliased_cte_ref = True
                        cte_name_for_lateral = cte_name
            elif isinstance(select.from_clause, SQLId):
                # Check if this is a CTE reference without explicit alias
                cte_name = select.from_clause.name
                if self._is_known_cte(cte_name, existing_ctes):
                    is_cte_ref_without_alias = True
                    cte_name_for_lateral = cte_name

            if is_aliased_cte_ref or is_cte_ref_without_alias:
                # Wrap in CROSS JOIN LATERAL pattern for proper per-patient evaluation
                lateral = SQLSelect(
                    columns=[SQLQualifiedIdentifier(parts=["_pt", "patient_id"]), SQLQualifiedIdentifier(parts=["t", "*"])],
                    from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
                    joins=[SQLJoin(join_type="CROSS JOIN LATERAL", table=SQLSubquery(query=select), alias="t")],
                )
                return (lateral, True)

        # Default case: wrap with patients table
        # Use AST-based check for patient_id presence
        if not self._select_has_patient_id(select):
            wrapped = SQLSelect(
                columns=[SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                         SQLAlias(expr=SQLSubquery(query=select), alias="value")],
                from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
            )
            return (wrapped, False)

        # Return the AST as-is if it already has patient_id
        return (select, has_resource)

    # ------------------------------------------------------------------
    # Union / column normalization
    # ------------------------------------------------------------------

    def _normalize_nested_union_columns(self, ast: "SQLExpression") -> "SQLExpression":
        """Recursively fix UNION operands that reference CTEs with ``value`` columns.

        The ``to_sql()`` normalization in ``types.py`` hardcodes ``resource`` as
        the data column name.  However, some definition CTEs use ``value``
        (PATIENT_MULTI_VALUE shape).  This pass walks the entire AST and, for
        every UNION/INTERSECT/EXCEPT operand that is a bare CTE reference or
        ``SELECT * FROM "CTE"``, rewrites it to use the correct column name
        from ``definition_meta``.

        This must run *before* ``to_sql()`` so the SQL-level normalization
        in ``types.py`` sees operands with explicit column lists and does not
        need to guess column names.
        """
        from ..translator.types import (
            SQLSelect, SQLSubquery, SQLUnion, SQLIntersect, SQLExcept,
            SQLIdentifier, SQLAlias, SQLQualifiedIdentifier,
        )

        def _fix_set_operands(set_expr):
            """Normalize operands of a set expression."""
            fixed = []
            changed = False
            for op in set_expr.operands:
                new_op = _fix_operand(op)
                # Also recurse into the operand itself
                new_op = _walk(new_op)
                if new_op is not op:
                    changed = True
                fixed.append(new_op)
            if not changed:
                return set_expr
            if isinstance(set_expr, SQLUnion):
                return SQLUnion(operands=fixed, distinct=set_expr.distinct)
            elif isinstance(set_expr, SQLIntersect):
                return SQLIntersect(operands=fixed)
            else:
                return SQLExcept(operands=fixed)

        def _fix_operand(op):
            """Fix a single UNION operand to use correct column names."""
            # Case 1: Bare quoted identifier → SELECT patient_id, <col> FROM "CTE"
            cte_name = None
            from_clause = None

            if isinstance(op, SQLIdentifier) and op.quoted:
                cte_name = op.name
                from_clause = op
            elif isinstance(op, SQLSubquery) and isinstance(op.query, SQLIdentifier) and op.query.quoted:
                cte_name = op.query.name
                from_clause = op.query

            if cte_name and from_clause:
                meta = self._context.definition_meta.get(cte_name)
                if meta and not meta.has_resource:
                    val_col = meta.value_column or "value"
                    return SQLSubquery(query=SQLSelect(
                        columns=[
                            SQLIdentifier(name="patient_id"),
                            SQLAlias(expr=SQLIdentifier(name=val_col), alias="resource"),
                        ],
                        from_clause=from_clause,
                    ))
                elif meta:
                    return SQLSubquery(query=SQLSelect(
                        columns=[
                            SQLIdentifier(name="patient_id"),
                            SQLIdentifier(name="resource"),
                        ],
                        from_clause=from_clause,
                    ))
                return op

            # Case 2: SELECT * FROM "CTE" → expand with correct column names
            inner = op
            was_subquery = isinstance(inner, SQLSubquery) and isinstance(inner.query, SQLSelect)
            if was_subquery:
                inner = inner.query
            if isinstance(inner, SQLSelect):
                cols = inner.columns or []
                is_star = (
                    len(cols) == 1
                    and isinstance(cols[0], SQLIdentifier)
                    and cols[0].name == "*"
                )
                if is_star and inner.from_clause:
                    from_ref = inner.from_clause
                    if isinstance(from_ref, SQLAlias):
                        from_ref = from_ref.expr
                    if isinstance(from_ref, SQLIdentifier) and from_ref.quoted:
                        ref_name = from_ref.name
                        ref_meta = self._context.definition_meta.get(ref_name)
                        if ref_meta and not ref_meta.has_resource:
                            val_col = ref_meta.value_column or "value"
                            fixed_inner = SQLSelect(
                                columns=[
                                    SQLIdentifier(name="patient_id"),
                                    SQLAlias(
                                        expr=SQLIdentifier(name=val_col),
                                        alias="resource",
                                    ),
                                ],
                                from_clause=inner.from_clause,
                                where=inner.where,
                                joins=inner.joins,
                                order_by=inner.order_by,
                                distinct=inner.distinct,
                                limit=inner.limit,
                            )
                            return SQLSubquery(query=fixed_inner) if was_subquery else fixed_inner
                        elif ref_meta:
                            fixed_inner = SQLSelect(
                                columns=[
                                    SQLIdentifier(name="patient_id"),
                                    SQLIdentifier(name="resource"),
                                ],
                                from_clause=inner.from_clause,
                                where=inner.where,
                                joins=inner.joins,
                                order_by=inner.order_by,
                                distinct=inner.distinct,
                                limit=inner.limit,
                            )
                            return SQLSubquery(query=fixed_inner) if was_subquery else fixed_inner
            return op

        def _walk(node):
            """Recursively walk the AST and fix set expression operands."""
            if isinstance(node, (SQLUnion, SQLIntersect, SQLExcept)):
                return _fix_set_operands(node)
            if isinstance(node, SQLSubquery):
                new_q = _walk(node.query)
                if new_q is not node.query:
                    return SQLSubquery(query=new_q)
                return node
            if isinstance(node, SQLSelect):
                changed = False
                # Walk columns (correlated subqueries may contain UNIONs)
                new_cols = []
                for col in (node.columns or []):
                    new_col = _walk(col)
                    if new_col is not col:
                        changed = True
                    new_cols.append(new_col)
                # Walk FROM clause
                new_from = _walk(node.from_clause) if node.from_clause else node.from_clause
                if new_from is not node.from_clause:
                    changed = True
                # Walk WHERE
                new_where = _walk(node.where) if node.where else node.where
                if new_where is not node.where:
                    changed = True
                if changed:
                    return SQLSelect(
                        columns=new_cols,
                        from_clause=new_from,
                        where=new_where,
                        joins=node.joins,
                        group_by=node.group_by,
                        having=node.having,
                        order_by=node.order_by,
                        limit=node.limit,
                        distinct=node.distinct,
                        distinct_on=node.distinct_on,
                    )
                return node
            if isinstance(node, SQLAlias):
                new_expr = _walk(node.expr)
                if new_expr is not node.expr:
                    return SQLAlias(expr=new_expr, alias=node.alias)
                return node
            return node

        return _walk(ast)

    def _normalize_union_to_patient_id(self, union: "SQLUnion") -> "SQLSelect":
        """Normalize a SQLUnion with mismatched columns to patient-scoped SELECT.

        For population definitions, CQL union means "patient is in this set if
        any branch includes them." We convert to OR of EXISTS checks, producing
        (patient_id, TRUE AS value) so downstream CTE references work.
        """
        from ..translator.types import (
            SQLSelect, SQLSubquery, SQLIdentifier, SQLAlias,
            SQLQualifiedIdentifier, SQLUnion as SQLUnionType,
            SQLBinaryOp, SQLExists, SQLUnaryOp, SQLLiteral,
        )
        conditions = []
        p_pid = SQLQualifiedIdentifier(parts=["_pt", "patient_id"])
        for op in (union.operands or []):
            inner = op
            if isinstance(inner, SQLSubquery):
                inner = inner.query
            # Check if the operand has patient_id column
            has_pid = False
            if isinstance(inner, SQLSelect) and inner.columns:
                has_pid = self._select_has_patient_id(inner)
            elif isinstance(inner, SQLSelect) and not inner.columns:
                has_pid = True  # SELECT * assumed to have patient_id

            if has_pid:
                exists_sub = SQLSelect(
                    columns=[SQLLiteral(value=1)],
                    from_clause=SQLAlias(
                        expr=SQLSubquery(query=inner),
                        alias="sub",
                    ),
                    where=SQLBinaryOp(
                        operator="=",
                        left=SQLQualifiedIdentifier(parts=["sub", "patient_id"]),
                        right=p_pid,
                    ),
                )
                conditions.append(SQLExists(subquery=SQLSubquery(query=exists_sub)))
            else:
                # Scalar operand (no patient_id): check if non-null
                operand = SQLSubquery(query=inner) if isinstance(inner, SQLSelect) else op
                conditions.append(SQLUnaryOp(
                    operator="IS NOT NULL",
                    operand=operand,
                    prefix=False,
                ))

        # Combine with OR
        if not conditions:
            return SQLSelect(
                columns=[p_pid, SQLAlias(expr=SQLLiteral(value=False), alias="value")],
                from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
                where=SQLLiteral(value=False),
            )
        combined = conditions[0]
        for cond in conditions[1:]:
            combined = SQLBinaryOp(operator="OR", left=combined, right=cond)
        return SQLSelect(
            columns=[
                SQLQualifiedIdentifier(parts=["_pt", "patient_id"]),
                SQLAlias(expr=SQLLiteral(value=True), alias="value"),
            ],
            from_clause=SQLAlias(expr=SQLIdentifier(name="_patients"), alias="_pt"),
            where=combined,
        )

    def _passthrough_audit_item(
        self,
        sql_ast: "SQLSelect",
        from_alias: str,
        from_cte_name: str,
        def_name: str,
    ) -> "SQLSelect":
        """Pass _audit_item through from the source CTE to this definition CTE.

        In audit mode, RESOURCE_ROWS definition CTEs must carry the _audit_item
        column from their underlying retrieve (or definition) CTE so that
        PATIENT_SCALAR Boolean definitions higher up can collect evidence.

        For example:
          "Qualifying Encounters" selects FROM "Encounter" which has _audit_item.
          Without passthrough, "Initial Population" (exists "Qualifying Encounters")
          cannot access the Encounter evidence.

        Args:
            sql_ast: The already-built RESOURCE_ROWS SELECT (post _ensure_resource_column).
            from_alias: The alias used for column references in sql_ast (e.g. "Encounter").
            from_cte_name: The actual CTE name to check against audit CTE registries.
            def_name: The definition name being built (registered if passthrough is added).

        Returns:
            Modified sql_ast with _audit_item appended (if applicable), unchanged otherwise.
        """
        from ..translator.types import SQLAlias, SQLQualifiedIdentifier, SQLSelect

        # Check if the source CTE has _audit_item (either a retrieve or a definition CTE)
        retrieve_cte_names = getattr(self._context, '_audit_retrieve_cte_names', set())
        definition_cte_names = getattr(self._context, '_audit_definition_cte_names', set())
        all_audit_cte_names = retrieve_cte_names | definition_cte_names
        if from_cte_name not in all_audit_cte_names:
            return sql_ast

        # Check if _audit_item is already in the SELECT columns to avoid duplication
        for col in (sql_ast.columns or []):
            col_expr = col.expr if isinstance(col, SQLAlias) else col
            if isinstance(col_expr, SQLQualifiedIdentifier) and col_expr.parts[-1] == '_audit_item':
                self._register_audit_definition_cte(def_name)
                return sql_ast
            from ..translator.types import SQLIdentifier as _SQLID
            if isinstance(col_expr, _SQLID) and col_expr.name == '_audit_item':
                self._register_audit_definition_cte(def_name)
                return sql_ast
            # SELECT * already includes _audit_item from the source CTE
            if isinstance(col_expr, _SQLID) and col_expr.name == '*':
                self._register_audit_definition_cte(def_name)
                return sql_ast

        # Add <from_alias>._audit_item AS _audit_item to the SELECT list
        ref = from_alias or from_cte_name
        audit_col = SQLAlias(
            expr=SQLQualifiedIdentifier(parts=[ref, '_audit_item']),
            alias='_audit_item',
        )
        new_sql = SQLSelect(
            columns=list(sql_ast.columns or []) + [audit_col],
            from_clause=sql_ast.from_clause,
            joins=sql_ast.joins,
            where=sql_ast.where,
            group_by=sql_ast.group_by,
            having=sql_ast.having,
            order_by=sql_ast.order_by,
            distinct=sql_ast.distinct,
            limit=sql_ast.limit,
        )
        self._register_audit_definition_cte(def_name)
        return new_sql

    def _register_audit_definition_cte(self, name: str) -> None:
        """Register a definition CTE as having an _audit_item column."""
        if not hasattr(self._context, '_audit_definition_cte_names'):
            self._context._audit_definition_cte_names = set()
        self._context._audit_definition_cte_names.add(name)

    def _resolve_source_resource_ctes(
        self,
        sql_ast: "SQLExpression",
        _visited: Optional[set] = None,
        target_meta: Optional["DefinitionMeta"] = None,
    ) -> set:
        """
        Recursively find all RESOURCE_ROWS CTE names that sql_ast transitively depends on.

        Handles three cases:
          - Retrieve CTEs (_audit_retrieve_cte_names) → return directly
          - RESOURCE_ROWS definition CTEs (_audit_definition_cte_names) → return directly
          - PATIENT_SCALAR non-boolean definition CTEs → use their pre-computed
            source_resource_ctes list (avoids re-scanning the whole sub-tree)

        Called when building PATIENT_SCALAR non-boolean CTEs so that comparison-based
        boolean definitions higher up can locate evidence via Strategy 3 in
        _collect_audit_evidence_exprs.

        QA-D9S-001: when ``target_meta`` is supplied, population evidence filters
        recorded on referenced definitions' metas are merged into it (conflicting
        filters for the same CTE from two different arms are dropped — ambiguous
        which arm's rows are the causal evidence).  Merging happens here because
        ``context.definitions`` is cleared before population-SQL generation, so the
        dependency chain can only be walked at translate time; referenced
        definitions translate first, so their filters (and everything they merged
        transitively) are already final.
        """
        if _visited is None:
            _visited = set()

        def _merge_filters(sub_meta) -> None:
            if target_meta is None or sub_meta is None:
                return
            for cte, flt in (getattr(sub_meta, 'population_evidence_filters', {}) or {}).items():
                cur = getattr(target_meta, 'population_evidence_filters', None) or {}
                if cte in cur:
                    if cur[cte] != flt:
                        # Conflicting filters from two arms: ambiguous — drop.
                        target_meta.population_evidence_filters = {
                            k: v for k, v in cur.items() if k != cte
                        }
                    continue
                cur[cte] = flt
                target_meta.population_evidence_filters = cur


        retrieve_ctes = getattr(self._context, '_audit_retrieve_cte_names', set())
        definition_ctes = getattr(self._context, '_audit_definition_cte_names', set())

        cte_names: set = set()
        self._extract_cte_names_from_ast(sql_ast, cte_names)
        # QA-D9H-001: seed with definition names referenced from the CQL AST
        # (comparison-wrapped count-define references live inside SQLRaw nodes
        # the SQL walker cannot traverse).
        if target_meta is not None:
            for ref in (getattr(target_meta, "referenced_definitions", None) or []):
                if ref in self._context.definition_meta:
                    cte_names.add(ref)

        result: set = set()
        for cte_name in cte_names:
            if cte_name in _visited:
                continue
            _visited.add(cte_name)

            if cte_name in retrieve_ctes or cte_name in definition_ctes:
                result.add(cte_name)
                _merge_filters(self._context.definition_meta.get(cte_name))
                continue

            sub_meta = self._context.definition_meta.get(cte_name)
            if sub_meta is not None:
                _merge_filters(sub_meta)
                if sub_meta.source_resource_ctes:
                    result.update(sub_meta.source_resource_ctes)
                elif sub_meta.has_resource:
                    from ..translator.context import RowShape as _RowShape
                    if sub_meta.shape == _RowShape.RESOURCE_ROWS:
                        # This is a RESOURCE_ROWS CTE with a resource column.
                        # _passthrough_audit_item may not have been called (e.g. when the
                        # definition generates a SQLUnion instead of a SQLSelect), so it
                        # may not be in _audit_definition_cte_names. Include it directly
                        # so _inject_audit_evidence can query its resource column via a
                        # correlated <SUBQUERY:...> subquery.
                        result.add(cte_name)

        return result

