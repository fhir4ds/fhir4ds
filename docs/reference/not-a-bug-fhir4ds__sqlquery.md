# Rules — SQLQuery

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/sqlquery/AGENTS.md`. Each entry keeps its id
(`SQ###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SQ004 | NOT A BUG Registry | fhir4ds/sqlquery/AGENTS.md |

<a id="SQ004"></a>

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


