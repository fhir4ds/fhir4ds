/**
 * The footer's run status (plan §6.9 c, Amendment 4): one grammar, fixed —
 * "1 row" never "1 rows", a failure names its node with the UI's own words
 * (View / Query), and rows kept from an earlier run say whose they are.
 */

import { describe, expect, it } from "vitest";
import {
  COULD_NOT_RUN,
  elapsed,
  NO_NODES,
  nodeName,
  NOT_RUN_YET,
  rows,
  runningLine,
  staleRowsSentence,
  staleSqlSentence,
  statusLine,
  type NodeRef,
  type RowsFrom,
  type RunStatus,
} from "../../../shared/compose/composeStatus";
import { howItRan, composeNodeName } from "../../../shared/compose/composeReport";
import type { ComposeStepsEnvelope } from "../../../shared/compose/composeSteps";

const patients: RowsFrom = { kind: "view", label: "patients", rowCount: 66 };
const ok = (node: NodeRef, rowCount: number, elapsedMs: number | null = 800): RunStatus => ({ node, ok: true, rowCount, elapsedMs });
const failed = (node: NodeRef): RunStatus => ({ node, ok: false, elapsedMs: 300 });

describe("composeStatus", () => {
  it("says 1 row, 2 rows, 0 rows", () => {
    expect(rows(1)).toBe("1 row");
    expect(rows(2)).toBe("2 rows");
    expect(rows(0)).toBe("0 rows");
    expect(rows(66)).toBe("66 rows");
  });

  it("names a node with the UI's words only", () => {
    expect(nodeName({ kind: "view", label: "patients" })).toBe("View patients");
    expect(nodeName({ kind: "query", label: "adults" })).toBe("Query adults");
    for (const line of [statusLine(ok({ kind: "view", label: "p" }, 1), null), statusLine(failed({ kind: "query", label: "q" }), null)])
      expect(line).not.toMatch(/SQLQuery|SQLView|ViewDefinition/);
  });

  it("an ok run: kind, label, rows, elapsed", () => {
    expect(statusLine(ok({ kind: "view", label: "patients" }, 66), patients)).toBe("View patients · 66 rows · ran 0.8 s");
    expect(statusLine(ok({ kind: "query", label: "summary" }, 1), null)).toBe("Query summary · 1 row · ran 0.8 s");
    expect(statusLine(ok({ kind: "query", label: "summary" }, 1, null), null)).toBe("Query summary · 1 row · ran ");
  });

  it("the failed forms name the kind and the label and point nowhere — the reason is the notice block in the results (Amendment 5/6: no app has a Diagnostics tab)", () => {
    expect(COULD_NOT_RUN).toBe("could not run");
    expect(statusLine(failed({ kind: "view", label: "patients" }), null)).toBe("View patients could not run");
    expect(statusLine(failed({ kind: "query", label: "adults" }), null)).toBe("Query adults could not run");
    expect(statusLine(failed({ kind: "view", label: "x" }), { ...patients, rowCount: 0 })).toBe(
      "View x could not run. The table shows 0 rows from the last successful run of View patients.",
    );
    expect(statusLine({ node: null, ok: false, elapsedMs: null }, null)).toBe(NO_NODES);
  });

  it("the stale sentence names the earlier run's kind", () => {
    expect(staleRowsSentence(patients)).toBe("The table shows 66 rows from the last successful run of View patients.");
    expect(staleRowsSentence({ kind: "query", label: "adults", rowCount: 1 })).toBe(
      "The table shows 1 row from the last successful run of Query adults.",
    );
    expect(statusLine(failed({ kind: "query", label: "adults" }), patients)).toBe(
      "Query adults could not run. The table shows 66 rows from the last successful run of View patients.",
    );
  });

  it("RV-R31-01: the SQL counterpart of the stale sentence names the earlier run, in the same words", () => {
    // A failed run keeps the last successful run's statement; the SQL tab says WHOSE it is,
    // so a stale statement can never read as the current run's.
    expect(staleSqlSentence(patients)).toBe("The SQL below is from the last successful run of View patients.");
    expect(staleSqlSentence({ kind: "query", label: "adults", rowCount: 1 })).toBe(
      "The SQL below is from the last successful run of Query adults.",
    );
    for (const line of [staleSqlSentence(patients), staleSqlSentence({ kind: "query", label: "q", rowCount: 0 })])
      expect(line).not.toMatch(/SQLQuery|SQLView|ViewDefinition|node/i);
  });

  it("not run yet", () => {
    expect(statusLine(null, null)).toBe(NOT_RUN_YET);
    expect(statusLine(null, patients)).toBe(NOT_RUN_YET);
  });

  it("elapsed is display only", () => {
    expect(elapsed(null)).toBe("");
    expect(elapsed(0.843)).toBe("0.8 s");
  });
});

