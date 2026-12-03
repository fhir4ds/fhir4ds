/**
 * The three observable steps of a composition run — GENERATE, CREATE,
 * EXECUTE — as one pure reducer over an injected planner and engine, so a
 * unit test can prove the exact SQL handed to the engine and every row of
 * the stale-hit matrix (feature plan §6.1, §6.6 d, §8.5) without a browser.
 *
 * Rules the reducer enforces (plan §6.2, §6.4):
 *
 *  - GENERATE makes no engine call. Every call recomputes every cache key
 *    from the CURRENT artifacts; a block is reused only when its inputs are
 *    identical, and the planner is asked once, for the stale parts only.
 *    On any surprise the run is planned in full by Python and nothing is
 *    written to the cache (INV-11). A cache hit changes only the report
 *    fields; `views`, `sql`, `created`, `columns`, `rows` are what a fresh
 *    run returns (INV-10).
 *  - CREATE: drop exactly the RETIRED labels of this composition, then for
 *    every view of the plan in plan order reuse it iff the engine map holds
 *    (its label, its block's key) with THIS view's exact statement AND the
 *    engine answers its column probe — otherwise apply the planner's
 *    `create_sql` verbatim and read the columns back (INV-5). The map keeps
 *    one record per (label, block key) because Python repeats a label across
 *    blocks when an SQLView pulls in a view that is also top-level. The first failing CREATE stops the run;
 *    EXECUTE does not run; a failing statement is never recorded present.
 *  - EXECUTE: the TARGET's statement always runs (plan §6.7). The target
 *    is the node the user is on — the SQLQuery, or one top-level view at
 *    document index `i`. A view target scopes GENERATE to ITS block (the
 *    planner is asked `parts=[i]` only when that block's key is stale, and
 *    `"query"` is never requested), CREATEs that block in plan order with NO
 *    DROP (a partial plan cannot say which labels are retired, B-3), and
 *    runs the view's own `sql` (B-2). The target selects which cached
 *    entries are read; it is an input to no key (S-20/S-21). Result rows
 *    are never cached (A-1).
 *
 * Nothing here builds SQL: every statement is the planner's own text.
 */

import { computeKeys, type ComposeCache, type EngineMapRecord, type LintItem, type PlannedViewJson } from "./composeCache";
import type { ComposePlanner, FullPlan, PartsPlan, PlannerFailure } from "./composePython";

export type StopAfter = "generate" | "create" | "execute";
export type StepStatus = "ok" | "failed" | "not_run";
export type CacheMode = "all-cached" | "partial" | "full" | "uncacheable";

/** What a run executes (plan §6.7 a): the SQLQuery, or the view at document index `i`. */
export type ComposeTarget = { kind: "sqlquery" } | { kind: "view"; index: number };

export const SQLQUERY_TARGET: ComposeTarget = { kind: "sqlquery" };

/**
 * `target` of a compose request at the worker boundary, checked against the
 * document it runs (the `readMeasureReportsRequest` pattern, shared by both
 * apps): `{kind: "sqlquery"}` or `{kind: "view", index}` with `index` an
 * integer in `0..viewCount-1`; anything else is a sentence naming the
 * problem, which the worker turns into a typed `ComposeRequestInvalid`.
 */
export function readComposeTarget(value: unknown, viewCount: number): ComposeTarget | string {
  const problem = (detail: string) =>
    `target must be {kind: "sqlquery"} or {kind: "view", index} with index an integer in 0..${viewCount - 1} (the document has ${viewCount} view(s)) — ${detail}.`;
  const shown = JSON.stringify(value) ?? String(value);
  if (typeof value !== "object" || value === null || Array.isArray(value)) return problem(`got ${shown}`);
  const { kind, index } = value as { kind?: unknown; index?: unknown };
  if (kind === "sqlquery") return { kind: "sqlquery" };
  if (kind !== "view") return problem(`kind must be "sqlquery" or "view"; got ${JSON.stringify(kind) ?? String(kind)}`);
  if (typeof index !== "number" || !Number.isInteger(index)) return problem(`index must be an integer; got ${JSON.stringify(index) ?? String(index)}`);
  if (index < 0 || index >= viewCount) return problem(`index ${index} is outside 0..${viewCount - 1}`);
  return { kind: "view", index };
}

/**
 * The node a compose request runs, in a model-v3 document (Amendment 4: any
 * node is a target — there is no primary): its index in `doc.nodes`. Checked
 * at each app's worker boundary, before anything runs.
 */
