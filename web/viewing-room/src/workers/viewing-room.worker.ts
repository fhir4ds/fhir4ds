/**
 * Viewing Room worker: owns Pyodide (pure-Python viewdef engine) and
 * DuckDB-WASM (fhirpath extension only).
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
  isComposeDocument,
  isViewDefinitionResource,
  validateComposeDocument,
  type ComposeDocument,
  type ComposeNode,
} from "../lib/compose";
import { engineGeneration, queryTable, runRaw, srcStagingStatements, stageAndRunFlat } from "../lib/executor";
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
  if (msg.type === "compose_sqlquery") {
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
  // A compose document sent through the legacy path runs its LAST node (a
  // migrated composition's former SQLQuery is its last node).
  if (isComposeDocument(msg.view_definition)) {
    const envelope = await composeAndRun(msg.view_definition, msg.resources, "execute", "adhoc", { kind: "node", index: msg.view_definition.nodes.length - 1 });
    return { id: msg.id, type: msg.type, ok: true, envelope: JSON.stringify(envelope) } as WorkerResponse;
  }

  // SQLQuery Library resource: execute its SQL over the composed OMOP views
  // (all library views materialized as setup DDL first).
  if (msg.view_definition?.resourceType === "Library") {
    const gen = await generateLibrarySql(msg.view_definition, msg.setup_sql ?? []);
    if (!gen.ok) {
      return {
        id: msg.id,
        type: msg.type,
        ok: true,
        envelope: JSON.stringify({
          schema: 1,
          ok: false,
          diagnostics: gen.diagnostics,
        }),
      } as WorkerResponse;
    }
    // Live composition: when the sample ships no setup DDL, derive the
    // OMOP view family from the WHEEL's library on every run (text-only in
    // Pyodide; DDL executes on DuckDB-WASM after staging). Editing the
    // Library SQL — or any upstream engine change — can never leave a
    // stale composition snapshot behind.
    const needsComposition = !(gen.setup_sql && gen.setup_sql.length);
    const envelope = needsComposition && /\bomop\./i.test(gen.sql ?? "")
      ? await stageAndRunFlat(gen.sql!, msg.resources, [], deriveCompositionDdl)
      : await stageAndRunFlat(gen.sql!, msg.resources, gen.setup_sql);
    return {
      id: msg.id,
      type: msg.type,
      ok: true,
      envelope: JSON.stringify(envelope),
    } as WorkerResponse;
  }

  // flatten_view is the single capability (S1)
  const gen = await generateViewSql(msg.view_definition);
  if (!gen.ok) {
    return {
      id: msg.id,
      type: msg.type,
      ok: true,
      envelope: JSON.stringify({
        schema: 1,
        ok: false,
        diagnostics: gen.diagnostics,
      }),
    } as WorkerResponse;
  }
  const envelope = await stageAndRunFlat(gen.sql!, msg.resources, gen.setup_sql);
  return {
    id: msg.id,
    type: msg.type,
    ok: true,
    envelope: JSON.stringify(envelope),
  } as WorkerResponse;
}

interface ViewSqlResult {
  ok: boolean;
  sql: string | null;
  setup_sql?: string[];
  diagnostics: Array<Record<string, unknown>> | null;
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
  query: (sql: string) => queryTable(sql),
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
async function composeAndRun(
  doc: ComposeDocument,
  resources: Array<Record<string, unknown>>,
  stopAfter: StopAfter,
  compositionId: string,
  target: NodeTarget,
): Promise<ComposeStepsEnvelope> {
  await waitForBoot();
  const node = doc.nodes[target.index];
  const problem = validateComposeDocument(doc);
  if (problem || !node) return composeShapeFailure(problem ?? `nodes[${target.index}] does not exist`, stopAfter, node);
  const library = composeNodeLibrary(node, doc);
  const deps = composeNodeDependencies(node, doc);
  const tables: Record<string, string> = {};
  for (const [canonical, dependency] of Object.entries(deps)) {
    if (isViewDefinitionResource(dependency)) tables[canonical] = VIEWING_ROOM_SOURCE_TABLE;
  }
  return runComposeSteps({
    stop_after: stopAfter,
    composition_id: compositionId,
    target: composeTargetOfNode(node),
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
      for (const stmt of srcStagingStatements(resources)) await runRaw(stmt);
    },
    lintToDiagnostic: (w): StepDiagnostic => ({
      code: "unsupported_feature",
      severity: "warning",
      message: `${w.message} (line ${w.line}: ${w.excerpt})`,
      location: { start_line: w.line, end_line: w.line },
    }),
  });
}

async function generateLibrarySql(
  library: Record<string, unknown>,
  setupSql: string[],
): Promise<ViewSqlResult> {
  await waitForBoot();
  pyodide.globals.set("__lib_json", JSON.stringify(library));
  pyodide.globals.set("__setup_json", JSON.stringify(setupSql));
  const out: string = pyodide.runPython(`
import json
from pathlib import Path
import fhir4ds.viewdef as _v

try:
    from fhir4ds.sqlquery.parser import parse_library
    lib = parse_library(json.loads(__lib_json))
    # Content selection is the planner's (desktop prefers
    # application/sql;dialect=duckdb) — never the adapter's (INV-1).
    from fhir4ds.sqlquery import select_best_content

    sql = select_best_content(lib.content).data

    # Setup DDL ships WITH the sample (setup.sql, generated at build time
    # via the composition runner) — no Pyodide-side composition at runtime
    # (the in-Pyodide duckdb execution proved too heavy and crashed the
    # worker). The App passes it through __setup_json.
    setup_sql = json.loads(__setup_json)
    result = {"ok": True, "sql": sql, "setup_sql": setup_sql}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception
    diag = diagnostic_from_exception(exc, context="sqlquery_library")
    result = {"ok": False, "diagnostics": [diag.to_dict()]}
json.dumps(result)
`);
  return JSON.parse(out) as ViewSqlResult;
}

/**
 * LIVE composition DDL derivation for SQLQuery samples.
 *
 * Phase 1 (Pyodide, TEXT ONLY): load the wheel's OMOP composition
 * manifest, plan the DDL steps and generate every view's SQL. Phase 2
 * (DuckDB-WASM): create the plain views and introspect their columns.
 * Phase 3 (Pyodide, TEXT ONLY): render the remaining DDL (union views
 * and projection wrappers) given the columns. Pyodide never executes
 * SQL — the earlier attempt to compose on a Pyodide-side duckdb
 * connection hung the worker.
 */
