/**
 * QA-06-004 (apply order) and QA-06-003 (a bounded join product) at the seam.
 *
 * Two facts a per-block cache must not lose:
 *
 *  - `planViews` arrives in DOCUMENT order, but `CREATE OR REPLACE VIEW` binds its body immediately, so a
 *    view whose `joins[].view` target is declared AFTER it cannot be created in that order. The planner
 *    ranks the views (`create_order`) and the run applies that rank — stable, so a node keeps its block.
 *  - `CREATE VIEW` is lazy, so nothing bounds a non-unique join's product until something reads it, and
 *    the engine then answers `Failed to allocate block`, naming nothing. The planner hands a
 *    JOIN-BEARING view a BOUNDED row count and the bound; the run stops at it, naming the view, its
 *    targets, the rows it saw and the cap.
 *
 * The planner double here answers a PREPARED plan, which is what the assertions are about; the real
 * three-way parity (Python plan ↔ this reducer ↔ a desktop replay) is pinned in Python.
 */

import { describe, expect, it } from "vitest";
import { ComposeCache } from "../../../shared/compose/composeCache";
import type { PlannedViewJson } from "../../../shared/compose/composeCache";
import type {
  CapabilityProbe,
  FullPlan,
  PartsPlan,
  PlannerArtifacts,
  PlannerFailure,
} from "../../../shared/compose/composePython";
import { runComposeSteps, type ComposeEngine } from "../../../shared/compose/composeSteps";

const LIBRARY = {
  resourceType: "Library",
  url: "https://example.org/SQL/Prepared",
  status: "active",
  content: [{ contentType: "application/sql;dialect=duckdb", data: "" }],
  relatedArtifact: [
    { type: "depends-on", label: "base", resource: "https://example.org/vd/base" },
    { type: "depends-on", label: "lk", resource: "https://example.org/lk" },
  ],
};

function view(label: string, extra: Partial<PlannedViewJson> = {}): PlannedViewJson {
  return {
    label,
    resource: `https://example.org/${label}`,
    sql: `SELECT 1 AS "${label}"`,
    create_sql: `CREATE OR REPLACE VIEW "${label}" AS SELECT 1 AS "${label}"`,
    drop_sql: `DROP VIEW IF EXISTS "${label}"`,
    columns_sql: `SELECT * FROM "${label}" LIMIT 0`,
    join_targets: [],
    row_count_sql: null,
    ...extra,
  };
}

/** Answers a fixed plan; `parts` answers the requested blocks, in request order. */
class PreparedPlanner {
  calls: string[] = [];
  constructor(
    private views: Array<PlannedViewJson & { root_index: number }>,
    private sql: string,
    private maxViewRows: number | null = null,
  ) {}
  async parts(parts: Array<number | "query">, _artifacts: PlannerArtifacts): Promise<PartsPlan> {
    this.calls.push(`parts:${JSON.stringify(parts)}`);
    const wanted = new Set(parts.filter((p): p is number => typeof p === "number"));
    const out: PartsPlan = {
      views: this.views.filter((v) => wanted.has(v.root_index)),
      max_view_rows: this.maxViewRows,
    };
    if (parts.includes("query")) {
      out.sql = this.sql;
      out.lint = [];
    }
    return out;
  }
  async full(_artifacts: PlannerArtifacts): Promise<FullPlan> {
    this.calls.push("full");
    return {
      views: this.views,
      sql: this.sql,
      lint: [],
      max_view_rows: this.maxViewRows,
    };
  }
  async wrapCreateFailure(label: string, resource: string, message: string): Promise<PlannerFailure> {
    return {
      error_type: "SQLQueryMaterializationError",
      diagnostic: { code: "evaluation_error", message: `Failed to materialize relatedArtifact.label='${label}' resource='${resource}': ${message}` },
    };
  }
  async capabilities(): Promise<CapabilityProbe> {
    return { ok: true, reason: null, version: "0.0.28" };
  }
}

/** Records statements and answers the bounded count from a scripted table. */
class CountingEngine implements ComposeEngine {
  log: string[] = [];
  held = new Set<string>();
  constructor(private counts: Record<string, number> = {}) {}
  async exec(sql: string): Promise<void> {
    this.log.push(sql);
    const label = /^CREATE OR REPLACE VIEW "([^"]+)"/.exec(sql)?.[1];
    if (label === undefined) throw new Error(`unexpected statement: ${sql}`);
    this.held.add(label);
  }
  async probeColumns(sql: string): Promise<string[]> {
    const label = /^SELECT \* FROM "([^"]+)"/.exec(sql)?.[1];
    if (label === undefined || !this.held.has(label)) throw new Error(`Catalog Error: Table with name ${label} does not exist!`);
    return [`col_${label}`];
  }
  async query(sql: string): Promise<{ columns: string[]; rows: Array<Record<string, unknown>> }> {
    this.log.push(sql);
    const counted = /FROM "([^"]+)" LIMIT \d+/.exec(sql);
    if (/SELECT count\(\*\)/.test(sql) && counted) {
      return { columns: ["rows"], rows: [{ rows: this.counts[counted[1]] ?? 0 }] };
    }
    return { columns: ["pid"], rows: [{ pid: "p1" }] };
  }
}

