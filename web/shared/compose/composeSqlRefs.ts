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
 * label's signature.
 *
 * The fold runs to a FIXPOINT, not in plan order. A plan is in `relatedArtifact` (pick) order, not
 * dependency order — the planner emits the top-level entries as they are declared (`runner.py`) — so a
 * single forward pass gave a reader whose dependency was planned LATER an empty inherited signature: an
 * edit to that dependency left the held table `reused` with the previous shape's rows (QA-05B-001). One
 * round per edge of depth means a signature carries its whole chain whatever the entry order, and each
 * round reads only the previous round's map, so the result does not depend on iteration order either.
 *
 * `labels.length + 1` rounds bound the walk. A cycle (which the engine refuses, but nothing here may
 * depend on that) cannot converge inside the bound; the bound still folds every reachable SQL into every
 * member, so an edit anywhere in a cycle moves every member's signature.
 *
 * An inherited list is SORTED, so reordering `relatedArtifact` (which permutes the plan without changing
 * what any view reads) does not by itself invalidate every held table.
 */
export function sessionSignatures(
  views: ReadonlyArray<{ label: string; sql: string }>,
): Map<string, string> {
  const labels = views.map((view) => view.label);
  // Resolve "what this view names" ONCE: `sqlReferencedLabels` builds a candidate map per call, and the
  // fold below asks N times per round, so scanning per round made the O(N²) scan N times over (QA-04-001).
  const referenced = new Map<string, string[]>();
  for (const view of views) {
    const others = labels.filter((label) => label !== view.label);
    referenced.set(view.label, sqlReferencedLabels(view.sql, others).sort());
  }
  let signatures = new Map<string, string>(labels.map((label) => [label, ""] as const));
  for (let round = 0; round <= labels.length; round += 1) {
    const next = new Map<string, string>();
    let moved = false;
    for (const view of views) {
      const inherited = (referenced.get(view.label) ?? []).map((label) => signatures.get(label) ?? "");
      const value = `${view.sql}\u0000${inherited.join("\u0001")}`;
      if (signatures.get(view.label) !== value) moved = true;
      next.set(view.label, value);
    }
    signatures = next;
    if (!moved) break;
  }
  return signatures;
}
