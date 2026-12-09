/**
 * The three steps — GENERATE, CREATE, EXECUTE — over an injected planner and
 * engine: the exact SQL handed to the engine, and the stale-hit matrix rows
 * that are about what the ENGINE holds (plan §6.6 d, §8.5, §8.2
 * "composeSteps.test.ts").
 *
 * Invariant under test (INV-10): after every change below, the envelope the
 * CACHED run returns equals what a COLD run of the changed document returns
 * (views, sql, created[{label, columns}], rows); only the report fields
 * differ. The fake engine answers the query with the stored view text, so a
 * stale definition would be a visible row difference.
 */

import { describe, expect, it } from "vitest";
import { ComposeCache, computeKeys } from "../../../shared/compose/composeCache";
import type { ComposePlanner } from "../../../shared/compose/composePython";
import { composeReportLine, readComposeTarget, runComposeSteps, type SessionTablesInput } from "../../../shared/compose/composeSteps";
import type { ComposeDocument, ComposeNode, ComposeQueryNode, ComposeViewNode } from "../../../shared/compose/composeDocument";
import { composeNodeDependencies, composeNodeLibrary } from "../../../shared/compose/composeDocument";
import { answer, clone, createStatements, entryQuery, FakeEngine, FakePlanner, FIXTURE_DOCUMENT, fixtureTables, Harness, v2Like } from "./composeTestKit";

/** A node by label, as a View (its ViewDefinition is editable). */
const view = (doc: ComposeDocument, label: string) => doc.nodes.find((v) => v.label === label)! as ComposeViewNode & { viewDefinition: Record<string, unknown> };
/** A node by label, as a Query. */
const query = (doc: ComposeDocument, label: string) => doc.nodes.find((v) => v.label === label)! as ComposeQueryNode;
/** The artifacts of the fixture's entry Query. */
const entryArtifacts = (doc: ComposeDocument = FIXTURE_DOCUMENT) => ({ library: composeNodeLibrary(entryQuery(doc), doc), deps: composeNodeDependencies(entryQuery(doc), doc) });

async function warm(h: Harness, doc: ComposeDocument = FIXTURE_DOCUMENT) {
  const first = await h.run(doc);
  expect(first.ok).toBe(true);
  return first;
}

describe("INV-2 — exact SQL across the seam", () => {
  it("hands the engine each create_sql and the query byte-for-byte, in plan order, and nothing else", async () => {
    const h = new Harness();
    const env = await warm(h);

    expect(h.engine.log).toEqual([...createStatements(env), env.steps.generate.sql]);
    expect(createStatements(env).map((s) => s.split(" ")[4])).toEqual(['"patients"', '"observations"', '"patients"', '"joined"', '"patients"', '"joined"', '"summary"']);
    expect(createStatements(env).map((s) => s.split(" ")[4])).toEqual([
      '"patients"', '"observations"', '"patients"', '"joined"', '"patients"', '"joined"', '"summary"',
    ]);
  });

  it("stop_after generate makes NO engine call", async () => {
    const h = new Harness();
    const env = await h.run(FIXTURE_DOCUMENT, "generate");

    expect(env.ok).toBe(true);
    expect(env.steps.generate.status).toBe("ok");
    expect(env.steps.create.status).toBe("not_run");
    expect(env.steps.execute.status).toBe("not_run");
    expect(h.engine.log).toEqual([]);

    // And it needs no engine at all.
    const withoutEngine = await runComposeSteps({
      stop_after: "generate",
      composition_id: "P",
      ...entryArtifacts(),
      tables: fixtureTables(FIXTURE_DOCUMENT),
      cache: new ComposeCache(),
      wheelTag: "w",
      engine_generation: 1,
      planner: h.planner,
      lintToDiagnostic: (i) => ({ code: i.code, message: i.message }),
    });
    expect(withoutEngine.steps.generate.status).toBe("ok");
    expect(withoutEngine.steps.generate.views).toHaveLength(7);
  });

  it("stop_after create leaves the query unrun and lists every view of the plan with its columns", async () => {
    const h = new Harness();
    const env = await h.run(FIXTURE_DOCUMENT, "create");

    expect(env.ok).toBe(true);
    expect(env.steps.execute.status).toBe("not_run");
    expect(h.engine.log).toEqual(createStatements(env));
    expect(env.steps.create.created.map((c) => c.label)).toEqual(["patients", "observations", "patients", "joined", "patients", "joined", "summary"]);
    expect(env.steps.create.created[0].columns).toEqual(["col_patients"]);
  });
});

describe("the quick half, asserted by counters (VR-13 / CR-12 in unit form)", () => {
  it("a first run plans once and creates every view; an unchanged re-run plans nothing and creates nothing", async () => {
    const h = new Harness();
    const first = await warm(h);
    expect(first.cache).toMatchObject({ first_run: true, mode: "full", planner_calls: 1 });
    expect(first.steps.generate.reused).toEqual([]);
    expect(first.steps.generate.regenerated).toEqual(["patients", "observations", "joined", "summary"]);
    expect(first.steps.create.create_statements).toBe(7);
    expect(first.steps.create.created_labels).toEqual(["patients", "observations", "patients", "joined", "patients", "joined", "summary"]);
    expect(first.steps.create.reused).toEqual([]);

    h.engine.log.length = 0;
    const again = await h.run(FIXTURE_DOCUMENT);
    expect(again.cache).toMatchObject({ first_run: false, mode: "all-cached", planner_calls: 0 });
    expect(again.steps.generate.reused).toEqual(["patients", "observations", "joined", "summary"]);
    expect(again.steps.generate.regenerated).toEqual([]);
    expect(again.steps.generate.query_reused).toBe(true);
    expect(again.steps.create.create_statements).toBe(0);
    expect(again.steps.create.reused).toEqual(["patients", "observations", "joined", "summary"]);
    expect(again.steps.create.created_labels).toEqual([]);
    // The engine was only asked for the probes and the query — never a CREATE.
    expect(h.engine.log.filter((s) => s.startsWith("CREATE"))).toEqual([]);
    expect(h.engine.log).toEqual([again.steps.generate.sql]);
    expect(answer(again)).toEqual(answer(await h.cold(FIXTURE_DOCUMENT)));
    expect(h.planner.calls).toEqual(["parts:[0,1,2,3,\"query\"]"]);
  });

  it("one view changed: ONE planner call for that block and its dependents; siblings reused", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    (view(doc, "patients").viewDefinition as { where: unknown }).where = { path: "active", expr: "true" };

    const env = await h.run(doc);
    expect(h.planner.calls[1]).toBe("parts:[0,2,3]");
    expect(env.cache).toMatchObject({ mode: "partial", planner_calls: 1 });
    expect(env.steps.generate.reused).toEqual(["observations"]);
    expect(env.steps.generate.regenerated).toEqual(["patients", "joined", "summary"]);
    expect(env.steps.generate.query_reused).toBe(true);
    // Those blocks' views (dependencies included) are re-created; observations is verified, not created.
    expect(env.steps.create.create_statements).toBe(6);
    expect(env.steps.create.created_labels).toEqual(["patients", "patients", "joined", "patients", "joined", "summary"]);
    expect(env.steps.create.reused).toEqual(["observations"]);
    expect(answer(env)).toEqual(answer(await h.cold(doc)));
  });

  it("S-7 the query text changed: ONE planner call for the query; no view regenerated, no CREATE", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    query(doc, "sharedComposeFixture").sql += "\nWHERE s.n > 0";

    const env = await h.run(doc);
    expect(h.planner.calls[1]).toBe('parts:["query"]');
    expect(env.steps.generate.regenerated).toEqual([]);
    expect(env.steps.generate.query_reused).toBe(false);
    expect(env.steps.create.create_statements).toBe(0);
    expect(answer(env)).toEqual(answer(await h.cold(doc)));
  });

  it("an unchanged run in a NEW worker (cold cache, same engine) plans and creates everything again", async () => {
    const h = new Harness();
    await warm(h);
    h.forget();

    const env = await h.run(FIXTURE_DOCUMENT);
    expect(env.cache).toMatchObject({ first_run: true, mode: "full", planner_calls: 1 });
    expect(env.steps.create.create_statements).toBe(7);
  });
});

