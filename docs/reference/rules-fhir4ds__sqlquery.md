# Rules — SQLQuery

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/sqlquery/AGENTS.md`. Each entry keeps its id
(`SQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SQ002 | Architecture | fhir4ds/sqlquery/AGENTS.md |
| SQ005 | Extension Disclosure | fhir4ds/sqlquery/AGENTS.md |
| SQ010 | Single dispatch + lint (AMUX-35, 2026-11-06) | fhir4ds/sqlquery/AGENTS.md |
| SQ011 | Planning without a connection (2026-12-01) | fhir4ds/sqlquery/AGENTS.md |
| SQ012 | Per-block planning for cached generation (2026-12-01, FEATURE_SQLQUERY_COMPOSITION_BROWSER) | fhir4ds/sqlquery/AGENTS.md |
| SQ014 | v0.0.28 remediation (2026-12-06) — parameter, label and body contracts | fhir4ds/sqlquery/AGENTS.md |

<a id="SQ002"></a>

## Architecture

- One-way dependency: `fhir4ds/sqlquery/` may import from
  `fhir4ds/viewdef/`, but `fhir4ds/viewdef/` MUST NOT import from
  `fhir4ds/sqlquery/`. Verified by
  `grep -rE "import\s+(fhir4ds\.)?sqlquery" fhir4ds/viewdef/` returning
  nothing. (Invariant I-1 from FEATURE_SQL_ON_FHIR_V2_SPEC_COMPLIANCE.md.)
- The runner's materialization step calls
  `viewdef.SQLGenerator().generate(vd)` to translate a ViewDefinition
  into the body of a DuckDB `CREATE OR REPLACE VIEW "<label>" AS <sql>`
  statement. The view name is the `relatedArtifact.label` (validated
  against sql-name, quoted via `viewdef.utils.quote_identifier`).
- Parameter binding uses DuckDB prepared statements with FHIR-type →
  DuckDB-type coercion via `viewdef.types.fhir_type_to_duckdb`. The
  coercion registry is the dict `_FHIR_TYPE_TO_DUCKDB` in
  `viewdef/types.py`. No string interpolation anywhere on the
  parameter path (Invariant I-3).


<a id="SQ005"></a>

## Extension Disclosure

The `joins` extension on ViewDefinition is documented separately at
`fhir4ds/viewdef/AGENTS.md` and `fhir4ds-private/docs/joins-extension.md`.
SQLQuery is the spec's intended mechanism for cross-resource work
where joins appear as raw SQL `JOIN` keywords inside `content[].data`.

### HISTORIAN launch discoveries (2026-08-24)

- Round-trip fidelity now requires per-entry `extra_fields` bags
  (SQLContent/SQLRelatedArtifact/SQLParameter) plus verbatim `meta` /
  `type_concept` on `_SQLLibraryBase`; `to_dict` appends the profile
  canonical only when no recognized declaration is present — never rewrite
  a declared official canonical. Known-but-unmodeled FHIR keys
  (description, publisher, extension, ...) flow through the top-level
  extra_fields bag (`_MODELED_LIBRARY_KEYS` is the exclusion set).
- Parse-time enforcement added: `Library.status` 1..1 (base Resource),
  `parameter.type` validated against the FHIR type set, `type.coding.system` when
  present must be LibraryTypesCodes. All raise typed `SQLQueryParseError`.
