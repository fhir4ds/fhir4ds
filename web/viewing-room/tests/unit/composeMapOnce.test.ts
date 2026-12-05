/**
 * The concept map is deduplicated ONCE, and no reader re-deduplicates it (owner, 2026-12-05).
 *
 * The previous optimisation held the map as a session table so that `SELECT DISTINCT` + the supplement
 * union + the anti-join ran once per session; the risk this file exists for is that the work creeps back
 * into every reader — the failure looks identical from the outside (same rows, same report) and only
 * shows up as ~25 s per query in the browser. So the assertions are about the SQL, not the rows:
 *
 *  - the statement a READER executes names the held table and contains NO `DISTINCT`, NO `read_parquet`
 *    and NO `UNION` — if a reader ever inlines the map again, this fails;
 *  - the map's own build (the one statement that MAY contain them) is executed exactly ONCE across two
 *    runs, i.e. the second run reads the table;
 *  - that build reads the session's verified copy of the file (`"<remote table>"`), never the URL.
 */

import { describe, expect, it } from "vitest";
import { clone, Harness, type RunOptions } from "./composeTestKit";
import type { ComposeDocument } from "../../../shared/compose/composeDocument";
import type { SessionTablesInput } from "../../../shared/compose/composeSteps";

const URL = "https://example.test/athena/concept-map/2026.11.16.1.parquet";
const REMOTE_TABLE = "__cr_remote_2026_11_16_1_parquet_ab12";

/**
 * The map's shape as the OMOP example has it: a Query whose SQL is `SELECT DISTINCT * FROM (<server map>
 * UNION ALL <the dataset's supplement, anti-joined>)`, one reader that LEFT JOINs it, and the file declared
 * as a remote source that only the map reads.
 */
function mapDocument(): ComposeDocument {
  const doc = clone({
    compose: 3,
    name: "map once",
    description: "A deduplicated map held once, and readers that must not re-deduplicate it.",
    nodes: [
      {
        kind: "view",
        label: "supplement",
        resource: "https://example.org/ViewDefinition/supplement",
        viewDefinition: { name: "supplement", resource: "ConceptMap", select: [{ column: [{ name: "concept_code", path: "code" }] }] },
      },
      {
        kind: "query",
        label: "map",
        resource: "https://example.org/SQLQuery/map",
        dependsOn: ["supplement"],
        sql: [
          "WITH server_map AS (",
          `  SELECT source_system, source_code AS concept_code FROM read_parquet('${URL}')`,
          ")",
          "SELECT DISTINCT * FROM (",
          "  SELECT source_system, concept_code FROM server_map",
          "  UNION ALL",
          '  SELECT d.source_system, d.concept_code FROM "supplement" AS d',
          "  ANTI JOIN server_map ON server_map.source_system = d.source_system AND server_map.concept_code = d.concept_code",
          ")",
        ].join("\n"),
      },
      {
        kind: "query",
        label: "person",
        resource: "https://example.org/SQLQuery/person",
        dependsOn: ["map"],
        sql: 'SELECT cm.concept_id FROM "map" AS cm',
      },
    ],
  } as ComposeDocument);
  doc.sources = [{ url: URL, release: "2026.11.16.1", md5: "be0e4f71defd4840575c0a7f58c3e516", row_count: 3345294, size_bytes: 26997271, used_by: ["map"] }];
  return doc;
}

/**
 * The app's two hooks, modelled on the worker: a remote file that is already materialised, and a session
 * that holds `map` — `hold` rebuilds only when the signature changed, exactly like `holdSessionView`, and
 * it registers the table with the engine so a reader can really read it.
 */
function hooks(h: Harness, state: { built: string[] }) {
  h.engine.materialised.add(REMOTE_TABLE);
  const held = new Map<string, string>();
  const remote: NonNullable<RunOptions["remote"]> = {
    declared: [],
    materialise: async () => ({ table: REMOTE_TABLE, status: "materialised" as const, rows: 3, origin: "network" as const }),
  };
  const sessionTables: SessionTablesInput = {
    reusable: ({ label }) => label === "map",
    hold: async ({ label, sql, signature }) => {
      if (held.get(label) === signature) return { status: "reused" as const, rows: 3345294 };
      held.set(label, signature);
      state.built.push(sql);
      // The real hold runs `CREATE OR REPLACE TABLE … AS <sql>`; the fake engine records the table.
      h.engine.held.set(label, sql);
      return { status: "held" as const, rows: 3345294, ms: 26_400 };
    },
    held: () => [...held.keys()],
    release: async (label) => held.delete(label),
  };
  return { remote, sessionTables };
}

describe("the map is deduplicated once, and readers do not re-deduplicate it", () => {
  it("the statement a reader EXECUTES names the held table and has no DISTINCT, read_parquet or UNION", async () => {
    const doc = mapDocument();
    const h = new Harness();
    const state = { built: [] as string[] };
    const hook = hooks(h, state);
    const env = await h.run(doc, "execute", {
      node: doc.nodes[2],
      remote: { declared: doc.sources!, materialise: hook.remote.materialise },
      sessionTables: hook.sessionTables,
    });
    expect(env.ok).toBe(true);
    // The executed statement is the LAST thing the engine ran.
    const executed = h.engine.log.at(-1)!;
    expect(executed).toContain('"map"');
    expect(executed).not.toMatch(/DISTINCT/i);
    expect(executed).not.toMatch(/read_parquet/i);
    expect(executed).not.toMatch(/\bUNION\b/i);
    // …and the SQL the tab shows ends with it.
    expect(env.sql?.endsWith(executed.trim().slice(-40)) ?? false).toBe(true);
  });

  it("the map's build ran ONCE, reads the verified copy (never the URL), and the second run reuses it", async () => {
    const doc = mapDocument();
    const h = new Harness();
    const state = { built: [] as string[] };
    const hook = hooks(h, state);
    const input: RunOptions = {
      node: doc.nodes[2],
      remote: { declared: doc.sources!, materialise: hook.remote.materialise },
      sessionTables: hook.sessionTables,
    };

    const first = await h.run(doc, "execute", input);
    expect(first.ok).toBe(true);
    expect(state.built.length).toBe(1); // the map's build statement is what the hold ran
    // The build is the statement that MAY deduplicate — once — and it reads the session's table.
    const build = state.built[0];
    expect(build).toMatch(/DISTINCT/i);
    expect(build).toContain(REMOTE_TABLE);
    expect(build).not.toContain(URL);
    // The SQL the run HANDS the engine — what the SQL tab shows — reads the session's table throughout,
    // and never the URL. (`generate.views[].create_sql` above it is the planner's own text, which still
    // reads the authored `read_parquet('<url>')`: that is the definition, not the run.)
    expect(first.sql).toContain(REMOTE_TABLE);
    expect(first.sql).not.toContain(URL);
    expect(first.session_tables).toEqual([{ label: "map", status: "held", rows: 3345294, ms: 26_400 }]);

    const second = await h.run(doc, "execute", input);
    expect(second.ok).toBe(true);
    expect(state.built.length).toBe(1); // the hold was ASKED again and rebuilt NOTHING
    expect(second.session_tables?.[0].status).toBe("reused");
    // Exactly one statement containing DISTINCT was ever built, and no reader ever carried one.
    expect(state.built.filter((sql) => /DISTINCT/i.test(sql)).length).toBe(1);
    const readers = [...h.engine.log].filter((sql) => /FROM "map"/.test(sql));
    expect(readers.length).toBeGreaterThan(0);
    for (const sql of readers) expect(sql).not.toMatch(/DISTINCT|read_parquet|\bUNION\b/i);
  });
});