describe("the CREATE step with a cache (§6.6 d)", () => {
  it("S-4 label renamed: the old label is dropped first, the new one created, dependents re-created", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    const patients = view(doc, "patients");
    patients.label = "people";
    patients.resource = "https://example.org/ViewDefinition/people";
    (view(doc, "joined") as unknown as ComposeQueryNode).dependsOn = ["people"];
    (view(doc, "joined") as unknown as ComposeQueryNode).sql = "SELECT p.patient_id FROM people p";
    query(doc, "sharedComposeFixture").dependsOn = ["people", "observations", "joined", "summary"];

    h.engine.log.length = 0;
    const env = await h.run(doc);

    expect(h.engine.log[0]).toBe('DROP VIEW IF EXISTS "patients"');
    expect(h.engine.log.slice(1, -1).map((s) => s.split(" ")[4])).toEqual(['"people"', '"people"', '"joined"', '"people"', '"joined"', '"summary"']);
    expect(h.engine.log.at(-1)).toBe(env.steps.generate.sql);
    expect(env.steps.create.created_labels).toEqual(["people", "people", "joined", "people", "joined", "summary"]);
    expect(env.steps.create.dropped).toEqual(["patients"]);
    expect(h.engine.held.has("patients")).toBe(false);
    expect(h.engine.held.has("people")).toBe(true);
    expect([...h.cache.engineEntries()].some(([l]) => l === "patients")).toBe(false);
    expect([...h.cache.engineEntries()].filter(([l]) => l === "people").every(([, r]) => r.blockKey !== null)).toBe(true);
    expect(answer(env)).toEqual(answer(await h.cold(doc)));
  });

  it("S-5 view removed: nothing regenerated, its label is dropped and gone from the engine", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    doc.nodes.splice(doc.nodes.indexOf(view(doc, "observations")), 1);
    Object.assign(query(doc, "sharedComposeFixture"), { dependsOn: ["patients", "joined", "summary"], sql: "SELECT s.patient_id, s.n FROM summary s ORDER BY s.patient_id" });

    h.engine.log.length = 0;
    const env = await h.run(doc);
    expect(h.engine.log[0]).toBe('DROP VIEW IF EXISTS "observations"');
    expect(env.steps.create.dropped).toEqual(["observations"]);
    expect(env.steps.generate.regenerated).toEqual([]);
    expect(env.steps.create.create_statements).toBe(0);
    expect(h.engine.held.has("observations")).toBe(false);
    expect(answer(env)).toEqual(answer(await h.cold(doc)));
  });

  it("S-9 two compositions share a label: whichever ran last owns it; the other re-creates its own", async () => {
    const h = new Harness();
    await h.run(FIXTURE_DOCUMENT, "execute", { compositionId: "P" });
    // Composition Q: one view, also called `patients`, differently defined.
    const q = clone(FIXTURE_DOCUMENT);
    const only = clone(FIXTURE_DOCUMENT.nodes[1]) as ComposeNode;
    only.label = "patients";
    only.resource = "https://example.org/ViewDefinition/q-patients";
    q.nodes = [only, { ...entryQuery(q), sql: "SELECT 1 FROM patients", dependsOn: ["patients"] }];
    await h.run(q, "execute", { compositionId: "Q" });
    expect(h.engine.held.get("patients")).toContain("Observation");

    h.engine.log.length = 0;
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { compositionId: "P" });
    expect(env.steps.create.create_statements).toBeGreaterThanOrEqual(1);
    expect(h.engine.held.get("patients")).toContain("Patient");
    expect(env.steps.create.reused).not.toContain("patients");
    // And back: Q's run re-creates its own before its query.
    await h.run(q, "execute", { compositionId: "Q" });
    expect(h.engine.held.get("patients")).toContain("Observation");
    expect(h.planner.calls.filter((c) => c !== "full")).toHaveLength(2);
  });

  it("S-10 a view dropped behind the map's back: the probe fails, the view is created — never a missing view", async () => {
    const h = new Harness();
    await warm(h);
    h.engine.dropBehindTheMapsBack("summary");
    h.engine.dropBehindTheMapsBack("observations");

    const env = await h.run(FIXTURE_DOCUMENT);
    expect(env.cache.planner_calls).toBe(0);
    expect(env.steps.create.create_statements).toBe(2);
    expect(env.steps.create.reused).not.toContain("summary");
    expect(h.engine.held.has("summary")).toBe(true);
    expect(answer(env)).toEqual(answer(await h.cold(FIXTURE_DOCUMENT)));
  });

  it("S-11 the engine was re-initialised: a new generation regenerates everything and says First run", async () => {
    const h = new Harness();
    await warm(h);
    const fresh = new FakeEngine();

    const env = await h.run(FIXTURE_DOCUMENT, "execute", { engineGeneration: 2, engine: fresh });
    expect(env.cache).toMatchObject({ first_run: true, mode: "full", planner_calls: 1, engine_generation: 2 });
    expect(env.steps.create.create_statements).toBe(7);
    expect(answer(env)).toEqual(answer(await h.cold(FIXTURE_DOCUMENT)));
  });

  it("S-13 / S-14 rows are never cached: new data gives new rows with zero CREATE and zero planner calls", async () => {
    const h = new Harness();
    const before = await warm(h);
    h.engine.dataRows = [{ view: "reload", definition: "new data" }];

    const env = await h.run(FIXTURE_DOCUMENT);
    expect(env.cache.planner_calls).toBe(0);
    expect(env.steps.create.create_statements).toBe(0);
    expect(env.rows).toHaveLength(before.rows!.length + 1);
  });

  it("S-17 CREATE fails mid-run: the run stops, the failure is typed with label and canonical, EXECUTE does not run, nothing false is recorded present", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    // `observations` (index 1) is created second; name it like the dataset's own table.
    const second = view(doc, "observations");
    second.label = "resources";
    second.resource = "https://example.org/ViewDefinition/resources";
    Object.assign(query(doc, "sharedComposeFixture"), { sql: query(doc, "sharedComposeFixture").sql.replace("observations o", "resources o"), dependsOn: ["patients", "resources", "joined", "summary"] });

    const env = await h.run(doc);
    expect(env.ok).toBe(false);
    expect(env.steps.generate.status).toBe("ok");
    expect(env.steps.create.status).toBe("failed");
    expect(env.steps.create.failed).toEqual({
      label: "resources",
      resource: "https://example.org/ViewDefinition/resources",
      error_type: "SQLQueryMaterializationError",
    });
    expect(env.steps.execute.status).toBe("not_run");
    expect(env.rows).toBeUndefined();
    expect(env.diagnostics[0].message).toMatch(/^Failed to materialize relatedArtifact\.label='resources' resource='https:\/\/example\.org\/ViewDefinition\/resources': Catalog Error/);
    expect(env.diagnostics[0].detail).toBe("sqlquery_compose_create:SQLQueryMaterializationError");
    // The view created BEFORE the failure is recorded; the failing one is not.
    // (joined/summary are the warm run's — still truly in the engine, never claimed for THIS plan;
    // `observations` was retired by the rename and dropped first, as it should be.)
    expect([...new Set([...h.cache.engineEntries()].map(([l]) => l))].sort()).toEqual(["joined", "patients", "summary"]);
    expect(env.steps.create.dropped).toEqual(["observations"]);
    expect(h.cache.engineGet("resources", null)).toBeUndefined();
    expect(h.engine.held.has("resources")).toBe(false);
    expect(h.engine.held.has("summary")).toBe(true); // untouched from the warm run — never claimed for THIS plan

    // Back to the valid document: every block is cached (the failing one included —
    // its SQL was generated fine), nothing to plan, nothing to re-create.
    const back = await h.run(FIXTURE_DOCUMENT);
    expect(back.ok).toBe(true);
    expect(back.cache.planner_calls).toBe(0);
    // `observations` was retired (dropped) by the failed run, so it alone is created again.
    expect(back.steps.create.create_statements).toBe(1);
    expect(back.steps.create.created_labels).toEqual(["observations"]);
    expect(answer(back)).toEqual(answer(await h.cold(FIXTURE_DOCUMENT)));
  });

  it("S-22 (VR-35) a view run whose CREATE fails drops the label's PREVIOUS definition: a sibling's SQL can read the label without the planner re-checking it, so nothing stale may answer", async () => {
    const h = new Harness();
    const patients = view(FIXTURE_DOCUMENT, "patients");
    const doc = v2Like({
      compose: 3,
      name: "Base and top",
      sql: "SELECT * FROM top",
      nodes: [
        patients,
        { kind: "query", label: "base", resource: "https://example.org/SQLQuery/base", sql: "SELECT 1 AS one", dependsOn: [] },
        { kind: "query", label: "top", resource: "https://example.org/SQLQuery/top", sql: "SELECT * FROM base", dependsOn: [] },
      ],
    });
    expect((await h.run(doc)).ok).toBe(true);
    expect(h.engine.held.get("base")).toBe("SELECT 1 AS one");

    // Edit `base` so its new SQL cannot be created, and run IT: the engine keeps the old definition after a failed CREATE OR REPLACE.
    h.engine.createFailures.add("base");
    const broken = clone(doc);
    (broken.nodes[1] as ComposeQueryNode).sql = "SELECT * FROM no_such_table";
    const env = await h.run(broken, "execute", { target: { kind: "view", index: 1 } });
    expect(env.ok).toBe(false);
    expect(env.steps.create.status).toBe("failed");
    expect(env.steps.create.failed?.label).toBe("base");
    // The previous definition is gone — from the engine and from the map — and the run says so.
    expect(h.engine.held.has("base")).toBe(false);
    expect([...h.cache.engineEntries()].map(([l]) => l)).not.toContain("base");
    expect(env.diagnostics).toContainEqual(
      expect.objectContaining({ code: "compose_stale_view_removed", severity: "warning", message: expect.stringContaining('"base"') }),
    );
    expect(h.engine.log).toContain('DROP VIEW IF EXISTS "base"');

    // So the sibling that still reads `base` by name cannot answer with the old rows: it fails, naming it.
    const top = await h.run(doc, "execute", { target: { kind: "view", index: 2 } });
    expect(top.ok).toBe(false);
    expect(top.steps.execute.status).not.toBe("ok");
    expect(top.diagnostics.some((d) => /base/.test(d.message))).toBe(true);
    expect(top.rows).toBeUndefined();
  });

  it("S-24 (RV-A3-01) a run that stops at a failed CREATE leaves NO label holding a definition the current document does not plan — the views after the failing one too", async () => {
    const h = new Harness();
    const doc = v2Like({
      compose: 3,
      name: "Two changed",
      sql: "SELECT a.n AS a, b.n AS b FROM a, b",
      nodes: [
        { kind: "query", label: "a", resource: "https://example.org/SQLQuery/a", sql: "SELECT 1 AS n", dependsOn: [] },
        { kind: "query", label: "b", resource: "https://example.org/SQLQuery/b", sql: "SELECT 2 AS n", dependsOn: [] },
      ],
    });
    expect((await h.run(doc)).ok).toBe(true);
    expect(h.engine.held.get("a")).toBe("SELECT 1 AS n");
    expect(h.engine.held.get("b")).toBe("SELECT 2 AS n");

    // Both change; the FIRST create fails, so the loop never reaches `b`.
    h.engine.createFailures.add("a");
    const broken = clone(doc);
    (broken.nodes[0] as ComposeQueryNode).sql = "SELECT 10 AS n";
    (broken.nodes[1] as ComposeQueryNode).sql = "SELECT 20 AS n";
    const env = await h.run(broken);
    expect(env.ok).toBe(false);
    expect(env.steps.create.failed?.label).toBe("a");
    expect(env.steps.create.create_statements).toBe(0);
    // Neither the failing label nor the one after it answers with its OLD definition.
    expect(h.engine.held.has("a")).toBe(false);
    expect(h.engine.held.has("b")).toBe(false);
    expect(h.engine.log).toContain('DROP VIEW IF EXISTS "a"');
    expect(h.engine.log).toContain('DROP VIEW IF EXISTS "b"');
    expect([...h.cache.engineEntries()].map(([l]) => l)).toEqual([]);
    const warnings = env.diagnostics.filter((d) => d.code === "compose_stale_view_removed");
    expect(warnings.map((d) => d.message)).toEqual([
      expect.stringContaining('"a" could not be re-created; its previous definition was dropped'),
      expect.stringContaining('"b" could not be re-created after "a" failed; its previous definition was dropped'),
    ]);
    expect(env.rows).toBeUndefined();

    // Never stuck: fixed, the next run creates both and the rows are the changed document's.
    h.engine.createFailures.clear();
    const fixed = await h.run(broken);
    expect(fixed.ok).toBe(true);
    expect(fixed.steps.create.created_labels).toEqual(["a", "b"]);
    expect(answer(fixed)).toEqual(answer(await h.cold(broken)));
  });

  it("S-24 a view AFTER the failing one that was due to be REUSED keeps its definition (it matches the current plan)", async () => {
    const h = new Harness();
    const doc = v2Like({
      compose: 3,
      name: "One changed",
      sql: "SELECT a.n AS a, b.n AS b FROM a, b",
      nodes: [
        { kind: "query", label: "a", resource: "https://example.org/SQLQuery/a", sql: "SELECT 1 AS n", dependsOn: [] },
        { kind: "query", label: "b", resource: "https://example.org/SQLQuery/b", sql: "SELECT 2 AS n", dependsOn: [] },
      ],
    });
    await h.run(doc);
    h.engine.createFailures.add("a");
    const broken = clone(doc);
    (broken.nodes[0] as ComposeQueryNode).sql = "SELECT 10 AS n";
    const env = await h.run(broken);
    expect(env.ok).toBe(false);
    expect(h.engine.held.has("a")).toBe(false);
    expect(h.engine.held.get("b")).toBe("SELECT 2 AS n");
    expect(h.engine.log).not.toContain('DROP VIEW IF EXISTS "b"');
  });

  it("S-24 (RV-A3-08) the drop runs BEFORE the planner is asked to wrap the failure: a wrapper that throws cannot skip it", async () => {
    const h = new Harness();
    const base = { kind: "query", label: "base", resource: "https://example.org/SQLQuery/base", sql: "SELECT 1 AS one", dependsOn: [] } as ComposeQueryNode;
    const doc = v2Like({ compose: 3, name: "Wrapper throws", sql: "SELECT * FROM base", nodes: [base] });
    await h.run(doc);
    h.engine.createFailures.add("base");
    const broken = clone(doc);
    (broken.nodes[0] as ComposeQueryNode).sql = "SELECT * FROM no_such_table";
    const throwing = new (class extends FakePlanner {
      wrapCreateFailure = async (): Promise<never> => {
        throw new Error("the wrapper itself failed");
      };
    })();
    await expect(h.run(broken, "execute", { planner: throwing })).rejects.toThrow("the wrapper itself failed");
    expect(h.engine.held.has("base")).toBe(false);
    expect(h.engine.log).toContain('DROP VIEW IF EXISTS "base"');
  });

  it("S-23 a dependency unticked while the SQL still names it: the label is in no block of the run, never reported created-or-verified, and the engine's own error names it", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    // The entry's SQL still reads `observations`, but it is no longer a dependency.
    query(doc, "sharedComposeFixture").dependsOn = ["patients", "joined", "summary"];

    const env = await h.run(doc);
    // The Query's text is unchanged, so its query part and the three remaining blocks are all cache hits: no planner call.
    expect(env.cache).toMatchObject({ mode: "all-cached", planner_calls: 0 });
    expect(env.steps.generate.reused).toEqual(["patients", "joined", "summary"]);
    expect(env.steps.generate.query_reused).toBe(true);
    // (ii) of plan §6.9 e: the label is NOT in the engine any more.
    h.engine.dropBehindTheMapsBack("observations");
    expect(env.steps.create.created.map((c) => c.label)).not.toContain("observations");
    expect(env.steps.create.reused).not.toContain("observations");
    expect(env.steps.generate.views.map((v) => v.label)).not.toContain("observations");
    // (i) of plan §6.9 e: `observations` is still a NODE of the document, so the engine still
    // holds it and the SQL runs on it — the label is never REPORTED as created-or-verified here.
    expect(env.ok).toBe(true);
    expect(env.steps.create.created.map((c) => c.label)).not.toContain("observations");
    // (ii) of plan §6.9 e: the label is NOT in the engine any more.
    h.engine.dropBehindTheMapsBack("observations");
    const gone = await h.run(doc);
    expect(gone.ok).toBe(false);
    expect(gone.steps.execute.status).toBe("failed");
    expect(gone.diagnostics.at(-1)!.message).toContain("observations");
    expect(gone.rows).toBeUndefined();
    expect(answer(gone)).toEqual(answer(await h.cold(doc)));
  });

  it("S-23 (VR-35) a failed CREATE never drops a label this composition did not create", async () => {
    const h = new Harness();
    // Another composition holds `base`; this one tries to create a `base` the engine refuses.
    h.engine.held.set("base", "SELECT 1 AS one");
    h.engine.createFailures.add("base");
    const doc = v2Like({
      compose: 3,
      name: "Foreign base",
      sql: "SELECT * FROM base",
      nodes: [{ kind: "query", label: "base", resource: "https://example.org/SQLQuery/base", sql: "SELECT * FROM no_such_table", dependsOn: [] }],
    });
    const env = await h.run(doc);
    expect(env.ok).toBe(false);
    expect(env.steps.create.status).toBe("failed");
    expect(h.engine.held.get("base")).toBe("SELECT 1 AS one");
    expect(h.engine.log).not.toContain('DROP VIEW IF EXISTS "base"');
    expect(env.diagnostics.some((d) => d.code === "compose_stale_view_removed")).toBe(false);
  });

  it("a failing DROP of a retired label is a warning that names the label; the entry stays and is retried", async () => {
    const h = new Harness();
    const doc = clone(FIXTURE_DOCUMENT);
    doc.nodes.splice(doc.nodes.indexOf(view(doc, "observations")), 1);
    Object.assign(query(doc, "sharedComposeFixture"), { dependsOn: ["patients", "joined", "summary"], sql: "SELECT s.patient_id, s.n FROM summary s" });
    await warm(h, doc);

    const removed = clone(doc);
    removed.nodes.splice(removed.nodes.indexOf(view(removed, "joined")), 1);
    removed.nodes.splice(removed.nodes.indexOf(view(removed, "summary")), 1);
    Object.assign(query(removed, "sharedComposeFixture"), { dependsOn: ["patients"], sql: "SELECT patient_id FROM patients" });
    h.engine.dropFailures.add("joined");

    const env = await h.run(removed);
    expect(env.ok).toBe(true);
    expect(env.diagnostics).toContainEqual(expect.objectContaining({ code: "compose_retired_view", severity: "warning" }));
    expect(env.diagnostics.find((d) => d.code === "compose_retired_view")!.message).toContain('"joined"');
    expect([...new Set([...h.cache.engineEntries()].map(([l]) => l))].sort()).toEqual(["joined", "patients"]);

    h.engine.dropFailures.delete("joined");
    const retried = await h.run(removed);
    expect(env.steps.create.dropped).toEqual(["summary"]); // the one whose DROP succeeded
    expect(retried.steps.create.dropped).toEqual(["joined"]); // the one that was retried
    expect([...new Set([...h.cache.engineEntries()].map(([l]) => l))]).toEqual(["patients"]);
  });
});

