/**
 * Viewing Room worker: owns Pyodide (pure-Python viewdef engine) and
 * DuckDB-WASM (fhirpath extension only). ONE operation: compose_sqlquery
 * (Generate in Pyodide, Create and Execute on DuckDB-WASM), step by step.
 *
 * EXACT-SQL DOCTRINE: the SQL emitted by the Pyodide viewdef generator is
 * executed VERBATIM on duckdb-wasm — no rewriting anywhere.
 */

/// <reference lib="webworker" />
declare const self: any;
declare const __FHIR4DS_WHEEL_NAME__: string;
declare const __FHIR4DS_WHEEL_HASH__: string;

import type { NodeTarget, StopAfter, WorkerRequest, WorkerResponse } from "../lib/protocol";
import { VIEWING_ROOM_SOURCE_TABLE, composeTargetOfNode, readNodeTarget } from "../lib/protocol";
import {
  composeNodeDependencies,
  composeNodeLibrary,
  isViewDefinitionResource,
  validateComposeDocument,
  type ComposeDocument,
  type ComposeNode,
} from "../lib/compose";
import { engineGeneration, queryTable, RESULT_ROW_CAP, runRaw, srcStagingStatements } from "../lib/executor";
import {
  collectConceptCodes,
  conceptMapResource,
  conceptTranslationMemoKey,
  datasetIdentityOf,
  resolveConceptTranslations,
  withoutConceptMapResources,
  type ConceptCode,
  type ConceptTranslationReport,
} from "../../../shared/compose/conceptMap";
import { ComposeCache } from "../../../shared/compose/composeCache";
import { serialQueue } from "../../../shared/compose/serialQueue";
import { createPlanner, probeComposeCapability, type RunPython } from "../../../shared/compose/composePython";
import { composeFailure, runComposeSteps, type ComposeEngine, type ComposeStepsEnvelope, type ComposeTarget, type Diagnostic as StepDiagnostic } from "../../../shared/compose/composeSteps";

const PYODIDE_CDN = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";

let pyodide: any = null;
let booted = false;
/** fhir4ds.__version__ of the installed wheel, read once at boot. */
let wheelVersion = "";
/**
 * The composition cache: the generated SQL of every view block and query,
 * per wheel + engine generation. Owned by THIS worker; dies with it; never
 * persisted (feature plan §6.6 f).
 */
const composeCache = new ComposeCache();

// Early capability calls WAIT for boot instead of racing it: pyodide sync
// runPython during an in-flight runPythonAsync crashes natively.
const bootWaiters: Array<() => void> = [];

function markBootDone(): void {
  booted = true;
  for (const w of bootWaiters) w();
  bootWaiters.length = 0;
}

async function waitForBoot(): Promise<void> {
  if (booted) return;
  await new Promise<void>((resolve) => bootWaiters.push(resolve));
}

/**
 * Requests are served ONE AT A TIME, in arrival order: `route` awaits the
 * engine between statements, so two overlapping runs would interleave their
 * staging (a `CREATE OR REPLACE` landing between another run's INSERTs
 * doubles its rows). Nothing is cancelled — a request waits its turn.
 */
const serving = serialQueue();
self.onmessage = (e: MessageEvent) => {
  const msg = e.data as WorkerRequest;
  void serving(async () => {
    try {
      const resp = await route(msg);
      self.postMessage(resp);
    } catch (err) {
      self.postMessage({
        id: msg.id,
        type: msg.type,
        ok: false,
        error: err instanceof Error ? err.message : String(err),
      } satisfies WorkerResponse);
    }
  });
};

async function route(msg: WorkerRequest): Promise<WorkerResponse> {
  if (msg.type === "boot") return boot();
  await waitForBoot();

  // SQLQuery composition (explicit operation): GENERATE in Pyodide (text
  // only), CREATE on DuckDB-WASM, EXECUTE the body — each a reported step.
  if (msg.type !== "compose_sqlquery") throw new Error(`viewing-room worker: unknown request type ${String((msg as WorkerRequest).type)}`);
  {
    // The target is checked here, at the worker boundary, against the document it runs.
    const target = readNodeTarget(msg.target, msg.compose.nodes.length);
    if (typeof target === "string") {
      return {
        id: msg.id,
        type: msg.type,
        ok: true,
        envelope: JSON.stringify(composeFailure({ stop_after: msg.stop_after, wheel: wheelTag(), engine_generation: engineGeneration(), error_type: "ComposeRequestInvalid", code: "compose_request_invalid", message: target })),
      } as WorkerResponse;
    }
    const envelope = await composeAndRun(msg.compose, msg.resources, msg.stop_after, msg.composition_id, target);
    return { id: msg.id, type: msg.type, ok: true, envelope: JSON.stringify(envelope) } as WorkerResponse;
  }
  }
/** Hand a Python snippet plus its globals to Pyodide; returns its last expression. */
const runPython: RunPython = (code, globals) => {
  for (const [key, value] of Object.entries(globals)) pyodide.globals.set(key, value);
  return pyodide.runPython(code) as string;
};

