/**
 * Owner batch 3 (2026-12-04): one load, one settled result in the console.
 *
 * The measured flash: on a load, the CQL evaluation's result landed first and the console
 * rendered the measure's own table, then the open View/Query's run landed and replaced it. These
 * tests pin the rule that removes that second state without any display delay.
 */

import { describe, expect, it } from "vitest";
import { consoleRunKind, pendingRunEnvelope } from "../../src/lib/consoleDisplay";

describe("consoleRunKind — the console shows the node while a node run is pending", () => {
  it("shows the node for the whole wait, even though the evaluation ran last", () => {
    // The evaluation has landed (lastRunKind === "cql") and the View's run is queued/in flight.
    expect(consoleRunKind("cql", true)).toBe("node");
    // The node run has landed: the node owns the console, as it did before.
    expect(consoleRunKind("node", true)).toBe("node");
  });

  it("renders the evaluation once when nothing is pending (no View or Query open)", () => {
    expect(consoleRunKind("cql", false)).toBe("cql");
    // A node that has run stays on screen until something else runs — unchanged from R30.
    expect(consoleRunKind("node", false)).toBe("node");
  });
});

describe("pendingRunEnvelope — the wait is honest, and nothing is blanked", () => {
  it("marks the run running without touching its rows or status", () => {
    const run = { running: false, rows: [{ a: 1 }], status: { ok: true }, seq: 3 };
    const pending = pendingRunEnvelope(run);
    expect(pending.running).toBe(true);
    expect(pending.rows).toEqual(run.rows);
    expect(pending.status).toEqual(run.status);
    expect(pending.seq).toBe(3);
  });

  it("leaves an already-running envelope alone (one object, not a copy per render)", () => {
    const run = { running: true, rows: [], status: null };
    expect(pendingRunEnvelope(run)).toBe(run);
  });
});
