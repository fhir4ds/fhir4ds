/**
 * Test doubles for the composition step runner (web/shared/compose/
 * composeSteps.ts) — so every row of the plan's stale-hit matrix (§8.5) is
 * provable without Pyodide or a browser.
 *
 *  - `FakePlanner` answers like `fhir4ds.sqlquery` would: it expands an
 *    SQLView's dependencies before itself, and rejects with the same class
 *    names for a missing dependency, a cycle, parameters and a bad label.
 *    Its ViewDefinition SQL embeds the canonical JSON of the definition and
 *    the table it reads, so an edit to either is visible in the SQL text.
 *  - `FakeEngine` stores each view's `create_sql` body and answers a query
 *    with one row per view the query names — so a STALE definition shows up
 *    as a different "row" (the plan's requirement for INV-10).
 *
 * These are TEST DOUBLES, not a second planner: they exist only to drive the
 * reducer and never ship.
 */

import {
  canonical,
  ComposeCache,
  type PlannedViewJson,
} from "../../../shared/compose/composeCache";
import {
  composeNodeDependencies,
  composeNodeLibrary,
  type ComposeDocument,
  type ComposeNode,
  type ComposeQueryNode,
} from "../../../shared/compose/composeDocument";
import type {
  ComposePlanner,
  FullPlan,
  PartsPlan,
  PlannerArtifacts,
  PlannerFailure,
} from "../../../shared/compose/composePython";
import {
  runComposeSteps,
  type ComposeEngine,
  type ComposeStepsEnvelope,
  type ComposeTarget,
  type Diagnostic,
  type ConceptTranslationsInput,
  type SessionTablesInput,
  type StopAfter,
} from "../../../shared/compose/composeSteps";

type Json = Record<string, unknown>;

const SQL_NAME = /^[A-Za-z][A-Za-z0-9_]*$/;
export { SQL_NAME };

function reject(errorType: string, message: string, context = "sqlquery_compose"): never {
  throw { error_type: errorType, diagnostic: { code: "evaluation_error", message, detail: `${context}:${errorType}` } } satisfies PlannerFailure;
}

function decode(lib: Json): string {
  return Buffer.from((lib.content as Array<{ data: string }>)[0].data, "base64").toString("utf8");
}

/** Test double for the Python planner. */
export class FakePlanner implements ComposePlanner {
  /** One entry per call: "parts:[...]" or "full". */
  calls: string[] = [];

  private expand(entry: Json, artifacts: PlannerArtifacts, stack: string[], root: number): Array<PlannedViewJson & { root_index: number }> {
    const label = String(entry.label);
    const resource = String(entry.resource);
    if (!SQL_NAME.test(label)) reject("SQLQueryValidationError", `relatedArtifact label ${label} must satisfy sql-name`);
    const dep = artifacts.deps[resource];
    if (dep === undefined) {
      reject("SQLQueryMaterializationError", `Resolver failed for relatedArtifact.label='${label}' resource='${resource}': no dependency was supplied for '${resource}'`);
    }
    if (typeof dep === "object" && dep !== null && (dep as Json).resourceType === "Library") {
      if (stack.includes(resource)) reject("SQLQueryCycleError", `Cycle detected in relatedArtifact resolution: label '${label}' -> '${resource}' (already being resolved)`);
      const out: Array<PlannedViewJson & { root_index: number }> = [];
      for (const child of ((dep as Json).relatedArtifact ?? []) as Json[]) {
        out.push(...this.expand(child, artifacts, [...stack, resource], root));
      }
      const sql = decode(dep as Json);
      return [...out, { ...view(label, resource, sql), root_index: root }];
    }
    return [{ ...view(label, resource, `SELECT '${canonical(dep)}' AS def, '${artifacts.tables[resource]}' AS src`), root_index: root }];
  }

  async parts(parts: Array<number | "query">, artifacts: PlannerArtifacts): Promise<PartsPlan> {
    this.calls.push(`parts:${JSON.stringify(parts)}`);
    return this.planParts(parts, artifacts);
  }

  async full(artifacts: PlannerArtifacts): Promise<FullPlan> {
    this.calls.push("full");
    const labels = (artifacts.library.relatedArtifact as Json[]).map((e) => e.label);
    const duplicate = labels.find((l, i) => labels.indexOf(l) !== i);
    if (duplicate !== undefined) {
      reject("SQLQueryValidationError", `relatedArtifact labels must be unique within a Library: label '${duplicate}'`);
    }
    const n = labels.length;
    const result = await this.planParts([...Array.from({ length: n }, (_, i) => i), "query"], artifacts);
    return { views: result.views, sql: result.sql!, lint: result.lint ?? [] };
  }

