/**
 * Cleanroom worker: single worker owning BOTH runtimes.
 *
 *  - Pyodide + fhir4ds-v2 wheel (deps=False doctrine): stateless
 *    operations (parse_cql, translate_cql, fhirpath_eval,
 *    validate_resource, resource_schema) → schema:1 envelopes serialized
 *    as JSON strings inside Python (S12: no toJs() deep marshaling).
 *  - duckdb-wasm (same worker): executes translated SQL behind the
 *    TS-side executor (evaluate_library / run_tests / explain_patient).
 *
 * EXACT-SQL DOCTRINE (plan §3.1): the SQL emitted by translate_cql is
 * executed VERBATIM — no regex/string rewriting anywhere (the cql-clinic
 * removeListExtractFhirpathWrappers workaround is NOT ported).
 * Dialect gaps are bugs filed against the translator or cql-macros.
 */

/// <reference lib="webworker" />
declare const self: any;
declare const __FHIR4DS_WHEEL_NAME__: string;
declare const __FHIR4DS_WHEEL_HASH__: string;

import type {
  ComposeSqlQueryResult,
  DatasetSpec,
  StopAfter,
  WorkerRequest,
  WorkerResponse,
} from "../lib/protocol";
import { readMeasureReportsRequest, type MeasureReportsRequest } from "../lib/protocol";
import { runSqlOnDuckDB, initDuckDB, engineGeneration, duckdbHandle } from "../lib/executor";
import { downloadingLine, loadRemoteSource, type RemoteSourceOrigin } from "../../../shared/compose/remoteSource";
import { md5Hex, md5Text } from "../../../shared/compose/md5";
import {
  builtTableFileName,
  evictBuiltTable,
  loadBuiltTable,
  mayCacheBuiltTable,
  rowCountMismatch,
  storeBuiltTable,
  type BuiltTableIdentity,
} from "../../../shared/compose/tableCache";
import { composeNodeDependencies, composeNodeLibrary, validateComposeDocument, type ComposeDocument, type ComposeRemoteSource } from "../../../shared/compose/composeDocument";
import { ComposeCache } from "../../../shared/compose/composeCache";
import { serialQueue } from "../../../shared/compose/serialQueue";
import { createPlanner, probeComposeCapability, type RunPython } from "../../../shared/compose/composePython";
import { composeFailure, composeTargetOfNode, runComposeSteps, type ComposeEngine, type NodeTarget, type RemoteSourceReport } from "../../../shared/compose/composeSteps";
import { readNodeTarget } from "../lib/protocol";
import { COMPOSE_REPORTS_TABLE, DATASET_TABLE, MISSING_REPORTS_CODE, MISSING_REPORTS_SENTENCE, NODE_ROW_CAP, composeSourcePlan } from "../lib/composeRun";

const PYODIDE_CDN = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/";

let pyodide: any = null;
let booted = false;
/** fhir4ds.__version__ of the installed wheel, read once at boot. */
let wheelVersion = "";
/**
 * The composition cache: generated SQL per view block and per query, per
 * wheel + engine generation. Owned by THIS worker; dies with it; never
 * persisted (feature plan §6.6 f).
 */
const composeCache = new ComposeCache();
/**
 * Remote files materialised into a TABLE in this session (owner, 2026-12-04: the concept map was re-read
 * on every run — 27 MB per run for the map, because `read_parquet(url)` in a view is a LAZY read;
 * owner, 2026-12-05: "download remote data in JS and load it into a table, instead of letting DuckDB
 * read the URL").
 *
 * The bytes come from `loadRemoteSource` (web/shared/compose/remoteSource.ts): fetched by us with
 * progress, VERIFIED against the pin's size and md5, cached by url + release + md5, and only then
 * registered with the engine as a file and copied into a table. DuckDB never sees a URL for a declared
 * source, so there is ONE way remote data arrives and it can be seen, checked and cached.
 *
 * The table is created once per (url, release, md5) and reused by every later run; a DIFFERENT session
 * (the app's `remote_session`, bumped when the workspace/dataset changes) drops them, so one workspace's
 * copy never answers another's question.
 */
const remoteSourceTables = new Map<string, { table: string; rows: number; origin: RemoteSourceOrigin; notes: string[] }>();
let remoteSourceSession: string | null = null;
/**
 * The plan views this session holds as plain TABLES (owner, 2026-12-04: "precompute the remote map
 * ONCE, not per query"). `signature` is what the row depends on — its SQL and its dependencies' SQL —
 * so an edited ViewDefinition rebuilds instead of answering stale rows; a new session drops them all.
 */
const sessionTableViewTables = new Map<string, { signature: string; rows: number; ms?: number }>();

/** The tables THIS APP owns, by name: a plan view may never be held under one of them. */
const APP_OWNED_TABLES = new Set([DATASET_TABLE, COMPOSE_REPORTS_TABLE]);
let bootFailed: string | null = null; // REV-C1-001: last boot error; cleared on retry
// Early capability calls WAIT for boot instead of racing it: pyodide
// sync runPython during an in-flight runPythonAsync crashes natively.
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

/** Reports the transfer of a remote source to the app (`compose_progress`, on the run's request id). */
type ReportProgress = (text: string | null) => void;

/** What the app receives while a run downloads a declared remote file: `null` once the transfer is over. */
interface ComposeProgressMessage {
  id: number;
  type: "compose_progress";
  text: string | null;
}

// COMPOSE requests are served one at a time, in arrival order (the viewing room's
// rule, `web/shared/compose/serialQueue.ts`): a compose run awaits the engine between
// statements, so two overlapping runs would interleave their staging — a
// `CREATE OR REPLACE` of the reports table landing between another run's INSERTs
// doubles its rows. Nothing is cancelled; a request that throws releases the queue.
// Every OTHER request keeps its own turn (a long CQL evaluation must not hold
// a schema lookup or a parse behind it).
const composeServing = serialQueue();
const serve = async (msg: WorkerRequest): Promise<void> => {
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
};
self.onmessage = (e: MessageEvent) => {
  const msg = e.data as WorkerRequest;
  if (msg.type === "compose_sqlquery") {
    void composeServing(() => serve(msg));
    return;
  }
  void serve(msg);
};

