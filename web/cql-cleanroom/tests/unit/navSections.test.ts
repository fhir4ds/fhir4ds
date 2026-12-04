import { describe, expect, it } from "vitest";
import {
  composeTabLabel,
  composeTabTitle,
  expectedItems,
  filterItems,
  libraryItems,
  measureItems,
  parameterItems,
  valuesetItems,
  canvasItems,
} from "../../src/lib/navSections";

describe("navSections adapters", () => {
  it("libraryItems carry index + entrypoint badge", () => {
    const items = libraryItems(
      [
        { id: "lib_0", name: "A", text: "library A version '1.0.0'" },
        { id: "lib_1", name: "B", text: "" },
      ],
      "lib_1",
      { lib_0: true },
    );
    expect(items).toHaveLength(2);
    // Name/version default from the CQL header text.
    expect(items[0].label).toBe("A");
    expect(items[0].pill).toBe("1.0.0");
    expect(items[0].sublabel).toBeUndefined();
    expect(items[0].meta?.index).toBe(0);
    expect(items[0].error).toBe(true);
    expect(items[0].entry).toBe(false);
    // No parseable header → fall back to the workspace name, no pill.
    expect(items[1].label).toBe("B");
    expect(items[1].pill).toBeUndefined();
    expect(items[1].entry).toBe(true);
    expect(items[1].id).toBe("library:lib_1");
  });

  it("measureItems fall back to the id and carry the version pill", () => {
    const items = measureItems(
      [
        { id: "msr_0", mainLibraryId: "lib_0", resource: null },
        {
          id: "msr_1",
          mainLibraryId: "lib_1",
          resource: { name: "CMS69", version: "1.0.0" },
        },
      ],
      "msr_1",
    );
    expect(items[0].label).toBe("msr_0");
    expect(items[0].pill).toBeUndefined();
    expect(items[0].sublabel).toBeUndefined();
    expect(items[0].entry).toBe(false);
    expect(items[1].label).toBe("CMS69");
    expect(items[1].pill).toBe("1.0.0");
    expect(items[1].entry).toBe(true);
  });

  it("valuesetItems merge workspace over dataset by url and label sources", () => {
    const items = valuesetItems(
      [{ url: "urn:cleanroom:vs:x1", name: "WS A" }],
      [
        { url: "urn:vs:a", name: "Dataset A", version: "20210220" },
        { url: "urn:cleanroom:vs:x1", name: "shadowed" },
        { url: "urn:vs:b", title: "Titled B", id: "oid-1" },
        { url: "http://cts.example.gov/fhir/ValueSet/seg3" },
        {},
      ],
    );
    expect(items).toHaveLength(5);
    // Workspace copy wins the merge and seeds rename with its raw name.
    expect(items[0].meta?.source).toBe("workspace");
    expect(items[0].label).toBe("WS A");
    expect(items[0].sublabel).toBeUndefined();
    expect(items[0].meta?.name).toBe("WS A");
    // Dataset rows show name + version pill; a workspace url shadows it.
    expect(items[1].meta?.source).toBe("dataset");
    expect(items[1].label).toBe("Dataset A");
    expect(items[1].pill).toBe("20210220");
    // title → id → last url segment fallbacks; no url at all → numbered.
    expect(items[2].label).toBe("Titled B");
    expect(items[2].pill).toBeUndefined();
    expect(items[3].label).toBe("seg3");
    // Numbering counts the DISPLAYED dataset rows (the shadowed one is
    // filtered before the index is taken).
    expect(items[4].label).toBe("dataset valueset 4");
  });

  it("parameterItems flag unbound values", () => {
    const items = parameterItems([
      { name: "P", value: "" },
      { name: "Q", value: "2026" },
    ]);
    expect(items[0].sublabel).toBe("unbound");
    expect(items[1].sublabel).toBe("2026");
  });

  it("expectedItems list ONE item per measure with patient counts", () => {
    const measures = [
      { id: "msr_0", mainLibraryId: "lib_0", resource: { name: "CMS69" } },
      { id: "msr_1", mainLibraryId: "lib_1", resource: null },
    ];
    const items = expectedItems(measures, {
      msr_0: [
        {
          subject: { reference: "Patient/p1" },
          group: [
            {
              population: [
                { code: { coding: [{ code: "initial-population" }] }, count: 1 },
                { code: { coding: [{ code: "numerator" }] }, count: 0 },
              ],
            },
          ],
        },
        { subject: { reference: "Patient/p2" }, group: [] },
        {},
      ],
    });
    // One item per measure — even a measure with NO authored reports
    // lists (empty-but-present), and subject-less reports don't count
    // toward the patient total.
    expect(items).toHaveLength(2);
    expect(items[0].id).toBe("expected:msr_0");
    expect(items[0].label).toBe("CMS69");
    expect(items[0].sublabel).toBe("2 patients");
    expect(items[0].meta?.measureId).toBe("msr_0");
    expect(items[1].label).toBe("msr_1");
    expect(items[1].sublabel).toBe("0 patients");
  });

  it("filterItems match label, id, and sublabel case-insensitively", () => {
    const items = libraryItems(
      [
        { id: "lib_0", name: "CleanroomDemo", text: "" },
        { id: "lib_1", name: "Helpers", text: "" },
      ],
      null,
    );
    expect(filterItems(items, "clean")).toHaveLength(1);
    expect(filterItems(items, "LIB_1")).toHaveLength(1);
    expect(filterItems(items, "zzz")).toHaveLength(0);
    expect(filterItems(items, "  ")).toHaveLength(2);
  });
});

