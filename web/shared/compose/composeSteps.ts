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
import { sessionSignatures } from "./composeSqlRefs";
import { CONCEPT_MAP_TABLE, readsConceptMap, type ConceptTranslationReport } from "./conceptMap";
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
  /**
   * The plan's views: `create_sql` is the statement the engine applied, which — since the concept map is
   * a TABLE the app resolves rather than a file a statement reads — is always the document's own text.
   */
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

/** `"<name>"`, doubling any quote in it — the SQL identifier a plan's statements use for a label. */
export function quoteIdentifier(name: string): string {
  return `"${name.replace(/"/g, '""')}"`;
}

/**
 * The plan's views in the order the engine can APPLY them (QA-06-004).
 *
 * `planViews` arrives in DOCUMENT order — a cached run rebuilds it block by block over
 * `relatedArtifact`, and that is the order `plan_sqlquery_parts` answers in. But `CREATE OR REPLACE VIEW`
 * binds its body immediately, so a view whose `joins[].view` target is declared AFTER it cannot be
 * created in that order: the same two nodes, picked in the other order, raised `CatalogException: Table
 * with name lk0 does not exist` and the document was unusable. The planner ranks each view by the order
 * the document's own join edges require (`create_order`, a stable topological sort: a target before its
 * consumer, unrelated nodes untouched), and this applies that rank.
 *
 * The sort is STABLE, so a node's views keep their block order and stay contiguous; a plan with no rank
 * (a planner older than the field) keeps the order it answered in.
 */
function inCreationOrder(
  views: Array<{ view: PlannedViewJson; blockKey: string | null }>,
): Array<{ view: PlannedViewJson; blockKey: string | null }> {
  if (!views.some(({ view }) => typeof view.create_order === "number")) return views;
  return views
    .map((entry, position) => ({ entry, position }))
    .sort((a, b) => {
      const left = typeof a.entry.view.create_order === "number" ? a.entry.view.create_order : a.position;
      const right = typeof b.entry.view.create_order === "number" ? b.entry.view.create_order : b.position;
      return left - right || a.position - b.position;
    })
    .map(({ entry }) => entry);
}

export interface ComposeStepsEnvelope {
  schema: 1;
  ok: boolean;
  stop_after: StopAfter;
  steps: { generate: GenerateStep; create: CreateStep; execute: ExecuteStep };
  cache: CacheReport;
  /**
   * The ONE statement this run executed, display only: the node's own SQL. There is no authored/executed
   * pair any more (owner, 2026-12-05): the concept map is a resolved TABLE, so nothing in the SQL is
   * rewritten for the engine and the text on screen IS what ran.
   */
  sql?: string;
  columns?: string[];
  rows?: Array<Record<string, unknown>>;
  diagnostics: Diagnostic[];
  /**
   * The concept-map translation this run triggered, present ONLY on the run that resolved it (the owner
   * asked for the count once, not per node). A run that reads the same table later says nothing.
   */
  translations?: ConceptTranslationReport;
  /**
   * The plan views this run read as SESSION TABLES (owner, 2026-12-04: "precompute the remote map
   * ONCE, not per query"). `held` = this run built it, `reused` = it was already built for this
   * session — the expensive, session-stable dependency work (a source View over the loaded data, a
   * UNION of five medication Views) therefore happens once, and every run after it reads a table.
   */
  session_tables?: SessionTableViewReport[];
}

/** One planned view read from a session table, as the run reports it. */
export interface SessionTableViewReport {
  label: string;
  status: "held" | "reused";
  rows: number;
  /**
   * How long THIS run spent building it, when it did (`status: "held"`): the one-time cost of the
   * deduplicated, supplement-merged map — the number that explains why the first run of a session is
   * slow and every later one is not (owner, 2026-12-05). Absent for a reused table.
   */
  ms?: number;
}

/**
 * The app's session-table hook (owner, 2026-12-04: the map was rebuilt by every query; "precompute it
 * ONCE"). A planned dependency whose content is a function of the SESSION (the loaded data) is held as a
 * plain TABLE once, and every later run reads it — a source View's FHIRPath flattening happens once, not
 * once per query.
 *
 * `signature` is what makes that safe: the view's own SQL plus the signatures of every planned label its
 * SQL names, folded to a fixpoint so the plan's ORDER cannot blind it (a dependency may be planned after
 * its reader — QA-05B-001). An edited ViewDefinition or a new dataset (the app's session key) changes it,
 * so a stale table is never read — the app rebuilds instead.
 */