async function deriveCompositionDdl(): Promise<string[]> {
  await waitForBoot();
  const phase1: string = pyodide.runPython(`
import json
from pathlib import Path
import fhir4ds.viewdef as _vd_pkg
from fhir4ds.viewdef.runner import build_composition_plan, render_view_sqls

_manifest = str(Path(_vd_pkg.__file__).parent / "resources" / "omop" / "manifest.json")
_plan = build_composition_plan(_manifest)
_views = render_view_sqls(_plan, Path(_manifest).parent, "__vd_src")
json.dumps({"plan": _plan, "views": _views})
`);
  const { plan, views } = JSON.parse(phase1) as {
    plan: { schema: string; steps: unknown[] };
    views: Array<{ name: string; table_sql: string; sql: string }>;
  };

  await runRaw(`CREATE SCHEMA IF NOT EXISTS "${plan.schema}"`);
  const columns: Record<string, string[]> = {};
  const sqls: Record<string, string> = {};
  for (const v of views) {
    await runRaw(`CREATE OR REPLACE VIEW ${v.table_sql} AS\n${v.sql}`);
    const probe = (await runRaw(`SELECT * FROM ${v.table_sql} LIMIT 0`)) as {
      schema: { fields: Array<{ name: string }> };
    };
    columns[v.name] = probe.schema.fields.map((f) => f.name);
    sqls[v.name] = v.sql;
  }

  pyodide.globals.set("__plan_json", JSON.stringify(plan));
  pyodide.globals.set("__columns_json", JSON.stringify(columns));
  pyodide.globals.set("__sqls_json", JSON.stringify(sqls));
  const phase3: string = pyodide.runPython(`
import json
from fhir4ds.viewdef.runner import render_composition_ddl
json.dumps(render_composition_ddl(
    json.loads(__plan_json),
    json.loads(__columns_json),
    sql_by_view=json.loads(__sqls_json),
))
`);
  return JSON.parse(phase3) as string[];
}

async function generateViewSql(
  viewDefinition: Record<string, unknown>,
): Promise<ViewSqlResult> {
  await waitForBoot();
  pyodide.globals.set("__vd_json", JSON.stringify(viewDefinition));
  const out: string = pyodide.runPython(`
import json
from fhir4ds.viewdef.parser import parse_view_definition
from fhir4ds.viewdef.generator import SQLGenerator

try:
    vd = parse_view_definition(json.loads(__vd_json))
    gen = SQLGenerator(source_table="__vd_src")
    sql = gen.generate(vd)
    # View-target joins (rev 2): inline each referenced library view as a
    # CTE (the spec allows materialize-or-inline). The conceptmap library
    # VD flattens monolithic ConceptMap resources staged in __vd_src.
    setup_sql = []
    view_targets = sorted({j.view for j in vd.joins if j.view})
    if view_targets:
        from pathlib import Path
        import fhir4ds.viewdef as _v
        omop_dir = Path(_v.__file__).parent / "resources" / "omop"
        schema = gen.view_schema or "omop"
        ctes = ['CREATE SCHEMA IF NOT EXISTS "' + schema + '"']
        for vt in view_targets:
            stem = next((s for s in json.load(open(omop_dir / "manifest.json"))["views"]
                         if s.replace("-view", "").replace("-", "_") == vt
                         or s == vt or s.replace(".json", "") == vt), None)
            if stem is None:
                # try by VD name match against each library VD
                for f in omop_dir.glob("*-view.json"):
                    cand = json.load(open(f))
                    if cand.get("name") == vt:
                        stem = f.name.replace(".json", "")
                        break
            if stem is not None:
                tvd = parse_view_definition(json.load(open(omop_dir / (stem + ".json"))))
                tgen = SQLGenerator(source_table="__vd_src")
                tgen.view_schema = schema
                tsql = tgen.generate(tvd)
                ctes.append('CREATE OR REPLACE VIEW "' + schema + '"."' + vt + '" AS\\n' + tsql)
    result = {"ok": True, "sql": sql, "setup_sql": ctes if view_targets else []}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception
    diag = diagnostic_from_exception(exc, context="flatten_view")
    result = {"ok": False, "diagnostics": [diag.to_dict()]}
json.dumps(result)
`);
  return JSON.parse(out) as ViewSqlResult;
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
