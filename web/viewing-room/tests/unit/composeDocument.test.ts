/**
 * The shared compose document model (web/shared/compose/composeDocument.ts):
 * two kinds of view, official canonicals, `url` stamping, shape-only
 * validation — and the ONE fixture both languages read (feature plan §7
 * step 7): the vitest asserts the builders equal it; the pytest
 * (fhir4ds/sqlquery/tests/test_compose_fixture.py) parses, plans and
 * executes it to the expected rows.
 */

import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  base64Utf8,
  composeDependencies,
  composeLibraryId,
  composeName,
  composeSqlViewLibrary,
  composeToBundle,
  composeToLibrary,
  isSqlView,
  newComposeSqlView,
  newComposeView,
  resourceForLabel,
  stampedViewDefinition,
  validateComposeDocument,
  type ComposeDocument,
  type ComposeSqlView,
  type ComposeView,
  type ComposeViewDefinitionView,
} from "../../../shared/compose/composeDocument";
import { FIXTURE_DOCUMENT } from "./composeTestKit";

const FIXTURE_PATH = fileURLToPath(new URL("../../../shared/compose/__fixtures__/compose-fixture.json", import.meta.url));

/** Every canonical in the fixture reads the same table (the pytest's `resources`). */
export const FIXTURE_TABLE = "resources";

export function fixtureTables(doc: ComposeDocument = FIXTURE_DOCUMENT): Record<string, string> {
  return Object.fromEntries(doc.views.map((v) => [v.resource, FIXTURE_TABLE]));
}

export interface ComposeFixture {
  document: ComposeDocument;
  sourceTables: Record<string, string>;
  library: Record<string, unknown>;
  dependencies: Record<string, Record<string, unknown>>;
  bundle: Record<string, unknown>;
  /** Labels in Python's full-plan order: top-level entries in declaration order, each block contiguous. */
  expectedPlanLabels: string[];
  /** The dataset the pytest stages: two patients, one Observation each. */
  resources: Array<Record<string, unknown>>;
  expectedColumns: string[];
  expectedRows: Array<Array<unknown>>;
}

function loadFixture(): ComposeFixture {
  return JSON.parse(readFileSync(FIXTURE_PATH, "utf8")) as ComposeFixture;
}

function doc(overrides: Partial<ComposeDocument> = {}): ComposeDocument {
  return {
    compose: 1,
    name: "Why",
    description: "why",
    sql: "SELECT p.patient_id FROM patients p",
    views: [
      {
        label: "patients",
        resource: "https://example.org/ViewDefinition/patients",
        viewDefinition: { resource: "Patient", select: [] },
      },
    ],
    ...overrides,
  };
}

const sqlView = (patch: Partial<ComposeSqlView> = {}): ComposeSqlView => ({
  kind: "sqlView",
  label: "recent",
  resource: "https://example.org/SQLView/recent",
  sql: "SELECT * FROM patients",
  dependsOn: ["patients"],
  ...patch,
});

describe("the shared fixture (vitest half)", () => {
  it("is exactly what the builders produce from its document", () => {
    if (process.env.UPDATE_COMPOSE_FIXTURE === "1") {
      const existing = loadFixture();
      writeFileSync(
        FIXTURE_PATH,
        JSON.stringify(
          {
            ...existing,
            document: FIXTURE_DOCUMENT,
            sourceTables: fixtureTables(),
            library: composeToLibrary(FIXTURE_DOCUMENT),
            dependencies: composeDependencies(FIXTURE_DOCUMENT),
            bundle: composeToBundle(FIXTURE_DOCUMENT),
          },
          null,
          2,
        ) + "\n",
      );
    }
    const fixture = loadFixture();
    expect(fixture.document).toEqual(FIXTURE_DOCUMENT);
    expect(composeToLibrary(fixture.document)).toEqual(fixture.library);
    expect(composeDependencies(fixture.document)).toEqual(fixture.dependencies);
    expect(composeToBundle(fixture.document)).toEqual(fixture.bundle);
    expect(fixture.sourceTables).toEqual(fixtureTables());
  });

  it("stamps every Bundle entry after the Library with the url its relatedArtifact names", () => {
    const bundle = composeToBundle(FIXTURE_DOCUMENT) as { entry: Array<Record<string, unknown>> };
    const library = bundle.entry[0];
    const canonicals = (library.relatedArtifact as Array<{ resource: string }>).map((r) => r.resource);
    // A ViewDefinition carries no resourceType; it is told by `resource` + `select`.
    expect(bundle.entry.map((e) => e.resourceType ?? "ViewDefinition")).toEqual(["Library", "Library", "Library", "ViewDefinition", "ViewDefinition"]);
    expect(bundle.entry.slice(3).map((e) => e.resource)).toEqual(["Patient", "Observation"]);
    expect(bundle.entry.slice(1).map((e) => e.url)).toEqual([
      "https://example.org/SQLView/joined",
      "https://example.org/SQLView/summary",
      "https://example.org/ViewDefinition/patients",
      "https://example.org/ViewDefinition/observations",
    ]);
    for (const canonical of canonicals) {
      expect(bundle.entry.slice(1).some((e) => e.url === canonical)).toBe(true);
    }
  });
});