export interface NodeTarget {
  kind: "node";
  index: number;
}

/** `target` of a compose request, checked against the document it runs (the `readMeasureReportsRequest` pattern): a sentence names the problem. */
export function readNodeTarget(value: unknown, nodeCount: number): NodeTarget | string {
  const problem = (detail: string) =>
    `target must be {kind: "node", index} with index an integer in 0..${nodeCount - 1} (the workspace has ${nodeCount} Views and Queries) — ${detail}.`;
  const shown = JSON.stringify(value) ?? String(value);
  if (typeof value !== "object" || value === null || Array.isArray(value)) return problem(`got ${shown}`);
  const { kind, index } = value as { kind?: unknown; index?: unknown };
  if (kind !== "node") return problem(`kind must be "node"; got ${JSON.stringify(kind) ?? String(kind)}`);
  if (typeof index !== "number" || !Number.isInteger(index)) return problem(`index must be an integer; got ${JSON.stringify(index) ?? String(index)}`);
  if (index < 0 || index >= nodeCount) return problem(`index ${index} is outside 0..${nodeCount - 1}`);
  return { kind: "node", index };
}

/**
 * The step runner's target for ONE node's own Library (plan §6.9 f): a Query
 * is the Library's SQLQuery; a View is the single `relatedArtifact` (index
 * 0) of its run-only Library.
 */
export function composeTargetOfNode(node: { kind: string }): ComposeTarget {
  return node.kind === "view" ? { kind: "view", index: 0 } : { kind: "sqlquery" };
}

/** Display name of a target: "SQLQuery" or the view's label. */
export function composeTargetLabel(target: ComposeTarget, viewLabel: (index: number) => string): string {
  return target.kind === "sqlquery" ? "SQLQuery" : viewLabel(target.index);
}

export interface Diagnostic {
  code: string;
  severity?: string;
  message: string;
  detail?: string | null;
  location?: unknown;
  [key: string]: unknown;
}

/**
 * The engine that holds the data (DuckDB-WASM in an app; a fake in tests).
 * Each method throws on failure — the reducer turns throws into typed,
 * attributed failures; nothing is swallowed.
 */
export interface ComposeEngine {
  /** Apply a statement (DDL / staging). */
  exec(sql: string): Promise<void>;
  /** The presence probe: the view's columns, or a throw when it is not there. */
  probeColumns(sql: string): Promise<string[]>;
  /**
   * Run the query body. `truncated` is true when the engine kept back rows of a
   * larger result (an app's row cap); the run says so, it never shows fewer silently.
   */
  query(sql: string): Promise<{ columns: string[]; rows: Array<Record<string, unknown>>; truncated?: boolean }>;
}

export interface CacheReport {
  first_run: boolean;
  mode: CacheMode;
  planner_calls: number;
  wheel: string;
  engine_generation: number;
}

export interface GenerateStep {
  status: StepStatus;
  views: Array<{ label: string; resource: string; create_sql: string }>;
  sql: string | null;
  lint: Diagnostic[];
  /** Labels of the top-level entries served from the cache / planned afresh. */
  reused: string[];
  regenerated: string[];
  query_reused: boolean;
  failed: { error_type: string } | null;
}

export interface CreateStep {
  status: StepStatus;
  /** EVERY view of the plan, created or verified present, with its columns. */
  created: Array<{ label: string; columns: string[] }>;
  /** Distinct labels verified present without a CREATE in this run. */
  reused: string[];
  /** Distinct labels whose create_sql this run applied. */
  created_labels: string[];
  dropped: string[];
  create_statements: number;
  failed: { label: string | null; resource: string | null; error_type: string } | null;
}

export interface ExecuteStep {
  status: StepStatus;
  columns?: string[];
  row_count?: number;
  /** The node this run targeted (the request's `target`). */
  target: ComposeTarget;
  /** "SQLQuery", or the target view's label as the document had it when the run started. */
  target_label: string;
  /** True when rows were kept back by the engine's row cap (see the run's diagnostic). */
  truncated?: boolean;
}

export interface ComposeStepsEnvelope {
  schema: 1;
  ok: boolean;
  stop_after: StopAfter;
  steps: { generate: GenerateStep; create: CreateStep; execute: ExecuteStep };
  cache: CacheReport;
  /** Display only: each create_sql, then the query. */
  sql?: string;
  columns?: string[];
  rows?: Array<Record<string, unknown>>;
  diagnostics: Diagnostic[];
}

export type { ComposePlanner };

