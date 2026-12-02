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

import { composeReportLine, type ComposeStepsEnvelope, type StepStatus } from "./composeSteps";

export const HOW_IT_RAN_TITLE = "How this ran";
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

export function howItRan(steps: ComposeStepsEnvelope): HowItRan {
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
      line: `③ Execute — ${statusOf(execute.status)}${execute.status === "ok" ? ` · ${execute.row_count} rows` : ""} · ${
        execute.target.kind === "view" ? "view " : ""
      }${execute.target_label}`,
    },
    report: composeReportLine(steps),
    firstRun: steps.cache.first_run,
  };
}