function run(planner: PreparedPlanner, engine: ComposeEngine, stop_after: "create" | "execute" = "create") {
  return runComposeSteps({
    stop_after,
    composition_id: "P",
    library: LIBRARY as unknown as Record<string, unknown>,
    deps: {
      "https://example.org/vd/base": { resource: "Patient", select: [], name: "base" },
      "https://example.org/lk": { resourceType: "Library", content: [] },
    },
    tables: {},
    cache: new ComposeCache(),
    wheelTag: "w",
    engine_generation: 1,
    planner: planner as never,
    engine,
    lintToDiagnostic: (i) => ({ code: "unsupported_feature", severity: "warning", message: i.message }),
  });
}

describe("QA-06-004 — the run applies the planner's creation order", () => {
  it("creates a join target before the view that joins it, whatever the document order says", async () => {
    // The document lists the consumer first (`base` joins `lk`); the planner ranks `lk` first.
    const planner = new PreparedPlanner(
      [
        { ...view("base", { join_targets: ["lk"] }), root_index: 0 },
        { ...view("lk"), root_index: 0 },
      ].map((v, i) => ({ ...v, create_order: i === 1 ? 0 : 1 })),
      'SELECT pid FROM "base"',
    );
    const engine = new CountingEngine();

    const env = await run(planner, engine);

    expect(env.ok).toBe(true);
    expect(engine.log.map((sql) => /"(?:base|lk)"/.exec(sql)?.[0])).toEqual(['"lk"', '"base"']);
    // What the run reports as its plan is the order it APPLIED.
    expect(env.steps.generate.views.map((v) => v.label)).toEqual(["lk", "base"]);
    expect(env.steps.create.created.map((c) => c.label)).toEqual(["lk", "base"]);
  });

  it("keeps a plan's own order when it carries no rank", async () => {
    const planner = new PreparedPlanner(
      [{ ...view("base"), root_index: 0 }, { ...view("lk"), root_index: 0 }],
      'SELECT pid FROM "base"',
    );
    const engine = new CountingEngine();

    const env = await run(planner, engine);

    expect(env.ok).toBe(true);
    expect(engine.log.map((sql) => /"(?:base|lk)"/.exec(sql)?.[0])).toEqual(['"base"', '"lk"']);
  });
});

describe("QA-06-003 — a join product over the bound stops the run, named", () => {
  const joinView = {
    ...view("wide", {
      join_targets: ["lk"],
      row_count_sql: 'SELECT count(*) AS rows FROM (SELECT 1 AS _one FROM "wide" LIMIT 1001) AS _bounded',
    }),
    root_index: 0,
  };
  const lookupView = { ...view("lk"), root_index: 0 };

  it("refuses a view that multiplied past the cap, naming view, target, rows and cap", async () => {
    const engine = new CountingEngine({ wide: 1001 });
    const env = await run(new PreparedPlanner([lookupView, joinView], 'SELECT pid FROM "wide"', 1000), engine);

    expect(env.ok).toBe(false);
    expect(env.steps.create.status).toBe("failed");
    expect(env.steps.create.failed?.label).toBe("wide");
    // The query never ran: the run stopped where the multiplication became attributable.
    expect(engine.log.filter((sql) => sql.startsWith("SELECT pid"))).toEqual([]);
    const message = env.diagnostics.map((d) => d.message).join("\n");
    expect(message).toContain('"wide"');
    expect(message).toContain('"lk"');
    expect(message).toContain("more than 1,000 rows");
    expect(message).toContain("not unique");
    expect(message).toContain("max_view_rows");
  });

  it("runs a join-bearing view under the cap, and asks for the bounded count once", async () => {
    const engine = new CountingEngine({ wide: 40 });
    const env = await run(
      new PreparedPlanner([lookupView, joinView], 'SELECT pid FROM "wide"', 1000),
      engine,
      "execute",
    );

    expect(env.ok).toBe(true);
    expect(engine.log.filter((sql) => sql.startsWith("SELECT count(*)")).length).toBe(1);
    expect(env.steps.execute.row_count).toBe(1);
  });

  it("never probes a view that declares no joins", async () => {
    const engine = new CountingEngine({});
    const plain = { ...view("plain"), root_index: 0 };
    const env = await run(new PreparedPlanner([plain], 'SELECT pid FROM "plain"', 1000), engine, "execute");

    expect(env.ok).toBe(true);
    expect(engine.log.filter((sql) => sql.includes("count(*)"))).toEqual([]);
  });

  it("does not bound anything when the plan carries no bound", async () => {
    const engine = new CountingEngine({ wide: 1_000_000 });
    const env = await run(new PreparedPlanner([lookupView, joinView], 'SELECT pid FROM "wide"', null), engine, "execute");

    expect(env.ok).toBe(true);
    expect(engine.log.filter((sql) => sql.includes("count(*)"))).toEqual([]);
  });
});