describe("validateComposeDocument — shape only", () => {
  it("accepts what a Library can be built from, whatever the profile will say", () => {
    // Label syntax, uniqueness and a dangling dependsOn are the Python
    // planner's typed answers — TS must not pre-empt them.
    const d = doc({
      views: [
        { label: "1bad", resource: "r1", viewDefinition: { resource: "Patient" } },
        { label: "1bad", resource: "r2", viewDefinition: { resource: "Patient" } },
        sqlView({ dependsOn: ["nowhere"] }),
      ],
    });
    expect(validateComposeDocument(d)).toBeNull();
  });

  it("accepts a composition with no views (a bare SQLQuery)", () => {
    expect(validateComposeDocument(doc({ views: [], sql: "SELECT 1" }))).toBeNull();
  });

  it("rejects shapes that could not become a Library", () => {
    expect(validateComposeDocument(doc({ sql: "   \n" }))).toMatch(/"sql" is empty/);
    expect(validateComposeDocument(doc({ views: [{ label: "", resource: "r", viewDefinition: {} } as ComposeView] }))).toMatch(/views\[0\]\.label must be a non-empty string/);
    expect(validateComposeDocument(doc({ views: [{ label: "x", resource: " ", viewDefinition: {} } as ComposeView] }))).toMatch(/views\[0\]\.resource must be a non-empty canonical/);
    expect(validateComposeDocument(doc({ views: [sqlView({ sql: " " })] }))).toMatch(/views\[0\]\.sql must be a non-empty SQL body/);
    expect(validateComposeDocument(doc({ views: [sqlView({ dependsOn: [1] as unknown as string[] })] }))).toMatch(/views\[0\]\.dependsOn must be an array of table names/);
    expect(validateComposeDocument(doc({ views: [{ label: "x", resource: "r", kind: "blob" } as unknown as ComposeView] }))).toMatch(/views\[0\]\.kind must be "viewDefinition" or "sqlView"/);
    expect(validateComposeDocument(doc({ views: [{ label: "x", resource: "r", viewDefinition: [] } as unknown as ComposeView] }))).toMatch(/views\[0\]\.viewDefinition must be a ViewDefinition object/);
    expect(validateComposeDocument(doc({ views: [{ ...doc().views[0], source: "elsewhere" as never }] }))).toMatch(/views\[0\]\.source must be "dataset" or "measureReports"/);
  });

  it("refuses two views that share one canonical, naming both views", () => {
    // The canonical is what the Library's depends-on names and what the
    // dependency map is keyed by: two views under one canonical would keep
    // only the last one's definition, silently. (Duplicate LABELS stay the
    // Python planner's answer — these labels differ.)
    const first = { label: "women", resource: "https://example.org/ViewDefinition/patients", viewDefinition: { resource: "Patient", select: [] } };
    const last = { ...first, label: "men", viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] } };
    const d = doc({ views: [first, last] });
    // The silent wrong answer the check prevents: the first view's edits vanish.
    expect(composeDependencies(d)["https://example.org/ViewDefinition/patients"]).toEqual(stampedViewDefinition(last));
    expect(validateComposeDocument(d)).toBe(
      'views[0] and views[1] share the canonical "https://example.org/ViewDefinition/patients"; each view needs its own (it is what the Library depends on and what the dependency map is keyed by).',
    );
    // Any pair, any kind: a ViewDefinition and an SQLView under one canonical.
    expect(validateComposeDocument(doc({ views: [{ ...doc().views[0], resource: "urn:shared" }, sqlView({ label: "recent", resource: "urn:shared" })] }))).toMatch(
      /^views\[0\] and views\[1\] share the canonical "urn:shared"/,
    );
    expect(validateComposeDocument(doc({ views: [doc().views[0], sqlView(), { ...doc().views[0], label: "others" }] }))).toMatch(/^views\[0\] and views\[2\] share the canonical/);
    // Distinct canonicals stay accepted.
    expect(validateComposeDocument(doc({ views: [first, { ...first, label: "men", resource: "https://example.org/ViewDefinition/men" }] }))).toBeNull();
    // Equal labels under one canonical are the duplicate-LABEL error, which
    // stays the Python planner's answer (plan decision 4): the label input
    // syncs the canonical, so a rename onto an existing label lands here.
    expect(validateComposeDocument(doc({ views: [first, { ...last, label: first.label }] }))).toBeNull();
  });
});

