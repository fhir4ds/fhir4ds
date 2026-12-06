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
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Dict,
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
    SQLQueryTypeError,
    SQLQueryValidationError,
)
from .types import SQLQuery, SQLParameter, SQLView, _SQLLibraryBase
from .validator import select_best_content
from ..viewdef.types import ViewDefinition, fhir_type_to_duckdb
from ..viewdef.utils import quote_identifier


# Type alias for the caller-supplied canonical → Library resolver.
# Returns a parsed ViewDefinition dict, SQLQuery, or SQLView.
DependencyResolver = Callable[[str], Union[Dict[str, Any], ViewDefinition, SQLQuery, SQLView]]


@dataclass(frozen=True)
class PlannedView:
    """One ``relatedArtifact`` rendered as a view, not yet created.

    ``label`` is the name the SQLQuery body references (its
    ``relatedArtifact.label``), ``resource`` the canonical it resolved from,
    and ``sql`` the generated body. :attr:`create_sql` is the exact statement
    :meth:`SQLQueryRunner.execute` runs, so another engine can run the same
    one; :attr:`drop_sql` retires the label; :attr:`columns_sql` reads the
    view's columns back from the engine (and so doubles as its presence probe).
    """

    label: str
    resource: str
    sql: str

    @property
    def create_sql(self) -> str:
        return f"CREATE OR REPLACE VIEW {quote_identifier(self.label)} AS {self.sql}"

    @property
    def drop_sql(self) -> str:
        return f"DROP VIEW IF EXISTS {quote_identifier(self.label)}"

    @property
    def columns_sql(self) -> str:
        return f"SELECT * FROM {quote_identifier(self.label)} LIMIT 0"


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
        """The ``CREATE OR REPLACE VIEW`` statements, in dependency order."""
        return [view.create_sql for view in self.views]

    @property
    def sql(self) -> str:
        """The library's own SQL body (best-supported dialect)."""
        return select_best_content(self.library.content).data


def _library_name(canonical: Optional[str]) -> str:
    """Human-readable owner of a label for cross-library collision reports."""
    return "the executing Library" if canonical is None else f"Library {canonical!r}"


def _planned_view_json(view: PlannedView, **extra: Any) -> Dict[str, Any]:
    """One planned view as the JSON an adapter (a browser worker) replays it with."""
    result: Dict[str, Any] = {
        "label": view.label,
        "resource": view.resource,
        "sql": view.sql,
        "create_sql": view.create_sql,
        "drop_sql": view.drop_sql,
        "columns_sql": view.columns_sql,
    }
    result.update(extra)
    return result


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
) -> Dict[str, Any]:
    """Plan a SQLQuery against a fixed set of dependencies and return JSON data.

    A convenience wrapper over :meth:`SQLQueryRunner.plan` for engines that
    cannot hold a DuckDB connection (a browser worker, for example): the
    resolver is a plain lookup in ``dependencies`` keyed by the
    ``relatedArtifact.resource`` canonical, and no connection is needed.

    Returns ``{"ddl": [...], "sql": "...", "lint": [...], "views": [...]}``
    where ``lint`` is :func:`lint_sql_body` applied to the SQL body (advisory,
    never raises) and each entry of ``views`` is
    ``{label, resource, sql, create_sql, drop_sql, columns_sql}`` — the
    structured form of ``ddl`` that lets an adapter attribute a failure and
    retire a view without parsing SQL. Parameterised queries are rejected:
    binding parameters needs a connection.

    Raises:
        SQLQueryMaterializationError: when a relatedArtifact cannot be
            resolved, or the library declares parameters.
        SQLQueryCycleError: when dependency resolution detects a cycle.
        UnsupportedDialectError: when no supported DuckDB content type is
            present.
    """
    plan = SQLQueryRunner(None, _dependency_resolver(dependencies), source_table=source_table).plan(library)
    if getattr(plan.library, "parameter", None):
        raise SQLQueryMaterializationError(_NO_PARAMETERS_MESSAGE)
    return {
        "ddl": plan.ddl,
        "sql": plan.sql,
        "lint": _lint_json(plan.sql),
        "views": [_planned_view_json(view) for view in plan.views],
    }