async function route(msg: WorkerRequest): Promise<WorkerResponse> {
  switch (msg.type) {
    case "boot":
      return boot();
    default:
      await waitForBoot();
  }

  switch (msg.type) {
    case "parse_cql":
      return envelope(msg, "parse_cql", {
        text: msg.text,
        include_ast: msg.include_ast === true,
      });
    case "compare_evidence":
      // Stateless dict-diff; runs entirely in Pyodide (no dataset, no SQL).
      return envelope(msg, "compare_evidence", {
        baseline: msg.baseline,
        current: msg.current,
        output_columns: msg.output_columns ?? null,
      });
    case "translate_cql":
      return envelope(msg, "translate_cql", {
        libraries: msg.libraries,
        main: msg.main,
        audit_mode: msg.audit_mode ?? "none",
        patient_ids: msg.patient_ids ?? null,
      });
    case "fhirpath_eval":
      return envelope(msg, "fhirpath_eval", {
        path: msg.path,
        resource: msg.resource,
      });
    case "validate_resource":
      return envelope(msg, "validate_resource", {
        resource: msg.resource,
      });
    case "resource_schema":
      return envelope(msg, "resource_schema", {
        resource_type: msg.resource_type,
      });
    case "resource_schema_tree":
      return envelope(msg, "resource_schema_tree", {
        resource_type: msg.resource_type,
        depth: msg.depth ?? null,
      });
    case "load_dataset":
      return envelope(msg, "load_dataset", {
        dataset: msg.dataset,
      });
    case "measure_from_definitions":
      return envelope(msg, "measure_from_definitions", {
        libraries: msg.libraries,
        main: msg.main,
        mapping: msg.mapping ?? null,
        library_urls: msg.library_urls ?? null,
      });
    case "dependency_closure":
      return envelope(msg, "dependency_closure", {
        libraries: msg.libraries,
        main: msg.main,
      });
    case "measure_population_map":
      return envelope(msg, "measure_population_map", {
        measure: msg.measure,
      });
    case "measure_report_from_rows":
      return envelope(msg, "measure_report_from_rows", {
        measure: msg.measure,
        rows: msg.rows,
        columns: msg.columns,
        period_start: msg.period_start ?? null,
        period_end: msg.period_end ?? null,
      });
    case "rows_from_measure_reports":
      return envelope(msg, "rows_from_measure_reports", {
        reports: msg.reports,
        population_codes: msg.population_codes ?? null,
      });
    case "flatten_view": {
      // Parse+generate the VD SQL in Pyodide (pure-Python viewdef
      // engine), stage resources + execute VERBATIM on duckdb-wasm —
      // same exact-SQL doctrine as evaluate (SO-3 temp-table staging).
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
      const resultJson = await stageAndRunFlat(
        gen.sql!,
        msg.resources,
      );
      return { id: msg.id, type: msg.type, ok: true, envelope: resultJson } as WorkerResponse;
    }
    case "compose_sqlquery": {
      // SQLQuery composition as three reported steps: GENERATE in Pyodide
      // (text only), CREATE on duckdb-wasm (the dataset's `resources` table
      // and a table staged from the session's MeasureReports), EXECUTE.
      // The target is checked here, at the worker boundary, against the document it runs.
      const target = readNodeTarget(msg.target, msg.compose.nodes.length);
      if (typeof target === "string") {
        return {
          id: msg.id,
          type: msg.type,
          ok: true,
          envelope: JSON.stringify(
            composeFailure({
              stop_after: msg.stop_after,
              wheel: wheelTag(),
              engine_generation: engineGeneration(),
              error_type: "ComposeRequestInvalid",
              code: "compose_request_invalid",
              message: target,
              target: { kind: "view", index: 0 },
              target_label: msg.compose.nodes[msg.compose.nodes.length - 1]?.label ?? "",
            }),
          ),
        } as WorkerResponse;
      }
      const envelope = await composeAndRun(
        msg.compose,
        msg.measure_reports,
        msg.stop_after,
        msg.composition_id,
        target,
        msg.dataset ?? null,
        msg.remote_session ?? null,
        // A remote file is downloaded INSIDE this run (a handful of seconds for 27 MB), so the transfer
        // reports its own progress to the app on the request's id — never a second message type the
        // request/response pair would mistake for the answer.
        (text) => self.postMessage({ id: msg.id, type: "compose_progress", text } satisfies ComposeProgressMessage),
      );
      return { id: msg.id, type: msg.type, ok: true, envelope: JSON.stringify(envelope) } as WorkerResponse;
    }
    case "compose_prefetch_sources": {
      // The declared files are loaded when the workspace OPENS, not by the first node that reads them
      // (owner batch 9, 2026-12-05). Same transfer/progress channel as a run's, on this request's id.
      const prefetched = await prefetchRemoteSources(msg.sources ?? [], msg.remote_session ?? null, (text) =>
        self.postMessage({ id: msg.id, type: "compose_progress", text } satisfies ComposeProgressMessage),
      );
      return { id: msg.id, type: msg.type, ok: true, sources: JSON.stringify(prefetched) } as WorkerResponse;
    }
    case "evaluate_snippet":
      // Console selection run: append the snippet as a hidden define,
      // evaluate with the shared executor narrowed to that column.
      return await executeSnippet(msg);
    case "evaluate_library":
    case "run_tests":
    case "explain_patient":
      // Execution capabilities: translate in Pyodide, execute on duckdb-wasm
      // behind the TS executor (same envelope shapes).
      return await executeCapability(msg);
  }
}

/**
 * evaluate_snippet (worker path). 6j — a selection is not always an
 * expression, so the synthesis is shape-aware:
 *   whole library   (starts with `library`) → run AS the library;
 *                   output = every define (output_columns omitted)
 *   statement block (define/valueset/parameter/context/…) → reuse the
 *                   original header (minus decls the selection
 *                   repeats), run the statements bare; output = every
 *                   define in the selection
 *   expression      → `define "__snippet__": (<snippet>)` appended to
 *                     the library, output_columns={"snippet":
 *                     "__snippet__"} (select + rename in one)
 * All three delegate to the evaluate_library executor. Diagnostics
 * pointing after the synthesized prefix are renumbered relative to the
 * selection's first line so they refer to what the user sees.
 * env.cql is always the exact executed text.
 */
async function executeSnippet(
  msg: Extract<WorkerRequest, { type: "evaluate_snippet" }>,
): Promise<WorkerResponse> {
  const body = msg.snippet.trim();
  if (!body) {
    return {
      id: msg.id,
      type: msg.type,
      ok: true,
      envelope: JSON.stringify({
        schema: 1,
        ok: false,
        diagnostics: [{ code: "input_error", message: "snippet must be a non-empty string" }],
      }),
    } as WorkerResponse;
  }
  const firstWord = (body.match(/^[A-Za-z]+/)?.[0] ?? "").toLowerCase();
  const statementKinds = new Set([
    "define",
    "valueset",
    "codesystem",
    "code",
    "parameter",
    "context",
    "using",
    "include",
  ]);
  const isWholeLibrary = firstWord === "library";
  const isStatementBlock = statementKinds.has(firstWord);

  let executedText: string;
  let outputColumns: Record<string, string> | undefined;
  // Lines to subtract from executed-file diagnostics so they point at
  // the selection; 0 = executed text IS the selection (no shift).
  let diagShift = 0;
  if (isWholeLibrary) {
    executedText = body;
    outputColumns = undefined;
  } else if (isStatementBlock) {
    const firstDefine = /^\s*define\b/m.exec(msg.main.text);
    const header = firstDefine
      ? msg.main.text.slice(0, firstDefine.index)
      : msg.main.text;
    const kept = header.split("\n").filter((line) => {
      const w = (line.match(/^\s*([A-Za-z]+)/)?.[1] ?? "").toLowerCase();
      if (!statementKinds.has(w)) return true;
      // `using` is unnamed — drop it when the selection has its own.
      if (w === "using") return !/^\s*using\b/m.test(body);
      const named = line.match(/"([^"]+)"|^\s*[A-Za-z]+\s+([A-Za-z][\w-]*)/);
      const name = named?.[1] ?? named?.[2];
      if (!name) return true;
      return !new RegExp(`\\b${w}\\s+"${name}"|\\b${w}\\s+${name}\\b`).test(body);
    });
    const headerText = kept.join("\n");
    diagShift = (headerText.match(/\n/g) ?? []).length;
    executedText = `${headerText}${body}\n`;
    outputColumns = undefined;
  } else {
    const count = (msg.main.text.match(/\n/g) ?? []).length;
    diagShift = count + (msg.main.text.endsWith("\n") ? 1 : 2);
    executedText = `${msg.main.text}\ndefine "__snippet__":\n  (${body})\n`;
    outputColumns = { snippet: "__snippet__" };
  }
  const runMain = { ...msg.main, text: executedText };
  const resp = (await executeCapability({
    ...msg,
    type: "evaluate_library",
    main: runMain,
    output_columns: outputColumns,
    emit_sql: true,
  })) as unknown as { envelope: string };
  try {
    const env = JSON.parse(resp.envelope) as {
      ok: boolean;
      cql?: string;
      diagnostics?: Array<{
        location?: {
          start_line?: number | null;
          end_line?: number | null;
        } | null;
      }>;
    };
    // REORG 6g: the executed CQL is the synthesized text, so the
    // console's SQL/AST/CQL tabs replay the selection run faithfully.
    env.cql = executedText;
    if (diagShift > 0) {
      // D2 (QA it5): EOF diagnostics sit one line PAST the selection end
      // (the parser reports EOF at the synthesized text's last line + 1).
      // Clamp renumbered lines to the selection's line count so a
      // diagnostic never points at a line the user cannot see.
      const selectionLines = body.split("\n").length;
      for (const d of env.diagnostics ?? []) {
        const loc = d.location;
        if (!loc) continue;
        if (loc.start_line != null && loc.start_line >= diagShift) {
          loc.start_line = Math.min(loc.start_line - diagShift, selectionLines);
        }
        if (loc.end_line != null && loc.end_line >= diagShift) {
          loc.end_line = Math.min(loc.end_line - diagShift, selectionLines);
        }
      }
    }
    return { id: msg.id, type: msg.type, ok: true, envelope: JSON.stringify(env) } as WorkerResponse;
  } catch {
    return { id: msg.id, type: msg.type, ok: true, envelope: resp.envelope } as WorkerResponse;
  }
}

