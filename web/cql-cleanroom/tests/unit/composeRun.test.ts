/**
 * runComposerNode (lib/composeRun.ts) — the Cleanroom's transport from a
 * composition node to the engine, unit-tested against a FAKE worker: what it
 * sends, and that every way a run can go wrong comes back as THIS run's
 * envelope (never a silent empty result).
 */

import { describe, expect, it } from "vitest";
import { composeFailure } from "../../../shared/compose/composeSteps";
import type { ComposeDocument } from "../../../shared/compose/composeDocument";
import {
  COMPOSE_REPORTS_TABLE,
  MISSING_REPORTS_CODE,
  MISSING_REPORTS_SENTENCE,
  STALE_REPORTS_CODE,
  WORKER_ERROR_CODE,
  composeSourcePlan,
  runComposerNode,
  staleReportsMessage,
  type ComposerRequest,
} from "../../src/lib/composeRun";
import type { ComposeSqlQueryResult, ReportsProvenance } from "../../src/lib/protocol";

const view = (label: string, source: "dataset" | "measureReports") => ({
  kind: "view" as const,
  label,
  resource: `https://example.org/ViewDefinition/${label}`,
  source,
  viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] },
});
const query = (label: string, dependsOn: string[]) => ({ kind: "query" as const, label, resource: `https://example.org/SQLQuery/${label}`, sql: `SELECT * FROM ${label}`, dependsOn });

const doc: ComposeDocument = {
  compose: 3,
  name: "Demo",
  nodes: [view("reports", "measureReports"), view("patients", "dataset"), query("joined", ["reports", "patients"])],
};

const provenance: ReportsProvenance = { evaluated_at: "2026-12-03T10:00:00.000Z", stale: false };
const staleProvenance: ReportsProvenance = { evaluated_at: "2026-12-03T10:00:00.000Z", stale: true };
const reports = [{ resourceType: "MeasureReport", id: "r1" }];

/** A worker that records the request and answers as told. */
function fakeWorker(answer: (msg: Record<string, unknown>) => unknown): { request: ComposerRequest; calls: Array<Record<string, unknown>> } {
  const calls: Array<Record<string, unknown>> = [];
  const request = async (msg: Record<string, unknown>) => {
    calls.push(msg);
    return answer(msg);
  };
  return { request, calls };
}
const okEnvelope = (targetLabel: string): ComposeSqlQueryResult => ({
  ...(composeFailure({ stop_after: "execute", wheel: "w", engine_generation: 1, error_type: "x", code: "x", message: "x", target: { kind: "sqlquery" }, target_label: targetLabel }) as ComposeSqlQueryResult),
  ok: true,
  diagnostics: [],
  rows: [{ n: 1 }],
  columns: ["n"],
});
const answered = (envelope: unknown) => ({ ok: true, envelope: JSON.stringify(envelope) });

describe("composeSourcePlan — the Cleanroom's per-View source rule", () => {
  it("maps each View the node reaches to its table: the persistent resources table, or the staged MeasureReports table", () => {
    const plan = composeSourcePlan(doc, doc.nodes[2]);
    expect(plan).toEqual({
      ok: true,
      tables: {
        "https://example.org/ViewDefinition/reports": COMPOSE_REPORTS_TABLE,
        "https://example.org/ViewDefinition/patients": "resources",
      },
      readsReports: true,
    });
  });
  it("a View node reaches only itself", () => {
    const plan = composeSourcePlan(doc, doc.nodes[1]);
    expect(plan.ok && plan.tables).toEqual({ "https://example.org/ViewDefinition/patients": "resources" });
  });
  it("refuses a View without a source, naming it — never defaulted", () => {
    const { source: _drop, ...bare } = view("bare", "dataset");
    const problem = composeSourcePlan({ ...doc, nodes: [bare as never, doc.nodes[2]] }, doc.nodes[2]);
    expect(problem).toEqual({ ok: false, message: 'nodes[0] ("bare") must say which table it reads: source "dataset" (the loaded resources) or "measureReports" (the CQL output).' });
  });
});

