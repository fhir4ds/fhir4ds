/**
 * R29 (0.0.28) — the workspace's ONE set of Views and Queries.
 *
 * `lib/canvas.ts` folds the stored ViewDefinitions and compositions into one
 * canvas (the v8 → v9 migration), and the drawer lists its Views and Queries as
 * two flat lists. These tests pin the fold's rules: what merges, what is
 * REUSED rather than duplicated (R28), and what is named in the notice instead
 * of being dropped quietly.
 */

import { describe, expect, it } from "vitest";
import {
  CANVAS_ID,
  addCanvasNode,
  blankCanvas,
  canvasDocument,
  canvasOf,
  foldViewDefs,
  removeCanvasNode,
  renameCanvasNode,
  seedStarterCanvas,
  sqlLabelFrom,
  withCanvas,
} from "../../src/lib/canvas";
import { migrate, WORKSPACE_SCHEMA_VERSION } from "../../src/state/workspace";

const view = (label: string, definition: Record<string, unknown> = { resource: "Patient", select: [] }) => ({
  kind: "view" as const,
  label,
  resource: `https://example.org/ViewDefinition/${label}`,
  source: "measureReports" as const,
  viewDefinition: definition,
});

const query = (label: string, dependsOn: string[] = []) => ({
  kind: "query" as const,
  label,
  resource: `https://example.org/SQLQuery/${label}`,
  sql: `SELECT 1`,
  dependsOn,
});

const composition = (id: string, name: string, nodes: unknown[], activeNode?: string) =>
  ({ id, name, kind: "sqlquery" as const, resource: { compose: 3, name, nodes }, activeNode }) as never;

const definitionEntry = (id: string, name: string, resource: Record<string, unknown>) =>
  ({ id, name, resource }) as never;

describe("canvasOf / blankCanvas", () => {
  it("finds the canvas among the entries, and an empty workspace still has one on demand", () => {
    expect(canvasOf([])).toBeNull();
    const canvas = composition("vd_1", "Demo", [view("patients")]);
    expect(canvasOf([canvas])?.id).toBe("vd_1");
    expect(canvasDocument(blankCanvas())?.nodes).toEqual([]);
  });

  it("withCanvas keeps exactly one canvas", () => {
    const first = composition("vd_1", "A", [view("a")]);
    const next = withCanvas([first], composition("vd_1", "A", [view("a"), view("b")]));
    expect(next).toHaveLength(1);
    expect(canvasDocument(next[0] as never)?.nodes).toHaveLength(2);
  });
});

describe("foldViewDefs — the v8 → v9 migration", () => {
  it("an empty workspace stays empty (the app seeds its own canvas)", () => {
    expect(foldViewDefs([])).toEqual({ entries: [], notice: null, retired: [] });
  });

  it("a saved ViewDefinition becomes a VIEW of the canvas (source: MeasureReports), named after itself", () => {
    const { entries, notice } = foldViewDefs([
      definitionEntry("vd_0", "MeasureReportPopulations", { resource: "MeasureReport", select: [{ column: [{ name: "population" }] }] }),
    ]);
    expect(notice).toBeNull();
    expect(entries).toHaveLength(1);
    const doc = canvasDocument(entries[0]);
    expect(doc?.nodes).toHaveLength(1);
    expect(doc?.nodes[0]).toMatchObject({
      kind: "view",
      label: "MeasureReportPopulations",
      source: "measureReports",
      resource: "https://example.org/ViewDefinition/MeasureReportPopulations",
    });
  });

  it("two compositions with disjoint labels are COMBINED (safe: labels are how a Query names a table)", () => {
    const { entries, notice } = foldViewDefs([
      composition("vd_a", "A", [view("patients"), query("q1", ["patients"])], "q1"),
      composition("vd_b", "B", [view("encounters")]),
    ]);
    const doc = canvasDocument(entries[0]);
    expect(doc?.nodes.map((n) => n.label)).toEqual(["patients", "q1", "encounters"]);
    // The first one's name and open View/Query survive.
    expect(entries[0].id).toBe("vd_a");
    expect(entries[0].activeNode).toBe("q1");
    expect(notice).toContain("They are now one");
    expect(notice).toContain('"A", "B"');
  });

  it("two compositions that share a label KEEP THE FIRST and name the other in the notice", () => {
    const { entries, notice } = foldViewDefs([
      composition("vd_a", "A", [view("reports")]),
      composition("vd_b", "B", [view("reports"), view("other")]),
    ]);
    const doc = canvasDocument(entries[0]);
    expect(doc?.nodes.map((n) => n.label)).toEqual(["reports"]);
    expect(notice).toContain('"B"');
    expect(notice).toContain('share the label "reports"');
    expect(notice).toContain("the table name a Query reads");
  });

  it("a composition that no longer parses is named, not dropped silently", () => {
    const { notice } = foldViewDefs([composition("vd_b", "Broken", []), { id: "vd_x", name: "Junk", kind: "sqlquery", resource: { nope: true } } as never]);
    expect(notice).toContain('"Junk"');
    expect(notice).toContain("did not parse");
  });

  it("R28: a ViewDefinition the canvas ALREADY holds is reused, not duplicated", () => {
    const derived = { resource: "MeasureReport", select: [{ column: [{ name: "population" }] }] };
    const { entries, notice } = foldViewDefs([
      composition("vd_a", "A", [view("reports", derived)]),
      definitionEntry("vd_0", "MeasureReportPopulations", derived),
    ]);
    const doc = canvasDocument(entries[0]);
    expect(doc?.nodes).toHaveLength(1);
    expect(doc?.nodes[0].label).toBe("reports");
    expect(notice).toContain('MeasureReportPopulations → "reports"');
  });

  it("a second ViewDefinition with the same label as a View takes a free one", () => {
    const { entries } = foldViewDefs([
      composition("vd_a", "A", [view("reports", { resource: "A" })]),
      definitionEntry("vd_0", "reports", { resource: "B" }),
    ]);
    expect(canvasDocument(entries[0])?.nodes.map((n) => n.label)).toEqual(["reports", "reports_2"]);
  });

  it("an entry that is not a View at all is named in the notice", () => {
    const { notice } = foldViewDefs([definitionEntry("vd_9", "NotAView", "just a string" as never)]);
    expect(notice).toContain('"NotAView"');
    expect(notice).toContain("not a View");
  });

  it("the stash of a workspace with only Views carries no notice (nothing merged, nothing lost)", () => {
    const { entries, notice, retired } = foldViewDefs([definitionEntry("vd_0", "a", { resource: "Patient" }), definitionEntry("vd_1", "b", { resource: "Patient", select: [] })]);
    expect(notice).toBeNull();
    expect(retired).toEqual([]);
    expect(canvasDocument(entries[0])?.nodes.map((n) => n.label)).toEqual(["a", "b"]);
  });
});

