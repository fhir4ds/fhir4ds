/**
 * The shared compose document model v3 (web/shared/compose/composeDocument.ts):
 * ONE CANVAS — a flat list of View and Query nodes (feature plan §6.9 a, f,
 * i; §7 steps P8 30 and 31). Also the fixture both languages read: the vitest
 * asserts the migration and the per-node builders produce exactly it; the
 * pytest (fhir4ds/sqlquery/tests/test_compose_fixture_v3.py) hands every
 * node's Bundle to the REAL planner and executes it to the expected rows.
 */

import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  base64Utf8,
  composeBundleFileName,
  composeLibraryId,
  composeName,
  composeNodeBundle,
  composeNodeDependencies,
  composeNodeLibrary,
  composeQueryLibrary,
  composeRenameProblem,
  composeReachable,
  CONCEPT_MAP_SOURCE_EXTENSION,
  composeLabelProblem,
  isComposeDocument,
  isLiftableToCompose,
  isQueryNode,
  isViewDefinitionResource,
  isViewNode,
  migrateComposeDocument,
  newComposeQuery,
  newComposeView,
  resourceForLabel,
  SQL_NAME,
  SQLQUERY_PROFILE,
  SQLQUERY_TYPE_CODE,
  SQLVIEW_PROFILE,
  SQLVIEW_TYPE_CODE,
  VIEWDEFINITION_RESOURCE_TYPE,
  stampedViewDefinition,
  validateComposeDocument,
  type ComposeDocument,
  type ComposeDocumentV2,
  type ComposeNode,
  type ComposeQueryNode,
  type ComposeViewNode,
} from "../../../shared/compose/composeDocument";
import { type ComposeConceptSource } from "../../../shared/compose/conceptMap";
import { FIXTURE_DOCUMENT, FIXTURE_ENTRY_LABEL, FIXTURE_SQL, fixtureTables } from "./composeTestKit";
import { SAMPLES } from "../../src/lib/samples";

const FIXTURE_PATH = fileURLToPath(new URL("../../../shared/compose/__fixtures__/compose-fixture-v3.json", import.meta.url));

/** Every canonical in the fixture reads the same table (the pytest's `resources`). */
export const FIXTURE_TABLE = "resources";

export interface NodeFixture {
  bundle: Record<string, unknown>;
  dependencies: Record<string, Record<string, unknown>>;
  /** Labels in Python's plan order (Query entries only). */
  expectedPlanLabels?: string[];
  /** The dataset the pytest stages (document-level): two patients, one Observation each. */
  expectedColumns?: string[];
  expectedRows?: Array<Array<unknown>>;
}

export interface ComposeFixtureV3 {
  /** The model-v2 document as it was persisted — the migration's input. */
  v2Document: ComposeDocumentV2;
  /** A single-ViewDefinition sample file — the lift's input. */
  bareViewDefinition: Record<string, unknown>;
  document: ComposeDocument;
  sourceTables: Record<string, string>;
  resources: Array<Record<string, unknown>>;
  nodes: Record<string, NodeFixture>;
}

function loadFixture(): ComposeFixtureV3 {
  return JSON.parse(readFileSync(FIXTURE_PATH, "utf8")) as ComposeFixtureV3;
}

function node(label: string): ComposeNode {
  const found = FIXTURE_DOCUMENT.nodes.find((n) => n.label === label);
  if (!found) throw new Error(`no node ${label} in the fixture`);
  return found;
}

const doc = (overrides: Partial<ComposeDocument> = {}): ComposeDocument => ({
  compose: 3,
  name: "Why",
  description: "why",
  nodes: [
    { kind: "view", label: "patients", resource: "https://example.org/ViewDefinition/patients", viewDefinition: { resource: "Patient", select: [] } },
  ],
  ...overrides,
});

const query = (patch: Partial<ComposeQueryNode> = {}): ComposeQueryNode => ({
  kind: "query",
  label: "recent",
  resource: "https://example.org/SQLQuery/recent",
  sql: "SELECT * FROM patients",
  dependsOn: ["patients"],
  ...patch,
});

