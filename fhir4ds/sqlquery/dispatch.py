"""Single-dispatch entry point for the SQL-on-FHIR analytics layer.

AMUX-35: before this module, callers had to know which runner world
their artifact lived in — plain SQLQuery/SQLView Libraries go through
:class:`fhir4ds.sqlquery.SQLQueryRunner`, manifest compositions (the
OMOP family) through :func:`fhir4ds.viewdef.runner.run_composition`,
and bare ViewDefinitions through :func:`fhir4ds.generate_view_sql`.
:func:`run_sql` sniffs the artifact shape once and routes.

Routing table
-------------

============================  ==========================================
artifact                      route
============================  ==========================================
:class:`SQLQuery` /           :class:`SQLQueryRunner` (returns rows)
:class:`SQLView` instance
Library dict / JSON string    parsed, then ``SQLQueryRunner`` (rows)
Bundle dict / JSON string /   entry ``SQLQuery`` Library resolved over
JSON path                     the Bundle's entries (``url``, then
                              ``id``, then ``fullUrl``), or a single-
                              ViewDefinition Bundle (rows)
:class:`ViewDefinition` /     executed via ``generate_view_sql`` (rows)
ViewDefinition dict / JSON
manifest path (str/Path to    :func:`run_composition` (table -> view map)
a JSON file with ``views``)
Library/Bundle/ViewDefinition sniffed by content after loading (rows)
JSON path
============================  ==========================================

A manifest *dict* is rejected with a typed error — compositions resolve
their view stems relative to the manifest's directory on disk, so they
require a path.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from .errors import SQLError
from .lint import lint_sql_body
from .parser import _extract_profile_urls
from .runner import DependencyResolver, SQLQueryRunner
from .types import (
    SQLQUERY_PROFILE_CANONICALS,
    SQLVIEW_PROFILE_CANONICALS,
    SQLQuery,
    SQLView,
    matches_profile_canonical,
)
from ..viewdef.types import ViewDefinition

_logger = logging.getLogger(__name__)

__all__ = ["SQLDispatchError", "run_sql"]


class SQLDispatchError(SQLError):
    """run_sql received an artifact it cannot route to a runner."""


def _fail_resolver(canonical: str) -> Any:
    raise SQLDispatchError(
        f"SQLQuery dependency {canonical!r} cannot be resolved: run_sql was "
        "called without a resolver. Pass run_sql(..., resolver=...) mapping "
        "canonical URLs to the referenced ViewDefinition/Library."
    )


def _lint_if_requested(library: Union[SQLQuery, SQLView], *, lint: bool) -> None:
    if not lint:
        return
    try:
        from .validator import select_best_content

        content = select_best_content(library.content)
        sql = content.data or content.sql_text
    except SQLError:
        # No supported content / dialect — the runner raises the typed
        # error; linting has nothing to add.
        return
    for warning in lint_sql_body(sql):
        _logger.warning("SQL body lint [%s]: %s", warning.code, warning)


def _run_library(
    con: Any,
    library: Union[SQLQuery, SQLView, Dict[str, Any]],
    *,
    parameters: Optional[Dict[str, Any]],
    resolver: Optional[DependencyResolver],
    source_table: str,
    lint: bool,
) -> List[Tuple[Any, ...]]:
    if resolver is None:
        resolver = _fail_resolver
    runner = SQLQueryRunner(con, resolver, source_table=source_table)
    parsed = library
    if isinstance(library, dict):
        from .parser import parse_library

        parsed = parse_library(library)
    _lint_if_requested(parsed, lint=lint)
    return runner.execute(parsed, parameters)


def _run_view_definition(
    con: Any,
    view_definition: Union[ViewDefinition, Dict[str, Any]],
    *,
    source_table: str,
) -> List[Tuple[Any, ...]]:
    from ..viewdef.generator import SQLGenerator

    if isinstance(view_definition, dict):
        from ..viewdef.parser import parse_view_definition

        view_definition = parse_view_definition(view_definition)
    sql = SQLGenerator(source_table=source_table).generate(view_definition)
    return [tuple(row) for row in con.execute(sql).fetchall()]


def _parse_json_object(text: str, *, source: str) -> dict[str, Any]:
    """Decode a JSON object string with exact Decimal floats and recursion guard."""
    try:
        data = json.loads(text, parse_float=Decimal)
    except RecursionError as exc:
        raise SQLDispatchError(
            f"{source} is nested too deeply to parse"
        ) from exc
    except (ValueError, InvalidOperation) as exc:
        raise SQLDispatchError(f"{source} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SQLDispatchError(
            f"{source} does not contain a JSON object (got {type(data).__name__})"
        )
    return data


def _load_json(path: Path) -> Dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError) as exc:
        raise SQLDispatchError(f"cannot read {path}: {exc}") from exc
    return _parse_json_object(text, source=str(path))


def _is_manifest(data: Dict[str, Any]) -> bool:
    return isinstance(data.get("views"), dict)


def _is_view_definition(data: Dict[str, Any]) -> bool:
    return "select" in data and "resource" in data


def _is_sqlquery_library(resource: dict[str, Any]) -> bool:
    if resource.get("resourceType") != "Library":
        return False
    return any(
        matches_profile_canonical(p, SQLQUERY_PROFILE_CANONICALS)
        for p in _extract_profile_urls(resource)
    )


def _describe_bundle_entry(index: int, resource: dict[str, Any]) -> str:
    """Short reader-facing identifier for a Bundle entry in error messages."""
    rt = resource.get("resourceType")
    if rt == "Library":
        profiles = _extract_profile_urls(resource)
        has_query = any(matches_profile_canonical(p, SQLQUERY_PROFILE_CANONICALS) for p in profiles)
        has_view = any(matches_profile_canonical(p, SQLVIEW_PROFILE_CANONICALS) for p in profiles)
        if has_query and not has_view:
            kind = "SQLQuery Library"
        elif has_view and not has_query:
            kind = "SQLView Library"
        elif has_query and has_view:
            kind = "Library declaring both SQLQuery and SQLView"
        else:
            kind = "Library without SQLQuery/SQLView profile"
    elif _is_view_definition(resource):
        kind = "ViewDefinition"
    elif isinstance(rt, str) and rt:
        kind = f"resourceType={rt!r}"
    else:
        return f"entry[{index}] (keys={sorted(resource, key=str)[:6]})"

    detail = ""
    for key in ("url", "id", "name"):
        val = resource.get(key)
        if isinstance(val, str) and val:
            detail = f" {key}={val!r}"
            break
    return f"entry[{index}] ({kind}{detail})"


def _unwrap_bundle_entries(
    bundle: dict[str, Any],
) -> list[tuple[int, dict[str, Any], str | None]]:
    """Validate and unwrap ``Bundle.entry`` for both flat and FHIR-wrapped shapes.

    Browser exports (``composeNodeBundle``) place each resource object directly
    in ``entry[]``; standard FHIR R4 Bundles wrap each resource in
    ``{"fullUrl": ..., "resource": {...}}``. The two are unambiguous because a
    ViewDefinition's ``resource`` field is always a resource-type string, never
    a JSON object, and a Library has no top-level ``resource`` field.
    """
    raw_entries = bundle.get("entry")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise SQLDispatchError(
            "Bundle.entry must be a non-empty array of resources"
        )
    unwrapped: list[tuple[int, dict[str, Any], str | None]] = []
    for i, raw_entry in enumerate(raw_entries):
        if not isinstance(raw_entry, dict):
            raise SQLDispatchError(
                f"Bundle.entry[{i}] must be a JSON object "
                f"(got {type(raw_entry).__name__})"
            )
        if isinstance(raw_entry.get("resource"), dict):
            resource = raw_entry["resource"]
            full_url: str | None = None
            if "fullUrl" in raw_entry:
                raw_full_url = raw_entry["fullUrl"]
                if (
                    not isinstance(raw_full_url, str)
                    or not raw_full_url
                    or any(ch.isspace() for ch in raw_full_url)
                ):
                    raise SQLDispatchError(
                        f"Bundle.entry[{i}].fullUrl must be a non-empty URI "
                        f"string with no whitespace (got {raw_full_url!r})"
                    )
                full_url = raw_full_url
        else:
            if "resource" in raw_entry and not isinstance(raw_entry["resource"], str):
                raise SQLDispatchError(
                    f"Bundle.entry[{i}].resource must be a resource object "
                    "(or a FHIR resource type string for a ViewDefinition); "
                    f"got {type(raw_entry['resource']).__name__}"
                )
            if "fullUrl" in raw_entry:
                raise SQLDispatchError(
                    f"Bundle.entry[{i}] carries fullUrl without a resource object"
                )
            resource = raw_entry
            full_url = None
        unwrapped.append((i, resource, full_url))
    return unwrapped


def _build_bundle_resolver(
    entries: list[tuple[int, dict[str, Any], str | None]],
    *,
    fallback: DependencyResolver | None,
) -> DependencyResolver:
    """Build a canonical resolver over Bundle entries: ``url``, then ``id``, then ``fullUrl``."""
    by_url: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    by_id: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    by_full_url: dict[str, list[tuple[int, dict[str, Any]]]] = {}

    for index, resource, full_url in entries:
        url = resource.get("url")
        if isinstance(url, str) and url.strip():
            by_url.setdefault(url, []).append((index, resource))
            version = resource.get("version")
            if isinstance(version, str) and version.strip():
                by_url.setdefault(f"{url}|{version}", []).append((index, resource))
        rid = resource.get("id")
        if isinstance(rid, str) and rid.strip():
            by_id.setdefault(rid, []).append((index, resource))
        if full_url:
            by_full_url.setdefault(full_url, []).append((index, resource))

    def resolve(canonical: str) -> Any:
        for key_name, table in (
            ("url", by_url),
            ("id", by_id),
            ("fullUrl", by_full_url),
        ):
            matches = table.get(canonical)
            if not matches:
                continue
            if len(matches) == 1:
                return matches[0][1]
            locations = ", ".join(
                _describe_bundle_entry(idx, res) for idx, res in matches
            )
            raise LookupError(
                f"canonical {canonical!r} is ambiguous by {key_name} across "
                f"Bundle entries: {locations}"
            )
        if fallback is not None:
            return fallback(canonical)
        raise LookupError(f"no entry in Bundle matches canonical {canonical!r}")

    return resolve


def _run_bundle(
    con: Any,
    bundle: dict[str, Any],
    *,
    parameters: dict[str, Any] | None,
    resolver: DependencyResolver | None,
    source_table: str,
    lint: bool,
) -> list[tuple[Any, ...]]:
    entries = _unwrap_bundle_entries(bundle)
    sqlquery_entries = [
        item for item in entries if _is_sqlquery_library(item[1])
    ]
    if len(sqlquery_entries) == 1:
        _, entry_library, _ = sqlquery_entries[0]
        # Index ALL entries (including the entry SQLQuery itself) so self-cycles
        # and root-involving cycles (Q -> A -> Q) resolve back to entry[0] and
        # raise SQLQueryCycleError instead of missing into a fallback resolver
        # or masking a duplicate canonical (REV-136-001).
        bundle_resolver = _build_bundle_resolver(entries, fallback=resolver)
        return _run_library(
            con,
            entry_library,
            parameters=parameters,
            resolver=bundle_resolver,
            source_table=source_table,
            lint=lint,
        )
    if len(sqlquery_entries) > 1:
        candidates = ", ".join(
            _describe_bundle_entry(i, res) for i, res, _ in sqlquery_entries
        )
        raise SQLDispatchError(
            f"Bundle contains multiple candidate SQLQuery Libraries ({candidates}); "
            "expected exactly one entry SQLQuery"
        )
    if (
        len(entries) == 1
        and entries[0][1].get("resourceType") != "Library"
        and _is_view_definition(entries[0][1])
    ):
        return _run_view_definition(con, entries[0][1], source_table=source_table)
    found = ", ".join(_describe_bundle_entry(i, res) for i, res, _ in entries)
    raise SQLDispatchError(
        "Bundle contains no SQLQuery Library (and is not a single-ViewDefinition "
        f"Bundle); found: {found}"
    )


def _dispatch_dict(
    con: Any,
    data: dict[str, Any],
    *,
    parameters: dict[str, Any] | None,
    resolver: DependencyResolver | None,
    source_table: str,
    lint: bool,
    path: Path | None = None,
    input_kind: str = "dict",
) -> list[tuple[Any, ...]] | dict[str, str]:
    if data.get("resourceType") == "Bundle":
        return _run_bundle(
            con, data, parameters=parameters, resolver=resolver,
            source_table=source_table, lint=lint,
        )
    if data.get("resourceType") == "Library":
        return _run_library(
            con, data, parameters=parameters, resolver=resolver,
            source_table=source_table, lint=lint,
        )
    if _is_manifest(data):
        if path is not None:
            from ..viewdef.runner import run_composition

            return run_composition(con, path, source_table)
        raise SQLDispatchError(
            "composition manifests need a PATH (their view stems resolve "
            "relative to the manifest directory); pass the manifest file "
            f"path, not a {input_kind}"
        )
    if _is_view_definition(data):
        return _run_view_definition(con, data, source_table=source_table)
    if path is not None:
        raise SQLDispatchError(
            f"{path} is neither a Library, a Bundle, a ViewDefinition, nor a "
            "composition manifest (no resourceType/select/views keys)"
        )
    raise SQLDispatchError(
        f"artifact {input_kind} is not routable: expected a Library "
        "(resourceType == 'Library'), a Bundle (resourceType == 'Bundle'), "
        "a ViewDefinition (select + resource), or pass a manifest path. "
        f"Keys present: {sorted(data, key=str)[:8]}"
    )


def run_sql(
    con: Any,
    artifact: Union[SQLQuery, SQLView, ViewDefinition, Dict[str, Any], str, Path],
    *,
    parameters: Optional[Dict[str, Any]] = None,
    resolver: Optional[DependencyResolver] = None,
    source_table: str = "resources",
    lint: bool = True,
) -> Union[List[Tuple[Any, ...]], Dict[str, str]]:
    """Execute any SQL-on-FHIR analytics artifact against ``con``.

    One entry point across the analytics layer (AMUX-35):

    * SQLQuery / SQLView (instance, Library dict, JSON string, or JSON file
      path) → executed; returns the result rows.
    * FHIR Bundle (dict, JSON string, or JSON file path) → locates the single
      entry ``SQLQuery`` Library, builds a resolver over the Bundle's entries
      (matching ``url`` / ``url|version``, then ``id``, then ``fullUrl``,
      falling back to caller ``resolver`` if supplied), and executes via
      :class:`SQLQueryRunner`. A single-entry Bundle holding one
      ``ViewDefinition`` executes that ViewDefinition directly.
    * ViewDefinition (instance, dict, JSON string, or JSON file path) →
      generated and executed; returns the result rows.
    * Composition manifest path (JSON file with a ``views`` map, e.g.
      the OMOP mapping) → :func:`run_composition`; returns the
      table -> materialized-view-name map.

    Args:
        con: A DuckDB connection.
        artifact: The artifact to execute (see routing table above).
        parameters: Values for a SQLQuery's declared parameters
            (SQLQuery route only).
        resolver: Canonical-URL resolver for a SQLQuery's
            ``relatedArtifact`` dependencies. Required only when the
            library declares dependencies; without one, dependency
            resolution fails with a typed, actionable error.
        source_table: Physical table that ViewDefinition SQL reads
            from (default ``"resources"``).
        lint: When True (default), statically lint hand-authored SQL
            bodies and log non-DuckDB dialect findings at WARNING.
            See :func:`fhir4ds.sqlquery.lint_sql_body`.

    Returns:
        Result rows (Library / ViewDefinition routes) or a table ->
        view-name map (manifest route).

    Raises:
        SQLDispatchError: the artifact shape is not routable (including
            manifest dicts, which need a path).
        SQLOnFHIRError subclasses: whatever the routed implementation raises,
            with its typed class intact. The Library route raises the
            ``SQLError`` family (parse/validation/cycle/coercion), and the
            ViewDefinition route raises ``viewdef.ParseError`` /
            ``ValidationError`` / ``GenerationError`` — which are
            ``SQLOnFHIRError`` and ``ValueError`` but NOT ``SQLError``, because
            each route keeps its own documented error family rather than
            republishing one (a caller of :func:`generate_view_sql` catches the
            viewdef class, and wrapping it would erase the element path the
            message carries). ``except SQLError`` therefore catches the Library
            route's faults; ``except SQLOnFHIRError`` catches both.
    """
    # Parsed instances — direct routes.
    if isinstance(artifact, (SQLQuery, SQLView)):
        return _run_library(
            con, artifact, parameters=parameters, resolver=resolver,
            source_table=source_table, lint=lint,
        )
    if isinstance(artifact, ViewDefinition):
        return _run_view_definition(con, artifact, source_table=source_table)

    # JSON strings (dict-shaped JSON text, e.g. an exported Bundle string).
    # A `{`-prefixed file path ending in `.json` (e.g. `{guid}/bundle.json`) is
    # never valid JSON (valid JSON objects end with `}`), so it stays a path.
    if isinstance(artifact, str):
        stripped = artifact.lstrip("\ufeff \t\r\n")
        if stripped.startswith("{") and not stripped.rstrip().lower().endswith(".json"):
            data = _parse_json_object(stripped, source="artifact JSON string")
            return _dispatch_dict(
                con, data, parameters=parameters, resolver=resolver,
                source_table=source_table, lint=lint,
                input_kind="JSON string",
            )

    # Paths — load JSON, sniff content (manifest must keep its path).
    if isinstance(artifact, (str, Path)):
        path = Path(artifact)
        if path.suffix.lower() != ".json":
            if isinstance(artifact, str):
                # Distinguish non-object JSON strings ("[]", "null", "123", ...)
                # from bad file paths so the diagnostic names the JSON shape.
                stripped = artifact.lstrip("\ufeff \t\r\n")
                try:
                    parsed = json.loads(stripped, parse_float=Decimal)
                except RecursionError as exc:
                    raise SQLDispatchError(
                        "artifact JSON string is nested too deeply to parse"
                    ) from exc
                except (ValueError, InvalidOperation):
                    pass
                else:
                    raise SQLDispatchError(
                        "artifact JSON string does not contain a JSON object "
                        f"(got {type(parsed).__name__})"
                    )
            raise SQLDispatchError(
                f"artifact path {path!r} must be a .json file (Library, "
                "Bundle, ViewDefinition, or composition manifest)"
            )
        data = _load_json(path)
        return _dispatch_dict(
            con, data, parameters=parameters, resolver=resolver,
            source_table=source_table, lint=lint,
            path=path,
        )

    # Dicts — sniff by shape.
    if isinstance(artifact, dict):
        return _dispatch_dict(
            con, artifact, parameters=parameters, resolver=resolver,
            source_table=source_table, lint=lint,
        )

    # Documented taxonomy, not a bare TypeError: callers write `except SQLError`
    # (the dispatch docstring's Raises, and what the operations capability maps),
    # and every other unroutable shape is already a SQLDispatchError
    # (v0.0.28 QA-08-002).
    raise SQLDispatchError(
        "artifact must be a SQLQuery/SQLView/ViewDefinition, a Library, "
        "Bundle, or ViewDefinition dict/JSON string, or a path to a "
        f"Library/Bundle/ViewDefinition/manifest JSON file; got {type(artifact).__name__}"
    )