/**
 * RV-R31-02 — a document the fold cannot keep is KEPT, not deleted.
 *
 * The v8 → v9 fold may have to leave a stored document out (a shared label, a
 * document that no longer parses, an entry that is not a View). Naming it in the
 * notice is disclosure; the content must also survive, retrievable — the user's
 * JSON is theirs, and "dismiss" is one click.
 */
describe("RV-R31-02: what the fold cannot keep is kept aside, verbatim", () => {
  const second = () => composition("vd_b", "B", [view("reports"), view("other")]);

  it("two documents with overlapping labels: the second is set aside with its reason, and its JSON is the stored one", () => {
    const { entries, notice, retired } = foldViewDefs([composition("vd_a", "A", [view("reports")]), second()]);
    // The canvas keeps the FIRST document, as before.
    expect(canvasDocument(entries[0])?.nodes.map((n) => n.label)).toEqual(["reports"]);
    expect(retired).toHaveLength(1);
    const [keptAside] = retired;
    expect(keptAside.id).toBe("vd_b");
    expect(keptAside.label).toBe("B");
    expect(keptAside.kind).toBe("sqlquery");
    expect(keptAside.reason).toContain('shares the label "reports"');
    expect(keptAside.reason).toContain("the table name a Query reads");
    // VERBATIM: the whole document, including the View the canvas already had — nothing pruned.
    expect(JSON.parse(keptAside.json)).toEqual((second() as { resource: unknown }).resource);
    // And the notice says it is kept, not merely that it was left out.
    expect(notice).toContain('"B"');
    expect(notice).toContain("kept aside");
    expect(notice).toContain("Show the kept-aside View or Query");
  });

  it("an unparsable document is retained verbatim, with the reason the notice gives", () => {
    const junk = { id: "vd_x", name: "Junk", kind: "sqlquery" as const, resource: { nope: true, keep: ["this", 1] } };
    const { retired, notice } = foldViewDefs([composition("vd_a", "A", [view("reports")]), junk as never]);
    expect(retired).toHaveLength(1);
    expect(retired[0].label).toBe("Junk");
    expect(retired[0].reason).toContain("did not parse");
    expect(JSON.parse(retired[0].json)).toEqual({ nope: true, keep: ["this", 1] });
    expect(notice).toContain("did not parse");
    expect(notice).toContain("kept aside");
  });

  it("an entry that is not a View is kept aside too, and a single document retires nothing", () => {
    const notAView = foldViewDefs([composition("vd_a", "A", [view("reports")]), definitionEntry("vd_9", "NotAView", "just a string" as never)]);
    expect(notAView.retired).toHaveLength(1);
    expect(notAView.retired[0].label).toBe("NotAView");
    expect(notAView.retired[0].reason).toContain("not a View");
    // "Not a View" is not a composition: the entry keeps its shape (no `kind`).
    expect(notAView.retired[0].kind).toBeUndefined();

    // RV-R31-02: the common case is untouched — one document in, one canvas out, nothing set aside.
    const single = foldViewDefs([composition("vd_a", "A", [view("a"), view("b")])]);
    expect(single.retired).toEqual([]);
    expect(single.notice).toBeNull();
  });

  it("a reload after the migration does not lose it: the workspace record carries it", () => {
    const migrated = migrate({
      schemaVersion: 8,
      libraries: [{ id: "lib_0", name: "CleanroomDemo", text: "library x" }],
      viewDefs: [composition("vd_a", "A", [view("reports")]), composition("vd_b", "B", [view("reports")])],
    });
    expect(migrated.retiredDocuments).toHaveLength(1);
    const keptAside = migrated.retiredDocuments![0];
    expect(keptAside.label).toBe("B");
    // The first autosave writes schemaVersion 9 — the kept-aside document rides the SAME record.
    const reloaded = migrate({ ...migrated, savedAt: Date.now() } as never);
    expect(reloaded.schemaVersion).toBe(WORKSPACE_SCHEMA_VERSION);
    expect(reloaded.viewDefs).toHaveLength(1);
    expect(reloaded.retiredDocuments).toHaveLength(1);
    expect(reloaded.retiredDocuments![0].label).toBe("B");
    expect(JSON.parse(reloaded.retiredDocuments![0].json)).toEqual((composition("vd_b", "B", [view("reports")]) as { resource: unknown }).resource);
    // A workspace that never folded anything gains no kept-aside document.
    expect(migrate({ schemaVersion: 8, libraries: [] }).retiredDocuments).toEqual([]);
  });

  it("RV-R31-07: a merged document keeps BOTH documents' remote-file declarations, de-duplicated by url", () => {
    const source = (url: string, usedBy: string) => ({
      url,
      release: "2026.11.16.1",
      md5: "0".repeat(32),
      row_count: 2,
      size_bytes: 3,
      used_by: [usedBy],
    });
    const a = composition("vd_a", "A", [view("a")]) as unknown as { resource: Record<string, unknown> };
    a.resource.sources = [source("https://example.org/a.parquet", "a")];
    const b = composition("vd_b", "B", [view("b")]) as unknown as { resource: Record<string, unknown> };
    b.resource.sources = [source("https://example.org/b.parquet", "b"), source("https://example.org/a.parquet", "b")];
    const { entries, retired } = foldViewDefs([a as never, b as never]);
    expect(retired).toEqual([]);
    const doc = canvasDocument(entries[0]);
    // Both files survive; the shared url is declared once (the first document's spelling).
    expect(doc?.sources?.map((s) => s.url)).toEqual(["https://example.org/a.parquet", "https://example.org/b.parquet"]);
    expect(doc?.sources?.[1].used_by).toEqual(["b"]);
  });
});