export interface StepInput {
  stop_after: StopAfter;
  composition_id: string;
  library: Record<string, unknown>;
  deps: Record<string, unknown>;
  /** canonical → physical table (built by the app from each view's `source`). */
  tables: Record<string, string>;
  /**
   * Every label the DOCUMENT plans — each node's, whatever node this run
   * targets. A Query-target run plans one node's reachable set only, so a
   * sibling node's view is not in that plan yet is not retired either;
   * without this list the retired-label pass would drop it. Absent: the plan
   * is the whole document (a Library planned in full).
   */
  document_labels?: string[];
  cache: ComposeCache;
  wheelTag: string;
  engine_generation: number;
  planner: ComposePlanner;
  /** Required unless stop_after is "generate". */
  engine?: ComposeEngine;
  /** App data staging, run before CREATE and before EXECUTE (data is never cached). */
  stage?: () => Promise<void>;
  lintToDiagnostic: (item: LintItem) => Diagnostic;
  /** What the run executes; the SQLQuery when omitted (plan §6.7 a). */
  target?: ComposeTarget;
  /**
   * For each label of the plan, the remote files its SQL reads (R23,
   * `composeRemoteReads`). When Execute fails, the failure names them.
   */
  remote_reads?: Record<string, string[]>;
}

function plannerDiag(d: PlannerFailure["diagnostic"] | undefined, fallback: string): Diagnostic {
  return d ? { ...d } : { code: "evaluation_error", message: fallback };
}

/** Turn a rejection into the failure pair, whatever shape it arrived in. */
function asFailure(err: unknown, fallbackType: string): PlannerFailure {
  if (typeof err === "object" && err !== null && "diagnostic" in err && "error_type" in err) {
    return err as PlannerFailure;
  }
  return {
    error_type: fallbackType,
    diagnostic: { code: "evaluation_error", message: err instanceof Error ? err.message : String(err) },
  };
}

function engineMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export async function runComposeSteps(input: StepInput): Promise<ComposeStepsEnvelope> {
  const { stop_after, composition_id, library, deps, tables, cache, planner } = input;
  const entries = Array.isArray(library.relatedArtifact) ? (library.relatedArtifact as Array<{ label: string }>) : [];
  // The target is checked BEFORE anything runs: a bad one is a typed failure, never a planner call.
  const readTarget = readComposeTarget(input.target ?? SQLQUERY_TARGET, entries.length);
  if (typeof readTarget === "string") {
    return composeFailure({
      stop_after,
      wheel: input.wheelTag,
      engine_generation: input.engine_generation,
      error_type: "ComposeRequestInvalid",
      code: "compose_request_invalid",
      message: readTarget,
    });
  }
  const target = readTarget;
  const targetLabel = composeTargetLabel(target, (i) => String(entries[i]?.label));
  const namespace = `${input.wheelTag}‖${input.engine_generation}`;
  cache.bind(namespace);

  const envelope: ComposeStepsEnvelope = {
    schema: 1,
    ok: true,
    stop_after,
    steps: {
      generate: {
        status: "not_run",
        views: [],
        sql: null,
        lint: [],
        reused: [],
        regenerated: [],
        query_reused: false,
        failed: null,
      },
      create: { status: "not_run", created: [], reused: [], created_labels: [], dropped: [], create_statements: 0, failed: null },
      execute: { status: "not_run", target, target_label: target.kind === "view" ? String(entries[target.index]?.label) : "SQLQuery" },
    },
    cache: { first_run: true, mode: "full", planner_calls: 0, wheel: input.wheelTag, engine_generation: input.engine_generation },
    diagnostics: [],
  };
  const { generate, create, execute } = envelope.steps;
  const artifacts = { library, deps, tables };

  // ---- GENERATE ----------------------------------------------------------
  /** Plan-order views, each with the key of the block it came from (null: never reused). */
  let planViews: Array<{ view: PlannedViewJson; blockKey: string | null }> = [];
  let querySql: string;
  let queryLint: LintItem[];
  let labels: string[] = [];

  const keys = computeKeys(library, deps, tables, namespace);
  const entryLabels = entries.map((e) => String(e?.label));

  const viewTarget = target.kind === "view" ? target : null;
  try {
    if (viewTarget) {
      // Scoped to the target's block; the query is never requested (§6.7 b).
      querySql = "";
      queryLint = [];
      const label = entryLabels[viewTarget.index];
      if (keys.ok) {
        const key = keys.blockKeys[viewTarget.index];
        let block = cache.getBlock(key);
        if (block) {
          envelope.cache.mode = "all-cached";
          generate.reused = [label];
        } else {
          const planned: PartsPlan = await planner.parts([viewTarget.index], artifacts);
          envelope.cache.planner_calls += 1;
          cache.putBlock(key, planned.views);
          block = cache.getBlock(key)!;
          envelope.cache.mode = "full";
          generate.regenerated = [label];
        }
        planViews = block.views.map((view) => ({ view, blockKey: key }));
        envelope.cache.first_run = generate.regenerated.length > 0;
      } else {
        envelope.cache.mode = "uncacheable";
        envelope.cache.first_run = true;
        generate.regenerated = [label];
        const planned: PartsPlan = await planner.parts([viewTarget.index], artifacts);
        envelope.cache.planner_calls += 1;
        planViews = planned.views.map((view) => ({ view, blockKey: null }));
      }
      if (planViews.filter(({ view }) => view.label === label).length !== 1) {
        // The block ends with the entry itself, after everything it pulls in.
        throw new Error(`the planner's block for "${label}" does not hold exactly one view of that label`);
      }
    } else if (keys.ok) {
      const cachedBlocks = keys.blockKeys.map((key) => cache.getBlock(key));
      const cachedQuery = cache.getQuery(keys.queryKey);
      const stale = cachedBlocks.map((hit, i) => (hit === undefined ? i : -1)).filter((i) => i >= 0);
      let planned: PartsPlan | null = null;
      if (stale.length > 0 || !cachedQuery) {
        const parts: Array<number | "query"> = [...stale];
        if (!cachedQuery) parts.push("query");
        planned = await planner.parts(parts, artifacts);
        envelope.cache.planner_calls += 1;
        // Group the fresh views per block (they arrive contiguous, in request order).
        const fresh = stale.map((i) => ({ key: keys.blockKeys[i], views: [] as PlannedViewJson[] }));
        const byIndex = new Map(stale.map((i, position) => [i, fresh[position]] as const));
        for (const view of planned.views) byIndex.get(view.root_index)!.views.push(view);
        for (const block of fresh) cache.putBlock(block.key, block.views);
        if (!cachedQuery && planned.sql !== undefined) {
          cache.putQuery({ key: keys.queryKey, sql: planned.sql, lint: planned.lint ?? [] });
        }
      }
      planViews = keys.blockKeys.flatMap((key) =>
        (cache.getBlock(key)?.views ?? []).map((view) => ({ view, blockKey: key })),
      );
      const query = cache.getQuery(keys.queryKey);
      querySql = query!.sql;
      queryLint = query!.lint;
      generate.reused = entryLabels.filter((_, i) => cachedBlocks[i] !== undefined);
      generate.regenerated = entryLabels.filter((_, i) => cachedBlocks[i] === undefined);
      generate.query_reused = cachedQuery !== undefined;
      envelope.cache.mode =
        planned === null ? "all-cached" : generate.reused.length === 0 ? "full" : "partial";
      envelope.cache.first_run = generate.reused.length === 0 && !generate.query_reused;
    } else {
      envelope.cache.mode = "uncacheable";
      envelope.cache.first_run = true;
      generate.regenerated = entryLabels;
      const full: FullPlan = await planner.full(artifacts);
      envelope.cache.planner_calls += 1;
      planViews = full.views.map((view) => ({ view, blockKey: null }));
      querySql = full.sql;
      queryLint = full.lint;
    }
  } catch (err) {
    const failure = asFailure(err, "PlannerFailure");
    generate.status = "failed";
    generate.failed = { error_type: failure.error_type };
    envelope.ok = false;
    envelope.diagnostics.push(plannerDiag(failure.diagnostic, "the planner failed"));
    return envelope;
  }

  generate.status = "ok";
  generate.views = planViews.map(({ view }) => ({ label: view.label, resource: view.resource, create_sql: view.create_sql }));
  /** What Execute runs: the query body, or the target view's own planner text (B-2). */
  const statement = viewTarget
    ? planViews.find(({ view }) => view.label === targetLabel)!.view.sql
    : querySql;
  generate.sql = viewTarget ? null : querySql;
  generate.lint = viewTarget ? [] : queryLint.map(input.lintToDiagnostic);
  envelope.diagnostics.push(...generate.lint);
  labels = planViews.map(({ view }) => view.label);
  envelope.sql = [...planViews.map(({ view }) => view.create_sql), statement].join(";\n\n");
  if (stop_after === "generate") return envelope;

  // ---- CREATE ------------------------------------------------------------
  const engine = input.engine;
  if (!engine) {
    throw new Error(`stop_after "${stop_after}" needs an engine`);
  }
  try {
    await input.stage?.();
  } catch (err) {
    create.status = "failed";
    create.failed = { label: null, resource: null, error_type: "StagingError" };
    envelope.ok = false;
    envelope.diagnostics.push({ code: "evaluation_error", severity: "error", message: engineMessage(err) });
    return envelope;
  }

  // Retired labels: THIS composition's, no longer planned by the document.
  // Never on a view run (B-3): its plan is ONE block and cannot say which of
  // the composition's other labels are retired; a Query run does.
  if (!viewTarget) {
  // A failing DROP is a warning and the entry stays, so the next run retries it.
  const planned = new Set([...labels, ...(input.document_labels ?? [])]);
  const retired = new Set<string>();
  for (const [label, record] of cache.engineEntries()) {
    if (record.compositionId !== composition_id || planned.has(label) || retired.has(label)) continue;
    retired.add(label);
    try {
      await engine.exec(record.dropSql);
      cache.engineDelete(label);
      create.dropped.push(label);
    } catch (err) {
      envelope.diagnostics.push({
        code: "compose_retired_view",
        severity: "warning",
        message: `Could not drop the retired view "${label}" (${engineMessage(err)}); it will be retried on the next run.`,
      });
    }
  }
  }

  create.status = "ok";
  /** This composition's engine record(s) under a label, if any: only those are ever dropped (unit S-23 / probe R3). */
  const ours = (label: string): Array<[string, EngineMapRecord]> =>
    [...cache.engineEntries()].filter(([l, record]) => l === label && record.compositionId === composition_id);
  for (const [position, { view, blockKey }] of planViews.entries()) {
    const held = cache.engineGet(view.label, blockKey);
    // Reuse iff a cacheable plan created this very statement for this block
    // here and the engine still answers for it (identity + presence, INV-5).
    if (held && blockKey !== null && held.createSql === view.create_sql) {
      try {
        create.created.push({ label: view.label, columns: await engine.probeColumns(view.columns_sql) });
        if (!create.reused.includes(view.label)) create.reused.push(view.label);
        continue;
      } catch {
        // The probe failed: the view is gone. Fall through and create it.
      }
    }
    try {
      await engine.exec(view.create_sql);
      const columns = await engine.probeColumns(view.columns_sql);
      cache.engineSet(view.label, { blockKey, compositionId: composition_id, dropSql: view.drop_sql, createSql: view.create_sql });
      create.created.push({ label: view.label, columns });
      create.created_labels.push(view.label);
      create.create_statements += 1;
    } catch (err) {
      // The run stops here. A failed `CREATE OR REPLACE` leaves the engine
      // holding the PREVIOUS definition under that label, and every view
      // AFTER this one that was due for a CREATE keeps ITS previous one too
      // (the loop never reached it). Those definitions differ from what the
      // CURRENT document plans, and a reader of the engine by name would get
      // them without the planner re-checking (RV-A3-01). So FIRST — before
      // anything else can throw (RV-A3-08) — take away every definition this
      // run was about to replace and did not, this composition's only, and
      // say so for each. Nothing stale answers.
      const due = new Set<string>([view.label]);
      for (const later of planViews.slice(position + 1)) {
        if (ours(later.view.label).some(([, record]) => record.createSql !== later.view.create_sql)) due.add(later.view.label);
      }
      for (const label of due) {
        const records = ours(label);
        if (records.length === 0) continue;
        const dropSql = view.label === label ? view.drop_sql : records[0][1].dropSql;
        try {
          await engine.exec(dropSql);
          cache.engineDelete(label);
          envelope.diagnostics.push({
            code: "compose_stale_view_removed",
            severity: "warning",
            message:
              label === view.label
                ? `The view "${label}" could not be re-created; its previous definition was dropped so nothing stale answers under that name.`
                : `The view "${label}" could not be re-created after "${view.label}" failed; its previous definition was dropped so nothing stale answers under that name.`,
          });
        } catch (dropErr) {
          envelope.diagnostics.push({
            code: "compose_stale_view_removed",
            severity: "warning",
            message: `The view "${label}" could not be re-created, and its PREVIOUS definition could not be dropped either (${engineMessage(dropErr)}); it may still answer under that name.`,
          });
        }
      }
      const failure = await planner.wrapCreateFailure(view.label, view.resource, engineMessage(err));
      create.status = "failed";
      create.failed = { label: view.label, resource: view.resource, error_type: failure.error_type };
      envelope.ok = false;
      envelope.diagnostics.push(plannerDiag(failure.diagnostic, "the view could not be created"));
      return envelope;
    }
  }
  if (stop_after === "create") return envelope;

  // ---- EXECUTE -----------------------------------------------------------
  try {
    const result = await engine.query(statement);
    execute.status = "ok";
    execute.target = target;
    execute.target_label = targetLabel;
    execute.columns = result.columns;
    execute.row_count = result.rows.length;
    if (result.truncated) {
      execute.truncated = true;
      envelope.diagnostics.push({
        code: "compose_result_truncated",
        severity: "warning",
        message: `Showing the first ${result.rows.length} rows; the result is larger.`,
      });
    }
    envelope.columns = result.columns;
    envelope.rows = result.rows;
  } catch (err) {
    execute.status = "failed";
    envelope.ok = false;
    // A failure inside a lazy view surfaces HERE, under the node the user ran — not under the
    // node whose SQL failed. So the run says which nodes of this plan read a remote file, and
    // which: a lookup by label (`remote_reads`), never a scan of the error text.
    const readers = remoteReaders(input.remote_reads ?? {}, [...labels, targetLabel]);
    envelope.diagnostics.push({
      code: readers.length > 0 ? "compose_remote_read_failed" : "evaluation_error",
      severity: "error",
      message:
        (readers.length > 0
          ? `${readers.map((r) => `"${r.label}" reads ${r.urls.join(", ")}`).join("; ")} — that file could not be read (is the server reachable, and is this page's origin allowed?). `
          : "") + engineMessage(err),
    });
  }
  return envelope;
}

