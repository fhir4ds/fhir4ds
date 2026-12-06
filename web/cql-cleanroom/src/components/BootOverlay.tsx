import { useEffect, useState } from "react";
import type { ComposeCapability } from "../lib/protocol";

export type BootState =
  | { phase: "idle" }
  | { phase: "booting"; step: string; startedAt: number }
  | { phase: "ready"; wheelVersion: string; bootMs: number; compose?: ComposeCapability }
  | { phase: "error"; error: string };

export function BootOverlay({ state }: { state: BootState }) {
  if (state.phase === "ready" || state.phase === "idle") return null;
  return (
    <div className="boot-overlay" role="status" aria-live="polite">
      {state.phase === "booting" ? (
        <>
          <div className="boot-spinner" aria-hidden="true" />
          <div className="boot-title">CQL Cleanroom</div>
          <div className="boot-step" data-testid="boot-step">
            {state.step}
          </div>
          <div className="boot-hint">
            First boot downloads the engine (~40–60s); later boots are cached.
          </div>
        </>
      ) : (
        <>
          <div className="boot-title">Boot failed</div>
          <div className="boot-error" data-testid="boot-error">
            {state.error}
          </div>
        </>
      )}
    </div>
  );
}

/** Display the loaded wheel version (S2: pin visibility). */
export function VersionBadge({
  wheelVersion,
}: {
  wheelVersion: string | null;
}) {
  if (!wheelVersion) return null;
  return (
    <span className="version-badge" title="fhir4ds-v2 wheel bundled in this build">
      fhir4ds-v2 {wheelVersion}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Singleton worker client (StrictMode-safe; one Pyodide boot per page)
// ---------------------------------------------------------------------------

let sharedWorker: Worker | null = null;
// Last boot result, cached: a boot failure can fire BEFORE any overlay
// subscribes (the lazy-boot worker may be created during the
// server-detection window when useBootProgress is still skipped). Without
// the cache the failure dispatches to zero listeners and the overlay
// mounts into an eternal "Loading engine…" state.
let lastBootMsg: { type: string; ok: boolean; error?: string; wheelVersion?: string; bootMs?: number; capabilities?: { compose: ComposeCapability } } | null = null;
let bootListeners: Array<(m: any) => void> = [];
let requestListeners = new Map<number, (m: any) => void>();
/**
 * What a run is doing while it is doing it (a remote file's transfer), keyed by the request it belongs
 * to. A `compose_progress` message is NOT the answer: it is delivered here and the request keeps
 * waiting. `null` text means the transfer is over (or the run has nothing to report).
 */
let progressListeners = new Map<number, (progress: { text: string | null }) => void>();
let nextReqId = 1;

function getWorker(): Worker {
  if (sharedWorker) return sharedWorker;
  sharedWorker = new Worker(
    new URL("../workers/cleanroom.worker.ts", import.meta.url),
    { type: "module" },
  );
  // A module-worker whose chunk fails to LOAD (network error, stale hash)
  // never starts, so it can never postMessage a boot failure. Surface the
  // load failure through the same boot-listener protocol so the overlay
  // reaches its error state instead of hanging on "Loading engine…".
  sharedWorker.onerror = (ev: ErrorEvent) => {
    const detail = ev.message || "engine worker failed to load";
    const msg = { type: "boot", ok: false, error: `Engine worker failed to load: ${detail}` };
    lastBootMsg = msg;
    for (const fn of bootListeners) fn(msg);
  };
  sharedWorker.onmessage = (e: MessageEvent) => {
    const m = e.data as { id?: number; type?: string; text?: string | null };
    // A run's own progress line: delivered to that request's listener and NEVER mistaken for its answer
    // (the request would resolve on the first byte report and the run would be reported as no envelope).
    if (m && m.type === "compose_progress" && typeof m.id === "number") {
      progressListeners.get(m.id)?.({ text: typeof m.text === "string" ? m.text : null });
      return;
    }
    if (m && m.type === "boot") lastBootMsg = m as typeof lastBootMsg;
    for (const fn of bootListeners) fn(m);
    if (m && typeof m.id === "number" && requestListeners.has(m.id)) {
      const fn = requestListeners.get(m.id)!;
      requestListeners.delete(m.id);
      progressListeners.delete(m.id);
      fn(m);
    }
  };
  sharedWorker.postMessage({ id: 0, type: "boot" });
  return sharedWorker;
}

/**
 * Request/response over the singleton worker (id-correlated). Used by the
 * app panels and the e2e capability suite.
 *
 * `onProgress` receives whatever the request reports WHILE it runs (a composition's remote-file
 * transfer: `Downloading omop_concept_map · 12.3 of 27.0 MB`), and is dropped when the answer lands, so
 * a stale line can never outlive its run.
 */
export function workerRequest(msg: Record<string, unknown>, onProgress?: (progress: { text: string | null }) => void): Promise<any> {
  const worker = getWorker();
  const id = nextReqId++;
  return new Promise((resolve) => {
    if (onProgress) progressListeners.set(id, onProgress);
    requestListeners.set(id, resolve);
    worker.postMessage({ ...msg, id });
  });
}

export function useBootProgress(skip = false): BootState {
  const [state, setState] = useState<BootState>({ phase: "idle" });
  useEffect(() => {
    // S31: CONNECTED mode evaluates server-side — do NOT boot Pyodide at
    // page load (it was the ~10s startup cost). The worker boots lazily
    // on the first action that actually needs the in-browser engine
    // (standalone anything, connected selection runs).
    if (skip) {
      setState({ phase: "ready", wheelVersion: "", bootMs: 0 });
      return;
    }
    setState({ phase: "booting", step: "Loading engine…", startedAt: Date.now() });
    // A boot result may already have arrived (early worker failure during
    // the server-detect window, or a boot completed by an earlier mount).
    const pre = lastBootMsg;
    const listener = (msg: any) => {
      if (msg.type !== "boot") return;
      if (msg.ok) {
        setState({
          phase: "ready",
          wheelVersion: msg.wheelVersion,
          bootMs: msg.bootMs,
          compose: msg.capabilities?.compose ?? { ok: false, reason: "This page is running an older build of the app: reload to load the current one and the Views and Queries will appear." },
        });
      } else {
        setState({ phase: "error", error: msg.error ?? "unknown boot failure" });
      }
    };
    bootListeners.push(listener);
    if (pre) listener(pre); // replay a boot result that pre-dated this mount
    getWorker(); // idempotent: boots once per page
    return () => {
      bootListeners = bootListeners.filter((f) => f !== listener);
    };
  }, [skip]);
  return state;
}

// e2e bridge: expose workerRequest on window for Playwright
if (typeof window !== "undefined") {
  (window as any).__cleanroomRequest = workerRequest;
  (window as any).__cleanroomReady = () =>
    new Promise<boolean>((resolve) => {
      const check = () =>
        resolve(Boolean((window as any).__cleanroomBooted));
      const listener = (msg: any) => {
        if (msg.type === "boot") {
          (window as any).__cleanroomBooted = msg.ok;
          resolve(msg.ok);
        }
      };
      if ((window as any).__cleanroomBooted !== undefined) {
        check();
        return;
      }
      bootListeners.push(listener);
      getWorker();
    });
}