describe("the shared v3 fixture", () => {
  it("is exactly what the migration and the per-node builders produce", () => {
    if (process.env.UPDATE_COMPOSE_FIXTURE === "1") {
      const existing = loadFixture();
      const nodes: Record<string, NodeFixture> = {};
      for (const n of FIXTURE_DOCUMENT.nodes) {
        const prior = existing.nodes[n.label];
        nodes[n.label] = {
          bundle: composeNodeBundle(n, FIXTURE_DOCUMENT),
          dependencies: composeNodeDependencies(n, FIXTURE_DOCUMENT),
          ...(prior?.expectedPlanLabels ? { expectedPlanLabels: prior.expectedPlanLabels } : {}),
          ...(prior?.expectedColumns ? { expectedColumns: prior.expectedColumns, expectedRows: prior.expectedRows } : {}),
        };
      }
      writeFileSync(
        FIXTURE_PATH,
        JSON.stringify(
          { ...existing, document: FIXTURE_DOCUMENT, sourceTables: fixtureTables(FIXTURE_DOCUMENT), nodes },
          null,
          2,
        ) + "\n",
      );
    }
    const fixture = loadFixture();
    expect(fixture.document).toEqual(FIXTURE_DOCUMENT);
    expect(fixture.sourceTables).toEqual(fixtureTables(FIXTURE_DOCUMENT));
    expect(migrateComposeDocument(fixture.v2Document)).toEqual(fixture.document);
    expect(migrateComposeDocument(fixture.bareViewDefinition)).toEqual({
      compose: 3,
      name: "patients",
      nodes: [fixture.document.nodes[0]],
    });
    for (const n of FIXTURE_DOCUMENT.nodes) {
      expect(composeNodeBundle(n, fixture.document), `bundle of ${n.label}`).toEqual(fixture.nodes[n.label].bundle);
      expect(composeNodeDependencies(n, fixture.document), `dependencies of ${n.label}`).toEqual(fixture.nodes[n.label].dependencies);
    }
  });

  it("for EVERY node the Bundle's entries after the first, keyed by url, ARE the dependencies map", () => {
    for (const n of FIXTURE_DOCUMENT.nodes) {
      const bundle = composeNodeBundle(n, FIXTURE_DOCUMENT) as { entry: Array<Record<string, unknown>> };
      // A Query's dependencies are everything after its Library; a View's is the View itself.
      const own = isQueryNode(n) ? bundle.entry.slice(1) : bundle.entry;
      expect(Object.fromEntries(own.map((e) => [e.url, e]))).toEqual(composeNodeDependencies(n, FIXTURE_DOCUMENT));
      const first = bundle.entry[0];
      if (isQueryNode(n)) {
        expect(first.resourceType).toBe("Library");
        expect(first.url).toBe(n.resource);
        expect((first.relatedArtifact as Array<{ label: string }>).map((r) => r.label)).toEqual((n as ComposeQueryNode).dependsOn);
        // Every dependency named by any Library of the Bundle is keyed in the map — or is a dangling label, for Python to refuse.
        const keys = new Set(Object.keys(composeNodeDependencies(n, FIXTURE_DOCUMENT)));
        for (const e of bundle.entry.slice(1)) {
          if (e.resourceType !== "Library") continue;
          for (const ra of e.relatedArtifact as Array<{ label: string; resource: string }>) {
            expect(keys.has(ra.resource) || ra.resource === ra.label, `${n.label}: ${ra.resource}`).toBe(true);
          }
        }
      } else {
        expect(first).toEqual(stampedViewDefinition(n));
        expect(bundle.entry).toHaveLength(1);
      }
    }
  });
});