describe("the cache declines before it guesses (S-15, S-16)", () => {
  it("S-15 parameters appear: planned in full, rejected by Python's typed error; no cached block of the valid document is served", async () => {
    const h = new Harness();
    await warm(h);
    const lib = { ...entryArtifacts().library, parameter: [{ name: "n", type: "integer", use: "in" }] };
    h.engine.log.length = 0;

    const env = await h.run(FIXTURE_DOCUMENT, "execute", { library: lib });
    expect(env.ok).toBe(false);
    expect(env.cache.mode).toBe("uncacheable");
    expect(env.steps.generate.failed).toEqual({ error_type: "SQLQueryMaterializationError" });
    expect(env.diagnostics[0].message).toMatch(/does not bind parameters/);
    expect(h.planner.calls[1]).toBe("full");
    expect(h.engine.log.filter((s) => s.startsWith("CREATE"))).toEqual([]);
  });

  it("S-16 a cycle or a missing dependency: planned in full, Python's typed error, the engine untouched", async () => {
    const h = new Harness();
    await warm(h);

    const cycle = clone(FIXTURE_DOCUMENT);
    Object.assign(view(cycle, "patients"), { kind: "query", sql: "SELECT * FROM summary", dependsOn: ["summary"] });
    h.engine.log.length = 0;
    const cyc = await h.run(cycle);
    expect(cyc.steps.generate.failed).toEqual({ error_type: "SQLQueryCycleError" });
    expect(cyc.diagnostics[0].message).toMatch(/Cycle detected/);
    expect(h.engine.log).toEqual([]);

    const missing = clone(FIXTURE_DOCUMENT);
    (view(missing, "joined") as unknown as ComposeQueryNode).dependsOn.push("nowhere");
    const mis = await h.run(missing);
    expect(mis.steps.generate.failed).toEqual({ error_type: "SQLQueryMaterializationError" });
    expect(mis.diagnostics[0].message).toMatch(/Resolver failed for relatedArtifact\.label='nowhere'/);
    expect(h.engine.log).toEqual([]);
  });

  it("a successful uncacheable run is served fresh, in full, and writes NOTHING to the cache", async () => {
    const h = new Harness();
    // A dependency the key walk does not recognise (a dict that is neither a
    // ViewDefinition shape nor a Library): the run is planned in full.
    const deps = entryArtifacts().deps;
    deps[FIXTURE_DOCUMENT.nodes[0].resource] = { resourceType: "Patient", select: [] };

    const env = await h.run(FIXTURE_DOCUMENT, "execute", { deps });
    expect(env.ok).toBe(true);
    expect(env.cache).toMatchObject({ mode: "uncacheable", planner_calls: 1, first_run: true });
    expect(env.steps.generate.reused).toEqual([]);
    expect(env.steps.create.create_statements).toBe(7);
    expect(h.cache.size).toBe(0);
    expect(h.planner.calls).toEqual(["full"]);

    // Its views are recorded with no block key, so they are never reused.
    expect([...h.cache.engineEntries()].every(([, rec]) => rec.blockKey === null)).toBe(true);
    const again = await h.run(FIXTURE_DOCUMENT, "execute", { deps });
    expect(h.planner.calls).toEqual(["full", "full"]);
    expect(again.steps.create.create_statements).toBe(7);
    expect(again.steps.create.reused).toEqual([]);
  });
});