/** Run a stateless Python operation and pass its JSON envelope through. */
async function envelope(
  msg: WorkerRequest,
  op: string,
  args: Record<string, unknown>,
): Promise<WorkerResponse> {
  if (op === "load_dataset") {
    // Dataset ops run on duckdb-wasm, not Pyodide (plan §3.1: datasets
    // bypass Pyodide entirely).
    const ds = args.dataset as DatasetSpec;
    await loadIntoDuckDB(ds);
    const total = ds.resources?.length ?? 0;
    const counts: Record<string, number> = {};
    for (const r of ds.resources ?? []) {
      const rt = (r as { resourceType?: string }).resourceType ?? "Unknown";
      counts[rt] = (counts[rt] ?? 0) + 1;
    }
    const env = JSON.stringify({
      schema: 1,
      ok: true,
      resource_counts: counts,
      total,
    });
    return { id: msg.id, type: op, ok: true, envelope: env } as WorkerResponse;
  }
  pyodide.globals.set("_op_name", op);
  pyodide.globals.set("__cleanroom_args", JSON.stringify(args));
    const json: string = pyodide.runPython(`
import json
from fhir4ds import operations as _ops
from fhir4ds.operations import LibraryText

class _Envelope:
    """Minimal schema:1 carrier for adapter-composed results."""
    @staticmethod
    def ok(payload):
        class _R:
            def to_dict(self_inner):
                return {"schema": 1, "ok": True, **payload}
        return _R()

    @staticmethod
    def from_error(diag):
        class _R:
            def to_dict(self_inner):
                return {"schema": 1, "ok": False, "diagnostics": [diag.to_dict()]}
        return _R()

_args = json.loads(__cleanroom_args)




def _run(op, a):
    # Per-op signature adapters: operations signatures are NOT uniform
    # (parse_cql is positional text; translate takes LibraryText objects).
    if op == "parse_cql":
        if a.get("include_ast"):
            return _ops.parse_cql(a["text"], include_ast=True)
        return _ops.parse_cql(a["text"])
    if op == "compare_evidence":
        return _ops.compare_evidence(
            a["baseline"], a["current"], output_columns=a.get("output_columns")
        )
    if op == "translate_cql":
        libs = [LibraryText(name=l["name"], text=l["text"]) for l in a["libraries"]]
        main = LibraryText(name=a["main"]["name"], text=a["main"]["text"])
        pids = a.get("patient_ids")
        mode = a.get("audit_mode") or "none"
        if mode in ("population", "full"):
            return _ops.translate_cql(libs, main, audit_mode=mode, patient_ids=pids)
        return _ops.translate_cql(libs, main)
    if op == "fhirpath_eval":
        return _ops.fhirpath_eval(a["path"], a["resource"])
    if op == "validate_resource":
        return _ops.validate_resource(a["resource"])
    if op == "resource_schema":
        return _ops.resource_schema(a["resource_type"])
    if op == "resource_schema_tree":
        return _ops.resource_schema_tree(
            a["resource_type"], depth=a.get("depth")
        )
    if op == "measure_from_definitions":
        libs = [LibraryText(name=l["name"], text=l["text"]) for l in a["libraries"]]
        main = LibraryText(name=a["main"]["name"], text=a["main"]["text"])
        return _ops.measure_from_definitions(
            libs, main, mapping=a.get("mapping"), library_urls=a.get("library_urls")
        )
    if op == "dependency_closure":
        libs = [LibraryText(name=l["name"], text=l["text"]) for l in a["libraries"]]
        main = LibraryText(name=a["main"]["name"], text=a["main"]["text"])
        ordered, missing = _ops.dependency_closure(libs, main)
        return _Envelope.ok({
            "libraries": [{"name": l.name, "text": l.text} for l in ordered],
            "missing": missing,
        })
    if op == "measure_population_map":
        pairs, diag = _ops.measure_population_map(a["measure"])
        if diag is not None:
            return _Envelope.from_error(diag)
        return _Envelope.ok({"pairs": [{"code": c, "define": d} for c, d in pairs]})
    if op == "measure_report_from_rows":
        return _ops.measure_report_from_rows(
            a["measure"], a["rows"], a["columns"],
            period_start=a.get("period_start"),
            period_end=a.get("period_end"),
        )
    if op == "rows_from_measure_reports":
        return _ops.rows_from_measure_reports(
            a["reports"], population_codes=a.get("population_codes")
        )
    raise ValueError(f"unknown op: {op}")

result = _run(_op_name, _args)
json.dumps(result.to_dict())
`);
  return { id: msg.id, type: op, ok: true, envelope: json } as WorkerResponse;
}

type ExecCapabilityMsg = Extract<
  WorkerRequest,
  { type: "evaluate_library" | "run_tests" | "explain_patient" }
>;

async function executeCapability(msg: ExecCapabilityMsg): Promise<WorkerResponse> {
  // 1. Translate (population SQL shape; audit structs for explain)
  const isExplain = msg.type === "explain_patient";
  const trArgs: Record<string, unknown> = {
    libraries: msg.libraries,
    main: msg.main,
    // population: plain boolean columns (evaluate_library / run_tests);
    // full: audit structs (explain_patient unwraps {result, evidence}).
    audit_mode: isExplain ? "full" : "population",
    patient_ids: isExplain ? [msg.patient_id] : null,
    output_columns: (msg as { output_columns?: Record<string, string> | null }).output_columns ?? null,
    parameters: (msg as { parameters?: Record<string, unknown> | null }).parameters ?? null,
  };
  pyodide.globals.set("__cleanroom_args", JSON.stringify(trArgs));
  pyodide.globals.set("_op_name", "translate_cql");
  const trJson: string = pyodide.runPython(`
import json
from fhir4ds import operations as _ops
from fhir4ds.operations import LibraryText

_args = json.loads(__cleanroom_args)
_libs = [LibraryText(name=l["name"], text=l["text"]) for l in _args["libraries"]]
_main = LibraryText(name=_args["main"]["name"], text=_args["main"]["text"])
_pids = _args.get("patient_ids")
_mode = _args.get("audit_mode") or "population"
_oc = _args.get("output_columns")
_params = _args.get("parameters")
_r = _ops.translate_cql(_libs, _main, audit_mode=_mode, patient_ids=_pids, output_columns=_oc, parameters=_params)
json.dumps(_r.to_dict())
`);
  const tr = JSON.parse(trJson);
  if (!tr.ok) {
    return { id: msg.id, type: msg.type, ok: true, envelope: trJson } as WorkerResponse;
  }

  // 2. Dataset load (inline resources → duckdb-wasm resources table)
  const ds = (msg as { dataset?: DatasetSpec | null }).dataset;
  if (ds && (ds.resources?.length || ds.valueset_resources?.length)) {
    await loadIntoDuckDB(ds);
  }

  // 3. Execute the SQL VERBATIM on duckdb-wasm + shape the envelope in TS
  const execArgs: import("../lib/executor").ExecArgs = {
    capability: msg.type,
    library: msg.main.name,
    sql: tr.sql as string,
    column_types: tr.column_types as Record<string, string>,
    tests: msg.type === "run_tests" ? msg.tests : null,
    patient_id: msg.type === "explain_patient" ? msg.patient_id : null,
    output_columns: msg.output_columns ?? null,
    emit_sql: msg.type === "evaluate_library" && msg.emit_sql === true,
  };
  const envelopeJson = await runSqlOnDuckDB(execArgs);
  return { id: msg.id, type: msg.type, ok: true, envelope: envelopeJson } as WorkerResponse;
}