- AMENDED (v0.0.28 QA-11-002): `parameter.type` is bound to **FHIRTypes** ("a
  FHIR type, including resources and data types"), so the parser accepts every
  type of the R4 model (`viewdef.metadata.KNOWN_FHIR_TYPE_NAMES`, read from the
  generated `fhirpath/models/r4/type2Parent.json`) — `Quantity`, `Coding`,
  `Reference`, `Patient` included. Whether the RUNTIME can bind a type is a
  separate question answered at bind time: `fhir_type_to_duckdb` covers the 22
  primitives (+ `decimal` → `DECIMAL(38,8)`), and anything else is a typed
  `SQLQueryTypeError` naming the parameter and its declared type — never a
  silent pass-through. A conformant shared Library must be PARSEABLE even when
  this engine cannot execute it.
- Fragile spot: fixtures that omit `status` now fail fast; keep
  `status: "active"` in all Library test fixtures.

### Parse-contract discoveries (v0.0.28 it13 remediation, SOF-SQ-02)

- The `sql-text` extension (`content.extension`, "plain-text SQL for
  readability") is matched by its last path SEGMENT, folded: `sql-text` is the
  spec spelling (`…/StructureDefinition/sql-text`), `sqlText` stays accepted for
  documents authored against the pre-fix camelCase habit. Matching the raw URL
  with `endswith("sqlText")` was the defect (QA-11-001): `SQLContent.sql_text`
  was `None` for every conformant Library. New spelling → add it to
  `parser.SQL_TEXT_EXTENSION_SEGMENTS`.
- `parse_library(str)` validates the DECODED JSON SHAPE before reading
  `resourceType` (`'[]'`/`'null'`/`'42'` were a bare `AttributeError`; it is now
  a `SQLQueryParseError` naming the shape, agreeing with
  `viewdef.parse_view_definition`) — QA-12-001, the same rule 0.0.7 Domain 8
  made for `FHIRDataLoader`.
- The parsed Library OWNS its nested values: `meta`, `type_concept` and every
  `extra_fields` value (top level, `content`, `relatedArtifact`, `parameter`)
  are deep-copied at the boundary. Storing the caller's objects by reference
  meant a post-parse mutation (or a second parse of one dict) changed a parsed
  Library and `to_dict()` wrote through into the caller's input — QA-12-003.
  New fields that hold dicts/lists must copy the same way.
- Base-Resource bindings are enforced at parse: `Library.url` is a `uri` (0..1:
  a string with no whitespace; absent is legal) and `Library.status` is
  required-bound to PublicationStatus (`draft|active|retired|unknown`) —
  QA-12-004 / QA-11-005.
- OPEN (carded): `type.coding.system` is `1..1 Fixed Value` but an absent system
  is still tolerated — the engine's OWN `to_dict` fallback
  (`types.py:_SQLLibraryBase`) emits `{"coding": [{"code": <type>}]}` without a
  system, and ~12 in-tree fixtures do too, so enforcing it needs the serializer
  and those fixtures changed together (QA-11-006).
- The manifest/composition route reads every file through
  `viewdef.runner._read_text_file` / `_read_json_file` /
  `_load_view_definition_file`: a missing or unparseable view stem is a typed
  `viewdef.ParseError` naming the file, not a raw `FileNotFoundError` /
  `JSONDecodeError` leaking out of `run_sql` (QA-12-002).

### EXPLORER launch discoveries (2026-08-24)

- Adversarial volume/edge battery (100-entry content arrays, 50
  relatedArtifacts, 64 parameters, base64 edge forms, malformed JSON
  shapes, 3-generation mutation-stable round-trips, e2e runner): zero
  actionable defects; all rejection paths typed with per-entry index
  context and first-bad-entry precedence.
- INTENDED (do not "fix"): strict base64 rejects URL-safe alphabet,
  embedded whitespace/newlines, and padding variants; `type.coding`
  with the expected code pinned to a foreign system is rejected even
  when a later coding is valid; SQLView tolerates `parameter: []`
  (0..0 counts elements, not the JSON key).
- Spec-legal behaviors confirmed: duplicate parameter names, relatedArtifact
  label colliding with a parameter name, `resource` values like
  `http://vd|1.0.0#x` (kept verbatim), BOM'd unicode SQL round-trips
  byte-exact, 1MB SQL bodies parse.
- Deferred (QA-003): runner `select_best_content` is exact-match on
  `application/sql` / `application/sql;dialect=duckdb`, so
  `application/sql;charset=utf-8` passes the parse-side
  sql-must-be-sql-expressions invariant but raises
  `UnsupportedDialectError` at execution. Parse side is spec-correct;
  charset tolerance would be an optional runner enhancement.
- e2e reminder: runner-generated ViewDefinition SQL needs
  `register_fhirpath(con)` (or `fhir4ds.connect()`) on the caller's
  connection, else DuckDB CatalogException on `fhirpath()`.


<a id="SQ010"></a>

## Single dispatch + lint (AMUX-35, 2026-11-06)

- `fhir4ds.sqlquery.run_sql(con, artifact, ...)` (also exported top-level
  as `fhir4ds.run_sql`) is the ONE analytics-layer entry point: routes
  SQLQuery/SQLView (instance/dict/JSON string/JSON path) → SQLQueryRunner,
  exported FHIR Bundles (`resourceType == "Bundle"`, dict/JSON string/JSON
  path — FHIR4-136 / plan P8 37) → unique entry `SQLQuery` Library resolved
  over all Bundle entries (`url` / `url|version`, then `id`, then `fullUrl`,
  falling back to caller `resolver`; indexing the entry itself preserves
  self/root cycle detection and catches duplicate entry canonicals) or a
  single-ViewDefinition Bundle → `_run_view_definition` (accepts both flat
  browser exports from `composeNodeBundle` and standard FHIR R4
  `entry[].resource` wrappers; 0/2+ candidate entries or malformed entries /
  `fullUrl` raise `SQLDispatchError` naming the offending `entry[i]`,
  missing/ambiguous dependency canonicals raise `SQLQueryMaterializationError`;
  JSON decoding uses `parse_float=Decimal` and translates `RecursionError` to
  `SQLDispatchError`), ViewDefinition (instance/dict/JSON string/path) → generate+execute, composition manifest PATH →
  `viewdef.runner.run_composition`. Manifest dicts are rejected typed
  (stems resolve relative to the manifest dir — a path is required).
- `lint.py::lint_sql_body` statically flags common non-DuckDB dialect
  constructs (T-SQL/MySQL/Oracle/Postgres) in `content[].data` bodies;
  `run_sql(lint=True)` logs findings at WARNING before execution. Zero
  false positives on valid DuckDB is the bar — every pattern must match
  syntax DuckDB rejects or misreads; do not add "style" rules here.


<a id="SQ011"></a>

## Planning without a connection (2026-12-01)

- `SQLQueryRunner.plan(library)` and `plan_sqlquery(library, dependencies, source_table=…)`
  are the connection-free half of `execute`: parse, resolve `relatedArtifact`s in
  declaration order, cycle-check, and render each dependency as a `CREATE OR REPLACE VIEW`.
  They exist so an engine that is not the runner's connection (DuckDB-WASM in a browser
  worker) can apply `plan.ddl` and run `plan.sql` itself. `SQLQueryRunner(None, …)` is
  valid for planning only.
- `_iter_views` is a GENERATOR and `execute` consumes it lazily on purpose: view N is
  created before view N+1 is resolved, exactly as before the split. Materialising the
  whole plan first would change which views survive a mid-chain failure. Do not "simplify"
  it to a list.
- Parameters are NOT part of a plan (binding casts temporal values through the
  connection); `plan_sqlquery` rejects a parameterised SQLQuery with a typed error rather
  than returning SQL whose `:name` placeholders would never be bound.
- `_resolve_view_sql` became a generator too (it emits nested SQLView dependencies before
  returning the body via `yield from`); its return value is only reachable through
  `yield from`.


<a id="SQ012"></a>

## Per-block planning for cached generation (2026-12-01, FEATURE_SQLQUERY_COMPOSITION_BROWSER)

- `plan_sqlquery_parts(library, dependencies, *, parts, source_table=…)` plans PART of a
  Library: top-level `relatedArtifact` indexes and/or `"query"`. Same parse, validation,
  cycle detection and typed errors as `plan_sqlquery`; never a partial result (the first
  failing part raises). Returns `{"views": [{root_index, label, resource, sql, create_sql,
  drop_sql, columns_sql}], "sql"?, "lint"?}`. `_iter_views`, `plan`, `execute` and
  `plan_sqlquery` are untouched. Pinned by `test_plan.py::TestPlanSqlqueryParts`: the views
  of `parts=[0..n-1]` concatenated EQUAL `plan_sqlquery(...)["views"]` (Python's plan is the
  top-level entries in declaration order, each block contiguous) — the one fact the browser's
  TS merge relies on. If the plan order ever changes, that test fails first.
- A part is generated against the DOCUMENT's relation map, not the request's
  (v0.0.28 QA-10-001, 2026-12-06). `_plan_wide_tables(entries)` resolves every
  top-level entry in declaration order and snapshots the map the FULL plan holds
  at each one — every entry's label plus the ViewDefinition `name` of every
  entry up to it — and `plan_sqlquery_parts` generates each requested part
  against its snapshot. Building the map from the requested labels alone left a
  `joins[].view`-by-NAME dependency unregistered, so a part emitted
  `LEFT JOIN "omop"."<name>"` where the whole plan emits `LEFT JOIN "<label>"`
  and replaying the part's DDL died on
  `CatalogException: schema "omop" does not exist`. Cost: one resolver call per
  entry, no SQL generation; a query-only call (`parts=["query"]`) walks nothing.
  BOUNDARY: labels and names registered by a NESTED level (a dependency that is
  itself an SQLView) are not pre-learned — a part joining such a target by name
  falls back to the generator convention and fails LOUD at CREATE, never
  answers wrong rows.
- `parts` must be a SEQUENCE: `parts=1` / `parts=None` are
  `SQLQueryValidationError` (QA-10-004), and a bare string is refused too
  (`"query"` would otherwise be read as six one-character parts).
- A part plan of VIEWS (`parts=[index]`, the browser's View-target run) asks
  nothing of the library body, so a statement-less body still plans there. Any
  surface that READS the body — `execute`, `SQLQueryRunner.plan`,
  `SQLQueryPlan.sql`, `plan_sqlquery`, and a part plan with `"query"` — refuses
  it via ONE helper (`_require_statement`), so a plan is never a shape execution
  rejects (QA-10-002).
- `PlannedView.drop_sql` / `.columns_sql` exist so an adapter can retire a view and probe
  its presence without building SQL; `plan_sqlquery` returns structured `views[]` beside `ddl`.
- `SQLQueryMaterializationError.for_view(label, resource, cause)` is the ONE format for a
  CREATE failure; the browser workers wrap duckdb-wasm errors with the same classmethod.
- Duplicate `relatedArtifact.label` is now `SQLQueryValidationError` (names the label and
  both indexes). Desktop is stricter by design (owner Decision 4): a Library that silently
  used the last view now fails. Uniqueness is checked per Library AND across the
  whole plan (the API reference and the release notes say so). A nested SQLView
  may reuse a label ONLY when it names the same canonical — see the QA-03-001
  note below — and the comparison folds case, the way the engine resolves
  identifiers.
- The package stays stateless on purpose: no memo inside (`grep -nE "memo|cache" runner.py`
  is empty by gate). The browser owns the cache (`web/shared/compose/composeCache.ts`).
- Post-talk work: unify the OMOP manifest composition path on this planner (plan §5.6).


<a id="SQ014"></a>

## v0.0.28 remediation (2026-12-06) — parameter, label and body contracts

Findings QA-07-001/002/004, QA-08-001/002, QA-09-001/002/003/004 and ARCH-027/
028/029/030/031/033/034. What is now enforced, and why:

- **Every declared parameter type reaches DuckDB.** `_coerce` used to end in a
  bare `return value` for the ten VARCHAR-registry types, so a declared
  `string` bound to the integer `5` bound as INTEGER, DuckDB coerced the COLUMN
  instead, and a `VARCHAR` column `{'5','05'}` answered TWO rows where the
  string bind answers one (`typeof($p)` said INTEGER). All text types now
  require `str` (base64Binary travels as its base64 TEXT; `bytes` is refused,
  not decoded) and cast through the shared prepared `CAST(? AS <registry
  type>)`. `decimal` maps to `DECIMAL(38,8)`, not DOUBLE: FHIR decimal is
  exact, and binary64 made `Decimal('9007199254740993')` match `…992` and two
  17-digit rows match each other. Unrepresentable → typed error.
- **Declarations the engine cannot honour are refused.** Case-variant parameter
  names (`p`/`P` are one token) fall to the validator and, because a
  directly-built `SQLQuery` bypasses the parser, to the runner as well. A
  declared parameter the body never names is refused by the runner (scanning
  with the same literal/comment-aware walk as the `:name` rewriter) instead of
  escaping as DuckDB's `InvalidInputException`.
- **A body with no statement is a typed refusal.** `"   "`, `"-- note"`, `";"`
  and `"/* c */"` used to plan clean and then raise
  `AttributeError: 'NoneType' … 'fetchall'`. `sqltext.has_sql_statement` (one
  lexical answer for both layers) refuses them in the parser AND in the runner.
- **A plan-wide refusal happens before the first CREATE.** `execute` resolves
  the whole dependency graph, then creates the views, so a label collision or
  cycle leaves no relation behind — matching `plan_sqlquery`, which never had
  side effects.
- **`run_sql`'s last unroutable shape is a `SQLDispatchError`**, not a bare
  `TypeError` (the documented `except SQLError:` missed objects and lists).
- Doctrine for view-target joins lives in `fhir4ds/viewdef/AGENTS.md`
  (ARCH-033): `view_tables` keys are the view NAME a reference uses, both
  spellings are accepted, keys fold, a join ON comparison is `TRY(...)` so an
  uncastable key is a non-match rather than an aborted query (ARCH-028), and a
  declared `column.type` is enforced on the collection branch too (ARCH-029).