describe("editing the canvas's Views and Queries", () => {
  const base = () => composition("vd_1", "Demo", [view("patients"), query("q1", ["patients"])], "q1") as never;

  it("a rename carries the Queries that depend on it, and the open one follows", () => {
    const { canvas, problem } = renameCanvasNode(base(), 0, "people");
    expect(problem).toBeNull();
    const doc = canvasDocument(canvas);
    expect(doc?.nodes[0].label).toBe("people");
    expect((doc?.nodes[1] as { dependsOn: string[] }).dependsOn).toEqual(["people"]);
  });

  it("a refused rename changes nothing", () => {
    const before = base();
    const { canvas, problem } = renameCanvasNode(before, 0, "q1");
    expect(problem).toContain("already called");
    expect(canvas).toBe(before);
  });

  it("a removal is refused while a Query depends on the View, naming the Query", () => {
    const { problem } = removeCanvasNode(base(), 0);
    expect(problem).toContain('Query "q1" depends on it');
  });

  it("the View goes once nothing depends on it, and the open one is cleared if it was", () => {
    // Two Queries, neither depending on the View: the removal is allowed and the
    // open View (the View being removed) is no longer open.
    const { canvas, label } = addCanvasNode(
      composition("vd_1", "Demo", [view("patients"), query("q1", []), query("q2", [])], "patients") as never,
      "query",
    );
    const { canvas: next, problem } = removeCanvasNode({ ...canvas, activeNode: "patients" }, 0);
    expect(problem).toBeNull();
    expect(canvasDocument(next)?.nodes.map((n) => n.label)).toEqual(["q1", "q2", label]);
    expect(next.activeNode).toBeUndefined();
  });

  it("an added View starts on the dataset (the pane's Reads selector changes it)", () => {
    const { canvas, label } = addCanvasNode(base(), "view");
    const node = canvasDocument(canvas)?.nodes.find((n) => n.label === label);
    expect(node).toMatchObject({ kind: "view", source: "dataset" });
  });
});