/**
 * The dataset last staged into `resources` — its exact JSON. Staging 2,772 resources as one giant INSERT is
 * seconds of DuckDB-WASM work, and every run that reads the dataset used to repeat it: the table it fills
 * is the same table, with the same rows (owner's "under 1 second": this was most of what was left).
 */
let stagedDataset: string | null = null;

async function loadIntoDuckDB(ds: DatasetSpec): Promise<void> {
  const signature = JSON.stringify(ds);
  const rows: Array<{ patient_ref: string | null; resourceType: string; id: string | null; resource: unknown }> = [];
  for (const r of ds.resources ?? []) {
    const rt = typeof (r as any).resourceType === "string" ? (r as any).resourceType : null;
    const id = typeof (r as any).id === "string" ? (r as any).id : null;
    // F3 (QA it15): desktop FHIRDataLoader rejects these at load — exclude
    // them here too so a programmatic dataset cannot silently evaluate
    // resources the engine's own validator refuses (parity contract).
    if (id !== null && !/^[A-Za-z0-9-.]{1,64}$/.test(id)) {
      console.warn(
        "[loadIntoDuckDB] excluded resource with invalid FHIR id:",
        JSON.stringify(id).slice(0, 80),
        "resourceType:",
        rt,
      );
      continue;
    }
    rows.push({
      patient_ref: rt === "Patient" ? id : patientRefOf(r as Record<string, unknown>),
      resourceType: rt ?? "",
      id,
      resource: JSON.stringify(r),
    });
  }
  await initDuckDB();
  // The SAME dataset is already in the table: staging it again would re-write identical rows (and re-seed
  // the same ValueSets). A different dataset — or a page's first load — stages in full.
  if (stagedDataset === signature) return;
  stagedDataset = signature;
  if (rows.length) {
    // Fresh dataset per load: clear prior rows so runs are deterministic.
    const stmts = [
      "DELETE FROM resources",
      `
      INSERT INTO resources (patient_ref, resourceType, id, resource)
      SELECT patient_ref, resourceType, id, resource FROM (
        SELECT * FROM (VALUES ${rows
          .map(
            (r) =>
              `(${sqlNullable(r.patient_ref)}, ${sqlStr(r.resourceType)}, ${sqlNullable(r.id)}, ${sqlStr(String(r.resource))})`,
          )
          .join(", ")})
      ) AS t(patient_ref, resourceType, id, resource)
      `,
    ];
    for (const stmt of stmts) {
      try {
        await runSqlOnDuckDBRaw(stmt);
      } catch (err) {
        console.error(
          "[loadIntoDuckDB] statement failed:",
          String(err),
          "| sql:",
          JSON.stringify(stmt.slice(0, 300)),
        );
        throw err;
      }
    }
  }
  // PASS2 G2: bridge ValueSet resources into the WASM engine's
  // g_valueset_cache (in_valueset reads the C++ cache, not a table).
  // Workspace terminology arrives via DatasetSpec.valueset_resources.
  if (ds.valueset_resources?.length) {
    const { valuesetToRows, seedValuesetCache } = await import(
      "../lib/valuesetBridge"
    );
    const { rows: vsRows, warnings } = valuesetToRows(
      ds.valueset_resources as Array<Record<string, unknown>>,
    );
    for (const w of warnings) {
      console.warn("[valuesetBridge]", w);
    }
    await seedValuesetCache(vsRows, runSqlOnDuckDBRaw);
  }
  // NOTE: an absent valueset_resources does NOT clear the cache — an
  // in-flight un-terminologied evaluation racing a seeded one would
  // wipe it between load and execute. seedValuesetCache() clears
  // before seeding (fresh state per load); an empty run simply reuses
  // the session cache.
}

function patientRefOf(r: Record<string, unknown>): string | null {
  // Patient-typed reference doctrine (loader QA-001): only Patient refs
  const subj = r.subject ?? r.patient;
  if (!subj || typeof subj !== "object") return null;
  const ref = (subj as Record<string, unknown>).reference;
  if (typeof ref !== "string") return null;
  const parts = ref.split("/").filter(Boolean);
  if (parts.length >= 2 && parts[parts.length - 2] === "Patient") {
    return parts[parts.length - 1];
  }
  return null;
}

function sqlStr(v: string | null): string {
  return v === null ? "NULL" : `'${v.replace(/'/g, "''")}'`;
}

function sqlNullable(v: string | null): string {
  return sqlStr(v);
}

async function runSqlOnDuckDBRaw(sql: string): Promise<unknown> {
  return (await import("../lib/executor")).runRaw(sql);
}

// ---------------------------------------------------------------------------
// flatten_view helpers (Pyodide generates VD SQL; duckdb-wasm executes)
// ---------------------------------------------------------------------------

interface ViewSqlResult {
  ok: boolean;
  sql: string | null;
  diagnostics: Array<Record<string, unknown>> | null;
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
    gen = SQLGenerator(source_table="__cleanroom_flatten_src")
    sql = gen.generate(vd)
    result = {"ok": True, "sql": sql}
except Exception as exc:
    from fhir4ds.operations.errors import diagnostic_from_exception
    diag = diagnostic_from_exception(exc, context="flatten_view")
    result = {"ok": False, "diagnostics": [diag.to_dict()]}
json.dumps(result)
`);
  return JSON.parse(out) as ViewSqlResult;
}


/** Hand a Python snippet plus its globals to Pyodide; returns its last expression. */
const runPython: RunPython = (code, globals) => {
  for (const [key, value] of Object.entries(globals)) pyodide.globals.set(key, value);
  return pyodide.runPython(code) as string;
};

/** DuckDB-WASM as the composition engine sees it: apply, probe, query — each throws on failure. */
const composeEngine: ComposeEngine = {
  async exec(sql: string): Promise<void> {
    await runSqlOnDuckDBRaw(sql);
  },
  async probeColumns(sql: string): Promise<string[]> {
    const probe = (await runSqlOnDuckDBRaw(sql)) as { schema: { fields: Array<{ name: string }> } };
    return probe.schema.fields.map((f) => f.name);
  },
  async query(sql: string) {
    // The cap is the ENGINE's, not the app's: a result is materialized as ONE JSON string, and the OMOP
    // example's concept-map node (3.3 million rows) is larger than V8 can hold — the worker failed with
    // "Invalid string length" before the app could cap anything. ONE row past the cap is fetched so the
    // app can still tell "exactly the cap" from "more than the cap" and say which it is.
    const capped = `SELECT * FROM (\n${sql.trim().replace(/;\s*$/, "")}\n) AS _compose_capped LIMIT ${NODE_ROW_CAP + 1}`;
    const result = (await runSqlOnDuckDBRaw(capped)) as {
      schema: { fields: Array<{ name: string }> };
      toArray: () => Promise<Array<Record<string, unknown>>>;
    };
    const columns = result.schema.fields.map((f) => f.name);
    const rowsRaw = await result.toArray();
    return {
      columns,
      rows: rowsRaw.map((row) => {
        const out: Record<string, unknown> = {};
        for (const c of columns) out[c] = row[c] === undefined ? null : row[c];
        return JSON.parse(JSON.stringify(out, jsonSafeReplacer)) as Record<string, unknown>;
      }),
    };
  },
};

function wheelTag(): string {
  return `${__FHIR4DS_WHEEL_HASH__}‖${wheelVersion}`;
}

/** The table that holds one remote file for this session: deterministic, and safe as a bare identifier. */
export function remoteSourceTableName(url: string): string {
  let hash = 0;
  for (let i = 0; i < url.length; i += 1) hash = (Math.imul(hash, 31) + url.charCodeAt(i)) >>> 0;
  const base =
    (url.split("/").pop() ?? "source")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 40) || "source";
  return `__cr_remote_${base}_${hash.toString(16)}`;
}

/**
 * This session's copies are DROPPED when the session changes (the workspace or its data changed), so one
 * workspace's remote file or held table never answers another's question. Used by the run path and by the
 * eager prefetch (owner batch 9), which must land in the SAME session the first run will use.
 */
async function adoptRemoteSession(remoteSession: string | null): Promise<void> {
  if (remoteSourceSession === remoteSession) return;
  await dropRemoteSourceTables();
  await dropSessionViewTables();
  remoteSourceSession = remoteSession;
}

/**
 * One load per declared file, shared by every caller that wants it (owner batch 9, 2026-12-05).
 *
 * The file is loaded when the workspace OPENS, by the app's own prefetch request, and the first node that
 * reads it arrives while that load may still be in flight. Without this map the run would download the same
 * 27 MB a second time (two `fetch`es, two verifications, two tables) — the duplicate load the owner's batch-7
 * doctrine forbids. A joiner awaits the SAME promise and reports the table as reused, because it did none of
 * the work.
 */
const remoteSourceInflight = new Map<string, Promise<{ table: string; status: "materialised"; rows: number; origin: RemoteSourceOrigin; notes: string[] }>>();

async function dropRemoteSourceTables(): Promise<void> {
  if (remoteSourceTables.size === 0) return;
  await initDuckDB();
  for (const { table } of remoteSourceTables.values()) {
    try {
      await runSqlOnDuckDBRaw(`DROP TABLE IF EXISTS "${table.replace(/"/g, '""')}"`);
    } catch (err) {
      // A table we cannot drop is not silently forgotten: it is named, and the map forgets it anyway so
      // the next run recreates it under the same name (CREATE OR REPLACE), never reads a stale copy.
      console.warn(`[remote source] could not drop "${table}": ${err instanceof Error ? err.message : String(err)}`);
    }
  }
  remoteSourceTables.clear();
}

