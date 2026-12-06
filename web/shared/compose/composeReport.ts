/**
 * "How this ran" — the three steps of a composition run as INFORMATION
 * (feature plan §6.7 d, Amendment 2): the lines and statuses each app
 * renders under its SQL tab. ONE copy of the wording and of the rule, so
 * both apps say the same thing for the same envelope.
 *
 * This is NOT a diagnostic list: nothing here is an error or a warning, and
 * nothing here enters `envelope.diagnostics` (the notice block in the
 * results reads that list only). A warning that IS a diagnostic — a retired
 * view that could not be dropped — stays in the notice block above the
 * table; here it is only counted in `dropped:`.
 *
 * Vocabulary (plan §6.9 b): a node is a View or a Query — never SQLQuery,
 * SQLView or ViewDefinition as a label the UI writes.
 */

import { composeReportLine, type ComposeStepsEnvelope, type ComposeTarget, type StepStatus } from "./composeSteps";
import { NODE_KIND_LABEL, nodeName, NOT_RUN_YET, rows, type NodeKind, type NodeRef } from "./composeStatus";

export { NOT_RUN_YET };
export { NODE_KIND_LABEL };
export type { NodeKind, NodeRef };

export const HOW_IT_RAN_TITLE = "How this ran";

/** The kinds of a document's nodes, in document order — what `howItRan` names a view target by. */
export type ViewKinds = ReadonlyArray<NodeKind>;

/**
 * The envelope names the node that ran by its label only; its KIND is read
 * from the document as it was when the run started (the app records the
 * kinds beside the run; the envelope is not extended).
 */
export function kindOfTarget(target: ComposeTarget, viewKinds: ViewKinds): NodeKind {
  if (target.kind === "sqlquery") return "query";
  return viewKinds[target.index] ?? "view";
}

/**
 * "<Kind> <label>": how a node is named in a sentence (the tab's accessible
 * name is the same words). The envelope carries no label for the SQLQuery
 * target, so the app passes it (`queryLabel`); without one the kind alone.
 */
export function composeNodeName(target: ComposeTarget, targetLabel: string, viewKinds: ViewKinds, queryLabel?: string): string {
  const kind = kindOfTarget(target, viewKinds);
  // The SQLQuery target's `target_label` is the word "SQLQuery", not a label: the app passes it.
  return target.kind === "sqlquery" ? (queryLabel === undefined ? NODE_KIND_LABEL.query : nodeName({ kind, label: queryLabel })) : nodeName({ kind, label: targetLabel });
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


/** "ok" | "failed" | "not_run" — the machine value journeys read. */
export const statusOf = (status: string | undefined): StepStatus => (status === "ok" || status === "failed" ? status : "not_run");

export interface HowItRan {
  /** `compose-step-generate` (`data-status` = generate.status). */
  generate: { status: StepStatus; line: string };
  /** Each view of the plan: label + the statement that RAN (`executed_sql`), falling back to the plan's own text. */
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
  /**
   * `compose-remote-source`: one VISIBLE line per remote file the run read through a table (owner,
   * 2026-12-04 — the once-per-session read is a step a person can see, not an invisible optimisation).
   */
  sources: Array<{ url: string; status: "materialised" | "reused"; origin?: "cache" | "network"; line: string }>;
  /**
   * One visible line per plan view the run held as a session TABLE (owner, 2026-12-04): the expensive
   * dependency work — a deduplicated, supplement-merged concept map, a source View over the loaded
   * data — happens once and later runs read the table.
   */
  sessionTables: Array<{ label: string; status: "held" | "reused"; line: string }>;
  /** `compose-cache-report`: the one report line, text unchanged. */
  report: string;
  firstRun: boolean;
}

/** "27.0 MB" — a file size as a person reads it (decimal units, the ones the server's own descriptor uses). */
export function fileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "unknown size";
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  if (bytes >= 1000) return `${(bytes / 1000).toFixed(1)} kB`;
  return `${bytes} B`;
}

/**
 * What the run says about one session table (owner, 2026-12-04): which View or Query the table holds, how
 * many rows it has, and whether this run built it or read it. The map node's `SELECT DISTINCT` over 3.3 M
 * rows is the work this names — once per session, never once per query.
 */
/**
 * One visible line per plan view the run read as a session TABLE (owner, 2026-12-04: "precompute the
 * remote map ONCE, not per query"; owner, 2026-12-05: the first run of a session is the slow one and the
 * app must SAY why). So a build states its own cost — `precomputed once in 26.4 s` — and every later run
 * says the table was reused: the run's status line is the run's, and this line is the one-time work's.
 */