describe("How this ran names the node that ran (View / Query)", () => {
  const envelope = {
    steps: { generate: { status: "ok", views: [], reused: [], regenerated: [], query_reused: false }, create: { status: "ok", created: [], reused: [], dropped: [], create_statements: 0 }, execute: { status: "ok", row_count: 1, target: { kind: "sqlquery" }, target_label: "SQLQuery" } },
    cache: { first_run: true, mode: "full", planner_calls: 1 },
  } as unknown as ComposeStepsEnvelope;
  const kinds = ["view", "query"] as const;

  it("a Query target is named by the label the app passes", () => {
    expect(composeNodeName({ kind: "sqlquery" }, "SQLQuery", kinds, "adults")).toBe("Query adults");
    expect(composeNodeName({ kind: "sqlquery" }, "SQLQuery", kinds)).toBe("Query");
  });
  it("a View target is named by its document kind", () => {
    expect(composeNodeName({ kind: "view", index: 1 }, "adults", kinds)).toBe("Query adults");
    expect(composeNodeName({ kind: "view", index: 0 }, "patients", kinds)).toBe("View patients");
    expect(composeNodeName({ kind: "view", index: 0 }, "patients", ["view"])).toBe("View patients");
  });
  it("the execute line says 1 row and View/Query only", () => {
    const line = howItRan(envelope, kinds, "adults").execute.line;
    expect(line).toBe("③ Execute — ok · 1 row · Query adults");
    expect(line).not.toMatch(/SQLQuery|SQLView|ViewDefinition/);
  });
});

/**
 * Owner, 2026-12-04: "a pending run must show a spinner, not prose". The line is the shared one both
 * apps render (the spinner itself is the shared `ResultsTable`; the journeys prove the rendered
 * state) — `Not run yet.` is kept for exactly one state: no result, and nothing running.
 */
describe("a pending run names what is running", () => {
  const visit: NodeRef = { kind: "query", label: "visit_occurrence" };

  it("the running line uses the UI's words, and ends with an ellipsis", () => {
    expect(runningLine(visit)).toBe("Running Query visit_occurrence…");
    expect(runningLine({ kind: "view", label: "person_source" })).toBe("Running View person_source…");
    expect(runningLine(null)).toBe("Running…");
    expect(runningLine(visit)).not.toMatch(/SQLQuery|SQLView|ViewDefinition/);
  });

  it("nothing landed yet: the running line, never Not run yet.", () => {
    expect(statusLine(null, null, { node: visit })).toBe("Running Query visit_occurrence…");
    expect(statusLine(null, null, { node: visit })).not.toBe(NOT_RUN_YET);
    // Nobody has run anything and nothing is running: unchanged.
    expect(statusLine(null, null)).toBe(NOT_RUN_YET);
    expect(statusLine(null, null, null)).toBe(NOT_RUN_YET);
  });

  it("a settled result keeps its own line while the next run is in flight (no blanking)", () => {
    const settled = ok({ kind: "query", label: "person" }, 25, 700);
    expect(statusLine(settled, { kind: "query", label: "person", rowCount: 25 }, { node: visit })).toBe("Query person · 25 rows · ran 0.7 s");
  });
});
