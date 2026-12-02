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
 *  - EXECUTE: the query always runs. Result rows are never cached (A-1).
 *
 * Nothing here builds SQL: every statement is the planner's own text.
 */

import { computeKeys, type ComposeCache, type LintItem, type PlannedViewJson } from "./composeCache";
import type { ComposePlanner, FullPlan, PartsPlan, PlannerFailure } from "./composePython";

export type StopAfter = "generate" | "create" | "execute";
export type StepStatus = "ok" | "failed" | "not_run";
export type CacheMode = "all-cached" | "partial" | "full" | "uncacheable";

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
  /** Run the query body. */
  query(sql: string): Promise<{ columns: string[]; rows: Array<Record<string, unknown>> }>;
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
  cache: ComposeCache;
  wheelTag: string;
  engine_generation: number;
  planner: ComposePlanner;
  /** Required unless stop_after is "generate". */
  engine?: ComposeEngine;
  /** App data staging, run before CREATE and before EXECUTE (data is never cached). */
  stage?: () => Promise<void>;
  lintToDiagnostic: (item: LintItem) => Diagnostic;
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
      execute: { status: "not_run" },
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
  const entries = Array.isArray(library.relatedArtifact) ? (library.relatedArtifact as Array<{ label: string }>) : [];
  const entryLabels = entries.map((e) => String(e?.label));

  try {
    if (keys.ok) {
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
  generate.sql = querySql;
  generate.lint = queryLint.map(input.lintToDiagnostic);
  envelope.diagnostics.push(...generate.lint);
  labels = planViews.map(({ view }) => view.label);
  envelope.sql = [...planViews.map(({ view }) => view.create_sql), querySql].join(";\n\n");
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

  // Retired labels: THIS composition's, no longer in the plan. A failing
  // DROP is a warning and the entry stays, so the next run retries it.
  const planned = new Set(labels);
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

  create.status = "ok";
  for (const { view, blockKey } of planViews) {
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
    const result = await engine.query(querySql);
    execute.status = "ok";
    execute.columns = result.columns;
    execute.row_count = result.rows.length;
    envelope.columns = result.columns;
    envelope.rows = result.rows;
  } catch (err) {
    execute.status = "failed";
    envelope.ok = false;
    envelope.diagnostics.push({ code: "evaluation_error", severity: "error", message: engineMessage(err) });
  }
  return envelope;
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
}): ComposeStepsEnvelope {
  return {
    schema: 1,
    ok: false,
    stop_after: input.stop_after,
    steps: {
      generate: { status: "failed", views: [], sql: null, lint: [], reused: [], regenerated: [], query_reused: false, failed: { error_type: input.error_type } },
      create: { status: "not_run", created: [], reused: [], created_labels: [], dropped: [], create_statements: 0, failed: null },
      execute: { status: "not_run" },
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
    `${g.regenerated.length} regenerated${g.query_reused ? "" : " + query"}`,
    `planner calls: ${steps.cache.planner_calls}`,
    `CREATE statements: ${c.create_statements}`,
    `dropped: ${c.dropped.length}`,
  ];
  if (steps.cache.mode === "uncacheable") parts.push("(not cacheable: Python planned it in full)");
  return parts.join(" · ");
}
