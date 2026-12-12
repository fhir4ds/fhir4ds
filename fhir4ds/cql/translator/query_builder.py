"""Join-tracking helpers shared by the live translator.

``SQLQueryBuilder`` tracks which CTEs a translated expression referenced so
correlated scalar subqueries can be rewritten as JOINs, and ``CTEReference``
describes one such reference (usage context, row shape, correlation).

Extracted from ``translator/queries.py`` (the deprecated legacy
``QueryTranslator``) so the live translator does not import legacy code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

from ..translator.context import ExprUsage, RowShape
from ..translator.types import (
    SQLBinaryOp,
    SQLExpression,
    SQLIdentifier,
    SQLJoin,
    SQLQualifiedIdentifier,
)

if TYPE_CHECKING:
    from ..translator.context import SQLTranslationContext

__all__ = ["CTEReference", "SQLQueryBuilder"]

@dataclass
class CTEReference:
    """
    Tracks a reference to a CTE that may need to be joined.

    Extended to include usage context for context-aware translation.
    Supports multiple usages and self-joins.
    """
    cte_name: str
    semantic_alias: str              # CQL alias (E1, E2 for self-joins)
    alias: str                       # SQL alias (j1, j2, etc.)
    usages: Set[ExprUsage] = field(default_factory=set)
    shape: RowShape = RowShape.UNKNOWN
    patient_correlated: bool = True

    # For inter-resource correlation (with...such that)
    correlates_to_alias: Optional[str] = None
    additional_predicates: List["SQLExpression"] = field(default_factory=list)

    @property
    def can_use_distinct(self) -> bool:
        """DISTINCT only safe if ALL usages are EXISTS/BOOLEAN."""
        return self.usages.issubset({ExprUsage.EXISTS, ExprUsage.BOOLEAN})

    @property
    def needs_full_cte(self) -> bool:
        """Needs full CTE (not DISTINCT) if any usage requires resource/value."""
        return ExprUsage.SCALAR in self.usages or ExprUsage.LIST in self.usages


class SQLQueryBuilder:
    """
    Helper class for building SQL queries with proper JOIN tracking.

    Tracks CTE references and converts scalar subqueries to JOINs for
    better query performance (avoids O(n^2) correlated subquery behavior).

    Example transformation:
        Before (slow):
            SELECT p.patient_id,
                   fhirpath_text((SELECT sq.resource FROM _sq_14 sq WHERE sq.patient_ref = p.patient_id), 'status')
            FROM patients p

        After (fast):
            SELECT p.patient_id, fhirpath_text(j1.resource, 'status')
            FROM patients p
            LEFT JOIN _sq_14 j1 ON j1.patient_ref = p.patient_id
    """

    def __init__(self, context: Optional["SQLTranslationContext"] = None):
        """
        Initialize the query builder.

        Args:
            context: Optional translation context for emitting warnings.
        """
        self.cte_references: Dict[Tuple[str, str], CTEReference] = {}
        self.join_counter = 0
        self._use_aggregation_strategy = False
        self._context = context

    def validate_joins(self) -> List[str]:
        """
        Check for Cartesian fanout risk.
        Returns list of warning messages.
        """
        warnings = []

        # Find all RESOURCE_ROWS references that need full CTE (not DISTINCT)
        resource_row_refs = [
            ref for ref in self.cte_references.values()
            if ref.shape == RowShape.RESOURCE_ROWS and ref.needs_full_cte
        ]

        if len(resource_row_refs) > 1:
            names = [r.cte_name for r in resource_row_refs]
            warning_msg = (
                f"Multiple RESOURCE_ROWS CTEs JOINed in same scope: {names}. "
                f"This may cause incorrect row multiplication."
            )
            warnings.append(f"CARTESIAN_FANOUT: {warning_msg}")

            # Emit warning to context if available
            if self._context is not None:
                self._context.warnings.add_performance(
                    message=warning_msg,
                    suggestion="Consider using exists() or Count() to avoid row multiplication"
                )

            self._use_aggregation_strategy = True

        return warnings

    def track_cte_reference(
        self,
        cte_name: str,
        semantic_alias: Optional[str] = None,
        usage: ExprUsage = ExprUsage.SCALAR,
        shape: RowShape = RowShape.UNKNOWN,
    ) -> str:
        """
        Track CTE reference, accumulating usages. Returns SQL alias.

        Args:
            cte_name: Name of the CTE being referenced
            semantic_alias: CQL alias (E1, E2 for self-joins)
            usage: How this reference will be used (SCALAR, BOOLEAN, EXISTS)
            shape: The RowShape of the CTE

        Returns:
            The SQL alias to use for this CTE reference
        """
        # Key by (cte_name, semantic_alias) to support self-joins
        key = (cte_name, semantic_alias or cte_name)

        if key in self.cte_references:
            # Add to existing usages - don't overwrite
            self.cte_references[key].usages.add(usage)
            # Update shape if we have better information
            if shape != RowShape.UNKNOWN:
                self.cte_references[key].shape = shape
            return self.cte_references[key].alias
        else:
            self.join_counter += 1
            alias = f"j{self.join_counter}"
            self.cte_references[key] = CTEReference(
                cte_name=cte_name,
                semantic_alias=semantic_alias or cte_name,
                alias=alias,
                usages={usage},
                shape=shape,
            )
            return alias

    def generate_joins(self, patient_alias: str = "_pt") -> List[SQLJoin]:
        """
        Generate JOIN clauses for all tracked CTE references.

        Args:
            patient_alias: Alias for the patients table

        Returns:
            List of SQLJoin objects
        """
        # Check for fanout risk first
        self.validate_joins()

        joins = []
        for ref in self.cte_references.values():
            join = SQLJoin(
                join_type="LEFT",
                table=SQLIdentifier(name=ref.cte_name),
                alias=ref.alias,
                on_condition=SQLBinaryOp(
                    operator="=",
                    left=SQLQualifiedIdentifier(parts=[ref.alias, "patient_id"]),
                    right=SQLQualifiedIdentifier(parts=[patient_alias, "patient_id"]),
                ),
            )
            joins.append(join)
        return joins

    def get_column_reference(
        self, cte_name: str, column: str = "resource", semantic_alias: Optional[str] = None
    ) -> SQLQualifiedIdentifier:
        """
        Get a column reference for a tracked CTE.

        Args:
            cte_name: Name of the CTE
            column: Column name (default: "resource")
            semantic_alias: CQL alias for self-join disambiguation

        Returns:
            Qualified identifier (e.g., "j1.resource")
        """
        key = (cte_name, semantic_alias or cte_name)
        ref = self.cte_references.get(key)
        if ref:
            return SQLQualifiedIdentifier(parts=[ref.alias, column])
        return SQLQualifiedIdentifier(parts=[cte_name, column])

    def has_references(self) -> bool:
        """Check if any CTE references have been tracked."""
        return len(self.cte_references) > 0

    def clear(self) -> None:
        """Clear all tracked references."""
        self.cte_references.clear()
        self.join_counter = 0

    def get_cte_reference(
        self, cte_name: str, semantic_alias: Optional[str] = None
    ) -> Optional["CTEReference"]:
        """Get CTE reference if tracked, None otherwise.

        Args:
            cte_name: The CTE name (may include quotes, e.g., '"Condition"')
            semantic_alias: CQL alias for self-join disambiguation

        Returns:
            CTEReference if the CTE is being JOINed, None otherwise.
        """
        # Normalize name (strip quotes if present)
        normalized = cte_name.strip('"')
        key = (normalized, semantic_alias or normalized)
        return self.cte_references.get(key)

