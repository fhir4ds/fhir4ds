# SQLQuery Agent Notes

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

## Known Fragile Areas

- §M-1 SQLQuery MVP (2026-08-11): Initial implementation of the
  spec's Analytics Layer (Library SQLQuery / SQLView profiles). The
  runner dispatches on `meta.profile` (parser-side) to choose between
  SQLQuery (`https://sql-on-fhir.org/ig/StructureDefinition/SQLQuery`)
  and SQLView (`https://sql-on-fhir.org/ig/StructureDefinition/SQLView`).
  Profile dispatch in the runner's `_materialize_one` is structural
  for dict inputs: ViewDefinitions are detected by `select` + `resource`
  keys (since ViewDefinition has no FHIR `resourceType` field the way
  Library does). Libraries are detected by `resourceType == "Library"`.
  Cycle detection uses a `set` of canonicals currently being resolved;
  any revisit raises `SQLQueryCycleError`. Re-execution against the
  same connection is idempotent via `CREATE OR REPLACE VIEW`. Callers
  sharing a connection across many SQLQuery runs accumulate views; use
  `DROP VIEW "<label>"` to clean up. Supported dialects:
  `application/sql;dialect=duckdb` (preferred) and `application/sql`.
  Other dialects raise `UnsupportedDialectError` at execution time.
  SQLView profile forbids `parameter 0..0`; the parser rejects SQLView
  JSON carrying parameters before the runner sees them. Parameter
  values are validated and CAST in `runner._coerce` — every declared type is
  applied, not just the numeric/temporal ones (see the v0.0.28 entry below);
  a value the declared type cannot hold is a typed `SQLQueryTypeError` naming
  the parameter, its declared type and the Library.
  28 unit + integration tests in `tests/test_smoke.py` and
  `tests/test_integration.py`. Post-implementation:
  viewdef+fhirpath+sqlquery 2710/2710.

## NOT A BUG Registry

- (2026-08-24, SOF-SQ-03 HISTORIAN) Main-body execution errors (duckdb
  Binder/Catalog from the author's own `content[].data` SQL) escape
  `SQLQueryRunner.execute()` raw — NOT wrapped in the typed hierarchy.
  Rationale: no spec/chunk mandate covers main-body engine errors; the
  module threat model excludes author-controlled SQL; wrapping would mask
  duckdb diagnostics. Dependency-materialization errors ARE typed
  (`SQLQueryMaterializationError` with label+canonical).
- (2026-08-24, SOF-SQ-03 HISTORIAN) Nested two-level resolver failure
  surfaces the INNER failing level's label+canonical only (outer context
  visible via the exception chain/traceback). Documented carve-out in
  `_materialize_one`; `__cause__` preserved.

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

## SOF-SQ-02 SKEPTIC launch (2026-08-24) — Runner parameter coercion fidelity
- Fixed 5 (1 HIGH + 4 MEDIUM) in `runner.py::_coerce`: the registry-derived DuckDB type was computed but never applied to temporal params — date/dateTime/time values bound verbatim as VARCHAR, so `'not-a-date'` silently produced lexicographic-compare results and non-strings surfaced as raw DuckDB errors (QA-001, HIGH). Temporal strings now cast through a DuckDB prepared `SELECT CAST(? AS <type>)` (registry-whitelisted type name, value bound — never interpolated) and failures raise `SQLQueryTypeError` with declared-vs-got detail. QA-002: Python `bool` (int subclass) rejected for integer/integer64/decimal. QA-003: int32/int64 range enforced for `integer`/`integer64` (FHIR signed-width). QA-004: `decimal.Decimal` accepted for `decimal` (converted to float). QA-005: FHIR partial dates (`2020`, `2020-06`) and partial dateTimes normalize to the earliest instant of the stated period before the cast (strict regex grammar; garbage still rejected).
- Regression tests: `fhir4ds/sqlquery/tests/test_integration.py::TestParameterCoercionFidelity` (19). Suite 89/89.
- NOT A BUG Registry: cycle detection verified complete for self-cycle, mutual 2-cycle (SQLViews), 3-cycle, and root-cycle back to the executed library's own canonical; diamond dependencies do not false-positive. Parameter path injection-safe end-to-end (dict named-params to `con.execute`; `sql-name` label validation + `quote_identifier` on DDL).