describe("migrateComposeDocument — pure, v2 → v3", () => {
  const v2 = loadFixture().v2Document;

  it("compose: 1 → the views in order, then ONE Query node for the former top-level SQL: the LAST node, depending on every view in order", () => {
    const migrated = migrateComposeDocument(v2)!;
    expect(migrated.compose).toBe(3);
    expect(migrated.nodes.map((n) => n.kind)).toEqual(["view", "view", "query", "query", "query"]);
    expect(migrated.nodes.slice(0, 4).map((n) => n.label)).toEqual(["patients", "observations", "joined", "summary"]);
    const former = migrated.nodes.at(-1)!;
    expect(former).toEqual({ kind: "query", label: composeName(v2), resource: `https://example.org/SQLQuery/${composeName(v2)}`, sql: FIXTURE_SQL, dependsOn: ["patients", "observations", "joined", "summary"] });
    expect(former.label).toMatch(SQL_NAME);
    expect(migrated.name).toBe(v2.name);
    expect(migrated.description).toBe(v2.description);
  });

  it("a nested sqlView keeps its dependsOn labels, its canonical and its source", () => {
    const migrated = migrateComposeDocument({
      compose: 1,
      name: "Nested",
      sql: "SELECT * FROM summary",
      views: [
        { label: "patients", resource: "https://example.org/ViewDefinition/patients", source: "dataset", viewDefinition: { resource: "Patient", select: [] } },
        { kind: "sqlView", label: "joined", resource: "https://example.org/SQLView/joined", source: "measureReports", sql: "SELECT * FROM patients", dependsOn: ["patients"] },
        { kind: "sqlView", label: "summary", resource: "urn:summary", sql: "SELECT * FROM joined", dependsOn: ["joined"] },
      ],
    })!;
    expect(migrated.nodes[1]).toEqual({ kind: "query", label: "joined", resource: "https://example.org/SQLView/joined", source: "measureReports", sql: "SELECT * FROM patients", dependsOn: ["patients"] });
    expect(migrated.nodes[2]).toEqual({ kind: "query", label: "summary", resource: "urn:summary", sql: "SELECT * FROM joined", dependsOn: ["joined"] });
    expect((migrated.nodes.at(-1) as ComposeQueryNode).dependsOn).toEqual(["patients", "joined", "summary"]);
  });

  it("the former SQLQuery's label never collides with a view's label", () => {
    const migrated = migrateComposeDocument({
      compose: 1,
      name: "Patients",
      sql: "SELECT * FROM patients",
      views: [{ label: "patients", resource: "u:p", viewDefinition: { resource: "Patient", select: [] } }, { label: "patients_2", resource: "u:p2", viewDefinition: { resource: "Patient", select: [] } }],
    })!;
    expect(migrated.nodes.map((n) => n.label)).toEqual(["patients", "patients_2", "patients_3"]);
    expect(validateComposeDocument(migrated)).toBeNull();
  });

  it("is pure: the same input gives the same output and the input is not mutated", () => {
    const snapshot = JSON.stringify(v2);
    const a = migrateComposeDocument(v2);
    const b = migrateComposeDocument(JSON.parse(snapshot));
    expect(JSON.stringify(a)).toBe(JSON.stringify(b));
    expect(JSON.stringify(v2)).toBe(snapshot);
    expect(a).not.toBe(v2);
    // Nested content is copied too: editing the result leaves the input alone.
    (a!.nodes[0] as ComposeViewNode).viewDefinition.resource = "Observation";
    expect((v2.views[0] as Extract<ComposeDocumentV2["views"][number], { kind?: "viewDefinition" }>).viewDefinition.resource).toBe("Patient");
  });

  it("a bare ViewDefinition lifts to ONE View node: name as the label when it is a sql-name, its url as the canonical", () => {
    const lifted = migrateComposeDocument({ resource: "Patient", name: "patients", title: "Patients", select: [{ column: [{ name: "id", path: "id", type: "string" }] }], url: "https://example.org/ViewDefinition/patients" })!;
    expect(lifted).toEqual({
      compose: 3,
      name: "patients",
      nodes: [{ kind: "view", label: "patients", resource: "https://example.org/ViewDefinition/patients", viewDefinition: { resource: "Patient", name: "patients", title: "Patients", select: [{ column: [{ name: "id", path: "id", type: "string" }] }], url: "https://example.org/ViewDefinition/patients" } }],
    });
    // No name, or one that is not a sql-name: `view`, and a minted canonical.
    const plain = migrateComposeDocument({ resource: "Observation", select: [] })!;
    expect(plain.nodes[0]).toMatchObject({ kind: "view", label: "view", resource: "https://example.org/ViewDefinition/view" });
    expect(plain.name).toBe("view");
    const titled = migrateComposeDocument({ resource: "Observation", name: "Recent Labs", title: "Recent labs", select: [] })!;
    expect(titled.nodes[0]).toMatchObject({ label: "view", resource: "https://example.org/ViewDefinition/view" });
    expect(titled.name).toBe("Recent Labs");
  });

  it("compose: 3 is the document itself; isComposeDocument accepts only compose: 3", () => {
    const same = migrateComposeDocument(FIXTURE_DOCUMENT);
    expect(same).toBe(FIXTURE_DOCUMENT);
    expect(isComposeDocument(FIXTURE_DOCUMENT)).toBe(true);
    expect(isComposeDocument(v2)).toBe(false);
    expect(isComposeDocument(loadFixture().bareViewDefinition)).toBe(false);
    expect(isComposeDocument(null)).toBe(false);
  });

  it("anything else is null — a Library (the OMOP path), an unknown version, a malformed v2 document, a non-object", () => {
    expect(isLiftableToCompose(v2)).toBe(true);
    expect(isLiftableToCompose(loadFixture().bareViewDefinition)).toBe(true);
    expect(isViewDefinitionResource(loadFixture().bareViewDefinition)).toBe(true);
    for (const bad of [
      { resourceType: "Library", type: { coding: [{ code: "sql-query" }] }, content: [] },
      { ...v2, compose: 2 },
      { ...v2, views: "nope" },
      { ...v2, sql: 42 },
      { compose: 1, views: [] },
      { resource: "Patient", select: [], compose: 1 },
      [FIXTURE_DOCUMENT],
      "x",
      null,
      undefined,
    ]) {
      expect(migrateComposeDocument(bad)).toBeNull();
      expect(isLiftableToCompose(bad)).toBe(false);
    }
    // A ViewDefinition-shaped LIBRARY is the OMOP path, not a liftable View.
    expect(isLiftableToCompose({ resourceType: "Library", resource: "Patient", select: [] })).toBe(false);
  });

  it("does not validate: a persisted label the v3 rules refuse is reported by validateComposeDocument, naming the node", () => {
    const migrated = migrateComposeDocument({ ...v2, views: [{ label: "1bad", resource: "u:x", viewDefinition: { resource: "Patient" } }] })!;
    expect(migrated.nodes[0].label).toBe("1bad");
    expect(validateComposeDocument(migrated)).toMatch(/^the 1st View or Query \("1bad"\)\.label: A label starts with a letter/);
  });
});