describe("composeToLibrary", () => {
  it("is a SQLQuery Library with the OFFICIAL profile, type code from LibraryTypesCodes, base64 SQL", () => {
    const library = composeToLibrary(doc());

    expect(library.resourceType).toBe("Library");
    expect(library.status).toBe("active");
    expect(library.meta).toEqual({ profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"] });
    expect(library.type).toEqual({
      coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-query" }],
    });
    const content = library.content as Array<{ contentType: string; data: string }>;
    expect(content).toHaveLength(1);
    expect(content[0].contentType).toBe("application/sql;dialect=duckdb");
    expect(Buffer.from(content[0].data, "base64").toString("utf8")).toBe("SELECT p.patient_id FROM patients p");
    expect(library.description).toBe("why");
  });

  it("makes one depends-on relatedArtifact per view, in order, labelled with the SQL table name", () => {
    const d = doc({ views: [...doc().views, sqlView()] });
    expect(composeToLibrary(d).relatedArtifact).toEqual([
      { type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" },
      { type: "depends-on", label: "recent", resource: "https://example.org/SQLView/recent" },
    ]);
  });

  it("encodes non-Latin1 SQL as UTF-8, not as a corrupted Latin-1 byte string", () => {
    const sql = "SELECT 'café — 日本語' AS label";
    const data = (composeToLibrary(doc({ sql })).content as Array<{ data: string }>)[0].data;
    expect(Buffer.from(data, "base64").toString("utf8")).toBe(sql);
    expect(Array.from(new TextEncoder().encode(sql))).toEqual(Array.from(Buffer.from(data, "base64")));
    expect(base64Utf8("abc")).toBe(btoa("abc"));
  });
});

describe("SQLView views", () => {
  it("become an SQLView Library whose depends-on entries name the views they are built on", () => {
    const view = sqlView();
    const library = composeSqlViewLibrary(view, doc({ views: [...doc().views, view] }));

    expect(library.resourceType).toBe("Library");
    expect(library.meta).toEqual({ profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"] });
    expect(library.type).toEqual({
      coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-view" }],
    });
    expect(library.url).toBe("https://example.org/SQLView/recent");
    expect(Buffer.from((library.content as Array<{ data: string }>)[0].data, "base64").toString("utf8")).toBe("SELECT * FROM patients");
    expect(library.relatedArtifact).toEqual([{ type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" }]);
    expect((library as { parameter?: unknown }).parameter).toBeUndefined();
  });

  it("emit a dangling dependsOn as a dependency on that name — for Python to refuse", () => {
    const library = composeSqlViewLibrary(sqlView({ dependsOn: ["nowhere"] }), doc());
    expect(library.relatedArtifact).toEqual([{ type: "depends-on", label: "nowhere", resource: "nowhere" }]);
  });
});

describe("composeToBundle", () => {
  it("is a collection Bundle: the Library, the SQLView Libraries, then every ViewDefinition stamped with its url", () => {
    const d = doc({ views: [...doc().views, sqlView()] });
    const bundle = composeToBundle(d) as { resourceType: string; type: string; entry: Array<Record<string, unknown>> };

    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry.map((e) => e.resourceType ?? "ViewDefinition")).toEqual(["Library", "Library", "ViewDefinition"]);
    expect(bundle.entry[2]).toEqual({ ...(d.views[0] as ComposeViewDefinitionView).viewDefinition, url: "https://example.org/ViewDefinition/patients" });
  });
});

describe("composeDependencies", () => {
  it("keys every view by the canonical its relatedArtifact names — the Bundle's own entries", () => {
    const d = doc({ views: [...doc().views, sqlView()] });
    const bundle = composeToBundle(d) as { entry: Array<Record<string, unknown>> };

    expect(composeDependencies(d)).toEqual(Object.fromEntries(bundle.entry.slice(1).map((e) => [e.url, e])));
    expect(composeDependencies(doc())).toEqual({
      "https://example.org/ViewDefinition/patients": stampedViewDefinition(doc().views[0] as ComposeViewDefinitionView),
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

describe("view stubs and renames", () => {
  it("newComposeView returns a runnable Patient view whose label is free", () => {
    const first = newComposeView([]);
    expect(first.label).toBe("view1");
    expect(first.viewDefinition).toEqual({
      resource: "Patient",
      select: [{ column: [{ name: "id", path: "id", type: "string" }] }],
    });
    const taken = [first, { ...first, label: "view2", resource: "https://example.org/ViewDefinition/view2" }];
    expect(newComposeView(taken).label).toBe("view3");
  });

  it("newComposeSqlView starts built on nothing — the user ticks what it is built on (plan §6.8 d) — and its canonical says SQLView", () => {
    const alone = newComposeSqlView([]);
    expect(isSqlView(alone)).toBe(true);
    expect(alone.dependsOn).toEqual([]);
    expect(alone.sql).toBe("SELECT 1 AS one");
    // Not even when the document already holds a ViewDefinition: nothing is ticked by default.
    const besidePatients = newComposeSqlView(doc().views);
    expect(besidePatients.dependsOn).toEqual([]);
    expect(besidePatients.sql).toBe("SELECT 1 AS one");
    expect(resourceForLabel(besidePatients, "x")).toBe("https://example.org/SQLView/x");
    expect(resourceForLabel(doc().views[0], "x")).toBe("https://example.org/ViewDefinition/x");
  });
});