## SOF-SQ-02 EXPLORER runner launch (2026-08-24) — Spec-example placeholders + tz determinism
- Fixed 2 (both HIGH) in `runner.py`:
  - QA-001: official spec-example SQL bodies use `:name` placeholders (sql-on-fhir-v2 `sql-query-examples.fsh` `:city`; `StructureDefinition-SQLQuery-notes.md` SQL Annotations `:patient_id`/`:from_date`); DuckDB only accepts `$name`/`?`, so such bodies died with a raw ParserException. `SQLQueryRunner._rewrite_named_placeholders` now rewrites declared-and-supplied `:name` tokens to `$name` before execution. The scanner skips single-quoted literals (`''` escapes), double-quoted identifiers, `--`/`/* */` comments, and the `::` cast operator; undeclared `:name` tokens are left verbatim so the engine's original error surfaces. Values remain prepared-statement bound — never interpolated.
  - QA-002: tz-aware native datetime params bound host-timezone-dependently (10:30+00:00 → 05:30 on host tz −5) while the same instant as a string cast to wall time 10:30. `_coerce` now normalizes aware datetimes to naive wall time (`replace(tzinfo=None)`) before the registry CAST: deterministic across hosts and identical to the string path.
- Regression tests: `TestSpecExamplePlaceholders` (6) + `TestTimezoneAwareDatetimeBinding` (2); sqlquery suite 102/102; master gate 2832/2832.
- NOT A BUG Registry additions: (1) Positional/mixed `?` bodies surface raw engine errors — named placeholders (`$name`/`:name`) are the only supported form (consistent with prior adjudication of raw undeclared-placeholder errors). (2) duckdb 1.5.2 `CAST('24:00:00' AS TIME)` returns a str — engine quirk, pass-through. (3) Dependency mechanics verified clean: 30-deep SQLView→VD chain (correct, ~0.02 s), idempotent re-execution, clean rebuild after mid-chain `DROP VIEW`, interleaved queries on one connection, None binds as SQL NULL, same param referenced 3× binds once, unicode/emoji values round-trip, DATE/TIMESTAMP params yield typed result columns with microsecond fidelity.

## SOF-SQ-03 HISTORIAN launch (2026-08-24) — Cross-package integration audit
- Re-verified all 4 SKEPTIC fixes regression-free (resolver isinstance branch
  incl. SUBCLASS instances, typed materialization-error wrapping with
  label+canonical + `__cause__`, Library/select ambiguity carve-out,
  parameter.name sql-name validation).
- New verifications (now locked in `TestHistorianLaunch`, 4 tests): mixed
  resolver shapes (dict VD + Library dict + parsed SQLView object) in ONE
  dependency list; parse→to_dict→re-parse byte-stable + identical execution;
  nested resolver failure carries inner label+canonical; duckdb dialect
  preferred over plain `application/sql`; native C++ vs Python-fallback
  parity on VD-backed SQLQuery (identical rows both paths).
- Public API: `from fhir4ds.sqlquery import *` lands exactly `__all__` (26
  names, all accurate). `DependencyResolver` resolves at runtime to
  `Callable[[str], Union[Dict, ViewDefinition, SQLQuery, SQLView]]`.
- Fixed (LOW): `SQLQueryRunner.__init__` resolver docstring understated the
  contract (omitted parsed SQLQuery/SQLView objects); now states the full
  `DependencyResolver` contract. Suite 113/113; gate 2832/2832.

## SOF-SQ-03 EXPLORER final launch (2026-08-24) — Integration-seam boundary sweep
- Zero code defects found; 10 boundary areas verified end-to-end on real
  DuckDB connections (probes: `.temp/qa/explorer_probe1.py`, `explorer_probe2.py`).
- Verified clean: diamond dependency graphs (shared VD canonical
  materialized per consumer edge — rows correct from both consumers;
  idempotent via CREATE OR REPLACE, documented statelessness), depth-5
  mixed chain (SQLQuery→SQLView→SQLQuery→SQLView→VD), main body combining
  a dependency view AND `:param` placeholders, dependency label colliding
  with the SOURCE table name (DuckDB Catalog error typed as
  `SQLQueryMaterializationError`, source table NOT clobbered), unicode/
  emoji SQL-body literals execute byte-correct, unicode labels rejected by
  sql-name (ASCII-only invariant), interleaved runner instances on one
  shared connection, 3-level nested failure surfaces the INNERMOST
  label+canonical with `__cause__` chain, native-vs-fallback parity on the
  depth-5 chain, parameter name equal to a dependency label (no collision).
- NOT A BUG Registry additions: (1) diamond shared canonicals are NOT
  deduplicated (resolver invoked per edge) — spec silent, runner documented
  as stateless, CREATE OR REPLACE keeps it idempotent. (2) Parameters do
  NOT flow through materialized dependency views: a dependency SQLView
  body containing `:param` fails at CREATE VIEW with a typed
  `SQLQueryMaterializationError` (label+canonical) — parameters bind only
  in the main SQLQuery body; SQLView profile forbids parameters, and
  dependency views are static CREATE VIEW statements.
