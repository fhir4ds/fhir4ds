"""Generic view-composition runner (manifest-driven).

Composes families of ViewDefinitions into a schema of DuckDB views,
driven entirely by a composition manifest — no family-specific logic
lives here. The OMOP mapping (``omop_runner``) is one consumer; future
view families (CQL 2.0 surfaces, US Core test views, CDM v5.4 variants)
compose through the same primitives.

Manifest schema (the OMOP ``manifest.json`` shape):

- ``views``: stem -> one-line description (the inventory; stems are
  file names under the manifest's directory minus ``.json``).
- ``unions``: target table -> ordered list of child view stems; the
  runner materializes each child then a table-level ``UNION ALL``.
- ``projections`` (optional): table -> projection rules the runner
  applies over the composed result:
  - ``hash_keys``: natural-key string columns projected to positive
    63-bit integer hashes (``hash(col) & 2^63-1``) — stable,
    referentially consistent ids.
  - ``defaults``: column -> literal default applied via COALESCE with a
    TRY_CAST to BIGINT (e.g. concept ids defaulting to 0 = no-map).
- ``view_schema`` (optional): schema for materialized views (default
  ``omop``).
- ``materialize`` (optional): extra single views to materialize as
  join targets WITHOUT a composed table (e.g. the flattened
  conceptmap). Entries map join-target view name -> VD stem.
- ``sql_queries`` (optional): table -> SQLQuery stem under
  ``<manifest dir>/sqlqueries/``. Each SQLQuery (a FHIR ``Library`` of
  type sql-query) becomes the table's view; its body is executed after
  every view it references. This is the spec-native way to join, union
  and key a table — ViewDefinition ``joins`` is a fhir4ds extension.

Spec grounding: SQLView-notes — "each referenced result acts as a
virtual table for the referencing query"; "The executing engine may
materialise the view's result or inline it; either approach conforms
to this specification."
"""

import base64
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .errors import ParseError
from .parser import parse_view_definition
from .generator import SQLGenerator
from .types import ViewDefinition
from .utils import quote_sql_identifier as _q

_HASH_MASK = "9223372036854775807"
_SQLQUERY_DIR = "sqlqueries"


def _qualified(schema: str, name: str) -> str:
    """Quoted ``<schema>.<name>`` reference (AMUX-152 #27 doctrine)."""
    return f"{_q(schema)}.{_q(name)}"


def _read_text_file(path: Path, *, what: str) -> str:
    """Read a file's text, naming it in a typed ``ParseError`` when it cannot be read."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ParseError(f"{what} {str(path)!r} could not be read: {exc}") from exc


def _read_json_file(path: Path, *, what: str) -> object:
    """Read a JSON file, naming it in a typed ``ParseError`` when it cannot be.

    The composition/manifest route resolves each stem to ``<stem>.json`` (and
    each SQLQuery stem to ``sqlqueries/<stem>.json``). Before this helper a
    missing or unparseable file leaked ``FileNotFoundError`` /
    ``json.JSONDecodeError`` out of ``run_sql`` — outside the error family its
    docstring promises, and inconsistent with the sibling faults on the same
    route (a stem that is not a ViewDefinition was already a typed
    ``ParseError``) (v0.0.28 QA-12-002).
    """
    text = _read_text_file(path, what=what)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"{what} {str(path)!r} is not valid JSON: {exc}") from exc


def _load_view_definition_file(vd_path: Path) -> ViewDefinition:
    """Parse one ViewDefinition file, with the file named in every refusal.

    The TEXT goes to the parser (not a decoded value), so every fault — a JSON
    syntax error, a document that is not a JSON object, a ViewDefinition
    constraint — is the parser's own typed ``ParseError``, re-raised with the
    file it came from (v0.0.28 QA-12-002).
    """
    path = Path(vd_path)
    text = _read_text_file(path, what="ViewDefinition file")
    try:
        return parse_view_definition(text)
    except ParseError as exc:
        raise ParseError(f"ViewDefinition file {str(path)!r}: {exc}") from exc


def _library_sql(path: Path) -> str:
    """Decode a SQLQuery Library resource's ``application/sql`` content."""
    library = _read_json_file(path, what="SQLQuery Library file")
    if not isinstance(library, dict):
        raise ParseError(
            f"SQLQuery Library file {str(path)!r} must hold a JSON object (a Library resource)"
        )
    for content in library.get("content", []):
        if str(content.get("contentType", "")).startswith("application/sql"):
            return base64.b64decode(content["data"]).decode("utf-8")
    raise ValueError(f"{path.name}: Library carries no application/sql content")