/**
 * Release ONE held table: the document no longer holds that View or Query, so nothing may answer under the
 * name. `true` when it was held (and is now gone).
 */
async function releaseSessionView(label: string): Promise<boolean> {
  if (!sessionTableViewTables.has(label)) return false;
  sessionTableViewTables.delete(label);
  await initDuckDB();
  await runSqlOnDuckDBRaw(`DROP TABLE IF EXISTS "${label.replace(/"/g, '""')}"`);
  return true;
}

/** Drop every table this session held for a plan view — a new session never reads the old one's copies. */
async function dropSessionViewTables(): Promise<void> {
  if (sessionTableViewTables.size === 0) return;
  await initDuckDB();
  for (const label of [...sessionTableViewTables.keys()]) {
    try {
      await runSqlOnDuckDBRaw(`DROP TABLE IF EXISTS "${label.replace(/"/g, '""')}"`);
    } catch (err) {
      console.warn(`[session table] could not drop "${label}": ${err instanceof Error ? err.message : String(err)}`);
    }
  }
  sessionTableViewTables.clear();
}

/**
 * Hold one plan view as a plain TABLE for this session (owner, 2026-12-04 — the concept map was
 * deduplicated and supplement-merged by EVERY query, over 3.3M rows).
 *
 * The table's content is the view's own SQL, run ONCE. `signature` covers that SQL plus every planned
 * dependency's (the reducer folds them in plan order), so a changed ViewDefinition, a new remote
 * release or a new dataset rebuilds rather than serving a stale answer — the same rule the SQL cache
 * obeys (a stale hit is a wrong answer, never a speed-up).
 */