  private async planParts(parts: Array<number | "query">, artifacts: PlannerArtifacts): Promise<PartsPlan> {
    this.checkLibrary(artifacts);
    const entries = artifacts.library.relatedArtifact as Json[];
    const views: PartsPlan["views"] = [];
    let sql: string | undefined;
    for (const part of parts) {
      if (part === "query") {
        sql = decode(artifacts.library);
        continue;
      }
      views.push(...this.expand(entries[part], artifacts, [], part));
    }
    this.checkParameters(artifacts);
    const out: PartsPlan = { views };
    if (sql !== undefined) {
      out.sql = sql;
      out.lint = [];
    }
    return out;
  }

  private checkLibrary(artifacts: PlannerArtifacts): void {
    if (!Array.isArray(artifacts.library.content) || artifacts.library.content.length === 0) {
      reject("SQLQueryParseError", "Library.content must be a non-empty array");
    }
  }

  private checkParameters(artifacts: PlannerArtifacts): void {
    if (Array.isArray(artifacts.library.parameter) && artifacts.library.parameter.length > 0) {
      reject(
        "SQLQueryMaterializationError",
        "plan_sqlquery does not bind parameters; use SQLQueryRunner.execute with a connection for a parameterised SQLQuery",
      );
    }
  }

  async wrapCreateFailure(label: string, resource: string, engineMessage: string): Promise<PlannerFailure> {
    return {
      error_type: "SQLQueryMaterializationError",
      diagnostic: {
        code: "evaluation_error",
        message: `Failed to materialize relatedArtifact.label='${label}' resource='${resource}': ${engineMessage}`,
        detail: "sqlquery_compose_create:SQLQueryMaterializationError",
      },
    };
  }
}

function view(label: string, resource: string, sql: string): PlannedViewJson {
  return {
    label,
    resource,
    sql,
    create_sql: `CREATE OR REPLACE VIEW "${label}" AS ${sql}`,
    drop_sql: `DROP VIEW IF EXISTS "${label}"`,
    columns_sql: `SELECT * FROM "${label}" LIMIT 0`,
  };
}

/** Test double for DuckDB-WASM: stores view bodies; a query returns one row per view it names. */
export class FakeEngine implements ComposeEngine {
  held = new Map<string, string>();
  /**
   * Tables that exist outside the plan's views — what a resolved concept map is
   * (owner, 2026-12-04): a query may read one, and it is not a view this plan created.
   */
  materialised = new Set<string>();
  /** Every statement handed to the engine, in order. */
  log: string[] = [];
  /** Extra rows the query returns — "the data", which no cache may hold. */
  dataRows: Array<Record<string, unknown>> = [];
  /** Labels whose DROP should fail (to exercise the retry path). */
  dropFailures = new Set<string>();
  /** Labels whose CREATE should fail (a view whose new SQL the engine rejects). */
  createFailures = new Set<string>();

  private async apply(sql: string): Promise<void> {
    this.log.push(sql);
    const create = /^CREATE OR REPLACE VIEW "([^"]+)" AS ([\s\S]*)$/.exec(sql);
    if (create) {
      const [, label, body] = create;
      if (this.createFailures.has(label)) {
        throw new Error(`Catalog Error: Table with name ${label} does not exist`);
      }
      if (label === "resources") {
        throw new Error("Catalog Error: Existing object resources is of type Table, trying to replace with type View");
      }
      this.held.set(label, body);
      return;
    }
    const drop = /^DROP VIEW IF EXISTS "([^"]+)"$/.exec(sql);
    if (drop) {
      if (this.dropFailures.has(drop[1])) throw new Error(`Catalog Error: could not drop ${drop[1]}`);
      this.held.delete(drop[1]);
      return;
    }
    throw new Error(`unexpected statement handed to the engine: ${sql}`);
  }

  exec = (sql: string): Promise<void> => this.apply(sql);

  async probeColumns(sql: string): Promise<string[]> {
    const m = /^SELECT \* FROM "([^"]+)" LIMIT 0$/.exec(sql);
    if (!m) throw new Error(`unexpected probe: ${sql}`);
    if (!this.held.has(m[1])) throw new Error(`Catalog Error: Table with name ${m[1]} does not exist!`);
    return [`col_${m[1]}`];
  }

  async query(sql: string): Promise<{ columns: string[]; rows: Array<Record<string, unknown>> }> {
    this.log.push(sql);
    const unknown = /\b(no_such_\w+)/.exec(sql);
    if (unknown) throw new Error(`Binder Error: Referenced column "${unknown[1]}" not found`);
    const referenced = [...sql.matchAll(/\b(?:FROM|JOIN)\s+"?([A-Za-z_]\w*)"?/g)].map((m) => m[1]);
    const labels = [...new Set(referenced)];
    const rows: Array<Record<string, unknown>> = [];
    for (const label of labels) {
      if (this.materialised.has(label)) {
        rows.push({ view: label, definition: "<resolved concept map>" });
        continue;
      }
      const body = this.held.get(label);
      if (body === undefined) throw new Error(`Catalog Error: Table with name ${label} does not exist!`);
      rows.push({ view: label, definition: body });
    }
    return { columns: ["view", "definition"], rows: [...rows, ...this.dataRows.map((r) => ({ ...r }))] };
  }

  /** Someone else dropped a view without telling the worker (S-10). */
  dropBehindTheMapsBack(label: string): void {
    this.held.delete(label);
  }
}

