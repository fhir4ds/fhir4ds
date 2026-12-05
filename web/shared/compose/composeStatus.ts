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

/**
 * A run of `node` is in flight (queued behind the debounce, waiting for the session's MeasureReports,
 * or executing) and its result has not landed yet — owner, 2026-12-04: "a pending run must show a
 * spinner, not prose". The slow OMOP nodes sit in this state for 15–35 s, and the results area used to
 * say "Run the view to see results." / "Not run yet." for all of it.
 */
export interface PendingRun {
  node: NodeRef | null;
}

/**
 * "Running Query visit_occurrence…" — the accessible NAME of the pending run's spinner.
 *
 * It is no longer rendered as visible text (owner batch 4, 2026-12-04: "the composer's loading state has
 * some text and a box with the dashed border … the other sections just have the spinner with no text or a
 * box"). The line still names the run — the spinner's `aria-label`, the element's `title` and the status
 * element's `data-pending-node` carry it — so a reader and a test can still say WHICH node is running.
 */
export function runningLine(node: NodeRef | null): string {
  return node ? `Running ${nodeName(node)}…` : "Running…";
}

/**
 * What a run IN FLIGHT means for the results area: `null` when the result on screen is the one being
 * re-run (a settled line and its rows stay; `data-running` says a run is going), else the run to name.
 *
 * A node SWITCH is the case this exists for: the rows on screen belong to the node the user just left,
 * so the area names the node that is running instead of presenting the previous answer as this one
 * (owner, 2026-12-04: a pending run shows a spinner, not prose).
 */
export function pendingOf(run: {
  running: boolean;
  runningNode?: NodeRef | null;
  status: RunStatus | null;
  rowsFrom: RowsFrom | null;
}): PendingRun | null {
  if (!run.running) return null;
  const node = run.runningNode ?? run.status?.node ?? null;
  const rows = run.rowsFrom;
  const sameNode = !!rows && !!node && rows.label === node.label && rows.kind === node.kind;
  return sameNode ? null : { node };
}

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
 *
 * `pending` is the run in flight whose result is NOT the one on screen
 * (`pendingOf`; null for a re-run of the node whose rows are shown). Then the
 * line is EMPTY — the loading state is the standard spinner and no sentence
 * (owner batch 4, 2026-12-04):
 *
 *   - item 1: the line used to keep the run-on-screen's settled text while
 *     ANOTHER node ran ("Query person · 25 rows · ran 0.2 s" under a switch to
 *     `visit_occurrence`), so the status box named a node the user had left.
 *     The stale line — and the "rows from the last successful run of …"
 *     sentence, which names the previous node too — is never shown for a
 *     different node than the one pending;
 *   - item 2: the owner asked for the app's own spinner with "no text", so the
 *     sentence moved to the spinner's accessible name (`runningLine`), which is
 *     the accessible name of the same element every other section loads with.
 *
 * A settled run keeps its line while a RE-run of it is in flight (`pending` is
 * null then), and `Not run yet.` is kept for exactly one state: no result, and
 * nothing running.
 */
export function statusLine(ran: RunStatus | null, rowsFrom: RowsFrom | null, pending: PendingRun | null = null): string {
  if (pending) return "";
  if (!ran) return NOT_RUN_YET;
  if (!ran.node) return NO_NODES;
  if (ran.ok) return `${nodeName(ran.node)} · ${rows(ran.rowCount)} · ran ${elapsed(ran.elapsedMs === null ? null : ran.elapsedMs / 1000)}`;
  const failed = `${nodeName(ran.node)} ${COULD_NOT_RUN}`;
  return rowsFrom ? `${failed}. ${staleRowsSentence(rowsFrom)}` : failed;
}