describe("EXECUTE", () => {
  it("CR-10 in unit form: SQL the engine rejects fails at Execute only; Generate and Create still show ok", async () => {
    const h = new Harness();
    const doc = clone(FIXTURE_DOCUMENT);
    query(doc, "sharedComposeFixture").sql = "SELECT no_such_column FROM summary";

    const env = await h.run(doc);
    expect(env.steps.generate.status).toBe("ok");
    expect(env.steps.create.status).toBe("ok");
    expect(env.steps.execute.status).toBe("failed");
    expect(env.ok).toBe(false);
    expect(env.rows).toBeUndefined();
  });

  it("a query naming a table that is not there is told which one (the engine's own message)", async () => {
    const h = new Harness();
    const doc = clone(FIXTURE_DOCUMENT);
    query(doc, "sharedComposeFixture").sql = "SELECT * FROM no_such_view";

    const env = await h.run(doc);
    expect(env.diagnostics[env.diagnostics.length - 1].message).toContain("no_such_view");
  });
});

describe("S-19 — merged order equals Python's", () => {
  const mutations: Array<[string, (d: ComposeDocument) => void]> = [
    ["patients where", (d) => void ((view(d, "patients").viewDefinition as { where: unknown }).where = { path: "active", expr: "true" })],
    ["observations where", (d) => void ((view(d, "observations").viewDefinition as { where: unknown }).where = { path: "status", expr: "'final'" })],
    ["joined sql", (d) => void ((view(d, "joined") as unknown as ComposeQueryNode).sql = "SELECT 1 AS one")],
    ["summary sql", (d) => void ((view(d, "summary") as unknown as ComposeQueryNode).sql = "SELECT 2 AS two")],
    ["query", (d) => void (query(d, "sharedComposeFixture").sql += "\nWHERE s.n > 0")],
  ];

  for (const [name, mutate] of mutations) {
    it(`after "${name}"`, async () => {
      const h = new Harness();
      await warm(h);
      const doc = clone(FIXTURE_DOCUMENT);
      mutate(doc);

      const env = await h.run(doc);
      expect(answer(env)).toEqual(answer(await h.cold(doc)));
      expect(createStatements(env).map((s) => s.split(" ")[4])).toEqual(createStatements(await h.cold(doc)).map((s) => s.split(" ")[4]));
    });
  }

  it("S-18 reordered JSON keys: nothing regenerated and the served SQL equals a cold run's", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    for (const v of doc.nodes) {
      if (v.kind !== "query") v.viewDefinition = Object.fromEntries(Object.entries(v.viewDefinition).reverse());
    }

    const env = await h.run(doc);
    expect(env.cache).toMatchObject({ mode: "all-cached", planner_calls: 0 });
    expect(answer(env)).toEqual(answer(await h.cold(doc)));
  });
});