export function sessionTableLine(table: { label: string; status: string; rows: number; ms?: number; source?: "rebuilt" | "cache"; notes?: string[] }): string {
  const what = `${table.label} (${rows(table.rows)})`;
  const withNotes = (line: string) => (table.notes && table.notes.length > 0 ? `${line} · ${table.notes.join("; ")}` : line);
  if (table.status !== "held") return withNotes(`Held ${what} as a session table — reused for this session`);
  const took = typeof table.ms === "number" && Number.isFinite(table.ms) ? ` in ${(table.ms / 1000).toFixed(1)} s` : "";
  // Owner batch 8, item C: a table rebuilt from the browser's stored bytes says so — a warm session and a
  // cold one must be distinguishable from the run's own line, not from a console. A cache that merely did
  // not work rides the same line as a note (never silence).
  if (table.source === "cache") {
    return withNotes(`Held ${what} as a session table — from cache (built table)${took}; later runs of this session read the table`);
  }
  return withNotes(`Held ${what} as a session table — precomputed once${took}; later runs of this session read the table`);
}

/**
 * What the run says about one remote source: the file's nodes, its release and size, and whether this run
 * read it or reused the session's copy. Owner's wording (2026-12-04): "Loaded remote source
 * omop_conceptmap (2026.11.16.1, 27.0 MB) — reused for this session".
 */
/**
 * One visible line per remote file the run read through a table — and, since 2026-12-05, WHERE the bytes
 * came from: `from cache` (the browser cache held a copy, re-verified) or `from network` (this run
 * downloaded it through our own fetch). Both are verified against the document's pin, which is the only
 * way these bytes are allowed to reach the engine; `note` carries anything a person should see about the
 * cache (unavailable, damaged entry dropped, write refused) so a cache that merely did not work is never
 * invisible.
 */
export function remoteSourceLine(source: { labels: string[]; release: string; size_bytes: number; status: string; origin?: "cache" | "network"; note?: string; ms?: number }): string {
  const what = `${source.labels.join(", ")} (${source.release}, ${fileSize(source.size_bytes)})`;
  // Owner batch 9 (2026-12-05): a file loaded when the workspace OPENED states what that load cost, in the
  // same words a held session table uses (`precomputed once in N s`). A run's own line has no `ms` and is
  // unchanged.
  const took = typeof source.ms === "number" && Number.isFinite(source.ms) ? ` — precomputed once in ${(source.ms / 1000).toFixed(1)} s` : "";
  const line =
    source.status === "reused"
      ? `Loaded remote source ${what} — reused for this session`
      : source.origin === "cache"
        ? `Loaded remote source ${what} — from cache (verified against the pin)${took}, and later runs of this session reuse it`
        : `Loaded remote source ${what} — from network (verified against the pin)${took}, and later runs of this session reuse it`;
  return source.note ? `${line} · ${source.note}` : line;
}

export function howItRan(steps: ComposeStepsEnvelope, viewKinds: ViewKinds = [], queryLabel?: string): HowItRan {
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
    // A failed Generate names the planner's error type (it quotes Python — the one place the spec's class names appear).
    generate: { status: statusOf(generate.status), line: `① Generate — ${reusedOrRegenerated}${generate.failed ? ` · ${generate.failed.error_type}` : ""}` },
    // Owner batch 9 (2026-12-05): the statement each view was CREATED with is the one that ran — a declared
    // remote read points at the session's table (`executed_sql`), not at the authored `read_parquet('<url>')`.
    // The authored form of the whole run is reachable in the SQL tab's toggle.
    createSql: generate.views.map((v) => ({ label: v.label, create_sql: v.executed_sql ?? v.create_sql })),
    create: {
      status: statusOf(create.status),
      line: createLine,
      held: [...held.entries()].map(([label, columns]) => ({ label, columns })),
      summary: create.status === "not_run" ? "Create has not run — no view is in the engine yet." : holds,
    },
    execute: {
      status: statusOf(execute.status),
      line: `③ Execute — ${statusOf(execute.status)}${execute.status === "ok" ? ` · ${rows(execute.row_count ?? 0)}` : ""} · ${composeNodeName(
        execute.target,
        execute.target_label,
        viewKinds,
        queryLabel,
      )}`,
    },
    sources: (steps.sources ?? []).map((source) => ({ url: source.url, status: source.status, origin: source.origin, line: remoteSourceLine(source) })),
    sessionTables: (steps.session_tables ?? []).map((t) => ({ label: t.label, status: t.status, source: t.source, line: sessionTableLine(t) })),
    report: composeReportLine(steps),
    firstRun: steps.cache.first_run,
  };
}
