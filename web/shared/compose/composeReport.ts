/**
 * "How this ran" — the three steps of a composition run as INFORMATION
 * (feature plan §6.7 d, Amendment 2): the lines and statuses each app
 * renders inside its Diagnostics tab. ONE copy of the wording and of the
 * rule, so both apps say the same thing for the same envelope.
 *
 * This is NOT a diagnostic list: nothing here is an error or a warning, and
 * nothing here enters `envelope.diagnostics` (the Diagnostics tab's count
 * reads that list only). A warning that IS a diagnostic — a retired view
 * that could not be dropped — stays in the diagnostics list above this
 * section; here it is only counted in `dropped:`.
 */

import { composeReportLine, type ComposeStepsEnvelope, type ComposeTarget, type StepStatus } from "./composeSteps";

export const HOW_IT_RAN_TITLE = "How this ran";

/** The kind of a composition node, as a tab badge and as "How this ran" names it (§6.8 b). */
export type ViewKind = "sqlquery" | "viewDefinition" | "sqlView";
export const VIEW_KIND_LABEL: Record<ViewKind, string> = {
  sqlquery: "SQLQuery",
  viewDefinition: "VD",
  sqlView: "SQLView",
};
/** The kind's full name for a sentence: the tab badge `VD` is short for ViewDefinition. */
const KIND_IN_SENTENCE: Record<ViewKind, string> = { sqlquery: "SQLQuery", viewDefinition: "ViewDefinition", sqlView: "SQLView" };

/** The kinds of a document's views, in document order — what `howItRan` names a view target by. */
export type ViewKinds = ReadonlyArray<ViewKind>;

/**
 * The envelope names the node that ran by its label only; its KIND is read
 * from the document as it was when the run started (the app records the
 * kinds beside the run; the envelope is not extended).
 */
export function kindOfTarget(target: ComposeTarget, viewKinds: ViewKinds): ViewKind {
  if (target.kind === "sqlquery") return "sqlquery";
  return viewKinds[target.index] ?? "viewDefinition";
}

/** "<kind> <label>": how a node is named in a sentence (the tab's accessible name is the same words). */
export function composeNodeName(target: ComposeTarget, targetLabel: string, viewKinds: ViewKinds): string {
  const kind = kindOfTarget(target, viewKinds);
  return kind === "sqlquery" ? "SQLQuery" : `${KIND_IN_SENTENCE[kind]} ${targetLabel}`;
}

/**
 * A run that never reached the worker's answer (the request itself threw):
 * the same node, reported as "could not run", with NO step of the previous
 * run left standing (REV-103). The rows of the last good run are kept by the
 * caller; this is only the detail.
 */
export function thrownRun(steps: ComposeStepsEnvelope | null, target: ComposeTarget, targetLabel: string, message: string): ComposeStepsEnvelope {
  const previous = steps?.cache;
  return {
    schema: 1,
    ok: false,
    stop_after: "execute",
    steps: {
      generate: { status: "failed", views: [], sql: null, lint: [], reused: [], regenerated: [], query_reused: false, failed: { error_type: "WorkerError" } },
      create: { status: "not_run", created: [], reused: [], created_labels: [], dropped: [], create_statements: 0, failed: null },
      execute: { status: "failed", target, target_label: targetLabel },
    },
    cache: {
      first_run: true,
      mode: "uncacheable",
      planner_calls: 0,
      wheel: previous?.wheel ?? "",
      engine_generation: previous?.engine_generation ?? 0,
    },
    diagnostics: [{ code: "worker_error", severity: "error", message }],
  };
}

/**
 * The caption of a table that still shows the rows of an earlier, successful
 * run because the last run failed (REV-104): the rows are named by the node
 * and count that produced them, never by the tab that is open now.
 */
export const STALE_ROWS_PREFIX = "Rows from the previous successful run";
export function staleRowsCaption(label: string, rowCount: number): string {
  return `${STALE_ROWS_PREFIX}: Ran ${label} · ${rowCount} rows`;
}
export const NOT_RUN_YET = "Not run yet.";

/** "ok" | "failed" | "not_run" — the machine value journeys read. */
export const statusOf = (status: string | undefined): StepStatus => (status === "ok" || status === "failed" ? status : "not_run");

export interface HowItRan {
  /** `compose-step-generate` (`data-status` = generate.status). */
  generate: { status: StepStatus; line: string };
  /** Each view of the plan: label + the planner's own `CREATE OR REPLACE VIEW` text. */
  createSql: Array<{ label: string; create_sql: string }>;
  /** `compose-step-create` (`data-status` = create.status). */
  create: {
    status: StepStatus;
    line: string;
    /** `compose-create-list` / `compose-create-summary`: the views the engine holds, with their columns. */
    held: Array<{ label: string; columns: string[] }>;
    summary: string;
  };
  /** `compose-step-execute` (`data-status` = execute.status). */
  execute: { status: StepStatus; line: string };
  /** `compose-cache-report`: the one report line, text unchanged. */
  report: string;
  firstRun: boolean;
}

export function howItRan(steps: ComposeStepsEnvelope, viewKinds: ViewKinds = []): HowItRan {
  const { generate, create, execute } = steps.steps;
  const reusedOrRegenerated =
    `${statusOf(generate.status)} · ${generate.reused.length} reused · ${generate.regenerated.length} regenerated` +
    // "+ query" only when the query was part of the run (a view target never requests it, §6.7 b).
    (execute.target.kind === "sqlquery" && !generate.query_reused ? " + query" : "") +
    ` · planner calls: ${steps.cache.planner_calls}`;
  // The same label can be planned by several blocks (an SQLView pulling in a top-level view).
  const held = new Map<string, string[]>();
  for (const c of create.created) if (!held.has(c.label)) held.set(c.label, c.columns);
  const holds = `DuckDB-WASM holds ${held.size} views${create.reused.length ? ` · ${create.reused.length} verified present` : ""}${
    create.create_statements ? ` · ${create.create_statements} created` : ""
  }`;
  const createLine = `② Create — ${statusOf(create.status)} · ${holds} · dropped: ${create.dropped.length}`;
  return {
    generate: { status: statusOf(generate.status), line: `① Generate — ${reusedOrRegenerated}` },
    createSql: generate.views.map((v) => ({ label: v.label, create_sql: v.create_sql })),
    create: {
      status: statusOf(create.status),
      line: createLine,
      held: [...held.entries()].map(([label, columns]) => ({ label, columns })),
      summary: create.status === "not_run" ? "Create has not run — no view is in the engine yet." : holds,
    },
    execute: {
      status: statusOf(execute.status),
      line: `③ Execute — ${statusOf(execute.status)}${execute.status === "ok" ? ` · ${execute.row_count} rows` : ""} · ${composeNodeName(
        execute.target,
        execute.target_label,
        viewKinds,
      )}`,
    },
    report: composeReportLine(steps),
    firstRun: steps.cache.first_run,
  };
}
