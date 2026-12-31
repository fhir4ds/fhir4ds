"""Execute SQLQuery / SQLView resources against a DuckDB connection.

The runner:

1. **Materializes dependencies.** Each ``relatedArtifact`` entry resolves
   to a :class:`fhir4ds.viewdef.ViewDefinition` or a nested SQLView. For
   ViewDefinitions, the runner calls ``SQLGenerator().generate(vd)`` and
   emits ``CREATE OR REPLACE VIEW "<label>" AS <generated SQL>`` against
   the caller-supplied DuckDB connection. For SQLView dependencies, the
   runner recursively materializes the SQLView first, then creates a
   view from the SQLView's own SQL body. Cycle detection prevents
   infinite recursion.

2. **Selects content.** Among the ``content[]`` entries, prefers
   ``application/sql;dialect=duckdb``; falls back to ``application/sql``;
   rejects other dialects with :class:`UnsupportedDialectError`.

3. **Binds parameters.** Uses DuckDB prepared statements. Each parameter
   is coerced from its declared FHIR type to the corresponding DuckDB
   type via :func:`fhir4ds.viewdef.types.fhir_type_to_duckdb`. No string
   interpolation.

4. **Executes** and returns rows as Python tuples.
"""

from __future__ import annotations

import datetime
import math
import re
from decimal import Decimal
from dataclasses import dataclass, replace
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from .errors import (
    SQLQueryCycleError,
    SQLQueryMaterializationError,
    SQLQueryRowLimitError,
    SQLQueryTypeError,
    SQLQueryValidationError,
)
from .types import SQLQuery, SQLParameter, SQLView, _SQLLibraryBase
from .validator import select_best_content
from .sqltext import has_sql_statement
from ..viewdef.types import ViewDefinition, fhir_type_to_duckdb
from ..viewdef.utils import fold_sql_identifier, quote_identifier


# Type alias for the caller-supplied canonical → Library resolver.
# Returns a parsed ViewDefinition dict, SQLQuery, or SQLView.
DependencyResolver = Callable[[str], Union[Dict[str, Any], ViewDefinition, SQLQuery, SQLView]]


#: How many rows a JOIN-BEARING view may produce before the runner refuses it.
#:
#: A ``joins[].view`` whose ON key is not unique multiplies every row of the
#: consuming view, and nothing downstream bounds the product: composing a few
#: such views exhausted the engine with ``duckdb.OutOfMemoryException: Failed to
#: allocate block`` — an error that named no node — while the apps' 5,000-row
#: cap only ever bounds the FINAL select (the product is built before it).
#:
#: The bound is 20x the apps' 5,000-row result cap and well above any shipped
#: composition, and it applies only to a view that DECLARES joins, because that
#: is the only way a view multiplies its own base relation — a View over
#: 200,000 resources (no joins) is untouched, as the same scale pass measured it
#: GOOD. It is a refusal at the bound, not a silent truncation, and it is
#: configurable: ``max_view_rows=None`` disables it and any other value raises
#: or lowers it.
#:
#: Why not higher: the reported document — 500 patients whose View joins a
#: 250-rows-per-key lookup, so 125,000 rows per View — is refused at this bound
#: before a composition of three of them can exhaust the engine. A bound above
#: it would only fire once the product was already catastrophic.
DEFAULT_MAX_VIEW_ROWS = 100_000


@dataclass(frozen=True)
class PlannedView:
    """One ``relatedArtifact`` rendered as a view, not yet created.

    ``label`` is the name the SQLQuery body references (its
    ``relatedArtifact.label``), ``resource`` the canonical it resolved from,
    and ``sql`` the generated body. :attr:`create_sql` is the exact statement
    :meth:`SQLQueryRunner.execute` runs, so another engine can run the same
    one; :attr:`drop_sql` retires the label; :attr:`columns_sql` reads the
    view's columns back from the engine (and so doubles as its presence probe).

    ``join_targets`` are the ``joins[].view`` references the dependency's
    ViewDefinition declares. They are the one thing that makes a view carry
    more rows than its base relation, so they drive both the creation ORDER
    (a target is materialised before the view that joins it) and the row bound
    (:meth:`row_count_sql`), and they are what a refusal names.

    ``create_order`` is the view's position in the document's CREATION order,
    which is not the ``views`` tuple's order: ``views`` stays in declaration
    order (``relatedArtifact`` pick order, what ``plan_sqlquery_parts``
    answers in request order) while ``create_order`` is the rank an adapter
    applies the statements in. Views of one top-level entry share its rank, so
    a stable sort keeps a block contiguous and its dependencies first.
    """

    label: str
    resource: str
    sql: str
    join_targets: Tuple[str, ...] = ()
    create_order: int = 0

    @property
    def create_sql(self) -> str:
        return f"CREATE OR REPLACE VIEW {_quoted_label(self.label)} AS {self.sql}"

    @property
    def drop_sql(self) -> str:
        return f"DROP VIEW IF EXISTS {_quoted_label(self.label)}"

    @property
    def columns_sql(self) -> str:
        return f"SELECT * FROM {_quoted_label(self.label)} LIMIT 0"

    def row_count_sql(self, limit: int) -> str:
        """A BOUNDED row count: how many rows this view has, up to ``limit + 1``.

        The probe stops at the bound, so the answer is cheap even for a view
        that would produce tens of millions of rows: counting them in full is
        the explosion the bound exists to prevent. This is a property of the
        view, not of a plan, so an adapter that replays ``create_sql`` on its
        own engine (a browser worker) can enforce the same bound with the same
        statement.
        """
        return (
            f"SELECT count(*) AS rows FROM (SELECT 1 AS _one FROM "
            f"{_quoted_label(self.label)} LIMIT {limit + 1}) AS _bounded"
        )


def _declared_join_targets(resolved: Any) -> Tuple[str, ...]:
    """The ``joins[].view`` references a resolved dependency declares.

    Only a ViewDefinition carries ``joins`` (it is the fhir4ds extension); a
    Library dependency's body is raw SQL, whose references are the author's
    affair and are NOT scanned here — a lexical scan would invent edges out of
    a column name that happens to match a label, and an edge is something this
    module reorders a plan by.

    Names are kept as authored (deduplicated, in declaration order) because a
    refusal has to name what the author wrote.
    """
    names: List[str] = []
    if isinstance(resolved, ViewDefinition):
        names = [join.view for join in resolved.joins if join.view]
    elif isinstance(resolved, dict):
        joins = resolved.get("joins")
        if isinstance(joins, list):
            for join in joins:
                if isinstance(join, dict):
                    view = join.get("view")
                    if isinstance(view, str) and view:
                        names.append(view)
    return tuple(dict.fromkeys(names))


def _creation_order(
    labels: Sequence[str], required: Mapping[str, FrozenSet[str]]
) -> List[str]:
    """``labels`` in CREATION order: a join target before the view joining it.

    ``required`` maps a label to the labels its statements read. The order is
    a STABLE topological sort — entries no edge constrains keep declaration
    order, so a document that needs no reordering is not reordered — and it is
    computed once per level, which is exactly the guarantee the runner needs:
    ``CREATE OR REPLACE VIEW`` binds its body immediately, so a view that
    joins a sibling cannot be created before it, whatever order the author
    picked its dependencies in.

    A cycle (two views joining each other, directly or through a chain) has no
    order that materialises it at all; the remaining entries keep declaration
    order so the answer stays deterministic and the CREATE reports the missing
    relation by name, rather than this helper guessing.
    """
    pending = {
        label: {target for target in required.get(label, frozenset()) if target != label}
        for label in labels
    }
    order: List[str] = []
    done: set = set()
    remaining = list(labels)
    while remaining:
        ready = [label for label in remaining if pending[label] <= done]
        if not ready:
            order.extend(remaining)
            break
        for label in ready:
            order.append(label)
            done.add(label)
        remaining = [label for label in remaining if label not in done]
    return order