describe("validateComposeDocument — shape only, every problem names its node", () => {
  it("accepts a well-shaped document, with zero nodes, and leaves a dangling dependsOn to the Python planner (INV-1)", () => {
    expect(validateComposeDocument(FIXTURE_DOCUMENT)).toBeNull();
    expect(validateComposeDocument(doc({ nodes: [] }))).toBeNull();
    expect(validateComposeDocument(doc({ nodes: [doc().nodes[0], query({ dependsOn: ["nowhere", "patients", "patients"] })] }))).toBeNull();
  });

  it("refuses a label that is not a sql-name, naming the node", () => {
    for (const label of ["1bad", "with space", "has-dash", "é", "x.y"]) {
      expect(validateComposeDocument(doc({ nodes: [{ ...doc().nodes[0], label }] }))).toBe(`the 1st View or Query ("${label}").label: A label starts with a letter and continues with letters, digits or underscores (it is a table name in SQL).`);
      expect(composeLabelProblem(label)).not.toBeNull();
    }
    expect(composeLabelProblem("patients_2")).toBeNull();
    expect(composeLabelProblem(undefined)).toMatch(/required/);
    // A Query is named too.
    expect(validateComposeDocument(doc({ nodes: [query({ label: "9" })] }))).toMatch(/^the 1st View or Query \("9"\)\.label/);
  });

  it("refuses a duplicate label, naming both nodes", () => {
    const d = doc({ nodes: [doc().nodes[0], query({ label: "patients", resource: "https://example.org/SQLQuery/patients" })] });
    expect(validateComposeDocument(d)).toBe('the 1st View or Query ("patients") and the 2nd View or Query ("patients") share the label "patients"; each View and Query needs its own (a label is a table name, and two editors would write one table).');
  });

  it("refuses two labels that differ only in case (QA-09-001)", () => {
    // SQL resolves identifiers case-insensitively, so `Pats` and `pats` are ONE
    // table: the document used to pass with both spellings and the engine
    // answered one from the other (a 2-row `Pats` view and a 0-row `pats`).
    const d = doc({ nodes: [doc().nodes[0], query({ label: "Patients", resource: "https://example.org/SQLQuery/patients-case" })] });
    const problem = validateComposeDocument(d);
    expect(problem).toContain("only in case");
    expect(problem).toContain('"patients"');
    expect(problem).toContain('"Patients"');
    expect(problem).toContain("case-insensitively");
  });

  it("refuses a rename to a label that differs only in case", () => {
    const d = doc({ nodes: [doc().nodes[0], query({ label: "others", resource: "https://example.org/SQLQuery/others" })] });
    expect(composeRenameProblem(d, 1, "PATIENTS")).toContain("only in case");
    expect(composeRenameProblem(d, 1, "patients")).toBeTruthy();
    expect(composeRenameProblem(d, 1, "unrelated")).toBeNull();
    // Renaming the OTHER node is allowed: only a twin blocks it.
    expect(composeRenameProblem(d, 0, "PATIENTS")).toBeNull();
  });

  it("refuses two nodes under one canonical, naming both", () => {
    const first = doc().nodes[0];
    const d = doc({ nodes: [first, { kind: "view", label: "men", resource: first.resource, viewDefinition: { resource: "Patient", select: [] } }] });
    expect(composeNodeDependencies(query(), d)[first.resource]).toEqual(stampedViewDefinition(d.nodes[1] as ComposeViewNode));
    expect(validateComposeDocument(d)).toMatch(/^the 1st View or Query \("patients"\) and the 2nd View or Query \("men"\) share the canonical "https:\/\/example\.org\/ViewDefinition\/patients"/);
  });

  it("refuses shapes that could not become a Library, naming the node", () => {
    const first = doc().nodes[0];
    expect(validateComposeDocument(doc({ nodes: [{ ...first, resource: " " }] }))).toMatch(/^the 1st View or Query \("patients"\)\.resource must be a non-empty canonical/);
    expect(validateComposeDocument(doc({ nodes: [{ ...first, resource: undefined } as unknown as ComposeNode] }))).toMatch(/^the 1st View or Query \("patients"\)\.resource/);
    expect(validateComposeDocument(doc({ nodes: [query({ sql: " \n" })] }))).toMatch(/^the 1st View or Query \("recent"\)\.sql must be a non-empty SQL body/);
    expect(validateComposeDocument(doc({ nodes: [query({ dependsOn: [1] as unknown as string[] })] }))).toMatch(/^the 1st View or Query \("recent"\)\.dependsOn must be an array of labels/);
    expect(validateComposeDocument(doc({ nodes: [query({ dependsOn: [""] })] }))).toMatch(/\.dependsOn must be an array of labels/);
    expect(validateComposeDocument(doc({ nodes: [{ ...first, kind: "blob" } as unknown as ComposeNode] }))).toMatch(/^the 1st View or Query \("patients"\)\.kind must be "view" or "query" \(got "blob"\)/);
    expect(validateComposeDocument(doc({ nodes: [{ ...first, kind: "sqlView" } as unknown as ComposeNode] }))).toMatch(/kind must be "view" or "query" \(got "sqlView"\)/);
    expect(validateComposeDocument(doc({ nodes: [{ ...first, viewDefinition: [] } as unknown as ComposeNode] }))).toMatch(/^the 1st View or Query \("patients"\)\.viewDefinition must be a ViewDefinition object/);
    expect(validateComposeDocument(doc({ nodes: [{ ...first, source: "elsewhere" as never }] }))).toMatch(/^the 1st View or Query \("patients"\)\.source must be "dataset" or "measureReports"/);
    expect(validateComposeDocument(doc({ nodes: [null as unknown as ComposeNode] }))).toBe("the 1st View or Query must be an object.");
    // The node AFTER the broken one is named with its own index.
    expect(validateComposeDocument(doc({ nodes: [first, query({ label: "x", dependsOn: [] }), { ...first, label: "bad label" }] }))).toMatch(/^the 3rd View or Query \("bad label"\)\.label/);
  });
});