describe("seedStarterCanvas — the first Query of an empty canvas", () => {
  const reports = { resource: "MeasureReport", select: [{ column: [{ name: "population" }] }] };

  it("adds the starter's two Views and its Query, and opens the Query", () => {
    const seeded = seedStarterCanvas(blankCanvas(), reports, "CMS125");
    const doc = canvasDocument(seeded.canvas)!;
    expect(doc.nodes.map((n) => n.label)).toEqual(["reports", "patients", "reports_with_demographics"]);
    expect(seeded.label).toBe("reports_with_demographics");
    expect(seeded.canvas.activeNode).toBe("reports_with_demographics");
  });

  it("R28: reuses the workspace's own reports View and follows it in the SQL", () => {
    const canvas = composition("vd_1", "Demo", [view("MeasureReportPopulations", reports)]);
    const seeded = seedStarterCanvas(canvas, reports, "CMS125");
    const doc = canvasDocument(seeded.canvas)!;
    // No second reports View: the existing one is used, by its own name.
    expect(doc.nodes.filter((n) => n.kind === "view").map((n) => n.label)).toEqual(["MeasureReportPopulations", "patients"]);
    const starter = doc.nodes.find((n) => n.label === seeded.label) as { sql: string; dependsOn: string[] };
    expect(starter.dependsOn).toEqual(["MeasureReportPopulations", "patients"]);
    expect(starter.sql).toContain("FROM MeasureReportPopulations r");
    expect(starter.sql).not.toContain("FROM reports r");
  });

  it("a second Query added to the same canvas is a blank Query, not a second starter", () => {
    const seeded = seedStarterCanvas(blankCanvas(), reports, "CMS125");
    const { canvas, label } = addCanvasNode(seeded.canvas, "query");
    const doc = canvasDocument(canvas)!;
    expect(doc.nodes.filter((n) => n.kind === "query")).toHaveLength(2);
    expect(label).not.toBe(seeded.label);
  });
});

describe("sqlLabelFrom — a label is a table name", () => {
  it("keeps a sql-name, cleans anything else, and never collides", () => {
    expect(sqlLabelFrom("MeasureReportPopulations", new Set())).toBe("MeasureReportPopulations");
    expect(sqlLabelFrom("View 1", new Set())).toBe("View_1");
    expect(sqlLabelFrom("2 things", new Set())).toBe("view_2_things");
    expect(sqlLabelFrom("patients", new Set(["patients"]))).toBe("patients_2");
    expect(sqlLabelFrom("patients", new Set(["patients", "patients_2"]))).toBe("patients_3");
  });
});

describe("the workspace migration itself (v8 → v9)", () => {
  it("folds the stored entries and reports what it had to leave out", () => {
    const out = migrate({
      schemaVersion: 8,
      libraries: [{ id: "lib_0", name: "CleanroomDemo", text: "library x" }],
      viewDefs: [composition("vd_a", "A", [view("reports")]), composition("vd_b", "B", [view("reports")])],
    });
    expect(out.schemaVersion).toBe(WORKSPACE_SCHEMA_VERSION);
    expect(out.viewDefs).toHaveLength(1);
    expect(out.viewsNotice?.text).toContain('"B"');
  });

  it("a workspace with no stored Views and Queries gains no notice", () => {
    const out = migrate({ schemaVersion: 8, libraries: [] });
    expect(out.viewsNotice).toBeNull();
    expect(out.viewDefs).toEqual([]);
  });

  it("the canvas id survives a reload (the drawer's row ids keep pointing at it)", () => {
    const out = migrate({
      schemaVersion: 8,
      libraries: [],
      viewDefs: [composition("vd_a", "A", [view("patients")], "patients")],
    });
    expect(out.viewDefs[0].id).toBe("vd_a");
    expect(out.viewDefs[0].activeNode).toBe("patients");
    expect(canvasOf(out.viewDefs)?.id).toBe("vd_a");
  });

  it("an empty workspace's canvas id is stable (" + CANVAS_ID + ")", () => {
    const out = migrate({ schemaVersion: 8, libraries: [], viewDefs: [definitionEntry("vd_0", "a", { resource: "Patient" })] });
    expect(out.viewDefs[0].id).toBe(CANVAS_ID);
  });
});