describe("runComposerNode — target selection and the request", () => {
  it("sends compose_sqlquery with the ACTIVE node's target, the document, and the session's MeasureReports with their provenance", async () => {
    const w = fakeWorker(() => answered(okEnvelope("patients")));
    const env = await runComposerNode(doc, { kind: "node", index: 1 }, { measureReports: reports, reportsProvenance: provenance }, w.request, "vd_1");
    expect(w.calls).toHaveLength(1);
    expect(w.calls[0]).toMatchObject({
      type: "compose_sqlquery",
      composition_id: "vd_1",
      stop_after: "execute",
      target: { kind: "node", index: 1 },
      compose: doc,
      measure_reports: { reports, provenance },
    });
    expect(env.ok).toBe(true);
    expect(env.rows).toEqual([{ n: 1 }]);
  });
});

describe("runComposerNode — MeasureReports state × outcome", () => {
  it("fresh reports: the envelope passes through untouched (no diagnostic added)", async () => {
    const base = okEnvelope("joined");
    const w = fakeWorker(() => answered({ ...base, reports: { missing: false, stale: false, evaluated_at: provenance.evaluated_at } }));
    const env = await runComposerNode(doc, { kind: "node", index: 2 }, { measureReports: reports, reportsProvenance: provenance }, w.request, "vd_1");
    expect(env.ok).toBe(true);
    expect(env.diagnostics).toEqual([]);
    expect(env.reports).toEqual({ missing: false, stale: false, evaluated_at: provenance.evaluated_at });
  });

  it("stale reports: the run succeeds and carries a WARNING diagnostic naming the evaluation's time", async () => {
    const w = fakeWorker(() => answered({ ...okEnvelope("joined"), reports: { missing: false, stale: true, evaluated_at: staleProvenance.evaluated_at } }));
    const env = await runComposerNode(doc, { kind: "node", index: 2 }, { measureReports: reports, reportsProvenance: staleProvenance }, w.request, "vd_1");
    expect(env.ok).toBe(true);
    expect(env.diagnostics).toEqual([{ code: STALE_REPORTS_CODE, severity: "warning", message: staleReportsMessage(staleProvenance.evaluated_at) }]);
    expect(staleReportsMessage(staleProvenance.evaluated_at)).toContain("Re-evaluate");
    expect(env.reports?.stale).toBe(true);
  });

  it("absent reports: a FAILED envelope with an error diagnostic naming the cause — the worker's own words kept", async () => {
    const failure = composeFailure({
      stop_after: "execute", wheel: "w", engine_generation: 1, error_type: "MeasureReportsMissing", code: MISSING_REPORTS_CODE,
      message: MISSING_REPORTS_SENTENCE, reports: { missing: true, stale: false }, target: { kind: "sqlquery" }, target_label: "joined",
    });
    const w = fakeWorker(() => answered(failure));
    const env = await runComposerNode(doc, { kind: "node", index: 2 }, { measureReports: null, reportsProvenance: null }, w.request, "vd_1");
    expect(w.calls[0]).toMatchObject({ measure_reports: { reports: null, provenance: null } });
    expect(env.ok).toBe(false);
    expect(env.reports).toEqual({ missing: true, stale: false });
    // R28: as helpful as the View pane's old "waiting for the measure evaluation" —
    // it names what the View reads, why it cannot run, and what the user should do.
    expect(env.diagnostics).toEqual([{ code: MISSING_REPORTS_CODE, severity: "error", message: MISSING_REPORTS_SENTENCE }]);
    expect(env.rows).toBeUndefined();
  });

  it("absent reports but a worker envelope without the diagnostic: the transport adds it, and the run is a failure", async () => {
    const w = fakeWorker(() => answered({ ...okEnvelope("joined"), ok: false, reports: { missing: true, stale: false } }));
    const env = await runComposerNode(doc, { kind: "node", index: 2 }, { measureReports: null, reportsProvenance: null }, w.request, "vd_1");
    expect(env.ok).toBe(false);
    expect(env.diagnostics.map((d) => d.code)).toContain(MISSING_REPORTS_CODE);
    expect(env.diagnostics.find((d) => d.code === MISSING_REPORTS_CODE)?.severity).toBe("error");
  });

  it("a malformed measure_reports (provenance without reports) is a typed failure before any request is sent", async () => {
    const w = fakeWorker(() => answered(okEnvelope("joined")));
    const env = await runComposerNode(doc, { kind: "node", index: 2 }, { measureReports: null, reportsProvenance: provenance }, w.request, "vd_1");
    expect(w.calls).toHaveLength(0);
    expect(env.ok).toBe(false);
    expect(env.diagnostics[0]).toMatchObject({ code: "compose_request_invalid", severity: "error" });
    expect(env.diagnostics[0].message).toContain("provenance is present but reports is not an array");
  });
});

