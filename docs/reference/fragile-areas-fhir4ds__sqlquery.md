# Rules — SQLQuery

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/sqlquery/AGENTS.md`. Each entry keeps its id
(`SQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SQ003 | Known Fragile Areas | fhir4ds/sqlquery/AGENTS.md |
| SQ013 | Known Fragile Areas | fhir4ds/sqlquery/AGENTS.md |

<a id="SQ003"></a>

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


<a id="SQ013"></a>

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