/** DuckDB-WASM as the composition engine sees it: apply, probe, query — each throws on failure. */
const composeEngine: ComposeEngine = {
  async exec(sql: string): Promise<void> {
    await runRaw(sql);
  },
  async probeColumns(sql: string): Promise<string[]> {
    const probe = (await runRaw(sql)) as { schema: { fields: Array<{ name: string }> } };
    return probe.schema.fields.map((f) => f.name);
  },
  query: (sql: string) => queryTable(sql, RESULT_ROW_CAP),
};

/**
 * A compose document that is not even well-shaped: said before anything runs,
 * naming the node the user is on (its label, or the index when it is gone).
 */
function composeShapeFailure(problem: string, stopAfter: StopAfter, node: ComposeNode | undefined): ComposeStepsEnvelope {
  const target: ComposeTarget = node ? composeTargetOfNode(node) : { kind: "view", index: 0 };
  return {
    schema: 1,
    ok: false,
    stop_after: stopAfter,
    steps: {
      generate: { status: "failed", views: [], sql: null, lint: [], reused: [], regenerated: [], query_reused: false, failed: { error_type: "ComposeDocumentInvalid" } },
      create: { status: "not_run", created: [], reused: [], created_labels: [], dropped: [], create_statements: 0, failed: null },
      execute: { status: "not_run", target, target_label: node?.label ?? "" },
    },
    cache: { first_run: true, mode: "uncacheable", planner_calls: 0, wheel: wheelTag(), engine_generation: engineGeneration() },
    diagnostics: [{ code: "compose_invalid", severity: "error", message: problem }],
  };
}

function wheelTag(): string {
  return `${__FHIR4DS_WHEEL_HASH__}‖${wheelVersion}`;
}

/**
 * Run ONE node — the tab the user is on — up to `stop_after` as three
 * reported steps (`runComposeSteps`, shared with the Cleanroom): GENERATE
 * asks Pyodide only for the blocks whose key it does not hold; CREATE drops
 * this composition's retired labels, then per view reuses it iff the engine
 * map holds it with the plan's own statement AND the engine answers its
 * column probe, else applies the planner's `create_sql` verbatim; EXECUTE
 * runs the node's own statement, always.
 *
 * The artifacts are the ACTIVE NODE's (plan §6.9 f): its Library — the
 * standards artifact a desktop would run (INV-6), never the authoring
 * document — and the map of every node reachable from it. A View's Library
 * is run-only (`SELECT * FROM "<label>"`, depending on the view); it is
 * never exported. The viewing room stages ONE table (`__vd_src`), so every
 * View in the map reads it; it is re-staged on every Create/Execute (data is
 * never cached).
 */
/**
 * The concept map, resolved for THIS data (owner, 2026-12-05 / 2026-12-07).
 *
 * The OMOP samples' `athena_concept_map` node reads the `ConceptMap` resource in the loaded data — the
 * terminology server's translation of the codes the resources carry, not a downloaded Parquet map. Resolving
 * it before the first stage means the run can never reach its SQL before the resource is staged; an
 * unchanged code set is served from the browser cache with no request at all, and a changed one asks for its
 * own codes.
 */
let resolvedConcepts: { key: string; resource: Record<string, unknown> } | null = null;
let resolvingConcepts: { key: string; promise: Promise<{ resource: Record<string, unknown> }> } | null = null;

/** The map this run resolved (its resource) and the report, when THIS call did the work. */
async function ensureConceptMap(
  doc: ComposeDocument,
  resources: readonly Record<string, unknown>[],
): Promise<{ resource: Record<string, unknown>; report?: ConceptTranslationReport } | undefined> {
  const source = doc.source;
  if (!source) return undefined;
  const codes: ConceptCode[] = collectConceptCodes(resources, source.code_paths);
  const datasetKey = datasetIdentityOf(resources);
  // The memo short-circuits before the Cache API, so it must carry everything the cache key carries
  // (map, target system, release, dataset, code set) - a re-pointed `source` is a different answer
  // (REV-W-001).
  const key = conceptTranslationMemoKey(source, datasetKey, codes);
  if (resolvedConcepts?.key === key) return { resource: resolvedConcepts.resource };
  if (resolvingConcepts?.key === key) {
    const joined = await resolvingConcepts.promise;
    return { resource: joined.resource };
  }
  const promise = (async (): Promise<{ resource: Record<string, unknown>; report?: ConceptTranslationReport }> => {
    const resolved = await resolveConceptTranslations(source, codes, datasetKey);
    for (const note of resolved.notes) console.warn(`[concept map] ${note}`);
    const resource = conceptMapResource(source, resolved.translations);
    resolvedConcepts = { key, resource };
    return { resource, report: resolved.report };
  })();
  resolvingConcepts = { key, promise };
  try {
    return await promise;
  } finally {
    if (resolvingConcepts?.key === key) resolvingConcepts = null;
  }
}