/**
 * AMENDMENT 2 — the target is the node the user is on (plan §6.7). A view
 * run is scoped to ITS block: the planner is asked `parts=[i]` only when
 * that block's key is stale, `"query"` is never requested, the block's
 * views are created in plan order with NO DROP, and the view's own `sql`
 * runs. The target selects which cached entries are READ; no key changes.
 */
describe("the target — the node the user is on (§6.7 b, c; S-20, S-21)", () => {
  const targetOf = (label: string): { kind: "view"; index: number } => ({ kind: "view", index: entryQuery(FIXTURE_DOCUMENT).dependsOn.indexOf(label) });
  async function viewSql(label: string): Promise<string> {
    const i = entryQuery(FIXTURE_DOCUMENT).dependsOn.indexOf(label);
    const plan = await new FakePlanner().parts([i], { ...entryArtifacts(), tables: fixtureTables(FIXTURE_DOCUMENT) });
    return plan.views.find((v) => v.label === label)!.sql;
  }

  it("(i) a ViewDefinition primary: parts=[i] and no query; the engine gets the block's create_sql, then the view's own sql", async () => {
    const h = new Harness();
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { target: targetOf("patients") });
    expect(h.planner.calls).toEqual(["parts:[0]"]);
    expect(env.ok).toBe(true);
    expect(env.steps.execute).toMatchObject({ status: "ok", target: { kind: "view", index: 0 }, target_label: "patients" });
    expect(env.steps.generate.views.map((v) => v.label)).toEqual(["patients"]);
    expect(env.steps.generate.sql).toBeNull();
    expect(env.steps.generate.lint).toEqual([]);
    expect(h.engine.log).toEqual([env.steps.generate.views[0].create_sql, await viewSql("patients")]);
    expect(env.cache).toMatchObject({ first_run: true, mode: "full", planner_calls: 1 });
    expect(composeReportLine(env)).toBe("First run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 1 · dropped: 0");
  });

  it("(ii) an SQLView primary: its dependencies are created first and ITS body runs, not a dependency's", async () => {
    const h = new Harness();
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { target: targetOf("summary") });
    expect(h.planner.calls).toEqual(["parts:[3]"]);
    expect(env.steps.generate.views.map((v) => v.label)).toEqual(["patients", "joined", "summary"]);
    expect(h.engine.log.slice(0, 3)).toEqual(createStatements(env));
    expect(h.engine.log).toHaveLength(4);
    expect(h.engine.log[3]).toBe(await viewSql("summary"));
    expect(h.engine.log[3]).not.toBe(await viewSql("joined"));
    expect(env.steps.create.create_statements).toBe(3);
  });

  it("(iii) NO drop_sql on a view run, even when the engine map holds a retired label of this composition", async () => {
    const h = new Harness();
    await warm(h);
    const renamed = clone(FIXTURE_DOCUMENT);
    renamed.nodes[1].label = "obs2";
    renamed.nodes[1].resource = "https://example.org/ViewDefinition/obs2";
    query(renamed, "sharedComposeFixture").dependsOn = ["patients", "obs2", "joined", "summary"];
    const sql = await h.run(renamed);
    expect(sql.steps.create.dropped).toEqual(["observations"]);
    h.engine.log.length = 0;

    // Back to the original document: `observations` is now the retired label.
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { target: targetOf("patients") });
    expect(h.engine.log.some((s) => /^DROP/i.test(s))).toBe(false);
    expect(env.steps.create.dropped).toEqual([]);
    expect(env.steps.generate.views.map((v) => v.label)).toEqual(["patients"]);
  });

  it("(iv) uncacheable + view primary → parts([i]), nothing cached", async () => {
    const h = new Harness();
    const doc = clone(FIXTURE_DOCUMENT);
    doc.nodes[3] = { ...(doc.nodes[3] as ComposeQueryNode), dependsOn: ["summary"] };
    const env = await h.run(doc, "execute", { target: targetOf("patients") });
    expect(env.cache).toMatchObject({ mode: "uncacheable", planner_calls: 1 });
    expect(h.planner.calls).toEqual(["parts:[0]"]);
    expect(h.cache.size).toBe(0);
    expect(env.ok).toBe(true);
    // The SQLQuery's run still reports the cycle in the SIBLING entry.
    const query = await h.run(doc);
    expect(query.ok).toBe(false);
    expect(query.steps.generate.failed).toEqual({ error_type: "SQLQueryCycleError" });
  });

  it("(v) a bad target is a typed failure before any planner call", async () => {
    const h = new Harness();
    for (const target of [{ kind: "view", index: 4 }, { kind: "view", index: -1 }, { kind: "view", index: 1.5 }, { kind: "query" }, "patients"]) {
      const env = await h.run(FIXTURE_DOCUMENT, "execute", { target: target as never });
      expect(env.ok).toBe(false);
      expect(env.steps.generate.failed).toEqual({ error_type: "ComposeRequestInvalid" });
      expect(env.steps.generate.status).toBe("failed");
      expect(env.diagnostics[0]).toMatchObject({ code: "compose_request_invalid", severity: "error" });
      expect(env.diagnostics[0].message).toMatch(/^target must be/);
    }
    expect(h.planner.calls).toEqual([]);
    expect(h.engine.log).toEqual([]);
    expect(readComposeTarget({ kind: "sqlquery" }, 4)).toEqual({ kind: "sqlquery" });
    expect(readComposeTarget({ kind: "view", index: 3 }, 4)).toEqual({ kind: "view", index: 3 });
    expect(readComposeTarget({ kind: "view", index: 4 }, 4)).toMatch(/index 4 is outside 0\.\.3/);
  });

  it("S-20: switching to a view whose block is cached is 0 planner calls and 0 CREATE, with the VIEW's rows and byte-identical keys", async () => {
    const h = new Harness();
    const before = computeKeys(entryArtifacts().library, entryArtifacts().deps, fixtureTables(FIXTURE_DOCUMENT), "wheelhash‖0.0.28‖1");
    await warm(h);
    h.engine.log.length = 0;
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { target: targetOf("patients") });
    expect(env.cache).toMatchObject({ first_run: false, mode: "all-cached", planner_calls: 0 });
    expect(env.steps.generate.reused).toEqual(["patients"]);
    expect(env.steps.create).toMatchObject({ create_statements: 0, reused: ["patients"], dropped: [] });
    expect(h.engine.log.filter((s) => s.startsWith("CREATE"))).toEqual([]);
    expect(h.engine.log.at(-1)).toBe(await viewSql("patients"));
    const after = computeKeys(entryArtifacts().library, entryArtifacts().deps, fixtureTables(FIXTURE_DOCUMENT), "wheelhash‖0.0.28‖1");
    expect(after).toEqual(before);
  });

  it("S-21: editing a view OUTSIDE the primary's block: the primary run plans nothing; the SQLQuery's run regenerates that block", async () => {
    const h = new Harness();
    await warm(h);
    const doc = clone(FIXTURE_DOCUMENT);
    (view(doc, "observations").viewDefinition as { where: unknown }).where = { path: "status", expr: "'final'" };
    const primary = await h.run(doc, "execute", { target: targetOf("patients") });
    expect(primary.cache.planner_calls).toBe(0);
    expect(primary.steps.generate.reused).toEqual(["patients"]);
    expect(primary.steps.create.create_statements).toBe(0);
    const query = await h.run(doc);
    expect(query.cache.planner_calls).toBe(1);
    expect(query.steps.generate.regenerated).toEqual(["observations"]);
    expect(query.steps.generate.views.find((v) => v.label === "observations")!.create_sql).toContain("status");
    expect(answer(query)).toEqual(answer(await h.cold(doc)));
  });
});