def sql_without_literals(sql: str) -> str:
    """``sql`` with string literals and comments blanked (same length, newlines kept).

    A lexical pass only: single-quoted strings (``''`` escapes an inner quote),
    PostgreSQL dollar-quoted strings (``$$...$$``, ``$tag$...$tag$``), ``--`` line
    comments and ``/* */`` block comments become spaces; double-quoted
    identifiers are kept verbatim (``""`` inside one is an escaped quote, not the
    end of the name). Relation scans run on the result so that a table name
    inside a string or a comment is never taken for a reference (PR121-R05).
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        tag = _DOLLAR_TAG.match(sql, i) if ch == "$" else None
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("".join("\n" if c == "\n" else " " for c in sql[i:j]))
            i = j
        elif ch == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if sql.startswith("''", j):
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            else:
                j = n
            out.append(" " * (j - i))
            i = j
        elif tag is not None:
            closing = sql.find(tag.group(0), tag.end())
            j = n if closing < 0 else closing + len(tag.group(0))
            out.append("".join("\n" if c == "\n" else " " for c in sql[i:j]))
            i = j
        elif ch == '"':
            j = i + 1
            while j < n:
                if sql.startswith('""', j):
                    j += 2
                    continue
                if sql[j] == '"':
                    j += 1
                    break
                j += 1
            else:
                j = n
            out.append(sql[i:j])
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


#: The opening delimiter of a dollar-quoted string: ``$$`` or ``$tag$``.
_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _referenced_views(sql: str, schema: str, known: Sequence[str]) -> set:
    """Tables this SQL reads from ``<schema>.<name>``, limited to `known`.

    Unquoted identifiers match case-insensitively (DuckDB folds them); quoted
    ones must match exactly. Strings and comments are ignored. The result holds
    the canonical names from `known`.
    """
    text = sql_without_literals(sql)
    by_lower = {name.lower(): name for name in known}
    refs: set = set()
    pattern = re.compile(
        r'(?:(?<!["A-Za-z0-9_])"({s})"|(?<!["A-Za-z0-9_])({s}))\s*\.\s*(?:"([A-Za-z_][A-Za-z0-9_]*)"|([A-Za-z_][A-Za-z0-9_]*))'.format(
            s=re.escape(schema)
        ),
        re.IGNORECASE,
    )
    for qs, us, qt, ut in pattern.findall(text):
        if qs and qs != schema:
            continue  # a quoted schema is case-sensitive
        if qt:
            if qt in set(known):
                refs.add(qt)
        else:
            canonical = by_lower.get(ut.lower())
            if canonical is not None:
                refs.add(canonical)
    return refs


def referenced_tables(sql: str, schema: str, known: Sequence[str]) -> set:
    """Public form of :func:`_referenced_views`: the ``<schema>.<name>`` tables a
    SQL body reads, limited to ``known``. Renderers that keep SQL verbatim (the dbt
    project template) declare dependencies from this, the same source the runner
    orders SQLQuery tables by."""
    return _referenced_views(sql, schema, known)


def reads_relation(sql: str, schema: str, table: str, *, qualified_only: bool = False) -> bool:
    """Whether ``sql`` reads ``schema.table``: by its qualified name, or — unless
    ``qualified_only`` — by the bare table name (the default-schema spelling)."""
    text = sql_without_literals(sql)

    # The unquoted spelling may start the text (offset 0), so "not part of a
    # longer identifier" is a lookbehind OR the start of the text.
    def part(name: str) -> str:
        return (
            f'(?:"{re.escape(name)}"|(?:^|(?<=[^"A-Za-z0-9_])){re.escape(name)}(?![A-Za-z0-9_]))'
        )

    qualified = re.search(part(schema) + r"\s*\.\s*" + part(table), text, re.IGNORECASE) is not None
    if qualified or qualified_only:
        return qualified
    bare = re.compile(
        r'(?:(?<![."A-Za-z0-9_])|^)(?:"' + re.escape(table) + r'"|' + re.escape(table) + r")(?![A-Za-z0-9_])",
        re.IGNORECASE,
    )
    for match in bare.finditer(text):
        # ``AS resources`` names an alias (a column label), not a relation.
        if re.search(r"\bAS\s+$", text[: match.start()], re.IGNORECASE):
            continue
        return True
    return False


def _order_sql_queries(entries: Dict[str, str], sql_dir: Path, schema: str,
                       materialized: Sequence[str]) -> List[str]:
    """Topologically order SQLQuery tables after the views they read.

    Dependencies come from the SQL text itself (``<schema>.<table>``
    references), so a SQLQuery may build on another SQLQuery or on any
    materialized view. Cycles and unknown tables are typed errors.
    """
    sql_by_table = {
        table: _library_sql(sql_dir / f"{stem}.json")
        for table, stem in entries.items()
    }
    known = set(materialized) | set(sql_by_table)
    pending = dict(sql_by_table)
    ordered: List[str] = []
    done = set(materialized)
    while pending:
        progressed = False
        for table, sql in list(pending.items()):
            deps = _referenced_views(sql, schema, known)
            if deps <= done:
                ordered.append(table)
                done.add(table)
                del pending[table]
                progressed = True
        if not progressed:
            raise ValueError(
                "SQLQuery composition cycle or unresolved reference: "
                f"{sorted(pending)}"
            )
    return ordered


def load_manifest(manifest_path: Path) -> dict:
    """Load and structurally validate a composition manifest."""
    manifest = _read_json_file(Path(manifest_path), what="composition manifest")
    if not isinstance(manifest, dict):
        raise ParseError(
            f"composition manifest {str(manifest_path)!r} must hold a JSON object"
        )
    for key in ("views",):
        if key not in manifest:
            raise ValueError(f"Manifest missing required key '{key}'")
    if "unions" not in manifest:
        manifest["unions"] = {}
    if "projections" not in manifest:
        manifest["projections"] = {}
    return manifest


def generate_view_sql(vd_path: Path, source_table: str, view_schema: str = "omop") -> str:
    """Parse + generate one ViewDefinition against the staged table.

    ``view_schema`` aligns the generator's Join.view table resolution with
    the runner's materialization schema.
    """
    vd = _load_view_definition_file(Path(vd_path))
    gen = SQLGenerator(source_table=source_table)
    gen.view_schema = view_schema
    return gen.generate(vd)


def materialize_views(
    con,
    vd_dir: Path,
    stems: List[str],
    source_table: str,
    schema: str = "omop",
    table_name: Optional[str] = None,
) -> Dict[str, str]:
    """Materialize ViewDefinitions as views; return stem -> view name.

    Each stem's generated SQL becomes ``<schema>.<table_name or stem>``
    (stems normalized: '-'/'.json' -> '_'). Views are CREATE OR REPLACE.
    """
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(schema)}")
    created: Dict[str, str] = {}
    for stem in stems:
        sql = generate_view_sql(vd_dir / f"{stem}.json", source_table, view_schema=schema)
        name = (table_name or stem).replace("-view", "").replace("-", "_").replace(".", "_")
        ref = _qualified(schema, name)
        con.execute(f"CREATE OR REPLACE VIEW {ref} AS\n{sql}")
        created[stem] = ref
    return created


def compose_union(
    con,
    child_tables: List[str],
    target: str,
    schema: str = "omop",
) -> str:
    """Create the table-level UNION ALL view over materialized children.

    ``child_tables`` are BARE view names materialized in ``schema``
    (AMUX-152 #27: names are quoted here, never interpolated raw; pass
    names, not pre-quoted references).
    """
    refs = [_qualified(schema, c) for c in child_tables]
    union_sql = "\nUNION ALL\n".join(f"SELECT * FROM {t}" for t in refs)
    ref = _qualified(schema, target)
    con.execute(f"CREATE OR REPLACE VIEW {ref} AS\n{union_sql}")
    return ref


def _result_columns(con, sql: str) -> List[str]:
    return [d[0] for d in con.execute(f"SELECT * FROM ({sql}) LIMIT 0").description]


def _projection_sql(
    select_sql: str,
    columns: List[str],
    hash_keys: Optional[List[str]] = None,
    defaults: Optional[Dict[str, int]] = None,
) -> str:
    """Pure projection wrapper (no connection needed)."""
    hash_keys = set(hash_keys or [])
    defaults = defaults or {}
    exprs = []
    for col in columns:
        ref = _q(col)
        if col in hash_keys:
            exprs.append(f"CAST(hash({ref}) & {_HASH_MASK} AS BIGINT) AS {ref}")
        elif col in defaults:
            # AMUX-152 #27: defaults are literal ints — coerce, never
            # interpolate caller text raw.
            exprs.append(
                f"CAST(COALESCE(TRY_CAST({ref} AS BIGINT), "
                f"{int(defaults[col])}) AS BIGINT) AS {ref}"
            )
        else:
            exprs.append(ref)
    return f"SELECT {', '.join(exprs)} FROM (\n{select_sql}\n)"


def apply_projections(
    con,
    select_sql: str,
    columns: List[str],
    hash_keys: Optional[List[str]] = None,
    defaults: Optional[Dict[str, int]] = None,
) -> str:
    """Return the projection-wrapped SQL over a composed select.

    ``hash_keys`` columns become ``CAST(hash(col) & MASK AS BIGINT)``;
    ``defaults`` columns become ``CAST(COALESCE(TRY_CAST(col AS BIGINT),
    default) AS BIGINT)``. Column order is preserved. ``con`` is accepted
    for API stability; the wrapping itself is pure.
    """
    return _projection_sql(select_sql, columns, hash_keys=hash_keys, defaults=defaults)


def infer_view_dependencies(vd_dir: Path, stems: List[str]) -> Dict[str, List[str]]:
    """Scan each VD's Join.view targets and map stem -> target view names.

    A view-target join references another ViewDefinition by its VD ``name``
    (not the file stem); the mapping needs the VD files themselves. Returns
    {stem: [target VD names]} for every stem that HAS view joins.
    """
    deps: Dict[str, List[str]] = {}
    for stem in stems:
        vd = _load_view_definition_file(vd_dir / f"{stem}.json")
        targets = [j.view for j in vd.joins if j.view]
        if targets:
            deps[stem] = targets
    return deps


def resolve_materialization_order(
    vd_dir: Path,
    stems: List[str],
) -> tuple:
    """Topologically order (join-target VDs first, then their consumers).

    Returns (ordered_stems, name_to_stem) where name_to_stem maps each VD's
    ``name`` to its file stem. Raises ValueError on dependency cycles or a
    view-target reference that no library VD provides (typed errors per the
    dependency-inference directive).
    """
    vd_names: Dict[str, str] = {}
    for stem in stems:
        vd = _load_view_definition_file(vd_dir / f"{stem}.json")
        # VD name is 0..1 per the published StructureDefinition: a nameless
        # VD identifies by its stem (it cannot be a join.target by name);
        # duplicate DECLARED names are an ambiguous join resolution.
        key = vd.name or stem
        if vd.name is not None and vd.name in vd_names:
            raise ValueError(
                f"Duplicate ViewDefinition name {vd.name!r} (from "
                f"{vd_names[vd.name]!r} and {stem!r}); join.view targets "
                "resolve by ViewDefinition name and must be unambiguous"
            )
        vd_names[key] = stem
    deps = infer_view_dependencies(vd_dir, stems)

    # Topological sort (Kahn); edges: target-stem -> consumer-stem.
    consumers: Dict[str, set] = {s: set() for s in stems}
    indegree: Dict[str, int] = {s: 0 for s in stems}
    for stem, targets in deps.items():
        for t in targets:
            if t not in vd_names:
                raise ValueError(
                    f"Join.view target {t!r} (referenced by {stem!r}) is not "
                    "provided by any ViewDefinition in the manifest library"
                )
            provider = vd_names[t]
            if provider not in consumers:
                continue
            if stem not in consumers[provider]:
                consumers[provider].add(stem)
                indegree[stem] += 1

    ready = sorted([s for s in stems if indegree[s] == 0])
    ordered: List[str] = []
    while ready:
        s = ready.pop(0)
        ordered.append(s)
        for c in sorted(consumers[s]):
            indegree[c] -= 1
            if indegree[c] == 0:
                ready.append(c)
                ready.sort()
    if len(ordered) != len(stems):
        stuck = sorted(s for s in stems if s not in ordered)
        raise ValueError(
            f"View dependency cycle detected among: {stuck}"
        )
    return ordered, vd_names


def _stem_table_name(stem: str) -> str:
    """Normalized table name for a single-view stem (person-view -> person)."""
    return stem.replace("-view", "").replace("-", "_").replace(".", "_")


def _union_child_name(table: str, stem: str) -> str:
    """Child view name under a union family (drug_exposure__medication_request)."""
    suffix = stem.replace("-view", "").replace("-", "_")
    family = table.replace("_", "-") + "-"
    if stem.startswith(family):
        suffix = stem[len(family):].replace("-view", "").replace("-", "_")
    return f"{table}__{suffix}"


def build_composition_plan(manifest_path: Path) -> dict:
    """Pure planner: ordered DDL steps for a composition manifest.

    Step shapes:
      {"type": "view", "role": "join_target"|"union_child"|"single"|"override",
       "name": <view name>, "table_sql": '<schema>."<name>"', "stem": <stem>,
       "projection": {hash_keys, defaults} | None}
      {"type": "union", "role": "union", "table": <table>,
       "table_sql": '<schema>."<table>"', "children": [child view names],
       "projection": {...} | None}

    Ordering: join targets (dependency order) -> manifest overrides ->
    per union (children then the union view) -> remaining single views.
    One stem maps to exactly one role.
    """
    manifest = load_manifest(manifest_path)
    vd_dir = Path(manifest_path).parent
    schema = manifest.get("view_schema", "omop")
    projections = manifest.get("projections", {})
    all_stems = list(manifest.get("views", {}).keys())
    ordered, vd_names = resolve_materialization_order(vd_dir, all_stems)
    name_by_stem = {stem: name for name, stem in vd_names.items()}

    deps = infer_view_dependencies(vd_dir, all_stems)
    joined_names = set()
    for targets in deps.values():
        joined_names.update(targets)
    union_stems = {s for stems in manifest.get("unions", {}).values() for s in stems}

    steps: List[dict] = []
    seen_stems = set()

    def _view_step(role, name, stem, projection=None):
        return {
            "type": "view",
            "role": role,
            "name": name,
            "table_sql": _qualified(schema, name),
            "stem": stem,
            "projection": projection,
        }

    # 1. Join-target VDs first (dependency order), under their VD name.
    for stem in ordered:
        if stem not in all_stems:
            continue
        vd_name = name_by_stem[stem]
        if vd_name in joined_names and stem not in union_stems:
            steps.append(_view_step("join_target", vd_name, stem))
            seen_stems.add(stem)

    # 2. Manifest overrides (eager materialization under a custom name).
    for view_name, stem in manifest.get("materialize", {}).items():
        steps.append(_view_step("override", view_name, stem))
        seen_stems.add(stem)

    # 3. Union families: child views, then the union + projections.
    for table, stems in manifest.get("unions", {}).items():
        children = []
        for stem in stems:
            child = _union_child_name(table, stem)
            steps.append(_view_step("union_child", child, stem))
            seen_stems.add(stem)
            children.append(child)
        steps.append({
            "type": "union",
            "role": "union",
            "table": table,
            "table_sql": _qualified(schema, table),
            "children": children,
            "projection": projections.get(table) or None,
        })

    # 4. Remaining single-table views (with projections when declared).
    for stem in ordered:
        if stem in union_stems or stem not in all_stems or stem in seen_stems:
            continue
        vd_name = name_by_stem[stem]
        if vd_name in joined_names:
            continue  # already materialized as a join target
        table = _stem_table_name(stem)
        steps.append(_view_step("single", table, stem, projections.get(table) or None))

    # 5. SQLQuery tables (spec-native join/union/keying), after the views
    #    they read. Their SQL is the artifact; no generated SQL is wrapped
    #    around them unless the manifest still declares a projection.
    sql_entries = manifest.get("sql_queries", {})
    if sql_entries:
        materialized = [step["name"] for step in steps if step["type"] == "view"]
        materialized += [step["table"] for step in steps if step["type"] == "union"]
        materialized += [
            child
            for step in steps if step["type"] == "union"
            for child in step["children"]
        ]
        ordered_sql = _order_sql_queries(
            sql_entries, vd_dir / _SQLQUERY_DIR, schema, materialized
        )
        for table in ordered_sql:
            stem = sql_entries[table]
            steps.append({
                "type": "sqlquery",
                "role": "table",
                "table": table,
                "table_sql": _qualified(schema, table),
                "stem": stem,
                # Embed the decoded SQL so downstream renderers (which have
                # no vd_dir) can emit the CREATE in pipeline order.
                "sql": _library_sql(vd_dir / _SQLQUERY_DIR / f"{stem}.json"),
                "projection": projections.get(table) or None,
            })

    # 6. Output-table uniqueness (QA-D5E-001, v0.0.26 D5 EXPLORER): the
    # stem/table-name normalizations above can map DISTINCT manifest keys
    # onto one output table (e.g. stems 'a-b-view' vs 'a.b-view' both ->
    # 'a_b'; a single stem 'fam-view' vs union table 'fam'; a SQLQuery
    # table vs a view). Without this check run_composition silently
    # last-wins (CREATE OR REPLACE shadows an earlier step) or builds a
    # self-referential view for the SQLQuery case.
    seen_tables: Dict[str, str] = {}
    for step in steps:
        owner = step.get("stem") or step.get("table")
        kind = step["type"]
        prior = seen_tables.get(step["table_sql"])
        if prior is not None:
            raise ValueError(
                f"Composition steps {prior!r} and {owner!r} both write output "
                f"table {step['table_sql']}; manifest stems/unions/"
                "sql_queries must normalize to unique output table names"
                f" ({kind} step)"
            )
        seen_tables[step["table_sql"]] = owner

    return {"schema": schema, "steps": steps}


def render_view_sqls(plan: dict, vd_dir: Path, source_table: str) -> List[dict]:
    """Generate SQL text for every 'view' step (dependency order, no execution).

    Returns [{"name", "table_sql", "stem", "sql"}] — the caller is expected
    to execute each as a plain CREATE OR REPLACE VIEW (introspection-ready),
    then call ``render_composition_ddl`` for the remaining composed steps.

    SQLQuery steps are NOT included: their CREATE statements depend on
    union/projection tables that only exist after ``render_composition_ddl``
    output has been executed, so they are emitted by that function (at the
    end, in dependency order) instead.
    """
    schema = plan["schema"]
    out = []
    for step in plan["steps"]:
        if step["type"] != "view":
            continue
        sql = generate_view_sql(Path(vd_dir) / f'{step["stem"]}.json', source_table, view_schema=schema)
        out.append({
            "name": step["name"],
            "table_sql": step["table_sql"],
            "stem": step["stem"],
            "sql": sql,
        })
    return out


def render_composition_ddl(
    plan: dict,
    columns_by_view: Dict[str, List[str]],
    sql_by_view: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Pure: remaining DDL after plain view-step CREATEs have been executed.

    Emits, in order:
      - projected view steps (wrapping ``SELECT * FROM <view>`` with the
        manifest projection rules),
      - union steps (UNION ALL over the child views, then projections).
    Plain view steps without projections are assumed already created and
    are NOT re-emitted.
    """
    schema = plan["schema"]
    stmts: List[str] = []
    sqlquery_stmts: List[str] = []
    for step in plan["steps"]:
        if step["type"] == "view":
            proj = step.get("projection")
            if not proj:
                continue
            cols = columns_by_view.get(step["name"])
            if cols is None:
                raise ValueError(f"missing columns for view {step['name']!r}")
            # Wrap the ORIGINAL generated SQL: wrapping "SELECT * FROM
            # <same view>" would be a self-referential CREATE OR REPLACE.
            base_sql = (sql_by_view or {}).get(step["name"])
            if base_sql is None:
                raise ValueError(
                    f"missing base SQL for projected view {step['name']!r}"
                )
            wrapped = _projection_sql(
                base_sql,
                cols,
                hash_keys=proj.get("hash_keys"),
                defaults=proj.get("defaults"),
            )
            stmts.append(f'CREATE OR REPLACE VIEW {step["table_sql"]} AS\n{wrapped}')
            continue
        if step["type"] == "sqlquery":
            if step.get("projection"):
                # One mechanism per table: a SQLQuery owns its own shaping
                # (join, union, key). Declaring a projection here would hash
                # or default columns twice.
                raise ValueError(
                    f"SQLQuery table {step['table']!r} also declares a "
                    "projection; shape it inside the SQLQuery body instead"
                )
            # Emitted AFTER unions/projections: a SQLQuery may read a
            # union-family or projected table that only exists once the
            # statements above have been executed (exec-path parity).
            sql = step.get("sql")
            if sql is None:
                raise ValueError(
                    f"missing SQL for SQLQuery table {step['table']!r}; "
                    "build the plan with build_composition_plan"
                )
            sqlquery_stmts.append(
                f'CREATE OR REPLACE VIEW {step["table_sql"]} AS\n{sql}'
            )
            continue
        # union step
        children = [_qualified(schema, c) for c in step["children"]]
        first_cols = columns_by_view.get(step["children"][0])
        if first_cols is None:
            raise ValueError(f"missing columns for union child {step['children'][0]!r}")
        union_select = "\nUNION ALL\n".join(f"SELECT * FROM {t}" for t in children)
        proj = step.get("projection")
        if proj:
            union_select = _projection_sql(
                union_select,
                first_cols,
                hash_keys=proj.get("hash_keys"),
                defaults=proj.get("defaults"),
            )
        stmts.append(f'CREATE OR REPLACE VIEW {step["table_sql"]} AS\n{union_select}')
    return stmts + sqlquery_stmts