async function composeAndRun(
  doc: ComposeDocument,
  resources: Array<Record<string, unknown>>,
  stopAfter: StopAfter,
  compositionId: string,
  target: NodeTarget,
): Promise<ComposeStepsEnvelope> {
  await waitForBoot();
  // A ConceptMap in the data is neither the map this app derives nor a source of clinical codes: the staged
  // set is the loaded resources without one, PLUS the map this run resolved (owner, 2026-12-07).
  resources = withoutConceptMapResources(resources);
  const node = doc.nodes[target.index];
  const problem = validateComposeDocument(doc);
  if (problem || !node) return composeShapeFailure(problem ?? `nodes[${target.index}] does not exist`, stopAfter, node);
  const library = composeNodeLibrary(node, doc);
  const deps = composeNodeDependencies(node, doc);
  const tables: Record<string, string> = {};
  for (const [canonical, dependency] of Object.entries(deps)) {
    if (isViewDefinitionResource(dependency)) tables[canonical] = VIEWING_ROOM_SOURCE_TABLE;
  }
  // Resolved by the hook below, staged by `stage()`: one map resource for this dataset, in the same table
  // every other resource is staged into.
  let conceptMap: Record<string, unknown> | null = null;
  return runComposeSteps({
    stop_after: stopAfter,
    composition_id: compositionId,
    target: composeTargetOfNode(node),
    // What a failure names (owner vocabulary ruling: "SQLQuery"/"SQLView" are file/identifier words, never
    // what a person reads). Without this a refused run said `"SQLQuery" cannot run`, and the shared step
    // runner's fallback is exactly that kind word — the Cleanroom has always passed it.
    target_name: node.label,
    document_labels: doc.nodes.map((n) => n.label),
    library,
    deps,
    tables,
    cache: composeCache,
    wheelTag: wheelTag(),
    engine_generation: engineGeneration(),
    planner: createPlanner(runPython),
    engine: composeEngine,
    stage: async () => {
      const staged = conceptMap ? [...resources, conceptMap] : resources;
      for (const stmt of srcStagingStatements(staged)) await runRaw(stmt);
    },
    // The dataset's ConceptMap resource is guaranteed before any node's SQL reads it (once per code set).
    translations: doc.source
      ? {
          ensure: async () => {
            const resolved = await ensureConceptMap(doc, resources);
            if (resolved) conceptMap = resolved.resource;
            return resolved ? { report: resolved.report } : undefined;
          },
        }
      : undefined,
    lintToDiagnostic: (w): StepDiagnostic => ({
      code: "unsupported_feature",
      severity: "warning",
      message: `${w.message} (line ${w.line}: ${w.excerpt})`,
      location: { start_line: w.line, end_line: w.line },
    }),
  });
}

async function boot(): Promise<WorkerResponse> {
  if (booted) return { id: 0, type: "boot", ok: true };
  const t0 = Date.now();
  try {
    const { loadPyodide } = await import(
      /* @vite-ignore */ `${PYODIDE_CDN}pyodide.mjs`
    );
    pyodide = await loadPyodide({ indexURL: PYODIDE_CDN });

    // Pyodide-hosted binary packages imported by fhir4ds at module load
    // (the wheel installs deps=False; the top-level fhir4ds import chain
    // reaches fhirpath.duckdb.types → duckdb/orjson/pyarrow — the same
    // set as the cleanroom worker).
    await pyodide.loadPackage(["micropip", "duckdb", "orjson", "pyarrow"]);

    const wheelUrl = new URL(
      /* @vite-ignore */ `./${__FHIR4DS_WHEEL_NAME__}?v=${__FHIR4DS_WHEEL_HASH__}`,
      import.meta.url,
    ).href;
    pyodide.globals.set("__wheel_url__", wheelUrl);
    await pyodide.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`);

    pyodide.runPython(`
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator
_vd = parse_view_definition({"resource": "Patient", "select": [{"column": [{"name": "id", "path": "id"}]}]})
_sql = SQLGenerator(source_table="__vd_src").generate(_vd)
assert "id" in _sql, "viewdef boot smoke failed"

import fhir4ds
__wheel_version__ = fhir4ds.__version__
`);

    wheelVersion = pyodide.runPython("__wheel_version__") as string;
    // One import per boot: can the INSTALLED wheel compose? (The snapshot
    // guard checks what is committed; this checks what the browser got.)
    const compose = probeComposeCapability(runPython);

    // duckdb-wasm on the same worker (execution runtime, fhirpath ext only)
    const { initDuckDB } = await import("../lib/executor");
    await initDuckDB();

    markBootDone();
    return { id: 0, type: "boot", ok: true, wheelVersion, bootMs: Date.now() - t0, capabilities: { compose } };
  } catch (err) {
    // Do NOT mark booted on failure — a retry boot message must re-attempt.
    // Release current waiters (their capability calls fail loudly).
    for (const w of bootWaiters) w();
    bootWaiters.length = 0;
    return {
      id: 0,
      type: "boot",
      ok: false,
      error: err instanceof Error ? err.message : String(err),
    };
  }
}