/**
 * A session table and a view cannot share a name (owner, 2026-12-04 — the OMOP map is held as a
 * table). DuckDB refuses `CREATE OR REPLACE VIEW` over a table, so a label the session HELD that
 * this run's plan does NOT hold must be released BEFORE the CREATE — the run answers from the
 * definition it planned. Found by cleanroom journey 52: switching a View's Reads from the dataset
 * to the CQL output made it session-unstable and every later run failed with
 * "Existing object … is of type Table, trying to replace with type View".
 */
describe("a label the session held as a table, that this run's plan makes a view", () => {
  it("releases the held table first, counts it in `dropped`, and the run succeeds", async () => {
    const h = new Harness();
    const tables = new Set<string>();
    let reusable = true;
    const sessionTables: SessionTablesInput = {
      reusable: () => reusable,
      hold: async ({ label }) => {
        const status = tables.has(label) ? "reused" : "held";
        tables.add(label);
        // The real hold runs `DROP VIEW IF EXISTS` then `CREATE TABLE`: the name now answers a table.
        h.engine.held.set(label, "<table>");
        return { status, rows: 1 };
      },
      held: () => [...tables],
      release: async (label) => tables.delete(label),
    };
    // The engine refuses a view under a name it holds as a TABLE — DuckDB's own error.
    const exec = h.engine.exec;
    h.engine.exec = async (sql: string) => {
      const m = /^CREATE OR REPLACE VIEW "([^"]+)" AS /.exec(sql);
      if (m && tables.has(m[1])) {
        throw new Error(`Catalog Error: Existing object ${m[1]} is of type Table, trying to replace with type View`);
      }
      return exec(sql);
    };
    const target = { kind: "view", index: 0 } as const;

    const first = await h.run(FIXTURE_DOCUMENT, "create", { target, sessionTables });
    expect(first.ok).toBe(true);
    expect(first.session_tables).toEqual([{ label: "patients", status: "held", rows: 1 }]);
    expect(tables.has("patients")).toBe(true);

    // The View is no longer session-stable (in the Cleanroom: it now reads the CQL output) and its
    // definition changed — so this run plans a VIEW under the name the session holds as a table.
    reusable = false;
    const doc = clone(FIXTURE_DOCUMENT);
    (view(doc, "patients").viewDefinition as { where: unknown }).where = { path: "gender", expr: "'female'" };
    const second = await h.run(doc, "create", { target, sessionTables });
    expect(second.ok).toBe(true);
    expect(second.steps.create.dropped).toEqual(["patients"]);
    expect(tables.has("patients")).toBe(false);
    expect(second.session_tables).toBeUndefined();
    expect(h.engine.held.has("patients")).toBe(true);
  });
});