@dataclass(frozen=True)
class SQLQueryPlan:
    """A SQLQuery / SQLView resolved to SQL text, independent of any engine.

    Built by :meth:`SQLQueryRunner.plan`. Apply :attr:`ddl` in order, then run
    :attr:`sql`.
    """

    library: Union[SQLQuery, SQLView]
    views: Tuple[PlannedView, ...]

    @property
    def ddl(self) -> List[str]:
        """The ``CREATE OR REPLACE VIEW`` statements, in CREATION order.

        A ``CREATE OR REPLACE VIEW`` binds its body immediately, so a view that
        joins a sibling cannot be created before it, whatever order the author
        picked its dependencies in. The statements are therefore ordered by
        :attr:`PlannedView.create_order` (a joins target before its consumer),
        which is a stable sort of :attr:`views`: a document whose declaration
        order already works is not reordered, and a block's own order is kept.
        """
        return [view.create_sql for view in sorted(self.views, key=lambda v: v.create_order)]

    @property
    def sql(self) -> str:
        """The library's own SQL body (best-supported dialect).

        Raises:
            SQLQueryValidationError: when the body holds no statement —
                :meth:`SQLQueryRunner.execute` refuses it too, and a plan is
                never a shape execution rejects (QA-10-002).
        """
        return _require_statement(self.library)


def _require_statement(library: Union[SQLQuery, SQLView]) -> str:
    """The library's SQL body, or a typed refusal when it holds no statement.

    ONE place decides "this body is executable", used by ``execute`` and by
    every planner surface, so a directly-constructed ``SQLQuery`` cannot get a
    plan for a body that execution refuses (``"   "``, ``"-- note"``, ``";"``,
    ``"/* c */"``): DuckDB accepts those and returns ``None`` (QA-09-004,
    QA-10-002).
    """
    sql_body = select_best_content(library.content).data
    if not has_sql_statement(sql_body):
        raise SQLQueryValidationError(
            f"Library {library.url!r} holds no SQL statement: its content "
            f"body is empty, comments only, or statement separators only "
            f"({sql_body!r})"
        )
    return sql_body


def _library_name(canonical: Optional[str]) -> str:
    """Human-readable owner of a label for cross-library collision reports."""
    return "the executing Library" if canonical is None else f"Library {canonical!r}"


def _resolved_view_definition_name(resolved: Any) -> Optional[str]:
    """The ``ViewDefinition.name`` a ``joins[].view`` reference names, if known.

    SQL-on-FHIR ``ViewDefinition.Joining.view`` names the referenced
    ViewDefinition's ``name`` — NOT the ``relatedArtifact.label`` the plan
    materialises the relation under. Both spellings are keys of the
    ``view_tables`` map (a target that declares no name can only be referenced
    by its label), so the planner has to know the name it just resolved. A
    Library/SQLView carries a ``name`` too, and it is not a ViewDefinition, so
    only the ViewDefinition shapes count: a parsed instance, or a dict carrying
    ``select`` + ``resource`` and no ``resourceType == 'Library'`` marker.
    """
    if isinstance(resolved, ViewDefinition):
        return resolved.name or None
    if isinstance(resolved, dict):
        if resolved.get("resourceType") == "Library":
            return None
        if "select" not in resolved or "resource" not in resolved:
            return None
        name = resolved.get("name")
        if isinstance(name, str) and name:
            return name
    return None


def _planned_view_json(
    view: PlannedView, *, row_limit: Optional[int] = None, **extra: Any
) -> Dict[str, Any]:
    """One planned view as the JSON an adapter (a browser worker) replays it with."""
    result: Dict[str, Any] = {
        "label": view.label,
        "resource": view.resource,
        "sql": view.sql,
        "create_sql": view.create_sql,
        "drop_sql": view.drop_sql,
        "columns_sql": view.columns_sql,
        "create_order": view.create_order,
        "join_targets": list(view.join_targets),
        # Only a view that DECLARES joins can multiply its own rows, so only it
        # carries the bound's probe: an adapter that replays `create_sql` on
        # another engine can refuse the runaway product with the same statement
        # and the same bound the runner applies (QA-06-003).
        "row_count_sql": (
            view.row_count_sql(row_limit)
            if view.join_targets and row_limit is not None
            else None
        ),
    }
    result.update(extra)
    return result


def _quoted_label(label: str) -> str:
    """The relation a ``relatedArtifact`` label materialises as, or a typed refusal.

    The parser enforces the ``sql-name`` grammar, but a
    directly-constructed :class:`SQLQuery`/:class:`SQLView` (the documented
    public classes) bypasses it, and quoting such a label leaked a bare
    ``ValueError`` from the shared identifier helper (REV-P-006). Every site
    that turns a label into a relation goes through here.
    """
    try:
        return quote_identifier(label)
    except ValueError as exc:
        raise SQLQueryValidationError(
            f"relatedArtifact.label {label!r} cannot name a relation: {exc}"
        ) from exc


def _resolved_dependency(
    resolver: DependencyResolver, label: str, resource: str
) -> Any:
    """Resolve one ``relatedArtifact`` entry, naming the entry on failure.

    The single place a resolver failure becomes
    :class:`SQLQueryMaterializationError`, so the full plan and a parts plan
    report the same error for the same entry.
    """
    try:
        return resolver(resource)
    except Exception as exc:
        raise SQLQueryMaterializationError(
            f"Resolver failed for relatedArtifact.label={label!r} "
            f"resource={resource!r}: {exc}"
        ) from exc


def _register_view_name(
    tables: Dict[str, str], name: str, relation: str, label: str
) -> None:
    """Teach a relation map the ViewDefinition NAME a ``joins[].view`` asks for.

    ``tables`` maps folded identifier → quoted relation. A name that folds onto
    a DIFFERENT relation is refused rather than guessed: the engine resolves
    ``Join.view`` by name only, so two candidates mean the join could read
    either (v0.0.28 QA-10-001 sibling rule, ARCH-027).
    """
    name_key = fold_sql_identifier(name)
    conflicting = tables.get(name_key)
    if conflicting is not None and conflicting != relation:
        raise SQLQueryValidationError(
            f"joins[].view {name!r} is ambiguous in this "
            f"plan: it would resolve to relation {conflicting} and "
            f"to {relation} (relatedArtifact.label {label!r}). SQL "
            "identifiers are folded case-insensitively, so a "
            "Join.view reference could read either; give the "
            "ViewDefinitions distinct names."
        )
    tables[name_key] = relation


def _level_creation_order(
    labels: Sequence[str],
    targets: Mapping[str, Tuple[str, ...]],
    tables: Mapping[str, str],
) -> List[str]:
    """One level's labels in CREATION order, resolving each declared join target.

    A ``joins[].view`` names either the target ViewDefinition's ``name`` or the
    label the plan materialised it as, and ``tables`` is the map that resolves
    both spellings for THIS level (labels seeded, names registered as entries
    resolve). A target that is not in the map names no relation this plan
    creates — the generator fell back to its ``<view_schema>.<name>``
    convention for it — so it is not an edge.
    """
    relation_labels = {_quoted_label(label): label for label in labels}
    required: Dict[str, FrozenSet[str]] = {}
    for label in labels:
        relations = set()
        for target in targets.get(label, ()):
            relation = tables.get(fold_sql_identifier(target))
            if relation is not None and relation in relation_labels:
                relations.add(relation_labels[relation])
        required[label] = frozenset(relations)
    return _creation_order(labels, required)


def _drain(generator: "Iterator[Any]") -> Tuple[List[Any], Any]:
    """Consume a ``yield from``-style generator: its items, and its return value.

    :meth:`SQLQueryRunner._resolve_view_sql` yields a nested level's views and
    RETURNS the dependency's own SQL body, so buffering an entry's block means
    driving the generator rather than iterating it.
    """
    items: List[Any] = []
    try:
        while True:
            items.append(next(generator))
    except StopIteration as stop:
        return items, stop.value


def _lint_json(sql: str) -> List[Dict[str, Any]]:
    from .lint import lint_sql_body

    return [
        {"code": w.code, "message": w.message, "line": w.line, "excerpt": w.excerpt}
        for w in lint_sql_body(sql)
    ]


def _parse_for_planning(library: Any) -> Union[SQLQuery, SQLView]:
    from .parser import parse_library

    if isinstance(library, dict):
        library = parse_library(library)
    if not isinstance(library, (SQLQuery, SQLView)):
        raise SQLQueryMaterializationError(
            f"Expected SQLQuery or SQLView, got {type(library).__name__}"
        )
    return library


def _dependency_resolver(dependencies: Mapping[str, Any]) -> DependencyResolver:
    def resolve(canonical: str) -> Any:
        try:
            return dependencies[canonical]
        except KeyError:
            raise LookupError(f"no dependency was supplied for {canonical!r}") from None

    return resolve


_NO_PARAMETERS_MESSAGE = (
    "plan_sqlquery does not bind parameters; use SQLQueryRunner.execute "
    "with a connection for a parameterised SQLQuery"
)