- Suites: sqlquery+viewdef 1354 passed; master gate recorded in launch
  handoffs (final tree).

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

## Known Fragile Areas

- PLAN-WIDE LABEL UNIQUENESS (v0.0.28 QA-03-001, 2026-12-06): Library-level
  label uniqueness is validated per Library, but every label of every Library
  in one plan lands in ONE flat engine namespace
  (`CREATE OR REPLACE VIEW "<label>"`). A nested SQLView reusing an outer label
  for a DIFFERENT canonical used to emit a second `CREATE` that silently
  rebound the outer view (last wins), so the outer query read the nested
  definition — wrong rows, no error. `_iter_views` now carries a
  `label -> (canonical, owning library)` map across the whole plan and raises
  `SQLQueryValidationError` naming both libraries and both canonicals. The same
  label on the SAME canonical is allowed (idempotent, identical body).
  Labels compare through `viewdef.utils.fold_sql_identifier` (ASCII
  lower-case), because the engine folds identifiers: `Pats` and `pats` are ONE
  relation (v0.0.28 QA-09-001), so the collision check, the per-Library
  uniqueness rule and the composer's own map all fold. Parameter names fold the
  same way — a name IS a DuckDB named-parameter token, and `p`/`P` are one
  token (QA-09-002).
  Order note: the cycle check runs BEFORE the collision check, because a ring's
  labels point back into the ring and would otherwise present as a collision
  (`test_a_cycle_in_the_canvas_is_a_typed_error` pins the cycle error).
