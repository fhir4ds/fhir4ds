/**
 * The run status of a composition node — ONE quiet line in the results
 * footer of each app (feature plan §6.9 c, Amendment 4), with the grammar
 * fixed here so both apps say the same thing for the same run:
 *
 *   ok:        `<Kind> <label> · <N> row|rows · ran <X s>`
 *   failed:    `<Kind> <label> could not run` (the reason is the notice
 *              block above the table in both apps — neither has a
 *              Diagnostics tab; Amendment 5 / 6)
 *   failed, earlier rows on screen (REV-104):
 *              `<Kind> <label> could not run. The table shows <N> rows from
 *               the last successful run of <Kind> <label′>.`
 *   not run:   `Not run yet.`
 *
 * The UI vocabulary is View and Query only (owner, 2026-12-02): the spec's
 * names (SQLQuery, SQLView, ViewDefinition) never appear here. Pure: no
 * React, no DOM, no envelope is read — the app passes the node it ran.
 */

/** The two kinds of a composition node, as the UI names them. */
export type NodeKind = "view" | "query";

/** The tab badge, capitalised; the accessible name of a tab is `<Kind> <label>`. */
export const NODE_KIND_LABEL: Record<NodeKind, string> = { view: "View", query: "Query" };

/** A node as a sentence names it: `{kind, label}`. */
export interface NodeRef {
  kind: NodeKind;
  label: string;
}

/** "<Kind> <label>" — "View patients", "Query adults". */
export function nodeName(node: NodeRef): string {
  return `${NODE_KIND_LABEL[node.kind]} ${node.label}`;
}

/** "1 row", never "1 rows" (the owner's example); "0 rows", "2 rows". */
export function rows(count: number): string {
  return `${count} row${count === 1 ? "" : "s"}`;
}

/** The rows on screen after a failed run, and the node that produced them. */
export interface RowsFrom extends NodeRef {
  rowCount: number;
}

/** What the app knows about its last run of a node (display only; the detail is the app's to show). */
export type RunStatus =
  | { node: NodeRef; ok: true; rowCount: number; elapsedMs: number | null }
  /** `node` is null for one case only: a document with no node to run. */
  | { node: NodeRef | null; ok: false; elapsedMs: number | null };

export const NOT_RUN_YET = "Not run yet.";
/** A well-shaped document with zero nodes: nothing there is to run. */
export const NO_NODES = "Add a View or a Query.";

/** The failure, with no pointer: the viewing room shows the cause in the results themselves (Amendment 5, R11). */
export const COULD_NOT_RUN = "could not run";

/** "The table shows 66 rows from the last successful run of View patients." */
export function staleRowsSentence(from: RowsFrom): string {
  return `The table shows ${rows(from.rowCount)} from the last successful run of ${nodeName(from)}.`;
}

/**
 * "The SQL below is from the last successful run of View patients."
 *
 * The SQL counterpart of `staleRowsSentence` (RV-R31-01): a failed run keeps the
 * last successful run's statement so it stays auditable, and the SQL tab says
 * WHOSE statement it is instead of presenting it under this run's heading.
 */
export function staleSqlSentence(from: RowsFrom): string {
  return `The SQL below is from the last successful run of ${nodeName(from)}.`;
}

/** "0.8 s" — display only, never asserted by a journey. */
export function elapsed(seconds: number | null): string {
  return seconds === null ? "" : `${seconds.toFixed(1)} s`;
}

/**
 * The footer line. `ran` is the app's last run (null before the first);
 * `rowsFrom` is the run whose rows the table shows now (null when it shows
 * none). A failed run never claims the rows on screen: they are named. The
 * reason for a failure is never in this line: it is the notice block above
 * the table (both apps).
 */
export function statusLine(ran: RunStatus | null, rowsFrom: RowsFrom | null): string {
  if (!ran) return NOT_RUN_YET;
  if (!ran.node) return NO_NODES;
  if (ran.ok) return `${nodeName(ran.node)} · ${rows(ran.rowCount)} · ran ${elapsed(ran.elapsedMs === null ? null : ran.elapsedMs / 1000)}`;
  const failed = `${nodeName(ran.node)} ${COULD_NOT_RUN}`;
  return rowsFrom ? `${failed}. ${staleRowsSentence(rowsFrom)}` : failed;
}