async function holdSessionView(
  view: {
    label: string;
    sql: string;
    signature: string;
  },
  context: { sources?: ComposeRemoteSource[] } = {},
): Promise<{ status: "held" | "reused"; rows: number; ms?: number; source?: "rebuilt" | "cache"; notes?: string[] }> {
  await initDuckDB();
  const held = sessionTableViewTables.get(view.label);
  if (held && held.signature === view.signature) return { status: "reused", rows: held.rows };
  const label = view.label.replace(/"/g, '""');

  // ---- the BUILT-TABLE cache (owner batch 8, item C) ------------------------
  // The compute, not the transfer, is the warm load's floor (batch 7: 14.5–16.3 s of the ~29 s is this
  // table's FHIRPath flattening). So the bytes the engine produced are kept, and a later session that
  // would compute the SAME answer (same signature, same dataset, same pins, same engine build, same
  // cache version) rebuilds the table from them instead. Every input of the answer is in the key — see
  // `shared/compose/tableCache.ts` — so a hit is the same table, and a damaged entry is a miss.
  const identity: BuiltTableIdentity = {
    label: view.label,
    signature: view.signature,
    dataset: datasetIdentity(),
    sources: (context.sources ?? []).map((s) => ({ url: s.url, release: s.release, md5: s.md5 })),
    engine: wheelTag(),
  };
  const gate = mayCacheBuiltTable(identity, { needsDataset: view.sql.includes(DATASET_TABLE) });
  const notes: string[] = [];
  const started = performance.now();
  if (gate.ok) {
    const lookup = await loadBuiltTable(identity);
    notes.push(...lookup.notes);
    if (lookup.hit) {
      const restored = await restoreBuiltTable(view.label, label, identity, lookup.entry);
      if (restored.ok) {
        const ms = Math.round(performance.now() - started);
        sessionTableViewTables.set(view.label, { signature: view.signature, rows: restored.rows, ms });
        return { status: "held", rows: restored.rows, ms, source: "cache", notes };
      }
      notes.push(...restored.notes);
    }
  } else {
    notes.push(`not cached: ${gate.why}`);
  }

  // The build is ONE statement, and its cost is reported (`… precomputed once in 26.4 s`): it is the
  // reason the first run of a session is slow and every later run of the same node is not.
  // A VIEW of the same name from an earlier run cannot coexist with a table — but a table this session
  // already holds under that name can (its signature changed, so it is rebuilt). Only ask the engine for
  // a view when we are not the owner of that name.
  if (!held) await runSqlOnDuckDBRaw(`DROP VIEW IF EXISTS "${label}"`);
  await runSqlOnDuckDBRaw(`CREATE OR REPLACE TABLE "${label}" AS ${view.sql}`);
  const rows = await countHeldTable(label);
  const builtMs = Math.round(performance.now() - started);
  // Offer the bytes to the cache — only when the build was expensive enough to be worth exporting (a
  // cheap table would spend more on COPY than the rebuild it saves), and never silently: what the cache
  // could not do rides the run's own line.
  if (gate.ok && builtMs >= MIN_CACHEABLE_BUILD_MS) {
    notes.push(...(await storeHeldTableBytes(identity, label, rows)));
  }
  const ms = Math.round(performance.now() - started);
  sessionTableViewTables.set(view.label, { signature: view.signature, rows, ms });
  return { status: "held", rows, ms, source: "rebuilt", notes };
}

/**
 * The dataset's identity for the built-table cache: the md5 of the exact JSON staged into `resources`.
 * Memoised by the string itself, so a new dataset always yields a new identity and never a stale one.
 */
let stagedDatasetDigest: { source: string; md5: string } | null = null;

function datasetIdentity(): string {
  if (!stagedDataset) return "";
  if (stagedDatasetDigest?.source !== stagedDataset) stagedDatasetDigest = { source: stagedDataset, md5: md5Text(stagedDataset) };
  return stagedDatasetDigest.md5;
}

/**
 * A table cheaper than this to build is not worth exporting: `COPY … TO parquet` walks every row, so the
 * bytes cost O(rows) to produce and the cache would spend more time writing than the rebuild it saves.
 * Measured (batch 8, this tree): `dataset_conceptmap` 18.9–20.1 s for 108,690 rows (cached — the whole
 * point), `omop_conceptmap` 1.8–2.0 s for 3.3 M rows (cheap to rebuild, expensive to export: deliberately
 * left to batch 7's dedup, not cached), `drug_exposure__*` 0.0–0.5 s (not cached).
 */
const MIN_CACHEABLE_BUILD_MS = 5000;

/** The rows a held table has, counted the same way the build reports it. */
async function countHeldTable(label: string): Promise<number> {
  const counted = (await runSqlOnDuckDBRaw(`SELECT count(*) AS n FROM "${label}"`)) as {
    toArray: () => Promise<Array<{ n: unknown }>>;
  };
  const [row] = await counted.toArray();
  return Number(row?.n ?? 0);
}

async function dropEngineFileQuietly(name: string): Promise<void> {
  try {
    const handle = duckdbHandle();
    if (handle?.db) await handle.db.dropFile(name);
  } catch {
    // The file is an engine-side scratch copy; failing to remove it wastes bytes, not correctness.
  }
}

/**
 * Rebuild a held table from stored bytes: register the Parquet, `CREATE TABLE … AS SELECT * FROM
 * read_parquet(<registered>)`, then COUNT it and compare with the count the entry was stored with. A
 * mismatch drops both the table and the entry and returns `ok: false` — the caller computes it again, so a
 * cache can make a session faster but can never answer something else.
 */
async function restoreBuiltTable(
  displayLabel: string,
  label: string,
  identity: BuiltTableIdentity,
  entry: { bytes: Uint8Array; rows: number },
): Promise<{ ok: true; rows: number } | { ok: false; notes: string[] }> {
  const handle = duckdbHandle();
  if (!handle?.db) return { ok: false, notes: [`${displayLabel} could not be restored: the engine handle is gone`] };
  const file = builtTableFileName(identity);
  try {
    await handle.db.registerFileBuffer(file, entry.bytes);
  } catch (err) {
    return { ok: false, notes: [`a cached build of ${displayLabel} could not be registered (${errorText(err)}); computing it again`] };
  }
  try {
    await runSqlOnDuckDBRaw(`CREATE OR REPLACE TABLE "${label}" AS SELECT * FROM read_parquet('${file}')`);
  } catch (err) {
    await dropEngineFileQuietly(file);
    await runSqlOnDuckDBRaw(`DROP TABLE IF EXISTS "${label}"`).catch(() => undefined);
    return { ok: false, notes: [`a cached build of ${displayLabel} could not be rebuilt (${errorText(err)}); computing it again`] };
  }
  await dropEngineFileQuietly(file);
  const rows = await countHeldTable(label);
  if (rows !== entry.rows) {
    await runSqlOnDuckDBRaw(`DROP TABLE IF EXISTS "${label}"`).catch(() => undefined);
    return { ok: false, notes: await evictBuiltTable(identity, { why: rowCountMismatch(entry.rows, rows) }) };
  }
  return { ok: true, rows };
}

/** Export a freshly built table to Parquet and store its bytes (best effort, reported, never silent). */
async function storeHeldTableBytes(identity: BuiltTableIdentity, label: string, rows: number): Promise<string[]> {
  const handle = duckdbHandle();
  if (!handle?.db) return [`${identity.label} was built but could not be cached (no engine handle); the next session computes it again`];
  const file = builtTableFileName(identity);
  try {
    await runSqlOnDuckDBRaw(`COPY (SELECT * FROM "${label}") TO '${file}' (FORMAT PARQUET)`);
  } catch (err) {
    await dropEngineFileQuietly(file);
    return [`${identity.label} was built but could not be exported for caching (${errorText(err)}); the next session computes it again`];
  }
  try {
    const bytes: Uint8Array = await handle.db.copyFileToBuffer(file);
    return await storeBuiltTable(identity, { bytes, rows, md5: md5Hex(bytes) });
  } catch (err) {
    return [`${identity.label} was built but could not be cached (${errorText(err)}); the next session computes it again`];
  } finally {
    await dropEngineFileQuietly(file);
  }
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * Materialise ONE declared remote file into a table, once per session.
 *
 * The order is the point: our own `fetch` (streamed, so the pending run can say `Downloading … · 12.3 of
 * 27.0 MB`), the pin's size and md5 verified, the Cache API consulted/stored by url + release + md5, and
 * only then `registerFileBuffer` + `CREATE TABLE … AS SELECT * FROM read_parquet('<registered name>')`.
 * A file that is not the pinned one stops the run (typed failure, no table, no partial read) and DuckDB
 * is never given a URL for a declared source.
 */
async function materialiseRemoteSource(
  source: ComposeRemoteSource,
  progress?: (text: string | null) => void,
): Promise<{ table: string; status: "materialised" | "reused"; rows: number; origin: RemoteSourceOrigin; notes: string[] }> {
  const key = `${source.url}|${source.release}|${source.md5}`;
  const known = remoteSourceTables.get(key);
  if (known) return { table: known.table, status: "reused", rows: known.rows, origin: known.origin, notes: known.notes };
  // A load already in flight for this file (the workspace's own prefetch, usually) is JOINED, never
  // repeated: one download, one verification, one table (owner batch 9). The joiner did no work, so it
  // reports the table as reused.
  const running = remoteSourceInflight.get(key);
  if (running) return { ...(await running), status: "reused" };
  const load = createRemoteSourceTable(source, progress);
  remoteSourceInflight.set(key, load);
  try {
    return await load;
  } finally {
    remoteSourceInflight.delete(key);
  }
}

/**
 * Download, verify, cache and load ONE declared remote file into this session's table. The bytes never reach
 * the engine as a URL: they are registered under a name of our choosing, read once into a table, and the
 * registered file is released (the table owns the data).
 */
async function createRemoteSourceTable(
  source: ComposeRemoteSource,
  progress?: (text: string | null) => void,
): Promise<{ table: string; status: "materialised"; rows: number; origin: RemoteSourceOrigin; notes: string[] }> {
  const key = `${source.url}|${source.release}|${source.md5}`;
  await initDuckDB();
  const name = source.used_by[0] ?? source.url.split("/").pop() ?? "the remote source";
  let loaded: Awaited<ReturnType<typeof loadRemoteSource>>;
  try {
    loaded = await loadRemoteSource(
      { url: source.url, release: source.release, md5: source.md5, size_bytes: source.size_bytes },
      { onProgress: (p) => progress?.(downloadingLine(name, p)) },
    );
  } finally {
    // The line belongs to the transfer: once it is over (success or failure) the pending state is the
    // spinner again, and a failure's sentence comes from the envelope, not from a stale byte count.
    progress?.(null);
  }
  // A cache we could not use is visible, never a quiet extra download.
  for (const note of loaded.notes) console.warn(`[remote source] ${note}`);
  const db = duckdbHandle()?.db;
  if (!db) throw new Error("the engine is not available, so the remote source could not be registered");
  const table = remoteSourceTableName(source.url);
  const file = `${table}.parquet`;
  // The bytes are the engine's input: registered under a name of OUR choosing, read once into a table,
  // and then released (the table owns the data; holding the file too would double 27 MB in wasm memory).
  await db.registerFileBuffer(file, loaded.bytes);
  try {
    await runSqlOnDuckDBRaw(
      `CREATE OR REPLACE TABLE "${table.replace(/"/g, '""')}" AS SELECT * FROM read_parquet('${file.replace(/'/g, "''")}')`,
    );
  } finally {
    try {
      await db.dropFile(file);
    } catch (err) {
      // Not fatal — the table is built — but a file we cannot release is named, not forgotten.
      console.warn(`[remote source] could not release "${file}" from the engine: ${err instanceof Error ? err.message : String(err)}`);
    }
  }
  const counted = (await runSqlOnDuckDBRaw(`SELECT count(*) AS n FROM "${table.replace(/"/g, '""')}"`)) as {
    toArray: () => Promise<Array<{ n: unknown }>>;
  };
  const [row] = await counted.toArray();
  const rows = Number(row?.n ?? source.row_count);
  remoteSourceTables.set(key, { table, rows, origin: loaded.origin, notes: loaded.notes });
  return { table, status: "materialised", rows, origin: loaded.origin, notes: loaded.notes };
}

/**
 * The workspace's declared remote files, loaded ONCE when it OPENS (owner batch 9, 2026-12-05: "load
 * declared remote sources when an example/workspace opens, not on the first node that reads them").
 *
 * It is the SAME work a run does when it reaches a declared file — download, verify against the pin, cache,
 * create the session's table — and it lands in the SAME session (`adoptRemoteSession`), so the first node that
 * reads the file finds the table and reports it `reused`. The line the app shows while this happens is the
 * transfer's own progress (`Downloading omop_conceptmap · 12.3 of 27.0 MB`), and each file's measured cost
 * travels back so the app can say what the load cost (`precomputed once in n s`).
 */
async function prefetchRemoteSources(
  sources: ComposeRemoteSource[],
  remoteSession: string | null,
  progress?: (text: string | null) => void,
): Promise<RemoteSourceReport[]> {
  await adoptRemoteSession(remoteSession);
  const report: RemoteSourceReport[] = [];
  for (const source of sources) {
    const started = performance.now();
    let held: Awaited<ReturnType<typeof materialiseRemoteSource>>;
    try {
      held = await materialiseRemoteSource(source, progress);
    } catch (err) {
      // Louder than a run's failure could be: this one happens with no run to attach it to, so the app must
      // say WHICH file failed and why. Nothing is retried silently and no table is left half-built.
      const who = source.used_by.length > 0 ? source.used_by.join(", ") : source.url;
      throw new Error(`${who} could not be loaded when the workspace opened: ${err instanceof Error ? err.message : String(err)}`);
    }
    const ms = held.status === "materialised" ? Math.round(performance.now() - started) : undefined;
    report.push({
      url: source.url,
      table: held.table,
      status: held.status,
      origin: held.origin,
      note: held.notes.length > 0 ? held.notes.join("; ") : undefined,
      release: source.release,
      size_bytes: source.size_bytes,
      rows: held.rows,
      labels: source.used_by,
      ms,
    });
  }
  return report;
}

/**
 * Run a composition up to `stop_after` through the shared step runner.
 *
 * Two tables exist here, so every ViewDefinition view must SAY which one it
 * reads (`source`); a view without one is refused before anything runs —
 * never defaulted. `measureReports` views read a table staged from the
 * session's MeasureReports: if the measure was never evaluated the run FAILS
 * ("no MeasureReports in this session") — an empty table is never staged as
 * success (INV-4). When the reports are older than the CQL, the run succeeds
 * and the envelope says so (`reports.stale`) for the pane to banner. Stale
 * reports are a warning; absent ones are a failure.
 *
 * The connection is shared with everything else in the Cleanroom: the
 * composition's views stay in it (inspectable), retired labels are dropped
 * by the runner, and the dataset table is never touched.
 */
async function composeAndRun(
  doc: ComposeDocument,
  measureReports: MeasureReportsRequest,
  stopAfter: StopAfter,
  compositionId: string,
  target: NodeTarget,
  dataset: DatasetSpec | null = null,
  remoteSession: string | null = null,
  reportProgress?: ReportProgress,
): Promise<ComposeSqlQueryResult> {
  // The failure envelope names the node that could not run, like a successful one does:
  // the node's label, or its position when the node is gone — never a blank run line.
  const node = doc.nodes[target.index];
  const targetLabel = node ? node.label : `nodes[${target.index}]`;
  const runnerTarget = composeTargetOfNode(node ?? { kind: "view" });
  const failure = (error_type: string, code: string, message: string, reports?: { missing: boolean; stale: boolean }) =>
    composeFailure({ stop_after: stopAfter, wheel: wheelTag(), engine_generation: engineGeneration(), error_type, code, message, reports, target: runnerTarget, target_label: targetLabel });

  const problem = validateComposeDocument(doc);
  if (problem || !node) return failure("ComposeDocumentInvalid", "compose_invalid", problem ?? `nodes[${target.index}] does not exist`);
  // The request's own shape is checked here, at the worker boundary: a
  // malformed `measure_reports` is a typed diagnostic of the run, not a
  // TypeError in the worker and never an empty reports table.
  const requested = readMeasureReportsRequest(measureReports);
  if (typeof requested === "string") return failure("ComposeRequestInvalid", "compose_request_invalid", requested);
  // Every View of the DOCUMENT must SAY which table it reads (`source`) — the Cleanroom's
  // source rule, defined once in `composeSourcePlan` (lib/composeRun.ts) and applied here, at the
  // worker boundary, exactly as the transport that feeds a node to this handler does.
  const plan = composeSourcePlan(doc, node);
  if (!plan.ok) return failure("ComposeSourceMissing", "compose_invalid", plan.message);
  const tables = plan.tables;
  const deps = composeNodeDependencies(node, doc);
  const needsReports = plan.readsReports;
  // A run whose Views read the DATASET stages it here, from the request: the same `resources` table an
  // evaluation stages. This is the only path that creates it for a workspace that is never evaluated (a
  // Views-and-Queries-only example), which otherwise answered 0 rows for every View and every Query.
  const needsDataset = Object.values(tables).includes(DATASET_TABLE);
  if (needsReports && !requested.provenance) {
    return failure(
      "MeasureReportsMissing",
      MISSING_REPORTS_CODE,
      // R28: one sentence, shared with the transport — the retired View pane's
      // "waiting for the measure evaluation" line, made as helpful as it was.
      MISSING_REPORTS_SENTENCE,
      { missing: true, stale: false },
    );
  }

  await waitForBoot();
  // A DIFFERENT session (the workspace or its data changed) never reads the previous one's copies.
  await adoptRemoteSession(remoteSession);
  const provenance = requested.provenance;
  // An evaluation's provenance means its reports are the array it produced
  // (readMeasureReportsRequest); nothing is staged when none is needed.
  const reports = provenance ? requested.reports : [];
  const envelope: ComposeSqlQueryResult = await runComposeSteps({
    stop_after: stopAfter,
    composition_id: compositionId,
    target: runnerTarget,
    document_labels: doc.nodes.map((n) => n.label),
    library: composeNodeLibrary(node, doc),
    deps,
    tables,
    cache: composeCache,
    wheelTag: wheelTag(),
    engine_generation: engineGeneration(),
    planner: createPlanner(runPython),
    engine: composeEngine,
    stage: async () => {
      if (needsDataset) {
        await initDuckDB();
        await loadIntoDuckDB(dataset ?? { resources: [] });
      }
      if (!needsReports) return;
      await initDuckDB();
      // The reports are data, not SQL: re-staged from the session on every
      // run that needs them, in batches (one giant VALUES list spikes
      // DuckDB-WASM parse memory).
      await runSqlOnDuckDBRaw(`CREATE OR REPLACE TEMP TABLE ${COMPOSE_REPORTS_TABLE} (resource JSON)`);
      if (reports.length === 0) {
        await runSqlOnDuckDBRaw(`INSERT INTO ${COMPOSE_REPORTS_TABLE} SELECT NULL WHERE false`);
        return;
      }
      const BATCH = 150;
      for (let i = 0; i < reports.length; i += BATCH) {
        const values = reports
          .slice(i, i + BATCH)
          .map((r) => `('${JSON.stringify(r).replace(/'/g, "''")}')`)
          .join(", ");
        await runSqlOnDuckDBRaw(`INSERT INTO ${COMPOSE_REPORTS_TABLE} VALUES ${values}`);
      }
    },
    lintToDiagnostic: (w) =>
      ({
        code: "unsupported_feature",
        severity: "warning",
        message: `${w.message} (line ${w.line}: ${w.excerpt})`,
        detail: `lint:${w.code}`,
        location: { start_line: w.line, start_column: 0, end_line: w.line },
      }) as unknown as ComposeSqlQueryResult["diagnostics"][number],
    // A declared remote file is downloaded by US (verified against its pin), cached, and read ONCE per
    // session from a table; the run's SQL names that table (owner, 2026-12-04 / 2026-12-05). The report
    // says which run read it and whether the bytes came from the network or the browser cache
    // (`envelope.sources` → "How this ran"), and the transfer's progress rides `reportProgress`.
    remote: { declared: doc.sources ?? [], materialise: (source) => materialiseRemoteSource(source, reportProgress) },
    // The session-stable dependencies (a source View over the loaded data, the deduplicated concept map)
    // are held as tables once and read as tables by every later run. A view that reads the session's
    // MeasureReports is NEVER held: those change without a session change.
    session_tables: {
      // Two rules, both about SESSION IDENTITY — never about speed:
      //  - a view that reads the session's MeasureReports is never held: those change without a session change;
      //  - a label the app's own tables own ("resources", the reports table, a remote copy) is never held: the
      //    plan's own CREATE has to be the thing that refuses that name, loudly, as it always did.
      reusable: (view) => !view.sql.includes(COMPOSE_REPORTS_TABLE) && !APP_OWNED_TABLES.has(view.label),
      hold: (view) => holdSessionView(view, { sources: doc.sources ?? [] }),
      held: () => [...sessionTableViewTables.keys()],
      release: releaseSessionView,
    },
    target_name: targetLabel,
  });
  if (needsReports && provenance) {
    envelope.reports = { missing: false, stale: provenance.stale, evaluated_at: provenance.evaluated_at };
  }
  return envelope;
}

/** DuckDB-WASM hands back BigInt for 64-bit integers; JSON has no BigInt. */
function jsonSafeReplacer(_key: string, value: unknown): unknown {
  return typeof value === "bigint" ? value.toString() : value;
}

/** Stage resources into the isolated SO-3 temp table, run VD SQL verbatim. */
async function stageAndRunFlat(
  sql: string,
  resources: Array<Record<string, unknown>>,
): Promise<string> {
  await initDuckDB();
  const values = resources
    .map((r) => `('${JSON.stringify(r).replace(/'/g, "''")}')`)
    .join(", ");
  const staged = [
    "CREATE OR REPLACE TEMP TABLE __cleanroom_flatten_src (resource JSON)",
    values
      ? `INSERT INTO __cleanroom_flatten_src VALUES ${values}`
      : "INSERT INTO __cleanroom_flatten_src SELECT NULL WHERE false",
  ];
  const envelope: Record<string, unknown> = { schema: 1, ok: true };
  try {
    for (const stmt of staged) await runSqlOnDuckDBRaw(stmt);
    const result = (await runSqlOnDuckDBRaw(sql)) as {
      schema: { fields: Array<{ name: string }> };
      toArray: () => Promise<Array<Record<string, unknown>>>;
    };
    const columns = result.schema.fields.map((f) => f.name);
    const rowsRaw = await result.toArray();
    const rows = rowsRaw.map((row) => {
      const out: Record<string, unknown> = {};
      for (const c of columns) {
        out[c] = row[c] === undefined ? null : row[c];
      }
      return out;
    });
    envelope.sql = sql;
    envelope.columns = columns;
    envelope.rows = JSON.parse(JSON.stringify(rows));
  } catch (err) {
    envelope.ok = false;
    envelope.diagnostics = [
      {
        code: "evaluation_error",
        severity: "error",
        message: String(err instanceof Error ? err.message : err),
      },
    ];
  } finally {
    try {
      await runSqlOnDuckDBRaw("DROP TABLE IF EXISTS __cleanroom_flatten_src");
    } catch {
      /* cleanup best-effort */
    }
  }
  return JSON.stringify(envelope);
}

// ---------------------------------------------------------------------------
// boot
// ---------------------------------------------------------------------------

async function boot(): Promise<WorkerResponse> {
  if (booted) {
    return { id: 0, type: "boot", ok: true };
  }
  // A previous failed boot may retry: clear the error and re-run.
  bootFailed = null;
  const t0 = Date.now();
  try {
    const { loadPyodide } = await import(
      /* @vite-ignore */ `${PYODIDE_CDN}pyodide.mjs`
    );
    pyodide = await loadPyodide({ indexURL: PYODIDE_CDN });

    // Pyodide-hosted binary packages imported by fhir4ds at module load.
    // The wheel is installed deps=False; pure-Python deps come separately.
    await pyodide.loadPackage(["micropip", "duckdb", "orjson", "pyarrow"]);

    const wheelUrl = new URL(
      /* @vite-ignore */ `./${__FHIR4DS_WHEEL_NAME__}?v=${__FHIR4DS_WHEEL_HASH__}`,
      import.meta.url,
    ).href;
    pyodide.globals.set("__wheel_url__", wheelUrl);
    // runPythonAsync: the block awaits micropip.install (top-level await)
    await pyodide.runPythonAsync(`
import micropip, json

await micropip.install([
    "antlr4-python3-runtime>=4.10",
    "python-dateutil>=2.8",
])
await micropip.install(__wheel_url__, deps=False)
`);

    pyodide.runPython(`
# Boot resource assertions (S16): bundled .cql includes AND on-demand SD
# JSONs must resolve in MEMFS or later capabilities crash at first use.
from importlib import resources as _res
for _name in ("FHIRHelpers", "QICoreCommon", "Status"):
    _p = _res.files("fhir4ds.cql.resources.cql").joinpath(_name + ".cql")
    assert _p is not None and _p.is_file(), f"bundled CQL missing: {_name}"

from fhir4ds.cql.paths import get_resource_path as _grp
_sd_dir = _grp("fhir", "r4")
for _rt in ("Patient", "Observation", "Condition", "Encounter", "Procedure",
            "MedicationRequest", "ServiceRequest", "DeviceRequest",
            "CommunicationRequest", "Coverage"):
    _f = _sd_dir / (_rt + ".json")
    assert _f.is_file(), f"StructureDefinition missing in wheel: {_rt}"

import fhir4ds
__wheel_version__ = fhir4ds.__version__
`);

    wheelVersion = pyodide.runPython("__wheel_version__") as string;
    // One import per boot: can the INSTALLED wheel compose?
    const compose = probeComposeCapability(runPython);

    // Smoke: every stateless capability imports + the new ones execute.
    pyodide.runPython(`
from fhir4ds import operations as _ops
_v = _ops.validate_resource({"resourceType": "Patient", "id": "boot-check"})
assert _v.valid is True, "validate_resource boot smoke failed"
_s = _ops.resource_schema("Patient")
assert _s.ok and any(f["name"] == "gender" for f in _s.fields), \\
    "resource_schema boot smoke failed"
_t = _ops.resource_schema_tree("Observation")
assert _t.ok and any(c["name"] == "valueQuantity" for c in _t.root["children"]), \\
    "resource_schema_tree boot smoke failed"
`);

    // duckdb-wasm on the same worker (execution runtime)
    await initDuckDB();

    markBootDone();
    return {
      id: 0,
      type: "boot",
      ok: true,
      wheelVersion,
      bootMs: Date.now() - t0,
      capabilities: { compose },
    };
  } catch (err) {
    // REV-C1-001: do NOT mark booted on failure — a retry `boot` message
    // must re-attempt, not short-circuit ok:true. Release current waiters
    // (their capability calls fail loudly against the un-booted worker);
    // `booted` stays false so a later boot request runs the real path.
    bootFailed = err instanceof Error ? err.message : String(err);
    for (const w of bootWaiters) w();
    bootWaiters.length = 0;
    return {
      id: 0,
      type: "boot",
      ok: false,
      error: bootFailed,
    };
  }
}
