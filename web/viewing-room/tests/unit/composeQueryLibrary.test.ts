/**
 * A Query's JSON tab is the real Library (owner ruling R19, 2026-12-03):
 * `web/shared/compose/queryLibrary.ts` writes what the tab shows and reads it
 * back. Also the fixture both languages read
 * (`web/shared/compose/__fixtures__/compose-fixture-library.json`): this file
 * asserts the TypeScript builder produces exactly its Library texts and
 * refuses exactly its refused edits; `fhir4ds/sqlquery/tests/
 * test_compose_fixture_library.py` hands the same texts to the REAL parser
 * and planner.
 */

import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { base64Utf8, composeName, composeQueryLibrary, isQueryNode, sqlNameFrom, type ComposeDocument, type ComposeQueryNode } from "../../../shared/compose/composeDocument";
import { applyQueryLibrary, badgeFocusTarget, decodeBase64Utf8, decodeQueryLibrary, queryLibraryJson, queryNodeFromLibrary } from "../../../shared/compose/queryLibrary";

const V3_FIXTURE_PATH = fileURLToPath(new URL("../../../shared/compose/__fixtures__/compose-fixture-v3.json", import.meta.url));
const FIXTURE_PATH = fileURLToPath(new URL("../../../shared/compose/__fixtures__/compose-fixture-library.json", import.meta.url));

interface LibraryFixture {
  /** The composition the Library texts were written from (the v3 fixture's document). */
  document: ComposeDocument;
  /** Per Query node: the exact text its JSON tab shows. */
  libraries: Record<string, string>;
  /** Edits the decoder refuses, with the sentence it says. */
  refused: Array<{ name: string; library: unknown; problem: string }>;
}

const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;
const v3Document = (): ComposeDocument => (JSON.parse(readFileSync(V3_FIXTURE_PATH, "utf8")) as { document: ComposeDocument }).document;
const loadFixture = (): LibraryFixture => JSON.parse(readFileSync(FIXTURE_PATH, "utf8")) as LibraryFixture;
const queryOf = (doc: ComposeDocument, label: string): ComposeQueryNode => {
  const node = doc.nodes.find((n) => n.label === label);
  if (!node || !isQueryNode(node)) throw new Error(`no Query ${label}`);
  return node;
};