def plan_sqlquery(
    library: Union[SQLQuery, SQLView, Dict[str, Any]],
    dependencies: Mapping[str, Any],
    *,
    source_table: Union[str, Callable[[str], str]] = "resources",
    max_view_rows: Optional[int] = DEFAULT_MAX_VIEW_ROWS,
) -> Dict[str, Any]:
    """Plan a SQLQuery against a fixed set of dependencies and return JSON data.

    A convenience wrapper over :meth:`SQLQueryRunner.plan` for engines that
    cannot hold a DuckDB connection (a browser worker, for example): the
    resolver is a plain lookup in ``dependencies`` keyed by the
    ``relatedArtifact.resource`` canonical, and no connection is needed.

    Returns ``{"ddl": [...], "sql": "...", "lint": [...], "max_view_rows": N,
    "views": [...]}`` where ``lint`` is :func:`lint_sql_body` applied to the
    SQL body (advisory, never raises) and each entry of ``views`` is
    ``{label, resource, sql, create_sql, drop_sql, columns_sql, create_order,
    join_targets, row_count_sql}`` — the structured form of ``ddl`` that lets
    an adapter attribute a failure and retire a view without parsing SQL.
    Parameterised queries are rejected: binding parameters needs a connection.

    ``ddl`` is in CREATION order (a ``joins[].view`` target before the view
    joining it), which is what :attr:`SQLQueryPlan.ddl` promises; ``views``
    stays in declaration order, which is what a per-block cache and
    :func:`plan_sqlquery_parts` answer in, and ``create_order`` is the rank an
    adapter applies by when it holds the views rather than the ``ddl``.

    ``max_view_rows`` is the bound :attr:`PlannedView.row_count_sql` uses, so
    an adapter that replays the plan on another engine enforces the same one
    (see :class:`SQLQueryRowLimitError`); ``None`` disables the bound.

    Raises:
        SQLQueryMaterializationError: when a relatedArtifact cannot be
            resolved, or the library declares parameters.
        SQLQueryCycleError: when dependency resolution detects a cycle.
        SQLQueryValidationError: when the plan itself is refused (a label two
            resources claim, or a body that holds no SQL statement).
        UnsupportedDialectError: when no supported DuckDB content type is
            present.
    """
    runner = SQLQueryRunner(
        None,
        _dependency_resolver(dependencies),
        source_table=source_table,
        max_view_rows=max_view_rows,
    )
    plan = runner.plan(library)
    if getattr(plan.library, "parameter", None):
        raise SQLQueryMaterializationError(_NO_PARAMETERS_MESSAGE)
    return {
        "ddl": plan.ddl,
        "sql": plan.sql,
        "lint": _lint_json(plan.sql),
        "max_view_rows": runner.max_view_rows,
        "views": [
            _planned_view_json(view, row_limit=runner.max_view_rows)
            for view in plan.views
        ],
    }


def plan_sqlquery_parts(
    library: Union[SQLQuery, SQLView, Dict[str, Any]],
    dependencies: Mapping[str, Any],
    *,
    parts: Sequence[Union[int, str]],
    source_table: Union[str, Callable[[str], str]] = "resources",
    max_view_rows: Optional[int] = DEFAULT_MAX_VIEW_ROWS,
) -> Dict[str, Any]:
    """Plan PART of a SQLQuery: some top-level ``relatedArtifact`` entries
    and/or its query body, with the same errors as :func:`plan_sqlquery`.

    The entry point for a caller that already holds the generated SQL of the
    unchanged entries and asks only for the stale ones.
    ``parts`` is a sequence of top-level ``relatedArtifact`` indexes (in
    declaration order, ``0..n-1``) and/or the string ``"query"``. Each
    requested entry is resolved exactly as :func:`plan_sqlquery` resolves it
    — the same parse, validation, cycle detection and recursion over nested
    SQLViews — so the views of ``parts=[0, 1, ..., n-1]`` concatenated equal
    ``plan_sqlquery(...)["views"]``: Python's plan IS the top-level entries
    in declaration order, each entry's block contiguous.

    A part is generated against the plan-wide relation map the FULL plan holds
    at that entry (every entry's label, plus the ViewDefinition ``name`` of
    every entry before it — see :meth:`SQLQueryRunner._plan_wide_tables`), not
    against the labels of the requested parts alone. A part's ViewDefinition
    may join another part's target by NAME, and a map without that name sends
    the generator to its ``<view_schema>.<name>`` fallback: the part plan then
    differs from the full plan and cannot be applied (QA-10-001). Learning the
    names costs one resolver call per entry and no SQL generation.

    Returns ``{"views": [...], "sql"?, "lint"?, "max_view_rows"}``: one entry
    per planned view in request order, each ``{root_index, label, resource,
    sql, create_sql, drop_sql, columns_sql, create_order, join_targets,
    row_count_sql}`` (``root_index`` is the top-level index it came from);
    ``sql`` and ``lint`` are present iff ``"query"`` was requested.

    ``create_order`` is the DOCUMENT's creation rank for the view's top-level
    entry, not its position in the request: a caller that caches blocks one at
    a time must be able to apply them in the order the document requires,
    which for a document that joins a later-declared View is not declaration
    order (QA-06-004). The ranks agree with :func:`plan_sqlquery`'s for the
    same document, so a cached block and a whole plan never disagree.

    Never returns a partial result: the first failing part raises the same
    typed error the full call raises, and nothing from the call is usable.
    This function keeps no state between calls; what is kept is the caller's.

    Raises:
        SQLQueryValidationError: when ``parts`` names something other than a
            ``relatedArtifact`` index or ``"query"``.
        SQLQueryMaterializationError: when a relatedArtifact cannot be
            resolved, or the library declares parameters.
        SQLQueryCycleError: when dependency resolution detects a cycle.
        UnsupportedDialectError: when no supported DuckDB content type is
            present.
    """
    parsed = _parse_for_planning(library)
    entries = parsed.related_artifact
    if isinstance(parts, (str, bytes)) or not hasattr(parts, "__iter__"):
        raise SQLQueryValidationError(
            f"parts must be a sequence of relatedArtifact indexes "
            f"(0..{len(entries) - 1}) and/or 'query'; got {parts!r}"
        )
    requested_query = False
    indexes: List[int] = []
    for part in parts:
        if part == "query":
            requested_query = True
            continue
        if isinstance(part, bool) or not isinstance(part, int) or not 0 <= part < len(entries):
            raise SQLQueryValidationError(
                f"parts must contain relatedArtifact indexes (0..{len(entries) - 1}) "
                f"and/or 'query'; got {part!r}"
            )
        indexes.append(part)

    runner = SQLQueryRunner(
        None,
        _dependency_resolver(dependencies),
        source_table=source_table,
        max_view_rows=max_view_rows,
    )
    # Parts are planned independently but they land in the caller's ONE flat
    # namespace, so the label bookkeeping is shared: a view-target join may
    # reference a label another requested part declares, and a label claimed by
    # two different resources is the same plan-level collision the full plan
    # refuses (QA-03-001).
    label_resources: Dict[str, Tuple[str, Optional[str], str]] = {}
    # The relation map a part is generated against is the DOCUMENT's, taken at
    # that entry's position in the full plan — never the requested labels alone
    # (QA-10-001). Query-only calls plan no entry, so they do not walk them.
    plan_tables, create_ranks = (
        runner._plan_wide_tables(entries) if indexes else ([], {})
    )
    views: List[Dict[str, Any]] = []
    for index in indexes:
        for view in runner._iter_views(
            [entries[index]], set(),
            view_tables=plan_tables[index],
            label_resources=label_resources,
            owner=parsed.url,
        ):
            # The rank is the DOCUMENT's (see create_order above): a part plan
            # answers in request order, so the block's place in the apply order
            # has to travel with it.
            views.append(_planned_view_json(
                replace(view, create_order=create_ranks.get(index, 0)),
                row_limit=runner.max_view_rows,
                root_index=index,
            ))

    # Same order as plan_sqlquery: dependencies first, then the parameter
    # rule, then content selection — so every combination of faults reports
    # the same error the full call reports.
    if getattr(parsed, "parameter", None):
        raise SQLQueryMaterializationError(_NO_PARAMETERS_MESSAGE)

    result: Dict[str, Any] = {"views": views, "max_view_rows": runner.max_view_rows}
    if requested_query:
        sql = _require_statement(parsed)
        result["sql"] = sql
        result["lint"] = _lint_json(sql)
    return result