/**
 * REV-W-005: the planner's part contract used to be trusted with non-null assertions, so a part plan
 * that answered a block nobody asked for (or no Query statement at all) surfaced as the caught
 * `TypeError: Cannot read properties of undefined` - a catch-all that reads like a composer bug rather
 * than a contract break. Both are now named.
 */
describe("a part plan that breaks its contract is named, not a TypeError", () => {
  const wrap = (h: Harness, mutate: (plan: { views: unknown[]; sql?: string }) => unknown): ComposePlanner => {
    const inner = h.planner;
    // Prototype delegation: every other planner method (full, wrapCreateFailure) stays the real one.
    const planner = Object.create(inner) as ComposePlanner;
    planner.parts = async (parts, artifacts) =>
      mutate((await inner.parts(parts, artifacts)) as unknown as { views: unknown[]; sql?: string }) as never;
    return planner;
  };

  it("names the block a view was returned for that was never requested", async () => {
    const h = new Harness();
    const planner = wrap(h, (plan) => ({
      ...plan,
      views: [...plan.views, { ...(plan.views[0] as Record<string, unknown>), root_index: 99 }],
    }));
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { planner });
    expect(env.ok).toBe(false);
    const messages = env.diagnostics.map((d) => d.message).join("\n");
    expect(messages).toMatch(/block 99, which was not requested/);
    expect(messages).not.toMatch(/Cannot read properties of undefined/);
  });

  it("names the missing Query statement when a part plan answers no Query", async () => {
    const h = new Harness();
    const planner = wrap(h, (plan) => ({ ...plan, sql: undefined }));
    const env = await h.run(FIXTURE_DOCUMENT, "execute", { planner });
    expect(env.ok).toBe(false);
    const messages = env.diagnostics.map((d) => d.message).join("\n");
    expect(messages).toMatch(/did not answer the Query/);
    expect(messages).toMatch(/dependency label\(s\)/);
    expect(messages).not.toMatch(/Cannot read properties of undefined/);
  });
});

/**
 * QA-05B-001 — a plan is `relatedArtifact` PICK order, so a dependency can be planned AFTER its reader.
 *
 * The held-table signature used to be folded in plan order with `signatures.get(label) ?? ""`, so a
 * dependency that had not been planned yet contributed nothing: editing it left the reader's table
 * `reused` with the previous shape's rows (measured 1 row where the current definition yields 2). The
 * fold is now a fixpoint, and the plan order below is the failing one.
 */
describe("a held table whose dependency is planned AFTER it (QA-05B-001)", () => {
  const b64 = (text: string) => Buffer.from(text, "utf8").toString("base64");
  const sqlview = (url: string, body: string) => ({
    resourceType: "Library",
    url,
    status: "active",
    content: [{ contentType: "application/sql", data: b64(body) }],
  });
  const PERSON_SOURCE = "https://example.org/sql/person_source";
  const READER = "https://example.org/sql/reader";

  const entries = (reversed = false) => {
    const declared: Array<[string, string]> = [["reader", READER], ["person_source", PERSON_SOURCE]];
    return (reversed ? [...declared].reverse() : declared).map(([label, resource]) => ({ type: "depends-on", label, resource }));
  };
  /** `relatedArtifact` lists the READER first: the plan order is the pick order, not dependency order. */
  const library = (query: string, reversed = false) => ({
    resourceType: "Library",
    url: "https://example.org/SQL/ReaderFirst",
    status: "active",
    type: { coding: [{ code: "sql-query" }] },
    content: [{ contentType: "application/sql", data: b64(query) }],
    relatedArtifact: entries(reversed),
  });
  const deps = (sourceBody: string) => ({
    [READER]: sqlview(READER, 'SELECT pid FROM "person_source"'),
    [PERSON_SOURCE]: sqlview(PERSON_SOURCE, sourceBody),
  });

  /** A faithful port of `cleanroom.worker.ts::holdSessionView`: rows are snapshotted at hold. */
  const sessionTables = (h: Harness, rowsOf: (label: string) => number) => {
    const held = new Map<string, { signature: string; rows: number }>();
    return {
      held,
      hook: {
        reusable: () => true,
        hold: async ({ label, signature }: { label: string; signature: string }) => {
          const previous = held.get(label);
          if (previous && previous.signature === signature) return { status: "reused" as const, rows: previous.rows };
          const rows = rowsOf(label);
          held.set(label, { signature, rows });
          // `hold` runs the view's SQL once and leaves a TABLE under the name: the name now answers.
          h.engine.held.set(label, "<table>");
          return { status: "held" as const, rows };
        },
        held: () => [...held.keys()],
        release: async (label: string) => held.delete(label),
      } satisfies SessionTablesInput,
    };
  };

  it("plans the reader before its dependency (the shape that used to hide the edit)", async () => {
    const h = new Harness();
    const env = await h.run(FIXTURE_DOCUMENT, "create", {
      library: library("SELECT pid FROM reader"),
      deps: deps("SELECT pid FROM resources"),
    });

    expect(env.ok).toBe(true);
    expect(env.steps.generate.views.map((v) => v.label)).toEqual(["reader", "person_source"]);
  });

  it("rebuilds the reader when the LATER-planned dependency is edited", async () => {
    const h = new Harness();
    // What the data answers: the dependency yields 1 row, then 2 after the edit — and the reader's
    // table is a COPY of what it read, so its rows are the number of rows the dependency had.
    let sourceRows = 1;
    const { hook, held } = sessionTables(h, () => sourceRows);

    const first = await h.run(FIXTURE_DOCUMENT, "execute", {
      library: library("SELECT pid FROM reader"),
      deps: deps("SELECT pid FROM resources"),
      sessionTables: hook,
    });
    expect(first.ok).toBe(true);
    expect(first.session_tables?.find((t) => t.label === "reader")).toMatchObject({ status: "held", rows: 1 });
    const readerSignature = held.get("reader")!.signature;

    sourceRows = 2;
    const second = await h.run(FIXTURE_DOCUMENT, "execute", {
      library: library("SELECT pid FROM reader"),
      deps: deps("SELECT pid FROM resources WHERE pid IS NOT NULL"),
      sessionTables: hook,
    });

    expect(second.ok).toBe(true);
    // The reader's plan view is byte-identical (its own SQL did not change), so only the signature
    // can tell the run that what it reads changed.
    expect(second.steps.generate.views.find((v) => v.label === "reader")!.create_sql).toBe(
      first.steps.generate.views.find((v) => v.label === "reader")!.create_sql,
    );
    expect(held.get("reader")!.signature).not.toBe(readerSignature);
    // …and the table is the CURRENT read of the dependency (2 rows), not the held 1-row copy:
    // exactly the difference QA measured as `{status: "reused", rows: 1}` against a 2-row definition.
    expect(second.session_tables?.find((t) => t.label === "reader")).toMatchObject({ status: "held", rows: 2 });
  });

  it("still reuses everything when the dependency is unchanged (the reuse path must still reuse)", async () => {
    const h = new Harness();
    const { hook } = sessionTables(h, () => 1);
    const opts = { library: library("SELECT pid FROM reader"), deps: deps("SELECT pid FROM resources"), sessionTables: hook };

    await h.run(FIXTURE_DOCUMENT, "execute", opts);
    const second = await h.run(FIXTURE_DOCUMENT, "execute", opts);

    expect(second.ok).toBe(true);
    expect(second.session_tables?.map((t) => t.status)).toEqual(["reused", "reused"]);
    expect(second.steps.create.create_statements).toBe(0);
  });

  it("holds the same signature whichever order the entries are declared in", async () => {
    const h = new Harness();
    const { hook, held } = sessionTables(h, () => 1);
    await h.run(FIXTURE_DOCUMENT, "execute", {
      library: library("SELECT pid FROM reader"),
      deps: deps("SELECT pid FROM resources"),
      sessionTables: hook,
    });
    const readerFirst = held.get("reader")!.signature;

    const reversed = new Harness();
    const other = sessionTables(reversed, () => 1);
    await reversed.run(FIXTURE_DOCUMENT, "execute", {
      library: library("SELECT pid FROM reader", true),
      deps: deps("SELECT pid FROM resources"),
      sessionTables: other.hook,
    });
    // The same definitions read the same things: a pick-order reshuffle must not invalidate the table.
    expect(other.held.get("reader")!.signature).toBe(readerFirst);
  });
});