/** The refused edits, derived from the fixture document so they follow it. */
function refusedEdits(doc: ComposeDocument): LibraryFixture["refused"] {
  const entry = queryOf(doc, "summary");
  const base = (): Record<string, unknown> => clone(composeQueryLibrary(entry, doc, "entry"));
  const withData = (data: unknown) => Object.assign(base(), { content: [{ contentType: "application/sql;dialect=duckdb", data }] });
  return [
    { name: "invalid base64", library: withData("c2VsZWN"), problem: "content.data is not valid base64 of UTF-8 text." },
    { name: "base64 of invalid UTF-8", library: withData(base64Utf8("x").slice(0, -4) + "//8="), problem: "content.data is not valid base64 of UTF-8 text." },
    { name: "missing content", library: Object.assign(base(), { content: [] }), problem: 'content has no entry whose contentType is "application/sql" — that entry holds the SQL.' },
    { name: "content absent", library: (({ content: _c, ...rest }) => rest)(base()), problem: "content is missing: it holds the SQL as `data`, base64-encoded." },
    {
      name: "wrong profile",
      library: Object.assign(base(), { meta: { profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"] } }),
      problem: 'meta.profile must list the Query profile "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery" (got ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLView"]).',
    },
    {
      name: "unknown dependency label",
      library: Object.assign(base(), { relatedArtifact: [{ type: "depends-on", label: "nowhere", resource: "nowhere" }] }),
      problem: 'relatedArtifact[0]: no View or Query here is called "nowhere" — a depends-on entry names an existing View or Query by its table name.',
    },
    { name: "not a Library", library: { resourceType: "ViewDefinition", resource: "Patient", select: [] }, problem: 'resourceType must be "Library" (got "ViewDefinition").' },
  ];
}

describe("queryLibrary (R19): a Query's JSON tab is the sql-query Library, and it decodes back", () => {
  it("the shared fixture is exactly what the builder writes and what the decoder refuses", () => {
    const document = v3Document();
    if (process.env.UPDATE_COMPOSE_FIXTURE === "1") {
      writeFileSync(
        FIXTURE_PATH,
        JSON.stringify(
          { document, libraries: Object.fromEntries(document.nodes.filter(isQueryNode).map((n) => [n.label, queryLibraryJson(n, document)])), refused: refusedEdits(document) },
          null,
          2,
        ) + "\n",
      );
    }
    const fixture = loadFixture();
    expect(fixture.document).toEqual(document);
    expect(Object.keys(fixture.libraries).sort()).toEqual(document.nodes.filter(isQueryNode).map((n) => n.label).sort());
    for (const [label, json] of Object.entries(fixture.libraries)) expect(queryLibraryJson(queryOf(document, label), document)).toBe(json);
    expect(fixture.refused).toEqual(refusedEdits(document));
  });

  it("the Library has the spec's shape: sql-query coding in LibraryTypesCodes, the SQLQuery profile, active, SQL base64 in content.data, one depends-on per dependency", () => {
    const doc = v3Document();
    const node = queryOf(doc, "summary");
    const library = JSON.parse(queryLibraryJson(node, doc)) as Record<string, unknown>;
    expect(library.resourceType).toBe("Library");
    expect(library.type).toEqual({ coding: [{ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-query" }] });
    expect(library.meta).toEqual({ profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"] });
    expect(library.status).toBe("active");
    expect(library.content).toEqual([{ contentType: "application/sql;dialect=duckdb", data: base64Utf8(node.sql) }]);
    expect(library.relatedArtifact).toEqual(node.dependsOn.map((label) => ({ type: "depends-on", label, resource: doc.nodes.find((n) => n.label === label)!.resource })));
    expect(JSON.parse(queryLibraryJson(queryOf(doc, "joined"), doc)).relatedArtifact).toEqual([{ type: "depends-on", label: "patients", resource: "https://example.org/ViewDefinition/patients" }]);
  });

  it("round trip: decoding what the tab shows gives the node's SQL, dependencies and unchanged label — for every Query of the fixture", () => {
    const doc = v3Document();
    for (const node of doc.nodes.filter(isQueryNode)) {
      const decoded = decodeQueryLibrary(JSON.parse(queryLibraryJson(node, doc)), doc, node.label);
      expect(decoded).toEqual({ ok: true, value: { sql: node.sql, dependsOn: node.dependsOn, label: null } });
    }
  });

  it("SQL with non-ASCII text survives base64 both ways", () => {
    const doc = v3Document();
    const node = queryOf(doc, "joined");
    node.sql = "SELECT 'café — 1 €' AS x";
    const decoded = decodeQueryLibrary(JSON.parse(queryLibraryJson(node, doc)), doc, node.label);
    expect(decoded.ok && decoded.value.sql).toBe(node.sql);
    expect(decodeBase64Utf8("4pyF")).toBe("✅");
  });

  it("strict base64: padding, alphabet and UTF-8 are checked; nothing is coerced", () => {
    expect(decodeBase64Utf8("")).toBe("");
    expect(decodeBase64Utf8("YQ==")).toBe("a");
    expect(decodeBase64Utf8("YQ=")).toBeNull();
    expect(decodeBase64Utf8("YQ")).toBeNull();
    expect(decodeBase64Utf8("Y Q==")).toBeNull();
    expect(decodeBase64Utf8("-_8=")).toBeNull();
    expect(decodeBase64Utf8("8A==")).toBeNull();
  });

  it("every refused edit says what is wrong, and the node is left alone", () => {
    const doc = v3Document();
    const before = clone(doc);
    for (const { name, library, problem } of loadFixture().refused) {
      const decoded = decodeQueryLibrary(library, doc, "summary");
      expect(decoded, name).toEqual({ ok: false, problem });
    }
    expect(doc).toEqual(before);
  });

  it("the rule the fixture does not cover, one sentence each", () => {
    const doc = v3Document();
    const node = queryOf(doc, "summary");
    const base = () => clone(composeQueryLibrary(node, doc, "entry"));
    const problem = (library: unknown, self: string | null = "summary") => {
      const d = decodeQueryLibrary(library, doc, self);
      return d.ok ? "(accepted)" : d.problem;
    };
    expect(problem("text")).toBe("a Query's JSON is one JSON object: a Library.");
    expect(problem(Object.assign(base(), { status: undefined }))).toBe("status is required (a Library always carries one).");
    expect(problem(Object.assign(base(), { relatedArtifact: "patients" }))).toBe("relatedArtifact must be an array of depends-on entries.");
    expect(problem(Object.assign(base(), { relatedArtifact: [{ type: "derives-from", label: "patients" }] }))).toBe('relatedArtifact[0].type must be "depends-on" (got "derives-from").');
    expect(problem(Object.assign(base(), { relatedArtifact: [{ type: "depends-on", label: "not a name" }] }))).toBe(
      "relatedArtifact[0].label must be a table name (a label starts with a letter and continues with letters, digits or underscores).",
    );
    expect(problem(Object.assign(base(), { relatedArtifact: [{ type: "depends-on", label: "summary" }] }))).toBe('relatedArtifact[0]: "summary" is this Query itself — a Query cannot depend on itself.');
    expect(problem(Object.assign(base(), { relatedArtifact: [{ type: "depends-on", label: "patients", resource: "https://elsewhere/" }] }))).toBe(
      'relatedArtifact[0]: "patients" is "https://example.org/ViewDefinition/patients", not "https://elsewhere/" — the entry must name the View or Query\'s own canonical, or leave resource out.',
    );
    expect(problem(Object.assign(base(), { relatedArtifact: [{ type: "depends-on", label: "joined" }, { type: "depends-on", label: "joined" }] }))).toBe('relatedArtifact[1]: "joined" is listed twice.');
    // R27 (RV-R31-05): a message a user can reach must use the UI's words — Views and Queries,
    // never "node"/"composition". (The R27 sweep probes rendered states; this one is a string
    // that only appears when a pasted Library names somebody else's canonical.)
    expect(problem(Object.assign(base(), { relatedArtifact: [{ type: "depends-on", label: "patients", resource: "https://elsewhere/" }] }))).not.toMatch(/node|composition/i);
    expect(problem(Object.assign(base(), { name: "patients" }))).toBe('Another View or Query is already called "patients" — each needs its own label (a label is a table name).');
    expect(problem({ ...base(), content: [{ contentType: "text/plain", data: "YQ==" }] })).toBe('content has no entry whose contentType is "application/sql" — that entry holds the SQL.');
    expect(problem({ ...base(), content: [{ contentType: "application/sql", data: 5 }] })).toBe("content.data must be a string: the SQL, base64-encoded.");
    expect(problem({ ...base(), content: [{ contentType: "application/sql", data: base64Utf8("  \n") }] })).toBe("content.data holds no SQL.");
  });

  it("an accepted edit writes SQL, dependsOn and (when the Library's name is a new sql-name) the label — and a rename carries every dependents' dependsOn", () => {
    const doc = v3Document();
    const node = queryOf(doc, "joined");
    const decoded = decodeQueryLibrary(
      {
        resourceType: "Library",
        status: "active",
        meta: { profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"] },
        name: "joined_renamed",
        content: [{ contentType: "application/sql", data: base64Utf8("SELECT 2 AS two") }],
        relatedArtifact: [{ type: "depends-on", label: "observations" }],
      },
      doc,
      node.label,
    );
    expect(decoded).toEqual({ ok: true, value: { sql: "SELECT 2 AS two", dependsOn: ["observations"], label: "joined_renamed" } });
    if (!decoded.ok) throw new Error("unreachable");
    applyQueryLibrary(doc, node, decoded.value);
    expect(node).toMatchObject({ label: "joined_renamed", resource: "https://example.org/SQLQuery/joined_renamed", sql: "SELECT 2 AS two", dependsOn: ["observations"] });
    expect(queryOf(doc, "summary").dependsOn).toEqual(["joined_renamed"]);
    // A name that is not a sql-name is not a label: the node keeps its own.
    const kept = decodeQueryLibrary({ ...JSON.parse(queryLibraryJson(queryOf(doc, "summary"), doc)), name: "Not a name!" }, doc, "summary");
    expect(kept.ok && kept.value.label).toBeNull();
  });

  it("the label rule follows the builder: a name that is the composition's name joined with the label means unchanged", () => {
    const doc = v3Document();
    const node = queryOf(doc, "summary");
    const unchanged = decodeQueryLibrary({ ...JSON.parse(queryLibraryJson(node, doc)), name: sqlNameFrom(`${composeName(doc)} ${node.label}`, "SqlqueryComposition") }, doc, node.label);
    expect(unchanged.ok && unchanged.value.label).toBeNull();
  });

  it("a pasted Library becomes a NEW Query node: label from name, else id as a sql-name, else query; a taken label gets a suffix; its dependencies must exist", () => {
    const doc = v3Document();
    const library = {
      resourceType: "Library",
      id: "from-id",
      url: "https://example.org/pasted",
      status: "active",
      meta: { profile: ["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"] },
      content: [{ contentType: "application/sql", data: base64Utf8("SELECT * FROM patients") }],
      relatedArtifact: [{ type: "depends-on", label: "patients" }],
    };
    const made = queryNodeFromLibrary(library, doc);
    expect(made.ok && made.node).toEqual({ kind: "query", label: "fromId", resource: "https://example.org/pasted", sql: "SELECT * FROM patients", dependsOn: ["patients"] });
    const named = queryNodeFromLibrary({ ...library, name: "joined" }, doc);
    expect(named.ok && named.node?.label).toBe("joined_2");
    const pasted = queryNodeFromLibrary({ ...library, relatedArtifact: [{ type: "depends-on", label: "nowhere" }] }, doc);
    expect(pasted).toMatchObject({ ok: false, problem: expect.stringContaining('"nowhere"') });
    expect(pasted.node).toBeUndefined();
  });

  it("badgeFocusTarget (R22): focus moves to the badge after, else the one before, else the picker", () => {
    expect(badgeFocusTarget(1, 0)).toBeNull();
    expect(badgeFocusTarget(3, 0)).toBe(0);
    expect(badgeFocusTarget(3, 1)).toBe(1);
    expect(badgeFocusTarget(3, 2)).toBe(1);
  });
});