- VIEW-TARGET JOINS FROM THE PLANNER (v0.0.28 QA-01-002, 2026-12-06):
  `plan_sqlquery` / `plan_sqlquery_parts` / `SQLQueryRunner.plan|execute` pass
  every label they materialise to `SQLGenerator(view_tables=...)`, so a
  dependency's `joins[].view` resolves to the relation the plan actually
  created instead of the generator's `omop` schema convention. The map answers
  BOTH spellings a reference may use — the resolved ViewDefinition's `name`
  (`ViewDefinition.Joining.view` names the NAME, not the label; ARCH-027) and
  the label the plan materialised as the relation name (a target that declares
  no `name` can only be referenced that way) — with keys folded, and a name
  that folds onto a different relation refused rather than resolved by
  declaration order.
  The map accumulates per level (this level's labels + ancestors), so a
  ViewDefinition can only reference labels declared at its own or an ancestor
  level — a label declared deeper is not visible.
  ORDERING (superseded 2026-12-06 by QA-06-004, see "Creation order" below):
  `CREATE OR REPLACE VIEW` binds its body immediately, so a dependency that
  joins a sibling label must be CREATED after that sibling — but it no longer
  has to be DECLARED after it. The plan carries the creation order
  (`create_order`, `SQLQueryPlan.ddl`) and both `execute` and an adapter apply
  that. `views` remains DECLARATION (pick) order: the plan is NOT topological
  and nothing may rely on it being so — the browser's session-table signature
  folds to a fixpoint precisely because a dependency may be planned after its
  reader (QA-05B-001).
- A label that cannot name a relation (a directly-constructed Library bypasses
  the parser's `sql-name` rule) is `SQLQueryValidationError` through
  `_quoted_label`, not a bare `ValueError` from the identifier helper
  (REV-P-006).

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

## Creation order — a join target is created before its consumer (v0.0.28 QA-06-004)

`CREATE OR REPLACE VIEW` binds its body immediately, so a document that
declares a View BEFORE the View it joins could not be materialised at all —
`CatalogException: Table with name lk0 does not exist` — while the same two
Libraries picked in the other order ran. `relatedArtifact` is the order the
author PICKED dependencies (`composeDocument.ts` builds it from `dependsOn`),
so the pick order decided whether a document was usable. That was the defect,
not the constraint.

The dependence a join expresses is a fact about the document, so the plan now
computes it:

* `_declared_join_targets(resolved)` reads the `joins[].view` names a
  ViewDefinition declares. Only structured joins count: a Library dependency's
  body is raw SQL, and scanning it for candidate labels would invent edges out
  of a column name that happens to match one.
* `_level_creation_order(labels, targets, tables)` resolves each target
  through the same relation map the generator used (both spellings, folded) and
  returns a STABLE topological sort: a target before its consumer, entries no
  edge constrains untouched. A RING (two views joining each other) has no order
  that materialises it, so the remainder keeps declaration order and the CREATE
  reports the relation it could not find — never a guess, never a hang.
* The rank travels as `PlannedView.create_order` (and `create_order` in the
  plan JSON). `execute` applies statements in rank order, `SQLQueryPlan.ddl` is
  emitted in it, and `_plan_wide_tables` computes the SAME ranks for
  `plan_sqlquery_parts` — a per-block cache answers in request order and still
  applies target-first. Views of one top-level entry share its rank, so a
  stable sort keeps a block contiguous and its dependencies first.
* `views` does NOT move: it stays in declaration order, which is the fact
  `plan_sqlquery_parts` answers in request order and the one the browser's cache
  is keyed on. `parts=[0..n-1]` concatenated still EQUALS
  `plan_sqlquery(...)["views"]` (pinned). Nothing reorders `relatedArtifact`.

`web/shared/compose/composeSteps.ts` applies the same rank
(`inCreationOrder`) before its create loop, so the browser and the desktop
runner agree. Pinned by
`fhir4ds/sqlquery/tests/test_creation_order_and_row_bound.py` (both declaration
orders answer identical rows through `ddl` replay and `execute`; a ring fails
loud) and `web/viewing-room/tests/unit/composeCreationOrder.test.ts`.

## A join product is bounded and named, never an OOM (v0.0.28 QA-06-003)

A `joins[].view` whose ON key is not unique multiplies every row of the consuming
view by the number of target rows sharing that key. That is correct relational
semantics, so the plan does not forbid it — but nothing bounded it: one view of
125,000 rows joined to a second gave 31.25M rows, a third exhausted memory, and
the failure was `duckdb.OutOfMemoryException: Failed to allocate block` after
63 s, naming no node, no join and no cause. The apps' 5,000-row cap bounds only
the FINAL select; the product is built before it.

`DEFAULT_MAX_VIEW_ROWS` (100,000 — 20x the apps' 5,000-row result cap, and below the
125,000-row View the finding measured; configurable: `SQLQueryRunner(
max_view_rows=…)`, `plan_sqlquery(…)`, `None` disables) is the bound. After
creating a view that DECLARES joins, `execute` runs
`PlannedView.row_count_sql(limit)` — a count that STOPS at `limit + 1`, so the
check costs at most the bound's rows even when the view would produce tens of
millions — and raises `SQLQueryRowLimitError` (a `SQLQueryMaterializationError`,
so existing handlers still catch it) naming the view, its join targets, the rows
observed and the cap, with the cause in a user's words and what to change.

Why a bound so far above a normal composition yet below that View: a View over
200,000 RESOURCES (no joins) is untouched — bounding it would refuse the case the
same scale pass measured as GOOD (35 MB, 11 ms) — while 125,000 rows out of a
500-patient join is multiplication nobody asked for. A view that declares NO
joins is never counted at all. The app applies the same bound at CREATE
from the plan's `row_count_sql` / `max_view_rows` (`composeSteps.ts`
`assertRowBound`).

BOUNDARY (carded): the bound is per VIEW. A composition that joins several views
that are each under it, and explodes only in the Query body's own join, is not
caught by this — that product is the engine's and the author's raw SQL. The
detector for it is a join-key uniqueness check at plan time (count rows vs
distinct keys on the target), which needs its own cost decision.

## Known scaling note — plan cost above ~320 nodes (QA-06-001/002, CARDED)

Measured 2026-12-06 (Domain 7 scale pass), not fixed here because the shipped
documents are 20–30 nodes and the fix touches the planner's hot loop:

* full plan: 77 ms at 200 views (385 µs/view) → 304 ms at 640 → **1,528 ms at
  2,000** (764 µs/view, per-view cost DOUBLES). Cause: `viewdef/generator.py:133
  _fold_view_tables` folds the whole plan-wide relation map once per
  `SQLGenerator`, and a fresh generator is built per view, so it is
  `N × fold(2N entries)` (16 % of the plan at 200, 57 % at 2,000).
* one-node edit (`parts=[i]`): 0.6 ms at 60 → 11.4 at 640 → **121.5 ms at
  2,000**, because `_plan_wide_tables` snapshots the whole map once per entry
  (2 → 55 µs/entry).
* `sessionSignatures` (browser, chain document): 31 ms at 200 → 885 ms at 640,
  ~cubic, because a signature embeds its inherited signatures' SQL text.

Proposed fix (unchanged in shape): fold the map ONCE per plan and hand the
generator a pre-folded map; hand each part a read-only view of ONE map instead
of a per-entry copy; and either fold the signature graph topologically (with the
current bounded fixpoint as the cycle fallback) or hash each level instead of
embedding its text. SQL bytes and memory are already linear (927 B/view,
1.0/2.5/7.6 MB), so this is CPU only.
