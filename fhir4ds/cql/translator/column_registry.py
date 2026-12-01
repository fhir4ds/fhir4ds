"""Column registry for tracking precomputed columns in CTEs."""

from dataclasses import dataclass, field
from typing import Dict, Optional, Set, Tuple


@dataclass
class ColumnInfo:
    """Information about a precomputed column.

    ``paths`` records the FHIRPath expressions the column's value is built
    from, in COALESCE order. ``fhirpath`` is the human-readable
    ``", "``-joined rendering of the same list.

    A column is a correct stand-in for a FHIRPath expression only when that
    expression is its WHOLE path set (see :meth:`answers`). Two paths that
    merely produce the same column NAME are not interchangeable: ``contact.gender``
    and ``gender`` both map to column ``gender``, but the COALESCE over both
    returns the CONTACT's gender. ``column_generation._sanctioned_paths_for_column``
    keeps such foreign paths out of a column's path set so the surviving column
    is a truthful, reachable single-path column.
    """
    column_name: str
    fhirpath: str
    sql_type: str
    is_choice_type: bool = False
    paths: Tuple[str, ...] = ()

    def answers(self, fhirpath: str) -> bool:
        """True when this column is a correct stand-in for ``fhirpath``.

        EXCLUSIVE membership, deliberately. A column's value is
        ``COALESCE`` over its paths, so it stands in for a path only when that
        path is the column's WHOLE path set — then the COALESCE has one arm and
        the column is exactly that expression. With two arms the column holds
        whichever arm is non-null FIRST, which answers the other arm's request
        with the wrong element whenever both are populated. Measured: the
        ``value_quantity`` column of a US-Core blood-pressure retrieve is
        ``COALESCE(where(8462-4), where(8480-6))``; any Observation carrying
        both components would have answered a systolic (8480-6) request with
        the diastolic value, and CMS22 failed to bind
        (``intervalContains(VARCHAR, DOUBLE)``) when the column was read there.

        The ``(self.fhirpath,)`` fallback keeps a ``ColumnInfo`` built without
        ``paths`` (older constructions, tests) behaving as before, and also
        keeps a single-path column spelled the same way it always was.
        """
        paths = self.paths or (self.fhirpath,)
        return len(paths) == 1 and paths[0] == fhirpath


class ColumnRegistry:
    """
    Tracks precomputed columns available in each CTE.

    Used to avoid redundant FHIRPath calls by reusing columns
    that were already computed in the CTE definition.
    """

    def __init__(self):
        self._columns: Dict[str, Dict[str, ColumnInfo]] = {}

    def register_cte(self, cte_name: str, columns: Dict[str, ColumnInfo]) -> None:
        """
        Register columns for a CTE.

        Args:
            cte_name: Name of the CTE
            columns: Dict mapping column_name -> ColumnInfo
        """
        self._columns[cte_name] = columns

    def register_union(self, union_name: str, branch_names: list) -> None:
        """
        Register a union CTE.

        Only columns present in ALL branches are available.
        """
        if not branch_names:
            self._columns[union_name] = {}
            return

        # Find columns present in all branches
        common_columns: Optional[Set[str]] = None
        for branch in branch_names:
            branch_cols = set(self._columns.get(branch, {}).keys())
            if common_columns is None:
                common_columns = branch_cols
            else:
                common_columns &= branch_cols

        # Register only common columns
        union_cols = {}
        first_branch = branch_names[0]
        for col_name in (common_columns or set()):
            if col_name in self._columns.get(first_branch, {}):
                union_cols[col_name] = self._columns[first_branch][col_name]

        self._columns[union_name] = union_cols

    def lookup(self, cte_name: str, fhirpath: str) -> Optional[str]:
        """
        Look up a precomputed column that ANSWERS ``fhirpath``.

        ``ColumnInfo.fhirpath`` is a ``", "``-joined rendering, so comparing it
        for equality can only ever match a single-path column. That is not a
        limitation to work around: a multi-path column is a COALESCE whose
        value belongs to whichever arm is non-null first, so it does NOT answer
        its other arms (see :meth:`ColumnInfo.answers`). Equality against the
        joined string is therefore replaced by an explicit, single-path
        predicate rather than by membership over ``paths``.

        Args:
            cte_name: Name of the CTE to look in
            fhirpath: The FHIRPath expression

        Returns:
            Column name if found, None otherwise
        """
        cte_cols = self._columns.get(cte_name, {})
        for col_info in cte_cols.values():
            if col_info.answers(fhirpath):
                return col_info.column_name
        return None

    def get_columns(self, cte_name: str) -> Dict[str, ColumnInfo]:
        """Get all columns for a CTE."""
        return self._columns.get(cte_name, {})

    def has_column(self, cte_name: str, column_name: str) -> bool:
        """Check if a CTE has a specific column."""
        return column_name in self._columns.get(cte_name, {})

    def clear(self) -> None:
        """Clear all registered columns."""
        self._columns.clear()