/**
 * R29 (0.0.28): the Views drawer lists the workspace's Views and Queries as TWO
 * FLAT LISTS — no row per saved document, no parent, and the open one is marked.
 */
describe("canvasItems — the workspace's Views and Queries, flat", () => {
  const canvas = (resource: unknown, activeNode?: string) =>
    ({ id: "vd_1", name: "Views and Queries", resource, kind: "sqlquery", activeNode } as never);
  const doc = {
    compose: 3,
    name: "Demo",
    nodes: [
      { kind: "view", label: "a", resource: "https://example.org/ViewDefinition/a", source: "measureReports", viewDefinition: { resource: "MeasureReport" } },
      { kind: "query", label: "b", resource: "https://example.org/SQLQuery/b", sql: "SELECT 1", dependsOn: ["a"] },
      { kind: "view", label: "c", resource: "https://example.org/ViewDefinition/c", source: "dataset", viewDefinition: { resource: "Patient" } },
    ],
  };

  it("splits them into Views then Queries, each row a View or a Query with its ids kept", () => {
    const { views, queries } = canvasItems(canvas(doc, "b"));
    expect(views.map((v) => v.label)).toEqual(["a", "c"]);
    expect(queries.map((q) => q.label)).toEqual(["b"]);
    expect(views[0].id).toBe("view:vd_1@a");
    expect(views[0].meta?.composeNode).toBe(true);
    expect(views[0].meta?.nodeKind).toBe("view");
    expect(views[0].group).toBe("Views");
    expect(queries[0].group).toBe("Queries");
    // The stored active one is marked open; nothing else is.
    expect(queries[0].entry).toBe(true);
    expect(views[0].entry).toBe(false);
    // A View says what it reads, in the source badge and for the drawer's filter.
    expect(views[0].sublabel).toBe("MeasureReport");
    expect(views[1].sublabel).toBe("Dataset resources");
  });

  it("names the resource type each View reads (R31's marker)", () => {
    const { views } = canvasItems(canvas(doc));
    expect(views.map((v) => v.meta?.readType)).toEqual(["MeasureReport", "Patient"]);
  });

  it("no canvas, or a document that does not parse: two empty lists (never a crash)", () => {
    expect(canvasItems(null)).toEqual({ views: [], queries: [] });
    expect(canvasItems(canvas("nonsense"))).toEqual({ views: [], queries: [] });
  });

  it("a persisted v2 document is read through the migration", () => {
    const { views, queries } = canvasItems(
      canvas({
        compose: 1,
        name: "Demo",
        views: [{ kind: "view", label: "a", resource: "https://example.org/ViewDefinition/a", viewDefinition: {} }],
        sql: "SELECT 1",
      }),
    );
    expect(views.map((v) => v.label)).toEqual(["a"]);
    expect(queries).toHaveLength(1);
  });
});

/**
 * Owner batch 3 (2026-12-04): "why does the tab name not match the view name?" — the
 * workspace's Views-and-Queries editor tab shows the ACTIVE node, so it is named after that
 * node, exactly, and follows the stored active node when it changes (a rename, a tab switch).
 */
describe("the Views-and-Queries editor tab is named after the node it shows", () => {
  const doc = {
    nodes: [
      { label: "reports", kind: "view" },
      { label: "patients", kind: "view" },
      { label: "adults", kind: "query" },
    ],
  };

  it("names the ACTIVE node, not the canvas", () => {
    expect(composeTabLabel(doc, "patients", "Views and Queries", "vd_1")).toBe("patients");
    expect(composeTabLabel(doc, "adults", "Views and Queries", "vd_1")).toBe("adults");
  });

  it("follows a rename and a node switch (the stored active node is the only input)", () => {
    const renamed = { nodes: doc.nodes.map((n) => (n.label === "patients" ? { ...n, label: "people" } : n)) };
    expect(composeTabLabel(renamed, "people", "Views and Queries", "vd_1")).toBe("people");
    expect(composeTabLabel(renamed, "reports", "Views and Queries", "vd_1")).toBe("reports");
  });

  it("falls back to the last node (the entry), then to the stored name, then to the id", () => {
    expect(composeTabLabel(doc, undefined, "Views and Queries", "vd_1")).toBe("adults");
    // A stored active node the document no longer has is not a name: the entry is.
    expect(composeTabLabel(doc, "gone", "Views and Queries", "vd_1")).toBe("adults");
    // A canvas that did not parse has no node to name.
    expect(composeTabLabel(null, undefined, "Views and Queries", "vd_1")).toBe("Views and Queries");
    expect(composeTabLabel({ nodes: [] }, undefined, undefined, "vd_1")).toBe("vd_1");
  });

  it("says the kind in the tab's tooltip, like the pane's own bar", () => {
    expect(composeTabTitle(doc, "adults")).toBe("Query adults");
    expect(composeTabTitle(doc, "patients")).toBe("View patients");
    expect(composeTabTitle({ nodes: [] }, undefined)).toBeNull();
  });
});
