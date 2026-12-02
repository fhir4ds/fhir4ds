/**
 * Typed client for the Viewing Room worker (main-thread side).
 * Auto-boots on first flatten call; boot status observable for the UI.
 */

import type { CapabilityResponse, ComposeCapability, ComposeStepsEnvelope, FlattenEnvelope, WorkerResponse } from "./protocol";
import type { ComposeDocument } from "../../../shared/compose/composeDocument";
import { composeTargetLabel, type ComposeTarget } from "../../../shared/compose/composeSteps";

export interface BootStatus {
  phase: "idle" | "booting" | "ready" | "error";
  wheelVersion?: string;
  error?: string;
  bootMs?: number;
  /** Whether the installed wheel can compose (probed once at boot). */
  compose?: ComposeCapability;
}

type BootListener = (status: BootStatus) => void;

let worker: Worker | null = null;
let nextId = 1;
const pending = new Map<number, { resolve: (r: WorkerResponse) => void; reject: (e: Error) => void }>();
let bootStatus: BootStatus = { phase: "idle" };
const bootListeners = new Set<BootListener>();

function emitBoot(status: BootStatus) {
  bootStatus = status;
  for (const l of bootListeners) l(status);
}

export function onBootStatus(listener: BootListener): () => void {
  bootListeners.add(listener);
  listener(bootStatus);
  return () => bootListeners.delete(listener);
}

export function getBootStatus(): BootStatus {
  return bootStatus;
}

function ensureWorker(): Worker {
  if (worker) return worker;
  worker = new Worker(new URL("../workers/viewing-room.worker.ts", import.meta.url), {
    type: "module",
  });
  worker.onmessage = (e: MessageEvent) => {
    const resp = e.data as WorkerResponse;
    if (resp.type === "boot") {
      const boot = resp as { id: number; type: "boot"; ok: boolean; wheelVersion?: string; bootMs?: number; error?: string; capabilities?: { compose: ComposeCapability } };
      if (boot.ok) {
        emitBoot({
          phase: "ready",
          wheelVersion: boot.wheelVersion,
          bootMs: boot.bootMs,
          compose: boot.capabilities?.compose ?? { ok: false, reason: "the boot response carried no compose capability" },
        });
      } else {
        emitBoot({ phase: "error", error: boot.error });
      }
      pending.get(resp.id)?.resolve(resp);
      pending.delete(resp.id);
      return;
    }
    const entry = pending.get(resp.id);
    if (!entry) return;
    pending.delete(resp.id);
  const cap = resp as CapabilityResponse;
    if (cap.ok) entry.resolve(resp);
    else entry.reject(new Error(cap.error ?? "worker error"));
  };
  worker.onerror = (e: ErrorEvent) => {
    emitBoot({ phase: "error", error: e.message || "worker failed to load" });
  };
  return worker;
}

export function boot(): Promise<WorkerResponse> {
  const w = ensureWorker();
  if (bootStatus.phase === "idle") emitBoot({ phase: "booting" });
  const id = nextId++;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    w.postMessage({ id, type: "boot" });
  });
}

/** Parse + generate + execute a ViewDefinition against staged resources. */
export async function flattenView(
  viewDefinition: Record<string, unknown>,
  resources: Array<Record<string, unknown>>,
  setupSql?: string[],
): Promise<FlattenEnvelope> {
  const w = ensureWorker();
  if (bootStatus.phase === "idle") {
    void boot(); // start boot; flatten waits for it in the worker
  }
  const id = nextId++;
  const resp = await new Promise<WorkerResponse>((resolve, reject) => {
    pending.set(id, { resolve, reject });
    w.postMessage({ id, type: "flatten_view", view_definition: viewDefinition, resources, setup_sql: setupSql });
  });
  const cap = resp as { ok: boolean; envelope?: string; error?: string };
  if (!cap.ok || !cap.envelope) {
    return {
      schema: 1,
      ok: false,
      diagnostics: [{ code: "worker_error", message: cap.error ?? "no envelope" }],
    };
  }
  return JSON.parse(cap.envelope) as FlattenEnvelope;
}

/**
 * Run a SQLQuery composition for `target` (the node the user is on). Every call is a full, correct
 * run up to that step; unchanged parts are served from the worker's cache and
 * the envelope's `cache` / `steps.*.reused` fields say what was reused.
 */
export async function composeSqlquery(
  compose: ComposeDocument,
  resources: Array<Record<string, unknown>>,
  target: ComposeTarget,
  compositionId: string,
): Promise<ComposeStepsEnvelope> {
  const w = ensureWorker();
  if (bootStatus.phase === "idle") {
    void boot(); // start boot; the op waits for it in the worker
  }
  const id = nextId++;
  const resp = await new Promise<WorkerResponse>((resolve, reject) => {
    pending.set(id, { resolve, reject });
    w.postMessage({ id, type: "compose_sqlquery", compose, stop_after: "execute", target, composition_id: compositionId, resources });
  });
  const cap = resp as { ok: boolean; envelope?: string; error?: string };
  if (!cap.ok || !cap.envelope) {
    return {
      schema: 1,
      ok: false,
      stop_after: "execute",
      steps: {
        generate: { status: "failed", views: [], sql: null, lint: [], reused: [], regenerated: [], query_reused: false, failed: { error_type: "WorkerError" } },
        create: { status: "not_run", created: [], reused: [], created_labels: [], dropped: [], create_statements: 0, failed: null },
        execute: { status: "not_run", target, target_label: composeTargetLabel(target, (i) => String(compose.views[i]?.label) || `views[${i}]`) },
      },
      cache: { first_run: true, mode: "uncacheable", planner_calls: 0, wheel: "", engine_generation: 0 },
      diagnostics: [{ code: "worker_error", message: cap.error ?? "no envelope" }],
    };
  }
  return JSON.parse(cap.envelope) as ComposeStepsEnvelope;
}