def _is_escape_string_prefix(sql_body: str, quote_pos: int) -> bool:
    """True when the ``'`` at ``quote_pos`` opens an ``E'...'`` escape string.

    ``E`` must stand alone as a token prefix (not the tail of an identifier), so
    ``TABLE'x'`` or ``name_e'x'`` are ordinary literals.
    """
    if quote_pos == 0:
        return False
    if sql_body[quote_pos - 1] not in "Ee":
        return False
    before = quote_pos - 2
    if before < 0:
        return True
    prev = sql_body[before]
    return not (prev.isalnum() or prev == "_")


def _dollar_quote_end(sql_body: str, start: int) -> Optional[int]:
    """Index just past the dollar-quoted literal opening at ``start``, if any.

    Recognizes ``$$...$$`` and ``$tag$...$tag$`` where ``tag`` follows the
    identifier shape. Returns ``None`` for a ``$name`` parameter, an
    unterminated quote, or anything else that is not a dollar quote.
    """
    cursor = start + 1
    while cursor < len(sql_body) and (sql_body[cursor].isalnum() or sql_body[cursor] == "_"):
        cursor += 1
    if cursor >= len(sql_body) or sql_body[cursor] != "$":
        return None
    tag = sql_body[start : cursor + 1]
    closing = sql_body.find(tag, cursor + 1)
    if closing == -1:
        return None
    return closing + len(tag)