export interface SessionTablesInput {
  /** Whether this planned view may be held (the app's rule: session-stable inputs only). */
  reusable: (view: { label: string; sql: string; signature: string }) => boolean;
  /** Hold it — created now, or already held for this session with this signature. A THROW stops the run. */
  hold: (view: { label: string; sql: string; signature: string }) => Promise<{
    status: "held" | "reused";
    rows: number;
    ms?: number;
  }>;
  /**
   * The labels this session currently holds. A Query-target run releases the ones this document no
   * longer plans; a View-target run does not (it plans ONE block and cannot say which of the
   * composition's other labels are retired), so such a table lingers until the next Query run — it is
   * read by nothing in between, so no stale answer is served (QA-05B-003).
   */
  held?: () => string[];
  /** Drop one held table. `true` when it was held and is now gone. */
  release?: (label: string) => Promise<boolean>;
}

/**
 * What `StepInput.translations` needs of the app: guarantee the derived table, and say what resolving it
 * cost when this call did the work.
 */
export interface ConceptTranslationsInput {
  /**
   * Ensure `concept_map_translations` holds this dataset's translations. Resolves it when the session has
   * not, joins an in-flight resolution otherwise, and returns the report ONLY when THIS call resolved it —
   * the owner asked for the count once, not per node. A THROW is a typed failure of the run.
   *
   * `identity` is the content identity of the table the call guarantees: whatever the app's own memo key
   * is (map endpoint, concept map, target system, release, dataset/code set, session). It must be present
   * on every return, INCLUDING a memo hit that resolved nothing — a held table that reads the map is only
   * current for the identity it was built for (QA-05B-002): the map is re-materialised mid-session when a
   * declaration changes, and without the identity a dependent table kept serving the previous concept ids.
   * `undefined` (or a missing hook) means the app cannot vouch for the table, and a view that reads it is
   * not held.
   */
  ensure: () => Promise<{ report?: ConceptTranslationReport; identity?: string | null } | undefined>;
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
   * The app's concept-map hook (owner, 2026-12-05). Present: before CREATE the app guarantees the derived
   * `concept_map_translations` table exists for THIS dataset (collecting codes, translating the misses,
   * materialising it), and the resolution it performs is reported once on this run. Absent: a workspace
   * that declares no `source` — nothing reads the table and nothing is claimed.
   */
  translations?: ConceptTranslationsInput;
  /**
   * The app's SESSION TABLE hook (owner, 2026-12-04). Present: the plan's dependencies that the app
   * calls session-stable are held as plain TABLES once per session and read as tables by every later
   * run (`envelope.session_tables`). Absent: every run re-creates each dependency as a VIEW, exactly as
   * before (the viewing room passes nothing — its resources text changes with no session identity).
   */
  session_tables?: SessionTablesInput;
  /**
   * The ACTIVE node's own label (`composeTargetLabel` says "SQLQuery" for a Query target): what a run
   * names when it reports, so "the node that reads this file" is the person's own name for it.
   */
  target_name?: string;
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
  /** The plan's row bound for a join-bearing view (QA-06-003); null when the plan carries none. */
  let maxViewRows: number | null = null;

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
          maxViewRows = planned.max_view_rows ?? null;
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
        maxViewRows = planned.max_view_rows ?? null;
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
        maxViewRows = planned.max_view_rows ?? null;
        // Group the fresh views per block (they arrive contiguous, in request order).
        const fresh = stale.map((i) => ({ key: keys.blockKeys[i], views: [] as PlannedViewJson[] }));
        const byIndex = new Map(stale.map((i, position) => [i, fresh[position]] as const));
        for (const view of planned.views) {
          // The part plan answers the blocks it was ASKED for (one block ends with each requested view).
          // An answer for another block is a planner contract break, and it must be named as one: a
          // non-null assertion here reported it as "Cannot read properties of undefined" (REV-W-005).
          const block = byIndex.get(view.root_index);
          if (!block) {
            throw new Error(
              `the planner's part plan returned a view for block ${String(view.root_index)}, which was not ` +
                `requested (requested blocks: ${stale.join(", ")}; view "${String(view.label)}")`,
            );
          }
          block.views.push(view);
        }
        for (const block of fresh) cache.putBlock(block.key, block.views);
        if (!cachedQuery && planned.sql !== undefined) {
          cache.putQuery({ key: keys.queryKey, sql: planned.sql, lint: planned.lint ?? [] });
        }
      }
      planViews = keys.blockKeys.flatMap((key) =>
        (cache.getBlock(key)?.views ?? []).map((view) => ({ view, blockKey: key })),
      );
      const query = cache.getQuery(keys.queryKey);
      if (!query) {
        throw new Error(
          `the planner's part plan did not answer the Query; the cache holds no statement for ` +
            `${entryLabels.length} dependency label(s): ${entryLabels.join(", ")}`,
        );
      }
      querySql = query.sql;
      queryLint = query.lint;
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
      maxViewRows = full.max_view_rows ?? null;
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

  // Apply order, not document order: a view whose join target is declared after it can only be created
  // once that target exists (QA-06-004). Stable, so every node keeps its block order.
  planViews = inCreationOrder(planViews);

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
  if (stop_after === "generate") {
    envelope.sql = statement;
    return envelope;
  }

  // ---- CONCEPT MAP TRANSLATIONS ------------------------------------------
  // A node whose SQL reads `concept_map_translations` answers from the terminology server's translations of
  // the codes THIS dataset carries. The app resolves them once per dataset (a cache hit issues no request)
  // and materialises the table; this run only has to guarantee the table exists before any SQL reads it, and
  // to report the resolution ONCE — on the run that performed it (`envelope.translations`), never on the
  // runs that merely read the table afterwards.
  const translate = input.translations;
  /** The content identity of `concept_map_translations` this run guarantees (QA-05B-002), or null. */
  let translationIdentity: string | null = null;
  if (translate) {
    try {
      const resolved = await translate.ensure();
      if (resolved?.report) envelope.translations = resolved.report;
      translationIdentity = resolved?.identity ?? null;
    } catch (err) {
      // Never silent, never a partial map: the run stops, naming the node that needs it and the operation.
      envelope.ok = false;
      create.status = "failed";
      create.failed = { label: input.target_name ?? targetLabel, resource: null, error_type: "ConceptTranslationFailed" };
      // Name the node whose SQL reads the table when the plan already started (GENERATE ran before this), so a
      // dependent table's failure points at the concept map rather than at the table the user clicked.
      const mapper = conceptMapReaders([...planViews.map(({ view }) => ({ label: view.label, sql: view.create_sql })), { label: targetLabel, sql: statement }]);
      const who = mapper.length > 0 ? mapper.map((label) => `"${label}"`).join(", ") : `"${input.target_name ?? targetLabel}"`;
      envelope.diagnostics.push({
        code: "compose_concept_translation_failed",
        severity: "error",
        message: `${who} reads ${CONCEPT_MAP_TABLE}, and the codes of this dataset could not be translated (${engineMessage(err)}); the run stops rather than answering without a concept map.`,
      });
      return envelope;
    }
  }
  // EXACTLY ONE statement: what ran (owner, 2026-12-05). The plan's per-view `CREATE VIEW` statements are
  // "How this ran" (one collapsed row per view), never a prefix on the node's SQL: the surface shows the
  // statement that answered, and nothing that did not run.
  envelope.sql = statement;
  const executed = statement;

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

  /**
   * The labels the session currently holds as tables. A label this composition no longer plans must leave
   * NOTHING behind: its view (below) and, when the session held it as a table, that table too — otherwise
   * the old shape keeps answering under that name.
   */
  const heldBefore = new Set(input.session_tables?.held?.() ?? []);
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

  if (input.session_tables && !viewTarget) {
    const plannedNow = new Set([...labels, ...(input.document_labels ?? [])]);
    for (const label of heldBefore) {
      if (plannedNow.has(label)) continue;
      try {
        // A document that dropped a node is a normal edit: the table goes, counted in `dropped` like a
        // retired view, and nothing is announced. Only a table that will NOT go is a warning.
        if (await input.session_tables.release?.(label)) create.dropped.push(label);
      } catch (err) {
        envelope.diagnostics.push({
          code: "compose_session_table_dropped",
          severity: "warning",
          message: `The session table "${label}" could not be dropped (${engineMessage(err)}); it may still answer under that name.`,
        });
      }
    }
  }
  create.status = "ok";
  /** This composition's engine record(s) under a label, if any: only those are ever dropped (unit S-23 / probe R3). */
  const ours = (label: string): Array<[string, EngineMapRecord]> =>
    [...cache.engineEntries()].filter(([l, record]) => l === label && record.compositionId === composition_id);
  /**
   * What a held session table's content depends on (owner, 2026-12-04): the view's own SQL plus, for
   * every planned label its SQL NAMES, that label's signature. An edited ViewDefinition anywhere in the
   * chain changes the chain's signatures, so a held table is rebuilt instead of answering stale rows.
   *
   * The fold is a FIXPOINT, not a pass in plan order: a plan is in `relatedArtifact` (pick) order, so a
   * dependency may be planned AFTER its reader, and a single pass gave that reader an empty inherited
   * signature — the held table stayed `reused` with the previous shape's rows (QA-05B-001). Sorted
   * inherited lists keep an entry reorder from invalidating tables that read the same things.
   *
   * "NAMES" is read from the SQL (identifiers, quoted or not, ignoring literals and comments) in
   * `composeSqlRefs.ts`: matching only the quoted spelling made an unquoted `FROM person_source`
   * invisible to the signature, so the table was reused with stale rows (REV-W-003).
   *
   * Computed on FIRST USE: only the session-table branch below consumes it, and an app that passes no
   * `session_tables` hook (the viewing room) never pays for the document-wide fold (QA-04-001).
   *
   * A view whose SQL reads `concept_map_translations` also folds in the IDENTITY of that table — the key
   * the app guarantees it under (`ConceptTranslationsInput.ensure`). The table is re-materialised
   * mid-session when the map's release/code set changes, and it is not a plan label, so nothing else in
   * the fold could see that: the dependent held table kept answering with the PREVIOUS map's concept ids
   * (QA-05B-002). No identity means the app cannot vouch for the table, so the view is not held at all.
   */
  let signatures: Map<string, string> | null = null;
  const signatureFor = (label: string, sql: string): string => {
    if (signatures === null) {
      signatures = sessionSignatures(planViews.map(({ view }) => ({ label: view.label, sql: view.sql })));
    }
    const base = signatures.get(label) ?? "";
    return readsConceptMap(sql) && translationIdentity !== null ? `${base}\u0000concept-map:${translationIdentity}` : base;
  };
  const sessionTables: SessionTableViewReport[] = [];
  /**
   * Refuse a view whose join multiplied it past the plan's bound (QA-06-003).
   *
   * A non-unique `joins[].view` key makes every row of the view match several target rows — correct
   * relational semantics — and composing a few such views used to end in the engine's
   * `OutOfMemoryException: Failed to allocate block`, which names no node, no join and no cause, after
   * a minute of work. `CREATE VIEW` is lazy, so nothing bounds the product until something reads it;
   * the planner therefore hands each JOIN-BEARING view a BOUNDED row count (it stops at the bound, so
   * the check is cheap) and the bound itself, and the run stops here instead — with the view, its join
   * targets, the rows it saw and the cap all named.
   */
  const assertRowBound = async (view: PlannedViewJson): Promise<void> => {
    const limit = maxViewRows;
    const targets = view.join_targets ?? [];
    if (limit === null || targets.length === 0 || !view.row_count_sql) return;
    const result = await engine.query(view.row_count_sql);
    const seen = Number((result.rows[0] as Record<string, unknown> | undefined)?.["rows"] ?? 0);
    if (seen <= limit) return;
    throw new Error(
      `"${view.label}" produced more than ${limit.toLocaleString()} rows (the check stops counting at ` +
        `${(limit + 1).toLocaleString()}) after joining ${targets.map((target) => `"${target}"`).join(", ")}: ` +
        `a join whose ON key is not unique multiplies every row of the view by the number of rows its ` +
        `target holds for that key, and composing a few such views exhausts the engine instead of ` +
        `answering. Make the join key unique, or raise the planner's max_view_rows if the multiplication ` +
        `is what the view is for.`,
    );
  };
  for (const [position, { view, blockKey }] of planViews.entries()) {
    const createSql = view.create_sql;
    // A session-stable dependency is HELD as a table once (the app decides from its session key and
    // the signature) and read as a table by every later run — the expensive work of a deduplicated
    // concept map or a source View over the loaded data happens once per session, not once per query.
    const hold = input.session_tables;
    const readsMap = readsConceptMap(view.sql);
    // A view over the concept map is only holdable when this run knows WHICH map it read: holding it
    // under an identity we cannot name is exactly the stale-table answer QA-05B-002 measured.
    const vouched = !readsMap || translationIdentity !== null;
    if (hold && !vouched) {
      envelope.diagnostics.push({
        code: "compose_session_table_unkeyed",
        severity: "warning",
        message: `"${view.label}" reads ${CONCEPT_MAP_TABLE}, and this workspace declares no concept map for it, so it is rebuilt on every run instead of being held as a session table.`,
      });
    }
    const reusable =
      hold !== undefined && vouched && hold.reusable({ label: view.label, sql: view.sql, signature: signatureFor(view.label, view.sql) });
    if (hold && reusable) {
      const signature = signatureFor(view.label, view.sql);
      try {
        const held = await hold.hold({ label: view.label, sql: view.sql, signature });
        const columns = await engine.probeColumns(view.columns_sql);
        create.created.push({ label: view.label, columns });
        if (held.status === "reused") {
          if (!create.reused.includes(view.label)) create.reused.push(view.label);
        } else {
          // The table was CREATED by this run: one CREATE statement, counted and listed like any other —
          // "an unchanged re-run issues zero CREATE statements" keeps meaning exactly that.
          create.create_statements += 1;
          create.created_labels.push(view.label);
        }
        sessionTables.push({ label: view.label, status: held.status, rows: held.rows, ms: held.ms });
        continue;
      } catch (err) {
        // Never silent: the run stops with the view named, exactly as a failed CREATE does.
        create.status = "failed";
        create.failed = { label: view.label, resource: view.resource, error_type: "SessionTableFailed" };
        envelope.ok = false;
        envelope.diagnostics.push({
          code: "compose_session_table_failed",
          severity: "error",
          message: `"${view.label}" could not be held as a session table (${engineMessage(err)}); so "${targetLabel}" stops rather than answering from a partial one.`,
        });
        return envelope;
      }
    }
    // A label cannot be a TABLE and a VIEW at once, and `CREATE OR REPLACE VIEW` cannot replace a
    // table (DuckDB: "Existing object … is of type Table"). A label this session HELD as a table that
    // this run's plan does not hold is no longer session-stable — the View now reads the session's
    // MeasureReports, say — so the held table is released BEFORE the CREATE: the run answers from the
    // definition it planned, never from the previous shape. Counted in `dropped`, like a retired view.
    if (input.session_tables && heldBefore.has(view.label)) {
      try {
        if (await input.session_tables.release?.(view.label)) create.dropped.push(view.label);
      } catch (err) {
        create.status = "failed";
        create.failed = { label: view.label, resource: view.resource, error_type: "SessionTableFailed" };
        envelope.ok = false;
        envelope.diagnostics.push({
          code: "compose_session_table_failed",
          severity: "error",
          message: `"${view.label}" is held as a session table and could not be released (${engineMessage(err)}), so it cannot be re-created as a view; "${targetLabel}" stops rather than answering from the previous shape.`,
        });
        return envelope;
      }
    }
    const held = cache.engineGet(view.label, blockKey);
    // Reuse iff a cacheable plan created this very statement for this block
    // here and the engine still answers for it (identity + presence, INV-5).
    if (held && blockKey !== null && held.createSql === createSql) {
      try {
        create.created.push({ label: view.label, columns: await engine.probeColumns(view.columns_sql) });
        if (!create.reused.includes(view.label)) create.reused.push(view.label);
        continue;
      } catch {
        // The probe failed: the view is gone. Fall through and create it.
      }
    }
    try {
      await engine.exec(createSql);
      await assertRowBound(view);
      const columns = await engine.probeColumns(view.columns_sql);
      cache.engineSet(view.label, { blockKey, compositionId: composition_id, dropSql: view.drop_sql, createSql });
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
  if (sessionTables.length > 0) envelope.session_tables = sessionTables;
  if (stop_after === "create") return envelope;

  // ---- EXECUTE -----------------------------------------------------------
  try {
    const result = await engine.query(executed);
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
    // A failure of the resolved concept-map table surfaces HERE, under the node the user ran — not under
    // the node whose SQL failed. The plan itself says who reads the table: a lookup on the statements that
    // ran, never a scan of the error text.
    const readers = conceptMapReaders([...planViews.map(({ view }) => ({ label: view.label, sql: view.create_sql })), { label: targetLabel, sql: statement }]);
    envelope.diagnostics.push({
      code: readers.length > 0 ? "compose_concept_map_failed" : "evaluation_error",
      severity: "error",
      message:
        (readers.length > 0
          ? `${readers.map((label) => `"${label}"`).join(", ")} reads ${CONCEPT_MAP_TABLE}, and this run's statement failed against it. `
          : "") + engineMessage(err),
    });
  }
  return envelope;
}

/** The distinct labels of `statements` whose SQL reads the derived concept-map table, in plan order. */
function conceptMapReaders(statements: ReadonlyArray<{ label: string; sql: string }>): string[] {
  const out: string[] = [];
  for (const { label, sql } of statements) {
    if (!readsConceptMap(sql) || out.includes(label)) continue;
    out.push(label);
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