describe("runComposerNode — a request that does not answer is THIS run's failure (never an empty result)", () => {
  it("the worker answers { ok: false, error } (a thrown handler): worker_error carrying the worker's sentence", async () => {
    const w = fakeWorker(() => ({ ok: false, error: "engine worker stopped on purpose" }));
    const env = await runComposerNode(doc, { kind: "node", index: 2 }, { measureReports: reports, reportsProvenance: provenance }, w.request, "vd_1");
    expect(env.ok).toBe(false);
    expect(env.diagnostics).toEqual([{ code: WORKER_ERROR_CODE, severity: "error", message: "engine worker stopped on purpose" }]);
    expect(env.steps.execute).toMatchObject({ status: "failed", target_label: "joined" });
    expect(env.steps.generate.status).toBe("failed");
    expect(env.steps.create.status).toBe("not_run");
    expect(env.cache.planner_calls).toBe(0);
    expect(env.rows).toBeUndefined();
  });

  it("the request itself throws: worker_error with the thrown message", async () => {
    const request: ComposerRequest = async () => {
      throw new Error("worker is gone");
    };
    const env = await runComposerNode(doc, { kind: "node", index: 0 }, { measureReports: reports, reportsProvenance: provenance }, request, "vd_1");
    expect(env.ok).toBe(false);
    expect(env.diagnostics).toEqual([{ code: WORKER_ERROR_CODE, severity: "error", message: "worker is gone" }]);
    expect(env.steps.execute.target_label).toBe("reports");
  });

  it("an answer that is not an envelope (undefined, a number, a non-JSON envelope, a JSON object without steps): a typed failure naming the node", async () => {
    const answers: unknown[] = [undefined, 42, { ok: true }, { ok: true, envelope: "not json" }, { ok: true, envelope: JSON.stringify({ ok: true }) }];
    for (const answer of answers) {
      const w = fakeWorker(() => answer);
      const env = await runComposerNode(doc, { kind: "node", index: 1 }, { measureReports: reports, reportsProvenance: provenance }, w.request, "vd_1");
      expect(env.ok, JSON.stringify(answer)).toBe(false);
      expect(env.diagnostics[0].code, JSON.stringify(answer)).toBe(WORKER_ERROR_CODE);
      expect(env.steps.execute.target_label, JSON.stringify(answer)).toBe("patients");
      expect(env.rows, JSON.stringify(answer)).toBeUndefined();
    }
  });

  it("a target the document does not have: the failure names the position, never a blank run line", async () => {
    const w = fakeWorker(() => ({ ok: false, error: "no" }));
    const env = await runComposerNode(doc, { kind: "node", index: 9 }, { measureReports: reports, reportsProvenance: provenance }, w.request, "vd_1");
    expect(env.ok).toBe(false);
    expect(env.steps.execute.target_label).toBe("nodes[9]");
  });
});
