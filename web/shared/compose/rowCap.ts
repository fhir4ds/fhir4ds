/**
 * The 5,000-row cap wrapper, in ONE place (REV-W-004).
 *
 * The engine applies the cap as a `LIMIT` around the node's own statement (column names and types survive
 * a subquery), and the whole point is that both apps read ONE document the same way. They did not: the
 * Cleanroom trimmed a trailing `;` before wrapping and the viewing room did not, so a Query body ending
 * in `;` (legal SQL, and what a person pastes) ran in the Cleanroom and failed in the viewing room with a
 * parser error at execution. A document must not depend on which app opened it.
 */
export function cappedStatement(sql: string, limit: number): string {
  // `trim()` also drops the newline a sample file ends with; the `;` goes because a statement inside a
  // subquery cannot carry a terminator.
  const body = sql.trim().replace(/;\s*$/, "").trimEnd();
  return `SELECT * FROM (\n${body}\n) AS _capped LIMIT ${limit}`;
}