class SQLQueryRunner:
    """Execute SQLQuery / SQLView resources against a DuckDB connection.

    The runner is stateless across executions except for views materialized
    on the caller's connection (each materialization uses
    ``CREATE OR REPLACE VIEW`` so re-running the same SQLQuery is
    idempotent). Callers sharing a connection across many SQLQuery runs
    may accumulate views; ``DROP VIEW "<label>"`` cleans them up.
    """

    def __init__(
        self,
        connection: Any,
        resolver: DependencyResolver,
        *,
        source_table: Union[str, Callable[[str], str]] = "resources",
        max_view_rows: Optional[int] = DEFAULT_MAX_VIEW_ROWS,
    ) -> None:
        """Initialize the runner.

        Args:
            connection: A DuckDB connection. Caller-supplied so tests can
                share fixtures and production can attach to a pooled conn.
                May be ``None`` when only :meth:`plan` is used.
            resolver: A callable mapping canonical URLs to the referenced
                resource, per :data:`DependencyResolver`. Accepted returns
                for any canonical: a parsed :class:`ViewDefinition`, a
                parsed :class:`SQLQuery` / :class:`SQLView`, a
                ViewDefinition dict (detected structurally via ``select`` +
                ``resource`` keys), or a Library dict (``resourceType ==
                'Library'``, which the runner parses). May raise to signal
                "not found".
            source_table: The physical DuckDB table the generated
                ViewDefinition SQL reads from (default ``"resources"``).
                Either one name for every dependency, or a callable taking
                the dependency's ``relatedArtifact.resource`` canonical and
                returning its table — for callers whose views read different
                tables (raw resources in one, derived reports in another).
            max_view_rows: How many rows a JOIN-BEARING view may produce
                before :meth:`execute` refuses it (see
                :data:`DEFAULT_MAX_VIEW_ROWS` and
                :class:`SQLQueryRowLimitError`). ``None`` disables the bound;
                a legitimate large join can raise it.
        """
        self._con = connection
        self._resolver = resolver
        self._source_table = source_table
        if max_view_rows is not None:
            if isinstance(max_view_rows, bool) or not isinstance(max_view_rows, int):
                raise SQLQueryValidationError(
                    f"max_view_rows must be a positive integer or None; got "
                    f"{max_view_rows!r}"
                )
            if max_view_rows < 1:
                raise SQLQueryValidationError(
                    f"max_view_rows must be a positive integer or None; got "
                    f"{max_view_rows!r}"
                )
        self._max_view_rows = max_view_rows

    @property
    def max_view_rows(self) -> Optional[int]:
        """The row bound a join-bearing view is held to (``None``: unbounded)."""
        return self._max_view_rows

    def execute(
        self,
        library: Union[SQLQuery, SQLView, Dict[str, Any]],
        parameters: Optional[Dict[str, Any]] = None,
    ) -> List[Tuple[Any, ...]]:
        """Execute a SQLQuery or SQLView against the connection.

        Args:
            library: A parsed :class:`SQLQuery` / :class:`SQLView` or a
                Library dict (which the runner parses).
            parameters: Parameter values keyed by name. Required when the
                SQLQuery declares parameters; ignored for SQLView.

        Returns:
            A list of row tuples.

        Raises:
            SQLQueryMaterializationError: when a relatedArtifact cannot
                be resolved.
            SQLQueryRowLimitError: when a view that declares ``joins``
                produces more rows than ``max_view_rows`` — a join key that is
                not unique multiplies rows without bound, and the bound is
                where that is named instead of surfacing as an engine OOM.
            SQLQueryCycleError: when dependency resolution detects a
                cycle.
            SQLQueryTypeError: when a parameter value cannot be coerced
                to its declared FHIR type.
            UnsupportedDialectError: when no supported DuckDB content
                type is present.
        """
        from .parser import parse_library

        if isinstance(library, dict):
            library = parse_library(library)
        if not isinstance(library, (SQLQuery, SQLView)):
            raise SQLQueryMaterializationError(
                f"Expected SQLQuery or SQLView, got {type(library).__name__}"
            )

        # The SQL body is a pure function of the DOCUMENT (content selection and
        # the "no statement" refusal), so it is decided BEFORE the first CREATE:
        # a document whose only content is an unsupported dialect must not leave
        # the earlier dependency views behind, exactly like a label collision or
        # a cycle (v0.0.29 QA-D11-003). `plan()` already refuses at this point.
        sql_body = _require_statement(library)

        # Resolve the WHOLE dependency graph BEFORE the first CREATE. A
        # plan-wide refusal (label collision, cycle) is statically decidable
        # from the document, so it must not leave the earlier views created
        # while the document is refused: `plan_sqlquery` refuses the same
        # document with zero side effects, and the two entry points have to
        # agree (v0.0.28 QA-07-004).
        views = tuple(self._iter_views(
            library.related_artifact, set(), owner=library.url
        ))
        # Apply the statements in CREATION order, not in `views` order: a view
        # that joins a sibling cannot be created before it exists, and the
        # document's declaration order says nothing about that (QA-06-004). The
        # sort is stable, so an entry's block keeps its own order.
        for view in sorted(views, key=lambda planned: planned.create_order):
            try:
                self._con.execute(view.create_sql)
            except Exception as exc:
                raise SQLQueryMaterializationError.for_view(view.label, view.resource, exc) from exc
            self._check_view_rows(view)

        # `sql_body` was decided above, before the first CREATE (QA-D11-003).

        # Bind parameters (SQLQuery only; SQLView has parameter 0..0).
        if isinstance(library, SQLQuery):
            params = self._bind_parameters(library, parameters or {}, sql_body=sql_body)
        else:
            params = {}

        # Execute. DuckDB's prepared-statement API accepts named parameters
        # via the $name syntax; the spec's own SQLQuery examples and the
        # SQL-annotation tooling convention (sql-on-fhir-v2
        # sql-query-examples.fsh, StructureDefinition-SQLQuery-notes.md
        # "SQL Annotations") author bodies with :name placeholders. Rewrite
        # declared :name placeholders to $name so spec-example bodies
        # execute. Only placeholder *tokens* are rewritten — values are
        # still bound via the prepared-statement dict, never interpolated.
        sql_body = self._rewrite_named_placeholders(sql_body, params)
        if params:
            result = self._con.execute(sql_body, params)
        else:
            result = self._con.execute(sql_body)
        if result is None:
            # The engine answers None for a statement with nothing to run.
            # `has_sql_statement` above catches the shapes we can see without
            # the engine; this keeps the promise even for one it cannot.
            raise SQLQueryValidationError(
                f"Library {library.url!r} produced no statement to execute "
                f"({sql_body!r})"
            )
        return list(result.fetchall())

    def _check_view_rows(self, view: PlannedView) -> None:
        """Refuse a join-bearing view that grew past ``max_view_rows``.

        A ``joins[].view`` whose ON key is not unique multiplies every row of
        this view by the number of target rows sharing that key — correct
        relational semantics, and a composition that joins a few such views
        ends in ``duckdb.OutOfMemoryException``, an error that names no node
        and suggests no cause. The product is what overflows, and it overflows
        INSIDE a view, so this is the last point at which the multiplication is
        attributable: the view's own row count, against a documented bound,
        with the join targets named.

        The count is BOUNDED (``row_count_sql`` stops at the bound), so the
        check costs at most the bound's rows even when the view would produce
        tens of millions. A view that declares no ``joins`` is never checked:
        it cannot multiply its own base relation, and bounding it would refuse
        the legitimate large Views the parser exists to serve.
        """
        limit = self._max_view_rows
        if limit is None or not view.join_targets:
            return
        rows = self._con.execute(view.row_count_sql(limit)).fetchone()[0]
        if rows <= limit:
            return
        targets = ", ".join(repr(target) for target in view.join_targets)
        raise SQLQueryRowLimitError(
            f"Failed to materialize relatedArtifact.label={view.label!r} "
            f"resource={view.resource!r}: the view produced more than "
            f"{limit:,} rows (the check stops counting at {limit + 1:,}) after "
            f"joining joins[].view {targets}. A join whose ON key is not unique "
            "multiplies every row of the view by the number of rows the target "
            "holds for that key, and composing a few such views exhausts the "
            "engine instead of answering — nothing else bounds an intermediate "
            "relation, because a result cap applies only to the final select. "
            "Make the join key unique (join on an id, or group the target down "
            "to one row per key first); if the multiplication IS what the view "
            "is for, raise or disable the bound: SQLQueryRunner(..., "
            f"max_view_rows=N) or max_view_rows=None (now {limit:,})."
        )

    @staticmethod
    def _parameter_names(sql_body: str) -> set:
        """The parameter names ``sql_body`` names, as the engine folds them.

        DuckDB binds named-parameter tokens case-insensitively, so the result
        is a set of lower-cased names. Both accepted spellings are collected —
        the spec's ``:name`` and DuckDB's ``$name`` — and the regions where a
        name is DATA are skipped with the same lexical helpers
        :meth:`_rewrite_named_placeholders` uses (single-quoted/``E'…'``/
        dollar-quoted literals, double-quoted identifiers, comments, ``::``).
        """
        names: set = set()
        i, n = 0, len(sql_body)
        while i < n:
            ch = sql_body[i]
            if ch == "$":
                end = _dollar_quote_end(sql_body, i)
                if end is not None:
                    i = end
                    continue
                j = i + 1
                while j < n and (sql_body[j].isalnum() or sql_body[j] == "_"):
                    j += 1
                if j > i + 1:
                    names.add(sql_body[i + 1 : j].lower())
                    i = j
                    continue
                i += 1
                continue
            if ch == "'" or ch == '"':
                escape_string = ch == "'" and _is_escape_string_prefix(sql_body, i)
                quote = ch
                i += 1
                while i < n:
                    if escape_string and sql_body[i] == "\\":
                        i += 2
                        continue
                    if sql_body[i] == quote:
                        if i + 1 < n and sql_body[i + 1] == quote:
                            i += 2
                            continue
                        i += 1
                        break
                    i += 1
                continue
            if ch == "-" and sql_body.startswith("--", i):
                end = sql_body.find("\n", i)
                i = n if end == -1 else end
                continue
            if ch == "/" and sql_body.startswith("/*", i):
                end = sql_body.find("*/", i + 2)
                i = n if end == -1 else end + 2
                continue
            if ch == ":":
                if sql_body.startswith("::", i):
                    i += 2
                    continue
                j = i + 1
                while j < n and (sql_body[j].isalnum() or sql_body[j] == "_"):
                    j += 1
                if j > i + 1:
                    names.add(sql_body[i + 1 : j].lower())
                    i = j
                    continue
            i += 1
        return names

    @staticmethod
    def _rewrite_named_placeholders(sql_body: str, params: Dict[str, Any]) -> str:
        """Rewrite ``:name`` placeholders to DuckDB's ``$name`` form.

        A placeholder is matched to the declared parameters case-insensitively
        (DuckDB's own rule for named-parameter tokens) and rewritten to the
        declared spelling.

        Scans the SQL body character-wise, skipping regions where a colon
        is not a placeholder: single-quoted string literals (with ``
        '' `` escaping), ``E'...'`` escape strings (backslash escapes),
        dollar-quoted string literals (``$$...$$`` and ``$tag$...$tag$``),
        double-quoted identifiers, ``--`` line comments, ``/* */`` block
        comments, and the ``::`` cast operator. Only placeholders whose name
        matches a *declared and supplied* parameter are rewritten; other colons
        are left verbatim so the engine surfaces the original syntax error.
        """
        if not params or ":" not in sql_body:
            return sql_body
        params_by_lower = {declared.lower(): declared for declared in params}
        out: list[str] = []
        i, n = 0, len(sql_body)
        while i < n:
            ch = sql_body[i]
            if ch == "$":
                # Dollar-quoted string (`$$...$$`, `$tag$...$tag$`): a string
                # literal in DuckDB, so its content is DATA, never a placeholder.
                end = _dollar_quote_end(sql_body, i)
                if end is not None:
                    out.append(sql_body[i:end])
                    i = end
                    continue
            if ch == "'" or ch == '"':
                # `E'...'` is DuckDB's escape-string literal: a backslash
                # escapes the NEXT character, so `E'it\'s :p'` must stay opaque
                # (scanning it as a plain literal ended it at the `\'` and then
                # rewrote the in-literal token).
                escape_string = ch == "'" and _is_escape_string_prefix(sql_body, i)
                quote = ch
                out.append(ch)
                i += 1
                while i < n:
                    if escape_string and sql_body[i] == "\\":
                        out.append(sql_body[i : i + 2])
                        i += 2
                        continue
                    out.append(sql_body[i])
                    if sql_body[i] == quote:
                        if i + 1 < n and sql_body[i + 1] == quote:
                            out.append(sql_body[i + 1])
                            i += 2
                            continue
                        i += 1
                        break
                    i += 1
                continue
            if ch == "-" and sql_body.startswith("--", i):
                end = sql_body.find("\n", i)
                end = n if end == -1 else end
                out.append(sql_body[i:end])
                i = end
                continue
            if ch == "/" and sql_body.startswith("/*", i):
                end = sql_body.find("*/", i + 2)
                end = n if end == -1 else end + 2
                out.append(sql_body[i:end])
                i = end
                continue
            if ch == ":":
                # `::` is the SQL cast operator, never a placeholder.
                if sql_body.startswith("::", i):
                    out.append("::")
                    i += 2
                    continue
                j = i + 1
                while j < n and (sql_body[j].isalnum() or sql_body[j] == "_"):
                    j += 1
                name = sql_body[i + 1 : j]
                # QA-D18-001 (v0.0.33): DuckDB binds named-parameter tokens
                # case-insensitively (as `_parameter_names` reads them), so a
                # `:Name` whose case differs from the declaration IS the
                # parameter. It is rewritten to the DECLARED spelling, the
                # key the bound dict carries; unrevised, it reached the engine
                # as a bare `:` and escaped as a raw ParserException.
                declared = params_by_lower.get(name.lower()) if name else None
                if declared is not None:
                    out.append("$" + declared)
                    i = j
                    continue
            out.append(ch)
            i += 1
        return "".join(out)

    def plan(
        self,
        library: Union[SQLQuery, SQLView, Dict[str, Any]],
    ) -> "SQLQueryPlan":
        """Resolve a SQLQuery / SQLView into SQL text without executing it.

        This is the half of :meth:`execute` that needs no DuckDB connection:
        it parses the library, resolves every ``relatedArtifact`` in
        declaration order (detecting cycles), and renders each dependency
        as a ``CREATE OR REPLACE VIEW`` statement. An engine that is not the
        one this runner holds — DuckDB-WASM in a browser, for example — can
        apply :attr:`SQLQueryPlan.ddl` itself and then run
        :attr:`SQLQueryPlan.sql`.

        Parameters are deliberately NOT part of a plan: binding them needs
        the connection (temporal values are cast through it). Use
        :meth:`execute` for a parameterised SQLQuery.

        Raises the same typed errors as :meth:`execute` — including the
        refusal of a body that holds no SQL statement, which the plan would
        otherwise hand to an engine that cannot run it (QA-10-002).
        """
        from .parser import parse_library

        if isinstance(library, dict):
            library = parse_library(library)
        if not isinstance(library, (SQLQuery, SQLView)):
            raise SQLQueryMaterializationError(
                f"Expected SQLQuery or SQLView, got {type(library).__name__}"
            )
        plan = SQLQueryPlan(
            library=library,
            views=tuple(self._iter_views(
                library.related_artifact, set(), owner=library.url)),
        )
        # Dependencies first, then the body — the order `execute` uses, so both
        # surfaces report the same fault for the same document.
        _require_statement(library)
        return plan

    def _plan_wide_tables(
        self, related_artifacts: Sequence[Any]
    ) -> Tuple[List[Dict[str, str]], Dict[int, int]]:
        """The relation map the FULL plan holds per entry, and the creation ranks.

        One map per top-level index, in declaration order: every entry's LABEL
        (the plan creates all of them as relations in one flat namespace, and
        seeds the whole level up front) plus the ViewDefinition ``name`` of
        EVERY entry of the level (ARCH-027). The full plan registers every
        name before it generates any SQL (QA-D18-002: a join target declared
        after the view that names it), so the map a part is generated against
        is that one, whatever part was requested.

        This exists for :func:`plan_sqlquery_parts`, which plans one entry at a
        time but has to generate it against the map the whole plan would have
        had; a part's ViewDefinition can join a SIBLING part's target by name
        (QA-10-001). It resolves each entry (one resolver call, no SQL
        generation) so the answer is the document's, not the request's.

        The second half is the entry's rank in the document's CREATION order,
        computed from the same ``joins[].view`` edges :meth:`_iter_views` uses
        (QA-06-004). A part plan answers in request order, so a per-block cache
        needs that rank to apply the blocks in an order ``CREATE VIEW`` can
        bind; the two computations have to agree, and
        ``test_parts_plan_in_the_document_creation_order`` is the referee.

        Boundary: names and labels registered by a NESTED level (a dependency
        that is itself a SQLView, contributing its own children) are not
        pre-learned here — reproducing those would mean walking the whole graph
        without generating, and a part whose join names such a nested target
        falls back to the generator's ``<view_schema>.<name>`` convention,
        which fails loudly at CREATE rather than answering wrong rows.
        """
        tables: Dict[str, str] = {
            fold_sql_identifier(entry.label): _quoted_label(entry.label)
            for entry in related_artifacts
        }
        targets: Dict[str, Tuple[str, ...]] = {}
        for entry in related_artifacts:
            resolved = _resolved_dependency(self._resolver, entry.label, entry.resource)
            name = _resolved_view_definition_name(resolved)
            if name is not None:
                _register_view_name(
                    tables, name, _quoted_label(entry.label), entry.label
                )
            targets[entry.label] = _declared_join_targets(resolved)
        snapshots: List[Dict[str, str]] = [dict(tables) for _ in related_artifacts]
        labels = [entry.label for entry in related_artifacts]
        positions: Dict[str, List[int]] = {}
        for position, label in enumerate(labels):
            positions.setdefault(label, []).append(position)
        ranks: Dict[int, int] = {}
        for rank, label in enumerate(_level_creation_order(labels, targets, tables)):
            for position in positions[label]:
                ranks.setdefault(position, rank)
        return snapshots, ranks

    def _iter_views(
        self,
        related_artifacts: Sequence[Any],
        in_progress: set,
        *,
        view_tables: Optional[Mapping[str, str]] = None,
        label_resources: Optional[Dict[str, Tuple[str, Optional[str], str]]] = None,
        owner: Optional[str] = None,
    ) -> "Iterator[PlannedView]":
        """Render one dependency level as :class:`PlannedView`-shaped SQL.

        ``None`` for ``view_tables``/``label_resources`` means "this is the ROOT
        of a plan" (fresh, empty bookkeeping); the recursive calls in
        :meth:`_resolve_view_sql` are REQUIRED to pass the maps they were handed,
        so a nested level can never start its own (ARCH-034).
        """
        # Every label becomes a relation in ONE flat engine namespace
        # (``CREATE OR REPLACE VIEW "<label>"``), so a dependency's
        # ViewDefinition can resolve ``joins[].view`` against the label a
        # sibling declared. The map is accumulated level by level: this
        # level's labels plus every ancestor level's, which is exactly the set
        # a ViewDefinition materialized here can reference.
        #
        # Keys are FOLDED (the engine folds identifiers): the label itself and,
        # once a dependency resolves to a ViewDefinition that declares one, that
        # ViewDefinition's `name` — which is what `joins[].view` actually
        # references (ARCH-027). Registering both is what lets a label differ
        # from the target's name at all.
        level_tables: Dict[str, str] = {
            fold_sql_identifier(key): value
            for key, value in (view_tables or {}).items()
        }
        # One flat namespace also means a label may denote exactly ONE
        # canonical for the whole plan: SQLView/Library label uniqueness is
        # validated per Library, so two libraries in one resolution graph can
        # each legally claim table "V" and the later CREATE OR REPLACE would
        # silently REBIND the earlier view (wrong rows, no error). Refuse the
        # plan instead - the labels are the user's to disambiguate.
        #
        # The key is the FOLDED label: the engine resolves identifiers
        # case-insensitively, so "Pats" and "pats" are one relation and two
        # libraries claiming the two spellings silently collide too
        # (v0.0.28 QA-09-001). The stored value keeps the declared spelling so
        # the refusal can name both.
        seen: Dict[str, Tuple[str, Optional[str], str]] = (
            label_resources if label_resources is not None else {}
        )
        for ra in related_artifacts:
            level_tables[fold_sql_identifier(ra.label)] = _quoted_label(ra.label)
        # Pass 0 (QA-D18-002, v0.0.33): teach the relation map every sibling
        # ViewDefinition NAME before any SQL is generated. A `joins[].view`
        # names the target by `name` or by label; a target declared LATER than
        # the view that joins it was not in the map yet when that view's SQL
        # was rendered, so the generator fell back to `<schema>.<name>` and the
        # plan — which had computed the right creation order — could not
        # execute (ADR 0008: both declaration orders answer identical rows).
        # Resolution happens here, once per entry, in declaration order.
        resolved_entries: List[Any] = []
        for ra in related_artifacts:
            resolved = _resolved_dependency(self._resolver, ra.label, ra.resource)
            resolved_name = _resolved_view_definition_name(resolved)
            if resolved_name is not None:
                _register_view_name(
                    level_tables, resolved_name, _quoted_label(ra.label), ra.label
                )
            resolved_entries.append(resolved)
        # Pass 1: declaration order. The label checks and the generation
        # happen exactly as they always did; each entry's block is buffered.
        prepared: List[Tuple[str, Tuple[str, ...], List[PlannedView], PlannedView]] = []
        for entry_index, ra in enumerate(related_artifacts):
            label = ra.label
            resource = ra.resource
            key = fold_sql_identifier(label)
            # Cycle first: a ring is the root error, and its labels point back
            # into the ring (so they would also look like a collision).
            if resource in in_progress:
                raise SQLQueryCycleError(
                    f"Cycle detected in relatedArtifact resolution: "
                    f"label {label!r} -> {resource!r} (already being resolved)"
                )
            previous = seen.get(key)
            if previous is not None and previous[0] != resource:
                raise SQLQueryValidationError(
                    f"relatedArtifact.label {label!r} denotes two different "
                    f"resources in one plan: {previous[0]!r} (declared by "
                    f"{_library_name(previous[1])} as {previous[2]!r}) and "
                    f"{resource!r} (declared by {_library_name(owner)}). Labels "
                    "become relations in one flat namespace where SQL identifiers "
                    "are folded case-insensitively, so the plan would silently "
                    "read whichever view was created last; give one of them a "
                    "different label."
                )
            seen[key] = (resource, owner, label)
            # Resolved and registered by name in pass 0 (ARCH-027).
            resolved = resolved_entries[entry_index]
            # Every failure path below (kind detection, parsing, dialect
            # selection, SQL generation) is part of materializing the
            # dependency for this label+canonical, so all of it is translated
            # to SQLQueryMaterializationError with that context. Cycle errors
            # from nested resolution surface as themselves, and nested
            # materialization errors already carry their own context — both
            # re-raise untouched.
            try:
                nested, sql = _drain(self._resolve_view_sql(
                    resolved, resource, in_progress | {resource},
                    view_tables=level_tables,
                    label_resources=seen,
                ))
            except (
                SQLQueryCycleError,
                SQLQueryMaterializationError,
                SQLQueryValidationError,
            ):
                raise
            except Exception as exc:
                raise SQLQueryMaterializationError.for_view(label, resource, exc) from exc
            targets = _declared_join_targets(resolved)
            prepared.append((
                label,
                targets,
                nested,
                PlannedView(label=label, resource=resource, sql=sql, join_targets=targets),
            ))
        # Pass 2: rank the blocks by CREATION order (QA-06-004). `CREATE OR
        # REPLACE VIEW` binds its body immediately, so a view that joins a
        # sibling cannot be created before it exists — and the order the author
        # picked dependencies in says nothing about that. The rank is a stable
        # topological sort over the `joins[].view` edges: a target before its
        # consumer, unrelated entries untouched, an unbreakable ring left in
        # declaration order (nothing can materialise it, and the CREATE names
        # the relation it could not find).
        #
        # The EMISSION order stays declaration order, so `views` remains the
        # document's order — that is the fact `plan_sqlquery_parts` answers in
        # request order and the browser's per-block cache is keyed on. What
        # carries the creation order is `create_order`: `execute` applies the
        # statements in that rank's order, `SQLQueryPlan.ddl` is emitted in it,
        # and an adapter holding the views sorts by it.
        order = _level_creation_order(
            [label for label, _, _, _ in prepared],
            {label: targets for label, targets, _, _ in prepared},
            level_tables,
        )
        rank_of: Dict[str, int] = {}
        for rank, label in enumerate(order):
            rank_of.setdefault(label, rank)
        for label, _, nested, view in prepared:
            rank = rank_of[label]
            for child in nested:
                yield replace(child, create_order=rank)
            yield replace(view, create_order=rank)

    def _resolve_view_sql(
        self,
        resolved: Any,
        canonical: str,
        in_progress: set,
        *,
        view_tables: Mapping[str, str],
        label_resources: Dict[str, Tuple[str, Optional[str], str]],
    ) -> "Iterator[str]":
        """Turn a resolver result into the SQL body for a dependency view.

        ``view_tables`` and ``label_resources`` are REQUIRED (ARCH-034): they are
        the plan-wide bookkeeping — which relations exist for a ``joins[].view``
        target, and which canonical owns each label — so a caller that forgot
        one would silently fall back to per-call scope and let a dependency read
        the wrong relation, or let two libraries claim one label. Only
        :meth:`_iter_views` may start a plan, and it starts one empty at the
        ROOT entry point; every recursive call must thread them through, which
        the signature now enforces.

        Accepted shapes: parsed :class:`ViewDefinition`, parsed
        :class:`SQLQuery`/:class:`SQLView`, a ViewDefinition dict (detected
        structurally via ``select`` + ``resource``), or a Library dict
        (``resourceType == 'Library'``). A dict carrying *both* the Library
        marker and ViewDefinition structure is ambiguous and rejected with a
        typed error rather than silently misparsed as either.
        """
        if isinstance(resolved, ViewDefinition):
            return self._generate_view_sql(resolved, canonical, view_tables)
        if isinstance(resolved, (SQLQuery, SQLView)):
            # Recursively materialize the inner library's dependencies
            # first, then use its best-supported SQL body as the view.
            yield from self._iter_views(
                resolved.related_artifact, in_progress,
                view_tables=view_tables, label_resources=label_resources,
                owner=canonical)
            return select_best_content(resolved.content).data
        if isinstance(resolved, dict):
            is_library = resolved.get("resourceType") == "Library"
            is_structural_vd = "select" in resolved and "resource" in resolved
            if is_library and is_structural_vd:
                raise SQLQueryMaterializationError(
                    f"Cannot materialize canonical {canonical!r}: dict is "
                    f"ambiguous — carries resourceType='Library' plus "
                    f"ViewDefinition structure ('select' and 'resource')"
                )
            if is_structural_vd:
                from ..viewdef.parser import parse_view_definition

                vd = parse_view_definition(resolved)
                return self._generate_view_sql(vd, canonical, view_tables)
            if is_library:
                from .parser import parse_library

                inner = parse_library(resolved)
                # Recursively materialize the inner SQLView's dependencies first.
                yield from self._iter_views(
                    inner.related_artifact, in_progress,
                    view_tables=view_tables, label_resources=label_resources,
                    owner=canonical)
                return select_best_content(inner.content).data
            raise SQLQueryMaterializationError(
                f"Cannot materialize canonical {canonical!r}: expected "
                f"ViewDefinition (with `select` and `resource`) or "
                f"Library (resourceType='Library'). Got keys: "
                f"{sorted(resolved.keys())}"
            )
        raise SQLQueryMaterializationError(
            f"Resolver returned unsupported type {type(resolved).__name__} "
            f"for canonical {canonical!r}"
        )

    def _generate_view_sql(
        self,
        view_definition: ViewDefinition,
        canonical: str,
        view_tables: Optional[Mapping[str, str]] = None,
    ) -> str:
        """Generate one dependency's SQL body.

        The plan materialises every label as a BARE relation
        (``CREATE OR REPLACE VIEW "<label>"``), so a ViewDefinition whose
        ``joins[].view`` names a sibling label must resolve that label through
        ``view_tables`` — the documented generator override for exactly this.
        Without it the generator falls back to its ``<view_schema>.<name>``
        convention (``"omop"."<name>"``) and the plan cannot execute: the
        dependency was created unqualified.
        """
        from ..viewdef.generator import SQLGenerator

        source_table = (
            self._source_table(canonical)
            if callable(self._source_table)
            else self._source_table
        )
        gen = SQLGenerator(source_table=source_table, view_tables=view_tables)
        return gen.generate(view_definition)

    def _bind_parameters(
        self,
        library: SQLQuery,
        values: Dict[str, Any],
        *,
        sql_body: str,
    ) -> Dict[str, Any]:
        bound: Dict[str, Any] = {}
        declared: Dict[str, SQLParameter] = {}
        # A parameter name is a DuckDB named-parameter token, and the engine
        # folds those case-insensitively: two declared parameters named `p`
        # and `P` are ONE token, so `SELECT $p, $P` bound both from the same
        # value (v0.0.28 QA-09-002). The parser refuses the document; the
        # runner refuses it too because a directly-constructed SQLQuery
        # bypasses the parser, and the collapse is silent.
        folded: Dict[str, str] = {}
        for param in library.parameter:
            key = param.name.lower()
            twin = folded.get(key)
            if twin is not None:
                raise SQLQueryValidationError(
                    f"Library {library.url!r} declares parameters {twin!r} and "
                    f"{param.name!r}, which differ only in case. A parameter "
                    "name is a DuckDB named-parameter token and the engine "
                    "folds those case-insensitively, so both would take one "
                    "value; give them distinct names."
                )
            folded[key] = param.name
            declared[param.name] = param

        # All declared parameters must be supplied (DuckDB prepared
        # statements raise on missing params, but we surface a clearer
        # error here).
        for name, param in declared.items():
            if name not in values:
                raise SQLQueryTypeError(
                    f"Missing required parameter {name!r} "
                    f"(declared type {param.type!r}) in Library {library.url!r}"
                )

        for name, value in values.items():
            if name not in declared:
                # Tolerate caller-supplied extras by ignoring them: they are
                # not part of the Library's contract.
                continue
            param = declared[name]
            # Coerce via the FHIR-type-to-DuckDB registry. The registry
            # is the authority; we do not branch on param.type here.
            try:
                duckdb_type = fhir_type_to_duckdb(param.type)
            except ValueError as exc:
                # The parser accepts every FHIRTypes member (a conformant shared
                # Library may declare Quantity/Coding/Reference/Patient); BINDING
                # is the point of truth for what this runtime can carry, so an
                # uncastable declared type is refused here, naming the parameter
                # and the type — never a silent pass-through (v0.0.28 QA-11-002).
                raise SQLQueryTypeError(
                    f"Parameter {param.name!r} declared {param.type!r} (Library "
                    f"{library.url!r}): the type cannot be bound by this runtime: {exc}"
                ) from exc
            try:
                bound[name] = self._coerce(value, duckdb_type, param)
            except SQLQueryTypeError as exc:
                # QA-07-001: the refusal must name the Library as well as the
                # parameter and its declared type, so a caller with several
                # running Queries can tell which one rejected the value.
                raise SQLQueryTypeError(f"{exc} (Library {library.url!r})") from exc

        # A declared parameter the body never names cannot be bound: DuckDB
        # rejects the excess token from inside the engine with an
        # InvalidInputException that names no Library and is not an SQLError
        # (v0.0.28 QA-07-002). The condition is statically decidable, so it is
        # refused here instead.
        referenced = self._parameter_names(sql_body)
        unused = [name for name in declared if name.lower() not in referenced]
        if unused:
            raise SQLQueryTypeError(
                f"Library {library.url!r} declares parameter(s) "
                f"{unused!r} that its SQL body never references. A declared "
                "parameter is bound as a named-parameter token, so the engine "
                "rejects an unused one as an excess parameter; remove the "
                "declaration or name it in the body."
            )

        return bound

    # FHIR integer bounds per declared DuckDB type (from the registry).
    _INTEGER_RANGES: Dict[str, Tuple[int, int]] = {
        "INTEGER": (-(2 ** 31), 2 ** 31 - 1),   # FHIR integer: signed 32-bit
        "BIGINT": (-(2 ** 63), 2 ** 63 - 1),    # FHIR integer64: signed 64-bit
    }

    # DuckDB types whose values must be coerced through an explicit CAST so
    # the bound parameter actually carries the declared type (and malformed
    # strings fail loudly instead of comparing as VARCHAR).
    _TEMPORAL_DUCKDB_TYPES = frozenset({"DATE", "TIMESTAMP", "TIME"})

    # Acceptable Python value kinds per temporal DuckDB type. Every accepted
    # value is routed through the registry CAST so the declared type always
    # reaches DuckDB. ``datetime.datetime`` is excluded for DATE (a dateTime
    # value is higher precision than the declared date — callers must honour
    # the declared type per SQL-on-FHIR v2 "Parameter Types"); a plain
    # ``datetime.date`` is accepted for TIMESTAMP because date precision is
    # a valid less-precise dateTime (normalized to midnight, consistent with
    # the earliest-instant partial-date doctrine).
    _TEMPORAL_KINDS: Dict[str, Tuple[type, ...]] = {
        "DATE": (datetime.date,),
        "TIMESTAMP": (datetime.datetime, datetime.date),
        "TIME": (datetime.time,),
    }

    # DuckDB types a bound value must be CAST to so the declared type reaches
    # the engine even though the Python value cannot carry it (a FHIR
    # ``string`` arrives as str, but an ``id``/``code``/``uri`` is a distinct
    # declared type and an integer value must not bind as INTEGER).
    _VARCHAR_DUCKDB_TYPES = frozenset({"VARCHAR"})

    @staticmethod
    def _is_decimal_type(duckdb_type: str) -> bool:
        """True for the registry's exact-decimal type (and float siblings)."""
        return duckdb_type.startswith(("DECIMAL", "DOUBLE", "FLOAT", "REAL"))

    def _cast_parameter(self, value: Any, duckdb_type: str, param: SQLParameter) -> Any:
        """CAST one bound value to its declared registry type via the engine.

        The statement is PREPARED (``?``), so the value is never interpolated;
        ``duckdb_type`` comes from :func:`fhir_type_to_duckdb`, never from
        caller input. A value the declared type cannot hold becomes a typed
        :class:`SQLQueryTypeError` naming the parameter, its declared type and
        what was supplied — instead of a raw ``ConversionException`` that names
        only the user's SQL body.
        """
        try:
            return self._con.execute(
                f"SELECT CAST(? AS {duckdb_type})", [value]
            ).fetchone()[0]
        except Exception as exc:
            raise SQLQueryTypeError(
                f"Parameter {param.name!r} declared {param.type!r} "
                f"({duckdb_type}); got {type(value).__name__}={value!r}: {exc}"
            ) from exc

    def _coerce(self, value: Any, duckdb_type: str, param: SQLParameter) -> Any:
        """Validate and coerce a parameter value to its declared type.

        The registry-derived ``duckdb_type`` is the authority, and EVERY
        declared type is applied to the bound value (numeric and boolean
        incompatibilities fail fast in Python; the VARCHAR, decimal and
        temporal families are CAST through the engine with a prepared
        statement). Callers therefore get a typed
        :class:`SQLQueryTypeError` with parameter name and declared-vs-got
        detail, and the engine sees the declared type instead of whatever
        Python type the caller happened to pass.
        """
        name = param.name
        if value is None:
            return None
        # bool is an int subclass; it must not pass as a numeric parameter.
        if duckdb_type == "BOOLEAN":
            if not isinstance(value, bool):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} (boolean); "
                    f"got {type(value).__name__}={value!r}"
                )
            return value
        if duckdb_type in self._INTEGER_RANGES:
            if isinstance(value, bool) or not isinstance(value, int):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} "
                    f"({'integer64' if duckdb_type == 'BIGINT' else 'integer'}); "
                    f"got {type(value).__name__}={value!r}"
                )
            low, high = self._INTEGER_RANGES[duckdb_type]
            if not low <= value <= high:
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} "
                    f"({'integer64' if duckdb_type == 'BIGINT' else 'integer'}, "
                    f"range {low}..{high}); got {value!r} out of range"
                )
            return value
        if duckdb_type in self._VARCHAR_DUCKDB_TYPES:
            # The ten VARCHAR-registry declared types (string, id, code,
            # markdown, url, uri, canonical, oid, uuid, base64Binary) are all
            # TEXT values in FHIR. Binding a non-str silently let DuckDB
            # coerce the COLUMN to the value's type instead (a declared
            # ``string`` bound to 5 answered two rows of a VARCHAR column
            # where the string bind answers one), so the kind is enforced
            # here. base64Binary travels as its base64 TEXT (it is a JSON
            # string in FHIR); ``bytes`` is a Python transport detail, not a
            # FHIR value, so it is refused rather than silently decoded.
            if not isinstance(value, str):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} (string); "
                    f"got {type(value).__name__}={value!r}"
                )
            return self._cast_parameter(value, duckdb_type, param)
        if self._is_decimal_type(duckdb_type):
            if isinstance(value, bool):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} (decimal); "
                    f"got bool={value!r}"
                )
            if not isinstance(value, (Decimal, int, float)):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} (decimal); "
                    f"got {type(value).__name__}={value!r}"
                )
            # FHIR decimal has no NaN/Infinity lexical form (Library.parameter
            # type is bound to All FHIR Types), and a non-finite bind makes every
            # comparison silently FALSE instead of failing - a 0-row answer that
            # looks like a real result. An integer too large for binary64 fails
            # math.isfinite the same way (OverflowError) and is equally
            # unrepresentable.
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} (decimal); "
                    f"got non-finite value {value!r}"
                )
            # Decimal and int reach the CAST exactly (DuckDB converts a Python
            # Decimal to a decimal of its own scale, then widens it); a float
            # has already lost precision and the CAST only preserves what it
            # still carries.
            return self._cast_parameter(value, duckdb_type, param)
        if duckdb_type in self._TEMPORAL_DUCKDB_TYPES:
            kinds = self._TEMPORAL_KINDS[duckdb_type]
            if (
                isinstance(value, bool)
                or not isinstance(value, (str, *kinds))
                or (
                    duckdb_type == "DATE"
                    and isinstance(value, datetime.datetime)
                )
            ):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} ({duckdb_type}); "
                    f"got {type(value).__name__}={value!r}"
                )
            if isinstance(value, str):
                value = self._expand_partial_temporal(value, duckdb_type)
            elif (
                isinstance(value, datetime.datetime)
                and value.tzinfo is not None
            ):
                # DuckDB's CAST of a tz-aware native datetime to TIMESTAMP
                # converts through the *host* timezone, while the string
                # form of the same FHIR dateTime casts to its wall-clock
                # time. Normalize aware datetimes to naive wall time so the
                # same value binds identically regardless of spelling or
                # host timezone (matches the string path deterministically).
                value = value.replace(tzinfo=None)
            return self._cast_parameter(value, duckdb_type, param)
        raise SQLQueryTypeError(
            f"Parameter {name!r} declared {param.type!r}: no coercion rule for "
            f"DuckDB type {duckdb_type!r} (registry/runner drift)"
        )

    @staticmethod
    def _expand_partial_temporal(value: str, duckdb_type: str) -> str:
        """Expand a valid FHIR partial date/dateTime to full precision.

        FHIR ``date``/``dateTime`` allow year (``2020``) and year-month
        (``2020-06``) precision; DuckDB's CAST requires full precision.
        Partial values are normalized to the earliest instant of the
        stated period (the conventional SQL-on-FHIR normalization, e.g.
        ``birthDate`` handling). ``time`` has no partial forms and strings
        that do not match a strict partial grammar fall through to the
        DuckDB cast, which rejects them with a typed error.
        """
        if duckdb_type == "DATE":
            if re.fullmatch(r"\d{4}", value):
                return value + "-01-01"
            if re.fullmatch(r"\d{4}-\d{2}", value):
                return value + "-01"
        elif duckdb_type == "TIMESTAMP":
            if re.fullmatch(r"\d{4}", value):
                return value + "-01-01T00:00:00"
            if re.fullmatch(r"\d{4}-\d{2}", value):
                return value + "-01T00:00:00"
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                return value + "T00:00:00"
        return value


__all__ = ["SQLQueryRunner", "DependencyResolver"]
