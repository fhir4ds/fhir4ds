/**
 * SQLQuery composition document → standards artifact (src/lib/compose.ts).
 *
 * The authoring document is a viewing-room convenience; what leaves it must
 * be exactly the SQL-on-FHIR artifact the desktop runner accepts.
 */

import { describe, expect, it } from "vitest";
import {
  base64Utf8,
  composeDependencies,
  composeLibraryId,
  composeName,
  composeToBundle,
  composeToLibrary,
  isComposeDocument,
  newComposeView,
  validateComposeDocument,
  type ComposeDocument,
} from "../../src/lib/compose";

function doc(overrides: Partial<ComposeDocument> = {}): ComposeDocument {
  return {
    compose: 1,
    name: "Screening evidence",
    description: "why",
    sql: "SELECT p.patient_id FROM patients p",
    views: [
      {
        label: "patients",
        resource: "https://example.org/ViewDefinition/patients",
        viewDefinition: { resource: "Patient", select: [{ column: [{ name: "patient_id", path: "id", type: "string" }] }] },
      },
    ],
    ...overrides,
  };
}

describe("isComposeDocument", () => {
  it("accepts the compose shape and nothing else", () => {
    expect(isComposeDocument(doc())).toBe(true);
    expect(isComposeDocument({ resource: "Patient", select: [] })).toBe(false);
    expect(isComposeDocument({ resourceType: "Library", content: [] })).toBe(false);
    expect(isComposeDocument({ compose: 2, sql: "SELECT 1", views: [] })).toBe(false);
    expect(isComposeDocument({ compose: 1, views: [] })).toBe(false);
    expect(isComposeDocument(null)).toBe(false);
    expect(isComposeDocument("compose")).toBe(false);
  });
});

describe("validateComposeDocument", () => {
  it("passes a well-formed composition", () => {
    expect(validateComposeDocument(doc())).toBeNull();
  });

  it("names the view whose label cannot be a table name", () => {
    const d = doc();
    d.views[0].label = "2nd view";
    const problem = validateComposeDocument(d);
    expect(problem).toMatch(/views\[0\]\.label/);
    expect(problem).toMatch(/table name the SQL references/);
  });

  it("rejects a duplicate label, keeping the first", () => {
    const d = doc();
    const copy = { ...d.views[0], resource: "https://example.org/ViewDefinition/patients-again" };
    d.views.push(copy);
    expect(validateComposeDocument(d)).toMatch(/views\[1\]\.label "patients" is used by an earlier view/);
  });

  it("rejects a view without ViewDefinition structure", () => {
    const d = doc();
    (d.views[0].viewDefinition as Record<string, unknown>).select = undefined;
    expect(validateComposeDocument(d)).toMatch(/views\[0\]\.viewDefinition must be a ViewDefinition/);
  });

  it("rejects an unknown source and accepts both known ones", () => {
    const d = doc();
    d.views[0].source = "warehouse" as never;
    expect(validateComposeDocument(d)).toMatch(/views\[0\]\.source must be "dataset" or "measureReports"/);
    d.views[0].source = "dataset";
    expect(validateComposeDocument(d)).toBeNull();
    d.views[0].source = "measureReports";
    expect(validateComposeDocument(d)).toBeNull();
  });

  it("rejects no views and an empty SQL body", () => {
    expect(validateComposeDocument(doc({ views: [] }))).toMatch(/at least one ViewDefinition/);
    expect(validateComposeDocument(doc({ sql: "   \n" }))).toMatch(/"sql" is empty/);
  });
});

describe("composeToLibrary", () => {
  it("is a SQLQuery Library the runner accepts: profile, type code from LibraryTypesCodes, base64 SQL", () => {
    const library = composeToLibrary(doc());

    expect(library.resourceType).toBe("Library");
    expect(library.status).toBe("active");
    expect(library.meta).toEqual({ profile: ["https://sql-on-fhir.org/ig/StructureDefinition/SQLQuery"] });
    expect(library.type).toEqual({
      coding: [{ system: "https://sql-on-fhir.org/ig/CodeSystem/LibraryTypesCodes", code: "sql-query" }],
    });
    const content = library.content as Array<{ contentType: string; data: string }>;
    expect(content).toHaveLength(1);
    expect(content[0].contentType).toBe("application/sql;dialect=duckdb");
    expect(Buffer.from(content[0].data, "base64").toString("utf8")).toBe("SELECT p.patient_id FROM patients p");
    expect(library.description).toBe("why");
  });

  it("makes one depends-on relatedArtifact per view, in order, labelled with the SQL table name", () => {
    const d = doc({
      views: [
        ...doc().views,
        {
          label: "encounters",
          resource: "https://example.org/ViewDefinition/encounters",
          viewDefinition: { resource: "Encounter", select: [] },
        },
      ],
    });
    expect(composeToLibrary(d).relatedArtifact).toEqual([
      { type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" },
      { type: "depends-on", label: "encounters", resource: "https://example.org/ViewDefinition/encounters" },
    ]);
  });

  it("encodes non-Latin1 SQL as UTF-8, not as a corrupted Latin-1 byte string", () => {
    const sql = "SELECT 'café — 日本語' AS label";
    const library = composeToLibrary(doc({ sql }));
    const data = (library.content as Array<{ data: string }>)[0].data;
    expect(Buffer.from(data, "base64").toString("utf8")).toBe(sql);
    // The bytes are UTF-8 (multi-byte sequences), whatever btoa alone would do.
    expect(Array.from(new TextEncoder().encode(sql))).toEqual(Array.from(Buffer.from(data, "base64")));
    expect(base64Utf8("abc")).toBe(btoa("abc"));
  });
});

describe("composeToBundle", () => {
  it("is a collection Bundle: the Library first, then every ViewDefinition verbatim", () => {
    const d = doc();
    const bundle = composeToBundle(d) as { resourceType: string; type: string; entry: unknown[] };

    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry).toHaveLength(2);
    expect((bundle.entry[0] as { resourceType: string }).resourceType).toBe("Library");
    expect(bundle.entry[1]).toEqual(d.views[0].viewDefinition);
  });
});

describe("composeDependencies", () => {
  it("keys each ViewDefinition by the canonical its relatedArtifact names", () => {
    expect(composeDependencies(doc())).toEqual({
      "https://example.org/ViewDefinition/patients": doc().views[0].viewDefinition,
    });
  });
});

describe("naming", () => {
  it("derives a FHIR name and an id from the title", () => {
    const d = doc({ name: "  Breast Cancer Screening evidence (CMS125) " });
    expect(composeName(d)).toBe("breastCancerScreeningEvidenceCMS125");
    expect(composeLibraryId(d)).toBe("breast-cancer-screening-evidence-cms125");
  });

  it("falls back on a stable name for an empty title", () => {
    expect(composeName(doc({ name: "!!!" }))).toBe("SqlqueryComposition");
    expect(composeLibraryId(doc({ name: "" }))).toBe("sqlquery-composition");
  });
});

describe("newComposeView", () => {
  it("returns a runnable Patient view whose label is free", () => {
    const first = newComposeView([]);
    expect(first.label).toBe("view1");
    expect(first.viewDefinition).toEqual({
      resource: "Patient",
      select: [{ column: [{ name: "id", path: "id", type: "string" }] }],
    });

    const taken = [first, { ...first, label: "view2", resource: "https://example.org/ViewDefinition/view2" }];
    expect(newComposeView(taken).label).toBe("view3");
  });
});