export interface RunOptions {
  compositionId?: string;
  wheelTag?: string;
  engineGeneration?: number;
  /** Run against a different cache/engine than the harness's (a COLD run). */
  cache?: ComposeCache;
  engine?: ComposeEngine;
  planner?: ComposePlanner;
  /** The node the run is for (plan §6.9 f: the ACTIVE node); the document's last node when omitted. */
  node?: ComposeNode | number;
  /** Override what the run executes (a dependency of the node's Library, as `{kind: "view", index}`). */
  target?: ComposeTarget;
  /** Override the dependency map (to feed the key walk a shape it must decline). */
  deps?: Record<string, unknown>;
  /** Override the Library the run plans from (e.g. one that declares parameters). */
  library?: Record<string, unknown>;
  /** The app's table-per-file hook (a run over a document that declares `sources`). */
  /** The concept-map hook a run uses when the document declares a `source` (absent: nothing to resolve). */
  translations?: ConceptTranslationsInput;
  /** The app's held-table hook (a run whose session holds plan views as tables). */
  sessionTables?: SessionTablesInput;
}

export class Harness {
  cache = new ComposeCache();
  planner = new FakePlanner();
  engine = new FakeEngine();

  /** The artifacts of ONE node — what the worker builds for the active node. */
  artifacts(doc: ComposeDocument, node: ComposeNode, opts: RunOptions = {}): PlannerArtifacts {
    return {
      library: opts.library ?? composeNodeLibrary(node, doc),
      deps: opts.deps ?? composeNodeDependencies(node, doc),
      tables: fixtureTables(doc),
    };
  }

  /**
   * Run ONE node (the document's last node unless `opts.node` says which):
   * the per-node Library is planned and the node's own statement executes —
   * a Query as the SQLQuery target, a View as `{kind: "view", index: 0}` of
   * its run-only Library.
   */
  async run(doc: ComposeDocument, stopAfter: StopAfter = "execute", opts: RunOptions = {}): Promise<ComposeStepsEnvelope> {
    const node = typeof opts.node === "number" ? doc.nodes[opts.node] : (opts.node ?? doc.nodes.at(-1)!);
    const target: ComposeTarget = opts.target ?? (node.kind === "view" ? { kind: "view", index: 0 } : { kind: "sqlquery" });
    return runComposeSteps({
      stop_after: stopAfter,
      composition_id: opts.compositionId ?? "P",
      document_labels: doc.nodes.map((n) => n.label),
      library: opts.library ?? composeNodeLibrary(node, doc),
      deps: opts.deps ?? composeNodeDependencies(node, doc),
      tables: fixtureTables(doc),
      cache: opts.cache ?? this.cache,
      wheelTag: opts.wheelTag ?? "wheelhash‖0.0.28",
      engine_generation: opts.engineGeneration ?? 1,
      planner: opts.planner ?? this.planner,
      engine: opts.engine ?? this.engine,
      target,
      // A Query target's envelope label is the word "SQLQuery"; a run names the node a person knows.
      target_name: node.kind === "query" ? node.label : undefined,
      translations: opts.translations,
      session_tables: opts.sessionTables,
      lintToDiagnostic: (item): Diagnostic => ({ code: "unsupported_feature", severity: "warning", message: `${item.message} (line ${item.line})` }),
    });
  }

  /** A COLD run of `doc`: a fresh cache and a fresh engine — what a first run would return. */
  async cold(doc: ComposeDocument, stopAfter: StopAfter = "execute"): Promise<ComposeStepsEnvelope> {
    return this.run(doc, stopAfter, { cache: new ComposeCache(), engine: new FakeEngine(), planner: new FakePlanner() });
  }

