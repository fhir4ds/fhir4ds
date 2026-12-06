/**
 * Which other views a plan's SQL NAMES (REV-W-003), and the session-table signature built from that.
 *
 * WHY NOT THE QUOTED SPELLING: the signature used to fold a dependency in only when the SQL contained
 * `"<label>"`. A hand-written Query that names a label UNQUOTED (`FROM person_source`, legal SQL and the
 * spelling a person types) got a signature blind to that dependency, so editing the dependency View left
 * the held session table `reused` with the previous shape's rows — a stale table answering under the
 * current definition, which this design forbids ("a stale hit is a wrong answer, never a speed-up").
 *
 * The scan ignores string literals and comments, so a label mentioned in a message or a literal is not a
 * dependency, and it reads quoted identifiers (`"person_source"`) as references too. Identifiers are
 * compared case-insensitively, the way an unquoted SQL identifier resolves.
 *
 * Over-detection (a COLUMN that happens to be named like a label) only ever costs a rebuild: the
 * signature folds in one more dependency than the SQL truly has. Under-detection is the defect.
 */

import { sqlNameKey } from "./sqlName";

/** Strip nothing, but walk the SQL once so literals/comments cannot look like identifiers. */
export function sqlReferencedLabels(sql: string, candidates: ReadonlyArray<string>): string[] {
  const wanted = new Map<string, string>();
  for (const label of candidates) wanted.set(sqlNameKey(label), label);
  const found = new Set<string>();
  let i = 0;
  const n = sql.length;
  const identifierStart = /[A-Za-z_]/;
  const identifierPart = /[A-Za-z0-9_$]/;
  while (i < n) {
    const c = sql.charAt(i);
    if (c === "'" || c === '"') {
      const quote = c;
      let text = "";
      i += 1;
      while (i < n) {
        if (sql.charAt(i) === quote) {
          if (sql.charAt(i + 1) === quote) {
            text += quote;
            i += 2;
            continue;
          }
          i += 1;
          break;
        }
        text += sql.charAt(i);
        i += 1;
      }
      // A quoted identifier IS a reference; a string literal is not.
      if (quote === '"') {
        const hit = wanted.get(sqlNameKey(text));
        if (hit !== undefined) found.add(hit);
      }
      continue;
    }
    if (c === "-" && sql.charAt(i + 1) === "-") {
      const newline = sql.indexOf("\n", i + 2);
      i = newline < 0 ? n : newline + 1;
      continue;
    }
    if (c === "/" && sql.charAt(i + 1) === "*") {
      const end = sql.indexOf("*/", i + 2);
      i = end < 0 ? n : end + 2;
      continue;
    }
    if (identifierStart.test(c)) {
      let j = i + 1;
      while (j < n && identifierPart.test(sql.charAt(j))) j += 1;
      const hit = wanted.get(sqlNameKey(sql.slice(i, j)));
      if (hit !== undefined) found.add(hit);
      i = j;
      continue;
    }
    i += 1;
  }
  return [...found];
}

/**
 * One signature per planned view: its own SQL plus, for every OTHER plan label its SQL names, that
 * label's signature. The plan is in dependency order, so a signature only ever folds in signatures
 * already computed. An edited definition anywhere in the chain changes the chain's signatures, so a
 * held session table is rebuilt instead of answering stale rows.
 */
export function sessionSignatures(
  views: ReadonlyArray<{ label: string; sql: string }>,
): Map<string, string> {
  const order = views.map((view) => view.label);
  const signatures = new Map<string, string>();
  for (const view of views) {
    const named = new Set(sqlReferencedLabels(view.sql, order.filter((label) => label !== view.label)));
    const inherited = order
      .filter((label) => label !== view.label && named.has(label))
      .map((label) => signatures.get(label) ?? "");
    signatures.set(view.label, `${view.sql}\u0000${inherited.join("\u0001")}`);
  }
  return signatures;
}