/** The distinct (label, urls) among `labels` that read a remote file, in plan order. */
function remoteReaders(remoteReads: Record<string, string[]>, labels: string[]): Array<{ label: string; urls: string[] }> {
  const out: Array<{ label: string; urls: string[] }> = [];
  for (const label of labels) {
    const urls = remoteReads[label];
    if (!urls || urls.length === 0 || out.some((r) => r.label === label)) continue;
    out.push({ label, urls });
  }
  return out;
}

/** A run that failed BEFORE the planner ran (shape, source, data prerequisites): no step ran. */
export function composeFailure(input: {
  stop_after: StopAfter;
  wheel: string;
  engine_generation: number;
  error_type: string;
  code: string;
  message: string;
  reports?: { missing: boolean; stale: boolean; evaluated_at?: string };
  target?: ComposeTarget;
  target_label?: string;
}): ComposeStepsEnvelope {
  const target = input.target ?? SQLQUERY_TARGET;
  return {
    schema: 1,
    ok: false,
    stop_after: input.stop_after,
    steps: {
      generate: { status: "failed", views: [], sql: null, lint: [], reused: [], regenerated: [], query_reused: false, failed: { error_type: input.error_type } },
      create: { status: "not_run", created: [], reused: [], created_labels: [], dropped: [], create_statements: 0, failed: null },
      execute: { status: "not_run", target, target_label: input.target_label ?? "SQLQuery" },
    },
    cache: { first_run: true, mode: "uncacheable", planner_calls: 0, wheel: input.wheel, engine_generation: input.engine_generation },
    ...(input.reports ? { reports: input.reports } : {}),
    diagnostics: [{ code: input.code, severity: "error", message: input.message }],
  };
}

/**
 * One line from the envelope's report fields — what was reused, what was
 * regenerated, how many planner calls and CREATE statements (counters only,
 * never a clock). The same text in every app, so the journeys assert one shape.
 */
export function composeReportLine(steps: ComposeStepsEnvelope | null): string {
  if (!steps) return "Not run yet.";
  const g = steps.steps.generate;
  const c = steps.steps.create;
  const parts = [
    steps.cache.first_run ? "First run" : "Re-run",
    `${g.reused.length} reused`,
    // "+ query" only when the query was part of the run (a view target never requests it, §6.7 b).
    `${g.regenerated.length} regenerated${!g.query_reused && steps.steps.execute.target.kind === "sqlquery" ? " + query" : ""}`,
    `planner calls: ${steps.cache.planner_calls}`,
    `CREATE statements: ${c.create_statements}`,
    `dropped: ${c.dropped.length}`,
  ];
  if (steps.cache.mode === "uncacheable") parts.push("(not cacheable: Python planned it in full)");
  return parts.join(" · ");
}