def run_composition(con, manifest_path: Path, source_table: str) -> Dict[str, str]:
    """Execute a full composition manifest; return table -> view name.

    Materialization ordering is INFERRED (dependency-inference directive):
    each VD's Join.view targets are resolved to their source VDs and
    materialized in topological order (join targets first; cycles and
    unknown targets are typed errors). The manifest's ``materialize`` map
    is an override/hint only (eager materialization under a custom name,
    e.g. a view nothing joins yet) — correctness never depends on it.

    Steps come from ``build_composition_plan`` (the same plan the
    text-only renderers use for browser-side derivation).
    """
    plan = build_composition_plan(manifest_path)
    vd_dir = Path(manifest_path).parent
    schema = plan["schema"]
    created: Dict[str, str] = {}
    join_targets: Dict[str, str] = {}

    con.execute(f"CREATE SCHEMA IF NOT EXISTS {_q(schema)}")
    for step in plan["steps"]:
        if step["type"] == "sqlquery":
            if step.get("projection"):
                raise ValueError(
                    f"SQLQuery table {step['table']!r} also declares a projection; "
                    "shape it inside the SQLQuery body instead"
                )
            con.execute(f'CREATE OR REPLACE VIEW {step["table_sql"]} AS\n{step["sql"]}')
            created[step["table"]] = step["table_sql"]
            continue

        if step["type"] == "view":
            sql = generate_view_sql(
                vd_dir / f'{step["stem"]}.json', source_table, view_schema=schema
            )
            proj = step.get("projection")
            if proj:
                cols = _result_columns(con, sql)
                sql = _projection_sql(
                    sql, cols,
                    hash_keys=proj.get("hash_keys"),
                    defaults=proj.get("defaults"),
                )
            con.execute(f'CREATE OR REPLACE VIEW {step["table_sql"]} AS\n{sql}')
            if step["role"] in ("join_target", "override"):
                join_targets[step["name"]] = step["table_sql"]
            elif step["role"] == "single":
                created[step["name"]] = step["table_sql"]
            continue

        # union step
        child_tables = [_qualified(schema, c) for c in step["children"]]
        first_cols = _result_columns(con, f"SELECT * FROM {child_tables[0]}")
        for t in child_tables[1:]:
            cols = _result_columns(con, f"SELECT * FROM {t}")
            if cols != first_cols:
                raise ValueError(
                    f"Union '{step['table']}' child column mismatch: {t} has {cols}, "
                    f"expected {first_cols}"
                )
        union_select = "\nUNION ALL\n".join(f"SELECT * FROM {t}" for t in child_tables)
        proj = step.get("projection")
        if proj:
            union_select = _projection_sql(
                union_select, first_cols,
                hash_keys=proj.get("hash_keys"),
                defaults=proj.get("defaults"),
            )
        con.execute(f'CREATE OR REPLACE VIEW {step["table_sql"]} AS\n{union_select}')
        created[step["table"]] = step["table_sql"]

    created["__join_targets__"] = join_targets  # reserved: not a table
    return created


class _RecordingExecutor:
    """DuckDB stand-in that records every statement instead of executing.

    ``_result_columns`` introspection still needs a real connection; the
    worker passes a Pyodide-side duckdb connection for that while DDL is
    captured for remote (DuckDB-WASM) replay.
    """

    def __init__(self, con):
        self._con = con
        self.statements: list = []

    def execute(self, sql, *args):
        self.statements.append(sql)
        return self._con.execute(sql, *args)


def composition_ddl(con, manifest_path: Path, source_table: str) -> list:
    """Run the composition while recording every DDL statement executed.

    Returns the statement list (CREATE SCHEMA / CREATE VIEW, in dependency
    order) suitable for replay on another connection — e.g. the Viewing
    Room worker replays them on DuckDB-WASM before running a SQLQuery
    Library over the composed views.
    """
    recorder = _RecordingExecutor(con)
    run_composition(recorder, manifest_path, source_table)
    return [s for s in recorder.statements if s.lstrip().upper().startswith("CREATE")]


__all__ = [
    "load_manifest", "generate_view_sql", "materialize_views",
    "compose_union", "apply_projections", "run_composition", "composition_ddl",
    "build_composition_plan", "render_view_sqls", "render_composition_ddl",
]