describe("composeNodeLibrary — a Query entry is a SQLQuery Library with its DIRECT dependencies", () => {
  it("OFFICIAL profile, type code from LibraryTypesCodes, base64 SQL, one depends-on per direct dependency in dependsOn order, no parameters", () => {
    const entry = node("sharedComposeFixture") as ComposeQueryNode;
    const library = composeNodeLibrary(entry, FIXTURE_DOCUMENT);
    expect(library.resourceType).toBe("Library");
    expect(library.status).toBe("active");
    expect(library.meta).toEqual({ profile: [SQLQUERY_PROFILE] });
    expect(library.type).toEqual({ coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: SQLQUERY_TYPE_CODE }] });
    expect(library.url).toBe(entry.resource);
    expect((library.content as Array<{ contentType: string; data: string }>)).toHaveLength(1);
    expect((library.content as Array<{ contentType: string }>)[0].contentType).toBe("application/sql;dialect=duckdb");
    expect(Buffer.from((library.content as Array<{ data: string }>)[0].data, "base64").toString("utf8")).toBe(FIXTURE_SQL);
    expect(library.relatedArtifact).toEqual([
      { type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" },
      { type: "depends-on", label: "observations", resource: "https://example.org/ViewDefinition/observations" },
      { type: "depends-on", label: "joined", resource: "https://example.org/SQLView/joined" },
      { type: "depends-on", label: "summary", resource: "https://example.org/SQLView/summary" },
    ]);
    expect((library as { parameter?: unknown }).parameter).toBeUndefined();
    expect(String(library.name)).toMatch(SQL_NAME);
    expect(String(library.id)).toMatch(/^[A-Za-z0-9-.]{1,64}$/);
    expect((library.description as string).length).toBeGreaterThan(0);
  });

  it("a Query DEPENDENCY is an SQLView Library — no parameters — whose own depends-on are its dependencies", () => {
    const summary = node("summary") as ComposeQueryNode;
    const library = composeQueryLibrary(summary, FIXTURE_DOCUMENT, "dependency");
    expect(library.meta).toEqual({ profile: [SQLVIEW_PROFILE] });
    expect(library.type).toEqual({ coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: SQLVIEW_TYPE_CODE }] });
    expect(library.url).toBe("https://example.org/SQLView/summary");
    expect(Buffer.from((library.content as Array<{ data: string }>)[0].data, "base64").toString("utf8")).toBe(summary.sql);
    expect(library.relatedArtifact).toEqual([{ type: "depends-on", label: "joined", resource: "https://example.org/SQLView/joined" }]);
    expect((library as { parameter?: unknown }).parameter).toBeUndefined();
  });

  it("a View node's run-only Library depends on the view alone and selects from its label; it is never exported", () => {
    const patients = node("patients");
    const library = composeNodeLibrary(patients, FIXTURE_DOCUMENT);
    expect(library.meta).toEqual({ profile: [SQLQUERY_PROFILE] });
    expect(library.relatedArtifact).toEqual([{ type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" }]);
    expect(Buffer.from((library.content as Array<{ data: string }>)[0].data, "base64").toString("utf8")).toBe('SELECT * FROM "patients"');
    expect((composeNodeBundle(patients, FIXTURE_DOCUMENT) as { entry: unknown[] }).entry).toEqual([stampedViewDefinition(patients as ComposeViewNode)]);
    expect(composeNodeDependencies(patients, FIXTURE_DOCUMENT)).toEqual({ "https://example.org/ViewDefinition/patients": stampedViewDefinition(patients as ComposeViewNode) });
  });

  it("encodes non-Latin1 SQL as UTF-8, not as a corrupted Latin-1 byte string", () => {
    const sql = "SELECT 'café — 日本語' AS label";
    const library = composeNodeLibrary(query({ label: "unicode", sql, dependsOn: [] }), doc());
    const data = library.content as Array<{ data: string }>;
    expect(Buffer.from(data[0].data, "base64").toString("utf8")).toBe(sql);
    expect(Array.from(new TextEncoder().encode(sql))).toEqual(Array.from(Buffer.from(data[0].data, "base64")));
    expect(base64Utf8("abc")).toBe(btoa("abc"));
  });
});

describe("composeNodeBundle — Export <node> (plan §6.9 f)", () => {
  it("a Query entry two levels deep (Query → Query → View): the sql-query Library, then each Query dependency as an sql-view Library (dependencies first, each with its own relatedArtifact), then the Views", () => {
    const bundle = composeNodeBundle(node("summary"), FIXTURE_DOCUMENT) as { resourceType: string; type: string; entry: Array<Record<string, unknown>> };
    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry.map((e) => e.resourceType)).toEqual(["Library", "Library", VIEWDEFINITION_RESOURCE_TYPE]);
    expect(bundle.entry.map((e) => e.url)).toEqual(["https://example.org/SQLView/summary", "https://example.org/SQLView/joined", "https://example.org/ViewDefinition/patients"]);
    expect((bundle.entry[0].meta as { profile: string[] }).profile).toEqual([SQLQUERY_PROFILE]);
    expect((bundle.entry[1].meta as { profile: string[] }).profile).toEqual([SQLVIEW_PROFILE]);
    expect(bundle.entry[0].relatedArtifact).toEqual([{ type: "depends-on", label: "joined", resource: "https://example.org/SQLView/joined" }]);
    expect(bundle.entry[1].relatedArtifact).toEqual([{ type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" }]);
    expect(bundle.entry[2]).toEqual({ ...(node("patients") as ComposeViewNode).viewDefinition, url: "https://example.org/ViewDefinition/patients", resourceType: VIEWDEFINITION_RESOURCE_TYPE });
    // Nodes the entry does not reach are NOT in its export.
    expect(JSON.stringify(bundle)).not.toContain("observations");
  });

  it("the entry's own export: the former SQLQuery — four direct dependencies, Query dependencies before Views, nothing else", () => {
    const bundle = composeNodeBundle(node(FIXTURE_ENTRY_LABEL), FIXTURE_DOCUMENT) as { entry: Array<Record<string, unknown>> };
    expect(bundle.entry.map((e) => e.url)).toEqual([
      `https://example.org/SQLQuery/${FIXTURE_ENTRY_LABEL}`,
      "https://example.org/SQLView/joined",
      "https://example.org/SQLView/summary",
      "https://example.org/ViewDefinition/patients",
      "https://example.org/ViewDefinition/observations",
    ]);
    expect(bundle.entry[0]).toEqual(composeNodeLibrary(node(FIXTURE_ENTRY_LABEL), FIXTURE_DOCUMENT));
  });

  it("an exported View entry is a resource the desktop parser accepts: resourceType is the canonical the parser allows, never the literal it refuses (RV-A4-06)", () => {
    const patients = node("patients") as ComposeViewNode;
    const before = JSON.stringify(patients.viewDefinition);
    const [entry] = (composeNodeBundle(patients, FIXTURE_DOCUMENT) as { entry: Array<Record<string, unknown>> }).entry;
    expect(entry.resourceType).toBe(VIEWDEFINITION_RESOURCE_TYPE);
    expect(VIEWDEFINITION_RESOURCE_TYPE).toBe("https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition");
    expect(entry.resourceType).not.toBe("ViewDefinition");
    expect(entry.url).toBe(patients.resource);
    // Export only: the editor's definition is untouched (no resourceType, no url) and the node was not mutated.
    expect(JSON.stringify(patients.viewDefinition)).toBe(before);
    expect(patients.viewDefinition).not.toHaveProperty("resourceType");
    expect(patients.viewDefinition).not.toHaveProperty("url");
    // A definition that already carries a resourceType is exported under the accepted one.
    expect(stampedViewDefinition({ ...patients, viewDefinition: { ...patients.viewDefinition, resourceType: "ViewDefinition" } }).resourceType).toBe(VIEWDEFINITION_RESOURCE_TYPE);
  });

  it("a View entry is ONE ViewDefinition stamped with its url and no Library", () => {
    const patients = node("patients");
    const bundle = composeNodeBundle(patients, FIXTURE_DOCUMENT) as { resourceType: string; type: string; entry: Array<Record<string, unknown>> };
    expect(bundle).toEqual({ resourceType: "Bundle", type: "collection", entry: [{ ...stampedViewDefinition(patients as ComposeViewNode) }] });
    expect(bundle.entry[0].url).toBe("https://example.org/ViewDefinition/patients");
  });

  it("the file name is <composition-slug>--<node-label>.bundle.json", () => {
    expect(composeBundleFileName(node("summary"), FIXTURE_DOCUMENT)).toBe("shared-compose-fixture--summary.bundle.json");
    expect(composeBundleFileName(node("patients"), doc({ name: "  Breast Cancer Screening evidence (CMS125) " }))).toBe("breast-cancer-screening-evidence-cms125--patients.bundle.json");
    expect(composeLibraryId(doc({ name: "" }))).toBe("sqlquery-composition");
    expect(composeName(doc({ name: "  Breast Cancer Screening evidence (CMS125) " }))).toBe("breastCancerScreeningEvidenceCMS125");
    expect(composeName(doc({ name: "!!!" }))).toBe("SqlqueryComposition");
  });

  it("a dangling dependsOn is emitted as a dependency on that name itself — for Python to refuse — and collected from no node", () => {
    const d = doc({ nodes: [doc().nodes[0], query({ dependsOn: ["nowhere"] })] });
    expect(composeNodeLibrary(d.nodes[1], d).relatedArtifact).toEqual([{ type: "depends-on", label: "nowhere", resource: "nowhere" }]);
    // Nothing is reachable, so the dependency map is empty and the Bundle holds the Library alone.
    expect(composeNodeDependencies(d.nodes[1], d)).toEqual({});
    const bundle = composeNodeBundle(d.nodes[1], d) as { entry: Array<Record<string, unknown>> };
    expect(bundle.entry.map((e) => e.url)).toEqual(["https://example.org/SQLQuery/recent"]);
  });

  it("composeReachable collects a ring once, dependencies first, and never loops (the CYCLE is the planner's answer)", () => {
    const a = query({ label: "a", resource: "urn:a", dependsOn: ["b"] });
    const b = query({ label: "b", resource: "urn:b", dependsOn: ["a", "patients"] });
    const d = doc({ nodes: [doc().nodes[0], a, b] });
    expect(composeReachable(a, d).dependencies.map((n) => n.label)).toEqual(["patients", "b"]);
    // From the other side of the ring the walk is a first: dependencies-first is per path; the ring itself is Python's to report.
    expect(composeReachable(b, d).dependencies.map((n) => n.label)).toEqual(["a", "patients"]);
    const self = query({ label: "self", resource: "urn:self", dependsOn: ["self", "patients"] });
    expect(composeReachable(self, doc({ nodes: [doc().nodes[0], self] })).dependencies.map((n) => n.label)).toEqual(["patients"]);
    // A shared dependency is collected once however many paths reach it.
    const shared = query({ label: "top", resource: "urn:top", dependsOn: ["a", "b", "patients"] });
    expect(composeReachable(shared, d).dependencies.map((n) => n.label)).toEqual(["patients", "b", "a"]);
  });
});

describe("node stubs and renames", () => {
  it("newComposeView returns a runnable Patient View whose label is free; newComposeQuery a Query built on nothing", () => {
    const first = newComposeView([]);
    expect(first).toEqual({
      kind: "view",
      label: "view1",
      resource: "https://example.org/ViewDefinition/view1",
      viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] },
    });
    expect(isViewNode(first)).toBe(true);
    const taken = [first, { ...first, label: "view2", resource: "https://example.org/ViewDefinition/view2" }];
    expect(newComposeView(taken).label).toBe("view3");
    // Removed lower numbers are not re-used in a session; the next is one past the highest.
    expect(newComposeView([{ ...first, label: "view9" }]).label).toBe("view10");

    const alone = newComposeQuery([]);
    expect(isQueryNode(alone)).toBe(true);
    expect(alone).toEqual({ kind: "query", label: "query1", resource: "https://example.org/SQLQuery/query1", sql: "SELECT 1 AS one", dependsOn: [] });
    expect(newComposeQuery([alone, first]).label).toBe("query2");
    expect(newComposeQuery([{ ...alone, label: "query7" }]).label).toBe("query8");
    // Fresh nodes pass the shape rules on their own.
    expect(validateComposeDocument(doc({ nodes: [first, alone] }))).toBeNull();
    expect(resourceForLabel(alone, "x")).toBe("https://example.org/SQLQuery/x");
    expect(resourceForLabel(first, "x")).toBe("https://example.org/ViewDefinition/x");
  });
});

describe("the shipped OMOP samples are valid v3 documents (Amendment 5, R12 + R23 — real compositions, no Library)", () => {
  const samplesDir = fileURLToPath(new URL("../../public/samples/", import.meta.url));
  /** slug -> [View labels the entry Query reads, the entry Query's label]; the concept-map pair sits between them. */
  const OMOP_SAMPLES: Array<[slug: string, views: string[], query: string]> = [
    ["omop-person-sqlquery", ["person_source"], "person_omop"],
    ["omop-encounters", ["visit_occurrence_source"], "visit_occurrence_omop"],
    [
      "omop-drug-exposure-sqlquery",
      ["drug_exposure__medication_request", "drug_exposure__medication_statement", "drug_exposure__medication_administration", "drug_exposure__medication_dispense", "drug_exposure__immunization"],
      "drug_exposure_omop",
    ],
  ];

  for (const [slug, views, query] of OMOP_SAMPLES) {
    it(`${slug}: every label is a sql-name and unique, the Query is last and depends on exactly the nodes its SQL names`, () => {
      const document = JSON.parse(readFileSync(path.join(samplesDir, slug, "compose.json"), "utf8")) as unknown;
      expect(isComposeDocument(document)).toBe(true);
      const doc = document as ComposeDocument;
      expect(doc.compose).toBe(3);
      expect(validateComposeDocument(doc)).toBeNull();
      // The samples may carry Views this test does not name (the map View over the `ConceptMap` resource,
      // the medication View): what must hold is that the Views the OMOP mapping needs are present IN ORDER,
      // and that the map Query sits immediately before the entry Query.
      const labels = doc.nodes.map((n) => n.label);
      expect(new Set(labels).size).toBe(labels.length);
      // The map Query precedes the entry Query, because it is one of its dependencies. It need not be
      // ADJACENT: the generator orders nodes by dependency, and once the entry Query reads the map
      // through its own `map` CTE the concept-map pair leads the document instead of trailing it.
      const mapAt = labels.indexOf("athena_concept_map");
      expect(mapAt, `${slug}: the map Query is missing`).toBeGreaterThanOrEqual(0);
      expect(mapAt).toBeLessThan(labels.lastIndexOf(query));
      expect(labels.at(-1)).toBe(query);
      let at = 0;
      for (const label of views) {
        const found = labels.indexOf(label, at);
        if (found < 0) throw new Error(`${slug}: ${label} is missing or out of order`);
        at = found + 1;
      }
      const mapView = doc.nodes.find((n) => n.label === "concept_map");
      if (mapView) {
        // When the sample carries the map View, it is a View over the ConceptMap resource the app stages.
        if (!isViewNode(mapView)) throw new Error(`${slug}: concept_map is not a View`);
        expect(mapView.viewDefinition.resource).toBe("ConceptMap");
      }
      for (const node of doc.nodes) expect(node.label, node.label).toMatch(SQL_NAME);
      const last = doc.nodes.at(-1)!;
      if (!isQueryNode(last)) throw new Error(`${slug}: the last node is not a Query`);
      const entry: ComposeQueryNode = last;
      // The entry Query depends on the nodes its own SQL names: every View this test knows, plus the map
      // Query — and every dependency names a node of THIS document (no dangling label).
      const known = new Set(labels);
      for (const dependency of entry.dependsOn) expect(known.has(dependency), `${slug}: ${dependency}`).toBe(true);
      for (const label of views) expect(entry.dependsOn, `${slug}: ${label}`).toContain(label);
      expect(entry.dependsOn).toContain("athena_concept_map");
      // The SQL names its views by LABEL — the schema-qualified form is gone.
      expect(entry.sql).not.toMatch(/\bomop\s*\./i);
      for (const label of views) expect(entry.sql, label).toContain(`"${label}"`);
      for (const node of doc.nodes.slice(0, -1)) {
        if (node.label === "athena_concept_map") {
          // The concept map is a QUERY: no file, no URL, no dependency it does not name. It reads the
          // `concept_map` View when the sample carries one (that View is the `ConceptMap` resource the app
          // stages), and what it must never do is read a FILE: a Parquet download or the terminology
          // endpoint welded into the statement.
          if (!isQueryNode(node)) throw new Error(`${slug}: athena_concept_map is not a Query`);
          expect(node.dependsOn.filter((dep) => dep !== "concept_map")).toEqual([]);
          expect(node.resource).toBe("https://example.org/SQLQuery/athena_concept_map");
          expect(node.sql).not.toContain("read_parquet");
          // The systems it names ARE URIs (that is what a code system looks like); what must never appear
          // is a FILE — the server's Parquet URL is gone with the download.
          expect(node.sql).not.toContain(".parquet");
          expect(node.sql).not.toContain("fhir4ds-terminology-demo-server");
          continue;
        }
        if (!isViewNode(node)) throw new Error(`${slug}: ${node.label} is not a View`);
        expect((node.viewDefinition.select as unknown[]).length).toBeGreaterThan(0);
        expect(node.resource).toBe(`https://example.org/ViewDefinition/${node.label}`);
      }
      // The declaration: where the translations come from, as machine provenance (never fetched by a node).
      expect(doc.source).toMatchObject({
        endpoint: "https://fhir4ds-terminology-demo-server.hf.space",
        release: expect.any(String) as unknown,
        operation: "ConceptMap/$translate",
        concept_map: "urn:medterm4ds:athena-conceptmap",
        target_system: "urn:athena:concept-id",
        code_paths: [{ resource: "Patient", field: "gender", system: "http://hl7.org/fhir/administrative-gender" }],
        used_by: ["athena_concept_map"],
      });
      expect(Object.keys(doc.source!.vocabularies)).toContain("SNOMED");
      // An exported Query that carries the map's provenance says where the ConceptMap resource comes from.
      const exported = composeNodeBundle(entry, doc);
      const library = (exported.entry as Array<Record<string, unknown>>)[0];
      expect(String(library.description)).toContain("ConceptMap");
      expect(JSON.stringify(library.extension)).toContain(CONCEPT_MAP_SOURCE_EXTENSION);
    });
  }

  it("a source declaration is validated: the endpoint, the operation, and the labels it names", () => {
    const good: ComposeConceptSource = {
      endpoint: "https://fhir4ds-terminology-demo-server.hf.space",
      release: "2026.11.16.1",
      operation: "ConceptMap/$translate",
      concept_map: "urn:medterm4ds:athena-conceptmap",
      target_system: "urn:athena:concept-id",
      vocabularies: { SNOMED: "http://snomed.info/sct" },
      used_by: ["patients"],
    };
    expect(validateComposeDocument(doc({ source: good }))).toBeNull();
    expect(validateComposeDocument(doc({ source: { ...good, endpoint: "http://example.org" } }))).toBe(
      "source.endpoint must be an HTTPS base URL.",
    );
    expect(validateComposeDocument(doc({ source: { ...good, operation: "ConceptMap/$closure" } }))).toBe(
      "source.operation must be ConceptMap/$translate.",
    );
    // The map is a RESOURCE now, so a declaration that still carries a table name is accepted and IGNORED —
    // it names nothing the app builds.
    expect(validateComposeDocument(doc({ source: { ...good, table: "map" } as unknown as ComposeConceptSource }))).toBeNull();
    expect(validateComposeDocument(doc({ source: { ...good, vocabularies: {} } }))).toBe(
      "source.vocabularies must name at least one vocabulary id -> system URI.",
    );
    expect(validateComposeDocument(doc({ source: { ...good, used_by: ["nope"] } }))).toBe(
      'source.used_by names "nope", which is not a View or Query of this workspace.',
    );
    expect(validateComposeDocument(doc({ source: "nope" } as unknown as Partial<ComposeDocument>))).toBe(
      "source must be an object describing the terminology server.",
    );
    // A v3 document round-trips with its declaration: the migration hands it back as it is.
    const migrated = migrateComposeDocument(JSON.parse(JSON.stringify(doc({ source: good }))));
    if (!migrated) throw new Error("a v3 document did not migrate to itself");
    expect(migrated.source).toEqual(good);
  });

  it("does not refuse a Query over the concept map when the workspace declares no `source`", () => {
    // The map is a `ConceptMap` RESOURCE in the loaded data (`athena-crosswalk`), so nothing is materialised
    // on its behalf and there is no missing declaration to name. A workspace that declares no `source` simply
    // derives no map: its rows are whatever the data holds, and the empty-result reason explains a 0-row
    // answer like any other node's.
    const mapQuery = query({ label: "athena_concept_map", sql: "SELECT * FROM resources WHERE resourceType = 'ConceptMap'" });
    expect(validateComposeDocument(doc({ nodes: [...doc().nodes, mapQuery] }))).toBeNull();
    // …and a declared source is provenance, not a gate: the same document validates with one.
    const declared: ComposeConceptSource = {
      endpoint: "https://fhir4ds-terminology-demo-server.hf.space",
      release: "2026.11.16.1",
      operation: "ConceptMap/$translate",
      concept_map: "urn:medterm4ds:athena-conceptmap",
      target_system: "urn:athena:concept-id",
      vocabularies: { SNOMED: "http://snomed.info/sct" },
      used_by: ["athena_concept_map"],
    };
    expect(validateComposeDocument(doc({ nodes: [...doc().nodes, mapQuery], source: declared }))).toBeNull();
  });

  it("no gallery sample is an OMOP Library: every vdUrl is a compose.json or a ViewDefinition", () => {
    for (const sample of SAMPLES) {
      expect(sample.vdUrl).toMatch(/^samples\/[a-z0-9-]+\/(compose\.json|viewdefinition\.json)$/);
      const text = readFileSync(path.join(samplesDir, sample.vdUrl.replace("samples/", "")), "utf8");
      expect(JSON.parse(text).resourceType, sample.slug).not.toBe("Library");
    }
  });
});
