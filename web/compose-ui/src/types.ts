/**
 * What crosses the boundary between an app and the shared composer pane.
 * All STRUCTURAL on purpose: the package never imports an app's worker
 * protocol, engine client or executor. An app's own types are passed in
 * when they have these fields (TypeScript checks that at the call site).
 */

import type { ComposeStepsEnvelope, NodeTarget } from "../../shared/compose/composeSteps";
import type { ViewKinds } from "../../shared/compose/composeReport";
import type { NodeRef, RowsFrom, RunStatus } from "../../shared/compose/composeStatus";
import type { ComposeDocument, ComposeNode } from "../../shared/compose/composeDocument";

export type { ComposeDocument, ComposeNode, NodeTarget, ComposeStepsEnvelope, ViewKinds, RowsFrom, RunStatus };
export type { NodeKind, NodeRef } from "../../shared/compose/composeStatus";
import type { NoticeDiagnostic } from "./noticeTypes";
export type { NoticeDiagnostic };

/** One result row, by column name. */
export type ResultRow = Record<string, unknown>;

/** The two output tabs (Amendment 5, R11). There is no Diagnostics tab anywhere in the pane. */
export type OutputTab = "table" | "sql";

/**
 * The pane's whole knowledge of a run: what the app's transport (a worker,
 * an engine client, a staged MeasureReports source) came back with, and
 * what the pane should say about it. The app OWNS running — scheduling,
 * debounce, boot, explicit re-runs — and hands the pane the result; the pane
 * only renders it. A FAILED run keeps `columns`/`rows` of the last good
 * run and names them in `rowsFrom` (the footer's second sentence).
 */
export interface RunEnvelope {
  /** Counts completed runs (the footer carries it as `data-run-seq`; "How this ran" keys its cache report on it). */
  seq: number;
  /** A run is requested and not completed yet (scheduled or in flight). */
  running: boolean;
  /**
   * The node the PENDING run targets (`running` true): what the results area names while nothing has
   * landed yet — `Running Query visit_occurrence…` (owner, 2026-12-04). Null when no run is pending.
   * An app that leaves it null falls back to the last landed run's node, which is the same node
   * whenever the user has not switched; a switched node always reports it.
   */
  runningNode?: NodeRef | null;
  /**
   * What the pending run is doing RIGHT NOW, when it is doing something with a size: a declared remote
   * file's transfer (`Downloading omop_concept_map · 12.3 of 27.0 MB` — owner, 2026-12-05). Null when the
   * run has nothing to report, which is every run that reads no remote file; the results area then shows
   * the bare spinner it always showed (owner batch 4). The spinner's accessible name is NOT changed: it
   * still names the run.
   */
  progress?: string | null;
  /** When the last run completed; null before the first (the table then says nothing ran). */
  ranAt: number | null;
  columns: string[];
  rows: ResultRow[];
  /** The generated SQL of the last successful run; null before the first. */
  sql: string | null;
  /** Errors and warnings of the last run, shown ABOVE the table (never a tab). Empty when there is nothing to say. */
  diagnostics: NoticeDiagnostic[];
  /** The composition's steps as the last run reported them (null: none, or a run refused before anything executed). */
  steps: ComposeStepsEnvelope | null;
  /** The kinds of the document's nodes AS RUN, in document order ("How this ran" names a node by kind). */
  viewKinds: ViewKinds;
  /** The node whose rows the table shows; null when it shows none. */
  rowsFrom: RowsFrom | null;
  /** What the footer's status line says (null: no composition run yet → "Not run yet."). */
  status: RunStatus | null;
}

/**
 * The TRANSPORT an app implements: run one node of a composition and answer
 * with the envelope the pane renders. Every app owns running — scheduling,
 * the debounce, engine boot, explicit re-runs — so the pane never calls this
 * itself: the app invokes it (`const envelope = await runNode(target, doc)`)
 * and passes the RESULT as `ComposePaneProps.run`. Type an app's transport
 * with it and the pane's contract is checked at the app's call site.
 *
 * The viewing room's is its worker path (`composeSqlquery` in lib/engineClient);
 * a MeasureReports-staging runner or an engine client is equally valid: the
 * pane only knows this signature and `RunEnvelope`.
 */
export type RunNodeFn = (target: NodeTarget, document: ComposeDocument) => Promise<RunEnvelope>;

/**
 * The pane's editors, reported to the app after every render (the viewing
 * room publishes them on `window` for its journeys and focus handling).
 * `editors` is keyed `node:<index>` (SQL / View JSON) and `node:<index>:json`
 * (a Query's Library view); `activeEditor` is the one visible.
 */
export interface ComposeEditorState {
  editors: Record<string, unknown>;
  activeEditor: unknown;
  setDocument(next: string): void;
  getDocument(): string;
}