/**
 * The concept map is a `ConceptMap` RESOURCE in the loaded data now (id `athena-crosswalk`), not a session
 * table, so a view over it is held like any other view: nothing to fold in, nothing to vouch for. These pin
 * what replaced QA-05B-002's identity fold — the run still guarantees the resource is resolved (once, with a
 * typed failure when the server refuses) and still reports the count on the ONE run that resolved it.
 */
describe("the app's concept-map hook (a resolved resource, not a session table)", () => {
  const b64 = (text: string) => Buffer.from(text, "utf8").toString("base64");
  const MAP = "https://example.org/sql/athena_crosswalk";
  const source = (body: string) => ({
    resourceType: "Library",
    url: "https://example.org/sql/person",
    status: "active",
    content: [{ contentType: "application/sql", data: b64(body) }],
  });
  const library = (query: string) => ({
    resourceType: "Library",
    url: "https://example.org/SQL/OmopLike",
    status: "active",
    type: { coding: [{ code: "sql-query" }] },
    content: [{ contentType: "application/sql", data: b64(query) }],
    relatedArtifact: [{ type: "depends-on", label: "athena_crosswalk", resource: MAP }],
  });
  const deps = {
    [MAP]: source("SELECT code, concept_id FROM athena_crosswalk"),
  };
  const tables = (h: Harness) => {
    const held = new Map<string, { signature: string; rows: number }>();
    // The map resource itself is staged by the app beside the data: the engine answers for it.
    h.engine.materialised.add("athena_crosswalk");
    return {
      held,
      hook: {
        reusable: () => true,
        hold: async ({ label, signature }: { label: string; signature: string }) => {
          const previous = held.get(label);
          if (previous && previous.signature === signature) return { status: "reused" as const, rows: previous.rows };
          held.set(label, { signature, rows: 1 });
          h.engine.held.set(label, "<table>");
          return { status: "held" as const, rows: 1 };
        },
        held: () => [...held.keys()],
        release: async (label: string) => held.delete(label),
      } satisfies SessionTablesInput,
    };
  };

  it("holds a view over the map like any other view (there is no table identity to fold in)", async () => {
    const h = new Harness();
    const { hook, held } = tables(h);
    const opts = { library: library("SELECT * FROM athena_crosswalk"), deps, sessionTables: hook, translations: { ensure: async () => undefined } };

    const first = await h.run(FIXTURE_DOCUMENT, "execute", opts);
    expect(first.ok).toBe(true);
    expect(held.size).toBe(1);
    const second = await h.run(FIXTURE_DOCUMENT, "execute", opts);
    expect(second.session_tables?.map((t) => t.status)).toEqual(["reused"]);
    expect(second.steps.create.create_statements).toBe(0);
    // No "unkeyed map" warning any more: it named a table that no longer exists.
    expect(second.diagnostics.map((d) => d.code)).not.toContain("compose_session_table_unkeyed");
  });

  it("reports the resolution ONCE — on the run whose ensure() did the work", async () => {
    const h = new Harness();
    const report = { codes: 3, translated: 2, unmatched: 1, requests: 1, cached: false };
    let first = true;
    const translations = {
      ensure: async () => {
        if (!first) return undefined;
        first = false;
        return { report };
      },
    };
    const opts = { library: library("SELECT * FROM athena_crosswalk"), deps, translations };

    const resolving = await h.run(FIXTURE_DOCUMENT, "execute", opts);
    expect(resolving.translations).toEqual(report);
    const later = await h.run(FIXTURE_DOCUMENT, "execute", opts);
    expect(later.translations).toBeUndefined();
  });

  it("stops the run with a typed diagnostic when the codes cannot be translated", async () => {
    const h = new Harness();
    const env = await h.run(FIXTURE_DOCUMENT, "execute", {
      library: library("SELECT * FROM athena_crosswalk"),
      deps,
      translations: {
        ensure: async () => {
          throw new Error("ConceptMap/$translate at https://x.example/fhir answered HTTP 403");
        },
      },
    });
    expect(env.ok).toBe(false);
    expect(env.steps.create.status).toBe("failed");
    expect(env.steps.create.failed?.error_type).toBe("ConceptTranslationFailed");
    const diagnostic = env.diagnostics.find((d) => d.code === "compose_concept_translation_failed");
    expect(diagnostic?.message).toContain("ConceptMap/$translate");
    expect(diagnostic?.message).toContain("403");
  });
});
