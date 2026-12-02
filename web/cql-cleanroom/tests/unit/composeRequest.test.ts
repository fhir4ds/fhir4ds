/**
 * The compose request's `measure_reports` at the worker boundary
 * (`readMeasureReportsRequest`, src/lib/protocol.ts): the protocol's shape
 * is enforced where the data arrives. A request that is not that shape is a
 * sentence naming the problem — which the worker turns into a typed
 * diagnostic — never a TypeError, and never reports staged in their place.
 * The journey that speaks to the worker itself is journey 19
 * (tests/e2e/journey-compose.spec.ts).
 */

import { describe, expect, it } from "vitest";
import { readComposeTarget, readMeasureReportsRequest } from "../../src/lib/protocol";

const evaluated = {
  reports: [{ resourceType: "MeasureReport", id: "p1" }],
  provenance: { evaluated_at: "2026-12-01T22:00:00.000Z", stale: false },
};

describe("readMeasureReportsRequest", () => {
  it("passes through an evaluation's reports with their provenance", () => {
    expect(readMeasureReportsRequest(evaluated)).toEqual(evaluated);
    expect(readMeasureReportsRequest({ reports: [], provenance: { evaluated_at: "t", stale: true } })).toEqual({
      reports: [],
      provenance: { evaluated_at: "t", stale: true },
    });
  });

  it("passes through 'never evaluated' — both null", () => {
    expect(readMeasureReportsRequest({ reports: null, provenance: null })).toEqual({ reports: null, provenance: null });
  });

  it("names the problem for a missing measure_reports object", () => {
    for (const bad of [null, undefined, "reports", 3, []]) {
      const answer = readMeasureReportsRequest(bad);
      expect(answer).toMatch(/^measure_reports must be \{ reports, provenance \}: .* — got /);
      expect(answer).toContain("never evaluated");
    }
    expect(readMeasureReportsRequest(null)).toContain("got null");
    expect(readMeasureReportsRequest({})).toContain("provenance must be");
  });

  it("refuses reports without an evaluation, and an evaluation without its reports", () => {
    // Reports but no provenance: nothing says which evaluation produced them.
    expect(readMeasureReportsRequest({ reports: evaluated.reports, provenance: null })).toBe(
      "measure_reports must be { reports, provenance }: the session's MeasureReports (reports, an array) with where they came from (provenance { evaluated_at, stale }), or both null when the measure was never evaluated — provenance is null but reports is not (reports without an evaluation are not the session's).",
    );
    // Provenance but no reports: staging an empty table here would be the
    // empty-table success the composition must never show.
    for (const reports of [null, undefined, "x", { length: 1 }]) {
      expect(readMeasureReportsRequest({ reports, provenance: evaluated.provenance })).toMatch(/provenance is present but reports is not an array/);
    }
  });

  it("refuses a malformed provenance", () => {
    for (const provenance of [1, "x", [], {}, { evaluated_at: "t" }, { stale: false }, { evaluated_at: 1, stale: false }, { evaluated_at: "t", stale: "no" }]) {
      expect(readMeasureReportsRequest({ reports: [], provenance })).toMatch(/provenance must be \{ evaluated_at, stale \} or null; got /);
    }
  });
});

/** `target` of a compose request (plan §6.7 a): the node that runs, checked against the document. */
describe("readComposeTarget", () => {
  it("accepts the two shapes", () => {
    expect(readComposeTarget({ kind: "sqlquery" }, 2)).toEqual({ kind: "sqlquery" });
    expect(readComposeTarget({ kind: "view", index: 1 }, 2)).toEqual({ kind: "view", index: 1 });
  });

  it("names the problem for an index out of range, a non-integer index, and a target that is neither shape", () => {
    expect(readComposeTarget({ kind: "view", index: 2 }, 2)).toMatch(/^target must be .* — index 2 is outside 0\.\.1\.$/);
    expect(readComposeTarget({ kind: "view", index: -1 }, 2)).toMatch(/index -1 is outside 0\.\.1/);
    expect(readComposeTarget({ kind: "view", index: 1.5 }, 2)).toMatch(/index must be an integer; got 1\.5/);
    expect(readComposeTarget({ kind: "view" }, 2)).toMatch(/index must be an integer; got undefined/);
    expect(readComposeTarget({ kind: "query" }, 2)).toMatch(/kind must be "sqlquery" or "view"/);
    expect(readComposeTarget("patients", 2)).toMatch(/^target must be .* — got "patients"\.$/);
    expect(readComposeTarget(undefined, 2)).toMatch(/got undefined/);
  });
});
