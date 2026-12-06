/**
 * How a SQL name compares once it becomes an engine identifier (QA-09-001, QA-09-002).
 *
 * A label is the TABLE NAME the plan's SQL references (`CREATE OR REPLACE VIEW "<label>"`), and a
 * Library parameter name is the named-parameter token it is bound as. DuckDB resolves BOTH
 * case-insensitively, so `Pats`/`pats` are one relation and `$p`/`$P` are one token: a document
 * holding both spellings passed every guard and the engine silently answered one from the other
 * (a 2-row `Pats` view and a 0-row `pats` view answered `(0, 0)`).
 *
 * `sqlNameKey` is the ONE rule every uniqueness comparison uses — the document's label map, the
 * rename check, the per-Query dependency list, the migration's `uniqueLabel`, and the SQL
 * reference scan (`composeSqlRefs.ts`, which already folded candidates this way). The premise is
 * the spec's `sql-name` invariant (`^[A-Za-z][A-Za-z0-9_]*$`, `SQL_NAME` below): it admits only
 * ASCII, and DuckDB's identifier fold is ASCII lower-casing, so `toLowerCase()` here IS the
 * engine's fold rather than an approximation of it. The Python counterpart is
 * `fhir4ds.viewdef.utils.fold_sql_identifier`.
 */

/** The spec's sql-name (SOF-SQ-01): the rule the composer enforces at the label input. */
export const SQL_NAME = /^[A-Za-z][A-Za-z0-9_]*$/;

/** The key a label or parameter name denotes once the engine has folded it. */
export function sqlNameKey(name: string): string {
  return name.toLowerCase();
}