  /** Reset only the cache (same engine): a new worker on the same engine. */
  forget(): void {
    this.cache = new ComposeCache();
  }
}

/**
 * Four dependencies, both kinds, a chain of depth 2 —
 * `summary → joined → patients`, plus `observations` beside it — and the
 * Query that reads them: exactly what `migrateComposeDocument` makes of the
 * model-v2 fixture (the former top-level SQL is the LAST node and depends
 * on every view, in order).
 */
export const FIXTURE_SQL = [
  "SELECT s.patient_id, s.n, o.loinc",
  "FROM summary s",
  "JOIN observations o ON o.obs_pid = 'Patient/' || s.patient_id",
  "ORDER BY s.patient_id",
].join("\n");

export const FIXTURE_ENTRY_LABEL = "sharedComposeFixture";

export const FIXTURE_DOCUMENT: ComposeDocument = {
  compose: 3,
  name: "Shared compose fixture",
  description: "One artifact read by vitest and pytest: two Views, two Queries, one entry Query.",
  nodes: [
    {
      kind: "view",
      label: "patients",
      resource: "https://example.org/ViewDefinition/patients",
      viewDefinition: {
        name: "patients",
        resource: "Patient",
        select: [
          {
            column: [
              { name: "patient_id", path: "id", type: "string" },
              { name: "birth_date", path: "birthDate", type: "date" },
            ],
          },
        ],
      },
    },
    {
      kind: "view",
      label: "observations",
      resource: "https://example.org/ViewDefinition/observations",
      viewDefinition: {
        name: "observations",
        resource: "Observation",
        select: [
          {
            column: [
              { name: "obs_pid", path: "subject.reference", type: "string" },
              { name: "loinc", path: "code.coding.first().code", type: "string" },
            ],
          },
        ],
      },
    },
    {
      kind: "query",
      label: "joined",
      resource: "https://example.org/SQLView/joined",
      sql: "SELECT p.patient_id, p.birth_date FROM patients p",
      dependsOn: ["patients"],
    },
    {
      kind: "query",
      label: "summary",
      resource: "https://example.org/SQLView/summary",
      sql: "SELECT j.patient_id, COUNT(*) AS n FROM joined j GROUP BY j.patient_id",
      dependsOn: ["joined"],
    },
    {
      kind: "query",
      label: FIXTURE_ENTRY_LABEL,
      resource: `https://example.org/SQLQuery/${FIXTURE_ENTRY_LABEL}`,
      sql: FIXTURE_SQL,
      dependsOn: ["patients", "observations", "joined", "summary"],
    },
  ],
};

/** The canonical every node of a document reads, as the shared fixture does. */
export function fixtureTables(doc: ComposeDocument): Record<string, string> {
  return Object.fromEntries(doc.nodes.map((v) => [v.resource, "resources"]));
}

/** The document's entry Query (its last node). */
export function entryQuery(doc: ComposeDocument): ComposeQueryNode {
  const last = doc.nodes.at(-1)!;
  if (last.kind !== "query") throw new Error("the fixture's last node must be a Query");
  return last;
}

/** A model-v2-shaped document written as v3: the former top-level SQL is one more Query node, `entry`, depending on every node before it. */
export function v2Like(doc: Omit<ComposeDocument, "nodes"> & { sql: string; nodes: Array<ComposeNode | { label: string; resource: string; viewDefinition: Record<string, unknown> }> }, entry: string = "query"): ComposeDocument {
  const nodes: ComposeNode[] = doc.nodes.map((n) => ("kind" in n ? n : { kind: "view", ...n }));
  nodes.push({ kind: "query", label: entry, resource: `https://example.org/SQLQuery/${entry}`, sql: doc.sql, dependsOn: nodes.map((n) => n.label) });
  return { compose: 3, name: doc.name, ...(doc.description !== undefined ? { description: doc.description } : {}), nodes };
}

export function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

/** The answer fields: everything a cache hit may NOT change (INV-10). */
export function answer(env: ComposeStepsEnvelope) {
  return JSON.parse(
    JSON.stringify({
      views: env.steps.generate.views,
      sql: env.steps.generate.sql,
      created: env.steps.create.created,
      columns: env.columns,
      rows: env.rows,
      ok: env.ok,
      generate: env.steps.generate.status,
      create: env.steps.create.status,
      execute: env.steps.execute.status,
    }),
  );
}

export const createStatements = (env: ComposeStepsEnvelope): string[] =>
  (env.steps.generate.views as Array<{ create_sql: string }>).map((v) => v.create_sql);