def plan_sqlquery_parts(
    library: Union[SQLQuery, SQLView, Dict[str, Any]],
    dependencies: Mapping[str, Any],
    *,
    parts: Sequence[Union[int, str]],
    source_table: Union[str, Callable[[str], str]] = "resources",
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

    Returns ``{"views": [...], "sql"?, "lint"?}``: one entry per planned view
    in request order, each ``{root_index, label, resource, sql, create_sql,
    drop_sql, columns_sql}`` (``root_index`` is the top-level index it came
    from); ``sql`` and ``lint`` are present iff ``"query"`` was requested.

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

    runner = SQLQueryRunner(None, _dependency_resolver(dependencies), source_table=source_table)
    # Parts are planned independently but they land in the caller's ONE flat
    # namespace, so the label bookkeeping is shared: a view-target join may
    # reference a label another requested part declares, and a label claimed by
    # two different resources is the same plan-level collision the full plan
    # refuses (QA-03-001).
    label_resources: Dict[str, Tuple[str, Optional[str]]] = {}
    shared_tables: Dict[str, str] = {
        entries[index].label: quote_identifier(entries[index].label)
        for index in indexes
    }
    views: List[Dict[str, Any]] = []
    for index in indexes:
        for view in runner._iter_views(
            [entries[index]], set(),
            view_tables=shared_tables,
            label_resources=label_resources,
            owner=parsed.url,
        ):
            views.append(_planned_view_json(view, root_index=index))

    # Same order as plan_sqlquery: dependencies first, then the parameter
    # rule, then content selection — so every combination of faults reports
    # the same error the full call reports.
    if getattr(parsed, "parameter", None):
        raise SQLQueryMaterializationError(_NO_PARAMETERS_MESSAGE)

    result: Dict[str, Any] = {"views": views}
    if requested_query:
        sql = select_best_content(parsed.content).data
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
        """
        self._con = connection
        self._resolver = resolver
        self._source_table = source_table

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

        # Materialize all relatedArtifact dependencies. The plan is consumed
        # lazily so each view is created before the next one is resolved — the
        # same order (and failure order) the runner has always had.
        for view in self._iter_views(
            library.related_artifact, set(), owner=library.url
        ):
            try:
                self._con.execute(view.create_sql)
            except Exception as exc:
                raise SQLQueryMaterializationError.for_view(view.label, view.resource, exc) from exc

        # Select best-supported content.
        content = select_best_content(library.content)
        sql_body = content.data

        # Bind parameters (SQLQuery only; SQLView has parameter 0..0).
        if isinstance(library, SQLQuery):
            params = self._bind_parameters(library, parameters or {})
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
            return list(self._con.execute(sql_body, params).fetchall())
        return list(self._con.execute(sql_body).fetchall())

    @staticmethod
    def _rewrite_named_placeholders(sql_body: str, params: Dict[str, Any]) -> str:
        """Rewrite ``:name`` placeholders to DuckDB's ``$name`` form.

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
                if name and name in params:
                    out.append("$" + name)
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
        """
        from .parser import parse_library

        if isinstance(library, dict):
            library = parse_library(library)
        if not isinstance(library, (SQLQuery, SQLView)):
            raise SQLQueryMaterializationError(
                f"Expected SQLQuery or SQLView, got {type(library).__name__}"
            )
        return SQLQueryPlan(
            library=library,
            views=tuple(self._iter_views(
                library.related_artifact, set(), owner=library.url)),
        )

    def _iter_views(
        self,
        related_artifacts: Sequence[Any],
        in_progress: set,
        *,
        view_tables: Optional[Mapping[str, str]] = None,
        label_resources: Optional[Dict[str, Tuple[str, Optional[str]]]] = None,
        owner: Optional[str] = None,
    ) -> "Iterator[PlannedView]":
        # Every label becomes a relation in ONE flat engine namespace
        # (``CREATE OR REPLACE VIEW "<label>"``), so a dependency's
        # ViewDefinition can resolve ``joins[].view`` against the label a
        # sibling declared. The map is accumulated level by level: this
        # level's labels plus every ancestor level's, which is exactly the set
        # a ViewDefinition materialized here can reference.
        level_tables: Dict[str, str] = dict(view_tables or {})
        # One flat namespace also means a label may denote exactly ONE
        # canonical for the whole plan: SQLView/Library label uniqueness is
        # validated per Library, so two libraries in one resolution graph can
        # each legally claim table "V" and the later CREATE OR REPLACE would
        # silently REBIND the earlier view (wrong rows, no error). Refuse the
        # plan instead - the labels are the user's to disambiguate.
        seen: Dict[str, Tuple[str, Optional[str]]] = (
            label_resources if label_resources is not None else {}
        )
        for ra in related_artifacts:
            level_tables[ra.label] = quote_identifier(ra.label)
        for ra in related_artifacts:
            label = ra.label
            resource = ra.resource
            # Cycle first: a ring is the root error, and its labels point back
            # into the ring (so they would also look like a collision).
            if resource in in_progress:
                raise SQLQueryCycleError(
                    f"Cycle detected in relatedArtifact resolution: "
                    f"label {label!r} -> {resource!r} (already being resolved)"
                )
            previous = seen.get(label)
            if previous is not None and previous[0] != resource:
                raise SQLQueryValidationError(
                    f"relatedArtifact.label {label!r} denotes two different "
                    f"resources in one plan: {previous[0]!r} (declared by "
                    f"{_library_name(previous[1])}) and {resource!r} (declared by "
                    f"{_library_name(owner)}). Labels become relations in one flat "
                    "namespace, so the plan would silently read whichever view was "
                    "created last; give one of them a different label."
                )
            seen[label] = (resource, owner)
            try:
                resolved = self._resolver(resource)
            except Exception as exc:
                raise SQLQueryMaterializationError(
                    f"Resolver failed for relatedArtifact.label={label!r} "
                    f"resource={resource!r}: {exc}"
                ) from exc
            # Every failure path below (kind detection, parsing, dialect
            # selection, SQL generation) is part of materializing the
            # dependency for this label+canonical, so all of it is translated
            # to SQLQueryMaterializationError with that context. Cycle errors
            # from nested resolution surface as themselves, and nested
            # materialization errors already carry their own context — both
            # re-raise untouched.
            try:
                sql = yield from self._resolve_view_sql(
                    resolved, resource, in_progress | {resource},
                    view_tables=level_tables,
                    label_resources=seen,
                )
            except (
                SQLQueryCycleError,
                SQLQueryMaterializationError,
                SQLQueryValidationError,
            ):
                raise
            except Exception as exc:
                raise SQLQueryMaterializationError.for_view(label, resource, exc) from exc
            yield PlannedView(label=label, resource=resource, sql=sql)

    def _resolve_view_sql(
        self,
        resolved: Any,
        canonical: str,
        in_progress: set,
        *,
        view_tables: Optional[Mapping[str, str]] = None,
        label_resources: Optional[Dict[str, Tuple[str, Optional[str]]]] = None,
    ) -> "Iterator[str]":
        """Turn a resolver result into the SQL body for a dependency view.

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
    ) -> Dict[str, Any]:
        bound: Dict[str, Any] = {}
        declared = {p.name: p for p in library.parameter}

        # All declared parameters must be supplied (DuckDB prepared
        # statements raise on missing params, but we surface a clearer
        # error here).
        for name, param in declared.items():
            if name not in values:
                raise SQLQueryTypeError(
                    f"Missing required parameter {name!r} "
                    f"(declared type {param.type!r})"
                )

        for name, value in values.items():
            if name not in declared:
                # Tolerate caller-supplied extras by ignoring them. Note the
                # converse does NOT hold: DuckDB rejects a bound parameter
                # the SQL body never references ("excess parameters"), so a
                # Library that declares a parameter unused in its SQL body
                # fails at execution with DuckDB's InvalidInputException.
                continue
            param = declared[name]
            # Coerce via the FHIR-type-to-DuckDB registry. The registry
            # is the authority; we do not branch on param.type here.
            try:
                duckdb_type = fhir_type_to_duckdb(param.type)
            except ValueError as exc:
                raise SQLQueryTypeError(str(exc)) from exc
            bound[name] = self._coerce(value, duckdb_type, param)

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

    def _coerce(self, value: Any, duckdb_type: str, param: SQLParameter) -> Any:
        """Validate and coerce a parameter value to its declared type.

        The registry-derived ``duckdb_type`` is the authority. Numeric and
        boolean incompatibilities fail fast in Python; temporal values are
        coerced through a DuckDB ``CAST`` (prepared statement — the value is
        bound, never interpolated) so callers get a typed
        :class:`SQLQueryTypeError` with parameter name and declared-vs-got
        detail rather than a generic DuckDB error or a silent VARCHAR bind.
        """
        name = param.name
        if value is None:
            return None
        # bool is an int subclass; it must not pass as a numeric parameter.
        if duckdb_type == "BOOLEAN" and not isinstance(value, bool):
            raise SQLQueryTypeError(
                f"Parameter {name!r} declared {param.type!r} (boolean); "
                f"got {type(value).__name__}={value!r}"
            )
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
        if duckdb_type == "DOUBLE":
            if isinstance(value, bool):
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} (decimal); "
                    f"got bool={value!r}"
                )
            if isinstance(value, Decimal):
                value = float(value)
            if not isinstance(value, (int, float)):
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
            return value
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
            # Coerce every accepted value (string or native) through
            # DuckDB's CAST semantics using a prepared statement so the
            # declared registry type always reaches DuckDB; duckdb_type
            # comes from the internal registry, never from caller input.
            try:
                coerced = self._con.execute(
                    f"SELECT CAST(? AS {duckdb_type})", [value]
                ).fetchone()[0]
            except Exception as exc:
                raise SQLQueryTypeError(
                    f"Parameter {name!r} declared {param.type!r} ({duckdb_type}); "
                    f"got {type(value).__name__}={value!r}: {exc}"
                ) from exc
            return coerced
        return value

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
